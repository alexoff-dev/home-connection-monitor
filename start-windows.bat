@echo off
rem Double-click to start Home Connection Monitor on Windows. Needs Python 3.8+ from python.org or the Microsoft Store.
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
start "" http://localhost:8765
%PY% -m netmon
pause
