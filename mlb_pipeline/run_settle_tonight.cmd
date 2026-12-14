@echo off
REM ===========================================================================
REM  Nightly settle - Windows Task Scheduler entry point.
REM
REM  WHY (2026-12-13)
REM  resolve_ncaab_results.py is an unconditional step on every slot of
REM  ncaab_pipeline.yml and it works - hand-run on 12-13 it pulled 36 events,
REM  27 finals, 27 of 27 matched. The problem is purely WHEN. From 116
REM  firings of workflow_heartbeat since 11-01, every slot lands 5-8h after
REM  its nominal time (median 6.95h, p90 11.39h, max 22.16h) and the delay is
REM  a per-day systemic queue offset, not per-slot noise. So the last slot of
REM  the day lands about 20:47 ET - before the NCAAB slate finishes - and the
REM  next lands about 14:10 ET the following day. On 12-13 at 21:30 ET only 2
REM  of 28 games held a final while Andy watched the card sit at 4-3 with 7
REM  pending.
REM
REM  Adding GitHub slots is the fix that ncaab_pipeline.yml lines 18-45
REM  already disproves - every slot inherits that day's queue.
REM
REM  WHY A .CMD AND NOT AN INLINE /TR STRING
REM  The first attempt registered the whole command inline:
REM    cmd /c cd /d ... AND python settle_tonight.py GTGT log 2GT1
REM  Task Scheduler reported Last Result 0 and wrote NO LOG AT ALL, twice,
REM  while the identical string run by hand through cmd worked and logged
REM  fine. A task that reports success and leaves no evidence is the same
REM  failure mode as a poller that reports success at doing nothing. The
REM  local pollers on this machine already solved it with a .cmd wrapper, so
REM  this copies the pattern that is known to work here rather than keeping
REM  one that cannot be audited.
REM
REM  ORDER IS LOAD-BEARING and is enforced inside settle_tonight.py: the
REM  resolvers must land finals before grade_public_receipts can settle a
REM  receipt, and the card grades FROM receipts - so running the reconciler
REM  first reports "none resolvable" and reads as a clean no-op.
REM
REM  Register with register_settle_task.ps1.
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
set "LOG=%REPO%_settle_tonight.log"

echo. >> "%LOG%"
echo ======== [%DATE% %TIME%] settle start ======== >> "%LOG%"

"%PY%" settle_tonight.py %* >> "%LOG%" 2>&1
if errorlevel 1 (
  echo ======== [%DATE% %TIME%] settle FAILED ======== >> "%LOG%"
) else (
  echo ======== [%DATE% %TIME%] settle ok ======== >> "%LOG%"
)

endlocal & exit /b 0
