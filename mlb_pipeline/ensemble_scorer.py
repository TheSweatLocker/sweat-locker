"""Ensemble Scorer v2 — auto-discovered evidence-weighted decision engine.

v2 (2026-08-16): rebuilt to iterate `signal_sources` rows instead of
hardcoding signal handlers. Every signal is a plug-in row in the table.
Adding one now = INSERT row, no code change to this file.

Architecture:
  For each game:
    1. Fetch every signal_sources row for the sport (universal + sport-specific)
    2. For each source:
       a. If class is expression-based (model/pitcher/offense/etc.):
          - Evaluate condition_expr against ctx. Skip if False.
          - Evaluate side_expr → candidate label.
          - Evaluate strength_expr → [0, 1].
       b. If class is handler-based (split/scenario/external_pick):
          - Dispatch to _handler_split / _handler_scenario / _handler_external.
          - Handler fetches supplementary tables + returns list[Opinion].
    3. Weight each opinion by its historical hit_rate (from signal_registry
       or the row's inline hit_rate_pct/sample_n).
    4. Aggregate per (market, candidate) with class-balance rule.
    5. Score three separate market decisions (ml / rl / total) and a top pick.

Output: PerGameDecision with three DecisionPerMarket + top_market pointer +
full audit trail (which sources fired, each contribution, prose narration
Jerry can quote).

Sport-universal: only signal_sources rows for the target sport are loaded,
so NFL/NCAAF/UFC drop in by seeding their own rows.

CLI:
  python ensemble_scorer.py --sport MLB --date 2026-08-16
  python ensemble_scorer.py --sport MLB --date 2026-08-16 --limit 3
  python ensemble_scorer.py --sport MLB --date 2026-08-16 --game-id XYZ --verbose
"""
from __future__ import annotations
import argparse, os, sys, json, math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Callable
from datetime import date
from collections import defaultdict

import requests

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

_SB = os.environ.get('SUPABASE_URL')
_KEY = os.environ.get('SUPABASE_KEY')
_H_READ = {'apikey': _KEY, 'Authorization': f'Bearer {_KEY}'} if _KEY else {}

from signal_expr import evaluate, evaluate_bool, evaluate_str, evaluate_float, render_prose, AttrDict

# 2026-11-29 · the per-sport spread sign map. Imported at module scope and
# NOT wrapped in a try/except that falls back to a sum: a silent fallback to
# `ps + cs` is the exact bug this replaces, and it would be invisible on read
# ([[feedback_fallback_select_must_degrade_per_column]]). If this import
# fails the module fails loudly, which is correct — every spread vote in
# here depends on it.
from spread_convention import lean_home as _lean_home


# ═══════════════════════════════════════════════════════════════════════
# CONSTANTS
# ═══════════════════════════════════════════════════════════════════════

BREAKEVEN = 0.524  # -110 breakeven

# == 2026-11-16 - BREAKEVEN IS NOT 0.524 ON A MONEYLINE =====================
# Andy, after the NBA/NCAAB engine audit: change the edge basis live.
#
# edge_weight scaled every measured signal from this one flat -110 constant,
# so a moneyline signal was credited with ~6 points of edge it does not have
# and its weight came out far too high. That is the favourite-bias engine in
# one line: a signal that only identifies the better team hits 78% on the ML,
# clears 0.524 by 25 points, and earns the maximum weight -- while the same
# input is 49.2% against the spread.
#
# These are the measured per-market medians, the same numbers
# refit_signal_registry._MARKET_BE_FALLBACK uses, so the scorer and the
# registry finally agree on what "breakeven" means.
# [[feedback_flat_110_inflates_every_ml_figure]]
#
# 'fight' is deliberately absent: UFC prices were never measured for this,
# and inventing a bar is how an unmeasured number starts looking measured
# ([[feedback_comment_asserting_a_measurement]]). It falls back to BREAKEVEN.
MARKET_BREAKEVEN = {'ml': 0.5833, 'rl': 0.5238, 'total': 0.5238}


def market_breakeven(market):
    """Breakeven win rate for a market, or None when it was never measured."""
    return MARKET_BREAKEVEN.get(str(market or '').lower())

# Candidate labels by market (per-sport where markets differ)
CANDIDATES_BY_MARKET = {
    'ml':    ['HOME_ML', 'AWAY_ML'],
    'rl':    ['HOME_RL', 'AWAY_RL'],
    'total': ['OVER', 'UNDER'],
    'fight': ['FIGHTER_A_ML', 'FIGHTER_B_ML'],   # UFC / MMA
}

# Sport → which markets are scored. Team sports get ml/rl/total.
# Combat sports get fight only (props layer handles method/rounds/etc.).
MARKETS_BY_SPORT = {
    'MLB':   ['ml', 'rl', 'total'],
    'NFL':   ['ml', 'rl', 'total'],
    'NCAAF': ['ml', 'rl', 'total'],
    'NCAAB': ['ml', 'rl', 'total'],
    'NBA':   ['ml', 'rl', 'total'],
    'NHL':   ['ml', 'rl', 'total'],
    'UFC':   ['fight'],
}


# ══ 2026-09-29 · MARKETS BARRED FROM BEING THE PUBLISHED TOP PICK ══
# Module-level so there is ONE definition. score_game reads it when choosing
# top_market, and pick_lock.preserve_published reads it so a pick published
# BEFORE a market was barred does not get restored forever — which is exactly
# what happened: 8 of 67 NCAAF rows kept a total pick through a full rebuild
# because the publish lock handed the old one back every run.
#
# Football totals measured 16-32 (33.3%, n=48, z=-2.65). Barred, not unscored —
# the market decision is still computed and stored for the shadow record.
# == 2026-10-30 . NCAAB TOTALS BARRED BEFORE ITS FIRST GAME ===============
# NCAAB opens 11-03 and its season gate flips 11-01, so this is the last
# chance to look before it publishes. Forced the chain early
# (ncaab_game_context --force-offseason) and it WORKS -- 7 games, 365 teams,
# 1,528 aliases, 7/7 upserted. It produced 6 PRIME/STRONG plays, and 5 of
# the 6 were UNDERS, each projecting 6.7-9.2 points BELOW the market. Five
# identical-shaped picks is a calibration bias, not five edges.
#
# So the model was checked against history, and there is none: projected_
# total and projected_spread are 0% populated across all 11,439 rows of
# ncaab_game_results, as are every KenPom field. The projection driving
# those STRONG picks has never been graded against a single game.
#
# What CAN be measured is the market, on the 5,027 games of 2024-25 that
# carry a closing spread, a closing total AND a final score. Nothing in it
# clears the 52.38% breakeven:
#
#   HOME covers      49.74%  -2.64pp      UNDER hits  49.38%  -3.00pp
#   AWAY covers      50.26%  -2.12pp      OVER hits   50.62%  -1.76pp
#   FAVOURITE        49.03%  -3.35pp
#   UNDERDOG         50.97%  -1.41pp
#   DOG either side  51.12%  -1.26pp   (split-half 51.61% then 50.62%)
#
# And one ESTABLISHED NEGATIVE, the only cell whose CI clears on either
# side: totals posted 155-165 take the UNDER at 45.49% on n=576,
# CI[41.5,49.6] -- an upper bound BELOW breakeven, so -6.89pp is real and
# not noise. Tonight's five forced-run UNDERs posted at 154.75, 155.25,
# 155.7 and 160.5: the model's output concentrates in the worst measured
# total band in the sport.
#
# Barred, not unscored -- same discipline as the football totals above.
# total_dec is still computed and written, so the shadow record accumulates
# and this lifts on evidence. NCAAB's 65 signals also stay at weight 0,
# which apply_signal_weight_discipline did on the grounds they were
# UNMEASURED; this is the measurement, and it does not change the answer.
TOP_PICK_BARRED = {'NFL': {'total'}, 'NCAAF': {'total'}, 'NCAAB': {'total'}}

# Tier thresholds — v2 defaults, tune after backtest.
# Note: LEAN.min_score can be overridden at runtime via ensemble_health
# soft_tighten status (see _current_health_state).
#
# 2026-08-19 retune: post-calibration score distribution over 3d (8/17-8/19)
# was 0 PRIME / 3 STRONG / 29 LEAN / 0 PASS. Top score = 1.05 (TOR RL). Old
# STRONG bar 1.2 was set for pre-calibration signal environment when raw
# scores stacked higher; with calibrated weights (edge_weight scales
# contributions by historical hit_rate above breakeven), the distribution
# compressed and effectively nothing hits STRONG. Retune:
#   PRIME 2.0 → 1.5    (still rare, still requires 3+ classes + 0.5 margin)
#   STRONG 1.2 → 0.7   (14 STRONG on 3d vs 3 before — real tier hierarchy)
#   LEAN 0.5 → 0.3     (12 LEAN + 6 PASS vs 29 LEAN — filters lowest-conviction)
# Class + margin gates unchanged — those enforce breadth-of-agreement,
# threshold retune only reflects the compressed score scale post-calibration.
# == 2026-10-28 . THE PRICE-PROXY GATE ======================================
# Andy: "NBA picking favorite only is unsat ... we need to eliminate bias
# rigth now across eveythign ... NHL as well tge engine should be predictive
# in nature and be basing seleciton on all the data we have discussed".
#
# WHAT THE DECISION TRAIL ACTUALLY SHOWS, from frozen primary_play rows:
#
#   NBA  42 finished games carry chips, mean 1.19 chips per pick, and
#        nba_elo_home_ml_strong alone is 24 of the firings. TONIGHT: 11 of
#        12 picks rest on ONE chip, and that chip is nba_elo_*_ml_strong --
#        "Elo home win prob 0.69, model favors home", weight 0.08.
#   NHL  mean 1.80 chips; 3 of tonight's 4 picks have ZERO chips.
#   NFL  mean 3.72, 76 distinct signals have fired.
#   MLB  mean 6.00.
#
# And of the ENABLED game signals, the count with a measured hit rate is
# MLB 11/117, NCAAF 1/81, NFL 0/81, NBA 0/32, NHL 0/38. NBA and NHL select
# on no measured evidence at all, so the only input carrying information is
# our own model restating who is better -- which is the market favourite.
# That is the whole mechanism of the favourite lock: 86% of NBA spread picks
# and 85% of its moneylines, 93%/88% for NHL.
#
# MEASURED AGAINST THE ONE-WORD RULE (audit_side_bias_all_sports.py), the
# engine loses to "always FAV" / "always HOME" / "always DOG" on NCAAF ml
# (-7.45pp), NCAAF spread (-10.54pp, holds both halves), NFL spread
# (-46.99pp, holds both halves) and NHL spread. Only MLB ml EARNS its tilt
# (+2.79pp). A side chosen by a price proxy carries the favourite's juice
# and no information.
#
# THE GATE: if EVERY supporting chip is a price proxy, there is no read --
# so publish no pick, rather than defaulting onto the favourite. A Pass is
# not a bet. This does NOT invert anything: taking the dog instead would be
# an unvalidated flip, and audit_home_away_signal_bias.py (10-10) measured
# that forcing more road picks makes NCAAF worse, not better.
#
# CONSERVATIVE ON PURPOSE. A proxy is OUR MODEL restating who is better --
# Elo win probability, a model spread/ML, the LR shadow, the anchor, or a
# cohort defined by being the favourite. A general team-stat signal is NOT a
# proxy: an offence or defence fact is a real matchup input the market may
# not have priced. Measured impact on finished games before shipping:
# MLB 0 picks change (mean 6 chips -- the gate cannot bite the one surface
# that works), NFL 9 LEAN, NCAAF 12 LEAN, NHL 1 LEAN.
#
# Env kill switch so this is one flag to revert, not a redeploy.
# The weight an UNMEASURED signal receives. See edge_weight() for why this
# constant is the favourite-bias engine and why the default is unchanged
# until a backtest says otherwise.
# Enforce MAX_CLASS_SHARE to a true fixed point instead of one descending
# pass.
#
# == LIVE 2026-10-28, on Andy's call, all sports ==========================
# This is the only lever measured to reduce the favourite bias. It is a
# CORRECTNESS fix to a cap that already exists and is already documented --
# a single descending pass is not a fixed point, so the capped class landed
# at 0.44-0.53 against a 0.40 cap.
#
# Measured before enabling:
#   NBA   favourite share of side picks 91.7% -> 83.3%; LA Clippers -1.5
#         becomes Los Angeles Lakers ML, and inflated convictions come down
#         (PHI 67->62, DEN 70->67)
#   MLB   tonight's PRIME moneyline is byte-identical (score 1.90, conv 84).
#         The one surface that EARNS its tilt is untouched. n=1 game.
#   NHL   unchanged -- its picks have <=2 contributing classes, so a 0.40
#         cap is arithmetically impossible there (R2's 391-of-464 case)
#   NCAAF/NFL  not yet measured; report their board change on the next slate
#
# Why it matters for the bias: on Detroit's ML, external_pick alone held
# 52.4% of the score against a cap that IS feasible at 4 classes, and the
# two chips doing it were external:dimers and external:oddscrowd -- money
# flow followers, which follow favourites.
#
# REVERT is one env var: ENSEMBLE_APPLY_CAP_FIXPOINT=0
APPLY_CAP_FIXPOINT = os.environ.get('ENSEMBLE_APPLY_CAP_FIXPOINT', '1') == '1'

UNMEASURED_FLOOR = float(os.environ.get('ENSEMBLE_UNMEASURED_FLOOR', '0.20'))
UNMEASURED_FLOOR_UNKNOWN = float(
    os.environ.get('ENSEMBLE_UNMEASURED_FLOOR_UNKNOWN', '0.15'))

PROXY_ONLY_PASS = os.environ.get('ENSEMBLE_PROXY_ONLY_PASS', '1') != '0'
_PROXY_KEY_TOKENS = ('elo', 'lr_shadow', 'power_diff', 'sp_plus',
                     'projected_spread', 'projection_contradicts',
                     'ml_strong', 'anchor', 'v3_spread', 'v4_spread')


def _is_price_proxy(signal_key, signal_class) -> bool:
    """True when the chip's SIDE is our model restating the favourite."""
    k = str(signal_key or '').lower()
    c = str(signal_class or '').lower()
    if any(t in k for t in _PROXY_KEY_TOKENS):
        return True
    # a cohort whose definition IS "the favourite" cannot name a dog
    if c == 'cohort' and '_fav' in k:
        return True
    return False


TIER_THRESHOLDS = {
    'PRIME':  {'min_score': 1.5, 'min_classes': 3, 'min_margin': 0.5},
    'STRONG': {'min_score': 0.7, 'min_classes': 2, 'min_margin': 0.3},
    'LEAN':   {'min_score': 0.3, 'min_classes': 1, 'min_margin': 0.1},
}

# == 2026-10-30 . ONE ABSOLUTE BAR FOR SIX SPORTS IS A SCALE ERROR =========
# ANDY: "NBA and NHL conviction nees to be estbalished sow e cna tune as we
# go ... it cna be fucking bias thats all i am saskin."
#
# The bars above are absolute SCORE values, and the score is a sum of
# per-signal contributions -- so what a sport can reach is set by how many
# signals its library has, not by how good the pick is. Measured over
# 2026-09-15..10-30 from frozen primary_play rows (winning score):
#
#   sport   n     p50     p85     max    picks resting on ONE class
#   NBA     89   0.070   0.110   0.620   81 of 89  (91%)
#   NHL    131   0.170   0.650   1.490   77 of 131 (59%)
#   NFL    159   0.180   0.830   2.050   67 of 159 (42%)
#   NCAAF  342   0.720   1.570   3.530   59 of 342 (17%)
#
# NBA HIGHEST SCORE EVER RECORDED is 0.620 against a STRONG bar of 0.700.
# Not "rarely STRONG" -- NBA has never produced a pick that could reach it,
# and min_classes=2 independently excludes 91% of its board. NCAAF MEDIAN
# is already over the bar. That is the whole mechanism behind the empty
# surfaces: 86 of 89 NBA picks and 89 of 131 NHL picks sat at COVERAGE, and
# every card surface filters to PRIME/STRONG, so NBA and NHL could not
# contribute a single play to the Sweat Card, the Sharp, the ladder or POTD.
# Same class of mistake as feedback_a_pair_needs_same_measure_and_scale: two
# sports scores are the same MEASURE on wildly different SCALES.
#
# THE RULE BELOW IS NOT A LOOSENING. For each global bar we measured what
# percentile it occupies in the sports where it demonstrably works (NFL and
# NCAAF), then set NBA and NHL bars to that SAME percentile of their own
# distribution -- identical selectivity, their own scale:
#
#   PRIME  score 1.50 -> NFL p98 / NCAAF p82  -> target p90
#   STRONG score 0.70 -> NFL p77 / NCAAF p48  -> target p62
#   LEAN   score 0.30 -> NFL p59 / NCAAF p35  -> target p47
#
# Replayed over the same history, NFL and NCAAF come out BYTE-IDENTICAL
# (the control that this touches nothing already working); NBA goes
# 86 COVERAGE / 3 LEAN -> 43 COVERAGE / 10 LEAN / 36 bettable, NHL
# 89/24/18 -> 60 COVERAGE / 27 LEAN / 44 bettable.
#
# min_classes is lowered ONLY to the strictest count the sport can actually
# supply (>=10% of its picks). NBA reaches 2 classes on 9% of picks, so its
# bar is 1; NHL reaches 2 on 41% (comparable to NFL 58%) and keeps 2.
TIER_THRESHOLDS_BY_SPORT = {
    'NBA': {
        'PRIME':  {'min_score': 0.12, 'min_classes': 1, 'min_margin': 0.07},
        'STRONG': {'min_score': 0.08, 'min_classes': 1, 'min_margin': 0.06},
        'LEAN':   {'min_score': 0.07, 'min_classes': 1, 'min_margin': 0.04},
    },
    'NHL': {
        'PRIME':  {'min_score': 0.82, 'min_classes': 3, 'min_margin': 0.17},
        'STRONG': {'min_score': 0.23, 'min_classes': 2, 'min_margin': 0.17},
        'LEAN':   {'min_score': 0.17, 'min_classes': 1, 'min_margin': 0.10},
    },
}

# == WHY NBA AND NHL STOP AT STRONG ========================================
# A relative bar earns a sport its place on the ladder; it does not earn the
# TOP of the ladder. At the percentiles above NBA would mint 11 PRIME in 89
# picks -- proportionally more than NCAAF -- off single-class picks, and of
# the ENABLED game signals the number with a measured hit rate is NBA 0 of
# 32 and NHL 0 of 38 (project_engine_selects_on_zero_measured_signals_1028).
# PRIME is the tier subscribers stake most on; it cannot rest on signals
# that have never been measured.
#
# This costs no plays today: every card surface admits STRONG, so a capped
# pick still reaches the Sweat Card, the Sharp, the ladder and POTD.
# RE-ENTRY CONDITION, so this is tunable rather than permanent: remove a
# sport here once >=10 of its enabled game signals carry a measured hit rate
# on sample_n >= 30 in signal_registry.
# 2026-11-03 NCAAB added. Andy asked for a shippable baseline ("lets set
# something and we will evaluate and tune and weight as we go"), and NCAAB
# now carries real weights in signal_registry for the first time -- but of
# 65 signals only TWO are PROVISIONAL (both spread), 11 are ANTI_VALIDATED,
# 12 REJECTED and 40 sit at a 0.020 prior, measured on one week of
# opening-week buy games with no split-half. A library that thin must not
# be able to reach PRIME, which is a 2-unit claim.
#
# The condition for lifting this is written down: >=10 enabled NCAAB game
# signals carrying a measured hit rate on sample_n >= 30. Today it is 2.
#
# ══ 2026-11-13 · THE CONDITION AS WRITTEN IS SATISFIABLE BY WORTHLESS
#    SIGNALS, SO IT IS TIGHTENED HERE RATHER THAN MET ════════════════════
# After wiring NCAAB into refit_signal_registry, giving it the side baseline
# it never had, and splitting the registry per market_scope, the count above
# went 2 -> 13 and the condition reads MET. It is NOT being lifted, because
# counting "carries a measured hit rate" counts measurement, not evidence.
# Of those 13 on sample_n >= 30:
#
#     7  ANTI_VALIDATED   measured negative or dominated, weight 0.0
#     2  PROVISIONAL      1 VALIDATED   1 DISCOVERY   1 UNVALIDATED
#
# So PRIME -- a 2-unit claim -- would have been unlocked mostly by signals
# we measured and rejected. Worse, several of those rows (the six team_form
# signals, origin BACKFILL_2026-10-29) were measured against the venue-form
# columns whose window had no season floor until today, so their hit rates
# describe data that no longer exists and should age out rather than be
# counted ([[feedback_a_rolling_window_needs_a_season_floor]]).
#
# TIGHTENED CONDITION, and the one to use from here: >= 10 enabled NCAAB
# game signals on sample_n >= 30 whose tier is VALIDATED, DISCOVERY or
# PROVISIONAL -- i.e. positive evidence against their own side control, not
# merely a number. Today that is 4. The cap stays at STRONG, which costs no
# plays: every card surface admits STRONG.
MAX_TIER_BY_SPORT = {'NBA': 'STRONG', 'NHL': 'STRONG', 'NCAAB': 'STRONG'}

# == 2026-11-06 . A PER-MARKET CEILING, BECAUSE NCAAB ML WAS MEASURED ======
# ncaab_game_context sets NCAAB_ML_TIER_CAP = 'COVERAGE' on every moneyline
# it mints, on measured grounds (11-02, 4,981 NCAAB favourite-ML plays with a
# close price and a final score, ROI at each row's own price):
#
#     price band          n     win%   breakeven   edge pp     ROI
#     -100000..-1000    930   95.70%     95.78%     -0.08    -0.10%
#       -1000..-500     573   86.04%     87.13%     -1.10    -1.22%
#        -500..-300     769   77.89%     79.00%     -1.11    -1.41%
#        -300..-250     390   70.26%     73.40%     -3.14    -4.29%
#        -250..-200     501   69.26%     69.23%     +0.03    +0.01%
#        -200..-150     853   60.38%     63.26%     -2.88    -4.44%
#        -150..-100     959   53.49%     56.37%     -2.88    -5.08%
#
# NOT ONE BAND CLEARS BREAKEVEN, and the heavy end holds split-half by date.
#
# But ensemble_v2 overwrites primary_play AFTER that writer and never knew
# about the cap, so on the 11-06 board 12 of 25 NCAAB moneylines carried
# tier LEAN -- a publishable tier -- with `_ml_cap` null on all 25, i.e. the
# cap had never run on any of them. Every one was a heavy favourite:
# Kansas -20000, Marquette and Iowa St. -18182, Texas A&M -13333,
# Wisconsin / Iowa / Virginia / Baylor -10000, North Carolina -5833,
# Purdue -4500, Mississippi -2800, Oregon -2100. They became newly visible
# the same day because price_picks could finally join NCAAB to line_history
# (see ncaab_key), which is exactly when an unenforced cap starts costing
# money rather than sitting latent.
#
# ══ 2026-12-07 · NHL PROMOTIONS WITHHELD, AND WHY NOT INVERTED ═══════════
# Andy, on the NHL tier inversion: "if the inversion is that bad we need to
# just flip the plays when presented, 41-27 is a decent record."
#
# 41-27 was arithmetic on the full 68 legs that assumed every loss becomes a
# takeable win. Measured against the REAL price on the other side, from
# nhl_game_results close_home_ml / close_away_ml / close_puckline_*_price /
# close_total_*_price:
#
#     as we played it     27-41  n$=68  39.7%  -25.90%  2SE 23.34%  CLEARS
#     flipped, real price 29-21  n$=50  58.0%  +10.14%  2SE 28.06%  inside
#
# 17 of the 68 have no stored price on the other side, and our picks were
# median -115 with 37 favourites to 31 dogs -- so fading a -115 favourite
# returns about -105, not +115. The vig is paid in BOTH directions: 26% out,
# 10% back, and the 10% does not clear its own noise band. A losing cell is
# not an invertible cell ([[feedback_a_fade_needs_a_negative_correlation]]).
#
# What the measurement DOES support is withholding the promotion, so these
# are ceilings, not inversions:
#
#     NHL STRONG            27-41  n$=68   39.7%  -25.90%  CLEARS 2SE
#       of which HOME       14-24  n$=38   36.8%  -35.97%  CLEARS 2SE
#       of which AWAY        7-7   n$=14   50.0%   +2.73%
#     NHL all tiers HOME   156-123 n$=279  55.9%   -1.77%  <- not a home bias
#     split-half of STRONG  -32.31% then -19.49%  <- both halves negative
#     NHL rl (all tiers)    50-60  n$=110  45.5%  -12.66%
#     NHL total (all tiers) 54-78-5 n$=137 40.9%  -20.56%  CLEARS 2SE
#
# So STRONG is not a cold run and not a side bias: home picks at every other
# tier run 55.9% while STRONG's run 36.8%. The tier is selecting badly, and
# a ceiling of COVERAGE keeps the play publishable while refusing to call it
# strong. NBA is deliberately NOT capped here -- its STRONG split-half goes
# +14.55% then -16.98%, which is noise, and NBA loses uniformly (HOME
# -9.96%, AWAY -8.78%), so a tier ceiling would not be aimed at its problem.
MAX_TIER_BY_SPORT_MARKET = {
    ('NCAAB', 'ml'): 'COVERAGE',
    ('NHL', 'ml'): 'COVERAGE',
    ('NHL', 'rl'): 'COVERAGE',
    ('NHL', 'total'): 'COVERAGE',
}

#: sports whose bars are percentile-derived rather than absolute
RELATIVE_BAR_SPORTS = frozenset(TIER_THRESHOLDS_BY_SPORT)

_TIER_RANK = {'COVERAGE': 1, 'LEAN': 2, 'STRONG': 3, 'PRIME': 4}


def bars_for(sport) -> dict:
    """Tier bars for a sport -- its own if percentile-derived, else global."""
    return TIER_THRESHOLDS_BY_SPORT.get(str(sport or '').upper(),
                                        TIER_THRESHOLDS)

_HEALTH_STATE_CACHE: dict = {}


def _current_health_state(sport: str) -> dict:
    """Read latest ensemble_health row for a sport (cached per-run).

    Returns {'status_flag': str, 'lean_threshold_override': float|None,
             'suppressed': bool}. Defaults to healthy when no row present."""
    if sport in _HEALTH_STATE_CACHE:
        return _HEALTH_STATE_CACHE[sport]
    default = {'status_flag': 'healthy', 'lean_threshold_override': None, 'suppressed': False}
    if not _SB:
        _HEALTH_STATE_CACHE[sport] = default
        return default
    try:
        r = requests.get(f'{_SB}/rest/v1/ensemble_health'
                         f'?sport=eq.{sport}&order=computed_date.desc&limit=1'
                         '&select=status_flag,lean_threshold_override,cold_streak_days',
                         headers=_H_READ, timeout=5)
        rows = r.json() if r.status_code == 200 else []
        if not rows:
            _HEALTH_STATE_CACHE[sport] = default
            return default
        row = rows[0]
        state = {
            'status_flag': row.get('status_flag') or 'healthy',
            'lean_threshold_override': row.get('lean_threshold_override'),
            'suppressed': row.get('status_flag') == 'hard_suppress',
        }
        _HEALTH_STATE_CACHE[sport] = state
        return state
    except Exception:
        _HEALTH_STATE_CACHE[sport] = default
        return default

# Class-balance rule: no single class contributes more than 40% of the
# winning candidate's total score. Prevents sharp-only or model-only
# picks from earning tier without diverse evidence.
MAX_CLASS_SHARE = 0.40

