# Mac Control 아키텍처 및 API 명세

## 1. 전체 3계층 구조

Mac Control은 MacBook, Mac mini 등 모든 Mac에서 쓸 수 있는 범용 통합 컨트롤 센터로, **공통 백엔드 코어 API**, **원격 웹 대시보드(Tailscale)**, **macOS 메뉴바 앱(SwiftUI)**의 3계층으로 구성됩니다.

```mermaid
flowchart TB
    subgraph Clients["클라이언트 계층"]
        Web["원격 웹 대시보드 (web/)\n브라우저 · Tailscale 원격 접속"]
        MenuBar["macOS 메뉴바 앱 (SwiftUI)\n로컬 상태 모니터링 · 원클릭 액션"]
    end

    subgraph Core["공통 백엔드 코어 API (backend/, Python 3 stdlib)"]
        Server["HTTP Server & Router\n127.0.0.1 + Tailscale 바인딩\n정적 파일 서빙 슬롯 (/ -> web/)"]
        Security["Security Guard\nIP/호스트 검증 · 경로 검증 · confirm/allowlist 가드"]
        Registry["Module Registry\n모듈 동적 로드 · 활성/비활성 격리"]
        Config["Config Store\n~/.config/mac-control/config.json"]
        SysOps["SystemOps Adapter\nshell=False · diskutil/open/ps/lsof"]

        Server --> Security
        Server --> Registry
        Registry --> M1["Module 1: game_storage\n/api/modules/game-storage/*"]
        Registry -.-> M2["Module 2: system_ai (Step 3 예정)\n/api/modules/system-ai/*"]
        M1 --> Config
        M1 --> Security
        M1 --> SysOps
    end

    Web -->|"HTTP/JSON (Tailscale 100.64.0.0/10)"| Server
    MenuBar -->|"HTTP/JSON (localhost 127.0.0.1)"| Server
```

### 계층별 책임
1. **공통 백엔드 코어 API (`backend/`)**
   - Python 3 표준 라이브러리(`http.server`, `subprocess`, `pathlib`, `json`, `threading` 등)만 사용하여 외부 패키지 의존성 없이 안정적으로 실행됩니다.
   - 모든 상태 조회, 설정 영속화, 앱 실행, 안전한 볼륨 추출, 허용 목록 기반 정리 로직을 단일 소스로 제공합니다.
   - `web/` 디렉토리가 존재하면 `/` 경로에서 정적 파일을 자동 서빙하여 웹 대시보드를 별도 서버 없이 호스팅합니다.
2. **원격 웹 대시보드 (`web/`, Step 1B)**
   - 코어 API의 정적 파일 슬롯(`/`)에 배치되며, Tailscale 네트워크를 통해 모바일/외부 기기에서도 대시보드에 접근합니다.
   - 모든 제어 동작은 코어 API의 JSON 엔드포인트를 통해서만 수행합니다.
3. **macOS 메뉴바 앱 (`macos/`, Step 2)**
   - SwiftUI 기반 경량 메뉴바 앱으로, `http://127.0.0.1:8765` 코어 API를 소비합니다.
   - RunCat 스타일 메뉴바 라벨(RAM %/CPU 부하)과 요약 팝업을 제공하고, 요약 행을 클릭하면 네이티브 상세 창(SwiftUI)에서 앱/볼륨 추가·삭제, 2단계 안전 추출, 임시 파일 정리(preview → dry_run → confirm), 시스템 상세, lms 서버·모델(컨텍스트 선택) 제어까지 웹 대시보드 없이 수행합니다. (상세: `menubar/README.md`)

---

## 2. 모듈 완전 분리 규칙 (`game_storage` vs `system_ai`)

Module 1(`game_storage`)과 Module 2(`system_ai`, Step 3 예정)는 **한 모듈을 비활성화하거나 장애가 발생해도 다른 모듈과 코어 서버가 100% 정상 동작**하도록 엄격히 분리됩니다.

### 분리 원칙
1. **코드 의존성 금지**
   - `backend/modules/game_storage.py`와 `backend/modules/system_ai.py`는 서로를 절대 `import`하지 않습니다.
   - 모듈 간 공통 기능은 코어 레이어(`backend/config.py`, `backend/security.py`, `backend/module_registry.py`, `backend/system_ops.py`)에만 위치합니다.
