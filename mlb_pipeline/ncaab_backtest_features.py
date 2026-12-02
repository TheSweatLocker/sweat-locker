# -*- coding: utf-8 -*-
"""Leak-free feature matrix for the NCAAB ATS/total backtest.

THE RULE THIS FILE IS BUILT AROUND: every feature must be computable before
tip. The stored SOR column is only 21% filled historically and, worse, is a
CURRENT snapshot -- writing today's rating onto a November game would stamp
post-game information onto a pre-game row. So SRS/SOS/SOR are rebuilt
WALK-FORWARD here: for each date, the ratings are solved using only games
that finished strictly before it.

THE TARGET IS THE MARKET, NOT THE WINNER. Our projection correlates 0.975
with the closing line, so a model fitted on raw numbers just relearns the
line. Every candidate feature is therefore measured as a RESIDUAL against
what the line already says.
"""
import collections
import io
import json
import math
import sys

import db

sys.stdout.reconfigure(encoding='utf-8')
SEASON = '2026-27'
HOME_EDGE = 2.5
try:
    FAB = set(json.loads(io.open('delete_set.json', encoding='utf-8').read()))
except Exception:
    FAB = set()

res = db.page('ncaab_game_results',
              'game_id,game_date,home_team,away_team,home_score,away_score,'
              'neutral_site,season', order='game_id')
played = [r for r in res if str(r['season']) == SEASON
          and r['home_score'] is not None and r['away_score'] is not None
          and r['game_id'] not in FAB]
played.sort(key=lambda r: r['game_date'])
print(f'settled games this season (fabricated removed): {len(played)}')


def solve_srs(games_before):
    """SRS from a list of finished games. Returns {team: rating}."""
    gl = collections.defaultdict(list)
    for r in games_before:
        neu = r['neutral_site'] is True
        hm = r['home_score'] - r['away_score']
        gl[r['home_team']].append((r['away_team'], hm, 0.0 if neu else HOME_EDGE))
        gl[r['away_team']].append((r['home_team'], -hm, 0.0 if neu else -HOME_EDGE))
    if not gl:
        return {}
    rating = {t: 0.0 for t in gl}
    for _ in range(120):
        new = {}
        for t, gs in gl.items():
            new[t] = sum((m - adj) + rating.get(o, 0.0) for o, m, adj in gs) / len(gs)
        c = sum(new.values()) / len(new)
        new = {t: v - c for t, v in new.items()}
        if max(abs(new[t] - rating[t]) for t in new) < 1e-7:
            rating = new
            break
        rating = new
    return rating


# walk-forward ratings: one solve per distinct date, using only earlier games
dates = sorted({r['game_date'] for r in played})
asof = {}
sos_asof = {}
rec_asof = {}
for i, d in enumerate(dates):
    before = [r for r in played if r['game_date'] < d]
    rt = solve_srs(before)
    asof[d] = rt
    gl = collections.defaultdict(list)
    w = collections.Counter(); l = collections.Counter()
    for r in before:
        gl[r['home_team']].append(r['away_team'])
        gl[r['away_team']].append(r['home_team'])
        if r['home_score'] > r['away_score']:
            w[r['home_team']] += 1; l[r['away_team']] += 1
        else:
            w[r['away_team']] += 1; l[r['home_team']] += 1
    sos_asof[d] = {t: (sum(rt.get(o, 0.0) for o in opps) / len(opps))
                   for t, opps in gl.items() if opps}
    rec_asof[d] = (w, l)
print(f'walk-forward ratings solved for {len(dates)} dates')

ctx = db.page('ncaab_game_context', '*', order='game_id')
CTX = {}
for c in ctx:
    CTX[(c['game_date'], c['home_team'], c['away_team'])] = c
print(f'context rows: {len(ctx)}')

