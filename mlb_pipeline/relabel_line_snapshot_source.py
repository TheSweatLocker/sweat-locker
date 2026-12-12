#!/usr/bin/env python3
"""Relabel line_snapshot rows that declare a producer other than the one stamped.

== WHY (2026-12-11) ======================================================
write_line_snapshot.py exploded every market segment out of the generic
<sport>_game_context.oddscrowd_snapshot column and hardcoded
`'source': 'oddscrowd'` on all of them, discarding the real producer that
each segment already carried in `raw['source']`.

Measured over the whole table on 2026-12-11:

    source='oddscrowd'            33,469 rows
      raw.source = 'so'           13,560   <- ScoresAndOdds, provably
      raw.source absent           19,909
      raw.source = 'oc'                0   <- not one row

Per sport, oddscrowd-labelled / provably 'so' / no declaration:

    MLB    16,882 /  1,151 / 15,731
    NCAAB   4,981 /  4,869 /    112
    NBA     3,890 /  3,201 /    689
    NHL     3,401 /  2,509 /    892
    NCAAF   3,087 /  1,830 /  1,257
    NFL     1,228 /      0 /  1,228

EVIDENCE-BASED, NOT A BLANKET RENAME. Only rows that DECLARE a producer are
touched. The 19,909 that declare nothing keep 'oddscrowd': NFL's are
1,228-of-1,228 undeclared and date from when OddsCrowd genuinely answered,
and splits_v2_pipeline already warned that a blanket oc->so "would have
thrown away a real source" ([[feedback_a_guards_blast_radius]]).

WHAT IT WAS COSTING: audit_sharp_source_calibration reads `oc` from
line_snapshot source='oddscrowd' and `so` from external_picks, so one feed
was measured twice and reported as two agreeing sources. It wrote
"OC NBA ml 7d n=22 68.18% edge +15.78pp" on 2026-12-12 for a feed that had
been serving 403 for three days.

Usage:  python relabel_line_snapshot_source.py --dry-run
        python relabel_line_snapshot_source.py --apply
"""
from __future__ import annotations
import argparse
import gzip
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / '.env')
SB = os.environ.get('SUPABASE_URL')
KEY = os.environ.get('SUPABASE_KEY') or os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=representation'}

#: segment code -> the source name the rest of the pipeline uses.
SEG_SOURCE = {
    'so': 'scoresandodds', 'oc': 'oddscrowd', 'fr': 'fadereport',
    'ftp': 'fadethepublic', 'cz': 'cleatz',
}

SPORTS = ['MLB', 'NCAAB', 'NBA', 'NHL', 'NCAAF', 'NFL']
REPAIR_DIR = Path(__file__).resolve().parent.parent / 'docs' / 'repairs'


def declared_source(raw) -> str | None:
    """The producer a segment declares, canonicalised. None when it declares
    nothing -- which is NOT the same as declaring OddsCrowd."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None
    if not isinstance(raw, dict):
        return None
    code = str(raw.get('source') or '').strip().lower()
    if not code:
        return None
    return SEG_SOURCE.get(code, code)


def needs_relabel(row: dict) -> bool:
    """True when the row's stamp contradicts what its own payload declares."""
    want = declared_source(row.get('raw'))
    if want is None:
        return False
    return str(row.get('source') or '') != want


def _count(path: str) -> int:
    r = requests.get(f'{SB}/rest/v1/{path}', timeout=60,
                     headers={**H_READ, 'Prefer': 'count=exact',
                              'Range': '0-0'})
    cr = r.headers.get('Content-Range') or ''
    try:
        return int(cr.split('/')[-1])
    except (ValueError, IndexError):
        return -1


def fetch_targets(sport: str, code: str) -> list:
    """Rows stamped 'oddscrowd' whose payload declares `code`."""
    out, seen = [], set()
    for off in range(0, 40000, 1000):
        r = requests.get(
            f'{SB}/rest/v1/line_snapshot'
            f'?source=eq.oddscrowd&sport=eq.{sport}'
            f'&raw->>source=eq.{code}'
            f'&select=id,sport,source,market,snapshot_ts,raw'
            f'&order=id.asc&limit=1000&offset={off}',
            headers=H_READ, timeout=60)
        if r.status_code != 200:
            print(f'  ! HTTP {r.status_code} :: {r.text[:200]}')
            return out
        chunk = r.json() or []
        if not isinstance(chunk, list):
            return out
        for row in chunk:
            if row['id'] not in seen:
                seen.add(row['id'])
                out.append(row)
        if len(chunk) < 1000:
            break
    return out


def relabel(ids: list, new_source: str, dry_run: bool = True) -> int:
    """PATCH in batches, verifying by READ-BACK of the returned rows.

    A 200 is not proof: `Prefer: return=representation` makes the server
    hand back what it stored, and we compare it
    ([[feedback_a_published_receipts_line_is_immutable]]).
    """
    if dry_run or not ids:
        return 0
    moved = 0
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        quoted = ','.join(str(x) for x in chunk)
        r = requests.patch(
            f'{SB}/rest/v1/line_snapshot?id=in.({quoted})',
            headers=H_WRITE, json={'source': new_source}, timeout=90)
        if r.status_code not in (200, 204):
            print(f'  ! PATCH {r.status_code} :: {r.text[:200]}')
            continue
        back = r.json() if r.status_code == 200 else []
        if not isinstance(back, list):
            print('  ! PATCH returned no representation; not counting')
            continue
        ok = [b for b in back if b.get('source') == new_source]
        if len(ok) != len(chunk):
            print(f'  ! read-back mismatch: asked {len(chunk)}, '
                  f'server confirms {len(ok)}')
        moved += len(ok)
    return moved


