"""Defensive gates — apply AFTER ensemble picks a play, BEFORE writing to DB.

2026-08-23 background: MC-dissent and OC-flip logic used to be inline blocks
in `game_context.py.upload_game_context()`. When `recompute_primary_play.py`
was written to re-run the ensemble after enrich_monte_carlo landed, the
gates got left behind on the game_context side — for weeks, recomputed picks
bypassed both defensive filters silently. Tonight's Orioles PRIME 86 (MC 40%)
and Mariners PRIME 84 (MC 35%) were the symptom that surfaced this.

This module consolidates every "after-the-ensemble picks, apply this
defensive filter" behavior in one place. Both the initial write path
(game_context.upload_game_context) and the recompute path
(recompute_primary_play.run) import + call these — so a gate can never
again live on one path but not the other.

Design rules:
- Every function mutates the passed `pp` dict in place AND returns it, so
  callers can write `pp = apply_mc_dissent_gate(pp, ctx)` (readable) OR
  just `apply_mc_dissent_gate(pp, ctx)` (mutating). Both work.
- Every function is defensive with `try/except: pass`. A gate error must
  NEVER block a pick from being written. Errors are silent by design —
  the primary_play still ships, just without that gate's protection.
- Every function checks `pp is None`, `pp.get('_engine') == 'ensemble_v2'`,
  and other preconditions internally. Callers can pass any pp/ctx blindly.
- Each mutation writes an `_XXX_gate_note` field on pp so audits can tell
  which gate touched a pick (and what the original state was).

Add new gates here as the same pattern: apply_<name>_gate(pp, ctx) -> pp.
"""
from __future__ import annotations

import os
import re as _re_mod
# 2026-12-23: `requests` was USED at _fade_published_sides (requests.get,
# and the `except requests.exceptions.RequestException` that was supposed
# to catch its failures) but never imported. So that function raised
# NameError on EVERY call, the outer handler in
# apply_fade_collision_gate stamped `_fade_collision_error` and returned
# the pick untouched, and the Fade-collision gate NEVER FIRED -- for any
# sport, since f1ced097 introduced it. Found on today's NBA slate, where
# 12 of 15 game_context rows carry
# `_fade_collision_error: "NameError: name 'requests' is not defined"`.
# The gate exists to stop the card publishing the opposite side of a
# spread the Fade already holds, which makes one of the two a guaranteed
# loss.
import requests


# 2026-10-27 · sports where the LR override must NOT flip HOME<->AWAY.
# Measured on 63 judgeable flips: NHL+NCAAF combined 21-29 (42.0%) for the
# LR against 28-21 (57.1%) for the side it replaced, n=50. NFL inverts
# (+39pts) but on n=13, too thin to act on, so NFL is excluded on purpose.
# Only the SIDE is blocked; tier changes and the totals override are not,
# because only the side was measured. REVERT: set to frozenset().
# == 2026-10-28 . AND NOW THE REROUTE IS MEASURED TOO =====================
# The note above says tier changes and the reroute were left alone "because
# only the side was measured". The reroute is measured now, and it is the
# harmful half.
#
# For every pick apply_heavy_ml_spread_reroute moved, the SPREAD we published
# against the MONEYLINE we walked away from, each at its own stored price,
# both judged on the same outcome:
#
#   sport   n     published spread        the ML we left        delta
#   ALL   118   41.5%  roi -21.24%     66.1%  roi  -9.61%   ML +11.63pp
#   NCAAF  49   32.7%  roi -38.08%     59.2%  roi -18.00%   ML +20.08pp
#   NHL    33   48.5%  roi -14.49%     72.7%  roi  +2.79%   ML +17.28pp
#   NBA    23   56.5%  roi +15.93%     78.3%  roi  -0.64%   spread better
#   NFL    13   30.8%  roi -40.67%     53.8%  roi -25.33%   ML +15.33pp
#
# Split-half, the two sports with n>=30 hold:
#   NCAAF  ML better by +24.16pp then +16.16pp
#   NHL    ML better by  +5.79pp then +28.10pp   (its ML is PROFITABLE)
#
# This is our own heavy-favourite trap read backwards. The documented trap is
# that a -200+ favourite covers -1.5 only ~29% of the time -- that is a fact
# about the SPREAD, so "escape the juiced ML" moved the bet onto the worse
# side of it. The reroute's own docstring argues "a 65% winner at -200 is a
# losing bet; the same read on the spread is not", and on NCAAF/NHL the
# measurement says the opposite.
#
# NBA and NFL are NOT blocked: NBA measures the other way (+15.93% on the
# spread, n=23) and NFL is n=13. Blocking only what is measured, same
# discipline as the side-flip set above.
#
# Blocked here rather than at the call sites because the reroute has three
# entry points and a row rerouted on an EARLIER run comes back as type 'rl'
# (see the note at apply_heavy_ml_spread_reroute).
#
# ══ 2026-11-18 · NCAAB ADDED, MEASURED BEFORE IT COULD EVER FIRE ═════════
# NCAAB joined TABLES in apply_pick_gates_post_pass today, which would have
# switched this reroute on for it for the first time. Measured first, on
# every NCAAB game with a graded result and a closing favourite price,
# 2026-11-01..11-18 (n=532 favourites, 341 of them past -300). The ML is
# priced at its REAL close, the spread at -110 -- not flat -110 on both,
# which is the error feedback_flat_110_inflates_every_ml_figure names:
#
#     favourite ML past -300      297-44   87.1%   -25.07u   ROI -7.4%
#     same-side spread @ -110     164-177  48.1%   -27.91u   ROI -8.2%
#
# The spread is not an escape, it is the same loss: moving the bet recovers
# nothing. Blocking it keeps the -300 ceiling in ncaab_game_context and
# ncaab_resolve_primary_play as the operative rule -- fall through to the
# total, which is what those two now do -- instead of quietly converting a
# juiced moneyline into an equally bad spread.
#
# This is a market-level baseline over all favourites, NOT a measurement of
# our own selection. It answers "is the spread better than the ML here"
# (no) and does not claim our picks are sound.
# REVERT: set to frozenset().
LR_REROUTE_BLOCKED_SPORTS = frozenset({'NHL', 'NCAAF', 'NCAAB'})
LR_SIDE_FLIP_BLOCKED_SPORTS = frozenset({'NHL', 'NCAAF'})


# ══ 2026-10-27 · THE OVERRIDE MUST NOT ERASE THE AUDIT TRAIL ═════════════
_ENSEMBLE_AUDIT_FIELDS = ('_ensemble_sources', '_ensemble_runner_up',
                          '_ensemble_all_markets', 'score')


def _carry_ensemble_audit(new_pp: dict, old_pp) -> dict:
    """Copy ensemble_v2's audit trail forward onto an LR override.

    Both LR override paths build a FRESH new_pp, so every field not
    explicitly copied is dropped. That silently deleted
    `_ensemble_sources` -- the per-signal record of weight, class, side and
    contribution that ensemble_v2 writes -- on 457 picks:

        sport    ensemble_v2    lr_v1 (override)
        NHL          105            181
        NFL          176             93
        NCAAF        513            143

    All 457 carry `_pre_lr`, proving a prior pick existed, and `_pre_lr`
    keeps only tier/side/type/engine/conviction. So the signal record was
    not missing on those picks, it was ERASED, and 63% of NHL picks became
    unattributable. That breaks the weekly attribution cadence exactly
    where it matters most -- the games where the engine changed its mind.

    This is the same class of bug the 2026-09-09 notes in this file already
    fix for `_lr_total_shadow` and `_lr_ml_shadow`: a fresh dict drops what
    it does not name. Correct regardless of whether the override improves
    the pick.
    """
    if not isinstance(old_pp, dict):
        return new_pp
    for f in _ENSEMBLE_AUDIT_FIELDS:
        if old_pp.get(f) is not None and new_pp.get(f) is None:
            new_pp[f] = old_pp[f]
    return new_pp


def _mc_prob_for_side(mc, ptype, side):
    """P(this side wins) from an mc_probabilities blob, in any sport spelling.

    Four writers spell these keys four ways and the `_win` forms exist only
    in MLB, so a reader naming one spelling is a reader that is dead on four
    sports. Measured 2026-12-02 across 2,154 rows holding an
    mc_probabilities object:

        mc_p_home        2154 / 2154      mc_p_home_win       0 / 2154
        mc_p_away        1659 / 2154      mc_home_win_prob    0 / 2154
        mc_p_over_line   1207 / 2154      mc_p_away_win       0 / 2154
        mc_p_over         430 / 2154      mc_away_win_prob    0 / 2154
        (NHL only)                        mc_p_under          0 / 2154

    A two-outcome market is fully described by one side, so the complement
    is derived when the explicit key is absent -- NHL stores only
    mc_p_home, and an away pick there is otherwise unreadable.

    Modelled on the reader apply_mc_dissent_gate grew on 2026-09-27 for this
    exact reason. Returns None for 'rl': the cover probabilities are spelled
    differently again (mc_p_home_covers) and no caller guards rl today, so
    inventing a reading here would widen a gate past what it was measured on.
    """
    if not isinstance(mc, dict):
        return None

    def _f(*names):
        for nm in names:
            v = mc.get(nm)
            if v is None:
                continue
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
        return None

    ptype = str(ptype or '').lower()
    side = str(side or '').upper()
    if ptype == 'ml':
        if side == 'HOME':
            v = _f('mc_p_home_win', 'mc_p_home')
            if v is None:
                a = _f('mc_p_away_win', 'mc_p_away')
                v = None if a is None else 1.0 - a
            return v
        if side == 'AWAY':
            v = _f('mc_p_away_win', 'mc_p_away')
            if v is None:
                h = _f('mc_p_home_win', 'mc_p_home')
                v = None if h is None else 1.0 - h
            return v
        return None
    if ptype == 'total':
        o = _f('mc_p_over', 'mc_p_over_line')
        if side == 'OVER':
            if o is not None:
                return o
            u = _f('mc_p_under')
            return None if u is None else 1.0 - u
        if side == 'UNDER':
            u = _f('mc_p_under')
            if u is not None:
                return u
            return None if o is None else 1.0 - o
        return None
    return None


def apply_mc_dissent_gate(pp: dict | None, ctx: dict) -> dict | None:
    """Demote ML PRIME/STRONG picks when Monte Carlo disagrees.

    2026-08-28 tightened: 8/28 lotto audit found 11 of 13 games with the
    ensemble publishing picks that MC disagreed with by 15-30pp. Old
    thresholds (52% for PRIME, 50% for STRONG) were too soft — CHC ML at
    -199 was shipping as STRONG 65 with MC only at 51.9%. Now:
        PRIME  requires MC >= 0.55  else -> LEAN  (was STRONG @ 0.52)
        STRONG requires MC >= 0.48  else -> LEAN  (was LEAN @ 0.50)
        Any tier with MC < 0.40 -> COVERAGE (blocks publish entirely)

    Preserves original tier + MC pct in pp['_mc_dissent'] audit field so
    downstream (Sharp Card, Jerry reads) can surface the demote reason.

    No-op when pp is None, non-ML, LEAN-or-lower, or MC absent.
    """
    try:
        if not (pp and isinstance(pp, dict)): return pp
        # 2026-09-27: was ensemble_v2 only, so an LR-override pick — which
        # REPLACES the ensemble one further down apply_all_defensive_gates
        # — was never checked against the simulation at all. On NHL
        # 2026-09-30 that shipped Toronto at conviction 68 and Winnipeg at
        # 75 from lr_v1 while the sim had both near 49%. Whichever engine
        # produced the pick, MC disagreeing with it means the same thing.
        if pp.get('_engine') not in ('ensemble_v2', 'lr_v1'): return pp
        ptype = str(pp.get('type', '')).lower()
        if ptype not in ('ml', 'total'): return pp
        if pp.get('tier') not in ('PRIME', 'STRONG', 'LEAN'): return pp

        mc = ctx.get('mc_probabilities') if isinstance(ctx.get('mc_probabilities'), dict) else None
        if not mc: return pp

        cur_side = str(pp.get('side', '')).upper()

        # ══ 2026-09-27 · THIS GATE HAD NEVER FIRED OUTSIDE MLB ══
        #
        # It read only mc_p_home_win / mc_p_away_win / mc_p_over /
        # mc_p_under, and MLB is the ONLY sport that writes those names.
        # Measured across the four context tables:
        #
        #     MLB    mc_p_home_win, mc_p_away_win, mc_p_over, mc_p_under
        #     NFL    mc_p_home, mc_p_away, mc_p_over_line
        #     NCAAF  mc_p_home, mc_p_away, mc_p_over_line
        #     NHL    mc_p_home, mc_p_over
        #
        # Every non-MLB sport therefore hit `pick_prob is None` and this
        # function returned the pick untouched — a silent no-op on three
        # sports, in a gate whose own docstring cites the exact failure it
        # exists to prevent ("PHI Under 8.0 shipped as STRONG 84 with -15pp
        # MC edge because gate skipped").
        #
        # Surfaced on NHL 2026-09-30, where Toronto shipped at conviction
        # 68 and Winnipeg at 75 while the sim had both at ~49% — a 25-point
        # disagreement between two models with nothing reconciling them.
        #
        # Fixed HERE rather than in four writers: one reader that accepts
        # the known spellings cannot drift, whereas four writers already
        # have. Away and under are derived from their complement when the
        # explicit key is absent, since a two-outcome market is fully
        # described by one side.
        def _mcp(*names, complement_of=None):
            for nm in names:
                v = mc.get(nm)
                if v is not None:
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        pass
            if complement_of is not None:
                for nm in complement_of:
                    v = mc.get(nm)
                    if v is not None:
                        try:
                            return 1.0 - float(v)
                        except (TypeError, ValueError):
                            pass
            return None

        pick_prob = None
        if ptype == 'ml':
            if cur_side == 'HOME':
                pick_prob = _mcp('mc_p_home_win', 'mc_p_home',
                                 complement_of=('mc_p_away_win', 'mc_p_away'))
            elif cur_side == 'AWAY':
                pick_prob = _mcp('mc_p_away_win', 'mc_p_away',
                                 complement_of=('mc_p_home_win', 'mc_p_home'))
        elif ptype == 'total':
            # 2026-08-28 extended: totals were bypassing MC gate. PHI Under 8.0
            # shipped as STRONG 84 with -15pp MC edge because gate skipped.
            if cur_side == 'OVER':
                pick_prob = _mcp('mc_p_over', 'mc_p_over_line',
                                 complement_of=('mc_p_under',))
            elif cur_side == 'UNDER':
                pick_prob = _mcp('mc_p_under',
                                 complement_of=('mc_p_over', 'mc_p_over_line'))
        if pick_prob is None: return pp
        try:
            pick_prob_f = float(pick_prob)
        except (TypeError, ValueError):
            return pp

        new_tier = None
        reason = None
        # Hard block: MC has our side losing by 10pp+ implied → don't ship
        if pick_prob_f < 0.40:
            new_tier = 'COVERAGE'
            # 2026-12-02: this said '(<40% blocks publish)'. It does
            # not -- the demotion was removed on 2026-10-28, a few
            # paragraphs below, because the picks it flagged WON
            # (61.5% n=26 against a 52.6% n=840 control). The string
            # outlived the behaviour and is read by audit tooling and by
            # prose, so it advertised a brake that is not there: it is
            # why the 12-01 MVSU post-mortem first concluded a publish
            # block had failed, when no such block exists.
            reason = (f'MC hard dissent: sim has our side at '
                      f'{pick_prob_f*100:.1f}% -- recorded only; the '
                      f'<40% demotion was removed 2026-10-28')
        elif pp['tier'] == 'PRIME' and pick_prob_f < 0.55:
            new_tier = 'LEAN'
            reason = f'MC dissent: sim has our side at {pick_prob_f*100:.1f}% (<55% PRIME threshold)'
        elif pp['tier'] == 'STRONG' and pick_prob_f < 0.48:
            new_tier = 'LEAN'
            reason = f'MC dissent: sim has our side at {pick_prob_f*100:.1f}% (<48% STRONG threshold)'

        if new_tier:
            pp['_mc_dissent'] = {
                'orig_tier': pp['tier'],
                'mc_pick_win_pct': round(pick_prob_f * 100, 1),
                'reason': reason,
            }
            # == 2026-10-28 . THE DEMOTION IS REMOVED. THE RECORD STAYS. ==
            # Andy: "i dont really love the mc dissent ahs that been fucking
            # us? If it donets work it should kill picks right?" It has been,
            # and it should not. Four independent lines, all one direction:
            #
            # 1. THE PICKS IT FLAGS WIN MORE THAN THE ONES IT LEAVES ALONE.
            #      dissented   n= 26  61.5% [42.5,77.6]
            #      control     n=840  52.6% [49.2,56.0]
            #
            # 2. THE PICKS IT PUSHED OFF THE CARDS WON. 20 were STRONG or
            #    PRIME and were demoted below STRONG, losing card
            #    eligibility. Their game_read receipts went
            #      12W-6L  66.7% [43.7,83.7]  +5.78u
            #    Only 4 of the 20 reached the Sharp anyway.
            #
            # 3. ITS OWN NUMBER IS MISCALIBRATED IN THE TRIGGER BAND. The
            #    STRONG threshold is 0.48 and the hard block is 0.40, and
            #    NHL MC runs 11-12pp too PESSIMISTIC exactly there
            #    (predicted -> actual: 0-35% 26.7->38.1, 35-45% 40.0->52.0,
            #    45-55% 50.0->58.6, n=198). A genuinely ~55% side reads as
            #    ~44% and is killed. On the dissented picks MC said 40.1%
            #    and reality was 61.5%.
            #
            # 4. ITS MOST CONFIDENT BAND IS ITS WORST. 65-100% predicted
            #    (72.5% avg) delivers 57.9% -- below what its 55-65% band
            #    delivers. The sim does not rank games, so a threshold on it
            #    cannot rank them either.
            #
            # WHAT IS KEPT: _mc_dissent still records the disagreement and
            # the sub still says so, because the evidence has to keep
            # accumulating and because a user seeing a flagged pick deserves
            # to know the sim disagreed. What is removed is the SILENT
            # PENALTY -- the tier change that took the pick off the cards.
            #
            # NOT AN ARGUMENT ABOUT BUCKETS. R18 shows COVERAGE is currently
            # the best-performing tier on game_read (61.4% vs STRONG 51.4%),
            # so this is not 'promote them into a good bucket'. It is 'stop
            # demoting picks that win'. Their 66.7% is what those games did,
            # whatever label the pick carried.
            #
            # Reversible in one line if a forward sample says otherwise:
            # restore `pp['tier'] = new_tier` here.
            pp['_mc_dissent']['tier_unchanged_since'] = '2026-10-28'
            pp['_mc_dissent']['would_have_been'] = new_tier
            # == 2026-10-28 . A COVERAGE DEMOTION MUST NOT WRITE conv=0 ==
            # Andy: "Does MC dissent even work? How often is MC corretc how
            # often is it corretc on other side of MC dissents?" Measured on
            # every graded pick that reached a published read:
            #
            #   MC DISSENTED (gate said engine passed)  n= 26  61.5% [42.5,77.6]
            #   [CONTROL] no dissent                    n=840  52.6% [49.2,56.0]
            #
            # The picks MC overruled did BETTER than the ones it left alone.
            # And MC's own number on those games said our side wins 40.1% on
            # average; it won 61.5%. A 21-point miss, in the wrong direction.
            #
            # It is not confined to dissents. NHL MC is non-monotonic and
            # biased low exactly where this gate triggers (predicted ->
            # actual, n=198):
            #    0-35%   26.7% -> 38.1%   +11.4
            #   35-45%   40.0% -> 52.0%   +12.0
            #   45-55%   50.0% -> 58.6%    +8.6
            #   55-65%   59.6% -> 62.5%    +2.9
            #   65-100%  72.5% -> 57.9%   -14.6   <- most confident, worst
            # So the gate reads a probability that is 11-12 points too
            # pessimistic in the band that makes it fire. NCAAF is scattered
            # the same way (35-45% -> 55.2%, 55-65% -> 80.3%).
            #
            # WHAT CHANGES, AND WHAT DOES NOT. n=26 is thin, so the tier
            # demotion STAYS -- it lowers exposure and that is the
            # conservative half. What goes is the conviction zeroing on a
            # COVERAGE demotion. 0 is not one of our published bands at all
            # (PRIME 80-100 / STRONG 65-79 / LEAN 50-64 / READ 30-49), and
            # clamp_conviction_to_tier already takes the position that
            # COVERAGE 'is an internal gate verdict, not one of the published
            # conviction bands, so it has no defensible ceiling here'. This
            # file was contradicting that by writing 0.
            #
            # The harm was concrete: all 15 NHL dissent picks were published
            # as plays with receipts, carrying a confident narrative above a
            # conviction of 0. Removing an unearned PENALTY needs no new
            # claim -- the mirror of the argument this file already used to
            # zero classes_boost ('paying a bonus for being wrong does').
            # LEAN and STRONG keep their caps: those ARE published bands.
            # The conviction cap goes WITH the tier demotion, necessarily.
            # Capping to LEAN's 55 while leaving the tier at STRONG would
            # publish tier STRONG with conviction 55 -- outside the band
            # (STRONG is 65-79) and exactly the tier/conviction
            # contradiction clamp_conviction_to_tier exists to repair. Half
            # a removed penalty is a new defect.
            #
            # ONE CONSERVATIVE RESIDUE IS KEPT, below: recommended_stake
            # drops to 1.0. The pick ships at its own tier and conviction,
            # the disagreement is recorded and shown, and it is simply not
            # staked as a 2u LOCK while a model we have on record disagrees.
            # That costs nothing if the flagged picks keep winning and caps
            # the damage if they do not.
            # 2026-08-31: reset recommended_stake to 1.0 on dissent —
            # MC blocking the pick invalidates the "high-confidence bucket"
            # premise the 2u LOCK relied on.
            if pp.get('recommended_stake') and float(pp['recommended_stake']) > 1.0:
                pp['recommended_stake'] = 1.0
            # 2026-08-30: rewrite sub so user sees WHY engine passed, not
            # stale rationale. Prior version left pp['sub'] intact — a
            # PRIME "sharp money is here · H2H dominant" narrative on a
            # COVERAGE/conv=0 pick reads as a lie (Rays 8/30 canonical).
            top_signals = []
            for src in (pp.get('_ensemble_sources') or [])[:2]:
                p = src.get('prose')
                if p: top_signals.append(p)
            # == 2026-10-28 . THE WORDING HAD TO CHANGE WITH THE BEHAVIOUR ==
            # These two headers said 'Engine passed' and 'Downgraded to
            # LEAN'. Neither happens any more -- the tier and conviction are
            # untouched and the pick ships. Leaving the old text would put
            # 'Engine passed' above a STRONG pick we are publishing, which
            # is a worse lie than the one this block was written to fix
            # (the Rays 8/30 case in the comment above).
            #
            # The pick is NOT suppressed, so the honest line is that a model
            # we keep on record disagrees and the stake is reduced for it.
            # The signals that argued FOR the pick are still appended,
            # because the user should see both sides of the disagreement
            # rather than only the objection.
            header = (f'⚠ MC sim disagrees: has our side at '
                      f'{pick_prob_f*100:.0f}% — shipped at 1u')
            if top_signals:
                pp['sub'] = f'{header}, against {" · ".join(top_signals)}'
            else:
                pp['sub'] = header
    except Exception:
        pass  # gate errors must never block the publish
    return pp


# 2026-09-01: sport-specific juice thresholds. NCAAF has wider chalk
# than MLB (50-point favorites price ML at -3000+), so the trap floor
# is looser. Per user directive: unless ML is looser than -300 for
# football, the "take" should be spread or total. MLB stays at -200
# (matches shipped feedback_heavy_fav_ml_trap_803 discipline).
_JUICE_TRAP_HEAVY_FAV_BY_SPORT = {
    'MLB':   -200,
    'NCAAF': -300,
    'NFL':   -300,
    'NCAAB': -400,   # basketball tolerates deeper chalk before rerouting
    'NBA':   -400,
}
# 2026-10-02 · Price past which a moneyline read is expressed on the spread
# instead. Distinct from _JUICE_TRAP_HEAVY_FAV_BY_SPORT above, which DEMOTES a
# tier at a looser football threshold (-300); this REROUTES the market at the
# -200 line that feedback_heavy_fav_ml_trap_803 and the queued
# "route -200+ ML to spread" decision both name. Single value, every sport:
# -200 is the documented rule and no sport-specific evidence contradicts it.
# Override with HEAVY_ML_THRESHOLD env for a shadow run at another level.
HEAVY_ML_THRESHOLD = int(os.environ.get('HEAVY_ML_THRESHOLD', '-200'))

_JUICE_TRAP_LONG_DOG_BY_SPORT = {
    'MLB':   +250,
    'NCAAF': +400,   # football underdogs regularly +400+ in mismatches
    'NFL':   +400,
    'NCAAB': +450,
    'NBA':   +450,
}


def _read_ml_price(pp: dict, ctx: dict) -> int | None:
    """Read the ML price for pp.side from ctx across sport-specific key aliases.

    MLB ctx uses `home_ml_close`; NCAAF ctx uses `close_home_ml`. This
    normalizes across both without forcing a schema change. Returns None
    when no key resolves or the value doesn't parse to int.
    """
    cur_side = str(pp.get('side', '')).upper()
    if cur_side == 'HOME':
        candidates = [
            ctx.get('home_ml_close'), ctx.get('home_ml_odds'), ctx.get('home_ml_open'),
            ctx.get('close_home_ml'), ctx.get('open_home_ml'),
        ]
    elif cur_side == 'AWAY':
        candidates = [
            ctx.get('away_ml_close'), ctx.get('away_ml_odds'), ctx.get('away_ml_open'),
            ctx.get('close_away_ml'), ctx.get('open_away_ml'),
        ]
    else:
        return None
    for p in candidates:
        if p is None: continue
        try: return int(p)
        except (TypeError, ValueError): continue
    return None


# == 2026-12-02 . THE LONG-DOG CEILING IS A WITHDRAWAL, NOT A DEMOTION ==
# Measured on every graded moneyline receipt carrying a price (n=1,818,
# all sports, all surfaces), ROI at the posted price:
#
#     band             record      hit      ROI       n
#     <= -400           29-3     90.6%    -0.72%     32
#     -400 .. -250      88-30    74.6%    +0.79%    118
#     -250 .. -150     438-242   64.4%    -0.82%    680
#     -150 .. 0        425-327   56.5%    +1.28%    752
#     0 .. +150         92-105   46.7%    +0.22%    197
#     +150 and longer    9-30    23.1%   -38.49%     39   <-- withdrawn
#       of which +200+   0-19     0.0%  -100.00%     19
#       of which +250+   0-11     0.0%  -100.00%     11
#
# Everything from -400 to +150 sits inside a point of break-even; past +150
# it falls off a cliff and never recovers. n=39 clears the n>=30 gate, and
# the sub-bands are monotone, so this is a measurement and not one bad cell.
# +150 is also exactly where the standing prop band stops (-300..+150),
# arrived at here independently.
#
# WHY NOT A DEMOTION. apply_juice_trap_gate above already names "long-dog
# ML at +250+" as the mirror trap, and it could not help: it returns early
# unless the tier is PRIME or STRONG, and it steps down exactly one tier.
# The 12-01 pick that caused this was already COVERAGE, so the early return
# fired first and the one-step demote had nowhere to go
# (feedback_a_tier_cap_is_not_a_gate). This gate therefore runs at ANY tier
# and withdraws.
#
# The low end is deliberately NOT touched. -400 and below is 29-3 at
# -0.72%, which is break-even and not a trap; the documented heavy-fav
# -200+ trap is about RUN-LINE covers, a different market.
ML_DOG_PRICE_CEILING = 150

# ══ 2026-12-04 · A LONE SIGNAL ON A DOG IS THE WORST BUCKET IN THE ENGINE ══
# apply_ml_dog_price_ceiling_gate withdraws anything longer than +150. The
# band it leaves open, +100..+150, splits hard on CORROBORATION rather than
# on price. Graded from signal_attribution joined to each sport's close ML:
#
#     +100..+150, 1 signal    21-35  37.50%  ROI -20.66%  -11.57u  z -2.23
#     +100..+150, 2 signals    8-6   57.14%  ROI +28.29%   +3.96u  z +0.36
#     +100..+150, 3+ signals   5-4   55.56%  ROI +13.78%   +1.24u  z +0.19
#
# and the same split holds across every price band, so it is not the price
# wearing a disguise:
#
#     band          1 signal      2-3        4+
#     <=-250          -1.65%    -3.70%    +7.73%
#     -250..-150      -2.78%    +0.20%    +0.65%
#     -150..-100      -7.65%    -2.03%   +11.23%
#
# 70.9% of picks in the dog band are single-signal, which is why the bucket
# is big enough to matter: it is -11.57u of real loss. The multi-signal dog
# buckets measure POSITIVE but at n=14 and n=9, so they are left alone
# rather than promoted -- this gate only removes the measured-negative one.
#
# Why corroboration and not conviction: a lone signal's weight is usually a
# PRIOR, not an earned rate (47 of 100 enabled NFL game signals sit at n<30
# and 18 at no sample), so conviction on a one-signal pick is asserting
# precision nothing supplied.
ML_DOG_MIN_SIGNALS = int(os.environ.get('ML_DOG_MIN_SIGNALS', '2'))

# ══ 2026-12-05 · AND A 37% BUCKET IS A 63% BUCKET ON THE OTHER SIDE ══
# ANDY: "if we know somehting hits 37% of the time why cant we use that data
# as an anti signal?" He is right, and withdrawing the bucket left the money
# on the table. Graded at the OPPOSITE side's own stored price, never -110:
#
#     lone-signal ml dog, +100..+150
#         as published   21-35  37.50%  ROI -20.66%  -11.57u
#         FADED          35-21  62.50%  ROI  +7.37%   +4.13u
#         fade 1st half  17-11  60.71%  ROI  +4.00%   n=28
#         fade 2nd half  18-10  64.29%  ROI +10.74%   n=28
#
# It survives the split. Withdrawing earns 0u, publishing as-is loses
# 11.57u, fading makes 4.13u -- so the fade is the correct action and the
# withdrawal was leaving 15.7u unclaimed.
#
# THE FADE IS SCOPED, NOT A BLANKET INVERSION, because the controls say so:
# fading lone-signal FAVOURITES returns -11.47% (z=-10.44, negative in both
# halves) and fading 2+ favourites -4.67%. And of six per-signal fade
# candidates only two held both halves -- ncaaf_home_field_baseline went
# +51.61% then -11.92%, ANCHOR +38.23% then -61.63%. A losing cell is not an
# anti-signal; this one earned the flip by inverting out of sample, and the
# others did not ([[feedback_a_fade_needs_a_negative_correlation]]).
#
# Tier is capped at LEAN. n=56 with both halves positive is a lean, not a
# lock, and the conviction was earned for the side we are now leaving.
ML_DOG_FADE = os.environ.get('ML_DOG_FADE', '1') == '1'
ML_DOG_FADE_TIER_CAP = 'LEAN'


