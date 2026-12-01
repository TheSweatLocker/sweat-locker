# -*- coding: utf-8 -*-
"""Which per-sport scripts are called for some sports and not others?

== WHY THIS EXISTS ======================================================
2026-12-01. Andy, three separate times in one evening:

  "why the fuck do we not have money flow if i see them on oddscrowd
   right now for totals?"
  "it seems like we cant fix ncaab even thought we know the issues"
  "this needs to stop repeating"

Every one of those traced to the same shape: a script that takes
--sport, invoked for some sports and silently not for others.

  write_line_snapshot.py    NBA, NHL          -- NCAAB missing, so its
                            newest staging row was 17h old while NBA/NHL
                            sat at 0.3h, and the archiver's 6h window
                            dropped it. Money flow read as "absent" on a
                            night the feed was showing it.
  archive_public_splits.py  not in the court/ice workflow at all, so a
                            7x-a-day scrape still produced a day-old
                            archive, because the archive is what every
                            consumer reads.
  fadereport_scraper.py     MLB, NCAAF, NHL   -- NCAAB missing, and fr_*
                            is the column NCAAB actually fills (2,751 of
                            3,590 archive total rows vs 974 for oc_*).
  cleatz_scraper.py         MLB, NCAAF, NHL   -- NCAAB missing.

archive_public_splits' own header documents the identical failure for NBA
on 11-07: "a hardcoded list of sports that silently stops being the set
of live sports". Finding these one at a time, each because Andy opened a
screen, is not a strategy -- it is the same lesson
audit_unscheduled_writers.py was written for, one level down. That one
asks "is this writer in ANY workflow?". This one asks "is it in a
workflow for EVERY sport that is live?".

== WHAT COUNTS AS A GAP =================================================
A gap needs BOTH halves to be true:

  the SCRIPT declares it supports the sport -- the sport's name appears
  in its source, which is where a SPORT_URL / SPORT_TABLE / CTX_TABLE
  map or an argparse `choices` list puts it; and
  the WORKFLOWS never invoke it for that sport, while sport_registry
  says the sport is live.

The first half is what makes this usable. Judging on "called for 2+
sports" alone reported 58 gaps, nearly all of them deliberate --
apply_chalk_cap.py and lock_football_slate.py are football by design and
have no NCAAB anything. A detector that cries wolf gets muted, and a
muted detector is the defect it was meant to catch
([[feedback_a_detector_must_know_the_intentional_case]],
[[feedback_a_detector_can_be_the_defect]]).

A script invoked for only one sport is listed and never failed on: one
sport is not evidence of intent either way.

`--sport ALL` counts as covering everything.

In-season is read from sport_registry, not hardcoded, so this cannot
itself go stale the way the lists it audits did.

Exit code 1 when a gap exists, so it can gate a nightly.

USAGE
    python audit_sport_coverage.py
    python audit_sport_coverage.py --json
"""
from __future__ import annotations
import argparse
import collections
import json
import os
import re
import sys
from pathlib import Path

import requests

_HERE = Path(__file__).resolve().parent
_WF = _HERE.parent / '.github' / 'workflows'

for _l in (_HERE / '.env').read_text().split('\n'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
     or os.environ['SUPABASE_KEY'])
H = {'apikey': K, 'Authorization': 'Bearer ' + K}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

#: `python foo.py ... --sport BAR`. The script and the sport may be
#: separated by other flags, so the sport is searched for on the same
#: logical command rather than immediately after the filename.
_CMD = re.compile(r'python3?\s+(-m\s+)?([A-Za-z0-9_./]+\.py)([^\n;&|]*)')
_SPORT = re.compile(r'--sport[= ]+([A-Za-z]+)')

#: Scripts whose --sport argument does not mean "run for this sport" --
#: they take it to SELECT or REPORT, so being called for one sport is the
#: whole job. Listed explicitly rather than guessed at by name.
_NOT_A_PIPELINE = {
    'sport_gate.py',            # gates a workflow; one sport by design
    'pull_status.py',
    'audit_sport_coverage.py',  # this file
}


def in_season() -> set:
    """Sports sport_registry currently marks live."""
    r = requests.get(f'{SB}/rest/v1/sport_registry', headers=H,
                     params={'select': '*'}, timeout=30)
    if r.status_code != 200:
        raise SystemExit(f'sport_registry HTTP {r.status_code}: '
                         f'{r.text[:200]}')
    rows = r.json() or []
    if not rows:
        raise SystemExit('sport_registry returned 0 rows. Refusing to '
                         'audit coverage against an empty set of live '
                         'sports, which would report every script clean.')
    cols = set(rows[0].keys())
    live = set()
    for row in rows:
        sport = str(row.get('sport') or row.get('sport_key') or '').upper()
        if not sport:
            continue
        on = None
        for c in ('in_season', 'is_active', 'active', 'enabled', 'live'):
            if c in cols and row.get(c) is not None:
                on = bool(row.get(c))
                break
        if on is None:
            st = str(row.get('state') or row.get('status') or '').lower()
            on = st in ('in_season', 'active', 'live', 'on')
        if on:
            live.add(sport)
    return live


SPORTS = ('MLB', 'NBA', 'NCAAB', 'NCAAF', 'NFL', 'NHL', 'UFC')