# 2026-08-26 aggregate fade cap. Per-class cap alone doesn't restrain
# auto-fade stacks that split across pitcher/weather/offense classes —
# Rockies UNDER 9.0 PRIME 97 had 4 fades collectively at ~62% share,
# each below their own class 40% budget. Cap total fade contribution at
# FADE_MAX_SHARE of adjusted_total per side. See _score_market.
FADE_MAX_SHARE = 0.35

# Handler class markers
HANDLER_CLASSES = {'split', 'scenario', 'external_pick'}


# ═══════════════════════════════════════════════════════════════════════
# DATA MODEL
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class Opinion:
    """One source's opinion on one candidate."""
    signal_key: str           # unique source key
    signal_class: str         # class from signal_sources
    side: str                 # candidate label
    strength: float           # [0, 1]
    hit_rate: Optional[float] # historical hit rate as fraction (0.62 = 62%)
    sample_n: int
    tier: Optional[str]       # VALIDATED/DISCOVERY/UNVALIDATED/ANTI_VALIDATED
    display_prose: str        # reader-friendly narration
    # 2026-08-21: is_recent enables the cold-start ramp-up prior. Signals
    # created within RAMP_UP_DAYS get a competitive weight (0.50) instead
    # of the untested-signal floor (0.20) so newly-shipped analytics can
    # actually influence picks before accumulating 50+ graded observations.
    is_recent: bool = False
    # 2026-11-25: the signal's OWN measured price breakeven as a fraction,
    # off the same registry row as hit_rate. None = not measured, keep the
    # flat market bar. Read only when ENSEMBLE_PRICE_BAR is on.
    price_be: Optional[float] = None
    # 2026-11-26: a hand-set weight off the same registry row, already
    # validated and un-expired by _manual_weight_of. None = use the
    # measured weight, which is every signal until an override is set.
    manual_weight: Optional[float] = None


@dataclass
class Contribution:
    """One source's weighted contribution to a candidate's score."""
    signal_key: str
    signal_class: str
    side: str
    weight: float
    strength: float
    n: int
    contribution: float
    display_prose: str
    # 2026-08-31: passthrough of source hit_rate so downstream stake-sizing
    # logic (compute_recommended_stake in game_context.py) can gate 2u LOCK
    # promotion on "signal has ≥75% historical bucket on n≥30".
    hit_rate: Optional[float] = None
    # 2026-09-03: passthrough of registry tier for signal-quality gate
    # (West Georgia +24.5 was a LEAN pick supported only by a rule with
    # tier=UNVALIDATED, sample_n=1 — that's noise, not signal).
    tier: Optional[str] = None


@dataclass
class MarketDecision:
    """One market's decision (ml, rl, or total)."""
    market: str                # 'ml' | 'rl' | 'total'
    pick: Optional[str]        # candidate label or None (no pick)
    display_label: Optional[str]
    side: Optional[str]        # HOME/AWAY/OVER/UNDER
    line: Optional[float]
    tier: str                  # PRIME/STRONG/LEAN/PASS
    conviction: int            # 0-100
    score: float
    margin: float              # score vs runner-up
    contributions: list = field(default_factory=list)
    class_share: dict = field(default_factory=dict)  # {class_name: total_contribution}
    # 2026-08-21: Top contributions on the runner-up side within THIS market
    # (e.g., AWAY_RL signals when HOME_RL wins the RL market). Powers the
    # "losing_market_notes" chip on game detail so signals that fire on a
    # losing side still surface as context — matches the Rockies ATS_cold
    # scenario where 39.4% season cover pct fires FADE-home-spread but gets
    # outvoted by HOME_RL signals on the same market.
    runner_up_side: Optional[str] = None
    runner_up_contributions: list = field(default_factory=list)
    # 2026-10-28 R2: class-cap diagnostics for the WINNING candidate. Carries
    # n_contributing, the feasible cap for this pick, the share the live code
    # actually returns and the share a fixed-point cap would return. Recorded
    # only -- nothing reads it to make a decision yet, by design.
    cap_audit: dict = field(default_factory=dict)

    def prose_signals(self, max_shown: int = 5) -> list[str]:
        """Ordered list of reader-friendly signal quotes Jerry can use."""
        if not self.contributions: return []
        supporting = sorted(
            [c for c in self.contributions if c.side == self.pick and c.contribution > 0],
            key=lambda c: -c.contribution,
        )
        return [c.display_prose for c in supporting[:max_shown] if c.display_prose]


@dataclass
class PerGameDecision:
    """Full ensemble output for one game — three markets + top pick."""
    game_id: str
    sport: str
    home_team: str
    away_team: str
    ml: MarketDecision
    rl: MarketDecision
    total: MarketDecision
    top_market: str            # 'ml' | 'rl' | 'total'

    def top(self) -> MarketDecision:
        return getattr(self, self.top_market)


# ═══════════════════════════════════════════════════════════════════════
# CACHES (per-run) — signal_sources, signal_registry, external_source_track_record
# ═══════════════════════════════════════════════════════════════════════

_SOURCES_CACHE: Optional[list] = None
_REGISTRY_CACHE: Optional[dict] = None
_TRACK_CACHE: Optional[dict] = None

#: 2026-10-10 · B73a · the natural hit rate of each surface, measured over
#: all 11,473 graded external_picks rows:
#:     ml      3439-2708   55.9%   n=6,147
#:     total   1388-1343   50.8%   n=2,731
#:     rl      1281-1314   49.4%   n=2,595
#: An ml pick is graded on WHO WON and carries no vig, so it sits ~6pp above
#: a spread cover rate for reasons that have nothing to do with skill. Source
#: tiers are judged as a margin OVER these, not against one absolute number.
#:
#: rl and total are pinned at the -110 breakeven rather than their measured
#: value (49.4 / 50.8). Those measured figures are BELOW breakeven — B73b —
#: and crediting a source for beating a losing baseline would tier sources
#: that still lose money. ml has no vig-free breakeven to pin to, so its
#: measured baseline is used and the honest fix is ROI once price coverage
#: improves (only 46.7% of rows carry a price today — B73c).
_SURFACE_BASELINE = {'ml': 0.559, 'rl': 0.5238, 'total': 0.5238}


_PAGE = 1000


def fetch_all_rows(path: str, params: dict, page: int = _PAGE) -> list[dict]:
    """GET every row, not the first 1000.

    2026-09-24. Both scorers loaded signal_sources and signal_registry with
    a bare GET. PostgREST answers at most 1000 rows and says so only in a
    Content-Range header nobody read, so the 1195-row registry arrived as
    1000 rows and 195 calibrations were simply absent. A signal whose
    registry row is absent falls back to the no-record prior, so the
    truncation did not error or warn — it silently repriced signals:

      ncaaf_fbs_vs_fcs_early_season  63.8% n=69 VALIDATED   0.783 -> 0.150
      home_pitcher_owns_opp          46.2% n=26 ANTI        0.000 -> 0.150

    Proven signals ran at a fifth of their earned weight while a signal
    measured to be actively wrong got un-muted. 36 enabled signals were
    affected across MLB, NFL and NCAAF.

    Ordered by id so paging is stable — without ORDER BY, PostgREST may
    return overlapping or skipped rows across offsets.
    """
    out: list[dict] = []
    offset = 0
    while True:
        r = requests.get(f'{_SB}/rest/v1/{path}', headers=_H_READ,
                         params={**params, 'order': 'id.asc',
                                 'limit': page, 'offset': offset},
                         timeout=20)
        if r.status_code != 200:
            # Surface the failure instead of returning a short list that
            # reads as "this is all there is".
            print(f'  [ensemble] {path} page at offset {offset} failed '
                  f'{r.status_code}: {(r.text or "")[:120]}')
            return out
        batch = r.json()
        out.extend(batch)
        if len(batch) < page:
            return out
        offset += page


def _load_sources(sport: str) -> list[dict]:
    """Load all enabled signal_sources for a sport (+ universal '*')."""
    global _SOURCES_CACHE
    if _SOURCES_CACHE is None:
        if not _SB:
            _SOURCES_CACHE = []
            return _SOURCES_CACHE
        try:
            _SOURCES_CACHE = fetch_all_rows(
                'signal_sources', {'select': '*', 'enabled': 'eq.true'})
        except Exception:
            _SOURCES_CACHE = []
    # == 2026-10-28 . THE GAME SCORER WAS LOADING PROP SIGNALS ==
    # This filtered on sport ONLY. prop_ensemble_scorer._load_prop_sources
    # filters 'subject_scope': 'in.(prop,player_prop)'; this side had no
    # matching exclusion, so all 136 enabled prop-scoped rows were loaded
    # and evaluated against every game (MLB 71, NFL 22, NBA 19, NHL 14,
    # NCAAF 10).
    #
    # No contamination, checked rather than assumed: all 136 reference p.*
    # and `p` does not exist in the game namespace, so every one raised
    # NameError and evaluate_bool turned that into False. ZERO of them could
    # fire on a game pick.
    #
    # Two real costs even so. 136 wasted evaluations per game, and -- as of
    # the eval logger added today -- 136 '!!' lines per run saying 'this can
    # never be true on ANY row'. That is how a useful alarm becomes noise
    # nobody reads, which is the same failure the publish-invariant detector
    # had this morning. It is also what made nhl_legacy_conviction_strong
    # look like a misconfigured signal when the row is correct and the
    # LOADER was wrong.
    #
    # Excluding the known prop scopes rather than selecting == 'game': a row
    # with a NULL or new subject_scope still reaches the game scorer, which
    # is the behaviour that exists today. Measured scopes on enabled rows:
    # game 504, prop 134, player_prop 2, no NULLs.
    _PROP_SCOPES = ('prop', 'player_prop')
    return [s for s in _SOURCES_CACHE
            if s.get('sport') in (sport, '*')
            and str(s.get('subject_scope') or '') not in _PROP_SCOPES]


# 2026-08-26: max age for a signal_registry row to be considered valid.
# Prevents stale ANTI_VALIDATED verdicts from continuing to auto-fade
# signals long after the graded pattern shifted. Audit finding: weekly-only
# refit + `|| echo non-fatal` on nightly rescore meant tiers could be up to
# 7 days stale. Registry rows older than this cutoff are IGNORED — signal
# falls back to inline hit_rate_pct or the no-registry default.
MAX_REGISTRY_AGE_DAYS = 14


# ══ 2026-11-25 · THE BAR THE SIGNAL ACTUALLY HAS TO BEAT ══
# refit_signal_registry stores price_breakeven_pct: the mean breakeven of
# the closing prices a signal FIRED AT, over its own graded firings. That is
# the number a signal must beat to make money. edge_weight has always been
# handed max(side_baseline, flat market breakeven) instead -- ml 0.5833 --
# so a selector firing at -250 was judged against 58.33% when its real bar
# is 71.4%. Measured consequence: market=ml hits 62.7% against a 59.4%
# implied and returns -0.0% ([[feedback_the_bar_is_never_the_price_the_
# signal_fires_at]], [[feedback_the_engine_loses_to_the_close]]).
#
# ══ 2026-11-26 · DEFAULT ON. Andy: "change weitghts lets worok it" ══════
# This sat at DEFAULT OFF pending a shadow, so the whole price-bar
# mechanism was dormant in every sport: every weight was computed against
# max(side_baseline, FLAT per-market breakeven), and on a moneyline that
# flat figure is 58.33% -- measured on graded receipts that are
# MLB/NHL/NCAAF. A selector firing at -250 has a real bar of 71.4%.
#
# MEASURED BEFORE FLIPPING, over every signal_registry row carrying a bar
# at n>=25 (21 rows, 5 sports), both sides scored:
#
#     sport     UP   DOWN   same   mean delta
#     MLB        0      0     16       0.000
#     NHL        0      0      2       0.000
#     NCAAF      0      8      0      -0.323
#     NFL        0      6      0      -0.434
#     NCAAB      0      4      6      -0.447
#
# Every move in THAT replay was down -- and two days later that is no
# longer true, so read the table as a snapshot and not as a property.
#
# ══ 2026-11-27 · CORRECTION. THE DIRECTION IS NOT GUARANTEED ═══════════
# The line that stood here -- "this change can only remove phantom edge; it
# cannot manufacture any" -- was the argument for shipping on an offline
# replay. It was true of the 21 rows above on the night it was written. It
# is NOT a property of the mechanism, and stating it as one was exactly
# [[feedback_comment_asserting_a_measurement]]: a sentence asserting a
# measurement becomes the next reader's design constraint.
#
# WHY A WEIGHT CAN RISE. The bar is max(side_baseline, breakeven). The flat
# ml figure is 58.33%, measured on MLB/NHL/NCAAF receipts. A signal that
# fires on DOGS has a side baseline far below that and its own prices imply
# less than 58.33%, so swapping flat for its own bar LOWERS the effective
# bar and the weight goes UP. Measured on the registry as it stands today:
#
#     NHL   away_goalie_elite_gsaa  ml n= 63 hit 60.30%
#         side baseline 45.80%  flat bar 58.33%  OWN bar 54.97%
#         effective bar 58.33 -> 54.97   w 0.2522 -> 0.5305
#     NCAAB ncaab_confluence_away   ml n=145 hit 57.20%
#         side baseline 33.40%  flat bar 58.33%  OWN bar 57.05%
#         effective bar 58.33 -> 57.05   w 0.0000 -> 0.0247
#
# That rise is CORRECT -- judging a dog signal against a favourite's bar
# was the defect -- but correctness, not one-directionality, is the reason
# this ships. max() still guarantees the one-sided thing worth claiming: a
# price bar can never drop the bar BELOW the side baseline, which is pinned
# in test_partial_price_bar.py.
#
# AND TWO ROWS IN THE TABLE ABOVE NEVER REACHED A PICK. `external:dimers`
# and `external:action` are class `external_pick`, and _handler_external
# builds its own hit rate and tier off external_source_track_record -- it
# never calls _resolve_weight_row, so op.price_be is always None there. All
# 7 external signal_sources rows are on that handler; 16 registry
# `external:*` rows carry a price bar that this scorer does not read. The
# replay measured the registry, which is a superset of what the engine
# consumes.
#
# Only 21 rows carry a measured bar at all, because the bar needs 80% price
# coverage on a signal's firings. Partial-coverage bars now feed the TIER
# via refit_signal_registry.PARTIAL_BE_MIN_N, but they are deliberately not
# stored, so they do not reach this weight yet -- that needs a coverage
# column so one field cannot mean two things
# ([[feedback_a_derived_column_can_hold_two_models]]).
#
# REVERT is one env var: ENSEMBLE_PRICE_BAR=0. `shadow` still logs the
# delta without changing a pick.
_PRICE_BAR_MODE = os.environ.get('ENSEMBLE_PRICE_BAR', '1').strip().lower()
_PRICE_BE_COL_OK: Optional[bool] = None
_PRICE_BAR_SHADOW: list = []

# ══ 2026-11-26 · THE MANUAL WEIGHT OVERRIDE ═════════════════════
# Andy 2026-11-26: "hand wigthing stats absed on previous matchups is
# legit data analytics" -- after I told him hand-setting a weight does
# nothing. He was right; `recommended_weight` simply was not wired to
# anything (this file names it ONCE, in the select at _load_registry, and
# never reads the value). signal_registry.manual_weight is the lever,
# added by 20261126a and honoured here.
#
# DEFAULT ON, because with no override set it cannot change a pick: the
# branch needs weight_source='manual' AND a non-NULL manual_weight, and
# zero rows carry either until someone runs set_signal_weight.py.
# REVERT is one env var: ENSEMBLE_MANUAL_WEIGHT=0.
_MANUAL_WEIGHT_MODE = os.environ.get(
    'ENSEMBLE_MANUAL_WEIGHT', '1').strip().lower()
_MANUAL_W_COL_OK: Optional[bool] = None
# Every override that actually moved a weight this process, plus every one
# REFUSED for being ANTI_VALIDATED or expired. A lever nobody can see
# applied is the shape of [[feedback_a_lens_can_be_dark_behind_a_404]].
_MANUAL_WEIGHT_APPLIED: list = []


def _price_be_column_exists() -> bool:
    """One HEAD-shaped probe for signal_registry.price_breakeven_pct.

    Cached for the process. Returns False when the migration has not been
    applied, when the probe itself fails, and when the price bar is off --
    there is no reason to widen the select for a column nothing will read.
    """
    global _PRICE_BE_COL_OK
    if _PRICE_BE_COL_OK is not None:
        return _PRICE_BE_COL_OK
    if _PRICE_BAR_MODE in ('0', '', 'off', 'false'):
        _PRICE_BE_COL_OK = False
        return False
    _PRICE_BE_COL_OK = False
    if _SB:
        try:
            r = requests.get(f'{_SB}/rest/v1/signal_registry',
                             headers=_H_READ, timeout=15,
                             params={'select': 'price_breakeven_pct',
                                     'limit': 1})
            _PRICE_BE_COL_OK = (r.status_code == 200)
            if not _PRICE_BE_COL_OK:
                print('  [ensemble] signal_registry.price_breakeven_pct is '
                      f'absent ({r.status_code}) -- price bar INACTIVE; '
                      'apply migration 20261124b')
        except Exception as e:                                  # noqa: BLE001
            print(f'  [ensemble] price-bar probe failed '
                  f'{type(e).__name__}: {e} -- price bar INACTIVE')
    return _PRICE_BE_COL_OK


def _manual_weight_column_exists() -> bool:
    """One probe for signal_registry.manual_weight. Cached per process.

    NOT OPTIONAL, and not defensive habit. Naming an unknown column in a
    PostgREST select is a 400; fetch_all_rows answers a 400 by returning
    the rows it HAS, which is none; an empty signal_registry raises
    nothing. Every signal in all six sports would then fall to
    UNMEASURED_FLOOR and the engine would price the whole board off a
    0.20 constant, silently ([[feedback_zero_rows_is_a_wiring_error]],
    [[feedback_fallback_select_must_degrade_per_column]]).

    Returns False when 20261126a has not been applied, when the probe
    itself fails, and when the override is switched off -- there is no
    reason to widen the select for a column nothing will read.
    """
    global _MANUAL_W_COL_OK
    if _MANUAL_W_COL_OK is not None:
        return _MANUAL_W_COL_OK
    if _MANUAL_WEIGHT_MODE in ('0', '', 'off', 'false'):
        _MANUAL_W_COL_OK = False
        return False
    _MANUAL_W_COL_OK = False
    if _SB:
        try:
            r = requests.get(f'{_SB}/rest/v1/signal_registry',
                             headers=_H_READ, timeout=15,
                             params={'select': 'manual_weight,weight_source,'
                                               'weight_review_at',
                                     'limit': 1})
            _MANUAL_W_COL_OK = (r.status_code == 200)
            if not _MANUAL_W_COL_OK:
                print('  [ensemble] signal_registry.manual_weight is absent '
                      f'({r.status_code}) -- manual weight override '
                      'INACTIVE; apply migration 20261126a')
        except Exception as e:                                  # noqa: BLE001
            print(f'  [ensemble] manual-weight probe failed '
                  f'{type(e).__name__}: {e} -- override INACTIVE')
    return _MANUAL_W_COL_OK


def _load_registry() -> dict:
    """Load signal_registry keyed by (signal_name, sport) tuple.

    2026-08-21 CROSS-SPORT CONTAMINATION FIX: prior version keyed by
    signal_name alone. Many signals exist for multiple sports (e.g.
    away_ats_cold_on_road for MLB AND NHL). Last-loaded wins meant
    MLB scorer often got NHL weights.

    2026-08-26 STALENESS FILTER: drop rows whose last_computed_at is
    older than MAX_REGISTRY_AGE_DAYS. Stale rows produce stale weights.

    2026-09-24 TRUNCATION: this used a bare GET and so saw only the first
    1000 of 1195 rows. See fetch_all_rows for what that cost.

    2026-09-24 SCOPE COLLISION: the 2026-08-21 note above fixed exactly
    this bug one dimension up — keying by signal_name alone let NHL weights
    land on MLB signals. The same "last-loaded wins" remains at
    market_scope, which is part of the table's real unique key
    (signal_name, sport, market_scope). 78 name+sport pairs hold more than
    one row, e.g. long_rest_home_ats MLB is 57.0% VALIDATED on `spread` and
    48.1% UNVALIDATED on `rl` — a 0.5-vs-0.0 weight decided by row order.
    Callers here look up by name+sport only, so rather than guess a scope we
    keep the best-evidenced row (largest graded sample) and make the choice
    deterministic instead of incidental.
    """
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is not None:
        return _REGISTRY_CACHE
    from datetime import datetime, timezone, timedelta
    cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_REGISTRY_AGE_DAYS)
    dropped_stale = 0
    kept_stale_muted = 0
    collisions = 0
    out: dict = {}
    if _SB:
        # ══ 2026-11-25 · ASK FOR THE PRICE BAR ONLY IF IT EXISTS ══
        # price_breakeven_pct arrives with migration 20261124b. Naming an
        # unknown column in a PostgREST select is a 400, and fetch_all_rows
        # answers a 400 by returning the rows it has -- which is NONE. An
        # empty registry does not error: every signal falls to
        # UNMEASURED_FLOOR and the engine prices six sports off a 0.20
        # constant. So probe once and degrade per column rather than losing
        # the whole load ([[feedback_fallback_select_must_degrade_per_column]],
        # [[feedback_zero_rows_is_a_wiring_error]]).
        _sel = ('signal_name,sport,market_scope,tier,'
                'recommended_weight,hit_rate,sample_n,'
                'last_computed_at,updated_at')
        if _price_be_column_exists():
            _sel += ',price_breakeven_pct'
        if _manual_weight_column_exists():
            _sel += ',manual_weight,weight_source,weight_review_at'
        try:
            for row in fetch_all_rows('signal_registry', {'select': _sel}):
                # ══ Staleness filter ═════════════════════════════════
                # 2026-12-09 · STALENESS MAY ONLY LOWER A WEIGHT, NEVER
                # RAISE IT.
                #
                # Dropping a stale row makes it indistinguishable from a
                # signal that was NEVER measured, and an unmeasured signal
                # does not score 0 -- it scores UNMEASURED_FLOOR_UNKNOWN
                # (0.15). So the 14-day cutoff was PROMOTING every signal
                # measured to be worthless. Measured on the live table:
                #
                #   719 of 1,640 rows stale
                #     340 were PROMOTED by going stale (0.15 > earned)
                #       324 of those earned EXACTLY 0.0
                #        63 of those are ANTI_VALIDATED
                #     372 were demoted (earned > 0.15)
                #
                # edge_weight opens with `if tier == 'ANTI_VALIDATED':
                # return 0.0`, and the cutoff was walking straight around
                # it: NHL two_sided_price on goals_over is 6.6% on n=76,
                # ANTI_VALIDATED, and a missed refit handed it a positive
                # 0.15. NFL proj_unfed anytime_td is 23.3% on n=262, same
                # story -- 124 of the 340 promotions are NFL, which is why
                # NFL props have been firing on priors.
                #
                # This is the SAME SYMPTOM the fetch_all_rows docstring
                # records ("a signal measured to be actively wrong got
                # un-muted", 0.000 -> 0.150) through a second entry point.
                # That one was the 1000-row truncation and was fixed; this
                # one is the cutoff and was not. Fixing one and not the
                # other just moves it.
                #
                # THE RULE: keep a stale row when its earned weight is at
                # or below the floor a MISS would receive, so the row can
                # express its own 0.0 instead of inheriting 0.15. Drop it
                # when it earned MORE than the floor -- that is unchanged
                # from today, and whether aged-out positive evidence should
                # still carry weight is a separate call for Andy, not a
                # change to smuggle in here.
                #
                # Provably one-directional: edge_weight is monotonically
                # NON-INCREASING in `baseline` and `breakeven`, and the
                # runtime call at the scoring site passes both while the
                # check below passes neither. So earned_at_runtime <=
                # earned_here, and a row retained because earned_here <=
                # floor can never score above the floor once scored for
                # real. The filter therefore cannot raise any weight.
                ts_str = row.get('last_computed_at') or row.get('updated_at')
                if ts_str:
                    try:
                        _s = str(ts_str).replace('Z', '+00:00')
                        ts = datetime.fromisoformat(_s)
                        if ts.tzinfo is None: ts = ts.replace(tzinfo=timezone.utc)
                        if ts < cutoff:
                            _keep = False
                            try:
                                _hr = row.get('hit_rate')
                                _hrf = (float(_hr) / 100.0
                                        if _hr is not None else None)
                                _earned = edge_weight(
                                    _hrf, int(row.get('sample_n') or 0),
                                    row.get('tier'))
                                _keep = _earned <= UNMEASURED_FLOOR_UNKNOWN
                            except Exception:          # noqa: BLE001
                                # Cannot tell what it earned -> behave as
                                # before and drop it. A filter that cannot
                                # evaluate a row must not retain it.
                                _keep = False
                            if not _keep:
                                dropped_stale += 1
                                continue
                            # Retained ONLY so it can express its own
                            # non-positive weight. Flagged for audits.
                            row['_stale_retained'] = True
                            kept_stale_muted += 1
                    except (ValueError, TypeError):
                        pass
                # ══ 2026-11-13 · KEY THE SCOPE TOO, NOT JUST name+sport ══
                # The note above diagnosed this exactly and then worked
                # around it: with one key per (name, sport), a signal that
                # fires on two markets gets ONE weight, chosen by sample
                # size. Its own example is MLB long_rest_home_ats --
                # 57.0% VALIDATED on `spread`, 48.1% UNVALIDATED on `rl` --
                # so the `rl` market inherits a 0.5 weight it did not earn.
                #
                # 106 of 1054 (name, sport) pairs in the table carry more
                # than one scope, and `signal_sources.market_scope` is
                # populated, so the caller always knows which market it is
                # asking about. There is no need to guess any more.
                #
                # What forced it: NCAAB's OFF_RATING_GAP, pooled 70.91% on
                # n=275 against a 55.16% control, earns the MAXIMUM weight
                # 1.0. Split by (market, side) against each cell's own blind
                # rate and 2SE bar:
                #     ('ml','HOME')  n=125  91.20% vs 66.60%  +24.60pp  REAL
                #     ('rl','HOME')  n=101  52.48% vs 49.90%   +2.58pp  NOISE
                # It is a moneyline signal. NCAAB ml already sits under a
                # per-market ceiling, so the pooled weight would land its
                # whole claim on the one market where it has no edge
                # ([[feedback_pooled_slope_across_scales_is_fake]]).
                #
                # BOTH key shapes are stored in this one dict. The 3-tuple
                # is the exact (name, sport, scope) answer; the 2-tuple
                # keeps the previous best-evidenced-row behaviour for any
                # caller that does not know its scope, so nothing that
                # resolved before stops resolving. Tuple lengths differ, so
                # the two namespaces cannot collide.
                sport_key = row.get('sport') or '*'
                scope_key = str(row.get('market_scope') or '*').lower()
                out[(row['signal_name'], sport_key, scope_key)] = row

                key = (row['signal_name'], sport_key)
                prior = out.get(key)
                if prior is not None:
                    collisions += 1
                    # Keep whichever scope carries the larger graded sample.
                    # A row with no sample_n loses to one that has any.
                    #
                    # 2026-12-09 · FRESH OUTRANKS STALE, WHATEVER THE
                    # SAMPLE. Retaining stale rows above (so they can
                    # express their own 0.0 instead of inheriting the
                    # unmeasured floor) let a big OLD sample win this
                    # tie-break over live evidence and mute it: measured at
                    # 9 keys, e.g. MLB external:oddscrowd stale n=71 at
                    # 52.11% (w=0.000) beating fresh n=12 at 58.33%
                    # (w=0.500). A retained stale row exists ONLY to cap
                    # itself, never to outrank a row that was actually
                    # re-measured, so freshness is the first sort key and
                    # sample size only breaks ties within the same
                    # freshness. Without this, the staleness fix above
                    # would trade 340 wrong promotions for 9 wrong
                    # demotions, and a fix whose blast radius exceeds what
                    # it guards is not a fix
                    # ([[feedback_a_guards_blast_radius]]).
                    _r_fresh = 0 if row.get('_stale_retained') else 1
                    _p_fresh = 0 if prior.get('_stale_retained') else 1
                    _r_rank = (_r_fresh, int(row.get('sample_n') or 0))
                    _p_rank = (_p_fresh, int(prior.get('sample_n') or 0))
                    if _r_rank <= _p_rank:
                        continue
                out[key] = row
        except Exception:
            pass
    if dropped_stale > 0:
        print(f'  [ensemble] dropped {dropped_stale} stale registry rows (>{MAX_REGISTRY_AGE_DAYS}d)')
    if kept_stale_muted > 0:
        print(f'  [ensemble] kept {kept_stale_muted} stale rows MUTED '
              f'(earned <= {UNMEASURED_FLOOR_UNKNOWN}); dropping them would '
              f'have promoted them to the unmeasured floor')
    if collisions > 0:
        print(f'  [ensemble] {collisions} registry rows collided on '
              f'(signal_name, sport); kept the larger graded sample')
    print(f'  [ensemble] registry loaded {len(out)} signals')
    _REGISTRY_CACHE = out
    return out


