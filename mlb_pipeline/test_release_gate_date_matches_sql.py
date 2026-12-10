#!/usr/bin/env python3
"""The release-gate activation date lives in TWO places. Keep them equal.

== 2026-12-10 · WHY A TEST AND NOT A COMMENT =============================
`RELEASE_GATE_ACTIVE_FROM` in owner_curation_lock.py decides whether the
PYTHON writers treat a card as released. The same date is a literal inside
`get_todays_sweat_card()` in
supabase/migrations/20261210a_sweat_card_release_gate.sql, because a SQL
function cannot import a Python constant.

Two copies of one rule is the defect this repo has paid for repeatedly, and
the migration's own header asks the reader to "move the one date literal
below AND RELEASE_GATE_ACTIVE_FROM ... together". An instruction in a
comment is not a mechanism. If they drift:

  * SQL date LATER than Python  -> the Sweat Card RPC keeps serving picks on
    a day the generators already consider unreleased. Unapproved plays reach
    users, which is the exact failure the gate exists to prevent.
  * SQL date EARLIER than Python -> the RPC holds a card the writers think is
    live, so the dashboard strips picks nobody can explain.

Both directions are silent. Neither shows up in any other test, because the
Python side has no idea the SQL exists.

This does NOT validate the SQL (no database here, and no driver -- there is
no psycopg2/asyncpg in this environment and no DDL RPC, which is why the
migration is applied by hand in the Supabase SQL editor). It checks the one
fact that spans the two files.
"""
from __future__ import annotations

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
SQL = (HERE.parent / 'supabase' / 'migrations'
       / '20261210a_sweat_card_release_gate.sql')

#: The comparison the gate turns on, e.g.
#: `released := (slate_date_et()::TEXT < '2026-12-11');`
#: Anchored on slate_date_et so a date mentioned in prose cannot match.
_CMP = re.compile(
    r"slate_date_et\(\)\s*::\s*TEXT\s*<\s*'(\d{4}-\d{2}-\d{2})'",
    re.IGNORECASE)


def main() -> int:
    fail = 0

    try:
        from owner_curation_lock import RELEASE_GATE_ACTIVE_FROM as PY_DATE
    except Exception as e:                                   # noqa: BLE001
        print(f'FAIL could not import RELEASE_GATE_ACTIVE_FROM: '
              f'{type(e).__name__}: {e}')
        return 1

    if not SQL.exists():
        print(f'FAIL migration not found: {SQL}')
        print('     If the gate was reverted, delete this test with it.')
        return 1

    raw = SQL.read_text(encoding='utf-8', errors='replace')

    # Check CODE, not prose. This file's header discusses SECURITY DEFINER
    # in order to say it is deliberately absent, and the VERIFY block quotes
    # key names -- matching either would make every check below a tautology.
    # First run of this test failed on exactly that.
    code_lines = []
    for ln in raw.splitlines():
        i = ln.find('--')
        code_lines.append(ln if i < 0 else ln[:i])
    txt = chr(10).join(code_lines)

    found = _CMP.findall(txt)

    if not found:
        print('FAIL no `slate_date_et()::TEXT < \'<date>\'` comparison in')
        print(f'     {SQL.name}')
        print('     The gate predicate was rewritten. Either restore the')
        print('     comparison or update this test to match the new shape --')
        print('     do NOT delete the check: it is the only thing tying the')
        print('     SQL date to the Python one.')
        return 1

    # More than one is fine only if they all agree; the VERIFY block at the
    # bottom of the migration is comments, and comments can hold the literal
    # too, so disagreement is what matters, not the count.
    uniq = sorted(set(found))
    if len(uniq) > 1:
        print(f'FAIL the migration contains DISAGREEING gate dates: {uniq}')
        fail += 1
    sql_date = uniq[0]

    if sql_date != PY_DATE:
        print('FAIL release-gate activation date has DRIFTED')
        print(f'     owner_curation_lock.RELEASE_GATE_ACTIVE_FROM = '
              f'{PY_DATE}')
        print(f'     {SQL.name} = {sql_date}')
        if sql_date > PY_DATE:
            print('     SQL is LATER: the RPC will serve picks on a day the')
            print('     generators treat as unreleased -- unapproved plays')
            print('     reach users. Fix this before anything else.')
        else:
            print('     SQL is EARLIER: the RPC will strip picks the writers')
            print('     believe are live, so the dashboard loses its card.')
        fail += 1
    else:
        print(f'  ok   gate date matches in both places ({PY_DATE})')

    # The strip must be an ALLOWLIST. A blocklist leaks the next pick field
    # somebody adds to generate_sweat_card.py.
    if 'jsonb_each' in txt and 'e.key IN (' in txt:
        print('  ok   held payload is built from an allowlist')
    else:
        print('FAIL the held payload is no longer built from an allowlist of')
        print('     kept keys. A blocklist silently leaks the next pick')
        print('     field added to the card payload.')
        fail += 1

    # The record must never be gated -- this is the point Andy chose.
    for key in ('yesterday_recap', 'tier_rates_30d'):
        if f"'{key}'" in txt:
            print(f'  ok   {key} is kept on a held card')
        else:
            print(f'FAIL {key} is NOT in the keep list. A held card would')
            print('     hide the record, which must never be gated.')
            fail += 1

    # SECURITY DEFINER would change the privilege model 20261021c relies on.
    if re.search(r'SECURITY\s+DEFINER', txt, re.IGNORECASE):
        print('FAIL the function declares SECURITY DEFINER. 20261021c states')
        print('     all four client RPCs run as SECURITY INVOKER with the')
        print('     CALLER privileges; changing that alters who can read')
        print('     jerry_cache through this path.')
        fail += 1
    else:
        print('  ok   no SECURITY DEFINER -- privilege model unchanged')

    print('FAILED' if fail else 'release gate SQL/Python agreement: OK')
    return 1 if fail else 0


if __name__ == '__main__':
    sys.exit(main())
