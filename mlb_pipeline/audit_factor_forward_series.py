# -*- coding: utf-8 -*-
"""Record every factor's FORWARD record, one graded slate at a time.

WHY THIS EXISTS. A single night's factor tally is worthless, and we proved
it twice in three days. On 12-03, 17 of 23 NCAAB games went OVER, so every
total factor read 73-93% on its OVER calls and 14-40% on its UNDER calls;
the tally ranked `venue scoring vs close` first at 19-4. On 12-04, 5 of 18
went over and that same factor went 4-13. Of the 21 factors present on both
near-mirror nights, 15 flipped sign. They were reading the slate, not the
games.

WHY FORWARD AND NOT A BACKTEST. For the factors that matter most -- turnover
rate, FT rate, eFG, h2h, money flow -- a backtest is impossible:
`team_form_enriched_at` lands AFTER tip on roughly three quarters of
ncaab_game_context rows, so their stored history contains the games they are
meant to predict. Forward recording is the only clean evidence they can ever
have. The walk-forward figures in BASELINE below are the ones that COULD be
tested, over 8,866 games, and they are carried here so a forward run can be
compared against something.

WHAT IT GUARANTEES
  * IDEMPOTENT. One row per (game_date, sport, factor, market, pointed) with
    a unique index; a re-run upserts. A doubled night would inflate every
    rate built on the table -- the same failure class as the 30,079 surplus
    receipts.
  * IT REFUSES A PARTIAL NIGHT. If any game on the slate has no final it
    stops, because a slate recorded half-graded is a slate that will never
    be completed and will quietly skew the series. --partial overrides and
    stores games_settled so the gap is visible.
  * IT STORES THE DIRECTION SPLIT. A factor is only interesting if it beats
    break-even in BOTH directions; one-sided accuracy is the base rate.
    Pooling that away is exactly what made the 12-03 read wrong.
  * IT RECORDS THE LEAK STAMP. late_stamped counts context rows whose
    feature columns were written after tip. A night with late_stamped > 0 is
    recorded but is not clean evidence for the leak-prone columns.
  * IT ASSERTS THE SPREAD CONVENTION before using it, against settled games.

CLI
    python audit_factor_forward_series.py                 # yesterday ET
    python audit_factor_forward_series.py --date 2026-12-04
    python audit_factor_forward_series.py --date 2026-12-04 --dry-run
    python audit_factor_forward_series.py --report
    python audit_factor_forward_series.py --self-test

Exit 0 = recorded (or clean report), 1 = refused/failed, 2 = crashed.
"""
import argparse
import collections
import datetime
import json
import math
import os
import sys
import time

import requests

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(HERE, '.env'), os.path.join(os.path.dirname(HERE), '.env')):
    if os.path.exists(_p):
        try:
            from dotenv import load_dotenv
            load_dotenv(_p, override=False)
        except ImportError:
            pass

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
HW = dict(H, **{'Content-Type': 'application/json',
                'Prefer': 'resolution=merge-duplicates,return=representation'})

SERIES_TABLE = 'factor_forward_series'
SLATE_TABLE = 'factor_forward_slates'

# NCAAB close_spread is a HOME HANDICAP. Asserted in _assert_convention
# against settled games before anything uses it, because the convention
# differs by sport (NFL stores a home MARGIN) and getting it backwards
# inverts every row this script writes.
HANDICAP_SPORTS = {'NCAAB', 'NBA', 'NHL', 'NCAAF'}

#: The same home-court term compute_margin_strength.py fits SRS with
#: (SPORT_CFG['NCAAB']['hfa']). Zero at a neutral site.
NCAAB_HFA = 3.0

# walk-forward hit rates over 8,866 NCAAB games, for the factors that could
# be rebuilt from final scores. None = not testable on history, so the
# forward series is the only evidence it will have.
BASELINE = {
    'my rating vs market': 0.4961,
    'my rating gap (raw)': 0.4883,
    'my SOS gap': 0.4903,
    'my SOR gap': 0.4893,
    # see THE SOR GATE IS THE DOG SIDE below: 0.5775 on n=71 is the
    # registered expectation, but the control is 'BASELINE dog side'
    # on the SAME nights, not BREAKEVEN.
    'SOR vs market (gate 12)': 0.5909,
    'my season ATS gap': 0.4875,
    'my venue ATS gap': 0.4858,
    'my win% gap': 0.4904,
    'my O/U tendency': 0.4991,
    'venue scoring vs close': 0.5038,
    'all-games scoring vs close': 0.4965,
    'rest edge': 0.4916,
    'BASELINE dog side': 0.5141,
    'BASELINE home side': 0.4958,
    'BASELINE over': 0.5024,
}
BREAKEVEN = 0.5238

# ══ THE CONTEXT ROW IS REWRITTEN AFTER THE GAMES ════════════════════════
# Measured while building this: the 12-04 slate was feature-stamped BEFORE
# tip on 18 of 18 rows when the board was built at 15:00 ET, and the NEXT
# DAY the same 18 rows read late_stamped 17 of 18. The enrichment re-ran
# after the games finished.
#
# So a post-hoc read of ncaab_game_context does not recover what the factor
# said before tip -- it recovers a value computed with the result known.
# Grading these columns the morning after would build the series out of the
# exact leakage the series exists to avoid, and it would look fine.
#
# Therefore: the factors below are only recorded when a PRE-TIP snapshot is
# supplied with --factors-json. Without one they are skipped and said to be
# skipped. The remaining factors are market-derived (the stored close and
# open lines, the pre-tip money-flow archive, the baselines), which the
# enrichment does not touch.
LEAK_PRONE = {
    'own eFG gap', 'eFG defence (lower better)', 'eFG crossed',
    'turnover edge', 'off-reb edge', 'FT-rate edge',
    'offence rating gap', 'defence rating gap', 'adj_em vs market',
    'feed SOS gap', 'feed SOR gap', 'height edge', 'rest edge',
    'SOR vs market (gate 12)',
    'stored cover% gap', 'h2h avg margin',
    'my win% gap', 'my season ATS gap', 'my venue ATS gap',
    'my rating vs market', 'my rating gap (raw)', 'my SOS gap', 'my SOR gap',
    'venue scoring vs close', 'all-games scoring vs close',
    'my O/U tendency', 'stored pace vs 68', 'tempo vs 68',
    'h2h total vs close', 'our projection edge', 'our total edge',
    # every NBA team-stat factor: nba_game_context restamps 26-28% of rows
    # after tip, so these are only honest against a pre-tip snapshot.
    'NBA own eFG gap', 'NBA eFG defence', 'NBA FT-rate edge',
    'NBA turnover edge', 'NBA turnovers forced', 'NBA off-reb edge',
    'NBA offence rating gap', 'NBA defence rating gap',
    'NBA net rating gap', 'NBA injury impact', 'NBA rest edge',
    'NBA back-to-back edge', 'NBA feed SOS gap', 'NBA feed SOR gap',
    'NBA pace both teams', 'NBA offence both teams',
    'NBA defence both teams',
}

# Column aliases. The board snapshot and the raw context row name the same
# quantity differently -- `to_home` vs `home_to_o` -- and reading only the
# snapshot spelling made every four-factor vote vanish silently on the
# context-only path. Both spellings resolve here.
ALIAS = {
    'to_home': ('to_home', 'home_to_o'),
    'to_away': ('to_away', 'away_to_o'),
    'or_home': ('or_home', 'home_or_o'),
    'or_away': ('or_away', 'away_or_o'),
    'ftr_home': ('ftr_home', 'home_ftr_o'),
    'ftr_away': ('ftr_away', 'away_ftr_o'),
    'home_ht': ('home_ht', 'home_avg_ht_in'),
    'away_ht': ('away_ht', 'away_avg_ht_in'),
    'home_rest': ('home_rest', 'home_days_rest'),
    'away_rest': ('away_rest', 'away_days_rest'),
    'home_cover_pct': ('home_cover_pct', 'home_season_cover_pct'),
    'away_cover_pct': ('away_cover_pct', 'away_season_cover_pct'),
    'h2h_games': ('h2h_games', 'h2h_last5_games_played'),
    'h2h_margin': ('h2h_margin', 'h2h_last5_avg_margin'),
    'h2h_total': ('h2h_total', 'h2h_last5_avg_total'),
    # ══ 2026-12-08 · MONEY FLOW WAS NEVER MEASURED ════════════════════
    # Andy: "why isnt money flwo on the factor doc?"
    #
    # side_factors and total_factors both read `g.get('flow')`. No context
    # table has a `flow` column -- NCAAB stores it as `oddscrowd_snapshot`
    # -- so the read was None on every game and the two money-flow factors
    # have NEVER produced a single row in factor_forward_series. The only
    # places the key appeared were the reader and two self-tests that build
    # the dict by hand, which is exactly why the tests passed while
    # production measured nothing ([[feedback_a_zero_fill_column_can_have_a
    # _populated_twin]], [[feedback_the_guard_was_never_asked]]).
    #
    # Measured on tonight's slate: oddscrowd_snapshot is filled on 35 of 43
    # games, carrying money%, bets%, divergence and a pick per market.
    'flow': ('flow', 'oddscrowd_snapshot'),
}


