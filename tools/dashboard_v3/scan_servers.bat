@echo off
chcp 932 >nul
cd /d %~dp0
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scan_servers.ps1"
if errorlevel 1 echo ¸”s‚µ‚Ü‚µ‚½Bã‚Ì•¶š‚ğ“\‚Á‚Ä‚­‚¾‚³‚¢B
echo.
echo scan_result.txt ‚ğ“\‚Á‚Ä‚­‚¾‚³‚¢B
pause
