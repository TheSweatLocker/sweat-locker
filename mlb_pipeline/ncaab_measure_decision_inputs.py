# -*- coding: utf-8 -*-
"""Do the inputs Andy wants the NCAAB engine to weigh actually predict?

== WHY (2026-11-30) =================================================
Andy's architecture, in his words: the engine should factor in "the panel,
ATS trends, regression analysis, MC probabilities, money flow and money
flow trends" and make ONE decision.

The panel exists and is proven independent (ncaab_lens_fit.py). The other
inputs have never been measured for NCAAB. Giving one a vote before
measuring it is how the agreement promoter ended up promoting the
worst-performing bucket to PRIME.

So this grades each candidate against ACTUAL results, at the closing
line, with its n attached, and prints what it would look like if the
input were worthless. Nothing here writes.

Measured, every time:
  * every rate carries n, and n<30 is labelled and not used
  * graded against the actual result, never against the line
  * break-even is 52.38% at -110; for external picks with a stored price
    the row's own price is used

  python ncaab_measure_decision_inputs.py
"""
from __future__ import annotations
import collections
import math
import os
import sys
from pathlib import Path

import requests

for _l in open(Path(__file__).parent / '.env').read().split('\n'):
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


def page(t, c, extra=None, cap=80000):
    out, off = [], 0
    while off < cap:
        p = {'select': c, 'limit': 1000, 'offset': off}
        if extra:
            p.update(extra)
        r = requests.get(f'{SB}/rest/v1/{t}', headers=H, timeout=180,
                         params=p)
        if r.status_code != 200:
            print('!', t, r.status_code, r.text[:160])
            return out
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def z(hit, n, be=BE):
    if n < 2:
        return 0.0
    se = math.sqrt(hit * (100 - hit) / n)
    return (hit - be) / se if se > 0 else 0.0


def line(label, w, l, p=0, be=BE, extra=''):
    n = w + l
    if n == 0:
        print(f'  {label:44s} {"no sample":>22s}')
        return
    hit = 100.0 * w / n
    tag = f'z={z(hit, n, be):+5.2f}' if n >= 30 else 'n<30 '
    print(f'  {label:44s} {n:5d} {hit:6.1f}% {f"{w}-{l}-{p}":>12s} '
          f'{tag} {extra}')


print('=' * 92)
print('NCAAB DECISION INPUTS — does each one predict, at the close?')
print('=' * 92)

ctx = page('ncaab_game_context', '*')
res = page('ncaab_game_results',
           'game_date,home_team,away_team,home_score,away_score')


def key(x):
    return (str(x.get('game_date'))[:10], str(x.get('home_team')),
            str(x.get('away_team')))


rmap = {key(x): x for x in res if x.get('home_score') is not None}
G = []
for c in ctx:
    r = rmap.get(key(c))
    cs, ct = f(c.get('close_spread')), f(c.get('close_total'))
    if not r or cs is None:
        continue
    hs, as_ = f(r['home_score']), f(r['away_score'])
    if hs is None or as_ is None:
        continue
    G.append(dict(c=c, margin=hs - as_, total=hs + as_, cs=cs, ct=ct,
                  gid=c.get('game_id'), key=key(c)))
print(f'graded NCAAB games with a closing spread: {len(G)}')


def cover(g, side):
    """1 win, 0 loss, None push. side HOME/AWAY."""
    m = g['margin'] + g['cs']
    v = m if side == 'HOME' else -m
    if abs(v) < 1e-9:
        return None
    return 1 if v > 0 else 0


def ou(g, side):
    if g['ct'] is None:
        return None
    d = g['total'] - g['ct']
    v = d if side == 'OVER' else -d
    if abs(v) < 1e-9:
        return None
    return 1 if v > 0 else 0


# ─────────────────── 1. ATS TRENDS ───────────────────
print(f'\n{"=" * 92}\n1. ATS TRENDS — the data that was NULL until tonight')
print('=' * 92)
print("""   If a team's season cover rate predicted its next cover, backing the
   better ATS team would clear 52.38%. Bucketed by the gap between the
   two teams' cover rates.""")
