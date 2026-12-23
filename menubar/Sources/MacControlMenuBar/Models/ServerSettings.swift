import Foundation

struct ServerSettings: Equatable, Sendable {
    static let defaultHost = "127.0.0.1"
    static let defaultPort = 8765
    static let defaultPollIntervalSeconds = 15

    private static let hostKey = "macControl.serverHost"
    private static let portKey = "macControl.serverPort"
    private static let pollIntervalKey = "macControl.pollIntervalSeconds"

    var host: String
    var port: Int
    var pollIntervalSeconds: Int

    init(
        host: String = ServerSettings.defaultHost,
        port: Int = ServerSettings.defaultPort,
        pollIntervalSeconds: Int = ServerSettings.defaultPollIntervalSeconds
    ) {
        self.host = host
        self.port = port
        self.pollIntervalSeconds = pollIntervalSeconds
    }

    static func load(from defaults: UserDefaults = .standard) -> ServerSettings {
        let savedHost = defaults.string(forKey: hostKey) ?? defaultHost
        let savedPort = defaults.object(forKey: portKey) as? Int ?? defaultPort
        let savedPoll = defaults.object(forKey: pollIntervalKey) as? Int ?? defaultPollIntervalSeconds

        let normalizedHost = sanitizeHost(savedHost)
        let validHost = normalizedHost.isEmpty ? defaultHost : normalizedHost
        let validPort = (1...65535).contains(savedPort) ? savedPort : defaultPort
        let validPoll = [0, 10, 15, 30, 60].contains(savedPoll) ? savedPoll : defaultPollIntervalSeconds

        return ServerSettings(host: validHost, port: validPort, pollIntervalSeconds: validPoll)
    }

    func save(to defaults: UserDefaults = .standard) {
        defaults.set(host, forKey: Self.hostKey)
        defaults.set(port, forKey: Self.portKey)
        defaults.set(pollIntervalSeconds, forKey: Self.pollIntervalKey)
    }

    /// Returns bracketed host if raw IPv6 address (e.g. `::1` -> `[::1]`).
    var formattedHostForURL: String {
        let trimmed = host.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.contains(":") && !trimmed.hasPrefix("[") && !trimmed.hasSuffix("]") {
            return "[\(trimmed)]"
        }
        return trimmed
    }

    var displayAddress: String {
        "http://\(formattedHostForURL):\(port)"
    }

    var baseURL: URL? {
        URL(string: displayAddress)
    }

    static func sanitizeHost(_ raw: String) -> String {
        var value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if value.lowercased().hasPrefix("http://") {
            value = String(value.dropFirst(7))
        } else if value.lowercased().hasPrefix("https://") {
            value = String(value.dropFirst(8))
        }
        while value.hasSuffix("/") {
            value.removeLast()
        }
        if value.hasPrefix("[") && value.hasSuffix("]") {
            value = String(value.dropFirst().dropLast())
        }
        return value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    enum ValidationResult: Equatable {
        case valid(host: String, port: Int)
        case invalid(String)
    }

    static func validate(hostRaw: String, portRaw: String) -> ValidationResult {
        let host = sanitizeHost(hostRaw)
        guard !host.isEmpty else {
            return .invalid("호스트 주소를 입력해 주세요 (예: 127.0.0.1).")
        }

        let forbiddenChars = CharacterSet(charactersIn: " /\\@\t\r\n?#")
        if host.rangeOfCharacter(from: forbiddenChars) != nil {
            return .invalid("호스트 주소에 공백이나 경로 문자를 포함할 수 없습니다.")
        }

        // Reject IPv4/hostname with embedded port in host field (IPv6 has multiple colons).
        let colonCount = host.filter { $0 == ":" }.count
        if colonCount == 1 {
            return .invalid("포트 번호는 아래 포트 입력란에 따로 입력해 주세요.")
        }

        let trimmedPort = portRaw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let port = Int(trimmedPort), (1...65535).contains(port) else {
            return .invalid("포트 번호는 1~65535 사이의 숫자여야 합니다.")
        }

        let candidate = ServerSettings(host: host, port: port)
        guard candidate.baseURL != nil else {
            return .invalid("올바른 서버 주소 형식이 아닙니다.")
        }

        return .valid(host: host, port: port)
    }
}
