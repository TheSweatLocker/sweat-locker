"""Does the factor-doc head-to-head + money flow predict? Measured, not assumed."""
import os, math, requests
from collections import defaultdict
from dotenv import load_dotenv; load_dotenv()
SB=os.environ['SUPABASE_URL']; KEY=os.environ['SUPABASE_KEY']
H={'apikey':KEY,'Authorization':f'Bearer {KEY}'}

def page(tbl, params, cap=40000):
    out=[]; off=0
    while off < cap:
        h={**H,'Range':f'{off}-{off+999}'}
        r=requests.get(f'{SB}/rest/v1/{tbl}',headers=h,params=params,timeout=60)
        if r.status_code not in (200,206): raise SystemExit(f'{tbl} {r.status_code} {r.text[:200]}')
        b=r.json()
        out+=b
        if len(b)<1000: break
        off+=1000
    return out

COLS=('home_efg_o,away_efg_o,home_efg_d,away_efg_d,home_ftr_o,away_ftr_o,'
      'home_to_o,away_to_o,home_or_o,away_or_o,home_adj_oe,away_adj_oe,'
      'home_sos,away_sos')
ctx=page('ncaab_game_context',
    {'select':f'game_id,game_date,home_team,away_team,close_spread,close_total,'
              f'{COLS},game_time_et',
     'game_date':'gte.2026-11-01','close_spread':'not.is.null'})
print(f'ctx rows with a close spread: {len(ctx)}')

res=page('ncaab_game_results',
    {'select':'game_id,game_date,home_team,away_team,home_score,away_score',
     'game_date':'gte.2026-11-01','home_score':'not.is.null'})
R={(x['game_date'],x['home_team'],x['away_team']):x for x in res}
print(f'settled results: {len(R)}')

# thresholds, as the factor doc uses them
T={'efg':0.015,'ftr':0.03,'tov':0.01,'orb':0.03,'rating':2.0,'sos':0.02}
def side(a,h,th,hi):
    try: a=float(a); h=float(h)
    except (TypeError,ValueError): return None
    if abs(a-h) < th: return None
    if hi: return 'A' if a>h else 'H'
    return 'A' if a<h else 'H'

FACTORS=(('efg_o',T['efg'],True),('efg_d',T['efg'],False),
         ('ftr_o',T['ftr'],True),('to_o',T['tov'],False),
         ('or_o',T['orb'],True),('adj_oe',T['rating'],True),
         ('sos',T['sos'],True))

rows=[]
for c in ctx:
    r=R.get((c['game_date'],c['home_team'],c['away_team']))
    if not r: continue
    hs,as_=r['home_score'],r['away_score']
    cs=c.get('close_spread')
    if cs is None: continue
    try: cs=float(cs)
    except (TypeError,ValueError): continue
    margin=hs-as_
    cover=(margin+cs)            # NCAAB: (hs-as)+cs > 0 -> home covered
    if abs(cover)<1e-9: continue # push
    n_h=n_a=0
    for f,th,hi in FACTORS:
        s=side(c.get(f'away_{f}'),c.get(f'home_{f}'),th,hi)
        if s=='H': n_h+=1
        elif s=='A': n_a+=1
    rows.append({'gid':c['game_id'],'gd':c['game_date'],'cs':cs,
                 'ct':c.get('close_total'),'margin':margin,
                 'home_covered':cover>0,'n_h':n_h,'n_a':n_a,
                 'net':n_h-n_a,'total':hs+as_})
print(f'graded games with factors: {len(rows)}')

def pct(k,n): return f'{100*k/n:5.2f}%' if n else '  n/a'
def report(title, buckets):
    print(f'\n{title}')
    print(f'  {"bucket":>14} {"n":>5} {"factor side covers":>19}   z')
    for b in sorted(buckets):
        g=buckets[b]
        n=len(g)
        if n<30: 
            print(f'  {b:>14} {n:>5}   (n<30, not reported)'); continue
        k=sum(1 for x in g if x)
        p=k/n; z=(p-0.5)/math.sqrt(0.25/n)
        print(f'  {b:>14} {n:>5} {pct(k,n):>19}   {z:+.2f}')

# 1. does the factor majority pick the cover?
bk=defaultdict(list)
for x in rows:
    if x['net']==0: continue
    picks_home = x['net']>0
    bk[f'|net| {min(abs(x["net"]),4)}'].append(picks_home == x['home_covered'])
report('FACTOR MAJORITY vs THE SPREAD (does the side with more factors cover?)', bk)

# 2. the TOTAL -- pace + offence should say over/under
bk=defaultdict(list)
for x in rows:
    if x['ct'] is None: continue
    try: ct=float(x['ct'])
    except (TypeError,ValueError): continue
    if abs(x['total']-ct)<1e-9: continue
    # the doc's total read is pace-driven; proxy it with combined offence
    bk[f'|net| {min(abs(x["net"]),4)}'].append((x['total']>ct) == (x['net']>0))
report('FACTOR MAJORITY vs THE TOTAL (over when the stronger side has factors)', bk)

# 3. the MONEYLINE -- does the factor side win outright?
bk=defaultdict(list)
for x in rows:
    if x['net']==0: continue
    bk[f'|net| {min(abs(x["net"]),4)}'].append((x['net']>0)==(x['margin']>0))
report('FACTOR MAJORITY vs THE MONEYLINE (outright, no price applied yet)', bk)

# 4. MONEY FLOW, pre-tip only, oc -> fr fallback
arch=page('public_splits_archive',
  {'select':'game_id,market,pick_side,oc_money_pct,fr_handle_pct,oc_bets_pct,'
            'captured_at','sport':'eq.NCAAB','captured_at':'gte.2026-11-01'})
print(f'\nsplits rows: {len(arch)}')
tip={c["game_id"]:c.get('game_time_et') for c in ctx}
flow=defaultdict(dict)
for a in arch:
    t=tip.get(a['game_id'])
    if not t or not a.get('captured_at'): continue
    if str(a['captured_at']) >= str(t):   # game_time_et STORES UTC -> raw compare
        continue
    m=(a.get('oc_money_pct') if a.get('oc_money_pct') is not None
       else a.get('fr_handle_pct'))
    if m is None: continue
    prev=flow[a['game_id']].get(a['market'])
    if prev is None or str(a['captured_at'])>prev[2]:
        flow[a['game_id']][a['market']]=(a.get('pick_side'), float(m),
                                         str(a['captured_at']))
print(f'games with pre-tip flow: {len(flow)}')
byg={x['gid']:x for x in rows}
for mkt,label in (('spread','SPREAD'),('total','TOTAL'),('ml','MONEYLINE')):
    bk=defaultdict(list)
    for gid,f in flow.items():
        if mkt not in f: continue
        x=byg.get(gid)
        if not x: continue
        pick,m,_=f[mkt]
        if not pick: continue
        b=('money 50-60' if m<60 else 'money 60-70' if m<70 else
           'money 70-80' if m<80 else 'money 80+')
        if mkt=='spread':
            won = x['home_covered'] if str(pick).upper().startswith('H') else not x['home_covered']
        elif mkt=='ml':
            won = (x['margin']>0) if str(pick).upper().startswith('H') else (x['margin']<0)
        else:
            if x['ct'] is None: continue
            won = (x['total']>float(x['ct'])) if str(pick).upper().startswith('O') else (x['total']<float(x['ct']))
        bk[b].append(won)
    report(f'MONEY FLOW vs {label} (does the money side win?)', bk)
