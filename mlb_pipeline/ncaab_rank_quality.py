# -*- coding: utf-8 -*-
"""Does our RANKING concentrate winners at the top of a slate?

This is a different question from "does our equation beat the line", which
has now failed three measurements (univariate t<2, walk-forward 53.31% at
0.50 SE, holdout 31/61 = exactly the home-side null). A model can order
plays usefully while having no exploitable mean, and 12-02 looked like
that: Andy's legs ranked by our cover margin went 4-0 at the top and 9-9
overall.

THE NULL IS A SHUFFLE, NOT A COINFLIP. Side selection and slate quality
are held fixed: within each date the SAME picked sides are kept and only
the STRENGTH ordering is permuted. So this isolates "is the ordering
informative" from "are the sides any good", which are separately
measurable and separately broken.

Three readings per candidate statistic:
  1. within-slate rank quintiles, pooled (big n, gated at 30)
  2. top-k per slate vs the shuffled distribution (small n, reported as such)
  3. a permutation p-value on rank-vs-outcome correlation

MULTIPLE COMPARISONS ARE DECLARED. Six statistics are tested, so a single
2-sigma result is expected by chance roughly once per run. Nothing here is
called a finding on one 2-sigma reading.
"""
import collections
import io
import json
import math
import random
import sys

sys.stdout.reconfigure(encoding='utf-8')
random.seed(20261203)
NPERM = 2000
MIN_SLATE = 6          # a slate needs enough games for an ordering to mean anything

R = json.loads(io.open('features.json', encoding='utf-8').read())

# Candidate ranking statistics. Each returns (edge_on_home, label).
# The SIDE is sign(edge); the STRENGTH is abs(edge).
CANDS = {
    'model_edge':    lambda f: f.get('model_edge'),
    'mc_edge':       lambda f: f.get('mc_edge'),
    'panel_edge':    lambda f: f.get('panel_edge'),
    'srs_edge':      lambda f: f.get('srs_edge'),
    'efg_cross_gap': lambda f: f.get('efg_cross_gap'),
}


def consensus(f):
    """Mean of the four margin lenses that exist on the row -- yesterday's
    ranking was effectively this, via projected_spread."""
    vs = [f.get(k) for k in ('model_edge', 'mc_edge', 'panel_edge', 'srs_edge')]
    vs = [v for v in vs if v is not None]
    return (sum(vs) / len(vs)) if len(vs) >= 3 else None


CANDS['consensus_4lens'] = consensus


def agreement(f):
    """How many of the four lenses pick the same side, signed by that side.
    Strength = unanimity, which is what a 'confidence tier' would read."""
    vs = [f.get(k) for k in ('model_edge', 'mc_edge', 'panel_edge', 'srs_edge')]
    vs = [v for v in vs if v is not None]
    if len(vs) < 3:
        return None
    pos = sum(1 for v in vs if v > 0)
    neg = len(vs) - pos
    if pos == neg:
        return None
    side = 1.0 if pos > neg else -1.0
    return side * (max(pos, neg) / len(vs))


CANDS['lens_agreement'] = agreement


def build(stat):
    """Per-slate lists of (strength, correct, price_side_unknown)."""
    slates = collections.defaultdict(list)
    for r in R:
        v = stat(r['f'])
        if v is None or v == 0:
            continue
        side_home = v > 0
        correct = 1 if (side_home == (r['home_covered'] == 1)) else 0
        slates[r['date']].append((abs(v), correct))
    return {d: v for d, v in slates.items() if len(v) >= MIN_SLATE}


def topk_rate(slates, k):
    w = n = 0
    for d, games in slates.items():
        g = sorted(games, key=lambda x: -x[0])[:k]
        w += sum(c for _, c in g)
        n += len(g)
    return w, n


def topk_shuffled(slates, k):
    """Same sides, same slates, strength ordering permuted."""
    out = []
    for _ in range(NPERM):
        w = n = 0
        for d, games in slates.items():
            picks = random.sample(games, min(k, len(games)))
            w += sum(c for _, c in picks)
            n += len(picks)
        out.append(w / n if n else 0.0)
    return out


def pct_rank_buckets(slates, nb=5):
    """Pool every game by its WITHIN-SLATE percentile rank of strength."""
    buckets = collections.defaultdict(lambda: [0, 0])
    for d, games in slates.items():
        g = sorted(games, key=lambda x: -x[0])
        m = len(g)
        for i, (_, c) in enumerate(g):
            b = min(nb - 1, int(nb * i / m))      # 0 = strongest
            buckets[b][0] += c
            buckets[b][1] += 1
    return buckets


