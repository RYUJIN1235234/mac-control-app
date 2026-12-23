import AppKit
import Foundation
import SwiftUI

enum ConnectionState: Equatable {
    case connecting
    case online(version: String)
    case offline(reason: String)

    var isOnline: Bool {
        if case .online = self { return true }
        return false
    }

    var isOffline: Bool {
        if case .offline = self { return true }
        return false
    }
}

struct FeedbackBanner: Identifiable, Equatable {
    enum Kind: Equatable {
        case success
        case info
        case error
    }

    let id = UUID()
    let kind: Kind
    let message: String
}

@MainActor
final class AppStore: ObservableObject {
    @Published var settings: ServerSettings
    @Published private(set) var connectionState: ConnectionState = .connecting {
        didSet { if oldValue != connectionState { updateStatusModel() } }
    }
    @Published private(set) var activeModules: [ControlModule] = []
    @Published var selectedModuleID: String = "game_storage"

    @Published private(set) var overview: GameStorageOverviewResponse?
    @Published private(set) var systemAIOverview: SystemAIOverviewResponse?
    @Published private(set) var genericModuleOverviews: [String: [String: JSONValue]] = [:]
    /// Drives the spinner: user-initiated refreshes and the very first connection only, never background polling.
    @Published private(set) var isRefreshing: Bool = false
    @Published private(set) var lastUpdated: Date?

    @Published private(set) var launchingAppIDs: Set<String> = []
    @Published private(set) var ejectingVolumeIDs: Set<String> = []
    @Published private(set) var isControllingLMSServer: Bool = false
    @Published private(set) var busyLMSModelKeys: Set<String> = []
    @Published private(set) var isUnloadingAllModels: Bool = false
    @Published var banner: FeedbackBanner?

    // Native detail window navigation
    @Published var detailSection: DetailSection = .overview
    var openDetailHandler: ((DetailSection) -> Void)?

    // Menu bar live metric (RunCat style) + short metric history for sparklines
    @Published var menuBarMetric: MenuBarMetric = MenuBarMetric.load() {
        didSet {
            UserDefaults.standard.set(menuBarMetric.rawValue, forKey: MenuBarMetric.defaultsKey)
            updateStatusModel()
        }
    }
    /// Sparkline history lives in its own observable so idle samples never fire `objectWillChange`
    /// on the store (which would re-evaluate the hidden popover root every 30s).
    let history = MetricHistoryModel(capacity: 60)

    /// Menu bar label state, observed independently from this store (see `MenuBarStatusModel`).
    let statusModel = MenuBarStatusModel()

    // Apps / Volumes CRUD
    @Published private(set) var deletingAppIDs: Set<String> = []
    @Published private(set) var deletingVolumeIDs: Set<String> = []

    // Cleanup (preview -> dry_run -> confirm)
    @Published private(set) var cleanupPreview: CleanupPreviewResponse?
    @Published private(set) var isLoadingCleanupPreview: Bool = false
    @Published private(set) var isRunningCleanup: Bool = false
    @Published var selectedCleanupIDs: Set<String> = []
    @Published private(set) var cleanupPreviewError: String?

    // LM Studio per-model context length selection
    @Published var contextSelections: [String: Int] = [:]

    private let apiClient: MacControlAPIClient
    private var pollingTask: Task<Void, Never>?
    private var bannerDismissTask: Task<Void, Never>?
    private var volumeEventTask: Task<Void, Never>?
    private var wakeTask: Task<Void, Never>?
    private var launchRecheckTask: Task<Void, Never>?
    private var appEventTask: Task<Void, Never>?
    private var sleepStartedAt: Date?
    static let sleepCancelGrace: TimeInterval = 60
    private var workspaceObservers: [NSObjectProtocol] = []
    private var appObservers: [NSObjectProtocol] = []

    // Confirmations waiting for the user to come back (never steal focus from another app)
    private var attentionWaiters: [UUID: CheckedContinuation<Void, Never>] = [:]
    static let attentionTimeout: TimeInterval = 600

    // Refresh coordination
    private var refreshGeneration: Int = 0
    private var refreshInFlight: Bool = false
    private var pendingFullRefresh: Bool = false
    private var pendingShowsSpinner: Bool = false
    /// Last module error already shown, so background polling does not repeat the same banner every tick.
    private var reportedModuleErrors: [String: String] = [:]
    private var pendingRefreshSizes: Bool = false
    private var lastFullRefreshAt: Date?
    private var lastOverviewFetchAt: Date?
    private var idleTickCount: Int = 0

    // Visibility-aware polling state
    private(set) var isPopoverVisible: Bool = false
    private(set) var isDetailWindowVisible: Bool = false
    private var isAppActive: Bool = false
    private var consecutiveFailures: Int = 0
    private var localSample: LocalSystemSampler.Sample?

    /// Label-only cadence while the popover and the detail window are both closed.
    static let idlePollInterval: TimeInterval = 30
    /// Label-only cadence while the detail window is open but the user works in another app.
    static let backgroundWindowPollInterval: TimeInterval = 60
    /// Offline backoff: 15s -> 30s -> 60s -> 120s (cap).
    static let backoffBase: TimeInterval = 15
    static let backoffCap: TimeInterval = 120
    /// While idle, re-check running games every N idle ticks (2 x 30s = 60s). The backend serves
    /// game-storage overview from a short TTL cache, so this stays cheap while keeping "▶N" accurate.
    static let idleRunningCheckEveryTicks = 2
    /// Staged re-checks after a launch request (Wine/CrossOver processes can appear late).
    static let launchRecheckDelays: [TimeInterval] = [1.5, 5, 15]
    /// Minimum spacing between app-launch/terminate driven re-checks.
    static let appEventMinInterval: TimeInterval = 15

    init(apiClient: MacControlAPIClient = MacControlAPIClient()) {
        self.apiClient = apiClient
        self.settings = ServerSettings.load()
        observeSystemEvents()
        restartPolling(immediate: true, forceFull: true)
    }

