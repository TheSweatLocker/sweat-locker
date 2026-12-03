# -*- coding: utf-8 -*-
"""B302 history repair — restate the NCAAB totals record at the real line.

WHAT WENT WRONG. The odds poller refreshes `close_total` every 30 minutes
and never reruns the context builder, so `primary_play` kept the total it
was picked at. `jerry_reads.call_line` mirrors the play and
`public_receipts.pick_line` mirrors the read, so a number the market had
left hours earlier was published and then GRADED AT. The error is one-sided
because the side is chosen against that number: we take OVER exactly when
the capture reads unusually low, so the correction always moves our way.
Measured 11-01..12-02: offset favours the pick on 160 of 191 (83.8%).

THE POLICY, and why it is this and not something cleverer.

`public_receipts.pick_line` is IMMUTABLE. A PATCH to it returns 200 and
silently keeps the old value -- the table guards the published number,
which is exactly right for a receipts surface: retroactively moving a line
you published is the thing that guard exists to stop. `result` IS writable.

So the line cannot be restated, and the rule falls out of that:
  * published line within 1.0pt of close_total -> untouched, it was real.
  * published line further than that -> VOID. The bet could not have been
    placed at that number, and since we cannot display the number that WAS
    available, we cannot claim a result that depends on it. This holds
    whatever the final score did -- a win at an unavailable line is not a
    win. `_classify` in compute_surface_records returns None for anything
    but win/loss/push, so a Void leaves the record rather than scoring.

Deliberately NOT voided: a receipt we cannot judge, because `close_total`
or the line is missing. Not knowing whether a line was real is not evidence
that it was not, and writing a lookup miss as a settled Void is its own
documented failure.

An earlier version of this script regraded the "side survives at the real
number" cases instead of voiding them. That left a grade computed at the
real close sitting next to a displayed line that could not be changed --
worse than either option alone. 53 receipts were corrected back to VOID.

Three tables, because all three carry the number:
  ncaab_game_context.primary_play -> jerry_reads.call_* -> public_receipts
The app's records are built from public_receipts, so that one decides what
Andy sees.

  python repair_b302_history.py                 # dry run + restated record
  python repair_b302_history.py --apply
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import sys

import requests

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for _p in (os.path.join(HERE, '.env'), os.path.join(os.path.dirname(HERE), '.env')):
    if os.path.exists(_p):
        try:
            from dotenv import load_dotenv
            load_dotenv(_p, override=False)
        except ImportError:
            pass

from ncaab_game_context import revalidate_total_play

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
HW = dict(H, **{'Content-Type': 'application/json', 'Prefer': 'return=minimal'})
TOL = 1.0


def page(table, select, **params):
    out, start = [], 0
    while True:
        h = dict(H, Range=f'{start}-{start + 999}')
        r = requests.get(f'{SB}/rest/v1/{table}', headers=h,
                         params=dict(params, select=select), timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f'{table}: {r.status_code} {r.text[:200]}')
        chunk = r.json()
        out.extend(chunk)
        if len(chunk) < 1000:
            return out
        start += 1000


def patch(table, payload, **where):
    r = requests.patch(f'{SB}/rest/v1/{table}', headers=HW,
                       params=where, json=payload, timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f'PATCH {table}: {r.status_code} {r.text[:200]}')


def nm(s):
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--since', default='2026-10-29')
    ap.add_argument('--tol', type=float, default=TOL)
    a = ap.parse_args()
    if not SB or not KEY:
        print('FATAL: SUPABASE_URL / key not in env', file=sys.stderr)
        return 2
    today = dt.date.today().isoformat()

    ctx = page('ncaab_game_context',
               'game_id,game_date,home_team,away_team,close_total,open_total,'
               'projected_total,primary_play', game_date=f'gte.{a.since}')
    ctx = [c for c in ctx if str(c.get('game_date') or '') < today]
    C = {c['game_id']: c for c in ctx}
    res = page('ncaab_game_results',
               'game_date,home_team,away_team,home_score,away_score')
    # the two tables key on different spaces -- join on the NAME PAIR
    RES = {(r['game_date'], nm(r['away_team']), nm(r['home_team'])): r
           for r in res if r.get('home_score') is not None}
    print(f'=== repair_b302_history {a.since}..{today} '
          f'{"[APPLY]" if a.apply else "[DRY]"} ===')
    print(f'  past context rows: {len(ctx)}   settled results: {len(RES)}')

    # decide per game
    decision = {}
    acts = collections.Counter()
    for c in ctx:
        pp = c.get('primary_play')
        if not isinstance(pp, dict) or str(pp.get('type')) != 'total':
            continue
        new, act = revalidate_total_play(c, pp, tol=a.tol)
        acts[act] += 1
        decision[c['game_id']] = (c, new, act)
    print(f'  games with a total play: {len(decision)}   {dict(acts)}')

    # ---- public_receipts: the table the app's records are built from ----
    rec = page('public_receipts',
               'id,game_id,game_date,market,pick_side,pick_line,pick_label,'
               'result,surface,tier', sport='eq.NCAAB',
               game_date=f'gte.{a.since}')
    rec = [r for r in rec if str(r.get('game_date') or '') < today
           and str(r.get('market') or '').lower() == 'total']
    graded = [r for r in rec if str(r.get('result') or '').upper() in ('WIN', 'LOSS')]
    print(f'  NCAAB total receipts: {len(rec)}   graded W/L: {len(graded)}')

    plan = []
    unmatched = nores = 0
    for r in graded:
        c = C.get(r.get('game_id'))
        if not c or c.get('close_total') is None:
            unmatched += 1
            continue
        g = RES.get((c['game_date'], nm(c['away_team']), nm(c['home_team'])))
        if not g:
            nores += 1
            continue
        actual = g['home_score'] + g['away_score']
        close = float(c['close_total'])
        pl = r.get('pick_line')
        side = str(r.get('pick_side') or '').upper()
        if pl is None or side not in ('OVER', 'UNDER'):
            continue
        if abs(float(pl) - close) <= a.tol:
            continue                                   # the line was real
        # the line was not available: the bet did not exist, and pick_line
        # cannot be restated, so the only honest result is VOID
        plan.append((r, c, actual, close, 'void', 'VOID'))

    print(f'  receipts whose line was NOT the market line: {len(plan)}'
          f'   (no context {unmatched}, no result {nores})')

    was = collections.Counter(str(r.get('result')).upper() for r in graded)
    now = collections.Counter(was)
    flips = collections.Counter()
    for r, c, actual, close, kind, newres in plan:
        old = str(r.get('result')).upper()
        now[old] -= 1
        now[newres] = now.get(newres, 0) + 1
        flips[f'{old} -> {newres}'] += 1
    print()
    print('  RESTATED NCAAB TOTALS RECORD (graded receipts only)')
    ow, ol = was.get('WIN', 0), was.get('LOSS', 0)
    nw, nl = now.get('WIN', 0), now.get('LOSS', 0)
    print(f'    as published : {ow}-{ol} = '
          f'{100.0*ow/max(1,ow+ol):.2f}%   n={ow+ol}')
    print(f'    restated     : {nw}-{nl} = '
          f'{100.0*nw/max(1,nw+nl):.2f}%   n={nw+nl}'
          f'   (+{now.get("VOID",0)-was.get("VOID",0)} voided, '
          f'{now.get("PUSH",0)-was.get("PUSH",0)} pushed)')
    print(f'    break-even at -110 is 52.38%')
    print(f'    transitions: {dict(flips)}')

    print()
    print(f'  {"date":11s} {"matchup":36s} {"published":16s} {"real line":>9s} '
          f'{"final":>6s}  {"was":5s} -> {"now":5s}')
    for r, c, actual, close, kind, newres in plan[:20]:
        mu = f"{str(c['away_team'])[:16]} @ {str(c['home_team'])[:16]}"
        pub = f"{r.get('pick_side')} {r.get('pick_line')}"
        print(f"  {c['game_date']:11s} {mu:36s} {pub:16s} {close:9.1f} "
              f"{actual:6d}  {str(r.get('result')).upper():5s} -> {newres:5s}")
    if len(plan) > 20:
        print(f'  ... and {len(plan)-20} more')

    if not a.apply:
        print('\n  dry run — nothing written. Re-run with --apply.')
        return 0

    # ---- write: context first (the source), then reads, then receipts ----
    n_ctx = 0
    for gid, (c, new, act) in decision.items():
        if act == 'unchanged':
            continue
        patch('ncaab_game_context', {'primary_play': new}, game_id=f'eq.{gid}')
        n_ctx += 1
    print(f'\n  primary_play repaired on {n_ctx} game(s)')

    n_rd = 0
    for gid, (c, new, act) in decision.items():
        if act == 'unchanged':
            continue
        reads = page('jerry_reads', 'id,call_market,call_side,call_line,result',
                     game_id=f'eq.{gid}')
        for rd in reads:
            if str(rd.get('call_market') or '').lower() not in (
                    'total', 'totals', 'ou', 'o/u'):
                continue
            if act == 'relined':
                payload = {'call_side': new.get('side'),
                           'call_line': new.get('line'),
                           'call_text': new.get('label')}
            else:
                payload = {'call_line': new.get('line'),
                           'audit_notes': 'B302: published at a line the '
                                          'market did not hold; voided'}
            patch('jerry_reads', payload, id=f'eq.{rd["id"]}')
            n_rd += 1
    print(f'  jerry_reads synced on {n_rd} row(s)')

    n_rec = 0
    for r, c, actual, close, kind, newres in plan:
        # pick_line is immutable here -- sending it is accepted and ignored,
        # so only the result is written
        patch('public_receipts',
              {'result': newres,
               'graded_at': dt.datetime.now(dt.timezone.utc).isoformat()},
              id=f'eq.{r["id"]}')
        n_rec += 1
    print(f'  public_receipts restated on {n_rec} row(s)')
    print('\n  NEXT: python compute_surface_records.py  (records are built from '
          'public_receipts and are now stale)')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print(f'FATAL: {type(e).__name__}: {e}', file=sys.stderr)
        sys.exit(2)
