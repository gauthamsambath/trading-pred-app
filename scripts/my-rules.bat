@echo off
rem Make your own trading rules and test them on past days, at any hour. No account is needed.
cd /d "%~dp0.."
uv run --no-dev --extra engine my-rules
pause
