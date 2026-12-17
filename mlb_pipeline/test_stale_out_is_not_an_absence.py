#!/usr/bin/env python3
"""A dropped-from-the-feed player is not out, and a half-timed card has no lock.

== 2026-12-17 · WHAT ANDY CAUGHT ==========================================
He was handed two closing claims on the owner card and said "verify what
you're saying, I don't understand and it doesn't sound right". Both were
checked. One was wrong and one was right, and each had a mechanism:

  1. `nba_game_context.away_starters_out` said FOUR Dallas starters were
     out. Caleb Martin had played the previous night. 82 of 161 standing
     OUTs were stale, some from October, and Denver's ONLY listed absence
     was stamped 10-30. Cause: `latest_injuries()` deduped to each
     player's newest row but never asked whether that row was in the
     CURRENT pull -- and ESPN clears a returning player by dropping him
     from the feed, not by changing his status.

  2. The card promised "Locks 6:40 PM ET" while its own POTD tipped at
     6:00. Cause: `locks_at` was min() over whatever `line_history`
     resolved, and the Murray St. md5 id had no row there, so it was
     dropped. NCAAB resolves 0/14 in that table, and NCAAB tips EARLIEST
     on most multi-sport nights -- so the pick that should SET the lock is
     exactly the one that falls out of it.

Both are silent-on-read bugs: the column is populated, the banner renders,
and nothing errors. Only a measurement shows it. Hence these pins.

    python test_stale_out_is_not_an_absence.py
"""
from __future__ import annotations

import datetime as dt
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

FAILS = []


def chk(cond, label):
    print(f'  {"ok  " if cond else "FAIL"} {label}')
    if not cond:
        FAILS.append(label)


def _src(name):
    return io.open(Path(__file__).parent / name, encoding='utf-8').read()


# ───────────────────────── 1. the injury recency filter ────────────────
def test_injuries():
    print('\n== nba injuries: only the current report counts ==')
    import enrich_nba_injuries_to_context as E

    chk(E.LATEST_BATCH_TOLERANCE_S < 339,
        'the batch tolerance stays under the 339s minimum gap between '
        f'consecutive pulls, else two batches merge; is '
        f'{E.LATEST_BATCH_TOLERANCE_S}')
    chk(E.MIN_BATCH_TEAMS <= 26 and E.MIN_BATCH_ROWS <= 77,
        'the completeness floors sit under the observed minima (26 teams, '
        '77 rows) so a normal pull is never mistaken for truncated')

    now = dt.datetime(2026, 12, 17, 18, 40, 30, tzinfo=dt.timezone.utc)

    def rows_for(batch_teams, extra=()):
        """A full-looking current batch, plus whatever stale rows."""
        out = []
        for i in range(batch_teams):
            ab = sorted(E.ABBREV)[i]
            out.append({'player_name': f'Fresh {i}', 'team_abbrev': ab,
                        'status': 'OUT',
                        'updated_at': now.isoformat()})
            out.append({'player_name': f'Also {i}', 'team_abbrev': ab,
                        'status': 'OUT',
                        'updated_at': now.isoformat()})
            out.append({'player_name': f'Third {i}', 'team_abbrev': ab,
                        'status': 'OUT',
                        'updated_at': now.isoformat()})
        out.extend(extra)
        return out

    stale = {'player_name': 'Caleb Martin', 'team_abbrev': 'DAL',
             'status': 'OUT',
             'updated_at': (now - dt.timedelta(days=8)).isoformat()}
    split = {'player_name': 'Split Commit', 'team_abbrev': 'DAL',
             'status': 'OUT',
             'updated_at': (now - dt.timedelta(seconds=60)).isoformat()}

    orig = E.page
    try:
        # --- a complete batch clears the stale name ---------------------
        E.page = lambda t, p, cap=0: rows_for(29, [stale, split])
        inj, raw, meta = E.latest_injuries()
        names = {p for (_t, p) in inj}
        chk(meta['filtered'] is True,
            'a 29-team batch is complete, so the filter runs')
        chk(E._key('Caleb Martin') not in names,
            'a player absent from the current pull is DROPPED -- this is '
            'the 12-17 bug')
        chk(E._key('Split Commit') in names,
            f'a row {E.LATEST_BATCH_TOLERANCE_S}s inside the newest stamp '
            'is still the same batch, so a split commit is not discarded')
        chk(meta['dropped'] == 1 and
            any(r[1] == 'Caleb Martin' for r in meta['dropped_rows']),
            'the drop is REPORTED by name, never silent -- a real absence '
            'falling out has to be visible to the operator')

        # --- a truncated batch must NOT clear anything ------------------
        E.page = lambda t, p, cap=0: rows_for(3, [stale])
        inj, raw, meta = E.latest_injuries()
        chk(meta['filtered'] is False,
            'a 3-team batch is truncated, so the filter is skipped')
        chk(E._key('Caleb Martin') in {p for (_t, p) in inj},
            'a truncated pull keeps stale absences rather than wiping '
            'them -- reading a depleted team as HEALTHY is the worse error')
        chk('under the' in meta['why'],
            'and it says why, so the skip is explainable')

        # --- GTD is still not an absence, and the old dedupe still works -
        E.page = lambda t, p, cap=0: rows_for(29, [
            {'player_name': 'Two Rows', 'team_abbrev': 'DAL',
             'status': 'GTD', 'updated_at': now.isoformat()},
            {'player_name': 'Two Rows', 'team_abbrev': 'DAL',
             'status': 'OUT',
             'updated_at': (now - dt.timedelta(seconds=30)).isoformat()}])
        inj, raw, meta = E.latest_injuries()
        row = inj.get(('Dallas Mavericks', E._key('Two Rows')))
        chk(row is not None and str(row['status']).upper() == 'GTD',
            'within one batch the NEWEST row per player still wins, so a '
            'GTD upgrade is not overwritten by the earlier OUT')

        # --- no rows at all does not raise ------------------------------
        E.page = lambda t, p, cap=0: []
        inj, raw, meta = E.latest_injuries()
        chk(inj == {} and raw == 0 and meta['filtered'] is False,
            'an empty table returns empty, never raises')
    finally:
        E.page = orig

    chk(E._ts('2026-12-17T18:40:30.4731+00:00') is not None
        and (E._ts('2026-12-17T18:40:30.4731+00:00')
             > E._ts('2026-12-17T18:40:30.473+00:00')),
        'stamps are PARSED, not string-compared -- Postgres trims trailing '
        'zeros from microseconds so lexical order is wrong')

    src = _src('enrich_nba_injuries_to_context.py')
    chk('A DEDUPE IS NOT A RECENCY FILTER' in src,
        'the file records why the dedupe alone was not enough')
    chk(re.search(r'82\b.*stale|stale.*\b82\b', src),
        'and the measured 82-of-161 that proved it')


