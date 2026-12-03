# -*- coding: utf-8 -*-
"""Is the totals rank signal PRE-TIP, or is it reading the game it predicts?

The `market` lens reads "total movement and over/under money -- no team
stats". 50.1% of NCAAB splits captures in this repo land AFTER tip-off
(4,351 of 8,693) and 259 of 806 games are post-tip only, so a money-flow
lens is a prime leak suspect. game_time_et STORES UTC, so it is compared to
computed_at RAW -- converting to ET first moves a cutoff 5 hours late.

Two independent cuts:
  A. drop the market lens entirely -- rebuild the consensus from the lenses
     that read only team stats, and re-run.
  B. keep everything but restrict to games where lens_panel.computed_at is
     strictly BEFORE tip.
If the signal needs the market lens, or needs the post-tip games, it is a
leak. If it holds on both cuts, it is pre-tip information.
"""
import collections, datetime as dt, io, json, math, random, re, sys
import db

sys.stdout.reconfigure(encoding='utf-8')
random.seed(20261203)
NPERM = 2000


def nm(s):
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


ctx = db.page('ncaab_game_context',
              'game_id,game_date,home_team,away_team,close_total,game_time_et,'
              'close_total_over_price,close_total_under_price,lens_panel',
              order='game_id')
res = db.page('ncaab_game_results',
              'game_id,game_date,home_team,away_team,home_score,away_score',
              order='game_id')
RES = {(str(r['game_date'])[:10], nm(r['away_team']), nm(r['home_team'])): r
       for r in res if r['home_score'] is not None and r['away_score'] is not None}


def parse(x):
    if not x:
        return None
    try:
        return dt.datetime.fromisoformat(str(x).replace('Z', '+00:00'))
    except ValueError:
        return None


games = []
tipstats = collections.Counter()
for c in ctx:
    lp = c.get('lens_panel')
    ct = c.get('close_total')
    if not isinstance(lp, dict) or ct is None:
        continue
    seg = lp.get('total')
    if not isinstance(seg, dict) or not isinstance(seg.get('reads'), list):
        continue
    d = str(c['game_date'])[:10]
    r = RES.get((d, nm(c['away_team']), nm(c['home_team'])))
    if r is None:
        continue
    total = r['home_score'] + r['away_score']
    mkt = float(ct)
    if abs(total - mkt) < 1e-9:
        continue

    # rebuild the consensus from the reporting lenses, with and without market
    vals_all, vals_nomkt = [], []
    for rd in seg['reads']:
        if rd.get('reporting') is False:
            continue
        # a lens's own number: prefer an explicit read value, else its side
        v = rd.get('read') if rd.get('read') is not None else rd.get('value')
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        vals_all.append(v)
        if rd.get('name') != 'market':
            vals_nomkt.append(v)

    computed = parse(lp.get('computed_at'))
    tip = parse(c.get('game_time_et'))          # STORES UTC -- compare raw
    pre = (computed is not None and tip is not None and computed < tip)
    tipstats['have_both' if (computed and tip) else 'missing_a_time'] += 1
    if computed and tip:
        tipstats['pre_tip' if pre else 'POST_TIP'] += 1

    games.append({
        'date': d, 'mkt': mkt, 'total': total, 'pre_tip': pre,
        'cons_all': (sum(vals_all)/len(vals_all)) if vals_all else None,
        'cons_nomkt': (sum(vals_nomkt)/len(vals_nomkt)) if vals_nomkt else None,
        'n_all': len(vals_all), 'n_nomkt': len(vals_nomkt),
        'stored_cons': seg.get('consensus'),
        'px_over': c.get('close_total_over_price'),
        'px_under': c.get('close_total_under_price')})

print(f'games with a lens total and a settled result: {len(games)}')
print(f'lens read values recoverable: all={sum(1 for g in games if g["cons_all"])}, '
      f'without market={sum(1 for g in games if g["cons_nomkt"])}')
print(f'\ntiming: {dict(tipstats)}')


def run(sel, key, label, k=3, demean_slate=True):
    data = [g for g in games if sel(g) and g.get(key) is not None]
    if len(data) < 60:
        print(f'   {label:40s} only {len(data)} games -- too few to read')
        return
    by = collections.defaultdict(list)
    for g in data:
        by[g['date']].append(g)
    recs = []
    for d, gs in by.items():
        signed = [(g[key] - g['mkt']) for g in gs]
        m = (sum(signed)/len(signed)) if demean_slate else 0.0
        for g, s in zip(gs, signed):
            adj = s - m
            side_over = adj > 0
            correct = 1 if (side_over == (g['total'] > g['mkt'])) else 0
            px = g['px_over'] if side_over else g['px_under']
            recs.append((d, {'strength': abs(adj), 'correct': correct, 'px': px}))
    s = collections.defaultdict(list)
    for d, x in recs:
        s[d].append(x)
    s = {d: v for d, v in s.items() if len(v) >= 6}
    if not s:
        print(f'   {label:40s} no slate reaches 6 games')
        return
    picks = []
    for v in s.values():
        picks.extend(sorted(v, key=lambda x: -x['strength'])[:k])
    w, n = sum(x['correct'] for x in picks), len(picks)
    pool_n = sum(len(v) for v in s.values())
    pool_w = sum(x['correct'] for v in s.values() for x in v)
    sh = []
    for _ in range(NPERM):
        a = b = 0
        for v in s.values():
            p = random.sample(v, min(k, len(v)))
            a += sum(x['correct'] for x in p); b += len(p)
        sh.append(a/b)
    mu = sum(sh)/len(sh)
    sd = math.sqrt(sum((x-mu)**2 for x in sh)/len(sh)) or 1e-12
    pv = (sum(1 for x in sh if x >= w/n) + 1)/(len(sh)+1)
    tag = ('HOLDS' if pv < 0.05 else 'weakened' if pv < 0.20 else 'GONE')
    print(f'   {label:40s} top-{k} {w:3d}/{n:3d} = {100*w/n:5.2f}%  '
          f'shuf {100*mu:5.2f}%  lift {100*w/n-100*mu:+5.2f}pp  z={(w/n-mu)/sd:+5.2f}  '
          f'p={pv:.4f}  {tag}   | pool {100*pool_w/pool_n:.1f}% n={pool_n}')


print()
print('=' * 104)
print('A. DOES IT NEED THE MARKET (money/line-move) LENS?')
print('=' * 104)
for k in (3, 5):
    run(lambda g: True, 'stored_cons', f'stored consensus (all lenses)', k)
    run(lambda g: True, 'cons_all', f'rebuilt consensus, all lenses', k)
    run(lambda g: True, 'cons_nomkt', f'rebuilt WITHOUT the market lens', k)
    print()

print('=' * 104)
print('B. RESTRICT TO GAMES COMPUTED STRICTLY BEFORE TIP')
print('=' * 104)
for k in (3, 5):
    run(lambda g: g['pre_tip'], 'stored_cons', 'PRE-TIP only, stored consensus', k)
    run(lambda g: not g['pre_tip'], 'stored_cons', 'POST-TIP only, stored consensus', k)
    print()
