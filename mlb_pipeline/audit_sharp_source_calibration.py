"""Sharp-source rolling calibration audit (2026-08-20).

Per project_per_source_tracker_moat_818: rolling per-source (FR/CZ/OC) +
agreement-bucket hit rates are the moat. This script grades every graded
game against each source's sharp-side call, aggregates hit rates over
7d/30d/lifetime windows per (sport, source, market), and writes to
sharp_source_calibration + sharp_agreement_calibration.

Runs nightly after resolve_game_results.py so finals are graded when we
audit. App reads these tables in "The Split" tab to show:
  - Per-source rolling hit rate track record (FR 47%, CZ 52%, OC 44% 7d)
  - Agreement-bucket badge ("3/3 AGREE hits 45%" vs "DISSENT_OC hits 60%")

CLI:
  python audit_sharp_source_calibration.py                # all sports
  python audit_sharp_source_calibration.py --sport MLB
  python audit_sharp_source_calibration.py --dry-run
"""
from __future__ import annotations
import argparse, os, re, sys, json
import urllib.parse
from collections import defaultdict, Counter
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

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
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

BREAKEVEN = 52.4  # -110 juice

WINDOWS = [
    ('7d', 7),
    ('30d', 30),
    ('lifetime', 365),
]

SPORT_TABLES = {
    'MLB':   ('mlb_game_results',   'mlb_game_context'),
    'NFL':   ('nfl_game_results',   'nfl_game_context'),
    'NCAAF': ('ncaaf_game_results', 'ncaaf_game_context'),
    'NHL':   ('nhl_game_results',   'nhl_game_context'),
    'NBA':   ('nba_game_results',   'nba_game_context'),
}


#: Columns _grade() can use. Requested only where the table HAS them.
_WANT_COLS = ['game_id', 'home_score', 'away_score', 'close_spread',
              'close_total']
_COLS_CACHE: dict = {}


def _available_cols(tbl: str) -> list[str]:
    """Intersect _WANT_COLS with the columns the table actually has.

    == 2026-12-11 . ONE ABSENT COLUMN BLANKED A WHOLE SPORT =============
    The select below asked for close_spread unconditionally.
    nhl_game_results HAS NO close_spread (NHL prices a fixed +/-1.5
    puckline, so the column was never added), so PostgREST answered 400
    "column nhl_game_results.close_spread does not exist", `b` came back a
    dict, `isinstance(b, list)` was False, and the loop BROKE on the first
    page and returned []. Every NHL run printed "games in 365d: 0" and
    wrote nothing -- for the life of the file -- while 1,000+ settled NHL
    games sat in the table.

    A 0-row read on a healthy table is a wiring error, not an absence
    ([[feedback_a_fallback_select_must_degrade_per_column]]). Degrading
    PER COLUMN rather than per query is the point: NHL now grades ml and
    total, and rl simply returns None from _grade() because there is no
    line to grade at -- it does NOT invent the standard -1.5
    ([[feedback_grade_at_the_published_line]]).
    """
    if tbl in _COLS_CACHE:
        return _COLS_CACHE[tbl]
    cols = list(_WANT_COLS)
    try:
        r = requests.get(f'{SB}/rest/v1/{tbl}?select=*&limit=1',
                         headers=H_READ, timeout=20)
        if r.status_code == 200:
            rows = r.json() or []
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                have = set(rows[0].keys())
                cols = [c for c in _WANT_COLS if c in have]
                missing = [c for c in _WANT_COLS if c not in have]
                if missing:
                    print(f'  note: {tbl} lacks {missing} - those markets '
                          f'stay ungraded rather than guessed')
    except Exception as e:
        print(f'  ! column probe failed on {tbl}: {e} - using full select')
    _COLS_CACHE[tbl] = cols
    return cols


