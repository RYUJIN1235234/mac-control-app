import SwiftUI

struct LocalAIPageView: View {
    @ObservedObject var store: AppStore

    var body: some View {
        DetailPage {
            if let overview = store.systemAIOverview {
                lmsServerCard(lms: overview.lms)
                lmsModelsSection(lms: overview.lms)
                openCodeCard(opencode: overview.opencode)
            } else if store.isRefreshing {
                LoadingPlaceholder(text: "로컬 AI 상태를 불러오는 중...")
            } else {
                VStack(spacing: 8) {
                    Text("로컬 AI 정보를 불러오지 못했습니다.")
                        .foregroundColor(.secondary)
                    Button("다시 시도") {
                        Task { await store.manualRefresh(refreshSizes: false) }
                    }
                    .buttonStyle(.bordered)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 30)
            }
        }
    }

    // MARK: - 2. Local AI (lms) Server Control

    @ViewBuilder
    private func lmsServerCard(lms: LMSInfo) -> some View {
        let isRunning = lms.server.running
        let isBusy = store.isControllingLMSServer

        VStack(alignment: .leading, spacing: 6) {
            SectionHeaderRow(title: "로컬 AI 서버 (lms)")

            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Image(systemName: isRunning ? "bolt.horizontal.circle.fill" : "bolt.horizontal.circle")
                        .font(.callout)
                        .foregroundColor(lms.installed ? (isRunning ? .green : .secondary) : .orange)
                        .frame(width: 18)

                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text("LM Studio 서버")
                                .font(.callout.weight(.medium))

                            lmsServerBadge(lms: lms)
                        }

                        if !lms.installed {
                            Text("lms CLI를 찾을 수 없습니다 (~/.lmstudio/bin/lms)")
                                .font(.caption2)
                                .foregroundColor(.secondary)
                        } else if isRunning, let port = lms.server.port {
                            Text("로컬 API 포트: \(port)")
                                .font(.caption2.monospacedDigit())
                                .foregroundColor(.secondary)
                        } else {
                            Text(isRunning ? "로컬 추론 서버 실행 중" : "서버가 중지되어 있습니다")
                                .font(.caption2)
                                .foregroundColor(.secondary)
                        }
                    }

                    Spacer(minLength: 4)

