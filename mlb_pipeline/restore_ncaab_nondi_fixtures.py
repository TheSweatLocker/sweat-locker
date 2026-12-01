# -*- coding: utf-8 -*-
"""Put back the REAL half of every row the phantom prune had to delete.

== WHY THIS EXISTS =======================================================
`prune_ncaab_phantom_fixtures.py` deletes rows whose VISITOR was
misresolved off ESPN's mascot field onto a random D-I school. It has to
delete the whole row, because it cannot write the real visitor's name --
a non-D-I school with no entry in `ncaab_team_aliases`.

But each of those rows is HALF REAL. A D-I school genuinely hosted a
non-D-I opponent and genuinely posted that score. Deleting the row
removes a fabricated game from the away team's record AND a real game
from the home team's. Measured on tonight's slate: dropping both halves
left **48 of 104** teams short of their own `ncaab_team_stats` 2026-27
record, sixteen of them short by exactly one win -- the real win over a
non-D-I opponent, gone with the fake visitor.

`ncaab_team_stats` counts those games, so the two sources cannot
reconcile while the rows are absent.

== WHAT IT WRITES ========================================================
The prune's snapshot carries the real matchup ESPN reported:

    row.away_team  'Georgia Southern'          <- fabricated
    real_matchup   'Reinhardt Eagles @ Mercer Bears'

So the visitor IS known -- as an ESPN display name rather than a
canonical alias. This re-inserts the row with that name, keyed on a
game_id composed from it, preserving the date, the home team and both
scores. Nothing is invented: every value comes from the snapshot.

The away name is deliberately left as ESPN's display string. It will not
resolve against `ncaab_team_aliases`, and that is correct -- a lookup
miss on a non-D-I school is honest, where a fabricated D-I opponent is
not ([[feedback_a_lookup_miss_became_a_settled_void]]).

== WHAT IT REFUSES =======================================================
  * a game_id that already exists (no overwrite, ever)
  * a snapshot row carrying a close_spread/close_total or any graded
    result -- the prune refuses those too, so one here means the
    snapshot is not what this script is for
  * a row whose real_matchup does not split on ' @ '
  * a row whose home team in real_matchup does not start with the home
    team the row stored, which would mean the snapshot pairs a visitor
    with the wrong host

Dry by default.

USAGE:
    python restore_ncaab_nondi_fixtures.py                      # dry, newest snapshot
    python restore_ncaab_nondi_fixtures.py --apply
    python restore_ncaab_nondi_fixtures.py --snapshot PATH --apply
    python restore_ncaab_nondi_fixtures.py --self-test
"""
from __future__ import annotations
import argparse
import collections
import glob
import json
import os
import sys
from pathlib import Path

import requests

