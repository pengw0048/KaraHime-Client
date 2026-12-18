#!/bin/sh
# Source after entering the project directory, or set KARAHIME_PROJECT_ROOT.
# This changes only the launch process environment, never shell profiles.
KARAHIME_PROJECT_ROOT=${KARAHIME_PROJECT_ROOT:-$PWD}
KARAHIME_RUNTIME_DIR="$KARAHIME_PROJECT_ROOT/data/tools/runtime"
# A translated terminal still needs native tools. Check before running uv or Python.
KARAHIME_MAC_ARCH=$(uname -m)
if [ "$KARAHIME_MAC_ARCH" = x86_64 ] && [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null || true)" = 1 ]; then
  KARAHIME_MAC_ARCH=arm64
fi
export KARAHIME_MAC_ARCH

runtime_arch_changed() {
  installed_arch=$(/usr/bin/plutil -extract architecture raw -o - \
    "$KARAHIME_PROJECT_ROOT/data/tools/setup-state.json" 2>/dev/null || true)
  # Older installations have no architecture field. Inspect the pinned thin uv without executing it.
  case "$installed_arch" in
    arm64|x86_64) ;;
    *)
      case "$(/usr/bin/file -Lb "$KARAHIME_RUNTIME_DIR/bin/uv" 2>/dev/null)" in
        "Mach-O 64-bit executable x86_64"*) installed_arch=x86_64 ;;
        "Mach-O 64-bit executable arm64"*) installed_arch=arm64 ;;
        *) return 1 ;;
      esac ;;
  esac
  [ "$installed_arch" != "$KARAHIME_MAC_ARCH" ]
}

PATH="$KARAHIME_RUNTIME_DIR/bin:$PATH"
UV_PYTHON_INSTALL_DIR="$KARAHIME_RUNTIME_DIR/python"
UV_PYTHON_BIN_DIR="$KARAHIME_RUNTIME_DIR/bin"
UV_CACHE_DIR="$KARAHIME_RUNTIME_DIR/uv-cache"
UV_TOOL_DIR="$KARAHIME_RUNTIME_DIR/uv-tools"
UV_TOOL_BIN_DIR="$KARAHIME_RUNTIME_DIR/bin"
UV_PYTHON_PREFERENCE=only-managed
UV_NO_MODIFY_PATH=1
npm_config_cache="$KARAHIME_RUNTIME_DIR/npm-cache"
PLAYWRIGHT_BROWSERS_PATH="$KARAHIME_PROJECT_ROOT/data/browsers"
KARAHIME_USE_CHINA_MIRROR=$(/usr/bin/plutil -extract use_china_mirror raw -expect bool -o - \
  "$KARAHIME_PROJECT_ROOT/data/app-preferences.json" 2>/dev/null || printf 'false')
KARAHIME_DEPENDENCIES_URL="https://downloads.karahime.space/dependencies"
# Setup installs, and startup checks, the same locked dependency set.
KARAHIME_UV_SYNC_ARGS="--locked --no-dev --python 3.12"
export KARAHIME_PROJECT_ROOT KARAHIME_RUNTIME_DIR PATH UV_PYTHON_INSTALL_DIR
export UV_PYTHON_BIN_DIR UV_CACHE_DIR UV_TOOL_DIR UV_TOOL_BIN_DIR
export UV_PYTHON_PREFERENCE UV_NO_MODIFY_PATH npm_config_cache PLAYWRIGHT_BROWSERS_PATH
export KARAHIME_UV_SYNC_ARGS
export KARAHIME_USE_CHINA_MIRROR KARAHIME_DEPENDENCIES_URL
