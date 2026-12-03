# -*- coding: utf-8 -*-
"""B302 — re-point a stored TOTAL play at the market total it is actually on.

THE DEFECT. `multisport_line_poller.yml` runs `ncaab_odds_pull.py` every 30
minutes from noon to midnight ET and never runs `ncaab_game_context.py`. So
`close_total` is refreshed all afternoon while `primary_play` stays frozen
from the 10am build. The stored play keeps the line it was picked at, and
`jerry_reads.call_line` mirrors it, so the published number is a total the
market left hours ago.

MEASURED 2026-11-01..12-02:
  * call_line is >1pt from close_total on 191 of 299 total reads (64%)
  * the play's line is OUTSIDE the open-to-close range on 136 of 229, so it
    is not line movement; no duplicate fixtures, no index shift
  * the error is one-sided: UNDER picks sit +7.36 ABOVE the eventual close,
    OVER picks -14.42 BELOW it, favouring the pick on 160/191 = 83.8%
  * because we take OVER exactly when the captured total reads unusually
    LOW, every correction moves against us -- selection on the noise
  * graded at the real close the record is 90-170 (34.62%), not 140-120
  * spreads from the same writer are clean (+0.08 mean, 10/194 off by >1pt)

THE SIDE IS CHOSEN AGAINST THAT NUMBER, so this is not cosmetic. Marshall @
Youngstown St. 11-14 stored "Over 142.5" with open 159.5 and close 157.5 --
at the real number it is an UNDER.

This runs after the odds pull and re-points every stored total play at the
current total: same side where the edge survives, flipped where the real
number puts it on the other side, withdrawn where it no longer clears the
5-point bar. Totals only. Graded rows are never touched.

  python revalidate_total_plays.py                 # dry run, today + ahead
  python revalidate_total_plays.py --apply
  python revalidate_total_plays.py --days-back 32 --dry-run   # survey history
  python revalidate_total_plays.py --detect        # exit 1 if drift exists
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import os
import sys

import requests

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for _p in (os.path.join(HERE, '.env'), os.path.join(os.path.dirname(HERE), '.env')):
    if os.path.exists(_p):
        try:
            from dotenv import load_dotenv
            load_dotenv(_p, override=False)
        except ImportError:
            pass

from ncaab_game_context import revalidate_total_play, TOTAL_LINE_TOLERANCE

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
HW = dict(H, **{'Content-Type': 'application/json', 'Prefer': 'return=minimal'})
TABLE = 'ncaab_game_context'


def page(table, select, **params):
    out, start = [], 0
    while True:
        h = dict(H, Range=f'{start}-{start + 999}')
        r = requests.get(f'{SB}/rest/v1/{table}', headers=h,
                         params=dict(params, select=select), timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f'{table}: {r.status_code} {r.text[:200]}')
        chunk = r.json()
        out.extend(chunk)
        if len(chunk) < 1000:
            return out
        start += 1000


def patch(table, payload, **where):
    r = requests.patch(f'{SB}/rest/v1/{table}', headers=HW,
                       params=where, json=payload, timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f'PATCH {table}: {r.status_code} {r.text[:200]}')


def self_test():
    """Three real rows from the audit, plus the three things it must NOT do."""
    cases = [
        ('flip: the real close puts it on the other side',
         {'close_total': 157.5, 'open_total': 159.5, 'projected_total': 149.1},
         {'type': 'total', 'side': 'OVER', 'line': 142.5, 'tier': 'COVERAGE'},
         'flipped', 'Under 157.5'),
        ('withdraw: edge gone at the real number',
         {'close_total': 142.5, 'projected_total': 140.6},
         {'type': 'total', 'side': 'UNDER', 'line': 150.5, 'tier': 'COVERAGE'},
         'withdrawn', None),
        ('reline: same side, real number',
         {'close_total': 150.5, 'projected_total': 140.0},
         {'type': 'total', 'side': 'UNDER', 'line': 167.5, 'tier': 'COVERAGE'},
         'relined', 'Under 150.5'),
        ('a play already on its line is untouched',
         {'close_total': 150.5, 'projected_total': 143.0},
         {'type': 'total', 'side': 'UNDER', 'line': 150.5, 'tier': 'COVERAGE'},
         'unchanged', None),
        ('a SPREAD play is never touched',
         {'close_total': 150.5, 'projected_total': 143.0},
         {'type': 'spread', 'side': 'HOME', 'line': -3.5, 'label': 'Home -3.5',
          'tier': 'STRONG'},
         'unchanged', 'Home -3.5'),
        ('no market total: not judgeable, left alone',
         {'close_total': None, 'open_total': None, 'projected_total': 143.0},
         {'type': 'total', 'side': 'UNDER', 'line': 167.5, 'tier': 'COVERAGE'},
         'unchanged', None),
    ]
    bad = 0
    for name, ctx, pp, want_act, want_label in cases:
        got, act = revalidate_total_play(ctx, pp)
        ok = act == want_act and (want_label is None or got.get('label') == want_label)
        if act == 'withdrawn' and got.get('tier') != 'PASS':
            ok = False
        print(f'  {"ok  " if ok else "FAIL"} {name:48s} -> {act}')
        bad += (not ok)
    print(f'  {len(cases) - bad}/{len(cases)} passed')
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='write the repairs')
    ap.add_argument('--dry-run', action='store_true', help='explicit no-op (default)')
    ap.add_argument('--days-back', type=int, default=0,
                    help='also survey this many past days (history is reported, '
                         'and only repaired with --repair-history)')
    ap.add_argument('--days-ahead', type=int, default=3)
    ap.add_argument('--repair-history', action='store_true',
                    help='also rewrite past slates. Off by default: a graded '
                         'receipt is a published record, not a scratch value.')
    ap.add_argument('--detect', action='store_true',
                    help='exit 1 when any live play is off its line')
    ap.add_argument('--tol', type=float, default=TOTAL_LINE_TOLERANCE)
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not SB or not KEY:
        print('FATAL: SUPABASE_URL / key not in env', file=sys.stderr)
        return 2

    today = dt.date.today()
    lo = (today - dt.timedelta(days=max(0, a.days_back))).isoformat()
    hi = (today + dt.timedelta(days=a.days_ahead)).isoformat()
    rows = page(TABLE,
                'game_id,game_date,home_team,away_team,close_total,open_total,'
                'projected_total,primary_play',
                game_date=f'gte.{lo}', **{'game_date.lt': None} if False else {})
    rows = [r for r in rows if lo <= str(r.get('game_date') or '') <= hi]
    tot = [r for r in rows
           if isinstance(r.get('primary_play'), dict)
           and str(r['primary_play'].get('type')) == 'total']
    print(f'=== revalidate_total_plays · {lo} .. {hi} '
          f'{"[APPLY]" if a.apply else "[DRY]"} ===')
    print(f'  context rows in window: {len(rows)}   with a TOTAL play: {len(tot)}')

    acts = collections.Counter()
    changes = []
    for r in tot:
        new, act = revalidate_total_play(r, r['primary_play'], tol=a.tol)
        acts[act] += 1
        if act != 'unchanged':
            changes.append((r, new, act))
    print(f'  {dict(acts)}')

    live = [c for c in changes if str(c[0]['game_date']) >= today.isoformat()]
    hist = [c for c in changes if str(c[0]['game_date']) < today.isoformat()]
    print(f'  drifted: {len(changes)}  (live/upcoming {len(live)}, past {len(hist)})')

    if changes:
        print(f'\n  {"date":11s} {"matchup":40s} {"was":>18s} {"now":>18s}  action')
        for r, new, act in changes[:25]:
            was = f"{r['primary_play'].get('side')} {r['primary_play'].get('line')}"
            now = (f"{new.get('side')} {new.get('line')}" if new.get('side')
                   else f"PASS ({new.get('line')})")
            print(f"  {r['game_date']:11s} "
                  f"{(str(r['away_team'])[:18] + ' @ ' + str(r['home_team'])[:18]):40s} "
                  f"{was:>18s} {now:>18s}  {act}")
        if len(changes) > 25:
            print(f'  ... and {len(changes) - 25} more')

    # jerry_reads.call_* mirrors primary_play, and the read writer does not
    # run again before tip. Repairing the play alone would leave the stale
    # number on the surface Andy actually reads, so the mirror is synced
    # here too -- ungraded rows only, totals only.
    def sync_reads(targets):
        n = 0
        for r, new_pp, act in targets:
            try:
                reads = page('jerry_reads',
                             'id,game_id,call_market,call_side,call_line,result',
                             game_id=f'eq.{r["game_id"]}')
            except RuntimeError as e:
                print(f'   read lookup failed for {r["game_id"][:10]}: {str(e)[:70]}')
                continue
            for rd in reads:
                if str(rd.get('call_market') or '').lower() not in (
                        'total', 'totals', 'ou', 'o/u'):
                    continue
                if rd.get('result') is not None:
                    continue          # graded: a published record, left alone
                if act == 'withdrawn':
                    payload = {'call_market': 'pass', 'call_side': None,
                               'call_line': None, 'call_text': 'Pass',
                               'conviction': 0}
                else:
                    payload = {'call_side': new_pp.get('side'),
                               'call_line': new_pp.get('line'),
                               'call_text': new_pp.get('label')}
                patch('jerry_reads', payload, id=f'eq.{rd["id"]}')
                n += 1
        return n

    wrote = 0
    if a.apply and not a.dry_run:
        targets = changes if a.repair_history else live
        if hist and not a.repair_history:
            print(f'\n  {len(hist)} past slate(s) left alone — pass '
                  f'--repair-history to rewrite them. A graded receipt is a '
                  f'published record.')
        for r, new, act in targets:
            patch(TABLE, {'primary_play': new}, game_id=f'eq.{r["game_id"]}')
            wrote += 1
        synced = sync_reads(targets)
        print(f'\n  ✓ repaired {wrote} play(s), synced {synced} ungraded read(s)')
    elif changes:
        print('\n  dry run — nothing written. Re-run with --apply.')

    if a.detect and live:
        print(f'\nFINDING: {len(live)} live NCAAB total play(s) are not on the '
              f'market total. The odds poller refreshes close_total every 30 '
              f'minutes and does not recompute the play (B302).')
        return 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print(f'FATAL: {type(e).__name__}: {e}', file=sys.stderr)
        sys.exit(2)
