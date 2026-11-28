# -*- coding: utf-8 -*-
"""Regression: the ledger must READ the columns it SELECTS.

== WHY THIS EXISTS (2026-11-28) ====================================
generate_ledger's chalk-stack read selected one set of ML column names and
read another. The NFL/NCAAF branch selected:

    close_home_ml,close_away_ml

and the loop then did:

    hml = row.get('home_ml_close') or row.get('home_ml_odds')

`row.get` on a column that was never selected is None, so
`if hml is None: continue` fired on EVERY NFL and NCAAF row. Measured on the
2026-11-27 board: 0 of 1 NFL and 0 of 13 NCAAF games produced a chalk
candidate; with the aliases aligned, 1 and 13 do. NCAAF was the best
performing sport on the board that day and the ledger could not see it.

The same mismatch killed the 2026-08-22 "fall back to live ml_odds when
close hasn't snapshotted yet" fix on all six sports: home_ml_odds was never
in any select, so the fallback could never fire
([[feedback_a_gate_reading_an_unselected_column_always_passes]],
[[feedback_fallback_select_must_degrade_per_column]]).

NBA/NHL/NCAAB were NOT affected -- their branch happened to select the same
name it read. That is why this survived: the bug was invisible on two thirds
of the sports.

OFFLINE: imports the module with stubbed env and requests. No network.

    python test_ledger_ml_aliases.py
"""
import os
import sys
import types

os.environ.setdefault('SUPABASE_URL', 'http://stub.invalid')
os.environ.setdefault('SUPABASE_KEY', 'stub')

_stub = types.ModuleType('requests')


class _Resp:
    status_code = 200

    def json(self):
        return []


_stub.get = lambda *a, **k: _Resp()
_stub.patch = lambda *a, **k: _Resp()
_stub.post = lambda *a, **k: _Resp()
sys.modules['requests'] = _stub

import generate_ledger as L   # noqa: E402

fails = []


def chk(name, got, want):
    ok = got == want
    print(('  ok   ' if ok else '  FAIL ') + name)
    if not ok:
        print('         got  %r' % (got,))
        print('         want %r' % (want,))
        fails.append(name)


print('1. every context-table sport has ML aliases')
for sp in sorted(L.CTX_TABLE):
    chk('%s has aliases' % sp, sp in L._ML_ALIASES, True)

print()
print('2. the aliases are the LIVE column names (verified 2026-11-28)')
# Recorded from a live `select=*` on each *_game_context. An alias that is
# not on this list would 42703 and take the whole sport's slate to zero.
LIVE = {
    'MLB':   {'home_ml_close', 'away_ml_close', 'home_ml_odds', 'away_ml_odds'},
    'NFL':   {'close_home_ml', 'close_away_ml', 'home_ml_close',
              'home_ml_odds', 'away_ml_odds'},
    'NCAAF': {'close_home_ml', 'close_away_ml'},
    'NCAAB': {'home_ml_close', 'away_ml_close', 'close_home_ml',
              'close_away_ml'},
    'NBA':   {'home_ml_close', 'away_ml_close'},
    'NHL':   {'home_ml_close', 'away_ml_close', 'close_home_ml',
              'close_away_ml'},
}
for sp, (ha, aa) in sorted(L._ML_ALIASES.items()):
    bad = [c for c in ha + aa if c not in LIVE.get(sp, set())]
    chk('%s aliases all exist' % sp, bad, [])

print()
print('3. away_ml_close is NOT claimed for NFL')
# nfl_game_context has home_ml_close but no away_ml_close. A mirrored pair
# would 42703 the whole NFL slate.
chk('NFL away side avoids away_ml_close',
    'away_ml_close' in L._ML_ALIASES['NFL'][1], False)

print()
print('4. _first_ml reads through the alias chain, in order')
chk('first alias wins',
    L._first_ml({'close_home_ml': -150, 'home_ml_close': -200},
                ('close_home_ml', 'home_ml_close')), -150)
chk('falls through a null',
    L._first_ml({'close_home_ml': None, 'home_ml_close': -200},
                ('close_home_ml', 'home_ml_close')), -200)
chk('falls through to the live odds column',
    L._first_ml({'home_ml_close': None, 'home_ml_odds': -130},
                ('home_ml_close', 'home_ml_odds')), -130)
chk('all null -> None',
    L._first_ml({'home_ml_close': None}, ('home_ml_close', 'home_ml_odds')),
    None)
chk('an UNSELECTED column cannot be read',
    L._first_ml({}, ('home_ml_close',)), None)
# A price of 0 is not a real moneyline, but it must not be swallowed as
# "missing" by a truthiness test -- the chain checks `is not None`.
chk('zero is returned, not skipped',
    L._first_ml({'home_ml_close': 0}, ('home_ml_close', 'home_ml_odds')), 0)

print()
print('5. the select is built FROM the aliases, not hardcoded')
_src = open('generate_ledger.py', encoding='utf-8').read()
chk('ml_cols joins the alias tuples',
    "ml_cols = ','.join(home_aliases + away_aliases)" in _src, True)
chk('the read uses _first_ml, not a hardcoded name',
    'hml = _first_ml(row, home_aliases)' in _src, True)
chk('the old mismatched read is gone',
    "row.get('home_ml_close') if row.get('home_ml_close')" in _src, False)
chk('a non-200 chalk read is reported, not silently []',
    'chalk read' in _src, True)

print()
if fails:
    print('*** %d CASE(S) FAILED: %s ***' % (len(fails), ', '.join(fails)))
    print('    A failure here means a whole sport can contribute ZERO ledger '
          'chalk candidates with no error raised.')
else:
    print('all ledger ML alias cases pass')
raise SystemExit(1 if fails else 0)
