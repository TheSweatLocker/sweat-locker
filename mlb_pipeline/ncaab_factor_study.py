# -*- coding: utf-8 -*-
"""Yesterday's story: SOS/SOR gaps, situational ATS records, money flow,
shooting edges and pace edges -- against COVER, not against the winner.

THE RULE THIS FILE IS BUILT AROUND, learned the hard way last night:
diff a column's OWN write stamp against game_date before backtesting it.
`team_form_enriched_at` is +1 DAY after the game on 1,226 of 1,418 rows,
so the stored efg/tempo/record/ATS columns were written AFTER the game they
sit on. Everything derivable from final scores is therefore rebuilt
walk-forward here (ratings, SOS, SOR, win and ATS records, situational ATS);
the two that cannot be (shooting, pace) are measured and LABELLED, with a
lag-0 control alongside.

Money flow is taken from public_splits_archive, filtered to the last capture
strictly BEFORE tip. game_time_et stores UTC, so captured_at is compared RAW.
"""
import collections
import datetime
import io
import json
import math
import sys

import db

sys.stdout.reconfigure(encoding='utf-8')
SEASON = '2026-27'
HOME_EDGE = 2.5
NIGHT = '2026-12-02'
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

ctx = db.page('ncaab_game_context', '*', order='game_id')
CTX = {(c['game_date'], c['home_team'], c['away_team']): c for c in ctx}
CTXID = {}
for c in ctx:
    CTXID[(c['game_date'], c['home_team'], c['away_team'])] = c.get('game_id')

# ---------- walk-forward ratings ----------
def solve_srs(games):
    gl = collections.defaultdict(list)
    for r in games:
        neu = r['neutral_site'] is True
        hm = r['home_score'] - r['away_score']
        gl[r['home_team']].append((r['away_team'], hm, 0.0 if neu else HOME_EDGE))
        gl[r['away_team']].append((r['home_team'], -hm, 0.0 if neu else -HOME_EDGE))
    if not gl:
        return {}
    rating = {t: 0.0 for t in gl}
    for _ in range(120):
        new = {t: sum((m - adj) + rating.get(o, 0.0) for o, m, adj in gs) / len(gs)
               for t, gs in gl.items()}
        c = sum(new.values()) / len(new)
        new = {t: v - c for t, v in new.items()}
        done = max(abs(new[t] - rating[t]) for t in new) < 1e-7
        rating = new
        if done:
            break
    return rating


dates = sorted({r['game_date'] for r in played})
SRS, SOS, SOR, WREC = {}, {}, {}, {}
for d in dates:
    before = [r for r in played if r['game_date'] < d]
    rt = solve_srs(before)
    SRS[d] = rt
    opp = collections.defaultdict(list)
    w = collections.Counter(); l = collections.Counter()
    expw = collections.Counter()
    for r in before:
        neu = r['neutral_site'] is True
        hadj = 0.0 if neu else HOME_EDGE
        for team, other, adj in ((r['home_team'], r['away_team'], hadj),
                                 (r['away_team'], r['home_team'], -hadj)):
            opp[team].append(other)
            # expected win prob vs that opponent, at that venue, by SRS margin
            mg = rt.get(team, 0.0) - rt.get(other, 0.0) + adj
            expw[team] += 1.0 / (1.0 + math.exp(-mg / 6.5))
        if r['home_score'] > r['away_score']:
            w[r['home_team']] += 1; l[r['away_team']] += 1
        else:
            w[r['away_team']] += 1; l[r['home_team']] += 1
    SOS[d] = {t: sum(rt.get(o, 0.0) for o in os_) / len(os_)
              for t, os_ in opp.items() if os_}
    # SOR: wins ABOVE what this schedule should have yielded
    SOR[d] = {t: (w[t] - expw[t]) for t in opp}
    WREC[d] = (w, l)
print(f'settled {len(played)} games; walk-forward ratings for {len(dates)} dates')

# ---------- walk-forward ATS records (season + situational) ----------
# a prior game only counts once its own closing spread is known
ats_ev = collections.defaultdict(list)   # team -> [(date, covered, is_home)]
for r in played:
    c = CTX.get((r['game_date'], r['home_team'], r['away_team']))
    if not c or c.get('close_spread') is None:
        continue
    cm = (r['home_score'] - r['away_score']) + float(c['close_spread'])
    if abs(cm) < 1e-9:
        continue
    ats_ev[r['home_team']].append((r['game_date'], 1 if cm > 0 else 0, True))
    ats_ev[r['away_team']].append((r['game_date'], 1 if cm < 0 else 0, False))
for t in ats_ev:
    ats_ev[t].sort()