def apply_ml_dog_price_ceiling_gate(pp: dict | None, ctx: dict,
                                    sport: str = 'MLB') -> dict | None:
    """Withdraw a moneyline priced longer than +150. Any tier.

    No-op when pp is absent, not an ML, or no price resolves -- an absent
    price is posted_market_gate's job, and guessing one here would gate
    games on a number nobody quoted.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        if str(pp.get('type', '')).lower() != 'ml':
            return pp
        o = _read_ml_price(pp, ctx)
        if o is None or o <= ML_DOG_PRICE_CEILING:
            return pp
        pp['_price_ceiling'] = {
            'side_price': o,
            'ceiling': ML_DOG_PRICE_CEILING,
            'orig_tier': pp.get('tier'),
            'sport': sport,
            'basis': ('graded ml receipts at +150 and longer: 9-30, 23.1%, '
                      'ROI -38.49%, n=39; +200 and longer 0-19'),
            'reason': (f'Moneyline withdrawn: side price +{o} is longer than '
                       f'the measured +{ML_DOG_PRICE_CEILING} ceiling, where '
                       f'graded picks run 9-30 for -38.49% ROI (n=39).'),
        }
        pp['tier'] = 'COVERAGE'
    except Exception:
        pass
    return pp


#: == 2026-12-06 . TWO SURFACES, OPPOSITE SIDES, ONE GUARANTEED LOSS ==
#:
#: ANDY, on which surface should yield: "Fade since it sbetter right?"
#: Measured, and yes -- but only on SPREADS, and that is the whole gate.
#:
#: consistency_watchdog's `cross_surface_opposite_sides` had been CRITICAL on
#: an NBA game (fade: Orlando, sweat_card: Cleveland). It is not a glitch.
#: Over 2026-09-01..12-06, every opposite-side collision between the Fade and
#: a curated surface is on the SPREAD market -- 11 of 11, six against
#: sweat_card and five against sharp_card, across NBA and NCAAF. In every one
#: the Fade took the DOG and the curated surface took the FAVOURITE, so the
#: pair goes exactly 1-1 by construction and the vig is a guaranteed loss on
#: a user who holds both.
#:
#: WHO IS RIGHT, on the market that actually collides (graded, posted odds):
#:
#:     fade / rl        84-64   56.8% (+-4.1)   ROI  +7.93%   n=147
#:     sharp_card / rl  70-73   49.0% (+-4.2)   ROI  -4.19%   n=119
#:     sweat_card / rl  32-42   43.2% (+-5.8)   ROI -14.02%   n=62
#:
#: All three clear n>=30 and the Fade is 12 to 22 points of ROI ahead. Note
#: BOTH curated surfaces are negative on spreads with or without a
#: collision, so declining to publish the curated side is an improvement on
#: its own terms -- this gate does not rest on the Fade being right, only on
#: the curated spread being wrong.
#:
#: SPREADS ONLY, because the Fade is NOT better anywhere else:
#:
#:     fade / total     31-35   47.0% (+-6.2)   ROI  -8.82%   n=66
#:     sweat_card/total 43-20   68.3% (+-6.3)   ROI +30.30% at -110, n=63
#:     sharp_card / ml 133-76   63.6% (+-3.5)   ROI  +5.43%   n=204
#:
#: and the Fade has no graded `ml` cell at all. A gate that let the Fade win
#: every collision would hand totals to a -8.82% surface.
#:
#: SPREAD BANDS, because the edge is not flat across the line. At
#: |line| <= 7, where the collisions actually sit, the two surfaces are
#: mirror images and both cells are well powered:
#:
#:     fade       |line| <= 7   46-30   60.5%   ROI +14.79%   n=75
#:     sharp_card |line| <= 7   37-51   42.0%   ROI -12.24%   n=80
#:
#: a 27-point gap. Above 7 neither surface has a supported claim
#: (fade 7.5-10.5 +2.30% n=41 and >10.5 -1.24% n=31; sharp_card n=24
#: and n=23). The gate still resolves those collisions toward the
#: Fade -- any resolution removes a guaranteed loss, and on a thin
#: cell that costs nothing measurable -- but the thinness is recorded
#: here so nobody later mistakes it for evidence.
#:
#: WHY WITHDRAW RATHER THAN FLIP. The Fade publishes its own play, so
#: withdrawing the curated pick leaves the user
#: with ONE actionable side instead of two contradictory ones -- the Fade's,
#: the better one. Flipping the curated pick onto the Fade's side would
#: double the same bet across surfaces and inflate the record with one
#: outcome counted twice.
#:
#: WHY NOT AT THE RECEIPT LAYER. receipt_invariants.check_line_coherence
#: already settled that question for this exact shape: refusing the second
#: receipt leaves a pick visible on a surface with NO receipt behind it, and
#: an unrecorded play cannot be graded at all. So the collision has to be
#: resolved where the pick is CHOSEN, which is here, in the one chain both
#: cards read through.
#:
#: The head-to-head record decides nothing and is deliberately not used:
#: fade 5-6 against curated 6-5 on n=11, both +-15.1.
FADE_COLLISION_GATE = os.environ.get('FADE_COLLISION_GATE', '1') == '1'

#: Markets this gate governs. `total` and `ml` are deliberately absent --
#: see the table above.
FADE_COLLISION_MARKETS = frozenset({'rl', 'spread', 'puckline', 'pl'})


#: (sport, game_date) -> {(game_id, market): side}. One read per date per
#: process; the Fade publishes once a day and this gate is called per pick.
_FADE_SIDES_CACHE: dict = {}


def _fade_published_sides(sport: str, game_date: str) -> dict | None:
    """{(game_id, market): HOME/AWAY} for the Fade's PUBLISHED plays.

    == 2026-12-06 . THE FIRST VERSION OF THIS READ THE WRONG COLUMN ==
    It read `consensus_fade_flag` / `consensus_fade_side` off the context
    row, which is a DIFFERENT feature -- `detect_consensus_fade.py` writes
    those, and they carry no market. Measured before shipping: the gate
    would have withdrawn 0 of 640 spread picks, because NCAAB/NBA/NHL have
    no such columns at all and NCAAF/NFL have them with the flag true on
    zero rows. A dead gate that reads green
    ([[feedback_zero_audit_rows_prove_a_guard_never_fired]],
    [[feedback_absent_key_makes_a_gate_dead]]).

    The Fade surface is built by `generate_the_fade.py` from `line_snapshot`
    public splits, and its plays carry (game_id, market, pick_side). Its
    cache key is ambiguous -- `fade_public_{date}` rows exist with a
    different payload shape and no market -- so the gate reads the
    PUBLISHED RECEIPT instead, which is unambiguous, is the same thing
    consistency_watchdog compares, and cannot drift from what the user was
    shown.

    ORDERING. The Fade runs in its own workflow (`the_fade.yml`), not
    `daily_card.yml`, so it can publish after the cards compose -- today it
    landed 20:59Z. When that happens this returns no entry for the game and
    the gate does nothing on that run; `apply_pick_gates_post_pass.py` then
    re-applies the gates later and catches it. The gate is idempotent, so a
    second application is harmless.

    Returns None when the read FAILS, which the caller treats as "do not
    judge" -- distinct from {} meaning "the Fade published nothing".
    """
    key = (str(sport or '').upper(), str(game_date or ''))
    if key in _FADE_SIDES_CACHE:
        return _FADE_SIDES_CACHE[key]
    if not key[1]:
        return None
    sb = os.environ.get('SUPABASE_URL')
    k = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
         or os.environ.get('SUPABASE_KEY'))
    if not sb or not k:
        return None
    try:
        r = requests.get(
            f'{sb.rstrip("/")}/rest/v1/public_receipts',
            headers={'apikey': k, 'Authorization': f'Bearer {k}'}, timeout=20,
            params={'select': 'game_id,market,pick_side,pick_line,pick_label',
                    'game_date': f'eq.{key[1]}', 'surface': 'eq.fade',
                    'sport': f'eq.{key[0]}', 'limit': '500'})
        if r.status_code != 200:
            return None
        out = {}
        for x in (r.json() or []):
            gid = str(x.get('game_id') or '')
            mkt = str(x.get('market') or '').lower()
            side = str(x.get('pick_side') or '').upper().strip()
            if not gid or not mkt or side not in ('HOME', 'AWAY'):
                continue
            out[(gid, mkt)] = side
        _FADE_SIDES_CACHE[key] = out
        return out
    except requests.exceptions.RequestException:
        return None


def _fade_side(ctx: dict, market: str) -> str | None:
    """The side the Fade published on this game and market, or None."""
    if not isinstance(ctx, dict):
        return None
    idx = _fade_published_sides(ctx.get('sport') or '',
                                ctx.get('game_date') or '')
    if not idx:
        return None
    gid = str(ctx.get('game_id') or '')
    if not gid:
        return None
    # The Fade files spreads under 'rl'; a caller may arrive with another
    # spelling, so try the pick's own market and then 'rl'.
    for mk in (str(market or '').lower(), 'rl'):
        hit = idx.get((gid, mk))
        if hit:
            return hit
    return None


def apply_fade_collision_gate(pp: dict | None, ctx: dict,
                              sport: str = 'MLB') -> dict | None:
    """Withdraw a curated SPREAD pick when the Fade holds the other side.

    See FADE_COLLISION_GATE for the measurement. Totals and moneylines are
    untouched, and so is a spread the Fade agrees with.
    """
    try:
        if not FADE_COLLISION_GATE:
            return pp
        if not (pp and isinstance(pp, dict)):
            return pp
        market = str(pp.get('type') or pp.get('market') or '').lower()
        if market not in FADE_COLLISION_MARKETS:
            return pp
        side = str(pp.get('side') or '').upper().strip()
        if side not in ('HOME', 'AWAY'):
            # Without a readable side the collision cannot be judged. Say so
            # rather than pass silently: a gate that abstains quietly is how
            # three sports ran ungated for two months.
            out = dict(pp)
            out['_fade_collision_skipped'] = (
                f'spread pick carries side={pp.get("side")!r}, so the Fade '
                f'collision could not be judged')
            return out
        fade = _fade_side(ctx, market)
        if fade is None and not isinstance(
                _fade_published_sides(ctx.get('sport') or '',
                                      ctx.get('game_date') or ''),
                dict):
            # The read failed. Say so rather than letting an
            # unreadable Fade look like a Fade with no play.
            out = dict(pp)
            out['_fade_collision_skipped'] = (
                'could not read the Fade\'s published plays for this '
                'date, so the collision was not judged')
            return out
        if fade is None or fade == side:
            return pp
        out = dict(pp)
        out['conviction'] = 0
        out['tier'] = 'COVERAGE'
        out['_fade_collision'] = {
            'withdrawn_side': side,
            'fade_side': fade,
            'market': market,
            'sport': sport,
            'fade_pct': ctx.get('consensus_fade_pct'),
            'fade_n': ctx.get('consensus_fade_n'),
            'why': ('the Fade holds the other side of this spread and the '
                    'Fade is the better surface on spreads: fade/rl +7.93% '
                    'on n=147 against sharp_card/rl -4.19% (n=119) and '
                    'sweat_card/rl -14.02% (n=62). Publishing both sides '
                    'makes one a guaranteed loss, and the curated spread is '
                    'negative on its own terms.'),
        }
        return out
    except Exception as _e:                                    # noqa: BLE001
        # A gate must never be the reason a card fails to build, but a
        # swallowed exception is how the dog gate silently did nothing for a
        # day. Stamp it and move on.
        out = dict(pp) if isinstance(pp, dict) else pp
        if isinstance(out, dict):
            out['_fade_collision_error'] = f'{type(_e).__name__}: {_e}'
        return out


def apply_ml_dog_corroboration_gate(pp: dict | None, ctx: dict,
                                    sport: str = 'MLB') -> dict | None:
    """Withdraw a moneyline DOG backed by a single signal. Any tier.

    See ML_DOG_MIN_SIGNALS for the measured band table. In short: inside the
    +150 ceiling the dog band runs -20.66% on one signal (21-35, n=56,
    z=-2.23) and positive on two or more, and the same ordering holds in
    every favourite band too.

    FAVOURITES ARE NOT TOUCHED. Single-signal favourites are the engine's
    highest-volume bucket and only mildly negative (-3.72% on n=587); they
    are a separate question with a separate fix, and widening this gate to
    cover them would withdraw most of the card on a measurement that does
    not support it.

    AN UNCOUNTABLE TRAIL DOES NOT FIRE THE GATE. lr_v1 picks carry no
    `_ensemble_sources`, so the signal count is unknown rather than one.
    Gating on an absent field is how a guard ends up refusing everything it
    cannot see; this passes and stamps why, so the skip is auditable rather
    than silent.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        if str(pp.get('type', '')).lower() != 'ml':
            return pp
        o = _read_ml_price(pp, ctx)
        if o is None or o <= 0:
            return pp                      # favourite, or no price quoted
        srcs = pp.get('_ensemble_sources')
        if not isinstance(srcs, list) or not srcs:
            pp['_dog_corroboration_skipped'] = {
                'reason': ('no _ensemble_sources on this pick, so the signal '
                           'count is unknown rather than one -- gate not '
                           'applied'),
                'side_price': o,
                'engine': pp.get('_engine'),
            }
            return pp
        n = len(srcs)
        if n >= ML_DOG_MIN_SIGNALS:
            return pp
        orig_side = str(pp.get('side') or '').upper()
        if orig_side not in ('HOME', 'AWAY'):
            return pp
        orig_tier = pp.get('tier')
        orig_label = pp.get('label')
        stamp = {
            'side_price': o,
            'signals': n,
            'required': ML_DOG_MIN_SIGNALS,
            'orig_side': orig_side,
            'orig_label': orig_label,
            'orig_tier': orig_tier,
            'sport': sport,
            'basis': ('ml dogs by corroborating signal count: 1 signal '
                      '21-35, 37.50%, ROI -20.66% (n=56, z=-2.23); '
                      '2 signals 8-6 +28.29%; 3+ 5-4 +13.78%. Ordering '
                      'holds inside every favourite price band too.'),
        }
        if not ML_DOG_FADE:
            stamp['reason'] = (
                f'Moneyline dog withdrawn: +{o} backed by {n} signal, under '
                f'the {ML_DOG_MIN_SIGNALS} the measured split requires. One '
                f'signal on a dog runs 21-35 for -20.66% ROI (n=56).')
            pp['_dog_corroboration'] = stamp
            pp['tier'] = 'COVERAGE'
            return pp
        # FADE IT. A 37.50% bucket is a 62.50% bucket on the other side, and
        # the flip held +4.00% / +10.74% across the two halves.
        other = 'AWAY' if orig_side == 'HOME' else 'HOME'
        team = ctx.get('away_team' if other == 'AWAY' else 'home_team')
        new_px = _read_ml_price({'type': 'ml', 'side': other}, ctx)
        if team is None or new_px is None:
            # Cannot name or price the other side, so the fade is not
            # actionable. Withdraw rather than ship a side with no price --
            # a label with no number is how an unpriced pick reaches a
            # record.
            stamp['reason'] = (
                f'Moneyline dog withdrawn rather than faded: +{o} on {n} '
                f'signal, and the opposite side has '
                f'{"no stored price" if new_px is None else "no team name"} '
                f'so the fade could not be priced.')
            pp['_dog_corroboration'] = stamp
            pp['tier'] = 'COVERAGE'
            return pp
        step = {'PRIME': ML_DOG_FADE_TIER_CAP, 'STRONG': ML_DOG_FADE_TIER_CAP,
                'LEAN': ML_DOG_FADE_TIER_CAP, 'LIGHT_LEAN': 'LIGHT_LEAN',
                'COVERAGE': 'COVERAGE'}
        stamp['faded_to'] = other
        stamp['faded_price'] = new_px
        stamp['reason'] = (
            f'FADED off {orig_label or orig_side}: a moneyline dog at +{o} '
            f'backed by {n} signal runs 21-35 (37.50%, ROI -20.66%, n=56), '
            f'and the other side at that price runs 35-21 (62.50%, '
            f'ROI +7.37%), holding +4.00% and +10.74% across both halves. '
            f'Tier capped at {ML_DOG_FADE_TIER_CAP} -- the conviction was '
            f'earned for the side we just left.')
        pp['side'] = other
        pp['label'] = f'{team} ML'
        pp['odds'] = new_px
        pp['tier'] = step.get(str(orig_tier or 'LEAN').upper(),
                              ML_DOG_FADE_TIER_CAP)
        pp['_dog_faded'] = stamp
    except Exception as ex:                                    # noqa: BLE001
        # A bare `pass` here hid a NameError in this gate for its whole
        # first draft: the gate silently did nothing and the pick shipped
        # unchanged, which is indistinguishable from the gate deciding not
        # to fire. Stamp the failure so a dead gate is visible on the row.
        try:
            pp['_dog_gate_error'] = f'{type(ex).__name__}: {str(ex)[:160]}'
        except Exception:                                      # noqa: BLE001
            pass
    return pp


def apply_juice_trap_gate(pp: dict | None, ctx: dict, sport: str = 'MLB') -> dict | None:
    """Demote ML PRIME/STRONG picks with heavy-fav or long-dog trap prices.

    Per user memory feedback_heavy_fav_ml_trap_803 + prop juice-trap
    discipline: heavy-fav ML at -200+ is a documented trap; long-dog ML
    at +250+ is the mirror trap. 8/28 slate had NYY -173 (PRIME 92),
    ATL -229 (STRONG 79), CHC -199 (STRONG 78) all shipping through
    juice-trap prices with no gate.

    Rule (thresholds per-sport):
        odds <= heavy_fav_floor  → demote one tier (PRIME→STRONG, STRONG→LEAN)
        odds >= long_dog_ceiling → demote one tier

    NCAAF/NFL floor is -300 (user directive 2026-09-01) because football
    prices heavy favs into the -1000+ range that MLB never sees. NOTE:
    for full-market REROUTE (swap ML → spread/total when trapped), use
    `reroute_ml_if_trapped()` in tandem — this function only demotes.
    """
    try:
        if not (pp and isinstance(pp, dict)): return pp
        if str(pp.get('type', '')).lower() != 'ml': return pp
        if pp.get('tier') not in ('PRIME', 'STRONG'): return pp

        o = _read_ml_price(pp, ctx)
        if o is None: return pp

        heavy_fav_floor  = _JUICE_TRAP_HEAVY_FAV_BY_SPORT.get(sport, -200)
        long_dog_ceiling = _JUICE_TRAP_LONG_DOG_BY_SPORT.get(sport, +250)

        # Juice-trap band
        if o > heavy_fav_floor and o < long_dog_ceiling: return pp  # fair price

        old = pp['tier']
        new_tier = 'STRONG' if old == 'PRIME' else 'LEAN'
        trap_kind = f'heavy-fav trap <={heavy_fav_floor}' if o <= heavy_fav_floor \
                    else f'long-dog trap >=+{long_dog_ceiling}'
        reason = f'juice-trap demote ({sport}): side price {o} ({trap_kind})'
        pp['_juice_trap'] = {'orig_tier': old, 'side_price': o, 'reason': reason, 'sport': sport}
        pp['tier'] = new_tier
        tier_cap = {'LEAN': 55, 'STRONG': 65}
        if isinstance(pp.get('conviction'), (int, float)):
            pp['conviction'] = min(int(pp['conviction']), tier_cap.get(new_tier, 55))
    except Exception:
        pass
    return pp


def reroute_ml_if_trapped(decision, ctx: dict, sport: str = 'NCAAF'):
    """When ensemble's top pick is ML at trap-priced odds, reroute the
    `top_market` to spread or total using the ensemble's own scores.

    Motivation (2026-09-01): NCAAF Week 1 has 50-point favorites priced
    at -3000+ ML. Even when ensemble correctly scores Missouri as the
    winner, surfacing "Missouri ML -3000" is a garbage recommendation
    because no one lays that price. The correlated spread or total
    almost always carries the real edge.

    Rule:
      - If top_market == 'ml' AND ML price for pp.side violates the
        juice-trap band for this sport → find the next-best MarketDecision
        (rl or total) whose score >= LEAN floor and swap top_market to it.
      - If neither alt clears LEAN floor → leave decision.top_market
        untouched (a downstream tier demote will still catch it).

    Returns decision (mutated in place). No-op if decision is None or
    top_market isn't ML.
    """
    try:
        if decision is None: return decision
        if getattr(decision, 'top_market', None) != 'ml': return decision

        top = decision.top()
        if not top or not top.pick: return decision

        # Build a fake pp for _read_ml_price
        fake_pp = {'side': top.side, 'type': 'ml'}
        o = _read_ml_price(fake_pp, ctx)
        if o is None: return decision

        heavy_fav_floor  = _JUICE_TRAP_HEAVY_FAV_BY_SPORT.get(sport, -200)
        long_dog_ceiling = _JUICE_TRAP_LONG_DOG_BY_SPORT.get(sport, +250)
        if o > heavy_fav_floor and o < long_dog_ceiling: return decision

        # 2026-09-03 USER DIRECTIVE ("don't show -3000 ML as a take,
        # pick spread or total when juicier than -300"):
        # ALWAYS reroute juiced ML to the best-scoring alt market
        # regardless of alt's absolute score. Prior LEAN_FLOOR=0.3 guard
        # left "Rutgers ML" (at -9000) intact because both spread and
        # total scored below 0.3 on Rutgers @ UMass. User doesn't want
        # a juiced ML to survive as the take; a low-signal spread with
        # a LOW CONVICTION chip is a better UX than a garbage ML price.
        # 2026-09-29 · A REROUTE MUST NOT LAND IN A BARRED MARKET.
        # This runs AFTER score_game has already excluded barred markets
        # from the top-pick race, and it mutates top_market directly — so a
        # trapped ML was being rerouted straight into a football total.
        # Measured: 8 of 67 upcoming NCAAF rows carried a `total` pick from
        # ensemble_v2 even though score_game returns ml/rl for every one of
        # them. This loop is why, and it even tries 'total' FIRST.
        #
        # Third path today that undid the same suppression by choosing or
        # keeping a prior/alternative market: the market-selection stability
        # gate, pick_lock.preserve_published, and now this. Any code that
        # re-picks a market has to consult the same barred set.
        try:
            from ensemble_scorer import TOP_PICK_BARRED
            _barred = TOP_PICK_BARRED.get(str(sport or '').upper(), set())
        except Exception:
            _barred = set()
        candidates = []
        for alt_market in ('rl', 'total'):
            if alt_market in _barred: continue
            alt = getattr(decision, alt_market, None)
            if alt is None or not alt.pick: continue
            candidates.append((alt_market, alt))
        if not candidates:
            # Truly no non-ML alternative — leave as ML for downstream
            # juice-trap demote (COVERAGE + LOW CONVICTION chip in UI).
            return decision
        # Pick the highest-scoring alternative (any score)
        candidates.sort(key=lambda x: -float(x[1].score))
        new_market, new_top = candidates[0]

        orig_market = decision.top_market
        orig_label = top.display_label
        decision.top_market = new_market
        # Attach an audit trail on the new top so the write path can
        # stamp it into primary_play for observability.
        setattr(new_top, '_ml_reroute', {
            'orig_market': orig_market,
            'orig_label': orig_label,
            'orig_ml_price': o,
            'reason': f'ML price {o} in juice-trap band ({sport}: '
                      f'<={heavy_fav_floor} or >=+{long_dog_ceiling}); '
                      f'rerouted to {new_market} (score {new_top.score:.2f})',
        })
    except Exception:
        pass
    return decision


def apply_oc_flip_gate(pp: dict | None, ctx: dict) -> dict | None:
    """Flip ensemble picks when OddsCrowd sharp $ conviction dissents.

    Empirical from a 14d audit RUN 2026-08-25, in MLB season: when ensemble
    picks side X on ML/RL/TOTAL and OC has money% >= 60 on the OPPOSITE
    side, our pick lost 7-30 (81%). Flipping to OC's side would have won
    30-7 (81%). Same principle for RL / TOTAL — OC dissent with money
    conviction is a real reversal signal.

    ══ 2026-11-14 · THAT SAMPLE IS MLB AND IT IS THE ONLY ONE ══════════
    The 7-30 above is an August MLB measurement. This gate now fires almost
    entirely on football, where it has NEVER been re-measured. Measured
    2026-11-14 on every graded _oc_flipped ML pick:

        NCAAF  flipped (published) side  3-4   42.9%  n=7
               original side would be    4-3   57.1%
        NFL                              n=0
        NHL                              1-1          n=2

    n=7 is far under the n>=30 gate, so this is NOT a finding that the rule
    is wrong — it is a finding that the rule is unmeasured where it runs.
    Until there is a per-sport sample, treat a flip here as an unvalidated
    override and do not let it reach a surface that implies measurement.
    9 of 15 _oc_flipped NCAAF picks since 10-01 reached a publishable tier,
    one of them a Dog of the Day.

    Applied post-ensemble so the audit trail preserves the ensemble's raw
    pick alongside the flipped output. Downgrades tier one step to signal
    the flip is a defensive move (not the ensemble's original conviction).

    No-op when pp is None, non-ensemble, or OC absent.
    """
    try:
        if not (pp and isinstance(pp, dict)): return pp
        if pp.get('_engine') != 'ensemble_v2': return pp

        oc = ctx.get('oddscrowd_snapshot') if isinstance(ctx.get('oddscrowd_snapshot'), dict) else None
        if not oc: return pp

        mkt = str(pp.get('type', '')).lower()
        if mkt not in ('ml', 'rl', 'total'): return pp

        cur_side = str(pp.get('side', '')).upper()
        if not cur_side: return pp

        seg = oc.get(mkt) if isinstance(oc.get(mkt), dict) else None
        if not seg or not seg.get('pick'): return pp

        oc_pick = str(seg.get('pick', '')).upper()
        try:
            oc_money = float(seg.get('money') or 0)
        except (TypeError, ValueError):
            oc_money = 0.0

        if not oc_pick or oc_pick == cur_side:
            return pp

        # 2026-08-25 per-market threshold tightening.
        # 14d audit split by market:
        #   ML/RL dissent @ money>=60  → 81% fade edge (7-30) ✓ keep
        #   TOTAL dissent @ money>=60  → 55% fade edge only (12-10) — noise
        #   TOTAL dissent @ money>=70  → 76% fade edge (3-13) ✓ tighter
        # Totals get more market money at fair juice, so OC-alone dissent
        # doesn't clear the noise floor until money% is louder. Require
        # money>=70 on totals; keep 60 on ML/RL.
        money_threshold = 70 if mkt == 'total' else 60
        if oc_money < money_threshold:
            return pp

        # == 2026-12-02 . NEVER FLIP INTO A MARKET THE BOOKS DO NOT POST ==
        # The MVSU flip consumed `oddscrowd_snapshot.ml.money = 77` on a
        # game whose close_home_ml AND close_away_ml are both NULL -- a
        # money split describing a market that does not exist. 12 of the
        # 100 flips on file sit on an unpriced market.
        #
        # REFUSED, not demoted: a demotion still publishes a side, and there
        # is no price for that side to be published at. The row already
        # carried `_unactionable: UNQUOTED` from posted_market_gate, which
        # demoted it to COVERAGE and did NOT stop the receipt -- so a second
        # demotion would have changed nothing
        # (feedback_a_tier_cap_is_not_a_gate).
        if mkt == 'ml':
            _px = [ctx.get(k) for k in
                   ('close_home_ml', 'close_away_ml', 'home_ml_close',
                    'away_ml_close', 'home_ml_odds', 'away_ml_odds')]
            if not any(v is not None for v in _px):
                pp['_oc_flip_blocked'] = {
                    'reason': ('OC-flip refused: no posted moneyline on this '
                               'game, so the money split it would act on '
                               'describes a market the books do not carry.'),
                    'oc_money_pct': oc_money,
                    'oc_pick': oc_pick,
                    'mc_prob_orig_side': None,
                }
                return pp

        # 2026-08-26 MC-DISSENT BLOCK. 8/25 audit finding: OC-flip fell
        # 1-5 that night (running 9-7 vs the 8-2 head start). The one
        # obvious loss was Over 8.5 COL/WSH — OC 90% money OVER triggered
        # a flip, but MC sim projected 6.31 total (81% UNDER probability).
        # MC was right (actual 4). Rule: if MC has HIGH probability for the
        # side we're about to flip AWAY from, respect the sim and skip the
        # flip. Thresholds set conservatively so this only blocks the
        # loudest MC dissents.
        # == 2026-12-02 . THIS BLOCK READ KEYS THAT DO NOT EXIST ========
        # `mc.get('mc_p_home_win') or mc.get('mc_home_win_prob')` was always
        # None, so mc_prob_orig was always None and the block never fired.
        # The proof is in the data, not in a reading of the code: ZERO rows
        # carry `_oc_flip_blocked`, in any sport, ever, against 100 rows
        # carrying `_oc_flipped`. See _mc_prob_for_side for the key census.
        # A guard nobody has seen fail is not a guard
        # (feedback_a_gate_reading_an_unselected_column_always_passes,
        #  feedback_absent_key_makes_a_gate_dead).
        #
        # WHAT IT COST WHILE DEAD. 2026-12-01, Michigan -40.5 at home
        # against an 0-6 Mississippi Valley St.: the ensemble had Michigan
        # ML, the sim had Michigan at 99.4%, OddsCrowd reported 77% "money"
        # on the away side of a moneyline the books do not post, and the
        # flip went through. It shipped as `Mississippi Valley St. ML` at
        # +3300 and lost (receipt 5539553). The honest Michigan write-up was
        # then nulled by jerry_pick_scrub, which was doing its job -- it
        # aligns prose to the pick, and the pick was already wrong.
        #
        # REPLAYED over all 100 flips on file with the real keys read: 12
        # would be blocked, 9 of them graded ML, and on 6 of those 9 the
        # side we flipped AWAY from won. The rule itself is still
        # unmeasured -- shipped side 11-16 against 16-11 for the original,
        # n=27, under the n>=30 gate -- so this restores the brake the code
        # already intended and claims no verdict on the rule.
        mc = ctx.get('mc_probabilities')
        if isinstance(mc, dict):
            mc_block = False
            # Thresholds are UNCHANGED from the 2026-08-26 tightening (60%
            # on a total, 58% on an ML). They have never once been
            # exercised, so this is their first live sample, not a re-tune.
            mc_prob_orig = _mc_prob_for_side(mc, mkt, cur_side)
            if mc_prob_orig is not None:
                if mc_prob_orig >= (0.60 if mkt == 'total' else 0.58):
                    mc_block = True
            if mc_block:
                # Attach an audit note so we can see WHY flip was skipped.
                pp['_oc_flip_blocked'] = {
                    'reason': f'MC dissent block: MC has {float(mc_prob_orig)*100:.0f}% '
                              f'conviction on {cur_side} — skipping OC-flip to {oc_pick}.',
                    'oc_money_pct': oc_money,
                    'oc_pick': oc_pick,
                    'mc_prob_orig_side': float(mc_prob_orig),
                }
                return pp

        # OC dissents with money conviction — flip.
        orig_side = cur_side
        orig_label = pp.get('label')
        orig_tier = pp.get('tier')

        flip_map = {'HOME': 'AWAY', 'AWAY': 'HOME', 'OVER': 'UNDER', 'UNDER': 'OVER'}
        new_side = flip_map.get(cur_side, cur_side)

        home = ctx.get('home_team', 'HOME')
        away = ctx.get('away_team', 'AWAY')
        cs = ctx.get('close_spread')
        ct = ctx.get('close_total')
        new_line = _SENTINEL = object()       # only rl ever changes the line
        if mkt == 'ml':
            new_label = f'{home} ML' if new_side == 'HOME' else f'{away} ML'
        elif mkt == 'rl':
            # ══ 2026-11-21 · THIS FLIPPED THE LABEL AND LEFT THE LINE ══════
            # The signed line was computed HERE, spent on the label string,
            # and thrown away -- `pp['line']` was never written. So a flip
            # from the dog to the favourite left the pick reading
            # `label "Texas -20.5"` beside `line +20.5`: the right number
            # with the wrong sign, on 48 of 52 `_oc_flipped` NCAAF spread
            # picks. locked_pick_line_drift reads the NUMBER, so Arkansas @
            # Texas measured as a 41-point market move (2x 20.5) and went
            # out as a CRITICAL "we publish a number nobody can bet" when
            # the published pick matched the market exactly. Iowa @ Illinois
            # did the same at 17. Two of five CRITICALs were this.
            #
            # The record was never wrong -- graders settle off the label,
            # verified on all 16 graded sign-disagreeing receipts, 6 of
            # which would have flipped result had the line been used. So
            # this is a detector-blinding defect, not a records defect.
            #
            # `primary_play.line` is signed from the PICKED SIDE's point of
            # view (documented and verified on live rows in
            # generate_sharp_card._flip_short_spread), so the opposite
            # side's number is exactly its negation. Negating OUR OWN line
            # is also what the other two flip writers already do
            # (flip_football_spreads.py `new_line = -ours`,
            # _flip_short_spread `new_line = -line`) and it needs no
            # per-sport orientation sign -- which matters, because the
            # `float(cs)` form this replaces was sport-BLIND: NFL stores
            # close_spread as the opposite convention to NCAAF/NBA, so on
            # NFL it had the label's sign backwards too.
            # feedback_magnitude_cannot_express_a_side
            # feedback_two_writers_two_words_for_a_flip
            # feedback_edge_formula_sign_audit
            _team = home if new_side == 'HOME' else away
            try:
                new_line = -float(pp.get('line'))
            except (TypeError, ValueError):
                # No line to invert. Deriving one from close_spread would
                # mean guessing the per-sport orientation, and a guessed
                # convention is indistinguishable from a known one, so the
                # label goes out without a number and repair_spread_labels.py
                # fills it with the convention it already encodes.
                new_line = _SENTINEL
                new_label = f'{_team} RL'
            else:
                new_label = f'{_team} {new_line:+g}'
        elif mkt == 'total':
            try:
                new_label = f"{'Over' if new_side == 'OVER' else 'Under'} {float(ct)}"
            except (TypeError, ValueError):
                new_label = 'Over' if new_side == 'OVER' else 'Under'
        else:
            new_label = pp.get('label')

        tier_step = {'PRIME': 'STRONG', 'STRONG': 'LEAN', 'LEAN': 'LEAN'}
        new_tier = tier_step.get(orig_tier or 'LEAN', 'LEAN')

        orig_line = pp.get('line')
        pp['side'] = new_side
        pp['label'] = new_label
        pp['tier'] = new_tier
        if new_line is not _SENTINEL:
            pp['line'] = new_line
        pp['_oc_flipped'] = {
            'orig_side': orig_side,
            'orig_label': orig_label,
            'orig_line': orig_line,
            'orig_tier': orig_tier,
            'oc_pick': oc_pick,
            'oc_money_pct': oc_money,
            # ══ 2026-11-14 · DO NOT QUOTE A FROZEN RECORD AS A LIVE ONE ══
            # This read "14d dissent-band record 7-30 (81% fade edge)" --
            # a HARDCODED literal, not a computation. It is the 2026-08-25
            # tightening sample (see the threshold comment above), taken in
            # MLB season, and it has been stamped onto every flipped pick
            # since, in a field named `reason` that audit tooling and prose
            # both read. "14d" made a sample from August read as the last
            # fortnight.
            #
            # Measured this morning on football ML, the only place this gate
            # is currently firing: the FLIPPED (published) side went 3-4,
            # n=7 -- the original side would have been 4-3. That is not
            # evidence the rule is wrong; n=7 is far under the n>=30 gate.
            # It is evidence the rule is UNMEASURED on football while
            # advertising an 81% edge, which is the part that had to stop.
            # 9 of 15 _oc_flipped NCAAF picks since 10-01 reached a
            # publishable tier carrying this claim.
            #
            # So the reason now states the RULE and the PROVENANCE of its
            # threshold, and claims no current record. A real number here
            # needs a backfilled per-sport measurement
            # (feedback_a_comment_asserting_a_measurement,
            #  feedback_signal_needs_a_direction_control).
            'reason': (f'OC dissent flip: money% {oc_money:.0f} on {oc_pick} '
                       f'vs our {orig_side}. Rule: fade our own side when it '
                       f'dissents from money at or above the threshold '
                       f'(set 2026-08-25 on an MLB sample; not re-measured '
                       f'per sport).'),
        }
        pp['sub'] = (f'OC-dissent flip. Ensemble had {orig_label}; '
                     f'OC has {oc_money:.0f}% money on the other side.')
    except Exception:
        pass
    return pp


