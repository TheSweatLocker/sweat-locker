"""Backfill public_receipts from historical composition tables.

Andy directive 2026-09-18: "each pick needs to be logged and stored
somewhere ... records on records on records." This script reconstructs
the historical user-visible pick log from the tables that actually
recorded what was surfaced to users:

    prop_jerry_reads   → 9,294 MLB rows (surface='prop_jerry')
    jerry_reads        → 648 MLB rows   (surface='game_read' or 'potd')
    ledger_snapshots   → per-day ledger parlays (surface='ledger')
    daily_degen        → per-day degen picks (surface='daily_degen')

Writes to public_receipts with ON CONFLICT DO NOTHING (idempotent —
safe to re-run). Result field copied from source when populated.

Does NOT touch surface_records / daily_surface_records. Delta between
"what surface_records claims" vs "what public_receipts proves" is
computed by receipts_report.py — Andy reviews before we flip the
aggregator source.

Usage:
    # Backfill everything
    python backfill_public_receipts.py --sport MLB

    # Backfill one source only
    python backfill_public_receipts.py --sport MLB --source prop_jerry_reads

    # Dry-run — count what would land
    python backfill_public_receipts.py --sport MLB --dry-run

2026-09-18: Phase 1 of public_receipts integrity project.
See memory/project_public_receipts_integrity_918.md.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

# 2026-12-02 - THIS SCRIPT COULD NOT RUN ON WINDOWS, AND IT IS THE REPAIR TOOL.
# public_receipts held ZERO NCAAB rows for 12-02 after the pipeline died at
# step 9; repairing that by hand is exactly what this script is for, and it
# died with UnicodeEncodeError encoding its own U+26A0 / U+2717 markers to
# cp1252 -- *inside the exception handler*, so the real message was lost too
# and the traceback pointed at a print statement rather than at the data.
# Harmless in CI, fatal locally, i.e. broken precisely when it is needed.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError, OSError):
        pass


_ENV = Path(__file__).parent / '.env'
if _ENV.exists():
    for line in _ENV.read_text().splitlines():
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ.get('SUPABASE_URL')
KEY = os.environ.get('SUPABASE_KEY')
if not SB or not KEY:
    print('SUPABASE_URL / SUPABASE_KEY not set — refusing to run.')
    sys.exit(1)

H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           # ON CONFLICT DO NOTHING via ignore-duplicates; first write wins.
           'Prefer': 'resolution=ignore-duplicates,return=minimal'}


# ─── Paged read helper ─────────────────────────────────────────────

def _norm_result_or_none(v):
    """public_receipts is UPPERCASE; the source tables are Title case.

    ══ 2026-10-27 · G6 ════════════════════════════════════════════════════
    This module copied `result` straight off the source row into
    public_receipts at four sites. The source tables (prop_jerry_reads,
    mlb/nfl/nba/nhl_pipeline_props, daily_dawg, daily_best_bet_history) all
    store Title case; public_receipts stores UPPERCASE, as documented in
    public_receipt.norm_result. The raw copy put 1,893 off-case rows into
    the table, 1,828 of them prop_jerry, so any comparison written inside
    public_receipts silently missed them.

    norm_result is the shared boundary and maps pending -> NULL, which
    matters: the graders find work with `result=is.null`, so a sentinel
    there hides a row from grading forever.
    """
    if v is None:
        return None
    try:
        from public_receipt import norm_result as _nr
        return _nr(v)
    except ImportError:
        # Fail to the table's own convention rather than passing raw text.
        return str(v).strip().upper() or None


#: Oldest game_date this run will reconstruct, 'YYYY-MM-DD', or None for all
#: history. Set by main() from --since/--days; see upsert_batch for why the
#: scheduled run must be bounded.
_SINCE: str | None = None
#: see backfill_prop_jerry -- escape hatch, never for a record surface.
INCLUDE_BOARD_ONLY: bool = False


def _et_today_str() -> str:
    """Today's date in ET, as YYYY-MM-DD.

    ET, not the runner's clock: on a UTC runner `date.today()` is TOMORROW
    for the four-to-five hours a night the two disagree, which would let a
    future-dated receipt through exactly when the nightly jobs run
    (feedback_window_from_runner_clock_is_a_day_ahead).
    """
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo('America/New_York')).strftime('%Y-%m-%d')
    except Exception:                                          # noqa: BLE001
        return (now - _dt.timedelta(hours=5)).strftime('%Y-%m-%d')


def paged(url: str, page_size: int = 1000):
    offset = 0
    while True:
        r = requests.get(url + f'&offset={offset}&limit={page_size}',
                         headers=H_READ, timeout=60)
        if r.status_code != 200:
            print(f'  fetch failed {r.status_code}: {r.text[:200]}')
            return
        rows = r.json()
        if not rows:
            return
        for row in rows:
            if isinstance(row, dict):
                yield row
        if len(rows) < page_size:
            return
        offset += page_size


# ─── Batch upsert helper ───────────────────────────────────────────

def upsert_batch(rows: list[dict], dry_run: bool = False) -> int:
    if not rows:
        return 0
    # 2026-09-20 PROVENANCE. Everything this script produces is rebuilt
    # after the fact from a mutable source table, so it is stamped
    # 'reconstructed' — never 'live'. A publisher writing a receipt at
    # publish time is the only thing entitled to claim 'live', and that
    # has to be an affirmative claim, not a default.
    #
    # Stamped here rather than in each of the four source functions so a
    # new source cannot forget it.
    # 2026-09-20: the integer-coercion + market-clamp logic moved to
    # public_receipt.sanitize so live capture and this backfill share ONE
    # implementation. Two copies of a normaliser drift, and a receipt
    # normalised differently depending on who wrote it is worse than no
    # normalisation at all.
    # ══ 2026-11-04 · B142: recover_line AND unactionable WERE NOT SHARED ══
    # `sanitize` moved here on 09-20 so the two writers "can never drift",
    # but the two guards that actually stop B142 stayed behind in
    # public_receipt.capture(). Measured on public_receipts since 10-28:
    #
    #   60 rows claim a line-bearing market with pick_line NULL
    #   60 of 60 are capture_mode='reconstructed'   <- THIS writer
    #    0 of 167 live rows have the defect         <- capture()'s guard works
    #
    # And reconstructed is not the edge case: it is 10,923 of 11,090 rows.
    # The guard was on the writer that handles 1.5% of the traffic. Third
    # instance of feedback_fix_every_writer_to_the_table today.
    #
    # recover_line comes FIRST because most of these were never missing a
    # number — it is sitting in the label ("Under 160.0" with pick_line
    # NULL), just never parsed into the column the grader and the UI read.
    # Only what survives recovery is refused, and refusing matters because
    # pick_line is FULLY FROZEN: unlike pick_odds it is not set-once, so a
    # NULL written today can never be repaired by PATCH (proven tonight —
    # 2 of 129 backfill writes were refused on exactly that column). The
    # only place this is fixable is before the insert.
    from public_receipt import sanitize as _sanitize
    from public_receipt import recover_line as _recover_line
    from public_receipt import unactionable as _unactionable
    _refused_unactionable = []
    for _r in rows:
        _r.setdefault('capture_mode', 'reconstructed')
        _recover_line(_r)
        _sanitize(_r)
    _kept = []
    for _r in rows:
        if _unactionable(_r):
            _refused_unactionable.append(_r)
            continue
        _kept.append(_r)
    if _refused_unactionable:
        print(f'  ⚠ B142: refusing {len(_refused_unactionable)} receipt(s) — '
              f'a line-bearing market with no line is ungradeable, and '
              f'pick_line cannot be repaired after the insert')
        for _r in _refused_unactionable[:8]:
            print(f'      - {_r.get("sport")} {_r.get("market")} '
                  f'{str(_r.get("pick_label"))[:40]!r} '
                  f'({_r.get("game_date")})')
    rows = _kept
    if not rows:
        return 0
    # ══ 2026-10-31 · THE INVARIANTS RAN ON ONE WRITER OF TWO ══
    # public_receipt.capture() screens every row through receipt_invariants
    # at its own chokepoint. THIS writer never did, so every invariant --
    # the priceless play, the leg-count mismatch, the market measured
    # negative, and as of today the tier=PASS no-play (R121/R122) -- was
    # enforced on live publishes and ignored on everything reconstructed.
    # That is the same one-root-cause-two-writers shape as the 42P10 note
    # below and the future-date guard above it
    # (feedback_fix_every_writer_to_the_table).
    #
    # Screened per surface, because the rules are surface-dependent: a
    # market in FADE_BANNED is refused on 'fade' and allowed on a game
    # read, so screening the whole batch under one surface label would
    # apply the wrong rule to most of it.
    try:
        from receipt_invariants import screen as _screen
        _by_surface: dict[str, list] = {}
        for _r in rows:
            _by_surface.setdefault(str(_r.get('surface') or ''), []).append(_r)
        _kept: list[dict] = []
        for _surf, _batch in _by_surface.items():
            _k, _ref = _screen(_batch, _surf or 'unknown')
            _kept.extend(_k)
        if len(_kept) != len(rows):
            print(f'  receipt_invariants: {len(rows) - len(_kept)} of '
                  f'{len(rows)} reconstructed row(s) refused')
        rows = _kept
    except Exception as _e:                                    # noqa: BLE001
        # A screening failure must not silently pass every row. Refuse the
        # batch instead: a backfill can be re-run, a frozen bad receipt
        # cannot be corrected.
        print(f'  ⚠ receipt_invariants unavailable ({_e}) — batch refused '
              f'rather than written unscreened')
        return 0
    if not rows:
        return 0
    # ══ 2026-10-28 · THE FUTURE GUARD WAS ON ONE SOURCE OF EIGHT ══
    # backfill_jerry_reads got the "game day or earlier only" rule on 10-22
    # (see its own block below for why: pick_side/pick_line/pick_label are
    # frozen by trigger, so a receipt written before the pick is final can
    # never be corrected). The other seven sources never got it.
    #
    # I proved it the hard way this morning: one run of this script wrote
    # 237 NFL prop_jerry receipts for games on 10-29, 11-01 and 11-02 --
    # frozen claims for unplayed games, from the one function that had no
    # guard. They had to be voided by hand afterwards.
    #
    # The guard belongs HERE, at the single chokepoint every source already
    # passes through, so a source added later cannot forget it. ET, not the
    # runner's clock: on a UTC runner `date.today()` is tomorrow for four to
    # five hours a night, which is exactly when the nightly jobs run.
    # ══ 2026-11-07 · AN UNBOUNDED DAILY RUN RE-READ EVERY SEASON ═════════
    # daily_card.yml says of this step: "A 7-day window keeps it cheap; the
    # historical sweep is a manual --since run." There was no --since, and
    # no window: every run reconstructed EVERY game ever, for all 7 sports,
    # 3x a day.
    #
    # Even with the dedupe above repaired, that is not free. _live_keys
    # pages public_receipts once per (sport, surface, game_date) group in
    # the payload, so a full-season MLB sharp_card payload alone issues
    # ~180 GETs -- per source, per sport, per run -- purely to re-confirm
    # rows written months ago and frozen since.
    #
    # Bounded here rather than in each of the 8 sources: same reason the
    # future guard sits here (feedback_guard_belongs_at_the_chokepoint).
    # The script's own default stays None = all history, so a manual
    # `--source X` sweep behaves exactly as before; only the scheduled run
    # passes --days.
    if _SINCE:
        _old = [r for r in rows
                if str(r.get('game_date') or '')[:10] < _SINCE]
        if _old:
            rows = [r for r in rows
                    if str(r.get('game_date') or '')[:10] >= _SINCE]
            print(f'  window: {len(_old)} receipt(s) for games before '
                  f'{_SINCE} skipped (use --days 0 to sweep all history)')
        if not rows:
            return 0
    _today = _et_today_str()
    _future = [r for r in rows if str(r.get('game_date') or '')[:10] > _today]
    if _future:
        rows = [r for r in rows
                if str(r.get('game_date') or '')[:10] <= _today]
        print(f'  held {len(_future)} receipt(s) for games after {_today} '
              f'— a frozen pick for an unplayed game cannot be corrected')
    if not rows:
        return 0
    if dry_run:
        return len(rows)
    # ══ 2026-10-28 · THE SECOND WRITER STILL CARRIED THE on_conflict= ══
    # 20261025a replaced the full UNIQUE CONSTRAINT on
    # (sport, surface, game_date, source_id) with a PARTIAL unique index, and
    # PostgREST's `on_conflict=` carries column names only -- Postgres cannot
    # infer a partial index as an arbiter without its predicate. Every POST
    # from this file has returned
    #     400 42P10 "there is no unique or exclusion constraint matching the
    #                ON CONFLICT specification"
    # since 10-25. public_receipt.capture() was fixed for this on 10-27; THIS
    # writer was not, and it is the one that owns reconstruction, so:
    #
    #   reads -> receipts, 10-26 and 10-27   NBA 13->0  NCAAF 2->0  MLB 2->0
    #
    # while NHL and NFL kept writing, because their pipelines publish through
    # capture(). One root cause, two writers, and only one of them patched.
    # The morning audit read as "NBA wrote no receipts" -- a surface problem.
    # It was a 400 nobody printed.
    #
    # Same remedy as capture(): first-write-wins in code. The partial index
    # stays as it is -- it is the correct data rule and the void+replacement
    # pairs depend on it.
    # ══ 2026-11-07 · THE DEDUPE WAS TESTING AGAINST A TUPLE ══════════════
    # a07631aa changed _live_keys to return TWO sets -- (source_id keys,
    # bet keys) -- so one wager recorded under two source_ids could be
    # caught. capture() was updated to unpack it. THIS caller was not:
    #
    #     live = _lk(rows)                      # a 2-TUPLE of sets
    #     ... (sport, surf, date, source_id) not in live
    #
    # `x not in (set_a, set_b)` asks whether the 4-tuple EQUALS one of the
    # two sets. It never does, so the test was True for every row and the
    # dedupe has been dead since 10-31. Every run POSTed every
    # reconstructed receipt, the batch INSERT hit 23505 on the first row
    # that already existed, and the per-row fallback below then wrote one
    # rejected INSERT per historical receipt:
    #
    #   2026-11-06 19:59 UTC - 23505 on public_receipts_live_source_uniq
    #   roughly every 80ms, continuously, for the length of the run
    #
    # Each rejected INSERT still writes a heap tuple and a WAL record and
    # leaves a dead tuple behind, so this was burning the project's disk
    # IO budget and autovacuum capacity on writes that could never land.
    # Andy got the depletion warning from Supabase on 11-07.
    #
    # Third instance of one root cause, two writers, only one patched --
    # the 42P10 note below and the future-date guard above are the other
    # two (feedback_fix_every_writer_to_the_table). The shared helper
    # changed shape and the unpack is the contract; a tuple used as a
    # membership target fails SILENTLY, which is why it ran six days.
    # ══ 2026-11-25 · THE SCREEN IS NOW SHARED, NOT COPIED ═══════════════
    # This block used to re-implement capture()'s screening, which is how
    # it kept a TWO-value unpack of a helper that returns four and stopped
    # deduping for six days (the note above). Both scheduled writers now
    # call ONE function, so the next shape change cannot leave one of them
    # behind (feedback_fix_every_writer_to_the_table).
    #
    # This writer is also the one that MADE the duplicates. It runs nightly
    # over a 14-day window and reconstructs rows from card blobs, so its
    # rows carry game_id=None and matchup=None -- and _bet_key used to
    # return None for a NULL game_id, so the wager-level check it added
    # here was dead on precisely the rows it writes. 46 wagers landed in
    # the table twice, 48 extra graded rows, every one of them this
    # writer's second copy under a composed source_id
    # ('ml:|San Diego Padres ML' beside 'ml:6da40e91...').
    from public_receipt import screen_for_write
    fresh, _st = screen_for_write(rows, label='backfill')
    if fresh is None:
        # The dedupe read failed. An empty set would read as "nothing exists"
        # and duplicate every receipt, so refuse instead.
        print('  ⚠ batch write skipped: could not read existing receipts')
        return 0
    # Print the denominator, always. A silent `return 0` reads identically
    # whether the dedupe worked or died again
    # (feedback_green_step_that_writes_nothing).
    print(f'  dedupe: {len(rows)} reconstructed, {len(rows) - len(fresh)} '
          f'already live ({_st["dup_bet"]} under another source_id, '
          f'{_st["void_blocked"]} voided, '
          f'{_st.get("void_identical", 0)} identical re-mint of a void, '
          f'{_st["in_batch"]} dup in batch), '
          f'{len(fresh)} to write')
    if not fresh:
        return 0
    r = requests.post(f'{SB}/rest/v1/public_receipts',
                      headers=H_WRITE, json=fresh, timeout=60)
    if r.status_code in (200, 201, 204):
        return len(fresh)
    if r.status_code == 409:
        # A batch INSERT is all-or-nothing, so one row that raced us kills the
        # rest. Fall back to per-row and keep the ones that are genuinely new.
        ok = 0
        for _one in fresh:
            r1 = requests.post(f'{SB}/rest/v1/public_receipts',
                               headers=H_WRITE, json=[_one], timeout=30)
            if r1.status_code in (200, 201, 204):
                ok += 1
            elif r1.status_code != 409:
                print(f'  ⚠ row write {r1.status_code}: {r1.text[:200]}')
        return ok
    print(f'  ⚠ batch write {r.status_code}: {r.text[:300]}')
    return 0


#: 2026-12-10 · THE VIEW THE APP ACTUALLY RENDERS FROM.
#:
#: prop_jerry_reads is a BOARD-WIDE LOOKUP TABLE, not a pick list. The
#: client proves it: app/index.tsx:9361 fetches this table into a
#: `jerryMap` keyed game_id|player_name|prop_type|direction and uses it
#: ONLY to decorate rows that came from v_<sport>_props_publishable --
#: the coverage pill, the L5/L10 chart, the why-bullets. The LIST of
#: props a user sees is the view. A read row with no view row is drawn
#: on no screen.
#:
#: generate_prop_jerry_synthesis.py:882 says so in as many words --
#: "Every prop still lands in prop_jerry_reads so downstream (grader,
#: refit override, sweat card) sees a uniform table" -- and :894 keeps
#: every prop precisely so the app always finds a chart. Those rows
#: exist to be LOOKED UP, not to be bet.
PUBLISHABLE_PROP_VIEW = {
    'MLB': 'v_mlb_props_publishable',
    'NFL': 'v_nfl_props_publishable',
    'NBA': 'v_nba_props_publishable',
    'NHL': 'v_nhl_props_publishable',
}


def _count_prop_reads(sport: str) -> int:
    """Rows in prop_jerry_reads for this sport, ALL history (-1 = unknown).

    Deliberately not windowed by --days: the question is whether the sport
    has a prop market at all, and a windowed count would answer "no" for
    MLB on a quiet Tuesday and silently disarm the gate below.
    """
    r = requests.get(
        f'{SB}/rest/v1/prop_jerry_reads?select=id&sport=eq.{sport}',
        headers={**H_READ, 'Prefer': 'count=exact', 'Range': '0-0'},
        timeout=60)
    if r.status_code not in (200, 206):
        print(f'  ! prop_jerry_reads count failed {r.status_code}; '
              f'treating as unknown so the view gate still applies')
        return -1
    total = (r.headers.get('content-range') or '').rsplit('/', 1)[-1]
    try:
        return int(total)
    except ValueError:
        return -1


def _publishable_prop_keys(sport: str) -> set:
    """(game_id, player, prop_type, direction) the app would put on screen.

    == WHY THE VIEW AND NOT A RE-IMPLEMENTATION ======================
    The gate is six accumulated WHERE rules (tier whitelist, the SKIP+BACK
    carve-out, the L5/L10 stat requirement, two prop-family bans) spread
    over twelve migrations. 20260924c warns in its own header that "a view
    replacement has already silently dropped a prior WHERE clause once"
    and reproduces every rule byte-for-byte for that reason. A Python copy
    would be a THIRD definition to keep in step, so this asks the view.

    == FAILS CLOSED ON ERROR, LOUDLY ================================
    `paged` returns silently on a non-200, so a 400 here would yield an
    empty key set and look exactly like "nothing is publishable" -- the
    gate would then drop the whole record without a word. That is the
    fallback-safe-select trap, so this reads the view itself and RAISES.
    An unmapped sport also raises rather than guessing a direction:
    guessing open re-creates the defect, guessing closed silently deletes
    a surface.
    """
    view = PUBLISHABLE_PROP_VIEW.get(sport)
    if not view:
        raise SystemExit(
            f"  ✗ no publishable view mapped for {sport}. Refusing to write "
            f"prop_jerry receipts: without the view there is no way to tell a "
            f"prop that reached a user from one that only sat on the board. "
            f"Add {sport} to PUBLISHABLE_PROP_VIEW (and build the view) first.")
    keys = set()
    offset, page = 0, 1000
    while True:
        url = (f'{SB}/rest/v1/{view}?select=game_id,game_date,player_name,'
               f'prop_type,direction&offset={offset}&limit={page}')
        r = requests.get(url, headers=H_READ, timeout=60)
        if r.status_code != 200:
            raise SystemExit(f"  ✗ {view} read failed {r.status_code}: "
                             f"{r.text[:300]}")
        rows = r.json()
        if not rows:
            break
        for row in rows:
            keys.add((str(row.get('game_id')), str(row.get('player_name')),
                      str(row.get('prop_type')), str(row.get('direction') or '').lower()))
        if len(rows) < page:
            break
        offset += page
    print(f'  publishable gate: {len(keys)} key(s) from {view}')
    return keys

# ─── Source: prop_jerry_reads ──────────────────────────────────────

def backfill_prop_jerry(sport: str, dry_run: bool = False) -> int:
    """A receipt per Prop Jerry read that the app would actually surface.

    Gated on v_<sport>_props_publishable -- see the block in the body. The
    line this replaced said "Every Prop Jerry synthesized read = a
    user-visible prop pick", which was the whole bug.
    """
    print(f'\n=== backfill_prop_jerry · {sport} ===')
    url = (f'{SB}/rest/v1/prop_jerry_reads?sport=eq.{sport}'
           f'&select=id,sport,game_id,game_date,player_name,prop_type,'
           f'direction,prop_line,conviction,book_odds,call_verdict,result,'
           f'resolved_at,generated_at&order=game_date.desc')
    batch = []
    written = 0
    scanned = 0
    # ══ 2026-12-10 · BOARD-ONLY PROPS ARE NOT THE RECORD ════════════
    #
    # Andy: "fix the backfill so board-only props stay out of the record."
    #
    # This loop used to write ONE RECEIPT PER ROW of a board-wide lookup
    # table, on the docstring's claim that "Every Prop Jerry synthesized
    # read = a user-visible prop pick." It is not. Measured 2026-12-10:
    # 82,787 prop_jerry receipts exist, of which 58,172 carry tier
    # COVERAGE and 3,329 SKIP -- 74% that the app's own publishable view
    # excludes by its tier whitelist. NBA (33,833 receipts) and NHL
    # (28,536) have NEVER had a single publishable row in their entire
    # history: NBA because Rule 3 needs signals._stat_last10 and it is
    # empty on 0 of 41,815 rows, NHL because every tier is COVERAGE or
    # SKIP. 62,369 receipts for two props boards that have never rendered.
    #
    # The cost was not cosmetic. Deduped on the play tuple the whole book
    # is -2.36% (n=13,181); split by whether a play ever reached a surface,
    # the PUBLISHED half is n=4,133 / -2.90% / 2SE 3.31 -- which does not
    # clear -- while 61% of the book's loss sits on plays no user saw.
    # A record that counts them is not our record.
    #
    # The rows are NOT deleted and must not be: the app needs them for the
    # chart on every card it draws. They simply stop becoming receipts.
    #
    # CAVEAT, stated because it bounds what this can claim: the view reads
    # the props table's CURRENT tier, and a prop that was LEAN on game day
    # can since have been demoted. So on HISTORY this gate is a lower
    # bound -- it can exclude a prop that really was on screen that night.
    # On the forward path it is exact, because the scheduled backfill runs
    # the same day the view is read. That asymmetry is unavoidable: tier
    # at publish was never captured (enrich_receipts_with_tier.py says so
    # in its own docstring), and tier-at-read-time agrees with the
    # back-stamped SKIP on 0 of 436 rows. A lower bound on a real record
    # beats an exact count of a board.
    # == 2026-12-12 . A SPORT WITH NO PROPS NEEDS NO CLASSIFIER ======
    #
    # The refusal in _publishable_prop_keys fails closed on an unmapped
    # sport. That is right when the sport HAS props and the view is
    # missing. It is wrong for NCAAF, NCAAB and UFC, which have never
    # produced a single prop read -- 0 rows each, all history, measured
    # 2026-12-12 -- and on whose boards props are banned by policy. The
    # gate was demanding a classifier for an empty set.
    #
    # The cost was not the red X. `raise SystemExit` is not an Exception,
    # so it blew straight through main()'s per-source try/except and
    # killed the SEVEN sources registered after this one. prop_jerry_reads
    # is simply first in SOURCES. Measured: 102 NCAAB game reads on
    # 12-11/12-12 carried zero game_read receipts while NBA and NHL
    # tracked theirs 1:1, and every daily_card run since 12-10 failed.
    #
    # Derived from the data rather than a sport list, because a hardcoded
    # sport list is exactly what left NBA and UFC at 0 receipts on
    # 2026-10-20. If NCAAB ever starts writing prop reads this refuses
    # loudly on its first one; if MLB ever loses its view it still
    # refuses, because MLB has rows. An unknown count (-1) also still
    # refuses.
    if not INCLUDE_BOARD_ONLY and sport not in PUBLISHABLE_PROP_VIEW:
        if _count_prop_reads(sport) == 0:
            print(f'  - {sport} has no prop reads in any season, so there '
                  f'is nothing to classify and no publishable view is '
                  f'needed. Skipping this source (not an error).')
            return 0

    _pub = None if INCLUDE_BOARD_ONLY else _publishable_prop_keys(sport)
    if INCLUDE_BOARD_ONLY:
        print('  ⚠ --include-board-only: writing a receipt for EVERY read '
              'row, publishable or not. Never use this for a record surface.')
    board_only = 0
    for row in paged(url):
        scanned += 1
        if _pub is not None:
            _k = (str(row.get('game_id')), str(row.get('player_name')),
                  str(row.get('prop_type')),
                  str(row.get('direction') or '').lower())
            if _k not in _pub:
                board_only += 1
                continue
        prop_line = row.get('prop_line')
        odds = row.get('book_odds')
        try:
            odds_int = int(odds) if odds is not None else None
        except (TypeError, ValueError):
            odds_int = None
        direction = (row.get('direction') or '').lower()
        # Pull tier from the source prop for a snapshot
        # (tier not in prop_jerry_reads itself)
        # We use call_verdict as a proxy — BACK/FADE/PASS.
        verdict = (row.get('call_verdict') or '').upper() or None
        # 2026-09-25: record the side we BACKED, not the prop's own side.
        # On a FADE we bet the opposite of the prop, but this wrote the prop's
        # direction regardless — so all 72 graded FADE prop receipts displayed
        # e.g. "Jose Quintana UNDER 10.5" while carrying the OVER's win/loss.
        # The receipt contradicted itself, and a user reading it saw the wrong
        # pick. grade_prop_jerry_reads already flips for FADE when grading
        # (flip_for_fade), so the RESULT was right and only the label was
        # wrong — which is the hardest version to notice.
        _backed = direction
        if verdict == 'FADE' and direction in ('over', 'under'):
            _backed = 'under' if direction == 'over' else 'over'
        pick_side = _backed.upper() if _backed in ('over', 'under') else None
        result = _norm_result_or_none(row.get('result'))
        # Normalize result
        if result:
            r_low = result.lower()
            if r_low in ('w', 'win'): result = 'WIN'
            elif r_low in ('l', 'loss'): result = 'LOSS'
            elif r_low in ('p', 'push'): result = 'PUSH'
            elif r_low in ('v', 'void'): result = 'VOID'
            else: result = result.upper()
        batch.append({
            'sport': sport,
            'game_id': row.get('game_id'),   # 2026-09-20: joinability
            'surface': 'prop_jerry',
            'market': 'prop',
            'game_date': row.get('game_date'),
            'published_at': row.get('generated_at'),
            'player_name': row.get('player_name'),
            'prop_type': row.get('prop_type'),
            'pick_side': pick_side,
            'pick_line': prop_line,
            'pick_odds': odds_int,
            'matchup': None,
            'pick_label': (
                f"{row.get('player_name','')} "
                f"{(_backed or direction).upper()} {prop_line} {row.get('prop_type','')}"
                f" @ {odds_int if odds_int else '?'}"
            ),
            'tier': None,           # prop_jerry_reads doesn't carry tier — reconstructable via mlb_pipeline_props if needed
            'conviction': row.get('conviction'),
            'result': result,
            'actual_value': None,
            'graded_at': row.get('resolved_at'),
            'source_table': 'prop_jerry_reads',
            'source_id': str(row.get('id')),
            # ══ 2026-10-04 · STAMP WHICH SIDE pick_side ACTUALLY IS ══
            # The 09-25 fix above changed pick_side from the PROP's direction
            # to the side we BACKED. Correct — but it left the receipt table
            # holding two conventions with nothing to tell them apart, and
            # rows are still reconstructed at different times under whichever
            # logic was current.
            #
            # Measured today on 64 FADE receipts that have a box-score final:
            # reading pick_side as the backed side agrees with the stored
            # result 34.4% of the time, and flipping it agrees 64.1%. NEITHER
            # rule is right, because the meaning varies row to row — which is
            # why settle_prop_receipts refuses all 123 fade-ambiguous receipts
            # rather than guess, and why it should keep refusing them.
            #
            # No rule can repair the existing rows. This stops MAKING them:
            # every receipt now records the convention it was written under, so
            # a reader never has to infer it. Anything without the stamp is
            # pre-10-04 and must stay unsettleable on a FADE.
            'audit': ({'call_verdict': verdict,
                       'side_convention': 'backed'} if verdict
                      else {'side_convention': 'backed'}),
        })
        if len(batch) >= 500:
            written += upsert_batch(batch, dry_run)
            batch = []
            print(f'  scanned={scanned}  written={written} ...')
    written += upsert_batch(batch, dry_run)
    if board_only:
        print(f'  board-only: {board_only} read row(s) skipped — no row in '
              f'the publishable view, so no user could see them')
    print(f'  scanned={scanned}  written={written}')
    return written


# ─── Source: jerry_reads (game side/total + POTD) ───────────────────

def _american(v):
    """American odds as an int, or None. Refuses the shapes that are not a
    price: an empty numeric column reads 0, and no real American price sits
    strictly between -100 and +100. A blank beats a wrong number here."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if -100 < f < 100:
        return None
    return int(round(f))