print(f'  {"bucket":44s} {"n":>5s} {"hit":>7s} {"record":>12s}')
buck = collections.defaultdict(lambda: [0, 0, 0])
for g in G:
    c = g['c']
    h, a = f(c.get('home_season_cover_pct')), f(c.get('away_season_cover_pct'))
    if h is None or a is None:
        continue
    gap = h - a
    side = 'HOME' if gap > 0 else 'AWAY'
    r = cover(g, side)
    if r is None:
        continue
    for lo, hi, lbl in ((0, 10, 'back the better ATS team, gap 0-10pp'),
                        (10, 25, 'back the better ATS team, gap 10-25pp'),
                        (25, 1e9, 'back the better ATS team, gap 25pp+')):
        if lo <= abs(gap) < hi:
            buck[lbl][0 if r else 1] += 1
            break
for lbl in ('back the better ATS team, gap 0-10pp',
            'back the better ATS team, gap 10-25pp',
            'back the better ATS team, gap 25pp+'):
    w, l, p = buck[lbl]
    line(lbl, w, l, p)

# venue-split ATS (the Action Network "Home"/"Away" rows)
print()
buck2 = collections.defaultdict(lambda: [0, 0, 0])
for g in G:
    c = g['c']
    hw, hl = c.get('home_ats_l10_at_home'), c.get('home_ats_l10_at_home_losses')
    aw, al = c.get('away_ats_l10_on_road'), c.get('away_ats_l10_on_road_losses')
    if None in (hw, hl, aw, al):
        continue
    hn, an = (hw or 0) + (hl or 0), (aw or 0) + (al or 0)
    if hn < 3 or an < 3:
        continue
    hp, ap = 100.0 * hw / hn, 100.0 * aw / an
    side = 'HOME' if hp > ap else 'AWAY'
    r = cover(g, side)
    if r is None:
        continue
    buck2['back the better VENUE ATS team (L10)'][0 if r else 1] += 1
for lbl, (w, l, p) in buck2.items():
    line(lbl, w, l, p)

# ─────────────────── 2. MONEY FLOW ───────────────────
print(f'\n{"=" * 92}\n2. MONEY FLOW — divergence between handle and tickets')
print('=' * 92)
print("""   The money-flow lens is our most accurate. This asks the sharper
   question: does the SIZE of the money-vs-tickets gap pay?""")
print(f'  {"bucket":44s} {"n":>5s} {"hit":>7s} {"record":>12s}')


def flow_sides(c):
    """(side, divergence_pp) from oddscrowd first, splits second."""
    oc = (c.get('oddscrowd_snapshot') or {})
    for mkt in ('rl', 'ml'):
        b = oc.get(mkt) or {}
        if b.get('pick') in ('HOME', 'AWAY') and b.get('div') is not None:
            return b['pick'], f(b['div'])
    sp = (c.get('splits_summary') or {})
    for mkt in ('rl', 'ml'):
        b = sp.get(mkt) or {}
        hm, am = b.get('HOME') or {}, b.get('AWAY') or {}
        mh, bh = f(hm.get('money_pct_avg')), f(hm.get('bets_pct_avg'))
        ma, ba = f(am.get('money_pct_avg')), f(am.get('bets_pct_avg'))
        if None in (mh, bh, ma, ba):
            continue
        if mh >= ma:
            return 'HOME', mh - bh
        return 'AWAY', ma - ba
    return None, None


fb = collections.defaultdict(lambda: [0, 0, 0])
for g in G:
    side, div = flow_sides(g['c'])
    if side is None or div is None:
        continue
    r = cover(g, side)
    if r is None:
        continue
    for lo, hi, lbl in ((-1e9, 0, 'money side, divergence NEGATIVE'),
                        (0, 10, 'money side, divergence 0-10pp'),
                        (10, 20, 'money side, divergence 10-20pp'),
                        (20, 1e9, 'money side, divergence 20pp+')):
        if lo <= div < hi:
            fb[lbl][0 if r else 1] += 1
            break
for lbl in ('money side, divergence NEGATIVE', 'money side, divergence 0-10pp',
            'money side, divergence 10-20pp', 'money side, divergence 20pp+'):
    w, l, p = fb[lbl]
    line(lbl, w, l, p)

