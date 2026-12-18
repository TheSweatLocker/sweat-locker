"""Promote spread / total JUICE from line_history onto <sport>_game_context.

══ WHY ═══════════════════════════════════════════════════════════════════
Every context table stores the spread and total NUMBER and no price for
either side, so a moneyline read can be priced and a side or total cannot.
Measured 2026-11-29: a whole NCAAB slate had to be handed over with "check
your book" on every spread play.

The price is not missing from the pipeline, only from the table.
line_history carries it at 100% coverage — NCAAB on 2026-11-29 held 2,599
spread rows and 2,645 total rows captured that day, every one with a `price`,
across espnbet / betmgm / draftkings / fanduel / hardrockbet.

Requires migration 20261129a_context_spread_total_juice.sql. Until that is
applied every PATCH answers PGRST204 and this script reports it and writes
nothing, rather than appearing to succeed.

══ THE JOIN ══════════════════════════════════════════════════════════════
line_history keys games as a COMPOSED SLUG (`ncaab_20261130_Montana_Arizona_St.`)
while the context tables use an md5 hash. They can never join on game_id
([[feedback_two_tables_two_key_spaces]]). The bridge is (ET date + resolved
team names), parsed from line_history.matchup
('Montana Grizzlies @ Arizona St Sun Devils') through ncaab_team_resolver,
which refuses an ambiguous name rather than guessing
([[feedback_join_on_resolved_names_not_a_composed_key]]).

⚠ ORIENTATION. `side` in line_history is 'home'/'away' in LINE HISTORY's
frame. A reversed match — 42 NCAAB neutral-site games this season are stored
in the opposite order to their context row — means its 'home' is our AWAY, so
the two prices swap. OVER/UNDER never swap
([[feedback_orientation_is_not_a_fact_at_a_neutral_site]]).

⚠ One book per row, not an average. Averaging -109 and -111 across five books
invents a price no one offers; the BEST price for each side is what a bettor
can actually take, and `close_price_book` names where.

Usage:
    python write_context_spread_juice.py --self-test
    python write_context_spread_juice.py --sport NCAAB            # dry
    python write_context_spread_juice.py --sport NCAAB --apply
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

CTX_TABLE = {
    'MLB': 'mlb_game_context', 'NFL': 'nfl_game_context',
    'NCAAF': 'ncaaf_game_context', 'NCAAB': 'ncaab_game_context',
}

# ══ 2026-12-17 · FOOTBALL LINES ARE CAPTURED DAYS BEFORE THE GAME ═══════
# The line_history lookback used to start at {game_date}T00:00Z, which is
# right for a sport that posts and plays the same day. Football does not:
# measured 2026-12-17, a 12-30 bowl game already had captures stamped
# 12-18T04:16, and a 12-26 date joined 5/5 context games but found
# **0 line_history rows** inside the window -- so NCAAF showed 978 context
# rows with a close spread and ZERO with its price, and every NCAAF spread
# and total ROI was computed at an assumed -110.
#
# Widening is safe rather than sloppy for two measured reasons:
#   1. line_history game_id embeds its own date (`ncaaf_20261219_Away_Home`),
#      and rows are grouped BY game_id, so a wider window cannot mix one
#      game's prices into another's.
#   2. best_prices() keeps only the LATEST capture per (market, side, book),
#      so the price that survives is the one closest to kickoff -- the
#      actual close -- not the oldest in the window.
#
# Post-kickoff contamination is not a risk here either: the football
# pullers gate on is_pregame(), so football line_history holds pre-kickoff
# captures only. NCAAB/NBA/NHL keep the old same-day window (0), where
# captures DO land after tip (51.8% of NCAAB spread captures) and a wider
# window would reach them.
LOOKBACK_DAYS = {
    'NFL': 21, 'NCAAF': 21,
    'NBA': 'nba_game_context', 'NHL': 'nhl_game_context',
}


def _better(a, b):
    """The friendlier American price of two. None loses to anything."""
    if a is None:
        return b
    if b is None:
        return a
    return a if float(a) > float(b) else b


def best_prices(rows: list) -> dict:
    """{('spread'|'total', side): (price, book)} taking the BEST per side.

    `rows` are line_history rows for ONE game. Only the latest capture per
    (market, side, book) counts, so an earlier worse number cannot win on a
    book that has since moved ([[feedback_market_refreshes_the_pick_does_not]]).
    """
    latest: dict = {}
    for r in rows:
        mkt = str(r.get('market') or '').lower()
        side = str(r.get('side') or '').lower()
        if mkt not in ('spread', 'total') or not side:
            continue
        if r.get('price') is None:
            continue
        k = (mkt, side, r.get('book'))
        ts = str(r.get('captured_at') or '')
        if k not in latest or ts > latest[k][0]:
            latest[k] = (ts, r)
    out: dict = {}
    for (mkt, side, book), (_ts, r) in latest.items():
        k = (mkt, side)
        cur = out.get(k)
        if cur is None or _better(r['price'], cur[0]) == r['price']:
            out[k] = (r['price'], book)
    return out


def build_patch(best: dict, flipped: bool) -> dict:
    """Context columns from best_prices output, honouring orientation."""
    patch: dict = {}
    h_key = ('spread', 'away' if flipped else 'home')
    a_key = ('spread', 'home' if flipped else 'away')
    if h_key in best:
        patch['close_spread_home_price'] = int(round(float(best[h_key][0])))
    if a_key in best:
        patch['close_spread_away_price'] = int(round(float(best[a_key][0])))
    for side, col in (('over', 'close_total_over_price'),
                      ('under', 'close_total_under_price')):
        if ('total', side) in best:
            patch[col] = int(round(float(best[('total', side)][0])))
    books = {b for (_m, _s), (_p, b) in best.items() if b}
    if books:
        patch['close_price_book'] = (sorted(books)[0] if len(books) == 1
                                     else 'best-of:' + ','.join(sorted(books)))
    return patch


def _parse_matchup(m: str) -> tuple:
    """('Away Name @ Home Name') -> (away_raw, home_raw) or (None, None)."""
    if not m or '@' not in str(m):
        return None, None
    a, h = str(m).split('@', 1)
    return a.strip(), h.strip()


def _self_test() -> int:
    cases = []
    rows = [
        {'market': 'spread', 'side': 'home', 'price': -109, 'book': 'dk',
         'captured_at': '2026-11-29T10:00:00'},
        {'market': 'spread', 'side': 'home', 'price': -105, 'book': 'mgm',
         'captured_at': '2026-11-29T10:00:00'},
        {'market': 'spread', 'side': 'away', 'price': -111, 'book': 'dk',
         'captured_at': '2026-11-29T10:00:00'},
        {'market': 'total', 'side': 'over', 'price': -110, 'book': 'dk',
         'captured_at': '2026-11-29T10:00:00'},
        {'market': 'total', 'side': 'under', 'price': 100, 'book': 'fd',
         'captured_at': '2026-11-29T10:00:00'},
    ]
    b = best_prices(rows)
    cases.append(('best price per side wins',
                  b[('spread', 'home')][0] == -105
                  and b[('spread', 'home')][1] == 'mgm'))
    p = build_patch(b, flipped=False)
    cases.append(('forward maps home->home',
                  p['close_spread_home_price'] == -105
                  and p['close_spread_away_price'] == -111))
    pf = build_patch(b, flipped=True)
    cases.append(('REVERSED swaps the two spread prices',
                  pf['close_spread_home_price'] == -111
                  and pf['close_spread_away_price'] == -105))
    cases.append(('over/under never swap',
                  p['close_total_over_price'] == -110
                  and pf['close_total_over_price'] == -110
                  and pf['close_total_under_price'] == 100))
    # a later capture on the same book must win
    rows2 = rows + [{'market': 'spread', 'side': 'home', 'price': -130,
                     'book': 'mgm', 'captured_at': '2026-11-29T18:00:00'}]
    b2 = best_prices(rows2)
    cases.append(('latest capture per book wins, even if worse',
                  b2[('spread', 'home')][0] == -109))
    # a row with no price is ignored, not written as 0
    b3 = best_prices([{'market': 'spread', 'side': 'home', 'price': None,
                       'book': 'dk', 'captured_at': '2026-11-29T10:00:00'}])
    cases.append(('null price contributes nothing', b3 == {}))
    cases.append(('empty best -> empty patch', build_patch({}, False) == {}))
    cases.append(('matchup parses',
                  _parse_matchup('Montana Grizzlies @ Arizona St Sun Devils')
                  == ('Montana Grizzlies', 'Arizona St Sun Devils')))
    cases.append(('matchup without @ refuses',
                  _parse_matchup('Montana Grizzlies') == (None, None)))
    cases.append(('_better prefers the friendlier number',
                  _better(-120, -105) == -105 and _better(None, -110) == -110
                  and _better(110, -105) == 110))
    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def _page(table: str, params: dict, cols: str, cap: int = 120000) -> list:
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default='NCAAB', choices=list(CTX_TABLE))
    ap.add_argument('--date', default=None, help='YYYY-MM-DD (default ET today)')
    ap.add_argument('--lookback-days', type=int, default=None,
                    help='days before game_date to scan line_history '
                         '(default: 21 for football, 0 elsewhere)')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    import datetime as dt
    date = a.date or (dt.datetime.now(dt.timezone.utc)
                      - dt.timedelta(hours=5)).strftime('%Y-%m-%d')
    tbl = CTX_TABLE[a.sport]
    print(f'=== context spread/total juice · {a.sport} · {date} ===')

    if a.sport == 'NCAAB':
        from ncaab_team_resolver import resolve
    elif a.sport == 'NCAAF':
        # ══ 2026-12-17 · THE SECOND HALF OF THE NCAAF PRICE GAP ══
        # Widening the lookback got 15,552 rows to the join and still wrote
        # nothing: every game landed in `no_context_row`. line_history's
        # `matchup` carries Odds API FULL names ("Minnesota Golden Gophers
        # @ UCF Knights") while ncaaf_game_context stores canonical short
        # names ("Minnesota", "UCF"), and NCAAF's resolver here was the
        # identity function -- so nothing could ever match.
        #
        # ncaaf_team_aliases already holds the mapping (2,871 variants) and
        # ncaaf_odds_pull.load_alias_map already reads it; reusing that is
        # one query and no new source of truth. A name already canonical
        # passes through unchanged.
        from ncaaf_odds_pull import load_alias_map
        _ncaaf_aliases = load_alias_map()
        print(f'  alias map: {len(_ncaaf_aliases)} name variants')

        def resolve(n):
            # ══ RESOLVE TO A FIXED POINT, BOTH SIDES ══
            # 2026-12-18. One game survived every other fix:
            # 12-21 Appalachian State @ Middle Tennessee, which HAD a -112
            # spread capture and still landed in `no_context_row`.
            #
            # The map is applied to the CONTEXT side as well as the
            # matchup side, and a single hop is not symmetric:
            #   matchup  'Appalachian State Mountaineers' -> 'Appalachian State'
            #   context  'Appalachian State'              -> 'App State'
            # because 'Appalachian State' is itself an alt_name of the
            # canonical 'App State'. One hop from each side therefore ends
            # on two DIFFERENT names and the join misses.
            #
            # Following the chain to a fixed point makes both sides agree:
            # 'Appalachian State Mountaineers' -> 'Appalachian State' ->
            # 'App State', and the context side -> 'App State' too. Names
            # already canonical (no entry) are returned unchanged. The hop
            # cap stops a cycle in the alias data from hanging the run.
            # And the chain can CYCLE. ncaaf_team_aliases lists
            # 'Appalachian State' -> 'App State' AND 'App State' ->
            # 'Appalachian State', so no fixed point exists and simply
            # capping the hops makes the answer depend on where you
            # started (an even number of hops from the matchup side, an
            # odd number from the context side -- the two sides landed on
            # opposite members of the same cycle). On a cycle, both sides
            # must agree on ONE representative, so take the
            # lexicographically smallest member of the cycle.
            if not n:
                return None
            n = str(n).strip()
            seen = [n]
            while True:
                nxt = _ncaaf_aliases.get(seen[-1])
                if not nxt or nxt == seen[-1]:
                    return seen[-1] or None
                if nxt in seen:
                    cycle = seen[seen.index(nxt):]
                    return min(cycle) or None
                seen.append(nxt)
                if len(seen) > 12:          # pathological data; stop
                    return seen[-1] or None
    else:
        def resolve(n):
            return (str(n).strip() or None) if n else None

    ctx = _page(tbl, {'game_date': f'eq.{date}'},
                'game_id,home_team,away_team')
    if not ctx:
        print('  no context rows on that date')
        return 0
    idx: dict = {}
    pairs = []
    for c in ctx:
        aw, hm = resolve(c.get('away_team')), resolve(c.get('home_team'))
        if not (aw and hm):
            continue
        pairs.append((c, aw, hm))
        idx.setdefault((aw, hm), (c, False))
    for c, aw, hm in pairs:
        idx.setdefault((hm, aw), (c, True))
    print(f'  context games {len(ctx)} · joinable {len(pairs)}')

    back = (a.lookback_days if a.lookback_days is not None
            else LOOKBACK_DAYS.get(a.sport, 0))
    floor = (dt.datetime.strptime(date, '%Y-%m-%d')
             - dt.timedelta(days=back)).strftime('%Y-%m-%d')
    lh = _page('line_history',
               {'sport': f'eq.{a.sport}',
                'captured_at': f'gte.{floor}T00:00:00',
                'market': 'in.(spread,total)'},
               'game_id,matchup,market,side,line,price,book,captured_at')
    print(f'  line_history spread/total rows since {floor}T00:00Z '
          f'(lookback {back}d): {len(lh)}')
    # ══ 2026-12-17 · A WIDER WINDOW LETS A NAME KEY COLLIDE ═══════════
    # Caught on the first --apply run: 2026-12-18 had 4 context games and
    # wrote 5 patches. The join index below is keyed on (away, home) NAMES
    # ONLY, so once the lookback spans more than one slate, a DIFFERENT
    # date's game between the same two teams matches this date's context
    # row and overwrites its price with the wrong game's number. With the
    # old same-day window this was impossible, so widening the window
    # without pinning the date would have quietly traded one bug for a
    # worse one -- a wrong price reads as a real price.
    #
    # line_history's game_id embeds its own date (`ncaaf_20261226_A_B`), so
    # the date is checked straight off the key. A game_id that does not
    # have that shape is NOT dropped: the filter must never silently
    # discard a sport whose keys are composed some other way.
    _want_day = date.replace('-', '')

    def _day_of(gid: str):
        parts = str(gid or '').split('_')
        for seg in parts[1:3]:
            if len(seg) == 8 and seg.isdigit():
                return seg
        return None

    by_game = collections.defaultdict(list)
    _offslate = 0
    for r in lh:
        gid = r.get('game_id')
        d = _day_of(gid)
        if d is not None and d != _want_day:
            _offslate += 1
            continue
        by_game[gid].append(r)
    if _offslate:
        print(f'  dropped {_offslate} line_history row(s) from other slates '
              f'(game_id date != {_want_day})')

    stats = collections.Counter()
    patches = []
    for gid, rows in by_game.items():
        aw_raw, hm_raw = _parse_matchup(rows[0].get('matchup'))
        if not (aw_raw and hm_raw):
            stats['unparsable_matchup'] += 1
            continue
        aw, hm = resolve(aw_raw), resolve(hm_raw)
        if not (aw and hm):
            stats['unresolved_name'] += 1
            continue
        hit = idx.get((aw, hm))
        if not hit:
            stats['no_context_row'] += 1
            continue
        c, flipped = hit
        best = best_prices(rows)
        patch = build_patch(best, flipped)
        if not patch:
            stats['no_usable_price'] += 1
            continue
        ts = max((str(r.get('captured_at') or '') for r in rows), default='')
        if ts:
            patch['close_price_captured_at'] = ts
        stats['flipped' if flipped else 'forward'] += 1
        patches.append((c, patch))

    print(f'  games with a price to write: {len(patches)}')
    for k in sorted(stats):
        print(f'     {k:22s} {stats[k]}')
    if not a.apply:
        for c, p in patches[:10]:
            print(f"  [DRY] {c['away_team'][:20]:20s}@{c['home_team'][:20]:20s} "
                  f"H={p.get('close_spread_home_price')} "
                  f"A={p.get('close_spread_away_price')} "
                  f"O={p.get('close_total_over_price')} "
                  f"U={p.get('close_total_under_price')} "
                  f"[{p.get('close_price_book')}]")
        print('\n  pass --apply to write')
        return 0

    # ══ DEGRADE PER COLUMN, NOT PER PATCH ══════════════════════════════
    # A PATCH naming ONE column the table lacks is rejected WHOLE — all six
    # fields are dropped, not just the missing one. Measured 2026-11-29:
    # nba_game_context already carried the four price columns but not
    # close_price_book / close_price_captured_at, so an all-or-nothing write
    # stored nothing for NBA when it could have stored the four prices that
    # matter. Same strip-retry enrich_team_trends uses for *_pushes
    # ([[feedback_fallback_select_must_degrade_per_column]]).
    #
    # The missing names are discovered once from the first rejection and
    # dropped from every later patch, so this costs one extra request total,
    # not one per game. If stripping leaves nothing, say so and stop rather
    # than loop reporting success on empty writes.
    absent: set = set()
    ok = 0
    skipped = 0
    for c, p in patches:
        body = {k: v for k, v in p.items() if k not in absent}
        if not body:
            skipped += 1
            continue
        for _attempt in range(3):
            r = requests.patch(f'{SB}/rest/v1/{tbl}', headers=H_WRITE,
                               params={'game_id': f'eq.{c["game_id"]}'},
                               json=body, timeout=30)
            if r.status_code in (200, 204):
                ok += 1
                break
            if 'PGRST204' not in r.text and '42703' not in r.text:
                print(f'  ! {c["game_id"][:12]} HTTP {r.status_code} '
                      f'{r.text[:120]}')
                break
            # PostgREST names the offending column in the message.
            missing = [k for k in body
                       if f"'{k}'" in r.text or f'"{k}"' in r.text]
            if not missing:
                print(f'  ! {c["game_id"][:12]} column rejected but not '
                      f'named, cannot strip: {r.text[:140]}')
                break
            absent.update(missing)
            body = {k: v for k, v in body.items() if k not in absent}
            if not body:
                skipped += 1
                break
    if absent:
        print(f'  ⚠ {len(absent)} column(s) do not exist on {tbl} and were '
              f'stripped: {", ".join(sorted(absent))}')
        print('    apply supabase/migrations/'
              '20261129a_context_spread_total_juice.sql to stop losing them')
    print(f'  wrote {ok}/{len(patches)}'
          + (f' · {skipped} skipped (every column stripped)' if skipped else ''))
    if ok == 0:
        print('  ⛔ nothing was written — none of the juice columns exist on '
              f'{tbl} yet')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
