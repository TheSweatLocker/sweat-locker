"""freeze_closing_lines — snapshot the TRUE closing line at T-Xmin per game.

Distinguishes "close_total was overwritten by whatever pull ran most
recently" from "close_total is the actual line at first pitch minus X min."
Writes `close_locked_at` timestamp when the freeze succeeds; downstream
code can trust that a non-null close_locked_at means the line is truly
frozen. Sport-universal via line_movement_config.

Per-sport freeze offset:
  MLB    T-5min   (fast market, first pitch is exact)
  NFL    T-15min  (kickoff can slide, market thicker)
  NCAAF  T-15min
  NCAAB  T-10min
  NHL    T-10min
  UFC    T-30min  (main event start time drifts)

Runs on a fast cron (every 5-10 min) — cheap operation; loops per game
and only writes when the game's freeze window hits AND close_locked_at
is still null (idempotent).

CLI
  python freeze_closing_lines.py                    # all sports
  python freeze_closing_lines.py --sport MLB
  python freeze_closing_lines.py --dry-run
"""
from __future__ import annotations
import argparse, os, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ  = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}

from line_movement_config import get_config

SPORT_TABLE = {
    'MLB':   'mlb_game_context',
    'NFL':   'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NCAAB': 'ncaab_game_context',
    'NHL':   'nhl_game_context',
    'NBA':   'nba_game_context',
    # UFC — separate schema (per-fight); freeze handled by ufc_odds_pull directly
}

# Field name mapping per sport (schemas differ slightly)
# How far past kickoff a catch-up freeze is still worth doing. Inside this
# window, freezing now beats leaving the line live; outside it the pregame
# number is long gone and stamping close_locked_at would assert a guarantee we
# cannot make. The first unbounded dry run wanted to freeze 455 games, some
# 7.8 DAYS past kickoff — hence the bound.
LATE_CATCHUP_HRS = 12

# ══ 2026-12-24 · DECLARED GAP, PENDING A MIGRATION ══
# nhl_game_context and nba_game_context have no `close_locked_at` column, so
# the freeze cannot stamp them even with the right start-time column. The
# migration is migrations/20261224a_close_locked_at_nba_nhl.sql; until Andy
# applies it these two are skipped with a loud line and the run still exits 0.
#
# Why not exit 1: this step runs every 10 minutes, so a known gap would paint
# it red ~144x/day, and a permanently-red step gets muted -- which is how a
# dead step hides, the exact failure this file was just fixed for. An
# UNDECLARED schema break still exits non-zero. `--verify-schema` always exits
# 1 while anything here is outstanding, so the gap stays visible and the daily
# self-test can assert on it.
#
# WHEN THE MIGRATION LANDS: empty this set. Leaving a sport in it after its
# column exists silently disables its freeze again.
PENDING_COLUMN = {'NHL', 'NBA'}

# ══ 2026-12-24 · THREE OF THESE COLUMN NAMES NEVER EXISTED ══
# sb_observer's schema sink caught this one: `game_time_utc`, `tipoff_utc` and
# `puck_drop_utc` are not columns on any of these tables and never were. The
# select 400'd with 42703, fetch_upcoming_games caught it and returned [] as
# "non-fatal", and the step exited 0 having frozen nothing. Measured over
# 2026-12-01..12-23: NCAAB had 927 games and close_locked_at set on ZERO.
# NFL and NCAAF were fine the whole time — `kickoff_utc` is real — which is why
# they read 45/45 and 30/31 and the breakage stayed invisible in the totals.
#
# Every name below was read off the live schema on 2026-12-24. If you change
# one, change it to something a SELECT returned, and re-run --verify-schema.
#
# NCAAB's column is `game_time_et` and it STORES UTC (see CLAUDE.md). Compare
# it to a UTC `now` RAW. Converting it to ET first moves every freeze window
# five hours late — which is the bug this file already exists to prevent.
SPORT_FIELDS = {
    # MLB game_context carries NO start-time column at all -- not under any
    # spelling. The freeze cannot run for MLB from this table, and MLB is
    # off-season (sport_registry: 2026-03-27, off_season) with 0 December
    # games, so nothing is waiting on it. Declared rather than silently broken.
    'MLB':   {'commence_col': None,
              'close_cols': ['close_total', 'close_spread', 'home_ml_close', 'away_ml_close']},
    'NFL':   {'commence_col': 'kickoff_utc',
              'close_cols': ['close_total', 'close_spread', 'close_home_ml', 'close_away_ml']},
    'NCAAF': {'commence_col': 'kickoff_utc',
              'close_cols': ['close_total', 'close_spread', 'close_home_ml', 'close_away_ml']},
    'NCAAB': {'commence_col': 'game_time_et',
              'close_cols': ['close_total', 'close_spread', 'close_home_ml', 'close_away_ml']},
    'NHL':   {'commence_col': 'commence_time',
              'close_cols': ['close_total', 'close_spread', 'close_home_ml', 'close_away_ml']},
    'NBA':   {'commence_col': 'commence_time_utc',
              'close_cols': ['close_total', 'close_spread', 'home_ml_close', 'away_ml_close']},
}