def _load_track_records() -> dict:
    """Load external handicapper track records.

    2026-08-16 bug fix: the table column is `n_picks` (from
    20260731_jerry_synthesis_tables.sql) — earlier code asked for
    `n_graded` which doesn't exist, and the PostgREST 400 silently
    zeroed the whole lookup. Also normalize n from wins+losses+pushes
    so the ensemble can compute proper weights from n_dec = wins+losses.
    """
    global _TRACK_CACHE
    if _TRACK_CACHE is not None:
        return _TRACK_CACHE
    out: dict = {}
    if _SB:
        try:
            r = requests.get(f'{_SB}/rest/v1/external_source_track_record',
                             headers=_H_READ,
                             params={'select': 'source,sport,surface,window_days,hit_rate,roi,n_picks,n_wins,n_losses,n_pushes'},
                             timeout=10)
            for row in (r.json() if r.status_code == 200 else []):
                key = (row['source'], row['sport'], row['surface'])
                prio = {30: 3, 90: 2, 9999: 1}.get(row.get('window_days'), 0)
                # Normalize n_graded (wins + losses, excluding pushes) so
                # downstream weight math is consistent with hit_rate meaning.
                row['n_graded'] = int(row.get('n_wins') or 0) + int(row.get('n_losses') or 0)
                # == 2026-10-28 . PREFER A ROW THAT ACTUALLY HAS A RATE ==
                # The window priority alone picked the 30-day row whenever
                # one existed. compute_external_source_records now withholds
                # hit_rate below n_graded 30 (a handicapper shown at 0.0% on
                # two postseason picks is sample size, not a record), and the
                # 30-day window is exactly the one that goes thin first -- 69
                # of 105 seven-day rows and 34 of 121 thirty-day rows sit
                # under that floor.
                #
                # Priority alone would therefore hand this handler a NULL
                # rate from a thin 30-day row while a perfectly good 90-day
                # or lifetime row for the same source sat unused, because
                # only one row per key is kept. A usable rate outranks a
                # fresher window: NHL oddscrowd rl is 61.6% on n=159 over the
                # long window and that is the number worth weighting.
                row['_prio'] = prio
                row['_has_rate'] = row.get('hit_rate') is not None
                existing = out.get(key)
                if existing is None:
                    out[key] = row
                else:
                    better = ((row['_has_rate'], prio)
                              > (existing.get('_has_rate', False),
                                 existing.get('_prio', 0)))
                    if better:
                        out[key] = row
        except Exception:
            pass
    _TRACK_CACHE = out
    return out


def _is_recent_signal(source_row: dict) -> bool:
    """True when a signal_sources row was created within the ramp-up
    window (RAMP_UP_DAYS). Used by edge_weight to grant a competitive
    prior to freshly-shipped signals while they accumulate a graded
    track record. Robust to missing/malformed created_at."""
    from datetime import datetime, timezone, timedelta
    created_at = source_row.get('created_at')
    if not created_at: return False
    try:
        # PostgREST returns ISO 8601 with Z or +00:00; both handled here.
        s = str(created_at).replace('Z', '+00:00')
        ts = datetime.fromisoformat(s)
        if ts.tzinfo is None: ts = ts.replace(tzinfo=timezone.utc)
        cutoff = datetime.now(timezone.utc) - timedelta(days=RAMP_UP_DAYS)
        return ts >= cutoff
    except Exception:
        return False


def _resolve_weight(source_row: dict) -> tuple[Optional[float], int, Optional[str]]:
    """Get (hit_rate as fraction, n, tier) for a signal_sources row.

    Thin wrapper over _resolve_weight_row, kept at three elements because
    other modules and scratch tooling unpack exactly three.
    """
    hr, n, tier, _reg = _resolve_weight_row(source_row)
    return (hr, n, tier)


def _resolve_weight_row(
        source_row: dict
) -> tuple[Optional[float], int, Optional[str], Optional[dict]]:
    """As _resolve_weight, plus the registry row the rate came FROM.

    2026-11-25: the price bar has to come off the same row as the hit rate.
    A second lookup that re-walked the key priority independently would
    drift the moment that priority changed, and then the bar would belong
    to a different market scope than the rate it is judging
    ([[feedback_a_name_check_needs_the_right_row]]).

    Priority (in order):
      1. inline hit_rate_pct/sample_n on the row
      2. signal_registry lookup by (weight_registry_key, sport)
      3. signal_registry lookup by (signal_key, sport)
      4. None (floor weight)

    2026-08-21: sport is now part of the lookup key (was just signal_name).
    Prevents NHL/NFL registry rows from bleeding into MLB score weights.
    """
    inline_hr = source_row.get('hit_rate_pct')
    inline_n = source_row.get('sample_n')
    if inline_hr is not None:
        try: hr = float(inline_hr) / 100.0
        except (TypeError, ValueError): hr = None
        # Inline rate: no registry row, so no measured price bar either.
        return (hr, int(inline_n or 0), None, None)

    registry = _load_registry()
    sport = source_row.get('sport') or '*'
    # 2026-11-13: ask for THIS signal's own market first. A signal that fires
    # on two markets does not have one edge, and the registry already stores
    # the rows per scope -- it was only the lookup that pooled them.
    scope = str(source_row.get('market_scope') or '').lower() or None
    for lookup_key in (source_row.get('weight_registry_key'), source_row.get('signal_key')):
        if not lookup_key: continue
        if scope and scope != '*':
            reg = registry.get((lookup_key, sport, scope))
            if reg:
                hr = reg.get('hit_rate')
                if hr is not None:
                    try: hr = float(hr) / 100.0
                    except (TypeError, ValueError): hr = None
                return (hr, int(reg.get('sample_n') or 0), reg.get('tier'),
                        reg)
        # 2026-08-26: sport-specific ONLY. The `sport='*'` fallback silently
        # borrowed a different sport's weights when the sport-specific row
        # was missing (audit finding — same class of bug as the 8/21 cross-
        # sport contamination fix but on the fallback path). A missing
        # sport-specific row should mean "no registry data yet," not "use
        # some other sport's numbers."
        reg = registry.get((lookup_key, sport))
        if reg:
            hr = reg.get('hit_rate')
            if hr is not None:
                try: hr = float(hr) / 100.0
                except (TypeError, ValueError): hr = None
            return (hr, int(reg.get('sample_n') or 0), reg.get('tier'), reg)

    return (None, 0, None, None)


def _price_bar_of(reg: Optional[dict]) -> Optional[float]:
    """price_breakeven_pct off a registry row, as a FRACTION.

    The column is a PERCENT, like hit_rate and baseline_pct beside it
    ([[feedback_hit_rate_column_is_a_percent]]). None when the signal has
    no measured bar -- fewer than 80% of its firings carried a closing
    price -- and then the caller keeps the flat market breakeven. A bar
    outside (0, 1) after conversion is a bad row, not a bar.
    """
    if not reg:
        return None
    v = reg.get('price_breakeven_pct')
    if v is None:
        return None
    try:
        f = float(v) / 100.0
    except (TypeError, ValueError):
        return None
    return f if 0.0 < f < 1.0 else None


def _et_today_str() -> str:
    """Today on the ET day boundary, YYYY-MM-DD, via sweat_dates.

    sweat_dates is the one place in this repo that knows EST from EDT.
    163 files derive an ET day from a hardcoded timedelta(hours=4),
    which is an hour wrong for five months of the year
    ([[feedback_hardcoded_et_offset_breaks_in_est]]); this is not going
    to be the 164th. No try/except: sweat_dates sits beside this file
    and an ImportError here should be loud, not silently switch off a
    lever ([[feedback_swallowed_nameerror_is_a_false_condition]]).
    """
    from sweat_dates import et_today
    return et_today()


def _manual_weight_of(reg: Optional[dict]) -> Optional[float]:
    """A hand-set weight off a registry row, as a FRACTION, or None.

    None -- meaning "use the measured weight" -- unless ALL of:
      * weight_source == 'manual'  (the explicit opt-in; a bare number
        with no source is a half-written override, which 20261126a's
        signal_registry_manual_needs_weight CHECK also refuses);
      * manual_weight parses into [0, 1] -- the scale edge_weight
        returns, NOT a percent. 0.0 is a VALID override (deliberately
        mute this signal) and must not be read as absent, which is
        [[feedback_falsy_zero_invented_a_tier_and_a_confidence]];
      * weight_review_at is absent or NOT yet past, on the ET day.

    THE EXPIRY IS ENFORCED HERE, not merely reported. An override with
    no end date is immortal, and a dead hand-set number pricing live
    picks is exactly [[feedback_a_dead_value_keyed_on_itself_is_immortal]].
    Past the review date the measured weight takes over by itself.
    """
    if not reg:
        return None
    if str(reg.get('weight_source') or '').strip().lower() != 'manual':
        return None
    v = reg.get('manual_weight')
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= f <= 1.0):
        return None
    _rev = reg.get('weight_review_at')
    if _rev:
        # Compare as ISO dates on the ET day, never on the runner's UTC
        # clock -- a window taken from the runner is a day ahead for the
        # evening slate ([[feedback_a_window_from_runner_clock_is_a_day_ahead]]).
        try:
            if str(_rev)[:10] < _et_today_str():
                return None
        except Exception as e:                                 # noqa: BLE001
            # Refusing is right -- an override whose expiry cannot be read
            # must not apply -- but it has to be AUDIBLE. A swallowed
            # failure here looks identical to "no override set"
            # ([[feedback_swallowed_nameerror_is_a_false_condition]]).
            print(f'  [ensemble] manual weight on '
                  f'{reg.get("signal_name")}/{reg.get("sport")} IGNORED: '
                  f'unreadable weight_review_at {_rev!r} '
                  f'({type(e).__name__})')
            return None
    return f


# ═══════════════════════════════════════════════════════════════════════
# WEIGHT COMPUTATION
# ═══════════════════════════════════════════════════════════════════════

# Ramp-up prior for freshly-shipped signals. Sits roughly at the weight a
# mature signal would earn at 58-59% hit rate — competitive with graded
# analytics without dominating. Drops to registry-derived weight once the
# signal ages past RAMP_UP_DAYS (proven or not).
RAMP_UP_PRIOR = 0.50
RAMP_UP_DAYS = 30

# 2026-08-22 SAMPLE FLOOR — signals with tiny historical samples produce
# noise, not evidence. Cleveland @ Colorado tonight showcased the bug:
# `hitters_park_over` (Coors 118) got weight 0.0 because n=12 hr=0.5 fell
# below -110 breakeven (52.4%), silently zeroing the strongest physical
# park factor in MLB. Meanwhile `rockies_under_season_form` (n=11 hr=72.7%)
# got weight 0.54 because a tiny-sample looked like a huge edge.
# Below this threshold, use RAMP_UP_PRIOR instead of the noisy edge
# formula — 25 aligns with the ANTI_VALIDATED flip minimum (only signals
# with real evidence are trusted for flipping).
SAMPLE_MIN_N = 25


# ══ 2026-10-11 · THE BENCHMARK WAS SIDE-BLIND ══
# edge_weight scores every signal as `hit_rate - BREAKEVEN`, i.e. against
# a flat 52.4%. That asks "does this signal beat a coin flip at -110",
# when the question that earns weight is "does it beat a BLIND BET ON THE
# SAME SIDE". Those differ by exactly the base rate of that side, and a
# signal that merely leans toward the favoured side collects the gap for
# free.
#
# Measured on all graded games, 2025+2026:
#
#   sport    HOME covers (ATS)        HOME wins (ML)
#   NFL        51.3%  n=384             54.5%  n=391
#   NCAAF      51.6%  n=2062            58.9%  n=4314
#
# So on SPREADS the flat benchmark is near enough — home covers ~51.5%,
# marginally BELOW breakeven, so little is being given away. The damage is
# on the MONEYLINE, where home wins 54.5% / 58.9% and every home-ML signal
# banks 2-6pp for doing nothing. With ~95% of football firings on the home
# side that compounds into the documented 91.4% home lean.
#
# (An earlier pass of this put the ATS gap at 54.1%, which was a 2026-only
# figure taken from the subset of games carrying signal attribution — not
# the population. Measuring the full results table moved it to 51.6%.)
#
# LIVE since 2026-10-28 (was shadowed from 08-26). The shadow existed
# because only two sports were measured and a weight change moves every
# published pick; both were resolved before flipping it -- all five sports
# measured, and zero side changes on five boards. See the call site in
# score_market() for the measurement.
# == 2026-10-28 . MEASURED FOR ALL FIVE SPORTS ============================
# Only NFL and NCAAF had entries, so side_baseline() returned None for MLB,
# NBA and NHL -- and refit_signal_registry._tier_for falls back to its FLAT
# rule when blind_frac is None. That flat rule is where the favourite bias
# is manufactured: >=55% earns VALIDATED, while a blind bet on the home
# side already returns 53.5-57.6% depending on the sport. A favourite-
# pointing signal at 56% was being stamped VALIDATED for performing WORSE
# than the one-word rule, and VALIDATED is what the ensemble's credibility
# floor reads to let a pick reach a card.
#
# Measured over full results history on 2026-10-28, Wilson 95%:
#
#   P(home wins), moneyline          P(home covers), ATS
#   MLB    53.5%  n= 4,809           MLB    48.4%  n= 2,136
#   NFL    56.3%  n= 7,367           NFL    48.9%  n= 7,182
#   NCAAF  57.6%  n=15,618           NCAAF  50.6%  n= 6,529
#   NBA    55.0%  n= 2,842           NBA    50.2%  n= 2,431
#   NHL    54.2%  n= 3,126           NHL    -- no close_spread column
#
# TWO OF THE EXISTING VALUES WERE WRONG, which mattered because they were
# the only two in use: NFL ml was 0.545 against a measured 0.563, and NFL
# ats 0.513 against 0.489. NCAAF ml 0.589 against 0.576.
#
# ATS is computed in each sport's OWN sign convention (verified 10-28:
# close_spread is a home BETTING spread in MLB/NBA/NCAAF, negative when
# home is favoured, but a home MARGIN in NFL), pushes excluded.
#
# NHL has no ats entry on purpose -- its spread is a puckline fixed at
# +-1.5 and the results table stores no close_spread, so there is nothing
# measured to put here. side_baseline() returns None and the caller falls
# back, which is the documented behaviour: never another sport's number.
_SIDE_BASELINE = {
    # (sport, market_kind): P(home wins/covers). Away side is 1 - value.
    ('MLB',   'ml'):  0.535,
    ('MLB',   'ats'): 0.484,
    ('NFL',   'ml'):  0.563,
    ('NFL',   'ats'): 0.489,
    ('NCAAF', 'ml'):  0.576,
    ('NCAAF', 'ats'): 0.506,
    ('NBA',   'ml'):  0.550,
    ('NBA',   'ats'): 0.502,
    ('NHL',   'ml'):  0.542,
    # ══ 2026-11-13 · NCAAB HAD NO SIDE CONTROL, AND ITS HOME EDGE IS THE
    #    BIGGEST OF ANY SPORT HERE ════════════════════════════════════════
    # NCAAB was the one in-season sport absent from this table, so
    # side_baseline returned None, so refit_signal_registry judged every
    # NCAAB signal by the FLAT rule -- against the 58.33% ml JUICE breakeven.
    # A blind bet on the home side returns 66.63%. Every home-ML signal
    # between those two numbers was therefore eligible for promotion for
    # performing WORSE than betting every home team blind.
    #
    # Not hypothetical. Wiring NCAAB into refit_signal_registry's
    # SPORTS_WITH_CTX and running it --dry-run handed OFF_RATING_GAP
    # tier=VALIDATED at the MAXIMUM weight 1.0 on hr=70.91% n=275: +12.6pp
    # over juice, but only +4.3pp over blind home against a 2SE bar of
    # 5.5pp, i.e. not distinguishable from home-court advantage. This is the
    # favourite-bias mechanism the 10-11 and 10-28 fixes were written for,
    # still live on the one sport with no entry
    # ([[project_favourite_bias_was_the_market_chooser_1029]],
    # [[feedback_signal_needs_a_direction_control]]).
    #
    # MEASURED over every graded row in ncaab_game_results (all seasons it
    # holds), home perspective, pushes excluded:
    #
    #     home ml       66.63%   n=12,045    <- vs NBA 0.550, NCAAF 0.576
    #     home ats      49.90%   n= 5,355
    #     (over 50.48%, n=5,355 -- NOT entered: side_baseline returns None
    #      for totals on purpose, since a cover rate says nothing about a
    #      total and the over/under axis is measured in _PROP_SIDE_BASELINE)
    #
    # The ml sample is large because it needs only scores; ats is smaller
    # because it needs a stored close_spread, which NCAAB carries on roughly
    # 60% of played games.
    ('NCAAB', 'ml'):  0.666,
    ('NCAAB', 'ats'): 0.499,
}


#: (sport): P(the OVER wins) on a graded prop decision. UNDER is 1 - value.
#
# == 2026-10-29 · PROPS HAD NO DIRECTION CONTROL AT ALL ==================
# side_baseline returns None for every prop market, so refit_signal_registry
# judged prop signals by the FLAT rule (>=55% earns VALIDATED). Measured on
# 10-29: 48 MLB prop signals carried w>0 on that rule with no control, at
# hit rates of 59-71% and weight 1.0.
#
# Measured server-side over every graded BACK/FADE decision. A FADE INVERTS
# the side (feedback_grade_the_side_we_published), so the OVER won when
#   direction=over  & BACK & W   |  direction=over  & FADE & L
#   direction=under & BACK & L   |  direction=under & FADE & W
#
#     MLB  OVER 48.42%  UNDER 51.58%   n=5,820
#     NBA  OVER 48.55%  UNDER 51.45%   n=  861
#     NHL  OVER 57.07%  UNDER 42.93%   n=  417
#
# NHL's over-bias is real and already logged (project_nhl_prop_over_bias_1009):
# an NHL prop signal at 60% on OVER is barely beating blind, while the same
# 60% in MLB is +11.6pp. The flat rule cannot tell those apart, which is
# precisely how an inflated prop record gets manufactured.
#
# NFL is NOT listed: 1 gradeable row. None, not a guess, and not another
# sport's number (the 2026-08-26 cross-sport contamination rule).
_PROP_SIDE_BASELINE = {
    'MLB': 0.4842,
    'NBA': 0.4855,
    'NHL': 0.5707,
}
#: measured n per sport, kept beside the rate so a thin cell stays visible.
_PROP_SIDE_BASELINE_N = {'MLB': 5820, 'NBA': 861, 'NHL': 417}


def prop_side_baseline(sport: Optional[str],
                       side: Optional[str]) -> Optional[float]:
    """Blind-bet rate for an OVER/UNDER prop side, or None if unmeasured.

    `side` is the EFFECTIVE side actually backed, after a FADE has been
    resolved — pass 'OVER'/'UNDER', not 'BACK'/'FADE'. Returns None for
    anything else so a caller can never silently receive a rate for a side
    this does not describe (the same failure side_baseline had with totals).
    """
    if not sport or not side:
        return None
    _s = str(side).strip().upper()
    if _s not in ('OVER', 'UNDER'):
        return None
    base = _PROP_SIDE_BASELINE.get(str(sport).upper())
    if base is None:
        return None
    return base if _s == 'OVER' else 1.0 - base


def side_baseline(sport: Optional[str], market: Optional[str],
                  side: Optional[str]) -> Optional[float]:
    """Blind-bet rate for the side an opinion backs, or None if unknown.

    None means "no measured baseline for this sport/market" and callers
    fall back to BREAKEVEN — never to a guess, and never to another
    sport's number (the 2026-08-26 cross-sport contamination fix).
    """
    if not sport or not side:
        return None
    # == 2026-10-28 . OVER/UNDER IS A DIFFERENT AXIS =====================
    # This fell out of adding MLB/NBA/NHL entries and turning the flag on:
    # the home/away test below is `startswith('HOME')`, so ANY other side
    # fell through to `1.0 - base`. A game TOTAL therefore collected the
    # ATS baseline --
    #     NBA total OVER -> 0.498 and UNDER -> 0.498
    # -- the same number for both sides, which is self-evidently not a
    # baseline for either, and a spread cover rate says nothing about a
    # total anyway. It was previously invisible because MLB/NBA/NHL had no
    # entries at all (None) and the flag was off for NFL/NCAAF.
    #
    # Currently INERT rather than harmful: totals signals are unmeasured,
    # so edge_weight returns its floor regardless of the bar. It would have
    # started biting the moment a totals signal earned a hit rate.
    #
    # Return None for anything that is not a home/away side. None means
    # "nothing measured for this" and the caller falls back to BREAKEVEN --
    # never to a guess, and never to another axis's number.
    _s = str(side).strip().upper()
    if not (_s.startswith('HOME') or _s.startswith('AWAY')):
        return None
    _mk = str(market or '').strip().lower()
    if _mk in ('total', 'totals', 'ou', 'over_under'):
        return None
    kind = 'ml' if _mk == 'ml' else 'ats'
    base = _SIDE_BASELINE.get((str(sport).upper(), kind))
    if base is None:
        return None
    return base if _s.startswith('HOME') else 1.0 - base


def edge_weight(hit_rate: Optional[float], n: int,
                tier: Optional[str] = None,
                is_recent: bool = False,
                baseline: Optional[float] = None,
                breakeven: Optional[float] = None) -> float:
    """Translate (hit_rate, n, tier) into weight in [0, 1].

    ANTI_VALIDATED → 0 (fade signal, not evidence).
    Below breakeven → 0.
    Otherwise: linear scale from breakeven to +12pp * sample dampener.

    2026-08-21: is_recent enables the cold-start ramp-up prior. A signal
    added in the last RAMP_UP_DAYS with no registry track record gets
    RAMP_UP_PRIOR (~mature 58% signal weight) instead of the 0.20 floor
    so newly-shipped analytics can actually compete with older signals
    before accumulating a graded sample. After RAMP_UP_DAYS the earned
    (or lack of earned) rate takes over — a fresh signal that fires
    strongly early and turns out bad drops to 0 once registry data
    catches up.

    2026-08-26: use ENSEMBLE_WEIGHT_VERSION=v2 to route to the Bayesian
    posterior implementation (edge_weight_v2) instead. v1 remains the
    default until A/B backtest promotes v2.
    """
    if os.environ.get('ENSEMBLE_WEIGHT_VERSION', 'v1') == 'v2':
        return edge_weight_v2(hit_rate, n, tier, is_recent)
    if tier == 'ANTI_VALIDATED':
        return 0.0
    if hit_rate is None or n <= 0:
        if is_recent:
            return RAMP_UP_PRIOR
        # No proven track record — small floor if registry knows about it.
        #
        # == 2026-10-28 . THIS FLOOR IS THE FAVOURITE-BIAS ENGINE =========
        # An UNMEASURED signal gets a flat 0.20 here. Compare what a
        # MEASURED one earns below: it must first clear breakeven (else
        # 0.0), then gets edge_component * n_component --
        #
        #     measured, 1pp over breakeven, n=40  ->  0.124
        #     measured, BELOW breakeven           ->  0.000
        #     UNMEASURED                          ->  0.200
        #
        # so being unmeasured is strictly better than being measured and
        # mediocre, and much better than being measured and bad. That is
        # feedback_unmeasured_signal_must_not_outweigh_measured, which cost
        # us before at 0.3 against a family scoring 0.00-0.15.
        #
        # It matters most where nothing is measured at all. Enabled game
        # signals with NO sample: NBA 32/32, NHL 38/38, NFL 81/81, NCAAF
        # 80/81, MLB 106/117. So on NBA and NHL every weight in the pick is
        # this constant, and the conditions that fire are form/quality
        # descriptors ("home dominant at home", "H2H dominant") which fire
        # for the BETTER team -- which is the market favourite. Measured
        # firing skew: NBA 80% favourite, NCAAF 77.8%, NFL 70.4%, NHL 64.5%.
        # Hence 86% of NBA spread picks and 85% of its moneylines are on the
        # favourite, and the engine loses to "always FAV" on NCAAF ml
        # (-7.45pp), NCAAF spread (-10.54pp) and NFL spread (-46.99pp).
        #
        # Env-configurable so the floor can be MEASURED rather than argued.
        # Default is unchanged at 0.20/0.15: lowering it is a scoring change
        # affecting every sport and must be backtested before it ships, not
        # shipped and then backtested (feedback_unmeasured_signal_must_not_
        # outweigh_measured, and the SP+ K=0.85 lesson).
        return (UNMEASURED_FLOOR
                if tier in ('DISCOVERY', 'UNVALIDATED', 'VALIDATED')
                else UNMEASURED_FLOOR_UNKNOWN)
    # ══ 2026-12-04 · A BAD MEASUREMENT IS NOT A MISSING ONE ═════════════
    # The breakeven test below used to sit AFTER the sample floor, so a
    # signal with a known hit rate UNDER its own bar never reached it: the
    # n < SAMPLE_MIN_N branch returned RAMP_UP_PRIOR (0.50) first. That is
    # the largest weight this function can emit, and it was going to the
    # signals we have the most evidence against.
    #
    # Measured in signal_registry on 2026-12-04: 303 rows carry a hit rate
    # on n<25, sit below their market's bar, and are not ANTI_VALIDATED --
    # MLB 187, NFL 70, NCAAF 13, NCAAB 13, NHL 9, UFC 7, NBA 4. Every one
    # collected 0.50, against the 0.124 a measured-GOOD signal earns at
    # n=40 and 1pp of edge. The worst NFL cases:
    #
    #     injury_out                 9.5% right on n=21   -> paid 0.50
    #     injury_body_part           9.1% on n=22         -> paid 0.50
    #     COHORT_NFL_HEAVY_HOME_DOG 16.7% on n=24         -> paid 0.50
    #
    # COHORT_NFL_HEAVY_HOME_DOG is 4-20 on signal_was_right (z=-3.27), the
    # only NFL signal with a significant verdict, and its NCAAF sibling at
    # 28.1% is already ANTI_VALIDATED. It kept full weight here purely
    # because its sample is 24 and the threshold is 25.
    #
    # The ramp-up prior exists for a signal with NO track record so new
    # analytics can compete before accumulating a sample. It was never
    # meant to shelter a signal with a BAD one. Testing the bar first is a
    # correctness fix, not a tuning change: it can only ever REMOVE weight,
    # and only from signals measured below the number they must beat to
    # make money. Per apply_signal_weight_discipline's own rule, removing
    # an unearned weight needs no new claim; paying weight for being wrong
    # needs a very good one.
    #
    # NOT touched here: UNMEASURED_FLOOR / RAMP_UP_PRIOR themselves. Those
    # are a scoring change across every sport and the note above requires a
    # backtest first. One was run on 2026-12-04 over the 42 NFL picks
    # carrying both a chosen and a runner-up trail: dropping the ramp from
    # 0.50 to 0.05 flipped 1-2 picks and left the record at 23-19 in every
    # variant, so the magnitude of the prior is NOT what drives the
    # favourite bias. The signal POOL is -- 72.0% of NFL firings are on the
    # favourite (784 v 305, z=+14.52) while favourite- and dog-side firings
    # are equally accurate (53.3% v 53.1%), so the side with more signals
    # wins the sum on count, not merit. That needs dog-side signals or a
    # side-exposure normaliser, and a sample bigger than 42 to test on.
    _be_bar = breakeven if breakeven is not None else BREAKEVEN
    _bar_pre = _be_bar if baseline is None else max(baseline, _be_bar)
    if hit_rate <= _bar_pre:
        return 0.0
    # 2026-08-22: sample floor — n < SAMPLE_MIN_N produces noise, not
    # evidence. Below the threshold, ignore the edge formula and use
    # ramp-up prior instead. See constant docstring for CLE @ COL example.
    if n < SAMPLE_MIN_N:
        return RAMP_UP_PRIOR
    # Beat a blind bet on the SAME SIDE, not a flat coin flip. See
    # _SIDE_BASELINE. `baseline` is None for every caller until
    # ENSEMBLE_SIDE_BASELINE=1, so this is BREAKEVEN as before.
    # == 2026-11-16 - THE BAR IS THIS MARKET'S BREAKEVEN ===================
    # `breakeven` is the measured per-market bar (ml 0.5833, rl/total
    # 0.5238). It was a flat 0.524 for every market, which handed moneyline
    # signals ~6 points of phantom edge. None means the market was never
    # measured (UFC 'fight'), and then the old constant still applies.
    _be = breakeven if breakeven is not None else BREAKEVEN
    bar = _be if baseline is None else max(baseline, _be)
    edge_pp = hit_rate - bar
    if edge_pp <= 0:
        return 0.0
    # 2026-08-26 log-compression (audit recommendation). Old:
    #   edge_component = min(edge_pp / 0.12, 1.0)  # linear saturation
    # A single mature signal at 12pp edge could supply 1.0 contribution
    # alone, dominating a pick. New curve retains 0.86 at 12pp and 0.36
    # at 3pp — smaller signals contribute meaningfully, big signals
    # don't singlehandedly win markets.
    edge_component = 1.0 - math.exp(-edge_pp / 0.06)
    n_component = min(math.log1p(n) / math.log(101), 1.0)
    return round(edge_component * n_component, 4)


