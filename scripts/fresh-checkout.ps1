# fresh-checkout.ps1 — 删空再解压（v239.4 用户立规：覆盖式更新的病根治）
# 用法: powershell -File scripts/fresh-checkout.ps1 <zip路径>
# 保留：.git / .env / frontend/node_modules / frontend/dist（不想保留 dist 可先手删）
# 其余全部清除后解压——磁盘与交付树字节级一致，杜绝残留活化石。
param([Parameter(Mandatory=$true)][string]$Zip)

$keep = @(".git", ".env", "frontend\node_modules", "frontend\dist")
Get-ChildItem -Force | Where-Object { $keep -notcontains $_.Name } | Remove-Item -Recurse -Force
Expand-Archive -Force $Zip -DestinationPath .
Write-Host "全新检出完成：$(git status --porcelain | Measure-Object -Line | Select-Object -ExpandProperty Lines) 项变更待入账" -ForegroundColor Green
Write-Host "下一步: pytest tests -k market_assistant -q  全绿后 git add -A && commit" -ForegroundColor Yellow
