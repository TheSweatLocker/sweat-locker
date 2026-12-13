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

Two modes, and the difference is the whole point:

  default      fills NULLs only, never overwrites a stored value.
  --reconcile  ALSO corrects a stored value that DISAGREES with context,
               because context is the close (Andy, 2026-12-13: "context is
               the close"). ncaab_game_context is PATCHed by the odds
               poller every run; the ncaab_game_results row is written once
               when the fixture is first seen, so where they differ the
               results row is holding a stale price.

               Measured 2026-12-13 on 1,744 joined rows since 10-01:
               close_spread disagrees on 6 (0 change the ATS grade),
               close_total on 7 (**2 change the O/U grade**). Memphis/Iowa
               St. stored ct 155.9 against context's 157.5 on a game that
               totalled 156 -- so the record said `over` where the close
               says `under`. Kentucky/Kansas is the same shape (155.5 vs
               158.5, total 158).

Whenever a line is written AND the row has both scores, the derived
spread_result / total_result is written with it. A line and the grade
computed from it must move together, or the row disagrees with itself --
and the resolver's `_owed_*` clauses only ever FILL a missing grade, so
nothing else would ever correct one that is now wrong.

A context NULL never erases a stored value: context has to actually carry
a number to win.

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
#: ONE pooled connection for the whole run. The per-game fetch makes ~700
#: requests, and with a fresh TLS handshake each the host reset the
#: connection mid-run (`ConnectionResetError 10054`). A Session keeps one
#: socket alive and is also what makes 700 indexed reads fast enough to be
#: the cheap path at all.
SESSION = requests.Session()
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


#: One game's spread+total captures. A read that comes back UNDER its limit is
#: provably complete with no ordering at all, which is the whole trick below.
LH_GAME_LIMIT = 3000


def _slug_prefixes(dates) -> list:
    """ET dates -> the UTC `game_id` date prefixes that can hold them.

    The slug carries the UTC date: `ncaab_20261130_Montana_Arizona_St.` has
    commence_time 2026-11-30T02:00Z = 2026-11-29 ET. An evening tip crosses
    midnight UTC, so each ET date needs BOTH `YYYYMMDD` and the next day's
    prefix or the late slate is invisible. Pure, so --self-test drives it.
    """
    import datetime as _dt
    out = set()
    for d in dates:
        try:
            dd = _dt.date.fromisoformat(str(d))
        except (ValueError, TypeError):
            continue
        out.add(dd.strftime('%Y%m%d'))
        out.add((dd + _dt.timedelta(days=1)).strftime('%Y%m%d'))
    return sorted(out)


def _slug_date(game_id: str):
    """`ncaab_20261130_Montana_Arizona_St.` -> '20261130', else None."""
    parts = str(game_id or '').split('_')
    if len(parts) < 3 or len(parts[1]) != 8 or not parts[1].isdigit():
        return None
    return parts[1]


def _lh_window_start(sport: str = 'NCAAB'):
    """Oldest commence_time line_history still holds, or None if unreadable.

    ══ line_history IS NOT AN ARCHIVE ════════════════════════════════════
    It is retention-trimmed. Measured 2026-11-29: the oldest NCAAB row is
    `commence_time 2026-11-15T23:00Z`, a 14-day window, and the first
    attempt at this backfill read 12 early-November games as "0 rows" and
    would have reported them as absent from the feed rather than PURGED.
    Of 401 result rows missing a closing line, 309 are older than the
    window and cannot be filled from here at any cost.

    Discovered at runtime, never hardcoded: a 14d->7d retention change is
    already open against multisport_line_poller.yml:193, and a constant
    would silently over-report reach the day it lands
    ([[feedback_a_rolling_window_outlives_the_season]]).
    """
    r = requests.get(f'{SB}/rest/v1/line_history', headers=H_READ, timeout=60,
                     params={'sport': f'eq.{sport}', 'select': 'commence_time',
                             'order': 'commence_time.asc', 'limit': 1})
    if r.status_code != 200:
        print(f'  ! line_history window probe HTTP {r.status_code}: '
              f'{r.text[:140]}')
        return None
    rows = r.json() or []
    return (rows[0].get('commence_time') or None) if rows else None


def _slug_game_ids(prefixes) -> tuple[set, bool]:
    """(game_ids, complete) in the slug key space, from line_movement_flags.

    ══ WHY NOT ASK line_history ITSELF ═══════════════════════════════════
    `game_id` on line_history serves EQUALITY and nothing else. There is no
    text_pattern_ops index, so every `like.ncaab_YYYYMMDD*` is a sequential
    scan; it only looks cheap when LIMIT short-circuits it. Measured
    2026-11-29, same filters, one date:

        game_id=eq.<slug>                    200   0.4s   complete
        like prefix, unordered, limit 1000   200   0.4s   CAPPED, partial
        like prefix, complete scan           200   ~7.0s  at the timeout
        like prefix + order=id.asc           500   8.7s   57014 timeout
        26 sub-prefix reads, one date        ---   182.7s one bucket timed out

    So the `like`+keyset shape the previous version used could not finish:
    every one of its 58 reads returned `57014 canceling statement due to
    statement timeout`. A full id-keyset walk DOES complete, at ~6.9s per
    1000 rows over 120,061 spread/home rows -- 28 minutes of scanning on the
    single heaviest-read table in the repo (643.5 GiB in get_io_audit) to
    fill 92 games.

    line_movement_flags stores the SAME slug key space and is 16,488 rows:
    the whole NCAAB list is 6 keyset pages, 2.5s, and then every line read is
    an indexed equality. That is ~700x less IO for the same answer.

    ⚠ COVERAGE LIMIT, stated rather than hidden: a game only appears here if
    it ever had a movement flag written, so this enumeration is a subset of
    the feed, not the feed. It bounds what this backfill can reach; it is
    never treated as proof a game had no line
    ([[feedback_offset_paging_on_a_nonunique_key_fabricates]]).
    """
    want = set(prefixes)
    rows, complete = _page_keyset('line_movement_flags', {'sport': 'eq.NCAAB'},
                                  'game_id')
    gids = {x['game_id'] for x in rows
            if x.get('game_id') and _slug_date(x['game_id']) in want}
    return gids, complete


def _lh_rows_for_game(gid: str) -> tuple[list, list, bool]:
    """(spread_home_rows, total_over_rows, complete) for ONE game.

    ONE side per market: close_spread is a home handicap, so the away rows
    are the same number negated, and mixing them would average +9.5 with
    -9.5 to 0. Completeness needs no ordering and no second page -- a read
    that returns fewer rows than its limit has returned everything, which is
    exactly what a keyset walk is for when the filter is not indexed and
    exactly what this filter does not need.
    """
    try:
        r = SESSION.get(f'{SB}/rest/v1/line_history', headers=H_READ,
                        timeout=90,
                        params={'game_id': f'eq.{gid}',
                                'market': 'in.(spread,total)',
                                'side': 'in.(home,over)',
                                'select': 'matchup,market,side,line,'
                                          'commence_time',
                                'limit': LH_GAME_LIMIT})
    except requests.RequestException as e:
        # A dropped socket is an INCOMPLETE read, never an empty one. Letting
        # this raise is what it did on the first 701-game pass, and returning
        # [] instead would file a live game as having no line at all.
        print(f'  ! line_history {gid} transport error: {type(e).__name__}')
        return [], [], False
    if r.status_code != 200:
        print(f'  ! line_history {gid} HTTP {r.status_code}: {r.text[:120]}')
        return [], [], False
    rows = r.json() or []
    if not isinstance(rows, list):
        return [], [], False
    if len(rows) >= LH_GAME_LIMIT:
        # Capped means there may be more, and a partial capture set can shift
        # the modal line. Refuse rather than store a number off a truncated
        # read ([[feedback_deep_offset_paging_times_out]]).
        return [], [], False
    sp = [x for x in rows if x.get('market') == 'spread']
    to = [x for x in rows if x.get('market') == 'total']
    return sp, to, True


#: Same formulas as resolve_ncaab_results.compute_outcome_patch. Duplicated
#: deliberately: that module reaches the network at import, and `plan` is
#: pure so --self-test can drive it with literals. The self-test pins both.
def _grade_spread(home_score, away_score, close_spread):
    """'home_covered' | 'away_covered' | 'push'. NCAAB: negative = home fav."""
    margin = home_score - away_score
    if margin > -close_spread:
        return 'home_covered'
    if margin < -close_spread:
        return 'away_covered'
    return 'push'


def _grade_total(home_score, away_score, close_total):
    tot = home_score + away_score
    if tot > close_total:
        return 'over'
    if tot < close_total:
        return 'under'
    return 'push'


def _disagrees(stored, ctx_val) -> bool:
    """True only when BOTH exist and differ. A NULL is a gap, not a conflict."""
    if stored is None or ctx_val is None:
        return False
    try:
        return abs(float(stored) - float(ctx_val)) > 1e-9
    except (TypeError, ValueError):
        return False


def plan(ctx_rows: list, res_rows: list, resolve,
         reconcile: bool = False) -> tuple[list, dict]:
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
        # Under --reconcile a fully-filled row is still work to do: its
        # values may DISAGREE with context, which is the case this mode
        # exists for. Skipping it here is what let the stale price stand.
        if not (need_s or need_t) and not reconcile:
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
        # Express context's numbers in the STORED row's frame before any
        # comparison. close_spread is a HOME handicap, so a reversed match
        # inverts its sign; a total is side-agnostic.
        cs_ctx = c.get('close_spread')
        cs_ctx = (-float(cs_ctx) if flipped else float(cs_ctx)) \
            if cs_ctx is not None else None
        ct_ctx = float(c['close_total']) if c.get('close_total') is not None \
            else None

        want_s = cs_ctx is not None and (
            need_s or (reconcile and _disagrees(g.get('close_spread'), cs_ctx)))
        want_t = ct_ctx is not None and (
            need_t or (reconcile and _disagrees(g.get('close_total'), ct_ctx)))

        patch = {}
        if want_s:
            patch['close_spread'] = cs_ctx
        if want_t:
            patch['close_total'] = ct_ctx
        if not patch:
            # Tell the two apart: context had nothing to give, versus it
            # agreed with what is already stored.
            stats['context_also_null' if (need_s or need_t)
                  else 'agrees_with_context'] += 1
            continue

        corrected = ((want_s and not need_s) or (want_t and not need_t))
        if corrected:
            stats['corrected_stale_value'] += 1

        # A line and the grade derived from it move together or the row
        # disagrees with itself. The resolver only ever FILLS a missing
        # grade, so a grade that is now WRONG has no other writer.
        hs, as_ = g.get('home_score'), g.get('away_score')
        if hs is not None and as_ is not None:
            # Filling a NULL grade and FLIPPING a stored one are different
            # events and must not share a counter: of the 4 grade writes in
            # the 2026-12-13 run, 2 were fills (the grade was the same under
            # either line) and only 2 were true flips. One number for both
            # reads as "4 records changed", which overstates it.
            for _f, _want, _val in (('spread_result', want_s,
                                     _grade_spread(hs, as_, cs_ctx)
                                     if want_s else None),
                                    ('total_result', want_t,
                                     _grade_total(hs, as_, ct_ctx)
                                     if want_t else None)):
                if not _want or _val == g.get(_f):
                    continue
                patch[_f] = _val
                _k = 'grade_filled' if g.get(_f) in (None, '') \
                    else 'grade_FLIPPED'
                stats[f'{_k}_{_f.split("_")[0]}'] += 1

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
                # B340 reconcile cases. An unknown name here resolves to
                # None, which routes the row to `unresolved_name` and
                # yields 0 patches -- so a "writes nothing" assertion would
                # pass VACUOUSLY. Every name a case uses must be listed.
                'Memphis': 'Memphis', 'Iowa St.': 'Iowa St.',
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
    # ══ --reconcile (2026-12-13, B340) ═══════════════════════════════
    # The real Memphis/Iowa St. row: stored ct 155.9, context 157.5, final
    # 80-76 = 156. Default mode must leave it ALONE; --reconcile must
    # correct it AND flip total_result from 'over' to 'under'.
    _mem_ctx = [{'game_date': '2026-11-02', 'away_team': 'Memphis',
                 'home_team': 'Iowa St.', 'close_spread': -15.5,
                 'close_total': 157.5}]
    def _mem_res():
        return [{'game_id': 'ncaab_20261102_Memphis_Iowa_St.',
                 'game_date': '2026-11-02', 'away_team': 'Memphis',
                 'home_team': 'Iowa St.', 'home_score': 76, 'away_score': 80,
                 'close_spread': -13.5, 'close_total': 155.9,
                 'spread_result': 'away_covered', 'total_result': 'over'}]
    p_, s_ = plan(_mem_ctx, _mem_res(), rs)
    cases.append(('default mode does NOT touch a filled row', len(p_) == 0))
    p_, s_ = plan(_mem_ctx, _mem_res(), rs, reconcile=True)
    _pt = p_[0][1] if p_ else {}
    cases.append(('reconcile corrects the stale close from context',
                  len(p_) == 1 and _pt.get('close_spread') == -15.5
                  and _pt.get('close_total') == 157.5))
    cases.append(('reconcile REGRADES the total it just moved',
                  _pt.get('total_result') == 'under'))
    cases.append(('a FLIPPED grade is counted apart from a filled one',
                  s_.get('grade_FLIPPED_total') == 1
                  and not s_.get('grade_filled_total')))
    cases.append(('a grade that does not change is not rewritten',
                  'spread_result' not in _pt))
    # A context NULL must never erase a stored number.
    p_, s_ = plan([{'game_date': '2026-11-02', 'away_team': 'Memphis',
                    'home_team': 'Iowa St.', 'close_spread': None,
                    'close_total': None}], _mem_res(), rs, reconcile=True)
    cases.append(('a context NULL never erases a stored value', len(p_) == 0))
    # Agreement is a no-op, and must be counted as agreement not as a gap.
    p_, s_ = plan([{'game_date': '2026-11-02', 'away_team': 'Memphis',
                    'home_team': 'Iowa St.', 'close_spread': -13.5,
                    'close_total': 155.9}], _mem_res(), rs, reconcile=True)
    cases.append(('agreement writes nothing and is counted as agreement',
                  len(p_) == 0 and s_.get('agrees_with_context') == 1))
    # Reversed orientation: context stores Iowa St. @ Memphis, so its +15.5
    # is the SAME market and must not be read as a disagreement.
    p_, s_ = plan([{'game_date': '2026-11-02', 'away_team': 'Iowa St.',
                    'home_team': 'Memphis', 'close_spread': 13.5,
                    'close_total': 155.9}], _mem_res(), rs, reconcile=True)
    cases.append(('a reversed row at the same number is NOT a disagreement',
                  len(p_) == 0))
    # An ungraded row (no scores) still gets its line corrected, with no grade.
    _nores = _mem_res()
    _nores[0]['home_score'] = None; _nores[0]['away_score'] = None
    _nores[0]['spread_result'] = None; _nores[0]['total_result'] = None
    p_, s_ = plan(_mem_ctx, _nores, rs, reconcile=True)
    cases.append(('no scores: line corrected, no grade invented',
                  len(p_) == 1 and p_[0][1].get('close_total') == 157.5
                  and 'total_result' not in p_[0][1]))
    # The grading formulas themselves, against the canonical semantics.
    cases.append(('push is exact, not a rounding band',
                  _grade_spread(70, 65, -5.0) == 'push'
                  and _grade_total(80, 76, 156.0) == 'push'))
    cases.append(('home fav covers only beyond the handicap',
                  _grade_spread(70, 64, -5.5) == 'home_covered'
                  and _grade_spread(70, 65, -5.5) == 'away_covered'))

    # ── the slug key space (added 2026-11-29 with the per-game fetch) ──
    p = _slug_prefixes(['2026-11-29'])
    cases.append(('ET date asks for its own UTC day AND the next',
                  p == ['20261129', '20261130']))
    cases.append(('two adjacent ET dates do not duplicate a prefix',
                  _slug_prefixes(['2026-11-28', '2026-11-29'])
                  == ['20261128', '20261129', '20261130']))
    cases.append(('a junk date is dropped, not crashed on',
                  _slug_prefixes(['not-a-date', None, '2026-11-29'])
                  == ['20261129', '20261130']))
    cases.append(('month end rolls the year/month, not the day number',
                  _slug_prefixes(['2026-12-31'])
                  == ['20261231', '20270101']))
    cases.append(('slug date parsed out of a name full of underscores',
                  _slug_date('ncaab_20261130_Montana_Arizona_St.')
                  == '20261130'))
    cases.append(('a slug with no date segment is None, not a guess',
                  _slug_date('ncaab_abc_Montana') is None
                  and _slug_date('') is None
                  and _slug_date(None) is None))
    cases.append(('an md5-keyed id is not mistaken for a slug',
                  _slug_date('a3f9c2e1b4d7') is None))
    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--season', default='2026-27')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--reconcile', action='store_true',
                    help='also correct stored values that disagree with '
                         'context (context is the close)')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    from ncaab_team_resolver import resolve

    print(f'=== backfill NCAAB result spreads · season {a.season}'
          f'{" · RECONCILE" if a.reconcile else ""} ===')
    res = _page('ncaab_game_results', {'season': f'eq.{a.season}'},
                'game_id,game_date,home_team,away_team,home_score,'
                'away_score,close_spread,close_total,'
                # needed to tell a regrade from a no-op
                'spread_result,total_result')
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
    # ⚠ AND IT IS RETENTION-TRIMMED. line_history is NOT a season archive:
    # the oldest NCAAB row on 2026-11-29 is commence_time 2026-11-15, a
    # 14-day window. 309 of the 401 result rows missing a line are older than
    # that, so this script's ceiling is 92 games, not 401. The window is
    # probed at runtime by _lh_window_start, never assumed
    # ([[feedback_a_rolling_window_outlives_the_season]]).
    # ⚠ IO. line_history is the single biggest read in this repo (643.5 GiB
    # in get_io_audit, all of it OFFSET paging over this table), and a first
    # attempt here paged 400k rows twice and never returned. The fix is not a
    # better walk, it is not walking: enumerate the slug key space from a
    # 16,488-row table and then ask line_history one indexed equality per
    # game. ~700x less IO than the id-keyset walk that does complete
    # ([[feedback_deep_offset_paging_times_out]],
    #  [[feedback_92pct_of_line_history_is_a_restatement]])
    # ══ ENUMERATE THE KEY, THEN ASK PER GAME ════════════════════════════
    # `game_id` on line_history serves EQUALITY ONLY -- see _slug_game_ids
    # for the measured cost of every other shape, including the `like`
    # prefix + keyset walk this block used to run, all 58 reads of which
    # returned `57014 canceling statement due to statement timeout`.
    need_dates = sorted({g['game_date'] for g in played
                         if g.get('close_spread') is None
                         or g.get('close_total') is None})
    # What can line_history even reach? It is retention-trimmed, so a game
    # older than the window is not "missing from the feed", it is PURGED, and
    # saying so is the difference between a gap and a defect.
    win = _lh_window_start('NCAAB')
    win_date = str(win)[:10] if win else None
    if win_date:
        reach = [d for d in need_dates if d >= win_date]
        gone = [d for d in need_dates if d < win_date]
        gaps = [g for g in played if g.get('close_spread') is None
                or g.get('close_total') is None]
        n_reach = sum(1 for g in gaps if g['game_date'] >= win_date)
        n_gone = sum(1 for g in gaps if g['game_date'] < win_date)
        print(f'  line_history holds commence_time >= {win_date} '
              f'({len(reach)} of {len(need_dates)} needed dates)')
        print(f'  reachable from line_history:     {n_reach} game(s)')
        print(f'  older than the retention window: {n_gone} game(s) across '
              f'{len(gone)} date(s) — PURGED, not absent from the feed; no '
              f'amount of reading recovers these')
        need_dates = reach
    else:
        print('  ! could not read the line_history window — asking for every '
              'needed date, and a pre-retention date will simply return 0')

    prefixes = _slug_prefixes(need_dates)
    gids, gids_ok = _slug_game_ids(prefixes)
    print(f'  dates to ask for: {len(need_dates)} -> {len(prefixes)} UTC '
          f'prefixes -> {len(gids)} slug game_ids from line_movement_flags')
    lh, lh_tot = [], []
    incomplete = []
    if not gids_ok:
        incomplete.append('line_movement_flags enumeration')
    for gid in sorted(gids):
        sp, to, ok = _lh_rows_for_game(gid)
        if not ok:
            incomplete.append(gid)
            continue
        lh.extend(sp)
        lh_tot.extend(to)
    print(f'  line_history rows: {len(lh)} spread/home · {len(lh_tot)} '
          f'total/over')
    if incomplete:
        # A truncated scan is indistinguishable from a sparse table, and
        # reasoning about one as if it were the other is how an earlier run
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

    # ══ DID THE DERIVED ROWS LAND ON THE GAMES THAT NEED THEM? ══════════
    # A derived-row COUNT is not a read: 668 rows were built and 2 games
    # filled on the first pass, and without this the number looked like
    # coverage ([[feedback_a_row_is_not_a_read]]). Printed every run so a
    # key-space drift shows up as a miss count, not as a quiet zero.
    _dk = {(d['game_date'], d['away_team'], d['home_team']): d
           for d in ctx_extra}
    _inw = [g for g in played
            if (g.get('close_spread') is None or g.get('close_total') is None)
            and (not win_date or g['game_date'] >= win_date)]
    _f = _rv = 0
    _miss = []
    _nullv = 0
    for _g in _inw:
        _a, _h = resolve(_g.get('away_team')), resolve(_g.get('home_team'))
        _d = _dk.get((_g['game_date'], _a, _h))
        if _d is not None:
            _f += 1
        else:
            _d = _dk.get((_g['game_date'], _h, _a))
            if _d is not None:
                _rv += 1
            else:
                _miss.append(_g)
                continue
        if _d.get('close_spread') is None and _d.get('close_total') is None:
            _nullv += 1
    print(f'  derived-key match on the {len(_inw)} in-window gaps: '
          f'forward {_f} · reversed {_rv} · NO MATCH {len(_miss)}'
          + (f' · matched but no line derived {_nullv}' if _nullv else ''))
    for _g in _miss[:8]:
        print(f'     no derived row: {_g["game_date"]} '
              f'{_g["away_team"][:20]:20s}@{_g["home_team"][:20]:20s} -> '
              f'{resolve(_g.get("away_team"))!r}@'
              f'{resolve(_g.get("home_team"))!r}')

    patches, stats = plan(ctx, played, resolve, reconcile=a.reconcile)
    print(f'  patchable: {len(patches)}'
          + ('  [RECONCILE: stale values corrected too]' if a.reconcile
             else '  [fill NULLs only — pass --reconcile to correct '
                  'stale values]'))
    for k in sorted(stats):
        print(f'     {k:20s} {stats[k]}')
    if not a.apply:
        for g, p, fl in patches[:10]:
            # Only say "negated" when a spread is actually in the patch;
            # the label used to print on any reversed match, including
            # total-only ones where nothing was negated.
            _tag = ''
            if fl:
                _tag = ('  (REVERSED, spread negated)'
                        if 'close_spread' in p else '  (REVERSED match)')
            print(f'  [DRY] {g["game_date"]} {g["away_team"][:18]:18s}@'
                  f'{g["home_team"][:18]:18s} {p}{_tag}')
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
