import Darwin
import Foundation

/// Live local CPU & memory sampler used by the menu bar popover.
/// Uses Mach `host_processor_info(PROCESSOR_CPU_LOAD_INFO)` tick deltas for RunCat-style CPU %.
/// Polling is active only while the popover is visible, keeping idle CPU and memory overhead at zero.
@MainActor
final class CPUMonitor: ObservableObject {
    struct CPUSnapshot: Equatable {
        let totalPercent: Double
        let userPercent: Double
        let systemPercent: Double
        let coreCount: Int
    }

    struct LocalMemorySnapshot: Equatable {
        let totalBytes: Int64
        let usedBytes: Int64
        let freeBytes: Int64
        let usedPercent: Double
        let pressureLevel: String
    }

    private struct CoreTicks: Equatable {
        let user: UInt32
        let system: UInt32
        let idle: UInt32
        let nice: UInt32
    }

    @Published private(set) var cpuSnapshot: CPUSnapshot?
    @Published private(set) var localMemory: LocalMemorySnapshot?

    /// Shared recent tick cache so reopening the popover within a short window renders an immediate delta.
    private static var lastObserved: (cores: [CoreTicks], at: Date)?

    private static let initialDeltaDelayNs: UInt64 = 300_000_000   // 0.3s quick first reading
    private static let activePollIntervalNs: UInt64 = 1_500_000_000 // 1.5s while popover is open
    private static let warmCacheMaxAge: TimeInterval = 30
    private static let warmCacheMinAge: TimeInterval = 0.15

    private var previousCores: [CoreTicks]?
    private var pollingTask: Task<Void, Never>?
    private var isRunning = false

    deinit {
        pollingTask?.cancel()
    }

    static func isLocalHost(_ rawHost: String) -> Bool {
        let normalized = rawHost.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return normalized == "127.0.0.1"
            || normalized == "localhost"
            || normalized == "::1"
            || normalized == "[::1]"
            || normalized == "0.0.0.0"
    }

    func setActive(_ active: Bool) {
        if active {
            start()
        } else {
            stop()
            cpuSnapshot = nil
            localMemory = nil
        }
    }

