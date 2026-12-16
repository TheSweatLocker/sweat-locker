"""FAIR price for any bought-down ("cheating") NCAAB spread, from the
empirical margin distribution of 11,615 graded D-I games.

== WHY (2026-12-15) ====================================================
ANDY: *"I just want to be able to personally identify high probability
moneylines that cna lead to even money gains. So maybe 3 -300 or cheating
spreads, idk i have foudn this effective in the past."*

Two measurements frame it, and both are in B378:

1. PARLAYING EQUAL-PRICED LEGS CHANGES NOTHING about the bar. Needing
   (p*d)^n > 1 reduces to p > 1/d for any n, so three -300 legs (which pay
   +137) and one -300 leg BOTH require each leg above 75.0%. Combining legs
   compounds edge and variance; it does not create edge.

2. AT POSTED MONEYLINE PRICES, NO FAVOURITE BAND IS PROFITABLE. Measured on
   1,601 graded 2026-27 games carrying a posted favourite ML: -101..-150
   -13.02% ROI, -151..-200 -5.58%, -201..-250 -6.28%, -251..-300 +3.17%
   (n=87, +2.27pp = 0.42 SE, i.e. NOISE), -301..-400 -5.70%, -401..-600
   -18.68%, -601 or worse -1.27%. All favourites together: -6.06% on
   n=1,601. The 83-94% win rates are real and the books charge what they
   are worth.

So the only route not ruled out is the ALT LINE, and we capture no
alt-spread prices anywhere in the pipeline -- that is a data gap, not a
dead end. This table is the yardstick to shop one against: it gives the
no-vig fair price for every (how much the favourite lays) x (margin you
need) pair, so a posted alt line can be judged directly.

NOT A FORECAST OF ANY GAME. These are CLOSE-spread buckets, so they
describe the market's own favourites in aggregate. 2026-27's big
favourites have UNDERPERFORMED this table (-401..-600 went 67.59% against
83.09% required, n=108), so treat the long end as a prior, not a promise.

    python ncaab_alt_line_fair_value.py
"""
import sys, math
sys.path.insert(0,'.')
import build_game_snapshot_page as B

res=B.page('ncaab_game_results',
  [('select','game_id,season,home_team,away_team,home_score,away_score,close_spread')],
  key='game_id')
rows=[]
for season in ('2026-27','2025-26','2024-25'):
    di=B.di_teams(res,season)
    for r in res:
        if str(r.get('season'))!=season: continue
        hs,aws,cs=B.f(r.get('home_score')),B.f(r.get('away_score')),B.f(r.get('close_spread'))
        if hs is None or aws is None or cs is None or abs(cs)<1e-9: continue
        if r.get('home_team') not in di or r.get('away_team') not in di: continue
        m=(hs-aws) if cs<0 else (aws-hs)
        rows.append((abs(cs),m))
def fair(p):
    if p<=0: return '  --'
    if p>=1: return ' -inf'
    d=1.0/p
    return f"{-100*p/(1-p):+.0f}" if p>0.5 else f"{100*(1-p)/p:+.0f}"

BUCKETS=[('3.0-4.5',3.0,4.5),('5.0-6.5',5.0,6.5),('7.0-8.5',7.0,8.5),
         ('9.0-11.5',9.0,11.5),('12.0-14.5',12.0,14.5),('15.0-19.5',15.0,19.5),
         ('20.0-24.5',20.0,24.5),('25.0+',25.0,999)]
KS=(1,2,3,4,5,6,8,10)
print("NCAAB favourites, 3 seasons. Cell = hit% / FAIR price (no vig).")
print("A book's alt line beats this only if its price is BETTER than the fair one.\n")
print(f"{'fav lays':10s} {'n':>5s} " + ' '.join(f"{'win by>='+str(k):>13s}" for k in KS))
print('-'*(17+14*len(KS)))
for lbl,lo,hi in BUCKETS:
    sel=[m for s,m in rows if lo<=s<=hi]
    if len(sel)<30: continue
    cells=[]
    for k in KS:
        p=sum(1 for m in sel if m>=k)/len(sel)
        cells.append(f"{p*100:5.1f}%/{fair(p):>6s}")
    print(f"{lbl:10s} {len(sel):>5d} " + ' '.join(f"{c:>13s}" for c in cells))
print("""
HOW TO USE IT
  A 15-19.5 point favourite bought down to -3.5 needs to win by >= 4.
  That hits 90.9% (n=787), fair price about -999. If a book offers that
  alt line at -400, you are getting the best of it; at -1200 you are not.
  Three legs priced at -300 pay +137 and need EACH leg above 75.0% --
  the same bar as betting them one at a time.

CAVEAT: these are CLOSE-spread buckets over 11,615 games, so they describe
the market's own favourites. They are not a forecast of any single game,
and 2026-27's big favourites have underperformed this table (-401..-600
moneylines went 67.59% against 83.09% required, n=108).""")