2. **라우트 네임스페이스 분리**
   - Module 1: `/api/modules/game-storage/*`
   - Module 2: `/api/modules/system-ai/*` (Step 3에서 구현)
   - 코어 헬스체크: `/api/health` (특정 모듈에 의존하지 않음)
3. **설정 네임스페이스 분리**
   - `~/.config/mac-control/config.json` 내에서 각 모듈은 자체 루트 키(`game_storage`, `system_ai`)와 활성화 플래그(`modules.<name>.enabled`)를 독립적으로 소유합니다.
4. **런타임 격리 및 장애 차단**
   - `ModuleRegistry`는 `config.json`의 `modules.<name>.enabled` 및 환경변수 `MAC_CONTROL_DISABLED_MODULES`(쉼표 구분, 예: `game_storage`)를 확인해 활성화된 모듈만 마운트합니다.
   - 비활성화된 모듈의 경로로 요청이 들어오면 `503 Service Unavailable` (`code: "module_disabled"`)을 반환하며, 다른 활성 모듈과 `/api/health`에는 전혀 영향을 주지 않습니다.
   - 모듈 초기화 중 예외가 발생하더라도 `ModuleRegistry`가 해당 모듈만 `error` 상태로 격리하고 서버는 나머지 모듈과 함께 정상 기동합니다.
5. **클라이언트 동적 기능 감지**
   - 웹 대시보드와 macOS 메뉴바 앱은 시작 시 `GET /api/health`의 `enabled_modules` 및 `available_modules`를 읽어 활성화된 모듈 UI만 렌더링합니다.

---

## 3. 설정 저장 및 기본 초기 항목

- **기본 설정 파일 경로:** `~/.config/mac-control/config.json`
- **환경 오버라이드:** 환경변수 `MAC_CONTROL_CONFIG` 지정 시 해당 경로 사용 (이전 이름 `MINI_CONTROL_CONFIG`도 호환 폴백으로 인식)
- **업그레이드 호환:** 새 기본 파일이 아직 없고 이전 경로(`~/.config/mini-control/config.json`)에 설정이 있으면 그 파일을 그대로 사용합니다.
- **환경변수 호환:** 모든 `MAC_CONTROL_*` 변수는 값이 없을 때 같은 이름의 `MINI_CONTROL_*` 변수로 폴백합니다.
- **원자적 저장:** 임시 파일에 기록 후 `os.replace()`로 교체하고 `threading.RLock`으로 동시 쓰기를 보호합니다.
- **초기 설정이 없을 때 자동 생성되는 기본 항목 (개인 경로 없음, 어떤 Mac에서도 동일):**
  - **앱 (`game_storage.apps`):** 빈 목록 `[]` — 메뉴바 앱 상세 창 또는 웹 대시보드의 `+ 앱 추가`(macOS `NSOpenPanel`로 `.app` 선택 또는 경로 입력)로 각자 등록합니다.
  - **볼륨 (`game_storage.volumes`):**
    1. `internal-disk`: `내장 디스크` (`path`: `/`, `ejectable`: `false`)
    - 외장 디스크는 `GET /api/modules/game-storage/volumes/discover`로 현재 마운트된 `/Volumes/*` 중 미등록 디스크를 자동 탐색해 원클릭으로 추가하거나, `+ 볼륨 추가`로 직접 등록합니다.
  - **정리 허용 목록 (`game_storage.cleanup_targets`):**
    - `mac-control-logs`: `~/Library/Logs/MacControl` (LaunchAgent 로그 폴더, 실행 시 사용자 홈 경로로 확장)
    - 다른 정리 대상은 `config.json`의 `cleanup_targets`에 직접 추가합니다. 허용 루트(`/Volumes`, `~/.cache`, `~/Library/Caches`, `~/Library/Logs`) 밖의 경로는 거부되며, `MAC_CONTROL_ALLOWED_CLEANUP_ROOTS`(콜론 구분)로 변경할 수 있습니다.
  - **로컬 AI (`system_ai`):** `lms_binary: null`이면 `PATH`의 `lms` → `~/.lmstudio/bin/lms` 순으로 자동 탐지하고, 값을 지정하면 그 경로만 사용합니다.