    deinit {
        pollingTask?.cancel()
        bannerDismissTask?.cancel()
        volumeEventTask?.cancel()
        wakeTask?.cancel()
        launchRecheckTask?.cancel()
        appEventTask?.cancel()
        let center = NSWorkspace.shared.notificationCenter
        for token in workspaceObservers {
            center.removeObserver(token)
        }
        for token in appObservers {
            NotificationCenter.default.removeObserver(token)
        }
    }

    // MARK: - Derived Menu Bar Status

    var runningProcessCount: Int {
        guard connectionState.isOnline else { return 0 }
        return overview?.summary.runningProcesses ?? 0
    }

    var isUIVisible: Bool {
        isPopoverVisible || isDetailWindowVisible
    }

    /// The user is actually working with this UI (an open window behind another app does not count).
    private var isUIInForeground: Bool {
        isPopoverVisible || (isDetailWindowVisible && isAppActive)
    }

    func isModuleEnabled(_ moduleID: String) -> Bool {
        activeModules.contains(where: { $0.id == moduleID })
    }

    func selectedContext(for model: LMSInstalledModel) -> Int {
        let options = LMSContextPresets.options(for: model)
        if let saved = contextSelections[model.modelKey], options.contains(saved) {
            return saved
        }
        return LMSContextPresets.defaultValue(for: model)
    }

    var selectedModule: ControlModule? {
        activeModules.first(where: { $0.id == selectedModuleID }) ?? activeModules.first
    }

    /// Pushes only label-relevant values into the lightweight label model (assigns on change only).
    private func updateStatusModel() {
        let symbol: String
        switch connectionState {
        case .online: symbol = MacHardwareSymbol.current.online
        case .connecting: symbol = MacHardwareSymbol.current.connecting
        case .offline: symbol = "exclamationmark.triangle"
        }

        let metric: String?
        switch menuBarMetric {
        case .memory:
            metric = localSample.map { "\(Int($0.memoryUsedPercent.rounded()))%" }
        case .cpu:
            metric = localSample.map { String(format: "%.2f", $0.loadAverage1m) }
        case .none:
            metric = nil
        }

        statusModel.update(
            symbolName: symbol,
            isConnecting: connectionState == .connecting,
            isOffline: { if case .offline = connectionState { return true } else { return false } }(),
            metricText: metric, runningCount: runningProcessCount)
    }

    // MARK: - Detail Window

    func openDetail(_ section: DetailSection = .overview) {
        if detailSection != section { detailSection = section }
        openDetailHandler?(section)
    }

    // MARK: - Visibility (popover / detail window)

    func setPopoverVisible(_ visible: Bool) {
        guard isPopoverVisible != visible else { return }
        updateActivity { isPopoverVisible = visible }
    }

    func setDetailWindowVisible(_ visible: Bool) {
        guard isDetailWindowVisible != visible else { return }
        updateActivity { isDetailWindowVisible = visible }
    }

    /// Fed by app activation notifications and by the detail window becoming key.
    func setAppActive(_ active: Bool) {
        guard isAppActive != active else { return }
        updateActivity { isAppActive = active }
    }

    private func updateActivity(_ change: () -> Void) {
        let wasVisible = isUIVisible
        let wasForeground = isUIInForeground
        change()
        if (isUIVisible && !wasVisible) || (isUIInForeground && !wasForeground) {
            // Opened or returned to: reset backoff, refresh once now (skip if data is only a few seconds old), then active cadence.
            consecutiveFailures = 0
            history.flush()
            let isFresh = lastFullRefreshAt.map { Date().timeIntervalSince($0) < 3 } ?? false
            restartPolling(immediate: !isFresh, forceFull: true)
        } else if !isUIVisible && wasVisible {
            // Everything closed: drop transient detail data and fall back to label-only cadence.
            releaseTransientState()
            restartPolling(immediate: false)
        } else if wasForeground && !isUIInForeground {
            // Window still open, but the user moved to another app: switch to the slow light cadence.
            restartPolling(immediate: false)
        }
    }

    /// Frees detail-only data while nothing is on screen. Core snapshots stay so reopening is instant.
    private func releaseTransientState() {
        if cleanupPreview != nil { cleanupPreview = nil }
        if cleanupPreviewError != nil { cleanupPreviewError = nil }
        if !selectedCleanupIDs.isEmpty { selectedCleanupIDs.removeAll() }
        if !genericModuleOverviews.isEmpty { genericModuleOverviews.removeAll() }
        // Keep the "waiting for confirmation" notice for the next time the UI opens.
        if attentionWaiters.isEmpty { dismissBanner() }
    }

    // MARK: - Polling & Refresh

    /// Delay until the next poll, or nil when polling should stop (manual mode while visible).
    private var nextPollDelay: TimeInterval? {
        if connectionState.isOffline {
            let exponent = max(0, min(consecutiveFailures - 1, 4))
            let backoff = min(Self.backoffCap, Self.backoffBase * pow(2, Double(exponent)))
            let isBackgroundWindow = isUIVisible && !isUIInForeground
            return isBackgroundWindow ? max(backoff, Self.backgroundWindowPollInterval) : backoff
        }
        if isUIVisible {
            guard settings.pollIntervalSeconds > 0 else { return nil }
            let interval = TimeInterval(settings.pollIntervalSeconds)
            return isUIInForeground ? interval : max(interval, Self.backgroundWindowPollInterval)
        }
        return Self.idlePollInterval
    }

    func startPolling() {
        restartPolling(immediate: true)
    }

    private func restartPolling(immediate: Bool, forceFull: Bool = false) {
        pollingTask?.cancel()
        pollingTask = Task { [weak self] in
            if immediate {
                await self?.performTick(forceFull: forceFull)
            }
            while !Task.isCancelled {
                guard let delay = self?.nextPollDelay else { return }
                try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                if Task.isCancelled { return }
                await self?.performTick(forceFull: false)
            }
        }
    }

    private func performTick(forceFull: Bool) async {
        // Between willSleep and the actual sleep, skip network work (the loop keeps running).
        if isSleepPending { return }
        // Run network work in an unstructured task so cancelling the polling loop (visibility change)
        // never cancels an in-flight request and misreports it as offline.
        await Task { [weak self] in
            guard let self else { return }
            if forceFull || self.isUIInForeground {
                await self.refresh(refreshSizes: false)
            } else {
                await self.lightTick()
            }
        }.value
    }

