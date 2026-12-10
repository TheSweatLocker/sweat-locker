#!/usr/bin/env python3
"""The measured list of cells that reliably LOSE, and the one standard for it.

== WHY (2026-12-07) ========================================================
Andy: "We need to get rid of the anchors then if that whats wieghing us down
and like i fucking said improve our processes."

A hot run is arithmetically impossible while a cell is losing a third of its
stake -- it absorbs every good week. So subtraction comes first. But a cut is
a publication change, so it needs a standard, and the standard is the process
improvement: this file is the ONE place a cut is declared, every entry carries
the numbers that earned it, and `audit_anchor_cells.py` is what produces them.

== THE STANDARD. ALL FIVE, OR IT IS NOT CUT ===============================
  1. n_priced >= 30, graded at the odds we ACTUALLY GOT. Unpriced legs are
     counted and excluded, never defaulted to -110.
  2. ROI negative and |ROI| > 2SE of the per-bet returns.
  3. BOTH date-halves negative. One bad stretch is not an anchor.
  4. It is the NARROWEST form of itself. A pooled cell gets decomposed by
     price band and by family first, and the cut is placed where the loss
     actually lives.
  5. It holds on data AFTER the last known data repair (> 2026-10-25).

== WHY RULE 5 EXISTS, AND WHAT IT DISQUALIFIED =============================
99.8% of MLB prop graded receipts -- 6,510 of 6,524, range 05-22..10-28 --
predate the L5 lookback repair of 2026-10-26. So **no MLB prop cell can be
enforced on shipped evidence, in either direction.** Two cells that looked
like the first real edges in the product:

    MLB runs_under         n$=203  +17.21%  both halves +17%
    MLB total_bases_under  n$=204  +16.26%  h1 +9.0%  h2 +23.5%

live ENTIRELY in the leak era -- zero rows in the clean window. They are the
leak, not an edge (project_prop_edge_was_the_l5_leak_1026). The same cut
disqualified an anchor I was about to enforce: MLB bb_under reads -13.43% on
n$=415 all-time and ANCHOR, but 414 of those 415 are leak-era, and on clean
data it is n$=100 at -12.54% with halves -1.0%/-24.0% -- noise, disagreeing.

== WHY THE EXISTING BAN LIST IS NOT TURNED ON ==============================
`prop_family_ban.py` holds 19 (sport, prop_type) families with ENFORCED
empty since 2026-10-27, noted as "Andy did not ask for a ban and does not
trust the backtest behind it". Re-measured today on SHIPPED RECEIPTS rather
than the props table:

    reproduces as an anchor        2   (MLB bb_under, NFL rush_yds_over)
    does NOT reproduce             7   (all noise, incl. MLB hits_over)
    zero priced receipts          20   (every NBA and NHL family, and MLB
                                        hr_over -41.63%, runs_over -26.29%,
                                        total_bases_over, rbis_over)

The four most extreme numbers in that list were never shipped at a price at
all. The distrust was correct, and ENFORCED stays empty: a family ban cannot
be justified by a backtest of rows that never reached a user. MUST_SURVIVE
was checked and holds -- none of its twelve families is an anchor on
receipts.

== WHAT IS ACTUALLY CUT ====================================================
One new cell clears all five rules. It is deliberately a short list.
"""
from __future__ import annotations
import sys

#: (sport, market, direction) -> (n_priced, roi, se2, h1, h2, note)
#: direction is 'over'/'under' for totals, None to mean the whole market.
#: Every number here is post-repair (> 2026-10-25) and from public_receipts
#: at stored odds. Reproduce with: python audit_anchor_cells.py
CUTS = {
    ('NHL', 'total', 'over'): (
        69, -27.93, 22.14, -21.2, -34.5,
        'NHL totals on the OVER. The UNDER is NOT cut: n$=40 at -15.58% '
        'with halves -6.1%/-25.1%, which is noise with disagreeing halves. '
        'Pooled NHL total is -20.56% on n$=137 and every band inside it is '
        'negative, so the direction is the narrowest cut that holds, not '
        'the band.'),
}

