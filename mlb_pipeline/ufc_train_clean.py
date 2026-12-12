"""ufc_train_clean — retrain the UFC winner model with NO leaked features.

WHY THIS EXISTS. The shipped v2 winner model reports test AUC 0.708 and
accuracy 64.3% in models/ufc_v2_winner.meta.json, and delivers live AUC
0.580 [0.495, 0.663] with accuracy 53.4% on 174 graded fights (market:
0.697 and 72.5% on the same rows). Measured 2026-12-12.

The gap is a train/serve leak with a located cause. ufc_features
.build_features mixes two disciplines:

  * compute_pre_fight_record(url, target_date) filters fight_date < target.
    CORRECT. Yields record, finishing rate, recent form, experience.
  * fetch_fighter_career_stats(url) reads ufc_fighter_stats with NO date
    bound: slpm, str_acc, sapm, str_def, td_avg, td_acc, td_def, sub_avg.

ufc_fighter_stats is a CURRENT SNAPSHOT — 4,478 rows, max 1 row per
fighter, updated_at = 2026-04 for 924 of 1,000 sampled. v2 trained to
2025-10-01 with val to 2026-02-01, so every train, val AND test row
carried stats scraped after its own fight. 24 of 50 features are leaked
and 82.4% of top-15 gain is leaked. The "test split" was never a forward
test; it just moved rows, not the features' clock.

Proof the table is post-hoc: on each fighter's last recorded fight,
total_wins minus strictly-prior wins averages +11.03 when they won
(n=260) and +9.82 when they lost (n=453) — a gap of +1.204, the fight
itself, where a clean as-of feature gives 0.000.

THE FIX IS NOT AVAILABLE FOR THE RATE FEATURES. ufc_fighter_history has
result 100%, fight_date 98.3% and method 97.2%, but sig_strikes_landed,
sig_strikes_attempted, takedowns_landed and takedowns_attempted are 0 of
7,401 populated. So as-of-date striking/grappling rates cannot be rebuilt
by aggregation; they need a UFCStats fight-detail scrape. This script
therefore trains on the 26 features that ARE honest today and reports the
first unleaked AUC this engine has had. If that lands near 0.50, the
engine has no winner signal and ufc_compute_ev.PUBLISH_ENABLED stays off.

TWO DATA TRAPS HANDLED HERE.

1. ufc_fight_results.winner is 89.4% 'a' (1,193 vs 142) because the
   scraper lists the winner first. Training on its a/b columns as given
   would fit fight_order, not fighting. Sides are randomised per fight
   with a fixed seed.
2. ufc_fighter_history stops at 2026-05-02, so pre-fight records for the
   Aug-Dec 2026 live window would be stale. The ledger merges both
   sources to get continuous coverage through 2026-12.

Static physical attributes (height, reach, dob, stance) ARE taken from
ufc_fighter_stats and are NOT treated as leaked: they do not change with
fight outcomes. Age is computed at the fight date, not at scrape time.
"""
from __future__ import annotations
import os, sys, json, math, random, argparse
from pathlib import Path
from collections import defaultdict

import requests
import numpy as np
import xgboost as xgb

