#!/usr/bin/env python3
"""Screen every paired team-stat factor in NBA and NHL on CLEAN rows only.

Andy, 2026-12-07: "reevaluate signals and break down into factors for every
game like we do for college basketball ... start with NBA and NHL."

== WHY THIS CAN RUN TODAY AND NCAAB'S COULD NOT =========================
NCAAB's factor columns are rewritten after the games: `team_form_enriched_at`
lands after tip on 77% of rows, so a post-hoc read recovers a value computed
with the result known. That is why NCAAB needs a pre-tip snapshot, and why
its series has exactly one clean night.

Measured here for the first time, against each sport's own start-time column
(NBA `commence_time_utc`, NHL `commence_time` -- NEITHER table has
`game_time_et`):

    NBA   team_form_enriched_at     after start on 103/365 = 28.2%
          team_trends_updated_at                   102/362 = 28.2%
          elo_updated_at                           104/403 = 25.8%
    NHL   team_form_enriched_at     after start on  47/503 =  9.3%
          team_tendencies_updated_at                61/511 = 11.9%
          computed_at                                8/532 =  1.5%

So roughly 74% of NBA rows and 90% of NHL rows were last written BEFORE the
puck or ball went up. On those rows the stored values ARE the pre-game
values, so they can be graded now without waiting for a forward series.

This script therefore takes the MAX of every stamp column as the row's
last-write time and keeps only rows where that is strictly before the start.
A row whose stamp is missing is DROPPED, never assumed clean.

== WHAT IT MEASURES ====================================================
Each factor votes HOME/AWAY (or OVER/UNDER) by the sign of a gap. No value
means NO VOTE -- the factor is absent from the dict rather than counted as
zero, so a missing column can never read as a neutral opinion.

Grading is at the stored closing line, unpriced: a hit rate against the
52.38% break-even of a -110 bet. That is a SCREEN, not a record. Anything
that survives here has to be re-measured at real prices on real receipts
before it is allowed near a card -- half this repo's dead edges died exactly
there.

NHL sides are graded TWICE and reported separately, because the NHL
"spread" is a puckline that is ±1.5 on almost every game: grading a side
against it is a different question from grading the outright winner.

Usage:
    python audit_factor_candidates.py --self-test
    python audit_factor_candidates.py --sport NBA
    python audit_factor_candidates.py --sport NHL --min-n 40
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import math
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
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

BREAKEVEN = 0.5238          # -110

#: Per sport: context table, results table, start-time column, and every
#: stamp column whose write would mean the row was touched post-game.
CFG = {
    'NBA': dict(
        ctx='nba_game_context', res='nba_game_results',
        start='commence_time_utc',
        stamps=('team_form_enriched_at', 'team_trends_updated_at',
                'team_tendencies_updated_at', 'elo_updated_at', 'updated_at'),
    ),
    'NHL': dict(
        ctx='nhl_game_context', res='nhl_game_results',
        start='commence_time',
        stamps=('team_form_enriched_at', 'team_tendencies_updated_at',
                'computed_at', 'updated_at'),
    ),
}


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def b(x):
    """A paired boolean (is_b2b / back_to_back) as 1.0 / 0.0, else None."""
    if isinstance(x, bool):
        return 1.0 if x else 0.0
    if isinstance(x, str) and x.lower() in ('true', 'false', 't', 'f'):
        return 1.0 if x.lower() in ('true', 't') else 0.0
    return None


# ──────────────────────── the factor definitions ────────────────────────
# Each entry: name -> (home_col_suffix, higher_is_better_for_that_team)
# The vote is sign(home_value - away_value), flipped when lower is better.
NBA_SIDE = {
    'own eFG gap':            ('efg_pct', True),
    'eFG defence allowed':    ('opp_efg_pct', False),
    'FT-rate edge':           ('ft_rate', True),
    'turnovers given away':   ('tov_pct', False),
    'turnovers forced':       ('opp_tov_pct', True),
    'off-reb edge':           ('orb_pct', True),
    'offence rating gap':     ('off_rating', True),
    'defence rating gap':     ('def_rating', False),
    'net rating gap':         ('net_rating', True),
    'injury impact':          ('injury_impact', False),
    'rest edge':              ('rest_days', True),
    'back-to-back edge':      ('is_b2b', False),
    'feed SOS gap':           ('sos', True),
    'feed SOR gap':           ('sor', True),
    'covers-as-fav gap':      ('covers_as_fav_pct', True),
    'covers-as-dog gap':      ('covers_as_dog_pct', True),
    'season cover% gap':      ('season_cover_pct', True),
}
NHL_SIDE = {
    'goalie GSAA gap':        ('goalie_gsaa', True),
    'goalie sv% gap':         ('goalie_sv_pct', True),
    'goalie L5 sv% gap':      ('goalie_last5_sv_pct', True),
    'power play gap':         ('pp_pct', True),
    'penalty kill gap':       ('pk_pct', True),
    'xGF/60 gap':             ('xgf_per60', True),
    'xGA/60 gap':             ('xga_per60', False),
    '5v5 corsi gap':          ('5v5_cf', True),
    'high-danger for':        ('high_danger_for', True),
    'high-danger against':    ('high_danger_against', False),
    'L10 goals for gap':      ('l10_goals_per_game', True),
    'L10 goals against gap':  ('l10_goals_against_per_game', False),
    'rest edge':              ('rest_days', True),
    'back-to-back edge':      ('back_to_back', False),
    'feed SOS gap':           ('sos', True),
    'feed SOR gap':           ('sor', True),
    'covers-as-fav gap':      ('covers_as_fav_pct', True),
    'season cover% gap':      ('covers_as_dog_pct', True),
}
#: Totals: name -> (list of (suffix, weight)), summed over BOTH teams and
#: compared to a reference. A positive score votes OVER.
NBA_TOTAL = {
    'pace, both teams':      [('pace', +1)],
    'offence both teams':    [('off_rating', +1)],
    'defence both teams':    [('def_rating', +1)],
    'net scoring env':       [('off_rating', +1), ('def_rating', +1)],
    'season over% gap':      [('season_over_pct', +1)],
}
NHL_TOTAL = {
    'L10 goals for both':    [('l10_goals_per_game', +1)],
    'L10 goals against':     [('l10_goals_against_per_game', +1)],
    'xGF/60 both':           [('xgf_per60', +1)],
    'xGA/60 both':           [('xga_per60', +1)],
    'power play both':       [('pp_pct', +1)],
    'goalie sv% both':       [('goalie_sv_pct', -1)],
}


def side_votes(sport, c) -> dict:
    out = {}
    table = NBA_SIDE if sport == 'NBA' else NHL_SIDE
    for name, (suf, higher_better) in table.items():
        hv, av = c.get('home_' + suf), c.get('away_' + suf)
        x, y = (f(hv), f(av))
        if x is None or y is None:
            x, y = b(hv), b(av)
        if x is None or y is None:
            continue
        d = x - y
        if d == 0:
            continue
        if not higher_better:
            d = -d
        out[name] = 1 if d > 0 else -1
    out['BASELINE home side'] = 1
    cs = f(c.get('close_spread'))
    if cs is not None and cs != 0:
        out['BASELINE dog side'] = 1 if cs > 0 else -1
    return out


def total_votes(sport, c) -> dict:
    out = {}
    table = NBA_TOTAL if sport == 'NBA' else NHL_TOTAL
    for name, parts in table.items():
        tot = 0.0
        ok = True
        for suf, w in parts:
            hv, av = f(c.get('home_' + suf)), f(c.get('away_' + suf))
            if hv is None or av is None:
                ok = False
                break
            tot += w * (hv + av)
        if not ok:
            continue
        out[name] = ('RAW', tot)
    out['BASELINE over'] = ('VOTE', 1)
    return out


# ──────────────────────────── plumbing ────────────────────────────
def page(table, select, key='game_id', **params):
    out, last = [], ''
    while True:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, timeout=180,
                         params={**params, 'select': select,
                                 key: f'gt.{last}', 'order': f'{key}.asc',
                                 'limit': '1000'}).json()
        if not isinstance(r, list):
            raise SystemExit(f'{table}: {str(r)[:200]}')
        if not r:
            return out
        out += r
        last = r[-1][key]
        if len(r) < 1000:
            return out


def iso(s):
    try:
        t = dt.datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (ValueError, AttributeError, TypeError):
        return None
    return t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t


def last_write(c, stamps):
    """The newest stamp on the row, or None if the row carries none."""
    ts = [iso(c.get(s)) for s in stamps]
    ts = [t for t in ts if t is not None]
    return max(ts) if ts else None


class Cell:
    __slots__ = ('w', 'l', 'p', 'dates')

    def __init__(self):
        self.w = self.l = self.p = 0
        self.dates = []

    def add(self, hit, date):
        if hit is None:
            self.p += 1
            return
        if hit:
            self.w += 1
        else:
            self.l += 1
        self.dates.append((date, 1 if hit else 0))

    @property
    def n(self):
        return self.w + self.l

    def hit(self):
        return (self.w / self.n) if self.n else None

    def z(self):
        """z of the hit rate against the -110 break-even."""
        if self.n < 2:
            return None
        p = self.hit()
        se = math.sqrt(BREAKEVEN * (1 - BREAKEVEN) / self.n)
        return (p - BREAKEVEN) / se if se else None

    def halves(self):
        if self.n < 8:
            return None, None
        d = sorted(self.dates)
        mid = len(d) // 2
        a, bb = d[:mid], d[mid:]
        return (100 * sum(x for _, x in a) / len(a),
                100 * sum(x for _, x in bb) / len(bb))


def run(sport, min_n, days):
    cfg = CFG[sport]
    today = (dt.datetime.now(dt.timezone.utc)
             - dt.timedelta(hours=5)).strftime('%Y-%m-%d')
    sel = '*'
    ctx = [c for c in page(cfg['ctx'], sel)
           if str(c.get('game_date') or '') < today]
    res = {str(r['game_id']): r for r in page(cfg['res'], '*')}
    print(f'=== factor screen · {sport} · graded at the close, UNPRICED ===')
    print(f'  {cfg["ctx"]}: {len(ctx)} past row(s) · {cfg["res"]}: {len(res)}')

    clean, drop = [], collections.Counter()
    for c in ctx:
        st = iso(c.get(cfg['start']))
        lw = last_write(c, cfg['stamps'])
        if st is None:
            drop['no start time'] += 1
            continue
        if lw is None:
            drop['no stamp (dropped, never assumed clean)'] += 1
            continue
        if lw >= st:
            drop['stamped AFTER start (leak-prone)'] += 1
            continue
        r = res.get(str(c.get('game_id')))
        if not r or r.get('home_score') is None or r.get('away_score') is None:
            drop['no final score'] += 1
            continue
        clean.append((c, r))
    print(f'  CLEAN rows (last write strictly before start, with a final '
          f'score): {len(clean)}')
    for k, v in drop.most_common():
        print(f'     dropped: {k:44} {v}')
    if not clean:
        return 1

    side_sp = collections.defaultdict(Cell)   # vs the stored spread
    side_ml = collections.defaultdict(Cell)   # vs the outright winner
    tot_c = collections.defaultdict(Cell)
    raw = collections.defaultdict(list)
    for c, r in clean:
        hs, as_ = f(r['home_score']), f(r['away_score'])
        d = str(c.get('game_date'))
        cs = f(c.get('close_spread'))
        ct = f(c.get('close_total'))
        # HOME HANDICAP: home covers when (hs-as)+cs > 0
        cov = None
        if cs is not None:
            m = (hs - as_) + cs
            cov = None if abs(m) < 1e-9 else (1 if m > 0 else -1)
        win = 1 if hs > as_ else (-1 if as_ > hs else None)
        tp = f(r.get('total_points') if sport == 'NBA'
               else r.get('total_goals'))
        if tp is None:
            tp = hs + as_
        ov = None
        if ct is not None:
            ov = None if abs(tp - ct) < 1e-9 else (1 if tp > ct else -1)
        for name, v in side_votes(sport, c).items():
            if cov is not None:
                side_sp[name].add(v == cov, d)
            if win is not None:
                side_ml[name].add(v == win, d)
        for name, (kind, val) in total_votes(sport, c).items():
            if ov is None:
                continue
            if kind == 'VOTE':
                tot_c[name].add(val == ov, d)
            else:
                raw[name].append((val, ov, d))
    # a RAW total score needs a threshold; use the median so the factor is
    # forced to split its own population in half rather than ride a base rate
    for name, rows in raw.items():
        med = sorted(x for x, _, _ in rows)[len(rows) // 2]
        for val, ov, d in rows:
            if val == med:
                continue
            tot_c[name].add((1 if val > med else -1) == ov, d)

    def report(title, cells):
        print(f'{chr(10)}  -- {title} --')
        print(f'     {"factor":30} {"W-L":>9} {"n":>5} {"hit":>7} {"z":>7} '
              f'{"halves":>15}  verdict')
        rows = sorted(cells.items(), key=lambda kv: -(kv[1].z() or -99))
        for name, c in rows:
            if c.n == 0:
                continue
            zz = c.z()
            h1, h2 = c.halves()
            hv = (f'{h1:.0f}/{h2:.0f}%' if h1 is not None else '-')
            if c.n < min_n:
                v = f'n<{min_n}, not read'
            elif zz is None:
                v = '-'
            elif zz >= 2.0 and h1 is not None and h1 > 52.38 and h2 > 52.38:
                v = 'SURVIVES (z>=2, both halves above breakeven)'
            elif zz >= 2.0:
                v = 'clears z=2 but a half is under breakeven'
            elif zz <= -2.0:
                v = 'NEGATIVE, clears'
            else:
                v = 'inside noise'
            print(f'     {name:30} {c.w:>4}-{c.l:<4} {c.n:>5} '
                  f'{100 * c.hit():>6.1f}% {zz:>+7.2f} {hv:>15}  {v}')

    report('SIDE, graded against the stored close spread', side_sp)
    if sport == 'NHL':
        report('SIDE, graded on the OUTRIGHT WINNER (the puckline is '
               '+/-1.5 on nearly every game)', side_ml)
    report('TOTALS, split at each factor\'s own median', tot_c)
    print(f'{chr(10)}  break-even for a -110 bet is {100 * BREAKEVEN:.2f}%. '
          f'A hit rate is NOT a record: anything surviving here must be '
          f're-measured at real prices on real receipts before it reaches a '
          f'card.')
    return 0


def self_test() -> int:
    c = []
    ctx = {'home_efg_pct': 0.55, 'away_efg_pct': 0.50,
           'home_opp_efg_pct': 0.52, 'away_opp_efg_pct': 0.49,
           'home_is_b2b': False, 'away_is_b2b': True,
           'close_spread': -4.5}
    v = side_votes('NBA', ctx)
    c.append((v['own eFG gap'] == 1, 'higher own eFG votes HOME'))
    c.append((v['eFG defence allowed'] == -1,
              'a LOWER eFG allowed is better, so the away team wins that row'))
    c.append((v['back-to-back edge'] == 1,
              'the opponent being on a back-to-back votes for you'))
    c.append((v['BASELINE home side'] == 1, 'the home baseline always votes'))
    c.append((v['BASELINE dog side'] == -1,
              'close_spread -4.5 makes the AWAY team the dog'))
    c.append(('FT-rate edge' not in v,
              'a factor with no columns DOES NOT VOTE (absent, not 0)'))
    v2 = side_votes('NBA', dict(ctx, away_efg_pct=0.55))
    c.append(('own eFG gap' not in v2, 'an exactly equal gap does not vote'))
    v3 = side_votes('NHL', {'home_goalie_gsaa': 5.0, 'away_goalie_gsaa': 1.0,
                            'home_xga_per60': 2.5, 'away_xga_per60': 3.1})
    c.append((v3['goalie GSAA gap'] == 1, 'the better goalie votes for HOME'))
    c.append((v3['xGA/60 gap'] == 1,
              'conceding fewer expected goals is better, so HOME'))
    c.append((b(True) == 1.0 and b('false') == 0.0 and b(None) is None,
              'the boolean reader handles bool, string and None'))

    cell = Cell()
    for i in range(60):
        cell.add(i % 2 == 0, f'2026-11-{(i % 28) + 1:02d}')
    c.append((cell.n == 60 and abs(cell.hit() - 0.5) < 1e-9,
              'a 50% cell reads 50%'))
    c.append((cell.z() is not None and cell.z() < 0,
              'and scores negative against a 52.38% break-even'))
    cell.add(None, 'x')
    c.append((cell.p == 1 and cell.n == 60,
              'a push counts as a push and leaves n alone'))
    c.append((Cell().hit() is None, 'an empty cell is None, not 0'))
    lw = last_write({'a': '2026-12-01T00:00:00', 'b': '2026-12-05T00:00:00'},
                    ('a', 'b'))
    c.append((lw == iso('2026-12-05T00:00:00'),
              'last_write takes the NEWEST stamp, not the first'))
    c.append((last_write({'a': None}, ('a',)) is None,
              'a row with no stamp returns None so it can be dropped'))

    bad = [m for ok, m in c if not ok]
    for ok, m in c:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(c) - len(bad)}/{len(c)} self-test checks pass')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default='NBA', choices=sorted(CFG))
    ap.add_argument('--min-n', type=int, default=30)
    ap.add_argument('--days', type=int, default=400)
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    return run(a.sport, a.min_n, a.days)


if __name__ == '__main__':
    raise SystemExit(main())
