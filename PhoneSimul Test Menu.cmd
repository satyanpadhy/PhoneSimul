@echo off
rem Double-click to start the local test PBX and open the PhoneSimul test menu.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\test-pbx\menu.ps1"
if errorlevel 1 pause
