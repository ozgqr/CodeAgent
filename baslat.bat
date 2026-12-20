@echo off
REM CodeAgent (AI Studio) baslatici: backend (8000) + frontend (5173)
cd /d "%~dp0"

if not exist "backend\.venv\Scripts\python.exe" (
    echo backend\.venv not found, creating it ^(first run^)...
    python -m venv backend\.venv
    if errorlevel 1 (
        echo [ERROR] Python not found. Install Python 3.11+ ^(tick "Add python.exe to PATH" during setup^) and run kurulum.bat.
        pause
        exit /b 1
    )
    "backend\.venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check -q
)

REM Eksik Python / npm paketlerini otomatik kurar (cryptography gibi eksikler artik baslatmayi bozmaz)
"backend\.venv\Scripts\python.exe" -m backend.check_deps --quiet
if errorlevel 1 (
    echo.
    echo [WARNING] Some dependencies could not be installed; see the messages above.
    echo Trying to start the app anyway.
    echo.
)

REM --reload kullanilmaz: yuklenen ZIP veya ajanin yazdigi .py dosyalari sunucuyu yeniden baslatip isleri yarida keser.
start "CodeAgent Backend" cmd /k "backend\.venv\Scripts\activate && uvicorn backend.main:app --host 127.0.0.1 --port 8000"
start "CodeAgent Frontend" cmd /k "cd frontend && npm run dev"
echo.
echo Browser: http://localhost:5173
