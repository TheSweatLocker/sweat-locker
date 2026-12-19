"""NCAAB 4-lens primary_play resolver (2026-08-14).

Session 4 of NCAAB 5-lens build (4 lenses for launch; V4 XGBoost
deferred to Feb 2027 per project_ncaab_v4_deferred_814).

POST-HOC PATCH pattern: runs AFTER mc_probabilities + panel_prediction
are written to ncaab_game_context. Reads the row + both blobs,
recomputes sweat_score/tier/primary_play consuming all lenses,
PATCHes result back to same row.

Isolated from ncaab_game_context.build_context_row so:
  - MC + Panel can fail independently without blocking game_context
  - Same pattern as MLB apply_refit_verdict_override
  - Backtest replay works by calling resolver on any row

LENS INVENTORY (production 2026-08-14)
  1. KenPom-in-context: projected_spread/projected_total/confluence_net
     (existing, from ncaab_game_context.py compute_projections/confluence)
  2. MC: mc_probabilities.mc_expected_margin/mc_expected_total/mc_p_home
  3. Panel: panel_prediction.panel_projected_margin/panel_projected_total
  4. Jerry: read from jerry_reads (sport='NCAAB'), echo rows refused.
     ══ IT IS 3 LENSES IN PRACTICE, NOT 4 (measured 2026-11-13) ══
     This lens queried `ncaab_jerry_reads`, a table that does not exist
     (404 PGRST205), and the loader swallowed the error -- so it voted
     no_signal on 274 of 274 rows from 2026-08-14 until today. _load_jerry
     now reads the real table and says what it finds, but most LLM-authored
     rows carry call_market=None and a present call is often a TOTAL, which
     cannot vote on the side lens by construction. Treat the side lens as
     3-voter until the reads carry a structured side, and read the count
     this file prints rather than trusting the "/4" in its own output.

  V4 XGBoost slot reserved for Feb 2027 when we have accumulated
  our own daily rating snapshots.

RESOLVER LOGIC

  Side signal per lens (home / away vote):
    kenpom: sign(projected_spread)      home if >0
    mc:     mc_p_home > 0.5             home if >0.5
    panel:  sign(panel_projected_margin) home if >0
    jerry:  parse "TEAM XX" -> which team

  Lens agreement count for majority side:
    4/4 = PRIME confluence
    3/4 = STRONG confluence
    2/4 = split (LEAN or PASS depending on edge magnitude)
    <2  = PASS

  Total signal per lens (over / under vote):
    kenpom: projected_total vs close_total (>= 3pt diff to count)
    mc:     mc_expected_total vs close_total (>= 3pt to count)
    panel:  panel_projected_total vs close_total (>= 3pt to count)

TIER PROMOTIONS (over old KenPom-only compute_primary_play)
  * 4/4 lens agreement on ML side + edge >= 2.0 -> PRIME
  * 3/4 lens agreement on ML side + edge >= 2.5 -> PRIME
  * 3/4 lens agreement on TOTAL + |edge| >= 5.0 -> PRIME total
  * 4/4 lens agreement on TOTAL + |edge| >= 3.5 -> STRONG total

TIER DEMOTIONS
  * <2 lens agreement -> primary_play = None (holdout)
  * Panel confidence=low -> cap tier at STRONG (never PRIME)
  * MC low confidence + <3 lens agreement -> cap at STRONG

CLI
  python ncaab_resolve_primary_play.py                    # today
  python ncaab_resolve_primary_play.py --game-date 2026-11-04
  python ncaab_resolve_primary_play.py --dry-run
"""
from __future__ import annotations
import argparse, os, sys, re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

from pathlib import Path
_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

#: The moneyline tier ceiling lives in ncaab_game_context so both writers
#: of primary_play share one number. See the measurement table beside it,
#: and the note in resolve() below for why this file needed it too.
#: Rewriting a pick that is already published has no honest repair --
#: a receipt can only be voided, never restated. Set this to 1 ONLY to
#: deliberately re-resolve over published picks, knowing every receipt
#: on the date will then disagree with the row it came from.
FORCE_OVER_PUBLISHED = os.environ.get('FORCE_OVER_PUBLISHED') == '1'

from ncaab_game_context import (NCAAB_ML_TIER_CAP,  # noqa: E402
                                NCAAB_TOTAL_TIER_CAP,  # noqa: E402
                                ncaab_spread_candidate)  # noqa: E402

#: Worst ML price NCAAB will SELECT. Module-level so the gate can be
#: A/B-replayed (set it to -1e9 to measure the board without it) rather than
#: buried as a local. Same -300 already enforced by
#: defensive_gates._ml_odds_too_juiced, SOLE_PICK_ML_JUICE_MAX and
#: apply_ml_juice_cap_to_card; POTD stays stricter at -250.
ML_JUICE_MAX = -200.0

#: Shortest price NCAAB will SELECT on a moneyline, i.e. the DOG bar. A
#: price ABOVE this (-99, +150, +600) is an underdog moneyline.
#:
#: ══ 2026-12-07 · THE DOG MONEYLINE IS THE LOSING CELL, NOT THE CHALK ════
#: B309 recorded NCAAB ml at -13.90% and called it "the heavy-favourite
#: trap, priced", reading 62.3% hit. That hit rate counted UNPRICED legs in
#: its denominator while the ROI used only priced ones. At matched
#: denominators the shape inverts: NCAAB ml hits 53.7% (n$=443) and the
#: favourites are FINE --
#:
#:     price <= -300     n$= 17   +0.54%   (n<30)
#:     price -300..-251  n$= 46   -7.64%   inside 2SE
#:     price -250..-201  n$= 72   +2.67%   inside 2SE
#:     price -200..-151  n$= 99   -7.68%   inside 2SE
#:     price -150..-101  n$=147  -12.51%   inside 2SE
#:     price dog/even +  n$= 62  -54.97%   CLEARS 2SE (2SE 22.44)
#:
#: The dog moneyline is 13-49. It survives every robustness check this repo
#: asks for: first half -49.94% and second half -60.00%, BOTH clearing;
#: November -51.29% clearing and December -68.85%, so it is not the cold
#: early season; +101..+200 is n$=47 at -44.85% clearing, and +201 or
#: longer is 0-12 at -100.00%. 58 of the 62 shipped on `game_read`, the
#: surface a user opens, and 51 carried tier COVERAGE
#: (feedback_the_ungated_surface_is_the_dangerous_one).
#:
#: This REFUSES a market, it never flips a side or invents a dog opinion --
#: the same reasoning apply_chalk_cap states: balance comes from publishing
#: LESS, not from promoting an opinion we do not have. The ML falls through
#: to totals exactly as the favourite-side cap already does. It is NOT a
#: fade: a negative cell is not an invitation to take the other side
#: (feedback_a_fade_needs_a_negative_correlation).
#:
#: Module-level so it can be A/B-replayed (set to -1e9 to measure the board
#: without it), the same way ML_JUICE_MAX is.
ML_DOG_MIN = -100.0

#: Spread magnitude past which a FAVOURITE's missing moneyline is read as
#: "no book will write it" rather than "not fetched yet". Mirrors
#: defensive_gates._ml_odds_too_juiced and ncaab_game_context's constant of
#: the same purpose; see the note at the ml_blocked computation below.
#:
#: == 2026-12-08 - 20.0 WAS NOT MEASURED, AND IT PUBLISHED A CAPPED ML ====
#: Andy: "the overwirthing has to stop". The proximate cause of tonight's
#: POTD defect was this constant. Nebraska @ Penn St. closed at 8.5; the
#: resolver ran at 03:47 UTC while close_away_ml was still NULL, 8.5 < 20.0
#: let the unknown price through, and it published "Nebraska ML" -- a pick
#: that reads -375 once the poller fills, i.e. past our own -300 cap. The
#: builder had emitted `spread: Penn St. +8.5` and the resolver replaced it.
#:
#: Measured on every 2026-27 NCAAB game carrying a spread AND a favourite
#: moneyline (n=2,780), the price is a near-deterministic function of the
#: handicap, so the spread alone decides whether a book can write a -300:
#:
#:    |spread|    n    median fav ML    % past -300
#:      0-2     460        -121             0.0%
#:      2-3     205        -145             0.0%
#:      3-4     234        -170             0.0%
#:      4-5     185        -200             0.0%
#:      5-6     182        -235             0.0%
#:      6-7     157        -278             7.6%     <- the real boundary
#:      7-8     150        -340            93.3%
#:      8-9     115        -425           100.0%
#:      9+      --        <=-500          100.0%
#:
#: Cumulatively: past 7.0 points 99.3% of favourites are beyond -300
#: (n=1,357) and past 7.5 it is 100.0% (n=1,207). Under 6 points it is 0.0%,
#: so the carve-out still correctly lets a genuine feed gap through on the
#: games where a bettable price really does exist.
#:
#: 7.0 and 6.5 are the same cut in practice -- college lines are half-point,
#: so no game falls between them. Set to 7.0 because that is the number the
#: measurement names; 20.0 was never measured at all and let 1,207 games'
#: worth of unwritable moneylines past a gate built to stop exactly them.
UNKNOWN_PRICE_FAV_SPREAD = 7.0

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

# == 2026-12-02 . THE COLD-LEAGUE GATE =================================
# Our NCAAB number is 13 points wrong in the opening week of every season
# and fine thereafter. Measured on 1,199 graded games holding a stored
# projection (bias = projected_spread - actual home margin):
#
#     league median games played    bias       n       t
#          1                      -13.452     174   -12.64
#          2                       -1.189     123    -1.11
#          3                       +0.062     180    +0.07
#          4-5                     -1.651     368    -2.36
#          6+                      +0.389     353    +0.61
#
# On big mismatches it is far worse: at median 1 the bias is -19.4 (n=90),
# against +1.5 (n=179) once the league has three games behind it. The sign
# says we UNDER-rate the favourite -- early adj_em compresses the gap,
# because the opponent adjustment has no information to work with yet.
#
# IT IS NOT THE TWO TEAMS' OWN INEXPERIENCE, which was the obvious reading
# and the wrong one. Week-1 games where both teams had 0-2 games run
# -11.14 (n=209); games LATER in the season where a team still has 0-2 run
# -1.66 (n=163). Same team-level ignorance, nine points apart. What differs
# is the league: a two-game team in December is rated against opponents who
# have played eight.
#
# KEYED ON LEAGUE STATE, NOT THE CALENDAR. A date range would have to be
# re-entered every November and would be wrong the first time a season
# opened early. The median games played across the league reproduces the
# same window unaided in all three stored seasons -- it fires on 2024-11-04
# to 11-12, 2025-11-04 to 11-11 and 2026-11-01 to 11-06, and on nothing
# else. Today reads 7.
#
# COUNTED FROM PLAYED RESULTS, NOT FROM THE CONTEXT RECORDS. The first
# version of this read home_record/away_record off the slate, which reads 0
# for a future-dated stub row -- it would have gated the whole of
# 2026-12-02, 12-12, 01-02 and 02-15. Counting rows that already have a
# final cannot be faked that way. Per SEASON, because a counter that spans
# seasons reads 67 on opening night
# (feedback_a_rolling_window_outlives_the_season).
_LEAGUE_MATURITY_CACHE = {}
LEAGUE_MATURITY_MIN = 2


def _season_start(d):
    """Sept 1 of the season containing d (month >= 9 -> that year)."""
    return date(d.year if d.month >= 9 else d.year - 1, 9, 1)


def league_maturity(game_date):
    """Median games already played per team, league-wide, before game_date.

    None when it cannot be computed, and every caller treats None as
    "do not gate" -- a maturity reader that fails closed would blank a
    whole slate on one bad request.
    """
    key = game_date.isoformat()
    if key in _LEAGUE_MATURITY_CACHE:
        return _LEAGUE_MATURITY_CACHE[key]
    val = None
    try:
        import statistics
        from collections import Counter
        start = _season_start(game_date).isoformat()
        cnt = Counter()
        offset, got = 0, 0
        while True:
            r = requests.get(
                f'{SB}/rest/v1/ncaab_game_results'
                f'?select=home_team,away_team'
                f'&game_date=gte.{start}&game_date=lt.{key}'
                f'&home_score=not.is.null&away_score=not.is.null'
                f'&order=game_id',
                headers={**H_READ, 'Range': f'{offset}-{offset + 999}'},
                timeout=30)
            if r.status_code not in (200, 206):
                raise RuntimeError(f'{r.status_code} {r.text[:120]}')
            batch = r.json() or []
            for row in batch:
                cnt[row.get('home_team')] += 1
                cnt[row.get('away_team')] += 1
            got += len(batch)
            if len(batch) < 1000:
                break
            offset += 1000
            if offset > 40000:
                break
        val = float(statistics.median(cnt.values())) if cnt else 0.0
        print(f'  league maturity for {key}: median {val:.1f} games played '
              f'per team ({got} games, {len(cnt)} teams, season from {start})')
    except Exception as _e:                                      # noqa: BLE001
        print(f'  WARNING league maturity unavailable for {key}: '
              f'{type(_e).__name__}: {_e} - cold-league gate will not fire')
        val = None
    _LEAGUE_MATURITY_CACHE[key] = val
    return val


