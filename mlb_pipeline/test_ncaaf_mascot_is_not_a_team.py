# -*- coding: utf-8 -*-
"""Regression: an NCAAF bare MASCOT must resolve to nothing, and every real
school name must keep resolving.

== WHY THIS EXISTS (2026-11-29) ==========================================
Andy: "fix ncaaf too", after the same defect was found to have written 178
phantom NCAAB rows.

`team_resolver._build_ncaaf_cache` inserted every `nickname` inline on a
first-write-wins `_add`, into `by_key` as well as `by_nickname`. So a bare
mascot was an EXACT-match hit and resolved long before the guarded PASS 2
fallback ever ran. Measured before the fix: **16 of 16** bare mascots
tested resolved --

    Bulldogs -> Georgia        Tigers   -> LSU
    Vikings  -> Portland State Panthers -> Pittsburgh
    Aggies   -> Texas A&M      Bears    -> Central Arkansas

...and `alt_names` carries bare mascots too, so skipping the `nickname`
column alone was NOT enough: after the first pass 'Panthers' still resolved
to Ohio Dominican and 'Wolves' to West Georgia, both via alt_names.

The four ESPN readers also passed `team['name']` -- the MASCOT field -- as a
resolution candidate, which is how a mascot reached the resolver at all.

== WHY BOTH HALVES ======================================================
Ambiguity alone is not the whole bug: a mascot claimed by exactly ONE
school (e.g. 'Badgers') would still resolve a non-FBS visitor onto it. So
the readers stop asking, AND the index refuses to answer.

== THE GUARD THAT MATTERS ===============================================
`ncaaf_odds_pull._canonical_gid` falls back to the RAW name when the
resolver misses, and a raw-name `game_id` is what creates a duplicate row
(measured: 20 fixtures stored twice in season 2026, 21 surplus rows, all 21
graded). So a name that USED to resolve and now does not would make things
worse. Verified over every name stored in ncaaf_game_results and
ncaaf_game_context: **0 lost**.

    python test_ncaaf_mascot_is_not_a_team.py
"""
from __future__ import annotations
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# team_resolver reads SUPABASE_URL at call time and does NOT load .env
# itself, so without this the alias fetch raises MissingSchema on an empty
# base URL rather than reporting an unreadable table.
from dotenv import load_dotenv                              # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
load_dotenv()

from team_resolver import resolve_ncaaf_team, _get_cache   # noqa: E402

#: Bare mascots that must resolve to NOTHING. Each was measured resolving
#: to a real school before the fix.
BARE_MASCOTS = (
    'Tigers', 'Bulldogs', 'Wildcats', 'Eagles', 'Bears', 'Panthers',
    'Cougars', 'Lions', 'Spartans', 'Aggies', 'Rams', 'Hornets', 'Bison',
    'Mountaineers', 'Jaguars', 'Vikings', 'Wolves', 'RedHawks',
    'Great Danes', 'Trailblazers',
)

#: Real schools that must keep resolving. The second element is the expected
#: canonical name where it differs from the input, so a silent re-point is a
#: failure and not just a pass-through.
REAL_SCHOOLS = (
    ('Elon', 'Elon'),
    ('Pittsburgh', 'Pittsburgh'),
    ('Texas A&M', 'Texas A&M'),
    ('Miami (OH)', 'Miami (OH)'),
    ('Utah Tech', 'Utah Tech'),
    ('Newberry', 'Newberry'),
    ('Ohio Dominican', 'Ohio Dominican'),
    ('West Georgia', 'West Georgia'),
    ('Georgia', 'Georgia'),
    ('LSU', 'LSU'),
    ('Portland State', 'Portland State'),
    ('Virginia Tech', 'Virginia Tech'),
)

#: "TEAM MASCOT" strings, which the odds feed really sends. These MUST still
#: resolve -- they are the mascot-strip path (PASS 1), not the bare-nickname
#: path, and they are exactly what the duplicate rows came from.
SUFFIXED = (
    ('Virginia Tech Hokies', 'Virginia Tech'),
    ('VMI Keydets', 'VMI'),
    ('Citadel Bulldogs', 'The Citadel'),
    ('Tarleton State Texans', 'Tarleton State'),
    ('Idaho State Bengals', 'Idaho State'),
    ('Youngstown St Penguins', 'Youngstown State'),
    ('Florida International', 'FIU'),
)


def main() -> int:
    cases = []
    cache = _get_cache()
    cases.append(('alias cache is readable', bool(cache.get('by_key'))))
    amb = cache.get('ambiguous_nicknames')
    cases.append(('the cache reports which nicknames it refused',
                  isinstance(amb, set) and len(amb) > 0))

    for m in BARE_MASCOTS:
        got = resolve_ncaaf_team(m)
        cases.append((f'bare mascot {m!r} resolves to None (got {got!r})',
                      got is None))
        # and it must not be reachable as a raw key either, which is how it
        # used to win at the exact-match stage
        from team_resolver import _norm
        cases.append((f'bare mascot {m!r} is not a by_key entry',
                      _norm(m) not in cache['by_key']))

    for raw, want in REAL_SCHOOLS:
        got = resolve_ncaaf_team(raw)
        cases.append((f'school {raw!r} -> {want!r} (got {got!r})',
                      got == want))

    for raw, want in SUFFIXED:
        got = resolve_ncaaf_team(raw)
        cases.append((f'"TEAM MASCOT" {raw!r} -> {want!r} (got {got!r})',
                      got == want))

    # The ESPN readers must not offer the mascot field at all. Assert on the
    # source so a future edit that re-adds it is caught here.
    import re
    for fn in ('ncaaf_results_espn.py', 'ncaaf_team_game_stats_espn.py',
               'ncaaf_advanced_from_pbp.py', 'ncaaf_daily_dq_audit.py'):
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), fn)
        src = open(p, encoding='utf-8').read()
        # any candidate tuple that still lists the mascot field
        bad = re.search(r"\(\s*'?\"?(?:displayName|shortDisplayName)[^)]*"
                        r"['\"]name['\"]\s*\)", src)
        cases.append((f'{fn} no longer offers ESPN name (mascot) as a '
                      f'resolution candidate', bad is None))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