# ══ 2026-12-13 · B336 · WHICH GAMES ANDY HAS CLAIMED ══════════════════
# An owner-declared play and an engine game_read on the same game are two
# different answers to one question, both published. The owner's wins: he
# hand-curates daily, and the engine's read is often a stale line (USC
# +6.5 against reads at +4.5 and +5.5) or the other side outright (TEN
# +9.5 against "DET -9.5").
#
# GATED PER GAME, NOT PER (game, market). The first cut keyed on market so
# a total read would survive a side bet -- but Andy's own voids on 12-13
# settled it the other way: of the 11 he told me to void, 4 were MONEYLINE
# reads on games he bet the SPREAD (CLE ML, KC ML, Texas St. ML) and 2
# were TOTALS (Under 131.5, Under 145.5). His rule is "if I declared the
# game, the engine's reads on it go."
#
# Keying on market would also have been broken on arrival: football names
# the spread market `rl` in jerry_reads and `spread` in public_receipts,
# so the pair never matched and the NFL gate skipped 0 of 4 while NCAAB
# skipped 9. Per-game needs no market vocabulary at all.
# [[feedback_football_and_the_rest_name_columns_differently]]
#
# Pages to exhaustion in a defined order rather than taking a limit -- a
# capped unordered scan is what hid B333, and here a truncated read would
# silently stop gating the oldest or newest games depending on page order.
#
# FAILS OPEN. If this read errors the engine writes its reads as before: a
# missing gate costs a manual void, while a gate that throws would stop
# the whole receipt backfill for every sport.
def _owner_claimed_games(sport: str) -> set:
    """{game_id} Andy declared himself, for this sport, any date."""
    out, off = set(), 0
    while True:
        try:
            rows = requests.get(
                f'{SB}/rest/v1/public_receipts', headers=H_READ, timeout=60,
                params={'select': 'id,game_id,audit',
                        'sport': f'eq.{sport}',
                        'surface': 'eq.sweat_card',
                        'audit': 'not.is.null',
                        'order': 'id.asc',
                        'limit': '1000', 'offset': str(off)}).json()
        except Exception as e:                              # noqa: BLE001
            print(f'  WARN: owner-claim read failed ({str(e)[:60]}) -- '
                  f'engine reads NOT gated this run')
            return set()
        if not isinstance(rows, list):
            print(f'  WARN: owner-claim read returned {str(rows)[:80]} -- '
                  f'engine reads NOT gated this run')
            return set()
        for r in rows:
            a = r.get('audit')
            if isinstance(a, dict) and a.get('declared_by') == 'Andy':
                gid = str(r.get('game_id') or '')
                if gid and gid != 'None':
                    out.add(gid)
        if len(rows) < 1000:
            break
        off += 1000
    if out:
        print(f'  B336: {len(out)} game(s) claimed by Andy in {sport} -- '
              f'engine reads on those will be skipped')
    return out