def run(dry_run: bool = True) -> int:
    if not (SB and KEY):
        print('SUPABASE_URL / SUPABASE_KEY missing'); return 1

    print('=== line_snapshot source relabel ===')
    print(f'    mode: {"DRY RUN" if dry_run else "APPLY"}')
    before = _count('line_snapshot?source=eq.oddscrowd&select=id')
    print(f"    rows stamped 'oddscrowd' before: {before}")

    plan, snapshot = [], []
    for sport in SPORTS:
        for code in sorted(SEG_SOURCE):
            if code == 'oc':
                continue           # already correct by definition
            rows = fetch_targets(sport, code)
            rows = [r for r in rows if needs_relabel(r)]
            if not rows:
                continue
            want = SEG_SOURCE[code]
            plan.append((sport, code, want, [r['id'] for r in rows]))
            snapshot.extend({'id': r['id'], 'sport': r['sport'],
                             'market': r.get('market'),
                             'snapshot_ts': r.get('snapshot_ts'),
                             'old_source': r['source'], 'new_source': want,
                             'declared': code} for r in rows)
            print(f'    {sport:6} {code:4} -> {want:14} {len(rows):6} rows')

    if not plan:
        print('    nothing to relabel'); return 0

    total = sum(len(ids) for _, _, _, ids in plan)
    print(f'    TOTAL to relabel: {total}')
    print(f'    left as oddscrowd (declare nothing): {before - total}')

    if dry_run:
        print('\n  [DRY] no writes. Re-run with --apply.')
        return 0

    REPAIR_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    # Gzipped JSONL, not indented JSON. 13,560 rows as indent=1 JSON is
    # 122,042 lines and 2.7 MB of repo; one compact object per line, gzipped,
    # is 46 KB and still greppable after `zcat`. The snapshot exists to prove
    # and reverse the write, which needs `id` + `old_source`, not pretty
    # printing.
    snap_path = REPAIR_DIR / f'line_snapshot_source_relabel_{stamp}.jsonl.gz'
    with gzip.open(snap_path, 'wt', encoding='utf-8', newline='\n',
                   compresslevel=9) as fh:
        for row in snapshot:
            fh.write(json.dumps(row, sort_keys=True, default=str) + '\n')
    print(f'    snapshot -> {snap_path} ({len(snapshot)} rows)')

    moved = 0
    for sport, code, want, ids in plan:
        n = relabel(ids, want, dry_run=False)
        moved += n
        print(f'    {sport:6} {code:4} -> {want:14} relabelled {n}/{len(ids)}')

    after = _count('line_snapshot?source=eq.oddscrowd&select=id')
    still = _count('line_snapshot?source=eq.oddscrowd'
                   '&raw->>source=not.is.null&select=id')
    print(f'\n    rows stamped oddscrowd after: {after} (was {before})')
    print(f'    relabelled: {moved}   expected: {total}')
    print(f'    VERIFY contradicting rows remaining: {still} (want 0)')
    return 0 if (still == 0 and moved == total) else 1


def _self_test() -> int:
    cases = [
        ({'source': 'oddscrowd', 'raw': {'source': 'so'}}, True, 'scoresandodds'),
        ({'source': 'oddscrowd', 'raw': {'source': 'SO'}}, True, 'scoresandodds'),
        ({'source': 'oddscrowd', 'raw': {'source': 'oc'}}, False, 'oddscrowd'),
        ({'source': 'oddscrowd', 'raw': {}}, False, None),
        ({'source': 'oddscrowd', 'raw': None}, False, None),
        ({'source': 'oddscrowd', 'raw': {'source': ''}}, False, None),
        ({'source': 'oddscrowd', 'raw': {'money': 61}}, False, None),
        ({'source': 'scoresandodds', 'raw': {'source': 'so'}}, False, 'scoresandodds'),
        ({'source': 'oddscrowd', 'raw': '{"source": "so"}'}, True, 'scoresandodds'),
        ({'source': 'oddscrowd', 'raw': 'not json'}, False, None),
        ({'source': 'oddscrowd', 'raw': {'source': 'fr'}}, True, 'fadereport'),
        ({'source': 'oddscrowd', 'raw': {'source': 'mystery'}}, True, 'mystery'),
        ({'source': 'oddscrowd', 'raw': [1, 2]}, False, None),
    ]
    bad = 0
    for row, want_flag, want_src in cases:
        got_src = declared_source(row.get('raw'))
        got_flag = needs_relabel(row)
        if got_src != want_src or got_flag != want_flag:
            bad += 1
            print(f'  FAIL {row} -> ({got_flag}, {got_src}) '
                  f'want ({want_flag}, {want_src})')
    print(f'  self-test: {len(cases) - bad}/{len(cases)} passed')
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--dry-run', action='store_true')
    g.add_argument('--apply', action='store_true')
    g.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    return run(dry_run=not a.apply)


if __name__ == '__main__':
    sys.exit(main())
