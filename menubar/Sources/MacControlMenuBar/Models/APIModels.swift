import Foundation

// MARK: - API Error Envelope

struct APIErrorEnvelope: Decodable, Sendable {
    let ok: Bool
    let error: APIErrorDetail
}

struct APIErrorDetail: Decodable, Sendable {
    let code: String
    let message: String
}

// MARK: - Core Health API (/api/health)

struct HealthResponse: Decodable, Sendable {
    let ok: Bool
    let service: String
    let version: String
    let status: String
    let enabledModules: [String]
    let availableModules: [String: ModuleStatusInfo]
    let timestamp: String

    enum CodingKeys: String, CodingKey {
        case ok
        case service
        case version
        case status
        case enabledModules = "enabled_modules"
        case availableModules = "available_modules"
        case timestamp
    }
}

struct ModuleStatusInfo: Decodable, Sendable, Equatable {
    let enabled: Bool
    let apiPrefix: String
    let status: String
    let error: String?

    enum CodingKeys: String, CodingKey {
        case enabled
        case apiPrefix = "api_prefix"
        case status
        case error
    }
}

// MARK: - Dynamic Module Descriptor

struct ControlModule: Identifiable, Equatable, Sendable {
    let id: String
    let displayName: String
    let symbolName: String
    let apiPrefix: String
    let status: String
    let enabled: Bool
    let error: String?

    static func make(id: String, info: ModuleStatusInfo?) -> ControlModule {
        switch id {
        case "game_storage":
            return ControlModule(
                id: id,
                displayName: "게임 · SD카드",
                symbolName: "internaldrive.fill",
                apiPrefix: info?.apiPrefix ?? "/api/modules/game-storage",
                status: info?.status ?? "active",
                enabled: info?.enabled ?? true,
                error: info?.error
            )
        case "system_ai":
            return ControlModule(
                id: id,
                displayName: "시스템 · AI",
                symbolName: "cpu",
                apiPrefix: info?.apiPrefix ?? "/api/modules/system-ai",
                status: info?.status ?? "active",
                enabled: info?.enabled ?? true,
                error: info?.error
            )
        default:
            return ControlModule(
                id: id,
                displayName: id,
                symbolName: "puzzlepiece.extension",
                apiPrefix: info?.apiPrefix ?? "/api/modules/\(id)",
                status: info?.status ?? "active",
                enabled: info?.enabled ?? true,
                error: info?.error
            )
        }
    }
}

// MARK: - Module 1: game_storage API

struct GameStorageOverviewResponse: Decodable, Equatable, Sendable {
    let ok: Bool
    let volumes: [VolumeItem]
    let apps: [AppItem]
    let processes: [ProcessItem]
    let summary: OverviewSummary
}

struct VolumeItem: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let name: String
    let path: String
    let ejectable: Bool
    let mounted: Bool
    let totalBytes: Int64?
    let usedBytes: Int64?
    let freeBytes: Int64?
    let usedPercent: Double?

    enum CodingKeys: String, CodingKey {
        case id
        case name
        case path
        case ejectable
        case mounted
        case totalBytes = "total_bytes"
        case usedBytes = "used_bytes"
        case freeBytes = "free_bytes"
        case usedPercent = "used_percent"
    }
}

struct AppItem: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let name: String
    let appPath: String
    let dataPath: String?
    let volumeId: String?
    let category: String
    let installed: Bool
    let dataExists: Bool
    let dataSizeBytes: Int64?
    let running: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case name
        case appPath = "app_path"
        case dataPath = "data_path"
        case volumeId = "volume_id"
        case category
        case installed
        case dataExists = "data_exists"
        case dataSizeBytes = "data_size_bytes"
        case running
    }
}

struct ProcessItem: Decodable, Identifiable, Equatable, Sendable {
    let pid: Int
    let name: String
    let command: String
    let kind: String
    let appId: String?
    let usingVolumes: [String]

    var id: Int { pid }

    enum CodingKeys: String, CodingKey {
        case pid
        case name
        case command
        case kind
        case appId = "app_id"
        case usingVolumes = "using_volumes"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        pid = try container.decode(Int.self, forKey: .pid)
        name = try container.decodeIfPresent(String.self, forKey: .name) ?? "unknown"
        command = try container.decodeIfPresent(String.self, forKey: .command) ?? ""
        kind = try container.decodeIfPresent(String.self, forKey: .kind) ?? "other"
        appId = try container.decodeIfPresent(String.self, forKey: .appId)
        usingVolumes = try container.decodeIfPresent([String].self, forKey: .usingVolumes) ?? []
    }
}

