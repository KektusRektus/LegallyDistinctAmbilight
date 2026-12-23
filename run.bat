@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" call :setup || goto :fail
rem Install again whenever the list of packages has changed.
fc requirements.txt ".venv\installed.txt" >nul 2>nul || call :packages || goto :fail
start "" ".venv\Scripts\pythonw.exe" "app\main.py"
exit /b 0

:setup
echo First start: creating a private Python environment...
py -3 -m venv .venv 2>nul || python -m venv .venv
if not exist ".venv\Scripts\python.exe" (
  echo Python was not found. Install Python 3.13 from python.org, then run this again.
  exit /b 1
)
exit /b 0

:packages
echo Installing packages, this takes a minute...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || exit /b 1
copy /y requirements.txt ".venv\installed.txt" >nul
echo ok> ".venv\ready.txt"
exit /b 0

:fail
echo.
echo Setup failed. The text above says why.
pause
exit /b 1