def backfill_jerry_reads(sport: str, dry_run: bool = False) -> int:
    print(f'\n=== backfill_jerry_reads · {sport} ===')
    # ══ 2026-11-17 · THE REFUSED UPSERT LEFT A LIE IN THE RECORD ══
    # The upsert key below is (sport, surface, game_date, source_id) and
    # source_id is the READ's id, which does NOT change when the read's
    # call changes. pick_side/pick_line/pick_label are frozen by the
    # trigger in 20260918b, so when a read is regenerated with a different
    # call this function tries to UPDATE a frozen row, is SILENTLY REFUSED
    # (PATCH returns 200, nothing changes), and the receipt keeps the pick
    # as it stood on the first pass.
    #
    # The 10-22 "game day or earlier" fix killed the 121 future-dated ones
    # and left same-day regeneration as the exposure. Measured 2026-11-17
    # over the 873 live game_read receipts since 11-01: 165 state a
    # different bet than the read they cite, and on those rows the record
    # reads 95W-65L where the reads call for 84W-66L -- ELEVEN WINS of
    # inflation, including 'Under 155.5 WIN' against a read of
    # 'Over 134.5 Loss' on the same game.
    #
    # Repairing an UNGRADED one changes no published number and stops a
    # wrong row ever grading, so it happens here, automatically, every run.
    # Repairing a GRADED one moves a published record, so it stays a
    # decision: `receipt_divergence.py` reports it with the delta and only
    # acts under --apply ([[feedback_grade_the_side_we_published]]).
    if not dry_run:
        try:
            import receipt_divergence as _rdv
            _rdv.repair_ungraded(sport)
        except Exception as _e:                              # noqa: BLE001
            print(f'  divergence pre-pass unavailable: {_e}')
    # Get is_potd if column exists; fallback to null
    # 2026-10-04: price_american and the snapshot matchup were NOT selected,
    # so every game_read receipt was written with pick_odds and matchup NULL
    # — 895 of 895 since 09-01. Without a price a receipt can say whether the
    # pick won but not what it returned, and without a matchup it cannot even
    # be joined to a result (NFL game ids live in a different ID space). Both
    # were sitting one column away in the source row the whole time.
    url = (f'{SB}/rest/v1/jerry_reads?sport=eq.{sport}'
           f'&select=id,sport,game_id,game_date,call_market,call_side,'
           f'call_line,call_text,conviction,result,generated_at,resolved_at,'
           f'price_american,priced_at,matchup:input_snapshot->>matchup,'
           # ══ 2026-12-17 · A FLOOR READ IS NOT A PICK ══════════════════
           # The skip below tests ONLY call_market == 'pass'. UFC's
           # synthesis now publishes the win-probability model's side on a
           # PASS verdict so the app is never blank -- 113 of 153 UFC reads
           # were blank -- and that direction grades 50.0% on n=70, a coin
           # flip. Without this column those 113 would start cutting
           # receipts and put a coin flip into the public record.
           f'floor_read:input_snapshot->>_floor_read,'
           # ══ THE TIER THE GATE USED, FROM THE FROZEN SNAPSHOT ══
           # B179. `tier` below was hardcoded None, so all 327 graded
           # game_read spread receipts carried no tier -- and tier is
           # the gate deciding what reaches users. B178 could only be
           # measured by joining the MUTABLE primary_play, which a
           # post-game re-score would silently corrupt.
           # input_snapshot is written at read time and never
           # changes, so its primary_play.tier is what the gate
           # actually applied. Present on 410 of 456 sampled reads
           # with the full range (STRONG 127, LEAN 135, COVERAGE 97,
           # PASS 33, PRIME 18) -- the discriminator now lives on the
           # row that gets graded.
           f'snap_tier:input_snapshot->primary_play->>tier'
           f'&order=game_date.desc')
    batch = []
    written = 0
    scanned = 0
    skipped_no_call = 0
    skipped_future = 0
    skipped_owner = 0
    owner_claimed = _owner_claimed_games(sport)
    for row in paged(url):
        scanned += 1
        # ══ 2026-12-13 · B336 · THE OWNER'S CARD OUTRANKS THE ENGINE ═══
        # Andy: "make sure game reads match" -> "fix b336 so i dont have
        # to void these every day."
        # On 12-13 his 9 declared plays had 11 engine game_reads sitting on
        # the SAME games, two of them on the OPPOSITE SIDE (TEN +9.5 vs a
        # read of "DET -9.5"), the rest stale lines or a different market.
        # He had to void all 11 by hand, and it recurs every day he
        # curates, which is daily.
        #
        # Per GAME, every market -- see _owner_claimed_games above for
        # why his own voids ruled out the per-market reading.
        _ogid = str(row.get('game_id') or '')
        if _ogid and _ogid in owner_claimed:
            skipped_owner += 1
            continue
        result = _norm_result_or_none(row.get('result'))
        if result:
            r_low = str(result).lower()
            if r_low in ('w', 'win'): result = 'WIN'
            elif r_low in ('l', 'loss'): result = 'LOSS'
            elif r_low in ('p', 'push'): result = 'PUSH'
            elif r_low in ('v', 'void'): result = 'VOID'
            else: result = str(result).upper()
        try:
            odds_int = _american(row.get('price_american'))
            line_val = float(row.get('call_line')) if row.get('call_line') is not None else None
        except (TypeError, ValueError):
            line_val = None
        market = row.get('call_market') or ''
        # 'pass' verdict = Jerry decided to pass — skip as receipt (was not a pick)
        if market == 'pass':
            continue
        # A floor read HAS a market and a side on purpose -- it is the
        # engine's take, shown so the surface is never blank -- but it is
        # explicitly not a bet. See the select above.
        if str(row.get('floor_read') or '').lower() in ('true', 't', '1'):
            continue
        # ══ 2026-10-07 · NO CALL YET IS NOT A PICK ══
        # This used to write `market or 'game'` — a literal placeholder for a
        # read whose call_market was still empty. public_receipts is SET-ONCE
        # (trg_freeze_receipt_identity: NULL -> value allowed, value -> value
        # blocked), so that placeholder became PERMANENT, and so did the
        # conviction 0 written alongside it.
        #
        # Result: 80 receipts stuck at market='game', 78 with no pick_label at
        # all, 56 of them graded — NCAAF 56, NHL 22, MLB 2, back to 08-10.
        # The NHL ones are the visible case: the receipt reads
        #     market='game'  pick_label=NULL  pick_side=NULL  conviction=0
        # while the jerry_reads row it cites now says
        #     call_market='ml'  call_side='HOME'
        #     call_text='Ottawa Senators ML'  conviction=54
        # The read filled in days later; the receipt could never catch up.
        #
        # A read with no call_market is a read, not a pick. Skipping it means
        # the receipt gets created on the pass that finds a real call, with
        # every field correct the first and only time it is writable. Same
        # lesson as 'pending' being mapped to NULL in norm_result: a non-null
        # sentinel for "not yet" is permanent damage in a set-once table.
        if not market:
            skipped_no_call += 1
            continue
        # ══ 2026-10-22 · NEVER FREEZE A CLAIM FOR A GAME THAT HAS NOT
        #                 REACHED ITS OWN DATE ══
        # Andy: "The record should grade the Chicago -1.5". It would not, and
        # this is why.
        #
        # public_receipts.pick_side / pick_line / pick_label are FULLY FROZEN
        # by the trigger in 20260918b - it restores OLD on every update, so a
        # PATCH returns 200 and changes nothing. That freeze is the integrity
        # guarantee and is correct: a receipt you can rewrite is not a
        # receipt.
        #
        # This loop had no date window, so it reconstructed receipts for
        # games days in the future. The upsert key is (sport, surface,
        # game_date, source_id) and source_id is the READ's id, which does
        # not change when the pick does - so a later run tries to UPDATE the
        # frozen row and is silently refused. The receipt keeps the pick as
        # it stood days ago.
        #
        # Measured across all 156 game_read receipts whose side disagrees
        # with their read:
        #     published BEFORE the read was (re)generated   126 of 156
        #     published 2+ days before the game             121 of 156
        #     lead time                        median 6 days, max 12
        #
        # Tonight's Bears receipt was frozen on 10-13 as 'NE +2.5' at
        # conviction 40; the read was regenerated 10-19 as 'CHI -1.5' at 58.
        # 148 of the 156 are already graded and permanently uncorrectable.
        #
        # So: game day or earlier only. FUTURE dates are skipped, which kills
        # the 121 and leaves only same-day regeneration as exposure. Game day
        # is chosen over "past games only" deliberately - today's pending
        # picks stay visible on the Receipts surface, and by game day the
        # pick is locked (NFL) or generated same-day (everything else).
        #
        # The "we called it early" evidence is NOT lost: it lives in
        # jerry_reads.generated_at, which this very row is read from.
        _gd = str(row.get('game_date') or '')[:10]
        if _gd and _gd > _et_today_str():
            skipped_future += 1
            continue
        batch.append({
            'sport': sport,
            'game_id': row.get('game_id'),   # 2026-09-20: joinability
            'surface': 'game_read',       # POTD promotion handled separately
            'market': market,
            'game_date': row.get('game_date'),
            'published_at': row.get('generated_at'),
            'player_name': None,
            'prop_type': None,
            'pick_side': (row.get('call_side') or '').upper() or None,
            'pick_line': line_val,
            'pick_odds': odds_int,
            'matchup': (str(row['matchup'])
                        if row.get('matchup') and '@' in str(row['matchup'])
                        else None),
            'pick_label': row.get('call_text'),
            'tier': ((str(row.get('snap_tier')).upper()
                      if row.get('snap_tier') else None) or None),
            'conviction': row.get('conviction'),
            'result': result,
            'actual_value': None,
            'graded_at': row.get('resolved_at'),
            'source_table': 'jerry_reads',
            'source_id': str(row.get('id')),
            'audit': None,
        })
        if len(batch) >= 500:
            written += upsert_batch(batch, dry_run)
            batch = []
            print(f'  scanned={scanned}  written={written} ...')
    written += upsert_batch(batch, dry_run)
    print(f'  scanned={scanned}  written={written}'
          + (f'  skipped_no_call={skipped_no_call}'
             if skipped_no_call else '')
          + (f'  skipped_future={skipped_future} (pick not final yet — a '
             f'frozen receipt for a future game cannot be corrected when the '
             f'pick changes)' if skipped_future else '')
          + (f'  skipped_owner={skipped_owner} (B336: Andy declared that '
             f'game himself)' if skipped_owner else ''))
    return written


