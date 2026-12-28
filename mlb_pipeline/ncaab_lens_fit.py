# -*- coding: utf-8 -*-
"""Fit and PROVE an independent NCAAB lens panel. Research harness, no writes.

== WHY THIS FILE EXISTS (2026-11-30) ================================
Andy: "I don't think they are independent feels of the game and I don't
think the engine even weighs them appropriately." He was right, and the
reason is algebra, not data quality.

The panel and the MC simulator both project a game with the textbook
"crossed off/def" form:

    home_pts = ((home_adj_oe + away_adj_de) / 2 / 100) * pace
    away_pts = ((away_adj_oe + home_adj_de) / 2 / 100) * pace
    margin   = home_pts - away_pts

Expand that margin:

    = [(home_oe + away_de) - (away_oe + home_de)] / 2 / 100 * pace
    = [(home_oe - home_de) - (away_oe - away_de)] / 2 / 100 * pace
    = adj_em_gap / 2 / 100 * pace

and `adj_em` IS `adj_oe - adj_de` in our snapshots (checked: 0 of 400 rows
deviate by more than 0.05). So the panel's margin is the KenPom lens's
margin DIVIDED BY TWO -- correlation 1.0, ratio exactly 0.5, measured.
Three "independent rating systems" averaged into that form cannot produce
a second opinion about a SIDE. Measured residual-vs-market correlation
panel-vs-MC was +0.8093 for exactly this reason.

What numerically separated them was never perspective:
  * torvik's latest snapshot is 2026-11-03 -- 26 days stale on 11-29
  * haslam's latest covers 6 teams
  * MC adds simulation noise around the same point estimate
  * the 4th "Jerry" lens has voted no_signal on 274 of 274 rows since
    2026-08-14 (it queried a table that does not exist), so the
    "4/4 lens agreement -> PRIME" rule is unreachable by construction.

Lag and noise are not a lens. This harness therefore builds lenses out of
DISJOINT INPUT FAMILIES and refuses to ship one until it has proved itself
on a holdout the fit never saw.

== THE ONE LEGITIMATE USE OF adj_oe / adj_de ========================
The crossed form's TOTAL does NOT collapse:

    total = [(home_oe + home_de) + (away_oe + away_de)] / 2 / 100 * pace

That is the SUM of the four ratings where the margin is the difference of
differences. corr(crossed total, adj_em_gap margin) = 0.003. So off/def
gives a genuinely independent TOTAL lens while giving no independent
SPREAD lens. The roster below reflects that asymmetry instead of
pretending the same inputs buy two votes.

== RULES THIS FILE ENFORCES ========================================
1. SIGNAL columns must be disjoint across lenses. `home_tempo`,
   `away_tempo` and `is_neutral_site` are declared SCAFFOLDING (a pace
   scalar and a venue flag, not a strength claim) and are exempt -- stated
   out loud rather than smuggled.
2. Every coefficient is FIT ON TRAIN ONLY and every number reported is
   from the HOLDOUT. No hand-chosen weights.
3. Skill is measured against the ACTUAL result, never against the line
   ([[feedback_our_own_projection_is_fit_to_the_line]]).
4. Independence is judged on RESIDUALS-VS-THE-MARKET, because every
   basketball projection correlates ~0.97 with every other one -- good
   teams are favoured and the line knows it
   ([[feedback_the_market_is_already_kenpom]]).
5. A lens whose |residual corr| with an already-accepted lens exceeds
   REJECT_AT is REJECTED as a duplicate, best-holdout-first.
6. Every reported figure carries its n ([[feedback_sample_size_with_pct]]).

CLI
  python ncaab_lens_fit.py                   # fit, test, print the roster
  python ncaab_lens_fit.py --cutoff 2026-11-18
  python ncaab_lens_fit.py --emit-json out.json
"""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import requests

import ncaab_league_tempo as LT

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for _line in _env.read_text().split('\n'):
        if '=' in _line and not _line.startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

DEFAULT_CUTOFF = '2026-11-21'   # train < cutoff <= holdout
RIDGE = 1.0                     # mild; features are standardized first
REJECT_AT = 0.70                # |residual corr| above this = duplicate lens
MIN_HOLDOUT = 40                # below this a lens reports, but cannot ship

