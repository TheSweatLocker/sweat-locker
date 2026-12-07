#!/usr/bin/env python3
"""Void a receipt AND record why -- confirming both landed.

== WHY THIS EXISTS (2026-12-06, B307) ====================================
A published receipt's line is immutable: a PATCH of `pick_line` returns
200 and keeps the old value. So a VOID is the only remedy a receipt has,
which makes `audit.void` the record of every correction this table has
ever made. Measured over all 81,000 rows:

    VOID receipts                        1,048
    carrying an audit.void reason            0
    `void` key anywhere in the table         0

Two causes, and the second is the one nobody could see:

  1. SIX of the seven committed void writers never composed a reason at
     all -- they PATCH `{'result': 'VOID'}` and nothing else. Only
     `normalize_card_receipt_anchor` ever built one.
  2. `freeze_receipt_identity` makes `audit` SET-ONCE, and 74.6% of rows
     carry an audit from insert, so that one writer's reason was REFUSED
     -- and PostgREST answered **200**. It confirmed `result == 'VOID'`
     on read-back and printed success, because nothing ever checked the
     half that failed.

`20261206c` admits the reason at the trigger. This module is the other
half: ONE writer for the whole table, which reports the two outcomes
SEPARATELY. A void whose reason was refused is a successful void and a
failed audit, and saying so is the entire point
([[feedback_a_check_must_see_its_own_remedy]]).

Seven call sites shared one bug because each had its own copy of the
PATCH. Changing one of them would have fixed one of them
([[feedback_fix_every_writer_to_the_table]]).

== USE ===================================================================
    from receipt_void import void_receipt

    r = void_receipt(5545826,
                     reason='both sides published; Cleveland side kept',
                     by='dedupe_card_same_bet_twice')
    if not r['ok']:
        ...                      # the void itself did not land
    if not r['reason_ok']:
        ...                      # voided, but unexplained -- SAY SO

`--self-test` exercises the composition and the verdict logic with no DB.
"""
from __future__ import annotations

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

#: Spellings that already mean "withdrawn". Matched case-insensitively.
VOID_WORDS = ('void', 'voided')

_SEL = 'id,result,graded_at,audit,surface,market,pick_label,game_date'


def is_void(result) -> bool:
    return str(result or '').strip().lower() in VOID_WORDS


def compose_audit(old_audit, reason: str, by: str, extra: dict | None = None,
                  now: dt.datetime | None = None) -> dict:
    """OLD audit plus a `void` key. Pure -- no IO, so it is testable.

    The trigger requires `audit - 'void'` to be UNCHANGED, so this copies
    the old blob rather than building a fresh one. A non-dict old audit
    (never seen: all 78,193 are objects) is treated as absent rather than
    merged, because merging into a scalar is not defined.
    """
    base = dict(old_audit) if isinstance(old_audit, dict) else {}
    v = {
        'at': (now or dt.datetime.now(dt.timezone.utc)).isoformat(),
        'by': by,
        'reason': reason,
    }
    if extra:
        v.update({k: x for k, x in extra.items() if k not in v})
    base['void'] = v
    return base


def verdict(before: dict, after: dict | None) -> dict:
    """What actually landed. Pure.

    `result_ok` and `reason_ok` are SEPARATE on purpose: the trigger can
    accept the void and refuse the reason, which is precisely the state
    that read as success for 1,048 rows.
    """
    if not after:
        return {'ok': False, 'reason_ok': False,
                'note': 'no row came back on read-back'}
    res_ok = is_void(after.get('result'))
    aud = after.get('audit')
    reason_ok = bool(isinstance(aud, dict)
                     and isinstance(aud.get('void'), dict)
                     and str(aud['void'].get('reason') or '').strip())
    note = ''
    if res_ok and not reason_ok:
        had = isinstance(before.get('audit'), dict) and before['audit']
        note = ('VOIDED BUT UNEXPLAINED - the audit.void reason was refused. '
                + ('This row already had an audit blob, so `audit` is '
                   'set-once for it: migration 20261206c must be applied '
                   '(B307).'
                   if had else
                   'This row had no audit, so the write should have been '
                   'allowed - investigate, do not ignore.'))
    elif not res_ok:
        note = (f'the void did not land: result is still '
                f'{after.get("result")!r}')
    return {'ok': res_ok, 'reason_ok': reason_ok, 'note': note}


def read_receipt(rid) -> dict | None:
    r = requests.get(f'{SB}/rest/v1/public_receipts', headers=H_R, timeout=30,
                     params={'id': f'eq.{rid}', 'select': _SEL})
    j = r.json() if r.status_code == 200 else []
    return j[0] if j else None