def pick(g, name):
    """Read a field under either the snapshot or the context spelling."""
    for k in ALIAS.get(name, (name,)):
        if g.get(k) is not None:
            return g.get(k)
    return None


def _get(table, select='*', retries=4, **params):
    """Paged read with retry. A read timeout used to abort a whole build and
    leave a stale artefact that then read as 'no data'."""
    out, start = [], 0
    while True:
        h = dict(H, Range=f'{start}-{start + 999}')
        p = dict(params, select=select)
        chunk = None
        for i in range(retries):
            try:
                r = requests.get(f'{SB}/rest/v1/{table}', headers=h, params=p,
                                 timeout=180)
                r.raise_for_status()
                chunk = r.json()
                break
            except requests.exceptions.RequestException:
                if i == retries - 1:
                    raise
                time.sleep(2 * (i + 1))
        out.extend(chunk)
        if len(chunk) < 1000:
            return out
        start += 1000


def _table_exists(table):
    try:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=dict(H, Range='0-0'),
                         params={'select': 'id'}, timeout=60)
        return r.status_code < 400
    except requests.exceptions.RequestException:
        return False


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def nz(s):
    s = (s or '').lower()
    for a, b in (('state', 'st'), ('.', ''), ('-', ' '), ('&', ' and '),
                 ("'", '')):
        s = s.replace(a, b)
    return ''.join(c for c in s if c.isalnum())


def recpct(s):
    try:
        a, b = str(s).split('-')[:2]
        a, b = int(a), int(b)
        return a / (a + b) if (a + b) else None
    except Exception:
        return None


# ───────────────────────── the factor definitions ─────────────────────────
# Each returns {name: +1 | -1} where +1 points at HOME (or OVER) and -1 at
# AWAY (or UNDER). A factor with no value DOES NOT VOTE -- it is absent from
# the dict rather than counted as 0, so a missing column can never be read
# as a neutral opinion.
def side_factors(g):
    v = {}

    def put(k, val):
        x = f(val)
        if x is not None and x != 0:
            v[k] = 1 if x > 0 else -1

    def gap(a, b):
        x, y = f(pick(g, a)), f(pick(g, b))
        return None if None in (x, y) else x - y

    cs = f(g.get('close_spread'))
    put('our projection edge', g.get('edge_home'))
    put('my rating vs market', g.get('my_disagreement'))
    put('my rating gap (raw)', gap('my_home_rating', 'my_away_rating'))
    put('adj_em vs market', g.get('adj_em_vs_market'))
    put('my SOS gap', gap('my_home_sos', 'my_away_sos'))
    put('feed SOS gap', gap('home_sos', 'away_sos'))
    put('feed SOR gap', gap('home_sor', 'away_sor'))
    # RAW, not a vote: the direction is the deviation from tonight's
    # own median, and the magnitude is the whole claim. RAW_GATE holds
    # the 12-point threshold. HFA is zero at a neutral site.
    sorgap = gap('home_sor', 'away_sor')
    if sorgap is not None and cs is not None:
        hfa = 0.0 if g.get('is_neutral_site') else NCAAB_HFA
        v['SOR vs market (gate 12)'] = ('RAW', sorgap + hfa + cs)
    put('own eFG gap', gap('home_efg_o', 'away_efg_o'))
    ed = gap('home_efg_d', 'away_efg_d')
    put('eFG defence (lower better)', None if ed is None else -ed)
    put('eFG crossed', gap('efg_cross_home', 'efg_cross_away'))
    td = gap('to_home', 'to_away')
    put('turnover edge', None if td is None else -td)
    put('off-reb edge', gap('or_home', 'or_away'))
    put('FT-rate edge', gap('ftr_home', 'ftr_away'))
    put('offence rating gap', gap('home_adj_oe', 'away_adj_oe'))
    od = gap('home_adj_de', 'away_adj_de')
    put('defence rating gap', None if od is None else -od)
    put('height edge', gap('home_ht', 'away_ht'))
    put('rest edge', gap('home_rest', 'away_rest'))
    for nm, hk, ak in (('my win% gap', 'my_home_su', 'my_away_su'),
                       ('my season ATS gap', 'my_home_ats', 'my_away_ats'),
                       ('my venue ATS gap', 'my_home_ats_venue',
                        'my_away_ats_venue')):
        a, b = recpct(g.get(hk)), recpct(g.get(ak))
        if None not in (a, b):
            put(nm, a - b)
    put('stored cover% gap', gap('home_cover_pct', 'away_cover_pct'))
    if f(pick(g, 'h2h_games')):
        put('h2h avg margin', pick(g, 'h2h_margin'))
    mv = f(g.get('spread_move'))
    if mv:
        # close - open on a HOME HANDICAP: more negative = home shortened
        put('line move (toward)', -mv)
    fl = pick(g, 'flow') or {}
    for mk, lbl in (('rl', 'money flow / spread'), ('ml', 'money flow / ML')):
        s = fl.get(mk)
        if isinstance(s, dict) and s.get('money') is not None:
            pk = str(s.get('pick') or '').upper()
            if pk in ('HOME', 'AWAY'):
                sgn = 1 if pk == 'HOME' else -1
                put(lbl, sgn * (f(s['money']) - 50))
                d = f(s.get('div'))
                if d is not None:
                    put(lbl + ' divergence', sgn * d)
    v['BASELINE home side'] = 1
    if cs:
        v['BASELINE dog side'] = 1 if cs > 0 else -1
    return v


#: The gap-shaped side factors, as (factor name, builder). Each builder
#: returns the SIGNED magnitude whose sign is the factor's direction:
#: positive points at HOME, negative at AWAY -- exactly what `put()` reduces
#: to +1/-1 inside `side_factors`. Names are spelled to match `side_factors`
#: so the two can be joined, and `test_side_gaps_match_side_factors.py`
#: asserts the signs agree on every real slate row rather than trusting it.
#:
#: Money-flow factors are deliberately absent: a money percentage is not a
#: gap between the two teams and "biggest on the board" is meaningless for
#: it. `oddscrowd_snapshot` already carries those numbers raw.
_SIDE_GAP_SPEC = (
    ('our projection edge', lambda g, gap: f(g.get('edge_home'))),
    ('my rating vs market', lambda g, gap: f(g.get('my_disagreement'))),
    ('my rating gap (raw)', lambda g, gap: gap('my_home_rating',
                                               'my_away_rating')),
    ('adj_em vs market', lambda g, gap: f(g.get('adj_em_vs_market'))),
    ('my SOS gap', lambda g, gap: gap('my_home_sos', 'my_away_sos')),
    ('feed SOS gap', lambda g, gap: gap('home_sos', 'away_sos')),
    ('feed SOR gap', lambda g, gap: gap('home_sor', 'away_sor')),
    ('own eFG gap', lambda g, gap: gap('home_efg_o', 'away_efg_o')),
    ('eFG defence (lower better)', lambda g, gap: _neg(gap('home_efg_d',
                                                          'away_efg_d'))),
    ('eFG crossed', lambda g, gap: gap('efg_cross_home', 'efg_cross_away')),
    ('turnover edge', lambda g, gap: _neg(gap('to_home', 'to_away'))),
    ('off-reb edge', lambda g, gap: gap('or_home', 'or_away')),
    ('FT-rate edge', lambda g, gap: gap('ftr_home', 'ftr_away')),
    ('offence rating gap', lambda g, gap: gap('home_adj_oe', 'away_adj_oe')),
    ('defence rating gap', lambda g, gap: _neg(gap('home_adj_de',
                                                   'away_adj_de'))),
    ('height edge', lambda g, gap: gap('home_ht', 'away_ht')),
    ('rest edge', lambda g, gap: gap('home_rest', 'away_rest')),
    ('stored cover% gap', lambda g, gap: gap('home_cover_pct',
                                             'away_cover_pct')),
    ('my win% gap', lambda g, gap: _recgap(g, 'my_home_su', 'my_away_su')),
    ('my season ATS gap', lambda g, gap: _recgap(g, 'my_home_ats',
                                                 'my_away_ats')),
    ('my venue ATS gap', lambda g, gap: _recgap(g, 'my_home_ats_venue',
                                                'my_away_ats_venue')),
    ('h2h avg margin',
     lambda g, gap: (f(pick(g, 'h2h_margin'))
                     if f(pick(g, 'h2h_games')) else None)),
    ('line move (toward)', lambda g, gap: _neg(f(g.get('spread_move')))),
)


