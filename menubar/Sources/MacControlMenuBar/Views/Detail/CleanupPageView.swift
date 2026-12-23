import SwiftUI

struct CleanupPageView: View {
    @ObservedObject var store: AppStore

    var body: some View {
        DetailPage {
            HStack {
                Text("허용 목록(config.json)에 등록된 임시 폴더만 정리합니다. 폴더 자체는 유지되고 내용만 삭제됩니다.")
                    .font(.callout)
                    .foregroundColor(.secondary)
                Spacer()
                Button {
                    Task { await store.loadCleanupPreview() }
                } label: {
                    HStack(spacing: 4) {
                        if store.isLoadingCleanupPreview {
                            ProgressView().controlSize(.mini)
                        } else {
                            Image(systemName: "magnifyingglass")
                        }
                        Text("미리보기 새로고침")
                    }
                }
                .buttonStyle(.bordered)
                .disabled(store.isLoadingCleanupPreview || store.isRunningCleanup)
            }

            if let error = store.cleanupPreviewError {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .foregroundColor(.red)
                    .font(.callout)
            }

            if let preview = store.cleanupPreview {
                HStack {
                    SectionHeaderRow(title: "정리 대상", countText: "\(preview.targets.count)")
                    Text("전체 \(preview.totalFiles)개 파일 · \(ByteDisplayFormatter.string(fromBytes: preview.totalSizeBytes))")
                        .font(.caption.monospacedDigit())
                        .foregroundColor(.secondary)
                }

                if preview.targets.isEmpty {
                    Text("등록된 정리 대상이 없습니다.")
                        .foregroundColor(.secondary)
                        .cardStyle(padding: 14)
                } else {
                    VStack(spacing: 8) {
                        ForEach(preview.targets) { target in
                            targetRow(target)
                        }
                    }
                }

                footer(preview)
            } else if store.isLoadingCleanupPreview {
                LoadingPlaceholder(text: "정리 대상 용량을 계산하는 중...")
            }
        }
        .onAppear {
            if store.cleanupPreview == nil {
                Task { await store.loadCleanupPreview() }
            }
        }
    }

    private func isSelectable(_ target: CleanupTargetPreview) -> Bool {
        target.error == nil && target.fileCount > 0
    }

    private func targetRow(_ target: CleanupTargetPreview) -> some View {
        let selectable = isSelectable(target)
        let binding = Binding<Bool>(
            get: { store.selectedCleanupIDs.contains(target.id) },
            set: { isOn in
                if isOn {
                    store.selectedCleanupIDs.insert(target.id)
                } else {
                    store.selectedCleanupIDs.remove(target.id)
                }
            }
        )

        return HStack(alignment: .top, spacing: 10) {
            Toggle("", isOn: binding)
                .toggleStyle(.checkbox)
                .labelsHidden()
                .disabled(!selectable || store.isRunningCleanup)

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(target.name)
                        .font(.callout.weight(.semibold))
                    if !target.exists && target.error == nil {
                        TagBadge(text: "폴더 없음")
                    }
                    Spacer()
                    Text(target.error == nil ? ByteDisplayFormatter.string(fromBytes: target.sizeBytes) : "-")
                        .font(.callout.monospacedDigit().weight(.semibold))
                    Text("\(target.fileCount)개 파일")
                        .font(.caption.monospacedDigit())
                        .foregroundColor(.secondary)
                        .frame(width: 80, alignment: .trailing)
                }
                if !target.description.isEmpty {
                    Text(target.description)
                        .font(.caption)
                        .foregroundColor(.secondary)
                }
                Text(PathDisplay.abbreviateHome(target.path))
                    .font(.caption.monospaced())
                    .foregroundColor(.secondary)
                    .textSelection(.enabled)
                if let error = target.error {
                    Text("오류: \(error)")
                        .font(.caption)
                        .foregroundColor(.red)
                }
            }
        }
        .opacity(selectable ? 1 : 0.6)
        .cardStyle()
    }

    private func footer(_ preview: CleanupPreviewResponse) -> some View {
        let selected = preview.targets.filter { store.selectedCleanupIDs.contains($0.id) }
        let selectedBytes = selected.reduce(Int64(0)) { $0 + $1.sizeBytes }
        let selectedFiles = selected.reduce(0) { $0 + $1.fileCount }
        let selectableIDs = Set(preview.targets.filter(isSelectable).map(\.id))

        return HStack(spacing: 10) {
            Button(store.selectedCleanupIDs == selectableIDs && !selectableIDs.isEmpty ? "선택 해제" : "모두 선택") {
                if store.selectedCleanupIDs == selectableIDs {
                    store.selectedCleanupIDs.removeAll()
                } else {
                    store.selectedCleanupIDs = selectableIDs
                }
            }
            .buttonStyle(.bordered)
            .disabled(selectableIDs.isEmpty || store.isRunningCleanup)

            Text(selected.isEmpty
                 ? "정리할 항목을 선택하세요."
                 : "선택 \(selected.count)개 · \(selectedFiles)개 파일 · 예상 확보 \(ByteDisplayFormatter.string(fromBytes: selectedBytes))")
                .font(.callout)
                .foregroundColor(.secondary)

            Spacer()

            Button(role: .destructive) {
                Task { await store.runSelectedCleanup() }
            } label: {
                HStack(spacing: 4) {
                    if store.isRunningCleanup {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: "trash")
                    }
                    Text("선택 항목 정리…")
                }
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
            .disabled(selected.isEmpty || store.isRunningCleanup)
            .help("실행 전 최신 미리보기(dry run)를 다시 확인한 뒤 확인 대화상자를 표시합니다.")
        }
        .padding(.top, 4)
    }
}