def fetch_upcoming_games(sport: str, window_hrs: int = 2) -> list:
    """Return today's games not yet close-frozen and starting within `window_hrs`."""
    tbl = SPORT_TABLE.get(sport)
    if not tbl: return []
    fields = SPORT_FIELDS[sport]
    commence_col = fields['commence_col']
    close_cols   = fields['close_cols']
    if not commence_col:
        # Declared-unsupported (see SPORT_FIELDS). Not a schema error: there is
        # no start time on this table to freeze against, under any spelling.
        print(f'  {sport}: no start-time column on {tbl} -- freeze unsupported')
        return []

    now = datetime.now(timezone.utc)
    window_end = (now + timedelta(hours=window_hrs)).isoformat().replace('+', '%2B')
    now_q = now.isoformat().replace('+', '%2B')
    select_cols = ','.join(['game_id', commence_col, 'close_locked_at'] + close_cols)

    # ══ 2026-10-04 · A GAME THAT ALREADY STARTED COULD NEVER BE FROZEN ══
    # Andy, on an IND@WAS "edge" of +23.3 points: "that was surely a live
    # spread changing in game, we need to be able to differentiate that —
    # locking just pregame movement is the real story."
    #
    # He is right, and this filter was the cause. The lower bound
    # `commence >= now` meant only FUTURE games were candidates, so a game
    # whose kickoff passed before a freeze run was permanently unfreezable —
    # and close_spread kept absorbing LIVE in-game movement for as long as the
    # odds poller ran.
    #
    # Measured today. IND@WAS kicked 13:32 UTC; at 17:12 it read
    # open +1.5 -> "close" -16.5 with close_locked_at NULL, i.e. a live line on
    # a blowout recorded as the closing number. The 17:05 games WERE locked at
    # 17:00 — the mechanism works, it just skipped everything already underway.
    # ARI@NYG showed the same signature (open 7.0 -> -2.5, unlocked).
    #
    # That corrupts the displayed line, the model's edge-vs-market, and CLV.
    # Grading is unaffected because we grade at the line on the PICK, not this
    # one (grade_jerry_reads trusts the stored call_line).
    #
    # The lower bound is now dropped so a started-but-unlocked game is frozen
    # on the next run. Freezing late still records a contaminated number — the
    # pregame close is gone once overwritten — but it stops the bleeding at
    # minutes instead of hours, and such games are reported rather than
    # silently stamped. The durable fix is running the freeze often enough that
    # the catch-up never fires, which the count below makes visible.
    r = requests.get(
        f'{SB}/rest/v1/{tbl}?select={select_cols}'
        f'&close_locked_at=is.null'
        f'&{commence_col}=lte.{window_end}',
        headers=H_READ, timeout=20)
    if r.status_code != 200:
        # ══ 2026-12-24 · THIS `return []` HID A DEAD STEP FOR A MONTH ══
        # It read "Column might not exist on this sport yet — non-fatal", and a
        # missing column IS fatal here: there is nothing left to freeze, so the
        # step exits 0 having done nothing and every dashboard shows green.
        # A schema error is now loud and non-zero. "Non-fatal" is only true of
        # a transient HTTP failure, which is reported but not raised.
        body = (r.text or '')[:200]
        if r.status_code == 400 and 'does not exist' in body:
            raise RuntimeError(
                f'{sport}: freeze query names a column {tbl} does not have '
                f'-- nothing can be frozen. Fix SPORT_FIELDS[{sport!r}] '
                f'against the live schema. PostgREST said: {body}')
        print(f'  ⚠ {sport}: freeze query failed HTTP {r.status_code} '
              f'(transient?) -- 0 games considered: {body}')
        return []
    return r.json() or []


