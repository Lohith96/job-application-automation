@echo off
setlocal
cd /d "%~dp0"

if not exist .venv (
  py -3 -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
python -m playwright install chromium

if not exist profile.json copy profile.example.json profile.json
if not exist config.json copy config.example.json config.json
if not exist .env if exist .env.example copy .env.example .env

if not exist frontend\node_modules (
  pushd frontend
  npm install
  popd
)
pushd frontend
npm run build
popd

if "%HOST%"=="" set HOST=127.0.0.1
if "%PORT%"=="" set PORT=8787
echo Job Search Studio running at http://%HOST%:%PORT%
python -m backend
