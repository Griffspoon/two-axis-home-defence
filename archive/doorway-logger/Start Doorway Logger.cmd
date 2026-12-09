@echo off
setlocal
pushd "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
    python start.py %*
) else (
    py -3 start.py %*
)
set "app_exit=%errorlevel%"
popd
if not "%app_exit%"=="0" pause
exit /b %app_exit%