# ══ 2026-11-30 · AGREEMENT NO LONGER PROMOTES ═══════════════════════
# Andy authorised removing the promotion after two independent
# measurements said the same thing.
#
# (1) THE NEW LENSES. ncaab_lens_fit.py built four lenses on disjoint
#     input families (residual-vs-market correlations 0.016 to 0.214) and
#     graded agreement on a 558-game holdout neither fit ever saw:
#         4/4 agreement   45.9%   n=157   z=-1.64
#         3/4 agreement   49.8%   n=249   z=-0.81
#
# (2) THIS RESOLVER'S OWN STORED PICKS, 332 with an agreement count and a
#     final score, recovered from primary_play.sub:
#         ML win rate   2/4 75.4% n=122 | 3/4 67.9% n=81 | 4/4 62.3% n=53
#         same vs ATS   2/4 50.0% n=114 | 3/4 55.3% n=76 | 4/4 50.9% n=53
#
#     The win rate runs MONOTONE DOWNWARD in agreement, which is the
#     opposite of the confound's direction: more agreement means a bigger
#     perceived mismatch, so if agreement meant anything the raw win rate
#     would RISE. Against the spread nothing clears a standard error.
#
# WHY it runs backwards: when every lens disagrees with the line, the line
# is usually holding news the lenses do not have. Agreement against the
# market is a red flag, not corroboration
# ([[feedback_lens_agreement_must_not_promote_a_tier]]).
#
# Worse, three of the four voters were never independent. panel's and mc's
# margins are both adj_em_gap * pace / 200 -- the kenpom lens HALVED, corr
# 1.0, ratio exactly 0.5 -- and jerry has voted no_signal on 274 of 274
# rows since 2026-08-14 because it queried a table that does not exist. So
# "4/4 agreement" was mostly kenpom agreeing with two copies of itself
# ([[feedback_a_crossed_offdef_margin_is_the_em_gap_halved]]).
#
# WHAT CHANGED. The agreement SCORE BOOSTS are gated off below. Agreement
# still gates SELECTION (a pick needs >= 2 lenses pointing one way) and
# still DEMOTES (< 2 agreement caps at LIGHT_LEAN, low panel confidence
# caps at STRONG). Removing a promoter is not the same as inverting it:
# z=-1.64 is not 3 SE, so this is not licence to fade
# ([[feedback_a_fade_needs_a_negative_correlation]]).
#
# AND THE FLOORS HAD TO MOVE, which is the part that could have gone
# wrong silently. Without the boosts the score maxes at
#     40 base + 20 (abs_edge >= 4) + 10 (|conf_net| >= 5) = 70
# so leaving PRIME_FLOOR at 80 would have made PRIME mathematically
# unreachable -- a dead branch dressed as a strict gate
# ([[feedback_a_guards_blast_radius]]). The floors below were re-based by
# MEASUREMENT, not chosen: `--shadow` recomputes every graded row both
# ways and picks the cutoffs that preserve each tier's population, so the
# engine keeps the same selectivity and only the RANKING changes. Run
# `python ncaab_resolve_primary_play.py --shadow` to reproduce.
AGREEMENT_PROMOTES = False

# Tier cutoffs match ncaab_game_context.sweat_tier.
# _NO_BOOST floors apply when AGREEMENT_PROMOTES is False; they are
# population-matched to the old floors on graded rows, not invented.
PRIME_FLOOR = 80
STRONG_FLOOR = 65
LIGHT_FLOOR = 50

# Measured by `--shadow` on 1,153 graded rows, NOT chosen. Each one is the
# unboosted score that keeps the same number of games at or above it as the
# boosted floor did, so the engine's selectivity is unchanged and only the
# RANKING moves:
#     PRIME       old 80 -> 261 of 1153 (22.6%)   unboosted match 63
#     STRONG      old 65 -> 842 of 1153 (73.0%)   unboosted match 48
#     LIGHT_LEAN  old 50 -> 1125 of 1153 (97.6%)  unboosted match 40
#
# My first attempt at these was 68/58/48, picked by eye off the reachable
# maximum. The shadow rejected it: PASS would have gone from 28 games to
# 224 and PRIME from 242 to 83. That is a 196-game coverage cut smuggled in
# as a scoring fix, on a card Andy had already called too empty
# ([[feedback_a_guards_blast_radius]]). Re-based on the measurement.
#
# LIGHT_LEAN sits at 41 rather than the matched 40 because 40 is the
# unboosted MINIMUM -- a floor of 40 makes PASS unreachable, and a tier
# that cannot be reached is not a gate
# ([[feedback_a_missing_tier_can_be_the_gate_working]]).
#
# THE SCORE IS DISCRETE, so no floor hits 242 exactly. The sweep:
#     floor 61-63 -> 308 PRIME, 53.0% ATS (n=66)
#     floor 64-65 -> 171 PRIME, 62.8% ATS (n=43)
#     floor 66-68 ->  83 PRIME, 60.0% ATS (n=20)
# 63 is the closest to the 242 target (|308-242|=66 vs |171-242|=71).
#
# I am DELIBERATELY NOT taking 64 even though it reports 62.8%. That
# number comes from the same 1,153 games the floor would be chosen on, so
# picking it is fitting a threshold to the outcome being measured -- the
# same error as scoring a projection against the line it was fit to
# ([[feedback_our_own_projection_is_fit_to_the_line]],
#  [[feedback_measure_the_rule_you_are_coding]]). If 64 is right it will
# survive on games this sweep never saw; re-run `--shadow` in a few weeks
# and let the forward sample decide.
PRIME_FLOOR_NO_BOOST = 63
STRONG_FLOOR_NO_BOOST = 48
LIGHT_FLOOR_NO_BOOST = 41


def _side_votes(ctx: dict, mc: Optional[dict], panel: Optional[dict],
                jerry_pick: Optional[str]) -> dict:
    """Return {'home': [lens_names], 'away': [lens_names]}."""
    votes = {'home': [], 'away': [], 'no_signal': []}

    # KenPom: projected_spread (home perspective, +ve = home favored)
    ps = ctx.get('projected_spread')
    if ps is not None:
        votes['home' if float(ps) > 0 else 'away'].append('kenpom')
    else:
        votes['no_signal'].append('kenpom')

    # MC: mc_p_home > 0.5
    if mc and mc.get('mc_p_home') is not None:
        votes['home' if float(mc['mc_p_home']) > 0.5 else 'away'].append('mc')
    else:
        votes['no_signal'].append('mc')

    # Panel: panel_projected_margin (+ve = home favored)
    if panel and panel.get('panel_projected_margin') is not None:
        votes['home' if float(panel['panel_projected_margin']) > 0 else 'away'].append('panel')
    else:
        votes['no_signal'].append('panel')

    # Jerry: parse "TEAM label" or "TEAM ML" — home if matches home_team
    if jerry_pick:
        home_team = (ctx.get('home_team') or '').lower()
        away_team = (ctx.get('away_team') or '').lower()
        j = jerry_pick.lower()
        if home_team and home_team in j: votes['home'].append('jerry')
        elif away_team and away_team in j: votes['away'].append('jerry')
        else: votes['no_signal'].append('jerry')
    else:
        votes['no_signal'].append('jerry')

    return votes


def _total_votes(ctx: dict, mc: Optional[dict], panel: Optional[dict],
                 min_edge: float = 3.0) -> dict:
    """Over/under votes per lens with min edge threshold."""
    votes = {'over': [], 'under': [], 'no_signal': []}
    close_total = ctx.get('close_total') or ctx.get('open_total')
    if close_total is None:
        return {'over': [], 'under': [], 'no_signal': ['kenpom', 'mc', 'panel']}
    close_total = float(close_total)

    pt = ctx.get('projected_total')
    if pt is not None:
        diff = float(pt) - close_total
        if abs(diff) >= min_edge:
            votes['over' if diff > 0 else 'under'].append('kenpom')
        else: votes['no_signal'].append('kenpom')
    else: votes['no_signal'].append('kenpom')

    if mc and mc.get('mc_expected_total') is not None:
        diff = float(mc['mc_expected_total']) - close_total
        if abs(diff) >= min_edge:
            votes['over' if diff > 0 else 'under'].append('mc')
        else: votes['no_signal'].append('mc')
    else: votes['no_signal'].append('mc')

    if panel and panel.get('panel_projected_total') is not None:
        diff = float(panel['panel_projected_total']) - close_total
        if abs(diff) >= min_edge:
            votes['over' if diff > 0 else 'under'].append('panel')
        else: votes['no_signal'].append('panel')
    else: votes['no_signal'].append('panel')

    return votes


