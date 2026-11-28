#!/usr/bin/env python3
"""Detector: do a sport's context and results tables agree on who is home?

== WHY (2026-11-28 . B252/B253) ========================================
Andy: "okay then fix them and why does things like this keep happening",
then: "well build and fix the b252 issue as well".

ncaab_game_context and ncaab_game_results disagreed about the home team on
27 of 1,135 matched games. The repair was the easy half. The hard half is
that NOTHING WAS WATCHING -- the disagreement sat there for 26 days across
every surface that reads "the home price", and was found by hand.

WHAT THE 27 TURNED OUT TO BE, measured before this was written:
  * 27 of 27 were is_neutral_site=True, against a 19.4% base rate among
    matched games. ZERO of the 893 true home games disagreed.
  * At a neutral site there IS no home team. The book designates one by
    convention and revises it; ESPN picks its own. Neither is wrong.
So a detector that simply fired on "the two tables disagree" would cry wolf
on ~11% of neutral games forever, and get muted. That is the trap this
script is built to avoid.

THE DEFECT IS A ROW THAT DISAGREES WITH ITSELF, NOT TWO SOURCES THAT
DISAGREE WITH EACH OTHER. The real bug was ncaab_odds_pull.patch_context
writing prices keyed on game_id alone: when the book flipped its designated
home between the builder's insert and the puller's run, the away team's
price landed in home_ml_close while home_team still named the other team.
That row contradicts ITS OWN prices, and every reader of home_* got the
wrong side with close_spread's sign inverted. So this classifies each
disagreement:

  DESYNC        context's prices sit slot-for-slot identical to results'
                while the NAMES are opposite -- the prices came from the
                other orientation. A real defect. EXIT NON-ZERO.
  CONVENTION    the row is internally consistent (each team keeps its own
                price); the two sources merely chose different nominal
                homes. Expected at a neutral site. Reported, not failed.
  UNADJUDICABLE a NULL price on one side, so nothing decides it. Reported.

AND A DISAGREEMENT ON A NON-NEUTRAL GAME FAILS ON SIGHT. The base rate
there is 0 of 893, so one occurrence is a finding rather than noise
([[feedback_verdicts_issued_without_a_sample_size]]).

RUNS PREGAME, WHICH IS THE WHOLE POINT. ncaab_odds_pull writes its results
rows at PULL time under a name-encoding slug, not after the final whistle,
so this comparison is available before tip -- a post-mortem detector cannot
protect a pick that is already posted.

COLUMNS ARE RESOLVED FROM THE LIVE SCHEMA, PER TABLE, NEVER FROM A MAP.
The same quantity is home_ml_close on NBA context and close_home_ml on NBA
results. Three separate bugs this week came from a hardcoded alias that
named a column the table does not have, so this asks the table and SAYS
which name it used; a table with no usable column is reported as
unmeasurable rather than passing quietly
([[feedback_absent_key_makes_a_gate_dead]],
 [[feedback_football_and_the_rest_name_columns_differently]]).

USAGE
    python audit_orientation_agreement.py
    python audit_orientation_agreement.py --sport NCAAB --since 2026-11-01
    python audit_orientation_agreement.py --verbose
"""
from __future__ import annotations

import argparse
import os
import sys

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:                                              # noqa: BLE001
    pass
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:                                              # noqa: BLE001
    pass

SB = os.environ.get('SUPABASE_URL', '')
KEY = os.environ.get('SUPABASE_KEY', '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

SPORTS = ['MLB', 'NFL', 'NCAAF', 'NBA', 'NHL', 'NCAAB']

#: Resolved as a FAMILY, never column-by-column. Priority order only --
#: which family a table actually has is asked of the table itself.
#:
#: Resolving home and away independently is its own bug: nfl_game_context
#: carries home_ml_close but NOT away_ml_close, so a per-column search
#: returns the mismatched pair home_ml_close/close_away_ml -- two different
#: columns, with different fill, compared as if they were the two sides of
#: one market ([[feedback_a_zero_fill_column_can_have_a_populated_twin]]).
#: This detector found that on its own first run.
ML_FAMILIES = (('home_ml_close', 'away_ml_close'),
               ('close_home_ml', 'close_away_ml'),
               ('home_ml_odds', 'away_ml_odds'))
DATE_COLS = ('game_date', 'game_day', 'date')

#: A non-neutral disagreement has a 0-of-893 base rate, so one is a finding.
MAX_NONNEUTRAL_FLIPS = 0
#: A desync is the defect this exists for; it is now guarded upstream.
MAX_DESYNC = 0


def _cols(table: str) -> set:
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                     params={'select': '*', 'limit': '1'}, timeout=60)
    if r.status_code != 200:
        return set()
    b = r.json()
    return set(b[0].keys()) if b else set()


