# -*- coding: utf-8 -*-
"""A workflow must never call refresh_home_road_tendencies with a sport the
function raises on.

== WHY THIS EXISTS ======================================================
2026-12-01. Closing out the venue fix, its own apply doc told Andy to run

    select public.refresh_home_road_tendencies('NCAAB');

and the call failed:

    P0001  refresh_home_road_tendencies: unknown sport NCAAB

Measured against the live database: the function accepted NFL, NCAAF and
NBA, and raised on NCAAB and NHL. `nhl_team_home_road_tendencies` returned
404 -- it did not exist. So 20261107a, which adds both sports to the CASE
and builds the NHL view, had never been applied at all, 24 days after it was
written.

Two pipelines were calling it the whole time. Both threw the HTTP status
away, so a 400 and a 204 were indistinguishable from the log -- and the NHL
Trends & Tendencies panel, which was the entire point of 20261107a (Andy:
"no sitaional records"), never rendered once.

Three separate things had to be true for that to last 24 days:
  a) the migration silently did not apply (it ends with a NOTIFY, which
     makes success and failure look identical in Andy's SQL client),
  b) the call sites discarded the response status, and
  c) nothing in the repo asserted that a called sport is a covered sport.

(b) is fixed in the two workflows. This file fixes (c): it is the cheap,
offline check that would have caught the whole thing on day one.

WHAT IS PINNED
  1. Every sport any workflow passes to refresh_home_road_tendencies
     appears in the newest migration that defines the function.
  2. Every sport in that CASE has a matview CREATEd somewhere in
     supabase/migrations -- a branch pointing at a view nobody built is the
     same outage wearing a different hat.

     KNOWN LIMIT, found by mutation-testing this file: check 2 proves a view
     was WRITTEN, never that it was APPLIED. 20261107a sits in the repo with
     a CREATE for nhl_team_home_road_tendencies and was never run, so this
     check passed for 24 days while the view did not exist. No file-based
     test can close that gap -- only a live probe can, which is why both
     call sites must fail on the HTTP status (check 3). Check 3 is the one
     that would actually have caught this outage; check 2 only catches a
     sport wired up before its view is written.
  3. Both call sites check the HTTP status. A step that discards it turns
     the next missing sport back into a silent no-op.
  4. The migration defining the function carries no `NOTIFY pgrst`
     statement, because that is what made the 11-07 outcome unreadable.

This reads FILES, not the database: a repo invariant, so it gates CI with no
network and no credentials, and a failure is always a real regression.

USAGE
    python test_tendencies_refresh_covers_every_sport.py
"""
from __future__ import annotations

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MIG = os.path.join(ROOT, 'supabase', 'migrations')
WF = os.path.join(ROOT, '.github', 'workflows')

FN = 'refresh_home_road_tendencies'
FAILS: list[str] = []


def fail(name: str, msg: str) -> None:
    FAILS.append(f'{name}: {msg}')


def _read(path: str) -> str:
    with open(path, encoding='utf-8', errors='replace') as fh:
        return fh.read()


def _strip_sql_comments(sql: str) -> str:
    """A `--` line explaining why NOTIFY is absent must not read as a NOTIFY.
    That exact mistake fired once already in this family's generator."""
    return '\n'.join(ln for ln in sql.split('\n')
                     if not ln.lstrip().startswith('--'))


def _newest_defining_function() -> tuple[str | None, str]:
    """The migration that LAST defines the function wins at apply time, so
    that is the one to assert against -- not the first, and not 20261107a
    just because its name matches."""
    best, body = None, ''
    for fname in sorted(os.listdir(MIG)):
        if not fname.endswith('.sql'):
            continue
        sql = _read(os.path.join(MIG, fname))
        if re.search(r'CREATE\s+OR\s+REPLACE\s+FUNCTION\s+public\.' + FN,
                     sql, re.I):
            best, body = fname, sql
    return best, body


def _sports_in_case(sql: str) -> set[str]:
    body = _strip_sql_comments(sql)
    m = re.search(r'CREATE\s+OR\s+REPLACE\s+FUNCTION\s+public\.' + FN
                  + r'.*?END\s*\$fn\$\s*;', body, re.I | re.S)
    chunk = m.group(0) if m else body
    return {s.upper() for s in re.findall(r"WHEN\s+'([A-Z]+)'", chunk, re.I)}


def _workflow_calls() -> dict[str, set[str]]:
    """{workflow file: {sports it passes}} for every refresh call site."""
    out: dict[str, set[str]] = {}
    if not os.path.isdir(WF):
        return out
    for fname in sorted(os.listdir(WF)):
        if not fname.endswith(('.yml', '.yaml')):
            continue
        txt = _read(os.path.join(WF, fname))
        if FN not in txt:
            continue
        sports = {s.upper() for s in
                  re.findall(r'"p_sport"\s*:\s*"([A-Za-z]+)"', txt)}
        sports |= {s.upper() for s in
                   re.findall(r"'p_sport'\s*:\s*'([A-Za-z]+)'", txt)}
        if sports:
            out[fname] = sports
    return out


