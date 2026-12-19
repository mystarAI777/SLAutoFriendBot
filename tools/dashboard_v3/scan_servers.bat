@echo off
chcp 932 >nul
cd /d %~dp0
set OUT=%~dp0scan_result.txt
echo === 待受ポートとプロセス(読み取りのみ) === > "%OUT%"
powershell -NoProfile -Command "Get-NetTCPConnection -State Listen | Where-Object { $_.LocalAddress -in '127.0.0.1','0.0.0.0','::','::1' } | ForEach-Object { $p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$_.OwningProcess); [pscustomobject]@{Port=$_.LocalPort;PID=$_.OwningProcess;Name=$p.Name;Cmd=$p.CommandLine} } | Sort-Object Port | Format-List" >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo === 起動用bat候補 === >> "%OUT%"
for %%D in (H:\llama.cpp H:\ F:\ComfyUI_H3 F:\ComfyUI_MM) do (
  if exist "%%D" dir /b "%%D\start*.bat" "%%D\*hermes*.bat" 2>nul >> "%OUT%"
)
echo.
echo 完了: %OUT%
pause
