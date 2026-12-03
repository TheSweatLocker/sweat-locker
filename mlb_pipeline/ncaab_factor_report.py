# -*- coding: utf-8 -*-
"""Does any of it relate to COVERING? Last night first, then the season,
because 61 games cannot answer a bucketed question and the season can.
"""
import collections, io, json, math, sys
sys.stdout.reconfigure(encoding='utf-8')
G = json.loads(io.open('story_rows.json', encoding='utf-8').read())
NIGHT = '2026-12-02'
BE = 52.38   # break-even at -110
TESTS = []


def tough(g):
    """(side, |sos gap|, is_dog, covered, prior_ats, prior_ats_n)"""
    hs = g['sos_gap'] > 0
    mag = abs(g['sos_gap'])
    is_dog = (g['cs'] > 0) if hs else (g['cs'] < 0)
    covered = g['home_covered'] == 1 if hs else g['home_covered'] == 0
    c, n = g['ats_h'] if hs else g['ats_a']
    return ('HOME' if hs else 'AWAY'), mag, is_dog, covered, c, n


def rate(sel, fn):
    n = len(sel)
    if not n:
        return None
    w = sum(1 for g in sel if fn(g))
    return w, n, 100.0 * w / n


def z(w, n, p0=0.5):
    if n < 1:
        return 0.0
    return (w / n - p0) / math.sqrt(p0 * (1 - p0) / n)


def line(lbl, w, n, note=''):
    if n == 0:
        print(f'   {lbl:38s}  n=0'); return
    pct = 100.0 * w / n
    flag = '' if n >= 30 else '  [n<30 -- not a finding]'
    print(f'   {lbl:38s} {w:4d}/{n:<4d} {pct:6.2f}%  z={z(w,n):+5.2f}{flag}  {note}')
    if n >= 30:
        TESTS.append((lbl, w, n))


print('=' * 84)
print(f'A. LAST NIGHT ({NIGHT}) -- {len([g for g in G if g["date"]==NIGHT])} gradable games')
print('=' * 84)
N = [g for g in G if g['date'] == NIGHT]
hc = sum(g['home_covered'] for g in N)
print(f'home side covered {hc}/{len(N)} = {100.0*hc/len(N):.1f}%   '
      f'(season {sum(g["home_covered"] for g in G)}/{len(G)} = '
      f'{100.0*sum(g["home_covered"] for g in G)/len(G):.1f}%)')
dogs = [g for g in N if (g['cs'] > 0)]
dc = sum(g['home_covered'] for g in dogs)
print(f'home DOGS covered {dc}/{len(dogs)}; road dogs '
      f'{sum(1 for g in N if g["cs"]<0 and g["home_covered"]==0)}/'
      f'{len([g for g in N if g["cs"]<0])}')
print()
print('   the biggest schedule mismatches of the night, tougher-SOS side first')
print(f'   {"matchup":44s} {"SOSgap":>7s} {"line":>7s} {"role":>4s} {"ATS":>7s} {"flow":>6s} {"result":>9s}')
for g in sorted(N, key=lambda x: -abs(x['sos_gap']))[:14]:
    side, mag, is_dog, cov, c, n = tough(g)
    tn = g['home'] if side == 'HOME' else g['away']
    on = g['away'] if side == 'HOME' else g['home']
    ln = g['cs'] if side == 'HOME' else -g['cs']
    fl = g['flow_home'] if side == 'HOME' else (
        -g['flow_home'] if g['flow_home'] is not None else None)
    print(f'   {tn[:21]:21s} vs {on[:19]:19s} {mag:+7.2f} {ln:+7.1f} '
          f'{"DOG" if is_dog else "FAV":>4s} {(f"{c}-{n-c}" if n else "--"):>7s} '
          f'{(f"{fl:+.0f}" if fl is not None else "--"):>6s} '
          f'{"COVER" if cov else "no cover":>9s}')

print()
print(f'   --- his question, on last night only ---')
big = [g for g in N if abs(g['sos_gap']) >= 3.0]
bd = [g for g in big if tough(g)[2]]
bf = [g for g in big if not tough(g)[2]]
line('big SOS gap, tougher side a DOG',
     sum(1 for g in bd if tough(g)[3]), len(bd))
line('big SOS gap, tougher side a FAV',
     sum(1 for g in bf if tough(g)[3]), len(bf))
print(f'   one night of 61 games splits into cells of {len(bd)} and {len(bf)}. '
      f'Nothing here can be a finding;')
