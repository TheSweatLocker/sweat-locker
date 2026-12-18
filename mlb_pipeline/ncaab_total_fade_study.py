"""Does OUR total pick do better when it disagrees with the money?"""
import os, math, json, requests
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
  {'select':'game_id,game_date,home_team,away_team,close_total,projected_total,'
            'game_time_et','game_date':'gte.2026-11-01'})
res=page('ncaab_game_results',
  {'select':'game_date,home_team,away_team,home_score,away_score',
   'game_date':'gte.2026-11-01','home_score':'not.is.null'})
R={(x['game_date'],x['home_team'],x['away_team']):x for x in res}
G={}
for c in ctx:
    r=R.get((c['game_date'],c['home_team'],c['away_team']))
    if r: G[c['game_id']]={'c':c,'tot':r['home_score']+r['away_score']}
arch=page('public_splits_archive',
  {'select':'game_id,market,pick_side,oc_money_pct,fr_handle_pct,captured_at',
   'sport':'eq.NCAAB','market':'eq.total','captured_at':'gte.2026-11-01'})
flow={}
for a in arch:
    g=G.get(a['game_id'])
    if not g or not g['c'].get('game_time_et') or not a.get('captured_at'): continue
    if str(a['captured_at'])>=str(g['c']['game_time_et']): continue
    m=(a.get('oc_money_pct') if a.get('oc_money_pct') is not None else a.get('fr_handle_pct'))
    if m is None or not a.get('pick_side'): continue
    cur=flow.get(a['game_id'])
    if cur is None or str(a['captured_at'])>cur[2]:
        flow[a['game_id']]=(a['pick_side'],float(m),str(a['captured_at']))

grp=defaultdict(list)
for gid,(pick,m,_) in flow.items():
    g=G[gid]; c=g['c']
    ct, pt = c.get('close_total'), c.get('projected_total')
    if ct is None or pt is None: continue
    try: ct=float(ct); pt=float(pt)
    except (TypeError,ValueError): continue
    if abs(g['tot']-ct)<1e-9: continue
    model_over = pt > ct
    if abs(pt-ct) < 0.5: continue              # no model opinion
    money_over = str(pick).upper().startswith('O')
    model_won = (g['tot']>ct) if model_over else (g['tot']<ct)
    agree = (model_over == money_over)
    grp['model AGREES with money' if agree else 'model DISAGREES'].append(model_won)

print(f'{"bucket":>26} {"n":>5} {"our total pick wins":>20}    z')
for b in sorted(grp):
    v=grp[b]; n=len(v)
    if n<30: print(f'{b:>26} {n:>5}   (n<30)'); continue
    k=sum(v); p=k/n; z=(p-0.5)/math.sqrt(0.25/n)
    print(f'{b:>26} {n:>5} {100*p:19.2f}%   {z:+.2f}')
print('\nbreak-even at -110 is 52.38%')