struct OverviewSummary: Decodable, Equatable, Sendable {
    let totalVolumes: Int
    let mountedVolumes: Int
    let totalApps: Int
    let installedApps: Int
    let runningProcesses: Int
    let totalGameDataBytes: Int64

    enum CodingKeys: String, CodingKey {
        case totalVolumes = "total_volumes"
        case mountedVolumes = "mounted_volumes"
        case totalApps = "total_apps"
        case installedApps = "installed_apps"
        case runningProcesses = "running_processes"
        case totalGameDataBytes = "total_game_data_bytes"
    }
}

// MARK: - Launch App API

struct LaunchAppResponse: Decodable, Sendable {
    let ok: Bool
    let appId: String
    let name: String
    let appPath: String
    let launched: Bool

    enum CodingKeys: String, CodingKey {
        case ok
        case appId = "app_id"
        case name
        case appPath = "app_path"
        case launched
    }
}

// MARK: - Eject Volume API

struct EjectRequestBody: Encodable, Sendable {
    let dryRun: Bool
    let confirm: Bool?
    let stopWine: Bool
    let forceKillTimeoutSec: Double

    enum CodingKeys: String, CodingKey {
        case dryRun = "dry_run"
        case confirm
        case stopWine = "stop_wine"
        case forceKillTimeoutSec = "force_kill_timeout_sec"
    }
}

struct EjectVolumeMeta: Decodable, Sendable {
    let id: String
    let name: String
    let path: String
    let ejectable: Bool
}

struct EjectDryRunResponse: Decodable, Sendable {
    let ok: Bool
    let dryRun: Bool
    let executed: Bool
    let volume: EjectVolumeMeta
    let mounted: Bool
    let wineProcessesToStop: [ProcessItem]
    let otherBlockingProcesses: [ProcessItem]
    let plannedActions: [String]

    enum CodingKeys: String, CodingKey {
        case ok
        case dryRun = "dry_run"
        case executed
        case volume
        case mounted
        case wineProcessesToStop = "wine_processes_to_stop"
        case otherBlockingProcesses = "other_blocking_processes"
        case plannedActions = "planned_actions"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        ok = try container.decode(Bool.self, forKey: .ok)
        dryRun = try container.decodeIfPresent(Bool.self, forKey: .dryRun) ?? true
        executed = try container.decodeIfPresent(Bool.self, forKey: .executed) ?? false
        volume = try container.decode(EjectVolumeMeta.self, forKey: .volume)
        mounted = try container.decode(Bool.self, forKey: .mounted)
        wineProcessesToStop = try container.decodeIfPresent([ProcessItem].self, forKey: .wineProcessesToStop) ?? []
        otherBlockingProcesses = try container.decodeIfPresent([ProcessItem].self, forKey: .otherBlockingProcesses) ?? []
        plannedActions = try container.decodeIfPresent([String].self, forKey: .plannedActions) ?? []
    }
}

struct StoppedProcessItem: Decodable, Sendable {
    let pid: Int
    let name: String
    let signal: String
    let terminated: Bool
}

struct EjectCommandResult: Decodable, Sendable {
    let success: Bool
    let returncode: Int?
    let stdout: String?
    let stderr: String?
}

struct EjectExecuteResponse: Decodable, Sendable {
    let ok: Bool
    let dryRun: Bool
    let executed: Bool
    let volumeId: String
    let volumePath: String
    let stoppedProcesses: [StoppedProcessItem]
    let ejectResult: EjectCommandResult

    enum CodingKeys: String, CodingKey {
        case ok
        case dryRun = "dry_run"
        case executed
        case volumeId = "volume_id"
        case volumePath = "volume_path"
        case stoppedProcesses = "stopped_processes"
        case ejectResult = "eject_result"
    }
}

// MARK: - Apps / Volumes CRUD API

struct AddAppRequest: Encodable, Sendable {
    let name: String
    let appPath: String
    let dataPath: String?
    let volumeId: String?
    let category: String
    let id: String?

