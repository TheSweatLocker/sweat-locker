# -*- coding: utf-8 -*-
"""One-time repair: delete the fabricated docsports `total` rows.

== WHY (2026-12-11) =================================================
Audit b3cc52ea found that EVERY docsports `total` row in the database
carried one of only two lines, in every sport -- 40.5 and 36.5 -- and
all 132 were OVER. A total-pick stream is never 100% one side.

The cause was in `externals_docsports.py`: the parser read
`text[:12000]` of the whole page, which includes a "DAILY FREE PICKS /
More Free Picks" promo block advertising OTHER sports' picks, and
`_PICK_TOTAL` was tried FIRST. So an NFL promo line --
"ATLANTA FALCONS @ CLEVELAND Pick: OVER 36.5" -- pre-empted the real
pick on every article it scraped. Fixed in the same commit; the parser
now reads a window anchored inside `_article_body` and refuses a total
outside `TOTAL_LINE_BAND`.

The rows it already wrote are the damage this script removes:

    NBA    total  43-0   100.0%
    NCAAB  total  24-0   100.0%
    NHL    total   0-47    0.0%
    NCAAF  total   2-0
    NFL    total   0-2
    (plus 14 ungraded)                      132 rows, 118 graded

Those rates were LIVE in `external_source_calibration` at the 7d, 30d
and lifetime windows as of computed_date 2026-12-11, so anything
reading calibration maximally trusted docsports NBA totals and
maximally faded its NHL totals, both off a parse bug.

== WHY DELETE AND NOT VOID ==========================================
`external_picks` is scraped INPUT, not a published record. There is no
void sentinel on the table -- `result` holds only W/L/P/NULL -- and a
sentinel that works only because `_norm_result` falls through to '' is
the kind of implicit behaviour that breaks on the next reader. These
rows record nothing that happened; they are scrape artifacts. Every row
is snapshotted to docs/repairs/ before the delete
([[feedback_snapshot_before_the_mutation]]).

== WHAT IT REFUSES TO DO ============================================
It deletes ONLY rows that are source=docsports AND surface=total AND
pick_line in {40.5, 36.5}. A docsports total at any other line is left
alone, so if the parser ever wrote a real one this cannot take it. It
re-reads the row set after the delete and fails loudly if anything
matching the predicate survives, rather than trusting a 204
([[feedback_a_refused_upsert_freezes_a_lie]]).

== THE DOWNSTREAM COPY IS NOT SWEPT =================================
Deleting the picks does NOT clear `external_source_calibration`.
`audit_external_source_calibration.py` upserts on
(source, sport, surface, window_label, computed_date) and has NO
stale-key sweep, so a key whose picks are gone keeps its last value
forever -- verified after the picks delete: docsports NBA total still
read 43-0 / 100.0% at computed_date 2026-12-11.

`compute_external_source_records.py` grew exactly this sweep on
2026-08-26 after SBR MLB total 0-85 survived the same way, but it
sweeps `external_source_track_record` only. So phase 2 here deletes
every docsports `total` calibration row -- all of them are derived from
the 132 fabricated picks and none is recoverable as anything else
([[feedback_a_dead_value_keyed_on_itself_is_immortal]]).

Usage:
    python purge_docsports_fabricated_totals.py --dry-run
    python purge_docsports_fabricated_totals.py --apply
    python purge_docsports_fabricated_totals.py --self-test
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ.get('SUPABASE_URL')
KEY = os.environ.get('SUPABASE_KEY')
HDR = {'apikey': KEY, 'Authorization': f'Bearer {KEY}',
       'Content-Type': 'application/json'}

#: The two lines the promo block ever supplied. A docsports total at any
#: other value is NOT touched.
FABRICATED_LINES = (40.5, 36.5)

SNAP_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'docs', 'repairs')


def _req(method: str, path: str, body=None, extra_hdr=None):
    url = f'{SB}/rest/v1/{urllib.parse.quote(path, safe="?&=,.:*()+/!~-")}'
    hdr = dict(HDR)
    if extra_hdr:
        hdr.update(extra_hdr)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=hdr, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')


def is_fabricated(row: dict) -> bool:
    """The delete predicate, as a pure function so it can be tested.

    All three conditions must hold. `pick_line` is compared as a float
    because PostgREST returns numerics as numbers but a CSV reload or a
    jsonb round-trip can hand back a string.
    """
    if str(row.get('source', '')).lower() != 'docsports':
        return False
    if str(row.get('surface', '')).lower() != 'total':
        return False
    try:
        line = float(row.get('pick_line'))
    except (TypeError, ValueError):
        return False
    return any(abs(line - f) < 1e-9 for f in FABRICATED_LINES)


def fetch_targets() -> list:
    out, off = [], 0
    while True:
        st, d = _req('GET',
                     'external_picks?source=eq.docsports&surface=eq.total'
                     f'&select=*&order=id.asc&limit=1000&offset={off}')
        if st != 200 or not isinstance(d, list):
            raise SystemExit(f'read failed: {st} {str(d)[:300]}')
        out.extend(d)
        if len(d) < 1000:
            return out
        off += 1000


def main(argv) -> int:
    if '--self-test' in argv:
        return _self_test()
    apply = '--apply' in argv
    if not apply and '--dry-run' not in argv:
        print(__doc__)
        return 2

    rows = fetch_targets()
    targets = [r for r in rows if is_fabricated(r)]
    spared = [r for r in rows if not is_fabricated(r)]

    from collections import Counter
    by = Counter((r['sport'], str(r.get('result'))) for r in targets)
    print(f'docsports total rows in DB: {len(rows)}')
    print(f'  matching the fabricated predicate: {len(targets)}')
    print(f'  SPARED (other lines, left alone):  {len(spared)}')
    for k in sorted(by):
        print(f'    {k[0]:<6} result={k[1]:<5} {by[k]}')
    sides = Counter(r['pick_side'] for r in targets)
    print(f'  sides: {dict(sides)}   lines: '
          f'{dict(Counter(r["pick_line"] for r in targets))}')
    if not targets:
        print('  (picks already clean)')
        return purge_calibration(apply)

    if not apply:
        purge_calibration(apply)
        print('\nDRY RUN — nothing deleted. Re-run with --apply.')
        return 0

    os.makedirs(SNAP_DIR, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    snap = os.path.join(SNAP_DIR, f'docsports_total_purge_{stamp}.json')
    with open(snap, 'w', encoding='utf-8') as fh:
        json.dump({'reason': 'promo-block total pre-empted the real pick; '
                             'see externals_docsports.py WHY 2026-12-11',
                   'predicate': {'source': 'docsports', 'surface': 'total',
                                 'pick_line_in': list(FABRICATED_LINES)},
                   'deleted_count': len(targets),
                   'rows': targets}, fh, indent=1, default=str)
    print(f'\nsnapshot: {snap}')

    ids = [r['id'] for r in targets]
    deleted = 0
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        st, d = _req('DELETE',
                     'external_picks?id=in.(%s)' % ','.join(map(str, chunk)),
                     extra_hdr={'Prefer': 'return=representation'})
        if st not in (200, 204):
            raise SystemExit(f'delete failed: {st} {str(d)[:300]}')
        deleted += len(d) if isinstance(d, list) else len(chunk)
    print(f'delete returned {deleted} row(s)')

    # READ-BACK. A 200 does not prove the rows are gone.
    left = [r for r in fetch_targets() if is_fabricated(r)]
    if left:
        raise SystemExit(f'FAIL: {len(left)} fabricated row(s) survived '
                         f'the delete, e.g. id={left[0]["id"]}')
    print(f'read-back: 0 fabricated docsports total rows remain '
          f'({len(fetch_targets())} docsports total rows total)')
    return purge_calibration(apply)


def fetch_calibration() -> list:
    out, off = [], 0
    while True:
        st, d = _req('GET',
                     'external_source_calibration?source=eq.docsports'
                     '&surface=eq.total&select=*&order=cal_id.asc'
                     f'&limit=1000&offset={off}')
        if st != 200 or not isinstance(d, list):
            raise SystemExit(f'calibration read failed: {st} {str(d)[:300]}')
        out.extend(d)
        if len(d) < 1000:
            return out
        off += 1000


def purge_calibration(apply: bool) -> int:
    """Phase 2: the derived copy in external_source_calibration.

    Scoped to source=docsports AND surface=total, the exact key space
    the 132 fabricated picks fed. Every other source and surface is
    untouched.
    """
    rows = fetch_calibration()
    print(f'\nphase 2 — external_source_calibration, docsports/total: '
          f'{len(rows)} row(s)')
    if not rows:
        print('  (calibration already clean)')
        return 0
    from collections import Counter
    by = Counter((r['sport'], r['window_label']) for r in rows)
    dates = sorted({r['computed_date'] for r in rows})
    print(f'  computed_date span: {dates[0]} .. {dates[-1]} '
          f'({len(dates)} date(s))')
    for k in sorted(by):
        print(f'    {k[0]:<6} {k[1]:<9} {by[k]} row(s)')
    worst = [r for r in rows if r.get('hit_pct') in (100.0, 0.0)]
    print(f'  rows reading exactly 100% or 0%: {len(worst)} of {len(rows)}')
    if not apply:
        return 0

    os.makedirs(SNAP_DIR, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    snap = os.path.join(SNAP_DIR, f'docsports_calibration_purge_{stamp}.json')
    with open(snap, 'w', encoding='utf-8') as fh:
        json.dump({'reason': 'derived from the 132 fabricated docsports '
                             'total picks deleted in phase 1',
                   'deleted_count': len(rows), 'rows': rows},
                  fh, indent=1, default=str)
    print(f'  snapshot: {snap}')

    ids = [r['cal_id'] for r in rows]
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        st, d = _req('DELETE', 'external_source_calibration?cal_id=in.(%s)'
                     % ','.join(map(str, chunk)))
        if st not in (200, 204):
            raise SystemExit(f'calibration delete failed: {st} '
                             f'{str(d)[:300]}')
    left = fetch_calibration()
    if left:
        raise SystemExit(f'FAIL: {len(left)} calibration row(s) survived')
    print('  read-back: 0 docsports/total calibration rows remain')
    return 0


def _self_test() -> int:
    fails = []

    def ck(name, got, want):
        if got != want:
            fails.append(f'{name}: got {got!r} want {want!r}')

    base = {'source': 'docsports', 'surface': 'total', 'pick_line': 40.5}
    ck('40.5 docsports total', is_fabricated(base), True)
    ck('36.5 docsports total', is_fabricated({**base, 'pick_line': 36.5}),
       True)
    ck('string line still caught',
       is_fabricated({**base, 'pick_line': '36.5'}), True)
    # A REAL total must be spared, including one near a fabricated value.
    ck('142.5 spared', is_fabricated({**base, 'pick_line': 142.5}), False)
    ck('41.5 spared', is_fabricated({**base, 'pick_line': 41.5}), False)
    ck('40.0 spared', is_fabricated({**base, 'pick_line': 40.0}), False)
    ck('null line spared', is_fabricated({**base, 'pick_line': None}), False)
    # Another source or surface at the same line is NOT ours to delete.
    ck('other source spared',
       is_fabricated({**base, 'source': 'pickdawgz'}), False)
    ck('other surface spared',
       is_fabricated({**base, 'surface': 'rl'}), False)
    ck('case insensitive source',
       is_fabricated({**base, 'source': 'DocSports'}), True)
    ck('missing keys spared', is_fabricated({}), False)
    for f in fails:
        print('FAIL', f)
    print(f"purge self-test: {'PASS' if not fails else 'FAIL'} "
          f"({len(fails)} failure(s))")
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
