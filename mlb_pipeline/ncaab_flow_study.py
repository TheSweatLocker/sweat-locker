"""Money flow vs the result. Pre-tip only, oc->fr fallback, market='rl' for spread."""
import os, math, requests
from collections import defaultdict
from dotenv import load_dotenv; load_dotenv()
SB=os.environ['SUPABASE_URL']; KEY=os.environ['SUPABASE_KEY']
H={'apikey':KEY,'Authorization':f'Bearer {KEY}'}
def page(t,p,cap=60000):
    out=[];off=0
    while off<cap:
        r=requests.get(f'{SB}/rest/v1/{t}',headers={**H,'Range':f'{off}-{off+999}'},
                       params=p,timeout=60)
        if r.status_code not in (200,206): raise SystemExit(f'{t} {r.status_code} {r.text[:150]}')
        b=r.json(); out+=b
        if len(b)<1000: break
        off+=1000
    return out

ctx=page('ncaab_game_context',
  {'select':'game_id,game_date,home_team,away_team,close_spread,close_total,'
            'close_home_ml,close_away_ml,game_time_et','game_date':'gte.2026-11-01'})
res=page('ncaab_game_results',
  {'select':'game_date,home_team,away_team,home_score,away_score',
   'game_date':'gte.2026-11-01','home_score':'not.is.null'})
R={(x['game_date'],x['home_team'],x['away_team']):x for x in res}
G={}
for c in ctx:
    r=R.get((c['game_date'],c['home_team'],c['away_team']))
    if not r: continue
    G[c['game_id']]={'c':c,'hs':r['home_score'],'as':r['away_score'],
                     'tip':c.get('game_time_et')}
print(f'settled games with context: {len(G)}')

arch=page('public_splits_archive',
  {'select':'game_id,market,pick_side,oc_money_pct,fr_handle_pct,captured_at',
   'sport':'eq.NCAAB','captured_at':'gte.2026-11-01'})
print(f'splits rows: {len(arch)}')
# LAST pre-tip capture per (game, market).  game_time_et STORES UTC -> raw compare
flow=defaultdict(dict); post=0
for a in arch:
    g=G.get(a['game_id'])
    if not g or not g['tip'] or not a.get('captured_at'): continue
    if str(a['captured_at'])>=str(g['tip']): post+=1; continue
    m=(a.get('oc_money_pct') if a.get('oc_money_pct') is not None
       else a.get('fr_handle_pct'))
    if m is None or not a.get('pick_side'): continue
    cur=flow[a['game_id']].get(a['market'])
    if cur is None or str(a['captured_at'])>cur[2]:
        flow[a['game_id']][a['market']]=(a['pick_side'],float(m),str(a['captured_at']))
print(f'dropped {post} post-tip captures; {len(flow)} games keep pre-tip flow')

def be(p): return (-p)/((-p)+100) if p<0 else 100/(p+100)
def pay(p): return (100/(-p)) if p<0 else (p/100)

def rep(title, grp, priced=False):
    print(f'\n{title}')
    hdr=f'  {"bucket":>13} {"n":>5} {"money side wins":>16}'
    print(hdr + (f' {"BE%":>7} {"edge":>7} {"ROI":>8}   z' if priced else '    z'))
    for b in sorted(grp):
        g=grp[b]; n=len(g)
        if n<30: print(f'  {b:>13} {n:>5}   (n<30, not reported)'); continue
        k=sum(1 for x in g if x['won']); p=k/n
        if priced:
            bes=sum(be(x['price']) for x in g)/n
            roi=sum((pay(x['price']) if x['won'] else -1.0) for x in g)/n
            z=(p-bes)/math.sqrt(max(bes*(1-bes),1e-9)/n)
            print(f'  {b:>13} {n:>5} {100*p:15.2f}% {100*bes:6.2f}% '
                  f'{100*(p-bes):+6.2f} {100*roi:+7.2f}%   {z:+.2f}')
        else:
            z=(p-0.5)/math.sqrt(0.25/n)
            print(f'  {b:>13} {n:>5} {100*p:15.2f}%   {z:+.2f}')