    enum CodingKeys: String, CodingKey {
        case name
        case appPath = "app_path"
        case dataPath = "data_path"
        case volumeId = "volume_id"
        case category
        case id
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(name, forKey: .name)
        try container.encode(appPath, forKey: .appPath)
        try container.encode(category, forKey: .category)
        try container.encodeIfPresent(dataPath, forKey: .dataPath)
        try container.encodeIfPresent(volumeId, forKey: .volumeId)
        try container.encodeIfPresent(id, forKey: .id)
    }
}

struct DiscoveredVolumeUsage: Decodable, Equatable, Sendable {
    let totalBytes: Int64?
    let freeBytes: Int64?

    enum CodingKeys: String, CodingKey {
        case totalBytes = "total_bytes"
        case freeBytes = "free_bytes"
    }
}

/// Mounted external disk under /Volumes that is not registered yet (GET volumes/discover).
struct DiscoveredVolume: Decodable, Identifiable, Equatable, Sendable {
    let name: String
    let path: String
    let ejectable: Bool
    let diskUsage: DiscoveredVolumeUsage?

    var id: String { path }

    enum CodingKeys: String, CodingKey {
        case name
        case path
        case ejectable
        case diskUsage = "disk_usage"
    }
}

struct DiscoverVolumesResponse: Decodable, Equatable, Sendable {
    let ok: Bool
    let candidates: [DiscoveredVolume]
}

struct AddVolumeRequest: Encodable, Sendable {
    let name: String
    let path: String
    let ejectable: Bool
    let id: String?

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(name, forKey: .name)
        try container.encode(path, forKey: .path)
        try container.encode(ejectable, forKey: .ejectable)
        try container.encodeIfPresent(id, forKey: .id)
    }

    enum CodingKeys: String, CodingKey {
        case name
        case path
        case ejectable
        case id
    }
}

struct RegisteredAppEntry: Decodable, Sendable {
    let id: String
    let name: String
    let appPath: String

    enum CodingKeys: String, CodingKey {
        case id
        case name
        case appPath = "app_path"
    }
}

struct RegisteredVolumeEntry: Decodable, Sendable {
    let id: String
    let name: String
    let path: String
}

struct AddAppResponse: Decodable, Sendable {
    let ok: Bool
    let app: RegisteredAppEntry
}

struct AddVolumeResponse: Decodable, Sendable {
    let ok: Bool
    let volume: RegisteredVolumeEntry
}

struct DeleteResourceResponse: Decodable, Sendable {
    let ok: Bool
    let deletedId: String

    enum CodingKeys: String, CodingKey {
        case ok
        case deletedId = "deleted_id"
    }
}

// MARK: - Cleanup API (preview -> confirm)

struct CleanupTargetPreview: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let name: String
    let path: String
    let description: String
    let exists: Bool
    let fileCount: Int
    let sizeBytes: Int64
    let error: String?

    enum CodingKeys: String, CodingKey {
        case id
        case name
        case path
        case description
        case exists
        case fileCount = "file_count"
        case sizeBytes = "size_bytes"
        case error
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        name = try container.decodeIfPresent(String.self, forKey: .name) ?? id
        path = try container.decodeIfPresent(String.self, forKey: .path) ?? ""
        description = try container.decodeIfPresent(String.self, forKey: .description) ?? ""
        exists = try container.decodeIfPresent(Bool.self, forKey: .exists) ?? false
        fileCount = try container.decodeIfPresent(Int.self, forKey: .fileCount) ?? 0
        sizeBytes = try container.decodeIfPresent(Int64.self, forKey: .sizeBytes) ?? 0
        error = try container.decodeIfPresent(String.self, forKey: .error)
    }
}

struct CleanupPreviewResponse: Decodable, Equatable, Sendable {
    let ok: Bool
    let targets: [CleanupTargetPreview]
    let totalFiles: Int
    let totalSizeBytes: Int64

    enum CodingKeys: String, CodingKey {
        case ok
        case targets
        case totalFiles = "total_files"
        case totalSizeBytes = "total_size_bytes"
    }
}

struct CleanupRunRequest: Encodable, Sendable {
    let dryRun: Bool
    let confirm: Bool?
    let targetIds: [String]

