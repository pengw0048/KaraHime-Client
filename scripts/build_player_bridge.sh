#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output="$project_dir/data/tools/karahime-titlebar.dylib"
temporary="$output.build-$$"
trap 'rm -f "$temporary"' EXIT HUP INT TERM
mkdir -p "$project_dir/data/tools"

xcrun clang -arch arm64 -arch x86_64 -mmacosx-version-min=15.0 -O2 -fobjc-arc -fblocks \
  -Wall -Wextra -Werror -dynamiclib \
  "$project_dir/native/player/titlebar.m" "$project_dir/native/player/controller.m" \
  "$project_dir/native/player/subtitle.m" \
  -framework Cocoa -framework WebKit -framework QuartzCore -framework MediaPlayer \
  -framework AVFoundation -framework CoreAudio -framework AudioToolbox \
  -Wl,-U,_ass_render_frame -Wl,-U,_ass_set_margins -Wl,-U,_ass_renderer_done \
  -Wl,-install_name,@rpath/karahime-titlebar.dylib -o "$temporary"
codesign --force --sign - "$temporary"
codesign --verify --strict "$temporary"
# Existing players retain the previously loaded library while a build completes.
mv "$temporary" "$output"
printf 'Built %s\n' "$output"
