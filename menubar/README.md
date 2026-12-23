# Mac Control macOS 메뉴바 앱 (`menubar/`)

MacBook, Mac mini 등 모든 Mac에서 쓸 수 있는 초경량 SwiftUI `MenuBarExtra` 앱(`MacControl.app`)입니다.
메뉴바 아이콘은 실행 중인 Mac 기종(MacBook · Mac mini · iMac · Mac Studio · Mac Pro)에 맞춰 자동으로 바뀝니다.
전체 Xcode 없이 macOS Command Line Tools(`swiftc`)만으로 빌드할 수 있습니다.

## 주요 기능 (RunCat 스타일 메뉴바 + 네이티브 상세 창)

웹 브라우저를 열지 않고 메뉴바에서 바로 요약을 보고, 항목을 클릭하면 네이티브 macOS 창(SwiftUI `NavigationSplitView`)에서 모든 기능을 사용할 수 있습니다.

### 1. 메뉴바 아이콘 / 팝업 (요약)
- **메뉴바 라벨:** 아이콘 + 실시간 RAM 사용률(기본) 또는 CPU 1분 부하, 실행 중 게임/Wine 프로세스가 있으면 `▶N` 표시 (설정에서 변경)
- **요약 행 (클릭 시 상세 창의 해당 화면으로 이동):**
  - 시스템: RAM/CPU 미니 게이지, 메모리 압박, 업타임
  - 로컬 AI: LM Studio 서버 ON/OFF + 빠른 시작/중지 버튼, 로드된 모델 이름
  - 볼륨: 용량 바, 여유 공간 + 빠른 `안전 추출` 버튼(2단계 확인 유지)
  - 앱: 실행 중 앱 요약 + 설치된 앱 최대 4개 빠른 실행
  - 임시 파일 정리 바로가기
- **하단:** `Mac Control 열기`(상세 창), 새로고침, 웹 대시보드(보조), 종료

### 2. 네이티브 상세 창
| 화면 | 기능 |
| --- | --- |
| 개요 | 메모리/CPU(스파크라인)/로컬 AI/앱/볼륨/정리 타일, 저장 공간 요약 |
| 앱 | 실행 중 게임·Wine 프로세스, 앱 실행, Finder에서 보기, **+ 앱 추가**(NSOpenPanel로 .app·데이터 폴더 선택, 연결 볼륨·분류·ID), **등록 삭제**(확인 대화상자) |
| 볼륨 · SD카드 | 용량·연결 앱·사용 중 프로세스, **안전 추출**(`dry_run` → Wine 프로세스 확인 Alert → `confirm`), **+ 볼륨 추가**(연결된 외장 디스크 자동 탐색 → 원클릭 추가, 또는 경로 직접 입력), **등록 삭제** |
| 임시 파일 정리 | `GET cleanup/preview` 미리보기 → 항목 선택 → `POST cleanup/run {dry_run:true}`로 최신 통계 재확인 → 확인 Alert → `{confirm:true}` 실행 |
| 시스템 리소스 | RAM 세부(Active/Wired/Compressed/Inactive/Free), 메모리 압박, 사용률 추이, CPU Load Avg 1/5/15분 + 추이 |
| 로컬 AI | lms 서버 시작/중지, 모델별 **컨텍스트 길이 선택**(2K~128K, 모델 최대치까지) 후 로드, 언로드/전체 언로드, OpenCode 연동 상태 |
| 설정 | 연결 주소·자동 새로고침 주기, 메뉴바 표시 지표 |

### 3. 앱 아이콘 클릭 동작 (`LSUIElement = true` 유지)
- 실행 중에 Finder/Launchpad에서 `MacControl.app`을 다시 클릭하면 → 상세 창이 열립니다 (`applicationShouldHandleReopen`).
- 직접 실행하면 상세 창이 바로 열립니다. `--background` 인자(또는 `MACCONTROL_BACKGROUND=1`)로 실행하면 창 없이 메뉴바에만 상주합니다 (로그인 LaunchAgent용).
- `--section <overview|apps|volumes|cleanup|system|localAI|settings>`로 특정 화면을 바로 열 수 있습니다.
- 상세 창이 열려 있는 동안만 Dock/Cmd-Tab에 표시되고, 창을 닫으면 다시 메뉴바 전용 앱으로 돌아갑니다.

### 폴링 · 시스템 이벤트 · 메모리
| 상태 | 동작 |
| --- | --- |
| 팝오버·상세 창 모두 닫힘 | 30초마다 **경량 틱**: 앱 프로세스 내 RAM/CPU 샘플링(`host_statistics64`/`getloadavg`, fork 없음) + `GET /api/health`만 호출. `game-storage/overview`·`system-ai/overview`·`cleanup/preview`는 호출하지 않음. `▶N` 배지 정확도를 위해 60초마다 game-storage overview만 1회 확인(백엔드 3초 캐시, 이벤트로 방금 갱신했으면 생략) |
| 팝오버 열림, 또는 상세 창이 열려 있고 앱이 활성 | 즉시 1회 전체 갱신(직전 3초 이내 갱신이면 생략) 후 설정 주기(기본 15초)로 전체 폴링. 자동 폴링은 스피너를 표시하지 않고, 결과를 모아 바뀐 값만 한 번에 반영 |
| 상세 창이 열려 있지만 다른 앱 사용 중 | 60초마다 경량 틱만 실행(`수동`이면 정지). 창으로 돌아오면 즉시 1회 전체 갱신 |
| 오프라인 | 지수 백오프 15 → 30 → 60 → 120초(상한). 팝오버/창 열림, 수동 새로고침, 잠자기 해제 시 즉시 리셋 |
| 볼륨 장착/해제/이름 변경 (`NSWorkspace.didMount/didUnmount/didRenameVolume`) | 1초 디바운스 후 디스크 상태만 즉시 갱신 |
| 앱 실행/종료 (`didLaunchApplication`/`didTerminateApplication`) | 3초 디바운스 + 최소 15초 간격으로 실행 중 게임만 재확인. MacControl에서 실행한 앱은 1.5초·5초·15초에 단계적으로 재확인 |
| 잠자기/깨어남 (`willSleep`/`didWake`/`screensDidWake`/`sessionDidBecomeActive`) | 잠들기 직전엔 틱만 건너뜀(루프는 유지). 잠자기가 취소돼도 60초 뒤 자동 복구. 깨어나면 2초 후 백오프 리셋 + 즉시 재연결 |