def freeze_game(sport: str, game: dict, dry_run: bool = False) -> bool:
    """Stamp close_locked_at (the current close_* values are the freeze)."""
    tbl = SPORT_TABLE[sport]
    gid = game['game_id']
    now_iso = datetime.now(timezone.utc).isoformat()
    payload = {'close_locked_at': now_iso}
    if dry_run:
        return True
    r = requests.patch(
        f'{SB}/rest/v1/{tbl}?game_id=eq.{gid}',
        headers=H_WRITE, json=payload, timeout=15)
    return r.status_code in (200, 204)


def verify_schema(sport: str) -> list:
    """Return the configured columns this sport's table does NOT have.

    The freeze is only as good as SPORT_FIELDS, and a wrong name there is
    invisible at runtime -- it 400s once and the step goes green. Ask the
    schema directly, one column at a time, so the answer names the column
    rather than just failing the whole select.
    """
    tbl = SPORT_TABLE.get(sport)
    if not tbl:
        return []
    fields = SPORT_FIELDS[sport]
    cols = [c for c in ([fields['commence_col'], 'close_locked_at']
                        + list(fields['close_cols'])) if c]
    missing = []
    for c in cols:
        r = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_READ, timeout=15,
                         params={'select': c, 'limit': '1'})
        if r.status_code == 400 and 'does not exist' in (r.text or ''):
            missing.append(c)
    return missing