# 2026-08-26 Bayesian posterior weight — replaces the hand-tuned
# RAMP_UP_PRIOR = 0.50 fallback path that dominated ~73% of signals
# (all UNVALIDATED tier). Under v1, an UNVALIDATED signal with hr=0.35
# n=8 got the same 0.50 weight as a signal with hr=0.65 n=8 — the
# empirical evidence was ignored in favor of a constant.
#
# v2 uses a Beta(alpha_0, beta_0) prior centered on the -110 breakeven
# rate (0.524), updated by observed wins/losses to a posterior mean that
# shrinks toward breakeven as n shrinks and toward the observed rate as
# n grows. Small-sample "lucky" signals get lower weight than they did
# under v1; small-sample "unlucky" signals get demoted to 0 (which was
# the correct answer under v1 too but got masked by the RAMP_UP_PRIOR
# override).
#
# Prior strength = 20 pseudo-samples. Chosen so that a signal with
# n=8 observed still leans heavily on the prior (posterior weight
# fraction is 20/28 = 71% prior); by n=100 the prior weight drops to
# 20/120 = 17%. This matches typical MLB signal maturation curves.
BAYES_PRIOR_STRENGTH = 20
BAYES_PRIOR_MEAN = BREAKEVEN  # 0.524


def edge_weight_v2(hit_rate: Optional[float], n: int,
                   tier: Optional[str] = None,
                   is_recent: bool = False) -> float:
    """Bayesian posterior version of edge_weight.

    Same interface + same ANTI_VALIDATED gate. Different math for the
    (hit_rate is not None) case: posterior mean via Beta prior instead
    of the SAMPLE_MIN_N=25 hard cutoff to RAMP_UP_PRIOR.

    Weight formula:
      posterior_mean = (alpha_0 + wins) / (alpha_0 + beta_0 + n)
        where wins = hit_rate * n; alpha_0 = 0.524 * prior_strength;
        beta_0 = 0.476 * prior_strength.
      edge_pp = posterior_mean - BREAKEVEN
      if edge_pp <= 0: 0
      else: min(edge_pp / 0.12, 1.0) * n_component
        where n_component uses (n + prior_strength) so signals with
        combined evidence >= 100 saturate.
    """
    if tier == 'ANTI_VALIDATED':
        return 0.0
    if hit_rate is None or n <= 0:
        # Same cold-start behavior as v1 — no observations, no update.
        if is_recent:
            return RAMP_UP_PRIOR
        return 0.20 if tier in ('DISCOVERY', 'UNVALIDATED', 'VALIDATED') else 0.15

    # Bayesian posterior mean
    wins = hit_rate * n
    alpha_0 = BAYES_PRIOR_MEAN * BAYES_PRIOR_STRENGTH
    beta_0 = (1 - BAYES_PRIOR_MEAN) * BAYES_PRIOR_STRENGTH
    posterior_mean = (alpha_0 + wins) / (alpha_0 + beta_0 + n)

    edge_pp = posterior_mean - BREAKEVEN
    if edge_pp <= 0:
        return 0.0
    # 2026-08-26: same log-compression as v1 — no single signal
    # dominates via linear saturation.
    edge_component = 1.0 - math.exp(-edge_pp / 0.06)
    # n_component uses effective sample = n + prior_strength so the
    # curve is smooth (no discontinuity at SAMPLE_MIN_N). Signals with
    # 100+ effective sample saturate.
    n_eff = n + BAYES_PRIOR_STRENGTH
    n_component = min(math.log1p(n_eff) / math.log(101 + BAYES_PRIOR_STRENGTH), 1.0)
    return round(edge_component * n_component, 4)


# ═══════════════════════════════════════════════════════════════════════
# HANDLER-CLASS DISPATCH
# ═══════════════════════════════════════════════════════════════════════

def _handler_split(source_row: dict, ctx: dict) -> list[Opinion]:
    """Fetch line_movement_flags for the game and emit one Opinion per
    flag whose classification matches the source_row's signal_key intent
    (triple_confirmed / confirmed / lean)."""
    gid = ctx.get('game_id')
    if not gid or not _SB: return []
    try:
        r = requests.get(f'{_SB}/rest/v1/line_movement_flags',
                         headers=_H_READ,
                         params={'game_id': f'eq.{gid}',
                                 'select': 'market,side,classification,money_pct,bets_pct,handle_pct,bettors_pct'},
                         timeout=8)
        flags = r.json() if r.status_code == 200 else []
    except Exception:
        flags = []
    if not flags: return []

    signal_key = source_row.get('signal_key', '')
    # ══ 2026-10-12 · BOTH GUARDS BELOW WERE SPORT-BLIND ══
    # They compared the bare MLB keys, but the live signals in every other
    # sport are `sharp_split_confirmed_nfl` / `_ncaaf` / `_ncaab` / `_nhl`
    # and nothing strips the suffix. Two consequences, both measured:
    #
    #  1. DOUBLE COUNTING. Outside MLB neither guard matched, so BOTH
    #     signals emitted an Opinion for the SAME flag — one flag pushing a
    #     side twice. (On MLB the same thing happened on TRIPLE flags
    #     specifically: the quarantine let `sharp_split_confirmed` through
    #     only when the class WAS triple, which is exactly when the triple
    #     signal also fired.) This is the failure _handler_scenario already
    #     documents for scenarios — correlated derivatives of one pattern
    #     counted as independent agreement.
    #  2. WEIGHT MISATTRIBUTION. A 1-source LEAN flag was scored with
    #     `sharp_split_triple_confirmed`'s registry hit_rate / n / tier —
    #     a weak flag borrowing a strong signal's track record.
    #
    # Each flag now routes to exactly ONE signal by source count. Strength
    # still separates 2-source (0.7) from 1-source (0.4) below.
    #
    # WHY THE MLB QUARANTINE IS NOT EXTENDED. It would have cost money.
    # Graded on the side the engine actually bets (audit_line_flags.py,
    # 2026-10-12), 1-source flags run OPPOSITE ways by sport:
    #     MLB   LEAN  42.3%  ROI -24.2%  n=189   (quarantine correct)
    #     NCAAF LEAN  64.5%  ROI +18.5%  n=166, and it holds in BOTH halves
    #                 of the season (+9.1% early, +24.3% late)
    # Blanket-extending a quarantine derived from MLB would have switched
    # off a signal earning in football. Sport-blind caps have bitten here
    # before (the LR-warn cap, 2026-10-09) and the lesson is the same:
    # measure per sport, then gate per sport.
    sport_u = str(ctx.get('sport') or 'MLB').upper()
    base_key = signal_key
    for suf in ('_nfl', '_ncaaf', '_ncaab', '_nhl', '_nba', '_mlb', '_ufc'):
        if base_key.endswith(suf):
            base_key = base_key[:-len(suf)]
            break
    prose_tmpl = source_row.get('display_prose_template') or ''
    hr, n, tier, _reg = _resolve_weight_row(source_row)
    _price_be = _price_bar_of(_reg)
    # Off the SAME row as the hit rate, for the same reason the price bar
    # is: a second lookup would drift from the market scope it is judging
    # ([[feedback_a_name_check_needs_the_right_row]]).
    _manual_w = _manual_weight_of(_reg)
    is_recent = _is_recent_signal(source_row)

    out: list[Opinion] = []
    for flag in flags:
        cls = str(flag.get('classification') or '')
        if not cls or cls in ('PATTERN_ONLY', 'NEUTRAL', 'SOURCES_SPLIT'):
            continue
        is_triple = '_TRIPLE_CONFIRMED' in cls
        # Route each flag to exactly one signal by source count, so a flag
        # cannot be counted twice and cannot borrow the other tier's record.
        if base_key == 'sharp_split_triple_confirmed':
            if not is_triple:
                continue
        elif base_key == 'sharp_split_confirmed':
            if is_triple:
                continue      # owned by the triple signal
            # 2026-08-31 QUARANTINE, MLB ONLY. A 30d audit showed
            # SHARP_MOVE_CONFIRMED (2-source) losing 42% (14-19) with the
            # fade side winning 57.6%, and SHARP_MOVE_LEAN (1-source)
            # losing 34%. Suspected root cause: one split source has
            # money%/bets% inverted. Held to MLB because football measures
            # the other way — see the note above.
            #
            # REVISIT (2026-10-12): on the FULL MLB sample, 2-source is
            # 53.7% / ROI +4.7% on n=397, which disagrees with the 30-day
            # window the quarantine was fit to. 1-source is still clearly
            # bad (42.3% / -24.2% / n=189), so the quarantine is left in
            # place rather than flipped on one more in-sample read — but
            # the 2-source half of it is now a live question, not settled.
            if sport_u == 'MLB':
                # ══ SHADOW THE EMISSION WE ARE NOT MAKING ══
                # The quarantine means MLB emits nothing here, so a shadow
                # that only flips EXISTING opinions could never fire on the
                # cell with the best fade evidence in the whole model
                # (MLB SHARP_MOVE LEAN: follow -24.2%, fade +12.4%, n=122).
                # A shadow that cannot fire teaches nothing, so the proposal
                # logged here is EMIT_FADED: take the opposite side of a flag
                # we currently decline entirely. Still logs only — the
                # `continue` below is unconditional.
                try:
                    d2, ev2 = _mf_direction(sport_u, cls)
                    if d2 == 'FADE':
                        c2 = _flag_to_candidate(
                            str(flag.get('market') or '').lower(),
                            str(flag.get('side') or '').upper(),
                            cls.startswith('RLM')
                            or cls.startswith('PUBLIC_MOVE'))
                        f2 = _flip_candidate(c2) if c2 else None
                        runner = _mf_runner()
                        if f2 and runner is not None:
                            runner.fire(
                                sport=sport_u,
                                game_date=str(ctx.get('game_date')
                                              or '')[:10] or None,
                                game_id=str(gid),
                                target_table='line_movement_flags',
                                target_id=(f'{gid}|{flag.get("market")}|'
                                           f'{flag.get("side")}|{cls}'),
                                proposed_action=f'EMIT_FADED {f2}',
                                before_state={'side': None,
                                              'reason': 'quarantined'},
                                after_state={'side': f2},
                                context={'classification': cls,
                                         'signal_key': signal_key, **ev2})
                except Exception:                              # noqa: BLE001
                    pass
                continue

        market = str(flag.get('market') or '').lower()
        flag_side = str(flag.get('side') or '').upper()
        invert = cls.startswith('RLM') or cls.startswith('PUBLIC_MOVE')
        cand = _flag_to_candidate(market, flag_side, invert)
        if not cand: continue

        # ══ MONEY-FLOW DIRECTION SHADOW (2026-10-12) ══
        # Where this sport's graded history says the flag side is the WRONG
        # side, log the flip we would have made. In shadow mode `cand` is
        # left untouched — nothing published changes — and the proposal is
        # graded later by grade_money_flow_shadow.py. Promotion to live is a
        # human decision: no cell clears its fade confidence interval yet,
        # so the point estimate selects what to WATCH, never what to DO.
        direction, evidence = _mf_direction(sport_u, cls)
        if direction == 'FADE':
            flipped = _flip_candidate(cand)
            if flipped:
                try:
                    runner = _mf_runner()
                    if runner is not None and runner.fire(
                            sport=sport_u,
                            game_date=str(ctx.get('game_date') or '')[:10]
                            or None,
                            game_id=str(gid),
                            target_table='line_movement_flags',
                            target_id=f'{gid}|{market}|{flag_side}|{cls}',
                            proposed_action=f'{cand}->{flipped}',
                            before_state={'side': cand},
                            after_state={'side': flipped},
                            context={'classification': cls, 'market': market,
                                     'signal_key': signal_key,
                                     **evidence}):
                        cand = flipped      # only when mode == 'active'
                except Exception:                              # noqa: BLE001
                    pass    # monitoring must never break pick generation

        strength = 0.9 if '_TRIPLE_CONFIRMED' in cls else 0.7 if '_CONFIRMED' in cls else 0.4
        prose = prose_tmpl or f'{cls} on this side'
        out.append(Opinion(
            price_be=_price_be,
            manual_weight=_manual_w,
            signal_key=signal_key, signal_class='split', side=cand,
            strength=strength, hit_rate=hr, sample_n=n, tier=tier,
            display_prose=prose, is_recent=is_recent,
        ))
    return out


def _handler_scenario(source_row: dict, ctx: dict) -> list[Opinion]:
    """Sharp scenario matches with per-scenario hit_rate + n from
    sharp_scenario_game_matches.

    2026-08-21 FIX (Braves-ChiSox 8/20 audit): scenarios were triple-counting
    the same underlying public-split pattern. `whale_div15+_under`,
    `bets_55-64_under`, `bets_40-54_under` all fired on the same
    (money>>bets on UNDER) pattern → 0.75 of 0.98 total OVER-side score
    came from 3 correlated derivatives of one signal. Fix: group scenarios
    by (market, family) — one strongest per family. Also n_min gate raised:
    scenarios with n<30 get strength floored to 0.35 (was full)."""
    gid = ctx.get('game_id')
    game_date = ctx.get('game_date')
    if not gid: return []
    try:
        from sharp_scenario_lookup import matches_for_game
        matches = matches_for_game(gid, game_date)
    except Exception:
        matches = []

    def _family(key: str) -> str:
        """Group scenario keys that measure the same underlying pattern.
        Prevents triple-counting (bets_40-54 + bets_55-64 + whale_div15 all
        fire on same public-split moment)."""
        k = key.lower()
        if k.startswith('whale_') or k.startswith('square_'): return 'divergence'
        if k.startswith('bets_'): return 'bets_bucket'
        if k.startswith('money_') and 'mc' not in k: return 'money_bucket'
        if k.startswith('grid_'): return 'money_x_bets_grid'
        if k.startswith('balanced_'): return 'balanced'
        if k.startswith('money65+_mc') or k.startswith('triple_consensus'): return 'money_x_model'
        if k.startswith('rlm_'): return 'rlm'
        return k  # unknown families stay as themselves

    prose_tmpl = source_row.get('display_prose_template') or 'historical pattern hit {hit_rate}% in {sample_n} spots'
    # Build all candidate Opinions first, then dedupe per (market, family)
    per_family: dict[tuple, list[dict]] = {}
    for m in matches:
        side = str(m.get('side') or '').upper()
        market = str(m.get('market') or '').lower()
        bof = m.get('back_or_fade')
        if bof == 'NEUTRAL' or not side: continue
        invert = bof == 'FADE'
        cand = _flag_to_candidate(market, side, invert)
        if not cand: continue
        hr = m.get('hit_rate')
        try: hr = float(hr) / 100.0 if hr is not None else None
        except (TypeError, ValueError): hr = None
        if invert and hr is not None:
            hr = 1.0 - hr
        n = int(m.get('n') or 0)
        confidence = m.get('hint_confidence') or 50
        strength = min(float(confidence) / 100.0, 1.0)
        # 2026-08-21 VERIFIER ROLE: scenarios were dominating 76% of scores
        # (Braves 8/20: 0.75/0.98 from 3 correlated scenario chips).
        # Scenarios now capped hard so they can only CONFIRM other signals,
        # never lead. n>=30: max 0.25. n<30: max 0.15. This drops peak
        # scenario contribution from ~0.36 → ~0.10 per chip.
        if n >= 30:
            strength = min(strength, 0.25)
        else:
            strength = min(strength, 0.15)
        tier = 'DISCOVERY' if n >= 30 else 'UNVALIDATED'
        scenario_key = str(m.get('scenario_key') or 'unnamed')
        # Score for family-dedupe: bigger sample × edge = stronger evidence.
        # Winning scenario in each family is the one with best edge×n.
        edge_pp = (hr - 0.524) if hr is not None else 0.0
        family_score = max(0.0, edge_pp) * min(n, 100)
        per_family.setdefault((market, cand, _family(scenario_key)), []).append({
            'signal_key': f'{source_row["signal_key"]}:{scenario_key}',
            'cand': cand, 'hr': hr, 'n': n, 'strength': strength, 'tier': tier,
            'scenario_key': scenario_key, 'family_score': family_score,
        })

    is_recent = _is_recent_signal(source_row)
    out: list[Opinion] = []
    for (market, cand, family), opinions in per_family.items():
        # Keep the strongest opinion per (market, cand, family)
        top = max(opinions, key=lambda x: x['family_score'])
        scen_ctx = AttrDict({'hit_rate': round((top['hr'] or 0) * 100, 1),
                             'sample_n': top['n'], 'scenario': top['scenario_key']})
        prose = render_prose(prose_tmpl, scen_ctx)
        out.append(Opinion(
            signal_key=top['signal_key'], signal_class='scenario', side=top['cand'],
            strength=top['strength'], hit_rate=top['hr'], sample_n=top['n'],
            tier=top['tier'], display_prose=prose, is_recent=is_recent,
        ))
    return out


_SOURCE_PERSONA = {
    'sbr':        'SBR',
    'tonyspicks': 'TON',
    'pickswise':  'PWS',
    'betfirm':    'BFM',
    'oddscrowd':  'OC',
    'covers':     'COV',
    'action':     'ACT',
    'vsin':       'VSN',
    'dimers':     'DIM',
    'bettingpros':'BTP',
    'docsports':  'DOC',
    'peterson':   'PET',
    'fadereport': 'FR',
    'cleatz':     'CZ',
    'scoresandodds':'SO',
    'so':         'SO',
    'pickdawgz':  'PDZ',
    'bfo':        'BFO',
}


# 2026-09-26 · ONE NAME PER SOURCE, AND IT IS THE ONE USERS ALREADY SEE.
#
# Andy: "New undefined acronym, old baseball jargon. 'PDZ is on this side
# (304-203 on RL)' — 'PDZ' is new (Vandy had 'COV'), and 'RL' is still the
# run line in an NCAAF read."
#
# Two naming systems were shipping on the SAME card. The External
# Handicappers section renders app/lib/sourcePersona.ts — "The Ticket",
# "The Dog", "The Volume" — while the pick's own sub line rendered the
# 3-letter scrub codes from _SOURCE_PERSONA. So a user read "The Dog" in
# one panel and "PDZ" in another, for the same handicapper, with nothing
# connecting them and no definition of either code.
#
# The "The X" names are already the approved user-facing labels
# (project_the_x_naming_convention_824) and are equally ToS-safe — they
# leak no vendor name. So prose uses them, and the 3-letter codes go back
# to being what they were meant to be: internal keys.
_SOURCE_DISPLAY = {
    'action': 'The Book',        'dimers': 'The Grinder',
    'covers': 'The Volume',      'vsin': 'The Pulse',
    'pickswise': 'The Chalk',    'pickdawgz': 'The Dog',
    'bettingpros': 'The Spread', 'docsports': 'The Lock',
    'cbs': 'The Consensus',      'oddsshark': 'The Line',
    'fangraphs': 'The Nerd',     'ballparkpal': 'The Park',
    'scp': 'The Fade',           'sbr': 'The Room',
    'betfirm': 'The Sharp',      'tonyspicks': 'The Play',
    'oddscrowd': 'The Money',    'fadereport': 'The Splits',
    'cleatz': 'The Signal',      'scoresandodds': 'The Ticket',
    'so': 'The Ticket',
}


def _persona(src: str) -> str:
    """User-facing handicapper name (ToS-scrub feedback 8/21).

    Returns the same "The X" label the app renders in the External
    Handicappers panel, so one source cannot appear under two names on
    one card. Falls back to "The Source" rather than a bare vendor
    string — never surface raw provider names in user prose.
    """
    key = (src or '').lower().strip()
    return _SOURCE_DISPLAY.get(key, 'The Source')


def _persona_code(src: str) -> str:
    """Internal 3-letter code. For logs and keys, never for user prose."""
    return _SOURCE_PERSONA.get((src or '').lower(), (src or '').upper()[:4])


# 2026-09-26 · market codes are INTERNAL, not display text.
# Andy: "COV is on this side (177-147 on RL) — 'RL' is the run line.
# Should be ATS." He is right: `rl` is used across the codebase as a
# generic spread-ish code, and these prose builders printed it raw with
# .upper(), so a college football card told users about the run line.
# The code stays sport-agnostic; only the label is resolved per sport.
_MARKET_LABEL = {
    'MLB':   {'rl': 'RL', 'spread': 'RL', 'ml': 'ML', 'total': 'O/U'},
    'NHL':   {'rl': 'PL', 'spread': 'PL', 'ml': 'ML', 'total': 'O/U'},
    'NFL':   {'rl': 'ATS', 'spread': 'ATS', 'ml': 'ML', 'total': 'O/U'},
    'NCAAF': {'rl': 'ATS', 'spread': 'ATS', 'ml': 'ML', 'total': 'O/U'},
    'NBA':   {'rl': 'ATS', 'spread': 'ATS', 'ml': 'ML', 'total': 'O/U'},
    'NCAAB': {'rl': 'ATS', 'spread': 'ATS', 'ml': 'ML', 'total': 'O/U'},
}


def _market_label(market, sport) -> str:
    """Display label for a market code in a given sport.

    Falls back to the raw code upper-cased, which is the old behaviour —
    a sport we have not mapped yet is no worse off than before.
    """
    m = str(market or '').lower()
    table = _MARKET_LABEL.get(str(sport or '').upper(), {})
    return table.get(m, m.upper())


