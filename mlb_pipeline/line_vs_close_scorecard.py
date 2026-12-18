#!/usr/bin/env python3
"""Monthly: is OUR number tighter than the number we would bet into?

== 2026-12-17 · WHY ======================================================
ANDY: "shouldnt we be making our own score projections across all sports via
different lenses ... and essentially projecting our own spreads or line based
on all of our data?"

We already do -- `projected_spread` and `projected_total` exist in all six
context tables. The question nobody had asked is how they compare to the
CLOSE. On NCAAB the season-wide answer and the current answer are opposites:

    2026-11   n=1162   bias +2.57   sd 13.61
    2026-12   n= 634   bias -0.15   sd 11.54      (the close: sd 11.62)

A season-wide read says we are biased +1.61 and loose. A monthly read says
that was November -- early NCAAB has no opponent-adjustment information
([[feedback_the_cold_league_not_the_cold_team]]) -- and December is level with
the market. Correcting the season-wide bias would have fitted a month that is
already over. **That is why this is monthly and not seasonal.**

A stored projection is never recomputed ([[feedback_a_stored_projection_
records_a_past_model]]), so each month describes the model AS IT WAS that
month. For this report that is the point, not a flaw.

== WHAT IT REPORTS =======================================================
PANEL A -- ACCURACY. Residual = actual minus the number. Lower sd is a better
number; bias near zero is an unbiased one. `d_sd` is ours minus the close's,
so NEGATIVE means we are tighter.

PANEL B -- THE BET. Being tighter is necessary, not sufficient. Panel B asks
the only question that pays: when our number DISAGREES with the close by at
least `--min-edge`, does our side win? Against the 52.38% break-even at -110.

== SIGNS ARE NOT DECIDED HERE ============================================
Every spread comparison goes through `spread_convention` -- NFL stores a home
MARGIN while NBA, NHL, NCAAB and NCAAF store a handicap, and three inline
versions of that formula is how ensemble_scorer voted the wrong side on 48%
of the NFL board. Totals need no convention.

MLB is reported as UNAVAILABLE rather than skipped: it has no
`projected_spread` rows in-window (season over), and `spread_convention` flags
its convention MEASURED=False.

    python line_vs_close_scorecard.py
    python line_vs_close_scorecard.py --sport NCAAB --since 2026-11-01
    python line_vs_close_scorecard.py --json scorecard.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import requests                                                # noqa: E402

import spread_convention as SC                                 # noqa: E402

SB = os.environ.get('SUPABASE_URL', '')
KEY = os.environ.get('SUPABASE_KEY', '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

SPORTS = ('NCAAB', 'NCAAF', 'NBA', 'NHL', 'NFL', 'MLB')

#: Measured 2026-12-17. `game_id` joins at 0% on NCAAB (md5 vs
#: `ncaab_<date>_<away>_<home>`) and 0% on NFL, while (game_date, home_team,
#: away_team) is best-or-tied on all six. Football also carries a
#: `results_game_id` bridge, which is NOT needed here and is left alone.
JOIN_NOTE = '(game_date, home_team, away_team)'

#: Break-even at -110, the standard price on a spread or total.
BREAK_EVEN = 0.5238


def page(table: str, params: dict, cap: int = 80000) -> list:
    out, off = [], 0
    while off < cap:
        r = requests.get(f'{SB}/rest/v1/{table}',
                         headers={**H, 'Range': f'{off}-{off + 999}'},
                         params=params, timeout=60)
        if r.status_code not in (200, 206):
            return out
        body = r.json()
        out += body
        if len(body) < 1000:
            break
        off += 1000
    return out


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _be(price):
    """American price -> break-even win rate."""
    p = _f(price)
    if p is None or p == 0:
        return None
    return (-p) / ((-p) + 100) if p < 0 else 100 / (p + 100)


def _pay(price):
    p = _f(price)
    if p is None or p == 0:
        return 0.0
    return (100 / (-p)) if p < 0 else (p / 100)


def stats(vals: list):
    """(n, mean, sd) -- sd is the population-corrected sample sd."""
    n = len(vals)
    if n < 2:
        return n, None, None
    m = sum(vals) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1))
    return n, m, sd


def collect(sport: str, since: str) -> dict:
    """Per-month residuals and bet outcomes for one sport."""
    t = sport.lower()
    _extra = (',close_puckline_home_price,close_puckline_away_price'
              if sport == 'NHL' else '')
    ctx = page(f'{t}_game_context',
               {'select': 'game_date,home_team,away_team,projected_spread,'
                          'projected_total,close_spread,close_total,'
                          # ══ PANEL B GRADES AT THE REAL PRICE ═══════════
                          # The first cut hardcoded a -110 break-even and so
                          # flagged NHL SPREAD as a playable 64.29% edge. The
                          # puck line is not -110 -- a +1.5 dog is routinely
                          # -200 -- so that "edge" was the price, the same
                          # trap as the 86% factor moneyline earlier today.
                          'close_spread_home_price,close_spread_away_price,'
                          'close_total_over_price,close_total_under_price'
                          + _extra,
                'game_date': f'gte.{since}'})
    res = page(f'{t}_game_results',
               {'select': 'game_date,home_team,away_team,home_score,away_score',
                'game_date': f'gte.{since}', 'home_score': 'not.is.null'})
    if not ctx or not res:
        return {'unavailable': f'ctx={len(ctx)} rows, results={len(res)} rows'}

    R = {(x['game_date'], x['home_team'], x['away_team']): x for x in res}
    months = defaultdict(lambda: {
        'spread': {'ours': [], 'close': [], 'bets': []},
        'total': {'ours': [], 'close': [], 'bets': []},
    })
    matched = 0
    for c in ctx:
        r = R.get((c['game_date'], c['home_team'], c['away_team']))
        if not r:
            continue
        matched += 1
        mo = str(c['game_date'])[:7]
        hs, as_ = _f(r['home_score']), _f(r['away_score'])
        if hs is None or as_ is None:
            continue
        margin, total = hs - as_, hs + as_

        # ---- spread, via the sport's OWN convention
        ours = SC.model_home_margin(sport, c.get('projected_spread'))
        mkt = SC.market_home_margin(sport, c.get('close_spread'))
        d = months[mo]['spread']
        if ours is not None:
            d['ours'].append(margin - ours)
        if mkt is not None:
            d['close'].append(margin - mkt)
        if ours is not None and mkt is not None:
            lean = ours - mkt                     # + => we like HOME
            if abs(margin - mkt) > 1e-9 and abs(lean) > 1e-9:
                took_home = lean > 0
                home_covered = margin > mkt
                _hk, _ak = 'close_spread_home_price', 'close_spread_away_price'
                if sport == 'NHL':
                    _hk, _ak = ('close_puckline_home_price',
                                'close_puckline_away_price')
                px = c.get(_hk) if took_home else c.get(_ak)
                if px is None:          # NHL falls back to the shared column
                    px = (c.get('close_spread_home_price') if took_home
                          else c.get('close_spread_away_price'))
                d['bets'].append({'edge': abs(lean),
                                  'won': took_home == home_covered,
                                  'price': _f(px)})

        # ---- total, no convention needed
        pt, ct = _f(c.get('projected_total')), _f(c.get('close_total'))
        d = months[mo]['total']
        if pt is not None:
            d['ours'].append(total - pt)
        if ct is not None:
            d['close'].append(total - ct)
        if pt is not None and ct is not None:
            lean = pt - ct                        # + => we like OVER
            if abs(total - ct) > 1e-9 and abs(lean) > 1e-9:
                px = (c.get('close_total_over_price') if lean > 0
                      else c.get('close_total_under_price'))
                d['bets'].append({'edge': abs(lean),
                                  'won': (lean > 0) == (total > ct),
                                  'price': _f(px)})

    # Price coverage decides whether Panel B can say anything at all.
    # Measured 2026-12-17: NCAAF and NFL carry a close LINE on 1,292 games
    # and a close PRICE on ZERO of them, so no football spread or total can
    # be ROI-graded at the close. NHL keeps its spread price in
    # close_puckline_*_price (2 of 561 in the shared column), which is why
    # this collector prefers those for NHL.
    cov = {}
    for key in ('close_spread_home_price', 'close_total_over_price',
                'close_spread', 'close_total'):
        cov[key] = sum(1 for c in ctx if c.get(key) is not None)
    return {'months': months, 'matched': matched, 'results': len(res),
            'ctx': len(ctx), 'cov': cov}


def verdict(d_sd, n):
    if n < 30:
        return ''
    if d_sd is None:
        return ''
    if d_sd <= -0.25:
        return 'TIGHTER'
    if d_sd >= 0.25:
        return 'looser'
    return 'level'


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', help='one sport (default: all six)')
    ap.add_argument('--since', default='2026-08-01')
    ap.add_argument('--min-n', type=int, default=30,
                    help='suppress a month under this many games')
    ap.add_argument('--min-edge', type=float, default=1.0,
                    help='Panel B: how far our number must sit from the close')
    ap.add_argument('--json', dest='as_json')
    args = ap.parse_args()

    if not SB or not KEY:
        print('SUPABASE_URL / SUPABASE_KEY not set'); return 2

    sports = [args.sport.upper()] if args.sport else list(SPORTS)
    payload = {}

    print(f'\nLINE vs CLOSE · since {args.since} · join on {JOIN_NOTE}')
    print('residual = actual - the number.  d_sd = ours - close, '
          'NEGATIVE means WE are tighter.\n')

    for sport in sports:
        got = collect(sport, args.since)
        if 'unavailable' in got:
            print(f'=== {sport}: UNAVAILABLE -- {got["unavailable"]}')
            if sport == 'MLB':
                print('    (season over; spread_convention also flags MLB '
                      'MEASURED=False)')
            print()
            payload[sport] = {'unavailable': got['unavailable']}
            continue

        print(f'=== {sport}   {got["matched"]}/{got["results"]} settled games '
              f'matched from {got["ctx"]} context rows')
        _c = got['cov']
        print(f'    close LINE: spread {_c["close_spread"]}, '
              f'total {_c["close_total"]}   |   close PRICE: spread '
              f'{_c["close_spread_home_price"]}, '
              f'total {_c["close_total_over_price"]}')
        if (_c['close_spread'] and not _c['close_spread_home_price']
                and sport != 'NHL'):
            print('    ^ NO closing price on any spread or total -- Panel B '
                  'cannot grade this sport at the close')
        rows = []
        for market in ('spread', 'total'):
            head = False
            for mo in sorted(got['months']):
                d = got['months'][mo][market]
                n_o, b_o, s_o = stats(d['ours'])
                n_c, b_c, s_c = stats(d['close'])
                if n_o < args.min_n:
                    continue
                if not head:
                    print(f'  -- {market.upper()}')
                    print(f'     {"month":>8} {"n":>5} {"our sd":>7} '
                          f'{"bias":>6} {"close sd":>9} {"bias":>6} '
                          f'{"d_sd":>7}   verdict')
                    head = True
                d_sd = (s_o - s_c) if (s_o is not None and s_c is not None) \
                    else None
                print(f'     {mo:>8} {n_o:>5} {s_o:7.2f} {b_o:+6.2f} '
                      f'{s_c:9.2f} {b_c:+6.2f} '
                      f'{(f"{d_sd:+7.2f}" if d_sd is not None else "      -")}'
                      f'   {verdict(d_sd, n_o)}')
                rows.append({'sport': sport, 'market': market, 'month': mo,
                             'n': n_o, 'our_sd': s_o, 'our_bias': b_o,
                             'close_sd': s_c, 'close_bias': b_c,
                             'd_sd': d_sd})
            # ---- Panel B
            bets = [b for mo in got['months']
                    for b in got['months'][mo][market]['bets']
                    if b['edge'] >= args.min_edge]
            priced = [b for b in bets if b.get('price') is not None]
            if len(bets) >= args.min_n:
                k = sum(1 for b in bets if b['won'])
                p = k / len(bets)
                # Graded at the REAL price wherever we have one. A -110
                # assumption is what made NHL SPREAD read as a 64.29%
                # playable edge on the first run.
                if len(priced) >= args.min_n:
                    bes = sum(_be(b['price']) for b in priced) / len(priced)
                    pp_ = sum(1 for b in priced if b['won']) / len(priced)
                    roi = (sum((_pay(b['price']) if b['won'] else -1.0)
                               for b in priced) / len(priced))
                    z = (pp_ - bes) / math.sqrt(max(bes * (1 - bes), 1e-9)
                                                / len(priced))
                    flag = '  <-- CLEARS' if (pp_ > bes and z > 1.64) else ''
                    print(f'     THE BET: our side when we differ by '
                          f'>={args.min_edge:g} -- n={len(priced)} priced, '
                          f'{100 * pp_:.2f}% vs {100 * bes:.2f}% break-even '
                          f'AT THE REAL PRICE, ROI {100 * roi:+.2f}%, '
                          f'z={z:+.2f}{flag}')
                    rows.append({'sport': sport, 'market': market,
                                 'month': 'BET', 'n': len(priced),
                                 'win_pct': pp_, 'break_even': bes,
                                 'roi': roi, 'z': z})
                else:
                    print(f'     THE BET: our side when we differ by '
                          f'>={args.min_edge:g} -- n={len(bets)}, '
                          f'{100 * p:.2f}% won, but only {len(priced)} carry '
                          f'a price -- NOT GRADED, a win% without its price '
                          f'is not an edge')
                    rows.append({'sport': sport, 'market': market,
                                 'month': 'BET', 'n': len(bets),
                                 'win_pct': p, 'unpriced': True})
        payload[sport] = rows
        print()

    print('Being tighter is NECESSARY, NOT SUFFICIENT -- only a THE BET line '
          'marked CLEARS is evidence of a playable edge.')
    if args.as_json:
        Path(args.as_json).write_text(json.dumps(payload, indent=2, default=str),
                                      encoding='utf-8')
        print(f'wrote {args.as_json}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
