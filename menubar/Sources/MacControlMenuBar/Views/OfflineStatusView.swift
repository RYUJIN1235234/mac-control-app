import SwiftUI

struct OfflineStatusView: View {
    let serverAddress: String
    let reason: String
    let isRefreshing: Bool
    let onReconnect: () -> Void
    let onOpenSettings: () -> Void

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "wifi.slash")
                .font(.system(size: 30, weight: .medium))
                .foregroundColor(.secondary)
                .padding(.top, 8)

            VStack(spacing: 4) {
                Text("코어 서버에 연결할 수 없습니다")
                    .font(.headline)
                Text("Mac Control 백엔드 서버가 실행 중인지 확인해 주세요.")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .multilineTextAlignment(.center)
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("연결 주소")
                        .font(.caption2.weight(.semibold))
                        .foregroundColor(.secondary)
                    Spacer()
                    Text(serverAddress)
                        .font(.caption.monospaced())
                        .foregroundColor(.primary)
                        .textSelection(.enabled)
                }

                if !reason.isEmpty {
                    Divider()
                    Text(reason)
                        .font(.caption2)
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                Divider()
                VStack(alignment: .leading, spacing: 2) {
                    Text("서버 실행 예시")
                        .font(.caption2.weight(.semibold))
                        .foregroundColor(.secondary)
                    Text("python3 -m backend")
                        .font(.caption2.monospaced())
                        .foregroundColor(.primary)
                        .textSelection(.enabled)
                }
            }
            .padding(10)
            .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))

            HStack(spacing: 8) {
                Button(action: onReconnect) {
                    HStack(spacing: 6) {
                        if isRefreshing {
                            ProgressView()
                                .controlSize(.small)
                        } else {
                            Image(systemName: "arrow.clockwise")
                        }
                        Text(isRefreshing ? "연결 확인 중..." : "다시 연결")
                    }
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.regular)
                .disabled(isRefreshing)

                Button(action: onOpenSettings) {
                    Label("주소 설정", systemImage: "gearshape")
                }
                .buttonStyle(.bordered)
                .controlSize(.regular)
            }
            .padding(.bottom, 4)
        }
        .padding(.vertical, 6)
    }
}