def _neg(x):
    return None if x is None else -x


def _recgap(g, hk, ak):
    a, b = recpct(g.get(hk)), recpct(g.get(ak))
    return None if None in (a, b) else a - b


def side_gaps(g):
    """{factor name: signed magnitude}. The MAGNITUDE `side_factors` throws away.

    == 2026-12-13 · A DIRECTION IS NOT A MARGIN, AND WE STORED ONLY THE
    == DIRECTION ===========================================================
    ANDY: "i need the engine to be thinking like the other agent and myself
    are" -> "yes widen pretip_snapshot with the gaps and ranks".

    The owner card's reasoning is written in magnitudes and in RANKS:
    "rebounding 18.8, biggest on the board", "free throws 23.4", "both
    factors agree on the underdog (9.4 and 10.9)". `pretip_snapshot` stored
    `{name: +1|-1}` and nothing else, so none of that was ever a number in
    this table -- and "biggest on the board" was not recoverable AT ALL,
    because it is a rank against the night's own slate and nothing persisted
    the slate it was ranked against.

    That is why B345 could test six forms of the stated rule (direction,
    absolute gap band, per-night rank, combined rank, line move, dog/fav)
    only by RECONSTRUCTING gaps from the context row -- which is valid for
    the ratings columns (`updated_at` late on 1.5%) but is exactly the
    post-hoc read the pre-tip snapshot exists to avoid. With gaps stored,
    the rule as Andy states it becomes measurable in its own terms, from
    evidence captured before tip.

    Sign convention is `side_factors`': positive points at HOME. The
    builders live in `_SIDE_GAP_SPEC` and use the SAME `gap()`/`pick()`
    plumbing, and a test asserts sign agreement on real rows -- a second
    definition of the same quantity is a drift bug waiting to happen, so it
    is pinned rather than hoped for.

    A factor with no value is ABSENT, never 0.0 -- the same rule
    `side_factors` follows, for the same reason: a missing column must not
    read as "the teams are level".
    """
    def gap(a, b):
        x, y = f(pick(g, a)), f(pick(g, b))
        return None if None in (x, y) else x - y

    out = {}
    for name, build_fn in _SIDE_GAP_SPEC:
        try:
            v = build_fn(g, gap)
        except (TypeError, ValueError):
            v = None
        if v is not None:
            out[name] = float(v)
    return out


def rank_gaps(games_gaps):
    """Rank every factor's |gap| across one night's slate. 1 = biggest.

    `games_gaps` is {game_key: {factor: signed gap}}. Returns
    {game_key: {factor: {'gap', 'abs', 'favours', 'rank', 'of'}}}.

    `of` travels with every rank on purpose: rank 1 of 3 and rank 1 of 113
    are not the same claim, and a stored rank without its field size cannot
    tell them apart ([[feedback_sample_size_with_pct]]). Ties share the
    better rank, so two identical gaps are both "joint 4th" rather than one
    of them being silently demoted.
    """
    pool = collections.defaultdict(list)
    for gk, d in games_gaps.items():
        for name, v in d.items():
            pool[name].append(abs(v))
    order = {name: sorted(vals, reverse=True) for name, vals in pool.items()}
    out = {}
    for gk, d in games_gaps.items():
        e = {}
        for name, v in d.items():
            a = abs(v)
            seq = order[name]
            # A ZERO GAP HAS NO DIRECTION. Caught on the live 12-13
            # board: `rest edge` stored gap 0.0 with favours 'AWAY',
            # because `1 if v > 0 else -1` maps 0.0 to -1. A level matchup
            # recorded as favouring the away side is a fabricated lean, and
            # `side_factors` abstains on exactly this case (put() drops a
            # zero). The measurement is kept -- "these teams are level" is
            # real information -- but it is not given a side.
            e[name] = {'gap': round(v, 4), 'abs': round(a, 4),
                       'favours': (SIDE_WORD.get(1 if v > 0 else -1)
                                   if v != 0 else None),
                       'rank': seq.index(a) + 1, 'of': len(seq)}
        out[gk] = e
    return out


def total_factors(g):
    v = {}

    def put(k, val):
        x = f(val)
        if x is not None and x != 0:
            v[k] = 1 if x > 0 else -1

    ct = f(g.get('close_total'))
    put('our total edge', g.get('total_edge'))
    put('venue scoring vs close', g.get('my_total_disagreement'))
    mt = f(g.get('my_total_all'))
    if None not in (mt, ct):
        put('all-games scoring vs close', mt - ct)
    pa = f(g.get('pace_avg'))
    if pa is not None:
        put('stored pace vs 68', pa - 68.0)
    ht, at = f(g.get('home_tempo')), f(g.get('away_tempo'))
    if None not in (ht, at):
        put('tempo vs 68', (ht + at) / 2 - 68.0)
    ho, ao = recpct(g.get('my_home_ou')), recpct(g.get('my_away_ou'))
    if None not in (ho, ao):
        put('my O/U tendency', (ho + ao) / 2 - 0.5)
    put('total line move', g.get('total_move'))
    h2 = f(pick(g, 'h2h_total'))
    if None not in (h2, ct) and f(pick(g, 'h2h_games')):
        put('h2h total vs close', h2 - ct)
    fl = pick(g, 'flow') or {}
    s = fl.get('total')
    if isinstance(s, dict) and s.get('money') is not None:
        pk = str(s.get('pick') or '').upper()
        if pk in ('OVER', 'UNDER'):
            sgn = 1 if pk == 'OVER' else -1
            put('money flow / total', sgn * (f(s['money']) - 50))
            d = f(s.get('div'))
            if d is not None:
                put('money flow / total divergence', sgn * d)
    v['BASELINE over'] = 1
    return v


# ══ 2026-12-07 · NBA, THE SAME MACHINERY ════════════════════════════════
# Andy: "do what we do for ncaab to nba, should in theory work the same
# factor wise." It might. We cannot tell yet, because NBA has never
# collected it: nba_game_context restamps 26-28% of rows after tip, so a
# post-hoc read is contaminated exactly as NCAAB's is, and no pre-tip
# snapshot has ever been taken for NBA.
#
# Measured on the 167 NBA rows whose every stamp predates tip, the NCAAB
# cell does NOT reproduce: both factors agreeing on the DOG is 10-10
# (50.0%, z=-0.21) against NCAAB's 20-12 (62.5%). n=20 settles nothing, so
# this collects it forward rather than ruling either way.
#
# NBA's columns are the direct analogues -- ft_rate for free-throw rate,
# orb_pct for offensive rebounding, tov_pct/opp_tov_pct for turnovers,
# efg_pct/opp_efg_pct for shooting -- stored as PROPORTIONS (0.181) where
# NCAAB stores percentages (18.1). Only the SIGN of the gap is recorded, so
# the scale difference does not matter.
NBA_SIDE_SPEC = (
    ('NBA own eFG gap',          'efg_pct',      True),
    ('NBA eFG defence',          'opp_efg_pct',  False),
    ('NBA FT-rate edge',         'ft_rate',      True),
    ('NBA turnover edge',        'tov_pct',      False),
    ('NBA turnovers forced',     'opp_tov_pct',  True),
    ('NBA off-reb edge',         'orb_pct',      True),
    ('NBA offence rating gap',   'off_rating',   True),
    ('NBA defence rating gap',   'def_rating',   False),
    ('NBA net rating gap',       'net_rating',   True),
    ('NBA injury impact',        'injury_impact', False),
    ('NBA rest edge',            'rest_days',    True),
    ('NBA back-to-back edge',    'is_b2b',       False),
    ('NBA feed SOS gap',         'sos',          True),
    ('NBA feed SOR gap',         'sor',          True),
)
NBA_TOTAL_SPEC = (
    ('NBA pace both teams',      'pace',         True),
    ('NBA offence both teams',   'off_rating',   True),
    ('NBA defence both teams',   'def_rating',   True),
)


