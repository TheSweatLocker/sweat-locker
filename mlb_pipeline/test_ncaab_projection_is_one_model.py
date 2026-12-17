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





def spread_type_tests() -> int:
    """The spread pick type: it exists, it refuses the favourite, and it is
    not bettable.

    == WHY (2026-11-30) ==================================================
    Andy: "add the spread pick type too". Before this, compute_primary_play
    could return only "ml" or "total", so a 10.3-point spread edge on
    Rider @ Connecticut scored PRIME 91 and came out as "Under 139.5".

    The measurement that shapes it (n=1,113 graded, breakeven 52.38%):
        ALL 49.3% / -5.84%   DOG 52.1% n=691   FAV 44.8% n=422
    The favourite side is ~3 SE below breakeven, so it is refused; what is
    left is a coin flip, so it is capped at COVERAGE. This test exists so
    neither of those can be loosened by accident.
    """
    import io
    import contextlib
    import ncaab_game_context as G
    cases = []

    def ctx(proj, close, home='Connecticut', away='Rider'):
        return {'projected_spread': proj, 'close_spread': close,
                'home_team': home, 'away_team': away,
                'signal_confluence_net': 0,
                'close_home_ml': None, 'close_away_ml': None}

    # Rider @ UConn: we project 34.19, market -44.5 -> edge -10.31 -> AWAY.
    # Rider is the DOG (+44.5), so this is the allowed side.
    with contextlib.redirect_stdout(io.StringIO()):
        p = G.compute_primary_play(ctx(34.19, -44.5))
    cases.append(('a spread pick is produced at all',
                  bool(p) and p.get('type') == 'spread'))
    cases.append((f'it takes the DOG side (got {p and p.get("label")!r})',
                  bool(p) and p.get('label') == 'Rider +44.5'))
    cases.append(('the line is the dog price, not the home handicap',
                  bool(p) and p.get('line') == 44.5))
    cases.append(('side is AWAY', bool(p) and p.get('side') == 'AWAY'))
    cases.append((f'it is capped at COVERAGE, not bettable '
                  f'(got {p and p.get("tier")!r})',
                  bool(p) and p.get('tier') == 'COVERAGE'))
    cases.append(('the cap carries its measured basis',
                  bool(p) and 'n=422' in str(p.get('_spread_cap'))))

    # The favourite side must be REFUSED, and must announce the withdrawal.
    c = ctx(-34.0, -44.5)          # we like HOME... but home is the fav
    c2 = ctx(50.0, -44.5)          # we project MORE than the market -> HOME fav
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pf = G.compute_primary_play(c2)
    cases.append(('backing the FAVOURITE never returns a spread pick',
                  not (pf and pf.get('type') == 'spread')))
    cases.append(('the favourite refusal is announced on the context',
                  bool(c2.get(G._SUPPRESS_KEY))))
    cases.append(('the refusal names the measured record',
                  'n=422' in str(c2.get(G._SUPPRESS_KEY))))
    cases.append(('the refusal is logged', 'suppressed' in buf.getvalue()))

    # An away FAVOURITE must be refused too, not just a home one.
    c3 = ctx(-50.0, 10.0)          # market has AWAY favoured by 10
    with contextlib.redirect_stdout(io.StringIO()):
        pa = G.compute_primary_play(c3)
    cases.append(('an AWAY favourite is refused the same way',
                  not (pa and pa.get('type') == 'spread')))

    # A home DOG must be allowed.
    c4 = ctx(6.0, 3.0)             # market has HOME +3, we like HOME
    with contextlib.redirect_stdout(io.StringIO()):
        ph = G.compute_primary_play(c4)
    cases.append((f'a HOME dog is allowed (got {ph and ph.get("label")!r})',
                  bool(ph) and ph.get('type') == 'spread'
                  and ph.get('line') == 3.0))

    # Below threshold -> no BETTABLE spread pick.
    # ══ 2026-12-17 · THIS CASE CHANGED BY DIRECTION, NOT BY DRIFT ══════
    # It used to assert `not (ps and type == 'spread')` -- i.e. SILENCE on
    # a sub-2.0 edge. Andy, twice: "jerry read should have a take
    # regardless then we promote our bets ones via features like POTD,
    # ladder, Sweat card, the sharp". compute_primary_play returned None on
    # 50 of 333 games (15.0%) with every input present, so silence was the
    # thresholds talking, not the data. A floor read now fires. What must
    # STILL hold -- and is what this case now pins -- is that it can never
    # be mistaken for a pick: COVERAGE, `_unactionable` set, `_floor_read`
    # set, signal_floor 0. See ncaab_floor_read.
    with contextlib.redirect_stdout(io.StringIO()):
        # edge = proj + close = 43.0 + (-44.5) = -1.5 -> AWAY (the dog),
        # magnitude 1.5, under the 2.0 threshold. (-43.0 would be an edge of
        # -87.5, which is what this case asserted by mistake at first.)
        ps = G.compute_primary_play(ctx(43.0, -44.5))
    cases.append(('a sub-2.0 edge still yields a READ, not silence',
                  bool(ps) and bool(ps.get('side'))))
    cases.append(('and that read is a FLOOR read, never a pick',
                  bool(ps) and ps.get('_floor_read') is True
                  and ps.get('tier') == 'COVERAGE'
                  and bool(ps.get('_unactionable'))
                  and ps.get('signal_floor') == 0))
    cases.append(('the floor read still refuses the favourite side',
                  bool(ps) and ps.get('side') == 'AWAY'))

    cases.append(('the cap constant is COVERAGE',
                  G.NCAAB_SPREAD_TIER_CAP == 'COVERAGE'))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} spread-type cases')
    return 1 if bad else 0


if __name__ == '__main__':
    _a = main()
    print()
    _b = spread_type_tests()
    raise SystemExit(1 if (_a or _b) else 0)