def resolve(ctx: dict, mc: Optional[dict], panel: Optional[dict],
            jerry_pick: Optional[str] = None) -> dict:
    """Return {sweat_score, sweat_tier, primary_play, lens_meta}."""
    proj_spread = ctx.get('projected_spread')
    close_spread = ctx.get('close_spread') or ctx.get('open_spread')
    close_total = ctx.get('close_total') or ctx.get('open_total')
    proj_total = ctx.get('projected_total')
    home_team = ctx.get('home_team') or 'Home'
    away_team = ctx.get('away_team') or 'Away'
    conf_net = ctx.get('signal_confluence_net') or 0

    spread_edge = None
    if proj_spread is not None and close_spread is not None:
        spread_edge = round(float(proj_spread) + float(close_spread), 2)
    abs_edge = abs(spread_edge) if spread_edge is not None else 0.0

    total_edge = None
    if proj_total is not None and close_total is not None:
        total_edge = round(float(proj_total) - float(close_total), 2)

    side_votes = _side_votes(ctx, mc, panel, jerry_pick)
    total_votes = _total_votes(ctx, mc, panel, min_edge=3.0)

    # Winning side per majority
    home_count = len(side_votes['home'])
    away_count = len(side_votes['away'])
    total_lens_signal = home_count + away_count
    majority_side = 'home' if home_count > away_count else ('away' if away_count > home_count else 'split')
    majority_count = max(home_count, away_count)
    fav_team = home_team if majority_side == 'home' else (away_team if majority_side == 'away' else None)

    # Base score (KenPom-driven, existing formula)
    score = 40
    if abs_edge >= 4.0: score += 20
    elif abs_edge >= 3.0: score += 15
    elif abs_edge >= 2.0: score += 10
    elif abs_edge >= 1.0: score += 5

    if abs(conf_net) >= 5: score += 10
    elif abs(conf_net) >= 4: score += 8
    elif abs(conf_net) >= 3: score += 5
    elif abs(conf_net) >= 2: score += 3

    total_majority = max(len(total_votes['over']), len(total_votes['under']))

    # ── AGREEMENT BOOSTS. Gated off 2026-11-30; see AGREEMENT_PROMOTES.
    # Measured 4/4 62.3% win (n=53) against 2/4 75.4% (n=122) on this
    # resolver's own picks, and 45.9% ATS (n=157) on independent lenses.
    # The mc and panel boosts were the worst of them: both margins are
    # adj_em_gap * pace / 200, so "mc agrees with the majority" is the
    # kenpom lens agreeing with a halved copy of itself and scoring itself
    # +5 for it.
    if AGREEMENT_PROMOTES:
        if majority_count >= 4: score += 15   # unanimous 4/4
        elif majority_count == 3: score += 10  # 3/4 majority
        elif majority_count == 2 and (home_count == 0 or away_count == 0): score += 5

        # MC HIGH-CONF boost when it agrees with majority
        if mc and mc.get('mc_confidence_high'):
            mc_side = 'home' if mc.get('mc_p_home', 0.5) > 0.5 else 'away'
            if mc_side == majority_side: score += 5

        # Panel HIGH-CONF boost when it agrees
        if panel and panel.get('panel_confidence') == 'high':
            panel_side = 'home' if (panel.get('panel_projected_margin') or 0) > 0 else 'away'
            if panel_side == majority_side: score += 5

        # Total lens agreement boost
        if total_majority >= 3: score += 8
        elif total_majority == 2: score += 3

    score = min(100, max(0, score))

    # Tier assignment with lens-based caps. The floors follow whichever
    # scale is live -- leaving the boosted floors in place on an unboosted
    # score would put PRIME above the reachable maximum of 70.
    _prime = PRIME_FLOOR if AGREEMENT_PROMOTES else PRIME_FLOOR_NO_BOOST
    _strong = STRONG_FLOOR if AGREEMENT_PROMOTES else STRONG_FLOOR_NO_BOOST
    _light = LIGHT_FLOOR if AGREEMENT_PROMOTES else LIGHT_FLOOR_NO_BOOST
    if score >= _prime: tier = 'PRIME'
    elif score >= _strong: tier = 'STRONG'
    elif score >= _light: tier = 'LIGHT_LEAN'
    else: tier = 'PASS'

    # Demotion rules
    if panel and panel.get('panel_confidence') == 'low' and tier == 'PRIME':
        tier = 'STRONG'  # Panel disagreement caps at STRONG
    if majority_count < 2 and tier in ('PRIME', 'STRONG'):
        tier = 'LIGHT_LEAN'  # Not enough lens agreement

    # ══ 2026-11-02 · THIS IS THE WRITER THAT WINS, AND IT WAS UNCAPPED ══
    # ncaab_game_context.compute_primary_play got a moneyline tier cap first.
    # It was the wrong file: this resolver is a POST-HOC PATCH that runs
    # afterwards and REPLACES primary_play, so every stored badge came from
    # here. The stored blobs proved it -- signal_floor 60 and a
    # "{n}/4 lens lean" sub, which only rule 3 below emits
    # (feedback_fix_every_writer_to_the_table).
    #
    # WHAT WAS ON THE BOARD, visible from today because the game_date repair
    # put the real slate on the right day:
    #     69 ml badges on 2026-11-02, 62 of them STRONG
    #     61 with a price: -100000 .. -105, MEDIAN -10000
    #     ten at -100000 on 28.5-to-40.5-point favourites
    #
    # MEASURED, 4,981 NCAAB favourite-ML plays with a close price and a
    # final score, ROI at each row's own price:
    #     -100000..-1000  n=930  95.70% vs BE 95.78%   -0.10%
    #       -1000..-500   n=573  86.04% vs BE 87.13%   -1.22%
    #        -500..-300   n=769  77.89% vs BE 79.00%   -1.41%
    #        -300..-250   n=390  70.26% vs BE 73.40%   -4.29%
    #        -250..-200   n=501  69.26% vs BE 69.23%   +0.01%
    #        -200..-150   n=853  60.38% vs BE 63.26%   -4.44%
    #        -150..-100   n=959  53.49% vs BE 56.37%   -5.08%
    # Not one band clears breakeven; the heavy end holds split-half by date
    # (-1.20% n=1136 / -0.45% n=1136). So a juice threshold would have been
    # the wrong shape of fix -- there is no price at which to let it through.
    #
    # And our own selection is UNMEASURABLE: ncaab_game_results carries
    # projected_spread on 0 of 11,529 rows, and every adj_em field on 0, so
    # there is no way to show these four lenses beat the blanket control
    # above (feedback_unmeasured_signal_must_not_outweigh_measured).
    #
    # Capped, not deleted -- same discipline as NCAAB_TOTAL_TIER_CAP. The
    # pick keeps its side, label and number, stays on the game card, and a
    # shadow record accumulates so this can lift on evidence. Lifting it
    # first requires persisting projected_spread into ncaab_game_results.
    #
    # `side` IS NOW RECORDED. The 2026-10-30 fix added it to
    # compute_primary_play and not here, so this writer overwrote it away
    # again -- which is why The Sharp still dropped NCAAB ML picks as
    # "no book moneyline" and why a price lookup on the stored rows returned
    # None on all 64. majority_side is the side; it was known here all along.
    ml_side = ('HOME' if majority_side == 'home'
               else 'AWAY' if majority_side == 'away' else None)
    _ML_CAP_WHY = ('NCAAB favourite ML is negative or flat in every price '
                   'band, n=4,981; and our own selection is unmeasurable '
                   '(projected_spread 0 of 11,529 result rows)')

    # Primary play selection
    primary_play = None

    # Edge attribution guard: spread_edge is KenPom-derived. If KenPom is
    # in the minority (dissents from majority side), using its edge to
    # justify the majority pick is contradictory — the edge magnitude
    # points the WRONG direction for the majority. Only use edge as a
    # promotion signal when KenPom is IN the majority.
    kenpom_in_majority = 'kenpom' in side_votes[majority_side] if majority_side != 'split' else False
    effective_edge = abs_edge if kenpom_in_majority else 0.0

    # ══ 2026-11-04 · ANDY: "STOP PUBLISHING -200000!!!!" ═════════════════
    # The tier cap above kept these picks on the card with their side, label
    # and number intact, on the reasoning that a shadow record should
    # accumulate. That reasoning is now spent: the measurement in the note
    # above says NOT ONE price band clears breakeven across 4,981 NCAAB
    # favourite-ML plays, and its own conclusion was "there is no price at
    # which to let it through". A shadow record of a bet nobody can place
    # tells us nothing we do not already know.
    #
    # What it DID produce is 65 NCAAB ML receipts priced past -300 once
    # backfill_ncaab_receipt_prices filled the NULLs, 60 of them labelled
    # "... ML lean" — the engine recommending a side at -20000, where
    # breakeven is 99.5%. Ten sat at -100000 on 28.5-to-40.5-point
    # favourites.
    #
    # So an out-of-band ML is no longer capped, it is NOT SELECTED. Because
    # the selection below is an if/elif chain, blocking the three ML
    # branches lets the same game fall through to its total branches, which
    # is strictly better than publishing an unplayable moneyline: the game
    # keeps coverage, just not a fake recommendation.
    #
    # -300 is the number already enforced in four other places
    # (defensive_gates._ml_odds_too_juiced, SOLE_PICK_ML_JUICE_MAX,
    # apply_ml_juice_cap_to_card, and POTD at a stricter -250), so this adds
    # no new threshold. Names are tried in the order the context tables
    # actually use them; NCAAB carries both spellings.
    _ml_price = None
    if ml_side in ('HOME', 'AWAY'):
        _cands = (('close_home_ml', 'home_ml_close')
                  if ml_side == 'HOME' else
                  ('close_away_ml', 'away_ml_close'))
        for _c in _cands:
            _v = ctx.get(_c)
            if _v is not None:
                try:
                    _ml_price = float(_v)
                except (TypeError, ValueError):
                    _ml_price = None
                if _ml_price is not None:
                    break
    # Unknown price does NOT block, with one exception added 2026-11-18.
    # An absent number is generally not evidence of a bad one, and refusing
    # on unknown would silently delete coverage on every game the odds feed
    # has not reached yet (feedback_column_presence_is_not_contamination).
    #
    # BUT a FAVOURITE laying 30-plus points has no posted moneyline because
    # no book will write it, not because the feed is behind: there the NULL
    # is the sentinel, exactly as -100000 is. Measured on the stored column
    # for 11-16..11-19, this hole was carrying 13 ML plays on favourites
    # laying 29.5 to 40.5 — Vanderbilt -40.5, Missouri -40.5, LSU -37.5,
    # Texas -38.5 (tomorrow) — six of them emitted by THIS resolver, i.e.
    # the gate below was working on price and leaking on absence.
    #
    # Andy, 2026-11-18, on the same defect reaching the read surface: "why
    # is this still happening, when I bring up items why are things never
    # fixed." It was still happening because the juice ceiling was fixed
    # here on price only, while the legacy producer in ncaab_game_context
    # had no ceiling at all and this one had an open door. Both are closed
    # in the same change (feedback_fix_every_writer_to_the_table).
    #
    # 20 is defensive_gates._ml_odds_too_juiced's threshold, reused rather
    # than re-invented. A DOG with an unknown price still passes.
    ml_blocked = _ml_price is not None and _ml_price < ML_JUICE_MAX
    # The dog end of the same gate. See ML_DOG_MIN for the measurement; an
    # UNKNOWN price still passes, matching the favourite-side rule above.
    _ml_dog_blocked = _ml_price is not None and _ml_price > ML_DOG_MIN
    if _ml_dog_blocked:
        ml_blocked = True
        print(f'    ml suppressed: {ml_side} at {_ml_price:+g} is an UNDERDOG '
              f'moneyline, and NCAAB dog ML is 13-49 / -54.97% on n$=62 '
              f'(clears 2SE, same sign in both halves) '
              f'— falling through to totals')
    if not ml_blocked and _ml_price is None and close_spread is not None:
        try:
            _spr = float(close_spread)
        except (TypeError, ValueError):
            _spr = None
        if _spr is not None:
            _home_is_fav = _spr < 0
            _picking_fav = ((ml_side == 'HOME' and _home_is_fav)
                            or (ml_side == 'AWAY' and not _home_is_fav))
            if _picking_fav and abs(_spr) > UNKNOWN_PRICE_FAV_SPREAD:
                ml_blocked = True
                print(f'    ml suppressed: {ml_side} favourite laying '
                      f'{abs(_spr):g} has NO posted moneyline — treated as '
                      f'past the juice cap, not as a feed gap '
                      f'— falling through to totals')
    # Only the PRICE path can format a price. The unknown-price path above
    # has already reported itself, and reaching here with _ml_price None
    # formatted None with :g and raised TypeError on 15 of 157 contexts in
    # shadow — a log line must never be able to kill the caller.
    # `and not _ml_dog_blocked`: the dog branch has already reported itself,
    # and without this a +120 dog printed BOTH its own reason and "is past
    # the -300 juice cap", which is false -- +120 is nowhere near it. Two
    # reasons for one refusal, one of them wrong, is the thing the ladder
    # work this same day existed to remove.
    if ml_blocked and _ml_price is not None and not _ml_dog_blocked:
        print(f'    ml suppressed: {ml_side} at {_ml_price:g} is past the '
              f'{ML_JUICE_MAX:g} juice cap (breakeven '
              f'{100.0 * abs(_ml_price) / (abs(_ml_price) + 100.0):.1f}%) '
              f'— falling through to totals')

    # 1. PRIME/STRONG ML with 3+/4 lens agreement + KenPom-supported edge
    if (majority_count >= 3 and effective_edge >= 2.0 and fav_team
            and tier in ('PRIME', 'STRONG') and not ml_blocked):
        primary_play = {
            'type': 'ml',
            'tier': NCAAB_ML_TIER_CAP,
            'side': ml_side,
            'label': f'{fav_team} ML',
            'sub': f'{majority_count}/4 lens agreement, {effective_edge:.1f}pt edge (kenpom aligned)',
            'signal_floor': 85 if tier == 'PRIME' else 72,
            'lenses_agreeing': side_votes[majority_side],
            'lenses_dissenting': side_votes['home' if majority_side == 'away' else 'away'],
            '_ml_cap': {'from': tier, 'to': NCAAB_ML_TIER_CAP,
                        'why': _ML_CAP_WHY},
        }
    # 1b. 3+/4 lens agreement AGAINST kenpom — still shippable via lens count,
    # but no KenPom-edge promotion (lens count alone drives tier)
    elif (majority_count >= 3 and not kenpom_in_majority and fav_team
            and tier in ('STRONG',) and not ml_blocked):
        primary_play = {
            'type': 'ml',
            'tier': NCAAB_ML_TIER_CAP,
            'side': ml_side,
            'label': f'{fav_team} ML',
            'sub': f'{majority_count}/4 lens agreement (kenpom dissents — {majority_count}-lens override)',
            'signal_floor': 70,
            'lenses_agreeing': side_votes[majority_side],
            'lenses_dissenting': side_votes['home' if majority_side == 'away' else 'away'],
            '_ml_cap': {'from': 'STRONG', 'to': NCAAB_ML_TIER_CAP,
                        'why': _ML_CAP_WHY},
        }
    # 2. STRONG total with 3+/3 lens agreement (Jerry doesn't vote totals)
    elif total_majority >= 3 and total_edge is not None and abs(total_edge) >= 3.5:
        side = 'Over' if total_edge > 0 else 'Under'
        primary_play = {
            'type': 'total',
            # == 2026-12-06 - THE TOTALS CAP LIVED IN ONLY ONE WRITER ==
            # ncaab_game_context.compute_primary_play applies
            # NCAAB_TOTAL_TIER_CAP; this resolver runs AFTER it and
            # REPLACES primary_play, and it never applied the cap -- the
            # exact failure its own line-497 note names
            # ([[feedback_fix_every_writer_to_the_table]]). It went
            # unnoticed because these picks also carried line=None, so
            # posted_market_gate stamped them NO_LINE and force-demoted
            # the tier to COVERAGE -- the bug was masking the missing
            # cap. Setting `line` above removed the masking and put 6
            # uncapped UNDER totals at PRIME/STRONG on the 12-06 board.
            # The cap is the measured policy and the measurement still
            # holds, so it is applied here as the ML cap already is.
            'tier': NCAAB_TOTAL_TIER_CAP,
            # 2026-12-19: `side` was omitted here while the label carried
            # the word, the same omission as `line` below and for the same
            # reason -- the local `side` was built for the label and never
            # put in the dict. 17 of 34 total picks on the 12-19 board
            # stored side=None, and build_game_snapshot_page gates its
            # engine-read block on pp['side'], so the factor doc silently
            # showed NO read on 17 games that had one. Uppercase because
            # that is what the 138 readers of this key compare against,
            # and derived from the same expression as the label so the two
            # cannot disagree -- see the _ensemble_all_markets dict below,
            # which already spelled it this way.
            'side': 'OVER' if total_edge > 0 else 'UNDER',
            'label': f'{side} {close_total}',
            # 2026-12-06: `line` was never set here while the label
            # carried the number, so posted_market_gate stamped the
            # pick NO_LINE and it could not publish or grade: 100 of
            # 1,312 stored NCAAB picks, every one a total, every one
            # with close_total present. NCAAB was the only sport
            # affected. Same expression as the label, so the two agree
            # by construction rather than by a later repair.
            'line': close_total,
            'sub': f'{total_majority}/3 total lens agreement, {abs(total_edge):.1f}pt edge',
            '_total_cap': {'from': tier, 'to': NCAAB_TOTAL_TIER_CAP,
                           'why': 'NCAAB totals do not clear the vig: stored total picks graded at their PUBLISHED line are 123-121, 50.4% (+-3.2) on n=244 against a 52.38% breakeven, and the only prices stored cover 71 of 244 so the ROI on them is not a record. Measured 2026-12-06.'},
            'signal_floor': 78,
            'lenses_agreeing': total_votes['over' if total_edge > 0 else 'under'],
        }
    # 3. LIGHT ML with majority agreement (edge respects KenPom alignment)
    elif (majority_count >= 2 and effective_edge >= 1.5 and fav_team
            and tier != 'PASS' and not ml_blocked):
        primary_play = {
            'type': 'ml',
            'tier': NCAAB_ML_TIER_CAP,
            'side': ml_side,
            'label': f'{fav_team} ML lean',
            'sub': f'{majority_count}/4 lens lean, {effective_edge:.1f}pt edge',
            'signal_floor': 60,
            'lenses_agreeing': side_votes[majority_side],
            '_ml_cap': {'from': tier, 'to': NCAAB_ML_TIER_CAP,
                        'why': _ML_CAP_WHY},
        }
    # 4. LIGHT total
    elif total_majority >= 2 and total_edge is not None and abs(total_edge) >= 3.0 and tier != 'PASS':
        side = 'Over' if total_edge > 0 else 'Under'
        primary_play = {
            'type': 'total',
            # Same cap as branch 2 above, same reason.
            'tier': NCAAB_TOTAL_TIER_CAP,
            # 2026-12-19: `side` was omitted here while the label carried
            # the word, the same omission as `line` below and for the same
            # reason -- the local `side` was built for the label and never
            # put in the dict. 17 of 34 total picks on the 12-19 board
            # stored side=None, and build_game_snapshot_page gates its
            # engine-read block on pp['side'], so the factor doc silently
            # showed NO read on 17 games that had one. Uppercase because
            # that is what the 138 readers of this key compare against,
            # and derived from the same expression as the label so the two
            # cannot disagree -- see the _ensemble_all_markets dict below,
            # which already spelled it this way.
            'side': 'OVER' if total_edge > 0 else 'UNDER',
            'label': f'{side} {close_total}',
            # 2026-12-06: `line` was never set here while the label
            # carried the number, so posted_market_gate stamped the
            # pick NO_LINE and it could not publish or grade: 100 of
            # 1,312 stored NCAAB picks, every one a total, every one
            # with close_total present. NCAAB was the only sport
            # affected. Same expression as the label, so the two agree
            # by construction rather than by a later repair.
            'line': close_total,
            'sub': f'{total_majority}/3 total lens lean, {abs(total_edge):.1f}pt edge',
            '_total_cap': {'from': tier, 'to': NCAAB_TOTAL_TIER_CAP,
                           'why': 'NCAAB totals do not clear the vig: stored total picks graded at their PUBLISHED line are 123-121, 50.4% (+-3.2) on n=244 against a 52.38% breakeven, and the only prices stored cover 71 of 244 so the ROI on them is not a record. Measured 2026-12-06.'},
            'signal_floor': 55,
        }

    lens_meta = {
        'side_votes': {k: v for k, v in side_votes.items() if v},
        'total_votes': {k: v for k, v in total_votes.items() if v},
        'majority_side': majority_side,
        'majority_count_side': majority_count,
        'majority_count_total': total_majority,
        'lenses_present': {
            'kenpom': proj_spread is not None,
            'mc': mc is not None,
            'panel': panel is not None,
            'jerry': jerry_pick is not None,
        },
        'resolver_version': ('4lens_v2_2026-11-30_no_agreement_promo'
                             if not AGREEMENT_PROMOTES else
                             '4lens_v1_2026-08-14'),
        # the promoter that was removed, recorded on every row so a
        # stored pick says which rule set produced it
        'agreement_promotes': AGREEMENT_PROMOTES,
        'agreement_measured': {
            'own_picks_ml_win': {'2of4': 75.4, '3of4': 67.9,
                                 '4of4': 62.3,
                                 'n': {'2of4': 122, '3of4': 81,
                                       '4of4': 53}},
            'independent_lenses_ats': {'4of4': 45.9, '3of4': 49.8,
                                       'n': {'4of4': 157,
                                             '3of4': 249}},
        },
    }

    # ══ 2026-12-08 · THE SPREAD READ IS NOT DISCARDED, AND THE ════════
    #                 ALTERNATIVES ARE WRITTEN DOWN
    #
    # Andy: "the overwirthing has to stop".
    #
    # Two defects met here. This resolver has only ml and total branches,
    # and it REPLACES the primary_play the context builder wrote -- so on
    # 2026-12-08 the builder emitted a spread read on 17 of 43 games and
    # every one was overwritten by a moneyline, `spread: Penn St. +8.5`
    # becoming `ml: Nebraska ML` at a price past our own -300 cap.
    #
    # WHY A SPREAD MAY DISPLACE AN ML, measured on graded NCAAB receipts
    # priced at the odds we stored (ROI +- 2SE):
    #
    #     ml                  -14.10% +- 7.74   n$=448   CLEARS NEGATIVE
    #     spread (rl+spread)   -8.26% +-12.47   n$=235   inside 2SE
    #     total                -4.94% +-12.70   n$=227   inside 2SE
    #
    # ml is the ONLY NCAAB market whose upper bound is still below zero.
    # Preferring the spread read over a moneyline is that ordering, not a
    # preference. It is NOT licence to prefer the spread over a TOTAL:
    # those two overlap heavily and there is no measured basis to rank
    # them, so a total is left exactly as the lenses chose it.
    #
    # A holdout (primary_play None on <2 lens agreement) also stays a
    # holdout. The spread read does not resurrect a game the lenses
    # declined -- that would widen the board on no evidence.
    _spread_alt, _spread_refusal = ncaab_spread_candidate(ctx, spread_edge)
    _displaced = None
    if (_spread_alt and isinstance(primary_play, dict)
            and str(primary_play.get('type') or '').lower() == 'ml'):
        _displaced = primary_play
        primary_play = dict(_spread_alt)
        primary_play['_displaced_ml'] = {
            'label': _displaced.get('label'),
            'tier': _displaced.get('tier'),
            'why': 'NCAAB ml is -14.10% +-7.74 on n$=448 (clears negative) '
                   'against spread -8.26% +-12.47 on n$=235 (inside 2SE)',
        }
        print(f"    spread read kept over the moneyline: "
              f"{primary_play.get('label')} replaces "
              f"{_displaced.get('label')}")

    # THE COUNTERFACTUAL. _ensemble_all_markets was present on 0 of 323
    # NCAAB rows while NBA carried it on 329/343, NHL 358/393, NCAAF
    # 200/400 and NFL 123/289 -- because this resolver builds primary_play
    # from scratch and never wrote the field. Every cap in this sport says
    # it lifts "once a shadow record earns it", and the record of the
    # markets we did NOT pick was simply never kept, on the one sport that
    # runs 43 games a night. That is what makes the caps unliftable, so
    # the alternatives are recorded here whether or not they win.
    if isinstance(primary_play, dict):
        _alts = {}
        if _spread_alt:
            _alts['spread'] = {k: _spread_alt.get(k) for k in
                               ('type', 'tier', 'side', 'line', 'label')}
        elif _spread_refusal:
            _alts['spread'] = {'refused': _spread_refusal}
        if _displaced:
            _alts['ml'] = {k: _displaced.get(k) for k in
                           ('type', 'tier', 'side', 'line', 'label')}
        elif ml_blocked:
            _alts['ml'] = {'refused': 'blocked by the juice/dog gate'}
        if close_total is not None and total_edge is not None:
            _alts['total'] = {
                'type': 'total', 'tier': NCAAB_TOTAL_TIER_CAP,
                'side': 'OVER' if total_edge > 0 else 'UNDER',
                'line': close_total,
                'label': f"{'Over' if total_edge > 0 else 'Under'} "
                         f"{close_total}",
                'edge': total_edge,
                'lens_agreement': total_majority,
            }
        if _alts:
            primary_play['_ensemble_all_markets'] = _alts

    # ══ 2026-12-17 · A HOLDOUT MUST NOT BLANK THE READ ════════════════
    # ANDY: "I can't stress enough of training the engine/jerry reads to
    # have a take on every game ... something has to give, every day its
    # excuses on why it can't be done."
    #
    # This resolver is NCAAB's SECOND engine. It overwrites whatever
    # ncaab_game_context.compute_primary_play wrote, and its documented
    # demotion "<2 lens agreement -> primary_play = None (holdout)" blanks
    # the row. Measured tonight: the 12-18 rebuild produced a side on 24 of
    # 24 games, 13 of them floor reads -- and after this resolver ran,
    # **13 of 24 were back to primary_play = None**, the same 13. A fix in
    # one of two writers is not a fix ([[feedback_fix_every_writer_to_the_
    # table]]); it is a fix that lasts until the next cron step.
    #
    # The floor rule is IMPORTED, not copied, for the same reason
    # ncaab_spread_candidate was moved out of compute_primary_play: two
    # copies of a rule are two rules that drift. A holdout now degrades to
    # the engine's own thin read -- COVERAGE, `_unactionable`, never
    # bettable -- instead of to silence, and says which it did.

    return {
        'sweat_score': int(score),
        'sweat_tier': tier,
        'primary_play': primary_play,
        'lens_meta': lens_meta,
    }


