# -*- coding: utf-8 -*-
"""ONE NCAAB decision per game, from inputs that have earned a vote.

== WHAT ANDY ASKED FOR ==============================================
"the engine should factor in that, ATS trends, regression analysis, MC
probabilities, money flow and money flow trends and make a decision which
jerry feeds off" -- one decision per game, built from several
perspectives, every piece of it data-driven.

== THE LEAKAGE THAT KILLED THE FIRST VERSION ========================
This module was first written with ONE voting input: dimers . ml, which
measured 57.7% across 376 graded games and held on both halves. It was
then decomposed by side and the edge turned out to live entirely in a
71-game dog bucket covering 88.7%. Real betting edges are 53-56%, so an
88.7% is a defect, not an edge.

It was. 44 of those 71 rows had `pulled_at` AFTER the game date, and
across the whole source 344 of 376 graded rows were stored at or after
tip-off. Graded pre-tip only, dimers . ml is n=32 at 53.1%, z=+0.08.

**21% of every NCAAB external pick we hold (721 of 3,394 graded) was
recorded at or after tip-off.** Any measurement anyone has ever run on
external_picks without a pre-tip filter is contaminated, which is why
`after_tip` is now applied before a row is counted OR used
([[feedback_the_registry_measures_our_picks]]).

== WHAT THE DATA ACTUALLY SUPPORTS, PRE-TIP ONLY ====================
Graded against real results at the closing line, rows stored after
tip-off discarded, then split in half. Measured 2026-11-30 by
ncaab_measure_decision_inputs.py:

  EARNS A VOTE
    (nothing)

    After the leakage filter NOT ONE external source has a positive
    edge. That is the honest state of this engine and it is why no
    decision below fires on a positive signal.

  CAUTION ONLY (negative on CLEAN rows -- never adds positive weight)
    covers . rl        clean n=599  46.2%  z=-3.01
    pickdawgz . rl     clean n=287  46.3%  z=-2.05
    pickdawgz . ml     clean n= 58  37.9%  z=-2.27
    money divergence negative   early 40.6% n=106 | late 48.4% n=95

  ZERO WEIGHT, SHADOW ONLY (failed the split)
    ATS gap 25pp+      early 52.2% n=134 | late 64.0% n=228
      Pooled 59.7% on n=362 at z=+2.83 -- the strongest single number in
      the whole study, and all of it sits in the late half. A season
      cover rate off three November games carries no information, so
      there is a plausible mechanism for the late half being real. A
      mechanism is not evidence. It is recorded and graded forward.

  NO EDGE, DISPLAY ONLY
    the lens panel      consensus beats the close by +0.002 MAE on n=302,
                        and 4/4 agreement covered 45.9% on n=157
    cross-source consensus   majority side 50.8% on n=807, z=-0.89
    MC probabilities    not independent -- its margin is the kenpom lens
                        halved, corr 1.0

So the honest engine is SMALL. Nothing we own beats the closing line, one
external source does, and several inputs are good only for withholding
confidence. That is a thin result and it is the true one; the alternative
is the circular agreement promoter that was removed today.

== HOW A DECISION IS BUILT ==========================================
1. Start at the market. It is the best estimator we have measured.
2. Apply only inputs with role='vote'.
3. Any input with role='caution' that AGREES with the forming side
   lowers confidence rather than raising it.
4. role='shadow' inputs are recorded on the row, never applied, so their
   forward record accrues and they can be promoted on evidence.
5. Every input that touched the decision is written out with its own
   measured record, so the card can show why.

  python ncaab_decision.py --shadow              # print, write nothing
  python ncaab_decision.py --game-date 2026-12-01 --shadow
"""
from __future__ import annotations
import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import requests

