# One-click publish (Plan C): refresh local data, then push to the server.
#
#   .\deploy\publish.ps1                 # refresh today's data + push recent changes
#   .\deploy\publish.ps1 -SkipRefresh    # only push (data already refreshed)
#   .\deploy\publish.ps1 -Full           # first deploy of the day after a big backfill
#
# Exit code 0 = both steps fine. Non-zero = see the failed step.

param(
    [switch]$SkipRefresh,
    [switch]$Full,
    [string]$Python = "F:\Python312\python.exe"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path $Python)) {
    $cand = (Get-Command python.exe -ErrorAction SilentlyContinue)
    if ($cand) { $Python = $cand.Source } else { throw "python.exe not found; pass -Python <path>" }
}

if (-not $SkipRefresh) {
    Write-Output "=== [1/2] refresh local data ==="
    & $Python "scripts\refresh_now.py"
    $code = $LASTEXITCODE
    if ($code -ne 0) {
        Write-Output "refresh_now.py exited with $code -- check data\findings\refresh_*.log"
        if ($code -eq 1) {
            Write-Output "(exit 1 usually means upstream data for today is not published yet; retry later)"
        }
        exit $code
    }
}
else {
    Write-Output "=== [1/2] refresh skipped ==="
}

Write-Output "=== [2/2] push to server ==="
$syncArgs = @{}
if ($Full) { $syncArgs["Full"] = $true }
& "$PSScriptRoot\sync_to_server.ps1" @syncArgs
exit $LASTEXITCODE
