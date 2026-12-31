@echo off
rem Plays 29 December 2026 with strict Mixed. It only shows signals: you do the buying and selling.
cd /d "%~dp0.."
uv run --no-dev --extra engine replay --day 2026-12-29 --models strict --by-hand
pause
