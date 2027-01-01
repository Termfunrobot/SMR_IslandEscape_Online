@echo off
chcp 65001 >nul 2>nul
title SMR-404: Island Boat Escape - LAN Server
cd /d "%~dp0"
echo ==================================================
echo   SMR-404: ISLAND BOAT ESCAPE - LAN MULTIPLAYER
echo ==================================================
echo.

if not exist "server.js" (
  echo [ERROR] Please EXTRACT the .zip file into a normal folder first!
  echo         Do not double-click START_LAN.bat from inside the .zip window.
  echo.
  pause
  exit /b 1
)

REM 1. Try Node.js on PATH (verify it actually runs)
node -v >nul 2>nul
if %errorlevel%==0 (
  echo [OK] Found Node.js. Starting LAN server...
  node server.js 8080 --open
  goto end
)

REM 2. Try standard Windows Node.js install locations
if exist "%ProgramFiles%\nodejs\node.exe" (
  echo [OK] Found Node.js in Program Files. Starting LAN server...
  "%ProgramFiles%\nodejs\node.exe" server.js 8080 --open
  goto end
)
if exist "%ProgramFiles(x86)%\nodejs\node.exe" (
  echo [OK] Found Node.js in Program Files x86. Starting LAN server...
  "%ProgramFiles(x86)%\nodejs\node.exe" server.js 8080 --open
  goto end
)

REM 3. Try real Python 3 (NOT Windows Store stub!)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,7) else 1)" >nul 2>nul
if %errorlevel%==0 (
  echo [OK] Found Python 3. Starting LAN server...
  python server.py 8080 --open
  goto end
)

REM 4. Try Python Launcher (py -3)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,7) else 1)" >nul 2>nul
if %errorlevel%==0 (
  echo [OK] Found Python Launcher. Starting LAN server...
  py -3 server.py 8080 --open
  goto end
)

REM 5. Try common LocalAppData Python installs
for /d %%D in ("%LocalAppData%\Programs\Python\Python3*") do (
  if exist "%%D\python.exe" (
    echo [OK] Found Python in %%D. Starting LAN server...
    "%%D\python.exe" server.py 8080 --open
    goto end
  )
)

echo [!] Neither Node.js nor Python 3 is installed on this PC.
echo     To HOST a LAN server, install either one (free, 1 minute):
echo       - Node.js : https://nodejs.org
echo       - Python 3: https://www.python.org/downloads/
echo.
echo [i] Opening Solo / Client mode (index.html) instead...
echo     (You can still join a friend's LAN room if another PC runs START_LAN.bat!)
start "" index.html

:end
echo.
pause
