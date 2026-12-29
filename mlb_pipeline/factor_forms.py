#!/usr/bin/env python3
"""Team form rebuilt from FINAL SCORES, for any sport.

The NCAAB factor doc's two bottom sections -- POINTS SCORED AND ALLOWED and
RECORDS AND SITUATIONS -- are not columns. The doc rebuilds them from the
final scores of games already played, which is also what makes them
walk-forward safe by construction. Porting the doc's look to the other four
sports therefore means porting that rebuild, not finding equivalent columns:
measured 2026-12-29, `nba_game_context` has NO points-per-game pair at all,
only pace, so a column-based scoring section would have had to be invented.

== WHAT EACH SPORT ACTUALLY SUPPORTS, MEASURED ==========================
Not every results table carries what the record rows need, and the gaps are
real rather than bugs to chase:

  table                 season  close_spread  total_points
  nba_game_results        yes       yes           yes
  nfl_game_results        yes       yes           yes
  ncaaf_game_results      yes       yes           yes
  nhl_game_results        NO        NO            NO

So NHL gets scoring splits, won-lost and over/under, and **no ATS record**,
because the puck line is not in its results table. An ATS row faked from the
context table's close_spread would be a different number than every other
sport's ATS row means, so NHL simply omits those rows.

Without a season column NHL is bounded by a date floor instead. The season
bound is not optional: NCAAB read "45 home games" for Iowa once because a
rolling window outlived the season.

== THE SPREAD SIGN FLIPS IN EXACTLY ONE SPORT ==========================
Agreement between the sign of `close_spread` and the moneyline favourite,
measured 2026-12-28 and re-used here: NFL 0.6% (n=311), NCAAF 99.5%
(n=926), NCAAB 99.2%, NBA 99.4%, NHL 98.1%. So NFL's close_spread is
POSITIVE when the home team is favoured and every other sport's is negative,
and NCAAF names its columns the NFL way while signing them the NCAAB way.
Getting this backwards silently inverts every ATS record in the section.
"""
from __future__ import annotations
import argparse
import collections
import sys

FORM_SOURCES = {
    'NBA': {'table': 'nba_game_results', 'season_col': 'season',
            'spread_col': 'close_spread', 'sign': 'home_handicap',
            'total_col': 'total_points', 'floor': '2026-10-20'},
    'NHL': {'table': 'nhl_game_results', 'season_col': None,
            'spread_col': None, 'sign': None,
            # nhl_game_results has no total_points column, and asking for an
            # absent column 400s the WHOLE select -- the read then comes
            # back empty and looks like "no rows" rather than an error.
            'total_col': None, 'floor': '2026-10-07'},
    'NFL': {'table': 'nfl_game_results', 'season_col': 'season',
            'spread_col': 'close_spread', 'sign': 'fav_positive',
            'total_col': 'total_points', 'floor': '2026-09-04'},
    'NCAAF': {'table': 'ncaaf_game_results', 'season_col': 'season',
              'spread_col': 'close_spread', 'sign': 'home_handicap',
              'total_col': 'total_points', 'floor': '2026-08-23'},
}


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class Form:
    """Mirrors build_game_snapshot_page.Form so one renderer serves both."""

    __slots__ = ('h_for', 'h_ag', 'a_for', 'a_ag', 'w', 'l',
                 'ats_w', 'ats_l', 'ats_h_w', 'ats_h_l', 'ats_a_w', 'ats_a_l',
                 'ov', 'un', 'has_ats')

    def __init__(self, has_ats=True):
        self.h_for = []
        self.h_ag = []
        self.a_for = []
        self.a_ag = []
        self.w = self.l = 0
        self.ats_w = self.ats_l = 0
        self.ats_h_w = self.ats_h_l = 0
        self.ats_a_w = self.ats_a_l = 0
        self.ov = self.un = 0
        self.has_ats = has_ats

    def all_for(self):
        return self.h_for + self.a_for

    def all_ag(self):
        return self.h_ag + self.a_ag


def spread_cover(hs, aws, close_spread, sign):
    """'H' | 'A' | 'P' | None, under the sport's own sign convention."""
    hs, aws, cs = f(hs), f(aws), f(close_spread)
    if None in (hs, aws, cs) or not sign:
        return None
    margin = hs - aws
    m = (margin + cs) if sign == 'home_handicap' else (margin - cs)
    if abs(m) < 1e-9:
        return 'P'
    return 'H' if m > 0 else 'A'


