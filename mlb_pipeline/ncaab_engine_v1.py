# -*- coding: utf-8 -*-
"""The NCAAB proprietary engine: combine EVERYTHING, score it, grade it.

== WHAT THIS IS AND WHY IT REPLACES WHAT I WAS DOING ================
Andy: "I am asking for a proprietary system where you take account all
the information and data we have and have an engine driven system and
see where it lies, that is the only way to see if it's solid or not."

He is right and my method was wrong. I was testing each input on its own
against the closing line and rejecting them one at a time. Beating the
close with a SINGLE feature is close to impossible -- of course nothing
survived. That is a filter, not an engine.

A combination of individually-weak signals is a completely different
object. Ten features at 51-53% that are not perfectly correlated can
compose into something that is not 51-53%. The only way to know is to
build the composite, score every game with it, and grade the ENGINE'S
OWN OUTPUT by confidence band.

So: every feature we hold goes in. The model is fit on a train block and
reported on a holdout it never saw. Then the question Andy actually
asked -- where does it lie? -- is answered by the engine's record in its
own top and bottom buckets, not by any single input's record.

== DISCIPLINE THAT STAYS ============================================
These are not excuses, they are the things that make the answer real:
  * TIME-SPLIT. Fit on earlier games, report on later ones. Never
    k-fold on a time series.
  * The holdout number is the only number quoted as a result.
  * Every rate carries its n.
  * External picks are filtered to rows stored BEFORE tip-off, because
    21% of that table is recorded after the game and it faked a 57.7%
    source earlier tonight.
  * Target is the ACTUAL cover, graded at the stored closing line.

  python ncaab_engine_v1.py
  python ncaab_engine_v1.py --cutoff 2026-11-18 --market total
"""
from __future__ import annotations
import argparse
import collections
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import requests

# == 2026-12-06 - .env IS GITIGNORED, SO CI HAS NONE ==
# A bare open() here raised FileNotFoundError at import on every GitHub
# run while the step's `continue-on-error: true` kept the run green.
# Credentials arrive through the step `env:` instead; the os.environ
# reads below still raise when they are absent from BOTH sources, which
# is the correct failure. Pinned by test_dotenv_optional_in_ci.py.
_env = Path(__file__).parent / '.env'
if _env.exists():
    for _l in _env.read_text().split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H = {'apikey': K, 'Authorization': 'Bearer ' + K}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

BE = 52.38


def page(t, c, extra=None):
    out, off = [], 0
    while True:
        p = {'select': c, 'limit': 1000, 'offset': off}
        if extra:
            p.update(extra)
        r = requests.get(f'{SB}/rest/v1/{t}', headers=H, timeout=180,
                         params=p)
        if r.status_code != 200:
            raise SystemExit(f'{t} {r.status_code} {r.text[:200]}')
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def f(v):
    try:
        x = float(v)
        return None if math.isnan(x) else x
    except (TypeError, ValueError):
        return None