# ─── Source: ledger_snapshots (parlays) ────────────────────────────

def backfill_ledger(sport: str, dry_run: bool = False) -> int:
    print(f'\n=== backfill_ledger_snapshots · {sport} ===')
    # 2026-09-20: was `sport=eq.{sport}` selecting `sport,combo_type,
    # total_odds` — none of those columns exist on ledger_snapshots. The
    # real names are sport_scope / kind / combined_odds. Every call
    # returned 42703 and the function reported "scanned=0 written=0",
    # which reads exactly like "no ledger rows to backfill".
    #
    # Consequence: the Ledger has NEVER had a single receipt written, for
    # any sport, since public_receipts shipped. The one surface Andy
    # flagged as underperforming is the one with no evidence trail at all.
    #
    # sport_scope holds values like 'MLB' / 'MULTI', so an exact match on
    # the sport is right for single-sport rows; MULTI rows are handled by
    # the daily_degen path.
    # ══ 2026-10-07 · THE LEDGER WENT CROSS-SPORT AND THIS DID NOT ══
    # Filtering `sport_scope=eq.{sport}` captured only single-sport parlays.
    # Measured today, ledger_snapshots holds
    #     MLB 231 · MULTI 17 · NCAAF 1 · NFL 1
    # and SINCE 2026-09-28 it is MULTI 16 / MLB 1 — the Ledger started
    # pairing legs across sports (the shipped Chalk Duo is a Yankees ML with
    # an Avalanche ML). So every parlay for the last ten days was invisible
    # to this backfill.
    #
    # What Andy saw: the app's October Ledger card reads "1-0 +1.15u" — the
    # single MLB-scoped row from 10-03 — while ledger_snapshots has October
    # at 9-4 +8.21u. Yesterday alone was two parlays, both WON (+1.64,
    # +1.61), and the card showed no record at all.
    #
    # Capture every scope and let the row's own sport_scope be the receipt's
    # sport ('MULTI' for cross-sport). The upsert is ignore-duplicates on
    # (sport, surface, game_date, source_id) and source_id is the snapshot
    # id, so re-running across sports cannot double-write.
    url = (f'{SB}/rest/v1/ledger_snapshots?'
           f'select=id,sport_scope,game_date,kind,legs,legs_hit,result,'
           f'snapshotted_at,graded_at,combined_odds,unit_pnl'
           f'&order=game_date.desc')
    batch = []
    written = 0
    scanned = 0
    for row in paged(url):
        scanned += 1
        result = _norm_result_or_none(row.get('result'))
        if result:
            r_low = str(result).lower()
            if r_low in ('w', 'win'): result = 'WIN'
            elif r_low in ('l', 'loss'): result = 'LOSS'
            elif r_low in ('p', 'push'): result = 'PUSH'
            else: result = str(result).upper()
        legs = row.get('legs') or []
        leg_count = len(legs) if isinstance(legs, list) else None
        odds = row.get('combined_odds')
        try:
            odds_int = int(odds) if odds is not None else None
        except (TypeError, ValueError):
            odds_int = None
        kind = row.get('kind') or 'parlay'
        hit = row.get('legs_hit')
        batch.append({
            'sport': str(row.get('sport_scope') or sport).upper(),
            'surface': 'ledger',
            'market': kind,
            'game_date': row.get('game_date'),
            'published_at': row.get('snapshotted_at'),
            'player_name': None,
            'prop_type': None,
            'pick_side': None,
            'pick_line': None,
            'pick_odds': odds_int,
            'matchup': None,
            'pick_label': (f"{kind} ({leg_count or '?'} legs"
                           + (f", {hit} hit)" if hit is not None else ')')),
            'tier': None,
            'conviction': None,
            'result': result,
            'actual_value': None,
            'graded_at': row.get('graded_at'),
            'source_table': 'ledger_snapshots',
            'source_id': str(row.get('id')),
            # Keep the legs themselves — a parlay receipt without its legs
            # cannot be audited, and unit_pnl is the only place the actual
            # P&L of that ticket survives.
            'audit': {'legs': legs, 'legs_hit': hit,
                      'unit_pnl': row.get('unit_pnl')} if legs else None,
        })
        if len(batch) >= 500:
            written += upsert_batch(batch, dry_run)
            batch = []
            print(f'  scanned={scanned}  written={written} ...')
    written += upsert_batch(batch, dry_run)
    print(f'  scanned={scanned}  written={written}')
    return written


