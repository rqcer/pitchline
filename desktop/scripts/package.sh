#!/bin/bash
# Build Pitchline.app (desktop/dist/Pitchline-darwin-<arch>/Pitchline.app).
set -e
cd "$(dirname "$0")/.."
ROOT="$(cd .. && pwd)"
ARCH="$(uname -m | sed 's/x86_64/x64/')"
[ -d node_modules/electron ] || npm install --no-audit --no-fund
[ -d node_modules/electron/dist ] || node node_modules/electron/install.js
find "$ROOT/backend" -name __pycache__ -type d -prune -exec rm -rf {} +
[ -f build/icon.icns ] || "${PYTHON:-python3}" scripts/make_icon.py build
# On-device word timing for lyrics (macOS speech recognition), built with the Xcode tools if present.
if command -v swiftc >/dev/null 2>&1; then
  mkdir -p "$ROOT/backend/bin"
  swiftc -O -parse-as-library -target "$(uname -m)-apple-macos26.0" \
    -o "$ROOT/backend/bin/pitchline-asr" "$ROOT/backend/native/pitchline-asr.swift" \
    || echo "warning: couldn't build the speech helper; lyrics will be timed without it"
  # Low-latency "hear yourself" through the Mac's headphone jack (CoreAudio); the engine builds it if missing.
  swiftc -O -parse-as-library -target "$(uname -m)-apple-macos26.0" \
    -o "$ROOT/backend/bin/pitchline-monitor" "$ROOT/backend/native/pitchline-monitor.swift" \
    || echo "warning: couldn't build the live monitor helper; the engine will try again when it's first used"
fi
npx @electron/packager . Pitchline "$@" \
  --platform=darwin --arch="$ARCH" \
  --out=dist --overwrite \
  --icon=build/icon.icns \
  --app-bundle-id=app.pitchline.desktop \
  --app-version="$(node -p "require('./package.json').version")" --build-version=1 \
  --extend-info=build/Info.extra.plist \
  --extra-resource="$ROOT/backend" --extra-resource="$ROOT/web" \
  --ignore='^/dist' --ignore='^/build' --ignore='^/scripts' \
  --prune=true --asar
APP="dist/Pitchline-darwin-$ARCH/Pitchline.app"
# Ad-hoc signature so macOS runs the locally built app and remembers its microphone permission.
codesign --force --deep --sign - "$APP"
echo "Built: desktop/$APP"