    func start() {
        guard !isRunning else { return }
        isRunning = true

        refreshLocalMemory()

        let now = Date()
        if let current = Self.readCoreTicks() {
            if let cached = Self.lastObserved {
                let elapsed = now.timeIntervalSince(cached.at)
                if elapsed >= Self.warmCacheMinAge && elapsed <= Self.warmCacheMaxAge,
                   let delta = Self.computeSnapshot(previous: cached.cores, current: current) {
                    cpuSnapshot = delta
                }
            }
            previousCores = current
            Self.lastObserved = (current, now)
        }

        let needsImmediateDelta = (cpuSnapshot == nil)
        pollingTask?.cancel()
        pollingTask = Task { [weak self] in
            if needsImmediateDelta {
                try? await Task.sleep(nanoseconds: Self.initialDeltaDelayNs)
                guard !Task.isCancelled else { return }
                self?.sampleOnce()
            }

            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: Self.activePollIntervalNs)
                guard !Task.isCancelled else { return }
                self?.sampleOnce()
            }
        }
    }

    func stop() {
        isRunning = false
        pollingTask?.cancel()
        pollingTask = nil
    }

    private func sampleOnce() {
        refreshLocalMemory()

        guard let current = Self.readCoreTicks() else { return }
        let now = Date()
        if let prev = previousCores,
           let next = Self.computeSnapshot(previous: prev, current: current),
           next != cpuSnapshot {
            cpuSnapshot = next
        }
        previousCores = current
        Self.lastObserved = (current, now)
    }

    private func refreshLocalMemory() {
        if let mem = Self.readLocalMemory(), mem != localMemory {
            localMemory = mem
        }
    }

    // MARK: - Mach host_processor_info (CPU)

    private static func readCoreTicks() -> [CoreTicks]? {
        var numCPUs: natural_t = 0
        var cpuInfo: processor_info_array_t?
        var numCPUInfo: mach_msg_type_number_t = 0

        let host = mach_host_self()
        let result = host_processor_info(
            host,
            PROCESSOR_CPU_LOAD_INFO,
            &numCPUs,
            &cpuInfo,
            &numCPUInfo
        )
        mach_port_deallocate(mach_task_self_, host)

        guard result == KERN_SUCCESS, let info = cpuInfo else {
            return nil
        }
        defer {
            let byteSize = vm_size_t(numCPUInfo) * vm_size_t(MemoryLayout<integer_t>.stride)
            vm_deallocate(mach_task_self_, vm_address_t(bitPattern: info), byteSize)
        }

        let cpuCount = Int(numCPUs)
        let stateCount = Int(CPU_STATE_MAX)
        guard cpuCount > 0, Int(numCPUInfo) >= cpuCount * stateCount else {
            return nil
        }

        var cores: [CoreTicks] = []
        cores.reserveCapacity(cpuCount)
        for index in 0..<cpuCount {
            let base = index * stateCount
            let user = UInt32(bitPattern: info[base + Int(CPU_STATE_USER)])
            let system = UInt32(bitPattern: info[base + Int(CPU_STATE_SYSTEM)])
            let idle = UInt32(bitPattern: info[base + Int(CPU_STATE_IDLE)])
            let nice = UInt32(bitPattern: info[base + Int(CPU_STATE_NICE)])
            cores.append(CoreTicks(user: user, system: system, idle: idle, nice: nice))
        }
        return cores
    }

    private static func computeSnapshot(previous: [CoreTicks], current: [CoreTicks]) -> CPUSnapshot? {
        guard previous.count == current.count, !current.isEmpty else { return nil }

        var userDelta: UInt64 = 0
        var systemDelta: UInt64 = 0
        var idleDelta: UInt64 = 0

        for idx in 0..<current.count {
            let prev = previous[idx]
            let curr = current[idx]
            userDelta &+= UInt64(curr.user &- prev.user) &+ UInt64(curr.nice &- prev.nice)
            systemDelta &+= UInt64(curr.system &- prev.system)
            idleDelta &+= UInt64(curr.idle &- prev.idle)
        }

        let totalDelta = userDelta &+ systemDelta &+ idleDelta
        guard totalDelta > 0 else { return nil }

        let totalDouble = Double(totalDelta)
        let userPct = min(max(Double(userDelta) / totalDouble * 100.0, 0), 100)
        let systemPct = min(max(Double(systemDelta) / totalDouble * 100.0, 0), 100)
        let totalPct = min(max(userPct + systemPct, 0), 100)

        return CPUSnapshot(
            totalPercent: (totalPct * 10).rounded() / 10,
            userPercent: (userPct * 10).rounded() / 10,
            systemPercent: (systemPct * 10).rounded() / 10,
            coreCount: current.count
        )
    }

    // MARK: - Mach vm_statistics64 (Local Memory Fallback)

    private static let totalMemoryBytes: UInt64 = {
        var size: UInt64 = 0
        var len = MemoryLayout<UInt64>.size
        guard sysctlbyname("hw.memsize", &size, &len, nil, 0) == 0 else { return 0 }
        return size
    }()

    private static let pageSizeBytes: UInt64 = {
        let size = getpagesize()
        return size > 0 ? UInt64(size) : 16384
    }()

    private static func readLocalMemory() -> LocalMemorySnapshot? {
        let total = totalMemoryBytes
        guard total > 0 else { return nil }

        var stats = vm_statistics64()
        var count = mach_msg_type_number_t(MemoryLayout<vm_statistics64_data_t>.stride / MemoryLayout<integer_t>.stride)
        let host = mach_host_self()
        let result = withUnsafeMutablePointer(to: &stats) { ptr in
            ptr.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { intPtr in
                host_statistics64(host, HOST_VM_INFO64, intPtr, &count)
            }
        }
        mach_port_deallocate(mach_task_self_, host)
        guard result == KERN_SUCCESS else { return nil }

        let anonymous = UInt64(stats.internal_page_count)
        let purgeable = UInt64(stats.purgeable_count)
        let appPages = anonymous > purgeable ? anonymous - purgeable : 0
        let usedPages = appPages + UInt64(stats.wire_count) + UInt64(stats.compressor_page_count)
        let usedBytes = min(total, usedPages * pageSizeBytes)
        let freeBytes = total > usedBytes ? total - usedBytes : 0
        let usedPercent = (Double(usedBytes) / Double(total) * 1000).rounded() / 10

        var pressureRaw: Int32 = 0
        var pressureLen = MemoryLayout<Int32>.size
        let pressureLevel: String
        if sysctlbyname("kern.memorystatus_vm_pressure_level", &pressureRaw, &pressureLen, nil, 0) == 0 {
            switch pressureRaw {
            case 4: pressureLevel = "critical"
            case 2: pressureLevel = "warn"
            case 1: pressureLevel = "normal"
            default:
                pressureLevel = usedPercent >= 90 ? "critical" : (usedPercent >= 75 ? "warn" : "normal")
            }
        } else {
            pressureLevel = usedPercent >= 90 ? "critical" : (usedPercent >= 75 ? "warn" : "normal")
        }

        return LocalMemorySnapshot(
            totalBytes: Int64(min(total, UInt64(Int64.max))),
            usedBytes: Int64(min(usedBytes, UInt64(Int64.max))),
            freeBytes: Int64(min(freeBytes, UInt64(Int64.max))),
            usedPercent: usedPercent,
            pressureLevel: pressureLevel
        )
    }
}
