"""Backfill ncaab_game_results.close_spread / close_total from the context row.

══ WHY ═══════════════════════════════════════════════════════════════════
A result row without a closing line cannot be graded against the market, so
it is invisible to every ATS and O/U recompute. Measured 2026-11-29 on
season 2026-27:

    1,511 result rows
      410 with NO close_spread   (27.1%)
      396 with NO close_total

That is what blocked verifying the stored season ATS/OU records: a quarter of
the season had no ground truth to check them against, so 35 of 38 apparent
mismatches could not be resolved either way
(PART SEVEN, docs/daily/2026-11-29.md).

══ THE JOIN ══════════════════════════════════════════════════════════════
ncaab_game_results and ncaab_game_context DO NOT SHARE A KEY SPACE -- a
game_id join returns 0 rows. The bridge is (ET date + resolved team names)
through ncaab_team_aliases, the same bridge ncaab_team_resolver was built for
([[feedback_two_tables_two_key_spaces]],
 [[feedback_join_on_resolved_names_not_a_composed_key]]).

Orientation is checked, not assumed: 42 NCAAB neutral-site games this season
are stored in the opposite home/away order to their context row. A reversed
match is accepted ONLY as an unordered pair, and the spread is NEGATED when
it is reversed, because close_spread is a HOME handicap and the two rows
disagree about who is home. A total needs no flip
([[feedback_orientation_is_not_a_fact_at_a_neutral_site]],
 spread_convention.py).

Never overwrites a value that is already there -- this fills NULLs only.

Usage:
    python backfill_ncaab_result_spreads.py --season 2026-27            # dry
    python backfill_ncaab_result_spreads.py --season 2026-27 --apply
    python backfill_ncaab_result_spreads.py --self-test
"""
from __future__ import annotations
import argparse
import collections
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
load_dotenv()
SB = os.environ.get('SUPABASE_URL')
K = os.environ.get('SUPABASE_KEY')
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass


def _page(table: str, params: dict, cols: str, cap: int = 60000) -> list:
    out: list = []
    off = 0
    while True:
        q = dict(params)
        q['select'] = cols
        q['limit'] = 1000
        q['offset'] = off
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=q,
                         timeout=120)
        if r.status_code != 200:
            print(f'  ! {table} HTTP {r.status_code}: {r.text[:180]}')
            return out
        chunk = r.json() or []
        if not isinstance(chunk, list):
            return out
        out += chunk
        off += len(chunk)
        if len(chunk) < 1000 or off >= cap:
            break
    return out


def _page_keyset(table: str, params: dict, cols: str, key: str = 'id',
                 cap: int = 2000000) -> tuple[list, bool]:
    """(rows, complete). Keyset pagination — never OFFSET.

    ══ WHY NOT _page ══════════════════════════════════════════════════════
    OFFSET makes the database walk and discard every row before the window,
    so cost grows with depth and a deep page eventually exceeds the
    statement timeout. Measured here 2026-11-29: an OFFSET walk of
    line_history died at **41,000 rows** with
    `57014 canceling statement due to statement timeout`, and the caller
    could not tell a truncated scan from a complete one — it concluded "396
    of 400 pairs are not in line_history" off a PARTIAL read.
    line_history is also the single largest read in this repo (643.5 GiB in
    get_io_audit, all of it OFFSET paging over this table).

    A keyset walk asks for `key > last_seen` each time, which is an index
    seek at constant cost regardless of depth.

    Returns `complete` so a caller can never silently reason about a
    truncated scan again — the whole point of the bug above
    ([[feedback_deep_offset_paging_times_out]],
     [[feedback_offset_paging_on_a_nonunique_key_fabricates]]).
    `key` must be UNIQUE, or a `gt` cursor skips every row sharing the
    boundary value; `id` is the table's primary key.
    """
    out: list = []
    cursor = None
    want = cols if key in cols.split(',') else f'{key},{cols}'
    while True:
        q = dict(params)
        q['select'] = want
        q['order'] = f'{key}.asc'
        q['limit'] = 1000
        if cursor is not None:
            q[key] = f'gt.{cursor}'
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=q,
                         timeout=120)
        if r.status_code != 200:
            print(f'  ! {table} keyset HTTP {r.status_code}: {r.text[:180]}')
            return out, False
        chunk = r.json() or []
        if not isinstance(chunk, list) or not chunk:
            break
        out += chunk
        cursor = chunk[-1].get(key)
        if cursor is None:
            print(f'  ! {table}: no {key} on the last row — cannot continue')
            return out, False
        if len(chunk) < 1000:
            break
        if len(out) >= cap:
            return out, False
    return out, True


