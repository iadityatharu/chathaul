#!/bin/bash
# Open the ChatHaul desktop app (macOS). Builds the Python engine and the app first when they are missing or older
# than the source. Building and opening the app changes nothing on a phone.
#   ./start-ui.sh              build what is needed, then open the app
#   ./start-ui.sh --rebuild    build everything again first
#   ./start-ui.sh --no-open    build only
# For development with hot reload use `bash build-app.sh dev` instead.
set -euo pipefail
cd "$(dirname "$0")"
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { echo "$*" >&2; exit 1; }

REBUILD=0 OPEN=1
for arg in "$@"; do
  case "$arg" in
    --rebuild) REBUILD=1 ;;
    --no-open) OPEN=0 ;;
    *) die "Unknown option: $arg  (use --rebuild or --no-open)" ;;
  esac
done

[ "$(uname -s)" = Darwin ] || die "This script is for macOS. Elsewhere use: bash build-app.sh"
command -v rustc >/dev/null 2>&1 && command -v cargo >/dev/null 2>&1 || die "Rust is missing. See https://www.rust-lang.org/tools/install"
command -v npm >/dev/null 2>&1 || die "Node.js 20+ is missing. See https://nodejs.org"
[ -x .venv/bin/python ] || ./start.sh --setup-only

TRIPLE="$(rustc -vV | sed -n 's|host: ||p')"
ENGINE="gui/src-tauri/binaries/chathaul-engine-$TRIPLE"
APP="$PWD/gui/src-tauri/target/release/bundle/macos/ChatHaul.app"
BIN="$APP/Contents/MacOS/chathaul-desktop"

# stale TARGET SOURCE…: TARGET is missing, or any file in the sources is newer
stale() {
  local target="$1"; shift
  [ "$REBUILD" = 0 ] && [ -f "$target" ] || return 0
  [ -n "$(find "$@" -type f ! -name '*.pyc' ! -name .DS_Store -newer "$target" -print | head -1)" ]
}

# `build-app.sh dev` puts a small shell script in the engine's place; only a real executable may go into the app.
is_frozen() { file -b "$ENGINE" 2>/dev/null | grep -q '^Mach-O'; }

need_engine=0 need_app=0
if ! is_frozen || stale "$ENGINE" src/chathaul pyproject.toml requirements.lock requirements-build.lock gui/scripts/build-sidecar.sh gui/scripts/fetch-adb.py \
    || [ ! -x gui/src-tauri/platform-tools/adb ]; then
  need_engine=1
fi
if [ "$need_engine" = 1 ] || stale "$BIN" "$ENGINE" gui/src gui/index.html gui/package-lock.json gui/vite.config.ts \
    gui/src-tauri/src gui/src-tauri/capabilities gui/src-tauri/icons gui/src-tauri/tauri.conf.json \
    gui/src-tauri/Cargo.toml gui/src-tauri/Cargo.lock; then
  need_app=1
fi

if [ "$need_app" = 1 ] && pgrep -f "$BIN" >/dev/null; then
  die "ChatHaul is open and needs to be rebuilt. Let any running step finish, quit it, then run this again."
fi
if [ "$need_engine" = 1 ]; then
  say "Building the engine …"
  sh gui/scripts/build-sidecar.sh "$TRIPLE"
fi
if [ "$need_app" = 1 ]; then
  say "Building the app (the first time takes a few minutes) …"
  cd gui
  if [ ! -f node_modules/.package-lock.json ] || [ package-lock.json -nt node_modules/.package-lock.json ]; then
    npm ci --no-fund --no-audit
  fi
  npm run tauri build -- --bundles app -- --locked
  cd ..
fi
[ -x "$BIN" ] || die "The build finished but $BIN is missing."

if [ "$OPEN" = 1 ]; then
  say "Opening ChatHaul …"
  open "$APP"
fi
