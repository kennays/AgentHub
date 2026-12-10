@echo off
chcp 65001 >nul
title AgentHub Backend Dev Server (:8765)
set PYTHONPATH=%~dp0backend
cd /d "%~dp0backend"
"D:\Conda\envs\agenthub\python.exe" -m app.main --host 127.0.0.1 --port 8765
pause
