# -*- coding: utf-8 -*-
"""Parse OddsCrowd's REDESIGNED game-detail page.

== WHY (2026-11-30) =================================================
`externals_oddscrowd.fetch_oddscrowd_generic` looks for

    Moneyline / Moneyline / <a> / <b> / Bets / N% / N% / Money / N% / N%

and that block no longer exists. Measured on a live page tonight, the
strings "Bets %", "Money %", "consensus" and "handle" appear ZERO times.

This surfaced only after the listing bug was fixed: NCAAB was passing
sport_url_slug='basketball' (a catch-all that mixes in NHL) instead of
'ncaab'. With the right slug the crawler found 33 NCAAB games and STILL
produced 0 picks -- one bug was hiding the other.

The new layout is per-team, away side first, and carries MORE than the
old one did:

    Montana
    Public: 77%
    Money: 79%
    W: 3
    L: 3
    L5:  L W L L L
    L5 ATS:  L W W W L
    Spread / +20.5 / +100
    ML / +2500
    Total / o143.5 / -106
    at
    Arizona State
    Public: 22%
    Money: 20%
    ...

"Public:" is the ticket share and "Money:" is the handle share -- exactly
the two numbers the money-flow lens consumes, and that lens is the most
accurate NCAAB lens we have (holdout MAE 9.57 against the market's 9.48,
and the only one whose inputs are not team ratings).

== WHAT THIS REFUSES TO DO ==========================================
If the two team blocks' Public or Money shares do not sum to roughly 100,
it returns None rather than a pick. That means we matched the wrong pair
of blocks, and a pick composed from mismatched halves would be invented
([[feedback_a_synthesized_failure_carries_no_tail]]).

  python oddscrowd_detail_v2.py <url>      # parse one page and print it
"""
from __future__ import annotations
import re
import sys

#: Captured per team block, in page order (away first).
_PUBLIC = re.compile(r'Public:\s*(\d{1,3})\s*%', re.I)
_MONEY = re.compile(r'Money:\s*(\d{1,3})\s*%', re.I)
_SPREAD = re.compile(r'\bSpread\b\s*\n\s*([+-][\d.]+)\s*\n\s*([+-]\d+)')
_ML = re.compile(r'\bML\b\s*\n\s*([+-]\d+)')
_TOTAL = re.compile(r'\bTotal\b\s*\n\s*([ouOU])\s*([\d.]+)\s*\n\s*([+-]\d+)')

SUM_LO, SUM_HI = 85, 115


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def parse_detail(text: str) -> dict | None:
    """Return a dict of the new layout's numbers, or None if it does not
    apply. None means "fall through to the legacy parser", never "no game".
    """
    pubs = list(_PUBLIC.finditer(text))
    mons = list(_MONEY.finditer(text))
    if len(pubs) < 2 or len(mons) < 2:
        return None

    # Split the text at the second 'Public:' so each half holds one team.
    split_at = pubs[1].start()
    away_txt, home_txt = text[:split_at], text[split_at:]

    a_pub, b_pub = _i(pubs[0].group(1)), _i(pubs[1].group(1))
    a_mon, b_mon = _i(mons[0].group(1)), _i(mons[1].group(1))
    if None in (a_pub, b_pub, a_mon, b_mon):
        return None
    if not (SUM_LO <= a_pub + b_pub <= SUM_HI):
        return None
    if not (SUM_LO <= a_mon + b_mon <= SUM_HI):
        return None

    def side(chunk):
        sp = _SPREAD.search(chunk)
        ml = _ML.search(chunk)
        to = _TOTAL.search(chunk)
        return dict(
            spread_line=_f(sp.group(1)) if sp else None,
            spread_odds=_i(sp.group(2)) if sp else None,
            ml_odds=_i(ml.group(1)) if ml else None,
            total_dir=(to.group(1).lower() if to else None),
            total_line=_f(to.group(2)) if to else None,
            total_odds=_i(to.group(3)) if to else None,
        )

    away, home = side(away_txt), side(home_txt)
    away.update(public_pct=a_pub, money_pct=a_mon)
    home.update(public_pct=b_pub, money_pct=b_mon)
    return {'away': away, 'home': home,
            'divergence_away_pp': a_mon - a_pub,
            'divergence_home_pp': b_mon - b_pub}


def to_picks(parsed: dict) -> list:
    """Turn a parsed page into the pick dicts the puller stores.

    The side with the larger MONEY share is the pick, which is the same
    rule the legacy parser used, so downstream records stay comparable.
    """
    if not parsed:
        return []
    a, h = parsed['away'], parsed['home']
    out = []
    for surface, a_line, a_odds, h_line, h_odds in (
            ('ml', None, a['ml_odds'], None, h['ml_odds']),
            ('rl', a['spread_line'], a['spread_odds'],
             h['spread_line'], h['spread_odds'])):
        if a['money_pct'] >= h['money_pct']:
            side, line, odds = 'AWAY', a_line, a_odds
            money, bets = a['money_pct'], a['public_pct']
        else:
            side, line, odds = 'HOME', h_line, h_odds
            money, bets = h['money_pct'], h['public_pct']
        out.append(dict(surface=surface, pick_side=side, pick_line=line,
                        odds_american=odds, money_pct=money,
                        bets_pct=bets, divergence_pp=money - bets))
    # The total has no public/money split of its own on this layout, so it
    # is reported as a line only and NOT as a money-flow pick. Inventing a
    # side for it from the spread's money would be fabricating a signal.
    if a['total_line'] is not None:
        out.append(dict(surface='total', pick_side=None,
                        pick_line=a['total_line'], odds_american=None,
                        money_pct=None, bets_pct=None, divergence_pp=None,
                        note='line only; this layout carries no O/U split'))
    return out


def _main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    import requests
    from bs4 import BeautifulSoup
    r = requests.get(sys.argv[1], timeout=30, headers={
        'User-Agent': 'Mozilla/5.0 (compatible; sports-data-client/1.0)'})
    print(f'HTTP {r.status_code}  {len(r.text):,} bytes')
    if r.status_code != 200:
        return 1
    text = BeautifulSoup(r.text, 'html.parser').get_text('\n', strip=True)
    parsed = parse_detail(text)
    if not parsed:
        print('new layout did NOT match — caller should fall through')
        return 1
    import json
    print(json.dumps(parsed, indent=1))
    print('\npicks:')
    for p in to_picks(parsed):
        print(' ', p)
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())
