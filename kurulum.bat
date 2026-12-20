@echo off
REM ==========================================================================
REM CodeAgent (AI Studio) - Windows kurulum betigi
REM  1) Python ve Node.js kontrolu (yoksa indirme baglantisi)
REM  2) backend\.venv olusturma + backend\requirements.txt kurulumu
REM  3) frontend icin npm install
REM  4) backend\.env yoksa .env.example'dan olusturma (var olan .env'e dokunulmaz)
REM  5) baslat.bat ile uygulamayi baslatma
REM ==========================================================================
setlocal
cd /d "%~dp0"
echo.
echo === CodeAgent setup ===
echo Project folder: %CD%
echo.

REM ---- 1. Python ----
where python >nul 2>nul
if errorlevel 1 goto :no_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 goto :old_python
for /f "delims=" %%v in ('python --version') do echo [OK] %%v

REM ---- 2. Node.js ----
where node >nul 2>nul
if errorlevel 1 goto :no_node
for /f "delims=" %%v in ('node --version') do echo [OK] Node.js %%v
where npm >nul 2>nul
if errorlevel 1 goto :no_node

REM ---- 3. Sanal ortam ----
if exist "backend\.venv\Scripts\python.exe" (
    echo [OK] backend\.venv exists
) else (
    echo [..] Creating backend\.venv...
    python -m venv backend\.venv
    if errorlevel 1 goto :venv_failed
)

echo [..] Installing Python packages ^(this may take a few minutes^)...
"backend\.venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check -q
"backend\.venv\Scripts\python.exe" -m pip install -r backend\requirements.txt --disable-pip-version-check

REM ---- 4. Dogrulama + eksikleri tek tek kurma + frontend (npm install) ----
"backend\.venv\Scripts\python.exe" -m backend.check_deps
if errorlevel 1 goto :pip_failed

REM ---- 5. .env ----
if exist "backend\.env" (
    echo [OK] backend\.env exists ^(left unchanged^)
) else (
    copy /y "backend\.env.example" "backend\.env" >nul
    echo [OK] backend\.env created. You can also enter the API key in the setup wizard in the app.
)

where tesseract >nul 2>nul
if errorlevel 1 echo [INFO] Tesseract OCR not found ^(optional; for reading text from images^): https://github.com/UB-Mannheim/tesseract/wiki

echo.
echo Setup complete. Starting the app...
call "%~dp0baslat.bat"
exit /b 0

:no_python
echo [ERROR] Python not found. Install Python 3.11+: https://www.python.org/downloads/windows/
echo        Tick "Add python.exe to PATH" during setup, then run this file again.
goto :fail
:old_python
echo [ERROR] Python 3.10 or newer is required. https://www.python.org/downloads/windows/
goto :fail
:no_node
echo [ERROR] Node.js not found. Install the LTS version: https://nodejs.org/
goto :fail
:venv_failed
echo [ERROR] Could not create the virtual environment.
goto :fail
:pip_failed
echo [ERROR] Python packages could not be installed. Check your internet connection and try again.
goto :fail
:npm_failed
echo [ERROR] npm install failed.
goto :fail
:fail
echo.
pause
exit /b 1
