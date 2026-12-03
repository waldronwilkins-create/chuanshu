@echo off
setlocal
pushd "%~dp0" || exit /b 1

if exist ".venv\Scripts\python.exe" goto dependencies
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto python_path
py -3 -m venv .venv
if errorlevel 1 goto failed
goto dependencies

:python_path
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
    echo Python 3.10 or newer is required. Install Python and add it to PATH.
    goto failed
)
python -m venv .venv
if errorlevel 1 goto failed

:dependencies
set "HD_PY=%CD%\.venv\Scripts\python.exe"
fc /b requirements.txt ".venv\requirements.installed.txt" >nul 2>&1
if not errorlevel 1 goto launch
"%HD_PY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
copy /y requirements.txt ".venv\requirements.installed.txt" >nul
if errorlevel 1 goto failed

:launch
"%HD_PY%" main.py
if errorlevel 1 goto failed
popd
exit /b 0

:failed
echo Startup failed. See the message above.
pause
popd
exit /b 1
