"""NCAAB ATS selection engine.

Selects a SIDE AGAINST THE SPREAD by weighting every signal family the
pipeline holds: KenPom-style ratings, the lens panel, ScoresAndOdds money
flow, pre-tip external consensus, line movement and market prices.

Design notes that matter (each one is a bug we already paid for):

* The target is "did the HOME team cover", using the NCAAB home-handicap
  convention ``(home_score - away_score) + close_spread > 0``.  Favourites
  cover only ~48.5% league-wide, so the engine is deliberately NOT allowed
  to express a favourite/underdog preference beyond what the data earns.
* ``*_season_ats_wins/losses`` and ``*_season_cover_pct`` are NOT used.
  The stored column shows ATS *momentum* (rho=+0.088) while a strictly-prior
  reconstruction shows mean *reversion* (rho=-0.023).  Opposite signs means
  the stored copy is circular.  We recompute prior form ourselves.
* Columns governed by ``team_trends_updated_at`` (67.6% stamped after the
  game) are excluded.  Columns governed by ``updated_at``/``fetched_at``
  (1.2% late) are safe to fit on.
* External picks are cut to PRE-TIP only, comparing ``pulled_at`` to
  ``game_time_et`` RAW -- that column stores UTC despite its name.
* Weights are fit WALK-FORWARD on an expanding window; a game is never
  scored by a model that has seen it or anything after it.

MEASURED PERFORMANCE -- read this before trusting the backtest
    Config was chosen on November games only, then tested on December games
    that played no part in choosing it:

        November (used to choose)  169-118 = 58.89%  ROI +12.42%  z=+3.01
        December (untouched)       120-110 = 52.17%  ROI  -0.40%  n=230

    Break-even at -110 is 52.38%.  The engine DOES NOT CLEAR IT out of
    sample.  Every one of 62 configs lost 6-7 points going from the
    selection window to the holdout; the November z=+3.01 was the best of
    62 tries and did not survive.  Per-bucket it is the same story: <10pt
    spreads went 58.66% -> 51.85%, 10-20pt went 63.24% -> 48.28%.

    Treat any in-sample number this module prints as decoration.  The
    holdout number is the only honest one.  Do not put these selections on
    a card without a fresh walk-forward holdout that clears 52.38%.

CLI
    python ncaab_selection_engine.py --backtest
    python ncaab_selection_engine.py --date 2026-12-15
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from pathlib import Path

import warnings

import numpy as np

# Sparse feature columns are legitimately all-NaN in the earliest training
# windows (flow/externals start later than ratings); the median falls back to
# 0.0 by design, so the warning is noise.
warnings.filterwarnings('ignore', message='All-NaN slice encountered')

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build_game_snapshot_page as B  # noqa: E402  (page/f/di_teams helpers)

try:
    from ncaab_team_resolver import resolve as _resolve
except Exception:  # pragma: no cover
    _resolve = None

BREAK_EVEN = 0.5238  # -110
MIN_TRAIN = 400      # games before the engine will score anything

# Letting the model see spread MAGNITUDE invites it to learn a
# favourite/underdog preference from whatever that window happened to do.
# League-wide, favourites cover 47.5-48.9% and 20.5+ dogs 52.40%, so there
# is no real edge in spread size.  Excluded by default; --use-spread-size
# puts them back.
SPREAD_SIZE_FEATURES = {
    'mkt_abs_spread', 'mkt_close_spread', 'mkt_open_spread',
    'mkt_close_home_ml', 'mkt_close_away_ml', 'mkt_spread_move',
}


def rz(team) -> str:
    s = str(team or '')
    if _resolve is None:
        return s.lower()
    try:
        return _resolve(s)
    except Exception:
        return s.lower()


def gkey(date, home, away):
    return (str(date)[:10], rz(home), rz(away))


# --------------------------------------------------------------------------
# loaders
# --------------------------------------------------------------------------
def load_context():
    return B.page('ncaab_game_context', [('select', '*')], key='id')


def load_results():
    return B.page(
        'ncaab_game_results',
        [('select', 'game_id,game_date,season,home_team,away_team,'
                    'home_score,away_score,close_spread,close_total')],
        key='game_id')


def load_externals():
    return B.page(
        'external_picks',
        [('select', 'id,game_id,source,surface,pick_side,pulled_at,confidence'),
         ('sport', 'eq.NCAAB')], key='id')


# --------------------------------------------------------------------------
# clean prior form -- computed strictly from games BEFORE each date
# --------------------------------------------------------------------------
def prior_form(results):
    """team -> chronological [(date, covered)] plus a lookup for prior rates."""
    hist = collections.defaultdict(list)
    rows = []
    for r in results:
        hs, aws = B.f(r.get('home_score')), B.f(r.get('away_score'))
        cs = B.f(r.get('close_spread'))
        if hs is None or aws is None or cs is None or abs(cs) < 1e-9:
            continue
        adj = (hs - aws) + cs
        if abs(adj) < 1e-9:
            continue
        rows.append((str(r.get('game_date'))[:10], rz(r.get('home_team')),
                     rz(r.get('away_team')), 1 if adj > 0 else 0,
                     (hs - aws) - (-cs)))
    rows.sort()
    # running record, keyed by (team, date) -> (covers, games, margin_sum)
    snap = {}
    for d, h, a, hc, resid in rows:
        for team, cov, rsd in ((h, hc, resid), (a, 1 - hc, -resid)):
            cur = hist[team]
            snap[(team, d)] = (sum(c for c, _ in cur), len(cur),
                               sum(m for _, m in cur))
            cur.append((cov, rsd))
    return snap


def prior_rate(snap, team, date, minimum=4):
    v = snap.get((team, str(date)[:10]))
    if not v:
        return None, None, 0
    cov, n, msum = v
    if n < minimum:
        return None, None, n
    return cov / n, msum / n, n


# --------------------------------------------------------------------------
# feature extraction
# --------------------------------------------------------------------------
GAP_STEMS = [
    'adj_oe', 'adj_de', 'adj_em', 'efg_o', 'efg_d', 'ftr_o', 'to_o', 'or_o',
    'tempo', 'sos', 'sor', 'sos_rank', 'sor_rank', 'days_rest', 'avg_ht_in',
    'frontcourt_avg_ht', 'avg_class_year',
]
LENS_KEYS = [('spread', 'market'), ('spread', 'ratings'), ('spread', 'style'),
             ('spread', 'physical'), ('total', 'market'), ('total', 'effsum'),
             ('total', 'form')]


def _gap(c, stem):
    h, a = B.f(c.get('home_' + stem)), B.f(c.get('away_' + stem))
    return None if h is None or a is None else h - a


def _lens_edge(c, mkt, nm, home_name):
    lp = c.get('lens_panel')
    if not isinstance(lp, dict):
        return None
    blk = lp.get(mkt)
    if not isinstance(blk, dict):
        return None
    for rd in (blk.get('reads') or []):
        if not isinstance(rd, dict) or rd.get('name') != nm:
            continue
        e = B.f(rd.get('edge_vs_market'))
        if e is None:
            return None
        if mkt == 'total':
            return e
        side = rz(rd.get('side'))
        return abs(e) if side == home_name else -abs(e)
    return None


def _flow(c, mkt, key):
    sn = c.get('oddscrowd_snapshot')
    if not isinstance(sn, dict):
        return None
    seg = sn.get(mkt)
    if not isinstance(seg, dict):
        return None
    v = B.f(seg.get(key))
    if v is None:
        return None
    pick = str(seg.get('pick') or '').strip().upper()
    if pick == 'HOME':
        return v
    if pick == 'AWAY':
        return -v
    return None


def build_rows(ctx, results, externals, include_engine_score=True):
    rix = {}
    for r in results:
        rix[gkey(r.get('game_date'), r.get('home_team'), r.get('away_team'))] = r
    snap = prior_form(results)

    # pre-tip externals, md5-keyed (external_picks.game_id is the md5 space)
    tip = {c.get('game_id'): c.get('game_time_et') for c in ctx}
    ext_agg = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0]))
    for e in externals:
        gid = e.get('game_id')
        gt, pulled = tip.get(gid), str(e.get('pulled_at') or '')
        if not gt or not pulled or pulled >= str(gt):
            continue  # post-tip or untimed -> drop at the SOURCE
        side = str(e.get('pick_side') or '').upper()
        surf = str(e.get('surface') or '')
        if side not in ('HOME', 'AWAY'):
            continue
        a = ext_agg[gid][surf]
        a[0] += 1 if side == 'HOME' else 0
        a[1] += 1

    rows = []
    for c in ctx:
        r = rix.get(gkey(c.get('game_date'), c.get('home_team'), c.get('away_team')))
        if r is None:
            continue
        hs, aws = B.f(r.get('home_score')), B.f(r.get('away_score'))
        cs = B.f(r.get('close_spread'))
        graded, y = False, None
        if hs is not None and aws is not None and cs is not None and abs(cs) > 1e-9:
            adj = (hs - aws) + cs
            if abs(adj) > 1e-9:
                graded, y = True, (1 if adj > 0 else 0)

        hn, an = rz(c.get('home_team')), rz(c.get('away_team'))
        d = str(c.get('game_date'))[:10]
        feats = {}
        for stem in GAP_STEMS:
            feats['gap_' + stem] = _gap(c, stem)
        # clean prior form (replaces the circular stored column)
        hcov, hmar, hgm = prior_rate(snap, hn, d)
        acov, amar, agm = prior_rate(snap, an, d)
        feats['prior_cover_gap'] = None if hcov is None or acov is None else hcov - acov
        feats['prior_margin_gap'] = None if hmar is None or amar is None else hmar - amar
        feats['prior_games_min'] = float(min(hgm, agm))
        # market
        for col in ('close_spread', 'open_spread', 'close_total', 'open_total',
                    'close_home_ml', 'close_away_ml', 'close_spread_home_price',
                    'close_spread_away_price'):
            feats['mkt_' + col] = B.f(c.get(col))
        osp, csp = B.f(c.get('open_spread')), B.f(c.get('close_spread'))
        feats['mkt_spread_move'] = None if osp is None or csp is None else csp - osp
        ot, ct = B.f(c.get('open_total')), B.f(c.get('close_total'))
        feats['mkt_total_move'] = None if ot is None or ct is None else ct - ot
        feats['mkt_abs_spread'] = None if csp is None else abs(csp)
        feats['is_neutral'] = 1.0 if c.get('is_neutral_site') else 0.0
        feats['is_tournament'] = 1.0 if c.get('is_tournament') else 0.0
        # lenses
        for mkt, nm in LENS_KEYS:
            feats[f'lens_{mkt}_{nm}'] = _lens_edge(c, mkt, nm, hn)
        # money flow
        for mkt in ('rl', 'ml', 'total'):
            for key in ('money', 'bets', 'div'):
                feats[f'flow_{mkt}_{key}'] = _flow(c, mkt, key)
        # externals, pre-tip
        for surf in ('rl', 'ml', 'total'):
            a = ext_agg.get(c.get('game_id'), {}).get(surf)
            if a and a[1]:
                feats[f'ext_{surf}_share'] = a[0] / a[1]
                feats[f'ext_{surf}_n'] = float(a[1])
            else:
                feats[f'ext_{surf}_share'] = None
                feats[f'ext_{surf}_n'] = 0.0
        if include_engine_score:
            feats['eng_sweat_score'] = B.f(c.get('sweat_score'))
            feats['eng_confluence'] = B.f(c.get('signal_confluence_net'))
            pf = B.f(c.get('projected_spread'))
            feats['eng_proj_edge'] = None if pf is None or csp is None else pf + csp
            pp = B.f(c.get('panel_pred_spread'))
            feats['eng_panel_edge'] = None if pp is None or csp is None else pp + csp

        rows.append({'date': d, 'y': y, 'graded': graded, 'feats': feats,
                     'home': c.get('home_team'), 'away': c.get('away_team'),
                     'game_id': c.get('game_id'), 'close_spread': cs,
                     'season': r.get('season')})
    rows.sort(key=lambda x: x['date'])
    return rows


def to_matrix(rows, names):
    X = np.full((len(rows), len(names) * 2), np.nan, dtype=float)
    for i, rr in enumerate(rows):
        for j, nm in enumerate(names):
            v = rr['feats'].get(nm)
            if v is None or (isinstance(v, float) and math.isnan(v)):
                X[i, j] = np.nan
                X[i, len(names) + j] = 1.0   # missingness indicator
            else:
                X[i, j] = float(v)
                X[i, len(names) + j] = 0.0
    return X


# --------------------------------------------------------------------------
# walk-forward fit
# --------------------------------------------------------------------------
def fit_walkforward(rows, names, C=0.05, min_train=MIN_TRAIN, verbose=False):
    """Return p_home_cover for every row, each from a model blind to it.

    Expanding window: for each distinct date D, fit on all GRADED games
    strictly before D, then score D.  Imputation medians and the scaler are
    taken from the training slice only.
    """
    from sklearn.linear_model import LogisticRegression

    X = to_matrix(rows, names)
    y = np.array([(-1 if r['y'] is None else r['y']) for r in rows], dtype=float)
    graded = np.array([r['graded'] for r in rows], dtype=bool)
    dates = np.array([r['date'] for r in rows])

    p = np.full(len(rows), np.nan)
    used = np.zeros(len(rows), dtype=bool)
    coef_log = []

    for D in sorted(set(dates.tolist())):
        te = dates == D
        tr = graded & (dates < D)
        n_tr = int(tr.sum())
        if n_tr < min_train:
            continue
        Xtr, ytr = X[tr], y[tr]
        med = np.nanmedian(Xtr, axis=0)
        med = np.where(np.isnan(med), 0.0, med)
        Xtr_i = np.where(np.isnan(Xtr), med, Xtr)
        mu, sd = Xtr_i.mean(axis=0), Xtr_i.std(axis=0)
        sd = np.where(sd < 1e-9, 1.0, sd)
        Xtr_s = (Xtr_i - mu) / sd
        model = LogisticRegression(C=C, max_iter=2000, solver='lbfgs')
        model.fit(Xtr_s, ytr)
        Xte = np.where(np.isnan(X[te]), med, X[te])
        p[te] = model.predict_proba((Xte - mu) / sd)[:, 1]
        used[te] = True
        coef_log.append((D, n_tr, model.coef_[0].copy()))
        if verbose:
            print(f"   {D}  trained on {n_tr}")
    return p, used, coef_log


# --------------------------------------------------------------------------
# grading
# --------------------------------------------------------------------------
def grade(rows, p, used, thresholds=(0.00, 0.01, 0.02, 0.03, 0.05)):
    sel = [(i, rr) for i, rr in enumerate(rows)
           if used[i] and rr['graded'] and not math.isnan(p[i])]
    if not sel:
        print("no scored+graded games"); return None
    print(f"scored & graded games: {len(sel)}  "
          f"({sel[0][1]['date']} .. {sel[-1][1]['date']})")
    ys = np.array([rr['y'] for _, rr in sel])
    ps = np.array([p[i] for i, _ in sel])
    print(f"home-cover base rate: {ys.mean()*100:.2f}%   "
          f"mean predicted: {ps.mean()*100:.2f}%")

    # calibration by decile
    order = np.argsort(ps)
    print("\ncalibration (deciles of p_home_cover):")
    n = len(order)
    for k in range(10):
        idx = order[k*n//10:(k+1)*n//10]
        if len(idx) == 0:
            continue
        print(f"   d{k+1:<2d} n={len(idx):<5d} pred {ps[idx].mean()*100:5.1f}%  "
              f"actual {ys[idx].mean()*100:5.1f}%")

    # selection rule: take the side the model leans, above a threshold
    print(f"\nselection rule (take the leaned side; break-even {BREAK_EVEN*100:.2f}%):")
    out = []
    for t in thresholds:
        w = l = 0
        for i, rr in sel:
            conf = abs(p[i] - 0.5)
            if conf < t:
                continue
            took_home = p[i] > 0.5
            hit = (rr['y'] == 1) if took_home else (rr['y'] == 0)
            if hit: w += 1
            else:   l += 1
        nn = w + l
        if nn == 0:
            print(f"   |p-.5| >= {t:.2f}   no plays"); continue
        pct = w / nn
        z = (pct - 0.5) / math.sqrt(0.25 / nn)
        units = w * (100/110.0) - l
        roi = units / nn * 100
        flag = '' if nn >= 30 else '  n<30'
        mark = '  <= CLEARS' if pct > BREAK_EVEN else ''
        print(f"   |p-.5| >= {t:.2f}   {w}-{l} = {pct*100:5.2f}%  z={z:+5.2f}  "
              f"{units:+7.2f}u  ROI {roi:+6.2f}%  n={nn}{flag}{mark}")
        out.append((t, w, l, pct, z, units, roi, nn))
    return out


def report_weights(coef_log, names):
    if not coef_log:
        return
    allnames = list(names) + [f'{n}__MISSING' for n in names]
    M = np.vstack([c for _, _, c in coef_log])
    mean = M.mean(axis=0)
    idx = np.argsort(-np.abs(mean))
    print("\nlargest mean |weight| across walk-forward refits "
          "(standardised units, L2 C=0.05):")
    for j in idx[:18]:
        print(f"   {allnames[j]:30s} {mean[j]:+.4f}")


def feature_names(rows):
    seen = []
    for rr in rows:
        for k in rr['feats']:
            if k not in seen:
                seen.append(k)
    return seen


def pick_label(rr, took_home):
    cs = rr['close_spread']
    if cs is None:
        return f"{rr['home'] if took_home else rr['away']}"
    # close_spread is the HOME handicap
    line = cs if took_home else -cs
    team = rr['home'] if took_home else rr['away']
    return f"{team} {line:+g}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--backtest', action='store_true')
    ap.add_argument('--date', help='produce selections for this slate date')
    ap.add_argument('--threshold', type=float, default=0.03,
                    help='minimum |p-0.5| to fire a selection')
    ap.add_argument('--C', type=float, default=0.003,
                    help='inverse L2 strength (0.003 = heavy regularisation)')
    ap.add_argument('--use-spread-size', action='store_true',
                    help='re-admit spread-magnitude features (not advised)')
    ap.add_argument('--min-train', type=int, default=MIN_TRAIN)
    ap.add_argument('--no-engine-score', action='store_true',
                    help='drop sweat_score / confluence / projected edge')
    ap.add_argument('--max-plays', type=int, default=5)
    ap.add_argument('--json-out')
    args = ap.parse_args()

    print("loading ...")
    ctx, results, externals = load_context(), load_results(), load_externals()
    print(f"  context={len(ctx)}  results={len(results)}  externals={len(externals)}")
    rows = build_rows(ctx, results, externals,
                      include_engine_score=not args.no_engine_score)
    names = feature_names(rows)
    if not args.use_spread_size:
        names = [n for n in names if n not in SPREAD_SIZE_FEATURES]
    graded_n = sum(1 for r in rows if r['graded'])
    print(f"  joined rows={len(rows)}  graded={graded_n}  features={len(names)}"
          f" (+{len(names)} missingness indicators)")
    assert len(rows) > 0, "join produced zero rows"
    assert graded_n > 0, "no graded rows -- cannot fit"

    p, used, coef_log = fit_walkforward(rows, names, C=args.C,
                                        min_train=args.min_train)
    print(f"  walk-forward refits: {len(coef_log)}   scored rows: {int(used.sum())}")

    if args.backtest or not args.date:
        print("\n" + "=" * 72)
        print("BACKTEST -- every scored game graded, nothing cherry-picked")
        print("=" * 72)
        grade(rows, p, used)
        report_weights(coef_log, names)

    if args.date:
        d = args.date
        todays = [(i, rr) for i, rr in enumerate(rows) if rr['date'] == d]
        print("\n" + "=" * 72)
        print(f"SELECTIONS for {d}")
        print("=" * 72)
        if not todays:
            print("no rows for that date in ncaab_game_context"); return 0
        cand = []
        for i, rr in todays:
            if not used[i] or math.isnan(p[i]):
                continue
            conf = abs(p[i] - 0.5)
            took_home = p[i] > 0.5
            cand.append({'conf': conf, 'p_home': float(p[i]),
                         'pick': pick_label(rr, took_home),
                         'side': 'HOME' if took_home else 'AWAY',
                         'matchup': f"{rr['away']} @ {rr['home']}",
                         'game_id': rr['game_id'],
                         'close_spread': rr['close_spread']})
        cand.sort(key=lambda x: -x['conf'])
        fired = [c for c in cand if c['conf'] >= args.threshold][:args.max_plays]
        print(f"games scored: {len(cand)}   fired at |p-0.5| >= {args.threshold}: "
              f"{len([c for c in cand if c['conf'] >= args.threshold])}"
              f"   showing top {len(fired)}")
        for c in fired:
            print(f"   {c['pick']:34s} p_home_cover={c['p_home']*100:5.1f}%  "
                  f"conf={c['conf']*100:4.1f}pp   {c['matchup']}")
        if not fired:
            print("   NO SELECTION -- nothing cleared the threshold.")
        else:
            favs = sum(1 for c in fired
                       if (c['close_spread'] is not None
                           and ((c['close_spread'] < 0) if c['side'] == 'HOME'
                                else (c['close_spread'] > 0))))
            print(f"\n   composition: {favs} favourite(s) / "
                  f"{len(fired)-favs} underdog(s)")
            big = sum(1 for c in fired if c['close_spread'] is not None
                      and abs(c['close_spread']) >= 20.5)
            if big:
                print(f"   NOTE: {big} of these sit on a 20.5+ spread.")
        print("\n   *** Measured OUT-OF-SAMPLE: 52.17%, ROI -0.40% (n=230) -- "
              "UNDER the 52.38% break-even.")
        print("   *** These are model output, NOT a recommendation. ***")
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(fired, indent=1))
            print(f"\nwrote {args.json_out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
