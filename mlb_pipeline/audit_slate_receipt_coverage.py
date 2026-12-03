# -*- coding: utf-8 -*-
"""Detector: a slate that produced READS but ZERO RECEIPTS is invisible.

2026-12-02. `public_receipts` held ZERO NCAAB rows for the date while every
other night of the season held 8-145. The pipeline had died at step 9 that
morning, so the receipt publisher never ran; the hand rebuild that followed
restored context, engine and reads -- everything a CARD needs -- and nothing
the RECORD needs.

Nothing anywhere said so. `grade_public_receipts` printed bridge lines for
NBA, NCAAF and NHL and no NCAAB line at all, which is an ABSENCE rather
than an error, and the app reads `surface_records` / `daily_surface_records`
-- never `public_receipts` directly -- so the night simply did not exist in
any record the user can see.

The check is deliberately crude, because the failure is crude: if a sport
has reads carrying an actionable call on a date, it must have receipts on
that date. Ratios are reported for information; only ZERO is a finding.

EXIT CODES (run_step --detector contract)
    0  every slate with reads has receipts
    1  FINDING -- at least one slate has reads and no receipts
    2+ crashed
"""
from __future__ import annotations
import argparse
import collections
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError, OSError):
        pass

_envfile = Path(__file__).parent / '.env'
if _envfile.exists():
    for _line in _envfile.read_text(encoding='utf-8').split('\n'):
        _line = _line.strip()
        if _line and not _line.startswith('#') and '=' in _line:
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

SB = (os.environ.get('SUPABASE_URL') or '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
if not SB or not KEY:
    print('audit_slate_receipt_coverage: SUPABASE_URL / key not set', file=sys.stderr)
    raise SystemExit(2)
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

# Sports whose game reads become surface='game_read' receipts. A sport out of
# season simply has no reads and is skipped -- an out-of-season sport cannot
# fail this check (feedback_a_detector_on_an_out_of_season_sport).
SPORTS = ('MLB', 'NFL', 'NCAAF', 'NCAAB', 'NBA', 'NHL')


def page(table, select, **params):
    out, start, batch = [], 0, 1000
    while True:
        h = dict(H, Range=f'{start}-{start + batch - 1}')
        p = dict(params, select=select)
        r = requests.get(f'{SB}/rest/v1/{table}', headers=h, params=p, timeout=120)
        r.raise_for_status()
        chunk = r.json()
        out.extend(chunk)
        if len(chunk) < batch:
            return out
        start += batch


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=3,
                    help='how many days back to check, today inclusive')
    a = ap.parse_args()

    today = date.today()
    window = [(today - timedelta(days=i)).isoformat() for i in range(a.days)]
    lo = min(window)

    # A FUTURE SLATE HAS READS AND NO RECEIPTS, AND THAT IS CORRECT.
    # The first version of this check flagged NBA and NHL on 2026-12-03 at
    # 00:00 ET -- 3 and 8 actionable reads, zero receipts -- for games that
    # had not been played. backfill_public_receipts deliberately skips a
    # future game (`skipped_future`: a frozen receipt for a game whose pick
    # can still change cannot be corrected), so the upcoming slate ALWAYS
    # looks like the defect. A detector that fires every single night is a
    # detector nobody reads.
    #
    # The cutoff is the UTC date, not the ET date, because that is when this
    # file's nightly pass runs: at 03:00-05:00 UTC the ET date is still the
    # slate date, so an ET cutoff would skip exactly the night being
    # checked, while the UTC date has already rolled over.
    # (feedback_a_props_table_game_date_is_not_playable,
    #  feedback_validate_a_gate_at_the_hour_it_runs)
    cutoff = datetime.now(timezone.utc).date().isoformat()

    findings = []
    print(f'=== slate receipt coverage · {lo}..{max(window)} ===')
    print(f'    slates on or after {cutoff} (UTC) are UPCOMING -- reported for '
          f'information, never a finding')

    for sport in SPORTS:
        try:
            reads = page('jerry_reads', 'game_date,call_market,conviction',
                         sport=f'eq.{sport}', game_date=f'gte.{lo}')
            recs = page('public_receipts', 'game_date,surface,result',
                        sport=f'eq.{sport}', game_date=f'gte.{lo}')
        except requests.HTTPError as e:
            print(f'  {sport}: read failed ({e}) -- cannot conclude, skipped')
            continue

        # A read is ACTIONABLE only with a market. conviction 0 is a
        # WITHDRAWAL, not a low score, and must not count toward the
        # denominator (feedback_conviction_zero_is_a_withdrawal_not_a_low_score).
        rd = collections.Counter()
        for x in reads:
            if x.get('call_market') and (x.get('conviction') or 0) > 0:
                rd[str(x['game_date'])] += 1
        rc = collections.Counter(str(x['game_date']) for x in recs)

        dates = sorted(set(rd) | set(rc), reverse=True)
        dates = [d for d in dates if d in window]
        if not dates:
            print(f'  {sport}: no reads and no receipts in the window '
                  f'(out of season, or no slate)')
            continue

        for d in dates:
            n_read, n_rec = rd.get(d, 0), rc.get(d, 0)
            if n_read > 0 and n_rec == 0 and d >= cutoff:
                print(f'  {sport} {d}: {n_read} actionable read(s), 0 receipts '
                      f'-- UPCOMING slate, expected, not a finding')
            elif n_read > 0 and n_rec == 0:
                findings.append((sport, d, n_read))
                print(f'  {sport} {d}: *** {n_read} actionable read(s) and '
                      f'ZERO receipts -- this slate is invisible to every '
                      f'record surface ***')
            elif n_read == 0 and n_rec > 0:
                print(f'  {sport} {d}: {n_rec} receipt(s) with no actionable '
                      f'read (withdrawals or non-read surfaces) -- ok')
            else:
                ratio = (n_rec / n_read) if n_read else 0.0
                print(f'  {sport} {d}: {n_read} read(s) -> {n_rec} receipt(s) '
                      f'({ratio:.2f}x)')

    print()
    if findings:
        print(f'FINDING: {len(findings)} slate(s) produced reads and no receipts:')
        for sport, d, n in findings:
            print(f'   - {sport} {d}: {n} actionable read(s), 0 receipts')
        print()
        print('Repair:  python backfill_public_receipts.py --sport <SPORT> '
              '--source jerry_reads --days 3')
        print('Then:    python compute_surface_records.py   '
              '(the app reads surface_records, NOT public_receipts)')
        return 1

    print('every slate with actionable reads has receipts')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as e:
        print(f'audit_slate_receipt_coverage CRASHED: {e!r}', file=sys.stderr)
        raise SystemExit(2)