    /// Idle cadence: in-process RAM/CPU sample + `/api/health` only. No heavy module endpoints.
    private func lightTick() async {
        sampleLocalMetrics(appendHistory: true)
        guard let baseURL = settings.baseURL else {
            setConnectionState(.offline(reason: "유효하지 않은 서버 주소입니다: \(settings.displayAddress)"))
            return
        }
        let generation = refreshGeneration
        do {
            let healthResp = try await apiClient.fetchHealth(baseURL: baseURL)
            guard generation == refreshGeneration else { return }
            setOnline(version: healthResp.version)
            updateModules(from: healthResp)
            consecutiveFailures = 0

            // Keep the "▶N" running-game badge accurate while idle (detects newly started games too)
            // with a light cadence; skip if an event-driven re-check just ran.
            idleTickCount += 1
            if idleTickCount % Self.idleRunningCheckEveryTicks == 0, !overviewIsFresh(within: Self.idlePollInterval) {
                await refreshGameStorageOnly()
            }
        } catch {
            guard generation == refreshGeneration else { return }
            markOffline(error)
        }
        updateStatusModel()
    }

    private func overviewIsFresh(within seconds: TimeInterval) -> Bool {
        lastOverviewFetchAt.map { Date().timeIntervalSince($0) < seconds } ?? false
    }

    private func setOnline(version: String) {
        setConnectionState(.online(version: version))
    }

    /// `@Published` fires even for equal values, so every assignment goes through this check.
    private func setConnectionState(_ newState: ConnectionState) {
        if connectionState != newState { connectionState = newState }
    }

    /// Single path for every "backend unreachable" outcome (polling or user actions):
    /// bumps the backoff counter and refreshes the menu bar label immediately.
    private func markOffline(_ error: Error) {
        consecutiveFailures += 1
        setConnectionState(.offline(reason: error.localizedDescription))
        updateStatusModel()
    }

    private func sampleLocalMetrics(appendHistory: Bool) {
        guard let sample = LocalSystemSampler.sample() else { return }
        localSample = sample
        if appendHistory {
            appendHistoryValues(memory: sample.memoryUsedPercent, load: sample.loadAverage1m)
        }
        updateStatusModel()
    }

    /// User-initiated refresh (buttons / ⌘R): resets backoff and restarts the cadence.
    func manualRefresh(refreshSizes: Bool = true) async {
        consecutiveFailures = 0
        await refresh(refreshSizes: refreshSizes, force: true, showsSpinner: true)
        restartPolling(immediate: false)
    }

    /// Full refresh. Concurrent calls are coalesced: while one is in flight, a `force` call
    /// schedules exactly one follow-up run instead of issuing duplicate requests.
    ///
    /// Silent unless `showsSpinner`: payloads are collected first and applied in one synchronous block,
    /// so a polling cycle causes a single view update.
    func refresh(refreshSizes: Bool = false, force: Bool = false, showsSpinner: Bool = false) async {
        if refreshInFlight {
            if showsSpinner && !isRefreshing { isRefreshing = true }
            if force {
                pendingFullRefresh = true
                pendingShowsSpinner = pendingShowsSpinner || showsSpinner
                pendingRefreshSizes = pendingRefreshSizes || refreshSizes
            }
            return
        }
        guard let baseURL = settings.baseURL else {
            setConnectionState(.offline(reason: "유효하지 않은 서버 주소입니다: \(settings.displayAddress)"))
            return
        }

        let generation = refreshGeneration
        refreshInFlight = true
        // The first connection has nothing on screen yet, so it shows progress too.
        if (showsSpinner || connectionState == .connecting) && !isRefreshing { isRefreshing = true }
        defer {
            if generation == refreshGeneration {
                refreshInFlight = false
                if isRefreshing { isRefreshing = false }
            }
        }

        sampleLocalMetrics(appendHistory: false)

        var newOverview: GameStorageOverviewResponse?
        var overviewFetchedAt = Date.distantPast
        var newAI: SystemAIOverviewResponse?
        var newGeneric: [String: [String: JSONValue]] = [:]

        do {
            let healthResp = try await apiClient.fetchHealth(baseURL: baseURL)
            guard generation == refreshGeneration else { return }
            setOnline(version: healthResp.version)
            updateModules(from: healthResp)

            // Load active module payloads independently so one module failure never breaks others.
            if healthResp.enabledModules.contains("game_storage") {
                do {
                    let fetchedOverview = try await apiClient.fetchGameStorageOverview(
                        baseURL: baseURL,
                        refreshSizes: refreshSizes
                    )
                    guard generation == refreshGeneration else { return }
                    reportedModuleErrors["game_storage"] = nil
                    newOverview = fetchedOverview
                    overviewFetchedAt = Date()
                    // First load: show the disk/app list without waiting for the slower AI module.
                    if overview == nil {
                        overview = fetchedOverview
                        lastOverviewFetchAt = overviewFetchedAt
                    }
                } catch let error as APIClientError {
                    if error.isOffline {
                        throw error
                    }
                    reportModuleError("game_storage", error, silent: !showsSpinner)
                }
            }

            if healthResp.enabledModules.contains("system_ai") {
                do {
                    let fetchedAI = try await apiClient.fetchSystemAIOverview(baseURL: baseURL)
                    guard generation == refreshGeneration else { return }
                    reportedModuleErrors["system_ai"] = nil
                    newAI = fetchedAI
                } catch let error as APIClientError {
                    if error.isOffline {
                        throw error
                    }
                    reportModuleError("system_ai", error, silent: !showsSpinner)
                }
            }

            // Probe unknown future modules only while their UI can be on screen.
            if isUIInForeground {
                for module in activeModules where module.id != "game_storage" && module.id != "system_ai" {
                    if let snapshot = try? await apiClient.fetchGenericModuleOverview(
                        baseURL: baseURL,
                        apiPrefix: module.apiPrefix
                    ) {
                        guard generation == refreshGeneration else { return }
                        newGeneric[module.id] = snapshot
                    }
                }
            }

            // Apply everything at once, skipping unchanged values (no `await` below this line).
            if !healthResp.enabledModules.contains("game_storage") {
                if overview != nil { overview = nil }
            } else if let newOverview, overviewFetchedAt >= (lastOverviewFetchAt ?? .distantPast) {
                // Skipped when an event-driven re-check stored a newer snapshot in the meantime.
                if overview != newOverview { overview = newOverview }
                lastOverviewFetchAt = overviewFetchedAt
            }
            if !healthResp.enabledModules.contains("system_ai") {
                if systemAIOverview != nil { systemAIOverview = nil }
            } else if let newAI {
                if systemAIOverview != newAI { systemAIOverview = newAI }
                appendHistoryValues(memory: newAI.system.memory.usedPercent, load: newAI.system.cpu.loadAvg.oneMin)
            }
            // Closed meanwhile: the transient snapshots were released on purpose, do not bring them back.
            if isUIVisible && !newGeneric.isEmpty {
                let merged = genericModuleOverviews.merging(newGeneric) { $1 }
                if genericModuleOverviews != merged { genericModuleOverviews = merged }
            }

            consecutiveFailures = 0
            lastFullRefreshAt = Date()
            lastUpdated = lastFullRefreshAt
        } catch {
            guard generation == refreshGeneration else { return }
            markOffline(error)
        }

        updateStatusModel()

        if pendingFullRefresh && generation == refreshGeneration {
            let sizes = pendingRefreshSizes
            pendingFullRefresh = false
            pendingRefreshSizes = false
            let spinner = pendingShowsSpinner
            pendingShowsSpinner = false
            refreshInFlight = false
            await refresh(refreshSizes: sizes, showsSpinner: spinner)
        }
    }

