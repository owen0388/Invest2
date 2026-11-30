<#
.SYNOPSIS
    为 Invest 2.0 注册 Windows 计划任务（每交易日收盘后自动增量同步 + 每周刷新 Layer 4）。

.DESCRIPTION
    P3 指令第 2 节第 4 条：调度必须接入系统计划任务，而不是靠人记得手动敲命令。

    注册两个任务：
      * Invest2-DailySync  —— 每周一至周五 15:30 执行 scripts/schedule_daily.py
                              （Layer 2 增量 → 质量门禁 → 申万快照 → Layer 3 刷新）
      * Invest2-WeeklyFindings —— 每周六 09:00 执行 scripts/refresh_findings.py
                              （Layer 4 信号统计 / 子区间稳定性 / 相关性）

    失败语义：两个脚本的退出码非 0 即失败（schedule_daily 在任一日数据集状态非 ok 时返回 1），
    计划任务的「上次运行结果」会显示非 0；同时每次运行都会写 ingestion_runs 与
    data/raw/schedule_runs/*.json，可用 `python scripts/schedule_daily.py --status` 复核。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1
    powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -Time 16:10
    powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -WhatIf
    powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -Unregister
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$PythonPath = "F:\Python312\python.exe",
    [string]$ProjectDir = "D:\Invest2",
    [string]$Time = "15:30",
    [string]$WeeklyTime = "09:00",
    [string]$TaskPrefix = "Invest2",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $PythonPath)) {
    throw "找不到 Python 解释器：$PythonPath（用 -PythonPath 指定）"
}
if (-not (Test-Path (Join-Path $ProjectDir "scripts\schedule_daily.py"))) {
    throw "项目目录不正确：$ProjectDir（用 -ProjectDir 指定）"
}

$dailyTask = "$TaskPrefix-DailySync"
$weeklyTask = "$TaskPrefix-WeeklyFindings"

function Remove-InvestTask([string]$name) {
    $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "已删除任务 $name"
    }
}

if ($Unregister) {
    Remove-InvestTask $dailyTask
    Remove-InvestTask $weeklyTask
    return
}

$startAt = [datetime]::Today.Add([timespan]::Parse($Time))
$weeklyAt = [datetime]::Today.Add([timespan]::Parse($WeeklyTime))

$dailyAction = New-ScheduledTaskAction `
    -Execute $PythonPath `
    -Argument "scripts\schedule_daily.py" `
    -WorkingDirectory $ProjectDir

$dailyTrigger = New-ScheduledTaskTrigger -Weekly `
    -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday `
    -At $startAt

$weeklyAction = New-ScheduledTaskAction `
    -Execute $PythonPath `
    -Argument "scripts\refresh_findings.py" `
    -WorkingDirectory $ProjectDir

$weeklyTrigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At $weeklyAt

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
    -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType S4U `
    -RunLevel Limited

foreach ($spec in @(
        @{ Name = $dailyTask; Action = $dailyAction; Trigger = $dailyTrigger; Desc = "Invest2 每交易日收盘后增量同步（Layer2→门禁→快照→Layer3）" },
        @{ Name = $weeklyTask; Action = $weeklyAction; Trigger = $weeklyTrigger; Desc = "Invest2 每周刷新 Layer4 信号统计（findings）" }
    )) {
    Remove-InvestTask $spec.Name
    if ($PSCmdlet.ShouldProcess($spec.Name, "注册计划任务")) {
        Register-ScheduledTask `
            -TaskName $spec.Name `
            -Action $spec.Action `
            -Trigger $spec.Trigger `
            -Settings $settings `
            -Principal $principal `
            -Description $spec.Desc | Out-Null
        Write-Host "已注册 $($spec.Name)（$($spec.Trigger.StartBoundary)）"
    }
}

Write-Host ""
Write-Host "查看：Get-ScheduledTask -TaskName '$TaskPrefix-*' | Format-Table TaskName,State"
Write-Host "手动跑一次：Start-ScheduledTask -TaskName '$dailyTask'"
Write-Host "看结果：Get-ScheduledTaskInfo -TaskName '$dailyTask'"
Write-Host "失败会体现为 LastTaskResult != 0；同时 ingestion_runs 与 data/raw/schedule_runs/ 留痕。"
