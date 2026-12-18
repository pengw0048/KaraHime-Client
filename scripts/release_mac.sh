#!/bin/sh
# Build and package a test app from the current checkout; override the service origin with KAROKI_CLOUD_URL.
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
case "${1:-}" in
  -h|--help)
    printf 'Usage: sh scripts/release_mac.sh [output.zip]\n'
    printf 'Builds a test universal Mac app and writes dist/KaraHime-test-mac-universal.zip by default.\n'
    exit 0
    ;;
esac
if [ "$#" -gt 1 ]; then
  printf 'Usage: sh scripts/release_mac.sh [output.zip]\n' >&2
  exit 1
fi
python="$project_dir/.venv/bin/python"
if [ ! -x "$python" ]; then
  printf 'Missing project Python runtime: %s\n' "$python" >&2
  exit 1
fi
output=${1:-"$project_dir/dist/KaraHime-test-mac-universal.zip"}
staging=$(mktemp -d "${TMPDIR:-/tmp}/karahime-release.XXXXXX")
trap 'rm -rf "$staging"' EXIT
trap 'exit 1' HUP INT TERM

# Keep the developer app intact, including when it is already running.
sh "$project_dir/scripts/build_launcher.sh" "$staging/KaraHime.app" test
"$python" "$project_dir/scripts/package_mac.py" \
  --app "$staging/KaraHime.app" --cloud-url "${KAROKI_CLOUD_URL:-https://api.karahime.space}" --output "$output"