def _has_started(g: dict) -> bool:
    """True when this game's scheduled tip is already behind us.

    == 2026-11-06 . THIS RESOLVER HAD NO STARTED-GAME GUARD AT ALL ====
    It recomputed primary_play for every game on the date, including
    games already in progress or finished. A published call is a
    historical fact -- jerry_reads_dual_write protects the read for
    exactly this reason and price_picks freezes a started game's price
    -- but the pick this resolver writes had no such protection, so a
    later pass could retroactively restate what we had claimed on a
    live game.

    It mattered the day it was found: at 19:16 ET on 11-06, 27 of 59
    games had tipped, and the fixes shipped that day (the NCAAB ml
    COVERAGE ceiling and the zero-weight credibility guard) would have
    DEMOTED 12 stored `ml LEAN` picks on games already under way --
    quietly hiding a LEAN we had published.

    Unknown tip time counts as NOT started, matching price_picks'
    _has_started: re-resolving a forward game is harmless, freezing or
    restating a played one is not.
    """
    raw = g.get('game_time_et')
    if not raw:
        return False
    try:
        ts = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts <= datetime.now(timezone.utc)


def _published_games(game_date: date) -> dict:
    """{game_id or 'away|home': [receipt labels]} for PUBLISHED NCAAB picks.

    ══ 2026-12-06 · THE GUARD WAS ON TIP TIME, NOT ON PUBLICATION ═══════
    `_has_started` protects a pick whose GAME has begun. Nothing protected
    a pick whose RECEIPT had already gone out. Those are different events
    and the gap between them is most of a day: on 12-06 the 01:55Z run
    published 17 NCAAB receipts, and re-running this resolver at ~17:50Z --
    legal under `_has_started`, since the games had not tipped -- rewrote
    primary_play underneath them. 21 of 31 rows then disagreed with
    jerry_reads, and the damage was not uniform:

      Siena @ Quinnipiac      receipt 'Siena ML' @ -195  -> ctx 'Quinnipiac ML'
                              OPPOSITE SIDES, one of them must lose
      Sacred Heart @ St Peter's  receipt + SHARP 'Saint Peter's +1.5' @ -125
                              -> ctx no pick at all; a published play erased
      Vanderbilt @ California receipt 'Under 151.5' @ -114 -> ctx no pick
      Maryland @ Ohio St.     receipt 'Under 155.5' -> ctx 'Under 153.5'
                              same side, DIFFERENT NUMBER
      Vermont @ Florida       receipt 'Florida ML' -> ctx 'Under 140.5'
      Mt St Mary's @ Canisius receipt 'Canisius +3.5' -> ctx 'Canisius ML'

    A receipt cannot be restated -- PATCHing public_receipts.pick_line
    returns 200 and silently keeps the old value, so a published pick can
    only ever be VOIDED
    ([[feedback_a_published_receipts_line_is_immutable]]). So the engine
    changing its mind after publication has no honest downstream repair,
    and consistency_watchdog's own note already states the rule: a change
    has to be all-or-nothing across surfaces -- either it lands before
    anything publishes, or it does not land.

    Hence: publication freezes the pick, exactly as tip-off does.

    Returns {} on any read failure. That is deliberate and it is the SAFE
    direction here only because a failed read means no freeze and the
    resolver behaves as it did before; a loud line is printed so a silent
    empty cannot be mistaken for "nothing published"
    ([[feedback_a_zero_row_read_on_a_trimmed_table_is_not_absence]]).
    """
    out = {}
    try:
        rows, off = [], 0
        while True:
            r = requests.get(
                f'{SB}/rest/v1/public_receipts', headers=H_READ, timeout=30,
                params={'select': 'surface,pick_label,pick_line,pick_odds,'
                                  'market,pick_side,game_date,sport,'
                                  'game_id,matchup',
                        'game_date': f'eq.{game_date.isoformat()}',
                        'sport': 'eq.NCAAB',
                        'order': 'id', 'offset': str(off), 'limit': '1000'})
            if r.status_code != 200:
                print(f'  ! public_receipts HTTP {r.status_code} — NOT freezing '
                      f'on publication this run; a pick already published can '
                      f'be rewritten under it')
                return {}
            page = r.json() or []
            rows += page
            if len(page) < 1000:
                break
            off += 1000
            if off > 20000:
                break
        for x in rows:
            lbl = str(x.get('pick_label') or '').strip()
            if not lbl:
                continue
            # `game_id` is the md5 key and it MATCHES
            # ncaab_game_context.game_id. `source_id` does NOT: it is the
            # jerry_reads row id (e.g. '35151'), so keying on it made this
            # freeze look alive -- it printed '17 game(s) frozen' -- while
            # skipping exactly ZERO of them
            # ([[feedback_two_tables_two_key_spaces]]).
            _gid = str(x.get('game_id') or '')
            if not _gid:
                continue
            out.setdefault(_gid, []).append(
                # market and pick_side are what _same_bet compares. They
                # were missing from both the SELECT and this dict, so every
                # comparison read None and an IDENTICAL pick was reported as
                # a changed one -- 'Kansas ML' refused against 'Kansas ML'.
                # The explicit-SELECT silent-blank trap, again
                # ([[feedback_a_gate_reading_an_unselected_column_always_passes]]).
                {'surface': x.get('surface'), 'label': lbl,
                 'market': x.get('market'), 'side': x.get('pick_side'),
                 'line': x.get('pick_line'), 'odds': x.get('pick_odds')})
    except requests.exceptions.RequestException as _e:
        print(f'  ! public_receipts read failed ({type(_e).__name__}) — NOT '
              f'freezing on publication this run')
        return {}
    return out


