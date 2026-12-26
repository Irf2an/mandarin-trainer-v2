@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Language Learner

rem Usage:
rem   start.bat            full install (voice input + local voice output)
rem   start.bat lite       lightweight (typing + Groq/local LLM + TTS; no voice input)
rem   start.bat update     reinstall dependencies for the chosen mode, then start

set "MODE=%~1"
set "ACTION=%~2"
if /i "%MODE%"=="lite" (
  set "REQ=requirements-lite.txt"
) else (
  set "REQ=requirements.txt"
)

rem --- Find a suitable Python (3.10 - 3.13; 3.12 recommended) ---
set "PY="
py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3.12"
if not defined PY (
  py -3.11 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3.11"
)
if not defined PY (
  py -3.13 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3.13"
)
if not defined PY (
  py -3.10 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3.10"
)
if not defined PY (
  python -c "import sys; raise SystemExit(0 if (3,10) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo.
  echo [error] Python 3.10 - 3.13 was not found.
  echo Install Python 3.12 from https://www.python.org/downloads/
  echo ^(tick "Add python.exe to PATH" during setup^), then run start.bat again.
  echo.
  pause
  exit /b 1
)

rem --- Create the virtual environment on first run ---
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment using %PY% ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [error] Could not create the virtual environment.
    pause
    exit /b 1
  )
)
set "VPY=.venv\Scripts\python.exe"

rem --- Install dependencies once per requirements file ---
if /i "%ACTION%"=="update" del ".venv\.installed-%REQ%" >nul 2>nul
if not exist ".venv\.installed-%REQ%" (
  echo Installing dependencies from %REQ% ^(first run only - this can take a while^)...
  "%VPY%" -m pip install --disable-pip-version-check --upgrade pip
  "%VPY%" -m pip install --disable-pip-version-check -r "%REQ%"
  if errorlevel 1 (
    echo.
    echo [error] Dependency installation failed.
    echo Tip: try the lightweight mode: double-click start-lite.bat
    echo      or run: start.bat lite
    echo.
    pause
    exit /b 1
  )
  type nul > ".venv\.installed-%REQ%"
)

"%VPY%" server.py
if errorlevel 1 pause
