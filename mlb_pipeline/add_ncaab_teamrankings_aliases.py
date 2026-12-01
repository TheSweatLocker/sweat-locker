# -*- coding: utf-8 -*-
"""Add the TeamRankings abbreviation spellings to ncaab_team_aliases.

== WHY (2026-11-30) =================================================
`team_season_trends` is written from TeamRankings, which abbreviates:
"UConn", "F Dickinson", "N Iowa", "CS Fullerton", "Texas So". 29 of its
367 NCAAB team names resolve to nothing, so every ATS / O-U / cover-rate
badge for those teams was simply absent from the game card. Andy compared
our Rider @ UConn card against Action Network and UConn's ATS record was
blank where theirs read 3-3.

Six more were worse than absent: before the qualifier guard added to
ncaab_team_resolver today, "Texas So" resolved to **Texas**, "Tenn Tech"
to **Tennessee**, "Georgia So" to **Georgia**, "Florida Intl" to
**Florida**, "Maryland ES" to **Maryland**, "SIU Edward" to **Southern
Illinois**. The guard turned those into refusals; this file turns the
refusals into correct answers.

== SAFETY ===========================================================
Every target canonical must already exist in ncaab_team_aliases, matched
EXACTLY. A target that is not found is reported and skipped, never
fuzzy-matched -- a wrong school is a wrong game
([[feedback_join_on_resolved_names_not_a_composed_key]]).

The alias is appended to alt_names only if it is not already present, and
the script refuses to add an alias that another canonical already claims.

  python add_ncaab_teamrankings_aliases.py            # dry run
  python add_ncaab_teamrankings_aliases.py --apply
"""
from __future__ import annotations
import argparse
import os
import sys
from pathlib import Path

import requests