def _handler_external(source_row: dict, ctx: dict) -> list[Opinion]:
    """External handicapper picks for this game, each weighted by that
    handicapper's own track record (external_source_track_record).

    2026-08-26 fade-flip: a source with a demonstrated LOSING record on
    this surface is a contrarian signal, not agreement. When
    hit_rate ≤ 0.35 with n ≥ 10, flip the candidate to the OPPOSITE
    side and weight against fade_hr = 1 − hr. Prevents 0-for-14
    handicappers from propping up our losing side with RAMP_UP_PRIOR
    (0.50) weight when n < SAMPLE_MIN_N (25).

    Triggered by Rockies UNDER PRIME 97 (2026-08-26): sbr 0-22 total
    + tonyspicks 0-14 total both landed on UNDER contributing 0.25 each,
    while MC projected 65% OVER and jerry_pred_total was 12.08 vs
    line 9.0.
    """
    gid = ctx.get('game_id')
    game_date = ctx.get('game_date')
    if not gid or not _SB: return []
    try:
        r = requests.get(f'{_SB}/rest/v1/external_picks',
                         headers=_H_READ,
                         params={'game_id': f'eq.{gid}',
                                 'select': 'source,surface,pick_side,pick_line,fade_flag'},
                         timeout=8)
        picks = r.json() if r.status_code == 200 else []
    except Exception:
        picks = []
    if not picks: return []

    sport = ctx.get('sport') or 'MLB'
    tracks = _load_track_records()
    out: list[Opinion] = []
    for p in picks:
        src = (p.get('source') or '').lower()
        surface = (p.get('surface') or '').lower()
        pick_side = (p.get('pick_side') or '').upper()
        if not src or not surface or not pick_side: continue

        # Convert surface → market
        market = surface if surface in ('ml', 'rl', 'total') else None
        if market is None: continue

        # 2026-08-26 data-quality guard. External sources like SBR store
        # market money% splits ("over 65% / under 35%") as "picks" without
        # a pick_line — the ingest treats the majority side as their pick.
        # These aren't actual handicapper picks: (1) they're bookmaker
        # aggregate data, not opinions; (2) the resolver marks them all
        # as Loss because it can't compare actual to a null line, which
        # then flows into the fade-flip below and drives OPPOSITE-side
        # picks off bad data. Skip totals/RL picks with no pick_line —
        # ML markets don't need a line, so ML passes through.
        if market in ('total', 'rl') and p.get('pick_line') is None:
            continue

        # ══ 2026-10-03 · fade_flag IS A STRING, NOT A BOOLEAN ══
        # This read `bool(p.get('fade_flag'))`. The column holds 'neutral',
        # 'boost', 'trust' or 'fade' — and every non-empty string is truthy,
        # so the side was inverted on 11,646 of 11,646 external picks. Only
        # 17 rows in the whole table actually say 'fade'.
        #
        # That is why a card could read "The Volume is on this side" while the
        # External Handicappers panel, which renders the raw pick, showed that
        # same source on the OTHER side. The panel was right.
        _ff = str(p.get('fade_flag') or '').strip().lower()
        invert = (_ff == 'fade')
        cand = _flag_to_candidate(market, pick_side, invert)
        if not cand: continue

        # Look up source track record — prefer surface-specific over ALL
        rec = tracks.get((src, sport, surface)) or tracks.get((src, sport, 'ALL'))
        hr = rec.get('hit_rate') if rec else None
        if hr is not None:
            try: hr = float(hr) / 100.0
            except (TypeError, ValueError): hr = None
        n = int(rec.get('n_graded', 0)) if rec else 0
        persona = _persona(src)

        # 2026-10-10 · B73a · SURFACE-RELATIVE BASELINE.
        #
        # The tier thresholds below used to be absolute (>=0.57 VALIDATED,
        # >=0.55 DISCOVERY) and were applied to ml, rl and total hit rates
        # alike. Those three are not the same measurement. Pooled across all
        # 11,473 graded external rows:
        #
        #     ml      3439-2708   55.9%   n=6,147
        #     total   1388-1343   50.8%   n=2,731
        #     rl      1281-1314   49.4%   n=2,595
        #
        # An ml pick is graded on WHO WON, so its hit rate carries no vig and
        # sits naturally high — a source that picks win-probability
        # favourites hits 60-77% while being worth nothing (dimers is
        # 77.1% on n=468, ml-only, and would clear VALIDATED by 20 points).
        # An rl/total pick is graded against a line built to be a coin flip,
        # so 53% there is genuinely good and could never reach 0.55.
        #
        # Net effect of one absolute threshold: ml sources were promoted and
        # rl sources suppressed for reasons unrelated to source quality.
        # Thresholds are now stated as a MARGIN OVER THE SURFACE'S OWN
        # BASELINE, so "beats its surface by 2pp" means the same thing
        # whichever market it is.
        base = _SURFACE_BASELINE.get(market, 0.5238)
        hr_rel = (hr - base) if hr is not None else None

        # Fade-flip: known cold source's pick is a contrarian signal.
        # Also surface-relative — a 35% ml source may simply pick dogs,
        # which is not the same as being wrong.
        if hr_rel is not None and hr_rel <= -0.17 and n >= 10:
            flip = {'HOME_ML':'AWAY_ML','AWAY_ML':'HOME_ML',
                    'HOME_RL':'AWAY_RL','AWAY_RL':'HOME_RL',
                    'OVER':'UNDER','UNDER':'OVER'}
            flipped = flip.get(cand)
            if flipped:
                fade_hr = 1.0 - hr
                fade_tier = ('VALIDATED' if fade_hr >= 0.65 and n >= 20
                             else 'DISCOVERY' if fade_hr >= 0.60 and n >= 10
                             else 'UNVALIDATED')
                wins = int(rec.get('n_wins') or 0) if rec else 0
                losses = int(rec.get('n_losses') or 0) if rec else 0
                out.append(Opinion(
                    signal_key=f'external:{src}__fade',
                    signal_class='external_pick', side=flipped, strength=0.5,
                    hit_rate=fade_hr, sample_n=n, tier=fade_tier,
                    display_prose=f'Fade {persona}: {wins}-{losses} on '
                                 f'{_market_label(market, sport)} picks',
                ))
                continue  # emit fade only, skip the losing-side opinion

        # Same margins as before (+1.8pp / +3.3pp over breakeven became
        # +1.8pp / +3.3pp over the surface's own baseline), so rl and total
        # behaviour is UNCHANGED — their baseline already was ~breakeven.
        # What changes is ml, which no longer clears DISCOVERY just for being
        # an average straight-up picker.
        tier = 'VALIDATED' if (hr_rel is not None and hr_rel >= 0.033
                               and n >= 50) \
               else 'DISCOVERY' if (hr_rel is not None and hr_rel >= 0.018
                                    and n >= 20) \
               else 'UNVALIDATED'

        wins = int(rec.get('n_wins') or 0) if rec else 0
        losses = int(rec.get('n_losses') or 0) if rec else 0
        rec_str = f'{wins}-{losses}' if (wins or losses) else f'{n} picks'
        # If the pick was inverted, the source is on the OPPOSITE side and
        # saying "is on this side" is simply false. The hit-rate fade path
        # below already words this correctly; this path did not.
        _prose = (f'Fade {persona}: {rec_str} on {_market_label(market, sport)}'
                  if invert else
                  f'{persona} is on this side '
                  f'({rec_str} on {_market_label(market, sport)})')
        # == 2026-10-28 . A HANDICAPPER WITH NO EDGE SHOULD BE SILENT ==
        # Found the moment NHL got its external_pick row: covers is 41.75%
        # on n=103, edge_weight correctly gave it 0.00 -- and the zero-weight
        # opinion still CREATED a candidate. Washington's puckline went from
        #     RL PASS
        # to
        #     RL Washington Capitals -1.5 [LEAN conv=50 score=0.00]
        # A market that had no pick acquired one, carried by a signal
        # contributing nothing. The top pick was unaffected (the ML at
        # conv=86) but the candidate lands in _ensemble_all_markets, which
        # the card composers read.
        #
        # An opinion worth zero is not a quiet opinion, it is an absent one.
        # UNVALIDATED with a MEASURED sub-breakeven rate on a real sample is
        # a source we have tested and found wanting; it should not vote.
        # A source with no rate yet (hr is None) still speaks at the prior --
        # that is the ramp-up path and it is deliberate.
        # ══ 2026-12-13 · AN ML HIT RATE IS NOT AN ML EDGE ══════════
        # Andy: "yes gate the ml."
        #
        # The surface-relative baseline above fixes the AVERAGE straight-up
        # picker. It does not touch the one that picks heavy favourites at
        # prices that lose money, because that source's hit rate is
        # genuinely high -- it wins the games and pays for the privilege.
        # Measured the day the CBS week backfill landed 100% price coverage
        # on cbs ml (B342), which is what made these computable at all:
        #
        #     cbs NCAAF ml 30d   79.2%  ROI +1.7%   (90d -4.8%)
        #     cbs NFL   ml 30d   68.2%  ROI -2.7%   (lifetime -0.6%)
        #
        # Against the ml baseline of 0.559 that is hr_rel +0.233 and +0.123,
        # so BOTH clear VALIDATED on a signal we have measured as
        # unprofitable ([[feedback_flat_110_inflates_every_ml_figure]],
        # [[feedback_the_engine_scores_winners_not_prices]]).
        #
        # The gate acts ONLY on measured evidence of losing money: roi is
        # written solely when a window is 100% priced AND n_graded >= 30, so
        # roi is not None already implies a real, fully-priced sample. A
        # source with roi None is untouched -- that is the ramp-up path,
        # same as hr None below, and silencing it would mute most of the
        # table for lack of prices rather than for lack of edge.
        #
        # Placed AFTER the fade-flip deliberately: fading a source we know
        # is cold stays legitimate. What this stops is a WARM-looking ml
        # source voting on the side it is paid too little to be right about.
        _roi = rec.get('roi') if rec else None
        try:
            _roi = float(_roi) if _roi is not None else None
        except (TypeError, ValueError):
            _roi = None
        if market == 'ml' and _roi is not None and _roi <= 0.0:
            continue
        if (hr is not None and n >= 25
                and hr_rel is not None and hr_rel <= 0.0):
            continue
        out.append(Opinion(
            signal_key=f'external:{src}' + ('__fadeflag' if invert else ''),
            signal_class='external_pick', side=cand, strength=0.5,
            hit_rate=hr, sample_n=n, tier=tier,
            display_prose=_prose,
        ))
    return out


HANDLERS: dict[str, Callable[[dict, dict], list[Opinion]]] = {
    'split': _handler_split,
    'scenario': _handler_scenario,
    'external_pick': _handler_external,
}


#: Per-sport money-flow direction, built by build_money_flow_direction.py.
#: Loaded once, lazily, and never allowed to raise — this is monitoring.
_MF_DIRECTION: Optional[dict] = None
_MF_RUNNER = None


def _mf_direction(sport: str, cls: str) -> tuple[str, dict]:
    """Does this sport want the flag side FOLLOWED or FADED?

    ══ WHY THIS IS PER SPORT ══
    Money-flow signals invert between sports. Measured 2026-10-12 on the
    same family and the same source count:
        MLB   SHARP_MOVE LEAN  follow -24.2%  fade +12.4%  n=122
        NCAAF SHARP_MOVE LEAN  follow +30.0%  fade -36.8%  n=86
    One global treatment is therefore guaranteed wrong in one sport.

    Returns ('FOLLOW'|'FADE'|'NEUTRAL', evidence). Most specific cell wins:
    (family, source-count) then (family, ANY) then (ANY, source-count).
    Anything missing or unreadable returns NEUTRAL, which changes nothing.
    """
    global _MF_DIRECTION
    if _MF_DIRECTION is None:
        try:
            p = Path(__file__).parent / 'models' / 'money_flow_direction.json'
            _MF_DIRECTION = json.loads(p.read_text(encoding='utf-8'))
        except Exception:                                      # noqa: BLE001
            _MF_DIRECTION = {'cells': {}}
    cells = (_MF_DIRECTION or {}).get('cells') or {}
    fam = (cls.rsplit('_CONFIRMED', 1)[0].rsplit('_LEAN', 1)[0]
           .replace('_TRIPLE', ''))
    sc = ('TRIPLE' if '_TRIPLE_CONFIRMED' in cls
          else 'CONFIRMED' if '_CONFIRMED' in cls else 'LEAN')
    for key in (f'{sport}|{fam}|{sc}', f'{sport}|{fam}|ANY',
                f'{sport}|ANY|{sc}'):
        cell = cells.get(key)
        if cell and cell.get('direction') in ('FOLLOW', 'FADE'):
            return str(cell['direction']), {'cell': key, **cell}
    return 'NEUTRAL', {}


def _mf_runner():
    """Lazily build the RuleRunner for the direction shadow.

    Registered on first use with a deliberately high min_sample and
    promotion lift so the nightly auto-promoter in backtest_rules.py cannot
    flip this live off a point estimate — promotion here is a human call.
    """
    global _MF_RUNNER
    if _MF_RUNNER is not None:
        return _MF_RUNNER or None
    try:
        from rule_registry import RuleRunner, register_rule
        register_rule(
            'MONEY_FLOW_DIRECTION_BY_SPORT', 'money_flow',
            description=('Per-sport FOLLOW/FADE on line_movement_flags. '
                         'Money flow inverts between MLB and NCAAF '
                         '(SHARP_MOVE LEAN: MLB follow -24.2% / fade +12.4% '
                         'n=122, NCAAF follow +30.0% / fade -36.8% n=86).'),
            baseline_hit_rate=52.38, promotion_lift_pp=4.0,
            min_sample=400, mode='shadow')
        _MF_RUNNER = RuleRunner('MONEY_FLOW_DIRECTION_BY_SPORT')
    except Exception:                                          # noqa: BLE001
        _MF_RUNNER = False
    return _MF_RUNNER or None


def _flip_candidate(cand: str) -> Optional[str]:
    """HOME_ML <-> AWAY_ML, HOME_RL <-> AWAY_RL, OVER <-> UNDER."""
    if not cand:
        return None
    for a, b in (('HOME_', 'AWAY_'), ('AWAY_', 'HOME_')):
        if cand.startswith(a):
            return cand.replace(a, b, 1)
    return {'OVER': 'UNDER', 'UNDER': 'OVER'}.get(cand)


def _flag_to_candidate(market: str, side: str, invert: bool = False) -> Optional[str]:
    """Map (market, side, invert) → standardized candidate label."""
    side = side.upper()
    m = market.lower()
    if invert:
        side = {'HOME': 'AWAY', 'AWAY': 'HOME',
                'OVER': 'UNDER', 'UNDER': 'OVER'}.get(side, side)
    if m == 'ml':
        return f'{side}_ML' if side in ('HOME', 'AWAY') else None
    if m in ('rl', 'runline', 'spread'):
        return f'{side}_RL' if side in ('HOME', 'AWAY') else None
    if m == 'total':
        return side if side in ('OVER', 'UNDER') else None
    return None


# ═══════════════════════════════════════════════════════════════════════
# CORE: gather + score
# ═══════════════════════════════════════════════════════════════════════

_UFC_MAIN_ORDER: dict = {}


def _enrich_ctx_for_sport(sport: str, ctx: dict) -> dict:
    """Add sport-specific derived fields before signal evaluation.

    UFC: pull fighter stats from ufc_fighter_stats (SLpM, str_def, td_acc,
    td_def, total_fights) and flatten as ctx.slpm_a, ctx.str_def_a, etc.
    UFC signal_sources rows reference these directly, so this enrichment
    is what lets striking/grappling signals actually fire.
    """
    if sport.upper() != 'UFC' or not _SB:
        return ctx
    fa = ctx.get('fighter_a')
    fb = ctx.get('fighter_b')
    if not fa or not fb:
        return ctx
    enriched = dict(ctx)

    # ══ 2026-12-12 · RATE COLUMNS MOVED TO THE AS-OF PATH ══
    #
    # Two defects in the version this replaces, both silent.
    #
    # 1. It read every rate (slpm, str_acc, str_def, sapm, td_avg, td_acc,
    #    td_def) from ufc_fighter_stats, a CURRENT snapshot with no date
    #    bound — B29, the same leak that made ufc_v2_winner read 0.708 on
    #    test and 0.580 live. The snapshot is also frozen at 2026-04 for
    #    4,120 of 4,478 fighters, because --backfill-all only refreshes
    #    ESPN's ~345 ACTIVE athletes, so for anyone off the active roster
    #    these signals were firing on eight-month-old numbers.
    # 2. It matched on `ilike.%{last name}%` with `limit 1`. That is a coin
    #    flip whenever two fighters share a surname, and this table holds
    #    two Kopylovs — UfcFightDetail.tsx already carries a comment about
    #    exactly that. ufc_asof_rates.rates_for_name REFUSES an ambiguous
    #    name instead of picking one, and the declared DEFAULTS are used.
    #
    # Record and physical columns still come from the snapshot: total_wins,
    # finishing_rate, reach, height and stance are either static or
    # genuinely want today's value, and for a fighter on an upcoming card
    # the snapshot is fresh.
    #
    # Date: prefer the fight's own date so a historical re-score stays
    # as-of. Falling back to today is correct for a pre-fight run, which is
    # what this is in production.
    try:
        import ufc_asof_rates as _asof
        import datetime as _dtm
        _when = (ctx.get('game_date') or ctx.get('event_date')
                 or _dtm.date.today().isoformat())
        for suffix, name in (('a', fa), ('b', fb)):
            # rates_for_serving falls back to the snapshot ONLY for a bout
            # that has not happened and only when as-of history is thin
            # (< SERVE_FALLBACK_MIN_PRIOR). For a past event_date it is
            # pure as-of, so a historical re-score cannot leak.
            _r, _n, _src = _asof.rates_for_serving(_when, name=name)
            if _r is None:
                _r, _n, _src = dict(_asof.DEFAULTS), 0, 'defaults'
            enriched[f'_asof_src_{suffix}'] = _src
            # rates_pct, NOT the raw fractions: signal_sources conditions
            # are written against the snapshot's 0-100 percent scale
            # (`ctx.str_def_a >= 60`, `td_acc_a - td_def_b >= 20`). Writing
            # 0.556 there would not make ufc_str_def_a/_b and
            # ufc_td_edge_a/_b wrong, it would make them UNREACHABLE.
            for k, v in _asof.rates_pct(_r).items():
                enriched[f'{k}_{suffix}'] = v
            enriched[f'_asof_prior_{suffix}'] = _n
    except Exception:
        pass

    # ══ 2026-12-12 · MAIN EVENT IS max(fight_order), NOT fight_order 1 ══
    # ufc_card_scraper_v3 ~166: ESPN returns prelim->main order and
    # ufc_score_card writes `i + 1`, so the opener is 1 and the main event
    # is LAST. ufc_5rd_conditioning_a gated on `fight_order == 1` and so
    # selected the 3-round opener; measured over 400 days it fired once in
    # total and never on a real main event. condition_expr sees one row, so
    # the card-relative fact is precomputed here as it is in
    # backfill_signal_tiers. Cached per event_date: one extra read per card.
    try:
        _ev = ctx.get('event_date') or ctx.get('game_date')
        _fo = ctx.get('fight_order')
        if _ev and _fo is not None:
            _mx = _UFC_MAIN_ORDER.get(_ev, '_miss')
            if _mx == '_miss':
                _rr = requests.get(f'{_SB}/rest/v1/ufc_picks',
                                   headers=_H_READ,
                                   params={'event_date': f'eq.{_ev}',
                                           'select': 'fight_order',
                                           'order': 'fight_order.desc',
                                           'limit': '1'}, timeout=15)
                _j = _rr.json() if _rr.status_code in (200, 206) else []
                _mx = (_j[0].get('fight_order') if _j else None)
                _UFC_MAIN_ORDER[_ev] = _mx
            if _mx is not None:
                enriched['_is_main_event'] = bool(int(_fo) == int(_mx))
    except Exception:
        pass

    _SNAPSHOT_OK = ('total_wins', 'total_losses', 'wins_by_dec',
                    'finishing_rate', 'reach', 'height', 'stance')
    for suffix, name in (('a', fa), ('b', fb)):
        try:
            r = requests.get(f'{_SB}/rest/v1/ufc_fighter_stats',
                             headers=_H_READ,
                             params={'fighter_name': f'ilike.%{name.split(chr(32))[-1]}%',
                                     'select': ','.join(_SNAPSHOT_OK),
                                     'limit': '1'},
                             timeout=5)
            data = r.json() if r.status_code == 200 else []
            if data:
                for k, v in data[0].items():
                    enriched[f'{k}_{suffix}'] = v
        except Exception:
            pass
    return enriched


def _fade_consensus_ok(ctx: dict, source: dict, orig_side: str,
                        flipped_side: str, cls: str,
                        sport: str | None = None) -> bool:
    """Consensus check before emitting an auto-fade opinion.

    == 2026-11-29 · `sport` ADDED BECAUSE THE SIGN MAP IS PER SPORT ========
    Every spread comparison below used to be a bare `projected_spread +
    close_spread`, with a comment saying a sign convention could not be
    introduced because "this function takes no `sport`". It does now — the
    only call site is inside gather_opinions(sport, ctx), so `sport` was
    always one argument away.

    That unconditional sum is correct for NCAAF, NCAAB, NHL and MLB and
    WRONG for NFL and NBA, which need a subtraction (in opposite directions
    from each other). Measured against the correct per-sport formula, the
    spread vote below flipped to the OPPOSITE side on 151 of 314 NFL games
    and 122 of 302 NBA games, agreeing on only 23 of 314 in NFL. Both sports
    reach this code (nfl_game_context.py:1957, nba_game_context.py:608).

    The map, the measurements behind it and the self-test live in
    spread_convention.py. `sport=None` keeps the old behaviour OFF rather
    than guessing: an unknown sport abstains from the spread vote instead of
    casting a possibly-inverted one, because the original comment was right
    that a wrong vote is worse than no vote.

    The auto-fade mechanism flips an ANTI_VALIDATED signal from `orig_side`
    to `flipped_side` on the theory that a historically losing signal is
    actually a contrarian signal. But if Monte Carlo + market money + our
    own runs projection all AGREE with `orig_side` by a meaningful margin,
    the auto-fade is fighting live model consensus. Suppress the flip in
    those cases — the audit called this out as the mechanism that produced
    Rockies UNDER PRIME 97 while jerry_pred=12.15 and MC 70% OVER.

    Returns True if the fade is allowed to emit; False to suppress.

    Rule: block the flip if ≥2 of {MC, OC money%, jerry_pred vs line}
    agree with orig_side by ≥15pp / 1.5 units. If ctx signals are missing
    we allow the flip (backward compatibility for sports where these
    fields aren't populated).

    2026-08-26 EXCEPTION: if a compound signal (jerry_panel_agree_over_fade,
    jerry_proj_agree_home_ml_fade, etc.) is present in the same market
    with a VALIDATED tier from empirical grading, it OVERRIDES the block —
    that pattern historically fades exactly this consensus. Prevents
    ensemble from ignoring proven fade patterns just because live models
    happen to agree with the consensus that historically loses.
    """
    # Compound-fade override: check if any of the seeded fade patterns
    # would fire on this game. Signal_key convention is *_fade — the seed
    # is present in signal_registry with real hit_rate; if hit_rate is
    # >=0.60 with n>=15, respect it as override.
    #
    # We check by looking at ctx flags for jerry+panel agree over,
    # jerry+proj home spread agree, etc. — signals that specifically
    # exist to fade this exact consensus type.
    try:
        market_lower = None
        if orig_side in ('OVER', 'UNDER'): market_lower = 'total'
        elif orig_side in ('HOME_ML', 'AWAY_ML'): market_lower = 'ml'
        elif orig_side in ('HOME_RL', 'AWAY_RL'): market_lower = 'rl'

        if market_lower == 'total' and orig_side == 'OVER':
            # Any of jerry+panel, jerry+panel+MC over-agreement means
            # a proven fade signal wants UNDER. Let the fade emit.
            ct = ctx.get('close_total')
            jp = ctx.get('jerry_pred_total')
            pp = ctx.get('panel_implied_total')
            if ct is not None and jp is not None and pp is not None:
                try:
                    if (float(jp) - float(ct) > 0.5 and
                            float(pp) - float(ct) > 0.5):
                        return True  # compound fade active, allow flip
                except (TypeError, ValueError):
                    pass
        # 2026-11-29: `jerry_pred_spread` is an MLB-ONLY column — verified
        # absent from nfl/ncaaf/nba/ncaab/nhl_game_context, so both branches
        # below are unreachable outside MLB and have been since they were
        # written ([[feedback_absent_key_makes_a_gate_dead]]).
        # audit_fade_consensus_gate.py:42 already recorded this for NCAAF.
        # Left in place rather than deleted (nothing gets retired), but the
        # spread term now goes through the per-sport sign map so that if the
        # column is ever populated for another sport this does not silently
        # become the inverted-vote bug a second time.
        if market_lower in ('ml', 'rl') and orig_side in ('HOME_ML', 'HOME_RL'):
            js = ctx.get('jerry_pred_spread'); ps = ctx.get('projected_spread')
            cs = ctx.get('close_spread')
            if js is not None and ps is not None and cs is not None:
                try:
                    _lh_proj = _lean_home(sport, ps, cs)
                    # jerry_pred_spread shares projected_spread's convention
                    # on MLB (both home margins, game_context.py:14).
                    _lh_jerry = _lean_home(sport, js, cs)
                    if (_lh_jerry is not None and _lh_proj is not None
                            and _lh_jerry > 0.5 and _lh_proj > 0.5):
                        return True  # jerry_proj home consensus historically fades
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass

    market = None
    if orig_side in ('OVER', 'UNDER'): market = 'total'
    elif orig_side in ('HOME_ML', 'AWAY_ML'): market = 'ml'
    elif orig_side in ('HOME_RL', 'AWAY_RL'): market = 'rl'
    if not market:
        return True  # unknown market, allow

    votes_for_orig = 0
    votes_checked = 0

    # 2026-10-10 · THE MC KEY NAMES WERE WRONG FOR EVERY SPORT BUT MLB, so
    # this voter has never voted on football. Measured key names:
    #     MLB    mc_p_home_win / mc_p_away_win · mc_p_over / mc_p_under
    #     NCAAF  mc_p_home     / mc_p_away     · mc_p_over_line
    #     NFL    mc_p_home     / mc_p_away     · mc_p_over_line
    #     NHL    mc_p_home                     · mc_p_over
    # The code below asked only for the MLB spellings, so on a real NCAAF row
    # with mc_p_home = 0.75 the lookup returned None, votes_checked stayed at
    # 1 (OddsCrowd alone), the `votes_checked >= 2` test could never pass and
    # the function returned True — flip ALLOWED — on every market. Verified
    # against three real 2026-10-10 context rows carrying full MC and OC data:
    # HOME_RL, HOME_ML and AWAY_ML were all ALLOWED. The guard that exists to
    # stop the engine flipping away from its own consensus has never blocked
    # a football flip in production.
    # 1) Monte Carlo agreement with orig_side
    mc = ctx.get('mc_probabilities') if isinstance(ctx.get('mc_probabilities'), dict) else None

    def _mc_p(*names):
        for n in names:
            v = (mc or {}).get(n)
            if v is not None:
                return v
        return None

    if mc:
        try:
            if market == 'total':
                p = (_mc_p('mc_p_over', 'mc_p_over_line')
                     if orig_side == 'OVER' else _mc_p('mc_p_under'))
                if p is None and orig_side == 'UNDER':
                    # Football stores only the OVER probability.
                    _o = _mc_p('mc_p_over', 'mc_p_over_line')
                    p = (1.0 - float(_o)) if _o is not None else None
                if p is not None:
                    votes_checked += 1
                    if float(p) >= 0.575:  # +15pp over 42.5% breakeven for MC probability
                        votes_for_orig += 1
            elif market == 'ml':
                p = (_mc_p('mc_p_home_win', 'mc_p_home')
                     if orig_side == 'HOME_ML'
                     else _mc_p('mc_p_away_win', 'mc_p_away'))
                if p is not None:
                    votes_checked += 1
                    if float(p) >= 0.575:
                        votes_for_orig += 1
            elif market == 'rl':
                # 2026-10-10: an rl arm, which this branch never had. Uses
                # the EXPLICIT cover probabilities where the sport publishes
                # them — MLB writes mc_p_home_covers / mc_p_away_covers, and
                # because the key names name the side there is no spread sign
                # convention to get wrong. Football does not publish them
                # (NCAAF/NFL mc_probabilities carry only mc_p_home/mc_p_away,
                # mc_expected_margin, mc_stddev_margin), so for football this
                # arm simply does not vote and the projection voter added
                # below is what gives rl its second opinion. Deliberately NOT
                # deriving a cover probability from expected_margin/stddev
                # here: that needs the per-sport spread sign and this function
                # takes no `sport`, and a sign error would make the guard
                # block the WRONG side.
                p = (_mc_p('mc_p_home_covers') if orig_side == 'HOME_RL'
                     else _mc_p('mc_p_away_covers'))
                if p is not None:
                    votes_checked += 1
                    if float(p) >= 0.575:
                        votes_for_orig += 1
        except (TypeError, ValueError):
            pass

    # 2) OddsCrowd money% agreement with orig_side
    oc = ctx.get('oddscrowd_snapshot') if isinstance(ctx.get('oddscrowd_snapshot'), dict) else None
    if oc:
        seg = oc.get(market) if isinstance(oc.get(market), dict) else None
        if seg and seg.get('pick'):
            try:
                oc_side_raw = str(seg.get('pick', '')).upper()
                oc_money = float(seg.get('money') or 0)
                oc_matches_orig = (
                    (market == 'total' and oc_side_raw == orig_side) or
                    (market in ('ml', 'rl') and (
                        (oc_side_raw == 'HOME' and orig_side.startswith('HOME')) or
                        (oc_side_raw == 'AWAY' and orig_side.startswith('AWAY'))
                    ))
                )
                if oc_matches_orig:
                    votes_checked += 1
                    if oc_money >= 65:  # sharp/public 65%+ on orig side
                        votes_for_orig += 1
                else:
                    votes_checked += 1  # OC votes for flipped, count against
            except (TypeError, ValueError):
                pass

    # 3) Jerry projected total vs close_total (for total market only)
    if market == 'total':
        try:
            jpred = ctx.get('jerry_pred_total')
            cline = ctx.get('close_total')
            if jpred is not None and cline is not None:
                diff = float(jpred) - float(cline)
                votes_checked += 1
                if orig_side == 'OVER' and diff >= 1.5:
                    votes_for_orig += 1
                elif orig_side == 'UNDER' and diff <= -1.5:
                    votes_for_orig += 1
        except (TypeError, ValueError):
            pass

    # 4) 2026-10-10 · OUR OWN PROJECTION vs the close — the voter that gives
    # SPREAD picks a second opinion.
    #
    # Before this, `rl` had exactly ONE voter that could ever be checked
    # (OddsCrowd): the MC branch has no rl arm and the Jerry branch is
    # totals-only. So `votes_checked >= 2` was unreachable on a spread pick
    # and the guard could not fire no matter how strongly our models agreed.
    # Spreads are the bulk of the NCAAF board, so that was most of the
    # football slate.
    #
    # SIGN SAFETY — 2026-11-29, THE FIX THAT SHOULD HAVE BEEN HERE.
    # This block used to read: "Rather than introduce a sign convention this
    # function does not currently know (it takes no `sport`), this reuses the
    # EXACT `projected_spread + close_spread` idiom ... A sign error here
    # would make the guard block the WRONG side, which is worse than it not
    # firing."
    #
    # The reasoning about severity was right and the conclusion was wrong.
    # `ps + cs` is NOT a sport-neutral idiom — it is NCAAF/NCAAB/NHL/MLB's
    # formula. NFL stores close_spread as a home MARGIN and NBA stores
    # projected_spread as a home HANDICAP, so both need a subtraction, in
    # opposite directions. Measured: this vote landed on the OPPOSITE side
    # on 151 of 314 NFL games and 122 of 302 NBA games, and the wrong form
    # correlates +0.94 (NFL) / +0.95 (NBA) with the LINE — so it was not
    # measuring model-vs-market at all, it was voting for whichever team was
    # favoured. Exactly the "blocks the WRONG side" failure the old comment
    # warned about.
    #
    # `sport` is now a parameter and the map lives in spread_convention.py
    # with its measurements and a self-test. An unknown sport abstains.
    #
    # Threshold 1.5 points mirrors the 1.5-unit bar the jerry_pred_total
    # voter uses, rather than inventing a new one.
    if market in ('ml', 'rl') and orig_side in ('HOME_ML', 'HOME_RL',
                                                'AWAY_ML', 'AWAY_RL'):
        try:
            ps = ctx.get('projected_spread')
            cs = ctx.get('close_spread')
            # >0 = our number likes HOME by that many points more than the
            # market. None when the sport is unmapped or either input is
            # missing, and then no vote is cast at all.
            lean_home = _lean_home(sport, ps, cs)
            if lean_home is not None:
                votes_checked += 1
                if orig_side.startswith('HOME') and lean_home >= 1.5:
                    votes_for_orig += 1
                elif orig_side.startswith('AWAY') and lean_home <= -1.5:
                    votes_for_orig += 1
        except (TypeError, ValueError):
            pass

    # Block the flip when ≥2 signals side with orig_side. Requires at
    # least 2 votes checked so single-signal cases don't false-positive.
    if votes_checked >= 2 and votes_for_orig >= 2:
        return False
    return True