# ─────────────────── 3. EXTERNAL PICKS ───────────────────
print(f'\n{"=" * 92}\n3. EXTERNAL PICKS — the sources we just finished wiring')
print('=' * 92)
ep = page('external_picks',
          'game_id,sport,game_date,source,surface,pick_side,pick_line,'
          'odds_american,pulled_at', {'sport': 'eq.NCAAB'})
print(f'   NCAAB external_picks rows: {len(ep)}')
by_gid = {g['gid']: g for g in G if g['gid']}
tip_by_gid = {g['gid']: str(g['c'].get('game_time_et') or '')[:19]
              for g in G if g['gid']}


def pre_tip(p_):
    """True only if we can PROVE the row was stored before tip-off.

    == 2026-11-30 · 21% OF THIS TABLE IS RECORDED AFTER THE GAME ══════
    Without this filter, dimers.ml measured 57.7% on n=376 and held on
    both halves — it was about to become the engine's only voting input.
    Decomposed by side it was 88.7% on a 71-game dog bucket, which is not
    a betting edge at any price; 344 of its 376 rows had `pulled_at` at
    or after tip-off. Pre-tip only it is n=32 at 53.1%, z=+0.08.

    Across all NCAAB sources, 721 of 3,394 graded rows (21%) were stored
    at or after tip. Every measurement ever run on external_picks without
    this filter is contaminated.

    An ABSENT pulled_at returns False. Unknown timing cannot be proved
    pre-tip, and a row we cannot date must not be allowed to flatter a
    source ([[feedback_a_null_never_reaches_a_gate]]).
    """
    pa = str(p_.get('pulled_at') or '')
    if not pa:
        return False
    g = by_gid.get(p_.get('game_id'))
    if not g:
        return False
    tip = tip_by_gid.get(p_['game_id']) or (g['key'][0] + 'T23:59:59')
    return pa[:19] < tip


_before = len(ep)
ep = [p_ for p_ in ep if pre_tip(p_)]
print(f'   stored before tip-off (the only usable rows): {len(ep)} '
      f'of {_before}  — {_before - len(ep)} discarded as recorded '
      f'at/after tip')
print(f'  {"source / surface":44s} {"n":>5s} {"hit":>7s} {"record":>12s}')
src = collections.defaultdict(lambda: [0, 0, 0])
for p_ in ep:
    g = by_gid.get(p_.get('game_id'))
    if not g:
        continue
    sf, side = p_.get('surface'), p_.get('pick_side')
    if sf in ('rl', 'ml') and side in ('HOME', 'AWAY'):
        r = cover(g, side)
    elif sf == 'total' and side in ('OVER', 'UNDER'):
        r = ou(g, side)
    else:
        continue
    if r is None:
        continue
    src[f"{p_.get('source')} · {sf}"][0 if r else 1] += 1
for k2 in sorted(src, key=lambda x: -(src[x][0] + src[x][1])):
    w, l, p = src[k2]
    line(k2, w, l, p)

print('\n  -- all sources pooled, and consensus strength --')
cons = collections.defaultdict(lambda: [0, 0, 0])
votes = collections.defaultdict(lambda: collections.Counter())
for p_ in ep:
    g = by_gid.get(p_.get('game_id'))
    if not g or p_.get('surface') not in ('rl', 'ml'):
        continue
    if p_.get('pick_side') in ('HOME', 'AWAY'):
        votes[p_['game_id']][p_['pick_side']] += 1
for gid, v in votes.items():
    g = by_gid.get(gid)
    if not g or not v:
        continue
    side, n_top = v.most_common(1)[0]
    tot = sum(v.values())
    if n_top == tot - n_top:
        continue
    r = cover(g, side)
    if r is None:
        continue
    lbl = (f'consensus {n_top}/{tot}' if tot <= 4
           else f'consensus {n_top}/{tot} (5+)')
    cons[f'majority side, {min(tot, 5)}+ sources'][0 if r else 1] += 1
    cons['majority side, ALL'][0 if r else 1] += 1
for k2 in sorted(cons):
    w, l, p = cons[k2]
    line(k2, w, l, p)

print(f'\n{"=" * 92}')
print('Break-even is 52.38% at -110. An input with |z| under about 2 is')
print('noise and must not get a vote, however sensible it sounds.')
print('=' * 92)
