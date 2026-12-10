@echo off
chcp 65001 >nul
title AgentHub Frontend Vite Dev Server (:5173)
cd /d "%~dp0frontend"
"D:\Nodejs\npm.cmd" run dev
pause