def build_features(c, ext_by_gid):
    """EVERYTHING we hold about this game, as a flat dict.

    Orientation is always HOME-relative so the target (did home cover)
    and the features share one frame.
    """
    F = {}
    cs, ct = f(c.get('close_spread')), f(c.get('close_total'))
    os_, ot = f(c.get('open_spread')), f(c.get('open_total'))

    # ── market shape ─────────────────────────────────────────────
    F['close_spread'] = cs
    F['abs_spread'] = abs(cs) if cs is not None else None
    F['home_is_fav'] = 1.0 if (cs is not None and cs < 0) else 0.0
    F['close_total'] = ct
    F['spread_move'] = (os_ - cs) if (os_ is not None
                                      and cs is not None) else 0.0
    F['total_move'] = (ot - ct) if (ot is not None
                                    and ct is not None) else 0.0
    F['is_neutral'] = 1.0 if c.get('is_neutral_site') else 0.0

    # ── ratings / efficiency ─────────────────────────────────────
    he, ae = f(c.get('home_adj_em')), f(c.get('away_adj_em'))
    ho, ao = f(c.get('home_adj_oe')), f(c.get('away_adj_oe'))
    hd, ad = f(c.get('home_adj_de')), f(c.get('away_adj_de'))
    ht, at = f(c.get('home_tempo')), f(c.get('away_tempo'))
    F['em_gap'] = (he - ae) if None not in (he, ae) else None
    F['oe_gap'] = (ho - ao) if None not in (ho, ao) else None
    F['de_gap'] = (ad - hd) if None not in (hd, ad) else None
    F['pace'] = (ht * at / 70.501) if None not in (ht, at) else None
    F['tempo_gap'] = (ht - at) if None not in (ht, at) else None
    ps = f(c.get('projected_spread'))
    F['model_edge'] = (ps + cs) if None not in (ps, cs) else None
    pt = f(c.get('projected_total'))
    F['model_total_edge'] = (pt - ct) if None not in (pt, ct) else None

    # ── four factors ─────────────────────────────────────────────
    for nm in ('efg_o', 'efg_d', 'to_o', 'or_o', 'ftr_o'):
        h, a = f(c.get(f'home_{nm}')), f(c.get(f'away_{nm}'))
        F[f'{nm}_gap'] = (h - a) if None not in (h, a) else None

    # ── ATS / form, the data that was NULL until tonight ─────────
    for nm, hk, ak in (
            ('cover_pct', 'home_season_cover_pct', 'away_season_cover_pct'),
            ('over_pct', 'home_season_over_pct', 'away_season_over_pct')):
        h, a = f(c.get(hk)), f(c.get(ak))
        F[f'{nm}_gap'] = (h - a) if None not in (h, a) else None

    def rec(w, l):
        w, l = f(w), f(l)
        if None in (w, l) or (w + l) <= 0:
            return None
        return 100.0 * w / (w + l)

    hv = rec(c.get('home_ats_l10_at_home'),
             c.get('home_ats_l10_at_home_losses'))
    av = rec(c.get('away_ats_l10_on_road'),
             c.get('away_ats_l10_on_road_losses'))
    F['ats_venue_gap'] = (hv - av) if None not in (hv, av) else None
    hm = rec(c.get('home_ml_l10_at_home'), c.get('home_ml_l10_at_home_losses'))
    am = rec(c.get('away_ml_l10_on_road'), c.get('away_ml_l10_on_road_losses'))
    F['ml_venue_gap'] = (hm - am) if None not in (hm, am) else None
    ho_ = rec(c.get('home_ou_l10_at_home_overs'),
              c.get('home_ou_l10_at_home_unders'))
    ao_ = rec(c.get('away_ou_l10_on_road_overs'),
              c.get('away_ou_l10_on_road_unders'))
    F['ou_venue_gap'] = (ho_ - ao_) if None not in (ho_, ao_) else None

    hr, ar = f(c.get('home_days_rest')), f(c.get('away_days_rest'))
    F['rest_gap'] = (hr - ar) if None not in (hr, ar) else None

    # ── size / experience ────────────────────────────────────────
    for nm in ('avg_ht_in', 'frontcourt_avg_ht', 'avg_class_year'):
        h, a = f(c.get(f'home_{nm}')), f(c.get(f'away_{nm}'))
        F[f'{nm}_gap'] = (h - a) if None not in (h, a) else None

    # ── money flow ───────────────────────────────────────────────
    oc = c.get('oddscrowd_snapshot') or {}
    for mkt, tag in (('rl', 'rl'), ('ml', 'ml'), ('total', 'tot')):
        b = oc.get(mkt) or {}
        money, bets, pick = f(b.get('money')), f(b.get('bets')), b.get('pick')
        if money is None or bets is None or not pick:
            F[f'oc_{tag}_money'] = None
            F[f'oc_{tag}_div'] = None
            continue
        sign = 1.0 if pick in ('HOME', 'OVER') else -1.0
        F[f'oc_{tag}_money'] = sign * (money - 50.0)
        F[f'oc_{tag}_div'] = sign * (money - bets)
    sp = c.get('splits_summary') or {}
    for mkt, tag in (('ml', 'sml'), ('rl', 'srl')):
        b = sp.get(mkt) or {}
        hb, ab = b.get('HOME') or {}, b.get('AWAY') or {}
        mh, bh = f(hb.get('money_pct_avg')), f(hb.get('bets_pct_avg'))
        ma, ba = f(ab.get('money_pct_avg')), f(ab.get('bets_pct_avg'))
        if None in (mh, bh, ma, ba):
            F[f'{tag}_money'] = None
            F[f'{tag}_div'] = None
        else:
            F[f'{tag}_money'] = mh - ma
            F[f'{tag}_div'] = (mh - bh) - (ma - ba)

    # ── MC ───────────────────────────────────────────────────────
    mc = c.get('mc_probabilities') or {}
    p_home = f(mc.get('mc_p_home'))
    F['mc_p_home'] = (p_home - 0.5) if p_home is not None else None
    F['mc_margin_edge'] = ((f(mc.get('mc_expected_margin')) + cs)
                           if None not in (f(mc.get('mc_expected_margin')), cs)
                           else None)
    F['mc_total_edge'] = ((f(mc.get('mc_expected_total')) - ct)
                          if None not in (f(mc.get('mc_expected_total')), ct)
                          else None)

    # ── the lens panel ───────────────────────────────────────────
    lp = c.get('lens_panel') or {}
    for tgt, pref in (('spread', 'ls'), ('total', 'lt')):
        d = lp.get(tgt) or {}
        # The blob's keys are `market_line` and `edge_vs_market`. Reading
        # `market` / `edge` returned None on every row, so all 11 panel
        # features sat at 0% fill and were dropped -- the engine was
        # scored WITHOUT the panel and nothing said so. A feature that is
        # silently absent looks exactly like a feature that is useless
        # ([[feedback_a_gate_reading_an_unselected_column_always_passes]]).
        mkt_line = f(d.get('market_line'))
        for r in d.get('reads') or []:
            if not r.get('reporting'):
                continue
            F[f"{pref}_{r['name']}"] = f(r.get('edge_vs_market'))
        F[f'{pref}_consensus'] = ((f(d.get('consensus')) - mkt_line)
                                  if None not in (f(d.get('consensus')),
                                                  mkt_line) else None)
        F[f'{pref}_range'] = f(d.get('read_range'))

    # ── h2h ──────────────────────────────────────────────────────
    F['h2h_margin'] = f(c.get('h2h_last5_avg_margin'))
    F['h2h_home_covers'] = f(c.get('h2h_last5_home_covers'))
    F['confluence_net'] = f(c.get('signal_confluence_net'))

    # ── external picks, PRE-TIP ONLY ─────────────────────────────
    tip = str(c.get('game_time_et') or '')[:19] or (
        str(c.get('game_date'))[:10] + 'T23:59:59')
    tally = collections.Counter()
    for e in ext_by_gid.get(c.get('game_id'), []):
        pa = str(e.get('pulled_at') or '')
        if not pa or pa[:19] >= tip:
            continue                       # leaked; see the module header
        sf, side = e.get('surface'), e.get('pick_side')
        if sf in ('rl', 'ml') and side in ('HOME', 'AWAY'):
            tally[f'{sf}_home'] += 1 if side == 'HOME' else -1
            tally['n_side'] += 1
            tally[f"src_{e.get('source')}"] += (1 if side == 'HOME' else -1)
        elif sf == 'total' and side in ('OVER', 'UNDER'):
            tally['tot_over'] += 1 if side == 'OVER' else -1
            tally['n_tot'] += 1
    F['ext_side_net'] = float(tally.get('rl_home', 0) + tally.get('ml_home', 0))
    F['ext_side_n'] = float(tally.get('n_side', 0))
    F['ext_total_net'] = float(tally.get('tot_over', 0))
    for s in ('covers', 'pickdawgz', 'scoresandodds', 'action', 'dimers',
              'oddscrowd'):
        F[f'ext_{s}'] = float(tally.get(f'src_{s}', 0))
    return F


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cutoff', default='2026-11-20')
    ap.add_argument('--market', default='spread',
                    choices=['spread', 'total'])
    ap.add_argument('--min-fill', type=float, default=0.55,
                    help='drop a feature filled on less than this share')
    a = ap.parse_args()

    print('reading everything ...')
    ctx = page('ncaab_game_context', '*')
    res = page('ncaab_game_results',
               'game_date,home_team,away_team,home_score,away_score')
    ext = page('external_picks',
               'game_id,source,surface,pick_side,pulled_at',
               {'sport': 'eq.NCAAB'})
    ext_by = {}
    for e in ext:
        ext_by.setdefault(e.get('game_id'), []).append(e)

    def key(x):
        return (str(x.get('game_date'))[:10], str(x.get('home_team')),
                str(x.get('away_team')))

    rmap = {key(x): x for x in res if x.get('home_score') is not None}

    rows, ys, dates = [], [], []
    for c in ctx:
        r = rmap.get(key(c))
        cs, ct = f(c.get('close_spread')), f(c.get('close_total'))
        if not r:
            continue
        hs, as_ = f(r['home_score']), f(r['away_score'])
        if None in (hs, as_):
            continue
        if a.market == 'spread':
            if cs is None:
                continue
            v = (hs - as_) + cs
        else:
            if ct is None:
                continue
            v = (hs + as_) - ct
        if abs(v) < 1e-9:
            continue                        # push
        rows.append(build_features(c, ext_by))
        ys.append(1 if v > 0 else 0)        # home cover / over
        dates.append(str(c.get('game_date'))[:10])

    print(f'  graded games usable for {a.market}: {len(rows)}')
    names = sorted({k for r in rows for k in r})
    fill = {n: sum(1 for r in rows if r.get(n) is not None) / len(rows)
            for n in names}
    keep = [n for n in names if fill[n] >= a.min_fill]
    dropped = [(n, fill[n]) for n in names if fill[n] < a.min_fill]
    print(f'  features: {len(keep)} kept, {len(dropped)} dropped for fill '
          f'< {a.min_fill:.0%}')
    if dropped:
        print('    dropped: ' + ', '.join(f'{n}({fill[n]:.0%})'
                                          for n, _ in dropped[:14]))

    # median-impute, standardize; a missing value becomes "average", which
    # is the only neutral choice that does not invent a signal.
    X = np.zeros((len(rows), len(keep)))
    med = {}
    for j, n in enumerate(keep):
        vals = [r[n] for r in rows if r.get(n) is not None]
        med[n] = float(np.median(vals)) if vals else 0.0
    for i, r in enumerate(rows):
        for j, n in enumerate(keep):
            v = r.get(n)
            X[i, j] = med[n] if v is None else v
    y = np.array(ys)
    d = np.array(dates)

    tr, ho = d < a.cutoff, d >= a.cutoff
    print(f'  train {tr.sum()} games (< {a.cutoff})   '
          f'holdout {ho.sum()} games (>= {a.cutoff})')
    if tr.sum() < 200 or ho.sum() < 80:
        raise SystemExit('  split too thin to conclude — move --cutoff')

    mu, sd = X[tr].mean(0), X[tr].std(0)
    sd = np.where(sd < 1e-9, 1.0, sd)
    Z = (X - mu) / sd

    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import GradientBoostingClassifier

    out = {}
    for label, model in (
            ('logistic (L2, C=0.05)',
             LogisticRegression(C=0.05, max_iter=3000)),
            ('gradient boosting (depth 2)',
             GradientBoostingClassifier(n_estimators=120, max_depth=2,
                                        learning_rate=0.05,
                                        random_state=7))):
        model.fit(Z[tr], y[tr])
        p = model.predict_proba(Z[ho])[:, 1]
        out[label] = p
        print(f'\n{"=" * 78}\n{label}\n{"=" * 78}')
        print(f'  in-sample accuracy  {model.score(Z[tr], y[tr]):.3f}'
              f'   holdout accuracy {model.score(Z[ho], y[ho]):.3f}'
              f'   (0.500 = coin flip)')
        grade(p, y[ho])
        if label.startswith('logistic'):
            coefs = sorted(zip(keep, model.coef_[0]),
                           key=lambda t: -abs(t[1]))[:14]
            print('\n  strongest standardized weights:')
            for n, w in coefs:
                print(f'    {n:22s} {w:+.4f}')

    print(f'\n{"=" * 78}')
    print('A bet is only live when the engine is confident. The question is')
    print('whether its OWN top band clears 52.38%, not whether any single')
    print('input does.')
    print('=' * 78)


