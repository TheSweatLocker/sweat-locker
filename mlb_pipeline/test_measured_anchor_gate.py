#!/usr/bin/env python3
"""The anchor cut must fire in both gate passes, withdraw, and never flip.

== WHY (2026-12-07) ========================================================
Andy: "We need to get rid of the anchors then if that whats wieghing us down
and like i fucking said improve our processes."

apply_all_defensive_gates applies its withdrawal stack TWICE, because
apply_ml_lr_override builds a FRESH pick after the first pass. A gate added
to only one pass is a gate the override walks around -- that is exactly how
the heavy-ML juice cap came to be enforced in one NCAAB writer and not the
other, and defensive_gates.py carries that scar in its own comments.

This pins, behaviourally rather than by reading the file:
  * NHL total OVER is withdrawn to COVERAGE, in BOTH writer conventions
    (type='over', and type='total' with the direction only in the label)
  * NHL total UNDER is NOT touched -- it is noise with disagreeing halves
  * side / label / line / odds are never rewritten: a negative cell means
    stop betting it, not take the other side
  * the gate is idempotent and never promotes
  * it appears in both passes of the canonical stack
  * every anchor_cells.MUST_SURVIVE cell survives the real gate
"""
from __future__ import annotations
import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from anchor_cells import CUTS, MUST_SURVIVE                    # noqa: E402
from defensive_gates import apply_measured_anchor_gate as GATE  # noqa: E402


def both_passes() -> int:
    """How many times the gate is called inside apply_all_defensive_gates."""
    src = (HERE / 'defensive_gates.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    for n in ast.walk(tree):
        if (isinstance(n, ast.FunctionDef)
                and n.name == 'apply_all_defensive_gates'):
            return sum(
                1 for x in ast.walk(n)
                if isinstance(x, ast.Call) and isinstance(x.func, ast.Name)
                and x.func.id == 'apply_measured_anchor_gate')
    return -1


def main() -> int:
    checks = []

    n = both_passes()
    checks.append((n == 2,
                   f'the gate is called in BOTH stack passes (found {n})'))

    # fires, in both writer conventions
    for pp in ({'type': 'over', 'label': 'Over 6.5', 'tier': 'STRONG'},
               {'type': 'total', 'label': 'Over 6.5', 'tier': 'PRIME'}):
        out = GATE(dict(pp), {}, sport='NHL')
        checks.append((out['tier'] == 'COVERAGE' and '_anchor_cut' in out,
                       f"NHL {pp['type']}/{pp['label']} is withdrawn"))
        checks.append((out['_anchor_cut'].get('was') == pp['tier'],
                       'and records the tier it came from'))
        checks.append(('n$=' in out['_anchor_cut']['reason']
                       and '%' in out['_anchor_cut']['reason'],
                       'and the reason carries its n and ROI'))

    # does NOT fire on the control side or the other markets
    for sport, pp, why in (
            ('NHL', {'type': 'under', 'label': 'Under 6.5', 'tier': 'STRONG'},
             'NHL total UNDER is noise, not cut'),
            ('NHL', {'type': 'total', 'label': 'Under 6.5', 'tier': 'PRIME'},
             'NHL UNDER via label is not cut'),
            ('NHL', {'type': 'ml', 'label': 'Bruins ML', 'tier': 'STRONG'},
             'NHL ML is untouched'),
            ('NBA', {'type': 'over', 'label': 'Over 220', 'tier': 'STRONG'},
             'NBA totals are untouched'),
            ('NCAAB', {'type': 'over', 'label': 'Over 140', 'tier': 'PRIME'},
             'NCAAB totals are untouched'),
            ('MLB', {'type': 'over', 'label': 'Over 8.5', 'tier': 'PRIME'},
             'MLB totals are untouched')):
        out = GATE(dict(pp), {}, sport=sport)
        checks.append((out['tier'] == pp['tier'] and '_anchor_cut' not in out,
                       why))

    # withdraws, never flips
    src_pp = {'type': 'over', 'label': 'Over 6.5', 'tier': 'STRONG',
              'side': 'HOME', 'line': 6.5, 'odds': -115}
    out = GATE(dict(src_pp), {}, sport='NHL')
    for k in ('side', 'label', 'line', 'odds'):
        checks.append((out[k] == src_pp[k],
                       f'{k} is NOT rewritten by the cut'))

    # idempotent, and never promotes
    twice = GATE(dict(out), {}, sport='NHL')
    checks.append((twice['tier'] == 'COVERAGE',
                   'running it twice stays COVERAGE'))
    cov = GATE({'type': 'over', 'label': 'Over 6.5', 'tier': 'COVERAGE'},
               {}, sport='NHL')
    checks.append(('_anchor_cut' not in cov,
                   'an already-COVERAGE pick is not restamped'))

    # never raises, never promotes a None
    checks.append((GATE(None, {}, sport='NHL') is None,
                   'a None pick passes through'))
    checks.append((GATE('not a dict', {}, sport='NHL') == 'not a dict',
                   'a non-dict passes through unchanged'))

    # MUST_SURVIVE, through the real gate
    viol = []
    for sp, mk, dr in MUST_SURVIVE:
        pp = {'type': (dr or mk), 'tier': 'PRIME',
              'label': f'{dr or mk} test'}
        out = GATE(dict(pp), {}, sport=sp)
        if out.get('tier') != 'PRIME':
            viol.append((sp, mk, dr))
    checks.append((not viol, f'every MUST_SURVIVE cell survives ({viol})'))

    # the declared list is not empty and not silently huge
    checks.append((1 <= len(CUTS) <= 12,
                   f'CUTS holds {len(CUTS)} entries (sane, declared)'))

    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
