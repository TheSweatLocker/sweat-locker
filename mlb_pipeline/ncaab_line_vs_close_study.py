"""Is the ALT line softer than the main line? The distribution idea, tested."""
import os, json, math, requests
from collections import defaultdict
from dotenv import load_dotenv; load_dotenv()
SB=os.environ['SUPABASE_URL']; KEY=os.environ['SUPABASE_KEY']
H={'apikey':KEY,'Authorization':f'Bearer {KEY}'}
def page(t,p,cap=60000):
    out=[];off=0
    while off<cap:
        r=requests.get(f'{SB}/rest/v1/{t}',headers={**H,'Range':f'{off}-{off+999}'},
                       params=p,timeout=60)
        if r.status_code not in (200,206): return out
        b=r.json(); out+=b
        if len(b)<1000: break
        off+=1000
    return out

# 1. RESIDUAL SD: how wrong is our projected margin, historically?
ctx=page('ncaab_game_context',
  {'select':'game_date,home_team,away_team,projected_spread,close_spread',
   'game_date':'gte.2026-11-01','projected_spread':'not.is.null'})
res=page('ncaab_game_results',
  {'select':'game_date,home_team,away_team,home_score,away_score',
   'game_date':'gte.2026-11-01','home_score':'not.is.null'})
R={(x['game_date'],x['home_team'],x['away_team']):x for x in res}
import spread_convention as SC
resid=[]; mkt_resid=[]
for c in ctx:
    r=R.get((c['game_date'],c['home_team'],c['away_team']))
    if not r: continue
    mhm=SC.model_home_margin('NCAAB', c['projected_spread'])
    if mhm is None: continue
    actual=r['home_score']-r['away_score']
    resid.append(actual-mhm)
    k=SC.market_home_margin('NCAAB', c.get('close_spread'))
    if k is not None: mkt_resid.append(actual-k)
def sd(v):
    m=sum(v)/len(v); return math.sqrt(sum((x-m)**2 for x in v)/(len(v)-1)), m
s_ours,b_ours=sd(resid); s_mkt,b_mkt=sd(mkt_resid)
print(f'OUR projection:    n={len(resid):4d}  residual sd={s_ours:5.2f}  bias={b_ours:+.2f}')
print(f'THE CLOSING LINE:  n={len(mkt_resid):4d}  residual sd={s_mkt:5.2f}  bias={b_mkt:+.2f}')
print(f'  -> the line is {"TIGHTER" if s_mkt<s_ours else "LOOSER"} than us '
      f'by {abs(s_mkt-s_ours):.2f} points of sd\n')

# 2. GRADE EVERY ALT PRICE on the 12-15 slate with our distribution
alts=[json.loads(l) for l in open('_alt_spreads/NCAAB_2026-12-15.jsonl',encoding='utf-8')]
gctx={}
for c in page('ncaab_game_context',
   {'select':'game_id,game_date,home_team,away_team,projected_spread,close_spread',
    'game_date':'eq.2026-12-15'}):
    gctx[c['game_id']]=c
def ncdf(x): return 0.5*(1+math.erf(x/math.sqrt(2)))
def be(p): return (-p)/((-p)+100) if p<0 else 100/(p+100)
def pay(p): return (100/(-p)) if p<0 else (p/100)

buckets=defaultdict(list); games=set(); skipped=0
for a in alts:
    c=gctx.get(a['game_id'])
    if not c: skipped+=1; continue
    r=R.get((c['game_date'],c['home_team'],c['away_team']))
    if not r: skipped+=1; continue
    mhm=SC.model_home_margin('NCAAB', c.get('projected_spread'))
    if mhm is None or a.get('price') is None: skipped+=1; continue
    actual=r['home_score']-r['away_score']
    pt=float(a['point'])
    # alt `point` is a handicap on `side`: HOME -17.5 means home must win by 17.5+
    if a['side']=='HOME':
        covered = actual > -pt if pt<0 else actual > -pt
        ours = 1-ncdf((-pt-mhm)/s_ours)
    else:
        covered = (-actual) > -pt
        ours = 1-ncdf((-pt+mhm)/s_ours)
    if actual == -pt: continue
    b=be(int(a['price']))
    edge=ours-b
    k=('edge <0' if edge<0 else 'edge 0-3' if edge<0.03 else
       'edge 3-6' if edge<0.06 else 'edge 6-10' if edge<0.10 else 'edge 10+')
    buckets[k].append({'won':covered,'price':int(a['price'])})
    games.add(a['game_id'])
print(f'alt prices graded: {sum(len(v) for v in buckets.values())} '
      f'across {len(games)} games ({skipped} skipped)')
print(f'\n{"bucket":>10} {"n":>6} {"win%":>7} {"BE%":>7} {"ROI":>8}')
for k in ('edge <0','edge 0-3','edge 3-6','edge 6-10','edge 10+'):
    v=buckets.get(k) or []
    n=len(v)
    if n<30: print(f'{k:>10} {n:>6}   (n<30)'); continue
    w=sum(1 for x in v if x['won'])/n
    b=sum(be(x['price']) for x in v)/n
    roi=sum((pay(x['price']) if x['won'] else -1.0) for x in v)/n
    print(f'{k:>10} {n:>6} {100*w:6.2f}% {100*b:6.2f}% {100*roi:+7.2f}%')
print(f'\nNOTE: {len(games)} GAMES, not {sum(len(v) for v in buckets.values())} '
      f'independent bets -- every alt on one game shares one outcome.')

# 3. IS THE +1.61 HOME BIAS STABLE, OR AN ARTIFACT OF ONE STRETCH?
print('\n' + '='*60)
pairs=[]
for c in ctx:
    r=R.get((c['game_date'],c['home_team'],c['away_team']))
    if not r: continue
    mhm=SC.model_home_margin('NCAAB', c['projected_spread'])
    if mhm is None: continue
    pairs.append((c['game_date'], (r['home_score']-r['away_score'])-mhm))
pairs.sort()
print(f'{"window":>22} {"n":>5} {"mean residual":>14} {"sd":>7}   t')
def blk(name, v):
    n=len(v)
    if n<30: print(f'{name:>22} {n:>5}   (n<30)'); return
    m=sum(v)/n; s=math.sqrt(sum((x-m)**2 for x in v)/(n-1))
    t=m/(s/math.sqrt(n))
    print(f'{name:>22} {n:>5} {m:+13.2f} {s:7.2f}   {t:+.2f}')
blk('all', [x[1] for x in pairs])
mid=len(pairs)//2
blk('first half', [x[1] for x in pairs[:mid]])
blk('second half', [x[1] for x in pairs[mid:]])
by=defaultdict(list)
for d,v in pairs: by[d[:7]].append(v)
for mo in sorted(by): blk(mo, by[mo])
print('\n  POSITIVE mean = we UNDER-project the home team by that many points.')