def _bool_num(x):
    if isinstance(x, bool):
        return 1.0 if x else 0.0
    if isinstance(x, str) and x.strip().lower() in ('true','false','t','f'):
        return 1.0 if x.strip().lower() in ('true','t') else 0.0
    return None


def nba_side_factors(g):
    """{name: +1 HOME | -1 AWAY}. A missing column DOES NOT VOTE."""
    v = {}
    for name, suf, higher_better in NBA_SIDE_SPEC:
        hv, av = g.get('home_' + suf), g.get('away_' + suf)
        x, y = f(hv), f(av)
        if x is None or y is None:
            x, y = _bool_num(hv), _bool_num(av)
        if x is None or y is None:
            continue
        d = x - y
        if d == 0:
            continue
        if not higher_better:
            d = -d
        v[name] = 1 if d > 0 else -1
    v['BASELINE home side'] = 1
    cs = f(g.get('close_spread'))
    if cs is not None and cs != 0:
        v['BASELINE dog side'] = 1 if cs > 0 else -1
    return v


def nba_total_factors(g):
    """A positive score votes OVER. Both teams summed, median-free: the
    sign is taken against the league-ish reference the column implies."""
    v = {}
    ct = f(g.get('close_total'))
    for name, suf, _hb in NBA_TOTAL_SPEC:
        hv, av = f(g.get('home_' + suf)), f(g.get('away_' + suf))
        if hv is None or av is None:
            continue
        v[name] = ('RAW', hv + av)
    v['BASELINE over'] = ('VOTE', 1)
    return v


#: Which factor builder each sport uses. A sport absent here cannot be
#: snapshotted or graded -- it refuses rather than silently using NCAAB's
#: column names against a table that does not have them, which would make
#: every factor vanish and read as a clean empty slate.
FACTORS_BY_SPORT = {
    'NCAAB': (lambda g: side_factors(g), lambda g: total_factors(g)),
    'NBA':   (nba_side_factors, nba_total_factors),
}


#: Which gap builder each sport uses. NBA's factors are a different column
#: shape (`nba_side_factors`), so `side_gaps` would silently return {} for
#: it -- absent rather than wrong, but indistinguishable from "no data". A
#: sport absent here is SAID to be absent instead.
GAPS_BY_SPORT = {
    'NCAAB': side_gaps,
}


def side_gaps_for(sport, g):
    fn = GAPS_BY_SPORT.get(str(sport or '').upper())
    return fn(g) if fn else None


def side_factors_for(sport, g):
    fn = FACTORS_BY_SPORT.get(str(sport or '').upper())
    if not fn:
        raise SystemExit(f'{sport}: no factor definitions; refusing to '
                         f'snapshot or grade rather than guess columns')
    return fn[0](g)


def total_factors_for(sport, g):
    fn = FACTORS_BY_SPORT.get(str(sport or '').upper())
    if not fn:
        raise SystemExit(f'{sport}: no factor definitions')
    return fn[1](g)


SIDE_WORD = {1: 'HOME', -1: 'AWAY'}
TOTAL_WORD = {1: 'OVER', -1: 'UNDER'}

#: A slate smaller than this cannot supply a median to vote a raw factor
#: against. Six is the smallest board where a median is not just one of two
#: numbers; below it the raw factors abstain and the build says so.
MIN_SLATE_FOR_MEDIAN = 6

# ══ 2026-12-10 · THE SOR GATE IS THE DOG SIDE ══════════════════
# Andy asked for the extreme-SOR-disagreement signal to be
# pre-registered. Registered below, with its control, because the
# control is most of the story.
#
# The signal: SOR-implied home margin = (home_sor - away_sor) + HFA,
# where HFA is 3.0 at a home game and ZERO when is_neutral_site -- 283 of
# 1,728 stored NCAAB games are neutral and adding a home edge to a game
# with no home team is how a constant offset gets read as an edge
# ([[feedback_orientation_is_not_a_fact_at_a_neutral_site]],
# [[feedback_a_constant_offset_was_a_missing_venue_term]]). The market's
# home margin is -close_spread, so
#
#     disagreement = (home_sor - away_sor) + HFA + close_spread
#
# demeaned against the MEDIAN OF TONIGHT'S OWN SLATE -- no league constant,
# and computable before tip -- voting its sign only when |demeaned| >= 12.
# Measured over the 15 slate dates ncaab_game_context still retains (627
# graded games -- that is the whole sample, not a window):
#
#   gate  0+   312-315  n=627   49.76%  z=-1.31   home-votes 50%
#   gate  8+    76-63   n=139   54.68%  z=+0.54   home-votes 33%
#   gate 12+    39-27   n=66    59.09%  z=+1.09   home-votes 17%
#   gate 14+    26-19   n=45    57.78%  z=+0.72   home-votes 13%
#
# The gate was CHOSEN on this sample, so 59.09% is a selected number and
# z=+1.09 does not clear 2. That alone makes it a candidate, not a finding.
#
# The control kills the independence claim. On those same 66 games:
#
#   SOR gate 12+ (the signal)   39-27  59.09%  z=+1.09
#   blind DOG, same games       40-26  60.61%             <-- BETTER
#
# and the vote agrees with the dog side on 65 of 66. Splitting on agreement
# leaves n=1 disagreeing, so there is no residual to measure: the gate is a
# dog SELECTOR, and the home-vote share falling 50% -> 17% as the gate
# tightens is that selection, not a view
# ([[feedback_model_vote_may_be_a_dog_proxy]]).
#
# It is still worth a forward series, for exactly one question: does the
# gate pick BETTER dogs than dogs at large? Dogs at large on this sample are
# 52.47% (n=627) and 51.09% on |spread| >= 20 (n=92), so the subset is not
# merely big spreads. The series records 'BASELINE dog side' every night, so
# that comparison reads straight off the table -- and it is the ONLY
# comparison that means anything here. Scored against the 52.38% break-even
# this factor would be credited with the dog bias it inherits.
#
# Gate magnitudes, per factor, in points of the demeaned raw value. A
# RAW factor with no entry votes on any non-zero deviation, as before.
RAW_GATE = {'SOR vs market (gate 12)': 12.0}

#: factor -> the factor it must BEAT, where the break-even is the wrong
#: bar. A factor that inherits a known bias has to be scored against
#: that bias, or the bias is reported as its edge
#: ([[feedback_a_fade_that_demeaning_reproduces_is_a_bias]]).
CONTROL = {'SOR vs market (gate 12)': 'BASELINE dog side'}


def _median(xs):
    v = sorted(x for x in xs if x is not None)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2.0


def _marker(d):
    """-> ('VOTE'|'RAW', value) for a factor direction.

    A plain +1/-1 is a VOTE. nba_total_factors instead emits ('RAW', x) or
    ('VOTE', x), and the snapshot round-trips those tuples through JSON as
    LISTS -- which is what made TOTAL_WORD[d] raise "unhashable type:
    'list'". Both shapes are accepted here so a stored snapshot and a fresh
    computation read identically.
    """
    if isinstance(d, (list, tuple)):
        if len(d) == 2 and str(d[0]).upper() in ('RAW', 'VOTE'):
            return str(d[0]).upper(), f(d[1])
        return 'VOTE', None
    return 'VOTE', f(d)


