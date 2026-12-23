import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct AppsPageView: View {
    @ObservedObject var store: AppStore
    @State private var showingAddSheet = false

    var body: some View {
        DetailPage {
            HStack {
                Text("등록된 게임 · 런처 앱을 실행하거나 목록을 관리합니다.")
                    .font(.callout)
                    .foregroundColor(.secondary)
                Spacer()
                Button {
                    showingAddSheet = true
                } label: {
                    Label("앱 추가", systemImage: "plus")
                }
                .buttonStyle(.borderedProminent)
            }

            if let overview = store.overview {
                runningProcesses(overview.processes)

                SectionHeaderRow(title: "등록 앱", countText: "\(overview.apps.count)")
                if overview.apps.isEmpty {
                    Text("등록된 앱이 없습니다. '앱 추가'로 .app 번들을 등록하세요.")
                        .font(.callout)
                        .foregroundColor(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .cardStyle(padding: 14)
                } else {
                    VStack(spacing: 8) {
                        ForEach(overview.apps) { app in
                            appRow(app, volumes: overview.volumes)
                        }
                    }
                }
            } else {
                LoadingPlaceholder(text: "앱 목록을 불러오는 중...")
            }
        }
        .sheet(isPresented: $showingAddSheet) {
            AddAppSheet(store: store, volumes: store.overview?.volumes ?? []) {
                showingAddSheet = false
            }
        }
    }

    @ViewBuilder
    private func runningProcesses(_ processes: [ProcessItem]) -> some View {
        if !processes.isEmpty {
            SectionHeaderRow(title: "실행 중인 게임 · Wine 프로세스", countText: "\(processes.count)")
            VStack(alignment: .leading, spacing: 4) {
                ForEach(processes.prefix(12)) { proc in
                    HStack(spacing: 8) {
                        TagBadge(text: proc.kind == "wine" ? "Wine" : "게임", color: proc.kind == "wine" ? .purple : .green)
                        Text(proc.name)
                            .font(.callout.weight(.medium))
                        Text("PID \(proc.pid)")
                            .font(.caption.monospacedDigit())
                            .foregroundColor(.secondary)
                        if !proc.usingVolumes.isEmpty {
                            Text("볼륨: \(proc.usingVolumes.joined(separator: ", "))")
                                .font(.caption)
                                .foregroundColor(.secondary)
                        }
                        Spacer()
                    }
                }
                if processes.count > 12 {
                    Text("외 \(processes.count - 12)개")
                        .font(.caption)
                        .foregroundColor(.secondary)
                }
            }
            .cardStyle()
        }
    }

    private func appRow(_ app: AppItem, volumes: [VolumeItem]) -> some View {
        let isLaunching = store.launchingAppIDs.contains(app.id)
        let isDeleting = store.deletingAppIDs.contains(app.id)
        let volumeName = volumes.first(where: { $0.id == app.volumeId })?.name

        return HStack(spacing: 10) {
            Image(nsImage: NSWorkspace.shared.icon(forFile: app.appPath))
                .resizable()
                .frame(width: 32, height: 32)
                .opacity(app.installed ? 1 : 0.4)

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(app.name)
                        .font(.callout.weight(.semibold))
                    TagBadge(text: app.category)
                    if app.running {
                        TagBadge(text: "실행 중", color: .green)
                    } else if !app.installed {
                        TagBadge(text: "미설치", color: .orange)
                    }
                }
                Text(app.appPath)
                    .font(.caption.monospaced())
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                HStack(spacing: 8) {
                    if let dataPath = app.dataPath, !dataPath.isEmpty {
                        Text("데이터: \(PathDisplay.abbreviateHome(dataPath))")
                            .lineLimit(1)
                            .truncationMode(.middle)
                        if app.dataExists {
                            Text(ByteDisplayFormatter.string(fromBytes: app.dataSizeBytes))
                                .monospacedDigit()
                        }
                    }
                    if let volumeName {
                        Text("볼륨: \(volumeName)")
                    }
                }
                .font(.caption)
                .foregroundColor(.secondary)
            }

            Spacer(minLength: 8)

            Button {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: app.appPath)])
            } label: {
                Image(systemName: "folder")
            }
            .buttonStyle(.borderless)
            .disabled(!app.installed)
            .help("Finder에서 보기")
            .accessibilityLabel("\(app.name) Finder에서 보기")

            Button {
                Task { await store.launchApp(app) }
            } label: {
                HStack(spacing: 4) {
                    if isLaunching {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: "play.fill")
                    }
                    Text("실행")
                }
            }
            .buttonStyle(.borderedProminent)
            .disabled(!app.installed || isLaunching)

            Button(role: .destructive) {
                Task { await store.deleteApp(app) }
            } label: {
                if isDeleting {
                    ProgressView().controlSize(.mini)
                } else {
                    Image(systemName: "trash")
                }
            }
            .buttonStyle(.bordered)
            .disabled(isDeleting)
            .help("목록에서 등록 삭제 (실제 앱은 삭제되지 않음)")
            .accessibilityLabel("\(app.name) 등록 삭제")
        }
        .cardStyle()
    }
}