---

## 4. API 엔드포인트 계약

### 공통 응답 규약
- 모든 API 응답은 `Content-Type: application/json; charset=utf-8`을 사용합니다.
- 요청 본문 최대 크기: `1 MiB` (초과 시 `413 Payload Too Large`).
- 에러 응답 스키마:
```json
{
  "ok": false,
  "error": {
    "code": "error_code",
    "message": "Human readable explanation",
    "details": {}
  }
}
```

### 4.1 코어 API

#### `GET /api/health`
서버 버전과 모듈 활성화 상태를 반환합니다.
- **Response `200 OK`:**
```json
{
  "ok": true,
  "service": "mac-control",
  "version": "0.1.0",
  "status": "healthy",
  "enabled_modules": ["game_storage", "system_ai"],
  "available_modules": {
    "game_storage": {
      "enabled": true,
      "api_prefix": "/api/modules/game-storage",
      "status": "active",
      "error": null
    },
    "system_ai": {
      "enabled": true,
      "api_prefix": "/api/modules/system-ai",
      "status": "active",
      "error": null
    }
  },
  "timestamp": "2026-12-22T03:30:00Z"
}
```

### 4.2 Module 1 (`game_storage`) API

#### `GET /api/modules/game-storage/overview`
등록된 볼륨 용량, 등록 앱 목록(설치 여부·데이터 크기·실행 여부), 실행 중인 게임/Wine 프로세스 요약을 반환합니다.
- **Query Parameters (선택):**
  - `refresh_sizes=true`: 앱 데이터 크기 TTL 캐시(기본 60초)를 무시하고 재스캔
  - `include_sizes=false`: 디스크 재귀 스캔을 건너뛰고 캐시된 크기(없으면 `null`)만 즉시 반환
- **Response `200 OK`:**
```json
{
  "ok": true,
  "volumes": [
    {
      "id": "internal-disk",
      "name": "내장 디스크",
      "path": "/",
      "ejectable": false,
      "mounted": true,
      "total_bytes": 245107195904,
      "used_bytes": 120000000000,
      "free_bytes": 125107195904,
      "used_percent": 49.0
    },
    {
      "id": "game-disk",
      "name": "외장 SD카드 (게임디스크)",
      "path": "/Volumes/게임디스크",
      "ejectable": true,
      "mounted": true,
      "total_bytes": 512000000000,
      "used_bytes": 200000000000,
      "free_bytes": 312000000000,
      "used_percent": 39.1
    }
  ],
  "apps": [
    {
      "id": "sample-launcher",
      "name": "Sample Launcher",
      "app_path": "/Applications/Sample Launcher.app",
      "data_path": "/Volumes/게임디스크/Sample Launcher",
      "volume_id": "game-disk",
      "category": "game",
      "installed": true,
      "data_exists": true,
      "data_size_bytes": 42949672960,
      "running": false
    }
  ],
  "processes": [
    {
      "pid": 12345,
      "name": "wineserver",
      "command": "/Applications/SampleWineGame.app/Contents/MacOS/wineserver",
      "kind": "wine",
      "app_id": "sample-wine-game",
      "using_volumes": ["game-disk"]
    }
  ],
  "summary": {
    "total_volumes": 2,
    "mounted_volumes": 2,
    "total_apps": 2,
    "installed_apps": 2,
    "running_processes": 1,
    "total_game_data_bytes": 42949672960
  }
}
```

#### `GET /api/modules/game-storage/apps`
등록된 앱 목록을 반환합니다.
- **Response `200 OK`:** `{ "ok": true, "apps": [...] }`

#### `POST /api/modules/game-storage/apps`
새 게임/런처 앱을 동적으로 등록합니다. `.app` 경로와 데이터 경로에 대한 보안 검증을 통과해야 합니다.
- **Request Body:**
```json
{
  "id": "optional-slug",
  "name": "Sample Game",
  "app_path": "/Applications/Sample Game.app",
  "data_path": "/Volumes/게임디스크/Sample Game",
  "volume_id": "game-disk",
  "category": "game"
}
```
- **Response `201 Created`:**
```json
{
  "ok": true,
  "app": {
    "id": "sample-game",
    "name": "Sample Game",
    "app_path": "/Applications/Sample Game.app",
    "data_path": "/Volumes/게임디스크/Sample Game",
    "volume_id": "game-disk",
    "category": "game"
  }
}
```
- **Errors:** `400` (`invalid_path`, `invalid_app_path`, `path_traversal`, `invalid_input`), `409` (`duplicate_id`)

