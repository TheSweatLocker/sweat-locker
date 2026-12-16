#!/usr/bin/env python3
"""Pins the two 2026-12-16 fixes in fill_ctx_close_from_line_history.py.

`pregame_lines` failed 9 of 9 days on this step. Two independent causes,
and only ONE of them was a bug in the usual sense.

== 1. EVERY DATE-CAPPED READ WAS A 400 (a real wiring error) ============
The per-matchup read caps `captured_at` with a window expressed as a LIST,
`['gte.X', 'lt.Y']`. `urlencode` without `doseq` stringifies it, so the
wire carried `captured_at=%5B%27gte.X%27,+%27lt.Y%27%5D` and PostgREST
answered **400 PGRST100: unexpected "[" expecting "not" or operator**.
On the 12-16 run both NHL targets failed that way and the pass then said
"no line_history under ANY id for that matchup" — which reads as an empty
feed, not a malformed query. The 400 is the only reason a reader would
ever have known.

== 2. line_history IS A ROLLING WINDOW (not a bug at all) ===============
NCAAB exited 1 every day with "line_history returned 0 NCAAB quotes since
2026-11-01 — WIRING ERROR, not an empty board." The read was fine; the
rows do not exist. Measured live on 2026-12-16:

    sport   oldest captured_at     earliest commence_time   Nov rows
    NCAAB   2026-12-02T20:06:27Z   2026-12-02T23:00:00Z            0
    NHL     2026-12-02T20:05:16Z   2026-12-03T00:40:00Z            0
    NBA     2026-12-02T20:05:31Z   2026-12-03T00:10:00Z            0

All 163 NCAAB targets are November games. Unreachable from this source,
permanently. Scoring that as a wiring error is the same mistake as scoring
a pick-lock refusal as a BLOCKED write.

**`feedback_zero_rows_is_a_wiring_error` still holds** and this test
guards it: zero rows for a sport in ANY window, and zero quotes for
targets INSIDE the window, both still exit 1.

    python test_line_history_window.py            # logic + source pins
    python test_line_history_window.py --live     # + prove the 400/200
"""
from __future__ import annotations

import io
import os
import re
import sys
import urllib.parse

SRC = 'fill_ctx_close_from_line_history.py'


def _encode(params, doseq):
    return urllib.parse.urlencode(params, safe='.,()*:', doseq=doseq)


