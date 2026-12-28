@echo off
rem Installs everything the collector needs into this folder. Safe to run again.
cd /d "%~dp0.."
where uv >nul 2>nul
if errorlevel 1 (
    echo Installing uv, the tool that sets up Python...
    winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements
)
where uv >nul 2>nul
if errorlevel 1 (
    echo.
    echo uv is installed but this window cannot see it yet.
    echo Close this window and run setup.bat once more.
    pause
    exit /b 1
)
uv sync --no-dev
if errorlevel 1 (
    echo.
    echo Setup failed. Check the internet connection and run setup.bat again.
    pause
    exit /b 1
)
if not exist secrets.toml copy secrets.example.toml secrets.toml >nul
echo.
echo Setup is done. Notepad will open secrets.toml.
echo Paste your Upstox Analytics Token between the quotes, save, and close Notepad.
notepad secrets.toml
echo.
uv run --no-dev collector test-upstox
pause
