# -*- coding: utf-8 -*-
"""The NCAAB venue splits must never count a neutral-site game again.

== WHY THIS EXISTS ======================================================
2026-12-01. Two matviews tagged a team-game by the side it was STORED on,
with no venue check, while 266 of 1,692 stored 2026-27 fixtures are
neutral-site. 225 of 365 teams carried a wrong home/road O/U and ATS
record; 62 had a venue split built ENTIRELY on neutral games. Creighton's
card read road 3-1 when it had played no true road game.

NCAAF already had the guard -- `COALESCE(neutral_site, FALSE) = FALSE` --
and NCAAB's leg was a bare `WHERE home_score IS NOT NULL`. This is the
same shape audit_sport_coverage.py gates on one level up: there a script
missing from a workflow, here a PREDICATE missing from a UNION leg. A
migration in this family does a FULL CREATE of the definition, and
20260905a and 20260906c each silently dropped sports that way, so the
regression this guards against is a single careless re-create.

WHAT IS PINNED, and why each one is a mistake someone will actually make:

  1. The venue rule itself (enrich_ncaab_result_venue.venue_of) --
     unordered pair, date window, UNKNOWN never silently becoming a venue.
  2. The newest situational migration keeps the three-state is_home on
     BOTH NCAAB legs. Writing `TRUE AS is_home` back is the regression.
  3. The newest situational migration keeps all SIX sports.
  4. The tendencies matview's as_fav / as_dog aggregates do NOT route
     through `venue`. They used to, which was harmless only while every
     game was home or road -- with a third venue those clauses stop
     matching neutral games and the fav/dog records silently SHRINK. That
     is fixing one number by breaking another, and it is invisible on read.
  5. No migration in this family carries `NOTIFY pgrst` as a statement.

This reads the migration FILES, not the database: it is a repo invariant,
so it can gate CI with no network and no credentials, and a failure is
always a real regression rather than a feed being down.

USAGE
    python test_ncaab_venue_splits_exclude_neutral.py
"""
from __future__ import annotations

import io
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_MIG = os.path.join(_HERE, '..', 'supabase', 'migrations')

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

FAILS: list = []


def fail(name: str, why: str) -> None:
    FAILS.append(f'{name}: {why}')


def _newest(pattern: str, must_contain: str = '') -> tuple:
    """(filename, text) of the newest migration matching pattern.

    `must_contain` makes the choice CONTENT-based rather than filename-based,
    and it is required for correctness, not convenience. On 2026-12-01
    20261201b_nhl_tendencies_and_refresh_helper.sql was added: its NAME
    matches `tendencies`, so it became "newest", but it deliberately does NOT
    recreate the NCAAB view -- re-pasting the older copy would have reverted
    the venue fix. Filename matching therefore pointed this test at a file
    that was never going to contain what it was looking for, and the suite
    failed for a reason that was not a regression. The migration that LAST
    defines an object is the one that wins at apply time, so that is the one
    to assert against.
    """
    if not os.path.isdir(_MIG):
        return '', ''
    hits = sorted(f for f in os.listdir(_MIG)
                  if f.endswith('.sql') and re.search(pattern, f))
    for name in reversed(hits):
        text = io.open(os.path.join(_MIG, name),
                       encoding='utf-8', errors='replace').read()
        if not must_contain or must_contain in _strip_comments(text):
            return name, text
    return '', ''


def _strip_comments(sql: str) -> str:
    return '\n'.join(ln for ln in sql.split('\n')
                     if not ln.lstrip().startswith('--'))