# ══ 2026-12-28 · THE BAR WAS PRINTED AND NEVER ENFORCED ═══════════════
# This file has always printed the market's own MAE as "<- the bar every
# lens has to clear", and then shipped every lens that was not a duplicate
# of a better one. So the roster carried `style` at MAE 11.64 against a
# market bar of 9.22 -- 26% worse than reading the closing line -- with a
# 0.243 weight in the panel consensus.
#
# A lens that is far worse than the line is not a second opinion. It is
# noise with a name, and naming it "Style & Four Factors" on the card
# tells a reader there are four independent reads when there are two
# ([[feedback_a_threshold_on_the_read_path_is_not_a_gate]]).
#
# Measured on the holdout this file already computes:
#
#     SPREAD  bar 9.22   market  9.26 (+0.4%)   ratings  9.41 (+2.1%)
#                        style  11.64 (+26.2%)  physical 12.67 (+37.4%)
#                        form   12.70 (+37.7%)
#     TOTAL   bar 13.22  market 13.35 (+1.0%)   effsum  13.99 (+5.8%)
#                        form   15.19 (+14.9%)  style   14.12 (+6.8%)
#                        physical 15.67 (+18.5%)
#
# The tolerance is set IN THE GAP, not on an outcome: on spread the
# surviving pair sits at +0.4%/+2.1% and the next lens is at +26.2%, and
# on total the gap runs +5.8% to +14.9%. 10% sits inside both with room on
# either side. It is declared, not fitted -- no win rate was consulted in
# choosing it ([[feedback_measure_the_rule_you_are_coding]]).
#
# WHAT THIS CHANGES: spread goes market+ratings+style -> market+ratings,
# total goes market+effsum+form -> market+effsum. Which is the roster the
# independence matrix already described -- only `ratings` and `market` are
# genuinely separate (+0.260), while style/form/physical correlate +0.78
# to +0.92 with each other. Five names, two opinions, and one of those two
# is the closing line.
MARKET_MAE_TOLERANCE = 0.10     # a lens may be at most 10% worse than the line

# -- scaffolding: pace scalar + venue flag, exempt from the disjointness
# test because neither asserts anything about team strength.
SCAFFOLD = {'home_tempo', 'away_tempo', 'is_neutral_site'}
#: The 2026-11-22 fit, kept ONLY as the fail-open fallback and as the
#: number `app/index.tsx` still declares. The live divisor is the trailing
#: league mean -- see `ncaab_league_tempo` and `_pace` below.
NCAAB_LEAGUE_AVG_TEMPO = LT.FROZEN_LEAGUE_AVG_TEMPO


def _page(table: str, cols: str, cap: int = 60000) -> list:
    out, off = [], 0
    while off < cap:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, timeout=180,
                         params={'select': cols, 'limit': 1000,
                                 'offset': off})
        if r.status_code != 200:
            raise RuntimeError(f'{table} {r.status_code} {r.text[:200]}')
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def _f(v):
    """float or None -- never a silent 0."""
    if v is None or v == '':
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _pace(c):
    """KenPom possessions at the league's CURRENT tempo, walk-forward.

    2026-12-28: the divisor used to be the frozen 70.501, fitted through
    2026-11-22. The league slowed to 68.3 and the frozen denominator
    turned that drift straight into a -2.89 point bias on every total
    (OVER on 24.4% of games). See `ncaab_league_tempo` for the full
    measurement; it falls back to 70.501 under 200 prior readings, so an
    early-season slate behaves exactly as before.
    """
    h, a = _f(c.get('home_tempo')), _f(c.get('away_tempo'))
    if h is None or a is None:
        return None
    return h * a / LT.divisor_for(c.get('game_date'))


def _neutral(c):
    return 1.0 if c.get('is_neutral_site') else 0.0


def _splits_tilt(c, market='ml'):
    """(money_tilt, bets_tilt) in percentage points, home minus away."""
    s = c.get('splits_summary') or {}
    blk = s.get(market) or {}
    hm, am = blk.get('HOME') or {}, blk.get('AWAY') or {}
    mh, ma = _f(hm.get('money_pct_avg')), _f(am.get('money_pct_avg'))
    bh, ba = _f(hm.get('bets_pct_avg')), _f(am.get('bets_pct_avg'))
    if mh is None or ma is None or bh is None or ba is None:
        return None, None
    return mh - ma, bh - ba


def _oc(c, key):
    """oddscrowd_snapshot[key] -> (money, bets) signed for HOME / OVER."""
    s = (c.get('oddscrowd_snapshot') or {}).get(key) or {}
    m, b, pick = _f(s.get('money')), _f(s.get('bets')), s.get('pick')
    if m is None or b is None or not pick:
        return None, None
    sign = 1.0 if pick in ('HOME', 'OVER') else -1.0
    # stored as the picked side's share; re-express as home/over minus other
    return sign * (2 * m - 100), sign * (2 * b - 100)


# =====================================================================
# LENS DEFINITIONS.  feats() returns a list of floats, or None to skip the
# game.  `cols` is the SIGNAL set -- disjointness is asserted on it.
# =====================================================================

def _ratings_margin(c):
    p, he, ae = _pace(c), _f(c.get('home_adj_em')), _f(c.get('away_adj_em'))
    if None in (p, he, ae):
        return None
    return [(he - ae) * p / 100.0, _neutral(c)]


def _effsum_total(c):
    p = _pace(c)
    v = [_f(c.get(k)) for k in ('home_adj_oe', 'home_adj_de',
                                'away_adj_oe', 'away_adj_de')]
    if p is None or any(x is None for x in v):
        return None
    return [sum(v) / 2.0 / 100.0 * p, _neutral(c)]


