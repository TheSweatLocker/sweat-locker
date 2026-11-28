"""Guard: line_history is CHANGE-ONLY, and fails SAFE.

2026-11-28. write_line_history_from_event was ALWAYS-write, justified by "so
the app can render a real sparkline". There is no sparkline -- it was removed
2026-10-21 (index.tsx:10516) and LineMovementTab.tsx has no charting
primitive; `sample` is read only at [0] for two text labels. Measured cost of
always-write: 92.2% of rows were byte-identical to the prior capture, on a
table that is 57.7% of the database and 89.1% of its daily writes.

What this pins:
  1. an unchanged price is NOT written
  2. a changed price IS written
  3. a series with no history at all IS written
  4. the read failing (prev is None) writes EVERYTHING -- the old behaviour,
     because skipping on incomplete knowledge would drop real movement
  5. the always-write justification cannot quietly come back

Offline: requests is stubbed, nothing reaches the network.
"""
from __future__ import annotations
import io
import os
import sys
import types

os.environ.setdefault('SUPABASE_URL', 'https://example.invalid')
os.environ.setdefault('SUPABASE_KEY', 'test-key')

# --- stub requests BEFORE importing the module under test ------------------
_posted: list = []


class _Resp:
    status_code = 201
    text = ''

    @staticmethod
    def json():
        return []


def _post(url, headers=None, json=None, timeout=None):
    _posted.append({'url': url, 'json': json})
    return _Resp()


def _get(url, headers=None, params=None, timeout=None):
    raise AssertionError('no GET should run: _latest_line_history is stubbed')


_fake = types.ModuleType('requests')
_fake.post = _post
_fake.get = _get
_fake.patch = _post
sys.modules['requests'] = _fake

import book_lines_writer as B  # noqa: E402

fails: list = []


def chk(name, got, want):
    ok = got == want
    print(('  ok   ' if ok else '  FAIL') + ' ' + name)
    if not ok:
        print(f'         got={got!r} want={want!r}')
        fails.append(name)


EVENT = {
    'home_team': 'Duke',
    'away_team': 'Kansas',
    'commence_time': '2026-11-29T00:00:00Z',
    'bookmakers': [{
        'key': 'bovada',
        'markets': [{
            'key': 'h2h',
            'outcomes': [{'name': 'Duke', 'price': -150},
                         {'name': 'Kansas', 'price': 130}],
        }],
    }],
}


def _run(prev):
    """Call the writer with a stubbed prior-value map. Returns posted rows."""
    _posted.clear()
    B._latest_line_history = lambda game_id, cap=400: prev
    n = B.write_line_history_from_event(EVENT, 'NCAAB', 'g1', '2026-11-28')
    rows = _posted[0]['json'] if _posted else []
    return n, rows


print('1. the writer still produces the rows it always did')
n, rows = _run(None)                      # prev None -> fail-safe, write all
shapes = sorted((r['market'], r['side'], r['line'], r['price']) for r in rows)
print(f'     produced {len(rows)} row(s): {shapes}')
chk('a two-sided ml market yields 2 rows', len(rows), 2)
chk('returned count matches rows posted', n, len(rows))

print()
print('2. FAIL-SAFE: a failed prior-value read writes EVERYTHING')
chk('prev=None writes the full payload', len(rows), 2)

print()
print('3. an UNCHANGED price is not written')
same = {(r['market'], r['book'], r['side']): B._lh_norm(r['line'], r['price'])
        for r in rows}
n2, rows2 = _run(same)
chk('nothing posted when every price matches', len(rows2), 0)
chk('returns 0', n2, 0)

print()
print('4. a CHANGED price IS written')
moved = dict(same)
k_home = ('ml', 'bovada', 'home')
chk('the home ml series exists in the payload', k_home in moved, True)
moved[k_home] = B._lh_norm(None, -175)          # price moved -150 -> -175
n3, rows3 = _run(moved)
chk('exactly the moved series is posted', len(rows3), 1)
if rows3:
    chk('and it is the home ml row', (rows3[0]['market'], rows3[0]['side']),
        ('ml', 'home'))
    chk('carrying the CURRENT price, not the stored one',
        int(rows3[0]['price']), -150)

print()
print('5. a series with NO history is written')
partial = {k: v for k, v in same.items() if k[2] != 'away'}
n4, rows4 = _run(partial)
chk('the unseen series is posted', len(rows4), 1)
if rows4:
    chk('and it is the away side', rows4[0]['side'], 'away')

print()
print('6. the always-write justification cannot come back quietly')
SRC = io.open('book_lines_writer.py', encoding='utf-8').read()
# NOT `'...ALWAYS-write' not in SRC`: the new docstring QUOTES the old claim
# in order to record why it was wrong, and a guard that cannot tell code from
# the comment describing it fires on the documentation (same trap as the LR
# shadow guard earlier today). Pin the live contract instead: the docstring
# declares change-only, and the old claim survives ONCE, as history.
chk('the docstring now declares change-only',
    'NOW CHANGE-ONLY' in SRC, True)
chk('the old always-write claim survives only as a quoted note',
    SRC.count('line_history is ALWAYS-write'), 1)
chk('the payload is filtered against prior values',
    '_latest_line_history(game_id)' in SRC, True)
chk('and the filter compares through _lh_norm',
    "_lh_norm(p['line'], p['price'])" in SRC, True)
chk('the prior-value read is keyed on the primary key, not captured_at',
    "'order': 'id.desc'" in SRC, True)

print()
if fails:
    print('*** %d CASE(S) FAILED: %s ***' % (len(fails), ', '.join(fails)))
    print('    A failure here means line_history is either re-recording '
          'unchanged prices (IO burn) or DROPPING real movement (data loss).')
else:
    print('all line_history change-only guards pass')
raise SystemExit(1 if fails else 0)
