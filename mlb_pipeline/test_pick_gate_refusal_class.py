#!/usr/bin/env python3
"""Pins WHICH pick-lock refusals are failures and which the rule makes.

== 2026-12-16 . WHY THIS EXISTS =========================================
apply_pick_gates_post_pass.py exited 1 on every refused write, under a
comment that said the refusal "cannot happen" because 20261206b admits it.
That is not what 20261206b does. The migration admits exactly ONE
transition -- ml -> rl/spread, same side, same team, nothing published,
game not started -- and its own blast-radius table records that it "keeps
refusing 542, including all 356 side-or-team changes on unpublished
picks". The single most common refusal in this pipeline is therefore one
the migration was WRITTEN to make.

Cost, measured from `workflow_heartbeat` 2026-12-10..12-16:

    workflow               red runs from this step
    nightly_cross_sport                        13
    mlb_grade_overnight                        12
    nfl_pipeline                                9
    nba_pipeline                                1
                                               --
                                               35

and the 12-16 21:42 run is the shape exactly: `pick_lock_drift` holds
"locked pick changed: side HOME->AWAY type rl->rl team ARI->NYJ", which
the trigger refused correctly, the pass scored as BLOCKED, and exited 1.

The remedy is NOT to admit the change -- it is refused for a reason. It is
to read the trigger's OWN recorded reason and classify. B307's point
survives intact: a refusal with no recorded reason, or a reason nothing
here recognises, is STILL a failure and still exits 1.

    python test_pick_gate_refusal_class.py
"""
from __future__ import annotations

import sys

import apply_pick_gates_post_pass as M

#: (reason text as enforce_pick_lock() actually writes it, expected?, note)
#: Every "real" string below was copied out of `pick_lock_drift` rather
#: than invented -- a test written against a guessed reason string proves
#: the guess, not the trigger.
CASES = [
    # -- refusals the live rule is SUPPOSED to make (exit 0) -------------
    ('locked pick changed: side HOME->AWAY type rl->rl team ARI->NYJ',
     True, 'real, 12-16 21:42 NFL -- the run that went red'),
    ('locked pick changed: side HOME->AWAY type rl->rl '
     'team Indiana Pacers->Golden State Warriors',
     True, 'real, 12-16 NBA'),
    ('locked pick changed: side OVER->UNDER type total->total '
     'team Over->Under',
     True, 'real, 38 rows in 3 days -- a total flipping sides'),
    ('locked pick changed: side HOME->AWAY type ml->spread '
     'team Stanford->Northern Colorado (de-risk refused: a side pick has '
     'already shipped - void the receipt, do not restate it)',
     True, 'real -- the de-risk AFTER publication'),
    ('game already started - price is frozen',
     True, 'real, 40 rows in 3 days'),

    # -- NOT expected: these must still exit 1 ---------------------------
    ('', False, 'no drift row at all -- the B307 unexplained refusal'),
    (None, False, 'a null reason is still unexplained'),
    ('something enforce_pick_lock has never said',
     False, 'an unrecognised reason must not pass as normal'),
    ('REFUSED stamp change - set sweat.allow_unlock in a SQL session to '
     'clear a lock deliberately',
     False, 'real -- but this is the UNLOCK dance being refused, which is '
            'a different writer misbehaving, not this pass being refused'),
    ('ADMITTED: heavy-ML de-risk ml->spread, same side, same team, '
     'nothing published yet',
     False, 'real -- an ADMITTED row beside a write that did not stick is '
            'a contradiction and must be loud'),
]


def main() -> int:
    bad = []
    print('== refusal classification ==')
    for reason, want, note in CASES:
        got, meaning = M._classify_refusal(reason or '')
        tag = 'ok  ' if got == want else 'FAIL'
        if got != want:
            bad.append(f'{reason!r}: expected expected={want}, got {got}')
        verb = 'exit 0, reported' if got else 'exit 1, FAILS the run'
        print(f'  {tag} {verb:22s} {str(reason)[:52]!r}')
        print(f'         ({note})')
        if got:
            print(f'         -> {meaning[:92]}')

    # The specific needles must win over the generic one, or a shipped
    # receipt gets reported as a plain side change and the operator is
    # told the wrong remedy.
    _shipped = ('locked pick changed: side HOME->AWAY type ml->spread team '
                'A->B (de-risk refused: a side pick has already shipped)')
    _, _m = M._classify_refusal(_shipped)
    if 'receipt shipped' not in _m:
        bad.append('the generic "locked pick changed" needle swallowed the '
                   'shipped-receipt reason; EXPECTED_REFUSALS is misordered')
    _, _m2 = M._classify_refusal('game already started - price is frozen')
    if 'DISAGREE' not in _m2:
        bad.append('the started reason no longer reports the map '
                   'disagreement, which is the finding inside it')

    # == MUTATION ==  with the classifier neutered, the 12-16 NFL run that
    # this fix turned green must go back to red. A test that passes
    # against both the fix and its absence proves nothing.
    print('\n== mutation: classifier always returns not-expected ==')
    _real = M._classify_refusal
    try:
        M._classify_refusal = lambda r: (False, 'mutated')
        regressed = sum(
            1 for reason, want, _ in CASES
            if want and not M._classify_refusal(reason or '')[0])
    finally:
        M._classify_refusal = _real
    print(f'  {regressed} of {sum(1 for c in CASES if c[1])} '
          f'expected-refusal cases go red under the mutation')
    if regressed != sum(1 for c in CASES if c[1]):
        bad.append('the mutation did not regress every expected case -- '
                   'this test is not actually exercising the classifier')

    # Pin the source, so the branch cannot be dropped without this failing.
    src = open(M.__file__, encoding='utf-8').read()
    for needed in ("grand['by_rule']",
                   'by_rule.append(',
                   'EXPECTED_REFUSALS',
                   'pick_lock_drift'):
        if needed not in src:
            bad.append(f'apply_pick_gates_post_pass.py no longer contains: '
                       f'{needed}')
    if "if grand['blocked']:" not in src:
        bad.append('the BLOCKED exit-1 path is gone -- an unexplained '
                   'refusal must still fail the run (B307)')

    print('\n' + '=' * 56)
    if bad:
        print(f'FAILED {len(bad)}')
        for b in bad:
            print(f'  - {b}')
        return 1
    print(f'all {len(CASES)} cases pass, mutation regresses every one of '
          f'them, source pins hold')
    return 0


if __name__ == '__main__':
    sys.exit(main())