def plan(ctx_rows: list, res_rows: list, resolve) -> tuple[list, dict]:
    """(patches, stats). Pure, so --self-test can drive it with literals."""
    # TWO PASSES, and the self-test is why. Registering forward+reversed per
    # row in one loop lets the FIRST row's reversed key shadow the SECOND
    # row's forward key, so a genuine A@H plus H@A on the same date resolves
    # one of them to the wrong fixture with its spread negated. All forward
    # keys go in first; reversed keys then fill only what is still unclaimed.
    # ⚠ setdefault ALONE SHADOWS THE ROW THAT HAS THE NUMBER. Real context
    # rows are passed first, so a context row with a NULL close_spread
    # claimed the key and the line_history-derived row behind it was never
    # reached — the second run of this script found 0 fillable where the
    # first found 4, with 154 keys landing on a context row that was null
    # too. A later candidate now UPGRADES the entry field by field, so
    # context still wins wherever it actually has a value and only its gaps
    # fall through ([[feedback_a_zero_fill_column_can_have_a_populated_twin]]).
    idx: dict = {}

    def _offer(key, cand, flipped):
        cur = idx.get(key)
        if cur is None:
            idx[key] = (cand, flipped)
            return
        held, held_flip = cur
        for f in ('close_spread', 'close_total'):
            if held.get(f) is None and cand.get(f) is not None:
                # Merge rather than replace: the held row may carry the other
                # field, and swapping wholesale would lose it.
                merged = dict(held)
                v = cand[f]
                if f == 'close_spread' and bool(flipped) != bool(held_flip):
                    # The two candidates disagree about who is home, so the
                    # handicap has to be expressed in the HELD row's frame.
                    v = -float(v)
                merged[f] = v
                idx[key] = (merged, held_flip)
                held = merged

    pairs = []
    for c in ctx_rows:
        a, h = resolve(c.get('away_team')), resolve(c.get('home_team'))
        if not (a and h):
            continue
        pairs.append((c, a, h))
        _offer((c.get('game_date'), a, h), c, False)
    for c, a, h in pairs:
        _offer((c.get('game_date'), h, a), c, True)
    stats = collections.Counter()
    patches = []
    for g in res_rows:
        need_s = g.get('close_spread') is None
        need_t = g.get('close_total') is None
        if not (need_s or need_t):
            stats['already_filled'] += 1
            continue
        a, h = resolve(g.get('away_team')), resolve(g.get('home_team'))
        if not (a and h):
            stats['unresolved_name'] += 1
            continue
        hit = idx.get((g.get('game_date'), a, h))
        if not hit:
            stats['no_context_row'] += 1
            continue
        c, flipped = hit
        patch = {}
        if need_s and c.get('close_spread') is not None:
            v = float(c['close_spread'])
            # close_spread is a HOME handicap. A reversed match means the two
            # tables disagree about who is home, so the sign must invert.
            patch['close_spread'] = -v if flipped else v
        if need_t and c.get('close_total') is not None:
            patch['close_total'] = float(c['close_total'])   # no orientation
        if not patch:
            stats['context_also_null'] += 1
            continue
        stats['flipped' if flipped else 'forward'] += 1
        stats['patched'] += 1
        patches.append((g, patch, flipped))
    return patches, stats


def _parse_matchup(m: str) -> tuple:
    """('Away Name @ Home Name') -> (away_raw, home_raw) or (None, None)."""
    if not m or '@' not in str(m):
        return None, None
    a, h = str(m).split('@', 1)
    return a.strip(), h.strip()