# ════════════════════════════════════════════════════════════════════
# 1. THE VENUE RULE
# ════════════════════════════════════════════════════════════════════
def test_venue_rule() -> None:
    sys.path.insert(0, _HERE)
    try:
        import enrich_ncaab_result_venue as V
    except SystemExit as e:                                    # noqa: BLE001
        fail('import', f'enrich_ncaab_result_venue raised SystemExit: {e}')
        return
    except Exception as e:                                     # noqa: BLE001
        fail('import', f'enrich_ncaab_result_venue: {e!r}')
        return

    ident = (lambda n: str(n).strip() if n else '')

    # The flipped-orientation neutral. Context says 11-02 Memphis/Iowa St.,
    # results says 11-03 Iowa St./Memphis. An ordered (date, home, away)
    # join misses this and the game keeps a home-court record it did not
    # earn -- 24 games were wrong this way in the first shipped board.
    idx = V.build_index(
        [{'game_date': '2026-11-02', 'home_team': 'Memphis',
          'away_team': 'Iowa St.', 'is_neutral_site': True}], ident)
    got, _ = V.venue_of({'game_date': '2026-11-03', 'home_team': 'Iowa St.',
                         'away_team': 'Memphis'}, idx, ident)
    if got is not True:
        fail('flipped neutral', f'expected True, got {got!r} -- an ordered '
                                f'join regression')

    # A true home game is still a true home game.
    idx2 = V.build_index(
        [{'game_date': '2026-11-20', 'home_team': 'Xavier',
          'away_team': 'Iowa', 'is_neutral_site': False}], ident)
    got, _ = V.venue_of({'game_date': '2026-11-20', 'home_team': 'Xavier',
                         'away_team': 'Iowa'}, idx2, ident)
    if got is not False:
        fail('true home', f'expected False, got {got!r}')

    # UNKNOWN must never become a venue. These are the 247 restored non-D-I
    # home games; calling them neutral deletes 247 real home games, calling
    # them a confident False hides that we never checked.
    got, _ = V.venue_of({'game_date': '2026-11-14', 'home_team': 'Drexel',
                         'away_team': 'Bethesda Flames'}, {}, ident)
    if got is not None:
        fail('no context', f'expected None, got {got!r}')

    # A dead alias table must produce UNKNOWN, not False. False would stamp
    # "not neutral" league-wide and look like a clean run.
    got, _ = V.venue_of({'game_date': '2026-11-20', 'home_team': 'Xavier',
                         'away_team': 'Iowa'}, idx2, (lambda n: ''))
    if got is not None:
        fail('dead resolver', f'expected None, got {got!r} -- a dead '
                              f'resolver must not resolve to a venue')

    # A home-and-home a week apart must not inherit the other leg's venue.
    got, _ = V.venue_of({'game_date': '2026-11-10', 'home_team': 'Xavier',
                         'away_team': 'Iowa'}, idx2, ident)
    if got is not None:
        fail('date window', f'expected None, got {got!r}')

    if V.DATE_SLOP_DAYS != 1:
        fail('date slop', f'DATE_SLOP_DAYS is {V.DATE_SLOP_DAYS}; widening '
                          f'past 1 risks pairing a genuine home-and-home')


# ════════════════════════════════════════════════════════════════════
# 2 + 3. THE SITUATIONAL MATVIEW
# ════════════════════════════════════════════════════════════════════
def test_situational_migration() -> None:
    name, sql = _newest(r'situational|venue_splits',
                        'CREATE MATERIALIZED VIEW public.team_situational_records_full')
    if not sql:
        fail('situational migration', 'no migration found to check')
        return
    body = _strip_comments(sql)

    if 'ncaab_game_results' not in body:
        fail(name, 'does not read ncaab_game_results at all')
        return

    # Isolate the NCAAB legs: from the NCAAB sport literal to the end of
    # the all_games CTE.
    m = re.search(r"'NCAAB'\s+AS\s+sport", body)
    if not m:
        fail(name, "no \"'NCAAB' AS sport\" leg -- NCAAB was dropped from "
                   "the definition, which 20260905a and 20260906c each did "
                   "silently")
        return
    seg = body[m.start():]
    end = seg.find('PER-MARKET RECENCY')
    if end == -1:
        end = seg.find('seq_spread AS')
    ncaab = seg[:end] if end > 0 else seg

    if 'COALESCE(neutral_site' not in ncaab:
        fail(name, 'the NCAAB legs do not consult neutral_site. The '
                   'home/road split is counting games on a floor neither '
                   'team owns -- 266 of 1,692 fixtures, 225 of 365 teams')
    if re.search(r'\bTRUE\s+AS\s+is_home', ncaab):
        fail(name, 'an NCAAB leg still has a literal `TRUE AS is_home`. '
                   'is_home must be three-state so a neutral game falls '
                   'out of BOTH home and road')

    # Both legs, not just the home one.
    if ncaab.count('COALESCE(neutral_site') < 2:
        fail(name, f'only {ncaab.count("COALESCE(neutral_site")} of the 2 '
                   f'NCAAB legs consult neutral_site -- one side of every '
                   f'game would still be mis-tagged')

    # All six sports survived the FULL CREATE -- and BOTH legs of each.
    #
    # 2026-12-01: this was `if f"'{sport}'" not in body`, a presence check,
    # and mutation-testing escaped it: changing only the HOME leg's literal
    # from 'NHL' to 'XXX' left the away leg's 'NHL' in place, so the check
    # passed while that sport's home record silently vanished. Half a sport
    # is not caught by asking whether the sport is mentioned.
    #
    # The invariant is the LEG COUNT, measured on the all_games CTE alone so
    # the COMMENT prose and the `sr.sport = 'NBA'` join literals cannot pad
    # it: every sport reads its results table exactly twice, once per side.
    cte_start = body.find('WITH all_games AS (')
    cte_end = body.find('seq_spread AS (')
    cte = body[cte_start:cte_end] if (cte_start >= 0 and cte_end > cte_start) \
        else body
    expected = {'MLB', 'NCAAF', 'NFL', 'NHL', 'NBA', 'NCAAB'}
    for sport in sorted(expected):
        legs = len(re.findall(r'FROM\s+public\.%s_game_results'
                              % sport.lower(), cte))
        if legs != 2:
            fail(name, f'{sport} has {legs} UNION leg(s) in all_games, '
                       f'expected exactly 2 (home + away). This definition '
                       f'is a FULL CREATE and has silently dropped sports '
                       f'twice; one leg missing drops that sport\'s home or '
                       f'road record while leaving the sport mentioned.')

    # And the LABELS must be exactly those six, with no strays. The leg count
    # above still escaped a mutant that renamed a leg's label from 'NHL' to
    # 'XXX' while leaving the table read in place: the sport kept its two
    # legs, so the count passed, but half its rows would land under a sport
    # the app never queries. Set equality catches the typo and the stray.
    labels = set(re.findall(r"'([A-Z][A-Z0-9]{1,7})'", cte))
    if labels != expected:
        fail(name, f'sport labels in all_games are {sorted(labels)}, '
                   f'expected {sorted(expected)}. '
                   f'missing={sorted(expected - labels)} '
                   f'unexpected={sorted(labels - expected)} -- a mislabeled '
                   f'leg routes real games to a sport nothing reads.')

    # NCAAF must keep its own guard; it is the precedent this copies.
    if 'COALESCE(neutral_site, FALSE) = FALSE' not in body:
        fail(name, "NCAAF's own neutral-site guard disappeared")


