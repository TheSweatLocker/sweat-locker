#!/usr/bin/env python3
"""ONE standard for calling a line pattern VALIDATED, and for what that buys.

== WHY (2026-12-07) ====================================================
B317 fixed the fade surface, which called itself `established` once a pooled
receipt COUNT crossed 150. Andy: "now fix the other surfaces that label
themselves off a count." The detector written for that
(audit_labels_gated_on_counts.py) found COUNT_ONLY = 0 at the writers, and
pointed at this instead -- the same disease one stage on:

  * mine_line_patterns promotes a pattern DISCOVERY -> VALIDATED at
    `n >= 50 and hit_rate >= BASELINE + 5`, where `BASELINE = 50.0`
    ("coinflip").
  * play_of_day then does `weight = 4 if pat['tier'] == 'VALIDATED' else 2`,
    so that promotion DOUBLES a pattern's vote in the Play of the Day.

Three measurements, 2026-12-07, on the live pattern_registry (169 rows: 90
DISCOVERY, 48 VALIDATED, 31 DECAYED):

  1. THE BASELINE IS NOT THE PRICE. At -110 break-even is 52.38%, not 50%.
     Against a coinflip 27 of 48 VALIDATED clear 2SE. Against the PRICE,
     13 of 48 do -- so 35 of the 48 patterns POTD double-weights do not
     beat the cost of the bet.

  2. +5pp OVER A COINFLIP CANNOT CLEAR 2SE AT n=50. 2SE of a proportion at
     n=50 is +/-14.1pp. 55% vs 50% needs n > 396 to clear. The promotion
     bar was unreachable-by-construction in the same way
     forward_test_fade's first draft was (verdict_min_n 150, raised to 200).

  3. 76.2% OF THE GRADED SAMPLE IS POST-KICKOFF. _dedupe_latest_per_game
     keeps the LATEST capture per game -- systematically the most
     contaminated one -- and nothing filters on kickoff. Measured on NCAAF,
     the one results table carrying `kickoff_utc`: of 4,181 latest-per-game
     rows, 979 are pre-kickoff and 3,142 are POST. On the pre-kickoff
     subsample the three surviving NCAAF patterns read:

        gte_65  ALL n=294 58.5% CLEARS  ->  PRE n=78 62.8% inside 2SE
        gte_70  ALL n=220 62.7% CLEARS  ->  PRE n=55 65.5% clears, barely
        gte_75  ALL n=165 66.7% CLEARS  ->  PRE n=44 65.9% inside 2SE

     The point estimates do NOT collapse pre-kickoff, so this is not the
     pure leak that killed the +7.55% money-flow finding
     (feedback_the_collapse_is_not_the_table). What collapses is the n:
     294 -> 78. The effect may well be real; the SAMPLE THAT CERTIFIED IT
     is three-quarters unusable, and that is enough to refuse the claim.

== WHAT THIS MODULE DECIDES ============================================
`VALIDATED` requires BOTH:
  (a) the hit rate beats the PRICE break-even by more than 2SE, and
  (b) the sample is verified pre-tip.

(b) is a hard gate and today nothing satisfies it, because the pre-tip
filter does not exist outside NCAAF -- only ncaaf_game_results carries a
kickoff column, and the other sports need *_game_context.game_time_et,
which STORES UTC and must be compared to captured_at RAW
(feedback_game_time_et_stores_utc). So PRETIP_VERIFIED is empty, no pattern
is VALIDATED, and every pattern votes at weight 2 instead of 4.

That is the correct reading of the measurement, not a disabling: we cannot
yet separate the edge from the capture timing, so we do not claim it. The
branch that returns 4 stays LIVE and is self-tested in both directions, so
landing the pre-tip filter is one frozenset away from restoring it -- a
dead branch rots (feedback_a_dead_value_keyed_on_itself_is_immortal).
"""
from __future__ import annotations
import math

#: The price a pattern play is assumed to be taken at. Patterns are graded on
#: sides and totals from public_splits_archive, which stores `current_odds`
#: but is graded on the line, so -110 is the standing assumption. It is named
#: here so it is arguable, instead of a 50.0 hiding behind the word baseline.
DEFAULT_ODDS = -110.0