def _style(c, total=False):
    p = _pace(c)
    k = ('home_efg_o', 'home_efg_d', 'away_efg_o', 'away_efg_d',
         'home_to_o', 'away_to_o', 'home_or_o', 'away_or_o',
         'home_ftr_o', 'away_ftr_o')
    v = {n: _f(c.get(n)) for n in k}
    if p is None or any(x is None for x in v.values()):
        return None
    if total:
        # shooting + possession volume on BOTH sides -> points environment
        return [(v['home_efg_o'] + v['away_efg_o']
                 + v['home_efg_d'] + v['away_efg_d']) / 4.0,
                (v['home_to_o'] + v['away_to_o']) / 2.0,
                (v['home_or_o'] + v['away_or_o']) / 2.0,
                (v['home_ftr_o'] + v['away_ftr_o']) / 2.0,
                p, _neutral(c)]
    efg = ((v['home_efg_o'] - v['away_efg_d'])
           - (v['away_efg_o'] - v['home_efg_d']))
    return [efg * p / 100.0,
            (v['away_to_o'] - v['home_to_o']) * p / 100.0,
            (v['home_or_o'] - v['away_or_o']) * p / 100.0,
            (v['home_ftr_o'] - v['away_ftr_o']) * p / 100.0,
            _neutral(c)]


def _form(c, total=False):
    if total:
        v = [_f(c.get(k)) for k in ('home_season_over_pct',
                                    'away_season_over_pct',
                                    'home_ou_l10_at_home_overs',
                                    'away_ou_l10_on_road_overs')]
        if any(x is None for x in v):
            return None
        return [(v[0] + v[1]) / 2.0, (v[2] + v[3]) / 2.0, _neutral(c)]
    v = {k: _f(c.get(k)) for k in
         ('home_ats_l10_at_home', 'away_ats_l10_on_road',
          'home_ml_l10_at_home', 'away_ml_l10_on_road',
          'home_season_cover_pct', 'away_season_cover_pct',
          'home_days_rest', 'away_days_rest')}
    if any(x is None for x in v.values()):
        return None
    return [v['home_ats_l10_at_home'] - v['away_ats_l10_on_road'],
            v['home_ml_l10_at_home'] - v['away_ml_l10_on_road'],
            v['home_season_cover_pct'] - v['away_season_cover_pct'],
            v['home_days_rest'] - v['away_days_rest'],
            _neutral(c)]


def _market(c, total=False):
    """Fit on the residual vs the CLOSE. The close is the baseline, never a
    feature -- include it and the lens just reprints the line."""
    if total:
        ot, ct = _f(c.get('open_total')), _f(c.get('close_total'))
        if ot is None or ct is None:
            return None
        om, ob = _oc(c, 'total')
        mt, bt = _splits_tilt(c, 'total')
        m = om if om is not None else (mt if mt is not None else 0.0)
        b = ob if ob is not None else (bt if bt is not None else 0.0)
        return [ot - ct, m / 100.0, (m - b) / 100.0, _neutral(c)]
    os_, cs = _f(c.get('open_spread')), _f(c.get('close_spread'))
    if os_ is None or cs is None:
        return None
    om, ob = _oc(c, 'rl')
    mt, bt = _splits_tilt(c, 'ml')
    m = om if om is not None else (mt if mt is not None else 0.0)
    b = ob if ob is not None else (bt if bt is not None else 0.0)
    # open-minus-close in HOME-MARGIN orientation: close_spread is a home
    # handicap, so -(cs) is the market's home margin.
    return [(-os_) - (-cs), m / 100.0, (m - b) / 100.0, _neutral(c)]


def _physical(c, total=False):
    v = {k: _f(c.get(k)) for k in
         ('home_avg_ht_in', 'away_avg_ht_in',
          'home_frontcourt_avg_ht', 'away_frontcourt_avg_ht',
          'home_avg_class_year', 'away_avg_class_year')}
    if any(x is None for x in v.values()):
        return None
    if total:
        return [(v['home_avg_ht_in'] + v['away_avg_ht_in']) / 2.0,
                (v['home_frontcourt_avg_ht']
                 + v['away_frontcourt_avg_ht']) / 2.0,
                (v['home_avg_class_year']
                 + v['away_avg_class_year']) / 2.0, _neutral(c)]
    return [v['home_avg_ht_in'] - v['away_avg_ht_in'],
            v['home_frontcourt_avg_ht'] - v['away_frontcourt_avg_ht'],
            v['home_avg_class_year'] - v['away_avg_class_year'],
            _neutral(c)]


SPREAD_LENSES = {
    'ratings': dict(
        feats=_ratings_margin, baseline='model',
        cols={'home_adj_em', 'away_adj_em'},
        what="KenPom net efficiency gap at this game's pace",
        fnames=['net efficiency gap, converted at this pace',
                'neutral site']),
    'style': dict(
        feats=lambda c: _style(c, False), baseline='model',
        cols={'home_efg_o', 'home_efg_d', 'away_efg_o', 'away_efg_d',
              'home_to_o', 'away_to_o', 'home_or_o', 'away_or_o',
              'home_ftr_o', 'away_ftr_o'},
        what='four factors only -- how they win, not how good they are',
        fnames=['shooting matchup (eFG%)', 'turnover edge',
                'offensive-rebound edge', 'free-throw-rate edge',
                'neutral site']),
    'form': dict(
        feats=lambda c: _form(c, False), baseline='model',
        cols={'home_ats_l10_at_home', 'away_ats_l10_on_road',
              'home_ml_l10_at_home', 'away_ml_l10_on_road',
              'home_season_cover_pct', 'away_season_cover_pct',
              'home_days_rest', 'away_days_rest'},
        what='recent results, home/road splits and rest -- no ratings',
        fnames=['ATS form, home vs road', 'win form, home vs road',
                'season cover-rate edge', 'rest edge', 'neutral site']),
    'market': dict(
        feats=lambda c: _market(c, False), baseline='close_spread',
        cols={'open_spread', 'splits_summary', 'oddscrowd_snapshot'},
        what='line movement and money-vs-bets divergence -- no team stats',
        fnames=['line movement, open to close', 'money on the home side',
                'money minus tickets (sharp divergence)',
                'neutral site']),
    'physical': dict(
        feats=lambda c: _physical(c, False), baseline='model',
        cols={'home_avg_ht_in', 'away_avg_ht_in', 'home_frontcourt_avg_ht',
              'away_frontcourt_avg_ht', 'home_avg_class_year',
              'away_avg_class_year'},
        what='size and experience -- the roster, not the results',
        fnames=['height edge', 'frontcourt height edge',
                'experience edge (class year)', 'neutral site']),
}