    /// Background polling reports a given module error once; user-initiated refreshes always report it.
    private func reportModuleError(_ moduleID: String, _ error: APIClientError, silent: Bool) {
        let message = error.localizedDescription
        if silent && (reportedModuleErrors[moduleID] == message || !attentionWaiters.isEmpty) { return }
        reportedModuleErrors[moduleID] = message
        showBanner(.error, message)
    }

    /// Event-driven disk refresh (volume mount/unmount, idle running-game re-check).
    private func refreshGameStorageOnly() async {
        guard connectionState.isOnline, isModuleEnabled("game_storage"), let baseURL = settings.baseURL else { return }
        let generation = refreshGeneration
        do {
            let fetched = try await apiClient.fetchGameStorageOverview(baseURL: baseURL, refreshSizes: false)
            guard generation == refreshGeneration else { return }
            if overview != fetched { overview = fetched }
            lastOverviewFetchAt = Date()
            updateStatusModel()
        } catch let error as APIClientError where error.isOffline {
            markOffline(error)
        } catch {
            // Non-fatal: next regular refresh will retry.
        }
    }

    func reconnect() async {
        setConnectionState(.connecting)
        dismissBanner()
        consecutiveFailures = 0
        await refresh(refreshSizes: false, force: true, showsSpinner: true)
        restartPolling(immediate: false)
    }

    /// Re-checks running processes at 1.5s / 5s / 15s after a launch so late Wine processes are caught.
    private func scheduleLaunchRechecks() {
        launchRecheckTask?.cancel()
        launchRecheckTask = Task { [weak self] in
            var elapsed: TimeInterval = 0
            for delay in Self.launchRecheckDelays {
                try? await Task.sleep(nanoseconds: UInt64((delay - elapsed) * 1_000_000_000))
                elapsed = delay
                guard !Task.isCancelled, let self else { return }
                await self.refreshGameStorageOnly()
            }
        }
    }

    // MARK: - macOS System Events (volume mount/unmount, app launch/quit, sleep/wake)

