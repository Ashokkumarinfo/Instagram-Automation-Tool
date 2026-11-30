@echo off
setlocal
cd /d "%~dp0"

echo.
echo  ============================================================
echo   AK Cinematic Creator AI  -  installer
echo  ============================================================
echo.

rem ---- 1. find a usable Python 3.10+ -------------------------------
set "PYCMD="
py -3.12 --version >nul 2>nul && set "PYCMD=py -3.12"
if not defined PYCMD py -3 --version >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD python --version >nul 2>nul && set "PYCMD=python"
if not defined PYCMD if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PYCMD="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
if not defined PYCMD if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PYCMD="%LOCALAPPDATA%\Programs\Python\Python311\python.exe""

if not defined PYCMD (
  echo  [X] Python was not found.
  echo.
  echo      Install it with:
  echo          winget install Python.Python.3.12
  echo      then close this window and run install.bat again.
  echo.
  pause
  exit /b 1
)

echo  [1/4] Using Python: %PYCMD%
%PYCMD% --version
echo.

rem ---- 2. virtual environment --------------------------------------
if exist ".venv\Scripts\python.exe" (
  echo  [2/4] Virtual environment already exists - reusing .venv
) else (
  echo  [2/4] Creating virtual environment in .venv ...
  %PYCMD% -m venv .venv
  if errorlevel 1 goto :failed
)
echo.

rem ---- 3. dependencies ---------------------------------------------
echo  [3/4] Installing dependencies ...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed
echo.

rem ---- 4. .env + self check ----------------------------------------
if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo  [4/4] Created .env from .env.example  -  edit it to add your tokens.
) else (
  echo  [4/4] .env already exists - leaving it untouched.
)
echo.
echo  ------------------------------------------------------------
".venv\Scripts\python.exe" -m ak_cinematic_creator.doctor
echo  ------------------------------------------------------------
echo.
echo  Done. Start the dashboard with:  start.bat
echo.
pause
exit /b 0

:failed
echo.
echo  [X] Installation failed. Scroll up for the first error message.
echo.
pause
exit /b 1
