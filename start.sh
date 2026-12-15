#!/bin/bash
# ChatHaul launcher for macOS / Linux. Sets up ./.venv, then runs the guided wizard.
#
# It never downloads and runs a script, and never installs a program outside this folder. If uv or adb is missing it
# says where to get it. Python packages come from PyPI in exact versions with checked hashes (requirements.lock).
#   ./start.sh                wizard for regular WhatsApp (asks before it changes a phone)
#   ./start.sh --setup-only   set up and stop. For WhatsApp Business, see MIGRATION_GUIDE.md after this.

set -euo pipefail
cd "$(dirname "$0")"
umask 077

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

export PATH="$HOME/.local/bin:$PATH:$HOME/Library/Android/sdk/platform-tools:$HOME/Android/Sdk/platform-tools:$PWD/tools/platform-tools"
missing=0
if ! command -v uv >/dev/null 2>&1; then
  echo "Missing: uv (Python manager). Install it from https://docs.astral.sh/uv/getting-started/installation/"
  [ "$(uname -s)" = "Darwin" ] && echo "         With Homebrew:  brew install uv"
  missing=1
fi
if ! command -v adb >/dev/null 2>&1; then
  echo "Missing: adb. Get Google's platform-tools from https://developer.android.com/tools/releases/platform-tools"
  echo "         and unzip them so that this file exists: $PWD/tools/platform-tools/adb"
  missing=1
fi
if [ "$(uname -s)" = "Linux" ] && ! command -v usbmuxd >/dev/null 2>&1; then
  echo "Note: the iPhone needs 'usbmuxd'. Install it with your package manager."
fi
[ "$missing" = 0 ] || { echo; echo "Install what is missing, then run this again."; exit 1; }

if [ ! -x ".venv/bin/python" ]; then
  say "Setting up Python 3.12 …"
  uv venv --python 3.12 .venv
fi
say "Checking packages …"
uv pip install --python .venv/bin/python -q --only-binary :all: --require-hashes -r requirements.lock
uv pip install --python .venv/bin/python -q --no-deps --no-build-isolation --offline -e .

if [ "${1:-}" = "--setup-only" ]; then
  say "Setup complete. Nothing launched."
  exit 0
fi
say "Starting the wizard. Log: $PWD/chathaul-work/wizard.log"
exec .venv/bin/chathaul wizard --work "$PWD/chathaul-work"
