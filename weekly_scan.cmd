@echo off
chcp 65001 >/dev/null
setlocal
set HOME=%USERPROFILE%
set SCRIPT_DIR=%~dp0
cd /d "%SCRIPT_DIR%"

set LOGFILE=logs\weekly_%date:~0,4%%date:~5,2%%date:~8,2%.log

echo [%date% %time%] weekly scan start >> %LOGFILE%
python cli.py scan --device windows --root D:/ --compute-hash --compute-phash --max-hash-size-mb 500 >> %LOGFILE% 2>&1
echo [%date% %time%] weekly scan done, exit=%errorlevel% >> %LOGFILE%

endlocal