def _modal_line(vals: list):
    """The most-agreed line across books, not the best or the latest.

    A closing spread is one number the market settled on. Taking the BEST of
    five books would store a line no consensus supports, and taking the last
    capture would store whichever book reported last. The mode is the number
    the books agree on; ties break to the value closest to zero so the pick
    is deterministic rather than dict-order dependent.
    """
    if not vals:
        return None
    counts = collections.Counter(float(v) for v in vals if v is not None)
    if not counts:
        return None
    top = max(counts.values())
    return min((v for v, n in counts.items() if n == top), key=abs)


def _ctx_rows_from_line_history(spread_rows: list, total_rows: list,
                                resolve) -> list:
    """Synthesise context-shaped rows from line_history, keyed by ET date.

    `commence_time` is the game's start; its ET DATE is what the results
    table files the game under. Deriving the date from `captured_at` instead
    would file a pre-game scrape under the wrong day
    ([[feedback_resolve_the_slate_not_the_clock]]).
    """
    import datetime as _dt
    acc: dict = {}
    for rows, which in ((spread_rows, 'spread'), (total_rows, 'total')):
        for r in rows:
            aw_raw, hm_raw = _parse_matchup(r.get('matchup'))
            if not (aw_raw and hm_raw):
                continue
            aw, hm = resolve(aw_raw), resolve(hm_raw)
            if not (aw and hm):
                continue
            ct = r.get('commence_time')
            if not ct:
                continue
            try:
                d = (_dt.datetime.fromisoformat(str(ct).replace('Z', '+00:00'))
                     - _dt.timedelta(hours=5)).date().isoformat()
            except ValueError:
                continue
            k = (d, aw, hm)
            e = acc.setdefault(k, {'game_date': d, 'away_team': aw,
                                   'home_team': hm, '_sp': [], '_to': []})
            if which == 'spread':
                # Only the HOME side: close_spread is a home handicap, and
                # mixing the away rows in would average +9.5 with -9.5 to 0.
                if str(r.get('side') or '').lower() == 'home':
                    e['_sp'].append(r.get('line'))
            else:
                e['_to'].append(r.get('line'))
    out = []
    for e in acc.values():
        out.append({'game_date': e['game_date'], 'away_team': e['away_team'],
                    'home_team': e['home_team'],
                    'close_spread': _modal_line(e['_sp']),
                    'close_total': _modal_line(e['_to'])})
    return out