// MARK: - Add App Sheet

struct AddAppSheet: View {
    @ObservedObject var store: AppStore
    let volumes: [VolumeItem]
    let onClose: () -> Void

    @State private var name = ""
    @State private var appPath = ""
    @State private var dataPath = ""
    @State private var volumeID = ""
    @State private var category = "game"
    @State private var customID = ""
    @State private var errorMessage: String?
    @State private var isSubmitting = false

    private let categories: [(String, String)] = [
        ("game", "게임"),
        ("launcher", "런처"),
        ("wine", "Wine / 호환 레이어"),
        ("utility", "유틸리티"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("앱 추가")
                .font(.title3.weight(.semibold))

            Form {
                TextField("앱 이름", text: $name, prompt: Text("예: Steam"))

                HStack {
                    TextField(".app 경로", text: $appPath, prompt: Text("/Applications/Steam.app"))
                        .font(.body.monospaced())
                    Button("선택…") { pickApp() }
                }
                Text("허용 루트: /Applications, /System/Applications, ~/Applications, /Volumes 하위 .app")
                    .font(.caption)
                    .foregroundColor(.secondary)

                HStack {
                    TextField("데이터 폴더 (선택)", text: $dataPath, prompt: Text("/Volumes/SD/Games/Steam"))
                        .font(.body.monospaced())
                    Button("선택…") { pickDataFolder() }
                }

                Picker("연결 볼륨", selection: $volumeID) {
                    Text("데이터 경로에서 자동 감지").tag("")
                    ForEach(volumes) { volume in
                        Text("\(volume.name) (\(volume.path))").tag(volume.id)
                    }
                }

                Picker("분류", selection: $category) {
                    ForEach(categories, id: \.0) { item in
                        Text("\(item.1) (\(item.0))").tag(item.0)
                    }
                }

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
                        Text("앱 추가")
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(isSubmitting)
            }
        }
        .padding(20)
        .frame(width: 540)
    }

    private func pickApp() {
        let panel = NSOpenPanel()
        panel.title = ".app 번들 선택"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.application]
        panel.directoryURL = URL(fileURLWithPath: "/Applications")
        if panel.runModal() == .OK, let url = panel.url {
            appPath = url.path
            if name.trimmingCharacters(in: .whitespaces).isEmpty {
                name = url.deletingPathExtension().lastPathComponent
            }
        }
    }

    private func pickDataFolder() {
        let panel = NSOpenPanel()
        panel.title = "게임 데이터 폴더 선택"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.directoryURL = URL(fileURLWithPath: "/Volumes")
        if panel.runModal() == .OK, let url = panel.url {
            dataPath = url.path
        }
    }

    private func submit() {
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedPath = appPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedName.isEmpty, !trimmedPath.isEmpty else {
            errorMessage = "앱 이름과 .app 경로를 입력해 주세요."
            return
        }
        let trimmedData = dataPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedID = customID.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = AddAppRequest(
            name: trimmedName,
            appPath: trimmedPath,
            dataPath: trimmedData.isEmpty ? nil : trimmedData,
            volumeId: volumeID.isEmpty ? nil : volumeID,
            category: category,
            id: trimmedID.isEmpty ? nil : trimmedID
        )
        isSubmitting = true
        errorMessage = nil
        Task {
            let error = await store.addApp(request)
            isSubmitting = false
            if let error {
                errorMessage = error
            } else {
                onClose()
            }
        }
    }
}
