# -*- coding: utf-8 -*-
"""Grade 2026-12-02 NCAAB. Nothing is graded unless a FINAL score exists --
a null score coalesced to 0 already faked one grading pass tonight, so both
scores must be non-null or the game is reported UNGRADED, never a loss.

Prices come from the stored closing numbers. A flat -110 assumption has
inverted a record in this repo before, so ROI is only reported where the
real price is stored, with n beside it.
"""
import collections, io, json, re, sys
import db  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8')
SLATE = '2026-12-02'
B = {g['game_id']: g for g in json.loads(io.open('board.json', encoding='utf-8').read())['games']}

res = db.page('ncaab_game_results',
              'game_id,home_team,away_team,home_score,away_score,neutral_site',
              order='game_id', game_date=f'eq.{SLATE}')
# ncaab_game_context keys on an md5 hash and ncaab_game_results keys on a
# composed 'ncaab_<date>_<away>_<home>' string -- TWO KEY SPACES. Joining on
# game_id silently matched ZERO of 57 finals on the first pass. Join on the
# resolved team-name pair instead, and shout about any board game that finds
# no result row, so a miss cannot read as "not final".
def nm(s):
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


R = {r['game_id']: r for r in res}
_by_pair = {(nm(r['away_team']), nm(r['home_team'])): r for r in res}
final, unmatched = {}, []
for _gid, _g in B.items():
    _r = _by_pair.get((nm(_g['away']), nm(_g['home'])))
    if _r is None:
        unmatched.append(f"{_g['away']} @ {_g['home']}")
    elif _r['home_score'] is not None and _r['away_score'] is not None:
        final[_gid] = _r
_fin = [r for r in res
        if r['home_score'] is not None and r['away_score'] is not None]
print(f'slate {SLATE}: {len(R)} result rows, {len(_fin)} FINAL, '
      f'{len(R)-len(_fin)} still in progress')
print(f'board games {len(B)}; matched to a result row {len(B)-len(unmatched)}; '
      f'of those FINAL {len(final)}')
if unmatched:
    print(f'  !! {len(unmatched)} board game(s) matched NO result row: '
          + '; '.join(unmatched))
print()


def roi(odds):
    o = float(odds)
    return (o / 100.0) if o > 0 else (100.0 / abs(o))


def grade_side(g, r, side):
    """side 'H'/'A'. Returns 'W'/'L'/'P' against close_spread, or None."""
    cs = g.get('close_spread')
    if cs is None:
        return None
    margin = r['home_score'] - r['away_score']
    cm = margin + float(cs)          # >0 home covered
    if abs(cm) < 1e-9:
        return 'P'
    hw = cm > 0
    return ('W' if hw else 'L') if side == 'H' else ('L' if hw else 'W')


def grade_total(g, r, ou):
    ct = g.get('close_total')
    if ct is None:
        return None
    t = r['home_score'] + r['away_score']
    if abs(t - float(ct)) < 1e-9:
        return 'P'
    over = t > float(ct)
    return ('W' if over else 'L') if ou == 'O' else ('L' if over else 'W')


def grade_ml(g, r, side):
    hw = r['home_score'] > r['away_score']
    return ('W' if hw else 'L') if side == 'H' else ('L' if hw else 'W')


def tally(rows, label):
    """rows = list of (result, price_or_None)"""
    w = sum(1 for x, _ in rows if x == 'W')
    l = sum(1 for x, _ in rows if x == 'L')
    p = sum(1 for x, _ in rows if x == 'P')
    dec = w + l
    pct = f'{100.0*w/dec:.1f}%' if dec else 'n/a'
    priced = [(x, pr) for x, pr in rows if pr is not None and x in ('W', 'L')]
    if priced:
        u = sum(roi(pr) if x == 'W' else -1.0 for x, pr in priced)
        rr = f'  |  {u:+.2f}u on {len(priced)} priced = {100.0*u/len(priced):+.2f}% ROI'
    else:
        rr = '  |  no stored prices, ROI not computable'
    print(f'{label:34s} {w}-{l}' + (f'-{p}' if p else '') + f'  {pct:>6s} (n={dec}){rr}')
    return w, l, dec


print('=' * 84)
print('1. THE ENGINE\'S SHIPPED PICKS -- what the pipeline actually published')
print('=' * 84)
by_tier = collections.defaultdict(list)
ungraded = []
for gid, g in B.items():
    pk = g.get('pick') or {}
    lbl, tier = pk.get('label'), pk.get('tier')
    if not lbl or not tier:
        continue
    r = final.get(gid)
    if r is None:
        ungraded.append((tier, lbl, f"{g['away']} @ {g['home']}"))
        continue
    # decode the label: it names the team and the number
    side = None
    if g['home'].lower() in lbl.lower():
        side = 'H'
    elif g['away'].lower() in lbl.lower():
        side = 'A'
    # A LABEL NAMES ITS MARKET. Grading 'Charlotte ML' as a spread cover at the
    # spread price is the documented 'flat price inverts a moneyline record'
    # bug wearing a different hat: it reported COVERAGE at +18.84% ROI when the
    # bets were heavy favourites priced at -1000 and worse.
    low = lbl.lower()
    if 'over' in low or 'under' in low:
        mkt = 'total'
    elif ' ml' in low or low.endswith('ml') or 'moneyline' in low:
        mkt = 'ml'
    else:
        mkt = 'spread'
    if mkt == 'total':
        out = grade_total(g, r, 'O' if 'over' in low else 'U')
        price = g.get('tot_over_px') if 'over' in low else g.get('tot_under_px')
    elif mkt == 'ml' and side:
        out = grade_ml(g, r, side)
        price = g.get('home_ml') if side == 'H' else g.get('away_ml')
    elif side:
        out = grade_side(g, r, side)
        price = g.get('sp_home_px') if side == 'H' else g.get('sp_away_px')
    else:
        out, price = None, None
    if out:
        by_tier[tier].append((out, price, lbl, f"{g['away']} @ {g['home']}", mkt))

