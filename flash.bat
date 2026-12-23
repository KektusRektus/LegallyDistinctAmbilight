@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\ready.txt" (
  echo Run run.bat once first, it installs everything needed.
  pause
  exit /b 1
)
echo Close the Ambilight app first, it keeps the USB port busy.
".venv\Scripts\python.exe" -m platformio device list
set "PORT="
set /p PORT=Type the Nano's port, for example COM5: 
if "%PORT%"=="" exit /b 1
if /i "%~1"=="uno" (
  ".venv\Scripts\python.exe" -m platformio run -d firmware -e uno -t upload --upload-port %PORT% && goto :ok
  goto :failed
)
echo Trying the new bootloader...
".venv\Scripts\python.exe" -m platformio run -d firmware -e nano -t upload --upload-port %PORT% && goto :ok
echo.
echo That failed. Trying the old bootloader, common on clones...
".venv\Scripts\python.exe" -m platformio run -d firmware -e nano_old -t upload --upload-port %PORT% && goto :ok
:failed
echo.
echo Upload failed. Is the port right, and is the app closed?
pause
exit /b 1
:ok
echo.
echo Done. The Nano is ready.
pause
