#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="${SCRIPT_DIR}/Sources/MacControlMenuBar"
INFO_PLIST="${SCRIPT_DIR}/Info.plist"
BUILD_DIR="${SCRIPT_DIR}/build"
APP_NAME="MacControl"
APP_BUNDLE="${BUILD_DIR}/${APP_NAME}.app"
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
BINARY_PATH="${MACOS_DIR}/${APP_NAME}"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"
ICON_SOURCE="${SCRIPT_DIR}/assets/AppIcon.png"

ARCH="$(uname -m)"
MIN_MACOS="14.0"
TARGET_TRIPLE="${ARCH}-apple-macos${MIN_MACOS}"
FALLBACK_SDK="/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk"

if ! command -v swiftc >/dev/null 2>&1; then
  echo "[ERROR] swiftc를 찾을 수 없습니다. macOS Command Line Tools를 설치해 주세요 (xcode-select --install)." >&2
  exit 1
fi

# Collect Swift source files deterministically
SWIFT_FILES=()
while IFS= read -r file; do
  SWIFT_FILES+=("$file")
done < <(find "${SRC_DIR}" -type f -name '*.swift' | LC_ALL=C sort)

if [[ ${#SWIFT_FILES[@]} -eq 0 ]]; then
  echo "[ERROR] Swift 소스 파일이 없습니다: ${SRC_DIR}" >&2
  exit 1
fi

echo "==> ${APP_NAME}.app 빌드 준비 (${#SWIFT_FILES[@]}개 Swift 파일, target: ${TARGET_TRIPLE})"

# Prepare clean app bundle skeleton
rm -rf "${APP_BUNDLE}"
mkdir -p "${MACOS_DIR}"
cp "${INFO_PLIST}" "${CONTENTS_DIR}/Info.plist"
printf 'APPL????' > "${CONTENTS_DIR}/PkgInfo"

# App icon: menubar/assets/AppIcon.png (1024x1024) -> Contents/Resources/AppIcon.icns
build_app_icon() {
  local work_dir iconset size
  if [[ ! -f "${ICON_SOURCE}" ]]; then
    echo "==> 앱 아이콘 없음 (${ICON_SOURCE}) — 기본 아이콘으로 빌드합니다."
    /usr/libexec/PlistBuddy -c "Delete :CFBundleIconFile" "${CONTENTS_DIR}/Info.plist" >/dev/null 2>&1 || true
    return 0
  fi
  if ! command -v iconutil >/dev/null 2>&1; then
    echo "[ERROR] iconutil을 찾을 수 없습니다." >&2
    return 1
  fi
  echo "==> 앱 아이콘 생성 (sips + iconutil): ${ICON_SOURCE}"
  work_dir="$(mktemp -d)"
  iconset="${work_dir}/AppIcon.iconset"
  mkdir -p "${iconset}"
  for size in 16 32 128 256 512; do
    sips -s format png -z "${size}" "${size}" "${ICON_SOURCE}" --out "${iconset}/icon_${size}x${size}.png" >/dev/null
    sips -s format png -z "$((size * 2))" "$((size * 2))" "${ICON_SOURCE}" --out "${iconset}/icon_${size}x${size}@2x.png" >/dev/null
  done
  mkdir -p "${RESOURCES_DIR}"
  iconutil --convert icns "${iconset}" --output "${RESOURCES_DIR}/AppIcon.icns"
  rm -rf "${work_dir}"
  /usr/libexec/PlistBuddy -c "Set :CFBundleIconFile AppIcon" "${CONTENTS_DIR}/Info.plist" >/dev/null 2>&1 \
    || /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string AppIcon" "${CONTENTS_DIR}/Info.plist"
  echo "    -> ${RESOURCES_DIR}/AppIcon.icns ($(du -h "${RESOURCES_DIR}/AppIcon.icns" | awk '{print $1}'))"
}
build_app_icon

compile_with_sdk() {
  local sdk_path="$1"
  local err_log="$2"
  echo "==> swiftc 컴파일 실행 (SDK: ${sdk_path})"
  SDKROOT="${sdk_path}" swiftc \
    -O \
    -parse-as-library \
    -target "${TARGET_TRIPLE}" \
    -sdk "${sdk_path}" \
    -framework SwiftUI \
    -framework AppKit \
    -framework Foundation \
    "${SWIFT_FILES[@]}" \
    -o "${BINARY_PATH}" 2>"${err_log}"
}

ERR_LOG="$(mktemp)"
trap 'rm -f "${ERR_LOG}"' EXIT

if [[ -n "${SDKROOT:-}" ]]; then
  SELECTED_SDK="${SDKROOT}"
  if ! compile_with_sdk "${SELECTED_SDK}" "${ERR_LOG}"; then
    cat "${ERR_LOG}" >&2
    exit 1
  fi
else
  DEFAULT_SDK="$(xcrun --show-sdk-path 2>/dev/null || echo "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk")"
  if compile_with_sdk "${DEFAULT_SDK}" "${ERR_LOG}"; then
    SELECTED_SDK="${DEFAULT_SDK}"
  else
    if grep -qE "SwiftUIMacros|external macro implementation|MacOSX27\.3\.sdk" "${ERR_LOG}" && [[ -d "${FALLBACK_SDK}" ]]; then
      echo "==> 기본 SDK(${DEFAULT_SDK})에서 SwiftUIMacros/SDK 호환 이슈 감지 — ${FALLBACK_SDK}로 자동 전환합니다."
      if ! compile_with_sdk "${FALLBACK_SDK}" "${ERR_LOG}"; then
        cat "${ERR_LOG}" >&2
        exit 1
      fi
      SELECTED_SDK="${FALLBACK_SDK}"
    else
      cat "${ERR_LOG}" >&2
      exit 1
    fi
  fi
fi

# Print any compiler warnings (if present) without hiding them
if [[ -s "${ERR_LOG}" ]]; then
  cat "${ERR_LOG}" >&2
fi

chmod +x "${BINARY_PATH}"

# Clear extended attributes before ad-hoc signing so strict verification succeeds cleanly
xattr -cr "${APP_BUNDLE}" 2>/dev/null || true

echo "==> Info.plist 구문 검증 (plutil -lint)"
plutil -lint "${CONTENTS_DIR}/Info.plist"

echo "==> Ad-hoc 코드서명 (codesign)"
codesign --force --deep --sign - --timestamp=none "${APP_BUNDLE}"

echo "==> 코드서명 엄격 검증 (codesign --verify --deep --strict)"
codesign --verify --deep --strict --verbose=2 "${APP_BUNDLE}"

echo ""
echo "[OK] 빌드 및 검증 완료:"
echo "  - App Bundle : ${APP_BUNDLE}"
echo "  - SDK Used   : ${SELECTED_SDK}"
echo "  - Binary     : $(file -b "${BINARY_PATH}")"
echo "  - Size       : $(du -sh "${APP_BUNDLE}" | awk '{print $1}')"