    enum CodingKeys: String, CodingKey {
        case dryRun = "dry_run"
        case confirm
        case targetIds = "target_ids"
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(dryRun, forKey: .dryRun)
        try container.encodeIfPresent(confirm, forKey: .confirm)
        try container.encode(targetIds, forKey: .targetIds)
    }
}

struct CleanupDryRunResponse: Decodable, Sendable {
    let ok: Bool
    let dryRun: Bool
    let executed: Bool
    let targets: [CleanupTargetPreview]
    let totalFiles: Int
    let totalSizeBytes: Int64

    enum CodingKeys: String, CodingKey {
        case ok
        case dryRun = "dry_run"
        case executed
        case targets
        case totalFiles = "total_files"
        case totalSizeBytes = "total_size_bytes"
    }
}

struct CleanupRunResult: Decodable, Sendable {
    let id: String
    let path: String
    let existed: Bool
    let deletedFiles: Int
    let freedBytes: Int64
    let errors: [String]

    enum CodingKeys: String, CodingKey {
        case id
        case path
        case existed
        case deletedFiles = "deleted_files"
        case freedBytes = "freed_bytes"
        case errors
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        path = try container.decodeIfPresent(String.self, forKey: .path) ?? ""
        existed = try container.decodeIfPresent(Bool.self, forKey: .existed) ?? false
        deletedFiles = try container.decodeIfPresent(Int.self, forKey: .deletedFiles) ?? 0
        freedBytes = try container.decodeIfPresent(Int64.self, forKey: .freedBytes) ?? 0
        errors = (try? container.decodeIfPresent([String].self, forKey: .errors)) ?? []
    }
}

struct CleanupExecuteResponse: Decodable, Sendable {
    let ok: Bool
    let dryRun: Bool
    let executed: Bool
    let results: [CleanupRunResult]
    let totalDeletedFiles: Int
    let totalFreedBytes: Int64

    enum CodingKeys: String, CodingKey {
        case ok
        case dryRun = "dry_run"
        case executed
        case results
        case totalDeletedFiles = "total_deleted_files"
        case totalFreedBytes = "total_freed_bytes"
    }
}

// MARK: - Module 2: system_ai API

struct SystemAIOverviewResponse: Decodable, Equatable, Sendable {
    let ok: Bool
    let system: SystemResourcesInfo
    let lms: LMSInfo
    let opencode: OpenCodeStatus
    let summary: SystemAISummary
}

struct SystemResourcesInfo: Decodable, Equatable, Sendable {
    let hostname: String
    let uptimeSeconds: Int
    let uptimeHuman: String
    let cpu: CPUInfo
    let memory: MemoryInfo

    enum CodingKeys: String, CodingKey {
        case hostname
        case uptimeSeconds = "uptime_seconds"
        case uptimeHuman = "uptime_human"
        case cpu
        case memory
    }
}

struct CPUInfo: Decodable, Equatable, Sendable {
    let chip: String
    let cores: Int
    let loadAvg: LoadAvgInfo

    enum CodingKeys: String, CodingKey {
        case chip
        case cores
        case loadAvg = "load_avg"
    }
}

struct LoadAvgInfo: Decodable, Equatable, Sendable {
    let oneMin: Double
    let fiveMin: Double
    let fifteenMin: Double

    enum CodingKeys: String, CodingKey {
        case oneMin = "1m"
        case fiveMin = "5m"
        case fifteenMin = "15m"
    }
}

struct MemoryInfo: Decodable, Equatable, Sendable {
    let totalBytes: Int64
    let usedBytes: Int64
    let freeBytes: Int64
    let usedPercent: Double
    let pressureLevel: String
    let pageSizeBytes: Int
    let breakdownBytes: MemoryBreakdownBytes

    enum CodingKeys: String, CodingKey {
        case totalBytes = "total_bytes"
        case usedBytes = "used_bytes"
        case freeBytes = "free_bytes"
        case usedPercent = "used_percent"
        case pressureLevel = "pressure_level"
        case pageSizeBytes = "page_size_bytes"
        case breakdownBytes = "breakdown_bytes"
    }
}

struct MemoryBreakdownBytes: Decodable, Equatable, Sendable {
    let active: Int64
    let inactive: Int64
    let wired: Int64
    let compressed: Int64
    let free: Int64
}

