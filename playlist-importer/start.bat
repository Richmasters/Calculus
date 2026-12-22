@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe py -3 -m venv .venv
if not exist .venv\Scripts\python.exe (
  echo This needs Python 3.10 or newer. Get it from https://www.python.org/downloads/ and try again.
  pause
  exit /b 1
)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt
.venv\Scripts\python.exe app.py
pause
