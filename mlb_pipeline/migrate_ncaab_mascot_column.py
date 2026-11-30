# -*- coding: utf-8 -*-
"""Move bare MASCOTS out of ncaab_team_aliases.alt_names into `mascot`.

== WHY ===================================================================
`alt_names` is one undifferentiated bag holding both names that IDENTIFY a
school ('Georgia St.', 'UMKC') and bare mascots ('Badgers') that identify
nothing. On 2026-11-29 that cost 180 fabricated rows in ncaab_game_results
([[feedback_ncaab_game_results_holds_fabricated_fixtures]]), and every one
of the table's 58 ambiguous keys came from this array -- 100%, no other
column contributed one.

Commit 09301c2e fixed the loaders by dropping keys claimed by 2+ schools.
That closes 58 of 197. The other 139 are claimed by exactly ONE school and
still resolve -- 'badgers'->Wisconsin, 'buckeyes'->Ohio St. Ambiguity
dropping is structurally blind to them; there is nothing ambiguous about
them. Once the strings live in their own column, no index built from
alt_names CAN key on a mascot.

Requires migration 20261130a (adds the `mascot` column).

== HOW A MASCOT IS IDENTIFIED (no guessing) ==============================
From a dictionary built out of data we already hold:

    ncaaf_team_aliases.nickname  +  nfl_team_aliases.mascot   = 418 strings

An alt_names entry is a mascot ONLY if its normalized form is in that
dictionary AND is not any real name anywhere in ncaab_team_aliases
(canonical_name / odds_api_name / kenpom_name / bart_name). The second
condition is what protects a school whose name happens to be a mascot word.
No edit distance, no heuristics, no substring matching.

== THE REGRESSION THAT GATES THE MOVE ====================================
Removing a string from alt_names could stop a LIVE name resolving, and in
NCAAF a name that stopped resolving would have composed a new game_id and
created duplicate rows rather than failing loudly
([[feedback_a_mutable_name_inside_the_primary_key]]). So before touching
anything, every distinct team name stored in ncaab_game_results,
ncaab_game_context and line_history is resolved twice: against the current
alias rows, and against simulated post-move rows. The move is REFUSED
unless the number that resolve now and would not afterwards is ZERO.

ncaab_team_resolver's mascot-strip path looks up the REMAINDER after
dropping trailing tokens, never the mascot itself, so 'Wisconsin Badgers'
resolves through 'wisconsin' and is unaffected. This script verifies that
claim on live data rather than trusting it.

== WHAT THIS WILL NOT DO =================================================
  * It never invents a mascot: a row with no mascot in alt_names is left
    alone, `mascot` stays NULL.
  * It refuses a row carrying 2+ distinct mascot candidates rather than
    picking one.
  * It never removes a string that is any school's real name.
  * It snapshots every pre-change row to JSON before the first PATCH
    ([[feedback_snapshot_before_the_mutation]]).

Dry by default.

USAGE:
    python migrate_ncaab_mascot_column.py                # dry run
    python migrate_ncaab_mascot_column.py --apply
    python migrate_ncaab_mascot_column.py --self-test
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
SB = (os.environ.get('SUPABASE_URL') or '').rstrip('/')
K = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
     or os.environ.get('SUPABASE_KEY') or '')
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

#: The NCAAB columns that hold a name identifying a school. A string equal to
#: one of these is never treated as a mascot, whatever the dictionary says.
NCAAB_NAME_FIELDS = ('canonical_name', 'odds_api_name', 'kenpom_name',
                     'bart_name')


def normalize(s) -> str:
    """Same deterministic key as ncaab_team_resolver.normalize.

    Duplicated rather than imported on purpose: that module raises on an
    empty alias read and loads module-level state, and this script must
    classify strings without standing a resolver up. The two are pinned
    together by a self-test case below.
    """
    s = str(s or '').strip().lower()
    if not s:
        return ''
    s = s.replace('&', ' and ')
    s = re.sub(r'\bsaint\b', 'st', s)
    s = re.sub(r'\bstate\b', 'st', s)
    s = re.sub(r'[^a-z0-9 ]', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def classify_row(alt_names, mascot_dict, real_names) -> tuple[list, list]:
    """(mascots_found, alt_names_kept). Pure, so --self-test drives it.

    `mascot_dict` and `real_names` are sets of NORMALIZED strings.
    """
    found, kept = [], []
    for a in (alt_names or []):
        n = normalize(a)
        if n and n in mascot_dict and n not in real_names:
            found.append(a)
        else:
            kept.append(a)
    return found, kept


def _page(table: str, cols: str, params: dict | None = None) -> list:
    out: list = []
    off = 0
    while True:
        q = dict(params or {})
        q.update({'select': cols, 'limit': 1000, 'offset': off})
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=q,
                         timeout=90)
        if r.status_code != 200:
            raise RuntimeError(f'{table} HTTP {r.status_code}: {r.text[:200]}')
        c = r.json() or []
        if not c:
            break
        out += c
        off += len(c)
        if len(c) < 1000:
            break
    return out


# ---------------------------------------------------------------- lookup sim
def _build_lookup(rows) -> tuple[dict, dict]:
    """(lookup, ambiguous) exactly as ncaab_team_resolver builds them."""
    lookup: dict[str, str] = {}
    ambiguous: dict[str, set] = {}
    for r in rows:
        canon = r.get('canonical_name')
        if not canon:
            continue
        keys = [r.get(f) for f in NCAAB_NAME_FIELDS]
        keys += list(r.get('alt_names') or [])
        for raw in keys:
            k = normalize(raw)
            if not k:
                continue
            if k in lookup and lookup[k] != canon:
                ambiguous.setdefault(k, {lookup[k]}).add(canon)
                continue
            lookup[k] = canon
    return lookup, ambiguous


def _suffix_claims_another(dropped: list, canon: str, lookup, ambiguous):
    for take in range(1, len(dropped) + 1):
        cand = ' '.join(dropped[:take])
        if cand in ambiguous:
            continue
        other = lookup.get(cand)
        if other and other != canon:
            return cand, other
    return None


def _resolve(name, lookup, ambiguous):
    """A faithful copy of ncaab_team_resolver.resolve against a given index.

    Needed because the regression check must run the SAME algorithm over two
    different indexes, and the real module holds one global index.
    """
    k = normalize(name)
    if not k or k in ambiguous:
        return None
    if k in lookup:
        return lookup[k]
    parts = k.split()
    for cut in range(1, min(4, len(parts))):
        cand = ' '.join(parts[:-cut])
        if cand in ambiguous:
            break
        if cand in lookup:
            canon = lookup[cand]
            if _suffix_claims_another(parts[-cut:], canon, lookup, ambiguous):
                return None
            return canon
    return None


#: One bounded request, never OFFSET paging. line_history is the biggest
#: table we have and the measured top IO consumer -- 643.5 GiB of reads, all
#: of it OFFSET paging or unindexed-column filters
#: ([[reference_io_audit_rpc_and_top_consumers]]). ncaab_team_resolver's own
#: --audit walks it to offset 200,000 and that is exactly the cost this
#: avoids; a first attempt at this script did the same and ran past 10
#: minutes without finishing.
LH_SAMPLE = 20000


def _live_names() -> tuple[list, bool]:
    """(distinct NCAAB team-name strings, line_history_complete).

    The two small tables are read in full: those names are the ones a join
    depends on, and they are the pool the move must not break. line_history
    holds the RAW feed string, which is where a mascot-suffixed name arrives
    from, but it cannot be walked cheaply -- so it is sampled in ONE bounded
    request and reported as a sample. A sample that comes back short of its
    limit IS complete ([[feedback_a_zero_row_read_on_a_trimmed_table_is_not_
    absence]]); one that fills the limit is partial and says so.
    """
    names: set = set()
    for tbl in ('ncaab_game_results', 'ncaab_game_context'):
        for r in _page(tbl, 'home_team,away_team'):
            for v in r.values():
                if v:
                    names.add(str(v))
    r = requests.get(f'{SB}/rest/v1/line_history', headers=H_READ, timeout=180,
                     params={'sport': 'eq.NCAAB', 'select': 'matchup',
                             'limit': LH_SAMPLE})
    if r.status_code != 200:
        raise RuntimeError(f'line_history HTTP {r.status_code}: {r.text[:200]}')
    rows = r.json() or []
    for x in rows:
        for side in str(x.get('matchup') or '').split('@'):
            if side.strip():
                names.add(side.strip())
    return sorted(names), len(rows) < LH_SAMPLE


def _self_test() -> int:
    cases = []
    md = {'badgers', 'bulldogs', 'tigers', 'bears'}
    real = {'wisconsin', 'baylor'}

    found, kept = classify_row(['Badgers', 'Wisconsin Badgers', 'UW'],
                               md, real)
    cases.append(('a bare mascot is pulled out', found == ['Badgers']))
    cases.append(('a mascot-SUFFIXED name is kept (it identifies a school)',
                  'Wisconsin Badgers' in kept))
    cases.append(('a real abbreviation is kept', 'UW' in kept))

    found, kept = classify_row(['Bears'], md, {'bears'})
    cases.append(("a mascot word that IS some school's real name is kept",
                  found == [] and kept == ['Bears']))

    found, kept = classify_row([], md, real)
    cases.append(('an empty alt_names yields nothing to move',
                  found == [] and kept == []))
    found, kept = classify_row(None, md, real)
    cases.append(('a NULL alt_names does not crash',
                  found == [] and kept == []))

    found, kept = classify_row(['Tigers', 'Bulldogs'], md, real)
    cases.append(('two mascot candidates are both reported, for the caller '
                  'to refuse', len(found) == 2))

    found, kept = classify_row(['  badgers  '], md, real)
    cases.append(('whitespace and case do not hide a mascot',
                  len(found) == 1))

    # The normalizer must agree with ncaab_team_resolver's, or a string this
    # script calls a mascot is a different key to the resolver.
    try:
        import ncaab_team_resolver as R
        same = all(normalize(s) == R.normalize(s) for s in
                   ('St. Thomas (MN)', 'Texas A&M', 'Saint Marys',
                    'Georgia State', '  Ohio St.  ', 'Badgers'))
        cases.append(('normalize() agrees with ncaab_team_resolver', same))
    except Exception as e:
        cases.append((f'ncaab_team_resolver importable for normalizer '
                      f'parity ({e})', False))

    # The simulated resolver must behave like the real one on the strip path.
    rows = [{'canonical_name': 'Wisconsin', 'alt_names': ['Badgers']},
            {'canonical_name': 'Butler', 'alt_names': ['Bulldogs']},
            {'canonical_name': 'Drake', 'alt_names': ['Bulldogs']}]
    lk, amb = _build_lookup(rows)
    cases.append(('an ambiguous mascot resolves to None',
                  _resolve('Bulldogs', lk, amb) is None))
    cases.append(('a SINGLE-claim mascot resolves today (the 139)',
                  _resolve('Badgers', lk, amb) == 'Wisconsin'))
    cases.append(('a mascot-suffixed name resolves via the strip path',
                  _resolve('Wisconsin Badgers', lk, amb) == 'Wisconsin'))
    lk2, amb2 = _build_lookup(
        [{'canonical_name': 'Wisconsin', 'alt_names': []},
         {'canonical_name': 'Butler', 'alt_names': []},
         {'canonical_name': 'Drake', 'alt_names': []}])
    cases.append(('after the move the bare mascot resolves to None',
                  _resolve('Badgers', lk2, amb2) is None))
    cases.append(('after the move the SUFFIXED name still resolves -- the '
                  'strip looks up the remainder, not the mascot',
                  _resolve('Wisconsin Badgers', lk2, amb2) == 'Wisconsin'))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--force', action='store_true',
                    help='proceed even if the live-name regression finds '
                         'losses (prints each one; use only after reading '
                         'them)')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    print('=== move bare mascots out of ncaab_team_aliases.alt_names ===')
    # The dry run has to work BEFORE the migration lands, or "dry run first"
    # is impossible. A select naming a column that does not exist returns
    # 400, which reads like no rows ([[feedback_a_zero_fill_column_can_have_
    # a_populated_twin]]), so the fallback is explicit and reported.
    base_cols = ('canonical_name,odds_api_name,kenpom_name,bart_name,'
                 'alt_names,espn_id')
    have_mascot = True
    try:
        cab = _page('ncaab_team_aliases', base_cols + ',mascot')
    except RuntimeError as e:
        if '42703' not in str(e) and 'mascot' not in str(e):
            raise
        have_mascot = False
        cab = _page('ncaab_team_aliases', base_cols)
        print('  NOTE no `mascot` column yet -- this is a PRE-MIGRATION dry '
              'run. Everything below is measured; --apply will refuse until '
              '20261130a_ncaab_team_aliases_mascot_column.sql is applied.')
    if not cab:
        print('  ! ncaab_team_aliases returned 0 rows. Refusing.')
        return 1
    if not have_mascot and a.apply:
        print('  ! --apply needs the `mascot` column. Apply migration '
              '20261130a_ncaab_team_aliases_mascot_column.sql first.')
        return 1

    # --- the dictionary, from data we already hold -------------------------
    caf = _page('ncaaf_team_aliases', 'nickname')
    nfl = _page('nfl_team_aliases', 'mascot')
    mascot_dict = {normalize(r.get('nickname')) for r in caf}
    mascot_dict |= {normalize(r.get('mascot')) for r in nfl}
    mascot_dict.discard('')
    print(f'  known-mascot dictionary: {len(mascot_dict)} strings '
          f'(ncaaf.nickname + nfl.mascot)')

    real_names = {normalize(r.get(f)) for r in cab for f in NCAAB_NAME_FIELDS}
    real_names.discard('')
    print(f'  NCAAB real names protected from removal: {len(real_names)}')

    # --- classify ----------------------------------------------------------
    planned, refused, untouched = [], [], 0
    for row in cab:
        found, kept = classify_row(row.get('alt_names'), mascot_dict,
                                   real_names)
        if not found:
            untouched += 1
            continue
        distinct = {normalize(x) for x in found}
        if len(distinct) > 1:
            refused.append((row, found))
            continue
        planned.append((row, found[0], kept))

    print(f'\n  rows with no mascot in alt_names (left alone): {untouched}')
    print(f'  rows to change: {len(planned)}')
    print(f'  rows REFUSED (2+ distinct mascot candidates): {len(refused)}')
    for row, found in refused:
        print(f'      refuse {row["canonical_name"]!r}: candidates {found}')

    already = [p for p in planned if p[0].get('mascot')]
    if already:
        print(f'  NOTE {len(already)} row(s) already carry a `mascot`; '
              f'their existing value is left as-is:')
        for row, m, _ in already[:5]:
            print(f'      {row["canonical_name"]:22s} keeps '
                  f'{row["mascot"]!r} (would have written {m!r})')

    if not planned:
        print('\n  nothing to move.')
        return 0

    # --- the regression that gates everything ------------------------------
    print('\n  --- live-name regression (this gates the move) ---')
    sim = []
    bykey = {}
    for row, m, kept in planned:
        bykey[row['canonical_name']] = (m, kept)
    for row in cab:
        r2 = dict(row)
        if row['canonical_name'] in bykey:
            r2['alt_names'] = bykey[row['canonical_name']][1]
        sim.append(r2)

    lk_now, amb_now = _build_lookup(cab)
    lk_new, amb_new = _build_lookup(sim)
    print(f'  lookup keys now: {len(lk_now)} (ambiguous {len(amb_now)}) · '
          f'after: {len(lk_new)} (ambiguous {len(amb_new)})')

    # The complete half of the check: every key the move REMOVES, against
    # every name the two small tables store. This one is exhaustive -- no
    # sampling -- and it is the question that actually matters, because a
    # name can only stop resolving if its sole path was a removed key.
    removed_keys = set(lk_now) - set(lk_new)
    stored: set = set()
    for tbl in ('ncaab_game_results', 'ncaab_game_context'):
        for r in _page(tbl, 'home_team,away_team'):
            for v in r.values():
                if v:
                    stored.add(normalize(v))
    collide = sorted(removed_keys & stored)
    print(f'  keys the move removes: {len(removed_keys)} · stored names '
          f'(results+context, COMPLETE): {len(stored)}')
    print(f'    removed keys that are a stored name verbatim: {len(collide)}'
          f'{" <-- these would break" if collide else ""}')
    for k in collide[:15]:
        print(f'      COLLIDE {k!r}')

    names, lh_complete = _live_names()
    print(f'  line_history sample complete: {lh_complete}'
          f'{"" if lh_complete else f" (capped at {LH_SAMPLE} rows)"}')
    lost, gained = [], []
    for n in names:
        a_now = _resolve(n, lk_now, amb_now)
        a_new = _resolve(n, lk_new, amb_new)
        if a_now and not a_new:
            lost.append((n, a_now))
        elif a_now != a_new and a_now and a_new:
            lost.append((n, f'{a_now} -> {a_new} (REPOINTED)'))
        elif not a_now and a_new:
            gained.append((n, a_new))
    print(f'  distinct live names checked: {len(names)}')
    print(f'    resolve now, would NOT after (or repoint): {len(lost)}')
    print(f'    newly resolving after the move: {len(gained)}')
    for n, w in lost[:20]:
        print(f'      LOST {n!r} -> {w}')
    for n, w in gained[:10]:
        print(f'      GAINED {n!r} -> {w}')

    for row, m, kept in planned[:20]:
        print(f'  [{"MOVE" if a.apply else "DRY"}] '
              f'{row["canonical_name"][:24]:24s} mascot={m!r:18s} '
              f'alt_names {len(row.get("alt_names") or [])} -> {len(kept)}')
    if len(planned) > 20:
        print(f'  ... {len(planned) - 20} more')

    if collide and not a.force:
        print(f'\n  REFUSING: {len(collide)} key(s) this move removes are '
              f'stored verbatim as a team name. Those rows would stop '
              f'joining. Fix the alias table first.')
        return 1

    if lost and not a.force:
        print(f'\n  REFUSING: {len(lost)} live name(s) would stop resolving '
              f'or would repoint. A name that stops resolving composes a NEW '
              f'game_id downstream and creates duplicate rows rather than '
              f'failing loudly. Read the list above, fix the alias table, '
              f'then re-run. --force overrides.')
        return 1

    if not a.apply:
        print(f'\n  {len(planned)} row(s) would change. pass --apply to write')
        return 0

    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    snap = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        f'_mascot_move_snapshot_{stamp}.json')
    with open(snap, 'w', encoding='utf-8') as f:
        json.dump([{'canonical_name': r['canonical_name'],
                    'before': {'alt_names': r.get('alt_names'),
                               'mascot': r.get('mascot')},
                    'after': {'alt_names': kept,
                              'mascot': r.get('mascot') or m}}
                   for r, m, kept in planned], f, indent=1)
    print(f'\n  snapshot written: {snap}')

    ok = 0
    for row, m, kept in planned:
        body = {'alt_names': kept}
        if not row.get('mascot'):
            body['mascot'] = m
        r = requests.patch(
            f'{SB}/rest/v1/ncaab_team_aliases', headers=H_WRITE,
            params={'canonical_name': f'eq.{row["canonical_name"]}'},
            json=body, timeout=30)
        if r.status_code in (200, 204):
            ok += 1
        else:
            print(f'  ! {row["canonical_name"]} HTTP {r.status_code} '
                  f'{r.text[:140]}')
    print(f'  updated {ok}/{len(planned)}')
    if ok:
        print('  NEXT: python ncaab_team_resolver.py --audit   (confirm the '
              'live names still resolve against the real module)')
        print('        python test_ncaab_mascot_is_not_a_team.py')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