for _l in open(Path(__file__).parent / '.env').read().split('\n'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H = {'apikey': K, 'Authorization': 'Bearer ' + K}
H_WRITE = dict(H)
H_WRITE.update({'Content-Type': 'application/json',
                'Prefer': 'return=minimal'})
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

GRADE_COLS = ('close_spread', 'close_total', 'spread_result',
              'total_result', 'run_line_result')


def compose_id(game_date: str, away: str, home: str) -> str:
    """Match the writer: ncaab_YYYYMMDD_AWAY_HOME, spaces to underscores."""
    d = str(game_date)[:10].replace('-', '')
    return ('ncaab_%s_%s_%s' % (d, away, home)).replace(' ', '_')


def season_for(game_date: str) -> str:
    y, m = int(str(game_date)[:4]), int(str(game_date)[5:7])
    return '%d-%s' % (y, str(y + 1)[2:]) if m >= 7 else \
        '%d-%s' % (y - 1, str(y)[2:])


def plan(entry: dict) -> tuple[dict | None, str]:
    """Turn one snapshot entry into a row to insert, or a refusal."""
    row = entry.get('row') or {}
    real = str(entry.get('real_matchup') or '')
    for c in GRADE_COLS:
        if row.get(c) is not None:
            return None, 'carries %s' % c
    if ' @ ' not in real:
        return None, 'real_matchup does not split on " @ "'
    away_real, home_real = (s.strip() for s in real.split(' @ ', 1))
    if not away_real:
        return None, 'empty real visitor'
    home = str(row.get('home_team') or '')
    if not home:
        return None, 'no stored home team'
    # The host check only has to catch a snapshot pairing a visitor with the
    # WRONG school; the prune already confirmed this row against ESPN for
    # that date and host, so a strict prefix match is both redundant and
    # wrong across naming conventions -- it rejected 15 valid rows where the
    # two sources name the same school differently ('Tennessee Martin' vs
    # 'UT Martin Skyhawks', 'Louisiana Monroe' vs 'UL Monroe Warhawks').
    # A token-PREFIX match in either direction, min 3 characters, is what
    # covers the real naming spread without letting junk through:
    #   VMI / VMI Keydets                     'vmi'  == 'vmi'
    #   Hawaii / Hawai'i Rainbow Warriors     'hawai' prefixes 'hawaii'
    #   Penn / Pennsylvania Quakers           'penn' prefixes 'pennsylvania'
    #   SIUE / SIU Edwardsville Cougars       'siu'  prefixes 'siue'
    # and still refuses the three rows whose snapshot names a non-D-I
    # school as the HOST, which is not a fixture this script can restore:
    #   Illinois Chicago / 'Bethesda Flames'
    #   Washington St.   / 'Misericordia Cougars'
    def toks(s):
        return [t for t in ''.join(
            ch if ch.isalnum() else ' ' for ch in s.lower()).split()
            if len(t) >= 3]
    ta, tb = toks(home), toks(home_real)
    if not any(x.startswith(y) or y.startswith(x) for x in ta for y in tb):
        return None, ('real_matchup host %r shares no token with stored '
                      'home %r' % (home_real, home))
    hs, as_ = row.get('home_score'), row.get('away_score')
    if hs is None or as_ is None:
        return None, 'no score'
    gd = str(row.get('game_date'))[:10]
    return {
        'game_id': compose_id(gd, away_real, home),
        'game_date': gd,
        'season': season_for(gd),
        'home_team': home,
        'away_team': away_real,
        'home_score': int(hs),
        'away_score': int(as_),
        'home_win': bool(int(hs) > int(as_)),
        'total_points': int(hs) + int(as_),
    }, ''


def _self_test() -> int:
    ok = True
    e = {'row': {'game_id': 'ncaab_20261102_Georgia_Southern_Mercer',
                 'game_date': '2026-11-02', 'away_team': 'Georgia Southern',
                 'home_team': 'Mercer', 'away_score': 53, 'home_score': 90,
                 'close_spread': None, 'close_total': None,
                 'spread_result': None, 'total_result': None,
                 'run_line_result': None},
         'real_matchup': 'Reinhardt Eagles @ Mercer Bears'}
    r, why = plan(e)
    exp = 'ncaab_20261102_Reinhardt_Eagles_Mercer'
    if not r or r['game_id'] != exp:
        print('FAIL id: %s (%s)' % (r and r['game_id'], why)); ok = False
    if r and (r['away_team'] != 'Reinhardt Eagles'
              or r['home_win'] is not True or r['total_points'] != 143
              or r['season'] != '2026-27'):
        print('FAIL fields: %s' % r); ok = False
    # refuses a graded row
    e2 = json.loads(json.dumps(e)); e2['row']['close_total'] = 140.5
    if plan(e2)[0] is not None:
        print('FAIL: accepted a row carrying close_total'); ok = False
    # refuses a mismatched host
    e3 = json.loads(json.dumps(e)); e3['real_matchup'] = 'Reinhardt Eagles @ Duke Blue Devils'
    if plan(e3)[0] is not None:
        print('FAIL: accepted a mismatched host'); ok = False
    # season boundary
    if season_for('2027-02-10') != '2026-27':
        print('FAIL season feb'); ok = False
    if season_for('2026-11-02') != '2026-27':
        print('FAIL season nov'); ok = False
    print('self-test: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


def existing_ids(ids: list) -> set:
    out = set()
    ids = sorted({i for i in ids if i})
    for i in range(0, len(ids), 50):
        chunk = ','.join('"%s"' % x for x in ids[i:i + 50])
        r = requests.get('%s/rest/v1/ncaab_game_results' % SB, headers=H,
                         params={'select': 'game_id',
                                 'game_id': 'in.(%s)' % chunk},
                         timeout=40)
        if r.status_code != 200:
            print('  ! existence probe HTTP %s %s'
                  % (r.status_code, r.text[:160]))
            continue
        for row in r.json() or []:
            out.add(str(row.get('game_id')))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--snapshot')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    here = os.path.dirname(os.path.abspath(__file__))
    snap = a.snapshot
    if not snap:
        cands = sorted(glob.glob(os.path.join(
            here, '_phantom_snapshot_*.json')))
        if not cands:
            print('no _phantom_snapshot_*.json found; run the prune first')
            return 1
        snap = cands[-1]
    print('snapshot: %s' % snap)
    entries = json.load(open(snap, encoding='utf-8'))
    print('  rows in snapshot: %d' % len(entries))

    rows, refused = [], []
    for e in entries:
        r, why = plan(e)
        if r is None:
            refused.append((e.get('row', {}).get('game_id'), why))
        else:
            rows.append(r)
    print('  planned inserts: %d   refused: %d' % (len(rows), len(refused)))
    for gid, why in refused[:12]:
        print('     REFUSED %s: %s' % (gid, why))

    # never overwrite
    have = existing_ids([r['game_id'] for r in rows])
    dupes = [r for r in rows if r['game_id'] in have]
    rows = [r for r in rows if r['game_id'] not in have]
    print('  already present (skipped): %d' % len(dupes))
    for r in dupes[:6]:
        print('     SKIP %s' % r['game_id'])

    # a composed id must be unique within the batch too
    seen = collections.Counter(r['game_id'] for r in rows)
    clash = [g for g, n in seen.items() if n > 1]
    if clash:
        print('  ! %d duplicate composed ids inside the batch, dropping all '
              'copies: %s' % (len(clash), clash[:4]))
        rows = [r for r in rows if seen[r['game_id']] == 1]

    print('')
    print('  %-46s %-26s %s' % ('game_id', 'real visitor', 'score'))
    for r in rows[:18]:
        print('  %-46s %-26s %d-%d'
              % (r['game_id'][:45], r['away_team'][:25],
                 r['away_score'], r['home_score']))
    if len(rows) > 18:
        print('  ... %d more' % (len(rows) - 18))

    c = collections.Counter(r['home_team'] for r in rows)
    print('')
    print('  real games restored to, by home team (%d teams):' % len(c))
    for t, n in c.most_common(12):
        print('     %-24s %d' % (t, n))

    if not a.apply:
        print('')
        print('  %d row(s) would be inserted. pass --apply' % len(rows))
        return 0

    ok = 0
    for i in range(0, len(rows), 50):
        batch = rows[i:i + 50]
        r = requests.post('%s/rest/v1/ncaab_game_results' % SB,
                          headers=H_WRITE, json=batch, timeout=60)
        if r.status_code in (200, 201, 204):
            ok += len(batch)
        else:
            print('  ! batch %d HTTP %s %s'
                  % (i // 50, r.status_code, r.text[:200]))
    print('')
    print('  inserted %d/%d' % (ok, len(rows)))
    if ok:
        print('  NEXT: re-run the straight-up/situational record builders so '
              'the corrected denominators propagate.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