def _fetch_results(sport: str, days: int) -> list[dict]:
    """Grab finalized games in the window."""
    tbl = SPORT_TABLES.get(sport, (None, None))[0]
    if not tbl:
        return []
    cols = _available_cols(tbl)
    if 'home_score' not in cols or 'away_score' not in cols:
        print(f'  ! {tbl} has no score columns - cannot grade {sport}')
        return []
    sel = ','.join(cols)
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    out = []
    for off in range(0, 6000, 1000):
        r = requests.get(f'{SB}/rest/v1/{tbl}'
                         f'?game_date=gte.{cutoff}&home_score=not.is.null'
                         f'&select={sel}'
                         f'&limit=1000&offset={off}',
                         headers=H_READ, timeout=25)
        if r.status_code != 200:
            # Never swallow it: a non-200 here used to look like an empty
            # season.
            print(f'  ! HTTP {r.status_code} on {tbl} :: {r.text[:160]}')
            break
        b = r.json()
        if not isinstance(b, list) or not b:
            break
        out.extend(b)
        if len(b) < 1000:
            break
    return out


#: Budget for the `game_id=in.(...)` list, in characters BEFORE
#: percent-encoding. Chunking by COUNT is what broke this function.
_IN_LIST_BUDGET = 1800


def _chunk_by_length(gids: list[str], budget: int = _IN_LIST_BUDGET) -> list:
    """Split ids so no single `in.(...)` list outgrows the server's URL limit.

    == 2026-12-11 . A FIXED CHUNK OF 200 BLANKED THE LONG-ID SPORTS ======
    This used to be `range(0, len(gids), 200)`. That is safe for NBA
    ('401909456') and NHL ('2026020510') and fatal for NCAAF, whose ids
    look like 'ncaaf_20261205_Wake Forest_Miami' -- 35 chars, two SPACES
    that become %20, so 200 of them build a ~9KB URL the server refuses.
    The old line then did `rows = r.json() if r.status_code == 200 else []`
    and dropped the refusal on the floor.

    MEASURED on NCAAF, same ids, same filter, one minute apart:

        5 game_ids   ->  8 snapshots
      992 game_ids   ->  0 snapshots

    So NCAAF and MLB calibration read 0 from EVERY source while the rows
    were right there -- and "0 from all four sources at once" is the shape
    that should always be read as a wiring error rather than an absence
    ([[feedback_zero_rows_is_a_wiring_error]]).
    """
    out, cur, cur_len = [], [], 0
    for g in gids:
        item = len(str(g)) + 3          # quotes + comma
        if cur and cur_len + item > budget:
            out.append(cur)
            cur, cur_len = [], 0
        cur.append(g)
        cur_len += item
    if cur:
        out.append(cur)
    return out


def _in_list(gids) -> str:
    """Build a PostgREST `in.(...)` value list with each id percent-encoded.

    == 2026-12-11 . TEXAS A&M BROKE NCAAF'S WHOLE CALIBRATION ===========
    ncaaf game_ids are composed from team names, so 18 of the 992 settled
    2026 games are ids like 'ncaaf_20261127_Texas_Texas A&M'. Embedded raw
    in a query string, that `&` ENDS THE QUERY PARAMETER -- the filter
    arrives truncated and PostgREST answers
    PGRST100 "unexpected end of input expecting "," or ")"".

    It did not just lose the A&M games. One poisoned id killed its whole
    chunk, so 45 innocent games went with it, and with a 200-id chunk
    almost every chunk held one. Proven against the live API, same three
    ids, one minute apart:

        raw     -> HTTP 400 PGRST100
        quoted  -> HTTP 200, 6 rows

    Quotes stay OUTSIDE the encoding: they are PostgREST's syntax for a
    value containing a comma or a space, and the server percent-decodes
    the value inside them.
    """
    return ','.join('"%s"' % urllib.parse.quote(str(g), safe='') for g in gids)


#: results-table game_id -> the game_id the SOURCE tables key on, per sport.
#: Empty dict means the two key spaces are already the same.
_BRIDGE_CACHE: dict = {}


