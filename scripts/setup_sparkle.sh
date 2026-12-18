#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
sparkle_version=2.10.0
cache_dir="$project_dir/data/tools/sparkle"
destination="$cache_dir/$sparkle_version"

if [ -f "$destination/Sparkle.framework/Sparkle" ] && [ -x "$destination/bin/generate_keys" ]; then
  printf '%s\n' "$destination"
  exit 0
fi

mkdir -p "$cache_dir"
temporary=$(mktemp -d "$cache_dir/.sparkle-$sparkle_version.XXXXXX")
trap 'rm -rf "$temporary"' EXIT HUP INT TERM
curl --fail --location --silent --show-error --retry 2 \
  "https://github.com/sparkle-project/Sparkle/releases/download/$sparkle_version/Sparkle-$sparkle_version.tar.xz" \
  -o "$temporary/Sparkle.tar.xz"
tar -xJf "$temporary/Sparkle.tar.xz" -C "$temporary"
rm "$temporary/Sparkle.tar.xz"
test -f "$temporary/Sparkle.framework/Sparkle"
test -x "$temporary/bin/generate_keys"
test -x "$temporary/bin/sign_update"
codesign --verify --deep --strict "$temporary/Sparkle.framework"
if [ -e "$destination" ]; then rm -rf "$destination"; fi
mv "$temporary" "$destination"
printf '%s\n' "$destination"
