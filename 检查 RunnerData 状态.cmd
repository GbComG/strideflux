@echo off
chcp 65001 >nul
pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\runnerdata.ps1" status
echo.
pause