def apply_publish_gate(pp: dict | None, ctx: dict) -> dict | None:
    """Hard-block PRIME publishes that violate any of the audit's
    publish-gate rules. Demotes to STRONG (never all the way to LEAN —
    the ensemble scored it high for a reason, we're just reducing user-
    facing conviction). Attaches `_publish_gate_reason` for audit.

    Rules (any one triggers demote):
      1. fade_share > 0.30 AND MC doesn't concur with pick by >=52%
         (fade stack driving pick without live model confirmation)
      2. sum(contribs where signal_n < 25) / adjusted_total > 0.40
         (pick is >40% ramp-up-prior — no proven evidence)
      3. TOTAL pick where 3 of {jerry_pred_total, projected_total,
         mc_mean_total} exist but fewer than 2 agree with pick within
         1.0 unit
      4. ML pick where MC pick-side prob < 0.50 (already handled by
         apply_mc_dissent_gate but include as safety)

    Only fires on PRIME tier — STRONG/LEAN pass through untouched.
    """
    try:
        if not (pp and isinstance(pp, dict)): return pp
        if pp.get('tier') != 'PRIME': return pp
        if pp.get('_engine') != 'ensemble_v2': return pp

        reasons = []
        sources = pp.get('_ensemble_sources') or []
        if not sources:
            return pp

        # Compute shares
        total_contrib = sum((s.get('contribution') or 0) for s in sources)
        if total_contrib <= 0: return pp
        fade_contrib = sum((s.get('contribution') or 0) for s in sources
                           if (s.get('signal_key') or '').endswith('_fade'))
        thin_contrib = sum((s.get('contribution') or 0) for s in sources
                           if (s.get('n') or 0) < 25)
        fade_share = fade_contrib / total_contrib
        thin_share = thin_contrib / total_contrib

        # Rule 1: fade-heavy without MC concurrence
        mkt = str(pp.get('type', '')).lower()
        side = str(pp.get('side', '')).upper()
        mc = ctx.get('mc_probabilities') if isinstance(ctx.get('mc_probabilities'), dict) else None
        mc_our = None
        if mc and mkt == 'total':
            mc_our = mc.get('mc_p_over') if side == 'OVER' else mc.get('mc_p_under')
        elif mc and mkt == 'ml':
            mc_our = mc.get('mc_p_home_win') if side == 'HOME' else mc.get('mc_p_away_win')
        try:
            mc_our_f = float(mc_our) if mc_our is not None else None
        except (TypeError, ValueError):
            mc_our_f = None

        if fade_share > 0.30 and (mc_our_f is None or mc_our_f < 0.52):
            reasons.append(f'fade_share={fade_share:.2f}>0.30 without MC concurrence '
                          f'(mc_our={mc_our_f})')

        # Rule 2: >40% ramp-up-prior chip contribution
        if thin_share > 0.40:
            reasons.append(f'thin_share={thin_share:.2f}>0.40 (pick riding tiny-sample signals)')

        # Rule 3: TOTAL model concurrence check.
        # 2026-08-27 magnitude weighting. Prior version counted binary
        # agreements: "agrees within 1.0 unit" = +1, else 0. This let picks
        # pass when 2/3 models mildly agreed but 1 model VIOLENTLY dissented.
        # LAD/ATL 8/26: Jerry projected 10.84 vs line 8.5 (+2.34 OVER on an
        # UNDER pick). Panel 7.77 UNDER, MC 7.54 UNDER — 2/3 agree, but
        # Jerry's +2.34 dissent was a screaming red flag the gate ignored.
        # Actual: 11 runs. UNDER lost.
        # New: any single model dissenting by >=2.0 units against the pick
        # triggers demotion, even when other models agree. Also keep the
        # 2/3 vote floor as backup.
        SEVERE_DISSENT_UNITS = 2.0
        if mkt == 'total':
            line = ctx.get('close_total')
            model_agreements = 0
            model_checked = 0
            severe_dissenters = []
            def _check_model(name, val, line_v, pick_side):
                nonlocal model_agreements, model_checked
                if val is None or line_v is None: return
                try:
                    diff = float(val) - float(line_v)
                except (TypeError, ValueError):
                    return
                model_checked += 1
                if pick_side == 'OVER':
                    if diff > -1.0: model_agreements += 1
                    if diff <= -SEVERE_DISSENT_UNITS:
                        severe_dissenters.append(f'{name} projects {val} vs line {line_v} '
                                                 f'({diff:+.2f} units UNDER of an OVER pick)')
                elif pick_side == 'UNDER':
                    if diff < 1.0: model_agreements += 1
                    if diff >= SEVERE_DISSENT_UNITS:
                        severe_dissenters.append(f'{name} projects {val} vs line {line_v} '
                                                 f'({diff:+.2f} units OVER of an UNDER pick)')
            _check_model('jerry_pred_total', ctx.get('jerry_pred_total'), line, side)
            _check_model('projected_total', ctx.get('projected_total'), line, side)
            if mc:
                _check_model('mc_mean_total', mc.get('mc_mean_total'), line, side)
            if severe_dissenters:
                reasons.append(f'TOTAL PRIME with severe model dissent: '
                              + '; '.join(severe_dissenters))
            elif model_checked >= 2 and model_agreements < 2:
                reasons.append(f'TOTAL PRIME with only {model_agreements}/{model_checked} '
                              f'model projections agreeing within 1.0 unit')

        # Rule 4: ML MC dissent below 50% (belt-and-suspenders)
        if mkt == 'ml' and mc_our_f is not None and mc_our_f < 0.50:
            reasons.append(f'ML PRIME with MC {mc_our_f:.2%} on pick side (<50%)')

        if reasons:
            pp['_publish_gate_demoted'] = {
                'orig_tier': pp['tier'],
                'orig_conviction': pp.get('conviction'),
                'reasons': reasons,
                'fade_share': round(fade_share, 3),
                'thin_share': round(thin_share, 3),
            }
            pp['tier'] = 'STRONG'
            if isinstance(pp.get('conviction'), (int, float)):
                # STRONG conviction cap = 84 (PRIME floor is 85)
                pp['conviction'] = min(int(pp['conviction']), 84)
    except Exception:
        pass  # gate errors must never block publish
    return pp


def apply_ncaaf_large_spread_gate(pp: dict | None, ctx: dict) -> dict | None:
    """2026-09-02 NCAAF-specific gate: dogs on large spreads (>=20pt)
    get demoted when multiple context signals fade the dog.

    Discovered on Stanford +24.5 vs Miami where scorer produced STRONG
    with 6 weak signals, ignoring:
      - MC: mc_p_home = 21.5% (Stanford wins ~1-in-5)
      - AP rank: Miami #7 vs Stanford unranked
      - Talent: Stanford 705 vs Miami 886 (+180 gap)
      - SP+ gap: -24.3 (matches market spread — no line value)

    Rule: if backing a DOG on a spread with |spread| >= 20 AND >=2
    of the following context anti-signals fire → demote one tier:
      (a) mc_p_dog_side < 0.30
      (b) fav ap_rank <= 15 AND dog ap_rank is null (unranked)
      (c) talent_gap_against_dog >= 150 points
      (d) sp_gap AGAINST dog >= 20 (line is FAIR, not exploitable)

    Preserves audit trail in pp['_ncaaf_large_spread_gate'].
    Sport-scoped — only touches NCAAF picks.
    """
    try:
        if not (pp and isinstance(pp, dict)): return pp
        if pp.get('_engine') != 'ensemble_v2': return pp
        ptype = str(pp.get('type', '')).lower()
        if ptype != 'rl': return pp  # only spread picks
        tier = pp.get('tier')
        if tier not in ('PRIME', 'STRONG'): return pp

        # Must be an NCAAF context — presence of home_sp_plus is a good tell
        if ctx.get('home_sp_plus') is None and ctx.get('away_sp_plus') is None:
            return pp

        close_spread = ctx.get('close_spread')
        if close_spread is None: return pp
        try: spread_abs = abs(float(close_spread))
        except (TypeError, ValueError): return pp
        if spread_abs < 20: return pp  # only large-spread games

        # Determine which side is the DOG. In our convention close_spread
        # is home-relative (positive = home is dog per CFBD convention).
        cur_side = str(pp.get('side', '')).upper()
        pick_is_home = 'HOME' in cur_side
        dog_side = 'HOME' if float(close_spread) > 0 else 'AWAY'
        if pick_is_home and dog_side != 'HOME': return pp
        if not pick_is_home and dog_side != 'AWAY': return pp
        # We're backing the DOG on a >=20pt spread — apply anti-signal count

        anti = []

        # (a) MC dog probability < 0.30
        mc = ctx.get('mc_probabilities') if isinstance(ctx.get('mc_probabilities'), dict) else {}
        mc_dog_p = mc.get('mc_p_home') if dog_side == 'HOME' else mc.get('mc_p_away')
        try:
            if mc_dog_p is not None and float(mc_dog_p) < 0.30:
                anti.append(f'MC_dog_pct={float(mc_dog_p)*100:.0f}%')
        except (TypeError, ValueError): pass

        # (b) AP rank differential — dog unranked, fav top-15
        dog_ap = ctx.get('home_ap_rank') if dog_side == 'HOME' else ctx.get('away_ap_rank')
        fav_ap = ctx.get('away_ap_rank') if dog_side == 'HOME' else ctx.get('home_ap_rank')
        try:
            if dog_ap is None and fav_ap is not None and int(fav_ap) <= 15:
                anti.append(f'AP_gap_fav_#{int(fav_ap)}_dog_unranked')
        except (TypeError, ValueError): pass

        # (c) Talent composite gap
        dog_talent = ctx.get('home_talent') if dog_side == 'HOME' else ctx.get('away_talent')
        fav_talent = ctx.get('away_talent') if dog_side == 'HOME' else ctx.get('home_talent')
        try:
            if dog_talent is not None and fav_talent is not None:
                gap = float(fav_talent) - float(dog_talent)
                if gap >= 150:
                    anti.append(f'talent_gap_{gap:.0f}pts_against')
        except (TypeError, ValueError): pass

        # (d) SP+ gap matches market — line is FAIR, no value
        sp_gap = ctx.get('sp_gap')
        try:
            if sp_gap is not None:
                # SP+ home-relative; if we're backing home_dog and sp_gap is very
                # negative (say -20+), SP+ says line is fair; likewise for away.
                sp_gap_val = float(sp_gap)
                if (dog_side == 'HOME' and sp_gap_val <= -20) or \
                   (dog_side == 'AWAY' and sp_gap_val >= 20):
                    anti.append(f'SP+_gap_matches_line_{sp_gap_val:+.1f}')
        except (TypeError, ValueError): pass

        if len(anti) < 2: return pp  # need 2+ anti-signals to trigger

        # Demote: PRIME -> LEAN, STRONG -> LEAN. Two-tier drop from PRIME
        # because these picks are structurally weak.
        new_tier = 'LEAN'
        pp['_ncaaf_large_spread_gate'] = {
            'original_tier': tier,
            'demoted_to': new_tier,
            'reason': 'backing_large_spread_dog',
            'anti_signals': anti,
            'spread': close_spread,
            'dog_side': dog_side,
        }
        pp['tier'] = new_tier
        # Update audit note visible in downstream reads
        prev_note = pp.get('audit_note') or ''
        pp['audit_note'] = f'{prev_note} · ncaaf_large_spread_dog_gate: {tier}->{new_tier} ({len(anti)} anti-signals)'.strip(' ·')
    except Exception:
        pass  # never block the pipeline on gate error
    return pp


import json as _json
import math as _math
from pathlib import Path as _Path

# 2026-09-03 SUPERVISED LR MODELS — load once at import.
# All fall back silently if model file missing (legacy scorer wins).
def _load_lr_model(filename: str):
    try:
        p = _Path(__file__).parent / 'models' / filename
        return _json.loads(p.read_text()) if p.exists() else None
    except Exception: return None

_LR_MODEL_MLB_ML      = _load_lr_model('mlb_ml_logreg.json')
_LR_MODEL_NFL_ML      = _load_lr_model('nfl_ml_logreg.json')
_LR_MODEL_NCAAF_ML    = _load_lr_model('ncaaf_ml_logreg.json')
# 2026-09-14: NHL + NBA LR ML models. Trained on 2024-25 season market
# features backfilled via The Odds API historical (v1.0.1 #12). NHL test
# acc 64.8% (+7.5pp lift over 57.4% baseline); NBA 67.1% (+10.3pp over
# 56.8%). Both features arrays: NHL uses close_puckline (single INT =
# home puckline odds), NBA uses close_spread. See backfill_historical
# _odds_hoops_hockey.py + project_v1_0_1_client_priorities #12.
_LR_MODEL_NHL_ML      = _load_lr_model('nhl_ml_logreg.json')
_LR_MODEL_NBA_ML      = _load_lr_model('nba_ml_logreg.json')
_LR_MODEL_MLB_TOTAL   = _load_lr_model('mlb_total_logreg.json')
_LR_MODEL_NCAAF_TOTAL = _load_lr_model('ncaaf_total_logreg.json')
# 2026-09-08: NFL total LR model. Trained on 6 seasons (2020-2025 =
# 1,693 games via nflverse backfill). Test lift +0.4pp — same weak
# territory as NCAAF total (52.4%), so wired SHADOW-ONLY. Legit
# signal for flagging pipeline disagreement even though too weak to
# promote its own picks. See apply_nfl_total_lr_override below +
# project_lr_totals_investigation_908.
_LR_MODEL_NFL_TOTAL   = _load_lr_model('nfl_total_logreg.json')


_BLIND_CACHE: dict = {}


def _blind_prediction(m) -> float:
    """What this model outputs when EVERY feature is missing.

    A logistic model with all inputs imputed to their training medians
    produces one fixed number. It is a property of the model, not of any
    game, so it is computed once and cached by id().
    """
    key = id(m)
    if key in _BLIND_CACHE:
        return _BLIND_CACHE[key]
    z = m['intercept']
    for i, _f in enumerate(m['features']):
        v = m['imputer_medians'][i]
        scale = m['scaler_scale'][i]
        z += m['coefficients'][i] * ((v - m['scaler_mean'][i]) / scale if scale != 0 else 0)
    p = 1.0 / (1.0 + _math.exp(-z)) if z >= 0 else _math.exp(z) / (1.0 + _math.exp(z))
    _BLIND_CACHE[key] = p
    return p


def _is_blind(p: float, n_imputed: int, m) -> bool:
    """True when the model had nothing to go on.

    2026-09-23. `_lr_predict_*` silently replaces any missing feature
    with its training median. That is fine for an occasional gap and
    catastrophic when every feature is missing, because the model then
    emits a CONSTANT that the caller reads as a confident opinion:

        MLB   TOTAL  ->  p_over  = 0.4718   inside the [0.45,0.55]
        NFL   TOTAL  ->  p_over  = 0.4724   "coin flip" band, so the
        NCAAF TOTAL  ->  p_over  = 0.4911   pick is KILLED
        MLB   ML     ->  p_home  = 0.4284   outside the band, so a pick
        NFL   ML     ->  p_home  = 0.5599   is INVENTED out of medians
        NHL   ML     ->  p_home  = 0.6024
        NBA   ML     ->  p_home  = 0.5936

    Measured on MLB 08-01..09-23: 36 of 178 games (20%) carried exactly
    0.4718, and 34 of them were demoted to COVERAGE and published as
    "engine passed". Twenty-two had a PRIME ensemble pick underneath —
    including a conviction-100 play — thrown away because a different
    model had no features loaded. Removing just those takes the MLB
    no-play rate from 27.4% to 8.4%.

    The test is exact rather than a threshold. A fraction-of-imputed
    cutoff cannot work: NCAAF totals run 65% imputed in normal healthy
    operation, so any cutoff low enough to catch the blind case would
    silence that model permanently. Landing on the blind constant to
    within 1e-9 is what actually identifies "no information".
    """
    if n_imputed >= len(m['features']):
        return True
    return abs(p - _blind_prediction(m)) < 1e-9


def _lr_predict_ml(ctx: dict, model=None) -> dict | None:
    """Returns {p_home_win, suggested_side, suggested_tier} or None.
    Defaults to MLB model — pass model=<sport-specific> for others."""
    m = model if model is not None else _LR_MODEL_MLB_ML
    if m is None: return None
    try:
        features = m['features']
        z = m['intercept']
        n_imputed = 0
        for i, f in enumerate(features):
            v = ctx.get(f)
            try: v = float(v) if v is not None else None
            except (TypeError, ValueError): v = None
            if v is None:
                v = m['imputer_medians'][i]
                n_imputed += 1
            scale = m['scaler_scale'][i]
            scaled = (v - m['scaler_mean'][i]) / scale if scale != 0 else 0
            z += m['coefficients'][i] * scaled
        if z >= 0: p = 1.0 / (1.0 + _math.exp(-z))
        else: ez = _math.exp(z); p = ez / (1.0 + ez)
        # No data is not an opinion. Returning None leaves the ensemble's
        # own pick standing instead of inventing one from medians.
        if _is_blind(p, n_imputed, m):
            return None
        if p >= 0.65:   tier, side = 'PRIME',  'HOME'
        elif p >= 0.55: tier, side = 'STRONG', 'HOME'
        elif p >= 0.45: tier, side = None,     'NONE'   # COIN → no play
        elif p >= 0.35: tier, side = 'STRONG', 'AWAY'
        else:           tier, side = 'PRIME',  'AWAY'
        return {'p_home_win': round(p, 4), 'suggested_side': side, 'suggested_tier': tier}
    except Exception:
        return None


def apply_ml_lr_override(pp: dict | None, ctx: dict, sport: str = 'MLB') -> dict | None:
    """Generic ML LR override — pass sport to pick the right model.
    See apply_mlb_ml_lr_override for full docstring."""
    _model_map = {
        'MLB':   _LR_MODEL_MLB_ML,
        'NFL':   _LR_MODEL_NFL_ML,
        'NCAAF': _LR_MODEL_NCAAF_ML,
        'NHL':   _LR_MODEL_NHL_ML,
        'NBA':   _LR_MODEL_NBA_ML,
    }
    model = _model_map.get(sport)
    if model is None: return pp
    return _apply_ml_lr_override_impl(pp, ctx, model, sport)


def _ml_odds_too_juiced(ctx: dict, side: str, max_juice: int = -200) -> bool:
    """Return True if ML odds on the picked side are worse than max_juice.
    Default -300: anything at -301 or juicier (e.g., -500, -1000) fails.

    Also blocks when odds are UNKNOWN for large-spread favorite chalks —
    FCS-vs-FBS blowouts (spread magnitude > 20) typically don't have
    published moneylines because the juice would be -1000 to -100000+
    (no book wants to write it). Rather than publish a PRIME on unknown
    juice, treat as too-juiced and let the spread/total win the market.
    """
    try:
        home_ml = ctx.get('close_home_ml') or ctx.get('home_ml_odds') or ctx.get('home_ml_close')
        away_ml = ctx.get('close_away_ml') or ctx.get('away_ml_odds') or ctx.get('away_ml_close')
        odds = home_ml if side == 'HOME' else away_ml
        if odds is None:
            # Unknown juice — check spread. If picking the FAVORITE on a
            # >20pt spread, it's almost certainly deep chalk (>-1000).
            try:
                spr = float(ctx.get('close_spread') or 0)
                home_is_fav = spr < 0
                picking_fav = (side == 'HOME' and home_is_fav) or (side == 'AWAY' and not home_is_fav)
                if picking_fav and abs(spr) > 20:
                    return True  # treat unknown-odds heavy chalk as too juiced
            except (TypeError, ValueError): pass
            return False  # unknown odds on close game — don't block
        o = int(odds)
        # More-negative = juicier. -400 < -300 as ints means the odds are worse.
        return o < max_juice
    except (TypeError, ValueError):
        return False


# 2026-11-03: 'SOLID' is retired from jerry_anchor_potd._conviction_tier but
# is frozen into already-locked rows by the publish-lock trigger, so the rank
# table has to know it or cap_tier_for_edge compares it as unknown (rank 9)
# and never demotes. Ranked with LEAN: it sat below STRONG where it was used.
_DG_TIER_RANK = {'PASS': 0, 'SKIP': 0, 'LIGHT': 1, 'COVERAGE': 2,
                 'LEAN': 3, 'SOLID': 3, 'STRONG': 4, 'PRIME': 5}


def respect_discipline_cap(new_pp, old_pp):
    """Carry a discipline cap across an LR override and re-apply it.

    2026-09-20. The LR override paths build a FRESH primary_play and copy
    only a few fields forward, so a cap written by
    nfl_ncaaf_signal_discipline was silently discarded — while its
    warning sentence, living in `sub`, survived. Result on the 09-20 NFL
    slate: 5 of 14 picks showed PRIME/STRONG above text reading "capped
    to LEAN", including GB @ NYJ promoted COVERAGE -> PRIME on a pick
    whose own note said anchored picks hit 30%.

    A gate that can be undone by the next stage is not a gate. The cap is
    now structured data (`_discipline_cap`) and is re-applied here, so
    order of operations stops deciding whether it holds.
    """
    if not isinstance(new_pp, dict) or not isinstance(old_pp, dict):
        return new_pp
    cap = old_pp.get('_discipline_cap')
    if not isinstance(cap, dict) or not cap.get('tier'):
        return new_pp
    cap_tier = str(cap['tier']).upper()
    cur_tier = str(new_pp.get('tier') or '').upper()
    new_pp['_discipline_cap'] = cap
    if _DG_TIER_RANK.get(cur_tier, 9) > _DG_TIER_RANK.get(cap_tier, 9):
        new_pp['_uncapped_tier'] = cur_tier      # keep what LR wanted
        new_pp['tier'] = cap_tier
        try:
            new_pp['conviction'] = min(int(new_pp.get('conviction') or 0),
                                       int(cap.get('max_conviction') or 0))
        except (TypeError, ValueError):
            pass
        _why = ', '.join(cap.get('reasons') or []) or 'discipline gate'
        new_pp['audit_note'] = (f"{new_pp.get('audit_note', '')} · held at "
                                f"{cap_tier} by {_why}").strip(' ·')
    return new_pp


#: primary_play keys that mark a decision a HUMAN made. lr_v1 must not
#  overwrite any of them.
_MANUAL_MARKERS = ('_manual_correction', '_manual_override', '_manual_pick')


