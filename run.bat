@echo off
chcp 65001 >/dev/null
setlocal
set SCRIPT_DIR=%~dp0
cd /d "%SCRIPT_DIR%"
python cli.py %*
endlocal