#: Measured negative but NOT cut, with the rule each one fails. Kept here so
#: the next session argues with the evidence instead of re-deriving it, and
#: so nothing silently graduates into CUTS without the numbers moving.
PENDING = {
    ('NFL', 'prop', 'rush_yds_over'): (
        25, -16.57, 38.43,
        'Rule 1 (n<30) on post-repair data. All-time it is n$=183 at '
        '-16.33%, 2SE 13.92, halves -15.1%/-17.6% -- an anchor on every '
        'rule but the clean-window sample size, and the post-repair ROI '
        '(-16.57%) matches the all-time one almost exactly. Revisit at '
        'n>=30; it is the strongest pending candidate.'),
    ('NFL', 'prop', '-199..-150'): (
        0, -14.26, 12.95,
        'Rule 5. ZERO post-repair priced receipts in this band, so it '
        'cannot be confirmed on current behaviour. All-time n$=153 at '
        '-14.26% with halves -17.7%/-10.8%. No profitable family sits '
        'inside it (receptions_under -16.00%, receptions_over -15.01%, '
        'pass_tds_under -26.00%), unlike the MLB band below.'),
    ('MLB', 'prop', '-149..-120'): (
        1363, -6.39, 4.77,
        'Rules 4 AND 5. Decomposing it localises the loss to outs_over '
        '(n$=83, -20.63%) while total_bases_under (+36.00%) and runs_under '
        '(+19.57%) sit inside the same band -- cutting the band would throw '
        'away the profitable families, which is the documented Simpson trap '
        'apply_odds_band_gate.py already records. And 99.8% of MLB prop '
        'receipts are leak-era, so none of it is enforceable anyway.'),
    ('NFL', 'prop', 'QB_VOLUME_FAMILY'): (
        343, -17.03, 10.19,
        'Clears rules 1, 2 and 3 and is the NARROWEST form that holds '
        '(rule 4), but CANNOT BE ENFORCED through apply_measured_anchor_gate: '
        'that gate resolves `direction` to over/under from the pick type and '
        'label, so a prop_type-scoped key is never matched. Needs either a '
        'prop-family gate or prop_family_ban.py, and the latter is '
        'deliberately ENFORCED-empty because Andy did not ask for a ban and '
        'did not trust the backtest behind it. ANDY MUST CALL THIS ONE. '
        '  pass_yds + pass_attempts + pass_completions, both directions: '
        'n$=343, 43.7% hit, -17.03% at stored odds, 2SE 10.19, halves '
        '-8.97%/-25.04%, -58.42u. It loses BOTH WAYS -- OVER -17.95% '
        '(n$=139, cut-qualified) and UNDER -16.41% (n$=204) -- which is the '
        'signature of a projection with no power over QB volume rather than '
        'a directional bias, and is why fading it is not the answer '
        '(feedback_a_fade_needs_a_negative_correlation). '
        '  The contrast is what makes it real: QB EVENT props on the same '
        'quarterbacks (pass_tds, pass_interceptions) are -0.57% on n$=256, '
        'and pass_tds_over is +17.72% on n$=61. RECEIVING is -1.69% on '
        'n$=2,035 (vig on volume) and RUSH -7.73% on n$=553 (does not clear '
        'its 2SE of 8.05). So the NFL prop anchor is not "props" -- it is '
        'the three QB volume markets.'),
    ('MLB', 'prop', 'bb_under'): (
        100, -12.54, 17.33,
        'Rules 2, 3 and 5. ANCHOR only on leak-era rows (414 of 415). On '
        'clean data: noise, halves -1.0%/-24.0%.'),
}

#: Cells that MUST stay publishable, asserted by --self-test so a future
#: edit cannot quietly widen a cut over them. These are measured NOT to be
#: anchors on shipped receipts.
MUST_SURVIVE = (
    ('NHL', 'total', 'under'),    # n$=40  -15.58%  noise, halves disagree
    ('NHL', 'ml', None),          # NHL ML is fine -- documented repeatedly
    ('NCAAB', 'ml', None),        # the DOG end is barred in the resolver;
                                  # -249..-200 is +2.67%, do not widen
    ('NFL', 'ml', None),          # the best positive cell we have (+16.35%)
    ('NBA', 'spread', None),
    ('NCAAB', 'total', None),
)