for _l in open(Path(__file__).parent / '.env').read().split('\n'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

#: TeamRankings spelling -> canonical name, hand-checked one by one.
#: Each right-hand value must exist in ncaab_team_aliases.canonical_name.
MAP = {
    'Abl Christian': 'Abilene Christian',
    'CS Bakersfield': 'Cal St. Bakersfield',
    'CS Fullerton': 'Cal St. Fullerton',
    'CS Northridge': 'CSUN',
    'E Carolina': 'East Carolina',
    'E Tennessee St': 'East Tennessee St.',
    'F Dickinson': 'Fairleigh Dickinson',
    'Florida Intl': 'FIU',
    'Georgia So': 'Georgia Southern',
    'J Madison': 'James Madison',
    'Loyola Mymt': 'Loyola Marymount',
    'Maryland ES': 'Maryland Eastern Shore',
    'Middle Tenn': 'Middle Tennessee',
    'N Alabama': 'North Alabama',
    'N Florida': 'North Florida',
    'N Iowa': 'Northern Iowa',
    'N Texas': 'North Texas',
    'NC Asheville': 'UNC Asheville',
    'NC Greensboro': 'UNC Greensboro',
    'NC Wilmington': 'UNC Wilmington',
    'NW State': 'Northwestern St.',
    'S Alabama': 'South Alabama',
    'S Florida': 'South Florida',
    'S Utah': 'Southern Utah',
    'SIU Edward': 'SIUE',
    'Tenn Tech': 'Tennessee Tech',
    'Texas So': 'Texas Southern',
    'W Florida': 'West Florida',
    'W Georgia': 'West Georgia',
}

#: ══ 2026-12-01 · DIMERS SPELLINGS ═══════════════════════════════════
#: Added here rather than in a second script. The safety that matters is
#: in main() below -- target must exist EXACTLY, an alias another school
#: already claims is refused -- and a second copy of that logic is how
#: the dimers fetcher itself drifted for 2.5 months (see
#: pull_externals_ncaab.fetch_dimers). One implementation, two maps.
#:
#: Found by instrumenting the dimers fetcher to name the games it parsed
#: but could not resolve: of 52 valid game blocks on the cbb page today,
#: 47 resolved and 5 did not. Each target below was read off TODAY'S
#: slate, not assumed:
#:     'Virginia Military'    -> VMI
#:     'North Carolina State' -> N.C. State
#:     'Citadel'              -> The Citadel
#:     'Texas-Arlington'      -> UT Arlington
#: The fifth, 'New Haven @ Dixie State', is left alone deliberately: no
#: Utah Tech / Dixie State team is on our slate at all, so that refusal
#: is the resolver working. Dimers is also printing a name the school
#: dropped in 2022, which is its own reason not to alias it.
DIMERS_MAP = {
    'Virginia Military': 'VMI',
    'North Carolina State': 'N.C. State',
    'Citadel': 'The Citadel',
    'Texas-Arlington': 'UT Arlington',
}

MAP = {**MAP, **DIMERS_MAP}


def page(table, cols):
    out, off = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, timeout=120,
                         params={'select': cols, 'limit': 1000,
                                 'offset': off})
        if r.status_code != 200:
            raise SystemExit(f'{table} {r.status_code} {r.text[:200]}')
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()

    rows = page('ncaab_team_aliases',
                'canonical_name,alt_names,odds_api_name,kenpom_name,'
                'bart_name')
    by_canon = {r['canonical_name']: r for r in rows}
    print(f'ncaab_team_aliases rows: {len(rows)}')

    # which alias strings are already claimed, and by whom
    claimed = {}
    for r in rows:
        for fld in ('canonical_name', 'odds_api_name', 'kenpom_name',
                    'bart_name'):
            if r.get(fld):
                claimed.setdefault(str(r[fld]).strip().lower(),
                                   r['canonical_name'])
        for alt in (r.get('alt_names') or []):
            claimed.setdefault(str(alt).strip().lower(), r['canonical_name'])

    plan, missing, already, conflict = [], [], [], []
    for alias, canon in sorted(MAP.items()):
        if canon not in by_canon:
            missing.append((alias, canon))
            continue
        owner = claimed.get(alias.strip().lower())
        if owner == canon:
            already.append((alias, canon))
            continue
        if owner and owner != canon:
            conflict.append((alias, canon, owner))
            continue
        plan.append((alias, canon))

    print(f'\n  to add      {len(plan)}')
    print(f'  already     {len(already)}')
    print(f'  CONFLICT    {len(conflict)}')
    print(f'  NO CANONICAL{len(missing)}')

    if missing:
        print('\n  !! target canonical not found — NOT guessing, skipped:')
        for alias, canon in missing:
            print(f'     {alias:18s} -> {canon!r}')
    if conflict:
        print('\n  !! alias already claimed by a DIFFERENT school — skipped:')
        for alias, canon, owner in conflict:
            print(f'     {alias:18s} wanted {canon!r} but {owner!r} has it')
    if already:
        print(f'\n  already present: {[a for a, _ in already]}')

    print('\n  PLAN:')
    for alias, canon in plan:
        cur = by_canon[canon].get('alt_names') or []
        print(f'     {alias:18s} -> {canon:26s} '
              f'(alt_names {len(cur)} -> {len(cur) + 1})')

    if not a.apply:
        print('\n  DRY RUN — nothing written. Re-run with --apply.')
        return 0

    ok = fail = 0
    for alias, canon in plan:
        cur = list(by_canon[canon].get('alt_names') or [])
        cur.append(alias)
        r = requests.patch(
            f'{SB}/rest/v1/ncaab_team_aliases'
            f'?canonical_name=eq.{requests.utils.quote(canon, safe="")}',
            headers=H_WRITE, json={'alt_names': cur}, timeout=20)
        if r.status_code in (200, 204):
            ok += 1
        else:
            fail += 1
            print(f'  x {canon}: {r.status_code} {r.text[:140]}')
    print(f'\n  wrote {ok}, failed {fail}')
    return 1 if fail else 0


if __name__ == '__main__':
    raise SystemExit(main())
