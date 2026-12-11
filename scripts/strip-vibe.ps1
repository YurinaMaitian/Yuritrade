# strip-vibe.ps1 v3 — 物理删除 Vibe 残留（v230.2：根治中文路径）
# v2 失败实录：git ls-files 默认 core.quotepath 把中文文件名转义为
# "\350\241\214..." 并加引号吐出 → 假路径物理删除全灭（Illegal characters）。
# v3：git ls-files -z（NUL 分隔、永不转义）+ 控制台 UTF-8 + NUL 切分——
# 中文/空格/特殊字符路径全免疫。回退照旧 git reset --hard HEAD。
param([switch]$Execute)

if (-not (Test-Path .git)) { Write-Host "必须在仓库根目录运行" -ForegroundColor Red; exit 1 }
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$keepPrefixes = @(
  "main.py", "pyproject.toml", "requirements.txt", ".gitmessage", ".gitignore", ".gitattributes",
  "agent/src/market_assistant/",
  "agent/src/api/assistant_routes.py",
  "agent/tests/test_market_assistant_",
  "frontend/package.json", "frontend/package-lock.json",
  "frontend/vite.config.ts", "frontend/tsconfig.json",
  "frontend/tailwind.config.js", "frontend/postcss.config.js", "frontend/index.html",
  "frontend/src/main.tsx", "frontend/src/App.tsx", "frontend/src/index.css",
  "frontend/src/lib/storage.ts", "frontend/src/lib/assistantApi.ts", "frontend/src/lib/apiAuth.ts",
  "frontend/src/components/SymbolChart.tsx",
  "frontend/src/pages/LiveWorkbenchPage.tsx",
  "config/", "skills/", "scripts/", "docs/",
  "MARKET_ASSISTANT_EXEC_NOTES.md"
)

$files = (& git ls-files -z) -split "`0" | Where-Object { $_ -ne "" }
$toDelete = @()
foreach ($f in $files) {
  $keep = $false
  foreach ($p in $keepPrefixes) {
    if ($f -eq $p -or $f.StartsWith($p)) { $keep = $true; break }
  }
  if (-not $keep) { $toDelete += $f }
}

Write-Host "跟踪文件 $($files.Count) 个；保留 $($files.Count - $toDelete.Count)；待删除 $($toDelete.Count)" -ForegroundColor Yellow
if (-not $Execute) {
  $toDelete | Select-Object -First 40 | ForEach-Object { Write-Host "  删  $_" -ForegroundColor Red }
  Write-Host "  ...（共 $($toDelete.Count) 条）`n干跑模式。确认后加 -Execute；回退 = git reset --hard HEAD" -ForegroundColor Cyan
  exit 0
}

$fail = 0
foreach ($f in $toDelete) {
  try { Remove-Item -LiteralPath $f -Force -Recurse -ErrorAction Stop }
  catch { $fail++; Write-Host "  失败: $f" -ForegroundColor Red }
}
Write-Host "`n删除完成：成功 $($toDelete.Count - $fail)，失败 $fail" -ForegroundColor Green
Get-ChildItem -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
if ($fail -gt 0) { Write-Host "有失败项——解决后再提交！" -ForegroundColor Red; exit 1 }
Write-Host "下一步: pytest agent/tests -k market_assistant -q  &&  cd frontend; npm run build  双绿后 git add -A && commit" -ForegroundColor Green