#: Descriptive only. mine_line_patterns stores `edge_pp` against a coinflip
#: and this module does NOT change that column -- but no DECISION may use it.
COINFLIP_PCT = 50.0

#: Patterns whose graded sample is verified pre-tip. EMPTY until the pre-tip
#: filter lands; see the module docstring. Add a name here only once its n is
#: measured on captures strictly before the start time.
PRETIP_VERIFIED: frozenset = frozenset()

#: What a pattern's vote is worth in play_of_day's driver stack.
WEIGHT_VALIDATED = 4
WEIGHT_UNPROVEN = 2


def breakeven_pct(odds=DEFAULT_ODDS) -> float:
    """Win rate needed to break even at American odds. -110 -> 52.38%."""
    try:
        o = float(odds)
    except (TypeError, ValueError):
        o = DEFAULT_ODDS
    if o == 0:
        o = DEFAULT_ODDS
    dec = (o / 100.0) if o > 0 else (100.0 / abs(o))
    return 100.0 / (1.0 + dec)


def two_se_pp(hit_pct, n) -> float | None:
    """2 standard errors of a proportion, in percentage points."""
    try:
        h = float(hit_pct) / 100.0
        nn = float(n)
    except (TypeError, ValueError):
        return None
    if nn < 2 or not (0.0 <= h <= 1.0):
        return None
    return 200.0 * math.sqrt(max(h * (1.0 - h), 1e-12) / nn)


def clears_price(hit_pct, n, odds=DEFAULT_ODDS) -> bool | None:
    """True if the hit rate beats the PRICE by more than 2SE.

    None means unmeasurable (no rate, or n < 2) -- which is NOT False, and
    callers must not treat it as a refusal they can explain
    (feedback_a_null_never_reaches_a_gate).
    """
    s = two_se_pp(hit_pct, n)
    if s is None:
        return None
    return (float(hit_pct) - breakeven_pct(odds)) > s


def tier_for(name, hit_pct, n, odds=DEFAULT_ODDS,
             current_tier: str = 'DISCOVERY') -> tuple:
    """(tier, reason). VALIDATED needs a powered margin AND a pre-tip sample.

    Never raises, and never promotes on a count. DECAYED is preserved: this
    module decides promotion, not the decay lifecycle.
    """
    cur = str(current_tier or 'DISCOVERY').upper()
    if cur in ('DECAYED', 'REJECTED', 'ANTI_VALIDATED'):
        return cur, f'{cur} is a lifecycle state, not a promotion decision'
    ok = clears_price(hit_pct, n, odds)
    be = breakeven_pct(odds)
    if ok is None:
        return 'DISCOVERY', f'unmeasurable (hit={hit_pct!r} n={n!r})'
    s = two_se_pp(hit_pct, n)
    if not ok:
        return ('DISCOVERY',
                f'{float(hit_pct):.1f}% vs break-even {be:.2f}% is '
                f'{float(hit_pct) - be:+.2f}pp against a 2SE of {s:.2f}pp '
                f'at n={n} -- inside the noise band')
    if name not in PRETIP_VERIFIED:
        return ('DISCOVERY',
                f'{float(hit_pct):.1f}% clears the price by '
                f'{float(hit_pct) - be:+.2f}pp (2SE {s:.2f}) BUT the sample '
                f'is not pre-tip verified -- 76.2% of graded NCAAF rows were '
                f'captured after kickoff, so the n is not usable')
    return ('VALIDATED',
            f'{float(hit_pct):.1f}% clears break-even {be:.2f}% by '
            f'{float(hit_pct) - be:+.2f}pp against 2SE {s:.2f} at n={n}, '
            f'on a pre-tip verified sample')


def weight_for(pattern: dict, odds=DEFAULT_ODDS) -> int:
    """The driver weight a pattern earns. 4 only on the full standard.

    Reads the measurement, not the stored tier string: a row written by an
    older build still carries tier VALIDATED, and trusting that word is how
    the label outlived its evidence in the first place.
    """
    if not isinstance(pattern, dict):
        return WEIGHT_UNPROVEN
    t, _ = tier_for(pattern.get('name'), pattern.get('hit_rate'),
                    pattern.get('n'), odds,
                    pattern.get('tier') or 'DISCOVERY')
    return WEIGHT_VALIDATED if t == 'VALIDATED' else WEIGHT_UNPROVEN