TOTAL_LENSES = {
    'effsum': dict(
        feats=_effsum_total, baseline='model',
        cols={'home_adj_oe', 'home_adj_de', 'away_adj_oe', 'away_adj_de'},
        what='sum of all four off/def ratings at pace (orthogonal to the '
             'gap by algebra: corr 0.003)',
        fnames=['sum of all four ratings, at pace', 'neutral site']),
    'style': dict(
        feats=lambda c: _style(c, True), baseline='model',
        cols={'home_efg_o', 'home_efg_d', 'away_efg_o', 'away_efg_d',
              'home_to_o', 'away_to_o', 'home_or_o', 'away_or_o',
              'home_ftr_o', 'away_ftr_o'},
        what='shooting and possession volume -> points environment',
        fnames=['shooting environment (eFG%)', 'combined turnover rate',
                'combined offensive-rebound rate',
                'combined free-throw rate', 'pace', 'neutral site']),
    'form': dict(
        feats=lambda c: _form(c, True), baseline='model',
        cols={'home_season_over_pct', 'away_season_over_pct',
              'home_ou_l10_at_home_overs', 'away_ou_l10_on_road_overs'},
        what="how these two teams' games have actually scored",
        fnames=['season over-rate', 'over-rate in last 10',
                'neutral site']),
    'market': dict(
        feats=lambda c: _market(c, True), baseline='close_total',
        cols={'open_total', 'splits_summary', 'oddscrowd_snapshot'},
        what='total movement and over/under money -- no team stats',
        fnames=['total movement, open to close', 'money on the over',
                'money minus tickets (sharp divergence)',
                'neutral site']),
    'physical': dict(
        feats=lambda c: _physical(c, True), baseline='model',
        cols={'home_avg_ht_in', 'away_avg_ht_in', 'home_frontcourt_avg_ht',
              'away_frontcourt_avg_ht', 'home_avg_class_year',
              'away_avg_class_year'},
        what='size and experience of both rosters',
        fnames=['combined height', 'combined frontcourt height',
                'combined experience (class year)', 'neutral site']),
}


def assert_disjoint(book: dict, label: str) -> None:
    """A lens that shares a SIGNAL column with another is not a lens."""
    bad = []
    names = list(book)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ov = (book[a]['cols'] & book[b]['cols']) - SCAFFOLD
            if ov:
                bad.append((a, b, sorted(ov)))
    if bad:
        print(f'\n  !! {label}: SIGNAL COLUMNS SHARED BETWEEN LENSES')
        for a, b, ov in bad:
            print(f'     {a} <-> {b}: {", ".join(ov)}')
        raise SystemExit(f'{label} lenses are not disjoint -- fix the roster')
    print(f'  {label}: {len(book)} lenses, signal columns disjoint '
          f'(scaffolding {sorted(SCAFFOLD)} exempt)')


def ridge_fit(X, y, lam=RIDGE):
    """Standardize, ridge-solve, return a predict() closure."""
    mu, sd = X.mean(0), X.std(0)
    sd = np.where(sd < 1e-9, 1.0, sd)
    Z = np.hstack([(X - mu) / sd, np.ones((len(X), 1))])
    A = Z.T @ Z + lam * np.eye(Z.shape[1])
    A[-1, -1] -= lam                       # never penalize the intercept
    w = np.linalg.solve(A, Z.T @ y)

    def predict(Xn):
        Zn = np.hstack([(Xn - mu) / sd, np.ones((len(Xn), 1))])
        return Zn @ w
    return predict, w, mu, sd


def _key(x):
    return (str(x.get('game_date'))[:10], str(x.get('home_team')),
            str(x.get('away_team')))