def rank_corr_perm(slates):
    """Correlation between within-slate strength rank and correctness, with a
    within-slate permutation null."""
    xs, ys, groups = [], [], []
    for d, games in slates.items():
        g = sorted(games, key=lambda x: -x[0])
        m = len(g)
        cs = [c for _, c in g]
        rk = [1.0 - (i / (m - 1)) for i in range(m)] if m > 1 else [0.5]
        xs.extend(rk); ys.extend(cs); groups.append((rk, cs))

    def corr(a, b):
        n = len(a)
        ma, mb = sum(a)/n, sum(b)/n
        sa = sum((x-ma)**2 for x in a); sb = sum((y-mb)**2 for y in b)
        if sa <= 0 or sb <= 0:
            return 0.0
        return sum((x-ma)*(y-mb) for x, y in zip(a, b)) / math.sqrt(sa*sb)

    obs = corr(xs, ys)
    hits = 0
    for _ in range(NPERM):
        px, py = [], []
        for rk, cs in groups:
            sc = cs[:]
            random.shuffle(sc)
            px.extend(rk); py.extend(sc)
        if corr(px, py) >= obs:
            hits += 1
    return obs, (hits + 1) / (NPERM + 1)


print('=' * 86)
print('RANK QUALITY -- does the ordering put winners at the top of a slate?')
print(f'null = same slates, same picked sides, STRENGTH ORDER SHUFFLED '
      f'({NPERM} permutations)')
print(f'slate floor {MIN_SLATE} games; 6 statistics tested, so one 2-sigma '
      f'reading is expected by chance')
print('=' * 86)

summary = []
for name, stat in CANDS.items():
    slates = build(stat)
    if not slates:
        print(f'\n### {name}: no usable slates'); continue
    ngames = sum(len(v) for v in slates.values())
    allw = sum(c for v in slates.values() for _, c in v)
    base = allw / ngames
    print(f'\n### {name}   slates={len(slates)}  games={ngames}  '
          f'side hit rate overall {100*base:.2f}%')

    for k in (1, 3, 5):
        w, n = topk_rate(slates, k)
        if n < 30:
            print(f'   top-{k}: {w}/{n} = {100*w/n:.1f}%  [n<30, not a finding]')
            continue
        sh = topk_shuffled(slates, k)
        mu = sum(sh)/len(sh)
        sd = math.sqrt(sum((x-mu)**2 for x in sh)/len(sh)) or 1e-12
        z = (w/n - mu)/sd
        p = (sum(1 for x in sh if x >= w/n) + 1) / (len(sh) + 1)
        print(f'   top-{k}: {w}/{n} = {100*w/n:5.2f}%   shuffled '
              f'{100*mu:5.2f}% +/- {100*sd:4.2f}   z={z:+5.2f}  p={p:.4f}')
        summary.append((name, f'top-{k}', 100*w/n, 100*mu, z, p, n))

    bk = pct_rank_buckets(slates)
    cells = []
    for b in sorted(bk):
        w, n = bk[b]
        cells.append(f'Q{b+1} {w}/{n}={100*w/n:5.1f}%')
    print('   within-slate rank quintiles (Q1 = strongest): ' + '  '.join(cells))

    obs, p = rank_corr_perm(slates)
    print(f'   rank-vs-outcome corr {obs:+.4f}   permutation p={p:.4f}')
    summary.append((name, 'rank-corr', obs, 0.0, 0.0, p, ngames))

print()
print('=' * 86)
print('WHAT CLEARS A REAL BAR')
print('=' * 86)
sig = [s for s in summary if s[5] < 0.05]
if not sig:
    print('NOTHING reaches p<0.05 on any statistic. With 6 statistics x 4')
    print('readings tested, that is the honest answer: the ordering is not')
    print('distinguishable from a shuffle on this sample.')
else:
    print(f'{len(sig)} reading(s) at p<0.05 (expect ~1.2 by chance at 24 tests):')
    for nm, kind, a, b, z, p, n in sig:
        print(f'   {nm:16s} {kind:10s} {a:+7.2f} vs {b:+7.2f}  p={p:.4f}  n={n}')