print(f'   the season below is the only place the question can be answered.')

print()
print('=' * 84)
print(f'B. THE SEASON -- {len(G)} games, 11-01..{NIGHT}, every feature walk-forward')
print('=' * 84)
base_h = 100.0 * sum(g['home_covered'] for g in G) / len(G)
print(f'base rate: home covers {base_h:.2f}%   break-even at -110 is {BE}%')
print()
print('B1. SOS gap -- the tougher-SCHEDULE side, by how big the gap is')
for lo, hi in ((0, 1.5), (1.5, 3), (3, 5), (5, 8), (8, 99)):
    sel = [g for g in G if lo <= abs(g['sos_gap']) < hi]
    line(f'|SOS gap| {lo}-{hi}: tough side covers',
         sum(1 for g in sel if tough(g)[3]), len(sel))
print()
print('B2. THE QUESTION: tougher schedule AND a dog')
for lo, hi in ((0, 3), (3, 6), (6, 99)):
    sel = [g for g in G if lo <= abs(g['sos_gap']) < hi and tough(g)[2]]
    line(f'|SOS gap| {lo}-{hi}, tough side is DOG', sum(1 for g in sel if tough(g)[3]), len(sel))
for lo, hi in ((0, 3), (3, 6), (6, 99)):
    sel = [g for g in G if lo <= abs(g['sos_gap']) < hi and not tough(g)[2]]
    line(f'|SOS gap| {lo}-{hi}, tough side is FAV', sum(1 for g in sel if tough(g)[3]), len(sel))
print()
print('B3. THE OTHER QUESTION: tough schedule PLUS a proven ability to cover')
sel0 = [g for g in G if abs(g['sos_gap']) >= 3.0 and tough(g)[5] >= 4]
print(f'   (games with |SOS gap|>=3 and >=4 prior graded ATS games: {len(sel0)})')
for lo, hi, lbl in ((0.0, 0.40, 'poor  <40% ATS'), (0.40, 0.55, 'mid 40-55%'),
                    (0.55, 1.01, 'good  >55% ATS')):
    sel = [g for g in sel0 if lo <= tough(g)[4] / tough(g)[5] < hi]
    line(f'tough side prior ATS {lbl}', sum(1 for g in sel if tough(g)[3]), len(sel))
print('   and the same cut WITHOUT the SOS condition, as the control:')
allats = [g for g in G if tough(g)[5] >= 4]
for lo, hi, lbl in ((0.0, 0.40, 'poor  <40% ATS'), (0.40, 0.55, 'mid 40-55%'),
                    (0.55, 1.01, 'good  >55% ATS')):
    sel = [g for g in allats if lo <= tough(g)[4] / tough(g)[5] < hi]
    line(f'(control, any SOS) prior ATS {lbl}', sum(1 for g in sel if tough(g)[3]), len(sel))
print()
print('B4. SITUATIONAL ATS -- home side at home vs away side on the road')
sit = [g for g in G if g['ats_h_home'][1] >= 3 and g['ats_a_road'][1] >= 3]
print(f'   (both situational records >=3 games: {len(sit)})')
for lo, hi in ((-1.01, -0.25), (-0.25, 0.25), (0.25, 1.01)):
    sel = [g for g in sit
           if lo <= (g['ats_h_home'][0]/g['ats_h_home'][1]
                     - g['ats_a_road'][0]/g['ats_a_road'][1]) < hi]
    line(f'home situational ATS edge {lo:+.2f}..{hi:+.2f}',
         sum(g['home_covered'] for g in sel), len(sel))
print()
print('B5. SOR gap -- wins above what the schedule should have yielded')
for lo, hi in ((-99, -1), (-1, 1), (1, 99)):
    sel = [g for g in G if lo <= g['sor_gap'] < hi]
    line(f'home SOR gap {lo}..{hi}', sum(g['home_covered'] for g in sel), len(sel))
print()
print('B6. MONEY FLOW -- pre-tip captures only')
fl = [g for g in G if g['flow_home'] is not None]
print(f'   games with a capture strictly BEFORE tip: {len(fl)} of {len(G)} '
      f'({100.0*len(fl)/len(G):.1f}%)')
for lo, hi in ((-99, -15), (-15, 15), (15, 99)):
    sel = [g for g in fl if lo <= g['flow_home'] < hi]
    line(f'money on HOME {lo:+d}..{hi:+d}pp', sum(g['home_covered'] for g in sel), len(sel))