# ─── Source: daily_degen ───────────────────────────────────────────

def _degen_combined_odds(legs):
    """American odds for the whole parlay, multiplied out of its legs.

    ══ 2026-10-07 · pick_odds WAS HARDCODED None ON EVERY DEGEN RECEIPT ══
    All 156 of them. So the surface could only ever be judged on hit rate,
    and 25-119 (17.4%) reads like a disaster until you price it: a 4-leg
    parlay is SUPPOSED to lose most of the time. I called it "losing at a
    rate that isn't variance" with no price attached, which is the exact
    mistake this repo has a rule about.

    Priced from the legs it already stores, the truth is split:

        3 legs   16-29   35.6%   median +216   need 31.6%   ROI  +9.5%
        4 legs   11-96   10.3%   median +719   need 12.2%   ROI -33.7%

    Leg prices live under three keys depending on vintage. Preference is
    _real_odds > odds > odds_suggestion — most actually-observed first.

    ZERO IS NOT A PRICE. One leg stored 0, and American 0 sends the decimal
    conversion through 100/0. Treat it as missing and fall through, or a
    single bad leg takes the whole parlay with it.
    """
    if not isinstance(legs, list) or not legs:
        return None
    dec = 1.0
    for leg in legs:
        if not isinstance(leg, dict):
            return None
        price = None
        # ══ 2026-10-16 · `_real_odds` IS A BOOLEAN FLAG, NOT A PRICE ══
        # It was first in this preference list, and bool is a subclass of int,
        # so float(True) returns 1.0 WITHOUT raising. Every leg carrying
        # "_real_odds": true therefore priced at American +1 -> decimal 1.01,
        # and the whole parlay collapsed toward even money. Measured on the
        # five receipts that had a stored price, all of them understated:
        #     2026-10-16 stored +254  real +723
        #     2026-10-12 stored +216  real +490
        #     2026-10-08 stored +206  real +477
        #     2026-10-10 stored +421  real +482
        #     2026-10-13 stored +545  real +454
        # That single bug produced three different answers to "is degen
        # profitable" depending on which field each analysis happened to read.
        # Priced correctly from `odds`, the surface is +31.0% ROI on 96 graded
        # tickets, not the 17.4%-and-losing it appeared to be.
        #
        # `_real_odds` stays out of this list entirely: it marks whether `odds`
        # was actually observed rather than suggested, which is metadata about
        # the price and never the price itself.
        for key in ('odds', 'odds_suggestion'):
            v = leg.get(key)
            if isinstance(v, bool):
                continue          # a flag is not a price
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            if v != 0:
                price = v
                break
        if price is None:
            return None          # an unpriced leg makes the parlay unpriceable
        dec *= 1 + (price / 100.0 if price > 0 else 100.0 / abs(price))
    if dec <= 1:
        return None
    return int(round((dec - 1) * 100)) if dec >= 2 else int(round(-100 / (dec - 1)))