def gather_opinions(sport: str, ctx: dict) -> list[Opinion]:
    """Iterate all enabled signal_sources for the sport, evaluate each
    against ctx (or dispatch to handler), return every Opinion emitted."""
    sources = _load_sources(sport)
    if not sources:
        return []
    # Enrich ctx with sport-specific derived fields (fighter stats for UFC etc.)
    ctx = _enrich_ctx_for_sport(sport, ctx)
    # ══ 2026-10-03 · THE SPORT HAS TO REACH THE HANDLERS ══
    # _handler_external read `ctx.get('sport') or 'MLB'`, and NO game_context
    # table has a `sport` column — verified on all six. So every handler-based
    # signal believed every game was MLB, in every sport. Consequences, all
    # user-visible: external track records were looked up against the source's
    # MLB record, _market_label printed "RL" on NFL/NCAAF cards, and the
    # cold-source fade-flip was decided on an MLB hit rate.
    #
    # It also explains why the 2026-09-26 fix for "RL is the run line in an
    # NCAAF read" never took: the label map was right, the sport fed into it
    # was always 'MLB'. A correct lookup table cannot save a wrong key.
    ctx = {**ctx, 'sport': sport}
    ctx_attr = AttrDict(ctx)
    out: list[Opinion] = []

    for source in sources:
        cls = source.get('class', '')
        # Handler-based
        if cls in HANDLERS:
            try:
                out.extend(HANDLERS[cls](source, ctx))
            except Exception:
                pass
            continue

        # Expression-based
        condition = source.get('condition_expr', '')
        # ══ 2026-10-28 · NAME THE SIGNAL IN THE EVAL LOG ══
        # signal_expr swallowed every exception and said nothing, so a
        # swallowed NameError looked exactly like an honestly-false
        # condition. It hid isinstance(x, dict) -- isinstance whitelisted,
        # dict not -- in 17 enabled signals across all six sports. The label
        # is what makes the new report actionable rather than just noisy.
        _lbl = source.get('signal_key') or '?'
        if not evaluate_bool(condition, ctx_attr, label=_lbl):
            continue

        side = evaluate_str(source.get('side_expr', ''), ctx_attr, label=_lbl)
        if not side:
            continue

        strength = evaluate_float(source.get('strength_expr', '0.5'), ctx_attr,
                                  default=0.5, label=_lbl)
        if strength <= 0:
            continue

        hr, n, tier, _reg = _resolve_weight_row(source)
        _price_be = _price_bar_of(_reg)
        _manual_w = _manual_weight_of(_reg)
        is_recent = _is_recent_signal(source)
        prose = render_prose(source.get('display_prose_template') or '', ctx_attr)

        # 2026-08-20: ANTI_VALIDATED FADE mode. Signals with proven fade
        # edge (hr well below breakeven with meaningful n) are inverted
        # instead of being zeroed out — we bet the OTHER side. Example:
        # home_ats_hot_at_home fires on side=HOME_RL with hr=37.3% n=59.
        # Prior behavior: edge_weight returned 0, signal contributed
        # nothing. Now: flip side to AWAY_RL, use fade_hr = 1 - hr = 62.7%,
        # tier promoted to VALIDATED so edge_weight assigns real weight.
        # This exploits real edges the ensemble was silently discarding.
        # Guard: only flip when n >= 25 AND hr <= 0.47 — thin-sample fades
        # aren't reliable enough to bet, and marginal negatives (48-52%)
        # aren't clear edges.
        #
        # 2026-08-23 double-fade guard. Surfaced by user's audit of tonight's
        # PRIME MLs: h2h_home_dominant_fade__fade was firing HOME_ML +0.14
        # on Marlins/Dodgers. Chain was:
        #   1. base h2h_home_dominant (HOME_ML)
        #   2. manual h2h_home_dominant_fade (AWAY_ML, already the correct
        #      contrarian bet, registered ANTI_VALIDATED @ 45%)
        #   3. auto-fade sees (2) is ANTI → creates *_fade__fade (HOME_ML)
        # Result: the fade of a fade lands back on the ORIGINAL side, silently
        # propping up chalk conviction. Fix: skip auto-fade for signals whose
        # key already ends in '_fade' (or '__fade'). The manual fade was
        # intentional; if it too is ANTI_VALIDATED, edge_weight returns 0
        # (line 420) and the opinion contributes nothing — which is the right
        # answer for a signal that has no edge in either direction.
        _sk = source.get('signal_key', '') or ''
        if _sk.endswith('_fade') or _sk.endswith('__fade'):
            pass  # don't auto-fade a fade — falls through to zero-weight emit
        elif tier == 'ANTI_VALIDATED' and hr is not None and n >= 25 and hr <= 0.47:
            # 2026-08-26 UFC gap fix: fight market was missing from flip_map,
            # so every ANTI signal on a UFC card silently emitted zero-weight
            # instead of flipping to the other fighter.
            flip_map = {'HOME_ML':'AWAY_ML','AWAY_ML':'HOME_ML',
                        'HOME_RL':'AWAY_RL','AWAY_RL':'HOME_RL',
                        'OVER':'UNDER','UNDER':'OVER',
                        'FIGHTER_A_ML':'FIGHTER_B_ML','FIGHTER_B_ML':'FIGHTER_A_ML'}
            flipped_side = flip_map.get(side)
            if flipped_side is None:
                # New market label added to CANDIDATES_BY_MARKET without
                # updating flip_map. Log so this can't recur silently.
                print(f'⚠ auto-fade: unrecognized side {side!r} for signal '
                      f'{source.get("signal_key")} — flip_map needs updating')
            if flipped_side and _fade_consensus_ok(ctx, source, side,
                                                   flipped_side, cls, sport):
                fade_hr = 1.0 - hr
                # Promote to VALIDATED if fade edge is meaningful (>= 55%)
                # AND sample is decent, else DISCOVERY.
                fade_tier = 'VALIDATED' if (fade_hr >= 0.55 and n >= 50) else 'DISCOVERY'
                # 2026-09-17 fade prose fix (Andy audit: Syracuse@Pitt read
                # "Under 51.5: Fade: Model sees 54.01 vs market 51.50" was
                # backwards — pick is UNDER but sub argues the OVER case).
                # Prior template quoted the ORIGINAL signal's prose verbatim
                # with a "Fade:" prefix. Users read it as "we picked X but
                # the reasoning here argues for Y." Rewrite to lead with the
                # fade CONCLUSION instead of the original signal claim.
                pct = int(round(fade_hr * 100))
                # Side-aware narrative: what direction is the fade going TO?
                side_narrative = {
                    'OVER':      'Historical trend: similar model-lows hit OVER',
                    'UNDER':     'Historical trend: similar model-highs hit UNDER',
                    'HOME_ML':   'Historical trend: similar spots hit HOME ML',
                    'AWAY_ML':   'Historical trend: similar spots hit AWAY ML',
                    'HOME_RL':   'Historical trend: similar spots hit HOME +pts',
                    'AWAY_RL':   'Historical trend: similar spots hit AWAY +pts',
                }.get(flipped_side, 'Historical trend fades this signal')
                # 2026-09-26: two different fade signals produced the SAME
                # generic label with different rates, so a card read
                # "similar spots hit HOME +pts 61% (n=64) · similar spots
                # hit HOME +pts 57% (n=107)" back to back — identical claim,
                # two answers. They are genuinely different cohorts; the
                # label just never said which. Name the cohort so the two
                # lines are distinguishable, and so a real duplicate can be
                # collapsed downstream by exact match.
                _cohort = _humanize_signal_key(source['signal_key'])
                fade_prose = (f'{side_narrative} {pct}% of the time '
                              f'(n={n}{", " + _cohort if _cohort else ""})')
                out.append(Opinion(
                    signal_key=f'{source["signal_key"]}__fade',
                    signal_class=cls,
                    side=flipped_side, strength=strength,
                    hit_rate=fade_hr, sample_n=n, tier=fade_tier,
                    display_prose=fade_prose, is_recent=is_recent,
                    # price_be deliberately NOT carried over. The stored bar
                    # is the mean breakeven of the prices THIS signal fired
                    # at -- i.e. of the side being faded. The fade bets the
                    # other side, which is priced differently, and a bar is
                    # not symmetric about 0.5: fading a -250 favourite buys
                    # a +210 dog, bar 32%, not 71%. Reusing it would judge
                    # the dog against the favourite's bar and zero every
                    # fade -- the only profitable surface we have
                    # ([[feedback_check_which_side_a_column_indexes]]).
                    # None = keep the flat market bar, as today.
                ))
                continue  # skip emitting the original (zero-weight) opinion

        out.append(Opinion(
            price_be=_price_be,
            manual_weight=_manual_w,
            signal_key=source['signal_key'],
            signal_class=cls,
            side=side, strength=strength,
            hit_rate=hr, sample_n=n, tier=tier,
            # 2026-09-16 humanize the signal_key fallback. Prior code fell
            # back to the raw signal_key, then _compose_ensemble_sub
            # applied .capitalize() → primary_play sub read as
            # "NO +8.5: Nfl_away_spread_edge_panel" leaking internal
            # naming through to users. Now: strip sport prefix, replace
            # underscores with spaces, sentence-case. Same signal
            # identity, readable prose.
            display_prose=prose or _humanize_signal_key(source['signal_key']),
            is_recent=is_recent,
        ))
    return out


# 2026-09-16 signal_key → reader-friendly prose fallback.
# Called when display_prose_template is null so the primary_play sub
# text doesn't leak raw underscored uppercased signal_key strings.
def _humanize_signal_key(key: str) -> str:
    if not key: return ''
    s = key
    # Strip sport prefix (nfl_, ncaaf_, mlb_, nba_, nhl_, ncaab_, ufc_)
    for pfx in ('nfl_', 'ncaaf_', 'mlb_', 'nba_', 'nhl_', 'ncaab_', 'ufc_'):
        if s.lower().startswith(pfx):
            s = s[len(pfx):]
            break
    # Common suffix normalize
    s = s.replace('_panel', ' (panel)').replace('_lens', ' (lens)')
    # 2026-09-26: a trailing numeric pair is a RANGE, not two words.
    # heavy_home_dog_7_13 was humanising to "Heavy home dog 7 13", which
    # reads as a typo in user prose where it now appears as the cohort
    # name distinguishing two otherwise identical trend lines.
    import re as _re
    s = _re.sub(r'_(\d+)_(\d+)$', r'_\1-\2', s)
    s = s.replace('_', ' ').strip()
    # Sentence case
    if s and s[0].isalpha():
        s = s[0].upper() + s[1:]
    return s


# == 2026-10-30 . THE SPREAD FAVOURITE IS THE MEASURED LOSER ===============
# ANDY has asked repeatedly why every surface lands on favourites. The
# chooser is part of it, but the chooser is NOT the fixable part: ranked by
# raw conviction it prefers the moneyline, and measured per (sport, market)
# on graded receipts the moneyline is genuinely the BEST market in MLB
# (+9.67pp n=190), NFL (+6.33pp n=38) and NHL (+1.46pp n=202). Normalising
# the chooser's scale alone would have pushed NFL from its +6.33pp market
# into its -8.48pp one on 8 games and NCAAF on 48. Measured, that is worse.
#
# The real split is not ML-vs-spread, it is WHICH SIDE of the spread.
# Graded spread receipts since the 2026-09-19 pricing floor, by side:
#
#   scope        side        W-L     hit%    BE%     edge      ROI
#   pooled       DOG         81-66   55.10%  52.83%  +2.27pp   +4.75%
#   pooled       FAVOURITE  105-113  48.17%  52.11%  -3.95pp   -8.09%
#   NFL          FAVOURITE   10-17   37.04%  52.56% -15.52pp  -29.17%
#   NCAAF        FAVOURITE   66-72   47.83%  52.61%  -4.78pp   -9.46%
#   NHL          FAVOURITE   12-15   44.44%  48.58%  -4.13pp  -11.10%
#   NBA          FAVOURITE   13-9    59.09%  53.34%  +5.76pp   +9.36%  <- POSITIVE
#
# So NFL's spread market reading -8.48pp overall is ENTIRELY its
# favourites; NFL spread DOGS are +4.66pp.
#
# WHY THIS REFUSES THE FAVOURITE RATHER THAN PROMOTING THE DOG
# The favourite side is negative in EVERY half of every sport below
# (NFL -21.95 then -9.55; NCAAF -6.49 then -3.08; NHL -3.20 then -5.00),
# while the DOG side FAILS split-half (-1.15pp then +5.65pp) -- its edge
# sits entirely in the recent half. Removing an unearned loser needs no new
# claim; asserting the dog is a winner does, and the data will not carry it
# (feedback_signal_needs_a_direction_control). A spread has two sides, so
# the dog follows mechanically from the refusal without us claiming it.
#
# NBA IS DELIBERATELY ABSENT: its spread favourites measured +5.76pp, the
# opposite direction, and gating a sport against its own measurement is how
# feedback_tier_mix_reverses_the_sign happened. MLB has n=4 per side -- too
# few to gate either way.
# == 2026-10-30 . THE CHOOSER RANKED MARKETS ON A SCALE, NOT A RECORD =====
# `top_market = max(eligible, key=conviction)` compares convictions ACROSS
# markets, and conviction does not mean the same thing in each. Measured
# from _ensemble_all_markets over 09-15..10-30:
#
#   sport   market   p25  p50  p75  p90  max
#   NCAAF   ml        67   80   88   96  100
#   NCAAF   rl        51   53   55   56   65     <- ml MEDIAN is above rl MAX
#   NFL     ml        52   59   75   77   88
#   NFL     rl        52   53   54   55   59
#   NHL     ml        53   54   59   68   78
#   NHL     rl        53   54   55   55   56
#   NBA     ml        51   52   52   54   67
#   NBA     rl        52   52   53   53   56
#
# An NCAAF spread opinion can therefore NEVER outrank a moneyline one, and
# it shows: ML won 124 of 131 NCAAF tie-breaks (95%), NFL 56%, NHL 54%,
# NBA 61%. Same class as TIER_THRESHOLDS_BY_SPORT above -- one absolute
# number compared across incompatible scales.
#
# NORMALISING THE SCALE ALONE WAS MEASURED AND REJECTED. Ranking by
# within-market percentile moved NFL off ml onto rl on 8 games and NCAAF on
# 48 -- and at the time NFL rl was -8.48pp against ml +6.33pp, so the
# "unbiased" chooser was measurably worse. A scale fix that ignores which
# market actually WINS is not a fix.
#
# So the chooser ranks on the RECORD. Graded receipts since the 09-19
# pricing floor, hit% minus break-even, per (sport, market):
#
#   sport   ml                rl                  total
#   MLB     +9.67pp n=190     (n<15)              -7.56pp n=91
#   NFL     +6.33pp n=38      -8.48pp n=72 *      (barred)
#   NCAAF   -1.99pp n=158     -2.60pp n=258 *     -9.81pp n=31
#   NHL     +1.46pp n=202     -5.52pp n=30 *      +3.43pp n=33
#   NBA     -1.82pp n=44      +2.34pp n=27        -3.89pp n=33
#
# (*) those rl figures POOL both sides. Split by side, the favourite is the
# whole loss and SPREAD_FAV_REFUSED below now removes it, so the rl market
# these weights describe is dog-only going forward: NFL dogs +4.66pp n=35,
# NCAAF dogs +2.74pp n=103. The rl entries here use the DOG figure for the
# two sports where the favourite is refused, because that is the market the
# chooser can now actually select.
#
# Conviction still decides WITHIN a market. It is only barred from deciding
# BETWEEN them, which is the comparison it was never calibrated for.
#
# A (sport, market) with no entry falls back to raw conviction -- the old
# behaviour -- rather than being assumed good or bad. MLB rl has n=4.
MARKET_EDGE_PP = {
    'MLB':   {'ml': +9.67, 'total': -7.56},
    'NFL':   {'ml': +6.33, 'rl': +4.66},
    'NCAAF': {'ml': -1.99, 'rl': +2.74, 'total': -9.81},
    'NHL':   {'ml': +1.46, 'rl': -5.52, 'total': +3.43},
    'NBA':   {'ml': -1.82, 'rl': +2.34, 'total': -3.89},
}

def _market_rank_key(sport: str, market: str, conviction) -> tuple:
    """Sort key for choosing BETWEEN markets: record first, then conviction.

    Ranks on the measured edge point estimate. An earlier version bucketed
    edges onto a 2pp grid so that near-equal markets would "tie" and let
    conviction decide -- but a fixed grid cannot express "within 2pp of each
    other", and NFL's ml (+6.33) and rl (+4.66), 1.67pp apart, landed in
    different buckets anyway. The comment claimed a tie the code did not
    deliver, which is feedback_comment_asserting_a_measurement, so the
    bucketing is gone rather than left to mislead.

    What this means in practice: where two markets' edges are close, the
    larger point estimate wins even though the difference is inside noise on
    n=30-70 (NFL ml n=38 vs rl n=35). That is a real limitation, not a
    hidden one -- it is simply the least arbitrary order available, and it
    is strictly better than the raw-conviction comparison it replaces,
    which was ordering markets by an uncalibrated scale.

    Conviction still decides WITHIN a market, and for any (sport, market)
    with no measured entry it decides alone -- the legacy behaviour.
    """
    try:
        conv = float(conviction)
    except (TypeError, ValueError):
        conv = 0.0
    tbl = MARKET_EDGE_PP.get(str(sport or '').upper())
    if not tbl or market not in tbl:
        return (0.0, conv)          # unmeasured -> legacy conviction order
    return (tbl[market], conv)


SPREAD_FAV_REFUSED = {
    'NFL':   'spread favourites -15.52pp, ROI -29.17% on n=27, both halves',
    'NCAAF': 'spread favourites -4.78pp, ROI -9.46% on n=138, both halves',
    'NHL':   'puckline favourites -4.13pp, ROI -11.10% on n=27, both halves',
}


def _home_is_favourite(sport: str, ctx: dict):
    """True/False, or None when the line cannot be resolved.

    Uses the per-sport sign convention already proven in this module's
    top-pick gate: NFL flips to nflverse (positive close_spread = home
    FAVOURITE) while NCAAF/NBA/NHL keep a handicap (negative = home fav).
    Measured against results at 44/0 and 287/10 on those two formulas, so
    getting it backwards would refuse exactly the dogs we want to keep.
    A sport or a row we cannot resolve returns None and is left alone.
    """
    sp = str(sport or '').upper()
    raw = ctx.get('close_spread')
    if raw is None and sp == 'NHL':
        for k in ('close_puckline_home', 'close_puckline'):
            if ctx.get(k) is not None:
                raw = ctx.get(k)
                break
    try:
        cs = float(raw)
    except (TypeError, ValueError):
        return None
    if cs == 0:
        return None
    home_line = cs if sp == 'NCAAF' else -cs
    return home_line < 0


