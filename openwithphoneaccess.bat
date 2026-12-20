@echo off
REM ==========================================================================
REM CodeAgent - telefondan / ayni agdaki baska cihazdan erisim (LAN modu)
REM  * Arayuz (5173) yerel aga acilir; backend yalnizca bu bilgisayarda (127.0.0.1:8000) dinler
REM    ve aygitlardan gelen /api istekleri ERISIM BELIRTECI ister.
REM  * Erisim belirteci uygulamada Ayarlar -> Telefon erisimi bolumunde gorulur ve degistirilir.
REM    Ilk calistirmada otomatik uretilir ve kalici olarak saklanir (her seferinde degismez).
REM    Isterseniz asagidaki APP_ACCESS_TOKEN satirina yazarak Ayarlar'dakini gecersiz kilabilirsiniz.
REM  * Yalnizca guvendiginiz ev/is aginda kullanin.
REM ==========================================================================
setlocal
cd /d "%~dp0"

set "APP_ACCESS_TOKEN="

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

set "SHOW_TOKEN=%APP_ACCESS_TOKEN%"
if "%SHOW_TOKEN%"=="" (
    for /f "delims=" %%t in ('backend\.venv\Scripts\python.exe -m backend.services.auth 2^>nul') do set "SHOW_TOKEN=%%t"
)
if "%SHOW_TOKEN%"=="" (
    echo [ERROR] Could not create the access token. Make sure the packages are installed.
    pause
    exit /b 1
)

REM Varsayilan agi (gateway'i olan baglanti) kullanan IPv4 adresi
set "LOCAL_IP="
for /f "delims=" %%a in ('powershell -NoProfile -Command "(Get-NetIPConfiguration ^| Where-Object { $_.IPv4DefaultGateway -ne $null -and $_.NetAdapter.Status -eq 'Up' } ^| Select-Object -First 1).IPv4Address.IPAddress" 2^>nul') do set "LOCAL_IP=%%a"
if "%LOCAL_IP%"=="" (
    for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do if not defined LOCAL_IP set "LOCAL_IP=%%a"
)
set "LOCAL_IP=%LOCAL_IP: =%"

set "LAN_MODE=true"
set "PUBLIC_BASE_URL=http://%LOCAL_IP%:5173"

echo.
echo ============================================================
echo  CodeAgent LAN mode
echo  This computer : http://localhost:5173  (no token needed)
echo  Phone         : http://%LOCAL_IP%:5173
echo  Access token  : %SHOW_TOKEN%
echo ============================================================
echo  Enter this token on the sign-in screen that opens on the phone.
echo  You can view / change it in the app under Settings - Phone access.
echo  If Windows Firewall asks, allow access for "Private networks".
echo.

REM Ortam degiskenleri (LAN_MODE, APP_ACCESS_TOKEN, PUBLIC_BASE_URL) yeni pencerelere aktarilir.
REM APP_ACCESS_TOKEN bossa backend Ayarlar'da kayitli belirteci kullanir.
start "CodeAgent Backend (LAN)" cmd /k "backend\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000"
start "CodeAgent Frontend (LAN)" cmd /k "cd frontend && npm run dev -- --host 0.0.0.0 --port 5173"
endlocal
