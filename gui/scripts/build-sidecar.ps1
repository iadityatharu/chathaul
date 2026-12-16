# Windows equivalent of build-sidecar.sh. Run from PowerShell in the gui/ folder (or anywhere).
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$Root = (Resolve-Path "..").Path
$Triple = (rustc -vV | Select-String "host: (.*)").Matches[0].Groups[1].Value
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }

Write-Host "→ Installing PyInstaller …"
if (Get-Command uv -ErrorAction SilentlyContinue) { uv pip install --python $Py -q --only-binary :all: --require-hashes -r "$Root\requirements-build.lock" } else { & $Py -m pip install -q --only-binary :all: --require-hashes -r "$Root\requirements-build.lock" }

Write-Host "→ Getting Google's adb …"
& $Py scripts\fetch-adb.py win
if ($LASTEXITCODE -ne 0) { exit 1 }

Write-Host "→ Freezing the engine for $Triple …"
Remove-Item -Recurse -Force build\pyi, build\sidecar -ErrorAction SilentlyContinue
& $Py -m PyInstaller --noconfirm --clean --onefile --name chathaul `
  --paths "$Root\src" --collect-submodules chathaul --collect-all pymobiledevice3 --recursive-copy-metadata pymobiledevice3 `
  --hidden-import cryptography.hazmat.primitives.ciphers.aead `
  --exclude-module tkinter --exclude-module matplotlib --exclude-module IPython `
  --distpath build\sidecar --workpath build\pyi --specpath build `
  "$Root\src\chathaul\__main__.py"
if ($LASTEXITCODE -ne 0) { Write-Host "   FAILED: PyInstaller stopped with an error"; exit 1 }

Write-Host "→ Smoke test …"
foreach ($App in "regular", "business") {
  $Work = Join-Path ([System.IO.Path]::GetTempPath()) ("chathaul-smoke-" + [System.IO.Path]::GetRandomFileName())
  New-Item -ItemType Directory -Force $Work | Out-Null
  $Smoke = "{`"id`":`"1`",`"cmd`":`"selftest`"}`n" | & build\sidecar\chathaul.exe serve --app $App --work $Work 2>&1 | Out-String
  Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
  if ($Smoke -notmatch '"parts":') {
    Write-Host "   FAILED: the frozen $App engine is not complete:"
    Write-Host (($Smoke -split "`n" | Select-Object -First 20) -join "`n")
    exit 1
  }
  Write-Host "   $App engine answers: ok"
}

New-Item -ItemType Directory -Force src-tauri\binaries | Out-Null
$Out = "src-tauri\binaries\chathaul-engine-$Triple.exe"
Copy-Item build\sidecar\chathaul.exe $Out -Force
Write-Host "sidecar → $Out ($([math]::Round((Get-Item $Out).Length / 1MB)) MB)"
exit 0