# ══ 2026-12-09 · CONVICTION IS A PER-SURFACE BAND, NOT A GLOBAL FLOOR ════
#: (surface) -> ((lo, hi) publishable band, evidence...)
#:
#: WHY THIS IS NOT A GLOBAL FLOOR. Pooled over all 14,210 priced wagers a
#: floor at conviction>=60 looks like the biggest lever in the product: the
#: dropped side is -4.50% on n=8,119 with both halves within half a point
#: (-4.25% / -4.76%), worth ~365u. DECOMPOSED BY SURFACE IT INVERTS on every
#: surface Andy hand-curates:
#:
#:   surface      conv 1-59   conv 60-69   conv 70-79   conv 80+
#:   prop_jerry     -5.35%  CUT  +1.96%      +4.39%      -8.37%  CUT
#:   game_read      -8.59%  CUT  +0.01%      -8.42%     +18.06%  EDGE
#:   sharp_card     +9.02%       -17.40%      +1.94%      +0.24%
#:   sweat_card     +5.26%        -0.01%      -0.62%      -6.57%
#:   potd           +8.82%        +8.30%      -5.20%      -3.74%
#:
#: On sharp_card, sweat_card and potd the 1-59 band is the BEST band, and on
#: sharp_card 60-69 is the WORST. A global floor at 60 would have cut the
#: best bucket and kept the worst on all three curated surfaces. That is
#: rule 4 (the narrowest form of itself) and the same Simpson trap
#: apply_odds_band_gate.py already records for the MLB -149..-120 price band.
#: The whole -365u lives on prop_jerry and game_read.
#:
#: SO CARDS ARE DELIBERATELY ABSENT from this map. Absence means publishable
#: at any conviction, which is what the evidence says.
CONVICTION_BANDS = {
    'prop_jerry': (
        (60, 79),
        {'1-59': (3780, -5.35, 2.95, -6.97, -3.72),
         '60-69': (2271, +1.96, 3.87, +6.82, -2.90),
         '70-79': (1177, +4.39, 5.06, +10.14, -1.35),
         '80+': (632, -8.37, 7.46, -10.41, -6.34)},
        'BOTH TAILS are cut-qualified and the middle is not: 1-59 is -5.35% '
        'on n$=3,780 (2SE 2.95, halves -6.97%/-3.72%) and 80+ is -8.37% on '
        'n$=632 (2SE 7.46, halves -10.41%/-6.34%). Conviction here is a '
        'BAND, not a ladder -- turning it up past 79 loses money, which is '
        'why this is not expressed as a floor. Worth ~255u. '
        '2026-12-10 PER-SPORT DECOMPOSITION (rule 4), because the numbers '
        'above POOL two sports: the band is MLB-measured and NFL-neutral. '
        'MLB inside 60-79 is +9.62% on n$=1,567 (2SE 4.20) vs -5.67% '
        'outside on n$=3,120 (2SE 3.22) -- clears, and 70-79 alone is '
        '+14.13%. NFL inside is -2.97% on n$=1,878 (2SE 4.41) vs -6.04% '
        'outside (2SE 5.26): NEITHER clears 2SE, so NFL prop_jerry has no '
        'cut-qualified conviction structure in either direction. The band '
        'is kept sport-agnostic because it still orders NFL the right way '
        'and cannot be shown to harm it -- but the evidence for it is MLB. '
        'Do not quote the pooled cells above as per-sport evidence.'),
    'game_read': (
        (60, 100),
        {'1-59': (1496, -8.59, 4.82, -4.34, -12.85),
         '60-69': (555, +0.01, 6.92, -2.09, +2.10),
         '70-79': (266, -8.42, 10.12, -5.75, -11.09),
         '80+': (91, +18.06, 16.76, +22.18, +14.03)},
        'ONLY the bottom tail is cut: 1-59 is -8.59% on n$=1,496 (2SE 4.82, '
        'halves -4.34%/-12.85%), worth ~129u. The TOP is the opposite of '
        'prop_jerry -- 80+ is +18.06% on n$=91 and edge-qualified, both '
        'halves positive -- so the upper bound is deliberately 100 here. '
        'Two surfaces, two shapes; they must not be pooled. 70-79 is '
        '-8.42% but 2SE is 10.12, so it does NOT clear rule 2 and stays '
        'publishable.'),
}

