@echo off
rem Supplier OS - Demo-Daten zuruecksetzen und starten, englische Ausgabe (Doppelklick).
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\start_demo.ps1" -Lang en reset
echo.
pause
