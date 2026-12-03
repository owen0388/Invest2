# Push display data from local (Windows) to the remote server. Plan C: local computes, server only serves.
#
#   .\deploy\sync_to_server.ps1 -Full            # first deploy: code + full data
#   .\deploy\sync_to_server.ps1                  # daily: files changed in last 3 days
#   .\deploy\sync_to_server.ps1 -Days 7
#
# Layout on server (must match backend expectations):
#   /opt/invest2/backend, /opt/invest2/frontend/dist, /opt/invest2/data/{research,findings,normalized/index_daily}
#
# Design notes:
#   * tar the selection, upload once, extract on server into .sync_staging, then rsync -a into place.
#     rsync replaces each file by rename, so a running DuckDB query keeps reading the old inode. No downtime.
#   * data/meta.db is intentionally NOT synced: server creates its own empty one (avoids copying a live WAL db).
#   * Requires SSH key auth (step 2 installs the local pubkey). Password auth would prompt and hang.

param(
    [string]$Target = "root@180.76.54.211",
    [string]$RemoteRoot = "/opt/invest2",
    [string]$Owner = "invest2:invest2",
    [int]$Days = 3,
    [switch]$Full,
    [switch]$SkipFrontend,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) { throw "tar.exe not found (Windows 10+ built-in)" }
if (-not (Get-Command ssh.exe -ErrorAction SilentlyContinue)) { throw "ssh.exe not found" }
if (-not (Get-Command scp.exe -ErrorAction SilentlyContinue)) { throw "scp.exe not found" }

# Refuse to sync while local refresh_now.py holds the lock (avoids packing half-written parquets).
$lockPath = Join-Path $root "data\.refresh.lock"
if (Test-Path $lockPath) {
    throw "Local refresh in progress ($lockPath exists). Wait for refresh_now.py to finish before syncing."
}

# ---- 1. build file list ---------------------------------------------------
$includeDirs = @("data\research", "data\findings", "data\normalized\index_daily")
if ($Full) {
    $includeDirs += @("backend", "config", "docs")
    $includeDirs += @("requirements.txt", "pyproject.toml", "README.md")
}
if (-not $SkipFrontend -and (Test-Path "frontend\dist")) { $includeDirs += "frontend\dist" }

$cutoff = (Get-Date).AddDays(-$Days)
$rootFull = (Resolve-Path $root).Path
$files = New-Object System.Collections.Generic.List[string]   # relative paths, forward slashes
foreach ($d in $includeDirs) {
    if (-not (Test-Path $d)) { Write-Warning "skip missing: $d"; continue }
    if (Test-Path $d -PathType Leaf) {
        $files.Add($d.Replace('\', '/')); continue
    }
    Get-ChildItem $d -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.FullName -like "*\data\meta.db*") { return }
        if ($_.Extension -in @(".tmp", ".log") -or $_.Name -eq ".refresh.lock") { return }
        if ($Full -or $_.LastWriteTime -gt $cutoff) {
            # Windows tar strips the drive letter from absolute members, which would land files under
            # /opt/invest2/Invest2/... — always feed it paths relative to the project root.
            $files.Add($_.FullName.Substring($rootFull.Length + 1).Replace('\', '/'))
        }
    }
}

if ($files.Count -eq 0) {
    Write-Output "Nothing to sync (no changes in last $Days days). Use -Full to force."
    return
}

$bytes = ($files | ForEach-Object { (Get-Item (Join-Path $rootFull $_)).Length } | Measure-Object -Sum).Sum
$mode = if ($Full) { "FULL" } else { "last $Days days" }
Write-Output ("Selected {0} files, {1:N1} MB raw ({2})" -f $files.Count, ($bytes / 1MB), $mode)

if ($DryRun) {
    Write-Output "DryRun: nothing uploaded."
    $files | Select-Object -First 15 | ForEach-Object { Write-Output ("  " + $_) }
    return
}

# ---- 2. pack --------------------------------------------------------------
$listFile = Join-Path $env:TEMP "invest2_sync_list.txt"
$payload  = Join-Path $env:TEMP "invest2_sync.tgz"
# [System.IO.File]::WriteAllLines emits UTF-8 without BOM. Set-Content -Encoding UTF8 would prepend a
# BOM, and tar -T would then treat the first filename as garbage.
[System.IO.File]::WriteAllLines($listFile, $files.ToArray())
if (Test-Path $payload) { Remove-Item $payload -Force }

& tar.exe -czf $payload -T $listFile
if ($LASTEXITCODE -ne 0) { throw "tar failed" }
Write-Output ("Packed: {0:N1} MB" -f ((Get-Item $payload).Length / 1MB))

# ---- 3. upload + extract + merge (with SSH retry & keepalive) -------------
$sshOpts = @("-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3")

function Invoke-Retry {
    param([string]$Label, [scriptblock]$Action, [int]$Attempts = 3)
    for ($i = 1; $i -le $Attempts; $i++) {
        & $Action
        if ($LASTEXITCODE -eq 0) { return }
        if ($i -lt $Attempts) {
            $wait = 3 * $i
            Write-Warning "$Label failed (attempt $i/$Attempts, exit $LASTEXITCODE); retrying in ${wait}s..."
            Start-Sleep -Seconds $wait
        }
    }
    throw "$Label failed after $Attempts attempts (exit $LASTEXITCODE)"
}

Invoke-Retry "scp upload" {
    & scp.exe @sshOpts $payload "${Target}:/tmp/invest2_sync.tgz"
}

# ---- 4. extract + merge + fix ownership ----------------------------------
# Use trap to guarantee staging/archive cleanup even on failure, and --delete on single-day
# snapshot datasets so stale year partitions (e.g. year=2026 on 2027-01-04) are pruned on cloud.
$remoteCmd = "set -e; " +
    "trap 'rm -rf ""$RemoteRoot/.sync_staging"" /tmp/invest2_sync.tgz' EXIT; " +
    "mkdir -p '$RemoteRoot' '$RemoteRoot/data/logs'; " +
    "rm -rf '$RemoteRoot/.sync_staging' && mkdir -p '$RemoteRoot/.sync_staging'; " +
    "tar -xzf /tmp/invest2_sync.tgz -C '$RemoteRoot/.sync_staging'; " +
    "for snap in p8_board_rank p8_etf_rank p8_stock_rank p8_cockpit_snapshot p8_chain_snapshot p8_chain_stocks p8_company_profile p8_company_ann; do " +
    "  if [ -d ""$RemoteRoot/.sync_staging/data/research/`$snap"" ]; then " +
    "    mkdir -p ""$RemoteRoot/data/research/`$snap""; " +
    "    rsync -a --delete --chown=$Owner ""$RemoteRoot/.sync_staging/data/research/`$snap/"" ""$RemoteRoot/data/research/`$snap/""; " +
    "  fi; " +
    "done; " +
    "rsync -a --chown=$Owner '$RemoteRoot/.sync_staging/' '$RemoteRoot/'; " +
    "du -sh '$RemoteRoot/data/research' '$RemoteRoot/data/findings' 2>/dev/null || true; " +
    "ls -ld '$RemoteRoot/data/normalized/index_daily' 2>/dev/null || true"
Invoke-Retry "remote extract/rsync" {
    & ssh.exe @sshOpts $Target $remoteCmd
}

Remove-Item $payload  -Force -ErrorAction SilentlyContinue
Remove-Item $listFile -Force -ErrorAction SilentlyContinue

Write-Output "Sync done. No service restart needed: next API request reads the new parquet."