def _load_games(game_date: date) -> list:
    # close_home_ml/close_away_ml added 2026-11-05: without them an ML pick
    # reaches posted_market_gate with the keys missing entirely, and a gate
    # cannot judge a market it was never shown. The gate now passes on an
    # absent column rather than refusing, so this is what makes the ML check
    # actually DO something instead of silently abstaining.
    # game_time_et added 2026-11-06 for the started-game guard below. The
    # column NAME says ET and the VALUE is a UTC timestamp, verified
    # against the 11-06 slate (21:00:00 .. 03:30:00 for a 4pm-10:30pm ET
    # card), so it is compared against utcnow and never localised.
    # adj_em_gap / home_adj_em / away_adj_em / is_neutral_site added
    # 2026-11-13 for ncaab_conviction.margin_estimate. Without them the
    # calibrated stamp read p_model=None on 25 of 25 picks and fell back to
    # `market_only` -- which produces the SAME conviction at W_MODEL=0, so
    # the wiring break was invisible in the output and would have starved
    # the weekly refit of the very number it exists to measure
    # ([[feedback_zero_rows_is_a_wiring_error]]).
    # `primary_play` is selected because the publication-freeze branch now
    # scores the pick ALREADY IN the row (2026-12-17). Without it in this
    # list `g.get('primary_play')` reads None on every game and the rescue
    # below silently does nothing -- the same unselected-column trap this
    # file already carries twice
    # ([[feedback_a_gate_reading_an_unselected_column_always_passes]]).
    fields = ('game_id,home_team,away_team,projected_spread,projected_total,'
              'close_spread,close_total,open_spread,open_total,'
              'close_home_ml,close_away_ml,game_time_et,is_neutral_site,'
              'adj_em_gap,home_adj_em,away_adj_em,primary_play,'
              'signal_confluence_net,mc_probabilities,panel_prediction')
    r = requests.get(
        f'{SB}/rest/v1/ncaab_game_context?select={fields}'
        f'&game_date=eq.{game_date.isoformat()}',
        headers=H_READ, timeout=30)
    if r.status_code != 200:
        print(f'  ✗ fetch: {r.status_code} {r.text[:200]}')
        return []
    return r.json() or []


#: Rows the sync writes BACK from primary_play carry this suffix
#: (sync_jerry_reads_from_ctx: prompt_version = f'{sport}_ctx_bridge_v1').
#: Counting one as a lens vote would be the engine corroborating itself.
_ECHO_SUFFIX = '_ctx_bridge_v1'


def _load_jerry(game_date: date) -> dict:
    """Return {game_id: pick string} for the Jerry lens.

    == 2026-11-13 . THE 4TH LENS HAS NEVER VOTED, AND HERE IS WHY ════════
    This asked for `ncaab_jerry_reads.recommended_pick`. There is no such
    table:

        GET /rest/v1/ncaab_jerry_reads -> 404 PGRST205
        "Could not find the table 'public.ncaab_jerry_reads' in the schema
         cache"

    and the old body returned `{}` on any non-200, so a 404 was
    indistinguishable from an empty slate. The file has printed
    "jerry picks: 0" every run since it shipped on 2026-08-14, the lens has
    voted `no_signal` on 274 of 274 rows, and the step is still named
    "4-lens primary_play resolver"
    ([[feedback_select_star_before_concluding_absent]],
     [[feedback_swallowed_nameerror_is_a_false_condition]]).

    The reads live in `jerry_reads` with sport='NCAAB'. Pointing at it is
    necessary and NOT sufficient, which is why this returns what it can and
    says what it cannot:

      * ECHO. sync_jerry_reads_from_ctx writes `call_*` back from
        primary_play with prompt_version 'ncaab_ctx_bridge_v1' -- 233 of
        503 NCAAB rows. Within one pipeline pass the LLM generator (step
        752) runs before this resolver (step 769) and the sync after it
        (step 799), so the first pass is clean; a SECOND pass the same day
        would read the engine's own prior pick back as corroboration. Those
        rows are refused here ([[feedback_lens_independence_needs_
        different_inputs]]).
      * SHAPE. Of the 270 LLM-authored rows most carry call_market=None,
        and a structured call that IS present is often a total
        ('total/UNDER 163.5'). _side_votes matches a TEAM NAME inside the
        string, so a total can never vote on the side lens and correctly
        reads as no_signal there. Wiring the table does not by itself give
        the side lens a 4th voter; the reads have to start carrying a
        structured side. Counted and printed rather than assumed.
    """
    r = requests.get(
        f'{SB}/rest/v1/jerry_reads'
        f'?select=game_id,call_market,call_side,call_line,call_text,'
        f'prompt_version&sport=eq.NCAAB'
        f'&game_date=eq.{game_date.isoformat()}',
        headers=H_READ, timeout=15)
    if r.status_code != 200:
        # LOUD. The previous silent `return {}` is the whole reason this
        # lens was dark for three months.
        print(f'  ⚠ jerry lens read FAILED {r.status_code}: {r.text[:200]} '
              f'— lens will vote no_signal on every game')
        return {}
    out, echo, shapeless = {}, 0, 0
    for row in (r.json() or []):
        gid = row.get('game_id')
        if not gid:
            continue
        if str(row.get('prompt_version') or '').endswith(_ECHO_SUFFIX):
            echo += 1
            continue
        pick = row.get('call_text') or ''
        if not pick:
            side = row.get('call_side')
            if side:
                pick = f"{side} {row.get('call_line') or ''}".strip()
        if not pick:
            shapeless += 1
            continue
        out[gid] = pick
    if echo or shapeless:
        print(f'  · jerry lens: {len(out)} usable, {echo} refused as our own '
              f'echo, {shapeless} with no structured call')
    return out


def _write(game_id, result: dict) -> bool:
    payload = {
        'sweat_score': result['sweat_score'],
        'sweat_tier': result['sweat_tier'],
        'primary_play': result['primary_play'],
    }
    r = requests.patch(
        f'{SB}/rest/v1/ncaab_game_context?game_id=eq.{requests.utils.quote(str(game_id), safe="")}',
        headers=H_WRITE, json=payload, timeout=15)
    return r.status_code in (200, 204)


def _conviction_for_pp(g: dict, pp: dict) -> int | None:
    """Calibrated conviction for the pick ALREADY IN the context row.

    == 2026-12-17 · A FROZEN PICK IS NOT AN UNSCORED ONE ==================
    The publication freeze below is correct about the PICK and says nothing
    about the SCORE, but it `continue`d before writing either -- so a game
    whose pick was published while `primary_play` still held the context
    builder's bare blob could never acquire a conviction. Measured on
    12-16: conviction NULL on 31 of 42 NCAAB reads that carry a real side,
    market and line, against 0 of 41 on NBA/NFL/NCAAF. The app reads a
    missing conviction as a refusal (`conv = jr.conviction || 0`, then
    `isPass = conv <= 0`) and renders NO PLAY over a pick we have already
    published a receipt for.

    This scores the blob that is LIVE IN THE ROW, not the pick the resolver
    wanted instead. That matters: on a frozen game the resolver's own
    candidate is a DIFFERENT bet (it wanted `Under 134.5` where
    `Coppin St. +21.5` is published), so its `_cal_conviction` describes
    something nobody can bet. `sync_jerry_reads_from_ctx` echoes this same
    blob into `jerry_reads.call_*`, so scoring it is what keeps the number
    and the pick describing one thing.

    Returns None rather than a default when the market is unknown or the
    price is absent -- a missing conviction must never become an invented
    one ([[feedback_falsy_zero_invented_a_tier_and_a_confidence]]).
    """
    try:
        import ncaab_conviction as _nc
    except ImportError:
        return None
    mk = str((pp or {}).get('type') or '').strip().lower()
    side = (pp or {}).get('side')
    if not side:
        return None
    od = opp = None
    if mk == 'ml' and str(side).upper() in ('HOME', 'AWAY'):
        _hm = (g.get('close_home_ml') if g.get('close_home_ml') is not None
               else g.get('home_ml_close'))
        _aw = (g.get('close_away_ml') if g.get('close_away_ml') is not None
               else g.get('away_ml_close'))
        od, opp = ((_hm, _aw) if str(side).upper() == 'HOME' else (_aw, _hm))
    elif mk in ('rl', 'spread', 'total'):
        # Same two-way -110 assumption the calibration block above makes,
        # and flagged the same way in `_cal_source`.
        od = opp = -110
    else:
        return None
    _res = _nc.p_win(g, mk, side, line=(pp or {}).get('line'),
                     odds=od, opp_odds=opp)
    return _nc.conviction(_res['p'])


def _patch_primary_play(game_id, pp: dict) -> bool:
    """PATCH primary_play alone -- never sweat_score or sweat_tier.

    The freeze path must not move the tier: `enforce_pick_lock` guards
    side/market/team, not tier, so writing a tier here would slip a real
    change past a branch whose whole purpose is to refuse one.
    """
    r = requests.patch(
        f'{SB}/rest/v1/ncaab_game_context'
        f'?game_id=eq.{requests.utils.quote(str(game_id), safe="")}',
        headers=H_WRITE, json={'primary_play': pp}, timeout=15)
    return r.status_code in (200, 204)