#### `DELETE /api/modules/game-storage/apps/<id>`
등록된 앱 항목을 설정에서 제거합니다(디스크의 `.app` 및 게임 데이터는 삭제하지 않음).
- **Response `200 OK`:** `{ "ok": true, "deleted_id": "<id>", "app": {...} }`
- **Errors:** `400` (`invalid_id`), `404` (`not_found`)

#### `GET /api/modules/game-storage/volumes`
등록된 볼륨 목록을 반환합니다.
- **Response `200 OK`:** `{ "ok": true, "volumes": [...] }`

#### `POST /api/modules/game-storage/volumes`
모니터링/관리할 볼륨을 동적으로 추가합니다.
- **Request Body:**
```json
{
  "id": "optional-slug",
  "name": "외장 SSD",
  "path": "/Volumes/ExternalSSD",
  "ejectable": true
}
```
- **Response `201 Created`:** `{ "ok": true, "volume": {...} }`
- **Errors:** `400` (`invalid_volume_path`, `path_traversal`, `invalid_input`), `409` (`duplicate_id`, `duplicate_path`)

#### `GET /api/modules/game-storage/volumes/discover`
현재 마운트된 외장 디스크(`/Volumes/*`, 심볼릭 링크·숨김 항목·비마운트 폴더 제외) 중 아직 등록되지 않은 디스크를 반환합니다. 클라이언트는 각 후보를 `POST volumes`로 원클릭 등록합니다.
- **Response `200 OK`:**
```json
{
  "ok": true,
  "candidates": [
    {
      "name": "ExternalSSD",
      "path": "/Volumes/ExternalSSD",
      "ejectable": true,
      "disk_usage": { "total_bytes": 1000000000000, "used_bytes": 400000000000, "free_bytes": 600000000000, "used_percent": 40.0 }
    }
  ]
}
```

#### `DELETE /api/modules/game-storage/volumes/<id>`
등록된 볼륨 항목을 설정에서 제거합니다(실제 마운트/파일시스템에는 영향 없음).
- **Response `200 OK`:** `{ "ok": true, "deleted_id": "<id>", "volume": {...} }`
- **Errors:** `400` (`invalid_id`), `404` (`not_found`)

#### `POST /api/modules/game-storage/apps/<id>/launch`
설정에 등록된 앱만 `open -a <app_path>` (`shell=False`)로 실행합니다. 요청 본문의 임의 경로는 받지 않습니다.
- **Response `200 OK`:**
```json
{
  "ok": true,
  "app_id": "sample-launcher",
  "name": "Sample Launcher",
  "app_path": "/Applications/Sample Launcher.app",
  "launched": true
}
```
- **Errors:** `404` (`not_found`), `409` (`app_not_installed`), `500` (`launch_failed`)

#### `POST /api/modules/game-storage/volumes/<id>/eject`
외장 볼륨을 안전하게 추출합니다. `dry_run: true`로 먼저 영향 프로세스를 확인할 수 있으며, 실제 실행은 `confirm: true` (strict boolean)일 때만 수행됩니다.
- **Request Body:**
```json
{
  "dry_run": false,
  "confirm": true,
  "stop_wine": true,
  "force_kill_timeout_sec": 5
}
```
- **Dry-run Response (`dry_run: true`, `200 OK`):**
```json
{
  "ok": true,
  "dry_run": true,
  "executed": false,
  "volume": {
    "id": "game-disk",
    "name": "외장 SD카드 (게임디스크)",
    "path": "/Volumes/게임디스크",
    "ejectable": true
  },
  "mounted": true,
  "wine_processes_to_stop": [
    {
      "pid": 12345,
      "name": "wineserver",
      "command": "...",
      "kind": "wine"
    }
  ],
  "planned_actions": [
    "SIGTERM wine process 12345 (wineserver)",
    "diskutil eject /Volumes/게임디스크"
  ]
}
```
- **Executed Response (`dry_run: false`, `confirm: true`, `200 OK`):**
```json
{
  "ok": true,
  "dry_run": false,
  "executed": true,
  "volume_id": "game-disk",
  "volume_path": "/Volumes/게임디스크",
  "stopped_processes": [
    { "pid": 12345, "name": "wineserver", "signal": "SIGTERM", "terminated": true }
  ],
  "eject_result": {
    "success": true,
    "returncode": 0,
    "stdout": "Volume 게임디스크 on disk4s1 ejected",
    "stderr": ""
  }
}
```
- **Errors:** `400` (`confirm_required`, `volume_not_ejectable`, `invalid_input`), `404` (`not_found`), `409` (`volume_not_mounted`, `eject_failed`)

