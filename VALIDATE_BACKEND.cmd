@echo off
setlocal
cd /d "%~dp0"
python validate_backend.py
exit /b %errorlevel%
