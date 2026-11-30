# -*- coding: utf-8 -*-
"""Regression: a MASCOT must never resolve to a school, and an alias key
claimed by two schools must resolve to NEITHER.

== WHY THIS EXISTS (2026-11-29) ==========================================
Andy: "find the writer creating those phantom rows".

The writer is `resolve_ncaab_results.upsert_new_games`, and it was doing
exactly what it was told. Two independent defects fed it:

1. `load_alias_lookups` built `by_name` LAST-WRITE-WINS. Measured on the
   live `ncaab_team_aliases`: **58 keys claimed by 2+ different canonical
   teams**, every one a bare mascot carried in `alt_names` --

       'bulldogs' -> UNC Asheville     (claimed by 14 schools)
       'tigers'   -> Tennessee St.     (12)
       'wildcats' -> New Hampshire     (10)
       'eagles'   -> Eastern Michigan  (10)
       'panthers' -> FIU                (8)

2. `resolve_team` used ESPN's `name` field as its last fallback. `name` is
   the MASCOT ('Vikings'), not a school.

Together: a D-I team's exhibition against a non-D-I school -- whose espn_id
is absent from the alias table -- resolved the VISITOR to a random D-I
school, composed a game_id from it, and inserted a game that never
happened. Proven against the live ESPN payload:

    Lawrence Vikings            @ Green Bay        -> stored Portland St.
    Coast Guard Bears           @ Sacred Heart     -> stored Central Arkansas
    SUNY Old Westbury Panthers  @ Stony Brook      -> stored FIU
    Colorado College Tigers     @ Northern Colorado-> stored Tennessee St.
    Spring Hill Badgers         @ South Alabama    -> stored Wisconsin

**178 stored rows** season 2026-27 were created this way, across **60
teams**. None carries a line or a graded ATS/OU result, so the ATS record
is clean -- but `upsert_new_games` sets `season`, `home_win` and
`total_points`, so every one lands in a straight-up record:

    Tennessee St.         stored  1-14  ->  real 0-3
    Eastern Michigan      stored  5-11  ->  real 4-2
    Fairleigh Dickinson   stored  5-13  ->  real 3-4
    UNC Asheville         stored  2-16  ->  real 2-7

BOTH fixes are load-bearing, which the measurement proved: dropping only
the ambiguous keys would still have let 'badgers' -> Wisconsin through,
because that mascot is claimed by exactly ONE school. Dropping only the
`name` fallback would still leave 58 poisoned keys reachable from
`location`/`displayName`.

Regression guard, not a probe: both writers keep their own copy of this
code ([[feedback_a_second_name_matcher_was_aiming_wrong]]), so this test
asserts they build an IDENTICAL index.

    python test_ncaab_mascot_is_not_a_team.py
"""
from __future__ import annotations
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ncaab_backfill_results as B           # noqa: E402
import resolve_ncaab_results as R            # noqa: E402

#: Bare mascots that `alt_names` carries and that must resolve to NOTHING.
#: Each is claimed by 2+ schools on the live table.
AMBIGUOUS_MASCOTS = ('vikings', 'panthers', 'tigers', 'bulldogs', 'eagles',
                     'bears', 'wildcats', 'lancers', 'cougars', 'jaguars',
                     'hornets', 'lions', 'spartans', 'huskies')

#: ESPN team objects taken verbatim from the scoreboard payloads that
#: produced real phantom rows. `id` is absent from ncaab_team_aliases for
#: every one of them, which is exactly why the fallbacks were reached.
NON_D1_VISITORS = (
    {'id': '268', 'location': 'Lawrence', 'name': 'Vikings',
     'displayName': 'Lawrence Vikings', 'shortDisplayName': 'Lawrence'},
    {'id': '2757', 'location': 'Berry', 'name': 'Vikings',
     'displayName': 'Berry Vikings', 'shortDisplayName': 'Berry'},
    {'id': '2557', 'location': 'Coast Guard', 'name': 'Bears',
     'displayName': 'Coast Guard Bears', 'shortDisplayName': 'Coast Guard'},
    {'id': '16231', 'location': 'SUNY Old Westbury', 'name': 'Panthers',
     'displayName': 'SUNY Old Westbury Panthers',
     'shortDisplayName': 'Old Westbury'},
    {'id': '548', 'location': 'LaGrange', 'name': 'Panthers',
     'displayName': 'LaGrange Panthers', 'shortDisplayName': 'LaGrange'},
    {'id': '573', 'location': 'Mount Marty', 'name': 'Lancers',
     'displayName': 'Mount Marty Lancers', 'shortDisplayName': 'Mount Marty'},
    {'id': '411', 'location': 'Chapman', 'name': 'Panthers',
     'displayName': 'Chapman Panthers', 'shortDisplayName': 'Chapman'},
)

#: Real D-I teams, which must KEEP resolving. A fix that silences the
#: phantoms by resolving nothing is not a fix.
REAL_D1 = (
    ({'id': '2253', 'location': 'Green Bay', 'name': 'Phoenix',
      'displayName': 'Green Bay Phoenix'}, None),
    ({'location': 'Portland State', 'name': 'Vikings',
      'displayName': 'Portland State Vikings',
      'shortDisplayName': 'Portland St'}, 'Portland St.'),
)


def main() -> int:
    cases = []

    be_r, bn_r = R.load_alias_lookups()
    be_b, bn_b = B.load_alias_lookups()

    cases.append(('alias table is readable at all', bool(bn_r)))
    # Both writers keep their own copy of the loader; they must not drift.
    cases.append(('both writers build an IDENTICAL by_name index',
                  bn_r == bn_b))
    cases.append(('both writers build an IDENTICAL by_espn index',
                  be_r == be_b))

    for m in AMBIGUOUS_MASCOTS:
        cases.append((f'ambiguous mascot {m!r} is NOT a by_name key',
                      m not in bn_r))

    # The index must not silently collapse: a real school still resolves.
    for name in ('green bay', 'portland st.', 'fiu', 'tennessee st.'):
        cases.append((f'real school {name!r} still resolves',
                      bn_r.get(name) is not None))

    for t in NON_D1_VISITORS:
        got_r = R.resolve_team(t, be_r, bn_r)
        got_b = B.resolve_team(t, be_b, bn_b)
        cases.append((f'non-D-I {t["displayName"]!r} resolves to None '
                      f'(was {got_r!r})', got_r is None))
        cases.append((f'non-D-I {t["displayName"]!r} -> None in BOTH writers',
                      got_r is None and got_b is None))

    for t, want in REAL_D1:
        got = R.resolve_team(t, be_r, bn_r)
        if want is None:
            cases.append((f'real D-I {t["displayName"]!r} still resolves',
                          got is not None))
        else:
            cases.append((f'real D-I {t["displayName"]!r} -> {want!r} '
                          f'(got {got!r})', got == want))

    # The mascot field must not be consulted at all. A team object carrying
    # ONLY a poisoned mascot has no other route, so a hit here proves the
    # fallback is back.
    for m in ('Vikings', 'Panthers', 'Badgers', 'Grizzlies', 'Dragons'):
        t = {'name': m}
        cases.append((f'a team object with ONLY name={m!r} resolves to None',
                      R.resolve_team(t, be_r, bn_r) is None
                      and B.resolve_team(t, be_b, bn_b) is None))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
