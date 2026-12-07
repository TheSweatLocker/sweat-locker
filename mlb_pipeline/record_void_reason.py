#!/usr/bin/env python3
"""Record the reason for a receipt that was voided without one (B307).

== WHY ===================================================================
`audit` was set-once, so a void reason could only ever land on a receipt
whose audit was NULL -- and 74.6% of rows carry one from insert. Measured
2026-12-06: 0 of 1,048 VOID receipts carried a reason. `20261206c` admits
the reason; this writes one onto a void that already happened.

It does NOT invent reasons. The 1,048 historical reasons were composed in
memory, refused, and never stored anywhere -- there is nothing to recover,
and a fabricated reason is worse than an empty field. This tool exists for
the voids whose reason IS still known, which in practice means one: the
Orlando/Cleveland void written by hand on 2026-12-06, whose text is in
`docs/daily/2026-12-06.md`.

It writes nothing but `audit`: `result` and `graded_at` are already set on
a row that is void, and the trigger refuses everything else.

    python record_void_reason.py                       # dry run, the known one
    python record_void_reason.py --apply
    python record_void_reason.py --id 123 --reason '...' --apply
    python record_void_reason.py --list                # voids with no reason
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from pathlib import Path

import requests

_envf = Path(__file__).with_name('.env')
if _envf.exists():
    for _l in _envf.read_text(encoding='utf-8', errors='replace').split('\n'):
        if '=' in _l and not _l.lstrip().startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ.get('SUPABASE_URL')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY'))
H_R = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_W = {**H_R, 'Content-Type': 'application/json',
       'Prefer': 'return=representation'}

#: The one void whose reason is still known, with the text as written in
#: docs/daily/2026-12-06.md. Keyed by receipt id so it can never be
#: applied to the wrong row.
KNOWN = {
    5545826: {
        'by': 'hand (Andy, 2026-12-06)',
        'reason': (
            'cross_surface_opposite_sides: this fade staked Orlando Magic '
            '+1.5 -110 at 13:17Z while sweat_card receipt 5545830 staked '
            'Cleveland Cavaliers ML -134 at 14:22Z on the same game '
            '(401937098) - mutually exclusive, one surface had to lose. A '
            'published line is immutable, so the only remedy is a void. The '
            'Cleveland side is kept: it is the side two surfaces hold '
            '(sweat_card 5545830 and game_read 5546194) and it agrees with '
            'the close (close_spread -1.5, close_home_ml -120). Voided '
            'PRE-TIP, scores still null.'),
        'extra': {'receipt_kept': 5545830,
                  'game_id': '401937098',
                  'recorded_late_because': 'audit was set-once until 20261206c'},
    },
}

_SEL = ('id,sport,surface,market,pick_label,pick_line,pick_odds,result,'
        'graded_at,audit,matchup,game_date')


def read(rid):
    r = requests.get(f'{SB}/rest/v1/public_receipts', headers=H_R, timeout=30,
                     params={'id': f'eq.{rid}', 'select': _SEL})
    j = r.json() if r.status_code == 200 else []
    return j[0] if j else None


def list_unexplained(limit: int = 40) -> int:
    rows, off = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/public_receipts', headers=H_R,
                         timeout=60,
                         params={'select': 'id,sport,surface,game_date,'
                                           'pick_label,audit',
                                 'result': 'eq.VOID', 'order': 'id',
                                 'offset': str(off), 'limit': '1000'})
        if r.status_code != 200:
            print(f'read failed {r.status_code}: {r.text[:160]}')
            return 1
        j = r.json() or []
        rows += j
        if len(j) < 1000:
            break
        off += 1000
    un = [x for x in rows
          if not (isinstance(x.get('audit'), dict)
                  and isinstance(x['audit'].get('void'), dict))]
    print(f'\n  VOID receipts {len(rows)}, without a reason {len(un)}')
    print(f'  (their reasons were never stored -- see the module docstring; '
          f'this list is a census, not a work queue)')
    for x in un[:limit]:
        print(f'    id={x["id"]:<9} {x["game_date"]} {x["sport"]:<6} '
              f'{x["surface"]:<12} {str(x.get("pick_label"))[:34]}')
    if len(un) > limit:
        print(f'    ... and {len(un) - limit} more')
    return 0


def record(rid: int, reason: str, by: str, extra: dict | None,
           apply: bool) -> int:
    row = read(rid)
    if row is None:
        print(f'  receipt {rid} not found')
        return 1
    print(f'\n  receipt {rid}  {row["game_date"]} {row["sport"]} '
          f'{row["surface"]}/{row["market"]}')
    print(f'    {row.get("pick_label")}  line={row.get("pick_line")} '
          f'odds={row.get("pick_odds")}')
    print(f'    result={row.get("result")!r}  matchup={row.get("matchup")}')
    if str(row.get('result') or '').strip().lower() not in ('void', 'voided'):
        print('    REFUSING: this receipt is not VOID. This tool records the '
              'reason for a void that already happened; it does not void '
              'anything.')
        return 1
    aud = row.get('audit') if isinstance(row.get('audit'), dict) else {}
    if isinstance(aud.get('void'), dict):
        print(f'    already explained: {aud["void"].get("reason", "")[:90]}')
        return 0
    new = dict(aud)
    v = {'at': dt.datetime.now(dt.timezone.utc).isoformat(), 'by': by,
         'reason': reason}
    if extra:
        v.update({k: x for k, x in extra.items() if k not in v})
    new['void'] = v
    print(f'    would record: {reason[:110]}...')
    if not apply:
        print('\n  DRY RUN -- re-run with --apply')
        return 0
    requests.patch(f'{SB}/rest/v1/public_receipts', headers=H_W, timeout=40,
                   params={'id': f'eq.{rid}'}, json={'audit': new})
    back = read(rid)
    got = ((back or {}).get('audit') or {}).get('void')
    ok = isinstance(got, dict) and str(got.get('reason') or '').strip()
    print(f'\n  reason recorded: {bool(ok)}')
    if not ok:
        print('    REFUSED. `audit` is still set-once for this row, which '
              'means migration 20261206c is NOT applied yet. See '
              'supabase/migrations/_apply_20261206c_receipt_audit_admits_a_'
              'void_reason.md')
        return 1
    # Nothing else may have moved -- the trigger enforces it, and this
    # asserts it rather than assuming it.
    for col in ('pick_label', 'pick_line', 'pick_odds', 'result', 'market'):
        if back.get(col) != row.get(col):
            print(f'    !! {col} CHANGED {row.get(col)!r} -> '
                  f'{back.get(col)!r} -- investigate immediately')
            return 1
    print('    and pick_label / pick_line / pick_odds / result / market are '
          'unchanged')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--id', type=int, default=None)
    ap.add_argument('--reason', default=None)
    ap.add_argument('--by', default='record_void_reason')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--list', action='store_true',
                    help='census of voids carrying no reason')
    a = ap.parse_args()
    if not (SB and KEY):
        print('no SUPABASE env'); return 2
    if a.list:
        return list_unexplained()
    if a.id is None:
        rc = 0
        for rid, spec in KNOWN.items():
            rc |= record(rid, spec['reason'], spec['by'], spec.get('extra'),
                         a.apply)
        return rc
    if a.id in KNOWN and not a.reason:
        s = KNOWN[a.id]
        return record(a.id, s['reason'], s['by'], s.get('extra'), a.apply)
    if not a.reason:
        print('  --reason is required for a receipt that is not in KNOWN. '
              'Do NOT invent one: if the reason is not known, leave the '
              'field empty (see the module docstring).')
        return 2
    return record(a.id, a.reason, a.by, None, a.apply)


if __name__ == '__main__':
    sys.exit(main())
