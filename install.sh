#!/usr/bin/env bash
set -euo pipefail

PLUGIN_NAME="agy-floating-hud"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
DATA_DIR="${HOME}/.gemini/antigravity/plugin_data/${PLUGIN_NAME}"

usage() {
  cat <<EOF
Usage: ./install.sh [OPTIONS]

Build and install AGY Floating HUD for Antigravity 2.0 Desktop (macOS).

Options:
  --link         Symlink ${TARGET_DIR} to this directory (default)
  --copy         Copy plugin files into ${TARGET_DIR}
  --rebuild          Force recompiling macos/AgyFloatingHud.app
  --no-launch        Do not auto-start AgyFloatingHud.app immediately after install
  --codex-hooks      Register optional low-latency Codex hooks (enable tracking in the HUD)
  --no-codex-hooks   Skip Codex hook registration (default)
  --uninstall        Stop helper and remove ${TARGET_DIR}
  -h, --help         Show this help message
EOF
}

MODE="link"
REBUILD=0
AUTO_LAUNCH=1
INSTALL_CODEX_HOOKS=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --link)
      MODE="link"
      shift
      ;;
    --copy)
      MODE="copy"
      shift
      ;;
    --rebuild)
      REBUILD=1
      shift
      ;;
    --no-launch)
      AUTO_LAUNCH=0
      shift
      ;;
    --codex-hooks)
      INSTALL_CODEX_HOOKS=1
      shift
      ;;
    --no-codex-hooks)
      INSTALL_CODEX_HOOKS=0
      shift
      ;;
    --uninstall)
      if [[ -f "${SCRIPT_DIR}/hooks/codex_hooks_install.py" ]]; then
        python3 "${SCRIPT_DIR}/hooks/codex_hooks_install.py" --uninstall || true
      fi
      pkill -x AgyFloatingHud 2>/dev/null || true
      rm -rf "${TARGET_DIR}"
      echo "Stopped AgyFloatingHud and removed ${TARGET_DIR}"
      exit 0
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

chmod +x "${SCRIPT_DIR}/install.sh" "${SCRIPT_DIR}/hooks/hud_tracker.py" "${SCRIPT_DIR}/hooks/codex_hooks_install.py"

# Build native macOS Floating HUD app bundle
if [[ "$(uname -s)" == "Darwin" ]]; then
  HUD_SRC="${SCRIPT_DIR}/macos/AgyFloatingHud.swift"
  HUD_APP="${SCRIPT_DIR}/macos/AgyFloatingHud.app"
  HUD_BIN="${HUD_APP}/Contents/MacOS/AgyFloatingHud"
  HUD_PLIST="${HUD_APP}/Contents/Info.plist"

  if [[ "${REBUILD}" == "1" || ! -x "${HUD_BIN}" || "${HUD_SRC}" -nt "${HUD_BIN}" ]]; then
    echo "Compiling native macOS Dynamic Capsule HUD (AgyFloatingHud.app)..."
    mkdir -p "${HUD_APP}/Contents/MacOS"
    cat > "${HUD_PLIST}" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key>
  <string>AgyFloatingHud</string>
  <key>CFBundleIdentifier</key>
  <string>com.biTQm.agy-floating-hud</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>AGY Floating HUD</string>
  <key>CFBundleDisplayName</key>
  <string>AGY Floating HUD</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>LSUIElement</key>
  <true/>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
PLIST
    pkill -x AgyFloatingHud 2>/dev/null || true
    swiftc -swift-version 5 -parse-as-library -O \
      -lsqlite3 -framework Cocoa -framework AppKit -framework SwiftUI \
      "${HUD_SRC}" -o "${HUD_BIN}"
    codesign --force --deep --sign - "${HUD_APP}" >/dev/null 2>&1 || true
    echo "Built & signed ${HUD_APP}"
  fi
fi

mkdir -p "${HOME}/.gemini/config/plugins" "${DATA_DIR}"
rm -rf "${TARGET_DIR}"

if [[ "${MODE}" == "copy" ]]; then
  mkdir -p "${TARGET_DIR}"
  rsync -a --exclude '.git' --exclude '.DS_Store' --exclude '__pycache__' "${SCRIPT_DIR}/" "${TARGET_DIR}/"
  chmod +x "${TARGET_DIR}/install.sh" "${TARGET_DIR}/hooks/hud_tracker.py" "${TARGET_DIR}/hooks/codex_hooks_install.py"
  echo "Copied ${SCRIPT_DIR} -> ${TARGET_DIR}"
else
  ln -s "${SCRIPT_DIR}" "${TARGET_DIR}"
  echo "Linked ${TARGET_DIR} -> ${SCRIPT_DIR}"
fi

if [[ "${INSTALL_CODEX_HOOKS}" == "1" && -d "${HOME}/.codex" ]]; then
  python3 "${TARGET_DIR}/hooks/codex_hooks_install.py" --install --tracker "${TARGET_DIR}/hooks/hud_tracker.py"
  echo "Synced Codex lifecycle hooks in ${HOME}/.codex/hooks.json"
fi

if [[ "${AUTO_LAUNCH}" == "1" && "$(uname -s)" == "Darwin" ]]; then
  FAST_BRIDGE_JSON="${DATA_DIR}/fast_bridge.json"
  if [[ -f "${FAST_BRIDGE_JSON}" ]]; then
    FB_PID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("pid",""))' "${FAST_BRIDGE_JSON}" 2>/dev/null || true)"
    if [[ -n "${FB_PID}" ]]; then
      kill -TERM "${FB_PID}" 2>/dev/null || true
    fi
  fi

  SIDECAR_LOG="${HOME}/.gemini/antigravity/sidecar_data/${PLUGIN_NAME}/floating_hud/logs/sidecar.log"
  if [[ -f "${SIDECAR_LOG}" ]]; then
    for PORT in $(grep -Eo '127\.0\.0\.1:[0-9]+' "${SIDECAR_LOG}" | tail -n 5 | cut -d: -f2 | sort -u || true); do
      SIDECAR_PID="$(lsof -ti tcp:"${PORT}" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
      if [[ -n "${SIDECAR_PID}" ]]; then
        kill -TERM "${SIDECAR_PID}" 2>/dev/null || true
      fi
    done
  fi

  ACTIVE_APP="${TARGET_DIR}/macos/AgyFloatingHud.app"
  if [[ -d "${ACTIVE_APP}" ]]; then
    pkill -x AgyFloatingHud 2>/dev/null || true
    sleep 0.2
    open -g -a "${ACTIVE_APP}"
    echo "Launched AGY Floating HUD on desktop (right-click HUD or open Antigravity side panel to configure)."
  fi
fi
