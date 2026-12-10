@echo off
chcp 65001 >nul
title AgentHub Desktop (Conda: agenthub)
set CONDA_PY=D:\Conda\envs\agenthub\python.exe
if not exist "%CONDA_PY%" (
    echo [错误] 未找到 Conda 环境 D:\Conda\envs\agenthub\python.exe
    pause
    exit /b 1
)
set PYTHONPATH=%~dp0backend
cd /d "%~dp0backend"
echo 正在以 Windows 原生桌面窗口启动 AgentHub ...
"%CONDA_PY%" -m app.desktop %*
