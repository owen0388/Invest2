# 注册/卸载「每日收盘后自动刷新」（Windows 计划任务）
#
#   ... -File scripts\setup_schedule.ps1 -DryRun      # 只看会做什么
#   ... -File scripts\setup_schedule.ps1              # 注册
#   ... -File scripts\setup_schedule.ps1 -Unregister  # 卸载
#
# 设计要点：
#   * 16:30 与 19:30 两个触发点：前者常规，后者兜底（当日数据晚发布时补上）；
#   * refresh_now.py 本身幂等——已经新鲜就直接返回，不做任何事；
#   * StartWhenAvailable：机器当时没开，开机后补跑一次；
#   * 日志由 Python 自己写：data\findings\refresh_YYYYMMDD.log。

param(
    [switch]$DryRun,
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $root "scripts\refresh_now.py"
if (-not (Test-Path $script)) {
    throw "找不到 scripts\refresh_now.py，请在项目根目录下运行"
}

$taskName = "Invest2-DailyRefresh"

function Get-PythonPath {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("F:/Python312/python.exe", "C:/Python312/python.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "找不到 python，请先确认 python 在 PATH 中"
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
    return
}

$python = Get-PythonPath
$triggers = @(
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "16:30"),
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "19:30")
)

if ($DryRun) {
    Write-Output "[dry-run] 将注册计划任务"
    Write-Output "  名称    : $taskName"
    Write-Output "  执行    : $python $script"
    Write-Output "  工作目录: $root"
    Write-Output "  触发    : 周一至周五 16:30、19:30（后者补跑，已新鲜则空转）"
    Write-Output "  日志    : $root\data\findings\refresh_YYYYMMDD.log"
    return
}

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$script`"" -WorkingDirectory $root
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers `
    -Settings $settings -Principal $principal `
    -Description "Invest2 每日收盘后自动刷新（Layer2 到 P8.5），已新鲜则空转" | Out-Null

Write-Output "已注册：$taskName"
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName, State | Format-Table -AutoSize
Write-Output "手动试跑：Start-ScheduledTask -TaskName $taskName"
Write-Output "看日志  ：Get-Content '$root\data\findings\refresh_*.log' -Tail 30"
