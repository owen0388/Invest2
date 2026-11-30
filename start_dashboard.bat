@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist "frontend\dist\index.html" (
  echo [1/2] 构建前端...
  pushd frontend
  call npm install
  call npm run build
  popd
)

echo [2/2] 启动看板 http://127.0.0.1:8000/app
start "" http://127.0.0.1:8000/app
python scripts\run_dashboard.py --port 8000
endlocal
