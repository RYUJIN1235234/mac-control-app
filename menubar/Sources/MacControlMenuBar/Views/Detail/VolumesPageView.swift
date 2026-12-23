import AppKit
import SwiftUI

struct VolumesPageView: View {
    @ObservedObject var store: AppStore
    @State private var showingAddSheet = false

    var body: some View {
        DetailPage {
            HStack {
                Text("외장 SSD · SD카드 용량을 확인하고, Wine 프로세스를 확인한 뒤 안전하게 추출합니다.")
                    .font(.callout)
                    .foregroundColor(.secondary)
                Spacer()
                Button {
                    showingAddSheet = true
                } label: {
                    Label("볼륨 추가", systemImage: "plus")
                }
                .buttonStyle(.borderedProminent)
            }

            if let overview = store.overview {
                SectionHeaderRow(title: "등록 볼륨", countText: "\(overview.volumes.count)")
                if overview.volumes.isEmpty {
                    Text("등록된 볼륨이 없습니다. '볼륨 추가'로 /Volumes/<이름> 경로를 등록하세요.")
                        .font(.callout)
                        .foregroundColor(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .cardStyle(padding: 14)
                } else {
                    VStack(spacing: 10) {
                        ForEach(overview.volumes) { volume in
                            volumeCard(volume, overview: overview)
                        }
                    }
                }

                Label("안전 추출은 항상 ① 점유 프로세스 확인(dry run) → ② 확인 대화상자 → ③ 실행(confirm) 순서로 진행됩니다.", systemImage: "lock.shield")
                    .font(.caption)
                    .foregroundColor(.secondary)
            } else {
                LoadingPlaceholder(text: "볼륨 정보를 불러오는 중...")
            }
        }
        .sheet(isPresented: $showingAddSheet) {
            AddVolumeSheet(store: store) { showingAddSheet = false }
        }
    }

    private func volumeCard(_ volume: VolumeItem, overview: GameStorageOverviewResponse) -> some View {
        let isEjecting = store.ejectingVolumeIDs.contains(volume.id)
        let isDeleting = store.deletingVolumeIDs.contains(volume.id)
        let linkedApps = overview.apps.filter { $0.volumeId == volume.id }
        let usingProcs = overview.processes.filter { $0.usingVolumes.contains(volume.id) }

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Image(systemName: volume.ejectable ? "sdcard.fill" : "internaldrive.fill")
                    .font(.title2)
                    .foregroundColor(volume.mounted ? .accentColor : .secondary)
                    .frame(width: 28)

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(volume.name)
                            .font(.headline)
                        if !volume.mounted {
                            TagBadge(text: "미연결")
                        }
                        if !volume.ejectable {
                            TagBadge(text: "추출 불가", color: .secondary)
                        }
                    }
                    Text(volume.path)
                        .font(.caption.monospaced())
                        .foregroundColor(.secondary)
                        .textSelection(.enabled)
                }

                Spacer()

                if volume.mounted {
                    Button {
                        NSWorkspace.shared.open(URL(fileURLWithPath: volume.path))
                    } label: {
                        Image(systemName: "folder")
                    }
                    .buttonStyle(.borderless)
                    .help("Finder에서 열기")
                    .accessibilityLabel("\(volume.name) Finder에서 열기")
                }

                if volume.ejectable {
                    Button {
                        Task { await store.requestSafeEject(volume) }
                    } label: {
                        HStack(spacing: 4) {
                            if isEjecting {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "eject.fill")
                            }
                            Text(isEjecting ? "확인 중" : "안전 추출")
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(!volume.mounted || isEjecting)
                }

                Button(role: .destructive) {
                    Task { await store.deleteVolume(volume) }
                } label: {
                    if isDeleting {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: "trash")
                    }
                }
                .buttonStyle(.bordered)
                .disabled(isDeleting || isEjecting)
                .help("목록에서 등록 삭제 (디스크는 변경되지 않음)")
                .accessibilityLabel("\(volume.name) 등록 삭제")
            }

            if volume.mounted, let used = volume.usedPercent {
                CapacityProgressBar(usedPercent: used)
                HStack {
                    Text("사용 \(ByteDisplayFormatter.string(fromBytes: volume.usedBytes)) / \(ByteDisplayFormatter.string(fromBytes: volume.totalBytes))")
                    Spacer()
                    Text("여유 \(ByteDisplayFormatter.string(fromBytes: volume.freeBytes)) · \(ByteDisplayFormatter.percentString(used)) 사용")
                        .foregroundColor(used >= 90 ? .red : .secondary)
                }
                .font(.caption.monospacedDigit())
                .foregroundColor(.secondary)
            }

            if !linkedApps.isEmpty || !usingProcs.isEmpty {
                Divider()
                HStack(alignment: .top, spacing: 16) {
                    if !linkedApps.isEmpty {
                        Text("연결 앱: " + linkedApps.map(\.name).joined(separator: ", "))
                    }
                    if !usingProcs.isEmpty {
                        Text("사용 중 프로세스: " + usingProcs.prefix(5).map { "\($0.name)(\($0.pid))" }.joined(separator: ", "))
                            .foregroundColor(.orange)
                    }
                }
                .font(.caption)
                .foregroundColor(.secondary)
            }
        }
        .cardStyle(padding: 12)
    }
}

// MARK: - Add Volume Sheet

struct AddVolumeSheet: View {
    @ObservedObject var store: AppStore
    let onClose: () -> Void

