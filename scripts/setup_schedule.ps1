# 注册/卸载「每日自动更新」（Windows 计划任务，方案 C：本地算 + 推服务器）
#
#   powershell -ExecutionPolicy Bypass -File scripts\setup_schedule.ps1 -DryRun      # 只看会做什么
#   powershell -ExecutionPolicy Bypass -File scripts\setup_schedule.ps1              # 注册
#   powershell -ExecutionPolicy Bypass -File scripts\setup_schedule.ps1 -Unregister  # 卸载
#
# 设计要点：
#   * 调的是 deploy\publish.ps1（刷新 + 推送），不是只刷新——方案 C 下服务器不自算，
#     不推送等于没更新；
#   * 21:40 主触发：Tushare 的节奏是**中证先发、申万后发**，申万通常 21:00 后才齐，
#     16:30/19:30 跑只能拿到中证那 11 个一级行业；
#   * 次日 09:10 兜底：当晚没发全或机器关着，第二天早上一进桌面补一次；
#   * refresh_now.py 幂等：数据已全就只重建快照，不会重复拉取；
#   * StartWhenAvailable：错过触发点（关机/睡眠）后开机补跑一次；
#   * 日志：data\findings\publish_task.log（追加），Python 侧另写 refresh_YYYYMMDD.log。

param(
    [switch]$DryRun,
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$publish = Join-Path $root "deploy\publish.ps1"
if (-not (Test-Path $publish)) {
    throw "找不到 deploy\publish.ps1，请在项目根目录下运行"
}

$taskName = "Invest2-DailyPublish"
$logFile = Join-Path $root "data\findings\publish_task.log"

function Get-PowerShellPath {
    $cmd = Get-Command powershell.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "找不到 powershell.exe"
}

if ($Unregister) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        if ($DryRun) { Write-Output "[dry-run] 将删除计划任务 $taskName" }
        else {
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
            Write-Output "已删除 $taskName"
        }
    } else {
        Write-Output "不存在：$taskName"
    }
    Write-Output "（旧的 Invest2-DailyRefresh 若存在，可单独用 -TaskName 清理）"
    return
}

$ps = Get-PowerShellPath
$triggers = @(
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "21:40"),
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "09:10")
)

# 输出重定向到日志，否则计划任务里看不到任何报错。
# 用 -f 拼接而不是内嵌转义：单引号字符串里连续两个单引号表示一个字面单引号，
# 避免 `" 与 `' 混用导致结尾引号被吃掉（曾拼出 publish_task.log" 这种残缺命令）。
$argument = '-NoProfile -ExecutionPolicy Bypass -Command "& ''{0}'' *>> ''{1}''"' -f $publish, $logFile

if ($DryRun) {
    Write-Output "[dry-run] 将注册计划任务"
    Write-Output "  名称    : $taskName"
    Write-Output "  执行    : $ps $argument"
    Write-Output "  工作目录: $root"
    Write-Output "  触发    : 周一至周五 21:40（主）、09:10（次日兜底）"
    Write-Output "  行为    : refresh_now.py（缺则补）+ 推送 /opt/invest2"
    Write-Output "  日志    : $logFile"
    return
}

$action = New-ScheduledTaskAction -Execute $ps -Argument $argument -WorkingDirectory $root
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers `
    -Settings $settings -Principal $principal `
    -Description "Invest2 每日自动更新：补本地数据并推送到线上（已新鲜则空转）" | Out-Null

Write-Output "已注册：$taskName"
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName, State | Format-Table -AutoSize
Write-Output "手动试跑：Start-ScheduledTask -TaskName $taskName"
Write-Output "看日志  ：Get-Content '$logFile' -Tail 40"