#: Measured, negative, and NOT acted on, with the rule each one fails.
CONVICTION_PENDING = {
    ('UFC', 'ml', 'dog'): (
        11, -67.18, 48.97,
        'Rule 1 (n=11 < 30). UFC ml DOGS are 2-9 at -67.18% with both '
        'halves negative (-48.00%/-83.17%) and it clears 2SE, but n is a '
        'third of the bar. Recorded because UFC dogs shipped at PRIME and '
        'STRONG in both November and December (n$=4 at -74.75%) while UFC '
        'had no governance of any kind. UFC FAVOURITES are +10.11% on '
        'n$=38 at 78.9% -- the sport is a favourite-only product on this '
        'evidence. Revisit at n>=30.'),
    ('NBA', 'ml', 'dog'): (
        16, -43.94, 50.34,
        'Rules 1 and 3 (n=16 < 30, halves -14.12%/-73.75% both negative but '
        'n per half is 8). Already withdrawn in practice: 15 of 16 carry '
        'tier COVERAGE.'),
    ('NCAAB', 'ml', 'dog'): (
        63, -52.43, 22.65,
        'Clears rules 1, 2 and 3 (n=63, -52.43%, 2SE 22.65, halves '
        '-29.61%/-74.53%) but CANNOT BE EXPRESSED HERE: the CUTS key is '
        '(sport, market, over/under) and carries no fav/dog concept. It is '
        'already enforced upstream -- 48 of 63 carry tier COVERAGE and the '
        'ml-dog gate shipped 2026-12-07 in 6b0ffb45. Do not add a second '
        'enforcement without first checking that one, or the credit for '
        'someone else\'s fix lands here by accident.'),
}


#: Market spellings that mean the same market. 'fight' is UFC's moneyline.
_MARKET_ALIASES = {'fight': 'ml', 'moneyline': 'ml', 'puckline': 'rl',
                   'pl': 'rl', 'runline': 'rl', 'totals': 'total',
                   'over/under': 'total'}


def conviction_verdict(surface, conviction):
    """-> (publishable: bool, reason: str). Never raises.

    A surface with no declared band is publishable at ANY conviction --
    absence of a measurement is not evidence of a loss, and the cards are
    absent on purpose (see CONVICTION_BANDS). A missing or unparseable
    conviction is also publishable: a gate that fires on a NULL withdraws
    picks for having no score rather than a bad one.
    """
    try:
        sf = str(surface or '').lower().strip()
        row = CONVICTION_BANDS.get(sf)
        if row is None:
            return True, ''
        if conviction is None or str(conviction).strip() == '':
            return True, ''
        c = float(conviction)
        # conviction 0 is a WITHDRAWAL, not a low score, and is handled by
        # whoever set it -- this gate must not re-interpret it as "weak".
        # feedback_conviction_zero_is_a_withdrawal_not_a_low_score
        if c == 0:
            return True, ''
        (lo, hi), bands, note = row
        if lo <= c <= hi:
            return True, ''
        which = '1-%d' % (lo - 1) if c < lo else '%d+' % (hi + 1)
        ev = bands.get(which)
        if ev:
            n, roi, se2, h1, h2 = ev
            return False, (f'{sf} conviction {c:.0f} is outside the measured '
                           f'band {lo}-{hi}: the {which} band is {roi:+.2f}% '
                           f'on n$={n} at stored odds, 2SE {se2:.2f}, both '
                           f'halves negative ({h1:+.2f}%/{h2:+.2f}%). {note}')
        return False, (f'{sf} conviction {c:.0f} is outside the measured '
                       f'band {lo}-{hi}. {note}')
    except Exception:                                      # noqa: BLE001
        return True, ''

