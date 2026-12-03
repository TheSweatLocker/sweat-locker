# -*- coding: utf-8 -*-
"""Tonight as a clean holdout. Train on every settled game BEFORE 2026-12-02,
predict 2026-12-02, grade at the real stored spread prices.

This is the first NCAAB test in the repo where the fit never saw the test
games AND the prices are actually stored, so ROI is computable rather than
assumed. n=55 is far too small to settle anything; it is reported with that
said plainly, not as a verdict.
"""
import io, json, math, sys
import db  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8')
CUT = '2026-12-02'
R = json.loads(io.open('features.json', encoding='utf-8').read())
USE = ['model_edge', 'mc_edge', 'panel_edge', 'srs_edge', 'efg_cross_gap',
       'rest_gap', 'line_move', 'to_gap', 'or_gap', 'tempo_gap']
rows = [r for r in R if all(r['f'].get(f) is not None for f in USE)]
tr = [r for r in rows if r['date'] < CUT]
te = [r for r in rows if r['date'] == CUT]
print(f'train {len(tr)} games (before {CUT})   holdout {len(te)} games (on {CUT})')
if not te:
    print('no holdout rows'); raise SystemExit(0)

# prices for the holdout, from the context table
ctx = db.page('ncaab_game_context',
              'game_id,home_team,away_team,close_spread_home_price,'
              'close_spread_away_price,close_total_over_price,close_total_under_price',
              order='game_id', game_date=f'eq.{CUT}')
# features.json rows carry ncaab_game_results.game_id (a composed string);
# ncaab_game_context.game_id is an md5. Keying PX on game_id matched 0 of 55
# and reported 'no stored price' for games whose price was sitting right
# there. Join on the team-name pair. SECOND time this bit tonight.
import re


def nm(x):
    return re.sub(r'[^a-z0-9]', '', (x or '').lower())


PX = {(nm(c['away_team']), nm(c['home_team'])): c for c in ctx}
print(f'price rows pulled: {len(ctx)}; keyed by name pair: {len(PX)}')


def ols(X, y):
    k = len(X[0])
    XtX = [[sum(X[i][p]*X[i][q] for i in range(len(X))) for q in range(k)]
           for p in range(k)]
    Xty = [sum(X[i][p]*y[i] for i in range(len(X))) for p in range(k)]
    for p in range(k):
        XtX[p][p] += 1e-6
    A = [row[:] + [Xty[i]] for i, row in enumerate(XtX)]
    for p in range(k):
        piv = max(range(p, k), key=lambda i: abs(A[i][p]))
        if abs(A[piv][p]) < 1e-12:
            return None
        A[p], A[piv] = A[piv], A[p]
        d = A[p][p]
        A[p] = [v/d for v in A[p]]
        for i in range(k):
            if i != p and A[i][p]:
                f = A[i][p]
                A[i] = [a - f*b for a, b in zip(A[i], A[p])]
    return [A[i][k] for i in range(k)]


X = [[1.0] + [r['f'][f] for f in USE] for r in tr]
y = [r['cover_margin'] for r in tr]
b = ols(X, y)
print('\nfitted coefficients (on cover margin):')
for nmf, bv in zip(['intercept'] + USE, b):
    print(f'   {nmf:16s} {bv:+8.4f}')


def roi(o):
    o = float(o)
    return (o/100.0) if o > 0 else (100.0/abs(o))


preds = []
for r in te:
    p = sum(bi*xi for bi, xi in zip(b, [1.0] + [r['f'][f] for f in USE]))
    px = PX.get((nm(r['away']), nm(r['home']))) or {}
    side_px = (px.get('close_spread_home_price') if p > 0
               else px.get('close_spread_away_price'))
    preds.append((r, p, side_px))

w = sum(1 for r, p, _ in preds if (p > 0) == (r['home_covered'] == 1))
n = len(preds)
print(f'\nHOLDOUT ATS: {w}/{n} = {100.0*w/n:.2f}%   (break-even at -110 is 52.38%)')
se = math.sqrt(0.25/n)*100
print(f'   one standard error on n={n} is {se:.2f}pp, so the 95% range is '
      f'{100.0*w/n-1.96*se:.2f}% to {100.0*w/n+1.96*se:.2f}%')
pr = [(r, p, x) for r, p, x in preds if x is not None]
if pr:
    u = sum(roi(x) if (p > 0) == (r['home_covered'] == 1) else -1.0
            for r, p, x in pr)
    print(f'   ROI at the real stored prices: {u:+.2f}u on {len(pr)} bets = '
          f'{100.0*u/len(pr):+.2f}%')
print(f'   {n-len(pr)} of {n} had no stored spread price and are out of the ROI')

print('\n   by prediction confidence (the ordering is the tell):')
for lo, hi in ((0, 1), (1, 2), (2, 4), (4, 99)):
    sel = [(r, p, x) for r, p, x in preds if lo <= abs(p) < hi]
    if not sel:
        continue
    w2 = sum(1 for r, p, _ in sel if (p > 0) == (r['home_covered'] == 1))
    tag = '' if len(sel) >= 30 else '   [under the n=30 gate -- not a finding]'
    print(f'      |pred| {lo}-{hi}: {w2}/{len(sel)} = {100.0*w2/len(sel):5.1f}%{tag}')

# the one split-half-stable candidate, alone
print('\n   the lone split-half survivor on its own (crossed shooting):')
sel = [r for r in te if r['f'].get('efg_cross_gap') is not None]
w3 = sum(1 for r in sel if (r['f']['efg_cross_gap'] > 0) == (r['home_covered'] == 1))
print(f'      back the better crossed-shooting side: {w3}/{len(sel)} = '
      f'{100.0*w3/len(sel):.1f}%   [n={len(sel)}, under the gate]')

# nulls for comparison
hc = sum(r['home_covered'] for r in te)
print(f'\n   nulls on the same {len(te)} games: home {hc}/{len(te)} = {100.0*hc/len(te):.1f}%, '
      f'away {len(te)-hc}/{len(te)} = {100.0*(len(te)-hc)/len(te):.1f}%')
