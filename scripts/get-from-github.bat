@echo off
rem Fetches what save-to-github.bat saved, for example on a new laptop. Run setup.bat first.
cd /d "%~dp0.."
uv run --no-dev collector get-from-github
pause
