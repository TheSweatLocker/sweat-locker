# -*- coding: utf-8 -*-
"""Regression: the ladder must refuse prices shorter than its floor.

== WHY THIS EXISTS (2026-11-28) ==========================================
Andy: "Ladder proccess needs work on what qualifies and what should be the
played." The ladder had NO price gate at all. Decomposing its own 65 graded
rungs by price band:

    plus money        0-4   n=4    0.0%  -100.00%
    -100..-130        8-13  n=21  38.1%   -29.86%
    -131..-170       15-9   n=24  62.5%    +4.83%
    -171..-220        7-3   n=10  70.0%    +6.21%
    worse than -220   4-2   n=6   66.7%    -6.75%

The 25 rungs at -130 or shorter produced -10.27u of the lifetime -8.89u.
Applied to the same rungs the floor moves the surface from
52.3% / -13.68% to 65.0% / +3.44% (+1.90 SE, n=40).

IN-SAMPLE. The floor was chosen after seeing that table on n=65, so it is a
forward-test hypothesis. It ships because it has a mechanism and prior
support -- the ladder hits 52.3% while losing 13.68%, which is exactly
[[feedback_the_engine_scores_winners_not_prices]] -- not because the
backtest number is large.

Andy chose PRICE FLOOR ONLY on 2026-11-28. Tier and market eligibility are
deliberately untouched even though both are measured worse:
STRONG 36.0% / -38.47% (n=25) vs PRIME 62.5%, and props (44 of 65 rungs)
carry edge_pp NULL and model_win_prob NULL and go 50.0% / -16.87%. Those are
his call, not this gate's.

OFFLINE: stubs requests before import. Writes nothing, reads nothing.

    python test_ladder_price_floor.py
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

import steam_room_ladder as S   # noqa: E402

fails = []


def chk(name, got, want):
    ok = got == want
    print(('  ok   ' if ok else '  FAIL ') + name)
    if not ok:
        print('         got  %r' % (got,))
        print('         want %r' % (want,))
        fails.append(name)


print('1. the floor is set, and set where the measurement put it')
chk('LADDER_PRICE_FLOOR == -131', S.LADDER_PRICE_FLOOR, -131)

print()
print('2. short prices are REFUSED (these are the losing bands)')
# plus money went 0-4 lifetime; -100..-130 went 8-13 (-29.86%).
for o in (150, 100, -100, -110, -120, -130):
    chk('refuse %s' % o, S._price_ok({'odds_american': o}), False)

print()
print('3. the profitable bands are ALLOWED')
# -131..-170 (+4.83%), -171..-220 (+6.21%), worse than -220 (-6.75% but
# 66.7% and only n=6 -- not cut, because the floor is a price floor and
# capping the long end is a different gate with its own evidence).
for o in (-131, -140, -170, -200, -250, -400, -2100):
    chk('allow %s' % o, S._price_ok({'odds_american': o}), True)

print()
print('4. a MISSING price is not a short price')
# The 4 NBA rungs that sat odds_american NULL were a snapshot bug, not a
# -110 play. Rejecting on absence would fire this gate on the wrong thing
# ([[feedback_a_null_never_reaches_a_gate]]).
chk('None is allowed', S._price_ok({'odds_american': None}), True)
chk('empty string is allowed', S._price_ok({'odds_american': ''}), True)
chk('absent key is allowed', S._price_ok({}), True)
chk('garbage is allowed, not guessed',
    S._price_ok({'odds_american': 'even'}), True)

print()
print('5. string prices parse (writers are not consistent)')
chk("'-110' refused", S._price_ok({'odds_american': '-110'}), False)
chk("'-150' allowed", S._price_ok({'odds_american': '-150'}), True)

print()
print('6. the gate REJECTS, it does not merely reorder')
# A preference cannot stop a losing rung reaching the card; the whole point
# of [[feedback_a_tier_cap_is_not_a_gate]] is that a cap is not a gate.
# Both the standard scan and the RELAXED 2-dry-day scan must apply it --
# relaxing to fire more pushes the ladder into its worst buckets (2-gate
# rungs 0-1, 3-gate 1-4 at -67.01%), so the floor has to survive relaxation.
_src = open('steam_room_ladder.py', encoding='utf-8').read()
chk('standard scan applies the floor',
    'if not _price_ok(rung):' in _src, True)
chk('the relaxed scan applies it too',
    "_rej['price_floor']" in _src, True)
chk('both call sites exist', _src.count('_price_ok(rung)'), 2)
chk('a refusal is printed, not silent',
    'is shorter than' in _src, True)

print()
if fails:
    print('*** %d CASE(S) FAILED: %s ***' % (len(fails), ', '.join(fails)))
    print('    A failure here means the ladder can publish a short-priced '
          'rung again -- the band that produced -10.27u of its -8.89u.')
else:
    print('all ladder price floor cases pass')
raise SystemExit(1 if fails else 0)