def _apply_ml_lr_override_impl(pp, ctx, model, sport):
    if model is None: return pp

    # ══ 2026-10-29 · lr_v1 DELETED A HAND-SET PICK, TWICE IN ONE DAY ═════
    # Andy, tonight: "Primary play for GB game tonight still says GB ML but
    # CAR +3.5 on pregame badges."
    #
    # Exactly that. CAR @ GB was corrected to CAR +3.5 at 15:38Z through
    # set_manual_pick, verified stored as LEAN/rl/AWAY with
    # _manual_correction set. This function then ran again and put it back:
    #
    #   label        GB ML        tier COVERAGE     _engine lr_v1
    #   audit_note   "LR override · p=0.65 · was LEAN/rl"
    #   _manual_correction   GONE
    #
    # It states in its own note that it replaced a LEAN/rl pick, and because
    # every path here builds a FRESH new_pp, the manual marker went with it —
    # so nothing downstream could even tell a human decision had been
    # overwritten. jerry_reads kept CAR +3.5, which is why the badge and the
    # primary play disagreed on the same screen.
    #
    # It also overrode onto a NEGATIVE edge: GB at -195 implies 66.1% and
    # the model said 63-65%, which the sub line admits ("no edge"). So the
    # override traded a measured spread lean for a moneyline it knew it
    # could not price.
    #
    # This is feedback_lock_must_see_a_manual_decision recurring — the same
    # class that wiped a published POTD — and it compounds
    # project_lr_v1_override_erases_attribution_1027, where lr_v1's side
    # flips measured 42.0% against the ensemble's 57.1% on n=50.
    #
    # A human decision outranks every model in this file. Refuse, loudly,
    # and return the pick untouched.
    if isinstance(pp, dict):
        _mk = next((k for k in _MANUAL_MARKERS if pp.get(k)), None)
        if _mk:
            print(f'  🛑 {sport} LR override REFUSED — {_mk} present '
                  f'({pp.get("label")!r} {pp.get("tier")}/{pp.get("type")}). '
                  'A hand-set pick outranks lr_v1.')
            return pp
    try:
        pred = _lr_predict_ml(ctx, model=model)
        if pred is None: return pp
        old_pp = pp if isinstance(pp, dict) else {}
        was_ml = str(old_pp.get('type', '')).lower() == 'ml'
        # LR sees COIN (p in [0.45, 0.55]) — no edge either side.
        # Legacy scorer's confident-but-wrong picks demoted to COVERAGE.
        # Existing total/rl picks left alone — LR-COIN only kills ML.
        if pred['suggested_side'] == 'NONE':
            if was_ml:
                # ══ 2026-10-29 · A COIN FLIP IS NOT EVIDENCE AGAINST A
                #                MEASURED EDGE ════════════════════════════
                # Andy: "why dont we have an opinion yet why cant we give
                # locks high confidence pick i am losing customers by the day
                # because of the complete lack of conviction in anything."
                #
                # This branch is a large part of the answer. Measured on the
                # 10-30-onward board it demoted 43 NFL and 7 NCAAF picks,
                # including the best-priced plays we had:
                #
                #   Air Force ML  LEAN   conv 69  edge +16.6pp  LR p=0.48
                #   Iowa ML       STRONG conv 78  edge +15.0pp  LR p=0.51
                #   KC ML         LEAN   conv 64  edge  +9.9pp  LR p=0.52
                #
                # `_model_edge_pp` is our own win probability minus the
                # price's implied probability. When it is positive the
                # ensemble is not "confident but wrong" -- it disagrees with
                # the MARKET, which is the only disagreement that pays. A
                # second model landing in [0.45,0.55] means THAT model has no
                # opinion; it is not evidence the first one is wrong.
                #
                # And the override is measured to LOSE where it is judgeable:
                # 42.0% vs the ensemble's 57.1% on n=50 side flips
                # (project_lr_v1_override_erases_attribution_1027).
                #
                # So the demotion now needs LR's no-opinion AND the absence
                # of a positive measured edge. A negative or missing edge
                # still demotes exactly as before.
                try:
                    _edge = old_pp.get('_model_edge_pp')
                    _edge = float(_edge) if _edge is not None else None
                except (TypeError, ValueError):
                    _edge = None
                if _edge is not None and _edge > 0:
                    old_pp['_lr_ml_shadow'] = pred
                    old_pp['_lr_coin_flip_overruled'] = {
                        'p_home_win': pred.get('p_home_win'),
                        'model_edge_pp': round(_edge, 2),
                        'reason': 'LR has no opinion; the ensemble has a '
                                  'positive edge over the price, so the '
                                  'tier stands',
                    }
                    return old_pp
                old_pp['_lr_ml_shadow'] = pred
                old_pp['_pre_lr_tier'] = old_pp.get('tier')
                old_pp['tier'] = 'COVERAGE'
                old_pp['audit_note'] = f'{sport} LR sees coin flip (p={pred["p_home_win"]:.2f}) — legacy demoted'
                return old_pp
            # ══ 2026-11-26 · ABSTAINING LEFT NO RECORD, AND THAT TURNED
            #                THE POTD's OWN LR GATE OFF ══════════════════
            # Returning `pp` here is right about the PICK -- an LR coin
            # flip must not demote a total or spread, which is the ruling
            # the long note above records. It was wrong about the RECORD:
            # nothing was stored, so `primary_play` carried no
            # `_lr_ml_shadow` at all, and the POTD's LR-confidence gate
            # reads exactly that key. With it absent the gate computed
            # `p_support = None` and admitted the candidate UNCHECKED,
            # silently ([[feedback_a_null_never_reaches_a_gate]]).
            #
            # Measured 2026-11-25 over six days: NBA spread picks carried
            # no shadow on 23 of 25, because NBA throws coin flips often
            # and every one landed here. NFL was 11 of 11 covered only
            # because its model more often has an opinion.
            #
            # So the shadow is now recorded even when the model abstains,
            # with `_lr_abstained` to mark WHY. No tier, side or label
            # changes on this path -- it stores what the model thought and
            # nothing else. A gate cannot judge what was never written
            # down ([[feedback_the_guard_was_never_asked]]).
            if isinstance(old_pp, dict):
                old_pp['_lr_ml_shadow'] = pred
                old_pp['_lr_abstained'] = {
                    'p_home_win': pred.get('p_home_win'),
                    'why': 'LR in the coin-flip band; the pick is not an ML, '
                           'so the tier is untouched and only the shadow is '
                           'recorded',
                }
                return old_pp
            return pp
        # 2026-09-03 JUICE CAP (user directive): if LR wants ML but the
        # side's odds are worse than -300, skip the ML override —
        # heavy chalks have marginal EV, keep the total/spread pick
        # (if there was one) or downgrade to COVERAGE (if legacy was ML).
        if _ml_odds_too_juiced(ctx, pred['suggested_side']):
            if was_ml:
                # 2026-09-04 REROUTE: rather than keep the juiced ML label
                # + LOW CONVICTION chip (2026-09-03 version), rewrite the
                # pick label to the correlated spread on the same side.
                # User directive: "make sure no heavy juice chalk being
                # promoted" — even COVERAGE-tier "Utah ML at -10000" is
                # awful UX; a COVERAGE-tier "Utah -34.5" is at least a
                # sane market. If no spread available, fall back to
                # total-based rerouting via close_total when possible,
                # else keep ML at COVERAGE as prior behavior.
                lr_side = str(pred.get('suggested_side', '')).upper()
                team_name = (ctx.get('home_team') if lr_side == 'HOME'
                             else ctx.get('away_team') if lr_side == 'AWAY' else None)
                close_spr = ctx.get('close_spread')
                new_label = None
                new_type = None
                if close_spr is not None and team_name:
                    # 2026-09-15 BUG FIX: NFL close_spread is POSITIVE = home
                    # favorite (opposite of MLB/NCAAF). Prior code assumed
                    # negative=home-fav for both sports, so NFL home
                    # favorites got labeled with the WRONG sign — Andy hit
                    # this on CLE @ TB 9/20: TB is home favorite by 8.5
                    # (ML -410) but label rendered "TB +8.5" as if TB were
                    # the dog. Same class as project_close_spread_sign_bug_914.
                    # Fix: sport-aware sign interpretation matching
                    # ensemble_scorer._label_from_candidate line 1484-1487.
                    try:
                        spr = float(close_spr)
                        # For NFL, positive spread = home fav → home's own line is NEGATIVE spread.
                        # For MLB/NCAAF/NBA/NHL/NCAAB, negative spread = home fav (home's line = spread itself).
                        home_line = -spr if sport == 'NFL' else spr
                        team_spr = home_line if lr_side == 'HOME' else -home_line
                        sign = '' if team_spr < 0 else '+'
                        new_label = f'{team_name} {sign}{team_spr:g}'
                        new_type = 'rl'
                        # 2026-09-24 COVER CHECK. Liking a team on the
                        # moneyline says they win. It does NOT say they win
                        # by the number, and rerouting one into the other
                        # published two picks our own model contradicts:
                        #
                        #   KC @ MIA   model KC by 5.9 (25.6-19.7),
                        #              market KC -10.5, we shipped KC -10.5
                        #   SEA @ WAS  model SEA by 2.1 (25.6-23.5),
                        #              market SEA -7,   we shipped SEA -7
                        #
                        # In both the model's own margin lands on the DOG
                        # with the points, and we laid them instead. The
                        # juice problem is real — a -650 ML is unplayable —
                        # but the answer cannot be a bet the model loses.
                        #
                        # model_pred_*_points is the documented source of
                        # truth here; projected_spread comes from a
                        # different lens and is known to disagree (see
                        # generate_nfl_game_reads build_struct). If the
                        # margin does not clear the number, refuse the
                        # reroute. We do not flip to the dog automatically
                        # — that is a different decision and belongs to the
                        # scorer, not to a juice guard.
                        _hp = ctx.get('model_pred_home_points')
                        _ap = ctx.get('model_pred_away_points')
                        if _hp is not None and _ap is not None:
                            # 2026-09-24 MEASURED, not reasoned.
                            #
                            # The tempting rule — "if the favourite does not
                            # cover the number, take the dog with the
                            # points" — was tested against 30 settled 2026
                            # NFL games and went 12-18 ATS (40.0%). Worse
                            # than a coin flip, and it would have been
                            # published as an improvement.
                            #
                            # The reason is a calibration bias, not a
                            # selection problem: model_pred_*_points
                            # projects a SMALLER favourite margin than the
                            # market in 22 of 30 games (mean -1.21, median
                            # -2.15). So "the side the model supports"
                            # collapses into "the dog" almost every time,
                            # which is exactly the dog-heaviness Andy
                            # flagged on sight.
                            #
                            # Conclusion: this margin is not calibrated
                            # well enough to choose an ATS side. It is still
                            # good enough to REFUSE — declining to lay a
                            # number our own model misses costs us a pick,
                            # never a wrong side. So refuse and stop there.
                            # Picking the other side is a scorer decision
                            # that needs a model which can price margins.
                            _margin = ((float(_hp) - float(_ap)) if lr_side == 'HOME'
                                       else (float(_ap) - float(_hp)))
                            if team_spr < 0 and _margin + team_spr <= 0:
                                old_pp['_reroute_refused'] = {
                                    'label': new_label,
                                    'model_margin': round(_margin, 2),
                                    'spread_needed': abs(team_spr),
                                }
                                new_label = None
                                new_type = None
                        else:
                            # Cannot verify the cover — do not manufacture a
                            # spread pick on faith.
                            old_pp['_reroute_refused'] = {
                                'label': new_label,
                                'reason': 'model_pred_points unavailable',
                            }
                            new_label = None
                            new_type = None
                    except (TypeError, ValueError):
                        pass
                old_pp['_lr_ml_shadow'] = pred
                old_pp['_pre_lr_tier'] = old_pp.get('tier')
                old_pp['_pre_juice_reroute_label'] = old_pp.get('label')
                old_pp['tier'] = 'COVERAGE'
                if new_label:
                    old_pp['label'] = new_label
                    old_pp['type'] = new_type
                    old_pp['audit_note'] = (
                        f'{sport} LR wanted {lr_side} but ML odds too juicy '
                        f'(>-300) — rerouted to spread ({new_label})')
                else:
                    old_pp['audit_note'] = f'{sport} LR ML too juicy (>-300) — coverage'
                return old_pp
            # Legacy was total/rl — leave it (better market at high juice)
            old_pp['_lr_ml_shadow'] = pred
            old_pp['_lr_juice_cap_reason'] = f'{sport}_ml_odds_worse_than_-300'
            return old_pp

        # LR has confident pick. Build the new pp — preserve legacy for audit.
        if not was_ml and old_pp:
            # Existing pp is TOTAL/RL. Sport-aware override policy:
            # (a) LR STRONG-only → don't overwrite total/rl markets
            # (b) LR PRIME → override, WITH EXCEPTIONS below
            #
            # 2026-09-03 NCAAF Week 1-2 dog-spread PROTECTION (data-driven):
            # Historical audit of 6026 NCAAF games shows Week 1 dogs +0 to
            # +28pt cover at 56-59% (real edge). Only huge dogs +28pt+
            # lose (45-48%). Blanket LR override would kill LEGIT
            # small/moderate Week 1 dog picks along with the bad ones.
            # Preserve dog spread pick in the profitable band; let LR
            # override only in the losing +28pt+ band.
            if pred['suggested_tier'] != 'PRIME':
                old_pp['_lr_ml_shadow'] = pred
                return old_pp
            if sport == 'NCAAF' and str(old_pp.get('type','')).lower() == 'rl':
                close_spr = ctx.get('close_spread')
                cur_side = str(old_pp.get('side','')).upper()
                # Determine if legacy pick backs the dog and its spread magnitude
                try:
                    spr_val = float(close_spr) if close_spr is not None else None
                    home_is_dog = spr_val > 0 if spr_val is not None else None
                    backing_dog = None
                    if home_is_dog is not None:
                        backing_dog = (('HOME' in cur_side) == home_is_dog)
                    spr_abs = abs(spr_val) if spr_val is not None else None
                    # Early-season detection: game_date in first 2 weeks of Sept
                    gd = str(ctx.get('game_date') or '')
                    is_early = (gd[:7] in ('2026-08', '2026-09') and gd[8:10] <= '14') if len(gd)>=10 else False
                    # PROTECTIVE case: Week 1-2 + backing dog + spread in edge band
                    if backing_dog and is_early and spr_abs is not None and spr_abs < 28:
                        old_pp['_lr_ml_shadow'] = pred
                        old_pp['_lr_protection_reason'] = f'wk1-2_dog_+{spr_abs:.1f}_covers_56pct_hist'
                        return old_pp
                except (TypeError, ValueError):
                    pass
            # PRIME LR override — replaces RL/total pick with the ML edge
        # 2026-09-03 CONSENSUS-DISSENT GATE (user directive after STL/LAD
        # screenshot: LR picked Cardinals ML AWAY when 4/4 handicappers,
        # 92% money, and 4/6 models were on Dodgers HOME + Jerry Read said
        # "skip"). Single-model dissent against a 4+ source consensus is
        # almost always LR noise — market has priced in edges LR's 107
        # features don't see. Demote to COVERAGE (LOW CONVICTION chip
        # + still visible in game detail) rather than surface as the pick.
        # ══ 2026-09-26 · MODEL-CONSENSUS GATE ══
        # Andy: "how is LR able to override but in theory exposed to less
        # data?" It could, and that is the bug. LR reads market prices,
        # rest and div_game — no EPA, no defensive matchup, no team stats
        # at all. The ensemble models it was overriding read all of them.
        # A model with strictly LESS information had unconditional
        # authority over models with more.
        #
        # The existing dissent gate below only consults MONEY-FLOW
        # consensus, and on Oklahoma @ Georgia it came up one source
        # short and let the override through:
        #
        #     projected_spread (v3)  +11.81   Georgia by ~12
        #     sp_plus_pred_spread    +11.81   Georgia by ~12
        #     mc_p_home               0.751   Georgia 75%
        #     LR p_home               0.126   Georgia 12.6%
        #     money 94% on Georgia, but sources_agree = 2 (gate needs 3)
        #
        # Result: a PRIME "Oklahoma ML" on a +410 dog, on a card where
        # every other lens said Georgia. So the gate now also asks the
        # ensemble's own margin models. If they point the other way with
        # real magnitude, LR stays a shadow — which is exactly what the
        # LR SHADOW explainer already promises users it does: "when it
        # disagrees, we treat it as a heads-up, not a reason to flip."
        try:
            lr_side_mc = pred['suggested_side']
            # projected_spread / sp_plus_pred_spread are HOME-POSITIVE
            # (see nfl_game_context.compute_projections: power_diff *
            # K_PTS + HOME_FIELD). Deliberately NOT close_spread, whose
            # sign convention differs by sport and has already caused a
            # grading bug (project_close_spread_sign_bug_914).
            votes, margins = [], []
            for fld in ('projected_spread', 'sp_plus_pred_spread'):
                v = ctx.get(fld)
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                margins.append(abs(v))
                votes.append('HOME' if v > 0 else 'AWAY')
            mcp = ctx.get('mc_probabilities') or {}
            if isinstance(mcp, str):
                try:
                    import json as _j
                    mcp = _j.loads(mcp)
                except Exception:
                    mcp = {}
            if isinstance(mcp, dict) and mcp.get('mc_p_home') is not None:
                try:
                    votes.append('HOME' if float(mcp['mc_p_home']) >= 0.5 else 'AWAY')
                except (TypeError, ValueError):
                    pass
            against = [v for v in votes if v and v != lr_side_mc]
            worst = max(margins) if margins else 0.0
            # Two or more stat-based lenses on the other side, and the
            # projection is not a coin flip. 3 points is roughly a
            # field goal — below that the models are not really disagreeing.
            if len(against) >= 2 and worst >= 3.0:
                old_pp = pp if isinstance(pp, dict) else {}
                old_pp['_lr_ml_shadow'] = pred
                old_pp['_lr_model_dissent'] = {
                    'reason': (f'LR wanted {lr_side_mc} but {len(against)} of '
                               f'{len(votes)} stat-based lenses favour '
                               f'{against[0]} by up to {worst:.1f} pts — LR '
                               f'sees no team stats, so it does not outrank them'),
                    'lenses_against': len(against),
                    'lenses_total': len(votes),
                    'max_projected_margin': round(worst, 2),
                }
                print(f'  🛑 {sport} LR override blocked: {len(against)}/{len(votes)} '
                      f'stat lenses favour {against[0]} by up to {worst:.1f} pts '
                      f'(LR wanted {lr_side_mc})')
                return old_pp
        except Exception as _e:
            print(f'  ⚠ LR model-consensus gate errored ({type(_e).__name__}) — '
                  f'override allowed through')

        try:
            ss = ctx.get('splits_summary') or {}
            ml_split = ss.get('ml') if isinstance(ss, dict) else None
            if isinstance(ml_split, dict):
                lr_side = pred['suggested_side']
                opp_side = 'AWAY' if lr_side == 'HOME' else 'HOME'
                opp_bucket = ml_split.get(opp_side) or {}
                if isinstance(opp_bucket, dict):
                    money_opp = opp_bucket.get('money_pct_avg') or 0
                    sources_opp = opp_bucket.get('sources_agree') or 0
                    # Broad consensus threshold: ≥3 sources AND ≥70% money on OPPOSITE side
                    if sources_opp >= 3 and money_opp >= 70:
                        # LR is a lone dissenter — demote to COVERAGE
                        old_pp = pp if isinstance(pp, dict) else {}
                        old_pp['_lr_ml_shadow'] = pred
                        old_pp['_lr_consensus_dissent'] = {
                            'reason': f'LR wanted {lr_side} but {sources_opp} sources agree ' \
                                      f'on {opp_side} with {money_opp:.0f}% money — lone dissent demoted',
                            'money_opp': money_opp, 'sources_opp': sources_opp,
                        }
                        old_pp['_pre_lr_tier'] = old_pp.get('tier')
                        old_pp['tier'] = 'COVERAGE'
                        old_pp['audit_note'] = (
                            f'{sport} LR dissented vs consensus ' \
                            f'({sources_opp} sources / {money_opp:.0f}% money on {opp_side}) — coverage'
                        )
                        return old_pp
        except Exception:
            pass  # never let consensus check break the pipeline

        home_team = ctx.get('home_team') or 'Home'
        away_team = ctx.get('away_team') or 'Away'
        team = home_team if pred['suggested_side'] == 'HOME' else away_team
        # Convert probability to conviction 0-100 scale
        p = pred['p_home_win']
        conviction = int(round((p if pred['suggested_side'] == 'HOME' else (1 - p)) * 100))
        # 2026-09-03 USER-FRIENDLY sub-line. Prior text was
        # "LR predictor: p_home_win=0.27 · 73% confidence" — technical
        # jargon, raw probability inversion, lowercase snake_case.
        # 2026-09-06 second pass — user feedback: "Supervised model
        # backs X" reads too clinical, doesn't tell them WHY. Swapped
        # to "Model conviction on X · N%" — shorter, warmer, still honest.
        # 2026-10-02 · LAST WORD IS THE WRONG WORD FOR A COLLEGE TEAM.
        # `team.split()[-1]` is right for pro sports, where the field is
        # "City Nickname" and the nickname identifies the team ("Buffalo
        # Bills" -> "Bills"). College fields are school names whose LAST
        # token is frequently the generic half, so it threw the identity
        # away and kept the filler:
        #
        #     "Penn State"     -> "State"   (shipped on the 10-02 card as
        #                                    "State · 85% vs 59% implied")
        #     "Michigan State" -> "State"
        #     "Virginia Tech"  -> "Tech"
        #     "Texas A&M"      -> "A&M"
        #
        # Two different teams on the same slate both render as "State".
        # College names are short enough to use whole, so do.
        _COLLEGE = ('NCAAF', 'NCAAB')
        if not team:
            team_short = 'the pick'
        elif str(sport).upper() in _COLLEGE:
            team_short = team
        else:
            team_short = team.split()[-1]

        # 2026-09-27 · STATE THE EDGE, NOT JUST THE CONVICTION.
        #
        # Andy, on BAL @ DAL: "BAL at -203 implies about 67%, and the model
        # says 67%. That's a coin flip against the vig, yet it's labeled a
        # LEAN. The card should show edge (model % minus implied %), not raw
        # conviction." The row proved him exactly right — implied 67.0%,
        # model 67.0%, edge 0.0pp, published anyway.
        #
        # `conviction` here IS the model's win probability (see just above),
        # and the tier bands are absolute thresholds on it, so nothing in
        # the pipeline ever compared it to the price. Measured over 100
        # past ML picks: STRONG averaged -1.77pp of edge with 66% of them
        # underwater by >2pp. Cincinnati ML -285 shipped STRONG at
        # conviction 59 against a 74.0% implied — a -15pp pick.
        #
        # The edge is computed in model_edge.py so there is ONE definition
        # rather than a second opinion per caller. It DEMOTES, never
        # suppresses: Andy does not want an engine that passes on
        # everything, so the play still ships with an honest label.
        _ml_price = (ctx.get('close_home_ml') if pred['suggested_side'] == 'HOME'
                     else ctx.get('close_away_ml'))
        try:
            from model_edge import edge_pp, edge_phrase, cap_tier_for_edge
            _edge = edge_pp(conviction, _ml_price, 'ml')
            _phrase = edge_phrase(conviction, _ml_price, 'ml')
            _tier_after, _edge_reason = cap_tier_for_edge(
                pred['suggested_tier'], conviction, _ml_price, 'ml')
        except ImportError:
            _edge, _phrase, _edge_reason = None, '', None
            _tier_after = pred['suggested_tier']

        # ══ 2026-09-29 · lr_v1 MAY NOT ASSIGN PRIME IN NCAAF ══
        # Andy: "have we fixed the ncaaf tier issue then?" It was not fixed by
        # anything else shipped today, and this is where it actually lives.
        #
        # NCAAF's tier ladder is inverted and it is ENTIRELY these picks.
        # Measured on the 2026 season:
        #
        #     lr_v1 PRIME   MLB    60-35   63.2%  n=95   z=+2.10   works
        #                   NFL     7-5    58.3%  n=12   z=+0.41   fine
        #                   NCAAF   5-10   33.3%  n=15   z=-1.48   broken
        #
        #     NCAAF ensemble_v2 tiers are healthy by comparison:
        #       STRONG 57.1% (n=63) · LEAN 53.3% (n=92) · COVERAGE 53.7% (n=67)
        #
        # All 15 NCAAF lr_v1 PRIMEs are moneylines, 14 of them on FAVOURITES of
        # 1.5-6.5 points — coin-flip road favourites wearing the top tier. And
        # within lr_v1's own NCAAF picks, PRIME (33.3%) is worse than its STRONG
        # (66.7%, n=9), so this is a ranking failure, not just a bad stretch.
        #
        # WHY CAP RATHER THAN DISABLE, and why NCAAF only: lr_v1 PRIME is
        # significantly GOOD in MLB (z=+2.10 on n=95). Turning it off globally
        # would break the thing that works. The claim here is narrow and
        # evidence-shaped — lr_v1 has DEMONSTRATED PRIME-worthy discrimination in
        # MLB and has not in NCAAF, so it keeps the tier where it earned it and
        # loses it where it has not.
        #
        # n=15 / z=-1.48 does not clear 2 SE, and a suppression would not be
        # justified on it. A CAP is a weaker action than suppression: the play
        # still ships, with an honest label, one tier down — which is exactly
        # what the surrounding comment says this gate is for ("it DEMOTES, never
        # suppresses"). Revisit after NCAAF week 8; lift it if PRIME earns it.
        if str(sport).upper() == 'NCAAF' and _tier_after == 'PRIME':
            _tier_after = 'STRONG'
            _edge_reason = ((_edge_reason + ' · ') if _edge_reason else '') +                            'lr_v1 PRIME unproven in NCAAF (5-10, n=15) — capped'

        # ══ 2026-10-21 · THAT NUMBER IS A WIN PROBABILITY, NOT A CONVICTION ══
        # QA on GSW @ LAL: "Win probability is being used as cover confidence.
        # 'Model conviction 62%' is the LR win probability. A 62% win
        # probability is roughly a 4-4.5 point favorite, and -225 implies
        # about 69%. Your own model is saying the Lakers are overpriced."
        #
        # Correct, and the label is the cause. Twenty lines above:
        #
        #     conviction = int(round((p if side == 'HOME' else 1 - p) * 100))
        #
        # It IS p_win for the picked side, renamed. Calling it "conviction"
        # invites reading it as strength of the pick, when it is an estimate
        # of one outcome — and against a price it can mean the OPPOSITE of
        # strength. The 09-06 note says the rename was for warmth; warmth is
        # not worth a number that misleads.
        #
        # So: say what it is, and where the price is known, print the market's
        # own number beside it so 62 vs 69 is visible instead of implied. When
        # our number is below the market's we are backing a side our model
        # calls short, and the sub-line now says so in words.
        _imp = None
        try:
            _px = (ctx.get('home_ml_close') if pred['suggested_side'] == 'HOME'
                   else ctx.get('away_ml_close'))
            if _px is None:
                _px = (ctx.get('close_home_ml') if pred['suggested_side'] == 'HOME'
                       else ctx.get('close_away_ml'))
            if _px is not None:
                _a = float(_px)
                if _a != 0:
                    _imp = int(round((abs(_a) / (abs(_a) + 100.0) if _a < 0
                                      else 100.0 / (_a + 100.0)) * 100))
        except (TypeError, ValueError, KeyError):
            _imp = None

        if _phrase:
            _sub = f'{team_short} · {_phrase}'
        elif _imp is None:
            _sub = f'Model win probability on {team_short} · {conviction}%'
        elif conviction < _imp - 2:
            _sub = (f'Model win probability on {team_short} · {conviction}% '
                    f'vs {_imp}% implied — the market is shorter than we are')
        else:
            _sub = (f'Model win probability on {team_short} · {conviction}% '
                    f'vs {_imp}% implied')

        # ══ 2026-10-27 · DO NOT LET THE LR FLIP THE SIDE ON NHL / NCAAF ══
        # Measured on the 63 judgeable HOME<->AWAY flips this override made:
        #
        #   sport      lr_v1's side        the side it overwrote
        #   NHL  n=23   10-13  43.5%        13-10  56.5%
        #   NCAAF n=27  11-16  40.7%        15-11  57.7%
        #   NFL  n=13    9-4   69.2%         3-7   30.0%
        #   POOL n=63   30-33  47.6%        31-28  52.5%
        #
        # NHL and NCAAF agree independently: combined 21-29 (42.0%) for the
        # LR against 28-21 (57.1%) for the side it replaced, n=50 -- a 15
        # point gap in the ensemble's favour. NFL inverts by +39 points but
        # on n=13, too thin to act on, so NFL is deliberately UNCHANGED.
        #
        # Scope is exactly what was measured: a HOME<->AWAY flip on this ML
        # path. Tier changes are a separate decision and are NOT blocked --
        # only the side was measured. The totals override is untouched; its
        # OVER/UNDER flips were never measured.
        #
        # REVERT: set LR_SIDE_FLIP_BLOCKED_SPORTS = frozenset().
        _old_side = str((old_pp or {}).get('side') or '').upper()
        _new_side = str(pred.get('suggested_side') or '').upper()
        if (sport in LR_SIDE_FLIP_BLOCKED_SPORTS
                and _old_side in ('HOME', 'AWAY')
                and _new_side in ('HOME', 'AWAY')
                and _old_side != _new_side):
            print(f'  LR side flip REFUSED ({sport}): {_old_side} -> '
                  f'{_new_side} — measured 42.0% vs 57.1% on n=50')
            return pp

        new_pp = {
            'type': 'ml',
            'tier': _tier_after,
            'side': pred['suggested_side'],
            'label': f'{team} ML',
            'sub': _sub,
            'conviction': conviction,
            # Stored so surfaces and graders read the same number the card
            # shows, instead of each recomputing it from a price they may
            # have fetched at a different moment.
            '_model_edge_pp': _edge,
            '_ml_price_at_pick': _ml_price,
            '_edge_cap': ({'from': pred['suggested_tier'], 'to': _tier_after,
                           'reason': _edge_reason} if _edge_reason else None),
            '_engine': 'lr_v1',
            # 2026-09-09: standardized shadow field. Was `_lr_p_home_win` raw
            # (only on PRIME-override path); every other path in this file
            # writes `_lr_ml_shadow` dict. Downstream (POTD gate, Sharp Card
            # LR check, watchdogs) could not reliably find the value. Now
            # always dict format regardless of code path. Raw kept for back-
            # compat with any pre-9/9 audit tooling.
            '_lr_ml_shadow': pred,
            '_lr_p_home_win': p,  # deprecated raw — remove after 30d verify
            '_lr_sport': sport,
            '_lr_model_version': model.get('version', ''),
            '_pre_lr': {
                'tier': old_pp.get('tier'),
                'side': old_pp.get('side'),
                'type': old_pp.get('type'),
                'engine': old_pp.get('_engine'),
                'conviction': old_pp.get('conviction'),
            } if old_pp else None,
            'audit_note': f'LR override · p={p:.2f} · was {(old_pp.get("tier") or "none")}/{(old_pp.get("type") or "none")}',
        }
        # 2026-09-09: preserve _lr_total_shadow from old_pp — same class of
        # bug as the total-override path (see apply_mlb_total_lr_override).
        # ML PRIME override builds fresh new_pp; without this the total
        # shadow is lost.
        if isinstance(old_pp, dict) and old_pp.get('_lr_total_shadow') is not None:
            new_pp['_lr_total_shadow'] = old_pp['_lr_total_shadow']
        if isinstance(old_pp, dict) and old_pp.get('_lr_p_over') is not None:
            new_pp['_lr_p_over'] = old_pp['_lr_p_over']  # legacy raw
        # 2026-10-27: and the ensemble audit trail, which this fresh dict
        # was dropping -- see _carry_ensemble_audit.
        new_pp = _carry_ensemble_audit(new_pp, old_pp)
        # 2026-09-20: a discipline cap outranks an LR promotion.
        return respect_discipline_cap(new_pp, old_pp)
    except Exception:
        return pp  # never break the pipeline


