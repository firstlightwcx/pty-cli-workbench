@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"
if "%CWB_PORT%"=="" set "CWB_PORT=47821"
set "PORT=%CWB_PORT%"
set "PY=%DIR%\.venv\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=%DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo 未找到虚拟环境，请先运行 安装.bat
    pause
    exit /b 1
)

if not exist "%DIR%\.run" mkdir "%DIR%\.run"
if exist "%DIR%\.run\stopped-%PORT%" del /f /q "%DIR%\.run\stopped-%PORT%" >nul 2>&1

curl -s --noproxy "*" --max-time 2 "http://127.0.0.1:%PORT%/ping" 2>nul | findstr /b "ok" >nul
if errorlevel 1 (
    start "" /b "%PY%" -I "%DIR%\server.py" >> "%DIR%\.run\server.log" 2>&1
    set /a tries=0
    :waitloop
    set /a tries+=1
    if !tries! gtr 60 (
        echo 启动后台服务超时，请查看 %DIR%\.run\server.log
        pause
        exit /b 1
    )
    powershell -NoProfile -Command "Start-Sleep -Milliseconds 250" >nul 2>&1
    curl -s --noproxy "*" --max-time 2 "http://127.0.0.1:%PORT%/ping" 2>nul | findstr /b "ok" >nul
    if errorlevel 1 goto waitloop
)

set "TOKEN="
if exist "%DIR%\.run\token-%PORT%" set /p TOKEN=<"%DIR%\.run\token-%PORT%"
set "URL=http://127.0.0.1:%PORT%/?t=%TOKEN%"
set "BDIR=%DIR%\.run\browser"

set "BROWSER="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if "%BROWSER%"=="" if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if "%BROWSER%"=="" if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if "%BROWSER%"=="" if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "BROWSER=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"

if not "%BROWSER%"=="" (
    start "" "%BROWSER%" --app="%URL%" --user-data-dir="%BDIR%" --window-size=1440,920 --no-first-run --no-default-browser-check --disable-features=Translate --hide-crash-restore-bubble
) else (
    start "" "%URL%"
)
