"""ufc_train_asof — v4 winner model: clean features + AS-OF-DATE rates.

The point of the whole exercise. ufc_train_clean.py proved the 24 leaked
features added nothing real (clean test AUC 0.574 vs the leaked model's
live 0.580), but it had only record/form/physical inputs and could not
beat the market incrementally (model z=+0.79 with market in the same
regression). The striking and grappling signal the leak was FAKING is now
reconstructible honestly, because ufc_backfill_fight_stats.py filled the
four per-fight columns that were 0 of 7,401.

This trains on 47 features: the 26 clean ones from ufc_train_clean plus 21
rebuilt from ufc_asof_rates, every one aggregated with a strict
`fight_date < target` bound.

THE BAR, unchanged and deliberately not AUC: with market in the same
logistic regression, the coefficient on logit(model) must reach z >= 2.
Standalone AUC does not authorise a bet — the market is at 0.697 and
already calibrated (its own coefficient is +0.92, z=+3.53).
"""
from __future__ import annotations
import os, sys, json, math, random, argparse
from pathlib import Path

import numpy as np
import xgboost as xgb

import ufc_train_clean as T
import ufc_asof_rates as R

RATE_FEATURES = (
    [f'{s}_{k}' for s in ('a', 'b') for k in R.RATE_KEYS] +
    ['slpm_diff', 'str_def_diff', 'td_def_diff',
     'a_striking_dominance', 'b_striking_dominance',
     'a_grappling_threat', 'b_grappling_threat']
)
ALL_FEATURES = T.CLEAN_FEATURES + RATE_FEATURES


