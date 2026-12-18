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
title Weibo Lottery - re-screen and re-draw
echo ============================================
echo  Re-screen + re-draw (reuse last raw data)
echo ============================================
echo.
%PY% weibo_lottery.py draw --resume
echo.
echo.
pause
