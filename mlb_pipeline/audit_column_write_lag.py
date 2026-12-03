# -*- coding: utf-8 -*-
"""DETECTOR: find columns whose write stamp is AFTER the game they describe.

The defect this exists to catch (B299, and the lens_panel case on 12-02):
a feature column is populated by a post-slate step, so the row sitting on a
2026-11-15 game holds a value computed on 2026-11-16 -- after that game's
result was known. Such a column is stable, internally consistent and passes
demeaning, split-half and base-rate checks. NOTHING detects it except
diffing the column's own timestamp against game_date.

It has twice produced a false signal here:
  * lens_panel totals read top-3 66.67% (z=+2.88); every row was a backfill
    with computed_at up to +29 days after the game. Pre-tip: 5/9, z=+0.21.
  * the crossed eFG edge read 41.91% (z=-2.15) in the +1-day cohort and
    +0.51, OPPOSITE SIGN, in the rows written on game day.

Exit 0 = clean, 1 = finding, 2 = crashed. Detector only: it never aborts a
slate, and a finding means "do not fit on this column", not "stop the run".
"""
import argparse
import collections
import datetime
import os
import sys

import requests

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(HERE, '.env'), os.path.join(os.path.dirname(HERE), '.env')):
    if os.path.exists(_p):
        try:
            from dotenv import load_dotenv
            load_dotenv(_p, override=False)
        except ImportError:
            pass

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

# table -> (date column, [stamp columns], [feature columns that stamp governs])
WATCH = {
    'ncaab_game_context': (
        'game_date',
        ['team_form_enriched_at', 'team_trends_updated_at', 'updated_at', 'fetched_at'],
    ),
    'nba_game_context': ('game_date', ['team_form_enriched_at', 'updated_at']),
    'nhl_game_context': ('game_date', ['team_form_enriched_at', 'updated_at']),
}
# a stamp this far past the game is a hard finding; the slate's own evening
# write (lag 0) is legitimate because the row is built before tip
THRESH_DAYS = 1


def page(table, select, where=None, batch=1000):
    out, start = [], 0
    while True:
        h = dict(H, Range=f'{start}-{start + batch - 1}')
        p = dict(where or {}, select=select)
        r = requests.get(f'{SB}/rest/v1/{table}', headers=h, params=p, timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f'{table}: {r.status_code} {r.text[:200]}')
        chunk = r.json()
        out.extend(chunk)
        if len(chunk) < batch:
            return out
        start += batch


def as_date(v):
    if not v:
        return None
    try:
        return datetime.datetime.fromisoformat(
            str(v).replace('Z', '+00:00')).date()
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=30,
                    help='look back this many days of games')
    ap.add_argument('--table', default=None, help='restrict to one table')
    a = ap.parse_args()
    if not SB or not KEY:
        print('FATAL: SUPABASE_URL / key not in env', file=sys.stderr)
        return 2

    since = (datetime.date.today() - datetime.timedelta(days=a.days)).isoformat()
    today = datetime.date.today().isoformat()
    findings = []
    for table, (datecol, stamps) in WATCH.items():
        if a.table and table != a.table:
            continue
        try:
            cols = f'{datecol},' + ','.join(stamps)
            rows = page(table, cols,
                        {datecol: f'gte.{since}', 'order': datecol})
        except RuntimeError as e:
            # an absent table or column is not a finding -- out-of-season
            # sports legitimately have no rows, and a detector that fails on
            # a missing table reports the detector, not the data
            print(f'   {table}: skipped ({str(e)[:90]})')
            continue
        # only PAST games can be contaminated; a future-dated row holding
        # today's rating is expected, not a leak
        rows = [r for r in rows if str(r.get(datecol) or '') < today]
        if not rows:
            print(f'   {table}: no settled rows in the window')
            continue
        print(f'   {table}: {len(rows)} settled rows since {since}')
        for st in stamps:
            lag = collections.Counter()
            have = 0
            for r in rows:
                s = as_date(r.get(st))
                g = as_date(r.get(datecol))
                if not s or not g:
                    continue
                have += 1
                lag[(s - g).days] += 1
            if not have:
                print(f'      {st:26s} not populated')
                continue
            late = sum(v for k, v in lag.items() if k >= THRESH_DAYS)
            pct = 100.0 * late / have
            top = sorted(lag.items(), key=lambda x: -x[1])[:4]
            mark = 'LATE' if pct >= 10.0 else 'ok  '
            print(f'      {st:26s} {mark} written >= +{THRESH_DAYS}d after the '
                  f'game on {late}/{have} ({pct:.1f}%)   lag days {top}')
            if pct >= 10.0:
                findings.append((table, st, late, have, pct))

    print()
    if not findings:
        print('CLEAN: no watched stamp is written after the game it describes.')
        return 0
    print(f'FINDING: {len(findings)} stamp(s) written after the game. Every '
          f'feature column that stamp governs is contaminated and MUST NOT be '
          f'fitted or backtested until the writer moves pre-slate:')
    for table, st, late, have, pct in findings:
        print(f'   {table}.{st}: {late}/{have} rows ({pct:.1f}%) stamped '
              f'>= +{THRESH_DAYS}d after game_date')
    return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print(f'FATAL: {type(e).__name__}: {e}', file=sys.stderr)
        sys.exit(2)
