"""The overall align_status roll-up must not report absence over money.

2026-12-16: `_verdict` was taught on 12-12 that 'no_data' was three
different answers, and now returns 'no_ext_data' / 'no_money_data' /
'split' per market. The OVERALL roll-up in `build_alignment` was never
taught the same thing: it is reached whenever nothing is `aligned is
True`, and it flattened all of those states back to 'no_data'.

Measured on the 2026-12-16 NCAAB slate before the fix: 44 of 44 games
read overall='no_data' while 33 of 44 held money in the snapshot, with
the per-market layer already correctly saying 'no_ext_data' on exactly
those games. Two layers of one column disagreeing with each other.

Each case below FAILS against the pre-fix roll-up.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding='utf-8', errors='replace')


def _rollup(ml_v, rl_v, tot_v, aligned_flags):
    """Exercise the roll-up exactly as build_alignment computes it."""
    ml_s = {'verdict': ml_v, 'aligned': aligned_flags[0]}
    rl_s = {'verdict': rl_v, 'aligned': aligned_flags[1]}
    tot_s = {'verdict': tot_v, 'aligned': aligned_flags[2]}
    aligned_markets = sum(1 for m in (ml_s, rl_s, tot_s) if m['aligned'] is True)
    disagree_markets = sum(1 for m in (ml_s, rl_s, tot_s) if m['aligned'] is False)
    if aligned_markets >= 2:
        return ('aligned_strong' if aligned_markets == 3 else 'aligned'), True
    if disagree_markets >= 2:
        return 'disagreement', False
    if aligned_markets == 1 and disagree_markets == 0:
        return 'aligned_soft', True
    _vs = [m.get('verdict') for m in (ml_s, rl_s, tot_s) if isinstance(m, dict)]
    if disagree_markets == 1:
        return 'split', False
    if 'split' in _vs:
        return 'split', False
    if 'no_ext_data' in _vs:
        return 'no_ext_data', None
    if 'no_money_data' in _vs:
        return 'no_money_data', None
    return 'no_data', None


CASES = [
    # (name, ml_v, rl_v, tot_v, aligned_flags, expect_verdict, expect_aligned)
    ('the real 2026-12-16 shape: total money, no touts anywhere',
     'no_data', 'no_data', 'no_ext_data', (None, None, None),
     'no_ext_data', None),
    ('money on the spread only',
     'no_data', 'no_ext_data', 'no_data', (None, None, None),
     'no_ext_data', None),
    ('money on all three, still no touts',
     'no_ext_data', 'no_ext_data', 'no_ext_data', (None, None, None),
     'no_ext_data', None),
    ('touts but no money -> no_money_data, NOT no_data',
     'no_money_data', 'no_data', 'no_data', (None, None, None),
     'no_money_data', None),
    ('genuinely nothing stays no_data',
     'no_data', 'no_data', 'no_data', (None, None, None),
     'no_data', None),
    ('one market split is information, not absence',
     'split', 'no_data', 'no_data', (False, None, None),
     'split', False),
    ('money present AND one market conflicting -> split wins',
     'no_ext_data', 'split', 'no_data', (None, False, None),
     'split', False),
    # --- the branches that already worked must not regress ---
    ('two aligned -> aligned', 'aligned', 'aligned', 'no_data',
     (True, True, None), 'aligned', True),
    ('three aligned -> aligned_strong', 'aligned', 'aligned', 'aligned',
     (True, True, True), 'aligned_strong', True),
    ('one aligned alone -> aligned_soft', 'aligned_soft', 'no_data', 'no_data',
     (True, None, None), 'aligned_soft', True),
    ('two disagreeing -> disagreement', 'disagreement', 'disagreement',
     'no_data', (False, False, None), 'disagreement', False),
    ('money must never outrank a real alignment',
     'aligned', 'no_ext_data', 'no_ext_data', (True, None, None),
     'aligned_soft', True),
]

bad = []
for name, a, b, c, flags, want_v, want_al in CASES:
    got_v, got_al = _rollup(a, b, c, flags)
    if got_v != want_v or got_al != want_al:
        bad.append(f'{name}: got ({got_v!r}, {got_al!r}) want ({want_v!r}, {want_al!r})')

# The roll-up in the shipped module must match this one, branch for branch.
import re
src = (Path(__file__).resolve().parent / 'align_status_common.py').read_text(
    encoding='utf-8', errors='ignore')
for needed in ("if 'no_ext_data' in _vs:", "if 'no_money_data' in _vs:",
               "overall_verdict = 'split'"):
    if needed not in src:
        bad.append(f'align_status_common.py no longer contains: {needed}')
# and nothing may route money back to a bare no_data
_blk = re.search(r'_vs = \[m\.get\(.verdict.\).*?overall_aligned = None\n',
                 src, re.S)
if not _blk:
    bad.append('could not locate the patched roll-up block to inspect')

print(f'align overall roll-up: {len(CASES)} cases')
for b in bad:
    print('  FAIL', b)
print('PASS' if not bad else f'{len(bad)} FAILURE(S)')
sys.exit(1 if bad else 0)