def rate_block(a_url, b_url, date, tl):
    ra, na = R.rates_before(tl.get(a_url, []), date)
    rb, nb = R.rates_before(tl.get(b_url, []), date)
    f = {}
    for s, r in (('a', ra), ('b', rb)):
        for k in R.RATE_KEYS:
            f[f'{s}_{k}'] = r[k]
    f['slpm_diff'] = ra['slpm'] - rb['slpm']
    f['str_def_diff'] = ra['str_def'] - rb['str_def']
    f['td_def_diff'] = ra['td_def'] - rb['td_def']
    f['a_striking_dominance'] = ra['slpm'] * (1 - rb['str_def'])
    f['b_striking_dominance'] = rb['slpm'] * (1 - ra['str_def'])
    f['a_grappling_threat'] = ra['td_avg'] * (1 - rb['td_def'])
    f['b_grappling_threat'] = rb['td_avg'] * (1 - ra['td_def'])
    return f, min(na, nb)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--min-prior', type=int, default=1,
                    help='require this many prior fights of rate data per side')
    ap.add_argument('--save', action='store_true')
    a = ap.parse_args()

    print('pulling…')
    led = T.build_ledger()
    static = {x['fighter_url']: x for x in
              T.pull('ufc_fighter_stats', 'fighter_url,height,reach,dob,stance')}
    hist = T.pull('ufc_fighter_history',
                  'fighter_url,opponent_url,fight_date,result,method,round,time,'
                  'sig_strikes_landed,sig_strikes_attempted,'
                  'takedowns_landed,takedowns_attempted')
    tl_rec = T.fighter_timeline(led)
    rate_tl = R.build_timelines(hist, R.index_history(hist))
    print(f'  ledger={len(led)}  history={len(hist)}  '
          f'fighters with rate rows={len(rate_tl)}')

    rnd = random.Random(T.SEED)
    rows = []
    thin = 0
    for (d, x, y), v in sorted(led.items()):
        a_url, b_url = (x, y) if rnd.random() < 0.5 else (y, x)
        base = T.featurize(a_url, b_url, d, v.get('rounds', 3), tl_rec, static)
        if base is None:
            continue
        rb, nprior = rate_block(a_url, b_url, d, rate_tl)
        if nprior < a.min_prior:
            thin += 1
            continue
        base.update(rb)
        rows.append((d, base, 1 if v['winner'] == a_url else 0))
    print(f'  featurized={len(rows)}  skipped for thin rate history={thin}  '
          f'label mean={np.mean([r[2] for r in rows]):.3f}')

    tr = [r for r in rows if r[0] < T.TRAIN_END]
    va = [r for r in rows if T.TRAIN_END <= r[0] < T.VAL_END]
    te = [r for r in rows if r[0] >= T.VAL_END]
    print(f'  train={len(tr)} val={len(va)} test={len(te)}')
    if len(va) < 30 or len(te) < 50:
        print('  !! split too small to trust'); return 1

    def mat(rs):
        return (np.array([[r[1][k] for k in ALL_FEATURES] for r in rs], dtype=float),
                np.array([r[2] for r in rs], dtype=int))
    Xtr, ytr = mat(tr); Xva, yva = mat(va); Xte, yte = mat(te)
    params = {'max_depth': 3, 'learning_rate': 0.03, 'min_child_weight': 3,
              'subsample': 0.7, 'colsample_bytree': 0.75, 'reg_lambda': 5.0,
              'objective': 'binary:logistic', 'eval_metric': 'logloss',
              'seed': T.SEED}
    dtr = xgb.DMatrix(Xtr, ytr, feature_names=ALL_FEATURES)
    dva = xgb.DMatrix(Xva, yva, feature_names=ALL_FEATURES)
    dte = xgb.DMatrix(Xte, yte, feature_names=ALL_FEATURES)
    bst = xgb.train(params, dtr, 2000, evals=[(dva, 'val')],
                    early_stopping_rounds=50, verbose_eval=False)
    print(f'\n  best_iteration={bst.best_iteration}')
    print(f'\n=== v4: 26 clean + {len(RATE_FEATURES)} AS-OF-DATE rate features ===')
    T.report('train', list(ytr), list(bst.predict(dtr)))
    T.report('val', list(yva), list(bst.predict(dva)))
    a_te = T.report(f'test (>= {T.VAL_END})', list(yte), list(bst.predict(dte)))
    print('\n  for comparison:')
    print('    v3 clean (26 feat)   test AUC 0.574 [0.511,0.638] acc 57.5% n=332')
    print('    v2 leaked (50 feat)  test AUC 0.708 (inflated) / live 0.580')
    print('    market                    AUC 0.697 [0.605,0.783] acc 72.5% n=138')
    print('\n=== feature importance (gain), top 18 ===')
    g = bst.get_score(importance_type='gain')
    for k, v in sorted(g.items(), key=lambda t: -t[1])[:18]:
        tag = 'as-of' if k in RATE_FEATURES else 'clean'
        print(f'  {v:7.2f}  {tag:5s}  {k}')
    if a.save:
        Path('models').mkdir(exist_ok=True)
        bst.save_model('models/ufc_v4_winner.json')
        Path('models/ufc_v4_winner.meta.json').write_text(json.dumps({
            'name': 'winner', 'version': 'v4_asof', 'leak_free': True,
            'feature_names': ALL_FEATURES, 'n_features': len(ALL_FEATURES),
            'rate_features_rebuilt_asof': RATE_FEATURES,
            'dropped': ['a_sub_avg', 'b_sub_avg', 'sub_threat_diff'],
            'dropped_reason': 'ufc_fighter_history has no submission-attempt '
                              'column; a guessed feature is worse than none',
            'hyperparams': params, 'best_iter': int(bst.best_iteration),
            'n_train': len(tr), 'n_val': len(va), 'n_test': len(te),
            'split_boundaries': {'train_end': T.TRAIN_END, 'val_end': T.VAL_END},
            'test_auc': a_te, 'trained_at': '2026-12-12',
            'publishable': 'see ufc_compute_ev.PUBLISH_ENABLED; requires '
                           'incremental z>=2 over market, not AUC',
        }, indent=1), encoding='utf-8')
        print('\n  saved models/ufc_v4_winner.json + meta')
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