# ════════════════════════════════════════════════════════════════════
# 4. THE TENDENCIES MATVIEW
# ════════════════════════════════════════════════════════════════════
def test_tendencies_migration() -> None:
    name, sql = _newest(r'tendencies|venue_splits',
                        'CREATE MATERIALIZED VIEW public.ncaab_team_home_road_tendencies')
    if not sql or 'ncaab_team_home_road_tendencies' not in sql:
        fail('tendencies migration', 'no definition found to check')
        return
    body = _strip_comments(sql)
    # The EXACT object name, terminated by ` AS`. 2026-12-01: a prefix match
    # here escaped a mutant that renamed the view to
    # `..._home_road_tendencies_v2` -- which still contains the prefix, so
    # the check passed while GameDetailV2 would read a view that no longer
    # exists under the name it queries. The name IS the contract with the
    # app, so it is asserted whole.
    CREATE = ('CREATE MATERIALIZED VIEW '
              'public.ncaab_team_home_road_tendencies AS')
    i = body.find(CREATE)
    if i == -1:
        near = body.find('CREATE MATERIALIZED VIEW '
                         'public.ncaab_team_home_road_tendencies')
        if near >= 0:
            fail(name, 'the tendencies view is created under a DIFFERENT '
                       'name than GameDetailV2 queries: '
                       + body[near:near + 90].split('\n')[0].strip())
        else:
            fail(name, 'no CREATE for ncaab_team_home_road_tendencies')
        return
    view = body[i:]
    j = view.find('GROUP BY team, season;')
    view = view[:j] if j > 0 else view

    if 'neutral' not in view:
        fail(name, 'the tendencies view has no neutral venue state, so '
                   'home_* and road_* still count neutral-site games')
    if 'neutral_games' not in view:
        fail(name, 'no neutral_games count. A venue split held back to 0-0 '
                   'with no denominator beside it is a thin split hiding '
                   'inside a fat one')

    # THE SUBTLE ONE. fav/dog must not route through venue, or adding a
    # third venue silently shrinks them.
    for line in view.split('\n'):
        if ('as_fav_ats' in line or 'as_dog_ats' in line) \
                and 'venue' in line:
            fail(name, 'as_fav/as_dog routes through `venue`: '
                       + line.strip()[:90]
                       + ' -- with a third venue these stop matching '
                         'neutral games and the fav/dog record shrinks '
                         'silently. Read the per-team ats outcome instead')
            break


# ════════════════════════════════════════════════════════════════════
# 5. NO NOTIFY pgrst
# ════════════════════════════════════════════════════════════════════
def test_no_notify() -> None:
    for pat in (r'situational|venue_splits', r'tendencies|venue_splits'):
        name, sql = _newest(pat)
        if sql and 'NOTIFY pgrst' in _strip_comments(sql):
            fail(name, "carries `NOTIFY pgrst` as a statement. It makes "
                       "Andy's SQL client report 42P01 whether the "
                       "migration succeeded or failed")


def main() -> int:
    print('=== test_ncaab_venue_splits_exclude_neutral ===')
    for fn in (test_venue_rule, test_situational_migration,
               test_tendencies_migration, test_no_notify):
        try:
            fn()
        except Exception as e:                                 # noqa: BLE001
            fail(fn.__name__, f'raised {e!r}')
    sit, _ = _newest(r'situational|venue_splits',
                        'CREATE MATERIALIZED VIEW public.team_situational_records_full')
    ten, _ = _newest(r'tendencies|venue_splits',
                        'CREATE MATERIALIZED VIEW public.ncaab_team_home_road_tendencies')
    print(f'  situational definition checked: {sit or "NONE FOUND"}')
    print(f'  tendencies  definition checked: {ten or "NONE FOUND"}')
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
