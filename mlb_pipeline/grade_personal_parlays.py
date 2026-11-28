#!/usr/bin/env python3
"""Grade Andy's PERSONAL parlay tickets from docs/personal_parlays.json.

== WHY THIS EXISTS (2026-11-28) ==========================================
Andy asked me to track the 11-27 three-leg NCAAB parlay and I did not write
it down, so the next morning I had to reconstruct it from results and my own
chat messages. That works once; it does not survive a week, and it cannot
survive me being wrong about what I recommended. The ticket now gets logged
at recommendation time and graded from the DB.

NOT A PUBLISHED SURFACE. These tickets are deliberately NOT written to
public_receipts. A personal parlay must never land in a surface record --
the Sweat Card, The Sharp, the ledger and POTD all compute from
public_receipts, and one hand-built ticket in there would silently change a
published record ([[feedback_a_record_is_a_count_verify_the_denominator]]).

HOW A LEG IS RESOLVED, AND WHY NOT BY game_id
A leg is {sport, game_date, team, quoted_price}. The grader finds the
results row for that date that CONTAINS the team on either side and compares
the two scores. That is orientation-independent on purpose: the context and
results tables have already disagreed about which team is home (North Texas
on 11-27 reads HOME at +202 in ncaab_game_context while ncaab_game_results
has it AWAY at -250 and winning), and a grader keyed on home/away would
silently invert a leg
([[feedback_orientation_is_not_a_fact_at_a_neutral_site]],
[[feedback_one_column_two_side_conventions]]).

Moneyline legs only -- every ticket here is an ML stack. A leg whose team
cannot be found, or whose game has no final score, leaves the TICKET
ungraded rather than being dropped: a parlay with a missing leg has no
result, and silently grading the rest would invent one
([[feedback_a_lookup_miss_became_a_settled_void]]).

PRICE. Graded at `quoted_price` (what Andy was actually told) and ALSO at
the stored close, because the two have disagreed every night so far (B235).
Both are reported; neither is assumed.

USAGE
    python grade_personal_parlays.py                 # all tickets
    python grade_personal_parlays.py --date 2026-11-28
    python grade_personal_parlays.py --open          # ungraded only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:                                              # noqa: BLE001
    pass

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:                                              # noqa: BLE001
    pass

SB = os.environ.get('SUPABASE_URL', '')
KEY = os.environ.get('SUPABASE_KEY', '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

LEDGER = Path(__file__).resolve().parent.parent / 'docs' / 'personal_parlays.json'

#: Results table per sport. Only sports a ticket has actually used.
RESULTS_TABLE = {
    'NCAAB': 'ncaab_game_results',
    'NCAAF': 'ncaaf_game_results',
    'NFL': 'nfl_game_results',
    'NBA': 'nba_game_results',
    'NHL': 'nhl_game_results',
    'MLB': 'mlb_game_results',
}

#: Per-sport ML close column. ncaab/nba/nhl fill home_ml_close; the football
#: tables fill close_home_ml and have no home_ml_close at all. Verified live
#: 2026-11-28 -- the same split that made the ledger blind to NFL/NCAAF.
ML_CLOSE = {
    'NCAAB': ('home_ml_close', 'away_ml_close'),
    'NBA': ('home_ml_close', 'away_ml_close'),
    'NHL': ('home_ml_close', 'away_ml_close'),
    'MLB': ('home_ml_close', 'away_ml_close'),
    'NFL': ('close_home_ml', 'close_away_ml'),
    'NCAAF': ('close_home_ml', 'close_away_ml'),
}

_cache: dict = {}


def _dec(american) -> float | None:
    """American -> decimal. Even money is 2.00 on this scale."""
    try:
        o = int(american)
    except (TypeError, ValueError):
        return None
    if o == 0:
        return None
    return 1.0 + (o / 100.0 if o > 0 else 100.0 / abs(o))


def _american(dec: float) -> int:
    return round((dec - 1) * 100) if dec >= 2 else -round(100 / (dec - 1))


def _rows(sport: str, date: str) -> list:
    tbl = RESULTS_TABLE.get(str(sport).upper())
    if not tbl:
        return []
    ck = (tbl, date)
    if ck in _cache:
        return _cache[ck]
    hc, ac = ML_CLOSE.get(str(sport).upper(), ('home_ml_close', 'away_ml_close'))
    sel = f'game_id,home_team,away_team,home_score,away_score,{hc},{ac}'
    r = requests.get(f'{SB}/rest/v1/{tbl}', headers=H,
                     params={'select': sel, 'game_date': f'eq.{date}',
                             'limit': '400'}, timeout=90)
    if r.status_code != 200:
        # Loud. An empty list here would read as "no games", which is how a
        # ticket gets graded against nothing.
        print(f'  ! {tbl} {date} -> HTTP {r.status_code} {(r.text or "")[:120]}')
        _cache[ck] = []
        return []
    _cache[ck] = r.json()
    return _cache[ck]


def grade_leg(leg: dict) -> dict:
    """-> {status, won, close_price, detail}. status in won/lost/pending/missing."""
    sport = str(leg.get('sport') or 'NCAAB').upper()
    team = str(leg.get('team') or '').strip()
    date = str(leg.get('game_date') or '')
    rows = _rows(sport, date)
    hc, ac = ML_CLOSE.get(sport, ('home_ml_close', 'away_ml_close'))
    hit = [x for x in rows
           if str(x.get('home_team')) == team or str(x.get('away_team')) == team]
    if not hit:
        return {'status': 'missing', 'won': None, 'close_price': None,
                'detail': f'{team} not on the {sport} {date} results board'}
    if len(hit) > 1:
        # Two games for one team on one date is a data problem, not a tie to
        # break by guessing. Refuse rather than pick one.
        return {'status': 'missing', 'won': None, 'close_price': None,
                'detail': f'{team} appears in {len(hit)} rows on {date} - ambiguous'}
    g = hit[0]
    hs, as_ = g.get('home_score'), g.get('away_score')
    if hs is None or as_ is None:
        return {'status': 'pending', 'won': None, 'close_price': None,
                'detail': f'{g.get("away_team")} @ {g.get("home_team")} no final score'}
    is_home = str(g.get('home_team')) == team
    try:
        hs, as_ = float(hs), float(as_)
    except (TypeError, ValueError):
        return {'status': 'pending', 'won': None, 'close_price': None,
                'detail': 'unparseable score'}
    if hs == as_:
        return {'status': 'pending', 'won': None, 'close_price': None,
                'detail': 'tie - no ML result'}
    won = (hs > as_) if is_home else (as_ > hs)
    close = g.get(hc) if is_home else g.get(ac)
    score = f'{int(as_)}-{int(hs)}'   # always away-home, as printed
    return {'status': 'won' if won else 'lost', 'won': won,
            'close_price': close,
            'detail': f'{g.get("away_team")} @ {g.get("home_team")} {score}'}


def grade_ticket(t: dict) -> dict:
    legs = t.get('legs') or []
    graded = [(l, grade_leg(l)) for l in legs]
    statuses = [g['status'] for _l, g in graded]
    if 'missing' in statuses:
        outcome = 'UNGRADEABLE'
    elif 'pending' in statuses:
        # A lost leg settles a parlay even with others pending.
        outcome = 'LOSS' if 'lost' in statuses else 'PENDING'
    else:
        outcome = 'LOSS' if 'lost' in statuses else 'WIN'
    d_q = 1.0
    d_c = 1.0
    for l, _g in graded:
        q = _dec(l.get('quoted_price'))
        d_q *= q if q else 1.0
    for l, g in graded:
        c = _dec(g.get('close_price') if g.get('close_price') is not None
                 else l.get('close_price') if l.get('close_price') is not None
                 else l.get('quoted_price'))
        d_c *= c if c else 1.0
    return {'outcome': outcome, 'graded': graded,
            'dec_quoted': d_q, 'dec_close': d_c}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--open', action='store_true', help='ungraded only')
    a = ap.parse_args()
    if not SB or not KEY:
        print('SUPABASE_URL / SUPABASE_KEY not set')
        return 1
    data = json.loads(LEDGER.read_text(encoding='utf-8'))
    tickets = data.get('tickets') or []
    if a.date:
        tickets = [t for t in tickets if t.get('date') == a.date]
    print(f'== personal parlays · {len(tickets)} ticket(s) ==\n')
    rec_w = rec_l = 0
    u_q = 0.0
    for t in tickets:
        res = grade_ticket(t)
        if a.open and res['outcome'] not in ('PENDING', 'UNGRADEABLE'):
            continue
        star = ' ★RECOMMENDED' if t.get('recommended') else ''
        print(f"{t['id']}  {res['outcome']}{star}")
        print(f"  {t.get('label')}")
        for l, g in res['graded']:
            mark = {'won': 'W', 'lost': 'L', 'pending': '.',
                    'missing': '?'}[g['status']]
            cp = g.get('close_price')
            px = f"{l.get('quoted_price')}"
            if cp is not None and str(cp) != str(l.get('quoted_price')):
                px += f" (closed {cp})"
            conv = f" conv={l['read_conv']}" if l.get('read_conv') else ''
            print(f"    [{mark}] {l['team']:22s} {px:>18s}{conv}   {g['detail']}")
        pq, pc = _american(res['dec_quoted']), _american(res['dec_close'])
        print(f"  pays {pq:+d} at quoted prices · {pc:+d} at close")
        if res['outcome'] == 'WIN':
            rec_w += 1
            u_q += res['dec_quoted'] - 1
            print(f"  -> +{res['dec_quoted'] - 1:.2f}u")
        elif res['outcome'] == 'LOSS':
            rec_l += 1
            u_q -= 1
            print('  -> -1.00u')
        print()
    n = rec_w + rec_l
    print(f'ALL TICKETS: {rec_w}-{rec_l}' + (f'  n={n}  {100.0*rec_w/n:.1f}%'
                                             f'  {u_q:+.2f}u' if n else ''))
    rec = [t for t in tickets if t.get('recommended')]
    if rec:
        rw = rl = 0
        ru = 0.0
        for t in rec:
            r = grade_ticket(t)
            if r['outcome'] == 'WIN':
                rw += 1
                ru += r['dec_quoted'] - 1
            elif r['outcome'] == 'LOSS':
                rl += 1
                ru -= 1
        rn = rw + rl
        print(f'RECOMMENDED ONLY: {rw}-{rl}' + (f'  n={rn}  {100.0*rw/rn:.1f}%'
                                                f'  {ru:+.2f}u' if rn else ''))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