def supported(script: str) -> set:
    """Sports the script's own source mentions.

    A sport-universal script names its sports in a map or a `choices`
    list, so the token is present. A football-only script has no 'NCAAB'
    anywhere in it. Parsed rather than imported, because importing these
    modules reads .env and hits the database.
    """
    p = _HERE / script
    if not p.exists():
        return set()
    try:
        src = p.read_text(encoding='utf-8', errors='replace')
    except Exception:                                          # noqa: BLE001
        return set()
    out = set()
    for s in SPORTS:
        if re.search(r'''["']%s["']''' % s, src):
            out.add(s)
    return out


def scan() -> dict:
    """{script: {sport: [workflow, ...]}} from every workflow file."""
    out = collections.defaultdict(lambda: collections.defaultdict(set))
    for wf in sorted(_WF.glob('*.yml')):
        text = wf.read_text(encoding='utf-8', errors='replace')
        # Drop comment-only lines so a documented example is not read as
        # an invocation.
        body = '\n'.join(ln for ln in text.split('\n')
                         if not ln.lstrip().startswith('#'))
        for m in _CMD.finditer(body):
            script = os.path.basename(m.group(2))
            tail = m.group(3) or ''
            for sm in _SPORT.finditer(tail):
                out[script][sm.group(1).upper()].add(wf.name)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--only', metavar='SPORT',
                    help='fail ONLY on gaps affecting this sport. The full '
                         'report still prints. Without it the exit code '
                         'covers every sport, which is 26 known gaps in '
                         'other sports today -- a step that is red for a '
                         'backlog is a step nobody reads, so a pipeline '
                         'gates on its own sport and the rest stays '
                         'advisory.')
    a = ap.parse_args()

    live = in_season()
    calls = scan()
    print(f'workflows scanned: {len(list(_WF.glob("*.yml")))}')
    print(f'in-season sports (sport_registry): {", ".join(sorted(live))}')
    print(f'scripts invoked with --sport: {len(calls)}')
    print('')

    gaps, single, clean, unknown = [], [], [], []
    for script in sorted(calls):
        if script in _NOT_A_PIPELINE:
            continue
        sports = set(calls[script])
        if 'ALL' in sports:
            clean.append((script, sports, set()))
            continue
        sup = supported(script)
        if not sup:
            # The script names no sport at all, so it cannot be judged
            # by this method. Reported, never failed on.
            unknown.append((script, sports, set()))
            continue
        # Only a sport the script ITSELF supports, that is live, and that
        # no workflow ever calls it for.
        missing = (sup & live) - sports
        if len(sports) < 2:
            single.append((script, sports, missing))
        elif missing:
            gaps.append((script, sports, missing))
        else:
            clean.append((script, sports, missing))

    print('=' * 78)
    print(f'GAPS — called for 2+ sports, and NOT for an in-season one: '
          f'{len(gaps)}')
    print('=' * 78)
    for script, sports, missing in sorted(gaps,
                                          key=lambda x: -len(x[2])):
        print(f'  {script}')
        print(f'      called for : {", ".join(sorted(sports))}')
        print(f'      MISSING    : {", ".join(sorted(missing))}')
        wfs = sorted({w for s in sports for w in calls[script][s]})
        print(f'      in         : {", ".join(wfs)}')
        print(f'      supports   : '
              f'{", ".join(sorted(supported(script)))}')

    print('')
    print('=' * 78)
    print(f'ONE SPORT ONLY — not failed on, but worth a look: {len(single)}')
    print('=' * 78)
    for script, sports, missing in sorted(single):
        print(f'  {script:42s} only {", ".join(sorted(sports))}')

    print('')
    print('=' * 78)
    print(f'NAMES NO SPORT — cannot be judged this way: {len(unknown)}')
    print('=' * 78)
    for script, sports, _ in sorted(unknown):
        print(f'  {script:42s} called for {", ".join(sorted(sports))}')
    print('')
    print(f'covered for every sport they support: {len(clean)}')

    if a.json:
        print(json.dumps({
            'in_season': sorted(live),
            'gaps': [{'script': s, 'called_for': sorted(sp),
                      'missing': sorted(mi)} for s, sp, mi in gaps],
            'single': [{'script': s, 'called_for': sorted(sp)}
                       for s, sp, _ in single],
        }, indent=1))

    if a.only:
        want = a.only.upper()
        if want not in live:
            print('')
            print(f'--only {want}: not in season, nothing to gate on')
            return 0
        mine = [g for g in gaps if want in g[2]]
        print('')
        print('=' * 78)
        print(f'GATING ON {want}: {len(mine)} gap(s)')
        print('=' * 78)
        for script, sports, missing in mine:
            print(f'  {script}  — called for {", ".join(sorted(sports))}, '
                  f'never for {want}')
        if mine:
            print('')
            print(f'A script that supports {want} and is never invoked for '
                  f'it leaves {want} frozen while every consumer keeps '
                  f'quoting it as current.')
            return 1
        print(f'  none — every script that supports {want} is invoked '
              f'for it')
        return 0

    if gaps:
        print('')
        print('A sport-universal script that is never invoked for a live '
              'sport leaves that sport\'s table frozen while every '
              'consumer keeps quoting it as current.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
