# Mac Control

**한국어** · [English](#english)

MacBook, Mac mini, iMac, Mac Studio 등 **어떤 Mac에서도** 쓸 수 있는 오픈소스 통합 컨트롤 센터입니다.
가벼운 Python 백엔드(표준 라이브러리만 사용) + macOS 메뉴바 앱(SwiftUI) + 원격 웹 대시보드로 구성됩니다.

- **앱 · 볼륨 관리:** 자주 쓰는 앱(게임·런처 등) 등록/실행, 디스크 용량 모니터링, 외장 디스크 자동 탐색·원클릭 등록, Wine 프로세스 정리 후 안전 추출, 허용 목록 기반 임시 파일 정리
- **시스템 & 로컬 AI:** RAM/CPU/메모리 압박 모니터링, LM Studio(`lms`) 서버 시작/중지 및 모델 로드/언로드
- **메뉴바 앱:** RunCat 스타일 실시간 RAM/CPU 표시 + 네이티브 상세 창 (`menubar/README.md`)
- **웹 대시보드:** 같은 기능을 브라우저에서 (localhost 또는 Tailscale 원격 접속)

개인 경로나 기기 이름은 코드에 들어 있지 않습니다. 처음 실행하면 **앱 목록은 비어 있고, 볼륨은 내장 디스크(`/`)만** 등록됩니다. 나머지는 각자 `+ 앱 추가` / `+ 볼륨 추가`로 등록하세요.

## 요구 사항

- macOS 14 이상 (Apple Silicon 또는 Intel)
- Python 3.9 이상 (macOS 기본 `python3` 사용 가능, 외부 패키지 불필요)
- 메뉴바 앱 빌드: Xcode Command Line Tools (`xcode-select --install`)
- 선택: [LM Studio](https://lmstudio.ai) (`lms` CLI), [Tailscale](https://tailscale.com) (원격 접속)

## 빠른 시작

```bash
git clone <this-repo-url> mac-control
cd mac-control

# 1) 백엔드 실행 (기본 http://127.0.0.1:8765, 웹 대시보드 포함)
python3 -m backend

# 2) 메뉴바 앱 빌드 (다른 터미널에서)
./menubar/build-app.sh
open menubar/build/MacControl.app
```

브라우저에서 <http://127.0.0.1:8765> 를 열면 웹 대시보드가 표시됩니다.

### 백엔드 옵션

```bash
python3 -m backend --port 8765                 # 포트 변경
python3 -m backend --host 127.0.0.1            # 바인딩 주소 (localhost 또는 Tailscale IP만 허용)
python3 -m backend --bind-tailscale            # Tailscale IP를 자동 감지해 localhost와 함께 바인딩
python3 -m backend --config ./my-config.json   # 설정 파일 경로 지정
python3 -m backend --help                      # 전체 옵션
```

보안상 `0.0.0.0`에는 절대 바인딩하지 않으며, localhost와 Tailscale 대역(`100.64.0.0/10`, `fd7a:115c:a1e0::/48`)의 클라이언트만 허용합니다.

## 설정

설정 파일은 첫 실행 시 자동 생성됩니다: `~/.config/mac-control/config.json`

| 항목 | 기본값 | 설명 |
| --- | --- | --- |
| `game_storage.apps` | `[]` | `+ 앱 추가`(macOS 앱 선택기 또는 경로 입력)로 등록 |
| `game_storage.volumes` | 내장 디스크 `/` | 외장 디스크는 `+ 볼륨 추가`에서 자동 탐색된 목록을 원클릭으로 추가 |
| `game_storage.cleanup_targets` | `~/Library/Logs/MacControl` | 정리 허용 폴더 목록 (직접 편집해 추가) |
| `system_ai.lms_binary` | `null` | `null`이면 `PATH`의 `lms` → `~/.lmstudio/bin/lms` 자동 탐지, 경로 지정 시 해당 경로 사용 |
| `system_ai.opencode_config_path` | `~/.config/opencode/opencode.json` | OpenCode 연동 상태 확인용 (선택) |
| `server.port` | `8765` | 백엔드 포트 |

정리 대상 예시 (`cleanup_targets`에 추가):

```json
{
  "id": "my-game-cache",
  "name": "My Game 캐시",
  "path": "/Volumes/ExternalSSD/MyGame/cache",
  "description": "게임 임시 캐시",
  "mode": "contents"
}
```

정리 대상은 허용 루트(`/Volumes`, `~/.cache`, `~/Library/Caches`, `~/Library/Logs`) 안에 있어야 하며, 홈 폴더·시스템 폴더·볼륨 루트 자체는 항상 거부됩니다.

### 환경 변수

| 변수 | 설명 |
| --- | --- |
| `MAC_CONTROL_CONFIG` | 설정 파일 경로 지정 |
| `MAC_CONTROL_DISABLED_MODULES` | 비활성화할 모듈 (쉼표 구분, 예: `system_ai`) |
| `MAC_CONTROL_ALLOWED_APP_ROOTS` / `_DATA_ROOTS` / `_VOLUME_ROOTS` / `_CLEANUP_ROOTS` | 허용 루트 재정의 (콜론 `:` 구분) |
| `MAC_CONTROL_WEB_DIR` | 웹 대시보드 정적 파일 경로 |

이전 이름(`MINI_CONTROL_*`, `~/.config/mini-control/config.json`)도 호환 폴백으로 계속 인식합니다.

## 로그인 시 자동 실행 (LaunchAgent)

아래 두 파일을 `~/Library/LaunchAgents/`에 만들고 `<REPO>`를 클론한 경로로 바꾸세요. 로그는 `~/Library/Logs/MacControl/`에 쌓이며, 기본 정리 대상이라 대시보드에서 비울 수 있습니다.

```bash
mkdir -p ~/Library/Logs/MacControl
```

**백엔드** — `~/Library/LaunchAgents/io.maccontrol.backend.plist`

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>io.maccontrol.backend</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>-m</string>
        <string>backend</string>
    </array>
    <key>WorkingDirectory</key>
    <string><REPO></string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/Users/YOUR_NAME/Library/Logs/MacControl/backend.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/YOUR_NAME/Library/Logs/MacControl/backend.err.log</string>
</dict>
</plist>
```

> launchd는 `~`를 확장하지 않으므로 `<REPO>`와 `YOUR_NAME`(`whoami` 결과)을 실제 절대 경로로 바꿔 주세요.

**메뉴바 앱** — 빌드한 앱을 원하는 위치(예: `~/Applications`)에 복사한 뒤 `~/Library/LaunchAgents/io.maccontrol.menubar.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>io.maccontrol.menubar</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/open</string>
        <string>-a</string>
        <string>/Users/YOUR_NAME/Applications/MacControl.app</string>
        <string>--args</string>
        <string>--background</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.maccontrol.backend.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.maccontrol.menubar.plist
# 해제: launchctl bootout gui/$(id -u)/io.maccontrol.backend
```

## 테스트

```bash
python3 -m unittest discover -s tests -v
```

테스트는 실제 디스크·프로세스를 건드리지 않는 가짜 OS 어댑터와 임시 설정 파일로 실행됩니다.

## 앱 아이콘

`menubar/assets/AppIcon.png`(1024×1024, 투명 배경)가 있으면 `build-app.sh`가 `sips` + `iconutil`로 `AppIcon.icns`를 만들어 앱 번들에 넣습니다. 파일을 바꾸고 다시 빌드하면 아이콘이 교체됩니다.

## 구조

```
backend/   Python 표준 라이브러리 HTTP API (모듈: game_storage, system_ai)
web/       웹 대시보드 (외부 CDN 없음)
menubar/   SwiftUI 메뉴바 앱 + build-app.sh
docs/      아키텍처 및 API 명세 (docs/architecture.md)
tests/     unittest 스위트
```

---

## English

**Mac Control** is an open-source control center for **any Mac** — MacBook, Mac mini, iMac, Mac Studio.
It ships a lightweight Python backend (stdlib only), a native SwiftUI menu bar app, and a web dashboard.

- **Apps & volumes:** register and launch your apps, monitor disk usage, auto-discover mounted external disks and add them in one click, stop Wine processes and safely eject, allowlist-based temp-file cleanup
- **System & local AI:** RAM/CPU/memory-pressure monitoring, LM Studio (`lms`) server start/stop and model load/unload
- **Menu bar app:** RunCat-style live RAM/CPU label plus a native detail window
- **Web dashboard:** the same features in a browser (localhost or over Tailscale)

Nothing user-specific is hard-coded. On first run the app list is **empty** and only the **internal disk (`/`)** is registered — add your own with `+ Add app` / `+ Add volume`.

### Requirements

macOS 14+, Python 3.9+ (no third-party packages), Xcode Command Line Tools for the menu bar app. Optional: LM Studio (`lms`), Tailscale.

### Quick start

```bash
git clone <this-repo-url> mac-control && cd mac-control
python3 -m backend                    # http://127.0.0.1:8765 (serves the web dashboard)
./menubar/build-app.sh                # builds menubar/build/MacControl.app
open menubar/build/MacControl.app
```

### Configuration

Created on first run at `~/.config/mac-control/config.json` (override with `MAC_CONTROL_CONFIG`).

- `game_storage.apps`: `[]` by default — add apps with the macOS app picker or by path.
- `game_storage.volumes`: internal disk `/` only — external disks under `/Volumes` are discovered automatically in the Add Volume dialog.
- `game_storage.cleanup_targets`: `~/Library/Logs/MacControl` by default. Add your own folders; they must live under `/Volumes`, `~/.cache`, `~/Library/Caches` or `~/Library/Logs` (override with `MAC_CONTROL_ALLOWED_CLEANUP_ROOTS`).
- `system_ai.lms_binary`: `null` auto-detects `lms` on `PATH`, then `~/.lmstudio/bin/lms`; set a path to pin it.

Legacy `MINI_CONTROL_*` environment variables and `~/.config/mini-control/config.json` are still honoured as fallbacks.

### Launch at login

See the LaunchAgent examples above (`io.maccontrol.backend` runs `python3 -m backend` from the repo; `io.maccontrol.menubar` opens `MacControl.app --background`). Load them with `launchctl bootstrap gui/$(id -u) <plist>`.

### Tests

```bash
python3 -m unittest discover -s tests -v
```

### App icon

Drop a 1024×1024 transparent PNG at `menubar/assets/AppIcon.png`; `build-app.sh` converts it to `AppIcon.icns` with `sips` + `iconutil` and wires it into `Info.plist`.