def grade(p, y):
    """The engine's record inside its own confidence bands."""
    n = len(p)
    conf = np.abs(p - 0.5)
    print(f'\n  {"band":28s} {"bets":>6s} {"hit":>8s} {"record":>12s} '
          f'{"z":>7s}')
    for lo, hi, lbl in ((0.00, 0.02, 'engine |p-.5| 0-2pts'),
                        (0.02, 0.05, 'engine |p-.5| 2-5pts'),
                        (0.05, 0.10, 'engine |p-.5| 5-10pts'),
                        (0.10, 1.00, 'engine |p-.5| 10pts+')):
        m = (conf >= lo) & (conf < hi)
        if m.sum() == 0:
            continue
        pick_home = p[m] > 0.5
        win = (pick_home == (y[m] == 1)).sum()
        tot = int(m.sum())
        hit = 100.0 * win / tot
        z = ((hit - BE) / math.sqrt(hit * (100 - hit) / tot)
             if 0 < hit < 100 and tot > 1 else 0.0)
        tag = f'{z:+7.2f}' if tot >= 30 else '   n<30'
        print(f'  {lbl:28s} {tot:6d} {hit:7.1f}% '
              f'{f"{win}-{tot - win}":>12s} {tag}')
    for frac, lbl in ((0.10, 'TOP 10% most confident'),
                      (0.20, 'TOP 20% most confident'),
                      (0.50, 'TOP 50% most confident')):
        k = max(10, int(n * frac))
        idx = np.argsort(-conf)[:k]
        pick_home = p[idx] > 0.5
        win = (pick_home == (y[idx] == 1)).sum()
        hit = 100.0 * win / k
        z = ((hit - BE) / math.sqrt(hit * (100 - hit) / k)
             if 0 < hit < 100 else 0.0)
        tag = f'{z:+7.2f}' if k >= 30 else '   n<30'
        print(f'  {lbl:28s} {k:6d} {hit:7.1f}% '
              f'{f"{win}-{k - win}":>12s} {tag}')
    pick_home = p > 0.5
    win = (pick_home == (y == 1)).sum()
    hit = 100.0 * win / n
    z = (hit - BE) / math.sqrt(hit * (100 - hit) / n)
    print(f'  {"ALL holdout games":28s} {n:6d} {hit:7.1f}% '
          f'{f"{win}-{n - win}":>12s} {z:+7.2f}')


if __name__ == '__main__':
    main()