def main() -> int:
    bad: list = []
    src = io.open(SRC, encoding='utf-8').read()

    # ── 1. the encoding, shown both ways ────────────────────────────────
    print('== the captured_at window on the wire ==')
    p = {'select': 'id', 'sport': 'eq.NHL',
         'captured_at': ['gte.2026-10-05', 'lt.2026-10-10']}
    broken, fixed = _encode(p, False), _encode(p, True)
    print(f'  without doseq: ...{broken.split("captured_at=")[1][:48]}')
    print(f'  with doseq   : captured_at=gte.2026-10-05&captured_at=lt...')
    if '%5B' not in broken:
        bad.append('the un-doseq encoding no longer produces a list repr, '
                   'so this test is not reproducing the original 400')
    else:
        print('  ok   the old form really did send a Python list repr')
    if fixed.count('captured_at=') != 2:
        bad.append('doseq did not split the window into two filters')
    else:
        print('  ok   doseq splits it into two filters PostgREST can AND')

    if 'doseq=True' not in src:
        bad.append(f'{SRC} no longer passes doseq=True — every date-capped '
                   f'read goes back to 400')
    else:
        print('  ok   the source passes doseq=True')

    # A plain string value must be untouched by doseq, or every other
    # filter in the file changes shape at the same time.
    one = {'sport': 'eq.NCAAB', 'order': 'captured_at.desc'}
    if _encode(one, True) != _encode(one, False):
        bad.append('doseq changed the encoding of plain string filters')
    else:
        print('  ok   plain string filters encode identically under doseq')

    # ── 2. the retention floor ──────────────────────────────────────────
    # The comparison itself is one date-string compare; it is re-checked
    # here AND source-pinned below, so a change to either is caught.
    print('\n== the retention floor splits reachable from unreachable ==')
    floor = '2026-12-02'
    rows = [{'game_date': '2026-11-02'}, {'game_date': '2026-12-01'},
            {'game_date': '2026-12-02'}, {'game_date': '2026-12-16'}]
    out = [c for c in rows if str(c['game_date'])[:10] < floor]
    keep = [c for c in rows if str(c['game_date'])[:10] >= floor]
    if len(out) == 2 and len(keep) == 2 and \
            keep[0]['game_date'] == floor:
        print(f'  ok   floor {floor}: 2 unreachable, 2 kept, boundary '
              f'date is INCLUSIVE (a game on the floor may have a quote)')
    else:
        bad.append(f'floor split wrong: out={out} keep={keep}')

    for needed, why in (
        ("str(c['game_date'])[:10] < _lh_floor",
         'targets before the floor are excluded'),
        ("str(c['game_date'])[:10] >= _lh_floor",
         'targets on or after the floor are kept'),
        ("'order': 'commence_time.asc'",
         'the floor is read from commence_time — the SAME column the '
         'discovery read filters on, not a second guess'),
    ):
        if needed in src:
            print(f'  ok   {why}')
        else:
            bad.append(f'{why} — missing: {needed}')

    # ── 3. the guard that must NOT have been weakened ────────────────────
    print('\n== zero rows is still a wiring error, where it should be ==')
    if 'holds ZERO %s rows in any window' in src and \
            'return 1' in src.split('holds ZERO %s rows in any window')[1][:400]:
        print('  ok   a sport with no line_history rows at all exits 1')
    else:
        bad.append('the zero-rows-for-the-sport branch no longer exits 1')
    if 'WIRING' in src and 'not an empty board' in src:
        print('  ok   the in-window zero-quote wiring check still exists')
    else:
        bad.append('the in-window wiring-error check was removed, not '
                   'narrowed — zero quotes inside the window must still '
                   'fail (feedback_zero_rows_is_a_wiring_error)')
    if 'could not read the line_history floor' in src:
        print('  ok   an unreadable floor exits 1 rather than being guessed')
    else:
        bad.append('a failed floor read no longer fails the run')

    # ── 4. live: the 400 and the 200, against the real API ──────────────
    if '--live' in sys.argv:
        print('\n== live: the same window, both encodings ==')
        import json
        import urllib.request
        envf = os.path.join(os.path.dirname(os.path.abspath(SRC)), '.env')
        if os.path.exists(envf):
            for line in io.open(envf, encoding='utf-8',
                                errors='replace').read().split('\n'):
                if '=' in line and not line.lstrip().startswith('#'):
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip())
        sb, key = os.environ.get('SUPABASE_URL'), os.environ.get('SUPABASE_KEY')
        if not (sb and key):
            bad.append('--live needs SUPABASE_URL / SUPABASE_KEY')
        else:
            def go(doseq):
                prm = {'select': 'game_id', 'sport': 'eq.NCAAB',
                       'order': 'captured_at.desc', 'limit': '2',
                       'captured_at': ['gte.2026-12-10', 'lt.2026-12-17']}
                r = urllib.request.Request(
                    f'{sb}/rest/v1/line_history?' + _encode(prm, doseq))
                r.add_header('apikey', key)
                r.add_header('Authorization', f'Bearer {key}')
                try:
                    with urllib.request.urlopen(r, timeout=60) as resp:
                        return resp.status, len(json.loads(resp.read()))
                except urllib.error.HTTPError as e:
                    return e.code, e.read().decode()[:90]
            st_bad, body_bad = go(False)
            st_ok, body_ok = go(True)
            print(f'  without doseq -> HTTP {st_bad}  {str(body_bad)[:70]}')
            print(f'  with doseq    -> HTTP {st_ok}  {body_ok} row(s)')
            if st_bad != 400:
                bad.append(f'the broken encoding no longer 400s (got '
                           f'{st_bad}) — the diagnosis may have moved')
            if st_ok != 200 or not isinstance(body_ok, int) or body_ok < 1:
                bad.append(f'the fixed encoding did not return rows '
                           f'({st_ok}/{body_ok})')

    print('\n' + '=' * 56)
    if bad:
        print(f'FAILED {len(bad)}')
        for b in bad:
            print(f'  - {b}')
        return 1
    print('all checks pass')
    return 0


if __name__ == '__main__':
    sys.exit(main())
