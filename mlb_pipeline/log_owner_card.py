#!/usr/bin/env python3
"""Publish Andy's own factor card to the record, with his tiers, pre-tip only.

Andy, 2026-12-07, after I kept three of his plays off the Sweat Card and
talked him out of a fourth -- all of which won:
"I want to ensure we are maintaining all data and evidence from these factor
cards and my interpretations so we can continue to monitor and improve."

== WHY THIS EXISTS ======================================================
His card went 14-6 on 12-06 and 7-0 on 12-07 (one game pending), pooled
21-6 / +47.37% ROI / 2SE 30.93% -- the first thing measured in this repo
that clears its own noise band on plays selected and priced in advance.
Most of those plays have NO receipt, because I filtered them out on a
threshold of my own invention and by the time it was settled the games were
final. A play without a receipt cannot be graded, so that record exists only
in chat.

That cannot happen again, so this tool exists and has exactly one job:
take the owner's declared plays, VERIFY each one against the DB, and write
it to public_receipts under his tier.

== WHAT IT REFUSES =====================================================
  * A game that has already started. A receipt created after tip is a
    backdated pick, and no amount of being right makes it evidence. This is
    the only hard refusal and --force does not override it.
  * A fixture that does not resolve to exactly one game on that date.
  * A line that is not the one on offer: the stated line must match the
    stored close, or a real per-book line in line_history, within 0.5.
  * A price outside -300..+150 (the standing band), unless --allow-price.
  * A duplicate (same game, market, side) already on the surface.

It does NOT second-guess the pick. My job is to prove the tuple is real and
takeable and to say what the risk is; it is not to veto his play on a
threshold I have not measured. The one I did use -- both factor gaps >= 3.0
-- turned out to select the WORSE half: thin-gap dogs ran 20-12 (62.5%)
against 12-17 (41.4%) for wide-gap dogs on 309 clean rows.

Usage:
    python log_owner_card.py --self-test
    python log_owner_card.py --card card.json --dry-run
    python log_owner_card.py --card card.json --apply

card.json:
    {"date": "2026-12-08",
     "plays": [{"tier": "T1", "team": "Indiana", "opp": "Iowa",
                "market": "spread", "line": 1.5, "price": -105,
                "books": ["betmgm", "hardrockbet"],
                "why": "FT gap 8.9, OREB 43.2 vs 35.9, dog"}]}
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_env = HERE / '.env'
if _env.exists():
    for _l in _env.read_text(encoding='utf-8', errors='ignore').split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
HW = {**H, 'Content-Type': 'application/json',
      'Prefer': 'return=representation'}

CTX = {'NCAAB': 'ncaab_game_context', 'NBA': 'nba_game_context',
       'NHL': 'nhl_game_context', 'NFL': 'nfl_game_context',
       'NCAAF': 'ncaaf_game_context'}
START_COL = {'NCAAB': 'game_time_et', 'NFL': 'game_time_et',
             'NCAAF': 'game_time_et', 'NBA': 'commence_time_utc',
             'NHL': 'commence_time'}
PRICE_MIN, PRICE_MAX = -300.0, 150.0
LINE_TOL = 0.5


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def iso(s):
    try:
        t = dt.datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (ValueError, AttributeError, TypeError):
        return None
    return t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t


def side_of(ctx, team):
    """'HOME' | 'AWAY' | None for the team as this context row names it."""
    if str(ctx.get('home_team') or '') == team:
        return 'HOME'
    if str(ctx.get('away_team') or '') == team:
        return 'AWAY'
    return None


# ══ 2026-12-13 · FOOTBALL SIGNS close_spread THE OTHER WAY ════════════
# NCAAB/NBA/NHL store close_spread as a HOME HANDICAP: negative means the
# home team is favoured, so the home side's line IS close_spread.
# NFL/NCAAF store the OPPOSITE: POSITIVE means the home team is favoured.
# Measured 12-13 on all four of Andy's NFL plays -- every one was refused
# with the stored close inverted by exactly this flip:
#     ATL @ CLE  close +3.0   -> CLE -3     (refused as "neither +3.0")
#     KC  @ CIN  close -2.5   -> KC  -2.5   (refused as "neither +2.5")
#     TEN @ DET  close +9.5   -> TEN +9.5   (refused as "neither -9.5")
# So the logger could never verify an NFL or NCAAF spread: the sign test
# rejected the correct line 100% of the time and would have ACCEPTED the
# wrong side at the same number. [[feedback_football_and_the_rest_name_columns_differently]]
HOME_HANDICAP_SPORTS = frozenset({'NCAAB', 'NBA', 'NHL'})
FAV_POSITIVE_SPORTS = frozenset({'NFL', 'NCAAF'})


def expected_line(ctx, side, market, sport='NCAAB'):
    """The stored close for that side, in the side's own sign.

    NCAAB/NBA/NHL close_spread is a HOME HANDICAP; NFL/NCAAF close_spread
    is POSITIVE when the home team is favoured. See the block above.
    """
    sport = str(sport or 'NCAAB').upper()
    if market == 'spread':
        cs = f(ctx.get('close_spread'))
        if cs is None:
            return None
        if sport in FAV_POSITIVE_SPORTS:
            cs = -cs            # into a home handicap
        elif sport not in HOME_HANDICAP_SPORTS:
            return None         # unknown convention -> refuse, never guess
        return cs if side == 'HOME' else -cs
    if market == 'total':
        return f(ctx.get('close_total'))
    return None


def _odds_int(v):
    """American odds as an int, or None. public_receipts.pick_odds is int."""
    x = f(v)
    return None if x is None else int(round(x))


def verify(play, ctx_rows, book_lines, now):
    """-> (ok, side, reasons). Never writes. Never raises."""
    bad = []
    team = str(play.get('team') or '').strip()
    opp = str(play.get('opp') or '').strip()
    market = str(play.get('market') or 'spread').lower()
    line = f(play.get('line'))
    price = f(play.get('price'))

    hits = [c for c in ctx_rows
            if {str(c.get('home_team')), str(c.get('away_team'))} == {team, opp}]
    if len(hits) != 1:
        return False, None, [f'fixture matched {len(hits)} games on that date '
                             f'({team} vs {opp}) -- never guessed at']
    c = hits[0]
    side = side_of(c, team)
    if side is None:
        return False, None, [f'{team} is not a participant in the matched row']

    # the ONE hard refusal
    st = iso(c.get(START_COL.get(str(play.get('sport') or 'NCAAB').upper(),
                                 'game_time_et')))
    if st is None:
        bad.append('no start time on the context row -- cannot prove pre-tip')
    elif now >= st:
        bad.append(f'GAME HAS STARTED ({st.isoformat()[:16]}Z) -- a receipt '
                   f'now would be a backdated pick')

    if price is None:
        bad.append('no price given')
    elif not (PRICE_MIN <= price <= PRICE_MAX):
        bad.append(f'price {price:+.0f} is outside the {PRICE_MIN:+.0f}..'
                   f'{PRICE_MAX:+.0f} band')

    if line is None and market in ('spread', 'total'):
        bad.append('no line given')
    elif market in ('spread', 'total'):
        exp = expected_line(c, side, market, play.get('sport') or 'NCAAB')
        offered = [bl for bl in book_lines.get(str(c.get('game_id')), [])
                   if bl[0] == market and bl[1] == side.lower()]
        near_close = exp is not None and abs(line - exp) <= LINE_TOL
        near_book = any(abs(line - bl[2]) <= 1e-9 for bl in offered)
        if not (near_close or near_book):
            bad.append(f'line {line:+.1f} matches neither the stored close '
                       f'({exp if exp is None else format(exp, "+.1f")}) nor '
                       f'any per-book line '
                       f'({sorted({bl[2] for bl in offered}) or "none found"})')
    return (not bad), side, bad


def fetch_day(sport, date):
    ctx = requests.get(f'{SB}/rest/v1/{CTX[sport]}', headers=H, timeout=180,
                       params={'select': '*', 'game_date': f'eq.{date}',
                               'limit': '400'}).json()
    if not isinstance(ctx, list):
        raise SystemExit(f'context read failed: {str(ctx)[:160]}')

    # ══ 2026-12-13 · NFL KICKOFF LIVES IN A DIFFERENT TABLE ═══════════
    # START_COL maps NFL -> 'game_time_et', but nfl_game_context HAS NO
    # SUCH COLUMN (confirmed 12-13: selecting it 400s). So every NFL play
    # was refused "no start time on the context row -- cannot prove
    # pre-tip" -- the pre-tip gate could never pass, which means it was
    # not protecting anything, it was just blocking the sport.
    #
    # nfl_game_results.gametime IS the kickoff, present pre-game while
    # scores are still NULL (12-13: 13 rows, all four of Andy's games at
    # 2026-12-13T18:00:00Z). Attach it under the name START_COL expects
    # so the gate does REAL work instead of failing open or shut.
    if sport == 'NFL':
        try:
            res = requests.get(
                f'{SB}/rest/v1/nfl_game_results', headers=H, timeout=120,
                params={'select': 'game_date,gametime,home_team,away_team',
                        'game_date': f'eq.{date}', 'limit': '400'}).json()
            kick = {(str(r.get('away_team')), str(r.get('home_team'))):
                    r.get('gametime')
                    for r in (res if isinstance(res, list) else [])}
            hit = 0
            for c in ctx:
                k = kick.get((str(c.get('away_team')), str(c.get('home_team'))))
                if k and not c.get('game_time_et'):
                    c['game_time_et'] = k
                    hit += 1
            print(f'  NFL kickoffs joined from nfl_game_results: '
                  f'{hit}/{len(ctx)}')
        except Exception as e:                             # noqa: BLE001
            # Leave the gate to refuse rather than inventing a time.
            print(f'  WARN: NFL kickoff join failed ({e}) -- '
                  f'plays will refuse on "no start time"')
    return ctx


def fetch_books(sport, date, ctx_rows):
    """{context game_id: [(market, side, line, price, book)]} via the resolver."""
    out: dict = {}
    if sport != 'NCAAB':
        return out
    try:
        from ncaab_team_resolver import resolve
        from write_context_spread_juice import _parse_matchup
    except Exception:                                      # noqa: BLE001
        return out
    idx = {}
    for c in ctx_rows:
        a, h = resolve(c.get('away_team')), resolve(c.get('home_team'))
        if a and h:
            idx.setdefault((a, h), (c['game_id'], False))
    for c in ctx_rows:
        a, h = resolve(c.get('away_team')), resolve(c.get('home_team'))
        if a and h:
            idx.setdefault((h, a), (c['game_id'], True))
    rows, last = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/line_history', headers=H, timeout=180,
                         params={'select': 'id,game_id,matchup,market,side,'
                                           'line,price,book,captured_at',
                                 'sport': f'eq.{sport}',
                                 'captured_at': f'gte.{date}T00:00:00',
                                 'id': f'gt.{last}', 'order': 'id.asc',
                                 'limit': '1000'}).json()
        if not isinstance(r, list) or not r:
            break
        rows += r
        last = r[-1]['id']
        if len(r) < 1000:
            break
    for r in rows:
        a, h = _parse_matchup(r.get('matchup'))
        if not (a and h):
            continue
        a, h = resolve(a), resolve(h)
        hit = idx.get((a, h))
        if not hit:
            continue
        gid, flipped = hit
        mkt = str(r.get('market') or '').lower()
        sd = str(r.get('side') or '').lower()
        if mkt == 'spread' and flipped:
            sd = 'away' if sd == 'home' else 'home'
        ln, px = f(r.get('line')), f(r.get('price'))
        if ln is None:
            continue
        out.setdefault(gid, []).append((mkt, sd, ln, px, r.get('book')))
    return out


def run(card_path, apply, allow_price):
    card = json.loads(Path(card_path).read_text(encoding='utf-8'))
    date = str(card.get('date') or '')
    plays = card.get('plays') or []
    now = dt.datetime.now(dt.timezone.utc)
    print(f"=== owner card · {date} · {len(plays)} play(s) · "
          f"{'APPLY' if apply else 'DRY RUN'} ===")
    by_sport = {}
    for p in plays:
        by_sport.setdefault(str(p.get('sport') or 'NCAAB').upper(), []).append(p)
    ok_rows, refused = [], []
    for sport, ps in by_sport.items():
        ctx_rows = fetch_day(sport, date)
        books = fetch_books(sport, date, ctx_rows)
        print(f'  {sport}: {len(ctx_rows)} context row(s), per-book lines on '
              f'{len(books)} game(s)')
        for p in ps:
            ok, side, bad = verify(dict(p, sport=sport), ctx_rows, books, now)
            if allow_price:
                bad = [b for b in bad if 'outside the' not in b]
                ok = not bad
            nm = f"{p.get('team')} {f(p.get('line')):+g}" if f(p.get('line')) \
                is not None else str(p.get('team'))
            if ok:
                c = [x for x in ctx_rows
                     if {str(x.get('home_team')), str(x.get('away_team'))}
                     == {str(p.get('team')), str(p.get('opp'))}][0]
                ok_rows.append((p, sport, side, c))
                print(f'    OK      [{p.get("tier","?"):3}] {nm:30} '
                      f'{f(p.get("price")):+.0f}')
            else:
                refused.append((p, bad))
                print(f'    REFUSED [{p.get("tier","?"):3}] {nm:30}')
                for b in bad:
                    print(f'              - {b}')
    print(f'{chr(10)}  verified {len(ok_rows)} · refused {len(refused)}')
    if not apply:
        print('  [DRY RUN] nothing written')
        return 1 if refused else 0
    wrote = 0
    for p, sport, side, c in ok_rows:
        tier = str(p.get('tier') or 'OWNER')
        for surface in (p.get('surfaces') or ['sweat_card', 'sharp_card']):
            row = {
                'sport': sport, 'surface': surface,
                'market': str(p.get('market') or 'spread').lower(),
                'game_date': str(c.get('game_date')),
                'pick_side': side, 'pick_line': f(p.get('line')),
                # 2026-12-08: public_receipts.pick_odds is an INTEGER column.
                # f() returns a float, so every POST came back 400
                # (22P02: invalid input syntax for type integer "-102.0")
                # and the card wrote 0 of 16 receipts -- while --dry-run
                # reported 16/16 OK, because a dry run never POSTs. A
                # verifier that cannot fail the way the writer fails is
                # not a rehearsal. American odds are whole numbers.
                'pick_odds': _odds_int(p.get('price')),
                'matchup': f"{c.get('away_team')} @ {c.get('home_team')}",
                # 2026-12-08: this formatted line unconditionally and
                # raised TypeError on a MONEYLINE play, where verify()
                # deliberately requires no line. An ml pick's label is the
                # team and the market, not a phantom handicap.
                'pick_label': (f"{p.get('team')} ML"
                               if f(p.get('line')) is None
                               else f"{p.get('team')} {f(p.get('line')):+g}"),
                'tier': 'COVERAGE', 'conviction': c.get('sweat_score'),
                'source_table': CTX[sport],
                'source_id': f"owner:{p.get('market','spread')}:"
                             f"{c.get('game_id')}:{surface}",
                'game_id': c.get('game_id'), 'capture_mode': 'live',
                'audit': {'captured_by': 'log_owner_card',
                          'owner_tier': tier,
                          'declared_by': 'Andy',
                          'why': p.get('why'),
                          'books': p.get('books'),
                          'verified_pre_tip': True},
            }
            r = requests.post(f'{SB}/rest/v1/public_receipts', headers=HW,
                              timeout=180, data=json.dumps(row))
            if r.status_code in (200, 201):
                wrote += 1
                print(f'    wrote {surface:11} {row["pick_label"]:28} '
                      f'id {r.json()[0]["id"]}')
            else:
                print(f'    !! {surface} {row["pick_label"]}: '
                      f'HTTP {r.status_code} {r.text[:120]}')
    print(f'{chr(10)}  receipts written: {wrote}')
    return 1 if refused else 0


def self_test() -> int:
    c = []
    now = dt.datetime(2026, 12, 8, 18, 0, tzinfo=dt.timezone.utc)
    ctx = [{'game_id': 'g1', 'game_date': '2026-12-08', 'home_team': 'Iowa',
            'away_team': 'Indiana', 'close_spread': -1.5, 'close_total': 140.5,
            'game_time_et': '2026-12-09T00:00:00+00:00', 'sweat_score': 62},
           {'game_id': 'g2', 'game_date': '2026-12-08', 'home_team': 'Duke',
            'away_team': 'Georgia', 'close_spread': -12.5,
            'game_time_et': '2026-12-08T17:00:00+00:00'}]
    books = {'g1': [('spread', 'away', 2.0, -110, 'hardrockbet')]}

    ok, side, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                            'line': 1.5, 'price': -105}, ctx, books, now)
    c.append((ok and side == 'AWAY', f'a valid pre-tip play passes ({bad})'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                         'line': 2.0, 'price': -110}, ctx, books, now)
    c.append((ok, 'a per-book line that beats the close is accepted'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                         'line': 6.5, 'price': -110}, ctx, books, now)
    c.append((not ok and any('matches neither' in b for b in bad),
              'a line nobody offers is refused'))
    ok, _, bad = verify({'team': 'Georgia', 'opp': 'Duke', 'market': 'spread',
                         'line': 12.5, 'price': -110}, ctx, books, now)
    c.append((not ok and any('HAS STARTED' in b for b in bad),
              'a started game is refused -- the one hard rule'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                         'line': 1.5, 'price': -400}, ctx, books, now)
    c.append((not ok and any('outside the' in b for b in bad),
              'a price past -300 is refused'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Nebraska',
                         'market': 'spread', 'line': 1.5, 'price': -105},
                        ctx, books, now)
    c.append((not ok and any('matched 0 games' in b for b in bad),
              'an unmatched fixture is refused, never guessed'))
    # the home handicap, both directions
    c.append((expected_line(ctx[0], 'HOME', 'spread') == -1.5
              and expected_line(ctx[0], 'AWAY', 'spread') == 1.5,
              'close_spread is a HOME handicap and the away line is its '
              'negation'))
    c.append((side_of(ctx[0], 'Iowa') == 'HOME'
              and side_of(ctx[0], 'Indiana') == 'AWAY'
              and side_of(ctx[0], 'Ohio St.') is None,
              'side_of resolves both teams and refuses a third'))
    # a thin factor gap must NOT be a reason to refuse: measured 20-12
    # (62.5%) for thin-gap dogs vs 12-17 (41.4%) for wide-gap dogs
    src = Path(__file__).read_text(encoding='utf-8')
    import ast
    tree = ast.parse(src)
    fn = [n for n in ast.walk(tree)
          if isinstance(n, ast.FunctionDef) and n.name == 'verify'][0]
    names = {x.id for x in ast.walk(fn) if isinstance(x, ast.Name)} | \
            {x.attr for x in ast.walk(fn) if isinstance(x, ast.Attribute)}
    c.append((not ({'ftr_o', 'or_o', 'gap', 'threshold'} & names),
              'verify() does NOT look at factor gaps -- it proves the tuple, '
              'it does not grade the opinion'))
    c.append((iso(None) is None and iso('nope') is None,
              'a bad timestamp is None, not a crash'))

    bad_n = [m for ok_, m in c if not ok_]
    for ok_, m in c:
        print(('  ok   ' if ok_ else '  FAIL ') + m)
    print(f'{len(c) - len(bad_n)}/{len(c)} self-test checks pass')
    return 1 if bad_n else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--card')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--allow-price', action='store_true',
                    help='permit a price outside -300..+150')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.card:
        ap.error('--card is required')
    return run(a.card, a.apply and not a.dry_run, a.allow_price)


if __name__ == '__main__':
    raise SystemExit(main())
