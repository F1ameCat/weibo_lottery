@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo.
  echo [ERROR] Python not found on this computer.
  echo Install Python 3 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" while installing.
  echo.
  pause
  exit /b 1
)
title Weibo Lottery - step 1
echo ============================================
echo  STEP 1 : fetch + screen + draw
echo ============================================
echo.
%PY% weibo_lottery.py all --config config.json
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
  echo [FAILED] exit code %RC% - read the message above.
) else (
  echo --------------------------------------------
  echo  Done. Open the result folder shown above.
  echo --------------------------------------------
)
echo.
pause
