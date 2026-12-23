import SwiftUI

struct OverviewPageView: View {
    @ObservedObject var store: AppStore

    private let columns = [GridItem(.adaptive(minimum: 220), spacing: 12)]

    var body: some View {
        DetailPage {
            if store.overview == nil && store.systemAIOverview == nil {
                if case .connecting = store.connectionState {
                    LoadingPlaceholder(text: "코어 서버에 연결하는 중...")
                } else {
                    LoadingPlaceholder(text: "상태를 불러오는 중...")
                }
            }

            LazyVGrid(columns: columns, alignment: .leading, spacing: 12) {
                if let ai = store.systemAIOverview {
                    let mem = ai.system.memory
                    let pressure = MemoryPressureStyle.style(mem.pressureLevel)
                    tile(.system, title: "메모리", value: ByteDisplayFormatter.percentString(mem.usedPercent),
                         subtitle: "\(ByteDisplayFormatter.string(fromBytes: mem.usedBytes)) / \(ByteDisplayFormatter.string(fromBytes: mem.totalBytes)) · 압박 \(pressure.label)",
                         color: pressure.color) {
                        HistorySparklineView(history: store.history, metric: .memory, color: pressure.barColor)
                            .frame(height: 28)
                    }
                    tile(.system, title: "CPU 부하 (1분)", value: String(format: "%.2f", ai.system.cpu.loadAvg.oneMin),
                         subtitle: "\(ai.system.cpu.chip) · \(ai.system.cpu.cores)코어", color: .accentColor) {
                        HistorySparklineView(history: store.history, metric: .load, cores: Double(ai.system.cpu.cores))
                            .frame(height: 28)
                    }
                    tile(.localAI, title: "로컬 AI", value: ai.lms.installed ? (ai.lms.server.running ? "ON" : "OFF") : "미설치",
                         subtitle: "로드 \(ai.lms.loadedModels.count) / 설치 \(ai.lms.installedModels.count) 모델",
                         color: ai.lms.server.running ? .green : .secondary) { EmptyView() }
                }

                if let overview = store.overview {
                    let summary = overview.summary
                    tile(.apps, title: "앱", value: "\(summary.installedApps)/\(summary.totalApps)",
                         subtitle: summary.runningProcesses > 0 ? "실행 중 프로세스 \(summary.runningProcesses)개" : "실행 중인 게임 없음",
                         color: summary.runningProcesses > 0 ? .green : .accentColor) { EmptyView() }
                    tile(.volumes, title: "볼륨", value: "\(summary.mountedVolumes)/\(summary.totalVolumes)",
                         subtitle: "연결됨 · 게임 데이터 \(ByteDisplayFormatter.string(fromBytes: summary.totalGameDataBytes))",
                         color: .accentColor) { EmptyView() }
                    tile(.cleanup, title: "임시 파일 정리", value: store.cleanupPreview.map { ByteDisplayFormatter.string(fromBytes: $0.totalSizeBytes) } ?? "—",
                         subtitle: store.cleanupPreview.map { "정리 가능 \($0.totalFiles)개 파일" } ?? "미리보기로 정리 가능 용량 확인",
                         color: .orange) { EmptyView() }
                }
            }

            if let overview = store.overview, !overview.volumes.isEmpty {
                SectionHeaderRow(title: "저장 공간")
                VStack(spacing: 8) {
                    ForEach(overview.volumes) { volume in
                        Button {
                            store.openDetail(.volumes)
                        } label: {
                            HStack(spacing: 10) {
                                Image(systemName: volume.ejectable ? "sdcard.fill" : "internaldrive.fill")
                                    .foregroundColor(volume.mounted ? .accentColor : .secondary)
                                    .frame(width: 18)
                                Text(volume.name)
                                    .font(.callout.weight(.medium))
                                    .frame(width: 140, alignment: .leading)
                                    .lineLimit(1)
                                if volume.mounted, let used = volume.usedPercent {
                                    CapacityProgressBar(usedPercent: used)
                                    Text("여유 \(ByteDisplayFormatter.string(fromBytes: volume.freeBytes))")
                                        .font(.caption.monospacedDigit())
                                        .foregroundColor(.secondary)
                                        .frame(width: 110, alignment: .trailing)
                                } else {
                                    Text("연결되지 않음")
                                        .font(.caption)
                                        .foregroundColor(.secondary)
                                    Spacer()
                                }
                            }
                            .contentShape(Rectangle())
                            .cardStyle()
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    private func tile<Accessory: View>(
        _ section: DetailSection,
        title: String,
        value: String,
        subtitle: String,
        color: Color,
        @ViewBuilder accessory: () -> Accessory
    ) -> some View {
        Button {
            store.openDetail(section)
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label(title, systemImage: section.symbolName)
                        .font(.caption.weight(.semibold))
                        .foregroundColor(.secondary)
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                }
                Text(value)
                    .font(.title2.weight(.semibold).monospacedDigit())
                    .foregroundColor(color)
                Text(subtitle)
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .lineLimit(2)
                accessory()
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            .cardStyle(padding: 12)
        }
        .buttonStyle(.plain)
    }
}