#### `GET /api/modules/game-storage/cleanup/preview`
설정의 허용 목록(`cleanup_targets`)에 등록된 정리 가능 대상의 존재 여부, 파일 수, 용량만 읽기 전용으로 조회합니다.
- **Response `200 OK`:**
```json
{
  "ok": true,
  "targets": [
    {
      "id": "sample-launcher-cache",
      "name": "Sample Launcher 캐시/임시파일",
      "path": "/Volumes/게임디스크/Sample Launcher/cache",
      "description": "런처 임시 캐시 파일",
      "exists": true,
      "file_count": 12,
      "size_bytes": 1048576
    }
  ],
  "total_files": 12,
  "total_size_bytes": 1048576
}
```

#### `POST /api/modules/game-storage/cleanup/run`
`confirm: true` 및 허용 목록에 등록된 `target_ids`만 정리합니다. 임의 경로(`path`/`paths`) 전달이나 미등록 ID는 즉시 거부합니다. `dry_run: true` 전달 시 실제 삭제 없이 대상 미리보기(`executed: false`)만 반환합니다.
- **Request Body:**
```json
{
  "confirm": true,
  "target_ids": ["sample-launcher-cache"]
}
```
- **Response `200 OK`:**
```json
{
  "ok": true,
  "executed": true,
  "results": [
    {
      "id": "sample-launcher-cache",
      "path": "/Volumes/게임디스크/Sample Launcher/cache",
      "existed": true,
      "deleted_files": 12,
      "freed_bytes": 1048576,
      "errors": []
    }
  ],
  "total_deleted_files": 12,
  "total_freed_bytes": 1048576
}
```
- **Errors:** `400` (`confirm_required`, `arbitrary_path_forbidden`, `target_not_allowed`, `invalid_input`)

### 4.3 정적 파일 서빙 슬롯 (`web/`)
- `/api/`로 시작하지 않는 `GET`/`HEAD` 요청은 `web/` 디렉토리(또는 `MAC_CONTROL_WEB_DIR`)에서 정적 파일을 서빙합니다.
- `/` 요청은 `web/index.html`로 매핑됩니다.
- `web/` 디렉토리가 아직 없는 경우 `GET /`은 `200 OK` JSON(`{"ok": true, "service": "mac-control", "web_ui": "not_installed", "api_health": "/api/health"}`)을 반환합니다.
- 경로 탈출(`../`, 인코딩된 `%2e%2e`, 심볼릭 링크 외부 탈출)은 `403 Forbidden` (`path_traversal`)으로 차단됩니다.

### 4.4 Module 2 (`system_ai`) API

Module 1(`game_storage`)과 완전히 독립된 모듈(`backend/modules/system_ai.py`)로, `config.json`의 `modules.system_ai.enabled` 또는 `MAC_CONTROL_DISABLED_MODULES=system_ai`로 독립 제어됩니다. 모든 엔드포인트는 코어 HTTP 서버의 IP 허용 목록, `Host`/`Origin`/`Sec-Fetch-Site`/`Content-Type: application/json` 방어를 그대로 적용받습니다.

