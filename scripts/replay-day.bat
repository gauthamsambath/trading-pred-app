@echo off
rem Plays a past market day again, to practise at any hour. No account is needed.
cd /d "%~dp0.."
uv run --no-dev --extra engine replay
pause