def _snap_gid_bridge(sport: str) -> dict:
    """Map a results game_id onto the id the money-flow tables actually use.

    == 2026-12-11 . FOUR SOURCE TABLES, ONE KEY, ZERO MATCHES ===========
    run_sport() reads game_ids out of <sport>_game_results and queries
    line_snapshot / fadereport_signals / cleatz_signals / external_picks
    with them. That holds for MLB, NBA and NHL. It does NOT hold for NFL:
    nfl_game_context.game_id is an md5 digest, the four source tables are
    all written keyed on THAT, and nfl_game_results.game_id is a composed
    '20270110_LV_KC'. So every NFL lookup asked for an id no source table
    has ever held.

    MEASURED on 146 settled NFL games, distinct game_ids matched:

        table                results-gid   context-gid
        line_snapshot             0            64
        fadereport_signals        0           146
        cleatz_signals            0            88
        external_picks            0           146

    Which makes this NOT the "OC reads 0 snaps" one-source gap I filed it
    as -- NFL calibration was dark on EVERY source, and the all-four-zero
    shape is the same wiring-error tell as the Texas A&M and NHL bugs
    above ([[feedback_a_composed_key_can_break_its_own_query]]).

    The repair needs no migration, which is why the original "needs a
    re-key" note was over-scoped: nfl_game_context already carries a
    results_game_id column, filled 316/316 with no nulls and unique on
    BOTH sides, so the join just has to be used. Verified end to end: all
    78 distinct NFL line_snapshot ids resolve to a settled result with
    both close_spread and close_total present.

    NCAAF has the column too and it is a pure identity map (968/968
    game_id == results_game_id), so it takes the same path and nothing
    changes -- identity pairs are dropped below rather than special-cased.
    MLB/NBA/NHL have no such column and need none.
    """
    if sport in _BRIDGE_CACHE:
        return _BRIDGE_CACHE[sport]
    bridge: dict = {}
    ctx_tbl = SPORT_TABLES.get(sport, (None, None))[1]
    if not ctx_tbl:
        _BRIDGE_CACHE[sport] = bridge
        return bridge
    if 'results_game_id' not in _available_ctx_cols(ctx_tbl):
        _BRIDGE_CACHE[sport] = bridge
        return bridge
    for off in range(0, 20000, 1000):
        r = requests.get(f'{SB}/rest/v1/{ctx_tbl}'
                         f'?select=game_id,results_game_id'
                         f'&results_game_id=not.is.null'
                         # Deterministic order: OFFSET paging without one
                         # can repeat or skip rows between pages, and
                         # ncaaf_game_context is already 968 of a 1000-row
                         # page ([[feedback_offset_paging_on_a_nonunique_key_fabricates]]).
                         f'&order=game_id.asc'
                         f'&limit=1000&offset={off}',
                         headers=H_READ, timeout=25)
        if r.status_code != 200:
            print(f'  ! HTTP {r.status_code} on {ctx_tbl} bridge '
                  f':: {r.text[:140]}')
            break
        rows = r.json()
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            rg, cg = row.get('results_game_id'), row.get('game_id')
            # Identity pairs carry no information -- dropping them is what
            # keeps NCAAF on exactly the behaviour it has today.
            if rg and cg and rg != cg:
                bridge[rg] = cg
        if len(rows) < 1000:
            break
    if bridge:
        print(f'  bridge: {len(bridge)} {sport} results ids remapped onto '
              f'{ctx_tbl}.game_id')
    _BRIDGE_CACHE[sport] = bridge
    return bridge


_CTX_COLS_CACHE: dict = {}


def _available_ctx_cols(tbl: str) -> set:
    """Column names on a context table, probed once. A missing table or a
    non-200 yields an empty set, which makes _snap_gid_bridge a no-op
    rather than a crash."""
    if tbl in _CTX_COLS_CACHE:
        return _CTX_COLS_CACHE[tbl]
    cols: set = set()
    try:
        r = requests.get(f'{SB}/rest/v1/{tbl}?select=*&limit=1',
                         headers=H_READ, timeout=20)
        if r.status_code == 200:
            rows = r.json() or []
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                cols = set(rows[0].keys())
        else:
            print(f'  ! HTTP {r.status_code} probing {tbl} :: {r.text[:120]}')
    except Exception as e:
        print(f'  ! column probe failed on {tbl}: {e}')
    _CTX_COLS_CACHE[tbl] = cols
    return cols