def is_anchor(sport, market, direction=None):
    """-> (True, reason) | (False, ''). Never raises.

    `direction` is matched only when the CUT declares one, so a cut on the
    whole market still fires for a caller that passes no direction -- and a
    direction-scoped cut never fires on the other side.
    """
    try:
        sp = str(sport or '').upper().strip()
        mk = str(market or '').lower().strip()
        # 2026-12-09 · UFC stores its moneyline as 'fight' on 39 of 54
        # receipts and 'ml' on the other 15. A rule keyed on 'ml' would have
        # covered 15 rows and silently skipped 72% of them, which is the
        # same shape as every other gate here that half-fired on one
        # writer's spelling. Normalise at the gate, not at each caller.
        mk = _MARKET_ALIASES.get(mk, mk)
        dr = str(direction or '').lower().strip() or None
        for (c_sp, c_mk, c_dr), ev in CUTS.items():
            if c_sp != sp or c_mk != mk:
                continue
            if c_dr is not None and c_dr != dr:
                continue
            n, roi, se2, h1, h2, note = ev
            label = f'{sp} {mk}' + (f' {c_dr.upper()}' if c_dr else '')
            return True, (f'{label} is a MEASURED ANCHOR: {roi:+.2f}% ROI on '
                          f'n$={n} at stored odds, 2SE {se2:.2f}, both halves '
                          f'negative ({h1:+.1f}% / {h2:+.1f}%). {note}')
        return False, ''
    except Exception:                                      # noqa: BLE001
        # A gate that raises is worse than a gate that abstains.
        return False, ''