dv = [g for g in G if g['div_home'] is not None]
for lo, hi in ((-99, -8), (-8, 8), (8, 99)):
    sel = [g for g in dv if lo <= g['div_home'] < hi]
    line(f'money-minus-tickets {lo:+d}..{hi:+d}pp', sum(g['home_covered'] for g in sel), len(sel))
print()
print('B7. SHOOTING and PACE -- stored columns, written +1 DAY after the game')
print('    on 86.5% of rows. Contaminated by construction; reported, not trusted.')
ef = [g for g in G if g['efg_gap'] is not None]
for lo, hi in ((-99, -5), (-5, 0), (0, 5), (5, 99)):
    sel = [g for g in ef if lo <= g['efg_gap'] < hi]
    line(f'home crossed eFG edge {lo:+d}..{hi:+d}', sum(g['home_covered'] for g in sel), len(sel))
tp = [g for g in G if g['tempo_gap'] is not None]
for lo, hi in ((0, 2), (2, 4), (4, 99)):
    sel = [g for g in tp if lo <= abs(g['tempo_gap']) < hi]
    line(f'|pace gap| {lo}-{hi}: home covers', sum(g['home_covered'] for g in sel), len(sel))

print()
print('=' * 84)
print('C. CORRELATION WITH COVER MARGIN (the line already removed)')
print('=' * 84)


def corr(xy):
    n = len(xy)
    if n < 10:
        return None
    mx = sum(a for a, _ in xy)/n; my = sum(b for _, b in xy)/n
    sxx = sum((a-mx)**2 for a, _ in xy); syy = sum((b-my)**2 for _, b in xy)
    sxy = sum((a-mx)*(b-my) for a, b in xy)
    if sxx <= 0 or syy <= 0:
        return None
    r = sxy/math.sqrt(sxx*syy)
    return r, r*math.sqrt((n-2)/max(1e-12, 1-r*r)), n


print(f'   {"factor":34s} {"corr":>8s} {"t":>7s} {"n":>6s}  verdict')
FE = [('sos_gap', lambda g: g['sos_gap']),
      ('sor_gap', lambda g: g['sor_gap']),
      ('srs_gap', lambda g: g['srs_gap']),
      ('season ATS% gap', lambda g: (g['ats_h'][0]/g['ats_h'][1] - g['ats_a'][0]/g['ats_a'][1])
       if g['ats_h'][1] >= 4 and g['ats_a'][1] >= 4 else None),
      ('situational ATS% gap', lambda g: (g['ats_h_home'][0]/g['ats_h_home'][1]
                                          - g['ats_a_road'][0]/g['ats_a_road'][1])
       if g['ats_h_home'][1] >= 3 and g['ats_a_road'][1] >= 3 else None),
      ('money flow (pre-tip)', lambda g: g['flow_home']),
      ('money-minus-tickets', lambda g: g['div_home']),
      ('crossed eFG edge [+1d]', lambda g: g['efg_gap']),
      ('pace gap [+1d]', lambda g: g['tempo_gap']),
      ('|pace gap| [+1d]', lambda g: abs(g['tempo_gap']) if g['tempo_gap'] is not None else None)]
for lbl, fn in FE:
    xy = [(fn(g), g['cover_margin']) for g in G if fn(g) is not None]
    s = corr(xy)
    if not s:
        print(f'   {lbl:34s} {"--":>8s}  n={len(xy)}'); continue
    r, t, n = s
    v = 'SIGNAL' if abs(t) > 3 else 'weak' if abs(t) > 2 else 'nothing'
    print(f'   {lbl:34s} {r:+8.4f} {t:+7.2f} {n:6d}  {v}')

print()
print('=' * 84)
print('D. HOW MANY TESTS, AND DID ANYTHING SURVIVE THEM')
print('=' * 84)
print(f'cells reported at n>=30: {len(TESTS)}')
best = sorted(TESTS, key=lambda x: -abs(z(x[1], x[2])))[:5]
print('largest deviations from 50%:')
for lbl, w, n in best:
    zz = z(w, n)
    p = 2*(1-0.5*(1+math.erf(abs(zz)/math.sqrt(2))))
    print(f'   {lbl:38s} {w}/{n} = {100.0*w/n:.2f}%  z={zz:+.2f}  p={p:.3f}  '
          f'bonferroni p*{len(TESTS)} = {min(1.0, p*len(TESTS)):.2f}')