def self_test() -> int:
    c = []
    c.append((abs(breakeven_pct(-110) - 52.3809) < 0.001,
              f'break-even at -110 is 52.38%, not 50 '
              f'({breakeven_pct(-110):.4f})'))
    c.append((abs(breakeven_pct(100) - 50.0) < 1e-9,
              'break-even at +100 is 50%'))
    c.append((abs(breakeven_pct(-200) - 66.6667) < 0.001,
              'break-even at -200 is 66.67%'))
    c.append((breakeven_pct(None) == breakeven_pct(-110),
              'bad odds fall back to the default, never crash'))

    c.append((abs(two_se_pp(55, 50) - 14.07) < 0.05,
              f'2SE at 55% on n=50 is +/-14.1pp ({two_se_pp(55, 50):.2f})'))
    c.append((two_se_pp(55, 1) is None and two_se_pp(None, 50) is None,
              'two_se_pp is None, not 0, when it cannot be computed'))

    # the bar the old writer used, at the n it used
    c.append((clears_price(55.0, 50) is False,
              '55% on n=50 does NOT clear the price -- the old bar'))
    c.append((clears_price(55.0, 396) is False
              and clears_price(55.0, 4000) is True,
              '55% needs a far larger n to clear -110'))
    c.append((clears_price(55.0, 50, odds=100) is False,
              '55% on n=50 does not clear even a +100 price'))
    c.append((clears_price(None, 50) is None,
              'clears_price returns None, not False, when unmeasurable'))

    # tier_for: the three refusals and the one promotion
    t, why = tier_for('x', 55.0, 50)
    c.append((t == 'DISCOVERY' and 'inside the noise band' in why,
              'an unpowered pattern is DISCOVERY, with the band in the why'))
    t, why = tier_for('x', 66.7, 165)
    c.append((t == 'DISCOVERY' and 'pre-tip' in why,
              'a powered pattern is still refused without a pre-tip sample'))
    t, why = tier_for('x', None, 165)
    c.append((t == 'DISCOVERY' and 'unmeasurable' in why,
              'an unmeasurable pattern is DISCOVERY, and says so'))
    t, _ = tier_for('x', 20.0, 500, current_tier='DECAYED')
    c.append((t == 'DECAYED', 'DECAYED is a lifecycle state and is preserved'))

    # the promoting branch must still be reachable, or it is not a gate
    global PRETIP_VERIFIED
    _save = PRETIP_VERIFIED
    try:
        PRETIP_VERIFIED = frozenset({'x'})
        t, why = tier_for('x', 66.7, 165)
        c.append((t == 'VALIDATED' and 'pre-tip verified' in why,
                  'with a pre-tip verified sample it DOES promote -- the '
                  'gate acts in both directions'))
        c.append((weight_for({'name': 'x', 'hit_rate': 66.7, 'n': 165}) == 4,
                  'and weight_for then returns 4'))
        c.append((weight_for({'name': 'x', 'hit_rate': 55.0, 'n': 50}) == 2,
                  'while an unpowered pattern stays at 2 even when verified'))
    finally:
        PRETIP_VERIFIED = _save
    c.append((PRETIP_VERIFIED == frozenset(),
              'PRETIP_VERIFIED is empty again after the test'))

    # today's reality: nothing is weight 4
    c.append((weight_for({'name': 'auto_fr_bettors_pct_gte_75_follow',
                          'hit_rate': 66.7, 'n': 165,
                          'tier': 'VALIDATED'}) == 2,
              'a row still STORING tier VALIDATED does not get weight 4 -- '
              'the measurement is read, not the word'))
    c.append((weight_for(None) == 2 and weight_for('nope') == 2,
              'weight_for never raises on junk'))

    bad = [m for ok, m in c if not ok]
    for ok, m in c:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(c) - len(bad)}/{len(c)} self-test checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(self_test())
