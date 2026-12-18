#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
app_dir=${1:-"$project_dir/KaraHime.app"}
# Only public releases embed Sparkle, so test and developer apps never update to the public build.
channel=${2:-test}
case "$channel" in public|test) ;; *) printf 'Unknown channel: %s\n' "$channel" >&2; exit 1 ;; esac
app_version=$(awk -F '"' '/^\[project\]$/ { project = 1; next } /^\[/ { project = 0 } project && /^version[[:space:]]*=/ { print $2; exit }' "$project_dir/pyproject.toml")
if [ -z "$app_version" ]; then
  printf 'Missing project version in pyproject.toml.\n' >&2
  exit 1
fi
sparkle_settings=
set -- -O
if [ "$channel" = public ]; then
  public_key_path="$project_dir/native/launcher/sparkle-public-key.txt"
  if [ ! -f "$public_key_path" ]; then
    printf 'Missing Sparkle public key: %s\n' "$public_key_path" >&2
    exit 1
  fi
  sparkle_public_key=$(tr -d '\r\n' < "$public_key_path")
  case "$sparkle_public_key" in
    *[!A-Za-z0-9+/=]*|'') printf 'Invalid Sparkle public key.\n' >&2; exit 1 ;;
  esac
  if [ "${#sparkle_public_key}" -ne 44 ]; then
    printf 'Invalid Sparkle public key length.\n' >&2
    exit 1
  fi
  sparkle_dir=$(sh "$project_dir/scripts/setup_sparkle.sh")
  set -- "$@" -D KARAHIME_SPARKLE -F "$sparkle_dir" -framework Sparkle \
    -Xlinker -rpath -Xlinker '@executable_path/../Frameworks'
  sparkle_settings="<key>SUFeedURL</key><string>https://karahime.space/site-assets/appcast.xml</string>
<key>SUPublicEDKey</key><string>$sparkle_public_key</string>
<key>SUEnableAutomaticChecks</key><true/>
<key>SUAutomaticallyUpdate</key><true/>
<key>SUEnableSystemProfiling</key><false/>
<key>SUVerifyUpdateBeforeExtraction</key><true/>"
fi
build_dir="$project_dir/data/tools/launcher-build"
mkdir -p "$build_dir/module-cache" "$app_dir/Contents/MacOS" "$app_dir/Contents/Resources"

cat > "$app_dir/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.karahime.launcher</string>
<key>CFBundleName</key><string>KaraHime</string>
<key>CFBundleDisplayName</key><string>KaraHime</string>
<key>CFBundleDevelopmentRegion</key><string>zh-Hans</string>
<key>CFBundleLocalizations</key><array><string>zh-Hans</string><string>en</string></array>
<key>CFBundleExecutable</key><string>KaraHime</string>
<key>CFBundleIconFile</key><string>AppIcon.icns</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$app_version</string>
<key>CFBundleVersion</key><string>$app_version</string>
<key>LSMinimumSystemVersion</key><string>15.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSMicrophoneUsageDescription</key><string>歌罗姬使用您选择的麦克风进行监听和录音。</string>
<key>NSPrincipalClass</key><string>NSApplication</string>
$sparkle_settings
</dict></plist>
PLIST

mkdir -p "$app_dir/Contents/Resources/en.lproj" "$app_dir/Contents/Resources/zh-Hans.lproj"
cat > "$app_dir/Contents/Resources/en.lproj/InfoPlist.strings" <<'LOCALIZATION'
"NSMicrophoneUsageDescription" = "KaraHime uses your selected microphone for monitoring and recording.";
LOCALIZATION
cat > "$app_dir/Contents/Resources/zh-Hans.lproj/InfoPlist.strings" <<'LOCALIZATION'
"NSMicrophoneUsageDescription" = "歌罗姬使用您选择的麦克风进行监听和录音。";
LOCALIZATION

framework_dir="$app_dir/Contents/Frameworks/Sparkle.framework"
if [ -e "$framework_dir" ]; then rm -rf "$framework_dir"; fi
if [ "$channel" = public ]; then
  mkdir -p "$app_dir/Contents/Frameworks"
  ditto "$sparkle_dir/Sparkle.framework" "$framework_dir"
fi
for arch in arm64 x86_64; do
  xcrun swiftc -target "$arch-apple-macos15.0" "$@" \
    -module-cache-path "$build_dir/module-cache" \
    "$project_dir/native/launcher/main.swift" -framework AppKit -framework WebKit \
    -o "$build_dir/launcher-$arch"
done
xcrun lipo -create "$build_dir/launcher-arm64" "$build_dir/launcher-x86_64" -output "$app_dir/Contents/MacOS/KaraHime"
xcrun swift -module-cache-path "$build_dir/module-cache" "$project_dir/scripts/build_app_icon.swift" \
  "$project_dir/web/assets/app-icon.png" "$app_dir/Contents/Resources"
rm -f "$app_dir/Contents/Resources/mascot.png" "$app_dir/Contents/Resources/karahime-lyric-title"
sh "$project_dir/scripts/build_mic_helper.sh"
cp "$project_dir/data/tools/karoki-mic-helper" "$app_dir/Contents/Resources/karoki-mic-helper"
sh "$project_dir/scripts/build_player_bridge.sh"
cp "$project_dir/data/tools/karahime-titlebar.dylib" "$app_dir/Contents/Resources/karahime-titlebar.dylib"
codesign --force --sign - "$app_dir"
codesign --verify --deep --strict "$app_dir"
printf 'Built %s\n' "$app_dir"
