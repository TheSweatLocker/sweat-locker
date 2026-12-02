# -*- coding: utf-8 -*-
"""Compute NCAAB strength of schedule and strength of record from scratch,
then check the stored numbers against it.

THE ALGORITHM (Simple Rating System, solved iteratively) is exactly the one
Andy described: who you played, by how much you beat them, how good they are,
and whether you won.

    rating[t] = mean_over_games( own_margin - home_edge_adjustment
                                 + rating[opponent] )

Iterate to convergence, then centre on zero. A win over a +20 team by 1 point
is worth more than a 30-point win over a -15 team, and the ratings of your
opponents are themselves solved from their schedules. Neutral-site games take
no venue adjustment, true road games take it with the sign flipped.

    SOS[t] = mean rating of the opponents t has actually played
    SOR[t] = how good the RECORD is: the rating an average team would need to
             have produced t's actual win/loss results against t's actual
             schedule at t's actual venues. Computed by finding the rating r
             that makes the expected wins equal the actual wins.

Fabricated rows are excluded. Exhibition opponents with no rating of their own
are handled explicitly rather than dropped silently, because dropping them
would flatter a team that beat up on non-D-I schools.
"""
import collections
import io
import json
import math
import sys

import db

sys.stdout.reconfigure(encoding='utf-8')
SEASON = '2026-27'
HOME_EDGE = 2.5          # the venue term already fitted in this repo
SD_MARGIN = 11.0         # NCAAB margin sd, for turning a rating gap into P(win)

try:
    FAB = set(json.loads(io.open('delete_set.json', encoding='utf-8').read()))
except Exception:
    FAB = set()

res = db.page('ncaab_game_results',
              'game_id,game_date,home_team,away_team,home_score,away_score,'
              'neutral_site,season', order='game_id')
g = [r for r in res if str(r['season']) == SEASON
     and r['home_score'] is not None and r['away_score'] is not None
     and r['game_id'] not in FAB]
print(f'games used: {len(g)}  (excluded {len(FAB)} fabricated)')

DI = {x['team'] for x in db.page('ncaab_team_stats', 'team,season', order='team')
      if str(x.get('season')) == SEASON}
print(f'D-I teams: {len(DI)}')

# ---- build the game list per team, with venue sign ----
games = collections.defaultdict(list)
for r in g:
    neu = r['neutral_site'] is True
    hm = r['home_score'] - r['away_score']
    # (opponent, own margin, venue adj to SUBTRACT from own margin)
    games[r['home_team']].append((r['away_team'], hm, 0.0 if neu else HOME_EDGE))
    games[r['away_team']].append((r['home_team'], -hm, 0.0 if neu else -HOME_EDGE))

teams = sorted(games)
print(f'teams appearing in results: {len(teams)}  '
      f'(of which non-D-I: {len([t for t in teams if t not in DI])})')

# ---- solve SRS iteratively ----
rating = {t: 0.0 for t in teams}
for it in range(300):
    new = {}
    for t in teams:
        tot = 0.0
        for opp, margin, adj in games[t]:
            tot += (margin - adj) + rating.get(opp, 0.0)
        new[t] = tot / len(games[t])
    # centre on the D-I mean so the scale is comparable to adj_em
    c = sum(new[t] for t in new if t in DI) / max(1, len([t for t in new if t in DI]))
    new = {t: v - c for t, v in new.items()}
    delta = max(abs(new[t] - rating[t]) for t in teams)
    rating = new
    if delta < 1e-9:
        break
print(f'SRS converged in {it+1} iterations, max delta {delta:.2e}')

# ---- SOS = mean opponent rating ----
sos = {t: sum(rating.get(o, 0.0) for o, _, _ in games[t]) / len(games[t])
       for t in teams}

# ---- SOR = the rating that reproduces this team's actual wins ----
def p_win(r_self, r_opp, adj):
    return 0.5 * (1.0 + math.erf(((r_self - r_opp) + adj) / (SD_MARGIN * math.sqrt(2))))