                    if lms.installed {
                        Button {
                            Task { await store.toggleLMSServer(start: !isRunning) }
                        } label: {
                            HStack(spacing: 4) {
                                if isBusy {
                                    ProgressView()
                                        .controlSize(.mini)
                                } else {
                                    Image(systemName: isRunning ? "stop.fill" : "play.fill")
                                        .font(.caption2)
                                }
                                Text(isBusy ? "처리 중" : (isRunning ? "중지" : "시작"))
                                    .font(.caption2.weight(.medium))
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(isRunning ? .orange : .accentColor)
                        .controlSize(.small)
                        .disabled(isBusy)
                        .help(isRunning ? "lms server stop 실행" : "lms server start 실행")
                    }
                }

                if let err = lms.server.error, !err.isEmpty, lms.installed {
                    Text(err)
                        .font(.caption2)
                        .foregroundColor(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if !lms.errors.isEmpty && lms.installed {
                    ForEach(lms.errors.prefix(2), id: \.self) { msg in
                        Text("• \(msg)")
                            .font(.caption2)
                            .foregroundColor(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(10)
            .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
    }

    @ViewBuilder
    private func lmsServerBadge(lms: LMSInfo) -> some View {
        let (label, color): (String, Color) = {
            if !lms.installed {
                return ("미설치", .orange)
            }
            if lms.server.running {
                if let port = lms.server.port {
                    return ("ON :\(port)", .green)
                }
                return ("ON", .green)
            }
            if lms.server.statusText == "error" {
                return ("오류", .red)
            }
            return ("OFF", .secondary)
        }()

        Text(label)
            .font(.caption2.weight(.semibold))
            .foregroundColor(color)
            .padding(.horizontal, 6)
            .padding(.vertical, 1)
            .background(color.opacity(0.14), in: Capsule())
    }

    // MARK: - 3. Installed & Loaded Models

    @ViewBuilder
    private func lmsModelsSection(lms: LMSInfo) -> some View {
        let unmatchedLoaded = lms.loadedModels.filter { loaded in
            !lms.installedModels.contains(where: { $0.matchesLoaded(loaded) })
        }

        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                SectionHeaderRow(
                    title: "로컬 모델",
                    countText: "로드 \(lms.loadedModels.count) / 설치 \(lms.installedModels.count)"
                )

                if lms.installed && !lms.loadedModels.isEmpty {
                    Button {
                        Task { await store.unloadAllLMSModels() }
                    } label: {
                        HStack(spacing: 3) {
                            if store.isUnloadingAllModels {
                                ProgressView()
                                    .controlSize(.mini)
                            }
                            Text("전체 언로드")
                                .font(.caption2.weight(.medium))
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .disabled(store.isUnloadingAllModels)
                    .help("메모리에 로드된 모든 모델을 언로드합니다")
                }
            }

            if !lms.installed {
                Text("LM Studio(lms)가 설치되면 모델 목록과 로드/언로드 제어가 표시됩니다.")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            } else if lms.installedModels.isEmpty && unmatchedLoaded.isEmpty {
                Text("설치된 로컬 AI 모델이 없습니다.")
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            } else {
                VStack(spacing: 6) {
                    ForEach(lms.installedModels) { model in
                        let loadedMatch = lms.loadedModels.first(where: { model.matchesLoaded($0) })
                        installedModelRow(model: model, loaded: loadedMatch)
                    }

                    ForEach(unmatchedLoaded) { loaded in
                        loadedOnlyModelRow(loaded: loaded)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func installedModelRow(model: LMSInstalledModel, loaded: LMSLoadedModel?) -> some View {
        let isLoaded = loaded != nil
        let isBusy = store.busyLMSModelKeys.contains(model.modelKey) || store.isUnloadingAllModels
        let targetCtx = store.selectedContext(for: model)
        let ctxBinding = Binding<Int>(
            get: { store.selectedContext(for: model) },
            set: { store.contextSelections[model.modelKey] = $0 }
        )

        HStack(spacing: 8) {
            Image(systemName: isLoaded ? "sparkles.rectangle.stack.fill" : "cube.box")
                .font(.callout)
                .foregroundColor(isLoaded ? .green : .secondary)
                .frame(width: 18)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Text(model.displayName)
                        .font(.callout.weight(.medium))
                        .lineLimit(1)

                    if isLoaded {
                        Text("로드됨")
                            .font(.caption2.weight(.semibold))
                            .foregroundColor(.green)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Color.green.opacity(0.14), in: Capsule())
                    }
                }

                HStack(spacing: 5) {
                    let metaParts = modelMetadataParts(model: model, loaded: loaded)
                    Text(metaParts.isEmpty ? model.modelKey : metaParts.joined(separator: " · "))
                        .font(.caption2)
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }

            Spacer(minLength: 4)

            if let loaded {
                Button {
                    Task {
                        await store.unloadLMSModel(
                            identifier: loaded.identifier,
                            displayName: model.displayName,
                            trackingKey: model.modelKey
                        )
                    }
                } label: {
                    HStack(spacing: 4) {
                        if isBusy {
                            ProgressView()
                                .controlSize(.mini)
                        } else {
                            Image(systemName: "eject.fill")
                                .font(.caption2)
                        }
                        Text(isBusy ? "해제 중" : "언로드")
                            .font(.caption2.weight(.medium))
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(isBusy)
                .help("\(model.displayName) 메모리에서 언로드")
            } else {
                Picker("컨텍스트", selection: ctxBinding) {
                    ForEach(LMSContextPresets.options(for: model), id: \.self) { ctx in
                        Text("ctx \(LMSContextPresets.label(ctx))").tag(ctx)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .controlSize(.small)
                .frame(width: 100)
                .disabled(isBusy)
                .help("로드할 컨텍스트 길이 (최대 \(model.maxContextLength.map(LMSContextPresets.label) ?? "-"))")

                Button {
                    Task {
                        await store.loadLMSModel(model, contextLength: targetCtx)
                    }
                } label: {
                    HStack(spacing: 4) {
                        if isBusy {
                            ProgressView()
                                .controlSize(.mini)
                        } else {
                            Image(systemName: "arrow.down.circle.fill")
                                .font(.caption2)
                        }
                        Text(isBusy ? "로드 중" : "로드")
                            .font(.caption2.weight(.medium))
                    }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(isBusy)
                .help("\(model.displayName) 로드 (컨텍스트 \(LMSContextPresets.label(targetCtx)))")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
    }

    @ViewBuilder
    private func loadedOnlyModelRow(loaded: LMSLoadedModel) -> some View {
        let isBusy = store.busyLMSModelKeys.contains(loaded.identifier) || store.isUnloadingAllModels

        HStack(spacing: 8) {
            Image(systemName: "sparkles.rectangle.stack.fill")
                .font(.callout)
                .foregroundColor(.green)
                .frame(width: 18)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Text(loaded.displayName)
                        .font(.callout.weight(.medium))
                        .lineLimit(1)
                    Text("로드됨")
                        .font(.caption2.weight(.semibold))
                        .foregroundColor(.green)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.green.opacity(0.14), in: Capsule())
                }

                HStack(spacing: 5) {
                    if let ctx = loaded.contextLength {
                        Text("ctx \(formatContextLength(ctx))")
                            .font(.caption2.monospacedDigit())
                            .foregroundColor(.secondary)
                    }
                    if let size = loaded.sizeBytes {
                        Text(ByteDisplayFormatter.string(fromBytes: size))
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }
                }
            }

            Spacer(minLength: 4)

            Button {
                Task {
                    await store.unloadLMSModel(
                        identifier: loaded.identifier,
                        displayName: loaded.displayName
                    )
                }
            } label: {
                HStack(spacing: 4) {
                    if isBusy {
                        ProgressView()
                            .controlSize(.mini)
                    } else {
                        Image(systemName: "eject.fill")
                            .font(.caption2)
                    }
                    Text(isBusy ? "해제 중" : "언로드")
                        .font(.caption2.weight(.medium))
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(isBusy)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
    }

    private func modelMetadataParts(model: LMSInstalledModel, loaded: LMSLoadedModel?) -> [String] {
        var parts: [String] = []
        if let params = model.paramsString, !params.isEmpty {
            parts.append(params)
        }
        if let quant = model.quantization, !quant.isEmpty {
            parts.append(quant)
        }
        if let size = model.sizeBytes {
            parts.append(ByteDisplayFormatter.string(fromBytes: size))
        }
        if let ctx = loaded?.contextLength {
            parts.append("ctx \(formatContextLength(ctx))")
        } else if let maxCtx = model.maxContextLength {
            parts.append("최대 ctx \(formatContextLength(maxCtx))")
        }
        if model.vision {
            parts.append("Vision")
        }
        return parts
    }

    private func formatContextLength(_ ctx: Int) -> String {
        LMSContextPresets.label(ctx)
    }

    // MARK: - 4. OpenCode Integration Status

    @ViewBuilder
    private func openCodeCard(opencode: OpenCodeStatus) -> some View {
        let badge = openCodeBadge(opencode)

        VStack(alignment: .leading, spacing: 6) {
            SectionHeaderRow(title: "OpenCode 연동")

            HStack(spacing: 8) {
                Image(systemName: badge.icon)
                    .font(.callout)
                    .foregroundColor(badge.color)
                    .frame(width: 18)

                VStack(alignment: .leading, spacing: 1) {
                    Text("OpenCode 설정")
                        .font(.callout.weight(.medium))
                    Text(abbreviateHomePath(opencode.configPath))
                        .font(.caption2.monospaced())
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }

                Spacer(minLength: 4)

                Text(badge.label)
                    .font(.caption2.weight(.semibold))
                    .foregroundColor(badge.color)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(badge.color.opacity(0.14), in: Capsule())
            }
            .padding(10)
            .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
    }

    private func openCodeBadge(_ status: OpenCodeStatus) -> (label: String, color: Color, icon: String) {
        if !status.exists {
            return ("미설정", .secondary, "doc.badge.ellipsis")
        }
        if !status.readable {
            return ("읽기 불가", .orange, "lock.doc")
        }
        if status.validJson == true {
            return ("연동 정상", .green, "checkmark.seal.fill")
        }
        return ("JSON 오류", .red, "exclamationmark.triangle.fill")
    }

    private func abbreviateHomePath(_ path: String) -> String {
        PathDisplay.abbreviateHome(path)
    }
}
