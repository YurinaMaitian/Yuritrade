# cleanup-after-restructure.ps1 — 目录结构调整后的清场（v236 教训实案）
# ① 删旧平铺测试文件（新版已在 agent/tests/market_assistant/<域>/ 下）
# ② 清 __pycache__（陈旧 .pyc 与新路径撞模块名 → import file mismatch）
# ③ 清 .pytest_cache
Remove-Item agent\tests\test_market_assistant_*.py -ErrorAction SilentlyContinue
Get-ChildItem -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
if (Test-Path .pytest_cache) { Remove-Item -Recurse -Force .pytest_cache }
Write-Host "清场完成，重跑 pytest" -ForegroundColor Green
