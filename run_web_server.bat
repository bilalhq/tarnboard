@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -m web_tracker serve %*
) else (
  python -m web_tracker serve %*
)
