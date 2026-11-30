@echo off
chcp 65001 >nul
setlocal
set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"
if "%CWB_PORT%"=="" set "CWB_PORT=47821"
set "PORT=%CWB_PORT%"
if not exist "%DIR%\.run" mkdir "%DIR%\.run"
type nul > "%DIR%\.run\stopped-%PORT%"

powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*server.py*' -and $_.CommandLine -like ('*' + $env:DIR + '*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
if exist "%DIR%\.run\ptyd-%PORT%.lock" (
    for /f "usebackq tokens=1" %%P in ("%DIR%\.run\ptyd-%PORT%.lock") do (
        taskkill /T /F /PID %%P >nul 2>&1
    )
)
echo 风洞三叶后台服务已停止。
