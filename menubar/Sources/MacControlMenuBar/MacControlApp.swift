import AppKit
import SwiftUI

@MainActor
final class MacControlAppDelegate: NSObject, NSApplicationDelegate {
    let store: AppStore
    private let detailWindow: DetailWindowController

    override init() {
        let store = AppStore()
        self.store = store
        self.detailWindow = DetailWindowController(store: store)
        super.init()
        store.openDetailHandler = { [weak self] section in
            self?.detailWindow.show(section: section)
        }
    }

    /// Login/LaunchAgent launches pass `--background` so no window pops up at login.
    private var launchedInBackground: Bool {
        let args = ProcessInfo.processInfo.arguments
        return args.contains("--background")
            || ["MACCONTROL_BACKGROUND", "MINICONTROL_BACKGROUND"].contains {
                ProcessInfo.processInfo.environment[$0] == "1"
            }
    }

    /// Optional `--section <overview|apps|volumes|cleanup|system|localAI|settings>` launch argument.
    private var initialSection: DetailSection {
        let args = ProcessInfo.processInfo.arguments
        if let idx = args.firstIndex(of: "--section"), idx + 1 < args.count,
           let section = DetailSection(rawValue: args[idx + 1]) {
            return section
        }
        return .overview
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Menu bar agent behavior (no Dock icon) until the detail window is shown.
        // LSUIElement already starts the app this way; the check avoids a redundant policy transition.
        if NSApplication.shared.activationPolicy() != .accessory {
            NSApplication.shared.setActivationPolicy(.accessory)
        }

        if !launchedInBackground {
            // Launched directly by the user (Finder / Launchpad / `open`): show the native window
            // so the launch has visible feedback instead of only a menu bar icon.
            let section = initialSection
            DispatchQueue.main.async { [weak self] in
                self?.store.openDetail(section)
            }
        }
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        detailWindow.appDidBecomeActive()
    }

    /// Clicking /Applications/MacControl.app (or its Dock icon) while already running.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        detailWindow.show(section: nil)
        return false
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }
}

@main
struct MacControlMenuBarApp: App {
    @NSApplicationDelegateAdaptor(MacControlAppDelegate.self) private var appDelegate

    var body: some Scene {
        MenuBarExtra {
            MenuBarContentView(store: appDelegate.store)
        } label: {
            MenuBarLabelView(status: appDelegate.store.statusModel)
        }
        .menuBarExtraStyle(.window)
    }
}

/// RunCat-style status item label: icon + live metric (RAM % or CPU load) + running game count.
/// Observes only `MenuBarStatusModel`, so polling updates to large snapshots never re-render the label.
struct MenuBarLabelView: View {
    @ObservedObject var status: MenuBarStatusModel

    var body: some View {
        HStack(spacing: 3) {
            Image(systemName: status.symbolName)
                .symbolRenderingMode(.hierarchical)
            if let metric = status.metricText {
                Text(metric)
                    .font(.caption.monospacedDigit())
            }
            if status.runningCount > 0 {
                Text("▶\(status.runningCount)")
                    .font(.caption2.monospacedDigit().weight(.semibold))
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityText)
    }

    /// VoiceOver summary, e.g. "Mac Control, 메모리 62%, 실행 중 게임 1개" / "Mac Control, 연결 끊김".
    private var accessibilityText: String {
        var parts = ["Mac Control"]
        if status.isOffline {
            parts.append("코어 서버 연결 끊김")
        } else if status.isConnecting {
            parts.append("연결 중")
        }
        if let metric = status.metricText {
            parts.append(metric.hasSuffix("%") ? "메모리 \(metric)" : "CPU 부하 \(metric)")
        }
        if status.runningCount > 0 {
            parts.append("실행 중 게임 \(status.runningCount)개")
        }
        return parts.joined(separator: ", ")
    }
}

// MARK: - Native Detail Window (AppKit-managed so it can be opened from the app delegate)

@MainActor
final class DetailWindowController: NSObject, NSWindowDelegate {
    private let store: AppStore
    private var window: NSWindow?
    /// The window closed while another app was in use, so dropping the Dock icon had to wait.
    private var needsAccessoryPolicy = false

    init(store: AppStore) {
        self.store = store
        super.init()
    }

    /// Only called for explicit user actions (popover row, Dock/Finder reopen, direct launch):
    /// the one place that may raise the activation policy and take focus.
    func show(section: DetailSection?) {
        needsAccessoryPolicy = false
        if let section, store.detailSection != section {
            store.detailSection = section
        }

        let window = self.window ?? makeWindow()
        self.window = window
        // Safety net: if a close/reopen raced with the deferred release below, rebuild the content.
        if window.contentViewController == nil {
            window.contentViewController = NSHostingController(rootView: DetailRootView(store: store))
            window.delegate = self
        }

        // Become a regular app while the window is open so it gets focus, Cmd-Tab and a Dock icon.
        if NSApplication.shared.activationPolicy() != .regular {
            NSApplication.shared.setActivationPolicy(.regular)
        }
        if window.isMiniaturized {
            window.deminiaturize(nil)
        }
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate(ignoringOtherApps: true)
        store.setDetailWindowVisible(true)
    }

    private func makeWindow() -> NSWindow {
        let hosting = NSHostingController(rootView: DetailRootView(store: store))
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 920, height: 640),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.contentViewController = hosting
        window.title = "Mac Control"
        window.titlebarAppearsTransparent = false
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 760, height: 520)
        window.setContentSize(NSSize(width: 920, height: 640))
        window.delegate = self
        if !window.setFrameUsingName("MacControlDetailWindow") {
            window.center()
        }
        window.setFrameAutosaveName("MacControlDetailWindow")
        return window
    }

    func windowWillClose(_ notification: Notification) {
        store.setDetailWindowVisible(false)
        // Release the whole SwiftUI hierarchy (view graph, layers, images) instead of keeping a hidden
        // window around; it is rebuilt on the next show() and the frame is restored via autosave.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            // Skip if show() reopened the same window within this run-loop turn (e.g. Dock re-click),
            // otherwise the visible window would be emptied.
            if let closing = notification.object as? NSWindow, closing === self.window, !closing.isVisible {
                closing.contentViewController = nil
                closing.delegate = nil
                self.window = nil
            }
            // Back to a pure menu bar agent (no Dock icon) once the window is closed.
            self.needsAccessoryPolicy = self.window == nil
            self.applyAccessoryPolicyIfSafe()
        }
    }

    /// Changing the policy makes the window server re-evaluate the active app, which can interrupt
    /// typing (and IME composition) elsewhere. So it only happens while this app itself is active;
    /// otherwise the Dock icon stays until the user next activates Mac Control.
    private func applyAccessoryPolicyIfSafe() {
        let app = NSApplication.shared
        guard needsAccessoryPolicy, window == nil, app.isActive,
              app.modalWindow == nil, !store.isPopoverVisible else { return }
        needsAccessoryPolicy = false
        if app.activationPolicy() != .accessory {
            app.setActivationPolicy(.accessory)
        }
    }

    func appDidBecomeActive() {
        guard needsAccessoryPolicy else { return }
        // A Dock click activates first and then asks to reopen: let `show()` win before demoting.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            self?.applyAccessoryPolicyIfSafe()
        }
    }

    func windowDidBecomeKey(_ notification: Notification) {
        store.setAppActive(NSApplication.shared.isActive)
    }

    func windowDidMiniaturize(_ notification: Notification) {
        store.setDetailWindowVisible(false)
    }

    func windowDidDeminiaturize(_ notification: Notification) {
        store.setDetailWindowVisible(true)
    }
}
