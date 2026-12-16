@echo off
rem Supplier OS - Demo stoppen (Doppelklick): Container anhalten, Daten bleiben erhalten.
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\stop_demo.ps1" %*
echo.
pause