def void_receipt(rid, reason: str, by: str, extra: dict | None = None,
                 quiet: bool = False) -> dict:
    """Void receipt `rid` and record `reason`. Returns the verdict dict.

    Never raises on a refusal -- a caller that wants to stop reads `ok`.
    A reason is REQUIRED: the trigger rejects an empty one, and a void
    with no reason is the defect this module exists to end.
    """
    if not str(reason or '').strip():
        raise ValueError('void_receipt needs a reason -- an unexplained '
                         'void is exactly what B307 is about')
    before = read_receipt(rid)
    if before is None:
        out = {'ok': False, 'reason_ok': False, 'id': rid, 'http': None,
               'note': f'receipt {rid} not found'}
        if not quiet:
            print(f'    x void {rid}: {out["note"]}')
        return out
    if is_void(before.get('result')):
        out = {'ok': True, 'reason_ok': bool(
            isinstance(before.get('audit'), dict)
            and isinstance(before['audit'].get('void'), dict)),
            'id': rid, 'http': None, 'note': 'already void'}
        if not quiet:
            print(f'    - receipt {rid} already VOID'
                  + ('' if out['reason_ok'] else ' (no reason recorded)'))
        return out

    body = {
        'result': 'VOID',
        'graded_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        'audit': compose_audit(before.get('audit'), reason, by, extra),
    }
    p = requests.patch(f'{SB}/rest/v1/public_receipts', headers=H_W,
                       timeout=40, params={'id': f'eq.{rid}'}, json=body)
    # Read back with a fresh GET rather than trusting the PATCH echo: the
    # representation is produced by the same statement and has matched the
    # stored row so far, but a GET is the thing we actually want to assert.
    after = read_receipt(rid)
    out = verdict(before, after)
    out.update({'id': rid, 'http': p.status_code})
    if not quiet:
        tag = 'VOID' if out['ok'] else 'NOT VOIDED'
        rtag = 'reason recorded' if out['reason_ok'] else 'REASON REFUSED'
        print(f'    receipt {rid} -> {tag}, {rtag}  (HTTP {p.status_code})')
        if out['note']:
            print(f'      {out["note"]}')
    return out


def _self_test() -> int:
    fails = []

    def ck(c, label):
        print(('  ok   ' if c else '  FAIL ') + label)
        if not c:
            fails.append(label)

    now = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)

    # -- compose_audit preserves the rest of the blob exactly -----------
    old = {'call_verdict': 'BACK', 'side_convention': 'home'}
    got = compose_audit(old, 'because', 'tester', now=now)
    ck({k: v for k, v in got.items() if k != 'void'} == old,
       'compose_audit leaves every other key byte-identical '
       '(the trigger requires audit - void unchanged)')
    ck(got['void']['reason'] == 'because' and got['void']['by'] == 'tester',
       'the reason and the author are recorded')
    ck(got['void']['at'] == now.isoformat(), 'the timestamp is recorded')
    ck(old == {'call_verdict': 'BACK', 'side_convention': 'home'},
       'the caller\'s dict is not mutated')
    ck(compose_audit(None, 'r', 'b', now=now)['void']['reason'] == 'r',
       'a NULL old audit still produces a reason')
    ck('void' in compose_audit('scalar', 'r', 'b', now=now),
       'a non-object old audit is treated as absent, not merged')
    ck(compose_audit(old, 'r', 'b', extra={'receipt_kept': 7}, now=now
                     )['void']['receipt_kept'] == 7, 'extra fields pass through')
    ck(compose_audit(old, 'r', 'b', extra={'reason': 'hijack'}, now=now
                     )['void']['reason'] == 'r',
       'extra cannot overwrite the reason')

    # -- verdict separates the two outcomes ----------------------------
    before_with = {'audit': {'call_verdict': 'BACK'}}
    before_without = {'audit': None}
    v = verdict(before_with, {'result': 'VOID',
                              'audit': {'call_verdict': 'BACK'}})
    ck(v['ok'] and not v['reason_ok'],
       'voided + refused reason is ok=True, reason_ok=False -- NOT success')
    ck('20261206c' in v['note'],
       'and it names the migration when the row had an audit')
    v2 = verdict(before_without, {'result': 'VOID', 'audit': None})
    ck(v2['ok'] and not v2['reason_ok'] and 'investigate' in v2['note'],
       'a NULL-audit row refusing the reason is called out as unexpected')
    v3 = verdict(before_with, {'result': 'VOID', 'audit': {
        'call_verdict': 'BACK', 'void': {'reason': 'x', 'by': 'y'}}})
    ck(v3['ok'] and v3['reason_ok'] and not v3['note'], 'full success')
    v4 = verdict(before_with, {'result': None, 'audit': None})
    ck(not v4['ok'] and 'did not land' in v4['note'],
       'a refused void is reported as a refused void')
    v5 = verdict(before_with, {'result': 'VOID', 'audit': {
        'void': {'reason': '   '}}})
    ck(not v5['reason_ok'], 'a blank reason does not count as recorded')
    ck(not verdict(before_with, None)['ok'], 'no row back is a failure')

    # -- is_void ------------------------------------------------------
    ck(is_void('VOID') and is_void('void') and is_void(' Voided '),
       'is_void matches the spellings in the table')
    ck(not is_void('WIN') and not is_void(None) and not is_void(''),
       'and nothing else')

    # -- a reason is mandatory ----------------------------------------
    try:
        void_receipt(1, '', 'x')
        ck(False, 'an empty reason raises')
    except ValueError:
        ck(True, 'an empty reason raises before any IO')

    print()
    if fails:
        print(f'{len(fails)} SELF-TEST FAILURE(S)')
        for f in fails:
            print(f'  - {f}')
        return 1
    print('SELF-TEST OK (18 checks)')
    return 0


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        sys.exit(_self_test())
    print(__doc__)
