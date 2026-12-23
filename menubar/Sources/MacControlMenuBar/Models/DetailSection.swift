import Foundation

/// Sections of the native detail window (opened from the menu bar popover or by re-clicking the app icon).
enum DetailSection: String, CaseIterable, Identifiable, Hashable, Sendable {
    case overview
    case apps
    case volumes
    case cleanup
    case system
    case localAI
    case settings

    var id: String { rawValue }

    var title: String {
        switch self {
        case .overview: return "개요"
        case .apps: return "앱"
        case .volumes: return "볼륨 · SD카드"
        case .cleanup: return "임시 파일 정리"
        case .system: return "시스템 리소스"
        case .localAI: return "로컬 AI"
        case .settings: return "설정"
        }
    }

    var symbolName: String {
        switch self {
        case .overview: return "square.grid.2x2"
        case .apps: return "gamecontroller"
        case .volumes: return "sdcard"
        case .cleanup: return "trash"
        case .system: return "gauge.with.dots.needle.33percent"
        case .localAI: return "sparkles"
        case .settings: return "gearshape"
        }
    }

    /// Backend module required for the section (nil = always available).
    var requiredModuleID: String? {
        switch self {
        case .apps, .volumes, .cleanup: return "game_storage"
        case .system, .localAI: return "system_ai"
        case .overview, .settings: return nil
        }
    }
}

/// Live metric rendered next to the menu bar icon (RunCat style).
enum MenuBarMetric: String, CaseIterable, Identifiable, Sendable {
    case memory
    case cpu
    case none

    var id: String { rawValue }

    var label: String {
        switch self {
        case .memory: return "RAM %"
        case .cpu: return "CPU 부하"
        case .none: return "아이콘만"
        }
    }

    static let defaultsKey = "MacControl.menuBarMetric"

    static func load() -> MenuBarMetric {
        guard let raw = UserDefaults.standard.string(forKey: defaultsKey),
              let value = MenuBarMetric(rawValue: raw) else {
            return .memory
        }
        return value
    }
}

enum LMSContextPresets {
    static let all: [Int] = [2048, 4096, 8192, 16384, 32768, 65536, 131072]

    static func options(for model: LMSInstalledModel) -> [Int] {
        let maxCtx: Int
        if let raw = model.maxContextLength {
            maxCtx = min(131072, max(2048, raw))
        } else {
            maxCtx = 131072
        }
        let filtered = all.filter { $0 <= maxCtx }
        return filtered.isEmpty ? [2048] : filtered
    }

    static func defaultValue(for model: LMSInstalledModel) -> Int {
        let opts = options(for: model)
        if opts.contains(32768) { return 32768 }
        if opts.contains(16384) { return 16384 }
        return opts.last ?? 2048
    }

    static func label(_ ctx: Int) -> String {
        if ctx >= 1024 && ctx % 1024 == 0 {
            return "\(ctx / 1024)K"
        }
        return "\(ctx)"
    }
}