    private func observeSystemEvents() {
        for name in [NSApplication.didBecomeActiveNotification, NSApplication.didResignActiveNotification, NSWindow.didBecomeKeyNotification] {
            let token = NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    if name == NSApplication.didBecomeActiveNotification {
                        self.setAppActive(true)
                    } else if name == NSApplication.didResignActiveNotification {
                        self.setAppActive(false)
                    }
                    if name != NSApplication.didResignActiveNotification {
                        self.resumeAttentionWaiters()
                    }
                }
            }
            appObservers.append(token)
        }

        let center = NSWorkspace.shared.notificationCenter
        let volumeNames: [Notification.Name] = [
            NSWorkspace.didMountNotification,
            NSWorkspace.didUnmountNotification,
            NSWorkspace.didRenameVolumeNotification,
        ]
        for name in volumeNames {
            let token = center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.handleVolumeEvent()
                }
            }
            workspaceObservers.append(token)
        }

        // App launch/quit (covers games started from Finder/Whisky while the UI is closed). Debounced and
        // rate-limited; Wine-hosted games may not appear as NSRunningApplication, so the idle cadence still runs.
        for name in [NSWorkspace.didLaunchApplicationNotification, NSWorkspace.didTerminateApplicationNotification] {
            let token = center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.handleAppLifecycleEvent()
                }
            }
            workspaceObservers.append(token)
        }

        // Sleep: only flag it (never cancel the polling loop), so a cancelled sleep cannot stall polling forever.
        let sleepToken = center.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.sleepStartedAt = Date()
                self?.wakeTask?.cancel()
            }
        }
        workspaceObservers.append(sleepToken)

        // Any of these means the machine/session is awake again.
        for name in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification, NSWorkspace.sessionDidBecomeActiveNotification] {
            let token = center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    // screensDidWake / sessionDidBecomeActive also fire without a system sleep; only
                    // treat them as wake when a sleep was announced, didWake always counts.
                    if name == NSWorkspace.didWakeNotification || self.sleepStartedAt != nil {
                        self.handleWake()
                    }
                }
            }
            workspaceObservers.append(token)
        }
    }

    /// True right after `willSleep`. A tick that actually executes long after `willSleep` proves the
    /// sleep was cancelled (timers do not fire while asleep), so the flag self-clears as a safety net.
    private var isSleepPending: Bool {
        guard let started = sleepStartedAt else { return false }
        if Date().timeIntervalSince(started) > Self.sleepCancelGrace {
            sleepStartedAt = nil
            return false
        }
        return true
    }

    private func handleAppLifecycleEvent() {
        guard connectionState.isOnline, !overviewIsFresh(within: Self.appEventMinInterval) else { return }
        appEventTask?.cancel()
        appEventTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard !Task.isCancelled, let self else { return }
            await self.refreshGameStorageOnly()
        }
    }

    private func handleVolumeEvent() {
        // Debounce bursts (a disk with several partitions mounts multiple volumes at once).
        volumeEventTask?.cancel()
        volumeEventTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_000_000_000)
            guard !Task.isCancelled, let self else { return }
            await self.refreshGameStorageOnly()
        }
    }

    private func handleWake() {
        sleepStartedAt = nil
        consecutiveFailures = 0
        wakeTask?.cancel()
        wakeTask = Task { [weak self] in
            // Give the network stack a moment to come back after wake, then reconnect immediately.
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            guard !Task.isCancelled, let self else { return }
            self.restartPolling(immediate: true, forceFull: self.isUIInForeground)
        }
    }

    private func appendHistoryValues(memory: Double, load: Double) {
        history.append(memory: memory, load: load, publish: isUIInForeground)
    }

    private func updateModules(from health: HealthResponse) {
        var orderedIDs: [String] = []
        let preferredOrder = ["game_storage", "system_ai"]
        for key in preferredOrder where health.enabledModules.contains(key) {
            orderedIDs.append(key)
        }
        for key in health.enabledModules where !orderedIDs.contains(key) {
            orderedIDs.append(key)
        }

        let modules = orderedIDs.map { id in
            ControlModule.make(id: id, info: health.availableModules[id])
        }
        if modules != activeModules {
            activeModules = modules
        }
        // Drop snapshots of modules that are no longer enabled.
        let activeIDs = Set(orderedIDs)
        if genericModuleOverviews.keys.contains(where: { !activeIDs.contains($0) }) {
            genericModuleOverviews = genericModuleOverviews.filter { activeIDs.contains($0.key) }
        }

        if !activeModules.contains(where: { $0.id == selectedModuleID }) {
            selectedModuleID = activeModules.first?.id ?? "game_storage"
        }
    }

    // MARK: - Settings

    func updateSettings(host: String, port: Int, pollIntervalSeconds: Int) {
        let updated = ServerSettings(
            host: host,
            port: port,
            pollIntervalSeconds: pollIntervalSeconds
        )
        settings = updated
        updated.save()
        showBanner(.info, "연결 주소를 \(updated.displayAddress)(으)로 저장했습니다.")
        // Invalidate any in-flight request against the old address.
        refreshGeneration += 1
        refreshInFlight = false
        if isRefreshing { isRefreshing = false }
        pendingFullRefresh = false
        pendingRefreshSizes = false
        pendingShowsSpinner = false
        reportedModuleErrors.removeAll()
        consecutiveFailures = 0
        setConnectionState(.connecting)
        startPolling()
    }

    func resetSettingsToDefault() {
        updateSettings(
            host: ServerSettings.defaultHost,
            port: ServerSettings.defaultPort,
            pollIntervalSeconds: ServerSettings.defaultPollIntervalSeconds
        )
    }

    // MARK: - Module 1 Actions

    func launchApp(_ app: AppItem) async {
        guard let baseURL = settings.baseURL else { return }
        guard !launchingAppIDs.contains(app.id) else { return }

        launchingAppIDs.insert(app.id)
        defer { launchingAppIDs.remove(app.id) }

        do {
            let result = try await apiClient.launchApp(baseURL: baseURL, appID: app.id)
            if result.launched {
                showBanner(.success, "\(result.name) 실행을 요청했습니다.")
                scheduleLaunchRechecks()
            }
        } catch let error as APIClientError {
            if error.isOffline {
                markOffline(error)
            } else {
                showBanner(.error, error.localizedDescription)
            }
        } catch {
            showBanner(.error, "앱 실행 오류: \(error.localizedDescription)")
        }
    }

    func requestSafeEject(_ volume: VolumeItem) async {
        guard volume.ejectable, volume.mounted else { return }
        guard let baseURL = settings.baseURL else { return }
        guard !ejectingVolumeIDs.contains(volume.id) else { return }

        ejectingVolumeIDs.insert(volume.id)
        defer { ejectingVolumeIDs.remove(volume.id) }

        do {
            // Step 1: Always run dry_run=true first to inspect live Wine / blocking processes.
            // If the user switched apps meanwhile, wait for them and inspect again so the list is current.
            var dryRun: EjectDryRunResponse
            while true {
                dryRun = try await apiClient.ejectVolumeDryRun(
                    baseURL: baseURL,
                    volumeID: volume.id
                )

                guard dryRun.mounted else {
                    showBanner(.info, "'\(volume.name)' 볼륨이 이미 분리되어 있습니다.")
                    await refresh(refreshSizes: false)
                    return
                }
                if FocusGuard.ownsKeyboardFocus { break }
                guard await waitForUserAttention(action: "'\(volume.name)' 안전 추출") else { return }
            }

            // Step 2: Present native macOS Alert showing live Wine processes for user confirmation.
            let approved = EjectAlertPresenter.confirmEject(dryRun: dryRun)
            guard approved else {
                return
            }

            // Step 3: Execute with strict confirm=true only after explicit approval.
            let result = try await apiClient.ejectVolumeConfirm(
                baseURL: baseURL,
                volumeID: volume.id
            )

            let stoppedCount = result.stoppedProcesses.count
            if stoppedCount > 0 {
                showBanner(.success, "'\(volume.name)' 안전 추출 완료 (Wine 프로세스 \(stoppedCount)개 종료)")
            } else {
                showBanner(.success, "'\(volume.name)' 안전 추출이 완료되었습니다.")
            }

            await refresh(refreshSizes: false)
        } catch let error as APIClientError {
            if error.isOffline {
                markOffline(error)
            } else {
                showBanner(.error, error.localizedDescription)
            }
        } catch {
            showBanner(.error, "안전 추출 오류: \(error.localizedDescription)")
        }
    }

    // MARK: - Module 2 Actions (system_ai / lms)

    func toggleLMSServer(start: Bool) async {
        guard let baseURL = settings.baseURL else { return }
        guard !isControllingLMSServer else { return }

        let action = start ? "start" : "stop"
        isControllingLMSServer = true
        defer { isControllingLMSServer = false }

        do {
            let result = try await apiClient.controlLMSServer(baseURL: baseURL, action: action)
            if result.executed {
                if start {
                    if let port = result.server.port {
                        showBanner(.success, "LM Studio 서버를 시작했습니다 (포트 \(port)).")
                    } else {
                        showBanner(.success, "LM Studio 서버를 시작했습니다.")
                    }
                } else {
                    showBanner(.info, "LM Studio 서버를 중지했습니다.")
                }
                await refresh(refreshSizes: false, force: true)
            }
        } catch let error as APIClientError {
            if error.isOffline {
                markOffline(error)
            } else {
                showBanner(.error, error.localizedDescription)
            }
        } catch {
            showBanner(.error, "LM Studio 서버 제어 오류: \(error.localizedDescription)")
        }
    }

    func loadLMSModel(_ model: LMSInstalledModel, contextLength requested: Int? = nil) async {
        guard let baseURL = settings.baseURL else { return }
        guard !busyLMSModelKeys.contains(model.modelKey) else { return }

        let options = LMSContextPresets.options(for: model)
        let candidate = requested ?? selectedContext(for: model)
        let contextLength = options.contains(candidate) ? candidate : LMSContextPresets.defaultValue(for: model)

        busyLMSModelKeys.insert(model.modelKey)
        defer { busyLMSModelKeys.remove(model.modelKey) }

        do {
            let result = try await apiClient.loadLMSModel(
                baseURL: baseURL,
                modelKey: model.modelKey,
                contextLength: contextLength
            )
            if result.executed {
                showBanner(.success, "\(model.displayName) 로드 완료 (컨텍스트 \(LMSContextPresets.label(contextLength)))")
                await refresh(refreshSizes: false, force: true)
            }
        } catch let error as APIClientError {
            if error.isOffline {
                markOffline(error)
            } else {
                showBanner(.error, error.localizedDescription)
            }
        } catch {
            showBanner(.error, "모델 로드 오류: \(error.localizedDescription)")
        }
    }

    func unloadLMSModel(identifier: String, displayName: String, trackingKey: String? = nil) async {
        guard let baseURL = settings.baseURL else { return }
        let keyToTrack = trackingKey ?? identifier
        guard !busyLMSModelKeys.contains(keyToTrack) else { return }

        busyLMSModelKeys.insert(keyToTrack)
        defer { busyLMSModelKeys.remove(keyToTrack) }

        do {
            let result = try await apiClient.unloadLMSModel(baseURL: baseURL, modelKey: identifier)
            if result.executed {
                showBanner(.info, "\(displayName) 언로드 완료")
                await refresh(refreshSizes: false, force: true)
            }
        } catch let error as APIClientError {
            if error.isOffline {
                markOffline(error)
            } else {
                showBanner(.error, error.localizedDescription)
            }
        } catch {
            showBanner(.error, "모델 언로드 오류: \(error.localizedDescription)")
        }
    }

    func unloadAllLMSModels() async {
        guard let baseURL = settings.baseURL else { return }
        guard !isUnloadingAllModels else { return }

        isUnloadingAllModels = true
        defer { isUnloadingAllModels = false }

        do {
            let result = try await apiClient.unloadAllLMSModels(baseURL: baseURL)
            if result.executed {
                showBanner(.info, "로드된 모든 모델을 언로드했습니다.")
                await refresh(refreshSizes: false, force: true)
            }
        } catch let error as APIClientError {
            if error.isOffline {
                markOffline(error)
            } else {
                showBanner(.error, error.localizedDescription)
            }
        } catch {
            showBanner(.error, "전체 언로드 오류: \(error.localizedDescription)")
        }
    }

    // MARK: - Module 1: Apps / Volumes CRUD

    /// Returns nil on success, or a localized error message to show inline in the form sheet.
    func addApp(_ request: AddAppRequest) async -> String? {
        guard let baseURL = settings.baseURL else { return "유효하지 않은 서버 주소입니다." }
        do {
            let result = try await apiClient.addApp(baseURL: baseURL, request: request)
            showBanner(.success, "'\(result.app.name)' 앱을 등록했습니다.")
            await refresh(refreshSizes: false, force: true)
            return nil
        } catch let error as APIClientError {
            if error.isOffline { markOffline(error) }
            return error.localizedDescription
        } catch {
            return "앱 추가 오류: \(error.localizedDescription)"
        }
    }

    func deleteApp(_ app: AppItem) async {
        guard let baseURL = settings.baseURL else { return }
        guard !deletingAppIDs.contains(app.id) else { return }
        deletingAppIDs.insert(app.id)
        defer { deletingAppIDs.remove(app.id) }
        guard await waitForUserAttention(action: "'\(app.name)' 등록 삭제") else { return }

        let approved = ConfirmAlertPresenter.confirm(
            title: "'\(app.name)' 앱 등록을 삭제할까요?",
            message: "Mac Control 목록에서만 제거되며, 실제 앱(\(app.appPath))과 데이터 폴더는 삭제되지 않습니다.",
            confirmTitle: "등록 삭제",
            destructive: true
        )
        guard approved else { return }

        do {
            _ = try await apiClient.deleteApp(baseURL: baseURL, appID: app.id)
            showBanner(.info, "'\(app.name)' 앱 등록을 삭제했습니다.")
            await refresh(refreshSizes: false, force: true)
        } catch let error as APIClientError {
            handleActionError(error)
        } catch {
            showBanner(.error, "앱 삭제 오류: \(error.localizedDescription)")
        }
    }

    func addVolume(_ request: AddVolumeRequest) async -> String? {
        guard let baseURL = settings.baseURL else { return "유효하지 않은 서버 주소입니다." }
        do {
            let result = try await apiClient.addVolume(baseURL: baseURL, request: request)
            showBanner(.success, "'\(result.volume.name)' 볼륨을 등록했습니다 (\(result.volume.path)).")
            await refresh(refreshSizes: false, force: true)
            return nil
        } catch let error as APIClientError {
            if error.isOffline { markOffline(error) }
            return error.localizedDescription
        } catch {
            return "볼륨 추가 오류: \(error.localizedDescription)"
        }
    }

    /// Mounted external disks not registered yet, or a user-facing error message.
    func discoverVolumes() async -> (volumes: [DiscoveredVolume], error: String?) {
        guard let baseURL = settings.baseURL else { return ([], "유효하지 않은 서버 주소입니다.") }
        do {
            return (try await apiClient.discoverVolumes(baseURL: baseURL).candidates, nil)
        } catch let error as APIClientError {
            if error.isOffline { markOffline(error) }
            return ([], error.localizedDescription)
        } catch {
            return ([], "외장 디스크 탐색 오류: \(error.localizedDescription)")
        }
    }

    func deleteVolume(_ volume: VolumeItem) async {
        guard let baseURL = settings.baseURL else { return }
        guard !deletingVolumeIDs.contains(volume.id) else { return }
        deletingVolumeIDs.insert(volume.id)
        defer { deletingVolumeIDs.remove(volume.id) }
        guard await waitForUserAttention(action: "'\(volume.name)' 등록 삭제") else { return }

        let linkedApps = overview?.apps.filter { $0.volumeId == volume.id } ?? []
        var message = "Mac Control 목록에서만 제거되며, 디스크는 추출·포맷되지 않습니다."
        if !linkedApps.isEmpty {
            message += "\n\n연결된 앱 \(linkedApps.count)개(\(linkedApps.prefix(3).map(\.name).joined(separator: ", ")))의 볼륨 연결이 해제됩니다."
        }
        let approved = ConfirmAlertPresenter.confirm(
            title: "'\(volume.name)' 볼륨 등록을 삭제할까요?",
            message: message,
            confirmTitle: "등록 삭제",
            destructive: true
        )
        guard approved else { return }

        do {
            _ = try await apiClient.deleteVolume(baseURL: baseURL, volumeID: volume.id)
            showBanner(.info, "'\(volume.name)' 볼륨 등록을 삭제했습니다.")
            await refresh(refreshSizes: false, force: true)
        } catch let error as APIClientError {
            handleActionError(error)
        } catch {
            showBanner(.error, "볼륨 삭제 오류: \(error.localizedDescription)")
        }
    }

    // MARK: - Module 1: Cleanup (preview -> dry_run -> confirm)

    func loadCleanupPreview() async {
        guard let baseURL = settings.baseURL else { return }
        guard !isLoadingCleanupPreview else { return }
        isLoadingCleanupPreview = true
        defer { isLoadingCleanupPreview = false }

        do {
            let preview = try await apiClient.fetchCleanupPreview(baseURL: baseURL)
            cleanupPreview = preview
            cleanupPreviewError = nil
            let validIDs = Set(preview.targets.filter { $0.error == nil && $0.fileCount > 0 }.map(\.id))
            selectedCleanupIDs = selectedCleanupIDs.intersection(validIDs)
        } catch let error as APIClientError {
            cleanupPreviewError = error.localizedDescription
            if error.isOffline { markOffline(error) }
        } catch {
            cleanupPreviewError = error.localizedDescription
        }
    }

    func runSelectedCleanup() async {
        guard let baseURL = settings.baseURL else { return }
        guard !isRunningCleanup else { return }
        let targetIDs = (cleanupPreview?.targets ?? []).map(\.id).filter { selectedCleanupIDs.contains($0) }
        guard !targetIDs.isEmpty else {
            showBanner(.info, "정리할 항목을 먼저 선택해 주세요.")
            return
        }

        isRunningCleanup = true
        defer { isRunningCleanup = false }

        do {
            // Step 1: dry_run=true re-validates the allowlist and returns fresh stats (never deletes).
            // If the user switched apps meanwhile, wait for them and re-validate so the stats are current.
            var dryRun = try await apiClient.cleanupDryRun(baseURL: baseURL, targetIDs: targetIDs)
            while !FocusGuard.ownsKeyboardFocus {
                guard await waitForUserAttention(action: "임시 파일 정리") else { return }
                dryRun = try await apiClient.cleanupDryRun(baseURL: baseURL, targetIDs: targetIDs)
            }

            // Step 2: explicit native confirmation with the exact targets that will be emptied.
            var lines: [String] = []
            for target in dryRun.targets {
                lines.append("• \(target.name): \(target.fileCount)개 파일 · \(ByteDisplayFormatter.string(fromBytes: target.sizeBytes))")
                lines.append("   \(target.path)")
            }
            lines.append("")
            lines.append("총 \(dryRun.totalFiles)개 파일 · \(ByteDisplayFormatter.string(fromBytes: dryRun.totalSizeBytes))가 영구 삭제됩니다. 폴더 자체는 유지됩니다.")
            let approved = ConfirmAlertPresenter.confirm(
                title: "임시 파일 \(dryRun.targets.count)개 항목을 정리할까요?",
                message: lines.joined(separator: "\n"),
                confirmTitle: "정리 실행",
                destructive: true
            )
            guard approved else { return }

            // Step 3: confirm=true only after explicit approval.
            let result = try await apiClient.cleanupConfirm(baseURL: baseURL, targetIDs: targetIDs)
            let errorCount = result.results.reduce(0) { $0 + $1.errors.count }
            let freed = ByteDisplayFormatter.string(fromBytes: result.totalFreedBytes)
            if errorCount > 0 {
                showBanner(.error, "정리 부분 완료: \(result.totalDeletedFiles)개 파일 삭제 (\(freed) 확보), 오류 \(errorCount)건", autoDismissSeconds: 8)
            } else {
                showBanner(.success, "정리 완료: \(result.totalDeletedFiles)개 파일 삭제 · \(freed) 확보")
            }
            selectedCleanupIDs.removeAll()
            await loadCleanupPreview()
        } catch let error as APIClientError {
            handleActionError(error)
        } catch {
            showBanner(.error, "임시 파일 정리 오류: \(error.localizedDescription)")
        }
    }

    private func handleActionError(_ error: APIClientError) {
        if error.isOffline {
            markOffline(error)
        } else {
            showBanner(.error, error.localizedDescription)
        }
    }

    // MARK: - Deferred Confirmations

    /// Suspends until keyboard focus is back in Mac Control instead of pulling the app in front of
    /// whatever the user is typing in. Returns false (nothing executed) after `attentionTimeout`.
    private func waitForUserAttention(action: String) async -> Bool {
        if FocusGuard.ownsKeyboardFocus { return true }
        let notice = showBanner(.info, "\(action) 확인을 기다리는 중입니다. 이 창으로 돌아오면 확인창이 표시됩니다.", autoDismissSeconds: 0)
        let deadline = Date().addingTimeInterval(Self.attentionTimeout)
        while !FocusGuard.ownsKeyboardFocus {
            let remaining = deadline.timeIntervalSinceNow
            guard remaining > 0 else {
                showBanner(.info, "\(action) 확인 대기 시간이 지나 실행하지 않고 취소했습니다.", autoDismissSeconds: 0)
                return false
            }
            await suspendUntilAttention(timeout: remaining)
        }
        if banner?.id == notice.id { dismissBanner() }
        return true
    }

    private func suspendUntilAttention(timeout: TimeInterval) async {
        let id = UUID()
        let timeoutTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
            guard !Task.isCancelled else { return }
            self?.attentionWaiters.removeValue(forKey: id)?.resume()
        }
        await withCheckedContinuation { attentionWaiters[id] = $0 }
        timeoutTask.cancel()
    }

    private func resumeAttentionWaiters() {
        let waiters = attentionWaiters.values
        attentionWaiters.removeAll()
        waiters.forEach { $0.resume() }
    }

    // MARK: - Footer Actions

    func openWebDashboard() {
        guard let url = settings.baseURL else {
            showBanner(.error, "열 수 있는 대시보드 주소가 없습니다.")
            return
        }
        NSWorkspace.shared.open(url)
    }

    func quitApp() {
        NSApplication.shared.terminate(nil)
    }

    // MARK: - Banner Helper

    @discardableResult
    func showBanner(_ kind: FeedbackBanner.Kind, _ message: String, autoDismissSeconds: Double = 5.0) -> FeedbackBanner {
        bannerDismissTask?.cancel()
        let item = FeedbackBanner(kind: kind, message: message)
        banner = item

        if autoDismissSeconds > 0 {
            bannerDismissTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(autoDismissSeconds * 1_000_000_000))
                guard !Task.isCancelled else { return }
                if self?.banner?.id == item.id {
                    self?.banner = nil
                }
            }
        }
        return item
    }

    func dismissBanner() {
        bannerDismissTask?.cancel()
        if banner != nil { banner = nil }
    }
}