- 다른 앱을 쓰는 동안에는 앱을 앞으로 가져오거나 활성화 정책을 바꾸지 않습니다. 안전 추출·임시 파일 정리 확인창은 배너로 대기하다가 돌아오면 최신 상태를 다시 조회해 표시하고, 10분이 지나면 실행 없이 취소합니다. 다른 앱 사용 중에 상세 창을 닫으면 Dock 아이콘은 다음에 Mac Control이 활성화될 때까지 남습니다.
- 연결 실패는 폴링·사용자 액션 모두 `markOffline`으로 처리돼 백오프 카운터와 라벨(경고 아이콘)이 즉시 갱신됩니다.
- 팝오버 루트는 `AppStore`를 관찰하지 않으며, 닫히면(윈도 occlusion 감지 + onDisappear) 요약 서브트리를 같은 크기의 빈 뷰로 교체해 뷰 그래프·레이어·이미지를 해제합니다. 스파크라인 히스토리는 별도 `MetricHistoryModel`에 보관되고 숨김 상태에선 publish하지 않습니다(열릴 때 1회 반영).
- VoiceOver: 메뉴바 라벨은 "Mac Control, 메모리 62%, 실행 중 게임 1개"처럼 상태를 읽고, 아이콘 전용 버튼에 한국어 접근성 레이블이 있습니다.
- 메뉴바 라벨은 별도 `MenuBarStatusModel`(심볼·지표 문자열·실행 수, 값이 바뀔 때만 대입)만 관찰하므로 `AppStore` 갱신 때마다 라벨이 다시 평가되지 않습니다. RAM %는 백엔드와 같은 공식(익명−퍼저블 + wired + 압축)을 씁니다.
- 동시에 들어온 강제 새로고침은 합쳐서(coalesce) 진행 중 요청이 끝난 뒤 1회만 다시 실행합니다.
- 모두 닫히면 `cleanupPreview`, 선택 상태, 일반 모듈 스냅샷, 배너를 해제하고, 상세 창은 `contentViewController`까지 해제해 SwiftUI 뷰 계층 전체를 반환합니다(다시 열 때 재생성, 위치는 autosave로 복원). 메트릭 히스토리는 60개 링 버퍼로 고정됩니다.
- `URLSession`은 ephemeral + `urlCache = nil`(캐시 객체 자체 없음) + 쿠키 비활성 상태를 유지합니다.

### 보안 규칙 (유지)
- 모든 POST는 `Content-Type: application/json` + 명시적 body(Content-Length), DELETE는 body 없이 JSON Content-Type 헤더만 전송
- 안전 추출: `dry_run=true` → 사용자 확인 → `confirm=true`
- 임시 파일 정리: preview → `dry_run=true` 재검증 → 사용자 확인 → `confirm=true` (허용 목록 `target_ids`만 전송, 임의 경로 없음)
- 앱/볼륨 등록 삭제는 확인 대화상자 후 실행되며, 실제 앱·디스크는 변경하지 않음

### 로그인 자동 실행 (LaunchAgent)
`~/Library/LaunchAgents/io.maccontrol.menubar.plist`의 `ProgramArguments`를 아래처럼 두면 로그인 시 창 없이 상주합니다 (전체 예시는 루트 `README.md` 참고, 앱 경로는 복사한 위치로 바꾸세요).

```xml
<array>
    <string>/usr/bin/open</string>
    <string>-a</string>
    <string>/Users/YOUR_NAME/Applications/MacControl.app</string>
    <string>--args</string>
    <string>--background</string>
</array>
```

## 로컬 빌드 (CLT 전용)

```bash
chmod +x menubar/build-app.sh
./menubar/build-app.sh
```

- 결과물: `menubar/build/MacControl.app` (번들 ID `io.maccontrol.menubar`)
- 앱 아이콘: `menubar/assets/AppIcon.png`(1024×1024 투명 PNG)가 있으면 `sips` + `iconutil`로 `Contents/Resources/AppIcon.icns`를 생성하고 `Info.plist`의 `CFBundleIconFile`에 연결합니다. 없으면 기본 아이콘으로 빌드합니다.
- `MacOSX27.3.sdk`에서 SwiftUIMacros 호환 이슈가 감지되면 자동으로 `SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk`를 사용합니다.
- 빌드 후 `plutil -lint` 및 `codesign --verify --deep --strict` 검증을 자동 수행합니다.