def apply_ncaaf_high_conviction_dog_cap(pp: dict | None, ctx: dict) -> dict | None:
    """Cap the tier on an NCAAF DOG pick carrying high conviction.

    Andy 2026-09-30: "we cant just leave them inverted."

    MEASURED, leak-free, on 256 graded NCAAF sides (ctx rows whose updated_at is
    strictly before kickoff_utc, joined via results_game_id, pushes excluded).
    This became measurable only after the 09-30 grading repair — the UTC/ET date
    boundary had left ~31 games unscored, disproportionately the night games.

    The dominant effect is NOT the conviction curve, it is which side is backed:

        FAV  112-69   61.9%   n=181   z=+3.20
        DOG   35-40   46.7%   n=75    z=-0.58

    A 15.2pp gap, and conviction is not a proxy for it (dog-rate by conviction
    band runs 35 / 26 / 22 / 31 — no pattern). The damage is in the INTERACTION:

        DOG + conv >= 70   12-19   38.7%   n=31   <- below any breakeven
        FAV + conv >= 70   52-35   59.8%   n=87
        FAV + conv <  70   60-34   63.8%   n=94   z=+2.68

    So high conviction is fine on a favourite and poison on a dog. That is
    exactly what project_sp_plus_compression_927 predicts: the model
    under-projects favourites, so model-vs-market disagreement points at the dog
    almost by construction, and the biggest disagreements — which earn the
    highest conviction — are the most compressed, least real.

    WHY A CAP AND NOT A SUPPRESSION. The parent DOG/FAV split is solid
    (z=+3.20, n=256) but the specific cell is n=31 at z=-1.26, which does not
    clear 2 SE. A cap demotes and keeps the play visible with an honest label;
    suppression would be a stronger claim than the cell supports. Same reasoning
    as the lr_v1 NCAAF PRIME cap above.

    NOT A PERMANENT FIX. K_PTS_SP moved 0.85 -> 0.94 on 09-29 to attack the
    compression at source, and that has NOT been measured yet — it needs a ctx
    rebuild plus new games. If de-compression works, the high-conviction dog
    population shrinks on its own and this cap stops firing. Re-measure after
    NCAAF week 8 and lift it if dogs earn the tier back.

    Sport-scoped, sides only. Preserves an audit trail.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        if str(pp.get('type', '')).lower() not in ('ml', 'rl', 'spread'):
            return pp
        conv = pp.get('conviction')
        tier = str(pp.get('tier') or '').upper()
        if conv is None or tier not in ('PRIME', 'STRONG'):
            return pp
        try:
            conv = float(conv)
        except (TypeError, ValueError):
            return pp
        if conv < 70:
            return pp
        # Is the backed side the underdog? NCAAF close_spread is stored with
        # POSITIVE = home is the DOG, so home margin = -close_spread.
        try:
            cs = float(ctx.get('close_spread'))
        except (TypeError, ValueError):
            return pp          # no line, no judgement
        mkt_home_margin = -cs
        side = str(pp.get('side') or '').upper()
        if side not in ('HOME', 'AWAY'):
            return pp
        is_dog = ((side == 'HOME' and mkt_home_margin < 0)
                  or (side == 'AWAY' and mkt_home_margin > 0))
        if not is_dog:
            return pp
        before = tier
        pp['tier'] = 'STRONG' if tier == 'PRIME' else 'LEAN'
        pp['_ncaaf_hi_conv_dog_cap'] = {
            'tier_before': before, 'tier_after': pp['tier'],
            'conviction': conv, 'close_spread': cs,
            'basis': 'NCAAF dog + conv>=70 measured 12-19 (38.7%, n=31); '
                     'FAV 61.9% vs DOG 46.7% on n=256, z=+3.20',
        }
        _r = pp.get('edge_reason') or ''
        pp['edge_reason'] = ((_r + ' · ') if _r else '') +             'high-conviction NCAAF dog capped (dogs 46.7% vs favs 61.9%, n=256)'
    except Exception:
        return pp
    return pp


def apply_ncaaf_prime_ml_cap(pp: dict | None, ctx: dict) -> dict | None:
    """Cap NCAAF moneyline picks out of PRIME.

    Andy 2026-09-30, approving this specific cap before the Wednesday lock.

    MEASURED on 248 leak-free graded NCAAF sides (ctx updated_at strictly before
    kickoff_utc, joined via results_game_id, pushes excluded), priced at the
    CLOSE — close_home_ml / close_away_ml for moneylines, flat -110 for
    spread/RL. Price matters here more than anywhere else in the engine:

        SPREAD / RL   109-84   56.5%   n=193   +15.09u   ROI  +7.8%
        MONEYLINE      30-25   54.5%   n=55    -12.73u   ROI -23.1%  (z=-2.37)
        COMBINED      139-109  56.0%   n=248    +2.36u   ROI  +1.0%

    The moneyline book eats essentially the whole spread book. Note the hit
    rates are nearly identical (56.5% vs 54.5%) — this is invisible to any
    hit-rate report and only shows up in units.

    The loss concentrates in PRIME, which is the only losing tier:

        PRIME      2-11  15.4%  n=13   ROI -74.7%   z=-2.50
        STRONG    47-31  60.3%  n=78   ROI  +8.2%
        LEAN      51-41  55.4%  n=92   ROI  +3.4%
        COVERAGE  26-17  60.5%  n=43   ROI  -0.6%
        PASS      13-9   59.1%  n=22   ROI +12.8%

    and 12 of those 13 PRIMEs are moneylines: PRIME ML alone is 2-10, ROI
    -72.6%, z=-2.31, median price -146. So one cell — NCAAF PRIME ML — is
    carrying the sport's entire loss, at the position of maximum user
    visibility and 2u Sharp Card stake sizing.

    WHY NOT REROUTE TO THE SPREAD. That was the obvious fix and it is wrong.
    Taking the SAME SIDE on the spread instead of the ML in those games:

        25-38   39.7%   n=63   ROI -24.2%

    Equally bad. The engine is not mispricing a market, it is picking the wrong
    TEAM in these games, and both markets lose on them. This retires the queued
    project_jerry_spread_preference_917 item for NCAAF — its premise was that
    the side was sound and only the price was wrong.

    MECHANISM, consistent with project_sp_plus_compression_927: the ML gets
    chosen as top market when the model's margin edge is large relative to the
    spread, i.e. exactly when the model most disagrees with the market. Those
    large disagreements are where a compressed margin model is least reliable.
    Same root cause as the dog bias, surfacing through market choice instead.

    THE CAP TARGET IS LEAN, NOT STRONG, AND THAT IS THE WHOLE POINT.
    The first version of this gate demoted PRIME -> STRONG. Measured against the
    Sharp Card stake ladder (PRIME/STRONG 2u, LEAN/COVERAGE 1u, PASS 0u), that
    is a LITERAL NO-OP — PRIME and STRONG carry the same 2u, so the staked book
    is identical to -0.01u:

        as published today                   -3.76u   on 317u staked   -1.2%
        cap PRIME ml -> STRONG               -3.76u   on 317u staked   -1.2%   <- no-op
        cap PRIME ml -> LEAN                 +4.96u   on 305u staked   +1.6%
        cap PRIME ml -> PASS  (0u)          +13.67u   on 293u staked   +4.7%
        suppress all NCAAF ml entirely      +17.91u   on 236u staked   +7.6%

    Worse than useless: demoting to STRONG moves 12 losing picks INTO the one
    tier with a defensible edge, dragging STRONG from +8.2% to -2.6% ROI and
    making the engine's best label look broken. A tier demotion only does
    something if it crosses a STAKE boundary. PRIME -> STRONG does not.

    So this caps to LEAN, which is the real cap: the pick stays published and
    stays in the record (('PRIME','STRONG','LEAN') is the publishable set in
    compute_surface_records, generate_ledger, aggregate_daily_records), the
    receipts stay honest, and the stake halves.

    NOT PASS, and not full suppression, even though both score better above.
    COVERAGE and PASS are OUTSIDE the publishable set, so routing there is
    suppression wearing a tier label — the pick vanishes from the card and from
    the record. That is the stronger claim, it needs the shadow week per
    feedback_suppression_gate_needs_shadow, and full ML suppression would pull
    55 of 248 picks (22% of the board). Shadow it, do not ship it blind.

    DO NOT judge this gate by hit rate afterwards. NCAAF hit rates rank
    COVERAGE (60.5%) above STRONG, but COVERAGE is where the price gate dumps
    unbettable chalk — MLs at -3200 to -10000, whose conv-100 rows carry
    _pre_lr_tier PRIME plus _reroute_refused — and at closing prices COVERAGE
    is -0.6%. Capping a tier that cannot be bet looks like an improvement on
    every hit-rate report and changes nothing real.

    MUST RUN AFTER apply_ml_lr_override. That override REPLACES the pick and
    can hand back a fresh PRIME ML, so a cap placed with the other NCAAF gates
    would be silently undone. Same reasoning as the 09-27 MC re-check above it.

    WHAT LOOKS LIKE A HOLE HERE AND IS NOT — DO NOT "FIX" THIS.
    Verified on the real board 2026-09-30: 8 of this weekend's 27 ML picks
    leave the chain at STRONG carrying `_edge_cap: {from: PRIME, reason:
    "lr_v1 PRIME unproven in NCAAF (5-10, n=15) — capped"}`. They were PRIME,
    something demoted them one step, and STRONG carries the SAME 2u stake — so
    they appear to walk straight through this gate with full exposure. The
    obvious move is to catch them the way the `_ncaaf_hi_conv_dog_cap` branch
    above is caught. Measured, that would be wrong:

        ALL ml                            30-25  54.5%  n=55  ROI -23.1%
        STRONG ml, LR-capped FROM PRIME    3-0  100.0%  n=3   ROI +45.3%
        STRONG ml, not LR-capped           7-4   63.6%  n=11  ROI -14.4%

    The LR-capped cell is the BEST-performing moneyline cell we have, not a
    losing one. n=3 is far too thin to promote on, and equally too thin to
    suppress on — the point is only that there is no evidence of harm, so
    capping it would be acting against what little data exists.

    The asymmetry with the dog cap is deliberate and evidence-based: a
    dog-capped ex-PRIME came out of a cell measured 12-19 (38.7%, n=31), so it
    belongs to the poisoned population this gate exists for. An LR-capped
    ex-PRIME does not. Re-measure after week 8; if that cell turns negative
    with real sample, add `_edge_cap` to the was_prime test then.

    Re-measure after NCAAF week 8, alongside the K_PTS_SP 0.85 -> 0.94
    de-compression, which attacks this at source and has not been measured yet.
    If the margin model stops over-disagreeing, this cap stops firing on its own.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        if str(pp.get('type', '')).lower() != 'ml':
            return pp
        tier = str(pp.get('tier') or '').upper()
        # Fire on PRIME, and also on a pick some EARLIER cap already walked down
        # from PRIME to STRONG — otherwise a high-conviction dog ML escapes this
        # gate entirely by having been demoted once already, and lands in STRONG
        # at the same 2u stake it would have had at PRIME. apply_ncaaf_high_
        # conviction_dog_cap does exactly that, so the hole is real, not
        # hypothetical.
        was_prime = tier == 'PRIME' or (
            tier == 'STRONG'
            and str((pp.get('_ncaaf_hi_conv_dog_cap') or {}).get('tier_before',
                                                                 '')).upper()
            == 'PRIME')
        if not was_prime:
            return pp
        pp['tier'] = 'LEAN'
        pp['_ncaaf_prime_ml_cap'] = {
            'tier_before': tier, 'tier_after': 'LEAN',
            'conviction': pp.get('conviction'),
            'basis': 'NCAAF PRIME ML 2-10 (ROI -72.6%, z=-2.31); sport ML book '
                     'ROI -23.1% n=55 z=-2.37 vs spread/RL +7.8% n=193; '
                     'same-side spread reroute also loses (39.7%, n=63). '
                     'LEAN not STRONG: PRIME->STRONG is stake-neutral (both '
                     '2u) and measured as an exact no-op on the staked book',
        }
        _r = pp.get('edge_reason') or ''
        pp['edge_reason'] = ((_r + ' · ') if _r else '') + (
            'NCAAF moneyline capped to LEAN '
            '(ML book -23.1% ROI vs spread +7.8%, n=248)')
        _n = pp.get('audit_note') or ''
        pp['audit_note'] = ((_n + ' · ') if _n else '') + \
            f'ncaaf_prime_ml_cap: {tier}->LEAN'
    except Exception:
        return pp
    return pp


