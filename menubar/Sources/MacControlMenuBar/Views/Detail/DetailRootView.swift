import SwiftUI

/// Root of the native detail window: sidebar navigation + section page.
struct DetailRootView: View {
    @ObservedObject var store: AppStore

    private var sidebarSelection: Binding<DetailSection?> {
        Binding(
            get: { store.detailSection },
            set: { newValue in
                if let newValue, newValue != store.detailSection { store.detailSection = newValue }
            }
        )
    }

    var body: some View {
        NavigationSplitView {
            List(selection: sidebarSelection) {
                Section("Mac Control") {
                    sidebarRow(.overview)
                }
                if store.isModuleEnabled("game_storage") {
                    Section("게임 · SD카드") {
                        sidebarRow(.apps)
                        sidebarRow(.volumes)
                        sidebarRow(.cleanup)
                    }
                }
                if store.isModuleEnabled("system_ai") {
                    Section("시스템 · AI") {
                        sidebarRow(.system)
                        sidebarRow(.localAI)
                    }
                }
                Section {
                    sidebarRow(.settings)
                }
            }
            .listStyle(.sidebar)
            .navigationSplitViewColumnWidth(min: 180, ideal: 200, max: 260)
            .safeAreaInset(edge: .bottom) {
                HStack(spacing: 6) {
                    StatusPillView(connectionState: store.connectionState)
                    Spacer()
                    Text(ByteDisplayFormatter.timeString(store.lastUpdated))
                        .font(.caption2.monospacedDigit())
                        .foregroundColor(.secondary)
                }
                .padding(10)
            }
        } detail: {
            VStack(spacing: 0) {
                if let banner = store.banner {
                    FeedbackBannerView(banner: banner) { store.dismissBanner() }
                        .padding(.horizontal, 16)
                        .padding(.top, 10)
                }
                pageContent
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
            .navigationTitle(store.detailSection.title)
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    Button {
                        Task { await store.manualRefresh(refreshSizes: true) }
                    } label: {
                        if store.isRefreshing {
                            ProgressView().controlSize(.small)
                        } else {
                            Label("새로고침", systemImage: "arrow.clockwise")
                        }
                    }
                    .help("새로고침 (데이터 용량 재계산 포함)")
                    .keyboardShortcut("r", modifiers: .command)

                    Button {
                        store.openWebDashboard()
                    } label: {
                        Label("웹 대시보드", systemImage: "safari")
                    }
                    .help("웹 대시보드 열기")
                }
            }
        }
        .frame(minWidth: 760, minHeight: 520)
    }

    private func sidebarRow(_ section: DetailSection) -> some View {
        Label(section.title, systemImage: section.symbolName)
            .tag(section)
    }

    @ViewBuilder
    private var pageContent: some View {
        let section = store.detailSection
        if case .offline(let reason) = store.connectionState, section != .settings {
            ScrollView {
                OfflineStatusView(
                    serverAddress: store.settings.displayAddress,
                    reason: reason,
                    isRefreshing: store.isRefreshing,
                    onReconnect: { Task { await store.reconnect() } },
                    onOpenSettings: { store.detailSection = .settings }
                )
                .frame(maxWidth: 420)
                .padding(24)
                .frame(maxWidth: .infinity)
            }
        } else if let moduleID = section.requiredModuleID,
                  store.connectionState.isOnline,
                  !store.isModuleEnabled(moduleID) {
            VStack(spacing: 8) {
                Image(systemName: "puzzlepiece.extension")
                    .font(.largeTitle)
                    .foregroundColor(.secondary)
                Text("이 기능의 모듈(\(moduleID))이 서버에서 비활성화되어 있습니다.")
                    .foregroundColor(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            switch section {
            case .overview:
                OverviewPageView(store: store)
            case .apps:
                AppsPageView(store: store)
            case .volumes:
                VolumesPageView(store: store)
            case .cleanup:
                CleanupPageView(store: store)
            case .system:
                SystemPageView(store: store)
            case .localAI:
                LocalAIPageView(store: store)
            case .settings:
                ScrollView {
                    SettingsPageView(store: store)
                        .frame(maxWidth: 520, alignment: .leading)
                        .padding(20)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }
}

/// Standard scrollable page layout for detail sections.
struct DetailPage<Content: View>: View {
    @ViewBuilder let content: () -> Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                content()
            }
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct LoadingPlaceholder: View {
    let text: String

    var body: some View {
        HStack(spacing: 8) {
            ProgressView().controlSize(.small)
            Text(text)
                .font(.callout)
                .foregroundColor(.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 40)
    }
}
