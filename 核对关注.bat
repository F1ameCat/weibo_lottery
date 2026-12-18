@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo.
  echo [ERROR] Python not found.
  echo Install Python 3 from https://www.python.org/downloads/
  echo.
  pause
  exit /b 1
)
title Weibo Lottery - follow checklist
echo ============================================
echo  Generate a manual checklist
echo  (Weibo does not expose others' following lists)
echo ============================================
echo.
%PY% weibo_lottery.py check --resume
echo.
echo.
pause