    @State private var name = ""
    @State private var path = ""
    @State private var ejectable = true
    @State private var customID = ""
    @State private var errorMessage: String?
    @State private var isSubmitting = false
    @State private var discovered: [DiscoveredVolume] = []
    @State private var isDiscovering = false
    @State private var discoverError: String?

    private var isRoot: Bool {
        path.trimmingCharacters(in: .whitespacesAndNewlines) == "/"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("볼륨 추가")
                .font(.title3.weight(.semibold))

            discoverySection

            Form {
                TextField("볼륨 이름", text: $name, prompt: Text("예: 외장 SD카드"))
                HStack {
                    TextField("마운트 경로", text: $path, prompt: Text("/Volumes/ExternalSSD"))
                        .font(.body.monospaced())
                    Button("선택…") { pickVolume() }
                }
                Text("허용 형식: '/' (내장 전용) 또는 '/Volumes/<볼륨명>' 1단계 마운트 경로")
                    .font(.caption)
                    .foregroundColor(.secondary)
                Toggle("안전 추출 허용 (외장 디스크 / SD카드)", isOn: Binding(
                    get: { isRoot ? false : ejectable },
                    set: { ejectable = $0 }
                ))
                .disabled(isRoot)
                TextField("사용자 지정 ID (선택)", text: $customID, prompt: Text("비워두면 이름에서 자동 생성"))
                    .font(.body.monospaced())
            }
            .formStyle(.grouped)

            if let errorMessage {
                Label(errorMessage, systemImage: "exclamationmark.circle.fill")
                    .font(.callout)
                    .foregroundColor(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                Spacer()
                Button("취소", role: .cancel) { onClose() }
                    .keyboardShortcut(.cancelAction)
                Button {
                    submit()
                } label: {
                    if isSubmitting {
                        ProgressView().controlSize(.small)
                    } else {
                        Text("볼륨 추가")
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(isSubmitting)
            }
        }
        .padding(20)
        .frame(width: 500)
        .task { await discover() }
    }

    /// Currently mounted external disks (/Volumes/*) that are not registered yet — one click to add.
    @ViewBuilder
    private var discoverySection: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("연결된 외장 디스크")
                    .font(.headline)
                Spacer()
                Button {
                    Task { await discover() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .disabled(isDiscovering)
                .help("다시 탐색")
                .accessibilityLabel("외장 디스크 다시 탐색")
            }
            if isDiscovering {
                ProgressView().controlSize(.small)
            } else if let discoverError {
                Text(discoverError)
                    .font(.caption)
                    .foregroundColor(.red)
            } else if discovered.isEmpty {
                Text("등록되지 않은 외장 디스크가 없습니다. 디스크를 연결하거나 아래에 직접 입력하세요.")
                    .font(.caption)
                    .foregroundColor(.secondary)
            } else {
                ForEach(discovered) { candidate in
                    HStack(spacing: 8) {
                        Image(systemName: "externaldrive.fill")
                            .foregroundColor(.accentColor)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(candidate.name)
                            Text(candidateDetail(candidate))
                                .font(.caption.monospaced())
                                .foregroundColor(.secondary)
                        }
                        Spacer()
                        Button("추가") { addDiscovered(candidate) }
                            .disabled(isSubmitting)
                        Button("입력란에 채우기") {
                            name = candidate.name
                            path = candidate.path
                            ejectable = candidate.ejectable
                        }
                        .buttonStyle(.borderless)
                        .font(.caption)
                    }
                }
            }
        }
    }

    private func candidateDetail(_ candidate: DiscoveredVolume) -> String {
        guard let usage = candidate.diskUsage else { return candidate.path }
        return "\(candidate.path) · 여유 \(ByteDisplayFormatter.string(fromBytes: usage.freeBytes)) / \(ByteDisplayFormatter.string(fromBytes: usage.totalBytes))"
    }

    private func discover() async {
        isDiscovering = true
        discoverError = nil
        let result = await store.discoverVolumes()
        discovered = result.volumes
        discoverError = result.error
        isDiscovering = false
    }

    private func addDiscovered(_ candidate: DiscoveredVolume) {
        isSubmitting = true
        errorMessage = nil
        Task {
            let error = await store.addVolume(
                AddVolumeRequest(name: candidate.name, path: candidate.path, ejectable: candidate.ejectable, id: nil)
            )
            isSubmitting = false
            if let error {
                errorMessage = error
            } else {
                onClose()
            }
        }
    }

    private func pickVolume() {
        let panel = NSOpenPanel()
        panel.title = "볼륨 선택 (/Volumes)"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.directoryURL = URL(fileURLWithPath: "/Volumes")
        if panel.runModal() == .OK, let url = panel.url {
            path = url.path
            if name.trimmingCharacters(in: .whitespaces).isEmpty {
                name = url.lastPathComponent
            }
        }
    }

    private func submit() {
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedPath = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedName.isEmpty, !trimmedPath.isEmpty else {
            errorMessage = "볼륨 이름과 경로를 입력해 주세요."
            return
        }
        let trimmedID = customID.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = AddVolumeRequest(
            name: trimmedName,
            path: trimmedPath,
            ejectable: trimmedPath == "/" ? false : ejectable,
            id: trimmedID.isEmpty ? nil : trimmedID
        )
        isSubmitting = true
        errorMessage = nil
        Task {
            let error = await store.addVolume(request)
            isSubmitting = false
            if let error {
                errorMessage = error
            } else {
                onClose()
            }
        }
    }
}
