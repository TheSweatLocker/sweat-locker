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


def ev_tier(ev: float | None, conviction: float | None,
             odds_dec: float | None = None) -> str:
    if ev is None:
        return 'SKIP'
    if conviction is not None and conviction < 25:
        return 'SKIP'
    # 2026-08-20: dog trap gate. UFC v2 ROI backtest on fair OOS window
    # (n=50, event_date > 2026-05-06) showed picked-side at odds >= +150
    # went 0-4 for -100% ROI. Model is broken on real underdogs — bets
    # its own biases against the market's edge. Filter to SKIP regardless
    # of EV signal. Data-proven across BOTH v1 and v2. See
    # _ufc_v2_roi_backtest_2026-08-20.md cohort table.
    if odds_dec is not None and odds_dec >= 2.5:  # +150 American = 2.5 decimal
        return 'SKIP'
    # 2026-08-16 morning-audit rule: 90%+ model win-prob favorites went 2-6
    # over 30d — model overweights win probability in a single-round-KO
    # sport. Require odds >= 1.5 (roughly +/- even money or better) to
    # earn PRIME, so we skip -200+ juice traps regardless of EV.
    if ev >= 8 and (conviction is None or conviction >= 30):
        if odds_dec is not None and odds_dec < 1.5:
            return 'STRONG'  # good edge but juice trap → cap at STRONG
        return 'PRIME'
    if ev >= 4:
        return 'STRONG'
    if ev >= 2:
        return 'LEAN'
    return 'SKIP'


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
