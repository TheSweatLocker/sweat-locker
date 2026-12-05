# -*- coding: utf-8 -*-
"""The unified floor fill must not be DISABLED by earning nothing.

WHAT THIS PINS, and why it exists.

generate_sweat_card caps the unified floor fill at "no more than what the
card already earned", so a card that qualifies two picks may be filled to
four but never manufactured out of nothing:

    _cap  = _earned if _earned else CARD_FLOOR_WEAK
    _need = min(_FLOOR - _earned, _cap)

The cap was written as `min(_FLOOR - _earned, _earned)`, which is correct
for 1, 2 and 3 earned picks and DEGENERATE at zero: min(4, 0) == 0, so the
floor could not add a single slot on the one night it was most needed.

Measured consequence, 2026-12-03: MLB out of season so top_8_curated was
empty, no football pick qualified, the Dawg was None, _earned was 0 -- and a
FORTY-GAME slate published a Sweat Card with zero picks. publish_lock
recorded no sweat_card publish for the whole day and the next morning's
recap reported 0 wins / 0 losses / 0 resolved, so the night left no record
at all. The floor pool was not empty either: the same code path on 12-04
reported "pool had 8".

This is arithmetic, not a network test. It writes nothing and makes no call.
"""
import sys

FLOOR = 4
WEAK = 3


def need(earned, floor=FLOOR, weak=WEAK):
    """The shipped formula, kept in one place so the test pins the rule.

    Clamped at zero: past the floor the subtraction goes negative, and a
    negative "slots to add" is only ever read as <= 0 downstream. Making
    the rule total here means no caller has to know that.
    """
    cap = earned if earned else weak
    return max(0, min(floor - earned, cap))


def old_need(earned, floor=FLOOR):
    """What it used to be, retained so the regression stays visible."""
    return max(0, min(floor - earned, earned))


def main():
    fails = []

    def check(label, got, want):
        if got != want:
            fails.append(f'{label}: got {got}, want {want}')

    # ── the bug: nothing earned meant nothing could be rescued ──
    check('old formula at 0 earned is the bug', old_need(0), 0)
    check('0 earned now rescues up to the weak-rung limit', need(0), WEAK)

    # ── every non-zero case must be BYTE-IDENTICAL to the old rule ──
    for earned in (1, 2, 3, 4, 5, 8):
        check(f'{earned} earned unchanged', need(earned), old_need(earned))

    # ── the specific numbers the card is expected to produce ──
    # 12-04 observed: 2 earned, 2 filled, card of 4. The log line read
    # "card had 2 qualifying pick(s), added 2 below-tier to reach 4".
    check('2 earned fills 2', need(2), 2)
    check('2 earned reaches the floor', 2 + need(2), FLOOR)
    # 1 earned deliberately does NOT reach the floor -- half the card
    # cannot be fill.
    check('1 earned fills only 1', need(1), 1)
    check('1 earned stays short of the floor', 1 + need(1), 2)
    # 3 earned tops up to the floor and no further.
    check('3 earned fills 1', need(3), 1)
    check('3 earned reaches the floor', 3 + need(3), FLOOR)
    # At or past the floor the fill is off.
    check('4 earned fills nothing', need(4), 0)
    check('8 earned fills nothing', need(8), 0)

    # ── a zero-earned card must never exceed the weak-rung limit, which
    # ── is the documented line between rescuing a card and padding one.
    check('0 earned never reaches the full floor', 0 + need(0) < FLOOR, True)
    check('0 earned is capped at the weak limit', 0 + need(0), WEAK)

    # ── and the rule must hold if the constants are retuned ──
    check('floor 5 / weak 3 at zero', need(0, floor=5, weak=3), 3)
    check('floor 3 / weak 3 at zero', need(0, floor=3, weak=3), 3)
    check('floor 2 / weak 3 at zero caps on the FLOOR not the weak limit',
          need(0, floor=2, weak=3), 2)
    check('weak 0 switches the rescue off', need(0, floor=4, weak=0), 0)

    # ── the shipped source must actually carry the fixed form ──
    try:
        import io
        import os
        raw = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   'generate_sweat_card.py'),
                      encoding='utf-8').read()
        # Strip comment lines before searching. The fix's own comment quotes
        # the degenerate formula to explain it, and a naive substring search
        # matched that comment and failed on a correctly-fixed file -- a
        # detector reading documentation as code.
        src = '\n'.join(ln for ln in raw.splitlines()
                        if not ln.lstrip().startswith('#'))
        if '_cap = _earned if _earned else CARD_FLOOR_WEAK' not in src:
            fails.append('generate_sweat_card no longer computes _cap with a '
                         'weak-rung fallback -- the zero-earned card can ship '
                         'empty again')
        if 'min(_FLOOR - _earned, _earned)' in src:
            fails.append('generate_sweat_card still contains the degenerate '
                         'cap min(_FLOOR - _earned, _earned)')
        # the hard lock must look at the lists the app renders
        if "'top_8', 'unified_top_picks'" not in src:
            fails.append('the republish hard-lock content check no longer '
                         'inspects top_8 / unified_top_picks, so it is blind '
                         'to a populated card in the offseason')
    except Exception as ex:                                    # noqa: BLE001
        fails.append(f'could not read generate_sweat_card.py: {ex}')

    if fails:
        print('FAIL — unified floor fill at zero earned')
        for f in fails:
            print(f'   {f}')
        sys.stderr.write('unified floor fill guard FAILED:\n')
        for f in fails:
            sys.stderr.write(f'   {f}\n')
        return 1
    print('all unified floor-fill cases pass '
          '(0 earned rescues to the weak limit; 1/2/3/4+ unchanged)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