def apply_ncaaf_total_suppression(pp: dict | None, ctx: dict) -> dict | None:
    """Stop publishing NCAAF total picks. The model is worse than the close.

    Andy 2026-09-30, approving this before the Wednesday lock.

    THE RECORD, leak-free (ctx updated_at strictly before kickoff_utc), graded
    off ncaaf_game_results.total_result, pushes excluded:

        STRONG     2-3   40.0%  n=5    ROI  -23.6%
        LEAN       3-7   30.0%  n=10   ROI  -42.7%
        COVERAGE   7-14  33.3%  n=21   ROI  -36.4%
        PASS       0-3    0.0%  n=3    ROI -100.0%
        ALL       12-27  30.8%  n=39   ROI  -41.3%   z=-2.40

    -16.09u on 39 picks — a bigger loss than the entire NCAAF moneyline book
    (-12.73u on 55) at a third the volume. It loses at EVERY tier, so unlike
    apply_ncaaf_prime_ml_cap there is no concentrated cell to cap: no tier
    demotion helps when the whole population is the problem.

    NOT A DIRECTIONAL BIAS RIDING THE SEASON. That was the obvious confound and
    it is ruled out. The engine loses on BOTH sides:

        picks OVER    4-14   22.2%   n=18   z=-2.36
        picks UNDER   8-13   38.1%   n=21   z=-1.09

    against a 2026 NCAAF base rate of OVER 161-141 (53.3%, n=302) — i.e. a mild
    OVER season. If this were just "UNDER is good in 2026", its UNDER picks
    would win. They lose too. Wrong in both directions.

    THE MECHANISM, which is why this is a suppression and not a shadow item:
    projected_total is measurably worse than the closing line.

        MAE vs actual score:   model 12.81   market 11.82   (n=199)
        bias vs close:         mean +0.95, median +0.96
        projects OVER the close 58.3% of the time

    A model with a larger error than the number it is betting against has no
    information to sell, and its +0.95 high bias is exactly why it says OVER too
    often and why OVER is its worst side. That is a structural reason not to
    publish, independent of the 39-game record — which is what separates this
    from the ML case, where I deliberately capped instead of suppressing because
    the evidence there was a record without a mechanism.

    Nothing else was gating these. apply_ncaaf_total_lr_override went
    SHADOW-ONLY on 2026-09-15 (project_ncaaf_lr_total_dead_914: p_over spans
    only [0.4578, 0.5500] across a whole slate, the model is inert), so from
    09-15 to today NCAAF totals published with no gate in front of them at all.

    ROUTES TO PASS, NOT COVERAGE. COVERAGE is not actually outside the record:
    aggregate_daily_records.py:847 rolls up ('PRIME','STRONG','LEAN',
    'COVERAGE') and jerry_pre_publish_audit reads it too. PASS is rank 0 in
    _DG_TIER_RANK beside SKIP and is excluded from every publishable set, so it
    is the only unambiguous "visible in game detail, absent from the card and
    the record" target.

    WHY NOT FADE, given feedback_fade_not_suppress_803 says <45% buckets should
    fade the other side. Fading all 48 would have gone 27-12 (+12.55u), which is
    tempting and not what I would ship yet. Per side the fade evidence is thin —
    fading its UNDER picks is 13-8 (61.9%, z=+1.09), which does not clear 2 SE —
    and the mechanism argues against durability: a model whose MAE is worse than
    the market is NOISE, and noise regresses to ~50% rather than staying
    invertible. Publishing a fade also means telling subscribers to bet against
    our own engine, which deserves its own shadow record first. So: suppress
    now, and ncaaf_shadow_total_fade.py records what the fade would have done.

    Re-measure after NCAAF week 8. If projected_total's MAE ever beats the
    market's, revisit — that is the condition that would earn these picks back.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        if str(pp.get('type', '')).lower() != 'total':
            return pp
        before = str(pp.get('tier') or '').upper()
        if before == 'PASS':
            return pp
        pp['tier'] = 'PASS'
        pp['_ncaaf_total_suppressed'] = {
            'tier_before': before, 'tier_after': 'PASS',
            'side': pp.get('side'), 'conviction': pp.get('conviction'),
            'basis': 'NCAAF totals 12-27 (30.8%, n=39, z=-2.40, ROI -41.3%); '
                     'loses on BOTH sides (OVER 22.2% n=18 / UNDER 38.1% n=21) '
                     'vs a 53.3% OVER base rate; projected_total MAE 12.81 '
                     'beaten by market 11.82',
        }
        _r = pp.get('edge_reason') or ''
        pp['edge_reason'] = ((_r + ' · ') if _r else '') + (
            'NCAAF total unpublished — model MAE 12.81 vs market 11.82, '
            'picks 30.8% (n=39)')
        _n = pp.get('audit_note') or ''
        pp['audit_note'] = ((_n + ' · ') if _n else '') +             f'ncaaf_total_suppression: {before}->PASS'
    except Exception:
        return pp
    return pp


def apply_unpriced_market_gate(pp: dict | None, ctx: dict,
                               sport: str = 'MLB') -> dict | None:
    """Cap a pick to COVERAGE when ITS OWN market carries no price.

    ══ 2026-10-02 · YOU CANNOT BEAT A LINE THAT DOES NOT EXIST ══
    Measured across every sport's game_context:

        NHL    27 of 65 regular-season picks (42%) on an unpriced market
        NCAAF   9 of 433 (2%)
        NBA     2 of 11  (18%)
        NFL     2 of 281 (1%)

    NHL is the outlier because books post NHL lines only 1-3 days out while the
    pick horizon runs a week. Tonight's St. Louis @ Dallas carried
    tier=STRONG conviction=77 with NO moneyline stored, and five more STRONG
    picks sit on 10-08 games with no price. A tier asserts an edge against the
    market; with no market there is nothing to have an edge over, so the number
    is model-only and must not be published as STRONG.

    NON-DESTRUCTIVE BY DESIGN. Most of these are FUTURE games whose odds simply
    have not landed yet. Capping is re-evaluated on every context rebuild, so
    the tier restores itself as soon as a price arrives. It withholds a claim
    we cannot support today rather than deleting a pick.

    COLUMN NAMING VARIES BY SPORT and that is exactly how this stays broken:
        NHL, NFL   both close_home_ml AND home_ml_close
        NCAAF      close_home_ml only
        MLB, NBA   home_ml_close only
        NCAAB      NO price columns at all
    So both spellings are checked. A sport carrying none of the relevant
    columns FAILS OPEN — never demote on an absence we cannot even measure.
    """
    if not isinstance(pp, dict):
        return pp
    ptype = str(pp.get('type') or '').lower()
    if not ptype:
        return pp

    def _any(*names):
        """True when at least one column EXISTS and is non-null."""
        present = [n for n in names if n in ctx]
        if not present:
            return None          # cannot measure → caller fails open
        return any(ctx.get(n) is not None for n in present)

    if ptype == 'ml':
        has = _any('close_home_ml', 'home_ml_close',
                   'close_away_ml', 'away_ml_close')
    elif ptype == 'total':
        has = _any('close_total')
    elif ptype in ('rl', 'spread', 'puckline'):
        has = _any('close_puckline', 'close_spread')
    else:
        return pp                # prop/other — priced on the prop row, not here

    if has is None or has:
        # ══ 2026-11-03 · "RESTORES ITSELF" WAS NEVER TRUE ══
        # The docstring above promises the tier restores itself as soon as a
        # price arrives. It does not, and nothing else does it either: the cap
        # is written INTO `tier`, so on the next rebuild the early-return two
        # blocks down sees tier=='COVERAGE' and leaves it alone forever. The
        # flag is never cleared either.
        #
        # Measured across every sport's game_context from 2026-10-01:
        #     flagged _unpriced_market        67
        #     of those, price NOW present     59   <- permanently capped
        # NHL alone: 52 of 57. NHL is the bulk because books post its lines
        # 1-3 days out while the pick horizon runs a week, which is exactly
        # the case the cap was built to be NON-DESTRUCTIVE for.
        #
        # So record the pre-cap tier when capping, and give it back here when
        # the price shows up. Only a cap THIS gate applied is reversed -- a
        # pick also demoted for another reason (LR coin-flip, juice trap,
        # reroute) has no _unpriced_pre_tier and is untouched, which is why
        # tonight this restores Utah Mammoth PL (sole reason, pre-cap LEAN,
        # now priced +165) and leaves three 'LR sees coin flip' COVERAGEs
        # alone. feedback_late_data_must_invalidate_derived_output.
        if pp.get('_unpriced_market') and pp.get('_unpriced_pre_tier'):
            out = dict(pp)
            out['tier'] = str(pp['_unpriced_pre_tier']).upper()
            out['_unpriced_market'] = False
            out['_unpriced_pre_tier'] = None
            out['_unpriced_restored'] = {
                'to': out['tier'],
                'reason': f'{ptype.upper()} price arrived; cap lifted',
            }
            note = (f"restored to {out['tier']}: {ptype.upper()} price is now "
                    f'stored, so the cap no longer applies')
            out['audit_note'] = ((pp.get('audit_note') or '')
                                 + ' · ' + note).strip(' ·')
            print(f"  [gate] {str(pp.get('label'))[:26]} {ptype} price arrived "
                  f"-> tier restored to {out['tier']}")
            return out
        return pp                # unmeasurable, or genuinely priced

    tier = str(pp.get('tier') or '').upper()
    if tier in ('', 'COVERAGE', 'PASS', 'SKIP'):
        return pp                # already unpublished

    out = dict(pp)
    out['tier'] = 'COVERAGE'
    out['_unpriced_market'] = True
    # The pre-cap tier, so the restore above is a lookup and not a guess at a
    # prose note. Without this the only record of what the tier WAS is the
    # audit_note sentence, which is not something a gate should parse
    # (feedback_parse_a_pick_by_shape_not_vocabulary).
    out['_unpriced_pre_tier'] = tier
    note = (f'capped to COVERAGE from {tier}: no {ptype.upper()} price stored '
            f'for this game, so the tier cannot assert an edge')
    out['audit_note'] = ((pp.get('audit_note') or '') + ' · ' + note).strip(' ·')
    return out


def drop_ml_edge_cap_on_spread(pp: dict | None) -> dict | None:
    """Un-cap a spread pick that was demoted on the MONEYLINE's price.

    ══ 2026-10-07 · THE MONEYLINE MUST NOT JUDGE THE SPREAD ══
    model_edge.edge_pp() refuses any pick type but 'ml', and its module note
    says why: conviction and a moneyline's implied probability describe the
    same event ONLY for a moneyline. The gate ORDER re-introduced what the
    function refuses — defensive_gates caps the tier on the ML price, builds
    the pick as type 'ml', and apply_heavy_ml_spread_reroute then rewrites it
    to 'rl' with the cap still attached.

    It also DOUBLE-COUNTS ONE FACT, and the halves cancel. The reroute fires
    BECAUSE the ML is too expensive (<= -200). "The model does not beat this
    ML price" is that same observation restated. So the pipeline found a bad
    price, moved off it to escape that price, then demoted the pick for the
    price it had just escaped.

    WHY THIS IS A SEPARATE FUNCTION rather than inline in the reroute, which
    is where it started: a row rerouted on an EARLIER run comes back as type
    'rl', so the reroute returns at its own first guard and inline logic never
    fires. That left 5 of 7 affected NCAAF picks still sitting at COVERAGE
    after the first attempt — all five marked `_heavy_ml_reroute`, all five
    with an ACTIVE cap. Exactly the stale-row problem apply_pick_gates_post_
    pass already documents for subtitles ("a row rerouted on an earlier run
    returns early from that gate, so its stale subtitle can only be repaired
    here"). Handling fresh and stale rows in one place is the only way both
    get fixed.

    SAFE TO RUN ON ANYTHING, and it fires on nothing unless all three hold:
      * the pick is a SPREAD now
      * it carries `_heavy_ml_reroute`, proving the cap was earned on an ML
        that is no longer the bet
      * the cap's reason carries 'edge:', so a non-price cap — notably the
        NCAAF lr_v1 PRIME rule — can never be erased by accident

    Restores the tier held BEFORE the cap. The spread is UNEVALUATED, not bad:
    no cover probability exists for it, which is a reason to withhold
    confidence, not to assert a negative. The caller's STRONG ceiling supplies
    that restraint.
    """
    if not isinstance(pp, dict):
        return pp
    if str(pp.get('type') or '').lower() not in ('rl', 'spread'):
        return pp
    if not pp.get('_heavy_ml_reroute'):
        return pp
    cap = pp.get('_edge_cap')
    if not isinstance(cap, dict) or 'edge:' not in str(cap.get('reason') or ''):
        return pp
    restored = str(cap.get('from') or '').upper()
    if not restored:
        return pp

    # ══ THE STRONG CEILING HAS TO LIVE HERE TOO ══
    # It used to exist only in apply_heavy_ml_spread_reroute, after this
    # function was called. On an ALREADY-rerouted row the reroute returns at
    # its first guard, so the ceiling never ran and the restored tier shipped
    # raw. The post-pass dry run showed exactly what that produces:
    #
    #     WAS @ SF    rl/SF -7.5     COVERAGE -> PRIME
    #     BAL @ ATL   rl/BAL +3.5    COVERAGE -> PRIME
    #
    # A spread pick at PRIME off a conviction that is an ML WIN probability —
    # the precise thing the reroute docstring forbids ("Carrying it onto a
    # spread at PRIME would assert rigor the number does not supply"). Undoing
    # an unjustified demotion must not manufacture an unjustified promotion.
    if restored == 'PRIME':
        restored = 'STRONG'

    out = dict(pp)
    out['tier'] = restored
    out['_edge_cap'] = None
    out['_edge_cap_dropped_on_reroute'] = {
        'was': cap,
        'why': ('ML edge cap does not apply to a spread — no cover '
                'probability exists for this pick'),
        'ceiling': 'STRONG',
    }
    return out


def apply_heavy_ml_spread_reroute(pp: dict | None, ctx: dict,
                                  sport: str = 'MLB') -> dict | None:
    """Express a heavily-juiced ML pick on the spread instead.

    ══ 2026-10-02 · THE JUICE GATE RUNS BEFORE THE THING THAT MAKES JUICE ══
    apply_all_defensive_gates applies apply_juice_trap_gate THIRD and
    apply_ml_lr_override SIXTH. The override builds a brand-new ML pick after
    the juice gate has already run, so override moneylines were never price-
    checked at all. Measured on live picks, 2026-10-02 forward:

        NFL    44 of 73 ML picks worse than -200  (42 of them lr_v1)
        NCAAF  16 of 34
        NHL     2 of 48

    including two PRIMEs (DET ML -225, PHI ML -238) and LSU ML -375,
    Texas State ML -315, BUF ML -305, Liberty ML -275 at STRONG.

    This implements a rule the project already holds and the engine was
    violating: the -200+ heavy-favourite ML trap, the -250 POTD juice gate,
    and the queued "route -200+ ML to spread" decision. It is independently
    supported by two standing measurements — NCAAF ML -23.1% vs spread +7.8%,
    and NFL favourite-ML 65.2% win rate at -4.9% ROI. A 65% winner at -200 is
    a losing bet; the same read on the spread is not.

    WHY THE SIGN CONVENTION CANNOT BREAK THIS. close_spread is HOME-relative
    in NCAAF and AWAY-relative in NFL (verified this session: 99.7% n=331 and
    100.0% n=284 against spread_result). Rather than branch on that minefield,
    the line is rebuilt from MAGNITUDE: a team priced at -200 or worse IS the
    favourite, so it is laying points and its line is -abs(close_spread).
    True regardless of which side the stored column is written from.

    TIER IS CAPPED AT STRONG. The conviction was earned as a probability of
    WINNING THE GAME; it is not a cover probability. Carrying it onto a spread
    at PRIME would assert rigor the number does not supply. The pick still
    ships — this reroutes and demotes, it never suppresses.

    ══ 2026-10-07 · AND THE MONEYLINE'S EDGE CAP IS DROPPED ON THE WAY ══
    An `_edge_cap` whose reason carries 'edge:' was computed against the ML
    price. That is the very price this reroute exists to escape, so carrying
    it onto the spread double-counts the same fact and cancels the reroute's
    purpose. The pre-cap tier is restored and the STRONG ceiling above is what
    supplies the restraint instead. See the inline note below for the measured
    cases (FIU, BAL) and why the NCAAF lr_v1 PRIME rule survives it.
    """
    if not isinstance(pp, dict):
        return pp
    if str(pp.get('type') or '').lower() != 'ml':
        return pp
    side = str(pp.get('side') or '').upper()
    if side not in ('HOME', 'AWAY'):
        return pp
    # 2026-10-28: measured net-negative on these sports — see
    # LR_REROUTE_BLOCKED_SPORTS. The pick stays on the moneyline, which is
    # where the measurement says it should have stayed. Stamped so the
    # decision is visible on the row rather than inferred from its absence.
    if str(sport).upper() in LR_REROUTE_BLOCKED_SPORTS:
        pp['_heavy_ml_reroute_refused'] = {
            'sport': str(sport).upper(),
            'basis': 'published spread vs the ML left behind: NCAAF 32.7% '
                     'roi -38.08% vs 59.2% roi -18.00% (n=49); NHL 48.5% '
                     'roi -14.49% vs 72.7% roi +2.79% (n=33); both hold '
                     'split-half',
        }
        return pp

    # The pick's OWN price. Both column spellings — they differ by sport and
    # that is exactly how this class of bug survives (see
    # apply_unpriced_market_gate).
    names = (('close_home_ml', 'home_ml_close') if side == 'HOME'
             else ('close_away_ml', 'away_ml_close'))
    price = None
    for n in names:
        if ctx.get(n) is not None:
            price = ctx.get(n)
            break
    try:
        price = int(price)
    except (TypeError, ValueError):
        return pp                      # unpriced → unpriced-market gate's job
    if price > HEAVY_ML_THRESHOLD:
        return pp                      # inside discipline, leave alone

    # Need a spread to reroute ONTO. No line → nothing to do here; the pick
    # keeps its ML and the juice gate below still demotes it.
    line_mag = None
    for n in ('close_spread', 'close_puckline'):
        if ctx.get(n) is not None:
            try:
                line_mag = abs(float(ctx.get(n)))
            except (TypeError, ValueError):
                line_mag = None
            if line_mag is not None:
                break
    if not line_mag:
        return pp

    team = ctx.get('home_team') if side == 'HOME' else ctx.get('away_team')
    tier_before = str(pp.get('tier') or '').upper()
    old_label = pp.get('label')
    out = dict(pp)
    out['type'] = 'rl'
    out['line'] = -line_mag
    out['label'] = f'{team} -{line_mag:g}'

    # ══ 2026-11-09 · THE REROUTE MANUFACTURED THE INCOHERENT PICK ════════
    # This reroute CREATED `Houston Rockets -8.5` (STRONG): it took a -291 ML
    # past the heavy-favourite trap and re-expressed it on the spread. But a
    # win probability is not a cover probability -- the note below says so
    # itself -- and our own projection had Houston by 3.3 against a line of
    # 8.5. The result was one pick refused BY NAME on five surfaces (Sweat
    # Card, the Sharp, the POTD anchor, the reads bridge, and the Ladder once
    # it could price `rl` at all) and held CRITICAL by card_self_contradiction
    # all day, while still sitting STRONG in nba_game_context.primary_play.
    # Gating five readers is not the same as not creating it.
    #
    # Refusing to reroute is the right refusal, not a forced COVERAGE: the
    # pick keeps its ML and the juice gate below demotes it, which is exactly
    # what this function already does when there is no line to move onto. An
    # incoherent line is no more usable than a missing one.
    #
    # Lazy import: retier -> ensemble_scorer -> defensive_gates is a cycle at
    # module scope.
    try:
        from retier_from_sport_bars import coherence_ok as _coh
        _cok, _cwhy = _coh(sport, ctx, out)
    except Exception:
        _cok, _cwhy = True, ''      # gate unavailable → leave behaviour as-is
    if not _cok:
        note = (f'reroute REFUSED: {_cwhy}. A heavy ML is not a reason to lay '
                f'a number our own projection does not reach, so the pick '
                f'keeps its moneyline and the juice gate decides it')
        out2 = dict(pp)
        out2['audit_note'] = ((pp.get('audit_note') or '') + ' · ' + note).strip(' ·')
        return out2
    # 2026-10-02 · THE SUBTITLE HAS TO FOLLOW THE MARKET.
    # The ensemble builds `sub` as "{label}: reason · reason", so a reroute
    # left the old market in the user-visible text: Auburn @ Tennessee read
    # "Tennessee ML: Model projects 8.72-point edge" under a pick labelled
    # Tennessee -6.5. Found while composing a play list — a card that says
    # ML beside a spread line is exactly the kind of mismatch that gets a
    # subscriber on the wrong bet.
    _sub = pp.get('sub')
    if isinstance(_sub, str) and old_label and _sub.startswith(f'{old_label}:'):
        out['sub'] = out['label'] + _sub[len(str(old_label)):]

    # ══ 2026-11-18 · AND THE VERDICT IN WORDS, NOT ONLY THE TIER CAP ══════
    # The block below already refuses to carry the moneyline's VERDICT onto
    # the spread, and drops the tier cap earned on the ML edge. It left the
    # same verdict standing in the user-visible PROSE, because
    # apply_ml_lr_override writes a sub of the form
    #
    #     "Model win probability on Thunder · 65% vs 73% implied
    #      — the market is shorter than we are"
    #
    # which does not start with "{label}:" and so slipped past the rewrite
    # above. On the 2026-11-18 Sharp that sentence was the stated reason for
    # the deck's LARGEST play, 1.8u, on a pick that was the SPREAD: the 73%
    # is the moneyline's implied probability (OKC ~-250), and read literally
    # the card told a subscriber we were 8pp short on our own biggest bet
    # while Buffalo's genuine +9.9pp got 1.5u.
    #
    # Same reasoning as the cap: conviction is a probability of WINNING and a
    # spread needs a cover probability, so the comparison is not merely
    # stale, it is a category error -- model_edge.edge_pp() refuses non-ML
    # picks for exactly this reason. The spread is UNEVALUATED, not short.
    #
    # NARROW ON PURPOSE, like _stale_ml_sub in the post pass. It fires only
    # on the exact artifact -- a sub carrying " vs N% implied" on a pick this
    # reroute has just moved off the moneyline -- and it keeps the model's
    # own number, which is still true. Anything else is left alone.
    _sub2 = out.get('sub')
    if isinstance(_sub2, str) and '% implied' in _sub2 and ' vs ' in _sub2:
        _lead = _sub2.split(' vs ', 1)[0].rstrip(' ·-—')
        if _lead:
            out['sub'] = (f'{_lead} — moneyline past our juice ceiling at '
                          f'{price:g}, so the read is expressed on the '
                          f'spread (no cover probability, so no edge is '
                          f'claimed)')
            out['_ml_implied_prose_dropped'] = {
                'was': _sub2, 'ml_price': price,
                'basis': 'conviction is a win probability; a spread needs a '
                         'cover probability. Same reason '
                         'drop_ml_edge_cap_on_spread exists, applied to the '
                         'prose instead of the tier.',
            }

    # ══ 2026-10-07 · DO NOT CARRY THE MONEYLINE'S VERDICT ONTO THE SPREAD ══
    # The tier arriving here was capped by the MONEYLINE edge: conviction
    # minus the ML's implied probability. model_edge.py's own module note says
    # that comparison is meaningless for anything but a moneyline, and
    # edge_pp() refuses non-ML pick types for exactly that reason. The ORDER
    # re-introduced what the function refuses: defensive_gates caps on the ML
    # price, builds the pick as type 'ml', and then this reroute rewrites it
    # to 'rl' while the cap rides along.
    #
    # It is also DOUBLE-COUNTING THE SAME FACT, and the two halves cancel.
    # The reroute fires because the ML is too expensive (price <= -200). "The
    # model does not beat this ML price" is the same observation, restated. So
    # the pipeline identified a bad price, moved off it to escape that price,
    # and then demoted the pick for the price it had just escaped. That
    # defeats the entire purpose of the reroute.
    #
    # Live, before this fix:
    #   FIU   capped STRONG->COVERAGE on "model 55% vs 64% implied", where
    #         64% is the -178 MONEYLINE, then published as a -6.5 SPREAD
    #   BAL   capped PRIME->COVERAGE on "68% vs 74% implied" from an ML of
    #         -278, then rerouted to a -6 spread
    # One NCAAF recompute performed 50 reroutes, and 13 of 57 games that week
    # sat at COVERAGE — a tier that keeps a pick off every card surface.
    #
    # So restore the tier the pick held BEFORE the ML cap and drop the cap.
    # The spread is UNEVALUATED, not bad: we have no cover probability for it,
    # which is a reason to withhold confidence, not to assert a negative.
    #
    # THE STRONG CEILING BELOW IS WHAT SUPPLIES THAT RESTRAINT, and it is
    # applied to the RESTORED tier rather than the capped one. Note it also
    # preserves the NCAAF lr_v1 rule for free: that rule only fires on PRIME
    # and sets STRONG, so restoring PRIME and re-applying the ceiling lands on
    # STRONG either way. Only caps whose reason carries 'edge:' are undone, so
    # a non-price cap could never be erased here by accident.
    # The reroute marker has to be stamped BEFORE the cap is dropped:
    # drop_ml_edge_cap_on_spread requires it as proof that the cap was earned
    # on a moneyline that is no longer the bet, so calling the drop first
    # silently does nothing. Caught in test — the stale-row cases passed while
    # the fresh reroute still shipped COVERAGE.
    out['_heavy_ml_reroute'] = {
        'from_market': 'ml',
        'ml_price': price,
        'threshold': HEAVY_ML_THRESHOLD,
        'to_line': -line_mag,
        'tier_before': tier_before,
    }
    out = drop_ml_edge_cap_on_spread(out)
    tier_before = str(out.get('tier') or tier_before).upper()

    if tier_before == 'PRIME':
        out['tier'] = 'STRONG'
    out['_heavy_ml_reroute']['tier_after'] = out.get('tier')
    # The conviction travels, so say what it is a probability OF.
    out['_conviction_basis'] = 'ml_win_probability'
    note = (f'rerouted ML -> spread: {team} ML at {price:+d} is past the '
            f'{HEAVY_ML_THRESHOLD:+d} heavy-favourite trap, so the same read '
            f'is expressed as {out["label"]}; conviction is a win probability, '
            f'not a cover probability')
    out['audit_note'] = ((pp.get('audit_note') or '') + ' · ' + note).strip(' ·')
    return out


def apply_ncaaf_ml_away_prime_cap(pp: dict | None, ctx: dict) -> dict | None:
    """Demote NCAAF MONEYLINE picks that reach PRIME on the AWAY side.

    ══ 2026-10-16 · THE NCAAF ML TIER LADDER IS INVERTED ══
    Measured on all 99 graded NCAAF ML published picks, each graded on WHO WON
    at its real price (not ATS — grading ML against the spread is what produced
    a fake ml:STRONG of 31.8% when the true figure is 50.0%):

        tier       n   %dogs  hit%   home%   breakeven   ROI
        PRIME     13    7.7%  23.1%   7.7%     59.2%   -63.9%
        STRONG    36    5.6%  50.0%  55.6%     64.6%   -25.5%
        COVERAGE  32    6.2%  65.6%  90.6%     65.6%    -1.3%
        LEAN      18   22.2%  72.2%  66.7%     58.7%   +20.2%

    Monotonic and backwards: the more conviction, the worse the result against
    the price being paid. Aggregated, PRIME+STRONG is 21-28 (42.9%, n=49) while
    COVERAGE+LEAN is 34-16 (68.0%, n=50).

    PRIME IS 12 OF 13 AWAY PICKS — home% 7.7% — at an average price of -129,
    so these are away FAVOURITES, not dogs. It loses in every price band
    (+dog 1/0%, -100/149 5/20%, -150/199 4/25%, -200/299 3/33%). Over the same
    test slice NCAAF always-HOME returns +4.8% ATS and always-AWAY -13.9%, so
    the sport had a real home edge while the top tier was systematically going
    away. That is project_sp_plus_compression_927 — a compressed projection
    manufacturing away/dog value — concentrated in the tier that carries the
    largest stake.

    WHY THE EXISTING GATE MISSES IT: apply_ncaaf_high_conviction_dog_cap
    (2026-09-30) caps high-conviction DOGS. These are away FAVOURITES — only
    7.7% are priced plus — so that gate never sees them. Right instinct, wrong
    axis.

    CAVEAT, STATED: n=13 for PRIME, and only ONE of those was a home pick, so
    this says nothing about home PRIME and does not touch it. What justifies
    acting on 13 is that the bucket fails in all four price bands and sits at
    the top of a four-tier monotonic inversion — not the interval, which is
    wide.

    DEMOTES RATHER THAN BLOCKS. The pick still publishes, one tier lower, with
    conviction clamped to that tier's ceiling — the ladder exists for exactly
    this. Reversible by deleting the call in apply_all_defensive_gates.
    """
    if not pp or not isinstance(pp, dict):
        return pp
    if str(pp.get('type') or '').lower() != 'ml':
        return pp
    if str(pp.get('tier') or '').upper() != 'PRIME':
        return pp
    if str(pp.get('side') or '').upper() != 'AWAY':
        return pp
    pp = dict(pp)
    tier_cap = {'STRONG': 65}
    pp['tier'] = 'STRONG'
    if isinstance(pp.get('conviction'), (int, float)):
        pp['conviction'] = min(int(pp['conviction']), tier_cap['STRONG'])
    note = ('NCAAF ML away-PRIME cap: PRIME on NCAAF ML is 3-10 (23.1%) on '
            'n=13, 12 of 13 away, losing in every price band, at the top of a '
            'monotonic tier inversion (PRIME 23.1% / STRONG 50.0% / COVERAGE '
            '65.6% / LEAN 72.2%). Demoted PRIME -> STRONG.')
    prior = pp.get('audit_note') or ''
    pp['audit_note'] = (note + (' | ' + str(prior) if prior else ''))[:900]
    sub = pp.get('sub') or ''
    pp['sub'] = (f'STRONG (capped from PRIME — NCAAF away ML tier inversion)'
                 if not sub else str(sub))
    # ASCII only: an emoji here raised UnicodeEncodeError on a cp1252 console
    # during unit test. A defensive gate that THROWS is worse than the bias it
    # was added to fix, so this prints plainly.
    print(f"  [gate] NCAAF ML away-PRIME capped -> STRONG "
          f"({pp.get('label') or pp.get('side')})")
    return pp


#: NHL ML requires this much of OUR OWN win probability behind a HOME pick.
#: Measured break point — see apply_nhl_ml_confidence_gate.
NHL_ML_WP_MIN = float(os.environ.get('NHL_ML_WP_MIN', '0.56'))


def apply_nhl_ml_confidence_gate(pp: dict | None, ctx: dict) -> dict | None:
    """Require NHL moneyline picks to be backed by our own win probability.

    ══ 2026-10-16 · NHL SIDES WERE 34.5% AND THIS IS WHY ══
    ANDY: "IF NHL sides is 10-19 we might as well flip them" — and then,
    correctly, refused the flip: "thats saying we have a losing model so just
    fade us and hope for the best".

    He was right. The model is NOT broken at ranking winners. projected_home_wp
    is calibrated (Brier 0.2348 vs a 0.2436 always-base, market 0.2245) and is
    the single strongest discriminator of 19 pre-game signals scanned
    (low half 36.7% -> high half 68.4%, gap +31.8%, p=0.009).

    What was broken is SELECTION. Our edge against the market —
    ourP(home) - de-vigged marketP(home) — is ANTI-informative: at edge>=0.03
    it goes 25-37 (40.3%, ROI -21.3%) while the flip goes 37-25. That happens
    because the market's probability is BETTER than ours, so picking games by
    maximum disagreement picks our own noise.

    MEASURED ON THE 90 PUBLISHED NHL ML PICKS, graded at the real price:

        ALL published            48-42  53.3%  ROI  -8.9%
        HOME, wp < 0.52           5-7   41.7%  ROI -24.2%  n=12
        HOME, wp 0.52-0.56        6-11  35.3%  ROI -38.0%  n=17
        HOME, wp 0.56-0.60       11-6   64.7%  ROI +14.5%  n=17
        HOME, wp > 0.60          15-6   71.4%  ROI +12.6%  n=21
        AWAY (all)               11-12  47.8%  ROI -16.3%  n=23
        AWAY, wp < 0.45           3-6   33.3%  ROI -44.8%  n=9

    Above the 0.56 break: 26-12 (68.4%, +13.5%). Below it, plus every AWAY
    pick: 22-30 (42.3%). The band 0.52-0.56 is the worst in the set — a
    near-coin-flip game carrying a published side.

    SO THE GATE IS: a HOME pick needs wp >= NHL_ML_WP_MIN (0.56). An AWAY
    pick is not supported at any wp — the away side of the rule was tested
    separately and does not work (4-4 at the confidence threshold, 33.3% where
    the model likes away most).

    Sub-threshold picks are set to conviction 0, which this codebase already
    treats as non-counting (compute_surface_records skips conviction==0 or
    tier COVERAGE). The pick is NOT deleted and nothing is suppressed upstream
    — the engine still produces it, and this says it has not earned a stake.

    CAVEAT: n=17 and n=21 in the two passing bands. What makes it actionable
    is that the ordering is monotonic across four bands and agrees with an
    independently-built confidence selector (73.9%, +15.8% on a temporal test
    slice, beating both always-HOME at -6.2% and market-favourite at +6.2%).

    Threshold is env-tunable via NHL_ML_WP_MIN so it can be moved on the
    forward record without a code change.
    """
    if not pp or not isinstance(pp, dict):
        return pp
    if str(pp.get('type') or '').lower() != 'ml':
        return pp
    side = str(pp.get('side') or '').upper()
    if side not in ('HOME', 'AWAY'):
        return pp
    try:
        wp = ctx.get('projected_home_wp')
        wp = float(wp) if wp is not None else None
    except (TypeError, ValueError):
        wp = None
    if wp is None:
        # No probability to check against: leave the pick alone rather than
        # demote on missing data.
        return pp

    why = None
    if side == 'AWAY':
        why = (f'NHL ML away picks are 11-12 (47.8%, ROI -16.3%) and 33.3% '
               f'where the model most likes away; the away side of the '
               f'confidence rule does not work')
    elif wp < NHL_ML_WP_MIN:
        why = (f'home wp {wp:.3f} < {NHL_ML_WP_MIN:.2f}: that band is '
               f'11-18 (37.9%) with the 0.52-0.56 slice at 35.3% / -38.0%')
    if not why:
        return pp

    pp = dict(pp)
    pp['tier'] = 'COVERAGE'
    pp['conviction'] = 0
    note = f'NHL ML confidence gate: {why}. Demoted to conviction 0.'
    prior = pp.get('audit_note') or ''
    pp['audit_note'] = (note + (' | ' + str(prior) if prior else ''))[:900]
    print(f'  [gate] NHL ML confidence demote ({side}, wp='
          f'{wp:.3f}) -> conviction 0')
    return pp


#: NFL spread picks on a favourite of this many points or more get demoted
#: across the stake boundary. See apply_nfl_big_favourite_spread_cap.
NFL_BIG_FAV_POINTS = float(os.environ.get('NFL_BIG_FAV_POINTS', '7.0'))


def apply_nfl_big_favourite_spread_cap(pp: dict | None, ctx: dict) -> dict | None:
    """Cut stake on NFL SPREAD picks. The 7+ favourite is the worst bucket.

    == 2026-10-18 - JERRY WENT 2-8-1 ON NFL AND THIS IS THE MEASURABLE PART ==
    ANDY: "2-8-1 is absolutely horrendous ... we need serious work on nfl".

    FIRST, WHAT IS NOT THE ANSWER. Our NFL number does not beat the close.
    Tested all six projection columns against the 91 graded 2026 games, each
    against the market and against a CONSTANT control:

        model        MAE   vs mkt   slope    95% CI             CONSTANT
        projected  9.303   -0.081  +0.442  [-0.158,+1.041]        +0.198
        v3         9.224   -0.161  +0.491  [-0.102,+1.083]        +0.198
        panel      9.311   +0.029  +0.201  [-0.599,+1.002]        +0.159
        proj_v2    9.255   +0.289  +0.104  [-0.488,+0.696]        +0.239
        model      9.678   +0.293  -0.024  [-0.555,+0.508]        +0.198
        v4        11.097   +0.901  -0.255  [-0.935,+0.424]        -0.162

    Market MAE is 9.385. NOT ONE slope CI excludes zero, and every MAE sits
    within 0.3 of the market on a 9.4 baseline - our number IS the close plus
    noise. So there is no model-side reason to believe a big favourite has
    earned conviction, and the all-time 42-38 (52.5%) against a 52.38%
    breakeven is exactly what a no-edge book looks like.

    WHAT IS MEASURABLE, on the book itself:
        Jerry NFL spread (rl)   19-30   38.8%   42/49 priced   ROI -22.0%
        Jerry NFL ml            22-5    81.5%   11/27 priced   ROI unmeasurable
        Jerry FAV, |line| >= 7   3-9    25.0%   n=12
        slate-wide |line| >= 7   6-15   28.6%   CI[13.8,50.0]  n=21
        slate-wide big DOGS     15-6    71.4%   n=21

    The spread book is where the money goes, and inside it the 7+ favourite is
    the worst bucket on both our picks and the raw slate.

    CAVEAT, STATED PLAINLY: n=12 on our own slice and n=21 slate-wide. On its
    own that does NOT survive Bonferroni across the eight controls tested. It
    is acted on because it REPRODUCES a pattern already documented three times
    from independent slices - the heavy-favourite ML trap (29% cover on -1.5),
    NFL favourite-ML price discipline, and the projection measured 15.8 points
    light on 14+ favourites - and because the book it sits inside is
    measurably -22% ROI, not merely unproven.

    WHY ALL SPREADS AND NOT ONLY THE 7+ FAVOURITE. Split by surface, the
    damage is in the curated spread book itself, not just its worst slice:

        sweat_card rl    2-11   15.4%   ROI -58.2%
        sharp_card rl    2-11   15.4%   ROI -58.2%
        curated NFL     13-35   27.1%   CI[16.6,41.0]   ROI -45.9%   n=48
        game_read  ml   26-12   68.4%   ROI +10.7%
        prop_jerry      52.3%   ROI  -1.6%   n=2229

    The curated CI upper bound is 41.0%, below the 52.38% breakeven, so the
    spread book is a measured loser rather than an unlucky one. The MONEYLINE
    read is PROFITABLE over the same period and is deliberately left alone -
    this caps one market, it does not stop NFL publishing.

    DEMOTES TO LEAN, NOT ONE TIER DOWN. PRIME and STRONG are BOTH 2 units, so
    a one-tier demotion would change the label and not the exposure. Crossing
    to LEAN is what actually takes it from 2u to 1u. The pick still publishes.
    Reversible by deleting the call in apply_all_defensive_gates.
    """
    if not pp or not isinstance(pp, dict):
        return pp
    try:
        if str(pp.get('type') or '').lower() not in ('rl', 'spread', 'ats'):
            return pp
        if str(pp.get('tier') or '').upper() not in ('PRIME', 'STRONG'):
            return pp
        side = str(pp.get('side') or '').upper()
        if side not in ('HOME', 'AWAY'):
            return pp
        cs = ctx.get('close_spread')
        cs = float(cs) if cs is not None else None
        if cs is None or cs == 0:
            return pp
        # nflverse convention on nfl_game_results/context: POSITIVE close_spread
        # = HOME favoured. Verified corr(close_spread, actual margin) = +0.328
        # on the 91 graded 2026 games, so the sign is not assumed here.
        took_favourite = (side == 'HOME' and cs > 0) or (side == 'AWAY' and cs < 0)
        big_fav = took_favourite and abs(cs) >= NFL_BIG_FAV_POINTS
        pp = dict(pp)
        prior_tier = str(pp.get('tier') or '').upper()
        pp['tier'] = 'LEAN'
        if isinstance(pp.get('conviction'), (int, float)):
            pp['conviction'] = min(int(pp['conviction']), 55)
        why = (f'laying {abs(cs):.1f} as the favourite, the worst sub-bucket '
               f'(3-9, 25.0%)' if big_fav else f'spread line {cs:+.1f}')
        note = (f'NFL spread tier cap: {why}. Curated NFL spreads are 2-11 '
                f'(15.4%, ROI -58.2%) and curated NFL overall is 13-35 '
                f'(27.1%, CI[16.6,41.0]) - an upper bound BELOW breakeven, so '
                f'this is a measured loser, not variance. No NFL projection '
                f'beats the close (all six slope CIs include 0), so the tier '
                f'was never earned. Our NFL MONEYLINE reads are +10.7% and '
                f'are deliberately untouched. Demoted {prior_tier} -> LEAN to '
                f'cross the 2u/1u stake boundary.')
        pr = pp.get('audit_note') or ''
        pp['audit_note'] = (note + (' | ' + str(pr) if pr else ''))[:900]
        if not pp.get('sub'):
            pp['sub'] = (f'LEAN (capped from {prior_tier} - NFL spread book '
                         f'2-11)')
        # ASCII only. A defensive gate that THROWS is worse than the bias it
        # was added to fix.
        print(f"  [gate] NFL spread capped {prior_tier} -> LEAN "
              f"({'7+ fav, ' if big_fav else ''}line {cs:+.1f}) "
              f"({pp.get('label') or side})")
        return pp
    except Exception as _e:                                    # noqa: BLE001
        print(f'  [gate] NFL spread cap SKIPPED (fail-open): '
              f'{type(_e).__name__}: {_e}')
        return pp


#: NBA spread picks on a favourite of this many points or more are not
#: published at all. See apply_nba_big_favourite_spread_suppression.
NBA_BIG_FAV_POINTS = float(os.environ.get('NBA_BIG_FAV_POINTS', '6.0'))


def apply_nba_big_favourite_spread_suppression(pp: dict | None,
                                               ctx: dict) -> dict | None:
    """Stop publishing NBA SPREAD picks that lay 6+ as the favourite.

    Andy 2026-12-19, approving this: "yes implement the gate."

    == THE BOOK, 398 graded NBA spread receipts since 2026-10-01 ==

        ALL                 194-204  48.74%  n=398  -28.52u  ROI  -7.17%
          favourite         115-129  47.13%  n=244  -25.59u  ROI -10.49%
          dog                79-75   51.30%  n=154   -2.93u  ROI  -1.90%

    Break-even at -110 is 52.38%, so the book is a measured loser. Inside it
    the damage is almost entirely one cell -- our picks ON THE FAVOURITE at
    6 points or more:

        SUPPRESSED (fav, |line|>=6)   64-82  43.84%  n=146  -24.83u  -17.01%
        SURVIVES                     130-122 51.59%  n=252   -3.69u   -1.46%

    That is 87.1% of the whole loss on 36.7% of the volume. With this cell
    gone NBA spreads run -1.46% instead of -7.17%.

    == WHY THIS IS NOT OUR VARIANCE: THE LEAGUE DOES THE SAME THING ==

    The honest reading is that we have no selection skill here at all -- our
    favourite picks track the raw league favourite-cover rate band for band,
    on two independent populations:

        |line| band   OUR fav picks          LEAGUE fav cover
        0-3           57.89%  n= 38          57.28%  n=103
        3-6           48.33%  n= 60          51.89%  n=106
        6-9           46.58%  n= 73          44.71%  n= 85
        9+            41.10%  n= 73          40.65%  n=123
        >=6           43.84%  n=146          42.31%  n=208

    Monotone in both columns, and nearly equal in every row. So the 6+
    favourite loses for us because the 6+ favourite loses for EVERYONE: the
    league rate in the gate band is 42.31% on n=208 games we did not select,
    a full 10pp under break-even. That n=208 is the load-bearing evidence --
    it cannot be explained by our own luck, and it is why this ships on a
    146-pick slice that would otherwise be too thin to act on.

    == NO MODEL-SIDE FIX EXISTS, SO THERE IS NOTHING TO REPAIR INSTEAD ==

    projected_spread - close_spread runs mean -2.900 / median -2.600 /
    sd 5.549 over 421 rows, the same shape as the NCAAB -4.60 offset. But
    betting the projected side goes 48.73% RAW and 48.59% DE-MEANED -- the
    offset is real and correcting it recovers nothing, because there is no
    signal underneath it to uncover. Tier does not rank either: STRONG is the
    WORST spread tier at 40.74% against COVERAGE's 47.76% (n=27, under the
    n>=30 gate, so flagged and not claimed).

    == SUPPRESSION, NOT A FADE ==

    feedback_fade_not_suppress_803 says a sub-45% bucket should fade the
    other side, and 6+ dogs do cover 57.69% pooled (z=+2.22). That is NOT
    shipped: split-half reads 50.96% then 64.42%, and the league favourite-
    cover rate fell 52.38 -> 43.86 -> 30.77 across those same months. A
    number that climbs while its base rate collapses is a SLOPE, not an
    edge, and betting it would repeat the NCAAB error. Abstention needs no
    edge to justify -- only the absence of one.

    ROUTES TO PASS, same target and same reason as
    apply_ncaaf_total_suppression: PASS is rank 0 in _DG_TIER_RANK beside
    SKIP and is excluded from every publishable set, while COVERAGE is NOT
    (aggregate_daily_records rolls it into the record). So the read stays
    visible in game detail and leaves the card and the record.

    MONEYLINE AND TOTAL ARE UNTOUCHED. This caps one market on one sport; it
    does not stop NBA publishing.

    SCOPE NOTE: the 'fade' surface went 7-4 inside this band on n=11. The
    Fade is a different writer (generate_the_fade.py) and does not come
    through this stack, so it is unaffected either way -- not an exemption
    carved here, just a fact about what this function can reach.

    RE-MEASURE IN A MONTH. December's league favourite-cover rate is 30.77%,
    which is itself unstable; the condition that earns these picks back is
    the league band returning above break-even, or projected_spread beating
    the close. Reversible by deleting the call in apply_all_defensive_gates.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        if str(pp.get('type') or '').lower() not in ('rl', 'spread', 'ats'):
            return pp
        side = str(pp.get('side') or '').upper()
        if side not in ('HOME', 'AWAY'):
            return pp
        cs = ctx.get('close_spread')
        cs = float(cs) if cs is not None else None
        if cs is None or cs == 0:
            return pp
        # NBA signs the spread the NCAAB way, NOT the NFL way, even though
        # apply_nfl_big_favourite_spread_cap right above tests the opposite
        # sign on an identically-named column. Verified 2026-12-19 on the 417
        # graded 2026-27 games rather than assumed:
        #     (home_score - away_score) + close_spread > 0 => home_covered
        #         agrees 417, disagrees 0      (the NFL rule: 286 / 131)
        #     home wins 69.30% when close_spread < 0  (n=228)
        #     home wins 28.57% when close_spread > 0  (n=189)
        # So NEGATIVE close_spread = HOME favoured. Getting this backwards
        # would suppress exactly the dogs and publish exactly the favourites.
        took_favourite = ((side == 'HOME' and cs < 0)
                          or (side == 'AWAY' and cs > 0))
        if not took_favourite or abs(cs) < NBA_BIG_FAV_POINTS:
            return pp
        before = str(pp.get('tier') or '').upper()
        if before == 'PASS':
            return pp
        pp = dict(pp)
        pp['tier'] = 'PASS'
        pp['_nba_big_fav_spread_suppressed'] = {
            'tier_before': before, 'tier_after': 'PASS',
            'side': side, 'close_spread': cs,
            'conviction': pp.get('conviction'),
            'threshold': NBA_BIG_FAV_POINTS,
            'basis': ('NBA spread picks laying 6+ as the favourite are '
                      '64-82 (43.84%, n=146, ROI -17.01%) = 87.1% of the '
                      'book loss on 36.7% of volume; the LEAGUE favourite '
                      'covers 42.31% in the same band (n=208), so this is '
                      'the base rate, not our selection. De-meaning the '
                      '-2.900 projection offset moves 48.73% -> 48.59%.'),
        }
        if isinstance(pp.get('conviction'), (int, float)):
            pp['conviction'] = 0
        _r = pp.get('edge_reason') or ''
        pp['edge_reason'] = ((_r + ' - ') if _r else '') + (
            f'NBA spread unpublished - laying {abs(cs):.1f} as the '
            f'favourite; league favourites cover 42.31% at 6+ (n=208)')
        _n = pp.get('audit_note') or ''
        pp['audit_note'] = (((_n + ' | ') if _n else '')
                            + f'nba_big_fav_spread_suppression: '
                              f'{before}->PASS (line {cs:+.1f})')[:900]
        if not pp.get('sub'):
            pp['sub'] = ('PASS - NBA 6+ favourite spreads are 43.84% '
                         '(n=146)')
        # ASCII only. A defensive gate that THROWS is worse than the bias it
        # was added to fix.
        print(f"  [gate] NBA spread suppressed {before} -> PASS "
              f"(laying {abs(cs):.1f} as {side} favourite) "
              f"({pp.get('label') or side})")
        return pp
    except Exception as _e:                                    # noqa: BLE001
        print(f'  [gate] NBA big-fav spread suppression SKIPPED '
              f'(fail-open): {type(_e).__name__}: {_e}')
        return pp


_TRAILING_LINE_RE = _re_mod.compile(r'(?:^|\s)([+-]?\d+(?:\.\d+)?)\s*$')


def _recover_spread_from_close(pp: dict, ctx: dict,
                              sport: str | None, ptype: str) -> dict:
    """A bare 'ATS' label has no number to parse, so read close_spread.

    == 2026-10-31 . "LOS ANGELES LAKERS ATS" COULD NEVER BE GRADED =====
    The label-parse above recovers a line when the number is already in the
    label ("MIA +7.0"). It finds nothing on a label that is just a team and
    a market word, and those are the ones that stay unactionable: four NBA
    game reads on 10-30 -- Lakers ATS, Raptors RL, Heat ATS, Celtics ATS --
    went out with line=null and were still ungradeable the next morning,
    alongside three more tonight (Cavaliers / Trail Blazers / Hawks ATS).
    12 receipts on finished dates are a line market with no line.

    It compounds with the lock. pick_lock restores the published pick over
    the rebuild, so when the rebuild finally knew the number -- tonight it
    wanted 'Portland Trail Blazers -7.5' and held 'Portland Trail Blazers
    ATS' -- the better row was discarded and the lineless one kept. That is
    the same shape Andy's Blackhawks total hit, and the fix is the same one
    the lock already documents: filling in the number is not changing the
    pick. The side stays, the market stays, and close_spread is the number
    the pick was always implicitly against.

    THE SIGN IS THE WHOLE RISK, so it is not guessed:
      * the convention comes from one table, _CHP_FOR_RECOVERY, and a sport
        absent from it is SKIPPED. NHL and NCAAB are absent.
      * PUCKLINE is skipped outright whatever the sport. It is a fixed
        +/-1.5 market whose labels deliberately carry no number
        ("Tampa Bay Lightning RL"), so for it line=null is correct and
        "recovering" one would invent a bet.
      * verified against the rebuild's own output on two independent games:
        Portland away at Utah with close_spread +7.5 yields -7.5, and
        Atlanta away at New Orleans with +4.5 yields -4.5, matching the
        labels the rebuild produced.

    With no close_spread the pick genuinely has no number and is left alone
    -- inventing one is feedback_consensus_line_must_be_posted.
    """
    if ptype == 'puckline':
        return pp
    hp = _CHP_FOR_RECOVERY.get(str(sport or '').upper())
    if hp is None:
        print(f'  ! {ptype} pick {pp.get("label")!r} has no line and '
              f'sport={sport!r} has no PROVEN close_spread orientation '
              f'-- left as-is rather than guessing the side of the number')
        return pp
    side = str(pp.get('side') or '').upper()
    if side not in ('HOME', 'AWAY'):
        return pp
    raw = ctx.get('close_spread')
    try:
        cs = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        cs = None
    if cs is None:
        print(f'  ! {ptype} pick {pp.get("label")!r} has no line and no '
              f'close_spread ({raw!r}) -- unactionable, left as-is')
        return pp
    # hp True  => positive close_spread means HOME is favoured, so the home
    #             team's own betting line is the negation.
    # hp False => negative close_spread means HOME is favoured, so the home
    #             team's line is close_spread as stored.
    home_line = -cs if hp else cs
    line = home_line if side == 'HOME' else -home_line
    pp['line'] = line
    pp['_line_recovered_from'] = 'close_spread'
    lbl = str(pp.get('label') or '')
    # Keep the team, drop the bare market word, append the real number.
    for word in (' ATS', ' RL', ' SPREAD'):
        if lbl.upper().endswith(word):
            lbl = lbl[: -len(word)]
            break
    if lbl.strip():
        pp['label'] = f'{lbl.strip()} {line:+g}'
    # ASCII only: this print now runs INSIDE pick_lock's except-pass,
    # and pick_lock's own note records a UnicodeEncodeError in a print
    # making the lock fail open on a cp1252 console.
    print(f'  - {ptype} pick had no line and no number in its label '
          f'-- recovered {line:+g} from close_spread={cs:+g} '
          f'({sport} home-positive={hp}), label now {pp.get("label")!r}')
    return pp


