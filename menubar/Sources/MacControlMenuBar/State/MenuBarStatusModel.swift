import Darwin
import Foundation

/// Lightweight state observed only by the menu bar label.
/// Kept separate from `AppStore` so polling updates to large snapshots never re-evaluate the label,
/// and every property is assigned only when its value actually changes.
@MainActor
final class MenuBarStatusModel: ObservableObject {
    @Published private(set) var symbolName: String = MacHardwareSymbol.current.connecting
    @Published private(set) var isConnecting: Bool = true
    @Published private(set) var isOffline: Bool = false
    @Published private(set) var metricText: String?
    @Published private(set) var runningCount: Int = 0

    func update(symbolName: String, isConnecting: Bool, isOffline: Bool, metricText: String?, runningCount: Int) {
        if self.symbolName != symbolName { self.symbolName = symbolName }
        if self.isConnecting != isConnecting { self.isConnecting = isConnecting }
        if self.isOffline != isOffline { self.isOffline = isOffline }
        if self.metricText != metricText { self.metricText = metricText }
        if self.runningCount != runningCount { self.runningCount = runningCount }
    }
}

/// In-process RAM / CPU load sampler (no fork, no backend round-trip) used for the menu bar label.
/// Memory "used" matches backend `parse_vm_stat`: (anonymous - purgeable) + wired + compressed.
enum LocalSystemSampler {
    struct Sample: Equatable {
        let memoryUsedPercent: Double
        let loadAverage1m: Double
    }

    private static let totalMemoryBytes: UInt64 = {
        var size: UInt64 = 0
        var len = MemoryLayout<UInt64>.size
        if sysctlbyname("hw.memsize", &size, &len, nil, 0) != 0 {
            return 0
        }
        return size
    }()

    /// `getpagesize()` avoids acquiring (and leaking) an extra `mach_host_self()` send right.
    private static let pageSizeBytes: UInt64 = {
        let size = getpagesize()
        return size > 0 ? UInt64(size) : 16384
    }()

    static func sample() -> Sample? {
        guard let memPercent = memoryUsedPercent() else { return nil }
        var loads = [Double](repeating: 0, count: 3)
        let loadCount = getloadavg(&loads, 3)
        return Sample(memoryUsedPercent: memPercent, loadAverage1m: loadCount > 0 ? loads[0] : 0)
    }

    private static func memoryUsedPercent() -> Double? {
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
        return (Double(usedBytes) / Double(total) * 1000).rounded() / 10
    }
}

/// Strict ring-buffer sparkline history, separate from `AppStore` so samples taken while every UI is
/// hidden do not publish at all (`publish: false` buffers silently; `flush()` publishes once on open).
@MainActor
final class MetricHistoryModel: ObservableObject {
    @Published private(set) var memory: [Double] = []
    @Published private(set) var load: [Double] = []

    let capacity: Int
    private var memoryBuffer: [Double] = []
    private var loadBuffer: [Double] = []
    private var isDirty = false

    init(capacity: Int) {
        self.capacity = capacity
        memoryBuffer.reserveCapacity(capacity + 1)
        loadBuffer.reserveCapacity(capacity + 1)
    }

    func append(memory value: Double, load loadValue: Double, publish: Bool) {
        memoryBuffer.append(value)
        loadBuffer.append(loadValue)
        if memoryBuffer.count > capacity { memoryBuffer.removeFirst(memoryBuffer.count - capacity) }
        if loadBuffer.count > capacity { loadBuffer.removeFirst(loadBuffer.count - capacity) }
        isDirty = true
        if publish { flush() }
    }

    func flush() {
        guard isDirty else { return }
        isDirty = false
        memory = memoryBuffer
        load = loadBuffer
    }
}
