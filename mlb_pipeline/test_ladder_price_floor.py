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

print('7. a NULL model_win_prob must not starve the relaxed scan')
# LADDER_RELAXED_WIN_PROB_FLOOR refused anything with model_win_prob None,
# and NO *_game_context table carries that column -- it is computed upstream
# and is routinely absent on NCAAB, the biggest slate of the week. So every
# NCAAB relaxed candidate died on "model win prob None% is below the 45%
# floor" and the ladder sat parked: 1 rung between 11-20 and 11-28, 6 in
# November against a one-per-day design. The floor was written to stop a
# +2400 longshot at 5.6%; the PRICE answers that question without the model.
chk('model value wins when present',
    S._win_prob({'model_win_prob': 69.8, 'odds_american': -198}), 69.8)
chk('NULL model falls back to implied',
    round(S._win_prob({'model_win_prob': None, 'odds_american': -250}), 1), 71.4)
chk('absent model falls back to implied',
    round(S._win_prob({'odds_american': -198}), 1), 66.4)
chk('a -250 favourite now CLEARS the 45% floor',
    S._win_prob({'odds_american': -250}) >= S.LADDER_RELAXED_WIN_PROB_FLOOR, True)
chk('the +2400 longshot the floor was written for STILL fails',
    S._win_prob({'odds_american': 2400}) < S.LADDER_RELAXED_WIN_PROB_FLOOR, True)
# A +120 dog is 45.45% RAW implied, so it CLEARS a 45% floor -- raw implied
# carries the vig and overstates by roughly half the hold, which is the
# permissive direction. That is fine because the floor is not the only gate:
# the two stack, and the PRICE FLOOR rejects every plus-money leg outright.
# Asserting both so the layering is explicit rather than assumed.
chk('a +120 dog clears the 45% floor on raw implied',
    round(S._win_prob({'odds_american': 120}), 2), 45.45)
chk('but the PRICE floor rejects it anyway',
    S._price_ok({'odds_american': 120}), False)
chk('so nothing plus-money survives both gates',
    all(not S._price_ok({'odds_american': o}) for o in (100, 120, 150, 2400)),
    True)
chk('no model and no price -> None, still refused',
    S._win_prob({'model_win_prob': None, 'odds_american': None}), None)
chk('a zero model_win_prob does not read as valid',
    round(S._win_prob({'model_win_prob': 0, 'odds_american': -200}), 1), 66.7)

print()
print('8. the ranking key must not lead with gates_passed (it is inverted)')
# gates=4 is 63.9%/+3.51% and gates=5 is 43.5%/-25.25% on the ladder's own
# 65 rungs, so -(gates_passed) as the second key preferred the worst bucket.
# tier (PRIME 62.5% vs STRONG 36.0%) and win prob (75+% -> 72.7%) measure;
# a gate COUNT does not. _lineup_confirmed stays first at z~12.5 on n=32,629.
import re
_blocks = re.findall(r'candidates\.sort\(key=lambda c: \((.*?)\)\)', _src, re.S)
chk('both sorts were found', len(_blocks), 2)
for i, b in enumerate(_blocks):
    keys = [ln.strip() for ln in b.splitlines()
            if ln.strip() and not ln.strip().startswith('#')]
    chk('sort %d leads with lineup_confirmed' % i,
        keys[0].startswith("0 if c.get('_lineup_confirmed')"), True)
    chk('sort %d has tier before gates' % i,
        any('tier_rank' in k for k in keys[:2]), True)
    chk('sort %d puts gates_passed LAST' % i,
        'gates_passed' in keys[-1], True)
    chk('sort %d ranks on win prob' % i,
        any('_win_prob(c)' in k for k in keys), True)

print()
if fails:
    print('*** %d CASE(S) FAILED: %s ***' % (len(fails), ', '.join(fails)))
    print('    A failure here means the ladder can publish a short-priced '
          'rung again -- the band that produced -10.27u of its -8.89u.')
else:
    print('all ladder price floor cases pass')
raise SystemExit(1 if fails else 0)
