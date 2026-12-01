# -*- coding: utf-8 -*-
"""Delete the ncaab_game_results rows that a MASCOT misresolution invented.

== WHY ===================================================================
Until 2026-11-29, `resolve_team` offered ESPN's `name` field -- the MASCOT --
as a resolution candidate, and `load_alias_lookups` built `by_name`
last-write-wins over `alt_names`, which carries bare mascots. 58 keys were
claimed by 2+ schools. So a D-I team's game against a non-D-I school, whose
espn_id is absent from ncaaf/ncaab_team_aliases, resolved the VISITOR onto a
random D-I school and composed a game_id from it:

    Lawrence Vikings            @ Green Bay          -> stored Portland St.
    Coast Guard Bears           @ Sacred Heart       -> stored Central Arkansas
    SUNY Old Westbury Panthers  @ Stony Brook        -> stored FIU
    Spring Hill Badgers         @ South Alabama      -> stored Wisconsin

178 such rows in season 2026-27 across 60 teams. None carries a line or a
graded ATS/OU result, so the ATS record is unaffected -- but
`upsert_new_games` sets `season`, `home_win` and `total_points`, so every one
lands in a straight-up record:

    Tennessee St.        stored  1-14  ->  real 0-3
    Eastern Michigan     stored  5-11  ->  real 4-2
    Fairleigh Dickinson  stored  5-13  ->  real 3-4

The writer is fixed (commit 09301c2e, test_ncaab_mascot_is_not_a_team.py), so
nothing new is being created. This removes what it already wrote.

== WHY DELETE AND NOT REPAIR =============================================
The row cannot be corrected in place: the real visitor is a non-D-I school
with no canonical name in our alias table, and `game_id` embeds the wrong
one. There is nothing to write into away_team.

== WHAT THIS WILL NOT DO =================================================
It re-derives every target from ESPN rather than trusting a stored id list,
and it refuses to delete a row that:
  * carries a close_spread or close_total, or
  * carries a graded spread_result / total_result / run_line_result, or
  * ESPN does not confirm as a mascot misresolution for that date.
Any of those means the row is not what this script is for.

It snapshots every row it is about to delete to a JSON file FIRST
([[feedback_snapshot_before_the_mutation]]). Dry by default.

USAGE:
    python prune_ncaab_phantom_fixtures.py --season 2026-27            # dry
    python prune_ncaab_phantom_fixtures.py --season 2026-27 --apply
    python prune_ncaab_phantom_fixtures.py --self-test
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import os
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

#: A row carrying ANY of these is not a phantom this script may touch.
PROTECTED_FIELDS = ('close_spread', 'close_total', 'spread_result',
                    'total_result', 'run_line_result')


def is_deletable(row: dict) -> tuple[bool, str]:
    """(ok, why_not). Pure, so --self-test drives it with literals.

    The ONLY rows this script may remove are unlined, ungraded ones. A
    phantom that somehow acquired a line is a different problem and a
    human's call.
    """
    for f in PROTECTED_FIELDS:
        if row.get(f) is not None:
            return False, f'carries {f}={row[f]!r}'
    if row.get('home_score') is None or row.get('away_score') is None:
        return False, 'has no final score, so it is not a played-game row'
    return True, ''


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


def _old_index(rows: list) -> tuple[dict, dict]:
    """The PRE-FIX lookups: last-write-wins, mascots and all.

    Rebuilt here on purpose. To prove a stored row was invented we have to
    reproduce the exact mapping that invented it, not approximate it.
    """
    by_espn, by_name = {}, {}
    for row in rows:
        canon = row['canonical_name']
        if row.get('espn_id'):
            by_espn[str(row['espn_id'])] = canon
        by_name[canon.lower()] = canon
        if row.get('odds_api_name'):
            by_name[row['odds_api_name'].lower()] = canon
        for alt in (row.get('alt_names') or []):
            if alt:
                by_name[alt.lower()] = canon
    return by_espn, by_name


def _old_resolve(t: dict, by_espn: dict, by_name: dict):
    eid = str(t.get('id')) if t.get('id') else None
    if eid and eid in by_espn:
        return by_espn[eid]
    for k in ('location', 'displayName', 'shortDisplayName', 'name'):
        v = t.get(k)
        if v and v.lower() in by_name:
            return by_name[v.lower()]
    return None


def _self_test() -> int:
    cases = []
    base = {'home_score': 94, 'away_score': 51}
    ok, why = is_deletable(dict(base))
    cases.append(('an unlined ungraded played row is deletable', ok))
    for f in PROTECTED_FIELDS:
        ok, why = is_deletable({**base, f: 'x' if 'result' in f else -3.5})
        cases.append((f'a row carrying {f} is REFUSED', not ok and f in why))
    ok, why = is_deletable({'home_score': None, 'away_score': 51})
    cases.append(('a row with no final score is REFUSED', not ok))
    ok, why = is_deletable({**base, 'close_spread': 0.0})
    cases.append(('close_spread of 0.0 still counts as a line (not falsy)',
                  not ok))
    ok, why = is_deletable({**base, 'total_result': 'push'})
    cases.append(('a graded push is REFUSED', not ok))
    bad = [n for n, k in cases if not k]
    for n, k in cases:
        print(f'  {"PASS" if k else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--season', default='2026-27')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--emit', metavar='PATH',
                    help='write the detected phantom rows to PATH as JSON '
                         'and delete nothing; safe to run with or without '
                         '--apply so readers can exclude these rows while '
                         'the delete is still pending approval')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    import resolve_ncaab_results as R

    print(f'=== prune NCAAB phantom fixtures · season {a.season} ===')
    al = _page('ncaab_team_aliases', {},
               'canonical_name,odds_api_name,alt_names,espn_id')
    o_espn, o_name = _old_index(al)
    n_espn, n_name = R.load_alias_lookups()
    print(f'  pre-fix index: {len(o_name)} name keys · '
          f'post-fix: {len(n_name)} ({len(o_name) - len(n_name)} dropped)')

    res = _page('ncaab_game_results', {'season': f'eq.{a.season}'},
                'game_id,game_date,away_team,home_team,away_score,home_score,'
                'home_win,total_points,close_spread,close_total,'
                'spread_result,total_result,run_line_result')
    byid = {g['game_id']: g for g in res}
    print(f'  stored rows this season: {len(res)}')

    dates = sorted({g['game_date'] for g in res if g.get('game_date')})
    print(f'  replaying ESPN for {len(dates)} date(s)...')
    targets, refused = [], []
    for d in dates:
        try:
            ds = dt.date.fromisoformat(d).strftime('%Y%m%d')
        except (ValueError, TypeError):
            continue
        for e in R.fetch_espn_scoreboard(ds):
            comp = (e.get('competitions') or [{}])[0]
            cs = comp.get('competitors') or []
            if len(cs) != 2:
                continue
            hc = next((c for c in cs if c.get('homeAway') == 'home'), None)
            ac = next((c for c in cs if c.get('homeAway') == 'away'), None)
            if not (hc and ac):
                continue
            h_o = _old_resolve(hc.get('team', {}), o_espn, o_name)
            a_o = _old_resolve(ac.get('team', {}), o_espn, o_name)
            if not (h_o and a_o):
                continue
            h_n = R.resolve_team(hc.get('team', {}), n_espn, n_name)
            a_n = R.resolve_team(ac.get('team', {}), n_espn, n_name)
            if (h_o, a_o) == (h_n, a_n):
                continue            # the fix did not change this event
            gid = f'ncaab_{ds}_{a_o}_{h_o}'.replace(' ', '_')
            row = byid.get(gid)
            if row is None:
                continue
            ok, why = is_deletable(row)
            real = (f"{ac.get('team', {}).get('displayName')} @ "
                    f"{hc.get('team', {}).get('displayName')}")
            (targets if ok else refused).append((row, real, why))

    print(f'\n  phantom rows confirmed by ESPN: {len(targets) + len(refused)}')
    print(f'    deletable (unlined, ungraded): {len(targets)}')
    print(f'    REFUSED (carry a line or a grade): {len(refused)}')
    for row, real, why in refused:
        print(f'      refuse {row["game_id"]}: {why}')

    if not targets:
        print('\n  nothing to do.')
        return 0

    for row, real, _ in targets[:25]:
        print(f'  [{"DEL" if a.apply else "DRY"}] {row["game_date"]} '
              f'{row["away_team"][:20]:20s}@{row["home_team"][:20]:20s} '
              f'{row["away_score"]}-{row["home_score"]}  REALLY {real[:48]}')
    if len(targets) > 25:
        print(f'  ... {len(targets) - 25} more')

    # Per-team effect, which is the reason this matters at all.
    import collections
    c = collections.Counter(r['away_team'] for r, _, _ in targets)
    print(f'\n  fake straight-up games removed, by team '
          f'({len(c)} teams affected):')
    for t, n in c.most_common(12):
        print(f'     {t:24s} {n}')

    # --emit makes the detector's output reusable WITHOUT a delete. Readers
    # that compute per-team scoring averages need to exclude these rows
    # whether or not the prune has been applied, and a dry run previously
    # left nothing behind to exclude them by.
    if a.emit:
        out = os.path.abspath(a.emit)
        with open(out, 'w', encoding='utf-8') as f:
            json.dump({
                'season': a.season,
                'generated_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                'n': len(targets),
                'game_ids': [r['game_id'] for r, _, _ in targets],
                'rows': [{'game_id': r['game_id'],
                          'game_date': r.get('game_date'),
                          'home_team': r.get('home_team'),
                          'away_team': r.get('away_team'),
                          'home_score': r.get('home_score'),
                          'away_score': r.get('away_score'),
                          'real_matchup': real}
                         for r, real, _ in targets]}, f, indent=1)
        print(f'\n  emitted {len(targets)} phantom row(s) to {out}')

    if not a.apply:
        print(f'\n  {len(targets)} row(s) would be deleted. '
              f'pass --apply to delete')
        return 0

    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    snap = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        f'_phantom_snapshot_{stamp}.json')
    with open(snap, 'w', encoding='utf-8') as f:
        json.dump([{'row': r, 'real_matchup': real}
                   for r, real, _ in targets], f, indent=1)
    print(f'\n  snapshot written: {snap}')

    ok = 0
    for row, _real, _ in targets:
        r = requests.delete(
            f'{SB}/rest/v1/ncaab_game_results', headers=H_WRITE,
            params={'game_id': f'eq.{row["game_id"]}'}, timeout=30)
        if r.status_code in (200, 204):
            ok += 1
        else:
            print(f'  ! {row["game_id"]} HTTP {r.status_code} {r.text[:120]}')
    print(f'  deleted {ok}/{len(targets)}')
    if ok:
        print('  NEXT: re-run the straight-up/situational record builders so '
              'the corrected denominators propagate.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
