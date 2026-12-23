import SwiftUI

struct SystemPageView: View {
    @ObservedObject var store: AppStore

    var body: some View {
        DetailPage {
            if let system = store.systemAIOverview?.system {
                hostCard(system)
                memoryCard(system.memory)
                cpuCard(system.cpu)
            } else {
                LoadingPlaceholder(text: "시스템 리소스를 불러오는 중...")
            }
        }
    }

    private func hostCard(_ system: SystemResourcesInfo) -> some View {
        HStack(spacing: 12) {
            Image(systemName: MacHardwareSymbol.current.online)
                .font(.largeTitle)
                .foregroundColor(.accentColor)
            VStack(alignment: .leading, spacing: 2) {
                Text(system.hostname)
                    .font(.headline)
                Text("\(system.cpu.chip) · \(system.cpu.cores)코어 · RAM \(ByteDisplayFormatter.string(fromBytes: system.memory.totalBytes))")
                    .font(.callout)
                    .foregroundColor(.secondary)
            }
            Spacer()
            VStack(alignment: .trailing, spacing: 2) {
                Text("업타임")
                    .font(.caption)
                    .foregroundColor(.secondary)
                Text(system.uptimeHuman)
                    .font(.callout.monospacedDigit().weight(.semibold))
            }
        }
        .cardStyle(padding: 14)
    }

    private func memoryCard(_ mem: MemoryInfo) -> some View {
        let pressure = MemoryPressureStyle.style(mem.pressureLevel)
        let breakdown: [(String, Int64, Color)] = [
            ("앱 사용 (Active)", mem.breakdownBytes.active, .accentColor),
            ("고정 (Wired)", mem.breakdownBytes.wired, .orange),
            ("압축 (Compressed)", mem.breakdownBytes.compressed, .purple),
            ("비활성 (Inactive)", mem.breakdownBytes.inactive, .gray),
            ("여유 (Free)", mem.breakdownBytes.free, .green),
        ]
        let total = max(Double(mem.totalBytes), 1)

        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("메모리 (RAM)", systemImage: "memorychip")
                    .font(.headline)
                Spacer()
                TagBadge(text: "메모리 압박: \(pressure.label)", color: pressure.color)
            }

            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(ByteDisplayFormatter.percentString(mem.usedPercent))
                    .font(.system(size: 34, weight: .semibold).monospacedDigit())
                    .foregroundColor(pressure.isCritical ? .red : .primary)
                Text("\(ByteDisplayFormatter.string(fromBytes: mem.usedBytes)) 사용 / \(ByteDisplayFormatter.string(fromBytes: mem.totalBytes))")
                    .foregroundColor(.secondary)
            }

            // Stacked breakdown bar
            GeometryReader { geo in
                HStack(spacing: 1) {
                    ForEach(breakdown, id: \.0) { item in
                        Rectangle()
                            .fill(item.2)
                            .frame(width: max(0, geo.size.width * CGFloat(Double(item.1) / total) - 1))
                    }
                }
                .clipShape(Capsule())
            }
            .frame(height: 10)

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 170), spacing: 8)], alignment: .leading, spacing: 6) {
                ForEach(breakdown, id: \.0) { item in
                    HStack(spacing: 6) {
                        Circle().fill(item.2).frame(width: 8, height: 8)
                        Text(item.0)
                            .font(.caption)
                        Spacer()
                        Text(ByteDisplayFormatter.string(fromBytes: item.1))
                            .font(.caption.monospacedDigit())
                            .foregroundColor(.secondary)
                    }
                }
            }

            Divider()
            HStack {
                Text("최근 사용률 추이")
                    .font(.caption.weight(.medium))
                    .foregroundColor(.secondary)
                Spacer()
                Text("최근 \(store.history.capacity)개 샘플 · 새로고침 주기마다 기록")
                    .font(.caption2)
                    .foregroundColor(.secondary)
            }
            HistorySparklineView(history: store.history, metric: .memory, color: pressure.barColor)
                .frame(height: 60)
        }
        .cardStyle(padding: 14)
    }

    private func cpuCard(_ cpu: CPUInfo) -> some View {
        let cores = max(Double(cpu.cores), 1)
        let loads: [(String, Double)] = [("1분", cpu.loadAvg.oneMin), ("5분", cpu.loadAvg.fiveMin), ("15분", cpu.loadAvg.fifteenMin)]

        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("CPU", systemImage: "cpu")
                    .font(.headline)
                Spacer()
                Text("\(cpu.chip) · \(cpu.cores)코어")
                    .font(.callout)
                    .foregroundColor(.secondary)
            }

            HStack(spacing: 12) {
                ForEach(loads, id: \.0) { item in
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Load Avg \(item.0)")
                            .font(.caption)
                            .foregroundColor(.secondary)
                        Text(String(format: "%.2f", item.1))
                            .font(.title3.monospacedDigit().weight(.semibold))
                        CapacityProgressBar(usedPercent: item.1 / cores * 100)
                        Text("코어 대비 \(Int((item.1 / cores * 100).rounded()))%")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .cardStyle()
                }
            }

            Divider()
            Text("1분 Load Avg 추이")
                .font(.caption.weight(.medium))
                .foregroundColor(.secondary)
            HistorySparklineView(history: store.history, metric: .load, cores: cores)
                .frame(height: 60)
        }
        .cardStyle(padding: 14)
    }
}
