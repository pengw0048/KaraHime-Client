#!/bin/sh
# Bootstrap without requiring Python, Homebrew, or developer tools.
set -eu
project_dir=${KARAHIME_PROJECT_ROOT:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}
cd "$project_dir"
. "$project_dir/scripts/runtime_env.sh"

if [ "$(uname -s)" != Darwin ]; then
  printf 'KaraHime automatic setup requires macOS 15 or later.\n' >&2
  exit 1
fi
if [ "$KARAHIME_MAC_ARCH" = arm64 ]; then
  uv_arch=aarch64
  uv_sha256=a9c1b29002cf3c83f07fa9cd8a887a3be0107d90e23189721221e7257db8e3d6
elif [ "$KARAHIME_MAC_ARCH" = x86_64 ]; then
  uv_arch=x86_64
  uv_sha256=5f44dcbde809b632f47c36fadb241cb4d6f9af71d0c8f172b5d2026d3dde742c
else
  printf 'Unsupported Mac architecture.\n' >&2
  exit 1
fi
os_major=$(/usr/bin/sw_vers -productVersion | cut -d . -f 1)
if [ "$os_major" -lt 15 ]; then
  printf 'KaraHime automatic setup requires macOS 15 or later.\n' >&2
  exit 1
fi

mkdir -p "$KARAHIME_RUNTIME_DIR/bin"
uv_binary="$KARAHIME_RUNTIME_DIR/bin/uv"
if [ ! -x "$uv_binary" ]; then
  printf '[Setup] Downloading project-local uv 0.13.0.\n' >&2
  work_dir=$(mktemp -d "$KARAHIME_RUNTIME_DIR/uv-install.XXXXXX")
  trap 'rm -rf "$work_dir"' EXIT HUP INT TERM
  download_uv() {
    curl --fail --location --silent --show-error --proto '=https' --proto-redir '=https' --connect-timeout 15 \
      --speed-limit 1 --speed-time 30 --retry 2 --user-agent 'KaraHime/1.0 (+https://karahime.space)' \
      --output "$work_dir/uv.tar.gz" "$1" &&
    printf '%s  %s\n' "$uv_sha256" \
      "$work_dir/uv.tar.gz" | /usr/bin/shasum -a 256 --check --status
  }
  if [ "$KARAHIME_USE_CHINA_MIRROR" = true ] &&
     download_uv "$KARAHIME_DEPENDENCIES_URL/uv-0.13.0-$uv_arch-apple-darwin.tar.gz"; then
    :
  else
    if [ "$KARAHIME_USE_CHINA_MIRROR" = true ]; then
      printf '[Setup] Retrying uv from the upstream release.\n' >&2
    fi
    if ! download_uv https://github.com/astral-sh/uv/releases/download/0.13.0/uv-$uv_arch-apple-darwin.tar.gz; then
      printf '[Setup] Could not download or verify uv from the upstream release.\n' >&2
      exit 1
    fi
  fi
  tar -xzf "$work_dir/uv.tar.gz" -C "$work_dir"
  "$work_dir/uv-$uv_arch-apple-darwin/uv" --version
  mv "$work_dir/uv-$uv_arch-apple-darwin/uv" "$uv_binary"
  rm -rf "$work_dir"
  trap - EXIT HUP INT TERM
fi
printf '[Setup] Preparing project-local Python 3.12.\n' >&2
if [ "$KARAHIME_USE_CHINA_MIRROR" = true ] &&
   UV_PYTHON_INSTALL_MIRROR="$KARAHIME_DEPENDENCIES_URL/python-build-standalone" "$uv_binary" python install 3.12 --no-bin; then
  :
else
  "$uv_binary" python install 3.12 --no-bin
fi
# UV_PYTHON_PREFERENCE=only-managed already restricts this search. New uv
# releases reject combining that preference with --managed-python.
runtime_python=$("$uv_binary" python find 3.12)
"$runtime_python" "$project_dir/scripts/bootstrap_runtime.py" --root "$project_dir"
