@echo off
rem Start Pitchline in your browser on Windows. The first run sets up the audio engine (a few minutes).
rem Options go to run.py, for example:  run.cmd --cpu   (see run.py for the rest)
setlocal
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Pitchline needs Python 3.13 or newer. Get it from https://www.python.org/downloads/windows/
  echo During setup, tick "Add python.exe to PATH". Then double-click run.cmd again.
  pause
  exit /b 1
)
%PY% "%~dp0run.py" %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" pause
exit /b %CODE%