def backfill_daily_degen(dry_run: bool = False) -> int:
    print(f'\n=== backfill_daily_degen (multi-sport blended) ===')
    url = (f'{SB}/rest/v1/daily_degen?select=game_date,legs,result,'
           f'avg_conviction,created_at&order=game_date.desc')
    batch = []
    written = 0
    scanned = 0
    for row in paged(url):
        scanned += 1
        result = _norm_result_or_none(row.get('result'))
        if result:
            r_low = str(result).lower()
            if r_low in ('w', 'win'): result = 'WIN'
            elif r_low in ('l', 'loss'): result = 'LOSS'
            elif r_low in ('p', 'push'): result = 'PUSH'
            else: result = str(result).upper()
        legs = row.get('legs') or []
        # Daily degen is cross-sport — use MULTI sport code
        batch.append({
            'sport': 'MULTI',
            'surface': 'daily_degen',
            'market': 'parlay',
            'game_date': row.get('game_date'),
            'published_at': row.get('created_at'),
            'player_name': None,
            'prop_type': None,
            'pick_side': None,
            'pick_line': None,
            'pick_odds': _degen_combined_odds(legs),
            'matchup': None,
            'pick_label': f'daily_degen ({len(legs) if isinstance(legs,list) else "?"} legs)',
            'tier': None,
            'conviction': row.get('avg_conviction'),
            'result': result,
            'actual_value': None,
            'graded_at': None,
            'source_table': 'daily_degen',
            'source_id': row.get('game_date'),   # one row per date
            'audit': {'legs': legs} if legs else None,
        })
        if len(batch) >= 500:
            written += upsert_batch(batch, dry_run)
            batch = []
    written += upsert_batch(batch, dry_run)
    print(f'  scanned={scanned}  written={written}')
    return written


