#!/usr/bin/env bash
# Builds "Wakari Capture.app" into ./build without needing Xcode (Command Line Tools are enough).
#   scripts/build-app.sh            # release build
#   scripts/build-app.sh --install  # also copy to ~/Applications and launch
set -euo pipefail
cd "$(dirname "$0")/.."

CONFIG=release
APP="build/Wakari Capture.app"

swift build -c "$CONFIG" --product WakariCapture
BIN="$(swift build -c "$CONFIG" --show-bin-path)/WakariCapture"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/WakariCapture"
cp Resources/Info.plist "$APP/Contents/Info.plist"

# The version shown in the app comes from ./VERSION (semantic versioning: MAJOR.MINOR.PATCH).
VERSION="$(tr -d '[:space:]' < VERSION)"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $(git rev-list --count HEAD 2>/dev/null || echo 1)" "$APP/Contents/Info.plist"

# Sign with the local identity from scripts/setup-signing.sh if it exists, so every build has the
# same signature and macOS remembers Keychain and microphone permission across updates.
# Otherwise fall back to an ad-hoc signature (macOS then treats each build as a new app).
IDENTITY="${WAKARI_SIGN_IDENTITY:-Wakari Local Signing}"
if security find-certificate -c "$IDENTITY" >/dev/null 2>&1; then
  codesign --force --sign "$IDENTITY" --identifier dev.wakari.capture "$APP"
  echo "Signed with \"$IDENTITY\""
else
  codesign --force --sign - --identifier dev.wakari.capture "$APP"
  echo "Ad-hoc signed (run scripts/setup-signing.sh once to keep permissions across updates)"
fi

echo "Built $APP (version $VERSION)"

if [[ "${1:-}" == "--install" ]]; then
  mkdir -p "$HOME/Applications"
  pkill -x WakariCapture 2>/dev/null || true
  rm -rf "$HOME/Applications/Wakari Capture.app"
  cp -R "$APP" "$HOME/Applications/"
  open "$HOME/Applications/Wakari Capture.app"
  echo "Installed to ~/Applications and launched. Look for the waveform icon in the menu bar."
fi
