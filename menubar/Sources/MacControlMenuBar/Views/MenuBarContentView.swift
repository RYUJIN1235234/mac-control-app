import SwiftUI

private enum PopoverLayout {
    static let width: CGFloat = 280
    static let initialHeight: CGFloat = 196
    static let volumeNameWidth: CGFloat = 82
    static let volumeValueWidth: CGFloat = 84
    static let barHeight: CGFloat = 5
    static let maxStorageScrollHeight: CGFloat = 156
    static let storageScrollThreshold: Int = 6
}

/// Popover root. It deliberately does NOT observe `AppStore`, so store updates while the popover is
/// hidden never re-evaluate it, and it swaps the whole summary subtree for a same-sized placeholder
/// while hidden so its view graph, layers and images are released (MenuBarExtra keeps its window).
struct MenuBarContentView: View {
    let store: AppStore

    @State private var isShown = true
    @State private var lastHeight: CGFloat = PopoverLayout.initialHeight

    var body: some View {
        Group {
            if isShown {
                PopoverSummaryView(store: store)
                    .background(
                        GeometryReader { geo in
                            Color.clear
                                .onAppear { lastHeight = geo.size.height }
                                .onChange(of: geo.size.height) { _, newHeight in lastHeight = newHeight }
                        }
                    )
            } else {
                // Keeps the panel size stable so reopening does not visibly resize before content returns.
                Color.clear.frame(width: PopoverLayout.width, height: lastHeight)
            }
        }
        // Window occlusion is the reliable open/close signal for the MenuBarExtra panel;
        // onAppear/onDisappear are kept as a fallback.
        .background(WindowVisibilityReader { visible in setVisible(visible) })
        .onAppear { setVisible(true) }
        .onDisappear { setVisible(false) }
    }

    private func setVisible(_ visible: Bool) {
        if isShown != visible { isShown = visible }
        // Visibility-aware polling: on open refreshes once (unless data is seconds old) and uses the active cadence.
        store.setPopoverVisible(visible)
    }
}

/// Slim native macOS popover: Header (title + Menu) -> CPU -> Memory -> Storage (1 line per volume).
struct PopoverSummaryView: View {
    @ObservedObject var store: AppStore
    @StateObject private var cpuMonitor = CPUMonitor()

    private var isLocalHost: Bool {
        CPUMonitor.isLocalHost(store.settings.host)
    }