def _fetch_snaps_bridged(gids: list[str], table: str, bridge: dict,
                         source_filter: str | None = None) -> dict:
    """_fetch_source_snaps, asking for the source tables' own ids and
    handing back results-table ids so every caller below is unchanged.

    The back-map is only safe because the bridge is 1:1 -- verified on
    nfl_game_context: 316 rows, no results_game_id used twice, no
    game_id used twice, no nulls.
    """
    if not bridge:
        return _fetch_source_snaps(gids, table, source_filter)
    fwd = {g: bridge.get(g, g) for g in gids}
    back = {}
    for res_gid, snap_gid in fwd.items():
        # 1:1 held when this was written (nfl_game_context, 316 rows, no
        # id repeated on either side). It is a live-data property, not an
        # invariant the schema enforces, so say so rather than let one
        # side win silently -- a collision would attribute one game's
        # money flow to another and still look like a clean run.
        if snap_gid in back:
            print(f'  ! bridge collision on {table}: {snap_gid!r} claimed by '
                  f'both {back[snap_gid]!r} and {res_gid!r} - keeping the '
                  f'first and SKIPPING the second')
            continue
        back[snap_gid] = res_gid
    raw = _fetch_source_snaps(list(fwd.values()), table, source_filter)
    out = {}
    for (gid, market), row in raw.items():
        out[(back.get(gid, gid), market)] = row
    return out


def _fetch_source_snaps(gids: list[str], table: str, source_filter: str | None = None) -> dict:
    """Latest snapshot per (game_id, market) from source table."""
    if not gids:
        return {}
    out = {}
    for chunk in _chunk_by_length(gids):
        ids = _in_list(chunk)
        url = f'{SB}/rest/v1/{table}?game_id=in.({ids})&limit=1000'
        if source_filter:
            url += f'&source=eq.{source_filter}'
        # Sort key varies by table
        if table == 'line_snapshot':
            sort_col = 'snapshot_ts'
        elif table == 'external_picks':
            sort_col = 'pulled_at'
        else:
            sort_col = 'fetched_at'
        url += f'&order={sort_col}.desc'
        r = requests.get(url, headers=H_READ, timeout=25)
        if r.status_code != 200:
            # Name it. Swallowing this is what hid the bug above.
            print(f'  ! HTTP {r.status_code} on {table} '
                  f'({len(chunk)} ids, url {len(url)} chars) '
                  f':: {r.text[:140]}')
            continue
        rows = r.json()
        if not isinstance(rows, list):
            continue
        for row in rows:
            # external_picks uses 'surface' rather than 'market' — normalize.
            market_key = row.get('market') or row.get('surface')
            k = (row.get('game_id'), market_key)
            if k not in out:
                out[k] = row
    return out


def _oc_sharp_side(row: dict | None) -> Optional[str]:
    """OC sharp side = pick_side if money > bets, else inverse."""
    if not row: return None
    pick = (row.get('pick_side') or '').lower()
    m = row.get('money_pct'); b = row.get('bets_pct')
    if m is None or b is None or not pick: return None
    if float(m) > float(b): return pick
    if row['market'] == 'total':
        return 'under' if pick == 'over' else 'over'
    return 'away' if pick == 'home' else 'home'


def _fr_sharp_side(row: dict | None) -> Optional[str]:
    return (row.get('sharp_side_norm') or '').lower() if row else None


def _cz_sharp_side(row: dict | None) -> Optional[str]:
    return (row.get('sharp_side_norm') or '').lower() if row else None


def _so_sharp_side(row: dict | None) -> Optional[str]:
    """SO sharp side — external_picks stores money/bets pcts inside the
    confidence string ('money 89% / bets 87% (div +2pp)'). Parse them
    back out and apply the same money>bets-else-inverse rule as OC.
    Also normalizes surface → market so keys match the calibrator's
    per-source dict shape.
    """
    if not row: return None
    pick = (row.get('pick_side') or '').lower()
    conf = row.get('confidence') or ''
    m_ = re.search(r'money\s*(\d+)%\s*/\s*bets\s*(\d+)%', conf, re.IGNORECASE)
    if not m_ or not pick:
        return None
    money_pct = int(m_.group(1))
    bets_pct = int(m_.group(2))
    surface = (row.get('surface') or row.get('market') or '').lower()
    if money_pct > bets_pct:
        return pick
    if surface in ('total', 'totals'):
        return 'under' if pick == 'over' else 'over'
    return 'away' if pick == 'home' else 'home'


