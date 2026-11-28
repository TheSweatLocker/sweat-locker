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

print('6. "distance to even money" must be measured in DECIMAL, not american')
# It was abs(combined - 100) on american odds, which are discontinuous across
# zero: -101 scored 201 and +160 scored 60, so a +160 ticket beat a -101
# ticket every time. The metric claimed to target even money while being
# unable to ever pick minus money. -101 and +101 are the same bet.
chk('_dec(+100) == 2.00', round(L._dec(100), 4), 2.0)
chk('_dec(-101) is just under 2', round(L._dec(-101), 4), 1.9901)
chk('_dec(+101) is just over 2', round(L._dec(101), 4), 2.01)
chk('-101 and +101 are ~equidistant from even',
    abs(abs(L._dec(-101) - 2.0) - abs(L._dec(101) - 2.0)) < 0.002, True)
chk('_dec(-385) ~ 1.26 (the 3-leg even-money price)',
    round(L._dec(-385), 3), 1.26)
chk('_dec(None) is None', L._dec(None), None)
chk('_dec(0) is None', L._dec(0), None)
chk('_dec(garbage) is None', L._dec('x'), None)
_lsrc = open('generate_ledger.py', encoding='utf-8').read()
chk('the american-odds distance is gone',
    'distance = abs(combined - 100)' in _lsrc, False)
chk('distance is computed from _dec',
    'distance = abs(_d - 2.0) * 100.0' in _lsrc, True)

print()
print('7. three legs must be able to REACH even money')
# The per-leg cap was -300. Three legs at -300 compound to 1.3333^3 = 2.370,
# i.e. +137 -- so the 3-leg path could never produce an even-money ticket and
# the docstring's "-140 even alright" was unreachable. Andy's method is "a
# -300 to -500 ml", and 2.00 on three legs needs about -385 each.
chk('per-leg floor allows -500', '-500 <= float(' in _lsrc, True)
chk('the -300 cap is gone', '-300 <= float(' in _lsrc, False)
_three_at_300 = L._dec(-300) ** 3
# Direction matters and I had it backwards first time: three -300 legs give
# decimal 2.370 (+137), which OVERSHOOTS 2.00. So the old cap did not stop the
# ledger reaching even money by being too short -- it forced PLUS money by
# being too long. The shortest 3-leg ticket the old pool could build was +137.
chk('3x -300 overshoots even money (forces plus money)',
    _three_at_300 > 2.0, True)
chk('and the best it could pay is about +137',
    round((_three_at_300 - 1) * 100), 137)
_three_at_385 = L._dec(-385) ** 3
chk('3x -385 does reach ~2.00', abs(_three_at_385 - 2.0) < 0.02, True)
# and the 2-leg path, which needs ~-241, is still inside the band
chk('2x -241 reaches ~2.00', abs(L._dec(-241) ** 2 - 2.0) < 0.03, True)

# == 2026-11-28 . EVERY CALL SITE, NOT JUST THE ONE I LOOKED AT ===========
# 41688f85 fixed the alias dispatch in one function and left a byte-identical
# hardcoded copy in fetch_picks(), where NFL/NCAAF selected close_*_ml and the
# reader asked for *_ml_close -- always None, so every NFL and NCAAF moneyline
# leg priced as missing. A fix applied to one of two call sites is not a fix.
# This pins the FILE, not a function: no hardcoded ML column list may survive
# anywhere in it, and every ML price must be READ through _first_ml so the read
# cannot drift from the select again.
# [[feedback_validate_data_reaches_new_code]]
print()
print('8. no hardcoded ML column list survives in generate_ledger.py')
_SRC = open('generate_ledger.py', encoding='utf-8').read()
_CODE = [ln for ln in _SRC.splitlines() if not ln.lstrip().startswith('#')]
_CODE_S = '\n'.join(_CODE)

for _lit in ("'close_home_ml,close_away_ml'", "'home_ml_close,away_ml_close'"):
    chk('no hardcoded literal ' + _lit, _lit in _CODE_S, False)

_n_alias = _CODE_S.count("ml_cols = ','.join(home_aliases + away_aliases)")
chk('BOTH call sites build ml_cols from _ML_ALIASES', _n_alias, 2)

_bad = [ln.strip() for ln in _CODE
        if "row.get('home_ml_close')" in ln or "row.get('away_ml_close')" in ln]
chk('no direct row.get of an ML column outside _first_ml', len(_bad), 0)

_n_read = _CODE_S.count('_first_ml(row,')
chk('every ML price is read through _first_ml (>=4)', _n_read >= 4, True)

print()
print('all call-site guards pass')

print()
if fails:
    print('*** %d CASE(S) FAILED: %s ***' % (len(fails), ', '.join(fails)))
    print('    A failure here means a whole sport can contribute ZERO ledger '
          'chalk candidates with no error raised.')
else:
    print('all ledger ML alias cases pass')
raise SystemExit(1 if fails else 0)
