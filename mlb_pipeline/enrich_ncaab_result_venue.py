# -*- coding: utf-8 -*-
"""Stamp ncaab_game_results.neutral_site, so venue splits can be honest.

== WHY THIS EXISTS ======================================================
2026-12-01. Andy, on Iowa reading 1-0 away: "no way that is accurate?"
It was accurate -- Iowa has played exactly one true road game -- but the
question surfaced a defect underneath it, and then a second one when I
fixed only half of it.

Andy, after the first pass: "fix the pipeline readers too not just the
board."

TWO MATVIEWS ARE THE PRODUCT'S VENUE SPLITS, AND BOTH WERE WRONG.

    team_situational_records_full       GameDetailV2 situational rows
    ncaab_team_home_road_tendencies    GameDetailV2 TeamTendenciesCard

Both tag a team-game by the side it is STORED on:

    FROM ncaab_game_results ... home_team AS team, 'home' AS venue
    UNION ALL
    FROM ncaab_game_results ... away_team AS team, 'road' AS venue

At a neutral site there IS no home team. The designation is whatever the
feed picked, and 266 of 1,692 stored 2026-27 fixtures (15.7%) are neutral.
So the "at home" and "on the road" records counted games played on a
floor neither team owns.

Measured on the 1,550 scored 2026-27 rows, old rule vs this one:

    teams whose home/road O/U record changes      225 of 365
    teams whose home/road ATS record changes      225 of 365
    teams whose venue split EMPTIES completely     62

    Creighton     road O/U 3-1  ->  0-0   (all three were neutral)
    Boise St.     home O/U 5-2  ->  2-2
    Duquesne      home O/U 2-3  ->  0-3

A 3-1 road record that is really 0-0 is not a rounding error, it is a
number a user can bet off that describes games that never happened.

NCAAF ALREADY HAD THIS FIX. Its legs in team_situational_records_full read
`AND COALESCE(neutral_site, FALSE) = FALSE`, because ncaaf_game_results
carries a neutral_site column. ncaab_game_results never got one, so the
NCAAB legs are bare `WHERE home_score IS NOT NULL`. One sport carrying a
guard the next sport is missing is the shape audit_sport_coverage.py was
written for, one level down -- there it is a script missing from a
workflow, here it is a predicate missing from a UNION leg.

== WHY A COLUMN AND NOT A JOIN IN THE MATVIEW ===========================
ncaab_game_context.is_neutral_site already holds the answer, stamped from
ESPN by enrich_ncaab_venue.py. The matview could join to it. It must not,
for a reason that is measured, not stylistic:

    game_id overlap, ncaab_game_results vs ncaab_game_context:  0 of 1,692

The two tables are disjoint key spaces -- results uses a composed name key,
context an md5-style hash (ncaab_team_resolver's header documents this).
A matview joined on game_id would mark EVERY game non-neutral and look
exactly like a clean run. There is no SQL join key.

The bridge is (date + teams), and it needs the alias layer, which lives in
ncaab_team_aliases and is read through ncaab_team_resolver. Re-implementing
365 aliases in SQL would be a 28th independent name matcher, which is the
documented cause of a whole season of NCAAB join misses
([[feedback_a_second_name_matcher_was_aiming_wrong]],
[[feedback_a_missing_column_forces_two_name_spaces_into_one]]).

So: resolve ONCE here, in Python, through the existing resolver, and store
the answer. The matviews then read a plain boolean with no name logic in
them at all.

== THE JOIN IS ON THE UNORDERED PAIR ====================================
Not (date, home, away). enrich_ncaab_venue.py's header already explains
why, and I got this wrong on the first pass and shipped a board with 24
games mis-tagged:

    context  2026-11-02  home Memphis     away Iowa St.
    results  2026-11-03  home Iowa St.    away Memphis

Orientation AND date differ, because at a neutral site the orientation is
arbitrary and two feeds pick differently. Ordered join: 242 neutral found.
Unordered pair + resolver + 1-day window: 266. The 24 difference is 24
games that kept a home-court record they did not earn.

    ordered   (date, home, away)              1,234 matched   242 neutral
    unordered {date+-1d, frozenset(pair)}     1,372 matched   266 neutral

A pair matching two context rows that DISAGREE on is_neutral_site is left
NULL rather than guessed at. Measured today: 0 such rows.

== WHAT NULL MEANS, AND WHY IT IS NOT "NEUTRAL" =========================
320 scored rows have no context row at all. 247 of them are the non-D-I
exhibitions restored by restore_ncaab_nondi_fixtures.py -- a non-D-I team
travelling to a D-I host, which is a TRUE HOME GAME, and they have no
betting line so no context row was ever built. Treating unknown as neutral
would delete 247 real home games from the records.

So NULL means UNKNOWN, and the matviews resolve it with
COALESCE(neutral_site, FALSE) -- the stored orientation stands. That is
today's behaviour for those rows, so it is not a regression; and the
remaining 73 unknowns that DO carry a spread are reported by --audit every
run rather than averaged away. NULL is not FALSE anywhere a gate reads it
([[feedback_a_null_never_reaches_a_gate]]); here the COALESCE is the
decision, written once, in the reader, deliberately.

== SAFE TO RE-RUN =======================================================
Only rows whose value actually changes are PATCHed. Both writers to
ncaab_game_results are checked safe for this column: resolve_ncaab_results
POSTs with `resolution=merge-duplicates` and backfill_ncaab_result_spreads
PATCHes, and PostgREST sets only the columns present in the payload, so
neither drops a value it does not send
([[feedback_a_derived_value_both_writers_dropped]]).

USAGE
    python enrich_ncaab_result_venue.py --self-test
    python enrich_ncaab_result_venue.py --dry-run
    python enrich_ncaab_result_venue.py --apply
    python enrich_ncaab_result_venue.py --audit     # read-only coverage
    python enrich_ncaab_result_venue.py --apply --season 2025-26
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import sys

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))

# == 2026-12-06 - .env IS GITIGNORED, SO CI HAS NONE ==
# A bare open() here raised FileNotFoundError at import on every GitHub
# run while the step's `continue-on-error: true` kept the run green.
# Credentials arrive through the step `env:` instead; the os.environ
# reads below still raise when they are absent from BOTH sources, which
# is the correct failure. Pinned by test_dotenv_optional_in_ci.py.
if os.path.exists(os.path.join(_HERE, '.env')):
    for _l in open(os.path.join(_HERE, '.env'), encoding='utf-8'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ['SUPABASE_URL'].rstrip('/')
K = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
     or os.environ['SUPABASE_KEY'])
H_READ = {'apikey': K, 'Authorization': 'Bearer ' + K}
H_WRITE = {**H_READ, 'Content-Type': 'application/json'}

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

VERSION = 'enrich_ncaab_result_venue/1.0'

#: How far apart the same fixture may be dated in the two tables. 1 day,
#: because a late tip crosses midnight UTC and the two feeds bucket it
#: differently. Widening this past 1 risks pairing a genuine home-and-home.
DATE_SLOP_DAYS = 1


def _current_season() -> str:
    n = datetime.date.today()
    return (f'{n.year}-{str(n.year + 1)[-2:]}' if n.month >= 8
            else f'{n.year - 1}-{str(n.year)[-2:]}')


def _page(table: str, select: str, extra: dict | None = None,
          key: str = 'game_id') -> list:
    """Keyset-paged read. Never OFFSET: deep offset paging on this table
    times out and can repeat rows ([[feedback_deep_offset_paging_times_out]],
    [[feedback_offset_paging_on_a_nonunique_key_fabricates]])."""
    out: list = []
    last = None
    while True:
        p = {'select': select, 'order': f'{key}.asc', 'limit': 1000}
        if extra:
            p.update(extra)
        if last is not None:
            p[key] = f'gt.{last}'
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ,
                         params=p, timeout=60)
        if r.status_code != 200:
            raise SystemExit(f'{table} HTTP {r.status_code}: {r.text[:300]}')
        chunk = r.json() or []
        out += chunk
        if len(chunk) < 1000:
            return out
        last = chunk[-1][key]


def _date(row: dict) -> datetime.date | None:
    raw = str(row.get('game_date') or '')[:10]
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        return None


def build_index(ctx_rows: list, resolve) -> dict:
    """{frozenset(resolved pair): [(date, is_neutral_site), ...]}."""
    idx: dict = collections.defaultdict(list)
    for c in ctx_rows:
        d = _date(c)
        if d is None:
            continue
        home, away = resolve(c.get('home_team')), resolve(c.get('away_team'))
        if not home or not away or home == away:
            # A pair that resolves to one team cannot identify a fixture.
            continue
        idx[frozenset((home, away))].append((d, c.get('is_neutral_site')))
    return idx


def venue_of(row: dict, idx: dict, resolve):
    """(value, reason). value is True / False / None.

    None is UNKNOWN -- no context row, or two that disagree -- and the
    reader resolves it to the stored orientation. It is never "neutral".
    """
    d = _date(row)
    if d is None:
        return None, 'unparseable game_date'
    home, away = resolve(row.get('home_team')), resolve(row.get('away_team'))
    if not home or not away:
        return None, 'team name did not resolve'
    if home == away:
        return None, 'both teams resolved to one name'
    cands = [(cd, nv) for cd, nv in idx.get(frozenset((home, away)), [])
             if abs((cd - d).days) <= DATE_SLOP_DAYS]
    if not cands:
        return None, 'no context row for this pair within '\
                     f'{DATE_SLOP_DAYS}d'
    vals = {bool(nv) for _, nv in cands if nv is not None}
    if not vals:
        return None, 'context row carries a NULL is_neutral_site'
    if len(vals) > 1:
        return None, (f'{len(cands)} context rows disagree on '
                      f'is_neutral_site -- refusing to guess')
    return vals.pop(), 'ok'


# ════════════════════════════════════════════════════════════════════
# SELF-TEST -- no network. Pins the rule, especially the two cases that
# were wrong in the shipped board.
# ════════════════════════════════════════════════════════════════════
def _self_test() -> int:
    ident = (lambda n: str(n).strip() if n else '')
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f'{name}: got {got!r} want {want!r}')

    # 1. The flipped-orientation neutral. This is the real Memphis /
    #    Iowa St. shape: context stores it one way on 11-02, results the
    #    other way on 11-03. An ordered (date, home, away) join misses it
    #    and the game keeps a home-court record.
    idx = build_index([{'game_date': '2026-11-02', 'home_team': 'Memphis',
                        'away_team': 'Iowa St.', 'is_neutral_site': True}],
                      ident)
    v, why = venue_of({'game_date': '2026-11-03', 'home_team': 'Iowa St.',
                       'away_team': 'Memphis'}, idx, ident)
    check('flipped+1d neutral', (v, why), (True, 'ok'))

    # 2. A true home game stays a true home game.
    idx2 = build_index([{'game_date': '2026-11-20', 'home_team': 'Xavier',
                         'away_team': 'Iowa', 'is_neutral_site': False}],
                       ident)
    v, _ = venue_of({'game_date': '2026-11-20', 'home_team': 'Xavier',
                     'away_team': 'Iowa'}, idx2, ident)
    check('true home', v, False)

    # 3. No context row -> UNKNOWN, never neutral. This is the 247
    #    restored non-D-I home games; calling them neutral would delete
    #    247 real home games from every record.
    v, why = venue_of({'game_date': '2026-11-14', 'home_team': 'Drexel',
                       'away_team': 'Bethesda Flames'}, {}, ident)
    check('no context -> None', v, None)
    if 'no context row' not in why:
        fails.append(f'no-context reason unclear: {why!r}')

    # 4. Two context rows that disagree -> UNKNOWN, not a coin flip.
    idx4 = build_index([
        {'game_date': '2026-12-01', 'home_team': 'A', 'away_team': 'B',
         'is_neutral_site': True},
        {'game_date': '2026-12-01', 'home_team': 'B', 'away_team': 'A',
         'is_neutral_site': False}], ident)
    v, why = venue_of({'game_date': '2026-12-01', 'home_team': 'A',
                       'away_team': 'B'}, idx4, ident)
    check('disagreement -> None', v, None)
    if 'disagree' not in why:
        fails.append(f'disagreement reason unclear: {why!r}')

    # 5. Outside the date window -> no match. A home-and-home a week
    #    apart must not inherit the other leg's venue.
    v, _ = venue_of({'game_date': '2026-11-10', 'home_team': 'Xavier',
                     'away_team': 'Iowa'}, idx2, ident)
    check('outside window', v, None)

    # 6. The resolver is load-bearing. If it returns '' for everything --
    #    a dead alias table -- every row must come back UNKNOWN, not
    #    False. False would silently stamp "not neutral" league-wide.
    dead = (lambda n: '')
    v, _ = venue_of({'game_date': '2026-11-20', 'home_team': 'Xavier',
                     'away_team': 'Iowa'}, idx2, dead)
    check('dead resolver -> None', v, None)

    # 7. A NULL is_neutral_site in context is unknown, not False.
    idx7 = build_index([{'game_date': '2026-11-20', 'home_team': 'Xavier',
                         'away_team': 'Iowa', 'is_neutral_site': None}],
                       ident)
    v, _ = venue_of({'game_date': '2026-11-20', 'home_team': 'Xavier',
                     'away_team': 'Iowa'}, idx7, ident)
    check('NULL in context -> None', v, None)

    # 8. A self-pair in context cannot index a fixture.
    idx8 = build_index([{'game_date': '2026-11-20', 'home_team': 'Iowa',
                         'away_team': 'Iowa', 'is_neutral_site': True}],
                       ident)
    check('self-pair not indexed', len(idx8), 0)

    for f in fails:
        print(f'  FAIL {f}')
    print(f'  self-test: {8 - len(fails)}/8 passed')
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--season', default=None,
                    help='default: the current NCAAB season')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--audit', action='store_true',
                    help='read-only: report coverage and exit 1 if a '
                         'scored row that carries a spread has no venue')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()

    if a.self_test:
        return _self_test()

    season = a.season or _current_season()
    print(f'=== {VERSION} · season {season} ===')

    sys.path.insert(0, _HERE)
    import ncaab_team_resolver as R                            # noqa: E402
    n_alias = R.load_aliases()
    if n_alias < 100:
        raise SystemExit(
            f'  resolver loaded only {n_alias} aliases. Refusing to run: '
            f'an empty alias table makes every pair fail to match, which '
            f'looks identical to "no neutral games" and would stamp the '
            f'whole season as venue-unknown.')
    print(f'  resolver: {n_alias} aliases')

    _cache: dict = {}

    def resolve(name):
        key = str(name or '')
        if key not in _cache:
            try:
                _cache[key] = R.resolve(key) or key
            except Exception:                                  # noqa: BLE001
                _cache[key] = key
        return _cache[key]

    # PRE-FLIGHT on the one column this script exists to write. PostgREST
    # 400s the WHOLE select on a single unknown column, so without this the
    # failure is a bare 42703 with no route out of it, and the person
    # running it is the one person who can fix it
    # ([[feedback_list_the_columns_before_declaring_data_lost]]).
    probe = requests.get(f'{SB}/rest/v1/ncaab_game_results', headers=H_READ,
                         params={'select': 'neutral_site', 'limit': 1},
                         timeout=30)
    if probe.status_code == 400 and 'neutral_site' in probe.text:
        raise SystemExit(
            '  ncaab_game_results.neutral_site does not exist yet.\n'
            '  Apply this first, then re-run:\n'
            '      supabase/migrations/'
            '20261201a_ncaab_venue_splits_exclude_neutral.sql\n'
            '  It adds the column AND repoints both venue surfaces at it. '
            'Until it is applied,\n  COALESCE(neutral_site, FALSE) leaves '
            'every matview reading exactly as it does today,\n  so nothing '
            'breaks in the meantime -- it just stays wrong.')

    res = _page('ncaab_game_results',
                'game_id,game_date,home_team,away_team,home_score,'
                'close_spread,neutral_site', {'season': f'eq.{season}'})
    ctx = _page('ncaab_game_context',
                'game_id,game_date,home_team,away_team,is_neutral_site')
    print(f'  results {len(res)} · context {len(ctx)}')

    idx = build_index(ctx, resolve)
    print(f'  context indexed on {len(idx)} distinct team pairs')

    stats = collections.Counter()
    reasons = collections.Counter()
    todo = []
    unknown_with_line = []
    for r in res:
        want, why = venue_of(r, idx, resolve)
        if want is None:
            stats['unknown'] += 1
            reasons[why] += 1
            if (r.get('home_score') is not None
                    and r.get('close_spread') is not None):
                unknown_with_line.append(r)
        elif want:
            stats['neutral'] += 1
        else:
            stats['true_venue'] += 1
        if want is not None:
            cur = r.get('neutral_site')
            # `cur is None` is its own branch on purpose: an unset column
            # and a stored False are not the same state, and
            # bool(None) == False would make the first run look complete.
            if cur is None or bool(cur) != want:
                todo.append((r['game_id'], want))
            else:
                stats['already_correct'] += 1

    print('')
    print(f'  NEUTRAL      {stats["neutral"]}')
    print(f'  true venue   {stats["true_venue"]}')
    print(f'  UNKNOWN      {stats["unknown"]}')
    for why, n in reasons.most_common():
        print(f'      {n:5d}  {why}')
    print(f'  rows needing a write: {len(todo)}')

    if a.audit:
        print('')
        print(f'  scored rows WITH a spread and no venue: '
              f'{len(unknown_with_line)}')
        for r in unknown_with_line[:15]:
            print(f'      {r["game_date"]}  {r["away_team"]} @ '
                  f'{r["home_team"]}')
        if unknown_with_line:
            print('')
            print('  These are real betable fixtures whose venue is not '
                  'stored anywhere. Their home/road split still uses the '
                  'stored orientation, which may be wrong. Fix by widening '
                  'enrich_ncaab_venue.py\'s backfill, not by guessing here.')
            return 1
        return 0

    if not a.apply or a.dry_run:
        print('')
        print('  DRY RUN — nothing written. Re-run with --apply.')
        for gid, want in todo[:10]:
            print(f'      would set neutral_site={want} on {gid}')
        return 0

    ok = 0
    for gid, want in todo:
        r = requests.patch(f'{SB}/rest/v1/ncaab_game_results',
                           headers={**H_WRITE, 'Prefer': 'return=minimal'},
                           params={'game_id': f'eq.{gid}'},
                           data=json.dumps({'neutral_site': want}),
                           timeout=30)
        if r.status_code in (200, 204):
            ok += 1
        else:
            print(f'  write failed {gid}: HTTP {r.status_code} '
                  f'{r.text[:160]}')
    print('')
    print(f'  wrote {ok}/{len(todo)}')
    print('')
    print('  NOW REFRESH THE READERS, or the matviews keep serving the '
          'old split:')
    print("      select public.refresh_team_situational_records();")
    print("      select public.refresh_home_road_tendencies('NCAAB');")
    return 0 if ok == len(todo) else 1


if __name__ == '__main__':
    raise SystemExit(main())
