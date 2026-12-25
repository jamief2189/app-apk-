@echo off
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if exist "%PY%" ("%PY%" -m tiguan_survey) else (py -3.11 -m tiguan_survey)
echo.
echo Finished. Press any key to close.
pause >nul