rows = []
skipped = collections.Counter()
for r in played:
    c = CTX.get((r['game_date'], r['home_team'], r['away_team']))
    if c is None:
        skipped['no context row'] += 1
        continue
    cs = c.get('close_spread')
    if cs is None:
        skipped['no closing spread'] += 1
        continue
    margin = r['home_score'] - r['away_score']
    total = r['home_score'] + r['away_score']
    cover_margin = margin + float(cs)          # >0 home covered
    if abs(cover_margin) < 1e-9:
        skipped['spread push'] += 1
        continue
    rt = asof.get(r['game_date'], {})
    ss = sos_asof.get(r['game_date'], {})
    h, a = r['home_team'], r['away_team']
    neu = r['neutral_site'] is True

    def f(k):
        v = c.get(k)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    mc = c.get('mc_probabilities') or {}
    pn = c.get('panel_prediction') or {}
    mkt_home_margin = -float(cs)

    # --- candidate features, all residual against the line where sensible ---
    feat = {}
    ps = f('projected_spread')
    feat['model_edge'] = (ps - mkt_home_margin) if ps is not None else None
    mcm = mc.get('mc_expected_margin')
    feat['mc_edge'] = (float(mcm) - mkt_home_margin) if mcm is not None else None
    pm = pn.get('panel_projected_margin')
    feat['panel_edge'] = (float(pm) - mkt_home_margin) if pm is not None else None

    # walk-forward SRS residual: what our own results-based rating says the
    # margin should be, minus what the market says
    srs_h, srs_a = rt.get(h), rt.get(a)
    if srs_h is not None and srs_a is not None:
        srs_margin = (srs_h - srs_a) + (0.0 if neu else HOME_EDGE)
        feat['srs_edge'] = srs_margin - mkt_home_margin
    else:
        feat['srs_edge'] = None
    feat['sos_gap'] = ((ss.get(h) - ss.get(a))
                       if ss.get(h) is not None and ss.get(a) is not None else None)

    # the crossed shooting matchup -- the one factor measured as unpriced
    heo, aed = f('home_efg_o'), f('away_efg_d')
    aeo, hed = f('away_efg_o'), f('home_efg_d')
    feat['efg_cross_gap'] = ((heo - aed) - (aeo - hed)
                             if None not in (heo, aed, aeo, hed) else None)
    hto, ato = f('home_to_o'), f('away_to_o')
    feat['to_gap'] = (ato - hto) if None not in (hto, ato) else None
    hor, aor = f('home_or_o'), f('away_or_o')
    feat['or_gap'] = (hor - aor) if None not in (hor, aor) else None
    hfr, afr = f('home_ftr_o'), f('away_ftr_o')
    feat['ftr_gap'] = (hfr - afr) if None not in (hfr, afr) else None

    hr, ar = f('home_days_rest'), f('away_days_rest')
    feat['rest_gap'] = (hr - ar) if None not in (hr, ar) else None
    ht, at = f('home_tempo'), f('away_tempo')
    feat['tempo_gap'] = (ht - at) if None not in (ht, at) else None
    os_ = f('open_spread')
    feat['line_move'] = (float(cs) - os_) if os_ is not None else None
    feat['neutral'] = 1.0 if neu else 0.0
    feat['abs_line'] = abs(float(cs))

    # pre-tip money flow, spread market
    snap = c.get('oddscrowd_snapshot') if isinstance(c.get('oddscrowd_snapshot'), dict) else None
    fm = None
    if snap and isinstance(snap.get('rl'), dict):
        seg = snap['rl']
        if seg.get('money') is not None and seg.get('pick'):
            m = float(seg['money'])
            fm = m if str(seg['pick']).upper() == 'HOME' else -m
            fm = fm - (50.0 if fm > 0 else -50.0)
    feat['flow_home'] = fm

    ct = c.get('close_total')
    pt = f('projected_total')
    rows.append({
        'game_id': r['game_id'], 'date': r['game_date'], 'home': h, 'away': a,
        'close_spread': float(cs), 'margin': margin, 'total': total,
        'close_total': float(ct) if ct is not None else None,
        'proj_total': pt,
        'home_covered': 1 if cover_margin > 0 else 0,
        'cover_margin': round(cover_margin, 2),
        'went_over': (1 if (ct is not None and total > float(ct))
                      else 0 if ct is not None and total < float(ct) else None),
        'f': feat,
    })

print(f'\nusable rows: {len(rows)}   skipped: {dict(skipped)}')
cov = collections.Counter()
for r in rows:
    for k, v in r['f'].items():
        if v is not None:
            cov[k] += 1
print('\nfeature coverage on usable rows:')
for k, v in sorted(cov.items(), key=lambda x: -x[1]):
    print(f'   {k:16s} {v:5d}/{len(rows)}  {100.0*v/len(rows):5.1f}%')
print(f'\nhome covered: {sum(r["home_covered"] for r in rows)}/{len(rows)} = '
      f'{100.0*sum(r["home_covered"] for r in rows)/len(rows):.1f}%')
io.open('features.json', 'w', encoding='utf-8').write(json.dumps(rows))
print('wrote features.json')