def _views_created() -> set[str]:
    out = set()
    for fname in sorted(os.listdir(MIG)):
        if not fname.endswith('.sql'):
            continue
        body = _strip_sql_comments(_read(os.path.join(MIG, fname)))
        for m in re.finditer(
                r'CREATE\s+MATERIALIZED\s+VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?'
                r'public\.([a-z_]+)_team_home_road_tendencies', body, re.I):
            out.add(m.group(1).upper())
    return out


def test_every_called_sport_is_covered() -> None:
    name = 'called_sport_is_covered'
    mig, sql = _newest_defining_function()
    if not mig:
        fail(name, f'no migration defines public.{FN}')
        return
    covered = _sports_in_case(sql)
    if not covered:
        fail(name, f'{mig} defines {FN} but no WHEN branches were parsed')
        return
    calls = _workflow_calls()
    if not calls:
        fail(name, 'no workflow calls the refresh at all -- either the '
                   'call sites were deleted or the regex stopped matching, '
                   'and both make this test vacuous')
        return
    for wf, sports in sorted(calls.items()):
        for sp in sorted(sports):
            if sp not in covered:
                fail(name,
                     f'{wf} calls {FN}({sp}) but {mig} has no WHEN '
                     f"'{sp}' branch, so that call can only ever raise "
                     f'P0001. Covered: {sorted(covered)}')


def test_every_covered_sport_has_a_view() -> None:
    name = 'covered_sport_has_a_view'
    mig, sql = _newest_defining_function()
    if not mig:
        return
    built = _views_created()
    for sp in sorted(_sports_in_case(sql)):
        if sp not in built:
            fail(name,
                 f'{mig} refreshes {sp.lower()}_team_home_road_tendencies '
                 f'but no migration CREATEs it. A CASE branch pointing at a '
                 f'view nobody built fails exactly like a missing branch.')


def test_call_sites_check_the_status() -> None:
    """A bare `curl -s` with the body discarded is how this hid for 24 days."""
    name = 'call_sites_check_status'
    for wf, _ in sorted(_workflow_calls().items()):
        txt = _read(os.path.join(WF, wf))
        # Split on `- name:` at ANY indentation. Back-referencing the
        # captured indent (`\1`) looks tighter but fails open: when the next
        # step is indented differently the lookahead never matches, the chunk
        # runs to end-of-file, and a single unrelated step is reported as
        # containing every later call. That produced 3 phantom failures on
        # the first run of this very test.
        parts = re.split(r'\n(?= *- name:)', txt)
        for step in parts:
            # Key on the RPC URL, not a bare mention of the name. Several
            # steps carry a trailing `#` comment block that names the
            # function to explain what the NEXT step does, and a comment is
            # not a call site -- matching the name alone reported 3 such
            # steps as unhardened on the first run.
            if f'rpc/{FN}' not in step:
                continue
            has_code = ('%{http_code}' in step or 'http_code' in step)
            has_check = re.search(r'if\s+\[\s*"?\$\{?code', step) \
                or '::error::' in step
            if not (has_code and has_check):
                head = re.search(r'- name: *(.+)', step)
                fail(name,
                     f'{wf} step "{head.group(1).strip() if head else "?"}" '
                     f'calls {FN} without capturing %{{http_code}} and '
                     f'failing on it. A 400 and a 204 then look identical '
                     f'from the log, which is how the missing NCAAB/NHL '
                     f'branches went unheard for 24 days.')


def test_function_migration_has_no_notify() -> None:
    name = 'no_notify'
    mig, sql = _newest_defining_function()
    if not mig:
        return
    if 'NOTIFY' in _strip_sql_comments(sql).upper():
        fail(name,
             f'{mig} carries a NOTIFY statement. It makes Andy\'s SQL '
             f'client report 42P01 whether the migration succeeded or '
             f'failed -- which is why 20261107a sat unapplied for 24 days '
             f'without anyone being able to tell.')


def main() -> int:
    print('=== test_tendencies_refresh_covers_every_sport ===')
    for fn in (test_every_called_sport_is_covered,
               test_every_covered_sport_has_a_view,
               test_call_sites_check_the_status,
               test_function_migration_has_no_notify):
        try:
            fn()
        except Exception as e:                                 # noqa: BLE001
            fail(fn.__name__, f'raised {e!r}')
    mig, sql = _newest_defining_function()
    print(f'  function definition checked : {mig or "NONE FOUND"}')
    if mig:
        print(f'  sports covered              : '
              f'{sorted(_sports_in_case(sql))}')
    print(f'  views built in migrations   : {sorted(_views_created())}')
    for wf, sports in sorted(_workflow_calls().items()):
        print(f'  calls from {wf:<26} {sorted(sports)}')
    if FAILS:
        print('')
        for f in FAILS:
            print(f'  FAIL {f}')
        print('')
        print(f'  {len(FAILS)} failure(s)')
        return 1
    print('  all checks passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