def _grade(market: str, side: Optional[str], r_: dict) -> Optional[str]:
    """Grade a pick against a finalized game. Returns W/L/P or None."""
    if not side or not r_: return None
    hs = r_.get('home_score'); as_ = r_.get('away_score')
    if hs is None or as_ is None: return None
    s = side.lower()
    if market == 'ml':
        actual = 'home' if hs > as_ else 'away' if as_ > hs else 'push'
        if actual == 'push': return 'P'
        return 'W' if s == actual else 'L'
    if market in ('rl', 'spread'):
        sp = r_.get('close_spread')
        if sp is None: return None
        cov = (hs - as_) + float(sp)
        if abs(cov) < 0.01: return 'P'
        if s == 'home': return 'W' if cov > 0 else 'L'
        return 'W' if cov < 0 else 'L'
    if market in ('total', 'totals', 'over', 'under'):
        tot = r_.get('close_total')
        if tot is None: return None
        s_pts = hs + as_
        if abs(s_pts - float(tot)) < 0.01: return 'P'
        actual = 'over' if s_pts > float(tot) else 'under'
        return 'W' if s == actual else 'L'
    return None


def _upsert(table: str, rows: list[dict], dry_run: bool) -> int:
    if dry_run or not rows:
        return len(rows)
    written = 0
    for i in range(0, len(rows), 200):
        chunk = rows[i:i + 200]
        conflict = ('sport,source,market,window_label' if table == 'sharp_source_calibration'
                    else 'sport,bucket,market,window_label')
        pr = requests.post(f'{SB}/rest/v1/{table}?on_conflict={conflict}',
                           headers=H_WRITE, json=chunk, timeout=30)
        if pr.status_code in (200, 201, 204):
            written += len(chunk)
        else:
            print(f'  x upsert {table} {i}: {pr.status_code} {pr.text[:150]}')
    return written