def _as_vote(d, ref, gate=0.0):
    """Normalise a direction to +1 / -1, or None to abstain.

    A RAW value needs a reference; without one it does NOT vote, because
    guessing a direction is how a factor gets a record it never earned.

    `gate` is a minimum deviation from the reference, in the raw value's own
    units. Below it the factor abstains. A gated factor must therefore carry
    an n far smaller than the slate size, and that is the point: the gate IS
    the claim (see RAW_GATE).
    """
    tag, val = _marker(d)
    if val is None:
        return None
    if tag == 'VOTE':
        return 1 if val > 0 else (-1 if val < 0 else None)
    if ref is None:
        return None
    if abs(val - ref) < max(gate, 1e-12):
        return None
    return 1 if val > ref else -1



def _assert_convention(settled, sport):
    """close_spread must be a HOME HANDICAP for this sport. Proven on
    lopsided settled games: the favourite must carry the negative number."""
    if sport not in HANDICAP_SPORTS:
        raise SystemExit(f'{sport}: no asserted spread convention; refusing '
                         f'to grade rather than guess one')
    cand = [r for r in settled
            if f(r.get('close_spread')) is not None
            and abs(r['home_score'] - r['away_score']) >= 15
            and abs(f(r['close_spread'])) >= 10]
    if len(cand) < 3:
        return None       # too thin to prove tonight; the season proof stands
    agree = sum(1 for r in cand
                if ((r['home_score'] - r['away_score']) > 0)
                == (f(r['close_spread']) < 0))
    rate = agree / len(cand)
    if rate < 0.80:
        raise SystemExit(
            f'{sport} close_spread looks INVERTED: on {len(cand)} lopsided '
            f'games the favourite won outright only {rate:.0%} of the time. '
            f'Refusing to grade -- a flipped sign would write every row '
            f'backwards.')
    return f'{agree}/{len(cand)} lopsided games agree ({rate:.0%})'


def snapshot(date, sport, dry=False):
    """Capture, BEFORE TIP, which way each factor points on each game.

    This has to run pre-game. The context row is rewritten after the games
    -- 12-04 read 0 of 18 late-stamped when the board was built and 17 of 18
    the next morning -- so the grader cannot recover the pre-tip direction
    by re-reading it. Directions are what the grader needs, so directions
    are what is stored.
    """
    ctx = _get(f'{sport.lower()}_game_context', '*', game_date=f'eq.{date}')
    if not ctx:
        print(f'no {sport} context rows for {date}')
        return 1
    late = sum(1 for c in ctx
               if c.get('game_time_et') and c.get('team_form_enriched_at')
               and str(c['team_form_enriched_at']) >= str(c['game_time_et']))
    games = {}
    gaps_by_key = {}
    for c in ctx:
        g = dict(c)
        g.update({'away': c.get('away_team'), 'home': c.get('home_team')})
        key = f"{nz(c.get('away_team'))}|{nz(c.get('home_team'))}"
        games[key] = {'side': side_factors_for(sport, g),
                      'total': total_factors_for(sport, g)}
        _g = side_gaps_for(sport, g)
        if _g is not None:
            gaps_by_key[key] = _g
    # ══ 2026-12-13 · THE MAGNITUDE AND ITS RANK ON THE BOARD ════════════
    # Directions alone could not express the reasoning these snapshots are
    # meant to evidence: "rebounding 18.8, biggest on the board". The rank
    # is computed HERE because it is a property of the night's whole slate,
    # and nothing downstream can reconstruct a slate that has since been
    # rewritten. Attached as a sibling of `side`/`total`; `build()` reads
    # only those two keys, so this is additive.
    if gaps_by_key:
        for key, e in rank_gaps(gaps_by_key).items():
            games[key]['gaps'] = e
    nvotes = sum(len(v['side']) + len(v['total']) for v in games.values())
    ngaps = sum(len(v.get('gaps') or {}) for v in games.values())
    print(f'=== pre-tip snapshot · {sport} · {date} ===')
    print(f'  {len(games)} game(s), {nvotes} factor direction(s) captured')
    if sport.upper() in GAPS_BY_SPORT:
        print(f'  {ngaps} gap magnitude(s) with their rank on this board')
    else:
        print(f'  NO gap magnitudes: {sport} is not in GAPS_BY_SPORT '
              f'(its factors are a different column shape). Directions only.')
    print(f'  late-stamped RIGHT NOW: {late} of {len(ctx)}'
          + ('  <-- already contaminated before tip; the snapshot records '
             'that' if late else '  (clean)'))
    if late:
        print('  WARNING: a non-zero count here means the enrichment had '
              'already\n  re-run before tip, so even this capture is not '
              'clean for those rows.')
    # ══ 2026-12-07 · A LATER RUN MUST NOT CLOBBER A CLEAN SNAPSHOT ═══════
    # This upserted on (game_date, sport) unconditionally, so whichever run
    # went last won -- including a contaminated one. Measured today: the
    # snapshot had landed exactly ONCE in the table's whole life (12-07,
    # typed by hand); 12-05 and 12-06 are both MISSING, because the step is
    # gated on mode=='full', `full` only fires at 8:20am and 10am ET, and
    # the slate is not built until ~10:27am-12:20pm ET. So the scheduled
    # run found no context rows, returned 1, and showed amber under
    # --detector every day without anyone reading it
    # (feedback_green_step_that_writes_nothing, in the other direction).
    #
    # With the step now also running on the 4pm ET pre-tip slot, two runs a
    # day can write, and the LATER one is the more likely to be dirty. So
    # the rule is explicit: more games wins, and at equal games a cleaner
    # read wins. Never silently replace evidence with worse evidence.
    prev = _get(SLATE_TABLE, 'games_on_slate,late_stamped,snapshot_at,'
                             'pretip_snapshot',
                game_date=f'eq.{date}', sport=f'eq.{sport}')
    if prev and (prev[0].get('pretip_snapshot') or None):
        p_games = int(prev[0].get('games_on_slate') or 0)
        p_late = int(prev[0].get('late_stamped') or 0)
        if (len(ctx) < p_games) or (len(ctx) == p_games and late > p_late):
            print(f'  REFUSING to overwrite the stored snapshot: it holds '
                  f'{p_games} game(s) at {p_late} late-stamped, taken '
                  f'{str(prev[0].get("snapshot_at"))[:19]}; this run has '
                  f'{len(ctx)} at {late}. The stored one is better evidence.')
            return 0
    if dry:
        print('  [DRY RUN] nothing written')
        return 0
    row = {'game_date': date, 'sport': sport,
           'games_settled': 0, 'games_on_slate': len(ctx),
           'late_stamped': late,
           'pretip_snapshot': games,
           'snapshot_at': datetime.datetime.now(
               datetime.timezone.utc).isoformat()}
    r = requests.post(f'{SB}/rest/v1/{SLATE_TABLE}', headers=HW,
                      params={'on_conflict': 'game_date,sport'},
                      data=json.dumps([row]), timeout=120)
    r.raise_for_status()
    print('  stored on factor_forward_slates.pretip_snapshot')
    print('  the post-game run will grade against this, not the rewritten '
          'context row')
    return 0


def _load_pretip(date, sport):
    """The stored pre-tip directions, if the snapshot step ran."""
    try:
        rows = _get(SLATE_TABLE, 'pretip_snapshot,snapshot_at',
                    game_date=f'eq.{date}', sport=f'eq.{sport}')
    except requests.exceptions.RequestException:
        return None, None
    if not rows:
        return None, None
    return rows[0].get('pretip_snapshot'), rows[0].get('snapshot_at')