struct LMSInfo: Decodable, Equatable, Sendable {
    let installed: Bool
    let binaryPath: String?
    let server: LMSServerStatus
    let installedModels: [LMSInstalledModel]
    let loadedModels: [LMSLoadedModel]
    let errors: [String]

    enum CodingKeys: String, CodingKey {
        case installed
        case binaryPath = "binary_path"
        case server
        case installedModels = "installed_models"
        case loadedModels = "loaded_models"
        case errors
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        installed = try container.decode(Bool.self, forKey: .installed)
        binaryPath = try container.decodeIfPresent(String.self, forKey: .binaryPath)
        server = try container.decode(LMSServerStatus.self, forKey: .server)
        installedModels = try container.decodeIfPresent([LMSInstalledModel].self, forKey: .installedModels) ?? []
        loadedModels = try container.decodeIfPresent([LMSLoadedModel].self, forKey: .loadedModels) ?? []
        errors = try container.decodeIfPresent([String].self, forKey: .errors) ?? []
    }
}

struct LMSServerStatus: Decodable, Equatable, Sendable {
    let running: Bool
    let port: Int?
    let statusText: String
    let error: String?

    enum CodingKeys: String, CodingKey {
        case running
        case port
        case statusText = "status_text"
        case error
    }
}

struct LMSInstalledModel: Decodable, Identifiable, Equatable, Sendable {
    let modelKey: String
    let displayName: String
    let type: String
    let format: String?
    let publisher: String?
    let paramsString: String?
    let architecture: String?
    let quantization: String?
    let sizeBytes: Int64?
    let maxContextLength: Int?
    let vision: Bool
    let trainedForToolUse: Bool
    let variants: [String]
    let selectedVariant: String?

    var id: String { modelKey }

    enum CodingKeys: String, CodingKey {
        case modelKey = "model_key"
        case displayName = "display_name"
        case type
        case format
        case publisher
        case paramsString = "params_string"
        case architecture
        case quantization
        case sizeBytes = "size_bytes"
        case maxContextLength = "max_context_length"
        case vision
        case trainedForToolUse = "trained_for_tool_use"
        case variants
        case selectedVariant = "selected_variant"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        modelKey = try container.decode(String.self, forKey: .modelKey)
        displayName = try container.decodeIfPresent(String.self, forKey: .displayName) ?? modelKey
        type = try container.decodeIfPresent(String.self, forKey: .type) ?? "llm"
        format = try container.decodeIfPresent(String.self, forKey: .format)
        publisher = try container.decodeIfPresent(String.self, forKey: .publisher)
        paramsString = try container.decodeIfPresent(String.self, forKey: .paramsString)
        architecture = try container.decodeIfPresent(String.self, forKey: .architecture)
        quantization = try container.decodeIfPresent(String.self, forKey: .quantization)
        sizeBytes = try container.decodeIfPresent(Int64.self, forKey: .sizeBytes)
        maxContextLength = try container.decodeIfPresent(Int.self, forKey: .maxContextLength)
        vision = try container.decodeIfPresent(Bool.self, forKey: .vision) ?? false
        trainedForToolUse = try container.decodeIfPresent(Bool.self, forKey: .trainedForToolUse) ?? false
        variants = try container.decodeIfPresent([String].self, forKey: .variants) ?? []
        selectedVariant = try container.decodeIfPresent(String.self, forKey: .selectedVariant)
    }

    func matchesLoaded(_ loaded: LMSLoadedModel) -> Bool {
        if loaded.modelKey == modelKey || loaded.identifier == modelKey {
            return true
        }
        if let selectedVariant, loaded.modelKey == selectedVariant || loaded.identifier == selectedVariant {
            return true
        }
        return variants.contains(loaded.modelKey) || variants.contains(loaded.identifier)
    }
}

struct LMSLoadedModel: Decodable, Identifiable, Equatable, Sendable {
    let identifier: String
    let modelKey: String
    let displayName: String
    let type: String
    let status: String
    let contextLength: Int?
    let sizeBytes: Int64?
    let ttlSeconds: Int?

    var id: String { identifier }