def bucket(m):
    return ('50-60' if m<60 else '60-70' if m<70 else '70-80' if m<80 else '80+')

# SPREAD (market 'rl')
grp=defaultdict(list)
for gid,f in flow.items():
    if 'rl' not in f: continue
    g=G[gid]; cs=g['c'].get('close_spread')
    if cs is None: continue
    cover=(g['hs']-g['as'])+float(cs)
    if abs(cover)<1e-9: continue
    pick,m,_=f['rl']
    home=str(pick).upper().startswith('H')
    grp[bucket(m)].append({'won': cover>0 if home else cover<0})
rep('MONEY FLOW vs THE SPREAD  (market=rl, pre-tip, oc->fr)', grp)

# TOTAL
grp=defaultdict(list)
for gid,f in flow.items():
    if 'total' not in f: continue
    g=G[gid]; ct=g['c'].get('close_total')
    if ct is None: continue
    tot=g['hs']+g['as']
    if abs(tot-float(ct))<1e-9: continue
    pick,m,_=f['total']
    over=str(pick).upper().startswith('O')
    grp[bucket(m)].append({'won': tot>float(ct) if over else tot<float(ct)})
rep('MONEY FLOW vs THE TOTAL  (pre-tip, oc->fr)', grp)

# ML, WITH THE PRICE -- the 24% bucket earlier was price, not signal
grp=defaultdict(list)
for gid,f in flow.items():
    if 'ml' not in f: continue
    g=G[gid]; pick,m,_=f['ml']
    home=str(pick).upper().startswith('H')
    price=g['c'].get('close_home_ml') if home else g['c'].get('close_away_ml')
    if price is None: continue
    try: price=int(price)
    except (TypeError,ValueError): continue
    won=(g['hs']>g['as']) if home else (g['as']>g['hs'])
    grp[bucket(m)].append({'won':won,'price':price})
rep('MONEY FLOW vs THE MONEYLINE, PRICE APPLIED', grp, priced=True)

# ══ THE TWO CANDIDATES, TESTED OUT OF SAMPLE ═════════════════════════
print('\n' + '='*66)
def halves(items, key):
    items=sorted(items, key=lambda x: x['gd'])
    mid=len(items)//2
    return [('first half (by date)', items[:mid]), ('second half', items[mid:])]
def line(name, g):
    n=len(g)
    if n<30: return f'  {name:<22} n={n:<4} (n<30)'
    k=sum(1 for x in g if x['won']); p=k/n
    z=(p-0.5)/math.sqrt(0.25/n)
    return f'  {name:<22} n={n:<4} {100*p:6.2f}%   z={z:+.2f}'

# candidate 1: FADE the total's money side
cand=[]
for gid,f in flow.items():
    if 'total' not in f: continue
    g=G[gid]; ct=g['c'].get('close_total')
    if ct is None: continue
    tot=g['hs']+g['as']
    if abs(tot-float(ct))<1e-9: continue
    pick,m,_=f['total']
    over=str(pick).upper().startswith('O')
    money_won = tot>float(ct) if over else tot<float(ct)
    cand.append({'won': not money_won, 'gd': g['c']['game_date'], 'm': m})
print(f'CANDIDATE 1 -- FADE the money side on the TOTAL')
print(line('pooled', cand))
for nm,h in halves(cand,'gd'): print(line(nm,h))
print('  break-even at -110 is 52.38%')

# candidate 2: heavy spread money (80%+) covers
cand=[]
for gid,f in flow.items():
    if 'rl' not in f: continue
    g=G[gid]; cs=g['c'].get('close_spread')
    if cs is None: continue
    cover=(g['hs']-g['as'])+float(cs)
    if abs(cover)<1e-9: continue
    pick,m,_=f['rl']
    if m<80: continue
    home=str(pick).upper().startswith('H')
    cand.append({'won': cover>0 if home else cover<0, 'gd': g['c']['game_date']})
print(f'\nCANDIDATE 2 -- FOLLOW spread money at 80%+')
print(line('pooled', cand))
for nm,h in halves(cand,'gd'): print(line(nm,h))
print('  break-even at -110 is 52.38%')
