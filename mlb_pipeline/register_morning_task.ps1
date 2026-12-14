# Register the morning factor board with Windows Task Scheduler.
#
# WHY (2026-12-13)
# ANDY: "say i wake up a 6am and want to get factor and put out picks to
# users that i am able to do that with consideration that GH puller and
# workflows run late".
#
# Measured for the 12-14 slate at 23:50 ET on 12-13, before anything ran:
#   11 games | open_spread 11/11 | adj_oe 11/11 | proj_spread 11/11
#            | flow 0/11 | align 0/11
#
# The factor columns were already written the evening before, and prices stay
# fresh independently of GitHub because ncaab_odds_pull.py is a step in
# run_multisport_poller.cmd on this machine every 30 minutes. The one real
# 6am gap is money flow - and it is NOT the GitHub queue. The first capture
# of the current slate is 15:24 UTC (10:24 ET) because pull_scoresandodds
# --date defaults to today_et(). At 6am nothing has been asked for yet.
#
# TWO SLOTS, because flow and factors do not arrive at the same time.
#
#   02:00  build_morning        full chain -> the board is done before you
#                               wake, whatever hour that is: factors, prices,
#                               line movement, align_status.
#   08:15  build_morning_flow   --flow-only -> adds the money once there is
#                               money to add, and re-renders the board.
#
# 02:00 AND NOT 05:30. Andy asked "shouldn't the data i need be running at
# 2am eastern" and the measurement says yes - my 05:30 was wrong and bought
# nothing. Of each slate's final game count, the share already carrying a
# line by 02:00 ET:
#
#     12-09  38 games  38 (100%)      12-12  92 games  91 (99%)
#     12-11  14 games  14 (100%)      12-13  28 games  28 (100%)
#
# and 12-14's 11-game slate was fully lined by 00:58 ET. There is no thin
# slate to wait out. 02:00 also follows the 01:15 settle, which finishes in
# about 5 minutes, so one quiet window does results then board.
#
# What 02:00 still cannot do is flow. Measured by running the chain at
# 00:55 ET on 12-14 for the 12-14 slate:
# splits_v2 reported "1302 normalized rows ... written to 29/29
# game_contexts" and 12-14 has ELEVEN games. The overlap test:
#
#     archive game_ids captured in the last hour : 57
#       overlap with 2026-12-14 context (11 games):  0
#       overlap with 2026-12-13 context (29 games): 29
#
# Zero against today and total against yesterday means the scrape has not
# reached today's slate -- the source has not published it. The CLAUDE.md
# hand pull that DID work was at 08:25 ET. Hence 08:15 for the top-up.
#
# StartWhenAvailable is ON: a machine that was off builds the board when it
# comes up instead of skipping the morning entirely.
#
# Idempotent: re-running replaces both tasks.
#
#   powershell -ExecutionPolicy Bypass -File register_morning_task.ps1
#   powershell -ExecutionPolicy Bypass -File register_morning_task.ps1 -Remove

param([switch]$Remove)

$ErrorActionPreference = 'Stop'
$Script = 'C:\Users\gomez\SweatShop\mlb_pipeline\run_build_morning.cmd'
$Tasks  = @(
    @{ Name = 'SweatLocker\build_morning';      Time = '02:00'; Args = '' },
    @{ Name = 'SweatLocker\build_morning_flow'; Time = '08:15'; Args = ' --flow-only' }
)

if ($Remove) {
    foreach ($t in $Tasks) { schtasks /Delete /TN $t.Name /F }
    Write-Output 'removed'
    exit 0
}

if (-not (Test-Path $Script)) { throw "runner not found: $Script" }

foreach ($t in $Tasks) {
    schtasks /Create /TN $t.Name /SC DAILY /ST $t.Time `
             /TR "`"$Script`"$($t.Args)" /RL LIMITED /F
    if ($LASTEXITCODE -ne 0) { throw "schtasks create failed for $($t.Name)" }

    # schtasks cannot set these, and StartWhenAvailable is the difference
    # between surviving a closed laptop and silently skipping the morning.
    $st = Get-ScheduledTask -TaskName (Split-Path $t.Name -Leaf) -TaskPath '\SweatLocker\'
    $st.Settings.MultipleInstances          = 'IgnoreNew'
    $st.Settings.StartWhenAvailable         = $true
    $st.Settings.ExecutionTimeLimit         = 'PT30M'
    $st.Settings.DisallowStartIfOnBatteries = $false
    $st.Settings.StopIfGoingOnBatteries     = $false
    $st | Set-ScheduledTask | Out-Null
}

Get-ScheduledTask -TaskPath '\SweatLocker\' |
    Where-Object { $_.TaskName -like 'build_morning*' } |
    Select-Object TaskName, State,
        @{n = 'At';        e = { $_.Triggers[0].StartBoundary } },
        @{n = 'WhenAvail'; e = { $_.Settings.StartWhenAvailable } } |
    Format-Table -AutoSize