def _first(cands, cols):
    for c in cands:
        if c in cols:
            return c
    return None


def _ml_family(cols: set):
    """(home_col, away_col) from the first family this table has BOTH of."""
    for h, a in ML_FAMILIES:
        if h in cols and a in cols:
            return h, a
    return None, None


def _page(table: str, select: str, date_col: str, since: str) -> list:
    """Keyset paging on game_id, to beat the 1000-row cap without offsets."""
    out, last = [], None
    while True:
        p = [('select', select), (date_col, f'gte.{since}'),
             ('order', 'game_id.asc'), ('limit', '1000')]
        if last is not None:
            p.append(('game_id', f'gt.{last}'))
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=p,
                         timeout=180)
        if r.status_code not in (200, 206):
            print(f'    ! {table} HTTP {r.status_code} '
                  f'{(r.text or "")[:140]}')
            return out
        b = r.json()
        if not b:
            break
        out += b
        last = b[-1].get('game_id')
        if len(b) < 1000 or last is None:
            break
    return out


def _pair(row: dict, dcol: str) -> tuple:
    return (str(row.get(dcol)),
            tuple(sorted([str(row.get('home_team')),
                          str(row.get('away_team'))])))


def classify(c: dict, r: dict, chm, cam, rhm, ram, priced: bool) -> str:
    """DESYNC | CONVENTION | UNADJUDICABLE for a row pair that disagrees."""
    if not priced:
        return 'UNADJUDICABLE'
    ch, ca = c.get(chm), c.get(cam)
    rh, ra = r.get(rhm), r.get(ram)
    if any(v is None for v in (ch, ca, rh, ra)):
        return 'UNADJUDICABLE'
    # Slot-for-slot identical: the prices came from the other orientation.
    if ch == rh and ca == ra:
        return 'DESYNC'
    return 'CONVENTION'


