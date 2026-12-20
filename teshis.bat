@echo off
cd /d "%~dp0"
echo AI Studio baglanti teshisi calisiyor, 1-3 dakika surebilir...
"backend\.venv\Scripts\python.exe" teshis.py
echo.
pause