# SOR as WINS ABOVE AN AVERAGE TEAM on this exact schedule. The first
# version solved for the rating that reproduces the actual wins, which
# SATURATES: an undefeated team's expected wins can never reach its actual
# wins, so the binary search ran to its +60 ceiling and ten unbeaten teams
# tied at exactly 60.00 -- unrankable, and the tell was the repeated bound.
# Wins-above-average is well defined for a perfect record, never saturates,
# and is directly readable: +2.4 means two and a half more wins than an
# average D-I team would have managed against these opponents at these venues.
sor = {}
sor_exp = {}
for t in teams:
    actual = sum(1 for _, m, _ in games[t] if m > 0)
    exp = sum(p_win(0.0, rating.get(o, 0.0), adj) for o, _, adj in games[t])
    sor_exp[t] = round(exp, 2)
    sor[t] = round(actual - exp, 3)

# ---- rank (1 = best), D-I only ----
di_t = [t for t in teams if t in DI]
sos_rank = {t: i + 1 for i, t in enumerate(sorted(di_t, key=lambda x: -sos[x]))}
sor_rank = {t: i + 1 for i, t in enumerate(sorted(di_t, key=lambda x: -sor[x]))}

print('\n=== TOP 10 BY OUR SOR (strength of record) ===')
for t in sorted(di_t, key=lambda x: -sor[x])[:10]:
    w = sum(1 for _, m, _ in games[t] if m > 0)
    l = len(games[t]) - w
    print(f'  {t[:24]:24s} SOR {sor[t]:+6.2f} wins above avg '
          f'(exp {sor_exp[t]:4.1f})  SOS {sos[t]:+6.2f}  record {w}-{l}  '
          f'SRS {rating[t]:+6.2f}')
print('\n=== TOP 10 BY OUR SOS (hardest schedule) ===')
for t in sorted(di_t, key=lambda x: -sos[x])[:10]:
    w = sum(1 for _, m, _ in games[t] if m > 0)
    print(f'  {t[:24]:24s} SOS {sos[t]:+6.2f}  games {len(games[t])}  wins {w}')
print('\n=== BOTTOM 5 BY SOS (easiest schedule) ===')
for t in sorted(di_t, key=lambda x: sos[x])[:5]:
    print(f'  {t[:24]:24s} SOS {sos[t]:+6.2f}  games {len(games[t])}')

# ---- validate against KenPom adj_em and the STORED sor ----
st = {x['team']: x for x in db.page('ncaab_team_stats', 'team,adj_em,sos,season',
                                    order='team') if str(x.get('season')) == SEASON}
pairs = [(rating[t], st[t]['adj_em']) for t in di_t
         if t in st and st[t].get('adj_em') is not None]
def corr(xy):
    n = len(xy)
    mx = sum(a for a, _ in xy) / n; my = sum(b for _, b in xy) / n
    sx = math.sqrt(sum((a-mx)**2 for a, _ in xy)); sy = math.sqrt(sum((b-my)**2 for _, b in xy))
    return sum((a-mx)*(b-my) for a, b in xy) / (sx*sy) if sx and sy else None
print(f'\n=== VALIDATION ===')
print(f'  corr(our SRS, KenPom adj_em)      {corr(pairs):+.4f}   n={len(pairs)}')
sp = [(sos[t], st[t]['sos']) for t in di_t
      if t in st and st[t].get('sos') is not None]
print(f'  corr(our SOS, KenPom sos)         {corr(sp):+.4f}   n={len(sp)}')
print('     (both should be STRONGLY POSITIVE. A negative number means an')
print('      inverted sign somewhere and the board must not ship.)')

ctx = db.page('ncaab_game_context','game_id,home_team,away_team,home_sor,'
              'away_sor,home_sos,away_sos', order='game_id',
              game_date='eq.2026-12-02')
stored = [(rating.get(c['home_team']), c['home_sor']) for c in ctx
          if c.get('home_sor') is not None and c['home_team'] in rating]
if stored:
    print(f'  corr(our SRS, STORED home_sor)    {corr(stored):+.4f}   n={len(stored)}')
ss = [(sos.get(c['home_team']), c['home_sos']) for c in ctx
      if c.get('home_sos') is not None and c['home_team'] in sos]
if ss:
    print(f'  corr(our SOS, STORED home_sos)    {corr(ss):+.4f}   n={len(ss)}')

io.open('srs.json','w',encoding='utf-8').write(json.dumps({
    'srs': rating, 'sos': sos, 'sor': sor, 'sor_exp_wins': sor_exp,
    'sos_rank': sos_rank, 'sor_rank': sor_rank,
    'record': {t: [sum(1 for _, m, _ in games[t] if m > 0),
                   sum(1 for _, m, _ in games[t] if m <= 0)] for t in teams},
}))
print('\nwrote srs.json')