def run_sport(sport: str, dry_run: bool = False) -> None:
    print(f'\n=== audit_sharp_source_calibration · {sport} ===')

    # Widest window pulls all data; we'll bucket per window at aggregate time.
    max_days = max(d for _, d in WINDOWS)
    games = _fetch_results(sport, max_days)
    print(f'  games in {max_days}d: {len(games)}')
    if not games:
        return

    gid_to_result = {g['game_id']: g for g in games}
    gids = list(gid_to_result.keys())

    # == 2026-12-11 . THIS ROW WAS SCORESANDODDS WEARING ODDSCROWD'S NAME ==
    # The filter is unchanged and is now CORRECT, because the writer was
    # fixed: write_line_snapshot.py used to stamp 'oddscrowd' on every
    # money-flow segment, so this line fed the OC calibration row with
    # ScoresAndOdds data while the `so` slot below read ScoresAndOdds
    # again from external_picks -- one feed, measured twice, reported as
    # two independent sources agreeing.
    #
    # It published "OC NBA ml 7d n=22 68.18% hit, edge +15.78pp" on
    # 2026-12-12 for a feed that had returned HTTP 403 for three days.
    # Nothing weights off this table yet (only verify_rls.py reads it), so
    # it was a reporting defect, not a live pick defect -- but it is
    # exactly the surface that would be trusted to weight sources later.
    #
    # The 13,560 provably-'so' rows were relabelled by
    # relabel_line_snapshot_source.py, so 'oddscrowd' here now means the
    # 19,909 rows that never declared a producer -- NFL's 1,228 and MLB's
    # 15,731, from when OddsCrowd genuinely answered.
    bridge = _snap_gid_bridge(sport)
    oc = _fetch_snaps_bridged(gids, 'line_snapshot', bridge,
                              source_filter='oddscrowd')
    fr = _fetch_snaps_bridged(gids, 'fadereport_signals', bridge)
    cz = _fetch_snaps_bridged(gids, 'cleatz_signals', bridge)
    # 2026-08-25: SO lives in external_picks (surface col, not market).
    # Normalize the key shape to (game_id, market) so it slots into the
    # same per-source dict pattern as OC/FR/CZ.
    so_raw = _fetch_snaps_bridged(gids, 'external_picks', bridge,
                                  source_filter='scoresandodds')
    so = {}
    for (gid, surface), row in so_raw.items():
        # external_picks uses 'surface' — some rows may map through as market=None.
        market = (row.get('market') or row.get('surface') or surface or '').lower()
        if market in ('rl', 'spread'):
            market = 'rl'
        elif market in ('total', 'totals'):
            market = 'total'
        elif market in ('ml', 'h2h', 'moneyline'):
            market = 'ml'
        else:
            continue
        so[(gid, market)] = {**row, 'market': market}
    print(f'  OC snaps: {len(oc)} · FR snaps: {len(fr)} · CZ snaps: {len(cz)} · SO snaps: {len(so)}')

    # Build a per-(game, market, source) sharp-side call
    sport_lower = sport.lower()
    def _game_date(gid):
        # results table doesn't ship game_date in our select; MLB has it in ctx.
        # For simplicity we treat "which window" via lookup on the result row's
        # index in original games list — but simpler: re-fetch with dates? no.
        # Instead: use the last known result row date. We DID select game_id
        # only. Let's re-fetch dates for these games:
        return None

    # Re-fetch with dates so we can window
    date_map = {}
    tbl = SPORT_TABLES[sport][0]
    for chunk in _chunk_by_length(gids):
        ids = _in_list(chunk)
        r = requests.get(f'{SB}/rest/v1/{tbl}?game_id=in.({ids})&select=game_id,game_date',
                         headers=H_READ, timeout=20)
        if r.status_code != 200:
            print(f'  ! HTTP {r.status_code} on {tbl} date re-fetch '
                  f':: {r.text[:140]}')
            continue
        for row in (r.json() or []):
            if isinstance(row, dict):
                date_map[row['game_id']] = row.get('game_date')

    # Aggregate: for each (source, market, window), grade all applicable picks
    today = date.today()
    per_source = defaultdict(lambda: {'W': 0, 'L': 0, 'P': 0})
    per_agreement = defaultdict(lambda: {'W': 0, 'L': 0, 'P': 0})

    def _in_window(gd_str, days):
        if not gd_str: return False
        try:
            gd = date.fromisoformat(gd_str[:10])
        except Exception:
            return False
        return (today - gd).days <= days

    for gid, r_ in gid_to_result.items():
        gd_str = date_map.get(gid)
        for market in ('ml', 'rl', 'total'):
            oc_row = oc.get((gid, market))
            fr_row = fr.get((gid, market))
            cz_row = cz.get((gid, market))
            so_row = so.get((gid, market))
            oc_side = _oc_sharp_side(oc_row)
            fr_side = _fr_sharp_side(fr_row)
            cz_side = _cz_sharp_side(cz_row)
            so_side = _so_sharp_side(so_row)

            # Per-source grade
            for src, side in (('FR', fr_side), ('CZ', cz_side), ('OC', oc_side), ('SO', so_side)):
                if not side: continue
                out = _grade(market, side, r_)
                if not out: continue
                for wlabel, wdays in WINDOWS:
                    if _in_window(gd_str, wdays):
                        per_source[(src, market, wlabel)][out] += 1
                        per_source[(src, 'ALL', wlabel)][out] += 1

            # Agreement bucket grade — 4 sources now (was 3). Buckets:
            #   4_of_4_AGREE / 3_of_4_AGREE / 2_of_4_AGREE (split rooms)
            #   DISSENT_<source> when exactly 1 source out of 4 dissents from
            #                    the other 3 (still directional signal).
            sides = [s for s in (fr_side, cz_side, oc_side, so_side) if s]
            if len(sides) < 2: continue
            unique = set(sides)
            bucket = None; grade_target = None
            if len(unique) == 1:
                # All agreeing sources unanimous — bucket name reflects the count.
                bucket = {2: '2_of_2_AGREE', 3: '3_of_3_AGREE', 4: '4_of_4_AGREE'}.get(len(sides))
                grade_target = sides[0]
            elif len(sides) >= 3 and len(unique) == 2:
                c = Counter(sides)
                # Look for a clean N-1 majority (e.g. 3 of 4 agree, 1 dissents).
                counts = sorted(c.values(), reverse=True)
                if counts[0] == len(sides) - 1:
                    majority = [s for s, n in c.items() if n == counts[0]][0]
                    minority = [s for s, n in c.items() if n == 1][0]
                    # Identify which source is the dissenter.
                    odd_src = None
                    for src, side in (('FR', fr_side), ('CZ', cz_side),
                                      ('OC', oc_side), ('SO', so_side)):
                        if side == minority:
                            odd_src = src; break
                    if odd_src:
                        for b_name, side_used in ((f'MAJ_when_{odd_src}_dissents', majority),
                                                  (f'DISSENT_{odd_src}', minority)):
                            out = _grade(market, side_used, r_)
                            if not out: continue
                            for wlabel, wdays in WINDOWS:
                                if _in_window(gd_str, wdays):
                                    per_agreement[(b_name, market, wlabel)][out] += 1
                                    per_agreement[(b_name, 'ALL', wlabel)][out] += 1
                        continue  # skip the single-bucket grade below
            if bucket and grade_target:
                out = _grade(market, grade_target, r_)
                if not out: continue
                for wlabel, wdays in WINDOWS:
                    if _in_window(gd_str, wdays):
                        per_agreement[(bucket, market, wlabel)][out] += 1
                        per_agreement[(bucket, 'ALL', wlabel)][out] += 1

    # Build upsert rows
    now_iso = datetime.now(timezone.utc).isoformat()

    def _row(sport, src_or_bucket, market, wlabel, tally, is_bucket):
        n = tally['W'] + tally['L']
        hr = round(100 * tally['W'] / n, 2) if n else None
        edge = round(hr - BREAKEVEN, 2) if hr is not None else None
        base = {
            'sport': sport, 'market': market, 'window_label': wlabel,
            'wins': tally['W'], 'losses': tally['L'], 'pushes': tally['P'],
            'hit_rate': hr, 'sample_n': n, 'edge_pp': edge, 'computed_at': now_iso,
        }
        if is_bucket:
            base['bucket'] = src_or_bucket
        else:
            base['source'] = src_or_bucket
        return base

    src_rows = [_row(sport, s, m, w, t, False) for (s, m, w), t in per_source.items()]
    bkt_rows = [_row(sport, b, m, w, t, True) for (b, m, w), t in per_agreement.items()]

    print(f'  per-source rows: {len(src_rows)}  per-agreement rows: {len(bkt_rows)}')

    # Print summary
    print(f'\n  === SOURCE hit rates ({sport}, 30d) ===')
    for src in ('FR', 'CZ', 'OC'):
        t = per_source.get((src, 'ALL', '30d'), {'W': 0, 'L': 0, 'P': 0})
        n = t['W'] + t['L']
        hr = round(100 * t['W'] / n, 1) if n else 0
        edge = round(hr - BREAKEVEN, 1) if n else 0
        print(f'    {src}: {t["W"]}-{t["L"]}-{t["P"]}  n={n}  hit={hr}%  edge={edge:+.1f}pp')

    print(f'\n  === AGREEMENT bucket hit rates ({sport}, 30d) ===')
    for b in ('3_of_3_AGREE', 'DISSENT_OC', 'DISSENT_FR', 'DISSENT_CZ',
              'MAJ_when_OC_dissents', 'MAJ_when_FR_dissents', 'MAJ_when_CZ_dissents'):
        t = per_agreement.get((b, 'ALL', '30d'), {'W': 0, 'L': 0, 'P': 0})
        n = t['W'] + t['L']
        hr = round(100 * t['W'] / n, 1) if n else 0
        edge = round(hr - BREAKEVEN, 1) if n else 0
        print(f'    {b:<28} {t["W"]}-{t["L"]}-{t["P"]}  n={n}  hit={hr}%  edge={edge:+.1f}pp')

    w1 = _upsert('sharp_source_calibration', src_rows, dry_run)
    w2 = _upsert('sharp_agreement_calibration', bkt_rows, dry_run)
    prefix = '[DRY] ' if dry_run else '✓ '
    print(f'\n  {prefix}source rows written: {w1}/{len(src_rows)}  agreement: {w2}/{len(bkt_rows)}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', choices=list(SPORT_TABLES.keys()) + ['ALL'], default='ALL')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    sports = list(SPORT_TABLES.keys()) if args.sport == 'ALL' else [args.sport]
    for s in sports:
        try:
            run_sport(s, dry_run=args.dry_run)
        except Exception as e:
            print(f'  ✗ {s}: {type(e).__name__}: {e}')


if __name__ == '__main__':
    main()
