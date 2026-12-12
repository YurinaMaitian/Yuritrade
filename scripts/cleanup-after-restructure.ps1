# cleanup-after-restructure.ps1 v2 — 目录迁移后清场（通用版，v239.1 教训实案）
# 老规矩：zip 只增不删——结构迁移后旧目录必然残留，与新版撞模块名全场收集失败。
# 本脚本幂等：检测并清除已知废树 + 双缓存。
param([switch]$Execute)

$stale = @("tests\market_assistant", "agent")   # 废树白名单（v239 前的旧世界）
$plan = @()
foreach ($d in $stale) {
  if (Test-Path $d) { $plan += $d }
}
Write-Host "将清除废树: $($plan -join ', ')（空=已干净）" -ForegroundColor Yellow
if (-not $Execute) { Write-Host "干跑。确认加 -Execute"; exit 0 }
foreach ($d in $plan) { Remove-Item -Recurse -Force $d }
Get-ChildItem -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
if (Test-Path .pytest_cache) { Remove-Item -Recurse -Force .pytest_cache }
Write-Host "清场完成，重跑 pytest" -ForegroundColor Green
