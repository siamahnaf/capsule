@echo off
rem Capsule launcher for Windows. In this folder run:  .\capsule   (PowerShell)  or  capsule   (Command Prompt)
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0system\capsule.ps1" %*
exit /b %errorlevel%
