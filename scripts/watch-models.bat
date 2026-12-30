@echo off
rem Plays a past market day in five minutes, while the trained models trade it by themselves.
cd /d "%~dp0.."
uv run --no-dev --extra engine replay --models trained
pause
