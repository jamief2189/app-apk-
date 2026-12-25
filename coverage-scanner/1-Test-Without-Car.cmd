@echo off
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if exist "%PY%" ("%PY%" -m unittest discover -s tests -t .) else (py -3.11 -m unittest discover -s tests -t .)
echo.
echo Finished. Press any key to close.
pause >nul
