@echo off
setlocal
cd /d "%~dp0"

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
  echo Python 3.11 or newer is required.
  exit /b 1
)

where npm >nul 2>nul
if errorlevel 1 (
  echo Node.js 18 or newer is required. Install it from https://nodejs.org, then run start.bat again.
  exit /b 1
)

if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
  if errorlevel 1 (
    echo Recreating the virtualenv because the existing one is unusable.
    rmdir /s /q .venv
  )
)

if not exist .venv (
  py -3 -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
python -m playwright install chromium

if not exist profile.json python -c "from backend.settings_store import load_profile; load_profile()"
if not exist config.json copy config.example.json config.json
if not exist .env if exist .env.example copy .env.example .env

if not exist frontend\node_modules (
  pushd frontend
  call npm install
  popd
)
pushd frontend
call npm run build
popd

if "%HOST%"=="" set HOST=127.0.0.1
if "%PORT%"=="" set PORT=8787
echo Job Search Studio running at http://%HOST%:%PORT%
python -m backend