def build(date, sport, factors_json=None):
    """Grade one slate. Returns (slate_row, counts) or raises SystemExit."""
    ctx = _get(f'{sport.lower()}_game_context', '*', game_date=f'eq.{date}')
    if not ctx:
        raise SystemExit(f'no {sport} context rows for {date}')
    res = _get(f'{sport.lower()}_game_results',
               'game_date,home_team,away_team,home_score,away_score,'
               'close_spread,close_total', game_date=f'eq.{date}')
    settled = [r for r in res
               if r.get('home_score') is not None
               and r.get('away_score') is not None]
    proof = _assert_convention(settled, sport)
    fin = {(nz(r['away_team']), nz(r['home_team'])): r for r in settled}

    # == 2026-12-12 - THIS NUMBER WAS READ AS A CLEANLINESS TEST ========
    # It is a POST-GAME recount off a column the enricher rewrites nightly,
    # and it was overwriting the count `snapshot()` stored at capture time.
    # So 12-08 went 0 -> 43 and 12-11 0 -> 12 without any value changing,
    # and build_game_snapshot_page classified a night clean on
    # `late_stamped == 0`. That test is unrelated to what it claims:
    # 12-09 had late_stamped 0 and contributed ZERO factor evidence (no
    # snapshot), while 12-08 had 43 and contributed 13 factors on 43 games.
    # The real guarantee is enforced per game below -- a LEAK_PRONE factor
    # is only counted when its direction came from a pre-tip snapshot --
    # so the honest cleanliness test is "is there a snapshot", not this.
    # Kept as the diagnostic it is, and NAMED as post-game, so the next
    # reader cannot mistake it again
    # ([[feedback_a_late_stamp_is_not_always_a_leaked_value]]).
    late = sum(1 for c in ctx
               if c.get('game_time_et') and c.get('team_form_enriched_at')
               and str(c['team_form_enriched_at']) >= str(c['game_time_et']))

    # the factor values come from the same builder the board uses, if a
    # snapshot was handed in; otherwise straight off the context row.
    # the stored pre-tip directions win over anything recomputed now
    pretip, snap_at = _load_pretip(date, sport)
    pretip = pretip if isinstance(pretip, dict) else {}
    if pretip:
        print(f'  using the pre-tip snapshot taken {str(snap_at)[:19]} '
              f'({len(pretip)} games)')

    snap = {}
    if factors_json and os.path.exists(factors_json):
        try:
            d = json.load(open(factors_json, encoding='utf-8'))
            for g in d.get('games', []):
                snap[(nz(g.get('away')), nz(g.get('home')))] = g
        except Exception as ex:                                # noqa: BLE001
            print(f'  ! could not read {factors_json}: {ex}')

    counts = collections.defaultdict(lambda: [0, 0])
    skipped = set()
    post_tip_capture = set()
    home = dog = over = sides = totals = joined = 0

    # ══ 2026-12-08 · NBA TOTAL FACTORS CARRIED A RAW VALUE, NOT A VOTE ══
    # nba_total_factors returns ('RAW', home + away) for each column,
    # because a summed pace or offensive rating has no direction until it is
    # compared to something. Nothing ever did that comparison: the grader
    # fed the marker straight into TOTAL_WORD[d] and died with
    # "cannot use 'list' as a dict key" -- a tuple, round-tripped through
    # the snapshot's JSON into a list. So the NBA path has crashed on every
    # run and factor_forward_series holds ZERO NBA rows even though clean
    # pre-tip snapshots exist for 12-07 and 12-08.
    #
    # The reference is the MEDIAN OF TONIGHT'S OWN SLATE. That needs no
    # hardcoded league constant (the thing that just cost us a fake 59.7%)
    # and it recalibrates itself as the league changes. But a median of two
    # games is not a reference, so below MIN_SLATE_FOR_MEDIAN the raw
    # factors do not vote at all and say so, rather than inventing a
    # direction ([[feedback_verdicts_issued_without_a_sample_size]]).
    rows = []
    for c in ctx:
        key = (nz(c.get('away_team')), nz(c.get('home_team')))
        fr = fin.get(key)
        if not fr:
            continue
        joined += 1
        g = dict(c)
        g.update({'away': c.get('away_team'), 'home': c.get('home_team'),
                  'edge_home': None})
        g.update(snap.get(key) or {})
        cs, ct = f(g.get('close_spread')), f(g.get('close_total'))
        hs, as_ = fr['home_score'], fr['away_score']
        margin, tot = hs - as_, hs + as_
        sr = None if cs is None else (1 if margin + cs > 0
                                      else (-1 if margin + cs < 0 else 0))
        tr = None if ct is None else (1 if tot > ct
                                      else (-1 if tot < ct else 0))
        # A leak-prone factor is only trustworthy from a PRE-TIP snapshot.
        # Reading it off the context row after the games is reading a value
        # computed with the result known -- see LEAK_PRONE.
        pkey = f'{key[0]}|{key[1]}'
        stored = pretip.get(pkey) if pretip else None
        # == 2026-12-12 - A SNAPSHOT IS NOT PRE-TIP FOR EVERY GAME ON IT ==
        # The capture is one stamp for the whole slate, but a slate spans
        # twelve hours. `bool(stored)` treated every game on a snapshot
        # night as pre-tip, so a game that had ALREADY TIPPED when the
        # capture ran had its leak-prone directions counted as clean
        # evidence. Measured today across all four snapshot nights: 1 of 86
        # games (12-10, captured 22:04 UTC) tipped before its own capture.
        # One game, but it is the exact contamination this file exists to
        # keep out, and it would grow with every late capture.
        # game_time_et STORES UTC, so this compares to snapshot_at RAW --
        # converting either side first moves the cutoff five hours
        # ([[feedback_game_time_et_stores_utc]]).
        if (stored and snap_at and c.get('game_time_et')
                and str(c['game_time_et']) <= str(snap_at)):
            stored = None
            post_tip_capture.add(pkey)
        pre = (key in snap) or bool(stored)
        sv = ((stored.get('side') if stored else None)
              or side_factors_for(sport, g))
        tv = ((stored.get('total') if stored else None)
              or total_factors_for(sport, g))
        rows.append((cs, sr, tr, pre, sv, tv))

    # A RAW factor's reference is the median of the slate's own values.
    # This pool read _tv ONLY, so a RAW *side* factor could never acquire a
    # reference and _as_vote abstained on it forever -- silently, with no
    # row to show it. No side factor was RAW when that was written, so this
    # is a latent gap being closed, not a behaviour change: every existing
    # side factor goes through put() and emits a plain +1/-1.
    raw_vals = collections.defaultdict(list)
    for _cs, _sr, _tr, _pre, _sv, _tv in rows:
        for d_ in (_sv, _tv):
            for k, d in (d_ or {}).items():
                tag, val = _marker(d)
                if tag == 'RAW' and val is not None:
                    raw_vals[k].append(val)
    refs = {}
    if len(rows) >= MIN_SLATE_FOR_MEDIAN:
        for k, vs in raw_vals.items():
            if len(vs) >= MIN_SLATE_FOR_MEDIAN:
                refs[k] = _median(vs)
    elif raw_vals:
        print(f'  {len(raw_vals)} raw total factor(s) do NOT vote: the slate '
              f'has {len(rows)} graded game(s) and a median needs '
              f'{MIN_SLATE_FOR_MEDIAN}')

    for cs, sr, tr, pre, sv, tv in rows:
        if sr in (1, -1):
            sides += 1
            home += (sr == 1)
            if cs:
                dog += ((1 if cs > 0 else -1) == sr)
            for k, d in (sv or {}).items():
                if k in LEAK_PRONE and not pre:
                    skipped.add(k)
                    continue
                vote = _as_vote(d, refs.get(k), RAW_GATE.get(k, 0.0))
                if vote is None:
                    continue
                counts[(k, 'side', SIDE_WORD[vote])][0 if vote == sr
                                                     else 1] += 1
        if tr in (1, -1):
            totals += 1
            over += (tr == 1)
            for k, d in (tv or {}).items():
                if k in LEAK_PRONE and not pre:
                    skipped.add(k)
                    continue
                vote = _as_vote(d, refs.get(k), RAW_GATE.get(k, 0.0))
                if vote is None:
                    continue
                counts[(k, 'total', TOTAL_WORD[vote])][0 if vote == tr
                                                       else 1] += 1

    if post_tip_capture:
        print(f'  {len(post_tip_capture)} game(s) had ALREADY TIPPED when '
              f'the snapshot was taken ({str(snap_at)[:19]}); their '
              f'leak-prone factors are NOT counted')
    slate = {'game_date': date, 'sport': sport,
             'games_settled': joined, 'games_on_slate': len(ctx),
             'home_covered': home, 'dog_covered': dog, 'went_over': over,
             'sides_graded': sides, 'totals_graded': totals,
             'late_stamped': late}
    return slate, counts, proof, skipped