def ats_before(team, d, venue=None):
    """(covers, games) strictly before d. venue True=home only, False=away only."""
    cv = n = 0
    for gd, cov, ih in ats_ev.get(team, ()):
        if gd >= d:
            break
        if venue is not None and ih is not venue:
            continue
        cv += cov; n += 1
    return cv, n


# ---------- pre-tip money flow ----------
spl = db.page('public_splits_archive',
              'id,sport,game_id,market,pick_side,oc_money_pct,oc_bets_pct,captured_at',
              order='id', sport='eq.NCAAB')
print(f'splits captures (NCAAB): {len(spl)}')
TIP = {}
for c in ctx:
    if c.get('game_id') and c.get('game_time_et'):
        TIP[c['game_id']] = str(c['game_time_et'])
pre = {}
post_only = 0
for s in spl:
    if s['market'] != 'rl' or s.get('oc_money_pct') is None or not s.get('pick_side'):
        continue
    tip = TIP.get(s['game_id'])
    if not tip:
        continue
    # game_time_et STORES UTC -- compare captured_at RAW, no conversion
    if str(s['captured_at']) >= tip:
        post_only += 1
        continue
    k = s['game_id']
    if k not in pre or str(s['captured_at']) > str(pre[k]['captured_at']):
        pre[k] = s
print(f'  pre-tip rl captures kept: {len(pre)} games   post-tip captures discarded: {post_only}')

# ---------- assemble ----------
G = []
skip = collections.Counter()
for r in played:
    key = (r['game_date'], r['home_team'], r['away_team'])
    c = CTX.get(key)
    if not c:
        skip['no context'] += 1; continue
    cs = c.get('close_spread')
    if cs is None:
        skip['no closing spread'] += 1; continue
    cs = float(cs)
    d, h, a = r['game_date'], r['home_team'], r['away_team']
    margin = r['home_score'] - r['away_score']
    cm = margin + cs
    if abs(cm) < 1e-9:
        skip['push'] += 1; continue
    rt, ss, sr = SRS.get(d, {}), SOS.get(d, {}), SOR.get(d, {})
    if ss.get(h) is None or ss.get(a) is None:
        skip['no walk-forward SOS (season opener)'] += 1; continue
    w, l = WREC.get(d, (collections.Counter(), collections.Counter()))

    def num(k):
        v = c.get(k)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    hc, hn = ats_before(h, d)
    ac, an = ats_before(a, d)
    hcv, hnv = ats_before(h, d, venue=True)
    acv, anv = ats_before(a, d, venue=False)
    gp_h, gp_l = w[h] + l[h], w[a] + l[a]

    heo, aed, aeo, hed = num('home_efg_o'), num('away_efg_d'), num('away_efg_o'), num('home_efg_d')
    efg = ((heo - aed) - (aeo - hed)) if None not in (heo, aed, aeo, hed) else None
    ht, at_ = num('home_tempo'), num('away_tempo')
    gid = c.get('game_id')
    fl = pre.get(gid)
    flow = None
    if fl:
        m = float(fl['oc_money_pct'])
        flow = (m - 50.0) if str(fl['pick_side']).upper() == 'HOME' else -(m - 50.0)
    divg = None
    if fl and fl.get('oc_bets_pct') is not None:
        dv = float(fl['oc_money_pct']) - float(fl['oc_bets_pct'])
        divg = dv if str(fl['pick_side']).upper() == 'HOME' else -dv

    G.append({
        'date': d, 'home': h, 'away': a, 'cs': cs, 'margin': margin,
        'home_covered': 1 if cm > 0 else 0, 'cover_margin': round(cm, 2),
        'sos_gap': ss[h] - ss[a],
        'sor_gap': (sr.get(h, 0.0) - sr.get(a, 0.0)),
        'srs_gap': (rt.get(h, 0.0) - rt.get(a, 0.0)),
        'win_gap': ((w[h] / gp_h) if gp_h else None,
                    (w[a] / gp_a) if (gp_a := gp_l) else None),
        'ats_h': (hc, hn), 'ats_a': (ac, an),
        'ats_h_home': (hcv, hnv), 'ats_a_road': (acv, anv),
        'efg_gap': efg,
        'tempo_gap': (ht - at_) if None not in (ht, at_) else None,
        'flow_home': flow, 'div_home': divg,
        'form_lag': c.get('team_form_enriched_at'),
    })
print(f'usable rows: {len(G)}   skipped: {dict(skip)}')
io.open('story_rows.json', 'w', encoding='utf-8').write(json.dumps(G))
print('wrote story_rows.json')
n1 = [g for g in G if g['date'] == NIGHT]
print(f'{NIGHT} rows: {len(n1)}')