for _l in Path(__file__).with_name('.env').read_text(encoding='utf-8').split('\n'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
HDRS = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

TRAIN_END = '2025-10-01'      # same boundaries as v2, so the comparison is fair
VAL_END   = '2026-02-01'
SEED      = 17


def pull(table, select, page=1000, cap=40000):
    out = []
    for off in range(0, cap, page):
        r = requests.get(f'{SB}/rest/v1/{table}',
                         params={'select': select, 'limit': page, 'offset': off},
                         headers=HDRS, timeout=90)
        c = r.json()
        if isinstance(c, dict):
            raise RuntimeError(f'{table}: {c}')
        out.extend(c)
        if len(c) < page:
            break
    return out


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def parse_height(h):
    if not h:
        return None
    try:
        ft, inch = str(h).replace('"', '').split("'")
        return int(ft.strip()) * 12 + int(inch.strip())
    except Exception:
        return None


def parse_reach(r):
    try:
        return float(str(r).replace('"', '').strip())
    except Exception:
        return None


def age_at(dob, date):
    if not dob:
        return None
    try:
        y0, m0, d0 = [int(x) for x in str(dob)[:10].split('-')]
        y1, m1, d1 = [int(x) for x in str(date)[:10].split('-')]
        return (y1 - y0) - ((m1, d1) < (m0, d0))
    except Exception:
        return None


def build_ledger():
    """One row per decided fight: (date, url_x, url_y, winner_url, rounds)."""
    hist = pull('ufc_fighter_history',
                'fighter_url,opponent_url,fight_date,result,method')
    res = pull('ufc_fight_results',
               'event_date,winner,fighter_a_url,fighter_b_url,'
               'total_rounds_scheduled,method')
    led = {}
    for h in hist:
        if h.get('result') not in ('win', 'loss'):
            continue
        d, a, b = h.get('fight_date'), h.get('fighter_url'), h.get('opponent_url')
        if not (d and a and b):
            continue
        key = (d, *sorted([a, b]))
        win = a if h['result'] == 'win' else b
        led.setdefault(key, {'date': d, 'winner': win,
                             'method': h.get('method'), 'rounds': 3})
    for r in res:
        if r.get('winner') not in ('a', 'b'):
            continue
        d, a, b = r.get('event_date'), r.get('fighter_a_url'), r.get('fighter_b_url')
        if not (d and a and b):
            continue
        key = (d, *sorted([a, b]))
        win = a if r['winner'] == 'a' else b
        led[key] = {'date': d, 'winner': win, 'method': r.get('method'),
                    'rounds': int(r.get('total_rounds_scheduled') or 3)}
    return led


def fighter_timeline(led):
    """Per fighter, chronological list of (date, won, method)."""
    tl = defaultdict(list)
    for (d, x, y), v in led.items():
        for u in (x, y):
            tl[u].append((d, 1 if v['winner'] == u else 0, v.get('method')))
    for u in tl:
        tl[u].sort(key=lambda t: t[0])
    return tl


def record_before(tl_u, date):
    prior = [t for t in tl_u if t[0] < date]
    n = len(prior)
    if n == 0:
        return None
    wins = sum(1 for t in prior if t[1])
    ko = sum(1 for t in prior if t[1] and (t[2] or '').startswith('KO'))
    sub = sum(1 for t in prior if t[1] and 'Submission' in (t[2] or ''))
    dec = sum(1 for t in prior if t[1] and 'Decision' in (t[2] or ''))
    l5 = prior[-5:]
    return {'wins': wins, 'losses': n - wins, 'total_fights': n,
            'finishing_rate': (ko + sub) / wins if wins else 0.0,
            'ko_wins': ko, 'sub_wins': sub, 'dec_wins': dec,
            'recent_form': sum(t[1] for t in l5) / len(l5)}


CLEAN_FEATURES = [
    'a_wins', 'b_wins', 'a_losses', 'b_losses',
    'a_total_fights', 'b_total_fights',
    'a_finishing_rate', 'b_finishing_rate',
    'a_ko_wins', 'b_ko_wins', 'a_sub_wins', 'b_sub_wins',
    'a_dec_wins', 'b_dec_wins', 'a_recent_form', 'b_recent_form',
    'finishing_rate_diff', 'experience_diff', 'form_diff',
    'reach_diff', 'height_diff', 'age_diff',
    'stance_southpaw_a', 'stance_southpaw_b', 'stance_mismatch',
    'is_5_round',
]


def featurize(a_url, b_url, date, rounds, tl, static):
    ra = record_before(tl.get(a_url, []), date)
    rb = record_before(tl.get(b_url, []), date)
    if not ra or not rb:
        return None
    sa, sb = static.get(a_url, {}), static.get(b_url, {})
    ha, hb = parse_height(sa.get('height')), parse_height(sb.get('height'))
    pa, pb = parse_reach(sa.get('reach')), parse_reach(sb.get('reach'))
    aa, ab = age_at(sa.get('dob'), date), age_at(sb.get('dob'), date)
    st_a = 'southpaw' in (sa.get('stance') or 'orthodox').lower()
    st_b = 'southpaw' in (sb.get('stance') or 'orthodox').lower()
    return {
        'a_wins': ra['wins'], 'b_wins': rb['wins'],
        'a_losses': ra['losses'], 'b_losses': rb['losses'],
        'a_total_fights': ra['total_fights'], 'b_total_fights': rb['total_fights'],
        'a_finishing_rate': ra['finishing_rate'], 'b_finishing_rate': rb['finishing_rate'],
        'a_ko_wins': ra['ko_wins'], 'b_ko_wins': rb['ko_wins'],
        'a_sub_wins': ra['sub_wins'], 'b_sub_wins': rb['sub_wins'],
        'a_dec_wins': ra['dec_wins'], 'b_dec_wins': rb['dec_wins'],
        'a_recent_form': ra['recent_form'], 'b_recent_form': rb['recent_form'],
        'finishing_rate_diff': ra['finishing_rate'] - rb['finishing_rate'],
        'experience_diff': ra['total_fights'] - rb['total_fights'],
        'form_diff': ra['recent_form'] - rb['recent_form'],
        'reach_diff': (pa - pb) if (pa and pb) else 0.0,
        'height_diff': (ha - hb) if (ha and hb) else 0.0,
        'age_diff': (aa - ab) if (aa and ab) else 0.0,
        'stance_southpaw_a': 1 if st_a else 0,
        'stance_southpaw_b': 1 if st_b else 0,
        'stance_mismatch': 1 if st_a != st_b else 0,
        'is_5_round': 1 if rounds >= 5 else 0,
    }


def auc(y, p):
    pos = [pi for pi, yi in zip(p, y) if yi == 1]
    neg = [pi for pi, yi in zip(p, y) if yi == 0]
    if not pos or not neg:
        return None
    c = sum((1 if x > z else 0.5 if x == z else 0) for x in pos for z in neg)
    return c / (len(pos) * len(neg))


def boot_auc_ci(y, p, B=1500, seed=7):
    rnd = random.Random(seed); n = len(y); out = []
    for _ in range(B):
        idx = [rnd.randrange(n) for _ in range(n)]
        a = auc([y[i] for i in idx], [p[i] for i in idx])
        if a is not None:
            out.append(a)
    out.sort()
    return out[int(.025 * len(out))], out[int(.975 * len(out))]


def report(tag, y, p):
    if len(y) < 15:
        print(f'  {tag:32s} n={len(y)} (too few)'); return
    a = auc(y, p); lo, hi = boot_auc_ci(y, p)
    acc = sum(1 for yi, pi in zip(y, p) if (pi >= .5) == (yi == 1)) / len(y)
    ll = -sum(math.log(max(min(pi if yi else 1 - pi, 1 - 1e-9), 1e-9))
              for yi, pi in zip(y, p)) / len(y)
    br = sum((pi - yi) ** 2 for yi, pi in zip(y, p)) / len(y)
    print(f'  {tag:32s} AUC {a:.3f} [{lo:.3f},{hi:.3f}]  acc {100*acc:.1f}%  '
          f'logloss {ll:.3f}  brier {br:.3f}  n={len(y)}')
    return a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--save', action='store_true',
                    help='write models/ufc_v3_winner.json + meta')
    args = ap.parse_args()

    print('pulling…')
    led = build_ledger()
    static = {x['fighter_url']: x for x in
              pull('ufc_fighter_stats', 'fighter_url,height,reach,dob,stance')}
    tl = fighter_timeline(led)
    print(f'  ledger={len(led)} decided fights   static={len(static)} fighters')

    rnd = random.Random(SEED)
    rows = []
    for (d, x, y), v in sorted(led.items()):
        # randomise sides: ufc_fight_results lists winners first (89.4% 'a')
        a_url, b_url = (x, y) if rnd.random() < 0.5 else (y, x)
        f = featurize(a_url, b_url, d, v.get('rounds', 3), tl, static)
        if f is None:
            continue
        rows.append((d, f, 1 if v['winner'] == a_url else 0))
    print(f'  featurized={len(rows)}   label mean={np.mean([r[2] for r in rows]):.3f}'
          ' (0.5 = sides balanced)')

    tr = [r for r in rows if r[0] < TRAIN_END]
    va = [r for r in rows if TRAIN_END <= r[0] < VAL_END]
    te = [r for r in rows if r[0] >= VAL_END]
    print(f'  train={len(tr)}  val={len(va)}  test={len(te)}')

    def mat(rs):
        X = np.array([[r[1][k] for k in CLEAN_FEATURES] for r in rs], dtype=float)
        return X, np.array([r[2] for r in rs], dtype=int)
    Xtr, ytr = mat(tr); Xva, yva = mat(va); Xte, yte = mat(te)

    params = {'max_depth': 3, 'learning_rate': 0.03, 'min_child_weight': 3,
              'subsample': 0.7, 'colsample_bytree': 0.75, 'reg_lambda': 5.0,
              'objective': 'binary:logistic', 'eval_metric': 'logloss',
              'seed': SEED}
    dtr = xgb.DMatrix(Xtr, ytr, feature_names=CLEAN_FEATURES)
    dva = xgb.DMatrix(Xva, yva, feature_names=CLEAN_FEATURES)
    dte = xgb.DMatrix(Xte, yte, feature_names=CLEAN_FEATURES)
    bst = xgb.train(params, dtr, num_boost_round=2000,
                    evals=[(dva, 'val')], early_stopping_rounds=50,
                    verbose_eval=False)
    print(f'\n  best_iteration={bst.best_iteration}')

    print('\n=== CLEAN MODEL (26 non-leaked features) ===')
    report('train', list(ytr), list(bst.predict(dtr)))
    report('val', list(yva), list(bst.predict(dva)))
    a_te = report('test (>= %s)' % VAL_END, list(yte), list(bst.predict(dte)))

    print('\n=== for reference, the LEAKED v2 claimed ===')
    print('  test AUC 0.708  acc 64.3%  logloss 0.624  n=378')
    print('  live  AUC 0.580 [0.495,0.663]  acc 53.4%  n=174')
    print('  market AUC 0.697 [0.597,0.786]  acc 72.5%  n=138')

    print('\n=== feature importance (gain) ===')
    g = bst.get_score(importance_type='gain')
    for k, v in sorted(g.items(), key=lambda t: -t[1])[:15]:
        print(f'  {v:7.2f}  {k}')

    if args.save:
        Path('models').mkdir(exist_ok=True)
        bst.save_model('models/ufc_v3_winner.json')
        meta = {'name': 'winner', 'version': 'v3_clean',
                'feature_names': CLEAN_FEATURES,
                'leak_free': True,
                'excluded_leaked_features': 24,
                'hyperparams': params, 'best_iter': int(bst.best_iteration),
                'n_train': len(tr), 'n_val': len(va), 'n_test': len(te),
                'split_boundaries': {'train_end': TRAIN_END, 'val_end': VAL_END},
                'test_auc': a_te,
                'note': 'Trained without ufc_fighter_stats rate columns; see '
                        'module docstring. Static height/reach/dob/stance only.'}
        Path('models/ufc_v3_winner.meta.json').write_text(
            json.dumps(meta, indent=1), encoding='utf-8')
        print('\n  saved models/ufc_v3_winner.json + meta')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
