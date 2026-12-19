# 読み取り専用: 何も変更・停止しません
$out = Join-Path $PSScriptRoot 'scan_result.txt'
$L = New-Object System.Collections.Generic.List[string]
function Mask($t){ if($t -match '(?i)key|token|secret|passw|credential'){ return '*** (秘密の可能性があるため伏せました)' } return $t }
try {
 $L.Add('=== 1. 稼働中の待受ポート ===')
 Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Sort-Object LocalPort | ForEach-Object {
   $p = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $_.OwningProcess) -ErrorAction SilentlyContinue
   $c = if($p){ Mask ([string]$p.CommandLine) } else { '' }
   $L.Add(("{0} {1} PID{2} {3} | {4}" -f $_.LocalAddress,$_.LocalPort,$_.OwningProcess,$p.Name,$c))
 }
} catch { $L.Add('ERROR(1): ' + $_) }
try {
 $L.Add(''); $L.Add('=== 2. 起動用バッチ・スクリプトの中身 ===')
 $roots = @('H:\llama.cpp','H:\','F:\ComfyUI_H3','F:\ComfyUI_MM','F:\')
 Get-PSDrive -PSProvider FileSystem | ForEach-Object { $roots += $_.Root }
 $roots = $roots | Select-Object -Unique | Where-Object { Test-Path $_ }
 $pat = @('start*.bat','run*.bat','launch*.bat','*hermes*.bat','*comfy*.bat','*llama*.bat','*n8n*.bat','*freetoken*.bat','*irodori*.bat')
 $files = @()
 foreach($r in $roots){ foreach($f in $pat){ $files += Get-ChildItem -Path $r -Filter $f -Depth 2 -File -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notmatch '\\(Windows|Program Files|node_modules|\.venv|venv|site-packages|\$RECYCLE\.BIN)\\' } } }
 $files = $files | Sort-Object FullName -Unique | Select-Object -First 60
 foreach($f in $files){
   $L.Add(''); $L.Add('--- ' + $f.FullName)
   Get-Content -LiteralPath $f.FullName -TotalCount 40 -ErrorAction SilentlyContinue | ForEach-Object { $L.Add('  ' + (Mask $_)) }
 }
 if(-not $files){ $L.Add('(見つかりませんでした)') }
} catch { $L.Add('ERROR(2): ' + $_) }
try {
 $L.Add(''); $L.Add('=== 3. タスクスケジューラの起動対象(Microsoft配下を除く) ===')
 Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskPath -notlike '\Microsoft*' } | ForEach-Object {
   $a = ($_.Actions | ForEach-Object { $_.Execute + ' ' + $_.Arguments }) -join ' ; '
   $L.Add(('{0}{1} [{2}] {3}' -f $_.TaskPath,$_.TaskName,$_.State,(Mask $a)))
 }
} catch { $L.Add('ERROR(3): ' + $_) }
[System.IO.File]::WriteAllLines($out, $L, (New-Object System.Text.UTF8Encoding($true)))
Write-Host ('完了: ' + $out + ' (' + $L.Count + '行)')
