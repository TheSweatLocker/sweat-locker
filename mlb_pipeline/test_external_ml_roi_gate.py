# -*- coding: utf-8 -*-
"""A measured money-LOSING moneyline source must not vote.

== WHY THIS EXISTS ======================================================
2026-12-13. Andy: "yes gate the ml."

`_handler_external` weights a handicapper by hit_rate. For ml that number
carries no vig, so a source that picks heavy favourites sits naturally
high while being worth nothing. `_SURFACE_BASELINE['ml'] = 0.559` corrects
the AVERAGE straight-up picker but not the one paid too little to be right:

    cbs NCAAF ml 30d   79.2%   ROI +1.7%   (90d -4.8%)
    cbs NFL   ml 30d   68.2%   ROI -2.7%   (lifetime -0.6%)

Both clear VALIDATED (hr_rel +0.233 / +0.123) on a signal measured as
unprofitable. These became computable only when the CBS week backfill
(B342) brought 100% price coverage to cbs ml -- the backfill is what
exposed the hole, and `_load_track_records` did not even SELECT roi.

WHAT IS PINNED, and why each is a mistake someone will actually make:

  1. ml + measured roi <= 0  -> the source does not vote at all. Not a
     reduced weight: "an opinion worth zero is not a quiet opinion, it is
     an absent one" (the rule already in this handler).
  2. ml + measured roi > 0   -> still votes. The gate is about evidence of
     losing money, not about distrusting moneylines.
  3. roi None -> still votes. roi is written only when a window is 100%
     priced AND n>=30, so None means UNPRICED, not unprofitable.
     Silencing it would mute most of the table for lack of prices --
     exactly the over-correction to avoid.
  4. rl/total are UNTOUCHED by the gate even at negative roi; they are
     graded against a line built as a coin flip and already sit on a
     breakeven baseline.
  5. `roi` must be in the SELECT. It was not, so the gate would read None
     forever and silently never fire -- the B-class where a guard that
     cannot see its column is identical to no guard at all.

Run: python test_external_ml_roi_gate.py   (exit 1 = regression)
"""
import os
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
for _l in open(os.path.join(_HERE, '.env'), encoding='utf-8'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())

import ensemble_scorer as E          # noqa: E402

FAILS = []


def ck(label, cond):
    print(f'  [{"PASS" if cond else "FAIL"}] {label}')
    if not cond:
        FAILS.append(label)


class _Resp:
    def __init__(self, payload):
        self.status_code = 200
        self._p = payload

    def json(self):
        return self._p


def run_handler(surface, roi, hit_rate=79.2, n_wins=120, n_losses=35):
    """One external pick through the handler with a stubbed track record."""
    pick = [{'source': 'cbs', 'surface': surface, 'pick_side': 'HOME',
             'pick_line': (-3.5 if surface != 'ml' else None),
             'fade_flag': 'neutral'}]
    real_get = E.requests.get
    E.requests.get = lambda *a, **k: _Resp(pick)
    E._TRACK_CACHE = {
        ('cbs', 'NCAAF', surface): {
            'source': 'cbs', 'sport': 'NCAAF', 'surface': surface,
            'hit_rate': hit_rate, 'roi': roi, 'n_wins': n_wins,
            'n_losses': n_losses, 'n_pushes': 0,
            'n_graded': n_wins + n_losses,
        }
    }
    try:
        return E._handler_external({'sport': 'NCAAF'},
                                   {'game_id': 'x', 'sport': 'NCAAF'})
    finally:
        E.requests.get = real_get
        E._TRACK_CACHE = None


print(__doc__.split('== WHY')[0].strip())
print()

print('1) ml with a measured NEGATIVE roi must not vote')
ck('cbs NFL-shape ml at roi -2.7 is silent',
   len(run_handler('ml', -2.7, hit_rate=68.2, n_wins=136, n_losses=67)) == 0)
ck('roi exactly 0.0 is also silent (breakeven is not an edge)',
   len(run_handler('ml', 0.0)) == 0)

print('2) ml with a measured POSITIVE roi still votes')
ops = run_handler('ml', 1.7)
ck('cbs NCAAF-shape ml at roi +1.7 still speaks', len(ops) == 1)

print('3) an UNPRICED ml source (roi None) still votes — ramp-up path')
ck('roi None is not treated as unprofitable',
   len(run_handler('ml', None)) == 1)

print('4) rl/total are untouched by the gate')
ck('rl at roi -9.9 is NOT silenced by the ml gate',
   len(run_handler('rl', -9.9, hit_rate=60.0, n_wins=60, n_losses=40)) == 1)

print('5) the column must actually be selected')
import inspect                                        # noqa: E402
_src = inspect.getsource(E._load_track_records)
ck("'roi' is in the _load_track_records select", "roi" in _src.split('select')[1][:160])

print()
if FAILS:
    print(f'FAILED {len(FAILS)}:')
    for f in FAILS:
        print(f'  - {f}')
    sys.exit(1)
print('all checks passed')
