# -*- coding: utf-8 -*-
"""B303 -- one published pick, one receipt.

THE DEFECT. The receipt writers insert rather than merge, and the
reconstruct/backfill paths have run many times, so the same published pick
is stored again on every run. `prop_jerry_reads/79464` is in this table
**335 times**, byte-identical. 30,079 rows across 1,111 picks are surplus.

THE KEY, and why it is not the obvious one. (source_table, source_id) is
NOT a receipt's identity: one `jerry_reads` row legitimately produces an
`ml` receipt AND a `total` receipt, and a POTD legitimately appears on both
the `potd` and `sweat_card` surfaces -- 473 groups are distinct bets, not
duplicates. A receipt is identified by
    (source_table, source_id, surface, market, game_id, player_name, prop_type)

WHICH COPY SURVIVES. Graded beats ungraded, then a stored price beats none,
then the latest published. Plain "keep the newest" would have thrown away
**52 graded results and 34 prices** that only an older copy carried, because
a later re-run can re-insert a pick before it is graded.

RECORD IMPACT. Only 143 of the surplus are graded W/L, but they skew
97W-46L: a duplicate is likelier to be a win, so the double-count flatters
us. MLB 56.23% -> 56.00%, NCAAB 51.39% -> 51.26%, NHL 51.10% -> 51.39%,
NBA 50.34% -> 50.48%. The other ~30k are ungraded or VOID prop rows: table
bloat rather than a false record.

  python dedupe_public_receipts.py                # dry run
  python dedupe_public_receipts.py --apply
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import io
import json
import os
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

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
GRADED = ('WIN', 'LOSS', 'PUSH')
IDENTITY = ('source_table', 'source_id', 'surface', 'market', 'game_id',
            'player_name', 'prop_type')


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


def identity(r):
    return tuple(str(r.get(c)) for c in IDENTITY)


def rank(r):
    """Higher is kept. Graded, then priced, then newest."""
    return (1 if str(r.get('result') or '').upper() in GRADED else 0,
            1 if r.get('pick_odds') is not None else 0,
            str(r.get('published_at') or ''), r['id'])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--batch', type=int, default=150)
    ap.add_argument('--snapshot', default='_snapshots/b303_victims.json')
    a = ap.parse_args()
    if not SB or not KEY:
        print('FATAL: SUPABASE_URL / key not in env', file=sys.stderr)
        return 2

    rows = page('public_receipts',
                'id,sport,surface,market,game_id,game_date,pick_side,pick_line,'
                'player_name,prop_type,result,source_table,source_id,'
                'published_at,pick_odds')
    groups = collections.defaultdict(list)
    for r in rows:
        groups[identity(r)].append(r)
    multi = {k: v for k, v in groups.items() if len(v) > 1}
    victims = []
    for k, v in multi.items():
        keeper = max(v, key=rank)
        victims += [r for r in v if r['id'] != keeper['id']]

    print(f'=== dedupe_public_receipts {"[APPLY]" if a.apply else "[DRY]"} ===')
    print(f'  rows {len(rows)}   distinct picks {len(groups)}   '
          f'picks stored more than once {len(multi)}')
    print(f'  surplus rows: {len(victims)}')
    print(f'  largest group: {max((len(v) for v in multi.values()), default=0)}')
    print(f'  by surface: {dict(collections.Counter(r.get("surface") for r in victims))}')
    g = [r for r in victims if str(r.get('result') or '').upper() in ('WIN', 'LOSS')]
    print(f'  graded W/L among the surplus: {len(g)}  '
          f'{dict(collections.Counter(str(r.get("result")).upper() for r in g))}')

    def tal(rs):
        w = sum(1 for r in rs if str(r.get('result')).upper() == 'WIN'
                and r.get('pick_odds') is not None)
        l = sum(1 for r in rs if str(r.get('result')).upper() == 'LOSS'
                and r.get('pick_odds') is not None)
        return w, l

    vs = {r['id'] for r in victims}
    allg = [r for r in rows if str(r.get('result') or '').upper() in ('WIN', 'LOSS')]
    print('\n  priced graded record, before -> after:')
    for sp in sorted({r.get('sport') for r in allg}):
        b = [r for r in allg if r.get('sport') == sp]
        aft = [r for r in b if r['id'] not in vs]
        bw, bl = tal(b); aw, al = tal(aft)
        if bw + bl == 0:
            continue
        mark = '' if (bw, bl) == (aw, al) else '   <-- changes'
        print(f'    {sp:6s} {bw}-{bl} = {100.0*bw/(bw+bl):5.2f}%  ->  '
              f'{aw}-{al} = {100.0*aw/max(1,aw+al):5.2f}%{mark}')

    if not a.apply:
        print('\n  dry run — nothing deleted. Re-run with --apply.')
        return 0

    os.makedirs(os.path.dirname(a.snapshot) or '.', exist_ok=True)
    io.open(a.snapshot, 'w', encoding='utf-8').write(json.dumps(
        {'taken_at': dt.datetime.now(dt.timezone.utc).isoformat(),
         'rule': 'keep: graded > priced > latest published',
         'identity': list(IDENTITY), 'victims': victims}, indent=1, default=str))
    print(f'\n  snapshot of every row about to be deleted: {a.snapshot}')

    ids = [r['id'] for r in victims]
    done = 0
    for i in range(0, len(ids), a.batch):
        chunk = ids[i:i + a.batch]
        r = requests.delete(f'{SB}/rest/v1/public_receipts', headers=H,
                            params={'id': f'in.({",".join(str(x) for x in chunk)})'},
                            timeout=120)
        if r.status_code >= 400:
            print(f'  DELETE failed at offset {i}: {r.status_code} {r.text[:200]}',
                  file=sys.stderr)
            return 1
        done += len(chunk)
        if done % 3000 < a.batch:
            print(f'    deleted {done}/{len(ids)}')
    print(f'  deleted {done} surplus row(s)')
    print('\n  NEXT: python compute_surface_records.py')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print(f'FATAL: {type(e).__name__}: {e}', file=sys.stderr)
        sys.exit(2)
