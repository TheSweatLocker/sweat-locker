"""UFC EV compute — reads model prob + market odds, computes EV per side,
sets ev_tier + ev_recommended_side on ufc_picks.

EV formula (per $100 wagered):
    EV(side) = p_win × (decimal_odds - 1) × 100 − (1 - p_win) × 100

Tier gate:
    PRIME:  EV ≥ +8  AND conviction_winner ≥ 30
    STRONG: EV +4 to +7.99
    LEAN:   EV +2 to +3.99
    SKIP:   EV < +2 OR no odds OR conviction < 25

Recommended side = whichever side has higher +EV (or NONE if both negative).

USAGE:
  python ufc_compute_ev.py --event-date 2026-08-01
  python ufc_compute_ev.py --dry-run
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
SB_KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': SB_KEY, 'Authorization': f'Bearer {SB_KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}


# ══ 2026-12-12 · SHRINK TO MARKET: THE MODEL EARNS 20% OF A VOTE ══
# Andy asked for a recalibration. The one that was already built --
# ufc_calibration_fit.py, isotonic on p_winner_a -- CANNOT work, and the
# reason is worth keeping: re-fit on all 179 graded fights it collapses to
# a constant 50.4% across every band, because actual A-win rate FALLS as
# the model's p_winner_a rises (75-85% band -> 40.0% actual, n=10;
# 45-55% -> 52.0%, n=50). Isotonic is monotone-increasing, so against
# decreasing data it returns the mean. ufc_predict's degeneracy guard then
# correctly refuses it -- which is why calibration has been OFF since
# 09-25 and the v1 pkl (n=53) was never live.
#
# There is nothing to calibrate because there is almost nothing to
# calibrate FROM. Measured on 174 deduplicated graded fights:
#
#   AUC(p_winner_a -> A won)      0.580   95% CI [0.492, 0.664]  <- spans 0.50
#   AUC(market devigged -> A won) 0.698
#   mean p_winner_a 0.447 vs actual A rate 0.454  <- aggregate cal is FINE
#
# So the model is not biased, it is barely informative, and the market
# out-ranks it. The "-14.6pp overconfidence" visible on the PICKED side
# (mean p 0.612, actual hit 0.466) is a selection effect of always taking
# the side above 0.50 with weak discrimination -- not a calibration bug.
#
# What does help is shrinking toward the price. On the 138 fights with a
# two-sided price, log loss by blend weight w in p = w*model + (1-w)*market:
#
#   w=1.0 (model alone)   0.6756
#   w=0.2 (this setting)  0.6148   <- minimum, in-sample and by 5-fold CV
#   w=0.0 (market alone)  0.6171
#
# Note honestly: the gain over using the price alone is 0.0023 nats. The
# model adds almost nothing. w=0.2 is the measured optimum, NOT evidence
# that the model is good -- and raising it is unsupported by this data.
# n=138 is thin; re-fit via the block above as fights grade.
#
# p_winner_a is left RAW in the table -- it is the model's own output, and
# overwriting it would destroy the series this fit depends on. Only the EV
# columns see the shrunk value.
MODEL_WEIGHT = 0.2


def market_prob_a(odds_a: float | None, odds_b: float | None) -> float | None:
    """Devigged market probability of side A from the two decimal prices."""
    try:
        ia, ib = 1.0 / float(odds_a), 1.0 / float(odds_b)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    tot = ia + ib
    return (ia / tot) if tot > 0 else None


def shrink_to_market(p_model: float | None, odds_a: float | None,
                     odds_b: float | None, w: float = MODEL_WEIGHT):
    """Blend the model's p(A) toward the devigged market p(A).

    Falls through unchanged when either price is missing -- a one-sided
    board is not evidence that the model is right, but there is nothing
    to shrink toward, so the caller still gets the raw number rather than
    a silent None.
    """
    m = market_prob_a(odds_a, odds_b)
    if p_model is None or m is None:
        return p_model
    return w * float(p_model) + (1.0 - w) * m


def compute_ev(p_win: float, decimal_odds: float) -> float:
    """EV per $100 bet on this side."""
    if p_win is None or decimal_odds is None:
        return None
    return round(p_win * (decimal_odds - 1) * 100 - (1 - p_win) * 100, 2)


# 2026-12-12 · THE PRICE GATE WAS POINTED AT THE WRONG BAND.
#
# Andy: "Try harder on the recal, don't tell it's working when it doesn't
# change and it's jacked up." He was right twice. The w=0.2 shrink to
# market changed the EV numbers and changed NOT ONE TIER, and it left the
# 8/4/2 thresholds on a scale ~17x smaller than the one they were set for.
#
# Why nothing moved: the EV thresholds were never the gate. On 138
# deduplicated graded fights with two-sided median prices, RAW EV had a
# median of 23.65 and 70.7% of fights cleared the PRIME threshold of 8.
# The gates below were doing all the filtering, and both were wrong:
#
#   the dog-trap gate (odds >= 2.5 -> SKIP), declared on n=4:
#     what it ADMITTED   39-38  ROI -23.08%  t=-2.54  P(ROI<=0)=0.998  n=77
#     what it REFUSED    23-38  ROI +33.98%  t=+1.39  P(ROI<=0)=0.079  n=61
#   the conviction gate (conviction < 25 -> SKIP):
#     admitted +0.26% (n=70) / refused +4.07% (n=68) — non-discriminating.
#
# The whole shipped chain selected 13 of 138 and lost on them:
#   PRIME -100% (n=3) · STRONG -44.33% (n=6) · LEAN +20% (n=4) · SKIP +6.25% (n=125)
# Anti-ordered, and the played cohort was -41.86% t=-1.93 P(ROI<=0)=0.977.
#
# What actually discriminates is the PRICE BAND, and it replicates. Split
# the 138 at the median event date:
#
#   odds band   first half of dates          second half of dates
#   1.0-1.5     +22.56% t=+6.23 (n=8)        +2.31% t=+0.17 (n=18)
#   1.5-2.0     +10.63% t=+0.32 (n=8)       -21.26% t=-1.01 (n=17)
#   2.0-2.5     -62.08% t=-2.43 (n=12)      -69.86% t=-3.41 (n=14)   <-- dead
#   2.5-3.5     +31.39% t=+0.88 (n=18)      +29.77% t=+0.80 (n=15)
#
# 2.0-2.5 is the ONLY band negative in both halves, and significantly so
# in both. The old gate's cut at 2.5 sat on the top edge of that hole: it
# admitted the hole and refused the band above it. So the fix is not to
# invert the gate (that chases +33.98% at t=+1.39, which is not
# significant) — it is to skip the band that is measurably dead.
#
# Replacing the gate with a 2.0-2.5 dead band, admitting at EV >= 2:
#   all          23-31  ROI +37.86%  t=+1.47  P(ROI<=0)=0.061  n=54
#   first half   15-26  ROI +32.45%  t=+1.03                   n=41
#   second half   8-5   ROI +54.92%  t=+1.36                   n=13
# Insensitive to where the edges go, so it is not fitted to them:
#   1.9-2.6 +38.36% · 2.0-2.5 +37.86% · 2.0-2.6 +35.75%
#   1.8-2.5 +40.46% · 2.1-2.4 +32.94%
#
# NO TIER ORDERING IS SHIPPED, because there is no ranking signal to
# order on. Within the admitted cohort, the BOTTOM half by shrunk EV beat
# the top half (+48.37% t=+1.53 n=31 vs +19.10% t=+0.51 n=30), and
# conviction does not rank either (+30.10% top vs +37.73% bottom). The
# winner model's AUC is 0.580 with a bootstrap CI spanning 0.50 against
# the market's 0.698. So every admitted play returns LEAN, which
# generate_sharp_card sizes at a flat 1.0u (_TIER_UNIT_BAND) with no
# conviction scaling. PRIME and STRONG are deliberately UNREACHABLE here
# until something demonstrates it can rank fights.
#
# Nothing below reaches significance either: the best config is t=+1.47
# at n=54. This is not a proven edge. It removes gates that are proven
# bad (P(ROI<=0) of 0.977 and 0.998) and declines to claim more.
# 2026-12-12, later · BAND WIDENED TO 2.6 ON EDGE-PROXIMITY, NOT ON DATA.
#
# Shipped at 2.0-2.5 first. Andy, on being shown that two of the five
# plays for 12-12 (Hooper 2.525, Pereira 2.52) cleared the ceiling by
# 0.03: "widen the band to 2.6".
#
# Be clear about what that is and is not. The 2.5-2.6 sliver it adds
# holds exactly ONE fight in the whole 138-row history, and that fight
# was a winner — which is the entire reason measured ROI drops:
#   2.0-2.5   23-31  +37.86%  t=+1.47  P(ROI<=0)=0.061  n=54  (+20.45u)
#   2.0-2.6   22-31  +35.75%  t=+1.37  P(ROI<=0)=0.080  n=53  (+18.95u)
# Skipped side stays significant either way (-18.82% t=-1.78 n=85).
#
# So this is a DISCIPLINE choice — do not stake a play that only
# qualifies by 0.03 of a decimal point — and not a finding. Nothing in
# the data argues for 2.6 over 2.5; n=1 cannot. It costs ~2 points of
# backtested ROI and it removes 2 of the 5 plays on 12-12. If the
# reasoning is ever revisited, the thing to re-measure is the 2.0-2.5
# core (n=26, negative in both halves at t=-2.43 and t=-3.41), which is
# what the gate is actually built on; the ceiling's exact place is noise.
EV_FLOOR = 2.0
DEAD_BAND = (2.0, 2.6)   # decimal odds; our picks here lose in both halves


# 2026-12-12, later still · PUBLISHING IS OFF UNTIL THE WINNER MODEL IS
# RETRAINED WITHOUT LEAKED FEATURES.
#
# Andy, after the teardown: "yes do the clean retrain and pull all three
# tonight." This is the kill switch, in code rather than a one-off PATCH,
# so the Fri/Sat line-move crons cannot restore a LEAN.
#
# The engine does not have a betting edge to publish. Measured 2026-12-12:
#
#   models/ufc_v2_winner.meta.json claims test AUC 0.708 / acc 64.3% on
#   378 held-out fights. LIVE on 174 graded fights it is AUC 0.580
#   [0.495, 0.663] and acc 53.4% — the CI includes 0.50 — against the
#   market's 0.697 and 72.5% on the same rows. v2 (0.591) cannot be
#   distinguished from v1 (0.569).
#
# Cause: build_features mixes two disciplines. compute_pre_fight_record
# bounds history with fight_date < target and is correct, but its sibling
# fetch_fighter_career_stats reads ufc_fighter_stats with NO date bound,
# and that table is a current snapshot — max 1 row per fighter, updated_at
# 2026-04 for 924/1000 sampled — while v2 trained to 2025-10-01. Every
# train, val AND test row carried stats scraped after its own fight.
# 24 of 50 features are leaked; 82.4% of top-15 gain is leaked.
#
# Why that produced a dog-only card: live calibration is inverted above
# 0.55 (p 0.65-0.75 -> 41.7% actual, n=12; p 0.75+ -> 50.0%, n=10; only
# 0.45-0.55 is honest at 52.0%, n=50). A large model p on a market dog is
# what maximises EV = p*odds - 1, so this gate selected the model's least
# reliable predictions by construction: corr(EV, odds) = +0.759 and 34 of
# 34 picks at EV>=8 were dogs. The +35.75% backtest was also three fights
# (top 3 returns = +16.25u of +18.95u; drop them and it is +5.39%,
# t=+0.26), and blind-betting every market dog in the same 2.6-3.6 band
# returned +18.62% without any model at all.
#
# THE CLEAN RETRAIN IS DONE, AND IT DOES NOT CHANGE THE ANSWER.
# ufc_train_clean.py, 2026-12-12: 5,030-fight ledger, sides randomised
# (label mean 0.510, so the 89.4%-'a' bias in ufc_fight_results is gone),
# trained on 2,981 fights with only the 26 honest features.
#
#   train  AUC 0.751 [0.734,0.767]  acc 68.2%  n=2981
#   val    AUC 0.657 [0.564,0.744]  acc 63.5%  n=137
#   test   AUC 0.574 [0.511,0.638]  acc 57.5%  n=332   (>= 2026-02-01)
#
# So dropping 24 leaked features cost NOTHING real: clean test 0.574 lands
# where the leaked model's LIVE performance already was (0.580). The whole
# 0.708 was the leak. Top gain is now form_diff, b_recent_form, a_wins,
# reach_diff — all legitimately pre-fight.
#
# AN EARLIER VERSION OF THIS COMMENT SET THE WRONG BAR. It said to turn
# publishing back on when an honest model "beats 0.50 by more than its own
# CI". The clean model TECHNICALLY CLEARS THAT (lower bound 0.511 > 0.50)
# and it must not be published, because beating a coin flip earns nothing
# when the market sits at 0.697. The bar is whether the model adds
# information the market does not ALREADY price.
#
# That is the test, on the 138 live priced rows:
#
#   market               AUC 0.697 [0.605,0.783]  acc 72.5%  logloss 0.616
#   clean v3             AUC 0.621 [0.528,0.716]  acc 60.9%  logloss 0.676
#   leaked v2 (shipped)  AUC 0.604 [0.507,0.697]  acc 55.8%  logloss 0.676
#
#   logistic(outcome ~ logit(market) + logit(v3)):
#     logit(market)   coef +0.9166  se 0.2598  z +3.53
#     logit(v3)       coef +0.2808  se 0.3560  z +0.79   <- NOT significant
#
# The market coefficient near 1.0 says the price is essentially correctly
# calibrated, with no systematic bias to fade. The model's increment
# cannot be distinguished from zero. Note the power limit honestly: at
# n=138 a small real edge would be invisible, and the point estimate IS
# positive (+0.28) — that is a reason to keep measuring, not to bet.
#
# CONDITION TO TURN THIS BACK ON (the corrected bar): the incremental
# coefficient on logit(model), with market in the same regression, must
# reach z >= 2 on a stated out-of-sample n. Not AUC > 0.50. Not a good
# week. Not a slate that looks juicy.
#
# The work most likely to get there is NOT another retrain on these 26
# features — it is backfilling the four empty per-fight stat columns in
# ufc_fighter_history (sig_strikes_landed/attempted, takedowns_landed/
# attempted, 0 of 7,401) from UFCStats fight-detail pages, then rebuilding
# str_acc/td_avg and friends as as-of-date aggregates. That restores the
# signal the leak was faking, honestly.
PUBLISH_ENABLED = False


def ev_tier(ev: float | None, conviction: float | None,
             odds_dec: float | None = None) -> str:
    if not PUBLISH_ENABLED:
        return 'SKIP'
    if ev is None or ev < EV_FLOOR:
        return 'SKIP'
    if odds_dec is not None and DEAD_BAND[0] <= odds_dec < DEAD_BAND[1]:
        return 'SKIP'
    return 'LEAN'


# 2026-08-16 morning-audit rule: 90%+ model win-prob picks went 2-6 over
# 30d. Single KO ends any skill gap in MMA — the win-prob calibration
# just doesn't hold at extremes. Cap the win-prob we display + hand to
# downstream tiering at 80%. EV math still uses the raw probability so
# we don't over-recommend, but users don't see 91% and think it's locked.
UFC_WIN_PROB_DISPLAY_CAP = 0.80


def clamp_display_win_prob(p: float | None) -> float | None:
    if p is None:
        return None
    return min(p, UFC_WIN_PROB_DISPLAY_CAP)


def load_picks(event_date: str) -> list:
    r = requests.get(
        f'{SB}/rest/v1/ufc_picks',
        params={
            'event_date': f'eq.{event_date}',
            # 2026-09-29: ev_recommended_side + ev_tier added because the pick
            # lock below reads them off this row. Without them PostgREST returns
            # the row WITHOUT those keys — no error — so pick.get() is always
            # None, the lock never fires, and it looks like it works.
            # feedback_explicit_select_silent_blanks, caught before shipping.
            'select': 'id,fight_order,fighter_a,fighter_b,p_winner_a,'
                      'conviction_winner,odds_a_median,odds_b_median,'
                      'odds_a_best,odds_b_best,odds_book_count,'
                      'ev_recommended_side,ev_tier',
        },
        headers=H_READ, timeout=15,
    )
    return r.json() if r.status_code == 200 else []


def _lock_active_ufc() -> bool:
    """True while the published UFC slate must not be re-sided.

    Delegates to pick_lock so the Thu 2pm -> Sun window lives in ONE place;
    an hour check copied here would be a second chance to drift, which is the
    reason pick_lock exists at all. Import failure returns False — a missing
    lock must never block a legitimate write, only a present one can freeze.
    """
    try:
        from pick_lock import lock_active
        return bool(lock_active('UFC'))
    except Exception as _e:
        print(f'    ⚠ pick_lock unavailable ({type(_e).__name__}) — not locking')
        return False


def update_pick(pick_id: int, payload: dict) -> bool:
    r = requests.patch(
        f'{SB}/rest/v1/ufc_picks?id=eq.{pick_id}',
        headers=H_WRITE, json=payload, timeout=15,
    )
    if r.status_code not in (200, 204):
        print(f'    ⚠ patch {r.status_code}: {r.text[:200]}')
        return False
    return True


def run(event_date: str | None = None, dry_run: bool = False):
    if event_date is None:
        today = datetime.now(timezone.utc).date()
        days_until_sat = (5 - today.weekday()) % 7
        event_date = (today + timedelta(days=days_until_sat)).isoformat()

    print(f'== UFC EV compute for {event_date} ==')
    picks = load_picks(event_date)
    if not picks:
        print('  no picks')
        return

    # 2026-08-17 SHARP-FADE EXPERIMENT (project-ufc-model-broken-817):
    # UFC XGBoost model is severely miscalibrated — PRIMEs 3-7 (30%) over
    # 60d, model 85%+ band hits 40% actual. If calibration is truly
    # inverted, betting OPPOSITE of the model should hit ~60% at PRIME
    # tier. Env-flag controlled. When on, we flip rec_side + recompute EV
    # against the OPPOSING odds so tier gate reflects the actual side
    # we'd back.
    SHARP_FADE = os.environ.get('UFC_SHARP_FADE_MODE', '').lower() == 'true'
    if SHARP_FADE:
        print('  🔀 SHARP-FADE MODE ENABLED — will flip model picks and recompute EV')

    scored = 0
    updated = 0
    flipped = 0
    tier_counts = {'PRIME': 0, 'STRONG': 0, 'LEAN': 0, 'SKIP': 0}
    for pick in picks:
        p_a_raw = pick.get('p_winner_a')
        odds_a = pick.get('odds_a_median')
        odds_b = pick.get('odds_b_median')
        conv = pick.get('conviction_winner')

        # 2026-12-12: EV is computed from the SHRUNK probability. Feeding
        # raw p_winner_a straight into compute_ev is what produced EVs like
        # +125.9% on a +247 dog -- an 8-book market disagreed by 39 points
        # and the model's own AUC (0.580, CI spanning 0.50) does not earn
        # that confidence. See shrink_to_market above.
        p_a = shrink_to_market(p_a_raw, odds_a, odds_b)
        p_b = 1.0 - p_a if p_a is not None else None

        ev_a = compute_ev(p_a, odds_a) if p_a is not None else None
        ev_b = compute_ev(p_b, odds_b) if p_b is not None else None

        # Recommended = whichever side has higher +EV; both negative → NONE
        rec_side = None
        best_ev = None
        if ev_a is not None and ev_b is not None:
            if ev_a >= ev_b:
                if ev_a > 0: rec_side, best_ev = 'a', ev_a
                elif ev_b > 0: rec_side, best_ev = 'b', ev_b
            else:
                if ev_b > 0: rec_side, best_ev = 'b', ev_b
                elif ev_a > 0: rec_side, best_ev = 'a', ev_a

        # 2026-08-17 sharp-fade: flip to the OPPOSITE side. Recompute EV
        # against the opposing odds using the historically-observed
        # inverted rate. Approximation: if raw model p_a is 0.85, actual
        # rate is ~0.40. Mapped via linear inversion around 0.5. This is
        # a coarse mapping — real fix is the calibration layer, this is
        # the safety-net experiment.
        experiment_flag = None
        if SHARP_FADE and rec_side is not None:
            original_side = rec_side
            rec_side = 'b' if rec_side == 'a' else 'a'
            # Approximate the actual probability of the flipped side
            # using observed calibration: model 85% → actual 40% suggests
            # flip probability = 1 - (raw_model_prob * 0.5 + 0.25).
            raw_p_flipped = p_b if rec_side == 'b' else p_a
            approx_actual_p = max(0.35, min(0.75, 1 - (raw_p_flipped * 0.5 + 0.25)))
            flipped_odds = odds_b if rec_side == 'b' else odds_a
            best_ev = compute_ev(approx_actual_p, flipped_odds)
            experiment_flag = f'sharp_fade_from_{original_side}'
            flipped += 1

        # Pass odds_dec so ev_tier can apply the juice-trap PRIME cap
        rec_odds = odds_a if rec_side == 'a' else (odds_b if rec_side == 'b' else None)
        tier = ev_tier(best_ev, conv, rec_odds) if best_ev is not None else 'SKIP'
        tier_counts[tier] = tier_counts.get(tier, 0) + 1

        payload = {
            'ev_side_a': ev_a,
            'ev_side_b': ev_b,
            'ev_tier': tier,
            'ev_recommended_side': rec_side,
        }
        if experiment_flag:
            payload['experiment_flag'] = experiment_flag

        # 2026-09-29 PICK LOCK FOR UFC. Andy: "UFC once a week on Thursday to
        # have weekend picks and stats good to go", and "Fix UFC though".
        #
        # UFC had no lock of any kind — pick_lock.lock_active('UFC') fell
        # through to the unknown-sport branch and returned False, and nothing
        # called it. This function is why that mattered: it writes
        # ev_recommended_side and ev_tier, and it runs on the Fri 10am
        # line-move cron as well as the Thursday primary one. So a UFC pick
        # published Thursday could silently flip sides on Friday, the day
        # before the card, with no record.
        #
        # Freezes the PICK (side + tier) and lets the DATA refresh (ev_side_a /
        # ev_side_b keep updating), which is the same rule every other sport
        # follows — "picks freeze; data does not". The EV numbers moving while
        # the side holds is honest: it shows the market moved after we called it.
        #
        # A fight with no published side yet is still writable, because a gap is
        # not a change — late additions to the card still get a pick.
        if _lock_active_ufc() and pick.get('ev_recommended_side') in ('a', 'b'):
            _kept = pick.get('ev_recommended_side')
            if _kept != rec_side or pick.get('ev_tier') != tier:
                print(f'    🔒 locked — keeping {_kept}/{pick.get("ev_tier")} '
                      f'(rebuild wanted {rec_side}/{tier})')
            payload.pop('ev_recommended_side', None)
            payload.pop('ev_tier', None)
            payload.pop('experiment_flag', None)
        fname = pick['fighter_a'] if rec_side == 'a' else (pick['fighter_b'] if rec_side == 'b' else '-')
        odds_pick = odds_a if rec_side == 'a' else (odds_b if rec_side == 'b' else '-')
        print(f'  {tier:6s} {ev_a!s:>7} / {ev_b!s:>7}  '
              f'conv={conv}  rec={rec_side or "-"} {fname[:20]:20s} @ {odds_pick}  '
              f'[{pick["fighter_a"][:14]} vs {pick["fighter_b"][:14]}]')
        scored += 1
        if not dry_run:
            if update_pick(pick['id'], payload):
                updated += 1

    print(f'\nSummary: {scored} scored · {updated} updated')
    if SHARP_FADE:
        print(f'  🔀 SHARP-FADE: {flipped} picks flipped to opposite side')
    print(f'Tier distribution: {tier_counts}')

    # 2026-08-08 auto-refresh display labels after EV compute.
    # display_labels is user-facing translated text (odds w/ American,
    # method breakdown in English, action badge). Kept in sync with EV
    # here so app always renders latest translated view.
    if not dry_run and event_date:
        try:
            from ufc_display_labels import refresh_for_event
            refresh_for_event(event_date)
        except Exception as e:
            print(f'  ⚠ display_labels refresh failed (non-fatal): {e}')
        try:
            from ufc_detail_view import refresh_for_event as refresh_detail
            refresh_detail(event_date)
        except Exception as e:
            print(f'  ⚠ detail_view refresh failed (non-fatal): {e}')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--event-date', help='YYYY-MM-DD (defaults to next Saturday)')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    run(event_date=args.event_date, dry_run=args.dry_run)