def run(book, target_name, cutoff, ctx, rmap, emit=None):
    print(f'\n{"=" * 72}\n{target_name.upper()}  '
          f'(train < {cutoff} <= holdout)\n{"=" * 72}')
    assert_disjoint(book, target_name)

    def actual(c):
        r = rmap.get(_key(c))
        if not r:
            return None
        hs, as_ = _f(r.get('home_score')), _f(r.get('away_score'))
        if hs is None or as_ is None:
            return None
        return (hs - as_) if target_name == 'spread' else (hs + as_)

    base_col = 'close_spread' if target_name == 'spread' else 'close_total'
    fitted, report = {}, []
    for name, spec in book.items():
        tr_X, tr_y, ho_X, ho_y, ho_mkt, ho_ids = [], [], [], [], [], []
        for c in ctx:
            v = spec['feats'](c)
            a = actual(c)
            cb = _f(c.get(base_col))
            if v is None or a is None or cb is None:
                continue
            mkt = (-cb) if target_name == 'spread' else cb
            tgt = (a - mkt) if spec['baseline'] != 'model' else a
            if str(c.get('game_date'))[:10] < cutoff:
                tr_X.append(v)
                tr_y.append(tgt)
            else:
                ho_X.append(v)
                ho_y.append(a)
                ho_mkt.append(mkt)
                ho_ids.append(_key(c))
        if len(tr_X) < 60 or len(ho_X) < 10:
            print(f'\n  {name:10s} SKIP  train n={len(tr_X)} '
                  f'holdout n={len(ho_X)} -- too thin to fit')
            continue
        X, y = np.array(tr_X, float), np.array(tr_y, float)
        pred, w, mu, sd = ridge_fit(X, y)
        Xh = np.array(ho_X, float)
        raw = pred(Xh)
        mk = np.array(ho_mkt, float)
        proj = raw if spec['baseline'] == 'model' else mk + raw
        act = np.array(ho_y, float)
        mae = float(np.abs(proj - act).mean())
        bias = float((proj - act).mean())
        cc = (float(np.corrcoef(proj, act)[0, 1]) if len(act) > 4
              else float('nan'))
        resid = proj - mk
        fitted[name] = dict(w=w.tolist(), mu=mu.tolist(), sd=sd.tolist(),
                            baseline=spec['baseline'], what=spec['what'],
                            cols=sorted(spec['cols']),
                            train_n=len(tr_X), holdout_n=len(ho_X),
                            holdout_mae=mae, holdout_corr=cc,
                            holdout_bias=bias)
        report.append(dict(name=name, n=len(ho_X), mae=mae, corr=cc,
                           bias=bias, resid=dict(zip(ho_ids, resid)),
                           spread=float(resid.std())))

    mb_e, mb_n = [], 0
    for c in ctx:
        a = actual(c)
        cb = _f(c.get(base_col))
        if a is None or cb is None or str(c.get('game_date'))[:10] < cutoff:
            continue
        mkt = (-cb) if target_name == 'spread' else cb
        mb_e.append(abs(mkt - a))
        mb_n += 1

    print('\n  -- HOLDOUT SKILL vs the ACTUAL result (not vs the line) --')
    print(f'  {"lens":10s} {"n":>5s} {"MAE":>7s} {"corr":>8s} {"bias":>8s}'
          f' {"resid SD":>9s}')
    for r in sorted(report, key=lambda x: x['mae']):
        print(f'  {r["name"]:10s} {r["n"]:5d} {r["mae"]:7.2f} '
              f'{r["corr"]:+8.4f} {r["bias"]:+8.2f} {r["spread"]:9.2f}')
    if mb_n:
        print(f'  {"[market]":10s} {mb_n:5d} {sum(mb_e) / mb_n:7.2f} '
              f'{"--":>8s} {"--":>8s} {"--":>9s}'
              f'   <- the bar every lens has to clear')

    print('\n  -- INDEPENDENCE: corr of residuals-vs-the-market --')
    print(f'     (|r| near 0 = a separate view.  >= {REJECT_AT} = the '
          f'same lens twice)')
    names = [r['name'] for r in report]
    print('     ' + ' ' * 10 + ''.join(f'{n[:9]:>10s}' for n in names))
    R = {}
    for a in report:
        line = f'     {a["name"]:10s}'
        for b in report:
            common = sorted(set(a['resid']) & set(b['resid']))
            if len(common) < 20:
                line += f'{"n/a":>10s}'
                R[(a['name'], b['name'])] = float('nan')
                continue
            xa = np.array([a['resid'][k] for k in common])
            xb = np.array([b['resid'][k] for k in common])
            r = (float(np.corrcoef(xa, xb)[0, 1])
                 if xa.std() > 1e-9 and xb.std() > 1e-9 else float('nan'))
            R[(a['name'], b['name'])] = r
            line += f'{r:+10.3f}'
        print(line)

    print('\n  -- ROSTER SELECTION (best holdout MAE first, duplicates '
          'rejected) --')
    accepted = []
    bar = (sum(mb_e) / mb_n) if mb_n else None
    ceiling = (bar * (1.0 + MARKET_MAE_TOLERANCE)) if bar else None
    if ceiling:
        print(f'     (market bar {bar:.2f}; a lens must come in under '
              f'{ceiling:.2f} = +{100 * MARKET_MAE_TOLERANCE:.0f}%)')
    for r in sorted(report, key=lambda x: x['mae']):
        dup = None
        for a in accepted:
            rr = R.get((r['name'], a))
            if rr is not None and not np.isnan(rr) and abs(rr) >= REJECT_AT:
                dup = (a, rr)
                break
        if ceiling and r['mae'] > ceiling:
            print(f'  CUT    {r["name"]:10s} MAE {r["mae"]:5.2f} is '
                  f'{100 * (r["mae"] / bar - 1):+.1f}% against the market '
                  f'bar {bar:.2f} -- worse than reading the line')
        elif dup:
            print(f'  REJECT {r["name"]:10s} duplicate of {dup[0]} '
                  f'(residual r={dup[1]:+.3f})')
        elif r['n'] < MIN_HOLDOUT:
            print(f'  HOLD   {r["name"]:10s} holdout n={r["n"]} < '
                  f'{MIN_HOLDOUT} -- independent but unproven')
        else:
            accepted.append(r['name'])
            print(f'  ACCEPT {r["name"]:10s} MAE {r["mae"]:5.2f} '
                  f'n={r["n"]}  ({book[r["name"]]["what"]})')

    if accepted:
        print('\n  -- WEIGHTS (inverse holdout MSE, normalized) --')
        sel = [r for r in report if r['name'] in accepted]
        inv = np.array([1.0 / max(r['mae'] ** 2, 1e-6) for r in sel])
        inv = inv / inv.sum()
        for r, wt in zip(sel, inv):
            print(f'  {r["name"]:10s} weight {wt:6.3f}   '
                  f'(MAE {r["mae"]:5.2f})')
            fitted[r['name']]['weight'] = float(wt)
        for nm in list(fitted):
            if nm not in accepted:
                fitted[nm]['weight'] = 0.0
                fitted[nm]['rejected'] = True
    if emit is not None:
        # The bar goes OUT with the roster. Without it the coefficient file
        # records which lenses were kept but not the number they were kept
        # against, so nothing downstream -- including the test -- can check
        # the rule that selected them
        # ([[feedback_a_models_own_score_is_not_evidence]]).
        emit[target_name] = dict(cutoff=cutoff, accepted=accepted,
                                 market_bar_mae=(round(bar, 4) if bar
                                                 else None),
                                 lenses=fitted)
    return accepted


