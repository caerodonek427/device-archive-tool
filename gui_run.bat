@echo off
chcp 65001 >nul
setlocal
set SCRIPT_DIR=%~dp0
cd /d "%SCRIPT_DIR%"
python -m streamlit run gui\app.py --server.port 8768 --server.headless true --server.runOnSave true
endlocal