    enum CodingKeys: String, CodingKey {
        case identifier
        case modelKey = "model_key"
        case displayName = "display_name"
        case type
        case status
        case contextLength = "context_length"
        case sizeBytes = "size_bytes"
        case ttlSeconds = "ttl_seconds"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        identifier = try container.decode(String.self, forKey: .identifier)
        modelKey = try container.decodeIfPresent(String.self, forKey: .modelKey) ?? identifier
        displayName = try container.decodeIfPresent(String.self, forKey: .displayName) ?? identifier
        type = try container.decodeIfPresent(String.self, forKey: .type) ?? "llm"
        status = try container.decodeIfPresent(String.self, forKey: .status) ?? "loaded"
        contextLength = try container.decodeIfPresent(Int.self, forKey: .contextLength)
        sizeBytes = try container.decodeIfPresent(Int64.self, forKey: .sizeBytes)
        ttlSeconds = try container.decodeIfPresent(Int.self, forKey: .ttlSeconds)
    }
}

struct OpenCodeStatus: Decodable, Equatable, Sendable {
    let configPath: String
    let exists: Bool
    let readable: Bool
    let validJson: Bool?

    enum CodingKeys: String, CodingKey {
        case configPath = "config_path"
        case exists
        case readable
        case validJson = "valid_json"
    }
}

struct SystemAISummary: Decodable, Equatable, Sendable {
    let memoryUsedPercent: Double
    let memoryPressure: String
    let lmsInstalled: Bool
    let lmsServerRunning: Bool
    let installedModelsCount: Int
    let loadedModelsCount: Int

    enum CodingKeys: String, CodingKey {
        case memoryUsedPercent = "memory_used_percent"
        case memoryPressure = "memory_pressure"
        case lmsInstalled = "lms_installed"
        case lmsServerRunning = "lms_server_running"
        case installedModelsCount = "installed_models_count"
        case loadedModelsCount = "loaded_models_count"
    }
}

struct LMSServerControlRequest: Encodable, Sendable {
    let action: String
}

struct LMSServerControlResponse: Decodable, Sendable {
    let ok: Bool
    let action: String
    let executed: Bool
    let server: LMSServerStatus
    let output: String
}

struct LMSModelLoadRequest: Encodable, Sendable {
    let action: String = "load"
    let modelKey: String
    let contextLength: Int?

    enum CodingKeys: String, CodingKey {
        case action
        case modelKey = "model_key"
        case contextLength = "context_length"
    }
}

struct LMSModelUnloadRequest: Encodable, Sendable {
    let action: String = "unload"
    let modelKey: String?
    let all: Bool?

    enum CodingKeys: String, CodingKey {
        case action
        case modelKey = "model_key"
        case all
    }
}

struct LMSModelControlResponse: Decodable, Sendable {
    let ok: Bool
    let action: String
    let executed: Bool
    let modelKey: String?
    let contextLength: Int?
    let all: Bool
    let loadedModels: [LMSLoadedModel]
    let output: String

    enum CodingKeys: String, CodingKey {
        case ok
        case action
        case executed
        case modelKey = "model_key"
        case contextLength = "context_length"
        case all
        case loadedModels = "loaded_models"
        case output
    }
}

// MARK: - Generic JSON Value (for future modules)

enum JSONValue: Decodable, Equatable, Sendable {
    case string(String)
    case int(Int)
    case double(Double)
    case bool(Bool)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let boolVal = try? container.decode(Bool.self) {
            self = .bool(boolVal)
        } else if let intVal = try? container.decode(Int.self) {
            self = .int(intVal)
        } else if let doubleVal = try? container.decode(Double.self) {
            self = .double(doubleVal)
        } else if let strVal = try? container.decode(String.self) {
            self = .string(strVal)
        } else if let arrVal = try? container.decode([JSONValue].self) {
            self = .array(arrVal)
        } else if let objVal = try? container.decode([String: JSONValue].self) {
            self = .object(objVal)
        } else {
            self = .null
        }
    }

    var shortDisplayText: String {
        switch self {
        case .string(let s):
            return s
        case .int(let i):
            return "\(i)"
        case .double(let d):
            return String(format: "%.1f", d)
        case .bool(let b):
            return b ? "예" : "아니오"
        case .array(let arr):
            return "\(arr.count)개 항목"
        case .object(let dict):
            return "\(dict.count)개 필드"
        case .null:
            return "-"
        }
    }
}
