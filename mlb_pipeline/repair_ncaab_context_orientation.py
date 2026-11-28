#!/usr/bin/env python3
"""Swap home_team/away_team on ncaab_game_context rows whose orientation is
inverted relative to ncaab_game_results. Read-only unless --apply.

== WHY (2026-11-28) =====================================================
Andy, after being shown the North Texas case: "okay then fix them".

ncaab_game_context and ncaab_game_results disagree about which team is home
on 27 of 1,135 matched games since 2026-11-01. TWO INDEPENDENT WITNESSES say
results is right and context is wrong:

  * results.game_id encodes {date}_{away}_{home} -- 1,412 rows match that
    pattern, 0 match {home}_{away}. So results is internally self-consistent.
  * public_receipts.matchup, written by a different writer entirely, reads
    "North Texas @ North Dakota St.", "UAB @ Rhode Island",
    "Texas A&M @ Marquette" -- agreeing with results on every case checked.

WHY THIS ONLY TOUCHES TWO COLUMNS, AND ONLY SOME ROWS
The 27 split into two opposite failure modes, and they need opposite fixes:

  (b) 17 games -- the price STAYED IN THE SLOT. context and results carry
      IDENTICAL home_ml_close / away_ml_close values and differ only in which
      team name sits in home_team / away_team. So the slot data is right and
      the LABELS are wrong: swapping the two name columns makes the entire
      row -- every home_*/away_* pair in a 117-column table, not just ML --
      agree with results at once. That is this script.

  (a) 5 games -- the price TRAVELLED WITH THE TEAM. Jacksonville St./Pacific
      on 11-25: context has Pacific=-180/JSU=150 and results has
      Pacific=-185/JSU=150, so context's (team -> price) pairing is already
      CORRECT and only home/away is wrong. Swapping names here would BREAK a
      correct pairing. Fixing these needs every side-keyed column in the row
      judged individually, because each one may have followed the team or the
      slot. NOT TOUCHED -- reported for Andy.

  (c) 5 games -- a NULL price on one side, so nothing adjudicates them.
      NOT TOUCHED.

A blanket swap would have corrupted (a) and guessed at (c). The mode is
derived per row, never assumed
([[feedback_a_guards_blast_radius]], [[feedback_snapshot_before_the_mutation]]).

RUN LOG. 2026-11-28 15:59Z --apply: patched 17, failed 0, read-back 17 of 17
now agree. Snapshot docs/repairs/ncaab_orientation_20261128T155933Z.json.
A plan-only rerun since then shows (b)=0, (a)=5, (c)=5, so the 17 are done and
the 10 judgement cases remain. THESE COUNTS ARE A DATED MEASUREMENT, not a
spec -- rerun plan-only rather than trusting them
([[feedback_a_stub_can_outlive_its_blocker]]).

SAFETY
  * --apply is required to write. Default prints the plan.
  * Every affected row is snapshotted to
    docs/repairs/ncaab_orientation_<ts>.json BEFORE the first PATCH.
  * Read-back after: a 204 is not proof the row changed.

USAGE
    python repair_ncaab_context_orientation.py              # plan only
    python repair_ncaab_context_orientation.py --apply
    python repair_ncaab_context_orientation.py --since 2026-10-01
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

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
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = dict(H_READ, **{'Content-Type': 'application/json',
                          'Prefer': 'return=representation'})

CTX = 'ncaab_game_context'
RES = 'ncaab_game_results'
SNAP_DIR = Path(__file__).resolve().parent.parent / 'docs' / 'repairs'


def _page(table: str, cols: str, since: str) -> list:
    out, last = [], None
    while True:
        p = [('select', cols), ('game_date', f'gte.{since}'),
             ('order', 'game_id.asc'), ('limit', '1000')]
        if last:
            p.append(('game_id', f'gt.{last}'))
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=p,
                         timeout=180)
        if r.status_code not in (200, 206):
            print(f'  ! {table} {r.status_code} {(r.text or "")[:160]}')
            return out
        b = r.json()
        if not b:
            break
        out += b
        last = b[-1]['game_id']
        if len(b) < 1000:
            break
    return out


def _pair_key(row: dict) -> tuple:
    return (str(row.get('game_date')),
            tuple(sorted([str(row.get('home_team')), str(row.get('away_team'))])))


def classify(c: dict, r: dict) -> str:
    """'agree' | 'b' (slot-kept, safe to swap names) | 'a' | 'c'."""
    if str(c.get('home_team')) == str(r.get('home_team')):
        return 'agree'
    ch, ca = c.get('home_ml_close'), c.get('away_ml_close')
    rh, ra = r.get('home_ml_close'), r.get('away_ml_close')
    if any(v is None for v in (ch, ca, rh, ra)):
        return 'c'
    # Slot-for-slot identical -> the labels are what is wrong.
    if ch == rh and ca == ra:
        return 'b'
    # Price followed the team -> pairing is already right, labels are not.
    truth = {str(r['home_team']): rh, str(r['away_team']): ra}
    ctxp = {str(c['home_team']): ch, str(c['away_team']): ca}
    if all(truth.get(t) == ctxp.get(t) for t in truth):
        return 'a'
    return 'a'          # any other disagreement needs a human, not a swap


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--since', default='2026-11-01')
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()
    if not SB or not KEY:
        print('SUPABASE_URL / SUPABASE_KEY not set')
        return 1

    ctx = _page(CTX, 'game_id,game_date,home_team,away_team,'
                     'home_ml_close,away_ml_close', a.since)
    res = _page(RES, 'game_id,game_date,home_team,away_team,'
                     'home_ml_close,away_ml_close', a.since)
    rmap: dict = {}
    for x in res:
        rmap.setdefault(_pair_key(x), []).append(x)

    buckets: dict = {'agree': [], 'a': [], 'b': [], 'c': [], 'nomatch': []}
    for c in ctx:
        hits = rmap.get(_pair_key(c))
        if not hits:
            buckets['nomatch'].append(c)
            continue
        if len(hits) > 1:
            buckets['a'].append((c, hits[0]))   # ambiguous: needs a human
            continue
        kind = classify(c, hits[0])
        buckets[kind].append(c if kind == 'agree' else (c, hits[0]))

    print(f'== ncaab orientation repair · since {a.since} '
          f'{"· APPLY" if a.apply else "· PLAN ONLY"} ==')
    print(f'  context rows      {len(ctx)}')
    print(f'  orientation agree {len(buckets["agree"])}')
    print(f'  mode (b) FIXABLE  {len(buckets["b"])}   swap home_team/away_team')
    print(f'  mode (a) SKIPPED  {len(buckets["a"])}   price followed the team')
    print(f'  mode (c) SKIPPED  {len(buckets["c"])}   NULL price, unadjudicable')
    print(f'  unmatched         {len(buckets["nomatch"])}')

    fixable = buckets['b']
    if not fixable:
        print('\nnothing to repair')
        return 0

    print(f'\nplan ({len(fixable)} row(s)):')
    for c, r in fixable:
        print(f'  {c["game_date"]}  {c["game_id"][:12]}  '
              f'"{c["away_team"]} @ {c["home_team"]}"  ->  '
              f'"{r["away_team"]} @ {r["home_team"]}"'
              f'   (ml slots unchanged: h={c["home_ml_close"]} '
              f'a={c["away_ml_close"]})')

    for c, r in buckets['a'] + buckets['c']:
        print(f'  SKIP {c["game_date"]}  "{c["away_team"]} @ {c["home_team"]}" '
              f'ctx h={c.get("home_ml_close")} a={c.get("away_ml_close")} | '
              f'res "{r["away_team"]} @ {r["home_team"]}" '
              f'h={r.get("home_ml_close")} a={r.get("away_ml_close")}')

    if not a.apply:
        print('\n(plan only — rerun with --apply to write)')
        return 0

    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    snap = SNAP_DIR / f'ncaab_orientation_{ts}.json'
    snap.write_text(json.dumps(
        {'since': a.since, 'captured_at': ts,
         'rows': [c for c, _r in fixable]}, indent=2), encoding='utf-8')
    print(f'\nsnapshot -> {snap}')

    wrote = failed = 0
    for c, r in fixable:
        body = {'home_team': r['home_team'], 'away_team': r['away_team']}
        resp = requests.patch(
            f'{SB}/rest/v1/{CTX}', headers=H_WRITE,
            params={'game_id': f'eq.{c["game_id"]}'},
            data=json.dumps(body), timeout=60)
        if resp.status_code in (200, 204):
            wrote += 1
        else:
            failed += 1
            print(f'  ! patch {c["game_id"][:12]} -> {resp.status_code} '
                  f'{(resp.text or "")[:140]}')
    print(f'  patched {wrote}, failed {failed}')

    # Read back. A 204 is not proof.
    ctx2 = _page(CTX, 'game_id,game_date,home_team,away_team,'
                      'home_ml_close,away_ml_close', a.since)
    by_id = {str(x['game_id']): x for x in ctx2}
    still = 0
    for c, r in fixable:
        now = by_id.get(str(c['game_id']))
        if not now or str(now.get('home_team')) != str(r['home_team']):
            still += 1
            print(f'  ! NOT FIXED {c["game_id"][:12]}')
    print(f'  read-back: {len(fixable) - still} of {len(fixable)} now agree '
          f'with {RES}')
    return 1 if (failed or still) else 0


if __name__ == '__main__':
    raise SystemExit(main())