def blend(book, target_name, c1, c2, ctx, rmap):
    """THE question: four lenses none of which beats the line on its own --
    does COMBINING them beat it?

    That is what a panel is for. Independent estimators average down their
    errors; duplicate ones do not. So this is also the real test of whether
    the independence above is worth anything.

    THREE-WAY SPLIT, because fitting blend weights on the same games the
    blend is then scored on is grading your own homework:

        lens fit   : game_date <  c1
        blend fit  : c1 <= game_date < c2     (stacking set)
        holdout    : game_date >= c2          (never seen by either fit)

    The blend is anchored on the market and shrunk toward it:

        final = market + k * (panel_consensus - market)

    with k fit on the stacking set. k near 0 means the panel knows nothing
    the line does not. k is NOT assumed -- if the data says 0, it says 0.
    """
    print(f'\n{"=" * 72}\n{target_name.upper()} BLEND  (lens fit < {c1} | '
          f'blend fit {c1}..{c2} | holdout >= {c2})\n{"=" * 72}')

    def actual(c):
        r = rmap.get(_key(c))
        if not r:
            return None
        hs, as_ = _f(r.get('home_score')), _f(r.get('away_score'))
        if hs is None or as_ is None:
            return None
        return (hs - as_) if target_name == 'spread' else (hs + as_)

    base_col = 'close_spread' if target_name == 'spread' else 'close_total'

    # ---- 1. fit each lens on the FIRST block only
    models = {}
    for name, spec in book.items():
        X, y = [], []
        for c in ctx:
            v, a, cb = spec['feats'](c), actual(c), _f(c.get(base_col))
            if v is None or a is None or cb is None:
                continue
            if str(c.get('game_date'))[:10] >= c1:
                continue
            mkt = (-cb) if target_name == 'spread' else cb
            X.append(v)
            y.append(a - mkt if spec['baseline'] != 'model' else a)
        if len(X) < 60:
            print(f'  {name:10s} SKIP (lens-fit n={len(X)})')
            continue
        pred, _w, _mu, _sd = ridge_fit(np.array(X, float), np.array(y, float))
        models[name] = (pred, spec)
    print(f'  lenses fitted: {", ".join(sorted(models))}')

    # ---- 2. collect per-game lens projections for the two later blocks
    def collect(lo, hi):
        rows = []
        for c in ctx:
            d = str(c.get('game_date'))[:10]
            if d < lo or (hi and d >= hi):
                continue
            a, cb = actual(c), _f(c.get(base_col))
            if a is None or cb is None:
                continue
            mkt = (-cb) if target_name == 'spread' else cb
            proj = {}
            for name, (pred, spec) in models.items():
                v = spec['feats'](c)
                if v is None:
                    continue
                p = float(pred(np.array([v], float))[0])
                proj[name] = p if spec['baseline'] == 'model' else mkt + p
            if not proj:
                continue
            rows.append(dict(key=_key(c), actual=a, mkt=mkt, proj=proj,
                             close=cb))
        return rows

    stack, hold = collect(c1, c2), collect(c2, None)
    print(f'  blend-fit games {len(stack)}   holdout games {len(hold)}')
    if len(stack) < 60 or len(hold) < 40:
        print('  !! too thin to conclude -- reporting nothing rather than '
              'a number with no n behind it')
        return

    names = sorted(models)

    def consensus(rows):
        """Equal-weight mean of whichever lenses reported on that game.
        Equal weight is deliberate: per-lens weights fit on this little
        data overfit, and the point here is whether the SET carries signal.
        """
        out = []
        for r in rows:
            vals = [r['proj'][n] for n in names if n in r['proj']]
            out.append(sum(vals) / len(vals) if vals else r['mkt'])
        return np.array(out, float)

    # ---- 3. fit the one shrink coefficient k on the stacking block
    cs_s, mk_s = consensus(stack), np.array([r['mkt'] for r in stack], float)
    ac_s = np.array([r['actual'] for r in stack], float)
    dev_s = cs_s - mk_s
    denom = float((dev_s * dev_s).sum())
    k = float(((ac_s - mk_s) * dev_s).sum() / denom) if denom > 1e-9 else 0.0
    print(f'\n  shrink k fit on {len(stack)} games: k = {k:+.4f}')
    print('    k > 0: the panel moves the line the right way.   '
          'k ~ 0: it knows nothing extra.')

    # ---- 4. score on the holdout
    cs_h, mk_h = consensus(hold), np.array([r['mkt'] for r in hold], float)
    ac_h = np.array([r['actual'] for r in hold], float)
    final = mk_h + k * (cs_h - mk_h)
    rows_n = len(hold)

    def mae(v):
        return float(np.abs(v - ac_h).mean())

    print(f'\n  -- HOLDOUT MAE, n={rows_n} --')
    print(f'  {"market (the bar)":26s} {mae(mk_h):6.2f}')
    print(f'  {"panel consensus, raw":26s} {mae(cs_h):6.2f}')
    print(f'  {"market + k*(panel-market)":26s} {mae(final):6.2f}'
          f'   <- the shipped blend')
    for n in names:
        v = np.array([r['proj'].get(n, r['mkt']) for r in hold], float)
        print(f'  {"  " + n:26s} {mae(v):6.2f}')
    gain = mae(mk_h) - mae(final)
    print(f'\n  blend beats the market by {gain:+.3f} points of MAE '
          f'on n={rows_n}')

    # ---- 5. the only test that pays: does it cover?
    print(f'\n  -- ATS / O-U at the CLOSE, holdout n={rows_n} '
          f'(break-even 52.38% at -110) --')
    print(f'  {"threshold":>10s} {"bets":>6s} {"hit":>7s} {"record":>12s}')
    for thr in (0.0, 1.0, 2.0, 3.0, 4.0, 6.0):
        w = l = p = 0
        for r, f_ in zip(hold, final):
            dev = f_ - r['mkt']
            if abs(dev) < thr:
                continue
            if target_name == 'spread':
                # close_spread is a HOME handicap; home covers when
                # actual margin + close_spread > 0
                m = r['actual'] + r['close']
                res = m if dev > 0 else -m
            else:
                d = r['actual'] - r['close']
                res = d if dev > 0 else -d
            if abs(res) < 1e-9:
                p += 1
            elif res > 0:
                w += 1
            else:
                l += 1
        tot = w + l
        if tot == 0:
            print(f'  {thr:10.1f} {0:6d} {"--":>7s} {"no bets":>12s}')
            continue
        hit = 100.0 * w / tot
        flag = ''
        if tot >= 30:
            se = (hit * (100 - hit) / tot) ** 0.5
            z = (hit - 52.38) / se if se > 0 else 0.0
            flag = f'  z={z:+.2f}'
        else:
            flag = '  n<30'
        print(f'  {thr:10.1f} {tot:6d} {hit:6.1f}% '
              f'{f"{w}-{l}-{p}":>12s}{flag}')

    # ---- 6. does AGREEMENT mean anything?  The live resolver promotes
    # 4/4 lens agreement to PRIME. If agreement is uninformative, that rule
    # is not a gate, it is a leak ([[feedback_a_tier_cap_is_not_a_gate]]).
    print(f'\n  -- DOES LENS AGREEMENT PREDICT? holdout n={rows_n} --')
    print('     bucket = how many lenses sit on the same side of the line,')
    print('     graded on the MAJORITY side at the close.')
    print(f'  {"agree":>7s} {"bets":>6s} {"hit":>7s} {"record":>12s}')
    buckets = {}
    for r in hold:
        votes = []
        for n in names:
            if n not in r['proj']:
                continue
            votes.append(1 if r['proj'][n] > r['mkt'] else -1)
        if len(votes) < 2:
            continue
        side = 1 if sum(votes) > 0 else -1
        if sum(votes) == 0:
            continue
        agree = sum(1 for v in votes if v == side)
        if target_name == 'spread':
            m = r['actual'] + r['close']
            res = m if side > 0 else -m
        else:
            d = r['actual'] - r['close']
            res = d if side > 0 else -d
        b = buckets.setdefault(f'{agree}/{len(votes)}', [0, 0, 0])
        if abs(res) < 1e-9:
            b[2] += 1
        elif res > 0:
            b[0] += 1
        else:
            b[1] += 1
    for kk in sorted(buckets):
        w, l, p = buckets[kk]
        tot = w + l
        if tot == 0:
            continue
        hit = 100.0 * w / tot
        if tot >= 30:
            se = (hit * (100 - hit) / tot) ** 0.5
            extra = f'  z={(hit - 52.38) / se:+.2f}' if se > 0 else ''
        else:
            extra = '  n<30'
        print(f'  {kk:>7s} {tot:6d} {hit:6.1f}% '
              f'{f"{w}-{l}-{p}":>12s}{extra}')