# ─── Source: jerry_cache sharp_card_* ──────────────────────────────

def backfill_sharp_card(dry_run: bool = False) -> int:
    """The Sharp (Steam Room slate) — 0 receipts before 2026-09-20.

    This is the surface whose record gets quoted publicly, and it had no
    evidence trail at all. jerry_cache keeps the published payload per
    day, so the history IS recoverable: 18 days / 410 picks back to
    2026-09-03.

    Stamped 'reconstructed' like every other backfill — it is rebuilt
    after the fact. generate_sharp_card now writes 'live' receipts at
    publish, and first-write-wins means this can never overwrite one.
    Shares the row adapter with the live path so the two produce
    identical shapes.
    """
    from public_receipt import sharp_card_rows
    rows = []
    # paged() yields individual rows, not pages.
    for c in paged(f'{SB}/rest/v1/jerry_cache?select=cache_key,data'
                   f'&cache_key=like.sharp_card_%'):
        key = str(c.get('cache_key') or '')
        game_date = key.replace('sharp_card_', '').strip()
        if len(game_date) != 10:
            continue
        items = ((c.get('data') or {}).get('items')) or []
        rows.extend(sharp_card_rows(items, game_date))
    # Multi-sport surface: rows already carry their own per-item sport.
    n = upsert_batch(rows, dry_run)
    print(f'  sharp_card: {n}/{len(rows)} receipts from jerry_cache')
    return n


# ─── Source: jerry_cache sweat_card_* ──────────────────────────────

def backfill_sweat_card(dry_run: bool = False) -> int:
    """The Sweat Card (dashboard top-8 + football) — 0 receipts before now.

    141 cached days / 876 picks reaching back to 2026-05-22, which is
    further than most live tables survive: mlb_game_context retains only
    195 rows. The published card payload is the best record of what users
    actually saw in June/July/August.

    Stamped 'reconstructed'. generate_sweat_card writes 'live' at publish
    from here on, and first-write-wins means this never overwrites one.
    """
    from public_receipt import sweat_card_rows
    rows = []
    for c in paged(f'{SB}/rest/v1/jerry_cache?select=cache_key,data'
                   f'&cache_key=like.sweat_card_%'):
        game_date = str(c.get('cache_key') or '').replace('sweat_card_', '').strip()
        if len(game_date) != 10:
            continue
        rows.extend(sweat_card_rows(c.get('data') or {}, game_date))
    n = upsert_batch(rows, dry_run)
    print(f'  sweat_card: {n}/{len(rows)} receipts from jerry_cache')
    return n


# ─── Source: daily_best_bet_history (POTD) ─────────────────────────

#: A POTD result that is still open. 'Pending' is the trap: it is what
#: apply_owner_card_to_blob writes for an undecided pick, and it is TRUTHY,
#: so `if r.get('result')` waved it straight through on the first attempt
#: at this gate and re-froze 2026-12-13 with the engine's pick. Measured
#: on daily_best_bet_history: Win 103, Loss 86, no-pick 23, Push 4,
#: Void 3, Pending 1. 'no-pick' is a SETTLED outcome -- a declared rest
#: day -- and keeps its receipt, as it had on 12-03 and 12-04.
# 2026-12-13: this gate now lives in public_receipt alongside potd_rows,
# because jerry_anchor_potd's LIVE capture goes through potd_rows and never
# touched this module — so gating only here left the engine free to freeze an
# ungraded POTD at 05:30Z and block Andy's own pick for the rest of the day.
# Imported rather than re-declared: two copies of a predicate is how the two
# writers diverged in the first place.
from public_receipt import POTD_OPEN_RESULTS, potd_is_graded  # noqa: F401