def _same_bet(a, b) -> bool:
    """True when two picks are the SAME BET at a possibly different number.

    == 2026-12-06 . ONE RULE, NOT TWO ==
    The publication freeze shipped earlier today froze the WHOLE pick once a
    receipt existed. `enforce_pick_lock()` -- the DB trigger that has
    protected NFL and NCAAF since 09-26, and which 20261206a extends to the
    other four sports -- is deliberately looser: it freezes SIDE, MARKET and
    TEAM and lets the NUMBER track the market, because a stale line
    published as a pick is its own defect and the 10-31 note counts 799
    refusals that were pure line refreshes.

    Two rules on one column is the exact pattern this whole day was about, so
    the stricter local one yields to the established one
    ([[feedback_a_convention_with_correct_readers]]). The trigger is the
    enforcement point; this function exists so the resolver reaches the SAME
    verdict the database will, rather than attempting a write it knows will
    be refused -- or, worse, skipping a legitimate line refresh.

    Team comparison strips the LAST space-separated token, matching the
    trigger's `regexp_replace(lbl, '\\s+\\S+$', '')`: college names contain
    spaces, so comparing the first token would read "Penn State" and
    "Penn Quakers" as the same team.
    """
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    if not a or not b:
        return False

    def _team(lbl):
        s = str(lbl or '').strip()
        parts = s.rsplit(' ', 1)
        return (parts[0] if len(parts) == 2 else s).strip().upper()

    return (str(a.get('side') or '').upper()
            == str(b.get('side') or '').upper()
            and str(a.get('type') or '').lower()
            == str(b.get('type') or '').lower()
            and _team(a.get('label')) == _team(b.get('label')))