def fit_production(book, target_name, accepted, ctx, rmap):
    """Refit the ACCEPTED lenses on every graded game, for shipping.

    The holdout numbers above are the evidence; these coefficients are what
    production uses. Refitting on all data after a split has validated the
    SHAPE is standard -- but it means these exact numbers were never
    held out, so the file records both and never reports the production
    fit as if it were a test result
    ([[feedback_verdicts_issued_without_a_sample_size]]).
    """
    base_col = 'close_spread' if target_name == 'spread' else 'close_total'
    out = {}
    for name in accepted:
        spec = book[name]
        X, y = [], []
        for c in ctx:
            r = rmap.get(_key(c))
            if not r:
                continue
            hs, as_ = _f(r.get('home_score')), _f(r.get('away_score'))
            v, cb = spec['feats'](c), _f(c.get(base_col))
            if v is None or cb is None or hs is None or as_ is None:
                continue
            a = (hs - as_) if target_name == 'spread' else (hs + as_)
            mkt = (-cb) if target_name == 'spread' else cb
            X.append(v)
            y.append(a - mkt if spec['baseline'] != 'model' else a)
        if len(X) < 60:
            print(f'  {name}: production fit SKIPPED (n={len(X)})')
            continue
        Xa, ya = np.array(X, float), np.array(y, float)
        _p, w, mu, sd = ridge_fit(Xa, ya)
        fn = list(spec.get('fnames') or [])
        if len(fn) != Xa.shape[1]:
            raise SystemExit(
                f'{target_name}/{name}: {len(fn)} feature names for '
                f'{Xa.shape[1]} features -- a mislabelled contribution is '
                f'worse than none, fix fnames')
        out[name] = dict(w=w.tolist(), mu=mu.tolist(), sd=sd.tolist(),
                         baseline=spec['baseline'], what=spec['what'],
                         fnames=fn, cols=sorted(spec['cols']),
                         fit_n=len(X))
        print(f'  {name:10s} production fit on n={len(X)}')
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cutoff', default=DEFAULT_CUTOFF)
    ap.add_argument('--blend-c1', default='2026-11-17')
    ap.add_argument('--blend-c2', default='2026-11-24')
    ap.add_argument('--emit-json')
    a = ap.parse_args()

    print('reading ncaab_game_context + ncaab_game_results ...')
    ctx = _page('ncaab_game_context', '*')
    res = _page('ncaab_game_results',
                'game_date,home_team,away_team,home_score,away_score')
    rmap = {_key(x): x for x in res if x.get('home_score') is not None}
    joined = sum(1 for c in ctx if _key(c) in rmap)
    print(f'  context {len(ctx)}  results {len(res)}  joined graded {joined}')

    emit = {}
    acc_s = run(SPREAD_LENSES, 'spread', a.cutoff, ctx, rmap, emit)
    acc_t = run(TOTAL_LENSES, 'total', a.cutoff, ctx, rmap, emit)

    # blend only the lenses that survived the duplicate test
    blend({k: v for k, v in SPREAD_LENSES.items() if k in acc_s},
          'spread', a.blend_c1, a.blend_c2, ctx, rmap)
    blend({k: v for k, v in TOTAL_LENSES.items() if k in acc_t},
          'total', a.blend_c1, a.blend_c2, ctx, rmap)

    if a.emit_json:
        print(f'\n{"=" * 72}\nPRODUCTION FIT (all graded games)\n{"=" * 72}')
        prod = {
            'generated_for': 'ncaab_lens_panel.py',
            'holdout_cutoff': a.cutoff,
            'reject_at': REJECT_AT,
            'market_mae_tolerance': MARKET_MAE_TOLERANCE,
            'league_avg_tempo_is': 'trailing '
                                  f'{LT.TEMPO_WINDOW_DAYS}d league mean, '
                                  f'fallback {LT.FROZEN_LEAGUE_AVG_TEMPO}',
            'league_avg_tempo': NCAAB_LEAGUE_AVG_TEMPO,
            'spread': dict(
                accepted=acc_s,
                market_bar_mae=emit['spread'].get('market_bar_mae'),
                lenses=fit_production(SPREAD_LENSES, 'spread', acc_s,
                                      ctx, rmap),
                holdout={k: {m: v[m] for m in
                             ('holdout_n', 'holdout_mae', 'holdout_corr',
                              'holdout_bias', 'train_n')}
                         for k, v in emit['spread']['lenses'].items()
                         if k in acc_s}),
            'total': dict(
                accepted=acc_t,
                market_bar_mae=emit['total'].get('market_bar_mae'),
                lenses=fit_production(TOTAL_LENSES, 'total', acc_t,
                                      ctx, rmap),
                holdout={k: {m: v[m] for m in
                             ('holdout_n', 'holdout_mae', 'holdout_corr',
                              'holdout_bias', 'train_n')}
                         for k, v in emit['total']['lenses'].items()
                         if k in acc_t}),
        }
        Path(a.emit_json).write_text(json.dumps(prod, indent=1))
        print(f'\nwrote {a.emit_json}')


if __name__ == '__main__':
    main()