def self_test() -> int:
    checks = []

    ok, why = is_anchor('NHL', 'total', 'over')
    checks.append((ok, 'NHL total OVER is cut'))
    checks.append(('-27.93%' in why and 'n$=69' in why,
                   'and the reason carries its n and ROI'))

    ok_u, _ = is_anchor('NHL', 'total', 'under')
    checks.append((not ok_u, 'NHL total UNDER is NOT cut (noise, halves disagree)'))

    # a direction-scoped cut must not fire with no direction supplied, or it
    # silently becomes a market-wide ban
    ok_n, _ = is_anchor('NHL', 'total', None)
    checks.append((not ok_n,
                   'a direction-scoped cut does not fire without a direction'))

    checks.append((not is_anchor('NHL', 'ml', 'over')[0], 'NHL ML is untouched'))
    checks.append((not is_anchor('NBA', 'total', 'over')[0],
                   'NBA totals are untouched -- the cut is NHL only'))

    # case and whitespace
    checks.append((is_anchor(' nhl ', ' TOTAL ', ' Over ')[0],
                   'case and padding are normalised'))

    # never raises
    for bad in (None, 0, [], {}):
        try:
            is_anchor(bad, bad, bad)
            checks.append((True, f'is_anchor({bad!r}) does not raise'))
        except Exception as e:                             # noqa: BLE001
            checks.append((False, f'is_anchor({bad!r}) RAISED {e!r}'))

    # MUST_SURVIVE
    viol = [k for k in MUST_SURVIVE if is_anchor(*k)[0]]
    checks.append((not viol, f'no MUST_SURVIVE cell is cut (violations: {viol})'))

    # every CUTS entry has to meet the declared standard on its own numbers
    for k, ev in CUTS.items():
        n, roi, se2, h1, h2, _ = ev
        checks.append((n >= 30, f'{k} meets rule 1 (n={n} >= 30)'))
        checks.append((roi < 0 and abs(roi) > se2,
                       f'{k} meets rule 2 (|{roi}| > {se2})'))
        checks.append((h1 < 0 and h2 < 0,
                       f'{k} meets rule 3 (halves {h1}, {h2} both negative)'))

    # PENDING must never leak into CUTS
    overlap = [k for k in PENDING if (k[0], k[1], k[2]) in CUTS]
    checks.append((not overlap, f'PENDING and CUTS are disjoint ({overlap})'))

    # ── market aliasing: UFC's 'fight' IS its moneyline ──────────────────
    checks.append((is_anchor('NHL', 'puckline', None)[0] ==
                   is_anchor('NHL', 'rl', None)[0],
                   "'puckline' and 'rl' resolve identically"))
    checks.append((_MARKET_ALIASES.get('fight') == 'ml',
                   "'fight' normalises to 'ml' so a UFC rule cannot miss "
                   "the 72% of UFC receipts spelled 'fight'"))

    # ── conviction bands ────────────────────────────────────────────────
    # the cards are exempt ON PURPOSE -- assert it, do not merely comment it
    for _sf in ('sharp_card', 'sweat_card', 'potd', 'dawg'):
        for _c in (10, 45, 59, 65, 75, 85, 95):
            ok_c, _ = conviction_verdict(_sf, _c)
            checks.append((ok_c, f'{_sf} conviction {_c} stays publishable '
                                 f'(its 1-59 band is the BEST band there)'))
    # prop_jerry: both tails cut, middle publishable
    for _c, _want in ((30, False), (59, False), (60, True), (70, True),
                      (79, True), (80, False), (95, False)):
        got, _why = conviction_verdict('prop_jerry', _c)
        checks.append((got == _want,
                       f'prop_jerry conviction {_c} publishable={_want}'))
    # game_read: ONLY the bottom tail is cut -- its 80+ is edge-qualified
    for _c, _want in ((30, False), (59, False), (60, True), (85, True),
                      (99, True)):
        got, _why = conviction_verdict('game_read', _c)
        checks.append((got == _want,
                       f'game_read conviction {_c} publishable={_want}'))
    checks.append((conviction_verdict('game_read', 95)[0] and
                   not conviction_verdict('prop_jerry', 95)[0],
                   'the two surfaces have OPPOSITE top ends and are not '
                   'pooled (game_read 80+ is +18.06%, prop_jerry 80+ is '
                   '-8.37%)'))
    # a NULL or a withdrawal must never be withdrawn FOR having no score
    for _c in (None, '', 0, 0.0):
        ok_c, _ = conviction_verdict('prop_jerry', _c)
        checks.append((ok_c, f'conviction {_c!r} is not withdrawn by this '
                             f'gate (0 is a withdrawal already, NULL is not '
                             f'a bad score)'))
    # an undeclared surface is publishable -- absence is not evidence
    checks.append((conviction_verdict('some_new_surface', 5)[0],
                   'an undeclared surface is publishable at any conviction'))
    # never raises
    for bad in (None, 0, [], {}, 'x'):
        try:
            conviction_verdict(bad, bad)
            checks.append((True, f'conviction_verdict({bad!r}) does not raise'))
        except Exception as e:                             # noqa: BLE001
            checks.append((False, f'conviction_verdict({bad!r}) RAISED {e!r}'))
    # a refusal must carry its numbers, same standard as is_anchor
    _ok, _why = conviction_verdict('prop_jerry', 30)
    checks.append(('n$=3780' in _why and '-5.35%' in _why,
                   'a conviction refusal states its n and ROI'))
    # every declared band must itself meet rules 1-3 on the tail it cuts
    for _sf, (_bd, _bands, _note) in CONVICTION_BANDS.items():
        _lo, _hi = _bd
        _tails = ['1-%d' % (_lo - 1)] + (['%d+' % (_hi + 1)] if _hi < 100 else [])
        for _t in _tails:
            _n, _roi, _se2, _h1, _h2 = _bands[_t]
            checks.append((_n >= 30, f'{_sf} {_t} meets rule 1 (n={_n})'))
            checks.append((_roi < 0 and abs(_roi) > _se2,
                           f'{_sf} {_t} meets rule 2 (|{_roi}| > {_se2})'))
            checks.append((_h1 < 0 and _h2 < 0,
                           f'{_sf} {_t} meets rule 3 (halves {_h1}, {_h2})'))
    overlap2 = [k for k in CONVICTION_PENDING if k[0] in CONVICTION_BANDS]
    checks.append((not overlap2,
                   f'CONVICTION_PENDING declares no enforced surface ({overlap2})'))

    bad = [m for ok_, m in checks if not ok_]
    for ok_, m in checks:
        print(('  ok   ' if ok_ else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} self-test checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        sys.exit(self_test())
    print(__doc__)
    print('CUTS:')
    for k, ev in CUTS.items():
        print(f'  {k} -> n$={ev[0]} roi={ev[1]:+.2f}%')
    print('PENDING (measured, NOT cut):')
    for k, ev in PENDING.items():
        print(f'  {k} -> n$={ev[0]} roi={ev[1]:+.2f}%  [{ev[3].split(".")[0]}]')
