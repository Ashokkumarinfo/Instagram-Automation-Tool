@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo  First run detected - running install.bat ...
  call install.bat
  if errorlevel 1 exit /b 1
)

if not exist ".env" copy /y ".env.example" ".env" >nul

rem Open the dashboard a few seconds after the server starts.
start "" cmd /c "timeout /t 3 /nobreak >nul & start http://127.0.0.1:5000"

echo.
echo  Starting AK Cinematic Creator AI on http://127.0.0.1:5000
echo  Press Ctrl+C in this window to stop the app.
echo.
".venv\Scripts\python.exe" -m ak_cinematic_creator

echo.
echo  Server stopped.
pause