#### `GET /api/modules/system-ai/overview`
macOS 시스템 리소스(RAM/CPU/업타임/호스트명), 로컬 AI(`lms`) 서버 및 설치·로드된 모델 목록, OpenCode 설정 파일 존재 여부(읽기 전용, 키/비밀값 절대 미반환)를 반환합니다.
- **Response `200 OK`:**
```json
{
  "ok": true,
  "system": {
    "hostname": "My-Mac.local",
    "uptime_seconds": 53281,
    "uptime_human": "14h 48m",
    "cpu": {
      "chip": "Apple M4",
      "cores": 10,
      "load_avg": {
        "1m": 1.83,
        "5m": 2.18,
        "15m": 2.4
      }
    },
    "memory": {
      "total_bytes": 17179869184,
      "used_bytes": 9346000896,
      "free_bytes": 7833868288,
      "used_percent": 54.4,
      "pressure_level": "normal",
      "page_size_bytes": 16384,
      "breakdown_bytes": {
        "active": 6875971584,
        "inactive": 5646106624,
        "wired": 1835974656,
        "compressed": 501563392,
        "free": 559628288
      }
    }
  },
  "lms": {
    "installed": true,
    "binary_path": "/Users/you/.lmstudio/bin/lms",
    "server": {
      "running": true,
      "port": 1234,
      "status_text": "running",
      "error": null
    },
    "installed_models": [
      {
        "model_key": "qwen/qwen3.5-9b",
        "display_name": "Qwen3.5 9B",
        "type": "llm",
        "format": "safetensors",
        "publisher": "qwen",
        "params_string": "9B",
        "architecture": "qwen3_5",
        "quantization": "4bit",
        "size_bytes": 5977257833,
        "max_context_length": 262144,
        "vision": true,
        "trained_for_tool_use": true,
        "variants": ["qwen/qwen3.5-9b@4bit"],
        "selected_variant": "qwen/qwen3.5-9b@4bit"
      }
    ],
    "loaded_models": [
      {
        "identifier": "qwen/qwen3.5-9b",
        "model_key": "qwen/qwen3.5-9b",
        "display_name": "Qwen3.5 9B",
        "type": "llm",
        "status": "loaded",
        "context_length": 32768,
        "size_bytes": 5977257833,
        "ttl_seconds": null
      }
    ],
    "errors": []
  },
  "opencode": {
    "config_path": "/Users/you/.config/opencode/opencode.json",
    "exists": true,
    "readable": true,
    "valid_json": true
  },
  "summary": {
    "memory_used_percent": 54.4,
    "memory_pressure": "normal",
    "lms_installed": true,
    "lms_server_running": true,
    "installed_models_count": 1,
    "loaded_models_count": 1
  }
}
```
- **참고:** `lms`가 미설치된 환경에서도 `500` 대신 `200 OK`를 반환하며 `lms.installed = false`, `lms.server.status_text = "unavailable"`, `system` 리소스는 정상 응답합니다. `opencode` 객체는 설정 파일의 존재/읽기 가능/JSON 문법 유효성만 반환하며 API 키·토큰·원본 설정 내용은 절대 노출하지 않습니다.

#### `POST /api/modules/system-ai/lms/server`
LM Studio 로컬 서버를 시작하거나 중지합니다 (`lms server start|stop`, `shell=False`, 30초 타임아웃).
- **Request Body:**
```json
{
  "action": "start"
}
```
  - `action`: `"start"` 또는 `"stop"` (화이트리스트 엄격 검증)
- **Response `200 OK`:**
```json
{
  "ok": true,
  "action": "start",
  "executed": true,
  "server": {
    "running": true,
    "port": 1234,
    "status_text": "running",
    "error": null
  },
  "output": "Success! Server is now running on port 1234"
}
```
- **Errors:** `400` (`invalid_action`), `503` (`lms_not_installed`), `504` (`lms_timeout`), `500` (`lms_command_failed`)

