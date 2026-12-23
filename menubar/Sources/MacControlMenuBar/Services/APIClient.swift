import Foundation

enum APIClientError: LocalizedError, Sendable {
    case invalidURL(String)
    case offline(String)
    case serverError(statusCode: Int, code: String, message: String)
    case decodingFailed(String)

    var errorDescription: String? {
        switch self {
        case .invalidURL(let raw):
            return "잘못된 서버 주소입니다: \(raw)"
        case .offline(let detail):
            return detail
        case .serverError(_, _, let message):
            return message
        case .decodingFailed(let detail):
            return "서버 응답을 해석하지 못했습니다 (\(detail))."
        }
    }

    var isOffline: Bool {
        if case .offline = self {
            return true
        }
        return false
    }
}

final class MacControlAPIClient: Sendable {
    private let session: URLSession
    private let decoder: JSONDecoder
    private let encoder: JSONEncoder

    init() {
        let config = URLSessionConfiguration.ephemeral
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.httpCookieAcceptPolicy = .never
        config.timeoutIntervalForRequest = 10
        config.timeoutIntervalForResource = 150
        self.session = URLSession(configuration: config)
        self.decoder = JSONDecoder()
        self.encoder = JSONEncoder()
    }

    // MARK: - Core API

    func fetchHealth(baseURL: URL) async throws -> HealthResponse {
        try await requestJSON(
            baseURL: baseURL,
            path: "/api/health",
            method: "GET",
            timeout: 5
        )
    }

    // MARK: - Module 1: game_storage