def run(game_date: Optional[date] = None, dry_run: bool = False) -> int:
    if game_date is None:
        # 2026-11-03: ET, not UTC. datetime.now(timezone.utc).date() rolls at
        # 19:00 ET (20:00 in summer), so every run after the evening tip-off
        # window silently worked TOMORROW's slate and never touched today's.
        # Measured at 20:46 ET on 11-03: the panel reported '2026-11-04' and
        # scored the 10 games on the 4th while the 19 games of the 3rd kept
        # whatever they already had. With GitHub Actions running 7-10h late
        # (project_card_builds_before_every_other_sport_1102) the 20:00 UTC
        # cron lands past 00:00 UTC routinely, so this is not a rare edge.
        # sweat_dates exists for exactly this and its docstring already names
        # three NFL instances of the same bug.
        from sweat_dates import et_today
        game_date = date.fromisoformat(et_today())
    print(f'=== ncaab_resolve_primary_play · {game_date.isoformat()} ===')

    games = _load_games(game_date)
    print(f'  games: {len(games)}')
    if not games:
        print('  ° no games — resolver no-op'); return 0

    jerry = _load_jerry(game_date)
    print(f'  jerry picks: {len(jerry)}')

    published = {} if FORCE_OVER_PUBLISHED else _published_games(game_date)
    if published:
        print(f'  published receipts on this date: {len(published)} '
              f'game(s) — their picks are frozen')

    n_ok = 0; tier_counts = {}
    n_pub_same = 0
    n_started = 0
    n_published = 0
    n_conv = 0
    for g in games:
        # A started game's pick is a record of what we published, not a
        # candidate for re-scoring. See _has_started.
        if _has_started(g):
            n_started += 1
            continue
        # Nor is a pick we have ALREADY PUBLISHED a receipt for, even
        # though its game has not started. See _published_games.
        _pub = published.get(str(g.get('game_id') or ''))
        result = resolve(g, g.get('mc_probabilities'), g.get('panel_prediction'),
                          jerry.get(g.get('game_id')))
        # ═══ 2026-11-03 · ENSEMBLE MERGE, NOT REPLACE ═══════════════════
        # Andy: "we need to have a baseline for ncaab models and overall
        # engine (decision makers) ... I need a product."
        #
        # ensemble_scorer has supported NCAAB all along (MARKETS_BY_SPORT
        # lists ml/rl/total) -- this file simply never called it, so NCAAB
        # was the one sport whose picks came from a bespoke lens resolver
        # with NO conviction key and NO per-signal attribution, which is
        # why 0 of 128 NCAAB jerry_reads carry a conviction.
        #
        # MERGED, deliberately. project_lr_v1_override_erases_attribution_
        # 1027 measured a second engine rewriting primary_play on 457 picks
        # and destroying _ensemble_sources, and losing on the side flips it
        # made. So the ensemble's pick is taken for the fields it is better
        # at -- tier, conviction, per-signal attribution -- while this
        # resolver's lens agreement is preserved under `_lens_meta`, and if
        # the ensemble has no opinion the bespoke result stands untouched.
        #
        # NCAAB is capped at STRONG in MAX_TIER_BY_SPORT: of its 65 signals
        # exactly 2 are PROVISIONAL, and a 2-signal library must not be able
        # to make a 2-unit PRIME claim.
        try:
            from ensemble_scorer import score_game as _ens
            _dec = _ens('NCAAB', g)
            if _dec is not None:
                _top = _dec.top()
                # ══ 2026-11-06 · THE ENSEMBLE HAD NO JUICE CAP ═══════
                # The bespoke selection above refuses an ML past
                # ML_JUICE_MAX and falls through to totals, which is why
                # only ONE 'ml suppressed' line printed on the 11-07
                # board. But the merge below then overwrote primary_play
                # with the ensemble's pick and never re-checked the
                # price, so six games published an ML the bespoke path
                # had already rejected:
                #
                #   Utah St. ML -20000 · New Mexico ML -10000
                #   Dayton ML -8000 · Saint Joseph's ML -4000
                #   Davidson ML -780 · St. Bonaventure ML -350
                #
                # all carrying _engine='ensemble_v2'. Andy saw these in
                # the app. Tonight's ml COVERAGE ceiling keeps them off
                # the CARD, but the game READ is the surface a user
                # opens and it showed them anyway.
                #
                # This is the second gate the same merge was missing,
                # after NCAAB_ML_TIER_CAP earlier today. A gate written
                # for one writer is not enforced
                # (feedback_fix_every_writer_to_the_table).
                #
                # Refusing the OVERRIDE, not inventing a new pick: the
                # bespoke result already fell through to a total, so
                # declining the ensemble's ML leaves that standing,
                # which is what the bespoke juice cap intended.
                # Recompute the price HERE from the ctx row. ml_blocked
                # and _ml_price are locals of resolve(), not of this
                # loop -- referencing them raised NameError, which the
                # `except Exception` below SWALLOWED, silently turning
                # the ensemble off for every game
                # (feedback_swallowed_nameerror_is_a_false_condition).
                if (_top is not None and _top.pick is not None
                        and str(_top.market or '').lower() == 'ml'):
                    _eside = str(_top.side or '').upper()
                    _ep = None
                    if _eside in ('HOME', 'AWAY'):
                        for _c in (('close_home_ml', 'home_ml_close')
                                   if _eside == 'HOME' else
                                   ('close_away_ml', 'away_ml_close')):
                            _v = g.get(_c)
                            if _v is None:
                                continue
                            try:
                                _ep = float(_v)
                            except (TypeError, ValueError):
                                _ep = None
                            if _ep is not None:
                                break
                    # Unknown price does NOT block, same rule as the
                    # bespoke cap above.
                    # ══ 2026-12-07 · AND THE DOG BAR MUST BE HERE TOO ══
                    # This merge needed the favourite juice cap added
                    # separately once already, because "a gate written for
                    # one writer is not enforced" -- the comment above says
                    # so in as many words. The dog bar is the same gate at
                    # the other end, so it goes in both places in the same
                    # change rather than waiting to be rediscovered from a
                    # board Andy is looking at.
                    if _ep is not None and _ep > ML_DOG_MIN:
                        print(f'    ensemble ML refused: '
                              f'{_top.display_label!r} at {_ep:+g} is an '
                              f'UNDERDOG moneyline (NCAAB dog ML 13-49, '
                              f'-54.97%, n$=62) — keeping the bespoke pick')
                        # The refusal IS this line. Printing without it is a
                        # gate that logs and does not act, which is the
                        # defect class this whole session has been chasing
                        # ([[feedback_the_guard_was_never_asked]]).
                        _top = None
                    elif _ep is not None and _ep < ML_JUICE_MAX:
                        print(f'    ensemble ML refused: '
                              f'{_top.display_label!r} at {_ep:g} is past '
                              f'the {ML_JUICE_MAX:g} juice cap — keeping '
                              f'the bespoke pick')
                        _top = None
                    elif _ep is None:
                        # ══ 2026-12-08 · AND THE UNQUOTED CASE TOO ══
                        # Both branches above need `_ep is not None`, so a
                        # favourite with NO posted moneyline fell through
                        # every one of them and published. The bespoke cap
                        # has guarded this since 11-18; this merge never
                        # did -- the third time in this file that "a gate
                        # written for one writer is not enforced" has had
                        # to be fixed at a second site
                        # ([[feedback_fix_every_writer_to_the_table]]).
                        #
                        # It is not a hypothetical: on the 12-08 board
                        # Connecticut (-43.5) and Texas (-38.5) both
                        # published an ML carrying NO price at any book,
                        # each one directly after this resolver had
                        # already printed `ml suppressed: HOME favourite
                        # laying 43.5 has NO posted moneyline`. The gate
                        # logged and did not act.
                        #
                        # Measured on n=2,780 NCAAB games holding both a
                        # spread and a favourite ML: 100.0% of favourites
                        # past 7.5 points are priced beyond -300 and 0.0%
                        # under 6 are, so past UNKNOWN_PRICE_FAV_SPREAD an
                        # absent price means unwritable, not unfetched.
                        _spr = g.get('close_spread')
                        if _spr is None:
                            _spr = g.get('open_spread')
                        try:
                            _spr = float(_spr) if _spr is not None else None
                        except (TypeError, ValueError):
                            _spr = None
                        if _spr is not None and _eside in ('HOME', 'AWAY'):
                            # close_spread is a HOME HANDICAP: negative
                            # means the home team is the favourite.
                            _hf = _spr < 0
                            _fav = ((_eside == 'HOME' and _hf)
                                    or (_eside == 'AWAY' and not _hf))
                            if _fav and abs(_spr) > UNKNOWN_PRICE_FAV_SPREAD:
                                print(f'    ensemble ML refused: '
                                      f'{_top.display_label!r} is a '
                                      f'favourite laying {abs(_spr):g} with '
                                      f'NO posted moneyline — past '
                                      f'{UNKNOWN_PRICE_FAV_SPREAD:g} that is '
                                      f'unwritable, not unfetched '
                                      f'(100% of such favourites price '
                                      f'beyond {ML_JUICE_MAX:g}, n=2,780) '
                                      f'— keeping the bespoke pick')
                                _top = None
                if _top is not None and _top.pick is not None:
                    _prev = result.get('primary_play') or {}
                    # ══ 2026-11-06 · PROSE CANNOT CROSS total <-> side ══
                    # `sub` used to read:
                    #     getattr(_top,'display_prose',None) or _prev.get('sub')
                    # so when the ensemble had no prose of its own it
                    # inherited the PRE-ENSEMBLE pick's prose -- including
                    # when the ensemble had moved to a different market.
                    # Measured over 11-05..11-07, 104 rows: 37 market
                    # changes, of which 23 stay inside the side family
                    # (ml <-> rl on the SAME team, e.g. 'Merrimack ML' ->
                    # 'Merrimack -9.5') where the prose is still true, and
                    # **14 CROSS total <-> side**, where it cannot be:
                    #
                    #   Under 155.5 -> Wisconsin ML
                    #     sub: '2/3 total lens lean, 12.6pt edge'
                    #   Under 156.5 -> Kansas ML
                    #     sub: '2/3 total lens lean, 11.9pt edge'
                    #
                    # 11 of the 14 are on the 11-06 board. That is total
                    # reasoning printed under a team badge -- the exact
                    # badge-vs-prose contradiction that
                    # defer_call_to_ensemble's own docstring calls 'Kills
                    # trust'. An OVER/UNDER argument cannot describe a
                    # moneyline and vice versa, so the inheritance is
                    # refused across that boundary and the downstream
                    # falls back to the label alone, which is honest.
                    # Within the side family it is kept, because there the
                    # team and the direction have not changed.
                    def _fam(t):
                        return 'total' if str(t or '') == 'total' else 'side'
                    _inherit_sub = (_prev.get('sub')
                                    if _fam(_prev.get('type')) == _fam(_top.market)
                                    else None)
                    result['primary_play'] = {
                        'type': _top.market,
                        'tier': _top.tier,
                        'label': _top.display_label,
                        'side': _top.side,
                        'line': _top.line,
                        'conviction': _top.conviction,
                        'score': round(_top.score, 2),
                        'sub': getattr(_top, 'display_prose', None) or _inherit_sub,
                        '_engine': 'ensemble_v2',
                        '_ensemble_sources': [
                            {'signal_key': c.signal_key,
                             'class': c.signal_class,
                             'side': c.side,
                             'weight': round(c.weight, 3),
                             'n': c.n,
                             'contribution': round(c.contribution, 3)}
                            for c in (_top.contributions or [])[:8]
                        ],
                        # nothing the lens resolver knew is thrown away
                        '_lens_meta': result.get('lens_meta'),
                        '_pre_ensemble': {k: _prev.get(k)
                                          for k in ('type', 'tier', 'label',
                                                    'side', 'line')},
                    }
                    result['sweat_tier'] = _top.tier
        except ImportError:
            pass          # ensemble absent — bespoke result stands
        except Exception as _e:                              # noqa: BLE001
            # Never let the ensemble take down the resolver that works.
            print(f'  ⚠ ensemble unavailable for {g.get("game_id")}: '
                  f'{type(_e).__name__}: {_e}')

        # ══ 2026-11-05 · A PICK ON A GAME THE BOOKS DO NOT CARRY ═══════
        # Extending audit_published_lines.py to totals showed 20 of 60 NCAAB
        # picks published with NO line, labelled "Michigan St. ATS",
        # "Navy ATS", "Texas ATS". They are not repairable: measured across
        # every capture on 2026-11-05, those ten games had ZERO spread
        # quotes, ZERO total quotes and ZERO moneyline quotes. The Odds API
        # simply does not carry Toledo @ Michigan St. or Gardner Webb @
        # Texas, so the engine formed an opinion on a game with no market and
        # published it as the call.
        #
        # An eleventh was worse: `Georgia St Panthers ML` DID cut a receipt
        # (id 5174984), priceless, on a game with no moneyline -- because
        # receipt_invariants only WARNs on a priceless game_read
        # (`game_read` is deliberately not in PLAY_SURFACES), so the record
        # layer let it through.
        #
        # The gate is per MARKET, not per game: a game can be quoted for a
        # total and not a spread, and refusing the whole game would throw
        # away an actionable total. See posted_market_gate for the reasoning
        # and for why it fails open on an unmapped sport.
        try:
            from posted_market_gate import pick_is_actionable as _actionable
            _ok, _why = _actionable(result.get('primary_play') or {}, g,
                                    sport='NCAAB')
            if not _ok:
                _pp = dict(result.get('primary_play') or {})
                _pp['_unactionable'] = _why
                # ══ 2026-11-13 · THIS WAS A FROZEN LITERAL ══════════════
                # Every pick this gate has ever withdrawn carries
                # `_unactionable_at: '2026-11-05'`, the day the gate
                # shipped -- 77 rows, 5 of them on the 11-12 board. A
                # stamp that says WHEN and never changes answers no
                # question it was added to answer: it cannot tell a pick
                # withdrawn tonight from one withdrawn a week ago, so
                # neither a staleness check nor a repair can be keyed on
                # it. consistency_watchdog only tests the key's PRESENCE,
                # so dating it truthfully changes no gate.
                from sweat_dates import et_today as _et
                _pp['_unactionable_at'] = _et()
                # Demoted to COVERAGE, an EXISTING non-publishable tier, not
                # to a new word. The last time this file's neighbours
                # invented one ("solid", conviction 60-69) the publish-lock
                # trigger wrote it into primary_play.tier and the EV gate's
                # PRIME/STRONG/LEAN whitelist exempted it, and both rows that
                # ever held it were negative-edge POTDs
                # ([[feedback_a_display_label_became_a_gating_tier]]).
                _pp['tier'] = 'COVERAGE'
                result['primary_play'] = _pp
                result['sweat_tier'] = 'COVERAGE'
                print(f'  ⛔ {g.get("away_team")} @ {g.get("home_team")}: '
                      f'{str(_pp.get("label"))[:34]!r} — {_why}')
        except ImportError:
            pass          # gate absent — publish as before rather than block

        # == 2026-12-02 . A RATING NOBODY HAS ENOUGH GAMES TO FORM =======
        # See league_maturity() for the measurement. Side markets only.
        try:
            _mat = league_maturity(game_date)
            _pp0 = result.get('primary_play') or {}
            _ptype = str(_pp0.get('type') or '').lower()
            if (_mat is not None and _mat < LEAGUE_MATURITY_MIN
                    and _ptype in ('ml', 'rl', 'spread')):
                _pp = dict(_pp0)
                _pp['_ratings_unformed'] = {
                    'league_median_games_played': _mat,
                    'threshold': LEAGUE_MATURITY_MIN,
                    'measured_bias': -13.405,
                    'measured_n': 175,
                    'reason': (
                        f'Ratings unformed: the league has played a median '
                        f'of {_mat:.0f} games, under the {LEAGUE_MATURITY_MIN} '
                        f'this projection needs. Our number runs 13.4 points '
                        f'light on the favourite in this window (n=175, '
                        f't=-12.7) and 19.4 points light on mismatches of '
                        f'20+ adj_em (n=90), so a side derived from it is '
                        f'not publishable.'),
                }
                # COVERAGE, an EXISTING non-publishable tier -- not a new
                # word. The last time this file's neighbours invented one it
                # slipped the EV gate's whitelist
                # (feedback_a_display_label_became_a_gating_tier).
                _pp['tier'] = 'COVERAGE'
                result['primary_play'] = _pp
                result['sweat_tier'] = 'COVERAGE'
                print(f'  COLD LEAGUE {g.get("away_team")} @ '
                      f'{g.get("home_team")}: '
                      f'{str(_pp.get("label"))[:34]!r} withdrawn - '
                      f'league median {_mat:.0f} games')
        except Exception as _e:                                  # noqa: BLE001
            print(f'  WARNING cold-league gate skipped: '
                  f'{type(_e).__name__}: {_e}')


        # ══ 2026-11-13 · CALIBRATED CONVICTION, WRITTEN ALONGSIDE ════════
        # ANDY: "rebuild conviction model." ncaab_conviction holds the
        # rebuild and its walk-forward measurement; this stamps its output
        # onto the pick under `_cal_*` keys and does NOT touch
        # primary_play.conviction.
        #
        # WHY NOT OVERWRITE IT. The rebuilt number is a calibrated
        # PROBABILITY (50-97, p75 = 65), and five live gates encode the old
        # 50-54 weight-sum meaning:
        #
        #   jerry_anchor_potd._conviction_tier   conv >= 80 -> "prime"
        #   generate_sweat_card CARD_UNPROVEN_GATE['NCAAB'] min_conviction 51
        #   conviction_scale.ANCHORS['NCAAB']    (51, 52, 54, 62)
        #   steam_room_ladder                    "NBA/NHL/NCAAB cap at 55
        #                                         and could never reach STRONG"
        #   the app's "{conviction}% confidence" subtitle
        #
        # A de-vigged -800 favourite is a true 89, and _conviction_tier
        # would read that as PRIME and hand it to the POTD publish lock --
        # a display number becoming a gating tier, which has already cost
        # two negative-edge POTDs ([[feedback_a_display_label_became_a_
        # gating_tier]]) and 58 live cards ([[feedback_falsy_zero_invented_
        # a_tier_and_a_confidence]]). Replayed over 11-07..11-12 the
        # re-pinned gates are strictly stricter -- POTD 50 -> 36 eligible,
        # card 50 -> 22 legs -- but that is a five-surface semantic
        # migration and it is Andy's call, not a side effect of this stamp.
        # audit_ncaab_conviction_shadow.py reports the delta nightly
        # ([[feedback_suppression_gate_needs_shadow]]).
        try:
            import ncaab_conviction as _nc
            _pp = result.get('primary_play')
            if _pp:
                _mk = str(_pp.get('type') or '').lower()
                _side = _pp.get('side')
                _od = _opp = None
                if _mk == 'ml' and str(_side or '').upper() in ('HOME', 'AWAY'):
                    _hm = (g.get('close_home_ml') if g.get('close_home_ml')
                           is not None else g.get('home_ml_close'))
                    _aw = (g.get('close_away_ml') if g.get('close_away_ml')
                           is not None else g.get('away_ml_close'))
                    _od, _opp = ((_hm, _aw) if str(_side).upper() == 'HOME'
                                 else (_aw, _hm))
                elif _mk in ('rl', 'spread', 'total'):
                    # A posted NCAAB spread/total is quoted both ways near
                    # -110. Using the real two-way price when we have it
                    # would be better; we do not store it per side yet, so
                    # this is flagged in _cal_source rather than hidden.
                    _od = _opp = -110
                _res = _nc.p_win(g, _mk, _side, line=_pp.get('line'),
                                 odds=_od, opp_odds=_opp)
                _pp['_cal_conviction'] = _nc.conviction(_res['p'])
                _pp['_cal_p_win'] = (round(_res['p'], 4)
                                     if _res['p'] is not None else None)
                _pp['_cal_p_model'] = (round(_res['p_model'], 4)
                                       if _res['p_model'] is not None else None)
                _pp['_cal_p_market'] = (round(_res['p_market'], 4)
                                        if _res['p_market'] is not None else None)
                # raw_delta is UNVALIDATED and recorded for the weekly refit;
                # credited_edge is what a gate may read, and is 0.0 until a
                # market earns weight.
                _pp['_cal_raw_delta_pp'] = _res['raw_delta_pp']
                _pp['_cal_credited_edge_pp'] = _nc.credited_edge_pp(_res)
                _pp['_cal_source'] = _res['source']
                _pp['_cal_model'] = 'ncaab_conviction/2026-11-13'

                # ══ 2026-11-13 · ADOPTED. Andy: "adopt." ═══════════════
                # conviction IS the calibrated probability from here.
                # That is what the field was always defined to be --
                # model_edge.edge_pp is `conviction - implied*100` -- and
                # the 50-54 band was a fake probability that printed a
                # -20pp edge on every chalk play and capped the whole
                # sport to COVERAGE for the wrong reason.
                #
                # The pick's TIER is not touched: it comes from lens
                # agreement (`_top.tier`), which is the separation
                # question. Two numbers, two questions -- exactly the
                # split conviction_scale.py:175 already describes.
                #
                # UNPRICED -> conviction is REMOVED, not defaulted. There
                # is no honest probability without a price, and every
                # consumer fails closed on a missing one: the card gate
                # refuses a non-numeric conviction, edge_pp returns None
                # (so no tier cap is claimed either way), and the app
                # renders "conviction not scored" rather than inventing a
                # number ([[feedback_falsy_zero_invented_a_tier_and_a_
                # confidence]] -- the `|| 55` that shipped a LEAN at "55%
                # confidence" onto 58 live cards).
                _cal = _pp.get('_cal_conviction')
                _pp['_conviction_prev'] = _pp.get('conviction')
                if _cal is not None:
                    _pp['conviction'] = _cal
                else:
                    _pp.pop('conviction', None)
                _pp['_conviction_basis'] = 'calibrated_probability'
                _pp['_conviction_model'] = 'ncaab_conviction/2026-11-13'
        except ImportError:
            pass          # module absent — pick unchanged
        except Exception as _ce:                             # noqa: BLE001
            # Never let a stamp take down the resolver. Printed, not
            # swallowed silently ([[feedback_swallowed_nameerror_is_a_
            # false_condition]]).
            print(f'  ⚠ calibrated conviction failed for {g.get("game_id")}: '
                  f'{type(_ce).__name__}: {_ce}')

        # == 2026-12-06 . A PUBLISHED PICK IS THE SAME BET OR IT IS NOT ==
        # Same verdict the DB trigger reaches, so the resolver never attempts
        # a write the database will refuse and never skips a legitimate line
        # refresh. See _same_bet and supabase/migrations/20261206a.
        if _pub:
            _new_pp = result.get('primary_play') or {}
            _pub_pp = {'side': _pub[0].get('side'),
                       'type': _pub[0].get('market'),
                       'label': _pub[0].get('label')}
            if _same_bet(_new_pp, _pub_pp):
                n_pub_same += 1
            else:
                n_published += 1
                print(f'  = {g.get("away_team")} @ {g.get("home_team")}: '
                      f'{str(_new_pp.get("label") or "no play")!r} refused, '
                      f'already published as '
                      f'{", ".join(sorted(set(str(p["label"]) for p in _pub)))}'
                      f' on '
                      f'{", ".join(sorted(set(str(p["surface"]) for p in _pub)))}')
                # The PICK is frozen. The SCORE is not -- see
                # _conviction_for_pp. Only ever ADDS a conviction to a blob
                # that has none; it never overwrites one, and never touches
                # side, type, line or label.
                _live = g.get('primary_play')
                if (isinstance(_live, dict) and _live.get('side')
                        and _live.get('conviction') is None):
                    _lc = _conviction_for_pp(g, _live)
                    if _lc is not None:
                        _upd = dict(_live)
                        _upd['conviction'] = _lc
                        _upd['_conviction_basis'] = 'calibrated_probability'
                        _upd['_conviction_model'] = 'ncaab_conviction/2026-11-13'
                        _upd['_conviction_on'] = 'published_pick_frozen'
                        if dry_run:
                            n_conv += 1
                            print(f'      [DRY] would score the frozen pick '
                                  f'{str(_live.get("label") or _live.get("type"))!r} '
                                  f'at conviction {_lc} (was unscored)')
                        elif _patch_primary_play(g['game_id'], _upd):
                            n_conv += 1
                            print(f'      scored the frozen pick at '
                                  f'conviction {_lc} (was unscored)')
                continue

        tier_counts[result['sweat_tier']] = tier_counts.get(result['sweat_tier'], 0) + 1

        if dry_run:
            pp = result.get('primary_play')
            print(f'  [DRY] {g.get("away_team")} @ {g.get("home_team")}: '
                  f'{result["sweat_tier"]} {result["sweat_score"]} | '
                  f'{pp["label"] if pp else "no play"} '
                  f'| lenses side={result["lens_meta"]["majority_count_side"]}/4 '
                  f'total={result["lens_meta"]["majority_count_total"]}/3')
            n_ok += 1
        else:
            if _write(g['game_id'], result):
                n_ok += 1

    if n_started:
        print(f'  · {n_started} game(s) already tipped — pick left as published')
    if n_published:
        print(f'  · {n_published} game(s) would have changed a PUBLISHED pick\'s '
              f'side, market or team — refused, left as published')
    if n_pub_same:
        print(f'  · {n_pub_same} game(s) are published and still the SAME bet — '
              f'line allowed to track the market')
    if n_conv:
        print(f'  · {n_conv} frozen pick(s) given the conviction they were '
              f'missing — pick itself untouched')
    print(f'  ✓ {n_ok} rows resolved; tier breakdown: {tier_counts}')
    return n_ok