# ───────────────────── 2. the card lock time ───────────────────────────
def test_lock():
    print('\n== card lock: no lock unless every pick is timed ==')
    import card_lock_banner as CLB

    t = dt.datetime(2026, 12, 17, 23, 0, tzinfo=dt.timezone.utc)

    def get(table, **p):
        ids = p['game_id'].split('in.(')[1].rstrip(')').split(',')
        if table == 'line_history':      # times only the NBA game, as on 12-17
            return [{'game_id': g,
                     'commence_time': (t + dt.timedelta(hours=1)).isoformat()}
                    for g in ids if g == 'nba1']
        if table == 'ncaab_game_context':
            return [{'game_id': g, 'game_time_et': t.isoformat()}
                    for g in ids]
        return []

    locks, timed, untimed = CLB.lock_time_for_card(
        get, [('ncaab1', 'NCAAB'), ('nba1', 'NBA')])
    chk(not untimed and len(timed) == 2,
        'the NCAAB id line_history cannot see is timed from its own '
        f'context table; untimed={untimed}')
    chk(locks == t - dt.timedelta(minutes=CLB.LOCK_MARGIN_MIN),
        'and it SETS the lock, because it tips first -- the 12-17 bug was '
        f'locking off the later game; got {locks}')
    chk(locks < t, 'the lock is before the first tip, not after it')

    def blind(table, **p):
        ids = p['game_id'].split('in.(')[1].rstrip(')').split(',')
        return ([{'game_id': g, 'commence_time': t.isoformat()}
                 for g in ids if g == 'nba1']
                if table == 'line_history' else [])

    locks2, timed2, untimed2 = CLB.lock_time_for_card(
        blind, [('ncaab1', 'NCAAB'), ('nba1', 'NBA')])
    chk(locks2 is None,
        'ONE untimed pick means NO lock -- min() over the survivors is '
        f'always too late; got {locks2}')
    chk(untimed2 == ['ncaab1'] and timed2,
        'and it names both what it missed and what it got')

    chk('MLB' not in CLB.TIP_COLUMN,
        'MLB has no tip column in mlb_game_context, so it is deliberately '
        'absent and an untimed MLB id refuses')
    chk(CLB.TIP_COLUMN['NCAAB'][1] == 'game_time_et'
        and CLB.TIP_COLUMN['NBA'][1] == 'commence_time_utc'
        and CLB.TIP_COLUMN['NHL'][1] == 'commence_time'
        and CLB.TIP_COLUMN['NFL'][1] == 'kickoff_utc'
        and CLB.TIP_COLUMN['NCAAF'][1] == 'kickoff_utc',
        'every fallback column is the one the live schema actually has')

    # the call sites must pass the SPORT -- a bare id loses the fallback
    app = _src('apply_owner_card_to_blob.py')
    pairs = re.findall(r"\(x\.get\('game_id'\), x\.get\('sport'\)\)", app)
    chk(len(pairs) >= 2,
        'both the Sweat Card and the Sharp pass (game_id, sport) pairs, '
        f'not bare ids; found {len(pairs)}')
    chk('lock_time_for_card' in app and
        not re.search(r'_CLB\.lock_time\(', app),
        'and both go through lock_time_for_card, not the unguarded '
        'lock_time(commence_times(...))')
    chk(re.search(r'_slocks', app) and 'locks_at=_slocks' in app,
        'the Sharp stamps ITS OWN lock -- it can hold a play the Sweat '
        'Card does not')


def main():
    test_injuries()
    test_lock()
    print(f'\n{len(FAILS)} failed' if FAILS else '\nALL PASS')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