def backfill_potd(dry_run: bool = False) -> int:
    """Pick of the Day — 132 rows back to 2026-04-10, already graded
    (70-52-4). The deepest graded record we hold anywhere."""
    from public_receipt import potd_rows
    recs = list(paged(f'{SB}/rest/v1/daily_best_bet_history?select=*'))
    # ══ 2026-12-13 · AN UNGRADED POTD IS STILL CHANGEABLE ═══════════
    # A receipt is frozen on first write (screen_for_write is
    # first-write-wins and pick_label cannot be PATCHed), but the POTD is
    # hand-curated DURING the day: on 12-12 the engine wrote "No Play
    # (discipline pass)" at 04:25 and Andy set Boston University -4.5 at
    # 17:49, so the record kept the engine's no-play over a pick that WON
    # and no later run could correct it.
    #
    # The existing future-date guard does not cover this, because the
    # owner sets TODAY's pick, and today is not "after today". Gating on
    # the result instead of the date closes it at the right boundary: a
    # graded POTD can no longer change, an ungraded one can. Every POTD
    # receipt that existed before this gate carried a result, so nothing
    # is lost -- and the headline record reads
    # daily_best_bet_history directly, so it never depended on these rows.
    _ungraded = [r for r in recs if not potd_is_graded(r)]
    recs = [r for r in recs if potd_is_graded(r)]
    if _ungraded:
        print(f'  holding {len(_ungraded)} ungraded POTD '
              f'({", ".join(str(r.get("bet_date")) for r in _ungraded[:4])}'
              f'): the pick can still be re-curated and a receipt cannot')
    rows = potd_rows(recs)
    n = upsert_batch(rows, dry_run)
    print(f'  potd: {n}/{len(rows)} receipts from daily_best_bet_history')
    return n


# ─── Source: daily_dawg (Dawg of the Day) ──────────────────────────

def backfill_dawg(dry_run: bool = False) -> int:
    """Dawg of the Day — 123 rows back to 2026-04-22, already graded."""
    from public_receipt import dawg_rows
    recs = list(paged(f'{SB}/rest/v1/daily_dawg?select=*'))
    rows = dawg_rows(recs)
    n = upsert_batch(rows, dry_run)
    print(f'  dawg: {n}/{len(rows)} receipts from daily_dawg')
    return n


# ─── Main ─────────────────────────────────────────────────────────

SOURCES = {
    'prop_jerry_reads': lambda sport, dry: backfill_prop_jerry(sport, dry),
    'jerry_reads':      lambda sport, dry: backfill_jerry_reads(sport, dry),
    'ledger_snapshots': lambda sport, dry: backfill_ledger(sport, dry),
    'daily_degen':      lambda sport, dry: backfill_daily_degen(dry),
    'sharp_card':       lambda sport, dry: backfill_sharp_card(dry),
    'sweat_card':       lambda sport, dry: backfill_sweat_card(dry),
    'potd':             lambda sport, dry: backfill_potd(dry),
    'dawg':             lambda sport, dry: backfill_dawg(dry),
}

# ══ 2026-12-13 · FIVE OF THESE EIGHT IGNORE `sport` ═════════════════
# Read the lambdas: daily_degen, sharp_card, sweat_card, potd and dawg
# never pass `sport` through -- those surfaces are cross-sport by
# construction. The scheduled step loops seven sports, so each of the
# five did the SAME work seven times, and each one calls
# screen_for_write, which reads the whole existing-receipt window to
# dedupe. That is 35 full-window reads a run where 5 would do.
#
# It also explains a confusing shape in the data: a POTD or Sweat Card
# receipt is written during whichever sport's iteration happens to reach
# it first, so its presence says nothing about the sport in the loop.
# Before 2026-12-12 the UFC/NCAAB/NCAAF iterations died on the first
# source, which is why those three sports still had potd and sweat_card
# receipts while having no game_read ones.
#
# Declared here rather than in the workflow so the knowledge lives with
# the lambdas it describes -- a hardcoded list in YAML is what left NBA
# and UFC at 0 receipts on 2026-10-20.
SPORT_AGNOSTIC_SOURCES = frozenset({
    'daily_degen', 'sharp_card', 'sweat_card', 'potd', 'dawg',
})


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport', default='MLB', choices=['MLB', 'NFL', 'NCAAF', 'NBA', 'NHL', 'NCAAB', 'UFC'])
    p.add_argument('--source', choices=list(SOURCES.keys()) + ['all'], default='all')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--no-globals', action='store_true',
                   help='skip the five cross-sport sources '
                        '(daily_degen, sharp_card, sweat_card, potd, dawg). '
                        'Use inside a per-sport loop; pair with one '
                        '--globals-only call so they still run once.')
    p.add_argument('--globals-only', action='store_true',
                   help='run ONLY the five cross-sport sources. --sport is '
                        'then irrelevant to what gets written.')
    p.add_argument('--include-board-only', action='store_true',
                   help='write a prop_jerry receipt for every read row, '
                        'including props the publishable view excludes. '
                        'Diagnostic only — it re-creates the defect that '
                        'put 61%% of the book\'s loss on unseen plays.')
    p.add_argument('--days', type=int, default=0,
                   help='only reconstruct games in the last N days '
                        '(0 = all history, the default; the scheduled run '
                        'passes a small N to keep the daily pass cheap)')
    p.add_argument('--since', default=None,
                   help="only reconstruct games on/after this YYYY-MM-DD; "
                        "overrides --days")
    args = p.parse_args()

    global _SINCE, INCLUDE_BOARD_ONLY
    INCLUDE_BOARD_ONLY = args.include_board_only
    if args.since:
        _SINCE = args.since[:10]
    elif args.days and args.days > 0:
        import datetime as _dt
        _SINCE = (_dt.date.fromisoformat(_et_today_str())
                  - _dt.timedelta(days=args.days)).isoformat()
    print(f'  window: {_SINCE or "ALL HISTORY"}')

    print(f'=== backfill_public_receipts · sport={args.sport} · source={args.source} '
          f'{"(DRY)" if args.dry_run else "(APPLY)"} · {datetime.now().isoformat()} ===')

    # == 2026-12-12 . ONE SOURCE MUST NOT COST THE OTHER SEVEN =======
    #
    # This loop caught `Exception`, and `raise SystemExit` -- which three
    # of these sources use for their fail-closed refusals -- derives from
    # BaseException, not Exception. So a refusal in the FIRST source
    # (prop_jerry_reads) terminated the process and the remaining seven
    # never ran. For NCAAF, NCAAB and UFC that silently cost every
    # game_read and ledger receipt from 2026-12-10 on.
    #
    # Catching SystemExit here alone would be worse: the process would
    # exit 0 and run_step.sh would record a green step over a source that
    # never ran -- the `|| echo` defect that script exists to kill. So
    # the failures are collected, every source still runs, and the exit
    # code is nonzero at the end if any of them failed.
    if args.no_globals and args.globals_only:
        raise SystemExit('  ✗ --no-globals and --globals-only are '
                         'contradictory; pick one')

    failed = []
    if args.source == 'all':
        for name, fn in SOURCES.items():
            if args.no_globals and name in SPORT_AGNOSTIC_SOURCES:
                continue
            if args.globals_only and name not in SPORT_AGNOSTIC_SOURCES:
                continue
            try:
                fn(args.sport, args.dry_run)
            except (Exception, SystemExit) as e:
                print(f'  ✗ {name} failed: {e}')
                failed.append(name)
    else:
        SOURCES[args.source](args.sport, args.dry_run)

    print(f'\n=== done · {datetime.now().isoformat()} ===')
    if failed:
        print(f'  ✗ {len(failed)} of {len(SOURCES)} source(s) failed for '
              f'{args.sport}: {", ".join(failed)}')
        raise SystemExit(1)


if __name__ == '__main__':
    main()
