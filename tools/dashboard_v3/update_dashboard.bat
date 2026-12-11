@echo off
cd /d %~dp0
if not exist dashboard.py (
  echo dashboard.py が見つかりません。このバッチを dashboard.py と同じフォルダに置いてください。
  pause
  exit /b 1
)
if not exist dashboard_v3.py (
  echo dashboard_v3.py が見つかりません。同じフォルダに置いてください。
  pause
  exit /b 1
)
copy /y dashboard.py dashboard.py.bak_before_v3 >nul
copy /y dashboard_v3.py dashboard.py >nul
echo 更新しました。元のファイル: dashboard.py.bak_before_v3
echo ダッシュボードを再起動してください。
pause