def run_sport(sport: str, dry_run: bool = False) -> tuple:
    if sport not in SPORT_TABLE:
        print(f'  {sport}: skipped (no game_context table)')
        return (0, 0)
    cfg = get_config(sport)
    close_offset_min = cfg['close_offset_min']

    commence_col = SPORT_FIELDS[sport]['commence_col']
    now = datetime.now(timezone.utc)

    # Look 2h ahead — a game due to start in <= close_offset_min is ready to freeze
    try:
        games = fetch_upcoming_games(sport, window_hrs=2)
    except RuntimeError as exc:
        # Loud, but one broken sport must not stop the others from freezing.
        # main() still exits non-zero so a cron cannot call this a success --
        # unless the gap is declared in PENDING_COLUMN, which is reported every
        # run but does not fail the cron. See the note beside that set.
        if sport in PENDING_COLUMN:
            print(f'  ⓘ {sport}: freeze skipped - close_locked_at not yet on '
                  f'{SPORT_TABLE[sport]} (declared gap, pending migration '
                  f'20261224a). Nothing frozen for {sport}.')
            return (0, 0)
        print(f'  ✗ {exc}')
        return (0, -1)
    frozen = 0
    considered = 0
    stale: list = []      # games frozen AFTER kickoff — reported below
    abandoned = 0         # too far past kickoff to bless; see LATE_CATCHUP_HRS
    for game in games:
        commence_str = game.get(commence_col)
        if not commence_str: continue
        try:
            commence = datetime.fromisoformat(commence_str.replace('Z', '+00:00'))
        except ValueError:
            continue
        # Freeze if we're within `close_offset_min` of first pitch/kickoff/tip
        mins_until = (commence - now).total_seconds() / 60.0
        if mins_until > close_offset_min:
            continue  # too early
        # 2026-10-04 · DO NOT ABANDON A STARTED GAME. This read
        # `if mins_until < -30: continue  # missed window`, which together with
        # the removed `commence >= now` filter meant a game that got past the
        # freeze window was never frozen AT ALL — so close_spread went on
        # absorbing live in-game movement indefinitely. IND@WAS sat at
        # open +1.5 -> "close" -16.5, unlocked, 3.5 hours after kickoff.
        #
        # Freezing late cannot recover the pregame number, which is gone the
        # moment the poller overwrites it. But leaving it unfrozen guarantees it
        # keeps getting worse, so catch it up and SAY SO — a silent late freeze
        # would hide the same problem one layer down.
        # BUT BOUND THE CATCH-UP. Dropping the lower bound outright swept in
        # 455 games on the first dry run, including NCAAF kickoffs 7.8 DAYS
        # past. close_locked_at is a guarantee — downstream reads it as "this
        # is the TRUE close" — and stamping it on hundreds of lines nobody
        # verified is worse than the bug it fixes.
        #
        # So: catch up anything inside LATE_CATCHUP_HRS (a game from this
        # slate, where freezing now still beats leaving it live), and refuse
        # older ones. Those are permanently unverifiable and are counted
        # separately rather than quietly blessed.
        if mins_until < -(LATE_CATCHUP_HRS * 60):
            abandoned += 1
            continue
        late = mins_until < -30
        if late:
            stale.append((game.get('game_id'), round(-mins_until)))
        considered += 1
        # Snapshot: leave existing close_* alone (they're set by latest odds pull);
        # just stamp close_locked_at so downstream knows this is the TRUE close.
        if freeze_game(sport, game, dry_run=dry_run):
            frozen += 1
            if dry_run:
                print(f'    [DRY] {sport} {game["game_id"][:10]} · '
                      f'{mins_until:5.1f}min pre → freeze')
    print(f'  {sport}: {frozen}/{considered} in-window freezes')
    if abandoned:
        print(f'  ⓘ {sport}: {abandoned} unlocked game(s) older than '
              f'{LATE_CATCHUP_HRS}h — left unfrozen; their close is '
              f'unverifiable either way')
    if stale:
        # Loud on purpose. Every entry is a game whose stored "closing" line
        # already absorbed live in-game movement, so its CLV and its
        # model-vs-market edge are wrong for that game and cannot be repaired.
        # A non-empty list means the freeze cron is not running often enough
        # for the slate — that is the thing to fix, not this message.
        print(f'  ⚠ {sport}: {len(stale)} game(s) frozen AFTER kickoff — '
              f'close_* already contains live movement:')
        for gid, mins in sorted(stale, key=lambda z: -z[1])[:10]:
            print(f'      {str(gid)[:16]:16s} {mins:>5} min past kickoff')
    return (frozen, considered)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport',
                   choices=list(SPORT_TABLE.keys()) + ['ALL'], default='ALL')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--verify-schema', action='store_true',
                   help='check SPORT_FIELDS against the live schema and exit')
    args = p.parse_args()

    if args.verify_schema:
        sports = list(SPORT_TABLE.keys()) if args.sport == 'ALL' else [args.sport]
        print('=== freeze_closing_lines · schema verify ===')
        bad = 0
        for sp in sports:
            miss = verify_schema(sp)
            cc = SPORT_FIELDS[sp]['commence_col'] or '(none - unsupported)'
            if miss:
                bad += 1
                tag = ' [declared, pending migration 20261224a]' \
                      if sp in PENDING_COLUMN else ''
                print(f'  ✗ {sp:6s} start={cc:20s} '
                      f'MISSING: {", ".join(miss)}{tag}')
            else:
                print(f'  ✓ {sp:6s} start={cc:20s} all configured columns exist')
        print(f'\n  {bad} sport(s) with a missing column')
        sys.exit(1 if bad else 0)

    sports = list(SPORT_TABLE.keys()) if args.sport == 'ALL' else [args.sport]
    print(f'=== freeze_closing_lines · {"/".join(sports)} '
          f'{"[DRY]" if args.dry_run else ""} ===')
    tf = tc = 0
    failed = []
    for s in sports:
        f, c = run_sport(s, dry_run=args.dry_run)
        if c == -1:
            failed.append(s); continue
        tf += f; tc += c
    print(f'\n  ✓ {tf}/{tc} closes frozen')
    if failed:
        # A schema break means those sports froze NOTHING. Exiting 0 here is
        # what let 927 NCAAB games go unfrozen without a single red run.
        print(f'  ✗ schema failure on: {", ".join(failed)} -- nothing frozen '
              f'for these. Run --verify-schema.')
        sys.exit(1)


if __name__ == '__main__':
    main()