# ══ 2026-11-17 · ONE CLOCK-DERIVED DATE COULD NOT COVER THIS CRON ═══════
# The 11-03 note in run() is right that UTC was wrong, and switching to ET
# was right. But a SINGLE date from ANY clock is still wrong here, because
# the resolver and the context builder do not work the same date:
#
#   ncaab_game_context.py builds the UPCOMING board (it follows the odds
#   feed forward), while run() resolved exactly et_today().
#
# The `23 20 * * *` card_only cron is set for 4pm ET but GitHub ran it at
# 03:01 UTC on 11-17 = 10:01pm ET on the 16th. At that hour et_today() is
# STILL 11-16, whose 23 games had all tipped, so the started-game guard
# refused every one: "23 game(s) already tipped - pick left as published /
# 0 rows resolved", exit 0, nothing written, and the step is
# `continue-on-error: true` so nothing recorded it either.
#
# Meanwhile the 11-17 board had been written by ncaab_game_context.py and
# kept its PRELIMINARY primary_play -- the cap/floor shape with no
# `conviction`, no `score` and no `_engine`. sync_jerry_reads_from_ctx
# then wrote `conviction: None` for all of it (its line 409 reads
# pp['conviction']), and conviction is the input every gate uses.
#
# Measured cost: resolver stamp coverage decayed from 100% of ctx rows on
# 11-04..11-06 to 0 of 43 on 11-17, and NULL conviction on NCAAB reads
# that make a call went 1 of 37 on 11-07 to 32 of 32 on 11-17 -- the
# biggest board in the book, 53 games, invisible to the POTD threshold,
# the Sweat Card and The Sharp. NCAAB was the only sport with a single
# NULL conviction; every other sport was at zero.
#
# So: do not ask a clock which slate to resolve. Resolve the whole
# forward window the context builder may have written. This is safe
# BECAUSE of the started-game guard -- a tipped game is refused, so a
# wider window can only ever reach games that have not started
# (feedback_a_window_from_runner_clock_is_a_day_ahead,
#  feedback_validate_a_gate_at_the_hour_it_runs).
DEFAULT_DAYS_AHEAD = 1


def shadow() -> int:
    """Score every graded game BOTH ways and report what the removal did.

    This exists because removing the agreement boosts drops the reachable
    maximum from 103 to 70, so the old floors would have made PRIME
    impossible. Rather than invent replacement floors, this picks the
    cutoffs that PRESERVE EACH TIER'S POPULATION on real rows -- same
    selectivity, different ranking -- then grades the old and new PRIME
    buckets against actual results so the change is not taken on faith
    ([[feedback_measure_the_rule_you_are_coding]]).
    """
    import ncaab_resolve_primary_play as SELF

    def page(t, cols):
        out, off = [], 0
        while True:
            r = requests.get(f'{SB}/rest/v1/{t}', headers=H_READ,
                             timeout=180,
                             params={'select': cols, 'limit': 1000,
                                     'offset': off})
            if r.status_code != 200:
                print('!', t, r.status_code, r.text[:160])
                return out
            b = r.json() or []
            out += b
            off += len(b)
            if len(b) < 1000:
                break
        return out

    ctx = page('ncaab_game_context', '*')
    res = page('ncaab_game_results',
               'game_date,home_team,away_team,home_score,away_score')

    def key(x):
        return (str(x.get('game_date'))[:10], str(x.get('home_team')),
                str(x.get('away_team')))

    rmap = {key(x): x for x in res if x.get('home_score') is not None}
    rows = [c for c in ctx if key(c) in rmap]
    print(f'graded context rows: {len(rows)}')

    was = SELF.AGREEMENT_PROMOTES
    scored = []
    for flag in (True, False):
        SELF.AGREEMENT_PROMOTES = flag
        for i, c in enumerate(rows):
            r = SELF.resolve(c, c.get('mc_probabilities'),
                             c.get('panel_prediction'), None)
            if flag:
                scored.append({'ctx': c, 'old': r})
            else:
                scored[i]['new'] = r
    SELF.AGREEMENT_PROMOTES = was

    old_s = sorted(x['old']['sweat_score'] for x in scored)
    new_s = sorted(x['new']['sweat_score'] for x in scored)
    n = len(scored)
    print(f'\n  score range  boosted {old_s[0]}..{old_s[-1]}   '
          f'unboosted {new_s[0]}..{new_s[-1]}')

    print('\n  -- population-matched floors --')
    floors = {}
    for name, floor in (('PRIME', SELF.PRIME_FLOOR),
                        ('STRONG', SELF.STRONG_FLOOR),
                        ('LIGHT_LEAN', SELF.LIGHT_FLOOR)):
        cnt = sum(1 for s in old_s if s >= floor)
        # the unboosted score that keeps the same number of games at or
        # above it
        want = new_s[max(0, n - cnt)] if cnt else new_s[-1] + 1
        floors[name] = want
        print(f'  {name:11s} old floor {floor:3d} -> {cnt:4d} of {n} games '
              f'({100.0 * cnt / n:4.1f}%)   unboosted floor {want:3d}')
    print(f'\n  shipped constants: PRIME_FLOOR_NO_BOOST='
          f'{SELF.PRIME_FLOOR_NO_BOOST}  '
          f'STRONG_FLOOR_NO_BOOST={SELF.STRONG_FLOOR_NO_BOOST}  '
          f'LIGHT_FLOOR_NO_BOOST={SELF.LIGHT_FLOOR_NO_BOOST}')
    print(f'  measured match:    PRIME={floors["PRIME"]}  '
          f'STRONG={floors["STRONG"]}  LIGHT_LEAN={floors["LIGHT_LEAN"]}')

    # The raw-score match above is only an ESTIMATE, because demotions run
    # after the floor (low panel confidence caps PRIME at STRONG, <2 lens
    # agreement caps at LIGHT_LEAN). So sweep the real floor and re-resolve
    # -- resolve() is pure arithmetic, so measuring the outcome is cheaper
    # than reasoning about it.
    old_final = {}
    for x in scored:
        t = x['old']['sweat_tier']
        old_final[t] = old_final.get(t, 0) + 1
    target_prime = old_final.get('PRIME', 0)
    print(f'\n  -- PRIME floor sweep (boosted PRIME population = '
          f'{target_prime}) --')
    print(f'  {"floor":>6s} {"PRIME":>7s} {"STRONG":>7s} {"LIGHT":>7s} '
          f'{"PASS":>6s} {"PRIME ATS":>18s}')
    was_p = SELF.PRIME_FLOOR_NO_BOOST
    SELF.AGREEMENT_PROMOTES = False
    sweep = []
    for f in range(58, 71):
        SELF.PRIME_FLOOR_NO_BOOST = f
        d, w, l = {}, 0, 0
        for c in rows:
            r = SELF.resolve(c, c.get('mc_probabilities'),
                             c.get('panel_prediction'), None)
            d[r['sweat_tier']] = d.get(r['sweat_tier'], 0) + 1
            if r['sweat_tier'] != 'PRIME':
                continue
            pp, cs = r['primary_play'], c.get('close_spread')
            if not isinstance(pp, dict) or cs is None:
                continue
            if pp.get('side') not in ('HOME', 'AWAY'):
                continue
            rr = rmap[key(c)]
            m = (float(rr['home_score']) - float(rr['away_score'])
                 + float(cs))
            v = m if pp['side'] == 'HOME' else -m
            if abs(v) < 1e-9:
                continue
            w += 1 if v > 0 else 0
            l += 1 if v < 0 else 0
        tot = w + l
        ats = (f'{100.0 * w / tot:5.1f}%  {w}-{l} (n={tot})'
               if tot else '       no picks')
        sweep.append((f, d.get('PRIME', 0), tot))
        mark = ' <= shipped' if f == was_p else ''
        print(f'  {f:6d} {d.get("PRIME", 0):7d} {d.get("STRONG", 0):7d} '
              f'{d.get("LIGHT_LEAN", 0):7d} {d.get("PASS", 0):6d} '
              f'{ats:>18s}{mark}')
    SELF.PRIME_FLOOR_NO_BOOST = was_p
    closest = min(sweep, key=lambda t: abs(t[1] - target_prime))
    print(f'\n  closest to the boosted PRIME population: floor '
          f'{closest[0]} -> {closest[1]} PRIME games '
          f'(target {target_prime}); shipped is {was_p}')

    print('\n  -- tier distribution, boosted vs unboosted (shipped '
          'floors) --')
    for which in ('old', 'new'):
        d = {}
        for x in scored:
            d[x[which]['sweat_tier']] = d.get(x[which]['sweat_tier'], 0) + 1
        label = 'boosted  ' if which == 'old' else 'unboosted'
        print(f'  {label} {dict(sorted(d.items()))}')

    print('\n  -- does the NEW ranking pick better games? ATS at the close '
          '--')
    print(f'  {"bucket":>22s} {"n":>5s} {"cover%":>8s} {"record":>12s}')
    for which, tiers in (('old', ('PRIME',)), ('new', ('PRIME',)),
                         ('old', ('PRIME', 'STRONG')),
                         ('new', ('PRIME', 'STRONG'))):
        w = l = p_ = 0
        for x in scored:
            if x[which]['sweat_tier'] not in tiers:
                continue
            pp = x[which]['primary_play']
            c = x['ctx']
            cs = c.get('close_spread')
            if not isinstance(pp, dict) or cs is None:
                continue
            side = pp.get('side')
            if side not in ('HOME', 'AWAY'):
                continue
            r = rmap[key(c)]
            m = (float(r['home_score']) - float(r['away_score'])
                 + float(cs))
            v = m if side == 'HOME' else -m
            if abs(v) < 1e-9:
                p_ += 1
            elif v > 0:
                w += 1
            else:
                l += 1
        tot = w + l
        nm = ('boosted ' if which == 'old' else 'unboosted') + \
             ' ' + '+'.join(tiers)
        if tot == 0:
            print(f'  {nm:>22s} {0:5d} {"--":>8s} {"no picks":>12s}')
            continue
        hit = 100.0 * w / tot
        tag = '' if tot >= 30 else '  n<30'
        print(f'  {nm:>22s} {tot:5d} {hit:7.1f}% '
              f'{f"{w}-{l}-{p_}":>12s}{tag}')
    print('\n  break-even at -110 is 52.38%. These are the SAME games '
          'rescored;\n  a difference is the ranking changing, not a '
          'different slate.')
    return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--shadow', action='store_true',
                   help='score every graded game with and without the '
                        'agreement boosts and report the difference; '
                        'writes nothing')
    p.add_argument('--game-date',
                   help='YYYY-MM-DD; one date only. Omit to resolve the '
                        'ET-today..+N window.')
    p.add_argument('--days-ahead', type=int, default=DEFAULT_DAYS_AHEAD,
                   help='days past ET today to also resolve (default '
                        f'{DEFAULT_DAYS_AHEAD}); ignored with --game-date')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    if args.shadow:
        return shadow()
    if args.game_date:
        return run(date.fromisoformat(args.game_date),
                   dry_run=args.dry_run)
    from sweat_dates import et_today
    base = date.fromisoformat(et_today())
    for _i in range(max(1, args.days_ahead + 1)):
        run(base + timedelta(days=_i), dry_run=args.dry_run)
    return 0


if __name__ == '__main__':
    main()