def upsert(slate, counts, dry=False):
    rows = [{'game_date': slate['game_date'], 'sport': slate['sport'],
             'factor': k, 'market': m, 'pointed': p,
             'right_n': w, 'wrong_n': l}
            for (k, m, p), (w, l) in sorted(counts.items())]
    if dry:
        print(f'  [DRY RUN] would upsert 1 slate row and {len(rows)} factor '
              f'rows; nothing written')
        return len(rows)
    r = requests.post(f'{SB}/rest/v1/{SLATE_TABLE}', headers=HW,
                      params={'on_conflict': 'game_date,sport'},
                      data=json.dumps([slate]), timeout=120)
    r.raise_for_status()
    for i in range(0, len(rows), 200):
        r = requests.post(
            f'{SB}/rest/v1/{SERIES_TABLE}', headers=HW,
            params={'on_conflict': 'game_date,sport,factor,market,pointed'},
            data=json.dumps(rows[i:i + 200]), timeout=120)
        r.raise_for_status()
    return len(rows)


def report(sport):
    try:
        ser = _get(SERIES_TABLE, '*', sport=f'eq.{sport}')
        sl = _get(SLATE_TABLE, '*', sport=f'eq.{sport}')
    except requests.exceptions.RequestException as ex:
        print(f'cannot read the series: {ex}')
        return 1
    if not ser:
        print(f'no {sport} rows recorded yet')
        return 0
    print(f'=== {sport} FORWARD SERIES · {len(sl)} slate(s) ===')
    print(f'{"date":12s} {"games":>6s} {"home":>7s} {"dog":>7s} {"over":>7s} '
          f'{"late stamps":>12s}')
    for s in sorted(sl, key=lambda x: str(x['game_date'])):
        sd, td = s.get('sides_graded') or 0, s.get('totals_graded') or 0
        print(f'{str(s["game_date"]):12s} {s["games_settled"]:6d} '
              f'{(s.get("home_covered") or 0)}/{sd:<5d} '
              f'{(s.get("dog_covered") or 0)}/{sd:<5d} '
              f'{(s.get("went_over") or 0)}/{td:<5d} '
              f'{s.get("late_stamped", 0):12d}')
    agg = collections.defaultdict(lambda: [0, 0])
    bydir = collections.defaultdict(lambda: collections.defaultdict(
        lambda: [0, 0]))
    nights = collections.defaultdict(lambda: collections.defaultdict(
        lambda: [0, 0]))
    for x in ser:
        k = (x['factor'], x['market'])
        agg[k][0] += x['right_n']
        agg[k][1] += x['wrong_n']
        bydir[k][x['pointed']][0] += x['right_n']
        bydir[k][x['pointed']][1] += x['wrong_n']
        nights[k][str(x['game_date'])][0] += x['right_n']
        nights[k][str(x['game_date'])][1] += x['wrong_n']
    print(f'\n{"factor":34s} {"mkt":5s} {"W-L":>9s} {"hit":>6s} {"z":>6s} '
          f'{"base":>6s} {"dirs ok":>8s} {"nights+":>8s}')
    out = []
    for k, (w, l) in agg.items():
        n = w + l
        if n < 20:
            continue
        out.append((w / n, k, w, l, n))
    for hit, k, w, l, n in sorted(out, reverse=True):
        z = (hit - BREAKEVEN) / math.sqrt(0.25 / n)
        b = BASELINE.get(k[0])
        dirs = bydir[k]
        okdirs = sum(1 for d, (a, c) in dirs.items()
                     if (a + c) >= 5 and a / (a + c) > 0.5)
        ndirs = sum(1 for d, (a, c) in dirs.items() if (a + c) >= 5)
        nn = nights[k]
        npos = sum(1 for d, (a, c) in nn.items()
                   if (a + c) >= 5 and a / (a + c) > 0.5)
        print(f'{k[0][:34]:34s} {k[1]:5s} {str(w)+"-"+str(l):>9s} '
              f'{hit*100:5.1f}% {z:+6.2f} '
              f'{(f"{b*100:.1f}%" if b else "--"):>6s} '
              f'{f"{okdirs}/{ndirs}":>8s} {f"{npos}/{len(nn)}":>8s}')
    print('\n  dirs ok  = directions (of those with n>=5) above 50%. A factor '
          'above 50%\n             in only ONE direction is reading the base '
          'rate.')
    print('  nights+  = nights (of those with n>=5) above 50%. A factor that '
          'flips\n             sign across mirror nights is not a signal.')
    print(f'  z is against the {BREAKEVEN:.2%} break-even, not 50%.')
    print('  base = the 8,866-game walk-forward hit rate where one exists; '
          '"--" means\n         the column cannot be backtested and this '
          'series is its only evidence.')
    # A factor with a declared control is scored against THAT, on the same
    # nights, because its break-even z is inflated by the bias it inherits.
    for fk, ck in CONTROL.items():
        for mkt in ('side', 'total'):
            k, kc = (fk, mkt), (ck, mkt)
            if k not in agg or kc not in nights:
                continue
            w, l = agg[k]
            n = w + l
            if not n:
                continue
            dates = set(nights[k])
            cw = sum(a for d, (a, c) in nights[kc].items() if d in dates)
            cl = sum(c for d, (a, c) in nights[kc].items() if d in dates)
            cn = cw + cl
            print(f'\n  CONTROL · {fk} ({mkt})')
            print(f'    the factor      {w}-{l} n={n:<5} {w / n:6.2%}')
            if cn:
                print(f'    {ck[:14]:<14s}  {cw}-{cl} n={cn:<5} '
                      f'{cw / cn:6.2%}  on the same '
                      f'{len(dates)} night(s)')
                d = w / n - cw / cn
                print(f'    the factor is {d * 100:+.2f} pp vs its control. '
                      f'Below zero it is\n    picking WORSE than'
                      f' the bias it '
                      f'rides, whatever its z says.')
            else:
                print(f'    {ck} has no rows on those nights yet')
    return 0