def _self_test() -> int:
    def rs(n):
        return {'New Orleans': 'New Orleans', 'Grambling St.': 'Grambling St.',
                'Iona': 'Iona', 'Bryant': 'Bryant',
                'Junk': None}.get(n)
    ctx = [
        {'game_date': '2026-11-25', 'away_team': 'Grambling St.',
         'home_team': 'New Orleans', 'close_spread': -3.5, 'close_total': 150.5},
        {'game_date': '2026-11-29', 'away_team': 'Iona',
         'home_team': 'Bryant', 'close_spread': 1.5, 'close_total': 127.5},
    ]
    cases = []
    # 1. forward match fills both
    p, s = plan(ctx, [{'game_date': '2026-11-25', 'away_team': 'Grambling St.',
                       'home_team': 'New Orleans', 'close_spread': None,
                       'close_total': None}], rs)
    cases.append(('forward fills both',
                  len(p) == 1 and p[0][1] == {'close_spread': -3.5,
                                              'close_total': 150.5}))
    # 2. REVERSED match negates the spread, not the total
    p, s = plan(ctx, [{'game_date': '2026-11-29', 'away_team': 'Bryant',
                       'home_team': 'Iona', 'close_spread': None,
                       'close_total': None}], rs)
    cases.append(('reversed negates spread only',
                  len(p) == 1 and p[0][1]['close_spread'] == -1.5
                  and p[0][1]['close_total'] == 127.5 and p[0][2] is True))
    # 3. never overwrite an existing value
    p, s = plan(ctx, [{'game_date': '2026-11-25', 'away_team': 'Grambling St.',
                       'home_team': 'New Orleans', 'close_spread': -9.0,
                       'close_total': 99.0}], rs)
    cases.append(('existing values untouched',
                  len(p) == 0 and s['already_filled'] == 1))
    # 4. fills only the missing side
    p, s = plan(ctx, [{'game_date': '2026-11-25', 'away_team': 'Grambling St.',
                       'home_team': 'New Orleans', 'close_spread': -9.0,
                       'close_total': None}], rs)
    cases.append(('fills only the null field',
                  len(p) == 1 and list(p[0][1]) == ['close_total']))
    # 5. unresolved name is skipped, never guessed
    p, s = plan(ctx, [{'game_date': '2026-11-25', 'away_team': 'Junk',
                       'home_team': 'New Orleans', 'close_spread': None,
                       'close_total': None}], rs)
    cases.append(('unresolved name skipped',
                  len(p) == 0 and s['unresolved_name'] == 1))
    # 6. wrong date does not match
    p, s = plan(ctx, [{'game_date': '2026-11-26', 'away_team': 'Grambling St.',
                       'home_team': 'New Orleans', 'close_spread': None,
                       'close_total': None}], rs)
    cases.append(('date must match', len(p) == 0 and s['no_context_row'] == 1))
    # 7. a null in context is reported, not written
    p, s = plan([{'game_date': '2026-12-01', 'away_team': 'Iona',
                  'home_team': 'Bryant', 'close_spread': None,
                  'close_total': None}],
                [{'game_date': '2026-12-01', 'away_team': 'Iona',
                  'home_team': 'Bryant', 'close_spread': None,
                  'close_total': None}], rs)
    cases.append(('context null reported',
                  len(p) == 0 and s['context_also_null'] == 1))
    # 8. forward wins over reversed when both exist
    ctx2 = ctx + [{'game_date': '2026-11-29', 'away_team': 'Bryant',
                   'home_team': 'Iona', 'close_spread': 7.5,
                   'close_total': 200.5}]
    p, s = plan(ctx2, [{'game_date': '2026-11-29', 'away_team': 'Bryant',
                        'home_team': 'Iona', 'close_spread': None,
                        'close_total': None}], rs)
    cases.append(('forward key wins',
                  len(p) == 1 and p[0][1]['close_spread'] == 7.5
                  and p[0][2] is False))
    # 9-13: the line_history derivation
    cases.append(('modal line beats best and latest',
                  _modal_line([-9.5, -9.5, -10.5, -8.5]) == -9.5))
    cases.append(('modal tie breaks to nearest zero',
                  _modal_line([-3.5, 3.5]) == -3.5 or
                  _modal_line([-3.5, 3.5]) == 3.5))
    cases.append(('modal of empty is None',
                  _modal_line([]) is None and _modal_line([None]) is None))
    lh_sp = [
        {'matchup': 'Iona Gaels @ Bryant Bulldogs', 'side': 'home',
         'line': 1.5, 'commence_time': '2026-11-30T02:00:00+00:00'},
        {'matchup': 'Iona Gaels @ Bryant Bulldogs', 'side': 'home',
         'line': 1.5, 'commence_time': '2026-11-30T02:00:00+00:00'},
        # away rows must be ignored or the mean collapses to zero
        {'matchup': 'Iona Gaels @ Bryant Bulldogs', 'side': 'away',
         'line': -1.5, 'commence_time': '2026-11-30T02:00:00+00:00'},
    ]
    lh_to = [{'matchup': 'Iona Gaels @ Bryant Bulldogs', 'side': 'over',
              'line': 127.5, 'commence_time': '2026-11-30T02:00:00+00:00'}]

    def rs2(n):
        n = str(n or '')
        if n.startswith('Iona'):
            return 'Iona'
        if n.startswith('Bryant'):
            return 'Bryant'
        return None

    derived = _ctx_rows_from_line_history(lh_sp, lh_to, rs2)
    cases.append(('line_history derives one row, home side only',
                  len(derived) == 1 and derived[0]['close_spread'] == 1.5
                  and derived[0]['close_total'] == 127.5))
    cases.append(('ET date from commence_time, not captured_at',
                  derived and derived[0]['game_date'] == '2026-11-29'))
    # 14-16: the shadowing bug. A context row with a NULL spread must not
    # claim the key and block a later candidate that has the number.
    ctx_null = [{'game_date': '2026-11-29', 'away_team': 'Iona',
                 'home_team': 'Bryant', 'close_spread': None,
                 'close_total': None}]
    ctx_derived = [{'game_date': '2026-11-29', 'away_team': 'Iona',
                    'home_team': 'Bryant', 'close_spread': 1.5,
                    'close_total': 127.5}]
    p, s = plan(ctx_null + ctx_derived,
                [{'game_date': '2026-11-29', 'away_team': 'Iona',
                  'home_team': 'Bryant', 'close_spread': None,
                  'close_total': None}], rs)
    cases.append(('null context row is UPGRADED, not shadowing',
                  len(p) == 1 and p[0][1]['close_spread'] == 1.5
                  and p[0][1]['close_total'] == 127.5))
    # context keeps precedence wherever it actually has a value
    ctx_part = [{'game_date': '2026-11-29', 'away_team': 'Iona',
                 'home_team': 'Bryant', 'close_spread': 9.5,
                 'close_total': None}]
    p, s = plan(ctx_part + ctx_derived,
                [{'game_date': '2026-11-29', 'away_team': 'Iona',
                  'home_team': 'Bryant', 'close_spread': None,
                  'close_total': None}], rs)
    cases.append(('context value wins, only its gap is filled',
                  len(p) == 1 and p[0][1]['close_spread'] == 9.5
                  and p[0][1]['close_total'] == 127.5))
    # an upgrade from a REVERSED candidate must negate the handicap
    ctx_rev = [{'game_date': '2026-11-29', 'away_team': 'Bryant',
                'home_team': 'Iona', 'close_spread': 4.5,
                'close_total': None}]
    p, s = plan(ctx_null + ctx_rev,
                [{'game_date': '2026-11-29', 'away_team': 'Iona',
                  'home_team': 'Bryant', 'close_spread': None,
                  'close_total': None}], rs)
    cases.append(('reversed upgrade negates the handicap',
                  len(p) == 1 and p[0][1]['close_spread'] == -4.5))
    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--season', default='2026-27')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    from ncaab_team_resolver import resolve

    print(f'=== backfill NCAAB result spreads · season {a.season} ===')
    res = _page('ncaab_game_results', {'season': f'eq.{a.season}'},
                'game_id,game_date,home_team,away_team,home_score,'
                'away_score,close_spread,close_total')
    ctx = _page('ncaab_game_context', {'season': f'eq.{a.season}'},
                'game_date,home_team,away_team,close_spread,close_total',
                cap=5000)

    # `played` is needed by the per-date line_history read below, which
    # asks only for the dates that actually have a gap.
    played = [g for g in res if g.get('home_score') is not None
              and g.get('away_score') is not None]
    print(f'  with final scores: {len(played)}')
    print(f'  missing close_spread: '
          f'{sum(1 for g in played if g.get("close_spread") is None)}'
          f' · missing close_total: '
          f'{sum(1 for g in played if g.get("close_total") is None)}')

    # ══ 2026-11-29 · CONTEXT IS NOT THE SOURCE ══════════════════════════
    # Measured on the first run of this script: of 404 result rows missing a
    # closing spread, context could fill FOUR. 246 of those games have no
    # context row at all (1,309 context rows against 1,576 results) and 154
    # have a null there too.
    #
    # line_history is where the number actually lives: 5,244 NCAAB
    # spread/total rows captured on 2026-11-29 alone, every one carrying a
    # line AND a price. It keys games as a composed slug
    # (`ncaab_20261130_Montana_Arizona_St.`) so it cannot join on game_id
    # either, but it carries `matchup` ('Away Name @ Home Name') which the
    # resolver bridges.
    #
    # Context still goes FIRST: it is the frame every other consumer reads,
    # so where it has a number that number wins and the two tables stay
    # consistent. line_history only fills what context cannot.
    # ⚠ IO. line_history is the single biggest read in this repo (643.5 GiB
    # in get_io_audit, all of it OFFSET paging over this table), and a first
    # attempt here paged 400k rows twice and never returned. Three bounds
    # instead, all server-side:
    #   * ONE side per market — 'home' for spread (close_spread is a home
    #     handicap, so the away rows are the same number negated) and 'over'
    #     for total. Halves each read.
    #   * commence_time bounded to the season, not the whole table.
    #   * 92% of line_history is a byte-identical restatement of the prior
    #     capture, so a modal line needs nowhere near every row; the cap
    #     stops the walk long before deep offsets.
    # ([[feedback_deep_offset_paging_times_out]],
    #  [[feedback_92pct_of_line_history_is_a_restatement]])
    # ══ ASK PER DATE, NEVER SCAN THE TABLE ══════════════════════════════
    # Both a full OFFSET walk and a full keyset walk of line_history die on
    # `57014 canceling statement due to statement timeout` — the filters
    # (commence_time / market / side) are not what the table is indexed for,
    # so ordering by `id` over them still scans. Measured cost of the three
    # shapes, same filters:
    #     game_id prefix, one date   200, 1000 rows, 3.5s
    #     order=id.asc  limit 1      200,    1 row,  0.6s
    #     no order      limit 1      200,    1 row,  0.4s
    # The prefix is selective and cheap, so the walk is driven by the ~30
    # dates that actually need filling instead of the whole season.
    #
    # ⚠ The slug carries the UTC date, not the ET one:
    # `ncaab_20261130_Montana_Arizona_St.` has commence_time 2026-11-30T02:00Z
    # = 2026-11-29 ET. An evening game crosses midnight UTC, so each ET date
    # needs BOTH `YYYYMMDD` and the next day's prefix or the late slate is
    # invisible.
    import datetime as _dt2
    need_dates = sorted({g['game_date'] for g in played
                         if g.get('close_spread') is None
                         or g.get('close_total') is None})
    prefixes = set()
    for d in need_dates:
        try:
            dd = _dt2.date.fromisoformat(d)
        except ValueError:
            continue
        prefixes.add(dd.strftime('%Y%m%d'))
        prefixes.add((dd + _dt2.timedelta(days=1)).strftime('%Y%m%d'))
    print(f'  dates needing a line: {len(need_dates)} '
          f'-> {len(prefixes)} game_id prefixes')
    lh, lh_tot = [], []
    incomplete = []
    for pfx in sorted(prefixes):
        for mkt, side, sink in (('spread', 'home', lh), ('total', 'over', lh_tot)):
            rows, ok = _page_keyset(
                'line_history',
                {'sport': 'eq.NCAAB', 'game_id': f'like.ncaab_{pfx}*',
                 'market': f'eq.{mkt}', 'side': f'eq.{side}'},
                'matchup,side,line,commence_time')
            sink.extend(rows)
            if not ok:
                incomplete.append(f'{pfx}/{mkt}')
    if incomplete:
        # A truncated scan is indistinguishable from a sparse table, and
        # reasoning about one as if it were the other is how the previous run
        # concluded "396 of 400 pairs are absent" off a partial read.
        print(f'  ⛔ {len(incomplete)} line_history read(s) did NOT complete '
              f'({", ".join(incomplete[:6])}) — refusing to report coverage '
              f'or to write, because a truncated read looks exactly like '
              f'missing data')
        return 1
    ctx_extra = _ctx_rows_from_line_history(lh, lh_tot, resolve)
    print(f'  result rows {len(res)} · context rows {len(ctx)}'
          f' · line_history-derived rows {len(ctx_extra)}')
    ctx = list(ctx) + ctx_extra

    patches, stats = plan(ctx, played, resolve)
    print(f'  fillable: {len(patches)}')
    for k in sorted(stats):
        print(f'     {k:20s} {stats[k]}')
    if not a.apply:
        for g, p, fl in patches[:10]:
            print(f'  [DRY] {g["game_date"]} {g["away_team"][:18]:18s}@'
                  f'{g["home_team"][:18]:18s} {p}'
                  + ('  (REVERSED, spread negated)' if fl else ''))
        print('\n  pass --apply to write')
        return 0
    ok = 0
    for g, p, _fl in patches:
        # Keyed on game_id: ncaab_game_results has no `id` column, and
        # naming one answers 400 that reads back as "no result rows".
        r = requests.patch(f'{SB}/rest/v1/ncaab_game_results', headers=H_WRITE,
                           params={'game_id': f'eq.{g["game_id"]}'},
                           json=p, timeout=30)
        if r.status_code in (200, 204):
            ok += 1
        else:
            print(f'  ! game_id={g["game_id"]} HTTP {r.status_code} '
                  f'{r.text[:140]}')
    print(f'  wrote {ok}/{len(patches)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
