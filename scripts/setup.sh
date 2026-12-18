#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export KARAHIME_PROJECT_ROOT="$PWD"
. scripts/runtime_env.sh
# After Migration Assistant, these paths can contain valid executables for the other CPU.
# Keep the previous files together and leave the library, browser profile and settings alone.
if runtime_arch_changed; then
  backup=$(mktemp -d "$KARAHIME_PROJECT_ROOT/data/tools/previous-runtime.XXXXXXXX")
  for path in .venv data/browsers data/tools/karoki-mic-helper data/tools/runtime; do
    if [ -e "$path" ] || [ -L "$path" ]; then mv "$path" "$backup/"; fi
  done
  printf '[Setup] Moved the old runtime to %s.\n' "$backup" >&2
fi
# Preserve the previous installation for update detection, while invalidating readiness.
if [ -f data/tools/setup-state.json ]; then
  mv -f data/tools/setup-state.json data/tools/setup-state.previous.json
fi
printf '[SetupStage] 1/6\n' >&2
sh scripts/bootstrap.sh
printf '[SetupStage] 2/6\n' >&2
printf '[Setup] Installing locked application dependencies.\n' >&2
setup_python=$(uv python find --system 3.12)
install_python_from_mirror() (
  printf '[Setup] Using the Tsinghua PyPI mirror for locked Python packages.\n' >&2
  requirements=$(mktemp "$KARAHIME_RUNTIME_DIR/requirements.XXXXXX") || exit
  trap 'rm -f "$requirements"' EXIT
  uv export --frozen --format requirements-txt --no-dev \
    --no-emit-project --quiet -o "$requirements" &&
  { [ -x .venv/bin/python ] || uv venv --python "$setup_python"; } &&
  "$setup_python" scripts/uv_sync_progress.py uv pip sync --python .venv/bin/python \
    --default-index https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple --require-hashes "$requirements"
)
if [ "$KARAHIME_USE_CHINA_MIRROR" = true ] && install_python_from_mirror; then
  :
else
  if [ "$KARAHIME_USE_CHINA_MIRROR" = true ]; then
    printf '[Setup] Retrying Python packages from the standard index.\n' >&2
  fi
  "$setup_python" scripts/uv_sync_progress.py uv sync $KARAHIME_UV_SYNC_ARGS
fi
printf '[SetupStage] 3/6\n' >&2
printf '[Setup] Preparing the application search browser.\n' >&2
if [ "$KARAHIME_USE_CHINA_MIRROR" = true ] &&
   PLAYWRIGHT_DOWNLOAD_HOST="$KARAHIME_DEPENDENCIES_URL/playwright" .venv/bin/playwright install chromium --only-shell; then
  :
else
  if [ "$KARAHIME_USE_CHINA_MIRROR" = true ]; then
    printf '[Setup] Retrying Chromium from the standard Playwright CDN.\n' >&2
  fi
  .venv/bin/playwright install chromium --only-shell
fi
printf '[SetupStage] 4/6\n' >&2
printf '[Setup] Preparing the local player.\n' >&2
.venv/bin/python scripts/setup_player.py
printf '[SetupStage] 5/6\n' >&2
printf '[Setup] Removing resources that earlier versions downloaded.\n' >&2
.venv/bin/python -m karoki.required_resources
# Downloaded packages (the installed ones are in .venv) and the Japanese tools of versions that prepared songs here.
# Keep local resources in source checkouts.
if [ ! -e .git ]; then
  uv cache clean --quiet || printf '[Setup] The package cache could not be removed.\n' >&2
  # A folder reached through a link belongs to another installation.
  for folder in data/models data/tools; do
    if [ "$(cd "$folder" 2>/dev/null && pwd -P)" = "$(pwd -P)/$folder" ]; then rm -rf "$folder/japanese"; fi
  done
fi
printf '[SetupStage] 6/6\n' >&2
# Microphone support is optional for search, preparation, and playback. Never
# invoke the system developer-tool installation prompt during app setup.
mic_status=ready
# An older helper than its source (a checkout that moved on) is replaced as well.
if [ ! -x data/tools/karoki-mic-helper ] || [ native/mic-helper/main.swift -nt data/tools/karoki-mic-helper ]; then
  app_bundle=${KARAHIME_APP_BUNDLE:-"$PWD/KaraHime.app"}
  bundled_helper="$app_bundle/Contents/Resources/karoki-mic-helper"
  if [ -x "$bundled_helper" ]; then
    printf '[Setup] Reusing the bundled microphone helper.\n' >&2
    cp "$bundled_helper" data/tools/karoki-mic-helper
    chmod 755 data/tools/karoki-mic-helper
  else
  developer_dir=$(/usr/bin/xcode-select -p 2>/dev/null || true)
  if [ -n "$developer_dir" ] && { [ -x "$developer_dir/usr/bin/swiftc" ] || \
     [ -x "$developer_dir/Toolchains/XcodeDefault.xctoolchain/usr/bin/swiftc" ]; }; then
    printf '[Setup] Building the local microphone helper.\n' >&2
    if ! sh scripts/build_mic_helper.sh; then
      mic_status=build_failed
      printf '[Setup] Microphone helper build failed; the application can still start.\n' >&2
    fi
  else
    mic_status=developer_tools_missing
    printf '[Setup] Microphone support needs Apple Command Line Tools; no system installer was opened.\n' >&2
  fi
  fi
fi
KARAHIME_MIC_SETUP_STATUS="$mic_status" .venv/bin/python - <<'PY'
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from karoki.required_resources import finish_setup
root = Path.cwd()
with sync_playwright() as playwright:
    browsers = Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
    # Playwright reports full Chrome's path even for a shell-only installation.
    build = Path(playwright.chromium.executable_path).relative_to(browsers).parts[0]
    shell = browsers / build.replace("chromium-", "chromium_headless_shell-")
    chromium = next(shell.glob("*/chrome-headless-shell"))
finish_setup(root, chromium, root / "data/tools/mpv/mpv.app/Contents/MacOS/mpv", os.environ["KARAHIME_MIC_SETUP_STATUS"])
PY
printf '[Setup] KaraHime is ready. Runtime and processing resources are installed.\n' >&2
