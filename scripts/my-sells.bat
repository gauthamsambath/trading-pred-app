@echo off
rem Compares the sells you made by hand in the replay with holding on. It opens nothing.
cd /d "%~dp0.."
uv run --no-dev --extra engine replay --my-sells
pause
