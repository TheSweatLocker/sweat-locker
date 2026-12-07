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


def is_anchor(sport, market, direction=None):
    """-> (True, reason) | (False, ''). Never raises.

    `direction` is matched only when the CUT declares one, so a cut on the
    whole market still fires for a caller that passes no direction -- and a
    direction-scoped cut never fires on the other side.
    """
    try:
        sp = str(sport or '').upper().strip()
        mk = str(market or '').lower().strip()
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
