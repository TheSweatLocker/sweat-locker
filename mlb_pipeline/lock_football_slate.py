#!/usr/bin/env python3
"""Stamp pick_locked_at on the current slate, on schedule.

Serves NFL, NCAAF, NCAAB, NBA and NHL. The filename still says
"football" because four workflows reference it by name and renaming it
would be churn with a chance of silently de-scheduling a step.

WHY THIS EXISTS
---------------
Andy 2026-09-29: "if the new engine changed we are still early in week we
should lock college picks until weekend and ncaaf thursday"

Migration 20260926b made the pick lock a STAMP applied by a DB trigger on first
publish, on purpose, to avoid duplicating pick_lock.py's schedule in SQL. The
reasoning was right and the effect was wrong: a pick became permanent the
instant it was first written, on any day, and that migration's closing backfill
stamped every row that already had one. Measured 2026-09-29:

    NCAAF    24 of 67 upcoming locked, out to 10-17
    NFL     208 of 224 upcoming locked, out to 2027-01-10

The whole remaining NFL season was frozen at its September 26th state, and
pick_lock_drift recorded 192 refused changes in one day — including the
barred-total reroutes and sign-flip corrections shipped that same day.

20260929c removes the auto-stamp. This script is the replacement: the schedule
stays in exactly one place (pick_lock.lock_active), and the database keeps doing
only what a database should — enforce, not decide when.

WHAT IT DOES
------------
For each weekly football sport, stamp pick_locked_at on upcoming games that
have a pick and are not yet stamped, but ONLY when:

  * pick_lock.lock_active(sport) is True — NCAAF Thu 8am ET -> Sun,
    NFL Thu 8am ET -> Mon, per _WEEKLY_LOCK; or
  * the game kicks off within LOCK_IMMINENT_HOURS. This covers the
    Wednesday-night NFL game that a Thursday window would otherwise never
    lock, and any game rescheduled into a gap.

and ONLY for games kicking off within LOCK_SLATE_DAYS. A game three weeks out
has never been shown to anyone (season_calendar.read_horizon bounds what the app
displays), so freezing its pick protects nothing and costs everything.

A "current play-week" test was tried first and is deliberately NOT used: on
Tue 09-29 season_week_of said week 5 for NCAAF while every upcoming game was
week 6 — the week label had rolled past its own slate, so nothing matched and
nothing would have locked. It happens to realign by Thursday, but a lock that
depends on two calendars agreeing is a lock that silently does nothing the day
they do not. Days-to-kickoff needs no alignment.

Designed to run on EVERY football pipeline invocation. It is idempotent and
cheap, so no single cron firing is a point of failure — any run inside the
window locks the slate.

USAGE
    python lock_football_slate.py                  # both sports
    python lock_football_slate.py --sport NCAAF
    python lock_football_slate.py --dry-run
    python lock_football_slate.py --unlock --sport NCAAF   # deliberate release
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

from pick_lock import lock_active
from season_calendar import read_horizon

LOCK_IMMINENT_HOURS = 24
# ══ 2026-10-23 · 7 DAYS REACHED INTO NEXT WEEK'S SLATE ══
# ANDY: "there is a huge issue in integrity of the opening line / our pick ...
# we say Giants +7.5 but market is 10.5 ... kind of means we are wrong."
#
# He is right, and this constant is why. The NFL lock window is Thu 8am ET ->
# Mon. Combined with a 7-day reach, the window that protects THIS week's slate
# also stamps NEXT week's, because next Sunday is exactly 7 days from this
# Sunday. So on Sunday 10-18 the entire 10-25 slate was locked, and every one
# of those picks then held a line that was already a week old by kickoff while
# the card showed it beside a live market.
#
# Measured on the 10-25 slate before the change:
#
#   NFL   13 spread picks locked · lock lead median 6.9 DAYS (max 6.9)
#         10 of 13 locked more than 5 days out
#         10 of 13 lines now off-market: 4 better than market (which INFLATES
#         the record, since grading uses the frozen receipt line) and 6 worse
#         (which deflates it)
#         worst: NYG +7 against a +10.5 close, locked 6.9 days early
#   NCAAF 39 locked · lock lead median 0.9 days · only 6 of 39 over 5 days
#
# NCAAF was already healthy because Thu->Sat does not overshoot. The defect is
# specific to NFL's longer play-week.
#
# 5 days covers the slate the lock exists to protect: when the NFL window
# opens Thu 8am ET the Sunday games are ~3.2 days out and Monday night is
# ~4.5. Next Sunday is 10.2 days out and is now correctly left unlocked, free
# to track the market until its own Thursday.
#
# This does NOT retroactively refresh the 10 picks already locked on the
# 10-25 slate. The trigger in 20260926b refuses a label change on a locked
# row, and those picks already have published receipts whose pick_line is
# immutable by design, so unlocking them would show one number on the card and
# grade another. That is a records decision, not a constant.
LOCK_SLATE_DAYS = 5

# == 2026-12-06 . THE DB ENFORCES ON SIX SPORTS; THIS STAMPED TWO ==
#
# 20261206a extended enforce_pick_lock() to all six context tables. But the
# trigger only protects a STAMPED row (or one whose game has started), and
# the auto-stamp was deliberately removed on 2026-09-29 -- see this module's
# header for why: stamping on first publish froze the whole NFL season at its
# September state and produced 192 refused changes in one day. The schedule
# lives here instead.
#
# So after the migration, the four new sports had the enforcement and no
# stamper: a newly published NCAAB pick was unprotected until its game
# started, which is exactly the window that broke on 12-06 (17 published
# receipts rewritten mid-afternoon, 'Siena ML' @ -195 becoming
# 'Quinnipiac ML').
#
# DAILY SPORTS NEED NO NEW SCHEDULE. `lock_active` encodes football's weekly
# window; a daily sport's game is on its own slate day, so the `imminent`
# path below (tip within LOCK_IMMINENT_HOURS) already covers it, and
# LOCK_SLATE_DAYS plus the app's read horizon still bound it. That keeps the
# 09-29 lesson intact -- nothing is frozen weeks out -- while closing the
# publish-to-tip window the trigger alone cannot.
CTX_TABLE = {
    'NFL': 'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NCAAB': 'ncaab_game_context',
    'NBA': 'nba_game_context',
    'NHL': 'nhl_game_context',
}

#: Each sport's own start-time column, matching the CASE in
#: 20261206a_pick_lock_every_sport.sql. ncaab's `game_time_et` stores UTC
#: despite its name (1,369/1,369 verified), so it is read RAW and not
#: shifted ([[feedback_game_time_et_stores_utc]]). MLB is absent on purpose:
#: it has no start timestamp at all, so there is nothing to compute
#: `imminent` from and it keeps the trigger's coarse ET-date fallback.
START_COL = {
    'NFL': 'kickoff_utc',
    'NCAAF': 'kickoff_utc',
    'NCAAB': 'game_time_et',
    'NBA': 'commence_time_utc',
    'NHL': 'commence_time',
}

_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
if os.path.exists(_ENV):
    for _ln in open(_ENV):
        _ln = _ln.strip()
        if _ln and not _ln.startswith('#') and '=' in _ln:
            _k, _v = _ln.split('=', 1)
            os.environ.setdefault(_k, _v.strip().strip('"'))

SUPABASE_URL = os.environ.get('SUPABASE_URL')
SUPABASE_KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
                or os.environ.get('SUPABASE_KEY'))
if not SUPABASE_URL or not SUPABASE_KEY:
    print('lock_football_slate: no Supabase credentials — skipping')
    sys.exit(0)
HDRS = {'apikey': SUPABASE_KEY, 'Authorization': 'Bearer ' + SUPABASE_KEY,
        'Content-Type': 'application/json'}


def _today_et():
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date()


def _iso(s):
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except Exception:
        return None


def run(sport, dry=False, unlock=False, beyond_slate=False):
    tbl = CTX_TABLE[sport]
    # One lookup, used everywhere below. Naming kickoff_utc directly is
    # what limited this module to football.
    kcol = START_COL[sport]
    today = _today_et()
    horizon = read_horizon(sport, on=today)
    now = datetime.now(timezone.utc)

    r = requests.get(
        f'{SUPABASE_URL}/rest/v1/{tbl}',
        headers=HDRS,
        params={'select': f'game_id,game_date,{kcol},away_team,home_team,'
                          f'pick_locked_at,primary_play',
                'game_date': f'gte.{today}', 'limit': '500',
                'order': 'game_date.asc'},
        timeout=30)
    if r.status_code != 200:
        print(f'  {sport}: fetch failed {r.status_code} {r.text[:150]}')
        return 0
    rows = r.json()

    if unlock or beyond_slate:
        targets = [g for g in rows if g.get('pick_locked_at')
                   and (_iso(g.get(kcol)) or now) > now]
        if beyond_slate:
            # 2026-10-08 SCOPED UNLOCK. Measured: 80 upcoming NFL games were
            # stamped, out to 2027-01-10, with 65 of them BEYOND the slate
            # window — and 42 stamped in a single day when no slate holds 42
            # games. So the auto-stamp that 20260929c was written to remove is
            # still firing, and picks months out are frozen at whatever was
            # computed in early October. recompute_nfl_primary_play exists to
            # re-score once team form, defense and team stats land, and a
            # stamped row refuses it: 35 refusals logged in pick_lock_drift
            # this week alone.
            #
            # Plain --unlock is the wrong instrument here because it also
            # frees the CURRENT slate, which is correctly locked ("whatever
            # comes out in the morning stays"). This releases ONLY what is
            # outside the window this same script uses to decide what to
            # stamp, so the two can never disagree about where the boundary
            # is: not on the slate, and not kicking off within
            # LOCK_IMMINENT_HOURS.
            keep = []
            for g in targets:
                ko = _iso(g.get(kcol))
                on_slate = bool(ko and (ko - now) <= timedelta(
                    days=LOCK_SLATE_DAYS))
                imminent = bool(ko and (ko - now) <= timedelta(
                    hours=LOCK_IMMINENT_HOURS))
                if not on_slate and not imminent:
                    keep.append(g)
            targets = keep
            print(f'  {sport}: UNLOCK-BEYOND-SLATE {len(targets)} game(s) '
                  f'past {LOCK_SLATE_DAYS}d - current slate left locked')
        else:
            print(f'  {sport}: UNLOCK {len(targets)} upcoming game(s)')
        # 2026-10-08: VERIFY, because this used to lie. The unlock printed
        # "65 game(s)" and cleared nothing: every PATCH returned 200 and the
        # stamp survived, because enforce_pick_lock still carries
        #     NEW.pick_locked_at := OLD.pick_locked_at;
        # the line migration 20260929d exists to delete and which is NOT
        # applied to the database. A 204 — or a 200 — is not a write.
        # Each PATCH now asks for the row back and the result is counted, so a
        # no-op reports itself instead of being mistaken for success.
        cleared = 0
        for g in targets:
            if dry:
                print(f"      DRY FREE {g['game_date']} "
                      f"{g['away_team']}@{g['home_team']}")
                continue
            pr = requests.patch(
                f'{SUPABASE_URL}/rest/v1/{tbl}',
                headers={**HDRS, 'Prefer': 'return=representation'},
                params={'game_id': f"eq.{g['game_id']}"},
                json={'pick_locked_at': None}, timeout=30)
            if pr.status_code not in (200, 204):
                print(f'      ! patch {pr.status_code} {pr.text[:120]}')
                continue
            back = pr.json() if pr.content else []
            if not back:
                print(f"      ! {g['game_id']}: filter matched no row")
            elif back[0].get('pick_locked_at') is not None:
                pass                       # counted as not-cleared below
            else:
                cleared += 1
        if not dry and targets and cleared == 0:
            # ASCII only: this module does not reconfigure stdout and the
            # Windows cp1252 console raises UnicodeEncodeError on emoji,
            # which would turn an honest warning into a crash.
            print(f'  !! {sport}: {len(targets)} game(s) targeted and ZERO '
                  f'cleared. The stamp is being restored by the database.')
            print(f'     enforce_pick_lock still has '
                  f'"NEW.pick_locked_at := OLD.pick_locked_at". Apply '
                  f'supabase/migrations/20260929d_pick_lock_allow_unlock.sql '
                  f'(and 20260929c, which removes the auto-stamp) - until '
                  f'then every future pick stays frozen at first write and '
                  f'recompute_* cannot land.')
        elif not dry:
            print(f'  {sport}: cleared {cleared}/{len(targets)}')
        return cleared if not dry else len(targets)

    window_open = lock_active(sport)

    todo, why = [], {}
    for g in rows:
        if not g.get('primary_play') or g.get('pick_locked_at'):
            continue
        ko = _iso(g.get(kcol))
        if ko and ko <= now:
            continue                       # already started; trigger covers it
        gd = g.get('game_date')
        try:
            from datetime import date as _d
            gdate = _d.fromisoformat(str(gd)[:10])
        except Exception:
            continue
        # Only the visible slate. Anything past the app's horizon is unpublished.
        if horizon and gdate > horizon:
            continue
        imminent = bool(ko and (ko - now) <= timedelta(hours=LOCK_IMMINENT_HOURS))
        on_slate = bool(ko and (ko - now) <= timedelta(days=LOCK_SLATE_DAYS))
        if window_open and on_slate:
            todo.append(g); why[g['game_id']] = 'lock window'
        elif imminent:
            todo.append(g); why[g['game_id']] = 'kickoff <%dh' % LOCK_IMMINENT_HOURS

    print(f'  {sport}: lock_active={window_open} slate=<={LOCK_SLATE_DAYS}d '
          f'horizon<={horizon} | {len(todo)} to stamp of {len(rows)} upcoming')
    for g in todo:
        pp = g.get('primary_play') or {}
        print(f"      {'DRY ' if dry else ''}LOCK {g['game_date']} "
              f"{g['away_team']}@{g['home_team']}  "
              f"{pp.get('label')}  [{why[g['game_id']]}]")
        if dry:
            continue
        pr = requests.patch(
            f"{SUPABASE_URL}/rest/v1/{tbl}?game_id=eq.{g['game_id']}",
            headers=HDRS,
            json={'pick_locked_at': datetime.now(timezone.utc).isoformat()},
            timeout=30)
        if pr.status_code not in (200, 204):
            print(f'        ! patch {pr.status_code} {pr.text[:120]}')
    return len(todo)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', choices=sorted(CTX_TABLE))
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--unlock', action='store_true',
                    help='Deliberately release upcoming locks for the sport. '
                         'Explicit and auditable, per 20260926b.')
    ap.add_argument('--unlock-beyond-slate', action='store_true',
                    help='Release stamps ONLY on games outside the slate '
                         'window, leaving the current slate locked. Safe to '
                         'run every invocation; idempotent.')
    a = ap.parse_args()
    sports = [a.sport] if a.sport else sorted(CTX_TABLE)
    print(f'=== lock_football_slate {_today_et()} ===')
    for s in sports:
        run(s, dry=a.dry_run, unlock=a.unlock,
            beyond_slate=a.unlock_beyond_slate)


if __name__ == '__main__':
    main()