def _score_market(market: str, opinions: list[Opinion], ctx: dict,
                   lean_override: Optional[float] = None,
                   sport: Optional[str] = None) -> MarketDecision:
    """Score one market (ml/rl/total) from the opinion pool.
    Filters opinions to those relevant to this market's candidates.

    lean_override: when set, raises the LEAN min_score threshold. Used
    by soft_tighten status when ensemble is on a cold streak."""
    candidates = CANDIDATES_BY_MARKET[market]

    # The spread favourite is refused where it is MEASURED negative in both
    # halves -- see SPREAD_FAV_REFUSED. Dropping the candidate (rather than
    # capping the tier afterwards) means the dog wins the market by default,
    # which is the mechanical consequence of the refusal and not a separate
    # claim that dogs win.
    _fav_note = None
    if market == 'rl' and str(sport or '').upper() in SPREAD_FAV_REFUSED:
        _hf = _home_is_favourite(sport, ctx)
        if _hf is not None:
            _fav_side = 'HOME_RL' if _hf else 'AWAY_RL'
            if _fav_side in candidates:
                candidates = [c for c in candidates if c != _fav_side]
                _fav_note = (f'{_fav_side} refused: '
                             f'{SPREAD_FAV_REFUSED[str(sport).upper()]}')

    market_ops = [op for op in opinions if op.side in candidates]

    if not market_ops:
        return _no_pick(market, ctx)

    # Aggregate per candidate
    per_side: dict[str, list[Contribution]] = defaultdict(list)
    # == LIVE 2026-10-28 . A SIGNAL MUST BEAT ITS OWN SIDE ==============
    # Shadowed since 08-26 because only NFL and NCAAF had measured
    # baselines and "a weight change moves every published pick". Both
    # halves of that are now settled: all five sports are measured (full
    # results history, Wilson 95% -- see _SIDE_BASELINE), and the board
    # effect was measured on every sport before flipping it:
    #
    #   NBA 10-28, NHL 10-28, MLB 10-28, NCAAF 10-31, NFL 11-01
    #   -> ZERO side changes on any board. Convictions on favourite picks
    #      come down 0-2 points (NCAAF UNLV 98->97, Oregon 82->81; NFL DAL
    #      85->84, BUF 86->84, WAS 82->81), which is the correct direction.
    #
    # Why it matters even though today's effect is small: it can only
    # discount a signal that HAS a measured rate, and NBA/NHL have none yet
    # (0 of 32, 0 of 38). Turning it on NOW means their weights are judged
    # against the one-word rule from the first graded sample, instead of
    # entrenching the favourite tilt first and being corrected after. A
    # blind bet on home already returns 53.5-57.6% by sport, so raw hit
    # rate REWARDS pointing at favourites.
    #
    # REVERT is one env var: ENSEMBLE_SIDE_BASELINE=0
    _use_side_base = os.environ.get('ENSEMBLE_SIDE_BASELINE', '1') != '0'
    # ══ 2026-11-25 · THE PRICE BAR, OFF / SHADOW / ON ══
    # `shadow` computes both weights and records the delta without changing
    # a single pick, so the rescoring can be measured on live slates before
    # it reaches a card -- the same way ENSEMBLE_SIDE_BASELINE was landed
    # ([[feedback_suppression_gate_needs_shadow]]).
    _pb_mode = _PRICE_BAR_MODE
    _mw_on = _MANUAL_WEIGHT_MODE in ('1', 'on', 'true')
    _pb_on = _pb_mode in ('1', 'on', 'true')
    _pb_shadow = _pb_mode == 'shadow'
    for op in market_ops:
        _base = (side_baseline(sport, market, op.side)
                 if _use_side_base else None)
        _flat = market_breakeven(market)
        _w_flat = edge_weight(op.hit_rate, op.sample_n, op.tier,
                              is_recent=op.is_recent, baseline=_base,
                              breakeven=_flat)
        w = _w_flat
        if (_pb_on or _pb_shadow) and op.price_be is not None:
            _w_price = edge_weight(op.hit_rate, op.sample_n, op.tier,
                                   is_recent=op.is_recent, baseline=_base,
                                   breakeven=op.price_be)
            if abs(_w_price - _w_flat) > 1e-9:
                _PRICE_BAR_SHADOW.append({
                    'sport': sport, 'market': market,
                    'game_id': ctx.get('game_id'),
                    'signal_key': op.signal_key, 'side': op.side,
                    'n': op.sample_n, 'hit_rate': op.hit_rate,
                    'flat_be': _flat, 'price_be': op.price_be,
                    'w_flat': _w_flat, 'w_price': _w_price,
                })
            if _pb_on:
                w = _w_price
        # ══ 2026-11-26 · A HAND-SET WEIGHT, LAST WORD BUT NOT EVERY WORD ══
        # Applied AFTER the price bar so an override is the final say on
        # the weight -- that is the whole point of a lever. Two things it
        # deliberately does NOT override:
        #
        #   ANTI_VALIDATED. edge_weight hard-zeros a signal measured to be
        #   actively wrong, and a hand number must not outrank that. The
        #   case this lever exists for is a signal the measurement cannot
        #   SEE -- NCAAB h2h at n<=7 sitting on the 0.20 unmeasured floor
        #   -- not one measured and refuted. Letting it through is
        #   [[feedback_unmeasured_signal_must_not_outweigh_measured]],
        #   which has cost money here before. Refusals are RECORDED, not
        #   dropped, so the audit can show Andy a lever he set that is
        #   not firing ([[feedback_a_lens_can_be_dark_behind_a_404]]).
        #
        #   THE FADE. A faded opinion never carries manual_weight,
        #   because the fade bets the OTHER side -- the same reason it
        #   does not inherit price_be
        #   ([[feedback_check_which_side_a_column_indexes]]).
        if _mw_on and op.manual_weight is not None:
            if op.tier == 'ANTI_VALIDATED':
                _MANUAL_WEIGHT_APPLIED.append({
                    'sport': sport, 'market': market,
                    'signal_key': op.signal_key, 'side': op.side,
                    'w_measured': w, 'w_manual': op.manual_weight,
                    'applied': False, 'why': 'ANTI_VALIDATED',
                })
            else:
                _MANUAL_WEIGHT_APPLIED.append({
                    'sport': sport, 'market': market,
                    'signal_key': op.signal_key, 'side': op.side,
                    'w_measured': w, 'w_manual': op.manual_weight,
                    'applied': True, 'why': '',
                })
                w = op.manual_weight
        if w == 0 and op.strength == 0:
            continue
        c = Contribution(
            signal_key=op.signal_key, signal_class=op.signal_class,
            side=op.side, weight=w, strength=op.strength, n=op.sample_n,
            contribution=round(w * op.strength, 4),
            display_prose=op.display_prose,
            hit_rate=op.hit_rate,  # 2026-08-31: for 2u LOCK stake gate
            tier=op.tier,          # 2026-09-03: for signal-quality gate
        )
        per_side[op.side].append(c)

    if not per_side:
        return _no_pick(market, ctx)

    # 2026-09-03 INTRA-CLASS FAMILY DEDUP — signals measuring the SAME
    # underlying info shouldn't be counted as independent votes. Root
    # cause of NCAAF 93% dog bias: SP+/model-based spread signals
    # (ncaaf_projected_spread_rl, ncaaf_home_spread_edge,
    #  ncaaf_sp_plus_edge_home/away_rl) all fire together on the same
    # side (SP+ projects tighter spreads → dog wins all 3). Counted as
    # 0.55+ contribution when really it's ~0.20 of unique info.
    #
    # Dedup: within each side, group by family (heuristic pattern-match
    # on signal_key), keep only the highest-contribution chip per family.
    # Other families still contribute independently.
    _FAMILY_PATTERNS = [
        # NCAAF SP+/projected-spread family — same underlying info
        ('sp_edge',      lambda k: 'spread_edge' in k or 'sp_plus_edge' in k or 'projected_spread' in k),
        # H2H family — head-to-head trends often correlate across metrics
        ('h2h',          lambda k: k.startswith('h2h_')),
        # Team-form-season (season-long ATS/OU trends)
        ('team_season',  lambda k: 'season' in k and ('ats' in k or 'over_trend' in k or 'under_trend' in k)),
        # Team-form recent (L10 ATS/OU)
        ('team_recent',  lambda k: any(t in k for t in ['ats_hot','ats_cold','over_trend','under_trend','ml_hot','ml_cold']) and 'season' not in k),
        # ══ 2026-10-28 · REST AND BACK-TO-BACK ARE ONE COMPARISON ══
        # "the away team is on a back-to-back" and "the home team has 3+ days
        # rest while its opponent has 0" are the SAME fact stated from both
        # ends, and NHL carries THREE signals for it, in two different
        # classes, so neither the family table nor the mirror-norm collapsed
        # them:
        #
        #   nhl_away_b2b_fade        situational  HOME_ML  +0.32
        #   away_b2b_penalty         model        HOME_ML  +0.11
        #   home_long_rest_advantage model        HOME_ML  +0.08
        #
        # Measured over 116 stored NHL decision trails: 12 picks carry 2+ of
        # them and on those they average **70.5% of the entire score**, with
        # FOUR picks where they are 100% of it. Every instance is the away
        # team tired, so every instance votes HOME.
        #
        # That is the NHL favourite lock. The engine DOES produce the dog --
        # on both of tonight's measurable games the RL candidate is the dog
        # puckline and it WINS its own market (PHI +1.5 LEAN 55, NJ +1.5
        # LEAN 63) -- but TOP selection compares scores ACROSS markets, and
        # a moneyline inflated by one fact counted three times beats a
        # puckline carrying two honest chips every time.
        #
        # Same defect as the 10-02 pp-vs-pk mirror and the goalie pair, one
        # layer out: those were two spellings of one comparison, these are
        # three. NFL duplicates it too (nfl_away_rest_edge_2plus plus
        # nfl_rest_advantage_away).
        #
        # Verified safe to group: all 16 signals in the registry whose key
        # mentions rest/b2b/travel are genuinely that fact, so this pattern
        # cannot swallow an unrelated signal. Dedupe runs WITHIN a side, and
        # two different rest facts cannot favour the same side, so keeping
        # the strongest is the whole fact.
        ('rest_b2b',     lambda k: 'b2b' in k or 'back_to_back' in k or 'rest' in k),
    ]
    # ══ 2026-10-02 · A SIGNAL AND ITS OWN MIRROR ARE ONE OBSERVATION ══
    # Measured on 35 NHL games: nhl_home_pp_vs_weak_pk (HOME_ML) and
    # nhl_away_pp_vs_weak_pk__fade (HOME_ML) fire on the SAME games and BOTH
    # push HOME, 35 of 35 — the two most frequent NHL signals, counted twice.
    #
    # The chain: nhl_away_pp_vs_weak_pk is ANTI_VALIDATED on AWAY_ML, so
    # auto-fade flips it to HOME_ML. The result asserts that the AWAY team
    # holding a power-play advantage is a reason to back HOME, stacked on top
    # of the direct home signal. Same shape as the goalie pair,
    # home_goalie_elite_gsaa 67.7% / away_goalie_elite_gsaa 33.3%, which sum
    # to ~101% on near-identical samples because they are one fact read from
    # both ends.
    #
    # These fell to 'unique_' + key, so two spellings of one comparison
    # landed in two different families and both survived the dedupe below.
    # Normalising the home/away token (and any fade suffix) puts them in ONE
    # family, and the existing "keep the highest contribution per family"
    # rule then collapses them with no new machinery.
    #
    # This can only ever fire within a SINGLE side — per_side is keyed by
    # candidate — which is exactly the double-count condition. A genuine
    # home/away pair that disagrees still contributes to both sides, as it
    # should. Pairs with distinct venue suffixes (home_ats_cold_at_home vs
    # away_ats_cold_on_road) normalise to different keys and are untouched.
    def _mirror_norm(k: str) -> str:
        for suf in ('__fade', '_fade'):
            if k.endswith(suf):
                k = k[: -len(suf)]
                break
        for a, b in (('_home_', '_SIDE_'), ('_away_', '_SIDE_')):
            k = k.replace(a, b)
        for pre in ('home_', 'away_'):
            if k.startswith(pre):
                k = 'SIDE_' + k[len(pre):]
                break
        # The side token is a SUFFIX as often as an infix —
        # ncaaf_ol_weight_adv_home / ncaaf_ol_weight_adv_away__fade are the
        # NCAAF instance of this bug (both HOME_RL on the 10-02 Pitt @ VT
        # card) and infix handling alone left them in separate families.
        for suf in ('_home', '_away'):
            if k.endswith(suf):
                k = k[: -len(suf)] + '_SIDE'
                break
        return k

    def _fam(sig_key: str) -> str:
        k = (sig_key or '').lower()
        for name, matcher in _FAMILY_PATTERNS:
            if matcher(k): return name
        # Toggle exists so the mirror collapse can be A/B'd against itself in
        # one process — comparing to the stored primary_play does NOT isolate
        # it, because that value has been through every defensive gate and
        # this function runs before them.
        if os.environ.get('ENSEMBLE_MIRROR_DEDUPE', '1') == '0':
            return 'unique_' + k
        return 'mirror_' + _mirror_norm(k)

    for cand, chips in list(per_side.items()):
        by_fam: dict[str, list[Contribution]] = defaultdict(list)
        for c in chips:
            by_fam[_fam(c.signal_key)].append(c)
        # Keep only the highest-contribution chip per family; discard the rest
        deduped: list[Contribution] = []
        for fam_name, fam_chips in by_fam.items():
            if len(fam_chips) == 1:
                deduped.extend(fam_chips); continue
            # Multiple chips in the same family — keep top-contribution one
            top = max(fam_chips, key=lambda x: x.contribution)
            deduped.append(top)
        per_side[cand] = deduped

    # Sum per candidate + apply class-balance
    scored: list[tuple[str, float, list[Contribution], dict, int]] = []
    #: 2026-10-28 R2: per-candidate class-cap diagnostics, keyed by candidate
    #: so the WINNER's numbers can be stamped on the output. Collected rather
    #: than computed again later -- recomputing it outside the loop would read
    #: the post-scaling chips and silently report the cap as holding.
    cap_audits: dict[str, dict] = {}
    for cand in candidates:
        chips = per_side.get(cand, [])
        raw_total = sum(c.contribution for c in chips)
        class_share: dict[str, float] = defaultdict(float)
        for c in chips:
            class_share[c.signal_class] += c.contribution
        # Class-balance penalty: cap any single class at MAX_CLASS_SHARE of total
        # 2026-08-21: changed from soft (overflow*0.5) to HARD cap.
        # 2026-08-23: fixed-point cap. Prior version computed
        #   max_allowed = raw_total * 0.40
        # and subtracted the overflow. But because the overflow subtraction
        # ALSO shrinks the total, the capped class ended up ~56% of the new
        # adjusted_total — the 40% share never actually held.
        #
        # Surfaced by user's audit of tonight's PRIME MLs: cohort trio
        # (confluence_home_lean +0.83, sharp_confluence_alignment +0.59,
        # confluence_home_lean_as_fav +0.30 = +1.72) was contributing 55-90%
        # of every home-chalk pick's score despite class='cohort' being
        # nominally 40%-capped. Marlins/Dodgers/Red Sox PRIMEs were basically
        # "home team + cohort" without matchup edge.
        #
        # True cap: enforce cohort_effective / adjusted_total <= 0.40.
        # Algebra:
        #   cohort_effective <= 0.40 * (cohort_effective + others)
        #   cohort_effective * 0.60 <= 0.40 * others
        #   cohort_effective <= (0.40 / 0.60) * others = (2/3) * others
        # So the correct max_allowed_for_a_class is
        #   share_cap = (MAX_CLASS_SHARE / (1 - MAX_CLASS_SHARE)) * others_sum
        # For cohort=1.72, others=0.79 the new cap = 0.79 * (2/3) = 0.53,
        # dropping Marlins ML adjusted score from ~1.79 to ~1.32 — no longer
        # PRIME on cohort alone. Games with real distributed matchup edge
        # (Padres: cohort 0.42 + team_form 0.53 + offense 0.15 + model 0.13
        # = 1.23) barely move because their cohort share was already <40%.
        # 2026-08-26 multi-class cap math fix (audit finding).
        # Prior bug: iterated all classes computing `others_sum = raw_total
        # - share`, then subtracted overflow. If two classes each exceeded
        # the cap, they both used the ORIGINAL raw_total to compute
        # `others_sum`, so both settled at ~44% instead of the intended 40%.
        #
        # Fix: sort classes DESCENDING by share, iterate with a running
        # `working_total` and `working_class_share` that decreases as we cap
        # each over-cap class. Each class's `others_sum` reflects the
        # post-caps state.
        adjusted_total = raw_total
        # 2026-08-27 SCALE INDIVIDUAL CHIPS. Prior version only reduced
        # `adjusted_total` (a scalar) but left `chips[i].contribution`
        # untouched. So conviction/tier was correctly capped, but the
        # user-visible `_ensemble_sources` breakdown still showed the raw
        # (over-cap) contribution values. Signal audits then reported
        # "cohort 87.7% share" on a game that was already capped down —
        # confusing at best, and it left the SIDE-vote arithmetic in
        # per-candidate scoring using raw values too.
        # New: when a class is capped, scale each chip in that class by
        # (max_allowed / original_class_share) so downstream side-votes
        # AND audit displays both reflect effective contribution.
        chip_scale_factors: dict[str, float] = {}  # class_name -> scale
        if raw_total > 0:
            cap_ratio = MAX_CLASS_SHARE / (1.0 - MAX_CLASS_SHARE)
            working_class_share = dict(class_share)
            working_total = raw_total
            for cls_name in sorted(working_class_share.keys(),
                                   key=lambda k: -working_class_share[k]):
                share = working_class_share[cls_name]
                others_sum = working_total - share
                if others_sum <= 0:
                    max_allowed_effective = working_total * MAX_CLASS_SHARE
                else:
                    max_allowed_effective = others_sum * cap_ratio
                if share > max_allowed_effective:
                    overflow = share - max_allowed_effective
                    adjusted_total -= overflow
                    working_total -= overflow
                    working_class_share[cls_name] = max_allowed_effective
                    if share > 0:
                        chip_scale_factors[cls_name] = max_allowed_effective / share

        if chip_scale_factors:
            for c in chips:
                factor = chip_scale_factors.get(c.signal_class)
                if factor is not None:
                    c.contribution = round(c.contribution * factor, 4)
                    c.weight = round(c.weight * factor, 4)

        # ══ 2026-10-28 · R2 · THE CAP STILL DOES NOT HOLD, FOR TWO REASONS ══
        # Measured on 642 stored primary_play breakdowns across five sports:
        # 464 carry a class whose share of the RETURNED total exceeds 0.40,
        # which is what every fix above was supposed to prevent. Splitting
        # them by how many classes actually contribute (> 0) separates two
        # different problems that had been read as one:
        #
        #   391 of 464  fewer than 3 contributing classes.  A 0.40 cap needs
        #               at least ceil(1/0.40) = 3 classes to be satisfiable
        #               at all; with 2 the floor is 0.50 and with 1 it is
        #               1.00. These are not cap failures, they are an
        #               INFEASIBLE CONSTRAINT. 261 picks have exactly one
        #               contributing class -- one class is the entire case
        #               for the pick, and no arithmetic changes that.
        #               They are mostly low tier already (255 COVERAGE,
        #               85 LEAN, 8 STRONG), so thin evidence does track
        #               tier -- but the 0.40 figure quoted on them is
        #               meaningless.
        #
        #    73 of 464  three or more contributing classes and still over,
        #               at 0.436-0.528. This IS the algebra, and the cause
        #               is the loop above: it walks a list sorted once,
        #               descending, and capping a later class shrinks
        #               `working_total` again -- which pushes an
        #               already-capped class back over the line. The
        #               2026-08-26 note anticipated the multi-class case
        #               but a single descending pass is not a fixed point.
        #               The observed 0.44-0.53 is exactly one extra round
        #               of shrinkage past 0.40.
        #
        # WHY THIS IS A SHADOW AND NOT A FIX. Enforcing the cap correctly
        # lowers the score on hundreds of live picks and would re-tier them
        # today, with no measurement of whether the re-tiering helps. On the
        # same board, tier is currently measuring ANTI-predictive on
        # game_read in four sports (R18) and conviction is known not to rank
        # pick quality. Shipping an unmeasured scoring change into that is
        # how SP+ K=0.85 and classes_boost happened. So the corrected
        # numbers are RECORDED next to the live ones and nothing is
        # re-scored; the gate exits on evidence, not on this comment.
        try:
            _cs_now = defaultdict(float)
            for c in chips:
                _cs_now[c.signal_class] += c.contribution
            _n_contrib = sum(1 for v in _cs_now.values() if v > 1e-9)
            _live_total = sum(_cs_now.values())
            _live_share = (max(_cs_now.values()) / _live_total
                           if _cs_now and _live_total > 0 else None)
            # feasible cap for THIS pick, then run it to a fixed point
            _cap = max(MAX_CLASS_SHARE, 1.0 / _n_contrib) if _n_contrib else 1.0
            _fix_share = _live_share
            _fix_total = _live_total
            if _cap < 1.0 and raw_total > 0:
                _ratio = _cap / (1.0 - _cap)
                _w = dict(class_share)
                _wt = raw_total
                for _ in range(12):
                    _over = [(k, v) for k, v in _w.items()
                             if v > (_wt - v) * _ratio + 1e-12]
                    if not _over:
                        break
                    _k, _v = max(_over, key=lambda z: z[1])
                    _allowed = max((_wt - _v) * _ratio, 0.0)
                    _wt -= (_v - _allowed)
                    _w[_k] = _allowed
                if _wt > 0 and _w:
                    _fix_share = max(_w.values()) / _wt
                    _fix_total = _wt
            cap_audit = {
                'n_classes': len(_cs_now),
                'n_contributing': _n_contrib,
                'feasible_cap': round(_cap, 4),
                'share_live': (round(_live_share, 4)
                               if _live_share is not None else None),
                'share_fixed_point': (round(_fix_share, 4)
                                      if _fix_share is not None else None),
                'total_live': round(_live_total, 4),
                'total_fixed_point': round(_fix_total, 4),
                'infeasible': _n_contrib < 3,
                'live_cap_violated': bool(_live_share is not None
                                          and _n_contrib >= 3
                                          and _live_share > _cap + 1e-4),
            }
        except Exception as _e:                                   # noqa: BLE001
            # A diagnostic must never be able to take down scoring. But it
            # must also not fail silently, or it becomes dead code nobody
            # notices (feedback_coverage_pct_hides_dead_code).
            cap_audit = {'error': '%s: %s' % (type(_e).__name__, _e)}

        # == 2026-10-28 . APPLYING the fixed point, behind a flag =========
        # Andy: "we need to eliminate bias rigth now across eveythign".
        # The cap failure above is HOW the favourite tilt gets carried.
        # Measured on tonight's Detroit ML: 4 contributing classes, and
        # external_pick alone holds 0.65 of 1.24 = 52.4% of the score,
        # against a 0.40 cap that IS feasible at 4 classes. The two chips
        # doing it are external:dimers and external:oddscrowd -- money-flow
        # followers, which follow favourites. So an uncapped external class
        # is a favourite vote wearing a measured sample's clothes.
        #
        # Still a FLAG and not a default, for the reason written above: it
        # re-scores live picks, and tier is currently anti-predictive on
        # game_read in four sports (R18). Turning it on is a measured
        # decision, not a comment.
        if (APPLY_CAP_FIXPOINT and isinstance(cap_audit, dict)
                and cap_audit.get('live_cap_violated')):
            _ft = cap_audit.get('total_fixed_point')
            if _ft is not None and _ft < adjusted_total:
                adjusted_total = _ft

        # 2026-08-26 aggregate FADE cap. Per-class cap doesn't restrain
        # a stack of auto-fades that split across classes (Rockies UNDER
        # PRIME 97 had 4 fades across pitcher/weather/offense — each got
        # its own 40% budget, collectively they dominated). Enforce that
        # the sum of __fade contributions across all classes stays under
        # FADE_MAX_SHARE of adjusted_total. Same algebra as per-class:
        #   fade_effective <= FMS * (fade_effective + others)
        #   fade_effective <= (FMS / (1-FMS)) * others_sum
        fade_share = sum(c.contribution for c in chips
                         if c.signal_key.endswith('__fade') or c.signal_key.endswith('_fade'))
        if fade_share > 0 and adjusted_total > 0:
            fade_cap_ratio = FADE_MAX_SHARE / (1.0 - FADE_MAX_SHARE)
            others_sum = adjusted_total - fade_share
            if others_sum > 0:
                max_fade_effective = others_sum * fade_cap_ratio
                if fade_share > max_fade_effective:
                    adjusted_total -= (fade_share - max_fade_effective)

        classes_fired = len([c for c in class_share.keys() if class_share[c] > 0])
        cap_audits[cand] = cap_audit
        scored.append((cand, adjusted_total, chips, dict(class_share), classes_fired))

    scored.sort(key=lambda t: -t[1])
    winner_cand, win_score, win_chips, win_shares, win_classes = scored[0]
    if _fav_note:
        print(f'    [spread-fav] {sport}: {_fav_note} -> publishing '
              f'{winner_cand}')
    runner_score = scored[1][1] if len(scored) > 1 else 0.0
    margin = win_score - runner_score
    # 2026-08-21: capture runner-up side + its top 3 contribs for
    # losing_market_notes surface (Rockies ATS_cold-style signals that
    # fire on the losing side of a market and were previously invisible).
    runner_side = scored[1][0] if len(scored) > 1 else None
    runner_chips = sorted(scored[1][2], key=lambda c: -c.contribution)[:3] if len(scored) > 1 else []

    # 2026-08-17: LEAN floor gate REMOVED. Ensemble must publish an opinion
    # on every game (Jerry-picks-every-game architecture — see
    # [[project-jerry-vs-sharp-card-817]]). Sharp Card filters PRIME/STRONG
    # only downstream. Fallback to legacy compute_primary_play only fires
    # when the opinion pool is literally empty (per_side dict was empty
    # → returned _no_pick above), NOT because signal strength was weak.
    # lean_override kept as informational (no longer gates PASS).
    _ = lean_override  # unused post-8/17 but preserved for future tightening

    # Tier assignment: must clear score, class count, AND margin.
    # Bars are per-sport where the absolute scale is unreachable -- see
    # TIER_THRESHOLDS_BY_SPORT and MAX_TIER_BY_SPORT.
    _sport_u = str(sport or '').upper()
    _bars = bars_for(_sport_u)
    _ceiling = MAX_TIER_BY_SPORT.get(_sport_u)
    # A per-market ceiling overrides the sport's when it is stricter.
    _mkt_ceiling = MAX_TIER_BY_SPORT_MARKET.get((_sport_u, str(market or '').lower()))
    if _mkt_ceiling and (not _ceiling
                         or _TIER_RANK[_mkt_ceiling] < _TIER_RANK[_ceiling]):
        _ceiling = _mkt_ceiling
    tier = 'LEAN'
    for candidate_tier in ('PRIME', 'STRONG'):
        if _ceiling and _TIER_RANK[candidate_tier] > _TIER_RANK[_ceiling]:
            continue
        th = _bars[candidate_tier]
        if (win_score >= th['min_score']
                and win_classes >= th['min_classes']
                and margin >= th['min_margin']):
            tier = candidate_tier
            break

    # 2026-09-03 SIGNAL-QUALITY GATE. Root cause of West Georgia +24.5
    # being surfaced as a LEAN pick on a 1-signal ensemble score of 0.20:
    # the sole supporting signal was `ncaaf_penalty_home_undisciplined`
    # with tier=UNVALIDATED, sample_n=1, hit_rate=100% (that 1 historical
    # game happened to win — statistical noise, not evidence).
    #
    # Gate: LEAN picks must have AT LEAST ONE supporting chip that is
    # either (a) VALIDATED / DISCOVERY tier OR (b) sample_n >= 15.
    # Everything else (all UNVALIDATED with tiny samples) → COVERAGE
    # (visible in game detail for audit, not a card-eligible pick).
    #
    # PRIME/STRONG already have multi-signal / high-score thresholds
    # that make single-noise-signal survival impossible; gate only
    # bites at the LEAN floor where thin data leaked through.
    # == 2026-10-30 . THE GATE PREMISE EXPIRED FOR RELATIVE BARS =======
    # The paragraph above argues PRIME/STRONG need no credibility check
    # because their "multi-signal / high-score thresholds make
    # single-noise-signal survival impossible". That held while every
    # sport faced the absolute 0.7/1.5 bars. NBA STRONG bar is now 0.08
    # on one class, which a single unmeasured chip clears on its own -- so
    # for the percentile-barred sports the check has to cover every
    # bettable tier, not just the LEAN floor. Verified against tonight
    # board before shipping: the picks this promotes carry chips at
    # n=20..51, so nothing real is lost to it.
    if tier == 'LEAN' or (tier in ('PRIME', 'STRONG')
                          and _sport_u in RELATIVE_BAR_SPORTS):
        # == 2026-11-06 . A PICK RESTING WHOLLY ON WEIGHT-0 CHIPS ======
        # The loop below accepts a chip on tier or on sample size alone and
        # never looks at the weight the refit assigned it. A weight of 0.0
        # means one of two things and NEITHER is evidence: the refit
        # MEASURED the signal and found nothing
        # (feedback_unmeasured_signal_must_not_outweigh_measured -- NCAAF
        # LR_SHADOW went 0.394 -> 0 that way), or
        # apply_signal_weight_discipline zeroed it as UNMEASURED. So a big
        # n at weight 0 is the strongest available evidence of NO edge, and
        # it was certifying picks as credible: the 11-06 NCAAB
        # `Wisconsin ML` passed on chips at n=112 and n=110, weight 0.000.
        #
        # SCOPE IS DELIBERATELY NARROW, and the narrowing is measured.
        # First attempt `continue`d past every zero-weight chip inside the
        # loop. A/B over the whole live board showed that is a far bigger
        # rule than the problem: it demotes **16 of 43** NCAAB picks, not
        # the 2 I had measured, because many picks carry one big-n chip at
        # weight 0 alongside real-weight chips whose n is under 15 -- so
        # excluding the former drops them too. A 37% cut to a sport's
        # publishable slate is a product decision, not a bug fix, so it is
        # filed (R182) rather than shipped.
        #
        # What ships is the rule the measurement actually supports: a
        # publishable pick must have AT LEAST ONE supporting chip with a
        # positive weight. Picks resting ENTIRELY on weight-0 chips, live
        # board:
        #     NBA    0 of 2      NHL   0 of 2     NCAAF 0 of 51
        #     NFL    0 of 14     NCAAB 2 of 43    TOTAL 2 of 112 (1.8%)
        # Both NCAAB cases are single-chip picks at weight 0.000
        # (Florida Int'l, Mt. St. Mary's), so this demotes those two and
        # touches nothing else in any sport.
        if win_chips and not any((getattr(c, 'weight', 0) or 0) > 0
                                 for c in win_chips):
            tier = 'COVERAGE'

        credible = False
        for chip in win_chips:
            t = (chip.tier or '').upper()
            if t in ('VALIDATED', 'DISCOVERY'):
                credible = True; break
            if (chip.n or 0) >= 15:
                credible = True; break
        if not credible:
            tier = 'COVERAGE'

    # == 2026-11-06 . CLAMP THE FLOOR TOO, NOT JUST THE CANDIDATES =====
    # The ceiling test above sits INSIDE the PRIME/STRONG loop, so it can
    # only veto a promotion. `tier = 'LEAN'` is the default and was never
    # compared against the ceiling -- so a ceiling below LEAN could not be
    # expressed, and MAX_TIER_BY_SPORT_MARKET's 'COVERAGE' would have been
    # silently ignored. A gate has to fail CLOSED
    # (feedback_a_display_label_became_a_gating_tier).
    if _ceiling and _TIER_RANK.get(tier, 0) > _TIER_RANK[_ceiling]:
        _was = tier
        tier = _ceiling
        print(f'    [TIER CEILING] {market}: {_was} -> {tier} '
              f'({_sport_u}/{str(market or "").lower()} ceiling)')

    # == 2026-10-28 . PRICE-PROXY GATE (see _is_price_proxy) ==========
    # Capping the tier is not enough here: NBA's picks are ALREADY
    # COVERAGE in primary_play and were published as game reads anyway,
    # so the only lever that changes what a subscriber sees is refusing
    # the pick outright.
    if PROXY_ONLY_PASS and win_chips:
        _kinds = [_is_price_proxy(c.signal_key, c.signal_class)
                  for c in win_chips]
        if all(_kinds):
            _keys = sorted({str(c.signal_key) for c in win_chips})
            print(f'    [PROXY-ONLY PASS] {market}: {winner_cand} rests only '
                  f'on price-proxy signal(s) {_keys} — no independent read, '
                  f'publishing no pick')
            _np = _no_pick(market, ctx)
            _np.cap_audit = {'proxy_only_pass': True,
                             'proxy_signals': _keys,
                             'refused_pick': winner_cand,
                             'refused_tier': tier,
                             'refused_score': round(win_score, 2)}
            return _np

    # 2026-08-19: PRIME breadth lane. Traditional PRIME requires score≥1.5
    # (rare — today's Toronto pick at 1.39/1.04/9-sources is just shy).
    # Second lane: a pick with 5+ independent source classes agreeing AND
    # margin ≥ 0.7 also earns PRIME even if score is 1.2-1.5. Rewards
    # broad multi-source confluence, not just single-source magnitude.
    # This is the "solid pick with solid foundation of data" upgrade —
    # user asked ensemble to signal high conviction when it's earned.
    # ══ 2026-09-29 · THIS LANE PROMOTED THE WORST BUCKET ══
    # Measured on all 317 graded football side picks of 2026, ATS by distinct
    # source-class count — the exact knob this lane and classes_boost use:
    #
    #     <=2 classes (no boost)          87-56   60.8%   n=143   z=+2.02
    #      3-4 classes (+2..+4)           60-48   55.6%   n=108
    #      5+  classes (+6..+10, PRIME)   35-31   53.0%   n=66    z=+0.10
    #
    # HONEST READING OF THAT, added after running the significance test:
    # the 5+ bucket is NOT losing money. 53.0% sits just above the 52.4%
    # breakeven and z=+0.10 means it is indistinguishable from breakeven. The
    # <=2 bucket at z=+2.02 is the only bucket that is significantly ABOVE it.
    # So the claim this change rests on is MISALLOCATION, not loss: the boost
    # pays its largest confidence bonus to the segment with the least
    # demonstrated edge, and pays nothing to the one segment that has real edge.
    # That is reason enough to stop paying it, and NOT reason enough to invert
    # it or to suppress those picks.
    #
    # Monotonically INVERSE. The picks that receive the largest confidence
    # bonus are the least accurate, and this lane promotes that same 53% bucket
    # to the top tier. "Broad multi-source confluence" turns out to be
    # overfitting: each additional cohort is a narrower pattern that does not
    # generalise, and the ensemble counted agreement between them as
    # corroboration.
    #
    # Disabled rather than deleted so the intent and the measurement stay
    # together. Re-enable only if class count ever measures positive.
    _CLASS_CONFLUENCE_PROMOTION = False   # measured inverse 2026-09-29
    if (_CLASS_CONFLUENCE_PROMOTION and tier == 'STRONG'
            and win_score >= 1.2 and win_classes >= 5 and margin >= 0.7):
        tier = 'PRIME'

    # 2026-08-19: conviction rewritten to widen distribution + weight
    # margin/class-confluence. Prior formula was `50 + win_score*12` capped
    # at 95, which pinned nearly every pick into 52-62. User feedback:
    # "if we are listing the majority of plays at 55ish what are we doing…
    # looks cheap, feel like we never have conviction." Under the new
    # formula, a decisive multi-source pick (score 1.5, margin 1.0,
    # 6 classes) now scores ~88 instead of 68, while marginal picks
    # (score 0.2, margin 0.1, 2 classes) stay near 54 as they should.
    #   base:          raw win-score signal    →  50-80
    #   margin_boost:  how decisive the win    →  +0-15
    #   classes_boost: how many source classes →  +0-10
    base = 50 + min(win_score * 10, 30)
    margin_boost = min(max(margin, 0) * 20, 15)
    # ══ 2026-09-29 · classes_boost ZEROED — it was inversely calibrated ══
    # See the table in the promotion comment above. The <=2-class bucket, which
    # receives NO boost, is the best performer at 60.8% (n=143); the 5+ bucket,
    # which receives the maximum +10, is the worst at 53.0% (n=66). This term
    # was adding up to 10 points of displayed confidence in inverse proportion
    # to accuracy.
    #
    # Zeroed, not inverted. Inverting would fit a 66-pick bucket, which is the
    # mistake this repo has already made twice (SP+ K=0.85, the retracted NFL
    # prop edge). Removing an unearned bonus needs no new claim; paying a bonus
    # for being wrong does.
    #
    # NOT A FULL RECALIBRATION. win_score, which drives `base` (the 50-80 term),
    # is ALSO non-monotonic on the same sample: 0.0-0.3 -> 64.2% (n=95),
    # 1.0-1.5 -> 46.0% (n=50). So conviction still does not rank pick quality
    # and must not be trusted for stake sizing until `base` has its own study.
    # This change removes the one term measured cleanly inverse; it does not
    # make the number meaningful.
    classes_boost = 0

    # ══ 2026-11-17 · BOTH REMAINING TERMS MEASURED NON-RANKING ═══════════
    # Andy: "I want to fix the root cause of conviction being shit."
    # `audit_conviction_by_engine.py`, n=1738 graded picks since 09-01, all
    # five sports, outcomes taken from each sport's own graded home_win /
    # spread_result / total_result columns:
    #
    #   win_score   0.0-0.3   50.1%  n=383      margin  0.0-0.1   48.6%  n=243
    #               0.3-0.6   54.7%  n= 64              0.1-0.3   53.5%  n=170
    #               0.6-1.0   45.3%  n= 75              0.3-0.6   49.2%  n= 59
    #               1.0-1.5   47.6%  n= 42              0.6+      49.2%  n=118
    #
    # win_score is BELOW breakeven exactly in the 0.6-1.5 range where this
    # formula pays its largest bonus (+6 to +15). margin is flat across all
    # four bands. So `conviction` is a linear function of two measured-noise
    # variables, and within this engine alone:
    #
    #   spearman(conviction, win) = +0.0008   z=+0.03   n=1233
    #
    # It was never miscalibrated -- there is nothing in it to calibrate. That
    # is why three calibration passes failed: each re-weighted two terms that
    # carry no signal. The 09-29 note on `base` said exactly this would need
    # "its own study"; this is that study.
    #
    # WHY THIS IS A FLAG AND NOT A DELETION. Zeroing both terms makes
    # conviction the CONSTANT 50 for every ensemble_v2 pick, and a constant
    # cannot be thresholded. Two surfaces break the moment it flips:
    #   * jerry_anchor_potd.py:950 filters `conviction >= 70`, so NO
    #     ensemble_v2 pick is ever POTD-eligible again. POTD would draw only
    #     from lr_v1 picks, whose conviction IS a win probability -- i.e.
    #     heavy favourites, straight into the documented -200+ ML trap.
    #   * `eligible.sort(key=rank_key)` at :974 ties every pick, and a tie
    #     broken by list order picks an arbitrary vintage
    #     (feedback_unordered_data_zero_picks_a_vintage).
    # So the gate re-tune has to land in the same change as the flip, and
    # that re-tune needs a decision about what POTD selects on INSTEAD --
    # which this measurement does not answer, because nothing in the
    # ensemble ranks.
    #
    # NOT THE WHOLE DEFECT. `tier` is promoted by thresholds on the SAME
    # terms plus win_classes (the PRIME/STRONG bars above, `min_score` /
    # `min_classes` / `min_margin`), and win_classes was measured
    # monotonically INVERSE on 09-29 and removed from conviction but never
    # from the tier bars. Tier does not rank either:
    #     spearman(tier_rank, win) = -0.0216  z=-0.88  n=1665
    #     PRIME     n=33   45.5%   priced n=26  42.3% vs 62.9% imp  -20.6pp
    #     COVERAGE  n=882  55.9%   priced n=669 57.0% vs 59.2% imp   -2.2pp
    # (PRIME's priced n=26 is under the n>=30 bar, so read the DIRECTION,
    # not the figure.) Tier is what drives stake sizing, card inclusion and
    # The Sharp's gate, so flipping this flag alone is COSMETIC -- it stops
    # the displayed number asserting a ranking while PRIME/STRONG keep doing
    # it. See docs/knowledge/project_engine_calibration_discussion_1117.md
    # section 7 and BACKLOG B214.
    _CONVICTION_NOISE_TERMS_ZEROED = False   # measured 2026-11-17, see above
    if _CONVICTION_NOISE_TERMS_ZEROED:
        base, margin_boost = 50, 0

    conviction = int(round(base + margin_boost + classes_boost))
    conviction = max(45, min(97, conviction))

    display_label, side, line = _label_from_candidate(winner_cand, ctx, sport=sport)

    return MarketDecision(
        market=market,
        pick=winner_cand, display_label=display_label,
        side=side, line=line,
        tier=tier, conviction=conviction,
        score=round(win_score, 2), margin=round(margin, 2),
        contributions=sorted(win_chips, key=lambda c: -c.contribution),
        class_share=win_shares,
        runner_up_side=runner_side,
        runner_up_contributions=runner_chips,
        cap_audit=cap_audits.get(winner_cand) or {},
    )