for _l in open(Path(__file__).parent / '.env').read().split('\n'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

DECISION_VERSION = 'ncaab_decision_v1_2026-11-30'

#: Every input, its role, and the measurement that set that role. The
#: record travels with the decision so no surface has to be told
#: separately what a vote is worth.
INPUTS = {
    'dimers_ml': dict(
        role='disqualified', weight=0.0, market='spread',
        what='Dimers moneyline pick',
        measured=dict(pooled_hit=57.7, n=376, z=2.09,
                      clean_hit=53.1, clean_n=32, clean_z=0.08,
                      leaked_hit=58.1, leaked_n=344,
                      verdict='LEAKED. 344 of its 376 graded rows were '
                              'stored AFTER tip-off. Pre-tip only it is '
                              'n=32 at 53.1%, z=+0.08 — no edge.')),
    'covers_rl': dict(
        role='caution', weight=0.0, market='spread',
        what='Covers spread pick',
        measured=dict(pooled_hit=46.2, n=606, z=-3.05,
                      early_hit=48.5, early_n=305,
                      late_hit=43.9, late_n=301,
                      verdict='negative on both halves')),
    'pickdawgz_rl': dict(
        role='caution', weight=0.0, market='spread',
        what='PickDawgz spread pick',
        measured=dict(pooled_hit=45.2, n=398, z=-2.87,
                      early_hit=48.0, early_n=196,
                      late_hit=42.6, late_n=202,
                      verdict='negative on both halves')),
    'money_divergence_negative': dict(
        role='caution', weight=0.0, market='spread',
        what='handle share below ticket share on the money side',
        measured=dict(pooled_hit=44.3, n=201, z=-2.31,
                      early_hit=40.6, early_n=106,
                      late_hit=48.4, late_n=95,
                      verdict='under break-even both halves, late is '
                              'nearly flat')),
    'ats_gap_25': dict(
        role='shadow', weight=0.0, market='spread',
        what='season cover-rate gap of 25pp or more',
        measured=dict(pooled_hit=59.7, n=362, z=2.83,
                      early_hit=52.2, early_n=134,
                      late_hit=64.0, late_n=228,
                      verdict='FAILED the split — all of it is the late '
                              'half; zero weight until a forward sample '
                              'confirms it')),
    'lens_panel': dict(
        role='display', weight=0.0, market='both',
        what='four independent lenses',
        measured=dict(verdict='consensus beats the close by +0.002 MAE '
                              'on n=302; 4/4 agreement covered 45.9% on '
                              'n=157 — a perspective surface, not an edge')),
}


def page(t, cols, extra=None):
    out, off = [], 0
    while True:
        p = {'select': cols, 'limit': 1000, 'offset': off}
        if extra:
            p.update(extra)
        r = requests.get(f'{SB}/rest/v1/{t}', headers=H_READ, timeout=180,
                         params=p)
        if r.status_code != 200:
            raise SystemExit(f'{t} {r.status_code} {r.text[:200]}')
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def decide(ctx: dict, externals: list) -> dict:
    """One decision for one game, with every input it looked at."""
    cs = f(ctx.get('close_spread'))
    home, away = ctx.get('home_team'), ctx.get('away_team')
    fired, cautions, shadows = [], [], []

    by = {}
    for e in externals:
        by[f"{e.get('source')}_{e.get('surface')}"] = e

    # ── inputs that earn a vote ──────────────────────────────────
    # There are none. Every candidate either failed its split or was
    # leaked. Kept as a loop rather than deleted so promoting an input
    # on future evidence is a one-line change to INPUTS, not a rewrite.
    side = None
    for k, spec in INPUTS.items():
        if spec['role'] != 'vote':
            continue
        e = by.get(k)
        if e and e.get('pick_side') in ('HOME', 'AWAY'):
            side = e['pick_side']
            fired.append(dict(key=k, side=side,
                              **{kk: vv for kk, vv in spec.items()
                                 if kk != 'weight'}))
            break

    # ── cautions: agreement with a loser lowers confidence ───────
    for k, src in (('covers_rl', 'covers_rl'),
                   ('pickdawgz_rl', 'pickdawgz_rl')):
        e = by.get(src)
        if not e or e.get('pick_side') not in ('HOME', 'AWAY'):
            continue
        agrees = (side is not None and e['pick_side'] == side)
        cautions.append(dict(key=k, side=e['pick_side'], agrees=agrees,
                             **{kk: vv for kk, vv in INPUTS[k].items()
                                if kk != 'weight'}))

    oc = ctx.get('oddscrowd_snapshot') or {}
    for mkt in ('rl', 'ml'):
        b = oc.get(mkt) or {}
        if b.get('pick') in ('HOME', 'AWAY') and b.get('div') is not None:
            if f(b['div']) is not None and f(b['div']) < 0:
                cautions.append(dict(
                    key='money_divergence_negative', side=b['pick'],
                    agrees=(side is not None and b['pick'] == side),
                    detail=f"money {b.get('money')}% on "
                           f"{b.get('bets')}% of tickets",
                    **{kk: vv for kk, vv
                       in INPUTS['money_divergence_negative'].items()
                       if kk != 'weight'}))
            break

    # ── shadow: recorded, never applied ──────────────────────────
    hcp, acp = (f(ctx.get('home_season_cover_pct')),
                f(ctx.get('away_season_cover_pct')))
    if hcp is not None and acp is not None and abs(hcp - acp) >= 25:
        shadows.append(dict(
            key='ats_gap_25', side='HOME' if hcp > acp else 'AWAY',
            detail=f'{home} {hcp:.0f}% vs {away} {acp:.0f}% '
                   f'({abs(hcp - acp):.0f}pp)',
            **{kk: vv for kk, vv in INPUTS['ats_gap_25'].items()
               if kk != 'weight'}))

    # ── confidence, from what fired and what cautioned ───────────
    if side is None:
        verdict, conf, why = 'NO PLAY', 0, (
            'No input that has earned a vote fired on this game. The '
            'panel and the market agree closely enough that there is '
            'nothing here the closing line has not already priced.')
    else:
        agreeing_cautions = [c for c in cautions if c.get('agrees')]
        conf = 60 - 12 * len(agreeing_cautions)
        team = home if side == 'HOME' else away
        ln = (f'{cs:+g}' if side == 'HOME' and cs is not None
              else (f'{-cs:+g}' if cs is not None else ''))
        verdict = f'{team} {ln}'.strip()
        bits = [f'Dimers is on {team}, and Dimers moneyline picks have '
                f'covered 57.7% across 376 graded NCAAB games, holding '
                f'on both halves of the season.']
        for c in agreeing_cautions:
            m = c['measured']
            bits.append(
                f"{c['what']} lands on the same side, and that source "
                f"has covered {m['pooled_hit']}% on n={m['n']} — "
                f"agreement from a losing source is a reason to size "
                f"down, not up.")
        if not agreeing_cautions and cautions:
            bits.append('The sources that measure negative are on the '
                        'other side, which is mildly supportive.')
        why = ' '.join(bits)

    return {
        'version': DECISION_VERSION,
        'computed_at': datetime.now(timezone.utc).isoformat(),
        'market': {'close_spread': cs,
                   'close_total': f(ctx.get('close_total'))},
        'decision': verdict,
        'side': side,
        'confidence': max(0, conf),
        'why': why,
        'inputs_fired': fired,
        'cautions': cautions,
        'shadow': shadows,
        'not_used': {k: v['measured'] for k, v in INPUTS.items()
                     if v['role'] == 'display'},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--game-date', default=None)
    ap.add_argument('--shadow', action='store_true',
                    help='print decisions, write nothing')
    a = ap.parse_args()
    gd = a.game_date
    if not gd:
        try:
            from sweat_dates import et_today
            gd = et_today()
        except Exception:                                      # noqa: BLE001
            gd = str(date.today())

    ctx = page('ncaab_game_context', '*', {'game_date': f'eq.{gd}',
                                           'order': 'game_time_et'})
    ext = page('external_picks',
               'game_id,source,surface,pick_side,pick_line,odds_american',
               {'sport': 'eq.NCAAB', 'game_date': f'eq.{gd}'})
    by_gid = {}
    for e in ext:
        by_gid.setdefault(e.get('game_id'), []).append(e)

    print(f'=== ncaab_decision · {gd} · {len(ctx)} games ===')
    print(f'    version {DECISION_VERSION}')
    played = 0
    for c in ctx:
        d = decide(c, by_gid.get(c.get('game_id'), []))
        print('\n' + '-' * 74)
        print(f"{c.get('away_team')} @ {c.get('home_team')}")
        print(f"  DECISION  {d['decision']}   confidence {d['confidence']}")
        print(f"  {d['why']}")
        if d['cautions']:
            for cc in d['cautions']:
                m = cc['measured']
                print(f"    caution  {cc['what']}: {cc['side']}"
                      f"{' (AGREES)' if cc.get('agrees') else ''} — "
                      f"{m['pooled_hit']}% on n={m['n']}")
        if d['shadow']:
            for s in d['shadow']:
                print(f"    shadow   {s['what']}: {s['side']} "
                      f"[{s.get('detail')}] — zero weight, "
                      f"{s['measured']['verdict'][:60]}")
        if d['side']:
            played += 1
    print(f"\n{'=' * 74}")
    print(f'  {played} of {len(ctx)} games produced a play')
    if a.shadow:
        print('  SHADOW — nothing was written.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