    func fetchGameStorageOverview(
        baseURL: URL,
        refreshSizes: Bool = false
    ) async throws -> GameStorageOverviewResponse {
        var queryItems: [URLQueryItem] = []
        if refreshSizes {
            queryItems.append(URLQueryItem(name: "refresh_sizes", value: "true"))
        }
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/overview",
            queryItems: queryItems,
            method: "GET",
            timeout: 12
        )
    }

    func launchApp(baseURL: URL, appID: String) async throws -> LaunchAppResponse {
        let encodedID = encodePathSegment(appID)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/apps/\(encodedID)/launch",
            method: "POST",
            bodyData: Data("{}".utf8),
            timeout: 10
        )
    }

    func ejectVolumeDryRun(
        baseURL: URL,
        volumeID: String,
        stopWine: Bool = true,
        forceKillTimeoutSec: Double = 5
    ) async throws -> EjectDryRunResponse {
        let encodedID = encodePathSegment(volumeID)
        let payload = EjectRequestBody(
            dryRun: true,
            confirm: nil,
            stopWine: stopWine,
            forceKillTimeoutSec: forceKillTimeoutSec
        )
        let body = try encoder.encode(payload)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/volumes/\(encodedID)/eject",
            method: "POST",
            bodyData: body,
            timeout: 12
        )
    }

    func ejectVolumeConfirm(
        baseURL: URL,
        volumeID: String,
        stopWine: Bool = true,
        forceKillTimeoutSec: Double = 5
    ) async throws -> EjectExecuteResponse {
        let encodedID = encodePathSegment(volumeID)
        let payload = EjectRequestBody(
            dryRun: false,
            confirm: true,
            stopWine: stopWine,
            forceKillTimeoutSec: forceKillTimeoutSec
        )
        let body = try encoder.encode(payload)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/volumes/\(encodedID)/eject",
            method: "POST",
            bodyData: body,
            timeout: 25
        )
    }

    // MARK: - Module 1: Apps / Volumes CRUD

    func addApp(baseURL: URL, request: AddAppRequest) async throws -> AddAppResponse {
        let body = try encoder.encode(request)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/apps",
            method: "POST",
            bodyData: body,
            timeout: 10
        )
    }

    func deleteApp(baseURL: URL, appID: String) async throws -> DeleteResourceResponse {
        try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/apps/\(encodePathSegment(appID))",
            method: "DELETE",
            timeout: 10
        )
    }

    func addVolume(baseURL: URL, request: AddVolumeRequest) async throws -> AddVolumeResponse {
        let body = try encoder.encode(request)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/volumes",
            method: "POST",
            bodyData: body,
            timeout: 10
        )
    }

    func discoverVolumes(baseURL: URL) async throws -> DiscoverVolumesResponse {
        try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/volumes/discover",
            method: "GET",
            timeout: 10
        )
    }

    func deleteVolume(baseURL: URL, volumeID: String) async throws -> DeleteResourceResponse {
        try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/volumes/\(encodePathSegment(volumeID))",
            method: "DELETE",
            timeout: 10
        )
    }

    // MARK: - Module 1: Cleanup (preview -> dry_run -> confirm)

    func fetchCleanupPreview(baseURL: URL) async throws -> CleanupPreviewResponse {
        try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/cleanup/preview",
            method: "GET",
            timeout: 30
        )
    }

    func cleanupDryRun(baseURL: URL, targetIDs: [String]) async throws -> CleanupDryRunResponse {
        let body = try encoder.encode(CleanupRunRequest(dryRun: true, confirm: nil, targetIds: targetIDs))
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/cleanup/run",
            method: "POST",
            bodyData: body,
            timeout: 30
        )
    }

    func cleanupConfirm(baseURL: URL, targetIDs: [String]) async throws -> CleanupExecuteResponse {
        let body = try encoder.encode(CleanupRunRequest(dryRun: false, confirm: true, targetIds: targetIDs))
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/game-storage/cleanup/run",
            method: "POST",
            bodyData: body,
            timeout: 120
        )
    }

    // MARK: - Module 2: system_ai

    func fetchSystemAIOverview(baseURL: URL) async throws -> SystemAIOverviewResponse {
        try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/system-ai/overview",
            method: "GET",
            timeout: 20
        )
    }

    func controlLMSServer(
        baseURL: URL,
        action: String
    ) async throws -> LMSServerControlResponse {
        let body = try encoder.encode(LMSServerControlRequest(action: action))
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/system-ai/lms/server",
            method: "POST",
            bodyData: body,
            timeout: 35
        )
    }

    func loadLMSModel(
        baseURL: URL,
        modelKey: String,
        contextLength: Int = 32768
    ) async throws -> LMSModelControlResponse {
        let payload = LMSModelLoadRequest(modelKey: modelKey, contextLength: contextLength)
        let body = try encoder.encode(payload)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/system-ai/lms/model",
            method: "POST",
            bodyData: body,
            timeout: 130
        )
    }

    func unloadLMSModel(
        baseURL: URL,
        modelKey: String
    ) async throws -> LMSModelControlResponse {
        let payload = LMSModelUnloadRequest(modelKey: modelKey, all: nil)
        let body = try encoder.encode(payload)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/system-ai/lms/model",
            method: "POST",
            bodyData: body,
            timeout: 35
        )
    }

    func unloadAllLMSModels(baseURL: URL) async throws -> LMSModelControlResponse {
        let payload = LMSModelUnloadRequest(modelKey: nil, all: true)
        let body = try encoder.encode(payload)
        return try await requestJSON(
            baseURL: baseURL,
            path: "/api/modules/system-ai/lms/model",
            method: "POST",
            bodyData: body,
            timeout: 35
        )
    }

    // MARK: - Extensible Module Probe (for future modules)

    func fetchGenericModuleOverview(
        baseURL: URL,
        apiPrefix: String
    ) async throws -> [String: JSONValue] {
        let trimmed = apiPrefix.hasSuffix("/") ? String(apiPrefix.dropLast()) : apiPrefix
        return try await requestJSON(
            baseURL: baseURL,
            path: "\(trimmed)/overview",
            method: "GET",
            timeout: 8
        )
    }

    // MARK: - Internal HTTP Helper

    private func encodePathSegment(_ segment: String) -> String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/")
        return segment.addingPercentEncoding(withAllowedCharacters: allowed) ?? segment
    }

    private func requestJSON<T: Decodable>(
        baseURL: URL,
        path: String,
        queryItems: [URLQueryItem] = [],
        method: String,
        bodyData: Data? = nil,
        timeout: TimeInterval
    ) async throws -> T {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            throw APIClientError.invalidURL(baseURL.absoluteString)
        }
        components.path = path
        if !queryItems.isEmpty {
            components.queryItems = queryItems
        }
        guard let url = components.url else {
            throw APIClientError.invalidURL("\(baseURL.absoluteString)\(path)")
        }

        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")

        // Ensure CSRF / Content-Type / Content-Length compliance for backend/server.py:
        // - Always set Content-Type: application/json on POST/PUT/PATCH (and DELETE header-only)
        // - Provide explicit httpBody so URLSession sets Content-Length (never Transfer-Encoding: chunked)
        // - Do not send Origin or Sec-Fetch-Site headers; URLSession sends accurate local Host header
        if method == "POST" || method == "PUT" || method == "PATCH" {
            let payload = bodyData ?? Data("{}".utf8)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = payload
        } else if method == "DELETE" {
            // backend/server.py does not read DELETE bodies; send the JSON media type without a body
            // so no unread bytes linger on a keep-alive connection.
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch let urlError as URLError {
            throw mapURLError(urlError)
        } catch {
            throw APIClientError.offline(error.localizedDescription)
        }

        guard let httpResponse = response as? HTTPURLResponse else {
            throw APIClientError.offline("서버로부터 유효한 HTTP 응답을 받지 못했습니다.")
        }

        if !(200..<300).contains(httpResponse.statusCode) {
            if let envelope = try? decoder.decode(APIErrorEnvelope.self, from: data) {
                throw APIClientError.serverError(
                    statusCode: httpResponse.statusCode,
                    code: envelope.error.code,
                    message: localizeBackendError(
                        code: envelope.error.code,
                        fallback: envelope.error.message
                    )
                )
            }
            throw APIClientError.serverError(
                statusCode: httpResponse.statusCode,
                code: "http_\(httpResponse.statusCode)",
                message: "서버 오류 (HTTP \(httpResponse.statusCode))"
            )
        }

        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw APIClientError.decodingFailed(error.localizedDescription)
        }
    }

    private func mapURLError(_ error: URLError) -> APIClientError {
        switch error.code {
        case .cannotConnectToHost, .networkConnectionLost, .notConnectedToInternet:
            return .offline("코어 서버가 실행 중이 아니거나 연결이 거부되었습니다.")
        case .timedOut:
            return .offline("코어 서버 응답 시간이 초과되었습니다.")
        case .cannotFindHost, .dnsLookupFailed:
            return .offline("지정한 호스트 주소를 찾을 수 없습니다.")
        default:
            return .offline("네트워크 연결 오류: \(error.localizedDescription)")
        }
    }

    private func localizeBackendError(code: String, fallback: String) -> String {
        switch code {
        case "app_not_installed":
            return "앱이 설치되어 있지 않습니다. (\(fallback))"
        case "volume_not_mounted":
            return "볼륨이 현재 마운트되어 있지 않습니다."
        case "volume_not_ejectable":
            return "추출할 수 없는 시스템 볼륨입니다."
        case "eject_failed":
            return "볼륨 추출에 실패했습니다. 다른 프로그램이 파일을 사용 중인지 확인해 주세요."
        case "launch_failed":
            return "앱 실행에 실패했습니다. (\(fallback))"
        case "module_disabled":
            return "해당 모듈이 서버에서 비활성화되어 있습니다."
        case "host_forbidden":
            return "허용되지 않은 Host 헤더입니다. 연결 주소(127.0.0.1 등)를 확인해 주세요."
        case "client_ip_forbidden":
            return "허용되지 않은 클라이언트 IP입니다."
        case "lms_not_installed":
            return "LM Studio CLI(lms)가 설치되어 있지 않습니다."
        case "lms_timeout":
            return "LM Studio 명령 응답 시간이 초과되었습니다."
        case "lms_command_failed":
            return "LM Studio 명령 실행에 실패했습니다. (\(fallback))"
        case "model_not_installed":
            return "설치된 모델 목록에 없는 모델입니다."
        case "model_not_loaded":
            return "현재 메모리에 로드되어 있지 않은 모델입니다."
        case "invalid_model_key":
            return "유효하지 않은 모델 키입니다."
        case "invalid_context_length":
            return "컨텍스트 길이는 2048~131072 사이여야 합니다."
        case "invalid_action":
            return "지원하지 않는 작업 요청입니다."
        case "confirm_required":
            return "안전 확인이 필요합니다. 미리보기 확인 후 다시 시도해 주세요."
        case "duplicate_id":
            return "이미 동일한 ID가 등록되어 있습니다."
        case "duplicate_path":
            return "이미 동일한 경로의 볼륨이 등록되어 있습니다."
        case "invalid_app_path":
            return "유효한 .app 경로가 아닙니다. (/Applications, ~/Applications, /Volumes 하위 .app만 허용) — \(fallback)"
        case "invalid_data_path":
            return "허용되지 않은 데이터 폴더 경로입니다. — \(fallback)"
        case "invalid_volume_path":
            return "볼륨 경로는 '/' (추출 불가) 또는 '/Volumes/<볼륨명>' 형식만 허용됩니다."
        case "invalid_volume":
            return "루트 볼륨('/')은 추출 가능으로 설정할 수 없습니다."
        case "invalid_volume_id":
            return "선택한 연결 볼륨을 찾을 수 없습니다."
        case "invalid_id":
            return "ID는 영문 소문자, 숫자, '-', '_'만 사용할 수 있습니다."
        case "path_traversal":
            return "상위 경로 이동('..')은 보안상 허용되지 않습니다."
        case "symlink_escape", "symlink_forbidden":
            return "심볼릭 링크 경로는 보안상 허용되지 않습니다."
        case "protected_path":
            return "보호된 시스템 경로입니다."
        case "arbitrary_path_forbidden":
            return "임의 경로 삭제는 보안상 차단됩니다."
        case "target_not_allowed":
            return "허용 목록에 등록되지 않은 정리 대상입니다."
        case "not_found":
            return "요청한 항목을 찾을 수 없습니다."
        case "unsupported_media_type":
            return "JSON 형식(Content-Type: application/json) 요청만 허용됩니다."
        default:
            return fallback
        }
    }
}
