# -*- coding: utf-8 -*-
"""Delete the surplus ncaaf_game_results rows where one game is stored twice.

== WHY ===================================================================
`ncaaf_odds_pull` composes the primary key from team NAMES:

    game_id = f'ncaaf_{et_dt:%Y%m%d}_{away_c}_{home_c}'

and `_canonical_gid` falls back to the SOURCE'S RAW NAME when the resolver
misses -- deliberately, and documented: "If resolver misses a name, fall back
to the source's raw form so the game still lands ... Never drop a game due to
canonicalization."

Landing the game is right. Putting a *mutable* value in the key is not. Once
the alias is added, the same fixture canonicalises differently and composes a
DIFFERENT game_id, so `on_conflict=game_id` inserts a SECOND row instead of
updating the first. The measured timestamps show exactly that -- the raw-name
row written 2026-08-29T21:30 and its canonical twin 2026-08-30T17:15, one day
apart:

    ncaaf_20260905_VMI Keydets_Virginia Tech Hokies   sp=-55.5
    ncaaf_20260905_VMI Keydets_Virginia Tech          sp=-51.5
    ncaaf_20260905_VMI_Virginia Tech                  sp=-55.5

Measured season 2026: **20 fixtures stored more than once, 41 rows, so 21
surplus -- and all 21 are GRADED.** Unlike the NCAAB phantoms, these DO
double-count in the ATS and O/U records, and the twins carry different
spreads, so a pair can even grade to opposite sides.

27 rows also store a non-canonical team name outright
('Virginia Tech Hokies', 'Tarleton State Texans').

== THE KEEPER RULE, so no spread has to be judged correct ================
Rather than deciding which close is right, this deletes the row whose
IDENTITY is wrong:

  1. If some rows in the group store non-canonical names and others do not,
     keep the canonical-named row(s) and delete the raw-named ones -- those
     should never have existed.
  2. Else, if exactly one row's game_id date matches its own game_date, keep
     that one (the ET-anchored id) and delete the UTC-shifted twins.
  3. Otherwise REFUSE the group and print it for a human. Two canonical rows
     that disagree on the spread are not something a script should pick
     between ([[feedback_a_stale_line_beside_a_current_price]]).

Snapshots every row before deleting. Dry by default.

USAGE:
    python prune_ncaaf_duplicate_fixtures.py --season 2026            # dry
    python prune_ncaaf_duplicate_fixtures.py --season 2026 --apply
    python prune_ncaaf_duplicate_fixtures.py --self-test
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import json
import os
import re
import sys

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
load_dotenv()
SB = os.environ.get('SUPABASE_URL')
K = os.environ.get('SUPABASE_KEY')
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

_GID_DATE = re.compile(r'^ncaaf_(\d{8})_')


def gid_date(game_id: str):
    """'ncaaf_20260905_VMI_Virginia Tech' -> '2026-09-05', else None."""
    m = _GID_DATE.match(str(game_id or ''))
    if not m:
        return None
    s = m.group(1)
    try:
        return dt.date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
    except ValueError:
        return None


def choose(group: list, canonical) -> tuple[list, list, str]:
    """(keep, delete, reason). Pure -- --self-test drives it with literals.

    `canonical(name) -> bool`: True when the stored name IS the canonical
    name for that school.
    """
    if len(group) < 2:
        return list(group), [], 'not a duplicate'

    canon_ok = [g for g in group
                if canonical(g.get('away_team'))
                and canonical(g.get('home_team'))]
    raw = [g for g in group if g not in canon_ok]
    if canon_ok and raw:
        if len(canon_ok) == 1:
            return canon_ok, raw, 'kept the canonical-named row'
        # several canonical rows left -- fall through to the date rule over
        # just those, and never delete a canonical row in favour of a raw one
        group = canon_ok
        pre_raw = raw
    else:
        pre_raw = []

    dated = [g for g in group if gid_date(g.get('game_id')) == g.get('game_date')]
    if len(dated) == 1:
        others = [g for g in group if g is not dated[0]]
        return dated, others + pre_raw, ('kept the row whose game_id date '
                                         'matches game_date')
    if pre_raw and len(group) == 1:
        return group, pre_raw, 'kept the canonical-named row'
    return [], [], ('AMBIGUOUS: no single row is both canonical-named and '
                    'ET-dated; needs a human')


def _page(table: str, params: dict, cols: str) -> list:
    out: list = []
    off = 0
    while True:
        q = dict(params)
        q.update({'select': cols, 'limit': 1000, 'offset': off})
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=q,
                         timeout=60)
        if r.status_code != 200:
            print(f'  ! {table} HTTP {r.status_code}: {r.text[:200]}')
            return out
        c = r.json() or []
        if not isinstance(c, list) or not c:
            break
        out += c
        off += len(c)
        if len(c) < 1000:
            break
    return out


def _self_test() -> int:
    CANON = {'VMI', 'Virginia Tech', 'Georgia', 'Alabama', 'Oregon',
             'Portland State'}

    def canonical(n):
        return n in CANON

    cases = []
    cases.append(('a date is parsed out of a name full of underscores',
                  gid_date('ncaaf_20260905_VMI_Virginia Tech')
                  == '2026-09-05'))
    cases.append(('a non-ncaaf id yields no date',
                  gid_date('ncaab_20260905_A_B') is None
                  and gid_date('') is None and gid_date(None) is None))
    cases.append(('an impossible date is rejected, not guessed',
                  gid_date('ncaaf_20261345_A_B') is None))

    raw = {'game_id': 'ncaaf_20260905_VMI Keydets_Virginia Tech Hokies',
           'game_date': '2026-09-05', 'away_team': 'VMI Keydets',
           'home_team': 'Virginia Tech Hokies'}
    good = {'game_id': 'ncaaf_20260905_VMI_Virginia Tech',
            'game_date': '2026-09-05', 'away_team': 'VMI',
            'home_team': 'Virginia Tech'}
    keep, dele, why = choose([raw, good], canonical)
    cases.append(('the raw-named row is deleted, canonical kept',
                  keep == [good] and dele == [raw]))
    keep, dele, why = choose([good, raw], canonical)
    cases.append(('order does not matter', keep == [good] and dele == [raw]))

    # two canonical rows, one UTC-shifted date
    et = {'game_id': 'ncaaf_20260918_Portland State_Oregon',
          'game_date': '2026-09-18', 'away_team': 'Portland State',
          'home_team': 'Oregon'}
    utc = {'game_id': 'ncaaf_20260919_Portland State_Oregon',
           'game_date': '2026-09-18', 'away_team': 'Portland State',
           'home_team': 'Oregon'}
    keep, dele, why = choose([utc, et], canonical)
    cases.append(('the ET-dated row is kept over the UTC-shifted twin',
                  keep == [et] and dele == [utc]))

    # two canonical rows, BOTH self-consistent dates -> refuse
    g1 = {'game_id': 'ncaaf_20261010_Georgia_Alabama',
          'game_date': '2026-10-10', 'away_team': 'Georgia',
          'home_team': 'Alabama'}
    g2 = {'game_id': 'ncaaf_20261011_Georgia_Alabama',
          'game_date': '2026-10-11', 'away_team': 'Georgia',
          'home_team': 'Alabama'}
    keep, dele, why = choose([g1, g2], canonical)
    cases.append(('two self-consistent canonical rows are REFUSED, '
                  'not guessed', keep == [] and dele == [] and 'AMBIGUOUS' in why))

    keep, dele, why = choose([good], canonical)
    cases.append(('a single row is never deleted',
                  keep == [good] and dele == []))

    # three rows: two raw + one canonical
    raw2 = {'game_id': 'ncaaf_20260905_VMI Keydets_Virginia Tech',
            'game_date': '2026-09-05', 'away_team': 'VMI Keydets',
            'home_team': 'Virginia Tech'}
    keep, dele, why = choose([raw, raw2, good], canonical)
    cases.append(('both raw rows go, the canonical one stays',
                  keep == [good] and len(dele) == 2))

    cases.append(('a refused group deletes NOTHING',
                  choose([g1, g2], canonical)[1] == []))

    bad = [n for n, k in cases if not k]
    for n, k in cases:
        print(f'  {"PASS" if k else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--season', default='2026')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    from team_resolver import resolve_ncaaf_team, _get_cache
    canonicals = _get_cache()['canonicals']

    def canonical(n):
        return bool(n) and n in canonicals

    print(f'=== prune NCAAF duplicate fixtures · season {a.season} ===')
    rows = _page('ncaaf_game_results', {'season': f'eq.{a.season}'},
                 'game_id,game_date,away_team,home_team,away_score,'
                 'home_score,close_spread,close_total,spread_result,'
                 'total_result,run_line_result,week,updated_at')
    played = [g for g in rows if g.get('home_score') is not None
              and g.get('away_score') is not None]
    print(f'  rows {len(rows)} · played {len(played)}')
    noncanon = [g for g in played
                if not canonical(g['away_team'])
                or not canonical(g['home_team'])]
    print(f'  rows storing a NON-canonical team name: {len(noncanon)} '
          f'({sum(1 for g in noncanon if g.get("spread_result"))} graded)')

    groups = collections.defaultdict(list)
    for g in played:
        aw = resolve_ncaaf_team(g['away_team']) or g['away_team']
        hm = resolve_ncaaf_team(g['home_team']) or g['home_team']
        groups[(g['game_date'], aw, hm)].append(g)
    dups = {k: v for k, v in groups.items() if len(v) > 1}
    print(f'  fixtures stored more than once: {len(dups)} '
          f'({sum(len(v) for v in dups.values())} rows)')

    to_delete, ambiguous = [], []
    for k, v in sorted(dups.items()):
        keep, dele, why = choose(v, canonical)
        if not keep:
            ambiguous.append((k, v, why))
            continue
        for g in dele:
            to_delete.append((k, g, keep[0], why))

    print(f'\n  surplus rows this can remove: {len(to_delete)}')
    print(f'  groups REFUSED for a human:    {len(ambiguous)}')
    graded = sum(1 for _, g, _, _ in to_delete if g.get('spread_result'))
    print(f'  of the removable rows, graded on the spread: {graded}')

    for k, g, kept, why in to_delete:
        conflict = ''
        if g.get('close_spread') != kept.get('close_spread'):
            conflict = (f'   [twins disagree: sp {g.get("close_spread")} vs '
                        f'kept {kept.get("close_spread")}]')
        print(f'  [{"DEL" if a.apply else "DRY"}] {k[0]} {k[1][:20]:20s}@'
              f'{k[2][:20]:20s}')
        print(f'        drop  {str(g["game_id"])[:52]:52s} '
              f'sp={g.get("close_spread")} res={g.get("spread_result")}'
              f'{conflict}')
        print(f'        keep  {str(kept["game_id"])[:52]:52s} '
              f'sp={kept.get("close_spread")} res={kept.get("spread_result")}'
              f'   ({why})')

    for k, v, why in ambiguous:
        print(f'\n  ! REFUSED {k[0]} {k[1]} @ {k[2]} — {why}')
        for g in v:
            print(f'       {str(g["game_id"])[:54]:54s} '
                  f'date={g["game_date"]} sp={g.get("close_spread")} '
                  f'res={g.get("spread_result")} upd={str(g.get("updated_at"))[:19]}')

    if not a.apply:
        print(f'\n  {len(to_delete)} row(s) would be deleted. '
              f'pass --apply to delete')
        return 0
    if not to_delete:
        print('\n  nothing to delete.')
        return 0

    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    snap = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        f'_ncaaf_dupe_snapshot_{stamp}.json')
    with open(snap, 'w', encoding='utf-8') as f:
        json.dump([{'fixture': list(k), 'deleted': g, 'kept': kept}
                   for k, g, kept, _ in to_delete], f, indent=1)
    print(f'\n  snapshot written: {snap}')

    ok = 0
    for _k, g, _kept, _why in to_delete:
        r = requests.delete(
            f'{SB}/rest/v1/ncaaf_game_results', headers=H_WRITE,
            params={'game_id': f'eq.{g["game_id"]}'}, timeout=30)
        if r.status_code in (200, 204):
            ok += 1
        else:
            print(f'  ! {g["game_id"]} HTTP {r.status_code} {r.text[:120]}')
    print(f'  deleted {ok}/{len(to_delete)}')
    if ok:
        print('  NEXT: re-run the NCAAF ATS/OU record builders — these rows '
              'were double-counted in them.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
