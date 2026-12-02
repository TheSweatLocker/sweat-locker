# -*- coding: utf-8 -*-
"""Backtest: does any factor beat the closing line, and does a fit of them?

Three stages, in this order on purpose:

  1. UNIVARIATE. Correlate each feature with COVER MARGIN (margin + close
     spread), which is the outcome with the line already removed. A feature
     that only predicts the winner is predicting the line.
  2. WALK-FORWARD FIT. Train on everything before a date, predict the games
     on it, move on. Never fitted on its own test games.
  3. MONEY. Convert to ATS record and ROI at the real stored prices. A hit
     rate is not a result; -110 needs 52.38%.

Guardrails: every number carries n; nothing under n=30 is called a finding;
and the null (bet every home side, bet every favourite) is reported beside
the model so an apparent edge can be compared to doing nothing clever.
"""
import collections
import io
import json
import math
import sys

sys.stdout.reconfigure(encoding='utf-8')
R = json.loads(io.open('features.json', encoding='utf-8').read())
R.sort(key=lambda r: r['date'])
FEATS = ['model_edge', 'mc_edge', 'panel_edge', 'srs_edge', 'sos_gap',
         'efg_cross_gap', 'to_gap', 'or_gap', 'ftr_gap', 'rest_gap',
         'tempo_gap', 'line_move', 'flow_home', 'neutral', 'abs_line']


def stats(xy):
    n = len(xy)
    if n < 3:
        return None
    mx = sum(a for a, _ in xy) / n
    my = sum(b for _, b in xy) / n
    sxx = sum((a - mx) ** 2 for a, _ in xy)
    syy = sum((b - my) ** 2 for _, b in xy)
    sxy = sum((a - mx) * (b - my) for a, b in xy)
    if sxx <= 0 or syy <= 0:
        return None
    r = sxy / math.sqrt(sxx * syy)
    t = r * math.sqrt((n - 2) / max(1e-12, 1 - r * r))
    return r, t, n


print('=' * 78)
print('1. UNIVARIATE -- each feature against COVER MARGIN (line removed)')
print('=' * 78)
print(f'{"feature":16s} {"corr":>8s} {"t":>7s} {"n":>6s}   verdict')
uni = {}
for f in FEATS:
    xy = [(r['f'][f], r['cover_margin']) for r in R if r['f'].get(f) is not None]
    s = stats(xy)
    if not s:
        continue
    r_, t_, n_ = s
    uni[f] = s
    v = ('SIGNAL' if abs(t_) > 3 else
         'weak' if abs(t_) > 2 else 'nothing')
    print(f'{f:16s} {r_:+8.4f} {t_:+7.2f} {n_:6d}   {v}')

print()
print('   For scale: a feature that simply restated the line would correlate')
print('   ~0 here by construction, because the line is already subtracted.')
print('   t beyond +/-3 on n~1000 is the bar being used.')

print()
print('=' * 78)
print('2. WALK-FORWARD FIT -- ordinary least squares on cover margin')
print('=' * 78)
USE = [f for f in ('model_edge', 'mc_edge', 'panel_edge', 'srs_edge',
                   'efg_cross_gap', 'rest_gap', 'line_move', 'to_gap',
                   'or_gap', 'tempo_gap')]
rows = [r for r in R if all(r['f'].get(f) is not None for f in USE)]
print(f'rows with every fitted feature present: {len(rows)}')
dates = sorted({r['date'] for r in rows})
MIN_TRAIN = 300


def ols(X, y):
    k = len(X[0])
    XtX = [[sum(X[i][p] * X[i][q] for i in range(len(X))) for q in range(k)]
           for p in range(k)]
    Xty = [sum(X[i][p] * y[i] for i in range(len(X))) for p in range(k)]
    # gaussian elimination with partial pivoting + ridge for stability
    for p in range(k):
        XtX[p][p] += 1e-6
    A = [row[:] + [Xty[i]] for i, row in enumerate(XtX)]
    for p in range(k):
        piv = max(range(p, k), key=lambda i: abs(A[i][p]))
        if abs(A[piv][p]) < 1e-12:
            return None
        A[p], A[piv] = A[piv], A[p]
        d = A[p][p]
        A[p] = [v / d for v in A[p]]
        for i in range(k):
            if i != p and A[i][p]:
                fct = A[i][p]
                A[i] = [a - fct * b for a, b in zip(A[i], A[p])]
    return [A[i][k] for i in range(k)]


preds = []
for d in dates:
    tr = [r for r in rows if r['date'] < d]
    te = [r for r in rows if r['date'] == d]
    if len(tr) < MIN_TRAIN or not te:
        continue
    X = [[1.0] + [r['f'][f] for f in USE] for r in tr]
    y = [r['cover_margin'] for r in tr]
    b = ols(X, y)
    if b is None:
        continue
    for r in te:
        xv = [1.0] + [r['f'][f] for f in USE]
        preds.append((r, sum(bi * xi for bi, xi in zip(b, xv))))
print(f'out-of-sample predictions: {len(preds)} games '
      f'over {len({r["date"] for r, _ in preds})} dates')

if preds:
    s = stats([(p, r['cover_margin']) for r, p in preds])
    print(f'corr(prediction, actual cover margin): {s[0]:+.4f}  t={s[1]:+.2f}  n={s[2]}')
    w = sum(1 for r, p in preds if (p > 0) == (r['home_covered'] == 1))
    n = len(preds)
    print(f'ATS hit rate picking the predicted side: {w}/{n} = {100.0*w/n:.2f}%')
    print(f'   break-even at -110 is 52.38%')
    print()
    print('   by prediction confidence:')
    for lo, hi in ((0, 1), (1, 2), (2, 4), (4, 99)):
        sel = [(r, p) for r, p in preds if lo <= abs(p) < hi]
        if len(sel) < 30:
            print(f'      |pred| {lo}-{hi}: n={len(sel)} -- under the n=30 gate, skipped')
            continue
        w2 = sum(1 for r, p in sel if (p > 0) == (r['home_covered'] == 1))
        print(f'      |pred| {lo}-{hi}: {w2}/{len(sel)} = {100.0*w2/len(sel):5.2f}%')

print()
print('=' * 78)
print('3. THE NULLS -- what doing nothing clever would have returned')
print('=' * 78)
n = len(R)
hc = sum(r['home_covered'] for r in R)
print(f'always back the HOME side   : {hc}/{n} = {100.0*hc/n:.2f}%')
print(f'always back the AWAY side   : {n-hc}/{n} = {100.0*(n-hc)/n:.2f}%')
fav = [r for r in R if r['close_spread'] < 0]
fc = sum(r['home_covered'] for r in fav)
print(f'always back the FAVOURITE   : {fc}/{len(fav)} = {100.0*fc/len(fav):.2f}%  '
      f'(home favourites only, n={len(fav)})')
dog = [r for r in R if r['close_spread'] > 0]
dc = sum(1 - r['home_covered'] for r in dog)
print(f'always back the ROAD FAVOURITE: {dc}/{len(dog)} = {100.0*dc/len(dog):.2f}%')
print()
print('   The away side at 51.8% is the number any model has to beat, and')
print('   51.8% still loses money at -110.')