#### `POST /api/modules/system-ai/lms/model`
설치된 모델을 메모리에 로드하거나 로드된 모델을 언로드합니다 (`shell=False`).
- **Request Body (모델 로드):**
```json
{
  "action": "load",
  "model_key": "qwen/qwen3.5-9b",
  "context_length": 32768
}
```
- **Request Body (단일 모델 언로드):**
```json
{
  "action": "unload",
  "model_key": "qwen/qwen3.5-9b"
}
```
- **Request Body (전체 모델 언로드):**
```json
{
  "action": "unload",
  "all": true
}
```
- **보안 검증 규칙:**
  - `action`: `"load"` 또는 `"unload"`만 허용.
  - `model_key`: `-`로 시작(플래그 인젝션), 공백/제어문자, `..`, `\` 포함 시 즉시 `400 invalid_model_key` 거부 (`^[A-Za-z0-9][A-Za-z0-9._/@:+-]{0,199}$`).
  - `load`: `lms ls --json`으로 조회한 설치 모델 화이트리스트(`model_key`, `variants`, `selected_variant`)에 존재하는 키만 허용(미설치 키는 `400 model_not_installed` 거부). `context_length`는 선택적 정수이며 지정 시 `2048 ~ 131072` 범위만 허용(`400 invalid_context_length`). 실행 시 `lms load <model_key> --yes [--context-length <n>]` (120초 타임아웃).
  - `unload`: `all: true` (`lms unload --all`) 또는 현재 `lms ps`에 로드된 모델 키/식별자만 허용(미로드 키는 `409 model_not_loaded`, 30초 타임아웃).
- **Response `200 OK`:**
```json
{
  "ok": true,
  "action": "load",
  "executed": true,
  "model_key": "qwen/qwen3.5-9b",
  "context_length": 32768,
  "all": false,
  "loaded_models": [
    {
      "identifier": "qwen/qwen3.5-9b",
      "model_key": "qwen/qwen3.5-9b",
      "display_name": "Qwen3.5 9B",
      "type": "llm",
      "status": "loaded",
      "context_length": 32768,
      "size_bytes": 5977257833,
      "ttl_seconds": null
    }
  ],
  "output": "Model loaded successfully"
}
```
- **Errors:** `400` (`invalid_action`, `invalid_model_key`, `invalid_context_length`, `model_not_installed`, `invalid_input`), `409` (`model_not_loaded`), `503` (`lms_not_installed`), `504` (`lms_timeout`), `500` (`lms_command_failed`)

---

## 5. 보안 규칙

1. **네트워크 바인딩, 클라이언트 IP 및 CSRF/DNS Rebinding 방어**
   - 서버 바인딩 호스트는 `127.0.0.1`, `localhost`, `::1`(IPv6 지원) 또는 Tailscale 인터페이스 대역(`100.64.0.0/10`, `fd7a:115c:a1e0::/48`)만 허용하며, `MultiHostServer` 및 `--bind-tailscale`로 `127.0.0.1`과 Tailscale IP를 동시 바인딩할 수 있습니다.
   - `0.0.0.0`, `::` 등 불특정 전체 인터페이스 바인딩은 보안 검증에서 기본 거부합니다.
   - 요청 수신 시 클라이언트 소스 IP를 검사(`OPTIONS`/`TRACE` 등 미구현 메서드 포함)하여 Loopback 또는 Tailscale CIDR 대역이 아닌 요청은 `403 Forbidden` JSON으로 차단합니다.
   - **DNS Rebinding 방어:** 모든 요청의 `Host` 헤더를 검증하여 `localhost`, `127.0.0.1`, `[::1]`, Tailscale IP 외의 호스트는 `403 host_forbidden`으로 거부합니다.
   - **CSRF 방어:**
     - 본문이 있는 상태 변경 요청(`POST`/`PUT`/`PATCH`)은 `Content-Type: application/json`만 허용(`text/plain` 등 단순 요청은 `415 unsupported_media_type` 거부, `Transfer-Encoding: chunked`는 `411 length_required` 거부).
     - `Origin` 헤더가 존재하는 브라우저 요청은 허용된 동일 출처(`Host` 및 포트 일치)만 수락하며 교차 출처·`null` Origin은 `403 origin_forbidden` 차단.
     - `Sec-Fetch-Site: cross-site` 헤더는 `403 cross_site_forbidden` 차단.
2. **경로 검증, NFC/NFD 정규화 및 Path Traversal·심볼릭 링크 탈출 차단**
   - 모든 경로 입력에서 널 바이트(`\x00`), 제어 문자, `..` 세그먼트(원본/URL 디코딩 모두)를 정규화 전에 즉시 거부하며 한글 경로 비교는 NFC 정규화로 일관 처리합니다.
   - `.app` 경로는 반드시 `.app` 확장자로 끝나야 하며, 허용된 앱 루트(`/Applications`, `/System/Applications`, `~/Applications`, `/Volumes`) 하위에 있어야 합니다.
   - 볼륨 경로는 `/` (단 `ejectable: false` 필수) 또는 `/Volumes/<VolumeName>` 1단계 마운트 경로만 허용합니다.
   - 미존재 리프 경로를 포함해 모든 경로에서 `os.path.realpath()`로 조상 심볼릭 링크 탈출(예: `/Volumes/Macintosh HD/etc/...`)을 검사하며, 정리 대상 경로는 허용 루트 하위 모든 중간 세그먼트의 심볼릭 링크와 해석된 볼륨 루트(`/Volumes/<vol>`) 삭제를 원천 차단합니다.
3. **명령 실행 안전성 (`shell=False`) 및 정밀 프로세스 매칭**
   - `open -a`, `diskutil eject`, `ps`, `lsof`, `ifconfig` 등 모든 시스템 명령은 `subprocess.run([...], shell=False)` 인자 배열로만 실행합니다.
   - macOS `ps` 16자 절단 및 공백 경로 오류를 방지하기 위해 `ps -axo pid=,comm=`와 `ps -axo pid=,args=`를 분리 조회해 PID 기준으로 결합합니다.
   - Wine 판정은 실행 파일명/경로 기준으로 제한하고, 볼륨 경로 매칭은 경로 경계 정규식을 적용해 접두사 충돌(`/Volumes/게임` vs `/Volumes/게임디스크`)과 무관 프로세스(`vim`, `twine` 등) 오종료를 방지합니다.
4. **파괴적/상태 변경 작업의 Preview + Confirm 강제**
   - 볼륨 추출(`POST /volumes/<id>/eject`): `dry_run: true` 미리보기(Wine 프로세스 및 기타 점유 프로세스 안내 포함) 제공, 실제 실행은 반드시 `confirm: true` (엄격한 boolean `true`) 필수, 내장 SSD(`/`) 및 `ejectable: false` 볼륨은 절대 추출 불가.
   - 임시파일 정리(`POST /cleanup/run`): `GET /cleanup/preview` 또는 `dry_run: true`로 사전 확인 후 `confirm: true` + `config.json`의 등록된 허용 목록 ID(`target_ids`)만 허용. 임의 경로 파라미터(`path`/`paths`) 전달 시 즉시 `400` 거부, 보호 경로(`/`, `/System`, `/Applications`, `/Users`, `/Volumes`, 볼륨 루트 등) 삭제 방어 및 심볼릭 링크 미추적(`follow_symlinks=False`) 강제.

## Backend performance & caching

- `backend/cache.py`: `TTLSingleFlightCache` (short TTL, concurrent misses coalesced, generation-based invalidation) and `BoundedTTLCache` (LRU cap + expired-entry purge).
- `GET /api/modules/system-ai/overview` is cached for 5 s and `GET /api/modules/game-storage/overview` for 3 s (per `include_sizes` variant; `refresh_sizes=true` bypasses). Every non-GET request to a module invalidates that module's overview cache, whether it succeeds or fails. `MacControlApp(overview_cache_ttl_sec=...)` overrides both TTLs, and `0` disables caching.
- system_ai: static host facts (`hw.memsize`, `hw.ncpu`, CPU brand, boot time, page size) are resolved once per process. Load average comes from `os.getloadavg()`. Memory pressure and VM stats come from `sysctlbyname` / `host_statistics64` via `ctypes`. Any failure falls back to the `sysctl` / `vm_stat` CLIs.
- LM Studio: `GET http://127.0.0.1:<port>/api/v0/models` (0.75 s timeout) is tried first. Ports are tried in this order: last detected, then `system_ai.lms_api_port`, then 1234 and 1235. A hit gives both the server status and the loaded models without spawning `lms`. If no API answers, the backend falls back to the `lms` CLI, and those results are cached (`status`/`ps` for 30 s, `ls --json` for 60 s). Every lms action and allowlist check invalidates these caches first.
- The game_storage directory size cache is capped at 64 entries (LRU). Stale entries are kept for up to 10 minutes to serve `include_sizes=false`, then purged.
