#!/usr/bin/env python3
"""Every void goes through receipt_void, and the trigger admits its reason.

== WHY (2026-12-06, B307) ================================================
A published receipt's line is immutable, so a VOID is the only remedy a
receipt has. That makes `audit.void` the record of every correction this
table has ever made. Measured over all 81,000 rows:

    VOID receipts                        1,048
    carrying an audit.void reason            0
    `void` key anywhere in the table         0

Two causes:
  1. FOURTEEN of the fifteen committed void writers never composed a
     reason -- they PATCH `{'result': 'VOID'}` and nothing else. Only
     `normalize_card_receipt_anchor` ever built one.
  2. `freeze_receipt_identity` makes `audit` SET-ONCE and 74.6% of rows
     carry an audit from insert, so that one writer's reason was REFUSED
     -- and PostgREST answered 200. It confirmed `result == 'VOID'` and
     printed success, because nothing checked the half that failed.

My own first note on this said "five writers compose a reason". That was
wrong in both directions: only one ever did, and there were fifteen
writers, not seven. The count came from a grep narrow enough to miss
`'result': GRADE` and `'result': VOID`. Hence the DISCOVERY check below,
which finds writers by behaviour rather than by a list I maintain by
hand.

== WHAT THIS SUITE DEFENDS ===============================================
  * No committed file PATCHes a receipt to VOID on its own -- fifteen
    copies of one PATCH is why one bug was in all fifteen
    ([[feedback_fix_every_writer_to_the_table]]).
  * receipt_void reports `ok` and `reason_ok` SEPARATELY, so "voided but
    unexplained" can never print as success again.
  * 20261206c admits exactly one new thing and keeps audit set-once
    otherwise -- a freely mutable audit lets a receipt be re-narrated.

    python test_void_records_a_reason.py
    python test_void_records_a_reason.py --self-test
    python test_void_records_a_reason.py --live     # needs 20261206c
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIG = (HERE.parent / 'supabase' / 'migrations'
       / '20261206c_receipt_audit_admits_a_void_reason.sql')

#: The fifteen writers found 2026-12-06. Named so a regression in any ONE
#: is reported by name, not hidden in a count.
WRITERS = [
    'receipt_divergence.py',
    'dedupe_duplicate_receipts.py',
    'dedupe_card_same_bet_twice.py',
    'apply_ml_juice_cap_to_card.py',
    'repair_reconciled_card_item_identity.py',
    'normalize_card_receipt_anchor.py',
    'reconcile_stale_side_receipts.py',
    'replace_bare_spread_receipts.py',
    'resync_pregame_receipts.py',
    'void_card_duplicate_bet_receipts.py',
    'void_juiced_ml_read_receipts.py',
    'void_no_play_read_receipts.py',
    'void_superseded_read_receipts.py',
    'void_superseded_ufc_receipts.py',
    'void_ungradeable_lineless_receipts.py',
]

#: Payload shapes that set a receipt's result to VOID.
_VOID_PAYLOAD = re.compile(
    r"""['"]result['"]\s*:\s*(?:['"]VOID['"]|['"]voided?['"]|VOID\b|GRADE\b)""",
    re.I)

_fails: list[str] = []


def ck(cond: bool, label: str) -> None:
    print(('  ok   ' if cond else '  FAIL ') + label)
    if not cond:
        _fails.append(label)


VOID_WORDS = ('void', 'voided')
VOID_NAMES = ('VOID', 'GRADE')


def _is_void_value(node) -> bool:
    import ast
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip().lower() in VOID_WORDS
    # `'result': VOID` / `'result': GRADE` -- the two spellings my first
    # grep missed, which is how I under-counted the writers at seven.
    return isinstance(node, ast.Name) and node.id in VOID_NAMES


def _dict_sets_void(node) -> bool:
    import ast
    if not isinstance(node, ast.Dict):
        return False
    for k, v in zip(node.keys, node.values):
        if (isinstance(k, ast.Constant) and k.value == 'result'
                and _is_void_value(v)):
            return True
    return False


def _unwrap_payload(node, assigns: dict):
    """The dict a payload expression ultimately refers to, or None.

    Handles the three shapes in this tree: a dict literal, `json.dumps(
    {...})`, and a Name assigned a dict literal earlier in the file.
    """
    import ast
    if isinstance(node, ast.Dict):
        return node
    if isinstance(node, ast.Call):
        if node.args:
            return _unwrap_payload(node.args[0], assigns)
        return None
    if isinstance(node, ast.Name):
        return assigns.get(node.id)
    return None


def raw_void_patch(src: str) -> bool:
    """Does this file PATCH a receipt to VOID without the shared writer?

    AST, not text. A text scan cannot tell the payload from a comment
    quoting it, and stripping strings to remove the prose also removes
    the payload -- the keys and values ARE strings. The parse ignores
    comments structurally and keeps the dict.

    Shape-based on purpose: a hand-kept list of writers is exactly what
    let this run across fifteen files unnoticed.
    """
    import ast
    if 'public_receipts' not in src:
        return False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return False
    assigns: dict = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    assigns[t.id] = n.value
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == 'patch'):
            continue
        # THE TABLE IS CHECKED PER CALL, not per file. The file-level form
        # flagged resolve_game_results.py, whose Void PATCH goes to
        # mlb_pipeline_props and which merely mentions public_receipts
        # elsewhere. A rule that cries wolf on a correct file gets
        # switched off ([[feedback_a_guards_blast_radius]]).
        seg = ast.get_source_segment(src, n) or ''
        if 'public_receipts' not in seg:
            continue
        for kw in n.keywords:
            if kw.arg not in ('json', 'data'):
                continue
            if _dict_sets_void(_unwrap_payload(kw.value, assigns)):
                return True
    return False


def candidates() -> list[Path]:
    out = []
    for f in sorted(HERE.glob('*.py')):
        n = f.name
        if n.startswith('_') or n.startswith('test_'):
            continue            # scratch (gitignored) and the suites
        if n in ('receipt_void.py', 'card_summaries.py'):
            continue            # the helper itself, and a test fixture
        if n == Path(__file__).name:
            continue
        out.append(f)
    return out


def main() -> int:
    # --- the helper exists and keeps the two outcomes apart -----------
    hp = HERE / 'receipt_void.py'
    print('\n== receipt_void.py ==')
    ck(hp.exists(), 'receipt_void.py exists')
    h = hp.read_text(encoding='utf-8', errors='replace') if hp.exists() else ''
    ck("'reason_ok'" in h and "'ok'" in h,
       'the verdict carries `ok` and `reason_ok` separately')
    ck('def compose_audit' in h, 'compose_audit is a pure, testable function')
    ck("base['void'] = v" in h, 'the reason is written under the `void` key')
    ck("raise ValueError" in h, 'an empty reason is refused before any IO')
    ck('VOIDED BUT UNEXPLAINED' in h,
       'the refused-reason case has its own loud wording')

    # --- every known writer delegates --------------------------------
    print('\n== the fifteen writers delegate ==')
    for name in WRITERS:
        f = HERE / name
        if not f.exists():
            ck(False, f'writer missing from the tree: {name}')
            continue
        src = f.read_text(encoding='utf-8', errors='replace')
        ck('from receipt_void import void_receipt' in src,
           f'{name} imports the shared writer')

    # --- and nothing else rolls its own ------------------------------
    print('\n== discovery: no file PATCHes a receipt to VOID itself ==')
    rogue = [f.name for f in candidates()
             if raw_void_patch(f.read_text(encoding='utf-8', errors='replace'))]
    ck(not rogue,
       f'no raw VOID PATCH outside receipt_void'
       + (f' -- found {rogue}' if rogue else ''))

    # --- the migration says exactly what it should -------------------
    print('\n== 20261206c ==')
    ck(MIG.exists(), '20261206c exists')
    m = MIG.read_text(encoding='utf-8', errors='replace') if MIG.exists() else ''
    ck('CREATE OR REPLACE FUNCTION public.freeze_receipt_identity' in m,
       'it replaces freeze_receipt_identity')
    for col in ('NEW.pick_label    := OLD.pick_label;',
                'NEW.pick_side     := OLD.pick_side;',
                'NEW.pick_line     := OLD.pick_line;',
                'NEW.published_at  := OLD.published_at;',
                'NEW.source_id     := OLD.source_id;'):
        ck(col in m, f'the identity freeze is carried over: {col.split()[0]}'
                     f' {col.split(":=")[0].strip()}')
    ck("(NEW.audit - 'void') = (OLD.audit - 'void')" in m,
       'nothing but the `void` key may move')
    ck("(OLD.audit -> 'void') IS NULL" in m,
       'the reason itself is set-once -- an existing one cannot be rewritten')
    ck("lower(COALESCE(NEW.result, '')) = 'void'" in m,
       'only a VOID row may gain a reason')
    ck("COALESCE(NEW.audit -> 'void' ->> 'reason', '') <> ''" in m,
       'and the reason must be non-empty')
    ck(m.count("jsonb_typeof") >= 3,
       'jsonb_typeof guards both sides before the `-` operator (it raises '
       'on a scalar, and a throwing trigger blocks the grade)')
    ck('NEW.audit := OLD.audit;' in m,
       'the set-once fallback is still there for every other case')
    ck('NOTIFY' not in m, 'no NOTIFY (project rule)')
    ck(not re.search(r'^\s*(BEGIN|COMMIT)\s*;', m, re.M),
       'no BEGIN/COMMIT')
    ck('ROLLBACK:' in m, 'a rollback path is documented')

    print()
    if _fails:
        print(f'{len(_fails)} FAILURE(S):')
        for f in _fails:
            print(f'  - {f}')
        return 1
    print('ALL PASS')
    return 0


def self_test() -> int:
    ck(raw_void_patch(
        "requests.patch(url + '/rest/v1/public_receipts', json={'result': 'VOID'})"),
       'a raw VOID PATCH is detected')
    ck(raw_void_patch(
        "requests.patch(u + '/rest/v1/public_receipts', json={'result': GRADE})"),
       "and the `'result': GRADE` spelling my first grep missed")
    ck(raw_void_patch(
        "requests.patch(u + '/rest/v1/public_receipts', data=json.dumps({'result': VOID}))"),
       "and the `'result': VOID` constant spelling")
    ck(not raw_void_patch(
        "# json={'result': 'VOID'} on public_receipts is forbidden\nx = 1"),
       'a COMMENT quoting the payload is not a violation')
    ck(not raw_void_patch(
        "s = \"public_receipts json={'result': 'VOID'}\"\nrequests.patch(s)"),
       'a STRING quoting the payload is not a violation')
    ck(not raw_void_patch(
        "from receipt_void import void_receipt\nvoid_receipt(1, 'r', 'b')  # public_receipts"),
       'delegating to the helper is not a violation')
    ck(not raw_void_patch("requests.patch(u + '/rest/v1/jerry_reads', json={'result': 'VOID'})"),
       'another table is not this rule')
    ck(not raw_void_patch("x = {'result': 'VOID'}  # no patch call at all"),
       'a payload with no PATCH is not a violation')
    ck(not raw_void_patch(
        "requests.patch(u + '/rest/v1/public_receipts', json={'result': 'WIN'})"),
       'a PATCH setting some other result is not this rule')
    _q = chr(39)
    _var = ('body = {' + _q + 'result' + _q + ': ' + _q + 'VOID' + _q
            + '}' + chr(10) + 'requests.patch(u + ' + _q
            + '/rest/v1/public_receipts' + _q + ', json=body)')
    ck(raw_void_patch(_var),
       'a payload built in a variable first is still detected')
    ck(not raw_void_patch('def f(:' + chr(10)),
       'an unparseable file is not reported as a violation')
    print()
    if _fails:
        print(f'{len(_fails)} SELF-TEST FAILURE(S)')
        for f in _fails:
            print(f'  - {f}')
        return 1
    print('SELF-TEST OK (11 checks)')
    return 0


def live() -> int:
    """Does the DEPLOYED trigger admit a reason? Asks the table, not the file."""
    import json as _json
    import os
    import requests
    for _p in (HERE / '.env', HERE.parent / '.env'):
        if _p.exists():
            for _l in _p.read_text(encoding='utf-8', errors='replace').split('\n'):
                if '=' in _l and not _l.lstrip().startswith('#'):
                    _k, _v = _l.split('=', 1)
                    os.environ.setdefault(_k.strip(), _v.strip())
    sb = os.environ.get('SUPABASE_URL')
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
           or os.environ.get('SUPABASE_KEY'))
    if not (sb and key):
        print('  -- no SUPABASE env; live section SKIPPED (not passed)')
        return 0
    h = {'apikey': key, 'Authorization': f'Bearer {key}'}
    rows, off = [], 0
    while True:
        r = requests.get(f'{sb}/rest/v1/public_receipts', headers=h, timeout=60,
                         params={'select': 'id,audit', 'result': 'eq.VOID',
                                 'order': 'id', 'offset': str(off),
                                 'limit': '1000'})
        if r.status_code != 200:
            print(f'  -- read failed {r.status_code}; live SKIPPED')
            return 0
        j = r.json() or []
        rows += j
        if len(j) < 1000:
            break
        off += 1000
    withr = [x for x in rows
             if isinstance(x.get('audit'), dict)
             and isinstance(x['audit'].get('void'), dict)]
    print(f'\n== live: {len(rows)} VOID receipts, {len(withr)} carry a reason ==')
    if not withr:
        print('  -- 0 carry a reason. Either 20261206c is not applied yet, or')
        print('     no void has been written since it was. UNDETERMINED, not')
        print('     a pass: this cannot distinguish the two.')
    else:
        ck(True, f'{len(withr)} void(s) carry a recorded reason -- the '
                 f'deployed trigger admits it')
        bad = [x['id'] for x in withr
               if not str(x['audit']['void'].get('reason') or '').strip()]
        ck(not bad, f'every recorded reason is non-empty (bad: {bad[:3]})')
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--live', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        sys.exit(self_test())
    rc = main()
    if a.live:
        live()
        if _fails:
            rc = 1
    sys.exit(rc)
