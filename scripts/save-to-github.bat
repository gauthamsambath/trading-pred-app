@echo off
rem Saves prices, recordings, paper trades and models in your private GitHub repository.
cd /d "%~dp0.."
uv run --no-dev collector save-to-github
pause
