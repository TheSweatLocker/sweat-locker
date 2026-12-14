# Register the nightly settle with Windows Task Scheduler.
#
# WHY (2026-12-13)
# The GitHub slots land 5-8h late as a per-day queue offset (measured over
# 116 firings, see ncaab_pipeline.yml:18-45), so the last slot of the day
# lands ~20:47 ET - before the NCAAB slate finishes - and the next ~14:10 ET
# the following day. Andy watched a 7-pending card at 21:30 ET on 12-13.
#
# Two slots, and the reason they differ:
#   23:30 ET  the early and mid windows are final; grades most of the card
#             before bed.
#   01:15 ET  the latest NCAAB tips (10pm ET west coast) are final by about
#             00:45 ET, so this one catches the whole slate.
#
# StartWhenAvailable is ON for both. That is the point: if the machine is
# off at 01:15 the run is not skipped, it fires when the machine next comes
# up. It does not make the trigger machine-independent - nothing here can -
# but it removes "I had the laptop shut" as a way to lose a night.
#
# WHAT THIS TRIGGER CANNOT DO, stated plainly: it needs this machine. A
# trigger that survives the machine being off needs either a GitHub token
# (to call workflow_dispatch) or the resolvers reimplemented as a Supabase
# Edge Function. Neither is built. I also could NOT verify that
# workflow_dispatch actually beats schedule on this repo - workflow_heartbeat
# .event holds start/end/step_failures, not the GitHub trigger type, and meta
# is null on every row - so nothing here is built on that premise.
#
# Idempotent: re-running replaces both tasks.
#
#   powershell -ExecutionPolicy Bypass -File register_settle_task.ps1
#   powershell -ExecutionPolicy Bypass -File register_settle_task.ps1 -Remove

param([switch]$Remove)

$ErrorActionPreference = 'Stop'
$Script = 'C:\Users\gomez\SweatShop\mlb_pipeline\run_settle_tonight.cmd'
$Tasks  = @(
    @{ Name = 'SweatLocker\settle_evening'; Time = '23:30' },
    @{ Name = 'SweatLocker\settle_tonight'; Time = '01:15' }
)

if ($Remove) {
    foreach ($t in $Tasks) { schtasks /Delete /TN $t.Name /F }
    Write-Output 'removed'
    exit 0
}

if (-not (Test-Path $Script)) { throw "runner not found: $Script" }

foreach ($t in $Tasks) {
    schtasks /Create /TN $t.Name /SC DAILY /ST $t.Time /TR "`"$Script`"" /RL LIMITED /F
    if ($LASTEXITCODE -ne 0) { throw "schtasks create failed for $($t.Name) ($LASTEXITCODE)" }

    # schtasks cannot set these, and they are the difference between a task
    # that survives a closed laptop and one that silently skips the night.
    $st = Get-ScheduledTask -TaskName (Split-Path $t.Name -Leaf) -TaskPath '\SweatLocker\'
    $st.Settings.MultipleInstances          = 'IgnoreNew'
    $st.Settings.StartWhenAvailable         = $true
    $st.Settings.ExecutionTimeLimit         = 'PT30M'
    $st.Settings.DisallowStartIfOnBatteries = $false
    $st.Settings.StopIfGoingOnBatteries     = $false
    $st | Set-ScheduledTask | Out-Null
}

Get-ScheduledTask -TaskPath '\SweatLocker\' |
    Where-Object { $_.TaskName -like 'settle*' } |
    Select-Object TaskName, State,
        @{n = 'At';        e = { $_.Triggers[0].StartBoundary } },
        @{n = 'WhenAvail'; e = { $_.Settings.StartWhenAvailable } },
        @{n = 'TimeLimit'; e = { $_.Settings.ExecutionTimeLimit } } |
    Format-Table -AutoSize