#: close_spread orientation: does a POSITIVE close_spread mean the HOME team
#: is favoured? Proven 2026-10-20 by two methods on n=2132-7338. A sport
#: ABSENT from it is unproven and must be SKIPPED rather than guessed.
#:
#: == 2026-11-11 . THIS WAS A HAND-KEPT SECOND COPY, AND IT DRIFTED =======
#: The comment here used to claim this "is the same table
#: consistency_watchdog._CLOSE_HOME_POSITIVE carries" and then restate it
#: as a literal -- which is a promise no literal can keep. NCAAB's
#: orientation was proven today (n=274 against ACTUAL home margins:
#: corr(home_margin, close_spread) = -0.754, MAE 9.13 negated vs 34.19
#: as-is) and added to the watchdog's table, and this copy went stale in
#: the same commit: ncaab_game_context immediately printed "'Pepperdine
#: ATS' has no line and sport='NCAAB' has no PROVEN close_spread
#: orientation" on a sport that now has one.
#:
#: Same shape as feedback_a_blocklist_duplicating_a_lookup_table and
#: feedback_fix_every_writer_to_the_table: the fix is to READ the one
#: table, not to re-type it correctly a second time. Failure returns {},
#: which reads as "unproven" and leaves the pick untouched -- the same
#: direction this function already takes for an absent sport, so a broken
#: import degrades to today's behaviour rather than guessing a side.
def _chp_conventions() -> dict:
    try:
        from consistency_watchdog import _CLOSE_HOME_POSITIVE
        return dict(_CLOSE_HOME_POSITIVE)
    except Exception as e:
        print(f'  ! cannot import close_spread conventions ({type(e).__name__}) '
              f'-- line recovery from close_spread DISABLED, picks left as-is')
        return {}


_CHP_FOR_RECOVERY = _chp_conventions()


def recover_pick_line(pp: dict | None, ctx: dict,
                      sport: str | None = None) -> dict | None:
    """Give a pick its number back, or say it has none.

    ══ 2026-10-23 · "PUBLISHED AT 0, WE BEAT MARKET BY 6.5" ══
    ANDY, on today's Blackhawks game: "plays says over then below published at
    0 we beat market by 6.5. The otal would never publish at 0 that makes nbo
    sense".

    Montréal @ Chicago stored primary_play {type:'total', side:'OVER',
    line:null, label:'Over'} against a close_total of 6.5. Two faults met:

      * ensemble_scorer._label_from_candidate returns ('Over', 'OVER', None)
        when close_total is null AT PICK TIME. The total landed later, the
        context now holds 6.5, and nothing ever revisited the pick -- the same
        computed-once-never-re-run shape as the stale QB fields.
      * the card then did Number(play.line), and Number(null) is 0 rather than
        NaN, so its isFinite guard passed and it announced a 6.5-point closing
        line win against a line of zero.

    The client guard is fixed separately. This is the source half, and it lives
    in apply_all_defensive_gates because that is the ONE function all six sport
    writers call -- game_context, nhl, nba, ncaaf, nfl and
    recompute_primary_play. Measured across 10-01 onward: 6 total picks carry
    line=null, 3 NHL and 3 NBA, all labelled bare "Over"/"Under". MLB's 5 and
    NFL's 39 were fine, so putting this on any single sport's path would have
    missed it.

    close_total is the number the pick was made against, so it is recovered,
    not invented. With no close_total the pick genuinely has no number: the
    label is left alone and a warning printed, because inventing one is
    feedback_consensus_line_must_be_posted (a median over an even split
    produced a 0.0 line, and a fake line made a fake price).
    """
    if not isinstance(pp, dict):
        return pp
    ptype = str(pp.get('type') or '').lower()
    if pp.get('line') is not None:
        return pp

    # ══ 2026-10-23 · SPREADS HAVE THE SAME HOLE, AT PRIME ══
    # Asked whether the total fix held going forward, the answer was no: the
    # same null-line shape sits on spreads. Measured from 10-01 -- NFL 8 of
    # 144 with line=null, TWO OF THEM PRIME (LAC @ MIA 12-27 labelled
    # 'MIA +7.0', PHI @ ARI 12-06 labelled 'ARI +8.5'), and NHL 19 of 53.
    # PRIME reaches the Sharp and the Sweat Card, so this is not a COVERAGE
    # curiosity.
    #
    # The number is ALREADY IN THE LABEL and simply never reached the field --
    # the same defect public_receipt.recover_line was written for this morning
    # ("the number only existed inside the label string"). So it is parsed from
    # the label rather than rebuilt from close_spread: the label is already
    # side-relative, which means NO per-sport sign convention is involved and
    # none can be got wrong (project_close_spread_sign_bug_914).
    #
    # End-anchored on purpose, so "Philadelphia 76ers -5.5" cannot parse as
    # 76. And it self-skips NHL puckline, whose labels carry no number at all
    # ("Tampa Bay Lightning RL") -- that market is a fixed +/-1.5 and
    # check_live_clv documents it as deliberately line-less, so finding
    # nothing is the correct outcome rather than a miss.
    if ptype in ('rl', 'spread', 'puckline', 'ats'):
        m = _TRAILING_LINE_RE.search(str(pp.get('label') or ''))
        if m:
            try:
                pp['line'] = float(m.group(1))
                pp['_line_recovered_from'] = 'label'
                print(f'  · {ptype} pick had no line — recovered '
                      f'{pp["line"]:+g} from its own label '
                      f'{pp.get("label")!r}')
                return pp
            except (TypeError, ValueError):
                pass
        return _recover_spread_from_close(pp, ctx, sport, ptype)

    if ptype not in ('total', 'totals'):
        return pp
    raw = ctx.get('close_total')
    try:
        tot = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        tot = None
    if tot is None or tot <= 0:
        print(f'  ⚠ total pick has no line and no usable close_total '
              f'({raw!r}) — unactionable, left as-is')
        return pp
    pp['line'] = tot
    side = str(pp.get('side') or '').upper()
    word = 'Over' if side == 'OVER' else ('Under' if side == 'UNDER' else None)
    if word:
        pp['label'] = f'{word} {tot:g}'
    pp['_line_recovered_from'] = 'close_total'
    print(f'  · total pick had no line — recovered {tot:g} from close_total, '
          f'label now {pp.get("label")!r}')
    return pp


#: Kept so pick_lock's import keeps working after the rename.
recover_total_line = recover_pick_line


# ══ 2026-11-18 · A PICK MAY NOT CARRY A LINE THAT IS OFF THE BOARD ═══════
#: Minimum gap between a stored pick's line and the live market before the
#: pick is re-anchored. Half a point is the smallest move any book makes, so
#: anything at or above it is a real move and not a rounding artifact.
LINE_REANCHOR_MIN_DRIFT = 0.5

#: Past this much drift the conviction was earned against a line that no
#: longer exists, so the pick is re-anchored AND capped. Laying 14.5 is not
#: the bet that was scored at 7.5, even though both are "Houston".
LINE_REANCHOR_CAP_DRIFT = 2.0

#: Tier ceiling applied past that drift. LEAN, not STRONG, because PRIME and
#: STRONG share the 2u stake on the Sharp ladder and a demotion that does not
#: cross a stake boundary is a no-op -- the lesson apply_ncaaf_prime_ml_cap
#: paid for in full.
LINE_REANCHOR_TIER_CAP = 'LEAN'


def _live_market_line(pp: dict, ctx: dict):
    """(magnitude_of_live_line, column_used) for this pick's market.

    MAGNITUDE ONLY, AND THAT IS WHAT MAKES THIS SAFE. close_spread is
    HOME-relative in NBA, NCAAF and NCAAB and AWAY-relative in NFL (verified
    99.7% n=331 and 100.0% n=284 against spread_result). Branching on that
    convention per sport is the minefield apply_heavy_ml_spread_reroute
    already refused to walk into, and it does not matter here: both numbers
    describe the SAME game's spread, so |pick.line| == |close_spread|
    whichever side the column is written from and whichever side we picked.
    The pick's own sign says whether it lays or takes, and it is preserved.

    A total has no sides, so it compares directly.
    """
    t = str(pp.get('type') or '').lower()
    if t == 'total':
        for c in ('close_total', 'total_close'):
            v = ctx.get(c)
            if v is not None:
                try:
                    return abs(float(v)), c
                except (TypeError, ValueError):
                    return None, None
        return None, None
    if t in ('rl', 'spread', 'ats', 'pl', 'puckline'):
        for c in ('close_spread', 'close_puckline_home', 'close_run_line'):
            v = ctx.get(c)
            if v is not None:
                try:
                    return abs(float(v)), c
                except (TypeError, ValueError):
                    return None, None
    return None, None


def apply_stale_line_gate(pp: dict | None, ctx: dict,
                          sport: str = 'MLB') -> dict | None:
    """Re-anchor a pick whose line has left the board.

    ANDY, 2026-11-18: "OKC went out at -7.5 and -6.5 on the same bet."

    The POTD and the Sweat Card froze Oklahoma City -7.5. The Sharp froze
    -6.5 and was right: line_history has -7.5 last posted anywhere at
    11:26:08Z and never again, while the POTD published at 13:55Z -- so the
    number we told subscribers to bet had been off the board for two and a
    half hours before we printed it. This is NOT the hard lock preserving a
    published record; the line was already dead when it was published.

    MEASURED on the 2026-11-18 forward board, stored primary_play.line
    against each row's own live market column:

        NFL     94 of 94 exact
        NCAAF   16 of 16 exact
        NHL     10 of 10 exact      (puckline is pinned at +/-1.5)
        NCAAB    7 of  8 exact
        NBA      3 of 12 exact      <- nine stale lines

    NBA is the whole problem, and the reason is structural rather than a
    coding difference: its builder takes the line from the same ensemble
    `top.line` NHL's does, but NBA plays daily and its spreads move
    intraday, while an NFL game is days from kickoff and an NHL puckline
    cannot move at all. Nothing anywhere compared a stored pick's line to
    the board.

    What that was hiding, worse than the row Andy caught:

        Houston Rockets -7.5     board had Houston -14.5    (7.0 off)
        Over 221.5               board had 226.5            (5.0 off)
        Los Angeles Lakers -10.5 board had -12.5
        Miami Heat -12.5         board had -14.5

    Houston -7.5 is not a bet that existed anywhere.

    WHY RE-ANCHOR RATHER THAN WITHDRAW. Publishing the live line is strictly
    better than publishing a number nobody offers. Withdrawal is the
    stronger claim and would need its own shadow week
    (feedback_suppression_gate_needs_shadow), so it is not taken here.

    AND NOTHING DOWNSTREAM RE-JUDGES THE NEW BET -- DO NOT ASSUME IT DOES.
    The first draft of this docstring said the edge pass would re-check a
    re-anchored pick, because apply_pick_gates_post_pass runs
    model_edge.apply_to_pick after this chain. That is false for exactly the
    population this gate touches: model_edge.edge_pp() refuses anything that
    is not a moneyline, by design and for a good reason -- conviction is a
    probability of WINNING, and a spread needs a cover probability the
    pipeline does not compute. So a re-anchored spread or total is re-judged
    by nothing, and the cap below is the only restraint on it.

    Past LINE_REANCHOR_CAP_DRIFT the tier is therefore capped, because the
    conviction was scored against the old number. The cap only fires from
    PRIME/STRONG, where it crosses the 2u -> 1u stake boundary and so is a
    real reduction rather than a label (apply_ncaaf_prime_ml_cap measured a
    PRIME -> STRONG demotion as an exact no-op). A pick ALREADY at LEAN with
    a large drift is re-anchored and stamped but keeps its stake: demoting
    it would land on COVERAGE, which is outside the publishable set, and
    that is suppression wearing a tier label. Those rows are the open
    question this gate deliberately does not answer -- they need the shadow
    week, and `_line_reanchored.drift` is the column to measure them on.

    FAILS CLOSED. No market column, an unparseable one, or a pick with no
    line of its own leaves the pick untouched -- the chokepoint runs
    mid-build where these columns are not reliably populated, and that is
    the exact shape apply_unpriced_market_gate's `_any()` fails open on.
    """
    try:
        if not (pp and isinstance(pp, dict)):
            return pp
        own = pp.get('line')
        if own is None:
            return pp
        try:
            own = float(own)
        except (TypeError, ValueError):
            return pp
        mkt, col = _live_market_line(pp, ctx)
        if mkt is None:
            return pp
        drift = abs(abs(own) - mkt)
        if drift < LINE_REANCHOR_MIN_DRIFT:
            return pp
        is_total = str(pp.get('type') or '').lower() == 'total'
        # Preserve the pick's own sign; only the magnitude is re-anchored.
        new_line = mkt if (is_total or own >= 0) else -mkt
        before_line = own
        before_tier = str(pp.get('tier') or '').upper()
        pp['line'] = new_line

        # THE PROSE MOVES WITH THE LINE. A label or subtitle still naming the
        # old number is the same defect one layer up: the card rendered
        # "OKC -7.5" off the LABEL, not off this field.
        def _swap(s):
            if not isinstance(s, str):
                return s
            for a, b in ((f'{before_line:+g}', f'{new_line:+g}'),
                         (f'{before_line:g}', f'{new_line:g}')):
                if a in s:
                    return s.replace(a, b)
            return s

        pp['label'] = _swap(pp.get('label'))
        pp['sub'] = _swap(pp.get('sub'))
        pp['_line_reanchored'] = {
            'from': before_line, 'to': new_line,
            'drift': round(drift, 2), 'market_column': col,
            'sport': str(sport).upper(),
            'basis': 'the published line was not on the board; NBA measured '
                     '3 of 12 stored pick lines exact on 2026-11-18 against '
                     '94/94 NFL and 16/16 NCAAF',
        }
        _n = pp.get('audit_note') or ''
        pp['audit_note'] = ((_n + ' · ') if _n else '') + (
            f'line re-anchored {before_line:g} -> {new_line:g} '
            f'(market {mkt:g})')
        if drift > LINE_REANCHOR_CAP_DRIFT and before_tier in ('PRIME',
                                                               'STRONG'):
            pp['tier'] = LINE_REANCHOR_TIER_CAP
            pp['_line_reanchored']['tier_before'] = before_tier
            pp['_line_reanchored']['tier_after'] = LINE_REANCHOR_TIER_CAP
            _r = pp.get('edge_reason') or ''
            pp['edge_reason'] = ((_r + ' · ') if _r else '') + (
                f'line moved {drift:g} points after scoring '
                f'({before_line:g} -> {new_line:g}) — capped')
    except Exception:
        return pp
    return pp


def apply_stored_edge_cap(pp: dict | None) -> dict | None:
    """Cap a bettable tier whose OWN stored model edge is non-positive.

    ══ 2026-10-29 · THE EDGE CAP RAN IN ONE PATH, NOT AT THE CHOKEPOINT ══
    Andy, on tonight's CAR @ GB: "is data pointing the right way for each
    pick and the engine logically selected data driven pick?"

    Measured across the whole live NFL slate, counting only picks that carry
    a `_model_edge_pp`:

        positive edge  2
        NEGATIVE edge 17
        no edge stored 20

    Not an outlier — the rule. And the picks say it themselves in their own
    sub line, which is what renders under the badge:

        GB -4.5   "63% vs 71% implied - -8.0pp edge"   tier LEAN
        CHI ML    "59% vs 66% implied - -6.8pp edge"   tier COVERAGE
        KC -4.5   "64% vs 69% implied - -5.2pp edge"   tier LEAN
        PIT -4.5  "64% vs 69% implied - -4.6pp edge"   tier LEAN
        DET ML    "58% vs 63% implied - -5.0pp edge"   tier COVERAGE

    Several are LEAN, i.e. ACTIONABLE. A tier is a claim to have an edge over
    the market; publishing LEAN on a number our own model says is worse than
    the price is the claim inverted. It also explains the record: NFL curated
    spreads run 27.78% with ROI -32.25% (n=18).

    WHY IT WAS MISSED. cap_tier_for_edge already implements exactly this
    rule, and has since it was written — but the only call site is inside
    _apply_ml_lr_override_impl. A pick that never goes through the LR
    override never meets it, and one that is re-tiered afterwards keeps the
    higher tier. That is feedback_guard_belongs_at_the_chokepoint, the same
    shape as the juice trap and the unpriced-market gate, both of which have
    notes in this file about being moved AFTER the override for this reason.

    This runs LAST, just before the publish gate, so every pick reaches it
    however it was built — legacy compose, LR override, or heavy-ML reroute.

    It reads the edge ALREADY ON THE PICK rather than recomputing from a
    price: the figure is stored by whoever computed it, so this cannot
    disagree with the number the card prints. A pick with no stored edge is
    LEFT ALONE — an unknown edge is not evidence of a bad one, which is the
    same reasoning cap_tier_for_edge documents for a missing price.
    """
    if not isinstance(pp, dict):
        return pp
    # A HAND-SET PICK IS EXEMPT, and tonight is the reason. GB -3.5 was set
    # deliberately as a PUBLIC FADE — 66% of bets and 76% of the money on
    # Carolina, against the one rule in this system that has held up under
    # testing (+12.4%, n=107). Its model edge is -0.75pp BY DESIGN: the
    # thesis is that the model is not the evidence here, the money is. A
    # model-edge gate must not silently demote a decision taken on other
    # grounds, which is the same reasoning that keeps lr_v1 off a manual
    # pick (feedback_lock_must_see_a_manual_decision).
    if any(pp.get(k) for k in _MANUAL_MARKERS):
        return pp
    e = pp.get('_model_edge_pp')
    if not isinstance(e, (int, float)):
        return pp
    t = str(pp.get('tier') or '').upper()
    # ══ 2026-11-03 · A WHITELIST EXEMPTED THE TIER IT HAD NEVER HEARD OF ══
    # This read `if t not in ('PRIME','STRONG','LEAN'): return pp`, so any
    # tier word outside that set skipped the gate entirely. jerry_anchor_potd
    # ._conviction_tier returned 'solid' for conviction 60-69 and
    # lock_publish's DB trigger reverted primary_play.tier to it, so 'SOLID'
    # reached this gate and was waved through. Both rows that ever carried it
    # were POTDs with negative edge (-2.96pp and -6.33pp).
    #
    # Inverted to a NON-bettable list so the gate fails CLOSED: an
    # unrecognised tier is capped rather than exempted. Not knowing what a
    # tier means is not a reason to let it publish a negative edge.
    # feedback_guard_belongs_at_the_chokepoint.
    if t in ('', 'COVERAGE', 'PASS', 'SKIP', 'LIGHT'):
        return pp                # already unpublished
    try:
        from model_edge import NO_EDGE_PP, NO_EDGE_TIER_CAP
    except Exception:                                      # noqa: BLE001
        NO_EDGE_PP, NO_EDGE_TIER_CAP = 0.0, 'COVERAGE'
    if float(e) > NO_EDGE_PP:
        return pp
    out = dict(pp)
    out['tier'] = NO_EDGE_TIER_CAP
    _prev = out.get('_edge_cap') or {}
    out['_edge_cap'] = {'from': t, 'to': NO_EDGE_TIER_CAP,
                        'reason': f'stored edge {float(e):+.2f}pp is not '
                                  f'positive - capped at the chokepoint',
                        'prior': _prev or None}
    out['_stored_edge_cap_applied'] = True
    print(f"  [gate] {str(pp.get('label'))[:26]} edge {float(e):+.2f}pp "
          f"-> tier {t} capped to {NO_EDGE_TIER_CAP}")
    return out


def apply_measured_anchor_gate(pp: dict | None, ctx: dict,
                               sport: str = 'MLB') -> dict | None:
    """Withdraw a pick whose CELL is a measured anchor. See anchor_cells.py.

    == WHY (2026-12-07) ====================================================
    Andy: "We need to get rid of the anchors then if that whats wieghing us
    down." A cell losing a third of its stake absorbs every good week, so a
    hot run is arithmetically impossible while one is live.

    THE LIST IS NOT HERE. It is declared in anchor_cells.CUTS with the n,
    ROI, 2SE and both half-ROIs that earned each entry, produced by
    audit_anchor_cells.py. One place to declare a cut and one standard for
    it: n>=30 at the odds we actually got, |ROI| > 2SE, BOTH date-halves
    negative, the narrowest form of itself, and still holding on
    post-repair data.

    WHY HERE. Every sport's context builder calls apply_all_defensive_gates
    and apply_pick_gates_post_pass re-applies the same stack, so one gate in
    this order reaches both writers. A check inside each sport's resolver is
    how the heavy-ML juice cap came to be enforced in one writer and not the
    other, and this file already carries that scar in as many words.

    IT WITHDRAWS, IT NEVER FLIPS. tier -> COVERAGE, which is ledger-only and
    off every user surface; side, label, line and price are untouched. A
    negative cell means stop betting it, NOT take the other side
    (feedback_a_fade_needs_a_negative_correlation). It never promotes, so it
    can never be the reason a pick reaches a card.
    """
    if not isinstance(pp, dict):
        return pp
    try:
        from anchor_cells import is_anchor
    except Exception:                                      # noqa: BLE001
        # A missing module must not take down a context build, but a dark
        # gate must be visible on the row rather than inferred from its
        # absence (feedback_a_lens_can_be_dark_behind_a_404).
        pp['_anchor_gate_unavailable'] = True
        return pp
    try:
        market = str(pp.get('type') or '').lower().strip()
        # A total's direction lives in `type` for some writers ('over' /
        # 'under') and only in the LABEL for others, where type is the bare
        # word 'total'. Read both: a gate that resolves the direction on one
        # writer and not the other is a gate that half-fires.
        label = str(pp.get('label') or '').lower()
        direction = None
        if market in ('over', 'under'):
            direction, market = market, 'total'
        elif market == 'total':
            if 'over' in label:
                direction = 'over'
            elif 'under' in label:
                direction = 'under'
        hit, why = is_anchor(sport, market, direction)
        if not hit:
            return pp
        if str(pp.get('tier') or '').upper() == 'COVERAGE':
            return pp                 # already withdrawn, do not restamp
        pp['_anchor_cut'] = {'was': pp.get('tier'), 'reason': why,
                             'sport': str(sport).upper(), 'market': market,
                             'direction': direction}
        pp['tier'] = 'COVERAGE'
    except Exception as ex:                                # noqa: BLE001
        pp['_anchor_gate_error'] = f'{type(ex).__name__}: {str(ex)[:160]}'
    return pp


def apply_conviction_band_gate(pp: dict | None, ctx: dict,
                               sport: str = 'MLB',
                               surface: str = 'game_read') -> dict | None:
    """Withdraw a pick whose CONVICTION is outside the measured band.

    == WHY (2026-12-09) ====================================================
    Conviction is the engine's own confidence number. Measured on 14,210
    priced wagers at stored odds it carries information on exactly two
    surfaces, and the two have OPPOSITE shapes:

        game_read    1-59  -8.59%  n$=1,496  2SE 4.82  halves -4.34/-12.85
                     60-69 +0.01%
                     70-79 -8.42%  (does NOT clear 2SE 10.12 -- left alone)
                     80+  +18.06%  n$=91  edge-qualified, both halves +

        prop_jerry   1-59  -5.35%  and  80+ -8.37%  -- BOTH tails cut

    So this gate cuts only the BOTTOM on game_read. Its 80+ is the best
    cell on the surface and raising a floor there would have cut it.

    THE LIST IS NOT HERE. anchor_cells.CONVICTION_BANDS declares it with the
    n, ROI, 2SE and both half-ROIs, same five rules as the (sport, market)
    cuts beside it. The CARDS are deliberately absent from that map: on
    sharp_card, sweat_card and potd the 1-59 band is the BEST band
    (+9.02%, +5.26%, +8.82%) and a global floor at 60 would have cut the
    best bucket and kept the worst. That is rule 4, and the map's own
    self-test asserts the card exemption.

    IT WITHDRAWS, IT NEVER FLIPS. tier -> COVERAGE, which is ledger-only;
    side, label, line and price are untouched
    (feedback_a_fade_needs_a_negative_correlation).

    conviction 0 is a WITHDRAWAL, not a low score, and a NULL conviction is
    not a bad one -- conviction_verdict leaves both alone rather than
    withdrawing a pick for having no score
    (feedback_conviction_zero_is_a_withdrawal_not_a_low_score,
     feedback_a_null_never_reaches_a_gate).
    """
    if not isinstance(pp, dict):
        return pp
    try:
        from anchor_cells import conviction_verdict
    except Exception:                                      # noqa: BLE001
        pp['_conviction_band_gate_unavailable'] = True
        return pp
    try:
        if str(pp.get('tier') or '').upper() == 'COVERAGE':
            return pp                 # already withdrawn, do not restamp
        conv = pp.get('conviction')
        if conv is None:
            conv = pp.get('conviction_score')
        ok, why = conviction_verdict(surface, conv)
        if ok:
            return pp
        pp['_conviction_band_cut'] = {'was': pp.get('tier'),
                                      'conviction': conv,
                                      'surface': str(surface),
                                      'reason': why}
        pp['tier'] = 'COVERAGE'
        print(f"  [gate] {str(pp.get('label'))[:26]} conviction {conv} "
              f"outside {surface} band -> COVERAGE")
    except Exception as ex:                                # noqa: BLE001
        pp['_conviction_band_gate_error'] = f'{type(ex).__name__}: {str(ex)[:160]}'
    return pp



