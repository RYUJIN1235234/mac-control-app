import SwiftUI

struct SettingsPageView: View {
    @ObservedObject var store: AppStore

    @State private var hostInput: String = ""
    @State private var portInput: String = ""
    @State private var pollInterval: Int = ServerSettings.defaultPollIntervalSeconds
    @State private var validationError: String?

    private let pollOptions: [(label: String, seconds: Int)] = [
        ("10초", 10),
        ("15초", 15),
        ("30초", 30),
        ("60초", 60),
        ("수동", 0),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                Label("연결 설정", systemImage: "network")
                    .font(.headline)

                VStack(alignment: .leading, spacing: 10) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("호스트 (Host)")
                            .font(.caption.weight(.medium))
                            .foregroundColor(.secondary)
                        TextField("127.0.0.1", text: $hostInput)
                            .textFieldStyle(.roundedBorder)
                            .font(.callout.monospaced())
                        Text("기본값: 127.0.0.1 (localhost 또는 Tailscale IP 지원)")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }

                    VStack(alignment: .leading, spacing: 4) {
                        Text("포트 (Port)")
                            .font(.caption.weight(.medium))
                            .foregroundColor(.secondary)
                        TextField("8765", text: $portInput)
                            .textFieldStyle(.roundedBorder)
                            .font(.callout.monospaced())
                    }

                    VStack(alignment: .leading, spacing: 4) {
                        Text("자동 새로고침 주기")
                            .font(.caption.weight(.medium))
                            .foregroundColor(.secondary)
                        Picker("자동 새로고침 주기", selection: $pollInterval) {
                            ForEach(pollOptions, id: \.seconds) { option in
                                Text(option.label).tag(option.seconds)
                            }
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                    }
                }
                .padding(10)
                .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))

                if let preview = previewAddress {
                    HStack(spacing: 6) {
                        Text("미리보기:")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                        Text(preview)
                            .font(.caption2.monospaced())
                            .foregroundColor(.primary)
                    }
                }

                if let validationError {
                    HStack(spacing: 6) {
                        Image(systemName: "exclamationmark.circle.fill")
                            .foregroundColor(.red)
                            .font(.caption)
                        Text(validationError)
                            .font(.caption)
                            .foregroundColor(.red)
                    }
                }

                HStack(spacing: 8) {
                    Button("기본값 복원") {
                        hostInput = ServerSettings.defaultHost
                        portInput = String(ServerSettings.defaultPort)
                        pollInterval = ServerSettings.defaultPollIntervalSeconds
                        validationError = nil
                        store.resetSettingsToDefault()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)

                    Spacer()

                    Button("되돌리기") {
                        loadCurrentSettings()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)

                    Button("저장 및 연결") {
                        saveSettings()
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                }
            }
            .onAppear {
                loadCurrentSettings()
            }

            Divider()
                .padding(.vertical, 8)

            VStack(alignment: .leading, spacing: 10) {
                Label("메뉴바 표시", systemImage: "menubar.rectangle")
                    .font(.headline)
                Picker("메뉴바 아이콘 옆 표시", selection: $store.menuBarMetric) {
                    ForEach(MenuBarMetric.allCases) { metric in
                        Text(metric.label).tag(metric)
                    }
                }
                .pickerStyle(.segmented)
                Text("RunCat처럼 메뉴바에 RAM 사용률 또는 CPU 1분 부하를 실시간으로 표시합니다. 실행 중인 게임/Wine 프로세스가 있으면 ▶개수가 함께 표시됩니다.")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Divider()
                .padding(.vertical, 8)

            VStack(alignment: .leading, spacing: 6) {
                Label("앱 정보", systemImage: "info.circle")
                    .font(.headline)
                Text("메뉴바 아이콘을 클릭하면 요약을, 항목을 클릭하면 이 창의 상세 화면을 엽니다. Finder/Launchpad에서 MacControl.app 아이콘을 다시 클릭해도 이 창이 열립니다.")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Text("로그인 시 자동 실행(LaunchAgent)은 `--background` 인자로 실행되어 창 없이 메뉴바에만 상주합니다.")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                HStack {
                    Button("웹 대시보드 열기") { store.openWebDashboard() }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    Button("Mac Control 종료") { store.quitApp() }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                }
            }
        }
    }

    private func loadCurrentSettings() {
        hostInput = store.settings.host
        portInput = String(store.settings.port)
        pollInterval = store.settings.pollIntervalSeconds
        validationError = nil
    }

    private var previewAddress: String? {
        switch ServerSettings.validate(hostRaw: hostInput, portRaw: portInput) {
        case .valid(let host, let port):
            return ServerSettings(host: host, port: port).displayAddress
        case .invalid:
            return nil
        }
    }

    private func saveSettings() {
        switch ServerSettings.validate(hostRaw: hostInput, portRaw: portInput) {
        case .valid(let host, let port):
            validationError = nil
            store.updateSettings(host: host, port: port, pollIntervalSeconds: pollInterval)
        case .invalid(let message):
            validationError = message
        }
    }
}