def build_forms(sport: str, results: list, before: str,
                season: str | None = None) -> dict:
    """{team: Form} from games played before `before`, bounded by the opener.

    `season` is accepted and IGNORED -- see the comment on the floor below
    for the two measurements that took it out of the bound. It stays in the
    signature only so an existing caller does not break.
    """
    del season
    cfg = FORM_SOURCES[sport.upper()]
    has_ats = bool(cfg['spread_col'] and cfg['sign'])
    forms: dict = collections.defaultdict(lambda: Form(has_ats))
    floor = cfg['floor']
    for r in results:
        d = str(r.get('game_date') or '')
        if not d or d >= before:
            continue
        # Bound to the season by the OPENER DATE, and by nothing else.
        #
        # The season column cannot do this job, measured 2026-12-29 on both
        # counts:
        #
        #   * It does not exclude preseason. nba_game_results holds 65 played
        #     games dated before the 10-20 opener and stamped '2026-27',
        #     among them a 119-66 exhibition against the London Lions, a club
        #     in no NBA context row. Season-column-only put those 65 into
        #     every NBA team's record and splits -- 12% of its played rows.
        #   * In football it SPLITS THE CURRENT SEASON IN TWO. The stamp
        #     flips at the calendar year: nfl_game_results holds 242 played
        #     games stamped 2026 and the same season's December games stamped
        #     2027. Resolving the season from the 12-31 BAL@CIN row gave
        #     '2027', whose 16 rows are all unplayed, so the form came back
        #     empty and six rows of that game's card rendered blank.
        #
        # The floor is this season's opener and must be bumped each year;
        # `_stale_floor` below shouts when it has not been.
        if floor and d < floor:
            continue
        hs, aws = f(r.get('home_score')), f(r.get('away_score'))
        if hs is None or aws is None:
            continue
        ht, at = r.get('home_team'), r.get('away_team')
        if not ht or not at:
            continue
        fh, fa = forms[ht], forms[at]
        fh.h_for.append(hs)
        fh.h_ag.append(aws)
        fa.a_for.append(aws)
        fa.a_ag.append(hs)
        if hs > aws:
            fh.w += 1
            fa.l += 1
        elif aws > hs:
            fa.w += 1
            fh.l += 1
        if has_ats:
            cov = spread_cover(hs, aws, r.get(cfg['spread_col']), cfg['sign'])
            if cov == 'H':
                fh.ats_w += 1
                fh.ats_h_w += 1
                fa.ats_l += 1
                fa.ats_a_l += 1
            elif cov == 'A':
                fa.ats_w += 1
                fa.ats_a_w += 1
                fh.ats_l += 1
                fh.ats_h_l += 1
        tot = f(r.get(cfg['total_col'])) if cfg['total_col'] else None
        if tot is None:
            tot = hs + aws
        line = f(r.get('close_total'))
        if line is not None and abs(tot - line) > 1e-9:
            if tot > line:
                fh.ov += 1
                fa.ov += 1
            else:
                fh.un += 1
                fa.un += 1
    return forms


_CACHE: dict = {}


def _stale_floor(sport: str, date: str) -> bool:
    """Shout when the hardcoded opener is a season or more behind `date`.

    The floor is the ONLY season bound (see build_forms), so a floor nobody
    bumped silently folds last season's games into this season's records --
    the quiet kind of wrong that reads fine on the card. 400 days is past
    any single season's span in all four sports.
    """
    floor = FORM_SOURCES[sport.upper()]['floor']
    if not floor or not date:
        return False
    import datetime as _dt
    try:
        gap = (_dt.date.fromisoformat(date)
               - _dt.date.fromisoformat(floor)).days
    except ValueError:
        return False
    if gap > 400:
        print(f'  !! {sport} season floor {floor} is {gap} days before '
              f'{date} -- bump FORM_SOURCES, the form window is spanning '
              f'more than one season')
        return True
    return False


def _page(table, select):
    """Every row of `table`. PostgREST clamps to 1,000, so this pages.

    The clamp is the documented trap behind more than one wrong report in
    this repo: a capped scan empties the RECENT window while lifetime
    totals still look right, because the rows that fall off are the newest.
    """
    import os
    import json as _json
    import urllib.request
    from dotenv import load_dotenv
    load_dotenv('.env')
    url = os.environ['SUPABASE_URL']
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
           or os.environ['SUPABASE_KEY'])
    out, off, step = [], 0, 1000
    while True:
        q = (f'{url}/rest/v1/{table}?select={select}'
             f'&order=game_date.asc,game_id.asc&limit={step}&offset={off}')
        req = urllib.request.Request(
            q, headers={'apikey': key, 'Authorization': 'Bearer ' + key})
        with urllib.request.urlopen(req) as fh:
            batch = _json.loads(fh.read().decode())
        out.extend(batch)
        if len(batch) < step:
            return out
        off += step


