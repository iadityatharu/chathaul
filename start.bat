@echo off
REM ChatHaul launcher for Windows. Sets up .venv, then runs the guided wizard. It downloads no scripts or programs.
REM iTunes (Microsoft Store) must be installed once, for the iPhone USB driver.
cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%PATH%;%LOCALAPPDATA%\Android\Sdk\platform-tools;%CD%\tools\platform-tools"
where uv >nul 2>nul || (echo Missing: uv. Install it from https://docs.astral.sh/uv/getting-started/installation/ && pause && exit /b 1)
where adb >nul 2>nul || (echo Missing: adb. Get platform-tools from https://developer.android.com/tools/releases/platform-tools and unzip them into "%CD%\tools" && pause && exit /b 1)
if not exist ".venv\Scripts\python.exe" uv venv --python 3.12 .venv || (pause & exit /b 1)
uv pip install --python .venv\Scripts\python.exe -q --only-binary :all: --require-hashes -r requirements.lock || (pause & exit /b 1)
uv pip install --python .venv\Scripts\python.exe -q --no-deps --no-build-isolation --offline -e . || (pause & exit /b 1)
.venv\Scripts\chathaul.exe wizard --work "%CD%\chathaul-work"
pause
