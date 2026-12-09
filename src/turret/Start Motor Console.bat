@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" motor_console.py
if errorlevel 1 pause