def check_sport(sport: str, since: str, verbose: bool) -> dict:
    ctx_t = f'{sport.lower()}_game_context'
    res_t = f'{sport.lower()}_game_results'
    o: dict = {'sport': sport, 'fails': [], 'notes': []}

    cc, rc = _cols(ctx_t), _cols(res_t)
    if not cc or not rc:
        o['notes'].append(f'{sport}: {ctx_t if not cc else res_t} unreadable '
                          f'or empty -- NOT MEASURED')
        return o
    for need in ('home_team', 'away_team'):
        if need not in cc or need not in rc:
            o['notes'].append(f'{sport}: no {need} on both tables -- '
                              f'NOT MEASURED')
            return o

    cdate, rdate = _first(DATE_COLS, cc), _first(DATE_COLS, rc)
    chm, cam = _ml_family(cc)
    rhm, ram = _ml_family(rc)
    if not cdate or not rdate:
        o['notes'].append(f'{sport}: no date column -- NOT MEASURED')
        return o
    priced = all([chm, cam, rhm, ram])
    o['notes'].append(
        f'{sport}: ctx {ctx_t}.{cdate} ml={chm}/{cam} | '
        f'res {res_t}.{rdate} ml={rhm}/{ram}'
        + ('' if priced else '  (no ML pair -- cannot classify, '
                             'disagreements reported as UNADJUDICABLE)'))

    neutral = 'is_neutral_site' if 'is_neutral_site' in cc else None
    csel = ','.join([x for x in ['game_id', cdate, 'home_team', 'away_team',
                                 chm, cam, neutral] if x])
    rsel = ','.join([x for x in ['game_id', rdate, 'home_team', 'away_team',
                                 rhm, ram] if x])
    ctx = _page(ctx_t, csel, cdate, since)
    res = _page(res_t, rsel, rdate, since)
    if not ctx or not res:
        o['notes'].append(f'{sport}: ctx={len(ctx)} res={len(res)} rows since '
                          f'{since} -- NOT MEASURED')
        return o

    rmap: dict = {}
    for x in res:
        rmap.setdefault(_pair(x, rdate), []).append(x)

    tally = {'matched': 0, 'agree': 0, 'desync': 0, 'convention': 0,
             'unadj': 0, 'ambiguous': 0, 'nomatch': 0,
             'neutral_matched': 0, 'nonneutral_flips': 0}
    detail = []
    for c in ctx:
        hits = rmap.get(_pair(c, cdate))
        if not hits:
            tally['nomatch'] += 1
            continue
        if len(hits) > 1:
            tally['ambiguous'] += 1
            continue
        r = hits[0]
        tally['matched'] += 1
        is_n = bool(c.get(neutral)) if neutral else None
        if is_n:
            tally['neutral_matched'] += 1
        if str(c.get('home_team')) == str(r.get('home_team')):
            tally['agree'] += 1
            continue

        kind = classify(c, r, chm, cam, rhm, ram, priced)
        tally[{'DESYNC': 'desync', 'CONVENTION': 'convention',
               'UNADJUDICABLE': 'unadj'}[kind]] += 1
        if is_n is False:
            tally['nonneutral_flips'] += 1
        detail.append((kind, c, r, is_n))

    o['tally'] = tally
    o['detail'] = detail

    dis = tally['matched'] - tally['agree']
    rate = dis / tally['matched'] * 100 if tally['matched'] else 0.0
    print(f'\n  {sport}: matched {tally["matched"]}  agree {tally["agree"]}  '
          f'disagree {dis} ({rate:.2f}%)  '
          f'[unmatched {tally["nomatch"]}, ambiguous {tally["ambiguous"]}]')
    print(f'    DESYNC {tally["desync"]}  |  CONVENTION '
          f'{tally["convention"]}  |  UNADJUDICABLE {tally["unadj"]}'
          + (f'  |  neutral-site matched {tally["neutral_matched"]}'
             if neutral else '  |  no is_neutral_site column on this sport'))

    for kind, c, r, is_n in detail:
        if not verbose and kind != 'DESYNC' and is_n is not False:
            continue
        flag = '  <<NON-NEUTRAL' if is_n is False else ''
        print(f'      {kind:14s} {c.get(cdate)}  '
              f'ctx "{c.get("away_team")} @ {c.get("home_team")}"  '
              f'res "{r.get("away_team")} @ {r.get("home_team")}"{flag}')

    if tally['desync'] > MAX_DESYNC:
        o['fails'].append(
            f'{sport}: {tally["desync"]} row(s) carry prices from the '
            f'OPPOSITE orientation to their own home_team/away_team. Every '
            f'reader of the home price gets the other side and close_spread '
            f'is sign-inverted. Repair with '
            f'repair_ncaab_context_orientation.py, and check the price '
            f'writer guards orientation (ncaab_odds_pull.patch_context).')
    if tally['nonneutral_flips'] > MAX_NONNEUTRAL_FLIPS:
        o['fails'].append(
            f'{sport}: {tally["nonneutral_flips"]} disagreement(s) on games '
            f'that are NOT neutral-site. The base rate there was 0 of 893, '
            f'so this is not convention drift -- one of the two writers has '
            f'home and away genuinely backwards.')
    return o


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default=None, help='one of ' + ','.join(SPORTS))
    ap.add_argument('--since', default='2026-11-01')
    ap.add_argument('--verbose', action='store_true')
    a = ap.parse_args()
    if not SB or not KEY:
        print('SUPABASE_URL / SUPABASE_KEY not set')
        return 1

    sports = [a.sport.upper()] if a.sport else SPORTS
    print(f'== orientation agreement | since {a.since} '
          f'| {", ".join(sports)} ==')

    fails, notes, measured = [], [], 0
    for sp in sports:
        try:
            o = check_sport(sp, a.since, a.verbose)
        except Exception as e:                                 # noqa: BLE001
            # A crash must not read as a pass.
            fails.append(f'{sp}: check raised {type(e).__name__}: {e}')
            continue
        notes += o['notes']
        fails += o['fails']
        if o.get('tally'):
            measured += 1

    print('\n-- resolved columns ' + '-' * 48)
    for n in notes:
        print(f'  {n}')

    if not measured:
        print('\nNOT MEASURED on any sport -- a detector that measures '
              'nothing is not a pass.')
        return 1

    print('\n' + '=' * 70)
    if fails:
        print(f'FAIL | {len(fails)} finding(s)')
        for f in fails:
            print(f'  X {f}')
        return 1
    print(f'PASS | {measured} sport(s) measured, no desync and no '
          f'non-neutral disagreement')
    print('  (CONVENTION differences at neutral sites are expected and are '
          'NOT failures -- join on the sorted team pair, never on home_team)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
