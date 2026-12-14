@echo off
REM ===========================================================================
REM  Morning factor board - Windows Task Scheduler entry point.
REM
REM  WHY (2026-12-13)
REM  ANDY: "say i wake up a 6am and want to get factor and put out picks to
REM  users that i am able to do that with consideration that GH puller and
REM  workflows run late".
REM
REM  Measured for the 12-14 slate at 23:50 ET on 12-13, before this ran:
REM    11 games, open_spread 11/11, adj_oe 11/11, proj_spread 11/11,
REM    flow 0/11, align 0/11.
REM
REM  So the factors were ALREADY there the evening before - prices stay fresh
REM  because ncaab_odds_pull.py is a step in run_multisport_poller.cmd, which
REM  this machine fires every 30 minutes regardless of GitHub's queue. The
REM  one real morning gap is money flow, and it is not the queue: the first
REM  capture of the CURRENT slate is the 15:24 UTC one, which is 10:24 ET,
REM  because pull_scoresandodds --date defaults to today_et. At 6am nothing
REM  has been asked for yet. This asks for it.
REM
REM  A .cmd wrapper rather than an inline /TR string: the settle task was
REM  first registered inline and Task Scheduler reported Last Result 0 while
REM  writing NO LOG AT ALL, twice, though the same string run by hand worked.
REM  The local pollers here already use a wrapper, so this copies the pattern
REM  known to work on this machine.
REM
REM  Register with register_morning_task.ps1.
REM  Secrets come from mlb_pipeline\.env and are never printed.
REM
REM  NOTE: no carets or percent signs in this comment block - a trailing
REM  caret inside REM acts as a line continuation in cmd.
REM ===========================================================================

setlocal
set "REPO=%~dp0"
cd /d "%REPO%" || exit /b 1

set "PYTHONIOENCODING=utf-8"
set "PY=C:\Python314\python.exe"
set "LOG=%REPO%_build_morning.log"

echo. >> "%LOG%"
echo ======== [%DATE% %TIME%] morning board start ======== >> "%LOG%"

"%PY%" build_morning.py %* >> "%LOG%" 2>&1
if errorlevel 1 (
  echo ======== [%DATE% %TIME%] morning board FAILED ======== >> "%LOG%"
) else (
  echo ======== [%DATE% %TIME%] morning board ok ======== >> "%LOG%"
)

endlocal & exit /b 0
