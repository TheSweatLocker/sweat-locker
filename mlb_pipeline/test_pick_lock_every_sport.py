"""One enforcement point for `primary_play`, and it covers every sport.

══ WHY THIS EXISTS ═══════════════════════════════════════════════════════
Andy: *"do the one composer per column fix"*.

Measured 2026-12-06: `primary_play` has **24 scheduled writers** plus a
composer per sport. They are not 24 composers -- they are one composer and
~23 post-hoc mutators, each doing read-modify-write and each
re-implementing whatever invariant it cares about. Miss one and it fails
silently, which is the single pattern behind most of that day:

    the .env guard          present in 407 files, missing from 3
    the NCAAB totals cap    in one of two composers
    `line` on a total       set by one writer, not the other
    repair_spread_labels    scheduled for 4 sports, not the 5th
    run_step.sh             on some workflow steps, not others
    the publication freeze  in 1 of 5 resolvers

A Python chokepoint cannot fix that class, because a writer forgetting to
call the chokepoint IS the bug. It has to live somewhere a writer cannot
forget -- and that already existed: `enforce_pick_lock()`, a BEFORE UPDATE
trigger that freezes a locked pick's SIDE, MARKET and TEAM while letting the
LINE track the market, logging refusals to `pick_lock_drift`.

IT WAS LIVE ON TWO SPORTS OF SIX. Over 11-25..12-06:

    NFL     29 picks, pick_locked_at set on 29  (100.0%)
    NCAAF   78 picks, pick_locked_at set on 70  ( 89.7%)
    NCAAB / NBA / NHL / MLB    no pick_locked_at column at all

That is exactly why re-running `ncaab_resolve_primary_play` mid-day rewrote
`primary_play` under 17 already-published NCAAB receipts. On NFL or NCAAF
the trigger would have refused it and logged the attempt.

`20261206a_pick_lock_every_sport.sql` adds the column to the four tables
that lack it, generalises the function to resolve each table's OWN
start-time column through `to_jsonb(OLD)`, and attaches the trigger.

This test pins the parts that can silently drift: that the migration names
all six sports in both CASE maps, that it attaches a trigger per table, that
the start-column map matches the LIVE schema, and that the Python
`_same_bet` reaches the same verdict as the trigger's SQL.

`--live` adds the schema and coverage checks that need the database.

Usage:
    python test_pick_lock_every_sport.py
    python test_pick_lock_every_sport.py --live
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIG = HERE.parent / 'supabase' / 'migrations' / \
    '20261206a_pick_lock_every_sport.sql'

SPORTS = ('NFL', 'NCAAF', 'NCAAB', 'NBA', 'NHL', 'MLB')
TABLES = {
    'NFL': 'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NCAAB': 'ncaab_game_context',
    'NBA': 'nba_game_context',
    'NHL': 'nhl_game_context',
    'MLB': 'mlb_game_context',
}
#: The start-time column each sport actually uses. ncaab's `game_time_et`
#: stores UTC despite its name (verified 1,369/1,369), so the trigger
#: compares it RAW. MLB has none -- it falls back to the ET date.
START_COL = {
    'NFL': 'kickoff_utc',
    'NCAAF': 'kickoff_utc',
    'NCAAB': 'game_time_et',
    'NBA': 'commence_time_utc',
    'NHL': 'commence_time',
    'MLB': None,
}


def _load_resolver():
    os.environ.setdefault('SUPABASE_URL', 'https://example.invalid')
    os.environ.setdefault('SUPABASE_KEY', 'test-key-not-used')
    spec = importlib.util.spec_from_file_location(
        'rpp', str(HERE / 'ncaab_resolve_primary_play.py'))
    m = importlib.util.module_from_spec(spec)
    sys.modules['rpp'] = m
    spec.loader.exec_module(m)
    return m


def static_cases() -> list:
    cases = []
    if not MIG.exists():
        return [(f'{MIG.name} exists', False)]
    sql = MIG.read_text(encoding='utf-8', errors='replace')

    # 1. every sport named in the sport CASE
    for s in SPORTS:
        if f"THEN '{s}'" not in sql:
            cases.append((f'sport CASE names {s}', False))
            break
    else:
        cases.append(('the sport CASE names all six sports', True))

    # 2. every table gets the column (the two that already had it are not
    #    re-added, so check only the four this migration adds)
    adds = set(re.findall(
        r'ALTER TABLE public\.(\w+)\s*\n?\s*ADD COLUMN IF NOT EXISTS '
        r'pick_locked_at', sql))
    want_adds = {TABLES[s] for s in ('NCAAB', 'NBA', 'NHL', 'MLB')}
    cases.append((f'adds pick_locked_at to the four tables lacking it '
                  f'({len(adds & want_adds)}/4)', want_adds <= adds))

    # 3. a trigger per table that lacked one
    trg = set(re.findall(r'CREATE TRIGGER \w+\s*\n?\s*BEFORE UPDATE ON '
                         r'public\.(\w+)', sql))
    cases.append((f'attaches a trigger to those four tables '
                  f'({len(trg & want_adds)}/4)', want_adds <= trg))

    # 4. the start-column map matches START_COL, and is read through jsonb
    #    rather than named directly (which would raise on tables lacking it)
    for s, col in START_COL.items():
        if col and f"THEN '{col}'" not in sql:
            cases.append((f'start column for {s} ({col}) is in the CASE',
                          False))
            break
    else:
        cases.append(('every sport\'s own start column is in the CASE', True))
    cases.append(('the start time is read through to_jsonb(OLD), not named '
                  'directly', 'to_jsonb(OLD) ->> start_col' in sql))
    cases.append(('MLB falls back to the ET date, since it has no start '
                  'timestamp', "'game_date')::date" in sql))

    # 5. the rules that must survive an edit
    cases.append(('a started game still freezes the NUMBER too',
                  'price is frozen' in sql))
    cases.append(('stamped-but-not-started still lets the line move',
                  'Same bet, new number' in sql))
    cases.append(('team comparison strips the LAST token, not the first',
                  r"regexp_replace(old_lbl, '\s+\S+$', '')" in sql))
    cases.append(('refusals are logged to pick_lock_drift',
                  sql.count('INSERT INTO public.pick_lock_drift') >= 2))

    # 6. the repo's hard rules for migrations.
    #    Checked against the CODE, not the comments: this file's own header
    #    explains why NOTIFY is omitted, and matching that sentence would
    #    fail a migration that is correct. Same self-match that made
    #    test_card_floor_zero_earned fail on a good file.
    code = '\n'.join(l.split('--', 1)[0] for l in sql.split('\n'))
    cases.append(('no NOTIFY pgrst in the SQL itself (it breaks the client)',
                  'NOTIFY pgrst' not in code))
    cases.append(('no BEGIN/COMMIT (a trailing failure must not roll back)',
                  not re.search(r'^\s*(BEGIN|COMMIT)\s*;', code, re.M | re.I)))
    # ...and prove the stripper actually strips, so this cannot pass vacuously
    cases.append(('the comment stripper works',
                  'ONE ENFORCEMENT POINT' in sql
                  and 'ONE ENFORCEMENT POINT' not in code))

    # 6b. ENFORCEMENT WITHOUT A STAMPER IS HALF A GUARD.
    # The trigger only protects a row that is STAMPED, or whose game has
    # already started. The auto-stamp was deliberately removed on 09-29
    # (stamping on first publish froze the whole NFL season at its September
    # state, 192 refused changes in one day), so a scheduled stamper decides
    # when. It covered NFL and NCAAF only, which left the four sports this
    # migration enforces on with no stamper at all -- a newly published
    # NCAAB pick would stay unprotected until tip, the exact window that
    # broke on 12-06. MLB is excluded on purpose: no start timestamp, so
    # nothing to compute `imminent` from.
    lk = (HERE / 'lock_football_slate.py')
    lsrc = lk.read_text(encoding='utf-8', errors='replace') if lk.exists() \
        else ''
    want_stamp = {'NFL', 'NCAAF', 'NCAAB', 'NBA', 'NHL'}
    cases.append(('the stamper serves every sport the trigger enforces on, '
                  'except MLB',
                  all(f"'{s}':" in lsrc for s in want_stamp)
                  and "'MLB':" not in lsrc.split('START_COL')[0]
                  .split('CTX_TABLE')[-1]))
    cases.append(('the stamper reads each sport\'s own start column, not a '
                  'hard-coded kickoff_utc',
                  'START_COL[sport]' in lsrc
                  and "_iso(g.get('kickoff_utc'))" not in lsrc))
    # and it has to be SCHEDULED, or it is the written-but-never-run trap
    wf = HERE.parent / '.github' / 'workflows'
    scheduled = set()
    for s in want_stamp:
        for p in wf.glob('*.y*ml'):
            t = p.read_text(encoding='utf-8', errors='replace')
            if 'lock_football_slate.py' in t and f'--sport {s}' in t:
                scheduled.add(s)
    cases.append((f'the stamper is scheduled for all five '
                  f'({len(scheduled)}/5: {sorted(scheduled)})',
                  scheduled == want_stamp))

    # 7. the Python verdict must match the SQL verdict
    rpp = _load_resolver()
    sb = rpp._same_bet
    pub = {'side': 'AWAY', 'type': 'ml', 'label': 'Kansas ML'}
    cases.append(('identical pick -> same bet', sb(dict(pub), pub)))
    cases.append(('line moved only -> same bet',
                  sb({'side': 'UNDER', 'type': 'total',
                      'label': 'Under 153.5'},
                     {'side': 'UNDER', 'type': 'total',
                      'label': 'Under 155.5'})))
    cases.append(('side flipped -> NOT the same bet',
                  not sb({'side': 'HOME', 'type': 'ml',
                          'label': 'Quinnipiac ML'},
                         {'side': 'AWAY', 'type': 'ml',
                          'label': 'Siena ML'})))
    cases.append(('market changed -> NOT the same bet',
                  not sb({'side': 'HOME', 'type': 'ml',
                          'label': 'Canisius ML'},
                         {'side': 'HOME', 'type': 'rl',
                          'label': 'Canisius +3.5'})))
    cases.append(('no pick against a published one -> NOT the same bet',
                  not sb({}, pub) and not sb(None, pub)))
    # the college-name trap the SQL comment calls out
    cases.append(('"Penn State -7" and "Penn Quakers -7" are DIFFERENT teams',
                  not sb({'side': 'HOME', 'type': 'rl',
                          'label': 'Penn State -7'},
                         {'side': 'HOME', 'type': 'rl',
                          'label': 'Penn Quakers -7'})))
    cases.append(('"Penn State -7" and "Penn State -3.5" are the same bet',
                  sb({'side': 'HOME', 'type': 'rl', 'label': 'Penn State -7'},
                     {'side': 'HOME', 'type': 'rl',
                      'label': 'Penn State -3.5'})))
    return cases


def live_cases() -> list:
    """Schema and coverage checks. Skipped without credentials."""
    import requests
    cases = []
    # Read .env FIRST. _load_resolver() setdefault's a placeholder URL so the
    # module can import offline, and setdefault means the real value can
    # never land afterwards -- so --live silently measured nothing and
    # reported the same 20/20 as the static run.
    _env = HERE / '.env'
    if _env.exists():
        for _l in _env.read_text().split('\n'):
            if '=' in _l and not _l.startswith('#'):
                _k, _v = _l.split('=', 1)
                _k, _v = _k.strip(), _v.strip()
                if _k in ('SUPABASE_URL', 'SUPABASE_KEY',
                          'SUPABASE_SERVICE_ROLE_KEY'):
                    os.environ[_k] = _v
    sb = os.environ.get('SUPABASE_URL')
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
           or os.environ.get('SUPABASE_KEY'))
    if not sb or not key or 'example.invalid' in sb:
        print('  (live checks skipped: no credentials)')
        return cases
    hdr = {'apikey': key, 'Authorization': f'Bearer {key}'}
    for sport, tbl in TABLES.items():
        try:
            r = requests.get(f'{sb.rstrip("/")}/rest/v1/{tbl}', headers=hdr,
                             params={'select': 'pick_locked_at', 'limit': '1'},
                             timeout=20)
            ok = r.status_code == 200
        except requests.exceptions.RequestException:
            ok = False
        cases.append((f'{tbl} exposes pick_locked_at', ok))
        col = START_COL[sport]
        if col:
            try:
                r = requests.get(f'{sb.rstrip("/")}/rest/v1/{tbl}',
                                 headers=hdr, timeout=20,
                                 params={'select': col, 'limit': '1'})
                ok2 = r.status_code == 200
            except requests.exceptions.RequestException:
                ok2 = False
            cases.append((f'{tbl} really has {col}', ok2))
    return cases


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--live', action='store_true',
                    help='also check the live schema (needs credentials)')
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:                                          # noqa: BLE001
        pass
    cases = static_cases()
    if a.live:
        cases += live_cases()
    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    if bad:
        print('  NOTE: a FAIL on a live check usually means migration '
              '20261206a has not been applied yet.')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
