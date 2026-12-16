#!/bin/sh
# Freeze the Python engine into a single executable Tauri can bundle as a sidecar.
# Output: gui/src-tauri/binaries/chathaul-engine-<target-triple>, only once the result passes the smoke test
set -e
cd "$(dirname "$0")/.."
ROOT="$(cd .. && pwd)"
TRIPLE="${1:-$(rustc -vV | sed -n 's|host: ||p')}"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

echo "→ Installing PyInstaller into the venv …"
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "$PY" -q --only-binary :all: --require-hashes -r "$ROOT/requirements-build.lock"
else
  "$PY" -m pip install -q --only-binary :all: --require-hashes -r "$ROOT/requirements-build.lock"
fi

echo "→ Getting Google's adb …"
"$PY" scripts/fetch-adb.py

echo "→ Freezing the engine for $TRIPLE …"
rm -rf build/pyi build/sidecar
"$PY" -m PyInstaller --noconfirm --clean --onefile --name chathaul \
  --paths "$ROOT/src" \
  --collect-submodules chathaul \
  --collect-all pymobiledevice3 --recursive-copy-metadata pymobiledevice3 \
  --hidden-import cryptography.hazmat.primitives.ciphers.aead \
  --exclude-module tkinter --exclude-module matplotlib --exclude-module IPython \
  --distpath build/sidecar --workpath build/pyi --specpath build \
  "$ROOT/src/chathaul/__main__.py"

if [ "$(uname)" = Darwin ]; then
  echo "→ Checking that every bundled library runs on macOS 12 …"
  "$PY" "$ROOT/gui/scripts/check-macos-version.py" build/pyi/chathaul 12
fi

echo "→ Smoke test …"
for APP in regular business; do
  WORK="$(mktemp -d)"
  SMOKE="$(printf '{"id":"1","cmd":"selftest"}\n' | build/sidecar/chathaul serve --app "$APP" --work "$WORK" 2>&1 || true)"
  rm -rf "$WORK"
  case "$SMOKE" in
    *'"parts":'*) echo "   $APP engine answers: ok" ;;
    *) echo "   FAILED — the frozen $APP engine is not complete:"; echo "$SMOKE" | head -20; exit 1 ;;
  esac
done

mkdir -p src-tauri/binaries
OUT="src-tauri/binaries/chathaul-engine-$TRIPLE"
cp "build/sidecar/chathaul" "$OUT"
chmod +x "$OUT"
echo "sidecar → $OUT ($(du -h "$OUT" | cut -f1))"
