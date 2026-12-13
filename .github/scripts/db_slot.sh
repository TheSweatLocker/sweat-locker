#!/usr/bin/env bash
# =============================================================================
# db_slot.sh — admission control for DB-heavy pipelines (B330)
#
# WHY THIS EXISTS
# ---------------
# 2026-12-13 ~05:05-05:25 UTC PostgREST stopped answering new clients for
# 15-20 minutes while the gateway on the same host stayed healthy
# (auth/v1/health 110ms vs /rest/v1/... timing out at 30s, 45s and 150s; TCP
# connect 60ms throughout). It reproduced with the app's anon key, so users
# opening the app got a blank screen. Three long pipelines were overlapping and
# had exhausted the connection pool.
#
# Measured from 523 paired workflow_heartbeat start/end events over 12.4 days
# (true in-job time, so concurrency-queue time is excluded):
#
#     0 active  74.25%        >=3 active   245 min  (1.37%)   max 5
#     1 active  20.52%        >=4 active    27 min  (0.15%)
#     2 active   3.85%
#
# and the top co-occurring sets were
#     80 min  daily_card + mlb_pipeline + nightly_cross_sport
#     32 min  nba_pipeline + nfl_pipeline + nhl_pipeline
#     27 min  mlb_pipeline + nfl_pipeline + nightly_cross_sport   <- the outage
#
# So the pile-up is rare, concentrated, and caused by a handful of long jobs.
# Capping the heavy set at 2 concurrent removes every measured 3+ window at a
# cost of ~245 minutes of queueing per 12 days, spread across jobs that already
# run 15-40 minutes.
#
# WHY NOT A SHARED GitHub `concurrency:` GROUP
# --------------------------------------------
# Because it silently DROPS runs. GitHub keeps at most ONE pending run per
# concurrency group: queue a third and the previously-pending one is cancelled
# outright. On a slate-building pipeline a dropped run means no card for that
# day, so the obvious fix is the one thing we must not do. This script queues
# in-job instead, where waiting is just waiting.
#
# WHY NOT CRON STAGGERING
# -----------------------
# The nominal minutes are already staggered (7, 9, 23, 24, 27, 33, 37, 41...).
# It does not help, because GitHub's scheduled dispatch runs hours late under
# load — this repo's own comments record a `7 5` cron landing 08:30-11:00 UTC.
# Lateness decouples the cron minute from the execution minute, so spreading
# the minutes cannot control what actually overlaps. Only a check at run time
# can.
#
# CONTRACT
# --------
#   bash .github/scripts/db_slot.sh                 # wait for a slot
#   DB_SLOT_MAX=3 bash .github/scripts/db_slot.sh   # override the cap
#
# FAIL-OPEN, ALWAYS. No token, no python, API error, or a wait past the deadline
# all end in
# "proceed anyway" with a loud notice. This script may delay a pipeline; it must
# never be the reason one did not run. It always exits 0.
# =============================================================================
set -uo pipefail

DB_SLOT_MAX="${DB_SLOT_MAX:-2}"          # max heavy jobs running at once
DB_SLOT_WAIT_MAX="${DB_SLOT_WAIT_MAX:-720}"   # seconds to wait before yielding
DB_SLOT_POLL="${DB_SLOT_POLL:-30}"       # base seconds between checks

# The heavy set, by workflow FILE name (stable across display-name edits).
# Membership rule: in-job p90 duration >= 10 min in the heartbeat measurement
# above. Everything else is sub-minute to ~6 min and never appeared in a 3+
# window on its own.
HEAVY_SET="mlb_pipeline.yml nightly_cross_sport.yml mlb_grade_overnight.yml
nhl_pipeline.yml nfl_pipeline.yml ncaaf_pipeline.yml ncaab_pipeline.yml
nba_pipeline.yml daily_card.yml nba_props_refresh.yml"

note() { echo "[db_slot] $*"; }

open_gate() {
  note "PROCEEDING: $1"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    echo "- db_slot: proceeding — $1" >> "$GITHUB_STEP_SUMMARY"
  fi
  exit 0
}

TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
REPO="${GITHUB_REPOSITORY:-}"
SELF="${GITHUB_RUN_ID:-0}"

# TOKEN is optional (public repo reads the Actions API anonymously); REPO is
# not, because without it there is nothing to query.
if [ -z "$REPO" ]; then
  open_gate "no GITHUB_REPOSITORY, cannot see other runs (fail-open)"
fi
PROBE="$(dirname "$0")/db_slot_probe.py"
# Pick an interpreter that actually RUNS. `command -v python3` is not enough:
# on Windows it resolves to the Microsoft Store stub, which exists on PATH and
# then refuses to execute. Verified rather than assumed.
PY_BIN=""
for _c in "${DB_SLOT_PY:-}" python3 python; do
  [ -n "$_c" ] || continue
  if "$_c" -c '' >/dev/null 2>&1; then PY_BIN="$_c"; break; fi
done
[ -n "$PY_BIN" ] || open_gate "no working python to probe with (fail-open)"
[ -f "$PROBE" ] || open_gate "db_slot_probe.py missing (fail-open)"

# Counting lives in db_slot_probe.py so the tie-break arithmetic can be unit
# tested off-runner (_test_db_slot.py). Prints "<others>|<ahead>|<names>".
probe() { "$PY_BIN" "$PROBE"; }

deadline=$(( $(date +%s) + DB_SLOT_WAIT_MAX ))
attempt=0

while :; do
  attempt=$((attempt + 1))
  res=$(probe) || open_gate "Actions API unreachable on attempt $attempt (fail-open)"
  [ -n "$res" ] || open_gate "Actions API returned nothing (fail-open)"

  others=${res%%|*}; rest=${res#*|}
  ahead=${rest%%|*}; names=${rest#*|}

  # Two rules, and the second is what makes this safe without a real lock.
  #
  #  - Under the cap on headcount: go.
  #  - At or over the cap, but this run is one of the OLDEST (by run id, which
  #    increases monotonically): go. Without this, two jobs that start in the
  #    same second each see the other, both wait, and a slot sits idle — or
  #    worse, they ping-pong until the deadline. Ranking by age breaks the tie
  #    the same way from either side, so exactly DB_SLOT_MAX runs proceed.
  if [ "$others" -lt "$DB_SLOT_MAX" ]; then
    open_gate "$others other heavy run(s) active, cap $DB_SLOT_MAX${names:+ [$names]}"
  fi
  if [ "$ahead" -lt "$DB_SLOT_MAX" ]; then
    open_gate "rank $ahead by age among heavy runs, within cap $DB_SLOT_MAX"
  fi

  now=$(date +%s)
  if [ "$now" -ge "$deadline" ]; then
    open_gate "waited ${DB_SLOT_WAIT_MAX}s for a slot and will not skip a slate (fail-open)"
  fi

  # Jitter so jobs released together do not re-collide on the next tick.
  nap=$(( DB_SLOT_POLL + (RANDOM % DB_SLOT_POLL) ))
  left=$(( deadline - now ))
  [ "$nap" -gt "$left" ] && nap=$left
  note "waiting ${nap}s — $others heavy run(s) active (cap $DB_SLOT_MAX), rank $ahead${names:+ [$names]}"
  sleep "$nap"
done
