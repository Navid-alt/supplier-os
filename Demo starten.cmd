@echo off
rem Supplier OS - Demo starten (Doppelklick). Mit Parameter "reset": Demo-Daten neu laden.
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\start_demo.ps1" %*
echo.
pause