def _no_pick(market: str, ctx: dict) -> MarketDecision:
    return MarketDecision(
        market=market, pick=None, display_label=None,
        side=None, line=None,
        tier='PASS', conviction=50, score=0.0, margin=0.0,
    )


def _label_from_candidate(candidate: str, ctx: dict,
                          sport: Optional[str] = None) -> tuple[str, Optional[str], Optional[float]]:
    home = ctx.get('home_team') or 'HOME'
    away = ctx.get('away_team') or 'AWAY'
    close_spread = ctx.get('close_spread')
    close_total = ctx.get('close_total')

    # UFC / MMA fight candidates
    if candidate == 'FIGHTER_A_ML':
        return (f'{ctx.get("fighter_a") or "Fighter A"} ML', 'A', None)
    if candidate == 'FIGHTER_B_ML':
        return (f'{ctx.get("fighter_b") or "Fighter B"} ML', 'B', None)

    if candidate == 'HOME_ML':
        return (f'{home} ML', 'HOME', None)
    if candidate == 'AWAY_ML':
        return (f'{away} ML', 'AWAY', None)
    # 2026-09-11 SIGN FIX. NFL close_spread is AWAY-perspective (positive =
    # away dog); every other sport is HOME-perspective. Convert to HOME
    # perspective here so HOME_RL always displays home's line and AWAY_RL
    # always displays away's line — regardless of sport. Was shipping
    # "PHI +5.5" for -5.5 home favorite before this fix.
    # 2026-09-26: sport now arrives as an ARGUMENT, with the ctx stamp only
    # as a fallback. It used to be read solely from ctx['_sport'], stamped
    # by score_game — so any caller that did not stamp it silently got the
    # non-NFL branch and an INVERTED line. Proven on NO @ BAL
    # (close_spread 8.5):
    #
    #     with _sport='NFL'   ->  'BAL -8.5'   correct
    #     stamp missing       ->  'BAL +8.5'   exactly the stored bad value
    #
    # 11 NFL rows since 09-19 carry a line that disagrees with the
    # convention, ~5 of them pure sign flips of this shape. A pick whose
    # own line has the wrong sign is unbettable and ungradeable, and it
    # failed silently because guessing a convention is indistinguishable
    # from knowing one.
    sport = str(sport or ctx.get('_sport') or '').upper()
    try:
        raw_sp = float(close_spread) if close_spread is not None else None
    except (TypeError, ValueError):
        raw_sp = None
    if not sport and raw_sp is not None and candidate in ('HOME_RL', 'AWAY_RL'):
        # Do not guess. NFL and every other sport store close_spread with
        # OPPOSITE polarity, so a missing sport is a coin flip on the sign.
        print(f'  ⚠ _label_from_candidate: no sport for {candidate} with '
              f'close_spread={raw_sp} — spread sign cannot be resolved')
    # ══ 2026-10-22 · NHL KEEPS ITS LINE IN A DIFFERENT COLUMN ══
    # ANDY: "For NHL when primary play says knights rl what does rl mean?"
    #
    # Two bugs in one label. The second one is why he saw the first.
    #
    # NHL does not populate close_spread - it is NULL on 35 of the 62
    # forward rows, because hockey stores its line in close_puckline
    # (-1.5 / +1.5). So raw_sp came back None for NHL, the line was dropped,
    # and the builder fell through to its no-line fallback, which hardcodes
    # the string 'RL'. That is why an NHL card reads "Anaheim Ducks RL"
    # instead of "Anaheim Ducks -1.5".
    if raw_sp is None and sport == 'NHL':
        for _k in ('close_puckline_home', 'close_puckline'):
            try:
                _v = ctx.get(_k)
                if _v is not None:
                    raw_sp = float(_v)
                    break
            except (TypeError, ValueError):
                continue
    if raw_sp is not None and sport == 'NFL':
        home_line = -raw_sp  # flip to home perspective for NFL
    else:
        home_line = raw_sp   # MLB / NCAAF / NBA / NCAAB / NHL already home-perspective
    # 'RL' is the RUN LINE and belongs to baseball. _MARKET_LABEL already
    # resolves the code per sport (NHL -> PL, football/basketball -> ATS)
    # and was added on 2026-09-26 for Andy's identical complaint about a
    # college football card quoting "RL" — but it was wired into the PROSE
    # builders and never into the pick label itself, so the label kept
    # printing the internal code.
    _mkt = _market_label('rl', sport)
    if candidate == 'HOME_RL':
        line = home_line
        return (f'{home} {line:+g}' if line is not None else f'{home} {_mkt}',
                'HOME', line)
    if candidate == 'AWAY_RL':
        line = -home_line if home_line is not None else None
        return (f'{away} {line:+g}' if line is not None else f'{away} {_mkt}',
                'AWAY', line)
    if candidate == 'OVER':
        try: line = float(close_total)
        except (TypeError, ValueError): line = None
        return (f'Over {line}' if line is not None else 'Over', 'OVER', line)
    if candidate == 'UNDER':
        try: line = float(close_total)
        except (TypeError, ValueError): line = None
        return (f'Under {line}' if line is not None else 'Under', 'UNDER', line)
    return (candidate, None, None)


# ═══════════════════════════════════════════════════════════════════════
# TOP-LEVEL: score a whole game across all 3 markets
# ═══════════════════════════════════════════════════════════════════════

def score_game(sport: str, ctx: dict) -> PerGameDecision:
    """Score a game across ML, RL, and Total. Returns three MarketDecisions
    + a top_market pointer to the highest-conviction one.

    2026-08-16: reads ensemble_health for the sport. If status is
    'hard_suppress' (rolling ROI has been negative 10+ days), returns
    None to trigger the legacy fallback in the game_context caller.
    If 'soft_tighten', passes a raised LEAN threshold to _score_market."""
    # 2026-08-27 CTX NORMALIZATION. When close_total / close_spread are
    # NULL (line hasn't closed yet or Odds API returned partial data —
    # MIL/NYM 8/27 had current_total=7.0 but close_total=NULL for the
    # whole slate), fall back to current_total / current_spread so
    # ensemble scoring still works. Otherwise every model signal that
    # depends on close_total returns 0 because the condition_expr
    # can't evaluate. Doesn't mutate ctx globally — we make a shallow
    # copy so the caller's dict stays as-is.
    _ctx_needs_copy = True
    if ctx.get('close_total') is None and ctx.get('current_total') is not None:
        ctx = dict(ctx); _ctx_needs_copy = False
        ctx['close_total'] = ctx['current_total']
    if ctx.get('close_spread') is None and ctx.get('current_spread') is not None:
        if _ctx_needs_copy:
            ctx = dict(ctx); _ctx_needs_copy = False
        ctx['close_spread'] = ctx['current_spread']
    # 2026-09-11 SIGN CONVENTION LANDMINE. NFL close_spread is AWAY-perspective
    # (positive = away is dog) while every other sport is HOME-perspective
    # (negative = home is fav). _label_from_candidate needs to know so it
    # doesn't ship "PHI +5.5" when PHI is -5.5 home fav. Stamp the sport onto
    # ctx once here; label builder reads it downstream. Copy first so caller's
    # ctx dict isn't mutated.
    if _ctx_needs_copy:
        ctx = dict(ctx); _ctx_needs_copy = False
    ctx['_sport'] = (sport or '').upper()

    health = _current_health_state(sport)
    if health.get('suppressed'):
        return None  # caller falls back to legacy compute_primary_play

    lean_override = health.get('lean_threshold_override')

    opinions = gather_opinions(sport, ctx)

    # Score only markets applicable to this sport (UFC = fight only, etc.)
    markets = MARKETS_BY_SPORT.get(sport.upper(), ['ml', 'rl', 'total'])
    ml_dec = _score_market('ml', opinions, ctx, lean_override=lean_override, sport=sport) if 'ml' in markets else _no_pick('ml', ctx)
    rl_dec = _score_market('rl', opinions, ctx, lean_override=lean_override, sport=sport) if 'rl' in markets else _no_pick('rl', ctx)
    total_dec = _score_market('total', opinions, ctx, lean_override=lean_override, sport=sport) if 'total' in markets else _no_pick('total', ctx)
    # Combat sports: fight-market decision replaces ML
    if 'fight' in markets:
        ml_dec = _score_market('fight', opinions, ctx, lean_override=lean_override, sport=sport)
        # Convert fight to 'ml' shape for downstream since app reads primary_play.type=='ml' universally
        ml_dec.market = 'ml'

    # 2026-09-14 LR-ML PROMOTION. Per NFL Week 1 audit + Andy directive:
    # when LR ML shadow is STRONG/PRIME AND agrees with our ML pick's
    # side, boost ML conviction by +8 before the top-market race. This
    # fixes the KC ML case: LR called KC ML STRONG (p_home=0.575), but
    # ensemble picked a total COVERAGE. LR-strong-ML shouldn't lose the
    # tiebreak to a low-tier total when the LR model has been proven the
    # single strongest signal this season (10-6 SU / 6-2 PRIME @ 75% W1).
    #
    # Only boosts when LR agrees with ml_dec.side — never manufactures
    # a pick out of nothing, only elevates one we were already going to
    # publish. Cost: negligible (one lazy LR predict call per game).
    if ml_dec.pick is not None and ml_dec.side:
        try:
            from defensive_gates import (
                _lr_predict_ml,
                _LR_MODEL_MLB_ML, _LR_MODEL_NFL_ML, _LR_MODEL_NCAAF_ML,
                _LR_MODEL_NHL_ML, _LR_MODEL_NBA_ML,
            )
            _MODEL = {'MLB': _LR_MODEL_MLB_ML, 'NFL': _LR_MODEL_NFL_ML,
                      'NCAAF': _LR_MODEL_NCAAF_ML, 'NHL': _LR_MODEL_NHL_ML,
                      'NBA': _LR_MODEL_NBA_ML}.get(sport.upper())
            if _MODEL is not None:
                _pred = _lr_predict_ml(ctx, model=_MODEL)
                if isinstance(_pred, dict):
                    _lr_tier = _pred.get('suggested_tier')
                    _lr_side = _pred.get('suggested_side')
                    if _lr_tier in ('STRONG', 'PRIME') and _lr_side == ml_dec.side:
                        ml_dec.conviction = min(100, (ml_dec.conviction or 0) + 8)
        except Exception:
            pass  # never break scoring if LR import/predict raises

    # ══ 2026-09-29 · FOOTBALL TOTALS BARRED FROM THE TOP PICK ══
    # Measured on every graded football pick of 2026 (NFL weeks 1-3, NCAAF
    # through week 4):
    #
    #     all football totals   16-32   33.3%   n=48   -17.5u at -110
    #       NCAAF               14-29   32.6%   n=43
    #       NFL                  2-3    40.0%   n=5
    #
    # Bad at every conviction level (31.0% n=29, 37.5% n=16, 33.3% n=3) and bad
    # in BOTH directions — NCAAF OVER 4-14 (22.2%), UNDER 10-15 (40.0%). A
    # one-sided miss would be a bias to correct; losing on both sides means the
    # total projection carries no usable information about which way to go.
    # FADING every one of these picks would have gone 32-16 (66.7%).
    #
    # For scale: football SIDES over the same period went 182-135 (57.4%,
    # +30.4u). Totals were eating 58% of what the side engine earned.
    #
    # BARRED, NOT UNSCORED. total_dec is still computed and still written, so
    # the shadow record keeps accumulating and this can be lifted on evidence
    # rather than on a hunch — the same discipline the repo applies to every
    # other suppression. Removing 'total' from MARKETS_BY_SPORT would have
    # thrown the measurement away along with the losses.
    #
    # MLB/NHL/NBA/NCAAB are untouched: this was measured on football only, and
    # MLB totals are a different engine on a different sample.
    _barred = set(TOP_PICK_BARRED.get(str(sport or '').upper(), set()))

    # ══ 2026-09-29 · MONEYLINE ON AN UNDERDOG IS BARRED TOO ══
    # Andy after NCAAF week 4: "no favoring spread dogs, feel like that killed us
    # in ncaaf this weekend." Measured across every graded football side pick of
    # 2026 — and the instinct is right about the damage but wrong about the
    # target, which changes the fix:
    #
    #     ML   on underdog   1-6    14.3%  n=7    z=-2.02   <- the actual leak
    #     ML   on favourite  52-25  67.5%  n=77   z=+2.66   <- best segment we have
    #     SPREAD on underdog 38-33  53.5%  n=71   z=+0.19   <- fine, above breakeven
    #     SPREAD on favourite 76-52 59.4%  n=128  z=+1.58
    #
    # So SPREAD dogs are NOT the problem and are deliberately left alone —
    # suppressing them would remove 71 picks running slightly profitable. The
    # problem is taking a DOG on the MONEYLINE: 1-6 overall and 0-5 once the dog
    # is 3+ points. Week 4 examples that lost: Oklahoma ML at +12.5 tagged
    # PRIME/87, Western Michigan ML at +8.5 at conv 85.
    #
    # That is structurally wrong rather than unlucky. An ML on a double-digit dog
    # needs roughly 25-30% to break even at its price; publishing it as the
    # PRIMARY play asserts the opposite. Extends the documented finding that the
    # engine has no price discipline on this path
    # (project_nfl_fav_ml_price_discipline_927).
    #
    # Barred from the TOP PICK only, exactly like totals — ml_dec is still scored
    # and written, so the shadow record keeps accruing and this lifts on evidence.
    # n=7 is thin; z=-2.02 is what justifies acting now rather than waiting, and
    # the 0-5 on 3+ point dogs is the part that is hard to explain as variance.
    try:
        _ml_side = str(getattr(ml_dec, 'side', '') or '').upper()
        _cs = ctx.get('close_spread')
        if ml_dec.pick is not None and _ml_side in ('HOME', 'AWAY') and _cs is not None:
            # Normalise to a HOME handicap. The two sports store spread with
            # OPPOSITE sign conventions, both deliberate and both documented in
            # their odds pulls: NFL flips to nflverse (positive = home FAVOURITE),
            # NCAAF keeps CFBD (positive = home DOG). Measured against results:
            # NFL 44/0 on one formula, NCAAF 287/10 on the other. Getting this
            # backwards would bar exactly the favourites we want to keep.
            _hl = float(_cs) if str(sport).upper() == 'NCAAF' else -float(_cs)
            _home_is_fav = _hl < 0
            _picked_dog = ((_home_is_fav and _ml_side == 'AWAY')
                           or ((not _home_is_fav) and _ml_side == 'HOME'))
            if _picked_dog and str(sport).upper() in ('NFL', 'NCAAF'):
                _barred.add('ml')
    except (TypeError, ValueError):
        pass  # no line, or unparseable — leave ml eligible

    # Determine top market (highest conviction with a pick)
    picks = [(m, d) for m, d in [('ml', ml_dec), ('rl', rl_dec), ('total', total_dec)]
             if d.pick is not None]
    _eligible = [(m, d) for m, d in picks if m not in _barred]
    if _eligible:
        # Fall back to the full list only if EVERY eligible market passed, so a
        # barred market never wins while a real side pick exists.
        # Ranked on the RECORD, then conviction -- see MARKET_EDGE_PP.
        top_market = max(_eligible,
                         key=lambda p: _market_rank_key(sport, p[0],
                                                        p[1].conviction))[0]
    elif picks:
        top_market = max(picks,
                         key=lambda p: _market_rank_key(sport, p[0],
                                                        p[1].conviction))[0]
        if top_market in _barred:
            print(f'    [totals-bar] {sport}: only a total scored; '
                  f'publishing it as the top pick would be the measured -17.5u '
                  f'path, but there is nothing else — keeping it visible')
    else:
        top_market = 'total'  # arbitrary default when all pass

    # 2026-09-09 MARKET-SELECTION STABILITY GATE.
    # Bug fixed: when two markets score similar conviction (e.g. ML=82 and
    # Total=82), any feature-value drift between crons flipped the winner.
    # Users saw picks oscillate across the same day (HOU@PHI: Over 8.5
    # in AM cron → PHL -1.5 at 2pm → Over 8.5 again post-close-line lock).
    # This is the root of the badge/detail-drift class of bugs.
    #
    # Fix: if a prior primary_play exists on ctx AND the new top-market
    # only edges it out by less than STABILITY_MARGIN conviction points,
    # KEEP the prior market. Requires the prior market to still be a
    # valid pick (not passed by any gate this run). Anything ≥ margin
    # points better wins normally — real signal shifts still get through.
    STABILITY_MARGIN = 5
    prior_pp = ctx.get('primary_play')
    if isinstance(prior_pp, dict):
        prior_market = str(prior_pp.get('type', '')).lower()
        # 2026-09-29: must not restore a BARRED market. Caught by testing —
        # NE @ BUF had ml (COVERAGE/61) and rl (LEAN/65) both picking, the bar
        # correctly chose rl, and then this gate handed it straight back to
        # 'total' because the row's PRIOR pick was Under 49.5. The stability
        # gate is about not oscillating between two legitimate markets; a
        # market we have measured at 33.3% is not one of them, and "it was the
        # pick last run" is exactly how a suppressed market would persist
        # forever.
        if (prior_market in ('ml', 'rl', 'total') and prior_market != top_market
                and prior_market not in _barred):
            prior_dec = {'ml': ml_dec, 'rl': rl_dec, 'total': total_dec}[prior_market]
            new_dec = {'ml': ml_dec, 'rl': rl_dec, 'total': total_dec}[top_market]
            if (prior_dec is not None and prior_dec.pick is not None
                    and (new_dec.conviction or 0) - (prior_dec.conviction or 0) < STABILITY_MARGIN):
                top_market = prior_market

    return PerGameDecision(
        game_id=ctx.get('game_id', ''),
        sport=sport,
        home_team=ctx.get('home_team', ''),
        away_team=ctx.get('away_team', ''),
        ml=ml_dec, rl=rl_dec, total=total_dec,
        top_market=top_market,
    )


# ═══════════════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════════════

def _fmt_market(md: MarketDecision) -> str:
    if md.pick is None:
        return f'  {md.market.upper():<5} PASS'
    return (f'  {md.market.upper():<5} {md.display_label:<25} '
            f'[{md.tier:<6} conv={md.conviction} score={md.score:.2f} margin={md.margin:+.2f}]')


def _fmt_decision(d: PerGameDecision, verbose: bool = False) -> str:
    lines = [f'{d.away_team} @ {d.home_team}']
    lines.append(_fmt_market(d.ml))
    lines.append(_fmt_market(d.rl))
    lines.append(_fmt_market(d.total))
    top = d.top()
    if top.pick:
        lines.append(f'  TOP:  {top.market.upper()} - {top.display_label}  ({top.tier}, conv={top.conviction})')
    if verbose:
        for market_name in ['ml', 'rl', 'total']:
            md = getattr(d, market_name)
            if md.pick is None: continue
            lines.append(f'  --- {market_name.upper()} contributions ---')
            for c in md.contributions[:6]:
                lines.append(f'    {c.signal_key:<40} [{c.signal_class:<12}] {c.side:<10} '
                             f'w={c.weight:.2f} n={c.n:<4} contrib={c.contribution:+.2f}')
                if c.display_prose:
                    lines.append(f'      "{c.display_prose}"')
            if md.class_share:
                lines.append(f'  class share: {", ".join(f"{k}={v:.2f}" for k,v in md.class_share.items() if v>0)}')
    return '\n'.join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport', default='MLB')
    p.add_argument('--date', default=date.today().isoformat())
    p.add_argument('--limit', type=int, default=None)
    p.add_argument('--game-id', default=None)
    p.add_argument('--verbose', action='store_true')
    args = p.parse_args()

    table = 'mlb_game_context' if args.sport == 'MLB' else f'{args.sport.lower()}_game_context'
    params = {'game_date': f'eq.{args.date}', 'select': '*'}
    if args.game_id:
        params['game_id'] = f'eq.{args.game_id}'
    r = requests.get(f'{_SB}/rest/v1/{table}', headers=_H_READ, params=params, timeout=20)
    rows = r.json() if r.status_code == 200 else []
    if args.limit: rows = rows[:args.limit]

    print(f'=== ensemble_scorer v2 · {args.sport} · {args.date} · {len(rows)} games ===\n')
    for ctx in rows:
        d = score_game(args.sport, ctx)
        print(_fmt_decision(d, verbose=args.verbose))
        print()


if __name__ == '__main__':
    main()