def self_test():
    """The direction logic, with no network and no writes."""
    fails = []

    def ck(label, got, want):
        if got != want:
            fails.append(f'{label}: got {got!r}, want {want!r}')

    # a lower turnover rate is better, so HOME lower => points HOME
    ck('turnover: home lower points HOME',
       side_factors({'to_home': 15.0, 'to_away': 18.0}).get('turnover edge'), 1)
    ck('turnover: home higher points AWAY',
       side_factors({'to_home': 19.0, 'to_away': 18.0}).get('turnover edge'), -1)
    # a lower defensive eFG is better
    ck('eFG defence: home lower points HOME',
       side_factors({'home_efg_d': 46.0, 'away_efg_d': 50.0})
       .get('eFG defence (lower better)'), 1)
    # a lower defence rating is better
    ck('defence rating: home lower points HOME',
       side_factors({'home_adj_de': 95.0, 'away_adj_de': 104.0})
       .get('defence rating gap'), 1)
    # a MISSING column must not vote at all
    ck('a missing pair does not vote',
       'turnover edge' in side_factors({'to_home': 15.0}), False)
    ck('an equal pair does not vote',
       'turnover edge' in side_factors({'to_home': 15.0, 'to_away': 15.0}),
       False)
    # the dog baseline follows the handicap sign
    ck('dog baseline: home favoured points AWAY',
       side_factors({'close_spread': -6.5}).get('BASELINE dog side'), -1)
    ck('dog baseline: away favoured points HOME',
       side_factors({'close_spread': 6.5}).get('BASELINE dog side'), 1)
    ck('home baseline always points HOME',
       side_factors({}).get('BASELINE home side'), 1)
    # ── the gated SOR factor ───────────────────────────────────────────
    K = 'SOR vs market (gate 12)'
    # SOR likes home by 10 + 3 HFA = 13; market says home by 5. +8 to HOME.
    ck('SOR factor is RAW, not a vote',
       side_factors({'home_sor': 5.0, 'away_sor': -5.0,
                     'close_spread': -5.0}).get(K), ('RAW', 8.0))
    ck('SOR factor drops the HFA at a neutral site',
       side_factors({'home_sor': 5.0, 'away_sor': -5.0, 'close_spread': -5.0,
                     'is_neutral_site': True}).get(K), ('RAW', 5.0))
    ck('SOR factor needs the close to have an opinion',
       K in side_factors({'home_sor': 5.0, 'away_sor': -5.0}), False)
    ck('SOR factor needs both ratings',
       K in side_factors({'home_sor': 5.0, 'close_spread': -5.0}), False)
    # a RAW value at exactly the slate reference does not vote
    ck('RAW at the reference abstains', _as_vote(('RAW', 4.0), 4.0), None)
    # the gate is a MINIMUM deviation: inside it, abstain
    g12 = RAW_GATE[K]
    ck('gate abstains inside 12', _as_vote(('RAW', 11.0), 0.0, g12), None)
    ck('gate votes HOME at +12.5', _as_vote(('RAW', 12.5), 0.0, g12), 1)
    ck('gate votes AWAY at -12.5', _as_vote(('RAW', -12.5), 0.0, g12), -1)
    ck('the gate is measured FROM the reference, not from zero',
       _as_vote(('RAW', 12.5), 10.0, g12), None)
    ck('an ungated RAW factor still votes on any deviation',
       _as_vote(('RAW', 0.5), 0.0), 1)
    ck('no reference means no vote however big the value',
       _as_vote(('RAW', 99.0), None, g12), None)
    # the snapshot round-trips the marker through JSON as a LIST, which
    # is the shape that crashed the NBA path. The gate must hold there.
    ck('a JSON list marker abstains inside the gate',
       _as_vote(['RAW', 11.0], 0.0, g12), None)
    ck('a JSON list marker votes outside the gate',
       _as_vote(['RAW', 13.0], 0.0, g12), 1)
    # a RAW factor must never be read off the context row after the games
    ck('the SOR factor is leak-guarded', K in LEAK_PRONE, True)
    # the factor is scored against the dog side, not the break-even
    ck('the SOR factor declares a control',
       CONTROL.get(K), 'BASELINE dog side')
    # totals
    ck('our total edge over the close points OVER',
       total_factors({'total_edge': 4.0}).get('our total edge'), 1)
    ck('our total edge under the close points UNDER',
       total_factors({'total_edge': -4.0}).get('our total edge'), -1)
    ck('over baseline always points OVER',
       total_factors({}).get('BASELINE over'), 1)
    ck('a line move up points OVER',
       total_factors({'total_move': 2.0}).get('total line move'), 1)
    # money flow carries the side it names, not the magnitude's sign
    fl = {'flow': {'rl': {'pick': 'AWAY', 'money': 83, 'div': 17}}}
    ck('flow on AWAY points AWAY',
       side_factors(fl).get('money flow / spread'), -1)
    ck('flow divergence follows the same side',
       side_factors(fl).get('money flow / spread divergence'), -1)
    # a flow reading at exactly 50% is no opinion
    ck('flow at 50% does not vote',
       'money flow / spread' in side_factors(
           {'flow': {'rl': {'pick': 'HOME', 'money': 50}}}), False)
    # an inverted spread convention must RAISE, not grade backwards
    bad = [{'home_score': 50, 'away_score': 80, 'close_spread': -20.0},
           {'home_score': 51, 'away_score': 81, 'close_spread': -21.0},
           {'home_score': 52, 'away_score': 82, 'close_spread': -22.0}]
    try:
        _assert_convention(bad, 'NCAAB')
        fails.append('an inverted close_spread did NOT raise')
    except SystemExit:
        pass
    good = [{'home_score': 80, 'away_score': 50, 'close_spread': -20.0},
            {'home_score': 81, 'away_score': 51, 'close_spread': -21.0},
            {'home_score': 82, 'away_score': 52, 'close_spread': -22.0}]
    try:
        _assert_convention(good, 'NCAAB')
    except SystemExit:
        fails.append('a correct close_spread raised')
    try:
        _assert_convention(good, 'MLB')
        fails.append('an unasserted sport did NOT refuse')
    except SystemExit:
        pass

    if fails:
        print('FAIL - factor forward series self-test')
        for x in fails:
            print(f'   {x}')
        sys.stderr.write('factor forward series self-test FAILED:\n')
        for x in fails:
            sys.stderr.write(f'   {x}\n')
        return 1
    print('all factor forward series cases pass (direction logic, absent '
          'columns do not vote, inverted convention raises)')
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', help='YYYY-MM-DD; default yesterday ET')
    ap.add_argument('--sport', default='NCAAB')
    ap.add_argument('--factors-json',
                    help='optional board snapshot carrying the walk-forward '
                         'fields (my_* / flow); context-only without it')
    ap.add_argument('--partial', action='store_true',
                    help='record a slate that is not fully settled')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--snapshot', action='store_true',
                    help='PRE-GAME: capture which way each factor points, '
                         'before the context row is rewritten')
    ap.add_argument('--report', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()

    if a.self_test:
        return self_test()
    if not SB or not KEY:
        print('SUPABASE_URL / key missing')
        return 1
    if a.report:
        return report(a.sport.upper())

    sport = a.sport.upper()
    # the snapshot runs on TODAY's slate; the grader on yesterday's
    _now = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=5)
    date = a.date or (_now if a.snapshot
                      else _now - datetime.timedelta(days=1)).strftime('%Y-%m-%d')

    for t in (SERIES_TABLE, SLATE_TABLE):
        if not _table_exists(t):
            print(f'{t} does not exist. Apply '
                  f'supabase/migrations/20261205a_factor_forward_series.sql '
                  f'first.\nRefusing to run: writing this series anywhere '
                  f'else would create a second source of truth.')
            return 1

    if a.snapshot:
        return snapshot(date, sport, dry=a.dry_run)

    slate, counts, proof, skipped = build(date, sport, a.factors_json)
    print(f'=== factor forward series · {sport} · {date} ===')
    if proof:
        print(f'  close_spread convention asserted: {proof}')
    print(f'  games on slate {slate["games_on_slate"]}, '
          f'settled+joined {slate["games_settled"]}')
    print(f'  sides graded {slate["sides_graded"]}, '
          f'totals graded {slate["totals_graded"]}')
    print(f'  home covered {slate["home_covered"]}, '
          f'dog covered {slate["dog_covered"]}, '
          f'over {slate["went_over"]}')
    print(f'  feature columns stamped AFTER tip on '
          f'{slate["late_stamped"]} row(s)'
          + ('  <-- leak-prone factors are NOT clean evidence tonight'
             if slate['late_stamped'] else '  (clean)'))

    if skipped:
        print(f'\n  SKIPPED {len(skipped)} leak-prone factor(s). No pre-tip '
              f'snapshot was supplied, and the context row is rewritten '
              f'after the games:\n  this slate read late_stamped '
              f'{slate["late_stamped"]} today while the board saw 0 before '
              f'tip. Pass --factors-json\n  with the snapshot taken before '
              f'tip to record them.')
        print(f'    {", ".join(sorted(skipped))[:300]}')
    if slate['games_settled'] < slate['games_on_slate'] and not a.partial:
        print(f'\nREFUSED: {slate["games_on_slate"] - slate["games_settled"]} '
              f'game(s) on the slate have no final. A half-graded night will '
              f'never be completed and would skew the series silently. '
              f'Re-run when they settle, or pass --partial to record it '
              f'with games_settled stored.')
        return 1
    if not counts:
        print('\nREFUSED: no factor votes were produced. Nothing recorded.')
        return 1

    n = upsert(slate, counts, dry=a.dry_run)
    print(f'\n  {"would record" if a.dry_run else "recorded"} {n} factor rows '
          f'across {len(set((k[0], k[1]) for k in counts))} factors')
    if not a.dry_run:
        print('  re-running this date upserts the same keys; it cannot '
              'double-count')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as ex:                                    # noqa: BLE001
        print(f'CRASHED: {type(ex).__name__}: {ex}')
        sys.exit(2)
