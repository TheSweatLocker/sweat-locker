# -*- coding: utf-8 -*-
"""Regression: NCAAB publishes ONE projection, and pace is a possession model.

== WHY THIS EXISTS (2026-11-30) ==========================================
Andy, QA'ing Rider @ Connecticut: *"we are not meeting the mark on the
kenpom data we have"* and *"the college basketball engine look like shit"*.

Two defects were visible on that one screen:

1. TWO PROJECTIONS AT ONCE. Jerry's narrative read "Connecticut projects
   76.8; Rider 61.6" (margin 15.2) while the Predicted Score panel directly
   above read 91.2 - 47.2 (margin 44.0). Both summed to the same total.
   `model_pred_*_points` was an INDEPENDENT estimate, and the weaker one:
   predicting actual margin it ran MAE 12.34 / bias -6.85 against the
   adj_em form's 9.49 / +0.83 (holdout n=346).

2. A FLAT -2.5 ON PACE. `pace_avg` was avg(tempo) - 2.5, and that fudge was
   the entire source of a -4.76 point systematic bias on every NCAAB total
   we published. A total that is always ~5 low manufactures UNDER leans
   that are an offset, not a read. Rider @ Connecticut showed "138.4 vs
   line 138.5 -> lean UNDER"; de-biased it projects ~144 and leans OVER.

== WHAT THIS LOCKS ======================================================
  * the two per-team points ALWAYS reconcile to projected_spread/total
  * pace is the possession model, never an average, never avg - 2.5
  * two slow teams produce a game slower than either plays alone
  * the no-tempo fallback still produces a spread

    python test_ncaab_projection_is_one_model.py
"""
from __future__ import annotations
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dotenv import load_dotenv                              # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

import ncaab_game_context as G                              # noqa: E402


def _t(em, oe, de, tempo):
    return {'adj_em': em, 'adj_oe': oe, 'adj_de': de, 'tempo': tempo}


def main() -> int:
    cases = []

    # The real Rider @ Connecticut inputs, from ncaab_game_context.
    uconn = _t(26.0625, 122.026, 95.9635, 65.9883)
    rider = _t(-21.53, 97.4, 118.9, 66.5343)
    p = G.compute_projections(uconn, rider)

    ps, pt = p['projected_spread'], p['projected_total']
    mh, ma = p['model_pred_home_points'], p['model_pred_away_points']
    cases.append(('UConn/Rider: a spread is produced', ps is not None))
    cases.append(('UConn/Rider: a total is produced', pt is not None))

    # ── the contradiction that started this ──────────────────────────
    cases.append((f'per-team points SUM to the total '
                  f'({mh} + {ma} = {round(mh + ma, 1)} vs {pt})',
                  abs((mh + ma) - pt) <= 0.2))
    cases.append((f'per-team points DIFFER by the spread '
                  f'({round(mh - ma, 1)} vs {ps})',
                  abs((mh - ma) - ps) <= 0.2))

    # ── pace is a possession model ───────────────────────────────────
    pace = p['pace_avg']
    avg = (65.9883 + 66.5343) / 2.0
    cases.append((f'pace {pace} is NOT the old avg-2.5 ({round(avg - 2.5, 2)})',
                  abs(pace - (avg - 2.5)) > 0.01))
    cases.append(('two BELOW-average-tempo teams play slower than their '
                  'average (the possession model, not a mean)',
                  pace < avg))

    # two teams at exactly league average must reproduce league average
    lg = G.NCAAB_LEAGUE_AVG_TEMPO
    q = G.compute_projections(_t(0.0, 105.0, 105.0, lg),
                              _t(0.0, 105.0, 105.0, lg))
    cases.append((f'two league-average-tempo teams give pace == league avg '
                  f'({q["pace_avg"]} vs {lg})',
                  abs(q['pace_avg'] - lg) < 0.05))

    # two FAST teams must exceed league average
    f = G.compute_projections(_t(0.0, 105.0, 105.0, 78.0),
                              _t(0.0, 105.0, 105.0, 78.0))
    cases.append(('two fast teams play faster than league average',
                  f['pace_avg'] > lg))

    # ── the home term ────────────────────────────────────────────────
    n = G.compute_projections(uconn, rider, neutral=True)
    cases.append(('a neutral site removes the home term',
                  abs((ps - n['projected_spread'])
                      - G.NCAAB_HFA_POINTS_KP) < 0.05))
    cases.append(('the applied HFA is reported on the row',
                  p['projection_hfa_applied'] == G.NCAAB_HFA_POINTS_KP))

    # two identical teams on a neutral floor -> dead even
    e = G.compute_projections(_t(10.0, 110.0, 100.0, 68.0),
                              _t(10.0, 110.0, 100.0, 68.0), neutral=True)
    cases.append(('identical teams at a neutral site project a 0 spread',
                  abs(e['projected_spread']) < 0.05))

    # ── the de-bias is applied, and in the right direction ───────────
    raw = ((122.026 + 118.9) / 2 / 100 * pace) + ((97.4 + 95.9635) / 2 / 100
                                                  * pace)
    cases.append(('the measured total de-bias is applied',
                  abs(pt - round(raw + G.NCAAB_TOTAL_DEBIAS, 1)) <= 0.15))
    cases.append(('the de-bias raises the total (it corrected a -4.76 '
                  'shortfall)', G.NCAAB_TOTAL_DEBIAS > 0))

    # ── the fallback still works ─────────────────────────────────────
    nt = G.compute_projections({'adj_em': 26.06, 'adj_oe': 122.0,
                                'adj_de': 96.0, 'tempo': None},
                               {'adj_em': -21.5, 'adj_oe': 97.4,
                                'adj_de': 118.9, 'tempo': None})
    cases.append(('no tempo: a spread is still produced via the fixed slope',
                  nt['projected_spread'] is not None))
    cases.append(('no tempo: pace and total are honestly None',
                  nt['pace_avg'] is None and nt['projected_total'] is None))

    # ── missing efficiency must not fabricate ────────────────────────
    bad = G.compute_projections({'adj_em': None}, {'adj_em': None})
    cases.append(('no adj_em: everything stays None',
                  bad['projected_spread'] is None))

    print(f'\n  Rider @ Connecticut now projects: UCONN {mh} - RID {ma}  '
          f'(spread {ps}, total {pt}, pace {pace})')
    print('  market was -44.5 / 138.5\n')

    bad_c = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad_c)}/{len(cases)} passed')
    return 1 if bad_c else 0


if __name__ == '__main__':
    raise SystemExit(main())
