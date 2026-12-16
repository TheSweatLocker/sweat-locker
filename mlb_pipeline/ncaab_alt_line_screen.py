#!/usr/bin/env python3
"""Screen captured NCAAB alt spreads against empirical fair value.

Pairs with `pull_alt_spreads_ncaab.py` (capture) and
`ncaab_alt_line_fair_value.py` (the fair-price table). This is the part
Andy actually uses: it prints only the bought-down lines a book has priced
BETTER than the margin distribution says they are worth.

ANDY, 2026-12-15: *"I just want to be able to personally identify high
probability moneylines that cna lead to even money gains. So maybe 3 -300
or cheating spreads."*

Reads whichever store exists -- the `ncaab_alt_spreads` table once
migration 20261215a is applied, otherwise the `_alt_spreads/*.jsonl` spool.

    python ncaab_alt_line_screen.py
    python ncaab_alt_line_screen.py --date 2026-12-15 --min-edge 2.0
    python ncaab_alt_line_screen.py --price-floor -400 --price-ceiling -150
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
load_dotenv(HERE / '.env')
import build_game_snapshot_page as B  # noqa: E402

SB = os.environ.get('SUPABASE_URL')
SB_KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ.get('SUPABASE_KEY')
SPOOL_DIR = HERE / '_alt_spreads'

#: ══ 2026-12-15 · COARSE BUCKETS FABRICATE AN EDGE AT THE TOP END ══════
#: The first version of this screen reused ncaab_alt_line_fair_value.py's
#: display buckets, whose last one is OPEN-ENDED (25.0+). A team laying
#: exactly 25 was then scored with the hit rate of a pool that includes
#: teams laying 45, who clear any given margin far more often. It reported
#: Ole Miss -24.5 at -105 as a **+17.45pp edge** against a "fair" -219.
#: That number was an artifact of the bucket, not a misprice, and acting on
#: it would have been betting into a bad line.
#:
#: Probability is now conditioned on a WINDOW around each game's own
#: standard line (+/- SPREAD_WINDOW points), which has no open end, and a
#: rung is skipped unless the window holds MIN_WINDOW_N games. Display
#: buckets stay in ncaab_alt_line_fair_value.py for reading; they are not
#: used for pricing here.
SPREAD_WINDOW = 2.0
MIN_WINDOW_N = 120


def today_et() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=5)).strftime('%Y-%m-%d')


def be(o: float) -> float:
    return (abs(o) / (abs(o) + 100.0)) if o < 0 else (100.0 / (o + 100.0))


def fair_american(p: float) -> float:
    if p <= 0 or p >= 1:
        return float('nan')
    return -100 * p / (1 - p) if p > 0.5 else 100 * (1 - p) / p


def load_margins():
    """[(spread_laid, favourite_margin)] over graded D-I games."""
    res = B.page('ncaab_game_results',
                 [('select', 'game_id,season,home_team,away_team,'
                             'home_score,away_score,close_spread')], key='game_id')
    rows = []
    for season in ('2026-27', '2025-26', '2024-25'):
        di = B.di_teams(res, season)
        for r in res:
            if str(r.get('season')) != season:
                continue
            hs, aws = B.f(r.get('home_score')), B.f(r.get('away_score'))
            cs = B.f(r.get('close_spread'))
            if hs is None or aws is None or cs is None or abs(cs) < 1e-9:
                continue
            if r.get('home_team') not in di or r.get('away_team') not in di:
                continue
            rows.append((abs(cs), (hs - aws) if cs < 0 else (aws - hs)))
    return rows


def window_prob(margins, lay: float, need: int):
    """P(favourite wins by >= need) among games laying within the window."""
    sel = [m for s, m in margins if abs(s - lay) <= SPREAD_WINDOW]
    if len(sel) < MIN_WINDOW_N:
        return None, len(sel)
    return sum(1 for m in sel if m >= need) / len(sel), len(sel)


def load_captures(date: str) -> list[dict]:
    if SB and SB_KEY:
        try:
            r = requests.get(f'{SB}/rest/v1/ncaab_alt_spreads',
                             params={'select': '*', 'game_date': f'eq.{date}'},
                             headers={'apikey': SB_KEY,
                                      'Authorization': f'Bearer {SB_KEY}'}, timeout=30)
            if r.status_code == 200 and r.json():
                print(f'source: ncaab_alt_spreads table ({len(r.json())} rows)')
                return r.json()
        except Exception:
            pass
    rows = []
    for p in list(SPOOL_DIR.glob(f'NCAAB_{date}.jsonl')) + \
             list(SPOOL_DIR.glob(f'NCAAB_{date}.jsonl.done')):
        for line in p.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    print(f'source: spool {SPOOL_DIR.name}/ ({len(rows)} rows)')
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--min-edge', type=float, default=0.0,
                    help='minimum percentage-point edge over fair to show')
    ap.add_argument('--price-floor', type=float, default=-600.0,
                    help='ignore prices worse than this (default -600)')
    ap.add_argument('--price-ceiling', type=float, default=100.0,
                    help='ignore prices shorter than this')
    ap.add_argument('--show-all', action='store_true',
                    help='also print lines that do NOT beat fair')
    args = ap.parse_args()
    date = args.date or today_et()

    caps = load_captures(date)
    if not caps:
        print(f'no captures for {date} - run pull_alt_spreads_ncaab.py first')
        return 1
    margins = load_margins()
    print(f'margin sample: {len(margins)} graded D-I games; probability is '
          f'conditioned on lines within +/-{SPREAD_WINDOW:g} pts of each game\n')

    #: ══ A MAX OVER ~9 BOOKS BEATS FAIR BY CONSTRUCTION ═══════════════
    #: Taking the best price at each rung is what you would actually bet,
    #: but it is also an order statistic: the max of 9 draws sits above the
    #: consensus whether or not the market is wrong. So carry EVERY price
    #: at the rung and print the median beside the best. One soft book
    #: (courtside, rebet) against eight tighter ones is a book-quality
    #: signal, not a market gap -- `mkt` moving with `price` is.
    best: dict = {}
    meta: dict = {}
    allpx: dict = {}
    for c in caps:
        try:
            pt, pr = float(c['point']), float(c['price'])
        except (KeyError, TypeError, ValueError):
            continue
        if pt >= 0:                      # favourite rungs only
            continue
        if pr < args.price_floor or pr > args.price_ceiling:
            continue
        key = (c.get('game_id'), c.get('team'), pt)
        if key not in best or pr > best[key][0]:
            best[key] = (pr, c.get('book'))
        allpx.setdefault(key, []).append(pr)
        meta[key] = c

    hits = []
    for key, (price, book) in best.items():
        c = meta[key]
        lay = abs(B.f(c.get('main_spread')) or 0)
        if lay <= 0:
            continue
        need = int(math.floor(abs(key[2]))) + 1       # -9.5 -> win by >= 10
        p, n = window_prob(margins, lay, need)
        if p is None:
            continue
        edge = (p - be(price)) * 100
        #: AMERICAN ODDS ARE NOT A CONTINUOUS SCALE. There is no such price
        #: as -2: the line jumps from -100 to +100 with nothing between, so
        #: a median taken on the raw numbers can land in the dead zone. The
        #: first version averaged [+100, -105] to "-2" and then scored it at
        #: be(-2) = 1.96%, printing Dayton -0.5 at **mktEdge +52.32pp**.
        #: Median the IMPLIED PROBABILITIES and convert back.
        pxs = sorted(be(x) for x in allpx.get(key, [price]))
        m = (pxs[len(pxs) // 2] if len(pxs) % 2
             else (pxs[len(pxs) // 2 - 1] + pxs[len(pxs) // 2]) / 2)
        mkt = fair_american(m)
        mkt_edge = (p - m) * 100
        if edge >= args.min_edge or args.show_all:
            hits.append({'team': key[1], 'point': key[2], 'price': price,
                         'book': book, 'need': need, 'p': p, 'edge': edge,
                         'lay': lay, 'n': n, 'fair': fair_american(p),
                         'mkt': mkt, 'nbk': len(pxs), 'mkt_edge': mkt_edge,
                         'game': f"{c.get('team')}"})
    hits.sort(key=lambda h: -h['edge'])
    pos = [h for h in hits if h['edge'] > 0]
    print(f"{'team':20s} {'alt':>6s} {'best':>6s} {'mkt':>6s} {'fair':>6s} "
          f"{'needs':>6s} {'hit%':>7s} {'edge':>8s} {'mktEdge':>8s}  book / n")
    print('-' * 104)
    for h in (hits if args.show_all else pos):
        print(f"{str(h['team'])[:20]:20s} {h['point']:+6g} {h['price']:+6.0f} "
              f"{h['mkt']:+6.0f} {h['fair']:+6.0f} {('>=%d' % h['need']):>6s} "
              f"{h['p']*100:6.2f}% {h['edge']:+7.2f}pp {h['mkt_edge']:+7.2f}pp  "
              f"{str(h['book'])[:11]:11s} {h['nbk']}bk lays {h['lay']:g}, n={h['n']}")
    print('-' * 104)
    print(f"{len(best)} priced rungs screened | {len(pos)} beat fair value")
    print("\nNOTE: window base rates over 3 seasons, NOT a read on any single")
    print("game. 2026-27 big favourites have UNDERPERFORMED the table. 'Best")
    print("price across books' is a max over ~9 books, so shop it to realise")
    print("it -- and if `mktEdge` is negative the consensus does NOT agree:")
    print("that rung is one soft book, not a market gap.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