// MARK: - Generic Native Confirmation Alert

@MainActor
enum ConfirmAlertPresenter {
    static func confirm(title: String, message: String, confirmTitle: String, destructive: Bool = false) -> Bool {
        FocusGuard.activateForModalIfAllowed()
        let alert = NSAlert()
        alert.alertStyle = destructive ? .warning : .informational
        alert.messageText = title
        alert.informativeText = message
        let confirmButton = alert.addButton(withTitle: confirmTitle)
        if destructive {
            confirmButton.hasDestructiveAction = true
        }
        alert.addButton(withTitle: "취소")
        return alert.runModal() == .alertFirstButtonReturn
    }
}

// MARK: - Native NSAlert Presenter for Safe Eject Confirmation

@MainActor
enum EjectAlertPresenter {
    static func confirmEject(dryRun: EjectDryRunResponse) -> Bool {
        FocusGuard.activateForModalIfAllowed()

        let alert = NSAlert()
        let hasWine = !dryRun.wineProcessesToStop.isEmpty
        let hasOther = !dryRun.otherBlockingProcesses.isEmpty

        alert.alertStyle = (hasWine || hasOther) ? .warning : .informational
        alert.messageText = "'\(dryRun.volume.name)' 안전 추출 확인"

        var lines: [String] = []
        lines.append("경로: \(dryRun.volume.path)")
        lines.append("")

        if hasWine {
            lines.append("실행 중인 Wine 프로세스 \(dryRun.wineProcessesToStop.count)개가 감지되었습니다. 추출을 진행하면 아래 프로세스를 먼저 종료합니다:")
            for proc in dryRun.wineProcessesToStop.prefix(8) {
                lines.append("• \(proc.name) (PID \(proc.pid))")
            }
            if dryRun.wineProcessesToStop.count > 8 {
                lines.append("• 외 \(dryRun.wineProcessesToStop.count - 8)개 프로세스")
            }
        } else {
            lines.append("이 볼륨을 사용 중인 Wine 프로세스가 없습니다.")
        }

        if hasOther {
            lines.append("")
            lines.append("주의: 기타 점유 프로세스 \(dryRun.otherBlockingProcesses.count)개가 감지되었습니다 (자동 종료되지 않음):")
            for proc in dryRun.otherBlockingProcesses.prefix(5) {
                lines.append("• \(proc.name) (PID \(proc.pid))")
            }
            if dryRun.otherBlockingProcesses.count > 5 {
                lines.append("• 외 \(dryRun.otherBlockingProcesses.count - 5)개")
            }
        }

        lines.append("")
        lines.append("계속해서 안전 추출을 실행할까요?")

        alert.informativeText = lines.joined(separator: "\n")
        alert.addButton(withTitle: hasWine ? "Wine 종료 후 추출" : "안전 추출")
        alert.addButton(withTitle: "취소")

        return alert.runModal() == .alertFirstButtonReturn
    }
}
