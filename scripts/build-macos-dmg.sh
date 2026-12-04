#!/usr/bin/env bash
set -euo pipefail

# Build a native macOS ClipSync.app (arm64 on Apple Silicon, x86_64 on Intel) and package it into a .dmg.
# Must be run on macOS (e.g., MacBook Air M1 A2337 or GitHub Actions macOS runner).

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Error: macOS .app and .dmg packaging requires macOS (Darwin) with PyInstaller + hdiutil." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LAPTOP_ROOT="${REPO_ROOT}/Laptop"
OUT_DIR="${REPO_ROOT}/releases/mac"
ARCH="${CLIPSYNC_MAC_ARCH:-$(uname -m)}"
DMG_NAME="ClipSync-mac-${ARCH}.dmg"
DMG_PATH="${OUT_DIR}/${DMG_NAME}"
VENV_DIR="${LAPTOP_ROOT}/.venv-mac"

cd "${LAPTOP_ROOT}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ ! -d "${VENV_DIR}" ]]; then
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

source "${VENV_DIR}/bin/activate"
python -m pip install --upgrade pip
pip install -r requirements.txt

rm -rf "${LAPTOP_ROOT}/build/ClipSync" "${LAPTOP_ROOT}/build/ClipSync.spec" "${LAPTOP_ROOT}/dist/ClipSync" "${LAPTOP_ROOT}/dist/ClipSync.app"

pyinstaller \
  --noconfirm \
  --clean \
  --onedir \
  --windowed \
  --target-arch "${ARCH}" \
  --name ClipSync \
  --osx-bundle-identifier com.clipsync.app \
  --specpath "${LAPTOP_ROOT}/build" \
  --icon "${LAPTOP_ROOT}/assets/icon.icns" \
  --add-data "${LAPTOP_ROOT}/web:web" \
  --add-data "${LAPTOP_ROOT}/assets:assets" \
  --collect-all customtkinter \
  --hidden-import pystray._darwin \
  --hidden-import AppKit \
  --hidden-import Foundation \
  --hidden-import PyObjCTools.MachSignals \
  --hidden-import uvicorn.logging \
  --hidden-import uvicorn.loops.auto \
  --hidden-import uvicorn.protocols.http.auto \
  --hidden-import uvicorn.protocols.websockets.auto \
  --hidden-import uvicorn.lifespan.on \
  "${LAPTOP_ROOT}/main.py"

APP_BUNDLE="${LAPTOP_ROOT}/dist/ClipSync.app"
if [[ ! -d "${APP_BUNDLE}" ]]; then
  echo "Error: Expected app bundle not found at ${APP_BUNDLE}" >&2
  exit 1
fi

PLIST="${APP_BUNDLE}/Contents/Info.plist"
if command -v /usr/libexec/PlistBuddy >/dev/null 2>&1 && [[ -f "${PLIST}" ]]; then
  /usr/libexec/PlistBuddy -c "Delete :LSMinimumSystemVersion" "${PLIST}" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 11.0" "${PLIST}"
  /usr/libexec/PlistBuddy -c "Delete :NSHighResolutionCapable" "${PLIST}" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :NSHighResolutionCapable bool true" "${PLIST}"
fi

# Ad-hoc sign so Apple Silicon (M1+) accepts Mach-O code signatures locally
codesign --force --deep --sign - "${APP_BUNDLE}"

STAGING_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "${STAGING_DIR}"
}
trap cleanup EXIT

cp -R "${APP_BUNDLE}" "${STAGING_DIR}/ClipSync.app"
ln -s /Applications "${STAGING_DIR}/Applications"

mkdir -p "${OUT_DIR}"
rm -f "${DMG_PATH}"

hdiutil create \
  -volname "ClipSync" \
  -srcfolder "${STAGING_DIR}" \
  -ov \
  -format UDZO \
  "${DMG_PATH}"

echo "Built macOS DMG (${ARCH}): ${DMG_PATH}"