def apply_all_defensive_gates(pp: dict | None, ctx: dict, sport: str = 'MLB') -> dict | None:
    """Apply all defensive gates in the canonical order:
    OC flip → MC dissent → juice-trap → NCAAF large-spread → publish gate.

    Order matters:
      - OC-flip FIRST because it may change pp.side (downstream gates read pp.side)
      - MC-dissent SECOND to demote/block when MC disagrees
      - Juice-trap THIRD to demote on side-price traps (sport-specific
        thresholds — MLB -200, NCAAF/NFL -300, NCAAB/NBA -400)
      - NCAAF large-spread FOURTH — sport-scoped, catches "Stanford +24.5"
        pattern where scorer stacked weak signals on a fadeable dog
      - Publish gate LAST — reads final pp state after all demotes and
        hard-caps PRIMEs that don't earn PRIME rigor
    """
    pp = recover_pick_line(pp, ctx, sport)
    pp = apply_oc_flip_gate(pp, ctx)
    pp = apply_mc_dissent_gate(pp, ctx)
    pp = apply_juice_trap_gate(pp, ctx, sport=sport)
    # 2026-10-02: runs with the other demote gates, BEFORE the publish gate,
    # so a pick with no market for its own type cannot reach a published tier.
    pp = apply_unpriced_market_gate(pp, ctx, sport=sport)
    # 2026-12-02: runs beside the other withdrawal gates and BEFORE
    # the publish gate, so a long-dog ml cannot reach a published
    # tier. Measured ceiling; see the gate for the band table.
    pp = apply_ml_dog_price_ceiling_gate(pp, ctx, sport=sport)
    # 2026-12-04: the ceiling above stops at +150; INSIDE it the dog band
    # splits on CORROBORATION, not price -- one signal 21-35 for -20.66%
    # (n=56, z=-2.23) against positive on two or more, and the same
    # ordering holds in every favourite band. Runs here so a lone-signal
    # dog cannot reach a published tier. Favourites are untouched.
    pp = apply_ml_dog_corroboration_gate(pp, ctx, sport=sport)
    # 2026-12-07: withdraws a pick whose CELL is a measured anchor --
    # currently NHL totals on the OVER (-27.93% on n$=69 post-repair,
    # both halves negative) while the UNDER is left alone as noise.
    # Runs beside the other withdrawal gates and BEFORE the publish
    # gate, so an anchor cell cannot reach a published tier. Placed in
    # BOTH passes of this stack for the same reason the dog gates are:
    # apply_ml_lr_override builds a FRESH pick after the first pass.
    pp = apply_measured_anchor_gate(pp, ctx, sport=sport)
    # 2026-12-09: withdraws a pick whose CONVICTION is outside the band
    # measured for this surface. game_read cuts only 1-59 (-8.59% on
    # n$=1,496, both halves negative); its 80+ is +18.06% and is left
    # alone. The CARDS are exempt on purpose -- their 1-59 band is their
    # BEST band, so a global floor would have inverted. Same both-passes
    # placement as the anchor gate above, for the same reason.
    pp = apply_conviction_band_gate(pp, ctx, sport=sport,
                                    surface='game_read')
    # 2026-12-06: every opposite-side collision between the Fade and
    # a curated surface is on the SPREAD (11 of 11), and on spreads
    # the Fade is 12-22 points of ROI ahead while BOTH curated
    # surfaces are negative. Withdraws the curated spread so the user
    # holds one actionable side, not two that cancel. Totals and
    # moneylines untouched -- the Fade is worse there.
    pp = apply_fade_collision_gate(pp, ctx, sport=sport)
    if sport == 'NCAAF':
        pp = apply_ncaaf_large_spread_gate(pp, ctx)
        # 2026-09-30: measured dog/fav split on 256 graded sides — see the
        # gate's docstring. Runs after large-spread so both can demote.
        pp = apply_ncaaf_high_conviction_dog_cap(pp, ctx)
        # 2026-10-16: the dog cap above works on the DOG axis; the measured ML
        # tier inversion lives on the AWAY axis (PRIME is 12 of 13 away
        # FAVOURITES). See the gate's docstring.
        pp = apply_ncaaf_ml_away_prime_cap(pp, ctx)
    # 2026-09-03 LR ML OVERRIDE — supervised models replace legacy ML
    # picks per sport. Runs AFTER other gates so juice-trap/MC-dissent
    # output still gets a chance; LR fires as a final override for ML.
    # 2026-09-14: NHL + NBA added post-backfill (see project_v1_0_1 #12).
    if sport == 'NHL':
        # 2026-10-16: our WP ranks winners but our EDGE vs the market does not.
        # Require the pick to be backed by the part that works.
        pp = apply_nhl_ml_confidence_gate(pp, ctx)
    if sport in ('MLB', 'NFL', 'NCAAF', 'NHL', 'NBA'):
        pp = apply_ml_lr_override(pp, ctx, sport=sport)
    # 2026-10-02 · MUST SIT AFTER THE OVERRIDE, WHICH IS THE WHOLE POINT.
    # apply_juice_trap_gate above runs THIRD, but apply_ml_lr_override builds a
    # fresh ML pick here at SIXTH — so override moneylines were never price-
    # checked. 44 of 73 live NFL ML picks sat past -200, two of them PRIME.
    # Rerouting here catches both the legacy and the override paths, because
    # every ML pick that survives to this line passes through it.
    pp = apply_heavy_ml_spread_reroute(pp, ctx, sport=sport)
    # Also catches rows rerouted on an EARLIER run, which return early from
    # the reroute above and would otherwise keep a moneyline's cap forever.
    pp = drop_ml_edge_cap_on_spread(pp)
    # Re-run the juice trap on the post-override pick: a reroute may not have
    # been possible (no spread stored), and in that case the ML must still be
    # demoted rather than ship untouched at a trap price.
    pp = apply_juice_trap_gate(pp, ctx, sport=sport)
    # ══ 2026-10-18 · AFTER THE OVERRIDE AND THE REROUTE, DELIBERATELY ══
    # First attempt placed this with the other sport gates, BEFORE
    # apply_ml_lr_override — and the trace showed the override throwing the
    # demotion away: ('PRIME',79) -> cap -> ('LEAN',55) -> override ->
    # ('PRIME',74) as a fresh ML. Exactly the trap documented 15 lines above
    # for the juice gate. A spread pick can also ARRIVE here from
    # apply_heavy_ml_spread_reroute, which turns a trap-priced moneyline into a
    # spread; placed earlier, those rerouted spreads would never be capped.
    # Every spread that survives to this line has passed through it.
    # ══ 2026-10-18 · THE OVERRIDE'S OWN ML WAS NEVER PRICE-CHECKED EITHER ══
    # apply_unpriced_market_gate runs FOURTH, but apply_ml_lr_override builds a
    # FRESH ML pick later — so an override moneyline on a market with no price
    # on file reached PRIME unchecked. Traced live: an rl pick with no ML price
    # in ctx came out ('PRIME', 74, 'ml'), a 2-unit tier asserting an edge over
    # a line that does not exist. This is measured, not hypothetical: 16 of 27
    # graded NFL ML reads carry NO price, which is why that book's ROI cannot
    # be computed at all. The gate is idempotent, non-destructive and restores
    # itself when a price lands, so re-running it here is safe.
    pp = apply_unpriced_market_gate(pp, ctx, sport=sport)
    # 2026-12-02: runs beside the other withdrawal gates and BEFORE
    # the publish gate, so a long-dog ml cannot reach a published
    # tier. Measured ceiling; see the gate for the band table.
    pp = apply_ml_dog_price_ceiling_gate(pp, ctx, sport=sport)
    # 2026-12-04: the ceiling above stops at +150; INSIDE it the dog band
    # splits on CORROBORATION, not price -- one signal 21-35 for -20.66%
    # (n=56, z=-2.23) against positive on two or more, and the same
    # ordering holds in every favourite band. Runs here so a lone-signal
    # dog cannot reach a published tier. Favourites are untouched.
    pp = apply_ml_dog_corroboration_gate(pp, ctx, sport=sport)
    # 2026-12-07: withdraws a pick whose CELL is a measured anchor --
    # currently NHL totals on the OVER (-27.93% on n$=69 post-repair,
    # both halves negative) while the UNDER is left alone as noise.
    # Runs beside the other withdrawal gates and BEFORE the publish
    # gate, so an anchor cell cannot reach a published tier. Placed in
    # BOTH passes of this stack for the same reason the dog gates are:
    # apply_ml_lr_override builds a FRESH pick after the first pass.
    pp = apply_measured_anchor_gate(pp, ctx, sport=sport)
    # 2026-12-09: withdraws a pick whose CONVICTION is outside the band
    # measured for this surface. game_read cuts only 1-59 (-8.59% on
    # n$=1,496, both halves negative); its 80+ is +18.06% and is left
    # alone. The CARDS are exempt on purpose -- their 1-59 band is their
    # BEST band, so a global floor would have inverted. Same both-passes
    # placement as the anchor gate above, for the same reason.
    pp = apply_conviction_band_gate(pp, ctx, sport=sport,
                                    surface='game_read')
    # 2026-12-06: every opposite-side collision between the Fade and
    # a curated surface is on the SPREAD (11 of 11), and on spreads
    # the Fade is 12-22 points of ROI ahead while BOTH curated
    # surfaces are negative. Withdraws the curated spread so the user
    # holds one actionable side, not two that cancel. Totals and
    # moneylines untouched -- the Fade is worse there.
    pp = apply_fade_collision_gate(pp, ctx, sport=sport)
    if sport == 'NFL':
        pp = apply_nfl_big_favourite_spread_cap(pp, ctx)
    # 2026-12-19: the same cell on NBA, SUPPRESSED rather than capped.
    # NFL above demotes because its loss is spread across the whole
    # curated spread book; NBA's is concentrated -- 87.1% of a -28.52u
    # book sits in "favourite, 6+" alone, and the LEAGUE covers only
    # 42.31% there on n=208 games we did not pick. Placed beside the NFL
    # cap for the reason its comment gives: after apply_ml_lr_override and
    # apply_heavy_ml_spread_reroute, so a rerouted spread is caught too
    # and a fresh override pick cannot discard the verdict.
    if sport == 'NBA':
        pp = apply_nba_big_favourite_spread_suppression(pp, ctx)
    # 2026-09-03 MLB TOTAL LR OVERRIDE — supervised total model.
    # Test acc 59.8%, PRIME_OVER 69% n=71, PRIME_UNDER 62% n=111.
    if sport == 'MLB':
        pp = apply_mlb_total_lr_override(pp, ctx)
    # 2026-09-03 NCAAF TOTAL LR OVERRIDE — weak +3.5pp lift baseline
    # model. Runs in demote-only mode (STRONG cap) so it can't manufacture
    # a PRIME from a weak signal, but CAN kill obviously-wrong legacy
    # totals via the coin-flip path.
    if sport == 'NCAAF':
        pp = apply_ncaaf_total_lr_override(pp, ctx)
    # 2026-09-08 NFL TOTAL LR OVERRIDE — weak lift baseline model trained
    # on 6 seasons (2020-2025 nflverse). Shadow-only for now; downstream
    # Sharp Card LR-shadow-conflict gate uses `_lr_total_shadow` to drop
    # picks where LR disagrees w/ pipeline. See apply_nfl_total_lr_override
    # + project_lr_totals_investigation_908.
    if sport == 'NFL':
        pp = apply_nfl_total_lr_override(pp, ctx)

    # 2026-09-09: BACKFILL LR SHADOWS unconditionally. Root fix for the
    # "3/15 games missing LR shadow" bug — LR was only writing shadow
    # when it overrode a market. Games where LR *would* fire but wasn't
    # triggered (because the ensemble already picked the market LR
    # wanted, or because LR was on a different market than the pick)
    # ended up with no shadow at all → downstream gates (POTD LR check,
    # Sharp Card LR-conflict, watchdogs) silently no-op'd.
    #
    # 2026-09-10 UPGRADE — was `if pp.get('_lr_ml_shadow') is None`, which
    # only filled gaps and never refreshed. Audit found 3/5 MLB games
    # tonight had stale shadows (identical p_home=0.4076 fallback from
    # an earlier compute pass, before close_lines dropped). Fresh compute
    # gives distinct real values (0.5973, 0.9624, 0.1614, etc). Fix:
    # ALWAYS recompute at this stage — this runs after all override paths
    # + late-updated market data, so latest ctx should be the source of
    # truth for the shadow. Only skip when the model file itself is
    # missing or the compute raises. Cheap (single linear pass over
    # ~100 features), no reason to cache.
    if isinstance(pp, dict):
        try:
            if sport in ('MLB', 'NFL', 'NCAAF', 'NHL', 'NBA'):
                _map = {'MLB': _LR_MODEL_MLB_ML, 'NFL': _LR_MODEL_NFL_ML,
                        'NCAAF': _LR_MODEL_NCAAF_ML,
                        'NHL': _LR_MODEL_NHL_ML, 'NBA': _LR_MODEL_NBA_ML}
                _model = _map.get(sport)
                if _model is not None:
                    _pred = _lr_predict_ml(ctx, model=_model)
                    if _pred is not None:
                        pp['_lr_ml_shadow'] = _pred
        except Exception:
            pass
        try:
            if sport == 'MLB' and _LR_MODEL_MLB_TOTAL is not None:
                _pred = _lr_predict_total(ctx, model=_LR_MODEL_MLB_TOTAL)
                if _pred is not None:
                    pp['_lr_total_shadow'] = _pred
        except Exception:
            pass

    # ══ 2026-09-27 · RE-CHECK MC AFTER THE LR OVERRIDE ══
    #
    # apply_mc_dissent_gate runs near the top, but apply_ml_lr_override
    # REPLACES the pick further down — by design, "LR fires as a final
    # override for ML". So the pick that actually ships had never been
    # compared to the simulation, and nothing downstream did it either.
    #
    # NHL 2026-09-30 is the demonstration: Toronto shipped at conviction 68
    # and Winnipeg at 75, both from lr_v1, while MC had them at 49.1% and
    # 49.7%. Two models 25 points apart, no reconciliation, and the card
    # showed both numbers side by side.
    #
    # Running the same gate a second time is deliberately cheap: it is
    # idempotent (a pick already demoted fails the tier check and returns
    # untouched) and it means whatever engine wins the override still has
    # to survive the sim. This is the "engine output soundness" check —
    # the final pick, not an intermediate one, is what gets tested.
    pp = apply_mc_dissent_gate(pp, ctx)

    # ══ 2026-09-30 · NCAAF PRIME MONEYLINE CAP ══
    # Placed HERE, not with the other NCAAF gates above, for the same reason the
    # MC re-check is here: apply_ml_lr_override replaces the pick further down
    # the chain and can hand back a fresh PRIME ML, which would silently undo a
    # cap applied earlier. NCAAF PRIME ML is 2-10 at ROI -72.6% and carries the
    # sport's entire loss — see the gate's docstring for the 248-game breakdown.
    # Caps to LEAN, not STRONG: PRIME and STRONG share the 2u stake, so a
    # PRIME->STRONG demotion measured as an exact no-op (-3.76u either way) and
    # only served to drag STRONG from +8.2% to -2.6% ROI.
    if sport == 'NCAAF':
        pp = apply_ncaaf_prime_ml_cap(pp, ctx)

    # ══ 2026-09-30 · NCAAF TOTALS UNPUBLISHED ══
    # 12-27 (30.8%, n=39, z=-2.40, -16.09u) and losing on BOTH sides, while
    # projected_total's MAE (12.81) is WORSE than the closing line's (11.82).
    # No tier concentration to cap — it loses at every tier — and no gate has
    # stood in front of these since apply_ncaaf_total_lr_override went
    # shadow-only on 09-15. Routes to PASS, the only tier truly outside the
    # record. See the gate's docstring.
    if sport == 'NCAAF':
        pp = apply_ncaaf_total_suppression(pp, ctx)

    # 2026-09-03 BADGE-CONFLICT GATES (badge audit fixes #1 + #2):
    # Silent contradictions between chips on the same game card.
    # These gates catch pipeline-side contradictions BEFORE they render.
    pp = apply_vault_fade_dissent_gate(pp, ctx)
    pp = apply_trap_game_gate(pp, ctx, sport=sport)
    # ══ 2026-11-18 · THE LINE MUST BE ON THE BOARD ══
    # Andy: "OKC went out at -7.5 and -6.5 on the same bet." The POTD
    # published -7.5 two and a half hours after it last posted anywhere.
    # Runs LAST among the mutating gates so it re-anchors whatever pick
    # actually survived — including one apply_ml_lr_override replaced,
    # which is the hole apply_heavy_ml_spread_reroute had to be moved
    # down the chain to escape.
    pp = apply_stale_line_gate(pp, ctx, sport=sport)
    pp = apply_stored_edge_cap(pp)
    pp = apply_publish_gate(pp, ctx)
    return pp


def apply_vault_fade_dissent_gate(pp, ctx):
    """Badge-audit fix #1 (2026-09-03): when a Vault matched-pattern is
    FADE on the same side as primary_play, the LIST renders both
    'PRIME · Team ML' AND '⚠️ FADE-HOME' side-by-side. Direct
    contradiction. Fix: demote pp tier to COVERAGE (LOW CONVICTION chip
    + still visible in game detail) when Vault says fade our own side.

    Vault matched_patterns are attached by attach_vault_matches.py to
    ctx.matched_patterns[]. Each item has direction (BACK|FADE) + side."""
    try:
        if not (pp and isinstance(pp, dict)): return pp
        if pp.get('tier') not in ('PRIME', 'STRONG'): return pp
        mp = ctx.get('matched_patterns') or []
        if not isinstance(mp, list) or not mp: return pp
        top = mp[0] if isinstance(mp[0], dict) else {}
        direction = str(top.get('direction') or '').upper()
        vault_side = str(top.get('side') or '').upper()
        pp_side = str(pp.get('side') or '').upper()
        # Only demote when Vault FADES the side pp is backing
        if direction == 'FADE' and pp_side and vault_side and \
                (pp_side == vault_side or pp_side in vault_side or vault_side in pp_side):
            pp['_pre_vault_tier'] = pp.get('tier')
            pp['tier'] = 'COVERAGE'
            pp['_vault_dissent'] = {
                'pattern_key': top.get('key') or top.get('pattern_key'),
                'reason': f'Vault pattern FADES same side as pick ({vault_side}) — demoted',
            }
            pp['audit_note'] = 'Vault FADE dissent on same side — coverage'
    except Exception:
        pass
    return pp


def apply_trap_game_gate(pp, ctx, sport='NCAAF'):
    """Badge-audit fix #2 (2026-09-03): NCAAF trap-game rule (top-10
    favorite laying ≥17 vs unranked) fires as a fade-the-fav badge on
    the LIST. But if pp.tier is PRIME/STRONG on the favorite, LIST
    renders 'PRIME · Alabama -18.5' next to '⚠️ TRAP GAME' — direct
    contradiction (one says back, one says fade). Fix: when trap gate
    fires on our pp side, demote to COVERAGE."""
    if sport != 'NCAAF': return pp
    try:
        if not (pp and isinstance(pp, dict)): return pp
        if pp.get('tier') not in ('PRIME', 'STRONG'): return pp
        home_rank = ctx.get('home_ap_rank')
        away_rank = ctx.get('away_ap_rank')
        spread = ctx.get('close_spread')
        # Home is top-10 favorite (spread <= -17) with unranked away
        try: spread = float(spread) if spread is not None else None
        except (TypeError, ValueError): spread = None
        try: hr = int(home_rank) if home_rank is not None else None
        except (TypeError, ValueError): hr = None
        try: ar = int(away_rank) if away_rank is not None else None
        except (TypeError, ValueError): ar = None
        home_is_trap = (hr is not None and hr <= 10 and (ar is None or ar > 25)
                        and spread is not None and spread <= -17)
        # Away is top-10 favorite laying 17+ (positive close_spread from home perspective)
        away_is_trap = (ar is not None and ar <= 10 and (hr is None or hr > 25)
                        and spread is not None and spread >= 17)
        pp_side = str(pp.get('side') or '').upper()
        pp_type = str(pp.get('type') or '').lower()
        # Only demote when pp backs the trap-favorite side
        if home_is_trap and pp_side == 'HOME' and pp_type in ('ml', 'rl'):
            pp['_pre_trap_tier'] = pp.get('tier')
            pp['tier'] = 'COVERAGE'
            pp['_trap_dissent'] = f'NCAAF top-10 home fav laying {abs(spread):.1f} vs unranked — trap fade'
            pp['audit_note'] = 'NCAAF TRAP GAME on home fav — coverage'
        elif away_is_trap and pp_side == 'AWAY' and pp_type in ('ml', 'rl'):
            pp['_pre_trap_tier'] = pp.get('tier')
            pp['tier'] = 'COVERAGE'
            pp['_trap_dissent'] = f'NCAAF top-10 away fav laying {spread:.1f} vs unranked — trap fade'
            pp['audit_note'] = 'NCAAF TRAP GAME on away fav — coverage'
    except Exception:
        pass
    return pp


def apply_ncaaf_total_lr_override(pp, ctx):
    """NCAAF total LR — SHADOW-ONLY mode (2026-09-15).

    Prior code demoted pipeline total picks to COVERAGE whenever LR said
    'coin flip'. But per project_ncaaf_lr_total_dead_914 (verified on
    82/82 NCAAF Wk3 slate): the model is inert — trained on 6 market-line
    features only, no team EPA / pace / weather / SP+. p_over ranges
    only [0.4578, 0.5500] across the entire slate. Test lift is 1.47pp
    over baseline 50.30% (test 51.77%).

    Effect of prior behavior: EVERY NCAAF total pick that flowed through
    this gate got demoted to COVERAGE because LR always said 'NONE side'.
    Pipeline totals were being silently killed by a useless model.

    Fix: skip the demote entirely. Keep the shadow write for observability
    (still populates primary_play._lr_total_shadow so downstream Sharp Card
    LR-shadow-conflict gate can read it — same as NFL total mode). Once
    the v1.1 retrain adds real team features, the shadow will start
    carrying signal and we can reinstate the demote.
    """
    if _LR_MODEL_NCAAF_TOTAL is None: return pp
    try:
        pred = _lr_predict_total(ctx, model=_LR_MODEL_NCAAF_TOTAL)
        if pred is None: return pp
        old_pp = pp if isinstance(pp, dict) else {}
        # Shadow-only: write the prediction, never mutate tier
        old_pp['_lr_total_shadow'] = pred
        return old_pp
    except Exception:
        return pp


def apply_nfl_total_lr_override(pp, ctx):
    """NFL total LR override — SHADOW-ONLY mode.

    Trained 2026-09-08 on nflverse 2020-2025 backfill (1,693 games).
    Test acc ~50% vs 49% baseline — model too weak to promote picks,
    same territory as NCAAF total. Wired as shadow-only so the signal
    still flows to Sharp Card LR-shadow-conflict gate (see
    _lr_shadow_conflict in generate_sharp_card.py).

    Legit protective use: when pipeline picks NFL total X and LR shadow
    says STRONG Y (opposite), Sharp Card drops the pick. Doesn't
    generate its own picks from this weak model.
    """
    if _LR_MODEL_NFL_TOTAL is None: return pp
    try:
        pred = _lr_predict_total(ctx, model=_LR_MODEL_NFL_TOTAL)
        if pred is None: return pp
        old_pp = pp if isinstance(pp, dict) else {}
        was_total = str(old_pp.get('type','')).lower() == 'total'
        if pred['suggested_side'] == 'NONE':
            if was_total:
                # Coin-flip zone + pipeline picked total → demote to
                # coverage. Same rule as NCAAF.
                old_pp['_lr_total_shadow'] = pred
                old_pp['_pre_lr_tier']  = old_pp.get('tier')
                old_pp['tier']  = 'COVERAGE'
                old_pp['audit_note'] = f'NFL total LR coin flip (p_over={pred["p_over"]:.2f}) — legacy demoted'
                return old_pp
            old_pp['_lr_total_shadow'] = pred
            return old_pp
        # LR has a lean — shadow-only until model gets stronger
        old_pp['_lr_total_shadow'] = pred
        return old_pp
    except Exception:
        return pp


def _lr_predict_total(ctx: dict, model=None) -> dict | None:
    """Returns {p_over, suggested_side, suggested_tier}. Defaults to MLB model —
    pass model=<sport-specific> for others (e.g. _LR_MODEL_NCAAF_TOTAL)."""
    m = model if model is not None else _LR_MODEL_MLB_TOTAL
    if m is None: return None
    try:
        z = m['intercept']
        n_imputed = 0
        for i, f in enumerate(m['features']):
            v = ctx.get(f)
            try: v = float(v) if v is not None else None
            except (TypeError, ValueError): v = None
            if v is None:
                v = m['imputer_medians'][i]
                n_imputed += 1
            scale = m['scaler_scale'][i]
            scaled = (v - m['scaler_mean'][i]) / scale if scale != 0 else 0
            z += m['coefficients'][i] * scaled
        if z >= 0: p = 1.0 / (1.0 + _math.exp(-z))
        else: ez = _math.exp(z); p = ez / (1.0 + ez)
        # Blind model -> no opinion. Without this the constant 0.4718
        # lands in the coin-flip band and KILLS the ensemble's pick.
        if _is_blind(p, n_imputed, m):
            return None
        if p >= 0.65:   tier, side = 'PRIME',  'OVER'
        elif p >= 0.55: tier, side = 'STRONG', 'OVER'
        elif p >= 0.45: tier, side = None,     'NONE'
        elif p >= 0.35: tier, side = 'STRONG', 'UNDER'
        else:           tier, side = 'PRIME',  'UNDER'
        return {'p_over': round(p, 4), 'suggested_side': side, 'suggested_tier': tier}
    except Exception:
        return None


def apply_mlb_total_lr_override(pp, ctx):
    """MLB total LR override. Same pattern as ML: if LR confident,
    replace with LR tier/side. If LR coin flip, demote legacy total to
    COVERAGE. If legacy is ML/RL not total, only override if LR is PRIME."""
    if _LR_MODEL_MLB_TOTAL is None: return pp
    try:
        pred = _lr_predict_total(ctx)
        if pred is None: return pp
        old_pp = pp if isinstance(pp, dict) else {}
        was_total = str(old_pp.get('type','')).lower() == 'total'
        if pred['suggested_side'] == 'NONE':
            if was_total:
                old_pp['_lr_total_shadow'] = pred
                old_pp['_pre_lr_tier'] = old_pp.get('tier')
                old_pp['tier'] = 'COVERAGE'
                old_pp['audit_note'] = f'MLB total LR sees coin flip (p_over={pred["p_over"]:.2f}) — legacy demoted'
                return old_pp
            return pp
        if not was_total and old_pp:
            # Existing pp is ML/RL — only override if LR total is PRIME
            if pred['suggested_tier'] != 'PRIME':
                old_pp['_lr_total_shadow'] = pred
                return old_pp
        # Build new pp
        close_total = ctx.get('close_total')
        label = f'{pred["suggested_side"].title()} {close_total}' if close_total else pred['suggested_side'].title()
        p = pred['p_over']
        conviction = int(round((p if pred['suggested_side'] == 'OVER' else (1 - p)) * 100))
        new_pp = {
            'type': 'total',
            'tier': pred['suggested_tier'],
            'side': pred['suggested_side'],
            'label': label,
            'sub': f'Supervised total model backs {pred["suggested_side"].title()} · {conviction}% confidence',
            'conviction': conviction,
            'line': close_total,
            '_engine': 'lr_v1',
            # 2026-09-09: standardized shadow field (parity w/ ML LR override).
            # Was `_lr_p_over` raw only. Downstream reads `_lr_total_shadow`
            # dict elsewhere — the PRIME override path was writing a different
            # field so POTD gate / Sharp Card LR check silently missed it.
            '_lr_total_shadow': pred,
            '_lr_p_over': p,  # deprecated raw — remove after 30d verify
            '_lr_model_version': _LR_MODEL_MLB_TOTAL.get('version', ''),
            '_pre_lr': {
                'tier': old_pp.get('tier'), 'side': old_pp.get('side'),
                'type': old_pp.get('type'), 'engine': old_pp.get('_engine'),
                'conviction': old_pp.get('conviction'),
            } if old_pp else None,
            'audit_note': f'LR TOTAL override · p_over={p:.2f} · was {(old_pp.get("tier") or "none")}/{(old_pp.get("type") or "none")}',
        }
        # 2026-09-09: preserve _lr_ml_shadow if ML override left it on old_pp.
        # ML LR override runs FIRST in apply_all_defensive_gates; if it wrote
        # `_lr_ml_shadow` (non-PRIME path), then TOTAL LR override built a
        # fresh new_pp here and DROPPED that field. Downstream code that
        # reads ML LR (POTD ML picks) then finds nothing. Copy it forward.
        if isinstance(old_pp, dict) and old_pp.get('_lr_ml_shadow') is not None:
            new_pp['_lr_ml_shadow'] = old_pp['_lr_ml_shadow']
        if isinstance(old_pp, dict) and old_pp.get('_lr_p_home_win') is not None:
            new_pp['_lr_p_home_win'] = old_pp['_lr_p_home_win']  # legacy raw
        # 2026-10-27: and the ensemble audit trail -- see
        # _carry_ensemble_audit.
        new_pp = _carry_ensemble_audit(new_pp, old_pp)
        # 2026-09-20: a discipline cap outranks an LR promotion.
        return respect_discipline_cap(new_pp, old_pp)
    except Exception:
        return pp


# Backwards-compat alias — existing MLB callers still work
def apply_mlb_ml_lr_override(pp, ctx):
    return apply_ml_lr_override(pp, ctx, sport='MLB')


def _stale_line_self_test() -> int:
    """Pin the line re-anchor. No pytest in this repo, so this is the test.

    Wired into CI ahead of the builders so a regression fails the step
    instead of shipping another -7.5 nobody can bet.
    """
    def pick(**kw):
        d = {'type': 'rl', 'side': 'HOME', 'tier': 'STRONG',
             'conviction': 65, 'line': -7.5,
             'label': 'Oklahoma City Thunder -7.5', 'sub': 'OKC -7.5 is the play'}
        d.update(kw)
        return d

    cases = []

    # 1. The row Andy caught, end to end.
    p = apply_stale_line_gate(pick(), {'close_spread': -6.5}, sport='NBA')
    cases.append(('the OKC row: -7.5 re-anchored to the live -6.5',
                  p['line'] == -6.5
                  and p['label'] == 'Oklahoma City Thunder -6.5'
                  and p['sub'] == 'OKC -6.5 is the play'
                  and p['_line_reanchored']['drift'] == 1.0
                  # 1.0 drift is under the cap, so STRONG survives
                  and p['tier'] == 'STRONG', p))

    # 2. An AWAY pick against a HOME-relative column. This is the case the
    #    magnitude rule exists for: close_spread +14.5 means the HOME side is
    #    getting 14.5, so our AWAY favourite is laying 14.5, and a naive
    #    signed comparison would have read the drift as 22.
    p = apply_stale_line_gate(
        pick(side='AWAY', line=-7.5, label='Houston Rockets -7.5',
             sub='Houston Rockets -7.5: model projects an edge'),
        {'close_spread': 14.5}, sport='NBA')
    cases.append(('Houston -7.5 vs a board at 14.5: away pick, home-relative '
                  'column, 7.0 drift, capped',
                  p['line'] == -14.5
                  and p['label'] == 'Houston Rockets -14.5'
                  and p['tier'] == 'LEAN'
                  and p['_line_reanchored']['tier_before'] == 'STRONG', p))

    # 3. A DOG keeps its plus sign.
    p = apply_stale_line_gate(
        pick(side='AWAY', line=2.5, label='Chicago Bulls +2.5',
             sub='Chicago Bulls +2.5'),
        {'close_spread': -1.5}, sport='NBA')
    cases.append(('a dog re-anchors to +1.5 and keeps its sign',
                  p['line'] == 1.5 and p['label'] == 'Chicago Bulls +1.5', p))

    # 4. Totals compare directly and never take a sign.
    p = apply_stale_line_gate(
        pick(type='total', side='OVER', line=221.5, label='Over 221.5',
             sub='Over 221.5 is the play'),
        {'close_total': 226.5}, sport='NBA')
    cases.append(('Over 221.5 re-anchors to 226.5 and is capped at 5.0 drift',
                  p['line'] == 226.5 and p['label'] == 'Over 226.5'
                  and p['tier'] == 'LEAN', p))

    # 5. An exact line is left completely alone, stamp included.
    p = apply_stale_line_gate(
        pick(line=-4.5, label='Toronto Raptors -4.5'),
        {'close_spread': -4.5}, sport='NBA')
    cases.append(('an exact line is untouched and carries no stamp',
                  p['line'] == -4.5 and '_line_reanchored' not in p, p))

    # 6. Below the half-point floor nothing moves. 0.4 is not a real move.
    p = apply_stale_line_gate(
        pick(line=-6.9), {'close_spread': -6.5}, sport='NBA')
    cases.append(('a 0.4 gap is under the floor and does not re-anchor',
                  p['line'] == -6.9 and '_line_reanchored' not in p, p))

    # 7. FAILS CLOSED with no market column -- the mid-build case.
    p = apply_stale_line_gate(pick(), {}, sport='NBA')
    cases.append(('no market column: pick untouched (the mid-build shape)',
                  p['line'] == -7.5 and '_line_reanchored' not in p, p))

    # 8. A moneyline has no line of its own and must not be touched.
    p = apply_stale_line_gate(
        pick(type='ml', line=None, label='Atlanta Hawks ML'),
        {'close_spread': -6.5}, sport='NBA')
    cases.append(('a moneyline carries no line, so nothing to re-anchor',
                  p['line'] is None and p['label'] == 'Atlanta Hawks ML', p))

    # 9. An unparseable market column must not delete the pick's line.
    p = apply_stale_line_gate(pick(), {'close_spread': 'n/a'}, sport='NBA')
    cases.append(('a junk market column leaves the line alone',
                  p['line'] == -7.5 and '_line_reanchored' not in p, p))

    # 10. A big move on a tier BELOW the cap must not be promoted to LEAN.
    #     LEAN -> LEAN is fine; COVERAGE must stay COVERAGE.
    p = apply_stale_line_gate(
        pick(tier='COVERAGE', line=-7.5), {'close_spread': -14.5},
        sport='NBA')
    cases.append(('a 7-point move does not PROMOTE a COVERAGE pick to LEAN',
                  p['tier'] == 'COVERAGE', p))

    bad = 0
    for name, ok, got in cases:
        print(f'  [{"PASS" if ok else "FAIL"}] {name}')
        if not ok:
            bad += 1
            print(f'         got {got}')
    print(f'  {len(cases) - bad}/{len(cases)} passed')
    return 1 if bad else 0


def _reroute_prose_self_test() -> int:
    """Pin the ML-implied prose drop on a rerouted spread.

    The 2026-11-18 Sharp stated "65% vs 73% implied -- the market is shorter
    than we are" as the reason for its 1.8u top play, on a pick that was the
    spread. 73% was the moneyline's implied probability.
    """
    def ml(sub):
        return {'type': 'ml', 'side': 'HOME', 'tier': 'STRONG',
                'conviction': 65, 'line': None,
                'label': 'Oklahoma City Thunder ML', 'sub': sub}

    ctx = {'close_home_ml': -250, 'close_away_ml': 210, 'close_spread': -6.5,
           'home_team': 'Oklahoma City Thunder', 'away_team': 'Atlanta Hawks'}
    cases = []

    out = apply_heavy_ml_spread_reroute(
        ml('Model win probability on Thunder · 65% vs 73% implied '
           '— the market is shorter than we are'), dict(ctx), sport='NBA')
    cases.append((
        'the Sharp 1.8u row: the ML-implied comparison is dropped, the '
        'model number kept, and the spread claims no edge',
        out.get('type') == 'rl'
        and '% implied' not in str(out.get('sub'))
        and 'shorter than we are' not in str(out.get('sub'))
        and '65%' in str(out.get('sub'))
        and '_ml_implied_prose_dropped' in out, out.get('sub')))

    # NARROWNESS. A sub with no implied comparison must survive untouched --
    # the same trap _stale_ml_sub documents, where a broad rewrite would have
    # deleted a user-facing gate disclosure.
    keep = ('⚠ Downgraded to LEAN: MC sim at 42%')
    out = apply_heavy_ml_spread_reroute(ml(keep), dict(ctx), sport='NBA')
    cases.append(('a gate disclosure with no implied comparison is untouched',
                  out.get('sub') == keep
                  and '_ml_implied_prose_dropped' not in out, out.get('sub')))

    # The ensemble's own "{label}: reason" shape keeps its existing repair and
    # must not also be eaten by the new branch.
    out = apply_heavy_ml_spread_reroute(
        ml('Oklahoma City Thunder ML: Model projects a 5.4-point edge'),
        dict(ctx), sport='NBA')
    cases.append(('the "{label}: reason" shape still re-labels to the spread',
                  str(out.get('sub')).startswith('Oklahoma City Thunder -6.5:')
                  and '_ml_implied_prose_dropped' not in out, out.get('sub')))

    bad = 0
    for name, ok, got in cases:
        print(f'  [{"PASS" if ok else "FAIL"}] {name}')
        if not ok:
            bad += 1
            print(f'         got {got!r}')
    print(f'  {len(cases) - bad}/{len(cases)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    import sys
    if '--self-test' in sys.argv:
        _rc = _stale_line_self_test()
        _rc |= _reroute_prose_self_test()
        raise SystemExit(_rc)
    print(__doc__ or 'defensive_gates: import me, or pass --self-test')
