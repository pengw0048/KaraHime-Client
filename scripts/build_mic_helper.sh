#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
tools_dir="$project_dir/data/tools"
build_dir="$tools_dir/mic-helper"
mkdir -p "$build_dir/module-cache"

# Embed the purpose string in the CLI executable. The executable requests
# access only after an explicit --monitor, --input, and --output invocation.
cat > "$build_dir/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.karoki.mic-helper</string>
<key>CFBundleName</key><string>KaraHime Microphone Helper</string>
<key>NSMicrophoneUsageDescription</key><string>Monitor the explicitly selected microphone through the explicitly selected karaoke output device.</string>
</dict></plist>
PLIST

for arch in arm64 x86_64; do
  xcrun swiftc -target "$arch-apple-macos15.0" -O -parse-as-library \
    -module-cache-path "$build_dir/module-cache" \
    "$project_dir/native/mic-helper/main.swift" \
    -framework AVFoundation -framework CoreAudio -framework AudioToolbox \
    -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$build_dir/Info.plist" \
    -o "$build_dir/mic_helper-$arch"
done
xcrun lipo -create "$build_dir/mic_helper-arm64" "$build_dir/mic_helper-x86_64" -output "$tools_dir/karoki-mic-helper"
printf 'Built %s\nDefault dry run: %s --list\n' "$tools_dir/karoki-mic-helper" "$tools_dir/karoki-mic-helper"
