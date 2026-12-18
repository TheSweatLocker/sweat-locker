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
        if r.status_code not in (200,206): return out
        b=r.json(); out+=b
        if len(b)<1000: break
        off+=1000
    return out
TIP={'NCAAB':'game_time_et','NBA':'commence_time_utc','NHL':'commence_time',
     'NFL':'kickoff_utc','NCAAF':'kickoff_utc'}
print(f'{"sport":>6} {"state":>26} {"n":>5} {"our total pick wins":>20}    z')
for sp,tcol in TIP.items():
    t=sp.lower()
    ctx=page(f'{t}_game_context',
      {'select':f'game_id,game_date,home_team,away_team,close_total,'
                f'projected_total,{tcol}','game_date':'gte.2026-09-01'})
    res=page(f'{t}_game_results',
      {'select':'game_date,home_team,away_team,home_score,away_score',
       'game_date':'gte.2026-09-01','home_score':'not.is.null'})
    if not ctx or not res:
        print(f'{sp:>6}   (no ctx/results rows)'); continue
    R={(x['game_date'],x['home_team'],x['away_team']):x for x in res}
    G={}
    for c in ctx:
        r=R.get((c['game_date'],c['home_team'],c['away_team']))
        if r: G[c['game_id']]={'c':c,'tot':r['home_score']+r['away_score']}
    arch=page('public_splits_archive',
      {'select':'game_id,pick_side,oc_money_pct,fr_handle_pct,captured_at',
       'sport':f'eq.{sp}','market':'eq.total','captured_at':'gte.2026-09-01'})
    flow={}
    for a in arch:
        g=G.get(a['game_id'])
        if not g or not g['c'].get(tcol) or not a.get('captured_at'): continue
        if str(a['captured_at'])>=str(g['c'][tcol]): continue
        m=(a.get('oc_money_pct') if a.get('oc_money_pct') is not None
           else a.get('fr_handle_pct'))
        if m is None or not a.get('pick_side'): continue
        cur=flow.get(a['game_id'])
        if cur is None or str(a['captured_at'])>cur[2]:
            flow[a['game_id']]=(a['pick_side'],float(m),str(a['captured_at']))
    grp=defaultdict(list)
    for gid,(pick,m,_) in flow.items():
        g=G[gid]; c=g['c']
        ct,pt=c.get('close_total'),c.get('projected_total')
        if ct is None or pt is None: continue
        try: ct=float(ct); pt=float(pt)
        except (TypeError,ValueError): continue
        if abs(g['tot']-ct)<1e-9 or abs(pt-ct)<0.5: continue
        mo=pt>ct; mm=str(pick).upper().startswith('O')
        won=(g['tot']>ct) if mo else (g['tot']<ct)
        grp['AGREES with money' if mo==mm else 'DISAGREES'].append(won)
    for b in sorted(grp):
        v=grp[b]; n=len(v)
        if n<30:
            print(f'{sp:>6} {b:>26} {n:>5}   (n<30, not reported)'); continue
        k=sum(v); p=k/n; z=(p-0.5)/math.sqrt(0.25/n)
        print(f'{sp:>6} {b:>26} {n:>5} {100*p:19.2f}%   {z:+.2f}')