def forms_for(sport: str, date: str) -> dict:
    """{team: Form} for `sport` on `date`, cached per (sport, date).

    Cached because it is one scan of the season's results and the read
    generators would otherwise run it once per game on the slate.
    """
    sport = sport.upper()
    k = (sport, date)
    if k in _CACHE:
        return _CACHE[k]
    cfg = FORM_SOURCES[sport]
    cols = ['game_id', 'game_date', 'home_team', 'away_team',
            'home_score', 'away_score', 'close_total']
    for extra in (cfg['spread_col'], cfg['total_col']):
        if extra and extra not in cols:
            cols.append(extra)
    results = _page(cfg['table'], ','.join(cols))
    _stale_floor(sport, date)
    forms = build_forms(sport, results, date)
    _CACHE[k] = forms
    return forms


def self_test():
    ok = fail = 0

    def chk(name, got, want):
        nonlocal ok, fail
        if got == want:
            ok += 1
        else:
            fail += 1
            print(f'  FAIL {name}: got {got!r} want {want!r}')

    # ---- the sign convention, both ways
    # home wins by 4; home handicap -3.5 -> home covers
    chk('hh home covers', spread_cover(104, 100, -3.5, 'home_handicap'), 'H')
    chk('hh away covers', spread_cover(103, 100, -3.5, 'home_handicap'), 'A')
    chk('hh push', spread_cover(103, 100, -3.0, 'home_handicap'), 'P')
    # NFL: +6 means home favoured by 6
    chk('fp home covers', spread_cover(27, 20, 6.0, 'fav_positive'), 'H')
    chk('fp away covers', spread_cover(25, 20, 6.0, 'fav_positive'), 'A')
    # the SAME game grades opposite under the two conventions -- this is the
    # whole reason the sign is configured rather than assumed
    chk('sign actually flips',
        spread_cover(25, 20, 6.0, 'home_handicap'), 'H')
    chk('no sign -> no cover', spread_cover(25, 20, 6.0, None), None)
    chk('missing line', spread_cover(25, 20, None, 'home_handicap'), None)

    rows = [
        # played before the cutoff, in season
        {'game_date': '2026-12-01', 'season': '2026-27', 'home_team': 'A',
         'away_team': 'B', 'home_score': 110, 'away_score': 100,
         'close_spread': -5.5, 'close_total': 200.5},
        {'game_date': '2026-12-02', 'season': '2026-27', 'home_team': 'B',
         'away_team': 'A', 'home_score': 90, 'away_score': 95,
         'close_spread': 2.5, 'close_total': 210.5},
        # on/after the cutoff -- must be excluded
        {'game_date': '2026-12-10', 'season': '2026-27', 'home_team': 'A',
         'away_team': 'B', 'home_score': 999, 'away_score': 0,
         'close_spread': -5.5, 'close_total': 200.5},
        # wrong season -- must be excluded
        {'game_date': '2025-12-01', 'season': '2025-26', 'home_team': 'A',
         'away_team': 'B', 'home_score': 500, 'away_score': 0,
         'close_spread': -5.5, 'close_total': 200.5},
    ]
    fm = build_forms('NBA', rows, '2026-12-10', season='2026-27')
    A, B = fm['A'], fm['B']
    chk('A home scores', A.h_for, [110.0])
    chk('A road scores', A.a_for, [95.0])
    chk('future game excluded', 999.0 in A.h_for, False)
    chk('other season excluded', 500.0 in A.h_for, False)
    chk('A record', (A.w, A.l), (2, 0))
    chk('B record', (B.w, B.l), (0, 2))
    # game 1: margin +10, handicap -5.5 -> home (A) covers
    # game 2: margin -5, handicap +2.5 -> away (A) covers
    chk('A ats', (A.ats_w, A.ats_l), (2, 0))
    chk('A ats home split', (A.ats_h_w, A.ats_h_l), (1, 0))
    chk('A ats road split', (A.ats_a_w, A.ats_a_l), (1, 0))
    # totals: 210 vs 200.5 over; 185 vs 210.5 under
    chk('A ou', (A.ov, A.un), (1, 1))
    chk('has_ats true for NBA', A.has_ats, True)

    # NHL has no spread in results: records yes, ATS no
    nhl_rows = [{'game_date': '2026-12-01', 'home_team': 'X',
                 'away_team': 'Y', 'home_score': 4, 'away_score': 2,
                 'close_total': 5.5}]
    nf = build_forms('NHL', nhl_rows, '2026-12-10')
    X = nf['X']
    chk('nhl record', (X.w, X.l), (1, 0))
    chk('nhl ats stays zero', (X.ats_w, X.ats_l), (0, 0))
    chk('nhl has_ats false', X.has_ats, False)
    chk('nhl total counted', (X.ov, X.un), (1, 0))
    # the date floor stands in for the missing season column
    old = [{'game_date': '2026-05-01', 'home_team': 'X', 'away_team': 'Y',
            'home_score': 9, 'away_score': 0, 'close_total': 5.5}]
    nf2 = build_forms('NHL', old, '2026-12-10')
    chk('nhl pre-floor excluded', 'X' in nf2, False)

    # NFL uses the OTHER sign: a home favourite is +N
    nfl_rows = [{'game_date': '2026-12-01', 'season': '2026', 'home_team': 'H',
                 'away_team': 'V', 'home_score': 27, 'away_score': 20,
                 'close_spread': 6.0, 'close_total': 44.5}]
    ff = build_forms('NFL', nfl_rows, '2026-12-10', season='2026')
    chk('nfl home covered at +6', (ff['H'].ats_w, ff['H'].ats_l), (1, 0))

    # ---- preseason is excluded by the FLOOR even when the season column
    #      agrees. This is the NBA exhibition case, measured 2026-12-29.
    pre = [{'game_date': '2026-10-12', 'season': '2026-27',
            'home_team': 'Blazers', 'away_team': 'London Lions',
            'home_score': 119, 'away_score': 66},
           {'game_date': '2026-11-01', 'season': '2026-27',
            'home_team': 'Blazers', 'away_team': 'Kings',
            'home_score': 100, 'away_score': 110}]
    fm = build_forms('NBA', pre, '2026-12-29', '2026-27')
    chk('preseason excluded by floor', fm['Blazers'].w, 0)
    chk('preseason game not counted', len(fm['Blazers'].all_for()), 1)
    chk('exhibition opponent absent', 'London Lions' in fm, False)
    chk('regular-season loss counted', fm['Blazers'].l, 1)

    # ---- the football season stamp FLIPS at the calendar year, so a
    #      season filter would drop the December half. Measured 2026-12-29
    #      on nfl_game_results: 242 played stamped 2026, December's stamped
    #      2027. Both must count.
    nfl = [{'game_date': '2026-11-20', 'season': 2026, 'home_team': 'CIN',
            'away_team': 'BAL', 'home_score': 24, 'away_score': 17,
            'close_spread': 3.0},
           {'game_date': '2026-12-20', 'season': 2027, 'home_team': 'CIN',
            'away_team': 'BAL', 'home_score': 10, 'away_score': 30,
            'close_spread': 3.0},
           {'game_date': '2026-08-15', 'season': 2026, 'home_team': 'CIN',
            'away_team': 'BAL', 'home_score': 99, 'away_score': 0,
            'close_spread': 3.0}]
    fn = build_forms('NFL', nfl, '2026-12-31')
    chk('both season stamps count', fn['CIN'].w + fn['CIN'].l, 2)
    chk('december half not dropped', len(fn['CIN'].all_for()), 2)
    chk('nfl preseason still excluded', max(fn['CIN'].all_for()), 24.0)
    chk('stale floor quiet in season', _stale_floor('NFL', '2026-12-31'),
        False)
    chk('stale floor shouts next season',
        _stale_floor('NFL', '2028-01-01'), True)

    # ---- every source must DECLARE every key the loader reads. A key it
    #      forgets becomes a column name in the select, and an absent column
    #      400s the whole request: the read then comes back empty and looks
    #      like "no rows" rather than like an error. That is how the NHL
    #      load failed on the first run, on total_points.
    for sp, cfg in FORM_SOURCES.items():
        chk(f'{sp} declares every key', sorted(cfg.keys()),
            ['floor', 'season_col', 'sign', 'spread_col', 'table',
             'total_col'])
    chk('nhl declares no total column',
        FORM_SOURCES['NHL']['total_col'], None)
    chk('nhl declares no spread column',
        FORM_SOURCES['NHL']['spread_col'], None)

    # a sport with no total column still grades O/U off the final score
    nh = [{'game_date': '2026-11-01', 'home_team': 'Kings',
           'away_team': 'Bruins', 'home_score': 4, 'away_score': 2,
           'close_total': 5.5}]
    fnh = build_forms('NHL', nh, '2026-12-29')
    chk('ou from final score when no total col', fnh['Kings'].ov, 1)

    print(f'self-test: {ok} ok, {fail} failed')
    return 0 if fail == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