for tier in ('PRIME', 'STRONG', 'LEAN', 'COVERAGE'):
    rows = by_tier.get(tier, [])
    if rows:
        tally([(o, p) for o, p, _, _, _ in rows], f'  {tier}')
allrows = [x for t in by_tier.values() for x in t]
if allrows:
    tally([(o, p) for o, p, _, _, _ in allrows], '  ALL SHIPPED PICKS')
    print()
    for mk in ('ml', 'total', 'spread'):
        sel = [(o, p) for o, p, _, _, m in allrows if m == mk]
        if sel:
            tally(sel, f'  by market: {mk}')
        unp = [1 for o, p, _, _, m in allrows if m == mk and p is None]
        if unp:
            print(f'       ({len(unp)} of these carry NO stored price '
                  f'and are excluded from the ROI)')
print()
for tier in ('PRIME', 'STRONG', 'LEAN', 'COVERAGE'):
    for o, p, lbl, mt, mk in by_tier.get(tier, []):
        print(f'   {o}  {tier:9s} {lbl:34s} {str(p):>7s}  {mt}')
if ungraded:
    print(f'\n   UNGRADED (game not final): {len(ungraded)}')
    for t, l, m in ungraded:
        print(f'      -- {t:9s} {l:42s} {m}')

print()
print('=' * 84)
print('2. THE BOARD\'S EDGE SIGN -- back whichever side our number likes')
print('=' * 84)
rows = []
for gid, g in B.items():
    r = final.get(gid)
    eh = g.get('edge_home')
    if r is None or eh is None or g.get('close_spread') is None:
        continue
    side = 'H' if float(eh) > 0 else 'A'
    out = grade_side(g, r, side)
    price = g.get('sp_home_px') if side == 'H' else g.get('sp_away_px')
    if out:
        rows.append((out, price, abs(float(eh))))
tally([(o, p) for o, p, _ in rows], '  every game, model side')
for lo, hi in ((0, 2), (2, 4), (4, 7), (7, 999)):
    sel = [(o, p) for o, p, e in rows if lo <= e < hi]
    if sel:
        tally(sel, f'     edge {lo}-{hi} pts')

trows = []
for gid, g in B.items():
    r = final.get(gid)
    te = g.get('total_edge')
    if r is None or te is None or g.get('close_total') is None:
        continue
    ou = 'O' if float(te) > 0 else 'U'
    out = grade_total(g, r, ou)
    price = g.get('tot_over_px') if ou == 'O' else g.get('tot_under_px')
    if out:
        trows.append((out, price))
tally(trows, '  every game, model total side')

print()
print('=' * 84)
print('3. ANDY\'S 19-LEG PARLAY')
print('=' * 84)
P = json.loads(io.open('parlay.json', encoding='utf-8').read())
legs = []
for L in P:
    if L.get('status') == 'NO ROW':
        print(f"   ??  {L['team']:20s} not on our board, cannot grade")
        continue
    g = B.get(L['gid'])
    r = final.get(L['gid'])
    if r is None:
        legs.append((None, L))
        print(f"   --  {L['team']:20s} {str(L.get('line')):>6s}  UNGRADED, game not final "
              f"({L['away']} @ {L['home']})")
        continue
    if L['mkt'] == 'spread':
        out = grade_side(g, r, L['side'])
    elif L['mkt'] == 'total':
        out = grade_total(g, r, 'O')
    else:
        out = grade_ml(g, r, L['side'])
    legs.append((out, L))
    sc = f"{r['away_score']}-{r['home_score']}"
    print(f"   {out}   {L['team']:20s} {str(L.get('line')):>6s} @ {L['price']:+5d}   "
          f"{L['away']} {r['away_score']} @ {L['home']} {r['home_score']}   "
          f"(our cover margin was {L.get('our_cover_margin')})")
gl = [o for o, _ in legs if o in ('W', 'L')]
w = gl.count('W')
print(f'\n   graded legs {w}-{gl.count("L")} of {len(gl)}; '
      f'{sum(1 for o, _ in legs if o is None)} still in progress')
dead = gl.count('L')
print(f'   the 19-leg ticket is {"DEAD" if dead else "still alive"}'
      + (f' -- {dead} leg(s) already lost' if dead else ''))

io.open('graded_tonight.json', 'w', encoding='utf-8').write(json.dumps(
    {'final': len(final), 'rows': len(R),
     'parlay': [{'team': L['team'], 'result': o} for o, L in legs]}, default=str))