    var body: some View {
        VStack(spacing: 0) {
            headerBar

            Divider()

            VStack(spacing: 0) {
                cpuSection
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)

                insetDivider

                memorySection
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)

                insetDivider

                storageSection
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
            }
            .padding(.bottom, 2)
        }
        .frame(width: PopoverLayout.width)
        .onAppear {
            cpuMonitor.setActive(isLocalHost)
        }
        .onChange(of: store.settings.host) { _, newHost in
            cpuMonitor.setActive(CPUMonitor.isLocalHost(newHost))
        }
        .onDisappear {
            cpuMonitor.stop()
        }
    }

    private var insetDivider: some View {
        Divider()
            .padding(.horizontal, 14)
    }

    // MARK: - Header

    private var headerBar: some View {
        HStack(spacing: 6) {
            Text("Mac Control")
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundColor(.primary)

            Spacer()

            Menu {
                Button {
                    store.openDetail(store.detailSection)
                } label: {
                    Label("세부 창 열기", systemImage: "macwindow")
                }

                Button {
                    store.openDetail(.settings)
                } label: {
                    Label("설정…", systemImage: "gearshape")
                }

                Divider()

                Button {
                    Task { await store.manualRefresh(refreshSizes: true) }
                } label: {
                    Label(store.isRefreshing ? "새로고침 중…" : "새로고침", systemImage: "arrow.clockwise")
                }
                .disabled(store.isRefreshing)

                Divider()

                Button {
                    store.quitApp()
                } label: {
                    Label("Mac Control 종료", systemImage: "power")
                }
            } label: {
                Image(systemName: "ellipsis.circle")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundColor(.secondary)
                    .frame(width: 22, height: 22)
                    .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("메뉴")
            .accessibilityLabel("Mac Control 메뉴")
        }
        .padding(.leading, 14)
        .padding(.trailing, 10)
        .padding(.vertical, 7)
    }

    // MARK: - 1. CPU

    @ViewBuilder
    private var cpuSection: some View {
        let backendCPU = store.systemAIOverview?.system.cpu
        let liveSnapshot = isLocalHost ? cpuMonitor.cpuSnapshot : nil

        let percent: Double? = {
            if let liveSnapshot {
                return liveSnapshot.totalPercent
            }
            if let backendCPU, backendCPU.cores > 0 {
                return min(max(backendCPU.loadAvg.oneMin / Double(backendCPU.cores) * 100.0, 0), 100)
            }
            return nil
        }()

        let displayPercent = percent ?? 0
        let barColor: Color = percent == nil ? .secondary : CPULoadStyle.style(displayPercent).color
        let valueText = percent.map { ByteDisplayFormatter.percentString($0) } ?? "--%"

        PopoverHoverRow(action: { store.openDetail(.system) }) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Image(systemName: "cpu")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundColor(percent == nil ? .secondary : barColor)
                        .frame(width: 14)

                    Text("CPU")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundColor(.primary)

                    Spacer()

                    Text(valueText)
                        .font(.system(size: 12, weight: .semibold).monospacedDigit())
                        .foregroundColor(percent == nil ? .secondary : .primary)
                }

                CapacityProgressBar(
                    usedPercent: displayPercent,
                    overrideColor: barColor,
                    height: PopoverLayout.barHeight
                )
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("CPU \(valueText)")
    }

    // MARK: - 2. Memory

    @ViewBuilder
    private var memorySection: some View {
        let memData: (used: Int64, total: Int64, percent: Double, pressure: String)? = {
            if let mem = store.systemAIOverview?.system.memory {
                return (mem.usedBytes, mem.totalBytes, mem.usedPercent, mem.pressureLevel)
            }
            if isLocalHost, let local = cpuMonitor.localMemory {
                return (local.usedBytes, local.totalBytes, local.usedPercent, local.pressureLevel)
            }
            return nil
        }()

        let displayPercent = memData?.percent ?? 0
        let barColor: Color = {
            guard let mem = memData else { return .secondary }
            let pressure = MemoryPressureStyle.style(mem.pressure)
            if mem.pressure.lowercased() == "critical" || mem.percent >= 90 {
                return .red
            }
            if mem.pressure.lowercased() == "warn" || mem.pressure.lowercased() == "warning" || mem.percent >= 75 {
                return .orange
            }
            return pressure.barColor
        }()
        let percentText = memData.map { ByteDisplayFormatter.integerPercentString($0.percent) } ?? "--%"
        let ratioText = memData.map {
            ByteDisplayFormatter.memoryRatioString(usedBytes: $0.used, totalBytes: $0.total)
        } ?? "--"

        PopoverHoverRow(action: { store.openDetail(.system) }) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 5) {
                    Image(systemName: "memorychip")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundColor(barColor)
                        .frame(width: 14)

                    Text("메모리")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundColor(.primary)

                    Text(percentText)
                        .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                        .foregroundColor(memData == nil ? .secondary : .primary)

                    Spacer(minLength: 4)

                    Text(ratioText)
                        .font(.system(size: 11).monospacedDigit())
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                }

                CapacityProgressBar(
                    usedPercent: displayPercent,
                    overrideColor: barColor,
                    height: PopoverLayout.barHeight
                )
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("메모리 \(percentText), \(ratioText)")
    }

    // MARK: - 3. Storage (1 line per volume)

    @ViewBuilder
    private var storageSection: some View {
        VStack(alignment: .leading, spacing: 3) {
            Button {
                store.openDetail(.volumes)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "internaldrive")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(.secondary)
                        .frame(width: 14)

                    Text("저장 공간")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundColor(.secondary)

                    Spacer()
                }
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            switch store.connectionState {
            case .offline(let reason):
                offlineNoticeRow(reason: reason)

            case .connecting where store.overview == nil:
                statusTextRow("연결 중…")

            default:
                if let volumes = store.overview?.volumes {
                    if volumes.isEmpty {
                        PopoverHoverRow(verticalPadding: 3, action: { store.openDetail(.volumes) }) {
                            HStack {
                                Text("등록된 볼륨 없음")
                                    .font(.system(size: 11))
                                    .foregroundColor(.secondary)
                                Spacer()
                            }
                        }
                    } else if volumes.count > PopoverLayout.storageScrollThreshold {
                        ScrollView {
                            storageVolumeRows(volumes)
                        }
                        .frame(maxHeight: PopoverLayout.maxStorageScrollHeight)
                    } else {
                        storageVolumeRows(volumes)
                    }
                } else if store.isModuleEnabled("game_storage") {
                    statusTextRow("불러오는 중…")
                } else {
                    statusTextRow("저장 공간 모듈 비활성")
                }
            }
        }
    }

    private func storageVolumeRows(_ volumes: [VolumeItem]) -> some View {
        VStack(spacing: 1) {
            ForEach(volumes) { volume in
                storageVolumeRow(volume)
            }
        }
    }

    @ViewBuilder
    private func storageVolumeRow(_ volume: VolumeItem) -> some View {
        if volume.mounted {
            let percent = volume.usedPercent ?? 0
            let ratioText = ByteDisplayFormatter.storageRatioString(
                usedBytes: volume.usedBytes,
                totalBytes: volume.totalBytes
            )
            let isCritical = percent >= 90

            PopoverHoverRow(verticalPadding: 4, action: { store.openDetail(.volumes) }) {
                HStack(spacing: 6) {
                    Text(volume.name)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundColor(.primary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .frame(width: PopoverLayout.volumeNameWidth, alignment: .leading)
                        .help(volume.name)

                    CapacityProgressBar(
                        usedPercent: percent,
                        height: PopoverLayout.barHeight
                    )
                    .frame(maxWidth: .infinity)

                    Text(ratioText)
                        .font(.system(size: 10.5).monospacedDigit())
                        .foregroundColor(isCritical ? .red : .secondary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                        .frame(width: PopoverLayout.volumeValueWidth, alignment: .trailing)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityLabel("\(volume.name) \(ratioText)")
        } else {
            PopoverHoverRow(verticalPadding: 4, action: { store.openDetail(.volumes) }) {
                HStack(spacing: 6) {
                    Text(volume.name)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .frame(width: PopoverLayout.volumeNameWidth, alignment: .leading)
                        .help(volume.name)

                    Spacer(minLength: 0)

                    Text("미연결")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .frame(width: PopoverLayout.volumeValueWidth, alignment: .trailing)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityLabel("\(volume.name) 미연결")
        }
    }

    private func offlineNoticeRow(reason: String) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 10.5))
                .foregroundColor(.orange)

            Text("서버 오프라인")
                .font(.system(size: 11))
                .foregroundColor(.secondary)
                .lineLimit(1)

            Spacer(minLength: 4)

            PopoverInlineButton(
                title: store.isRefreshing ? "연결 중…" : "재연결",
                disabled: store.isRefreshing
            ) {
                Task { await store.reconnect() }
            }
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 3)
        .help(reason.isEmpty ? store.settings.displayAddress : "\(store.settings.displayAddress) — \(reason)")
    }

    private func statusTextRow(_ text: String) -> some View {
        HStack {
            Text(text)
                .font(.system(size: 11))
                .foregroundColor(.secondary)
                .lineLimit(1)
            Spacer()
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 3)
    }
}

// MARK: - Popover-Local Helpers

private struct PopoverHoverRow<Content: View>: View {
    var verticalPadding: CGFloat = 5
    let action: () -> Void
    @ViewBuilder let content: () -> Content
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            content()
                .padding(.horizontal, 6)
                .padding(.vertical, verticalPadding)
                .contentShape(Rectangle())
                .background(
                    Color.secondary.opacity(hovering ? 0.12 : 0),
                    in: RoundedRectangle(cornerRadius: 6, style: .continuous)
                )
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

private struct PopoverInlineButton: View {
    let title: String
    var disabled: Bool = false
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 11, weight: .medium))
                .foregroundColor(.accentColor)
                .opacity(disabled ? 0.45 : 1)
                .lineLimit(1)
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .contentShape(Rectangle())
                .background(
                    Color.accentColor.opacity(hovering && !disabled ? 0.14 : 0.08),
                    in: RoundedRectangle(cornerRadius: 4, style: .continuous)
                )
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .onHover { hovering = $0 }
    }
}
