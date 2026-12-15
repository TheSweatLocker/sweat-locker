#!/usr/bin/env python3
"""compute_surface_records.py

Single source of truth for per-surface, per-sport, per-window W/L/P +
units_net. Both the Receipts tab and the Sharp Card read from the
surface_records table this script writes.

Surfaces:  sharp, prop, ladder, ledger, potd
Sports:    MLB, NFL, NCAAF, UFC, NBA, NHL, NCAAB, ALL
Windows:   mtd, prev_month, d7, d30, epoch, lifetime

Rules the app used to duplicate — now all in one place:
  * SHARP_RECORD_EPOCH = 2026-08-20 applies to `sharp` surface (jerry_reads
    had flat-110 assumption pre-reset; ignore that history).
  * Coverage stubs (conviction=0 or tier='COVERAGE') never counted.
  * Real book odds used where available:
      - prop:   book_line (mlb_pipeline_props)
      - ladder: odds_american
      - ledger: combined_odds
      - sharp:  call_odds_est fallback → -110 (jerry_reads has no snapshot)
  * Ledger result values are 'W'/'L'/'P'; everything else uses
    'Win'/'Loss'/'Push'. Normalized in _classify.

Usage:  python compute_surface_records.py [--dry-run]
"""

from __future__ import annotations
import argparse, os, sys, datetime as dt
from calendar import monthrange
from typing import Iterable

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
except Exception:
    pass

import requests

SB  = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_KEY') or os.environ['SUPABASE_KEY']
H   = {'apikey': KEY, 'Authorization': f'Bearer {KEY}', 'Content-Type': 'application/json'}

SHARP_RECORD_EPOCH = dt.date(2026, 8, 20)   # jerry_reads sides record reset
SPORTS = ['MLB', 'NFL', 'NCAAF', 'UFC', 'NBA', 'NHL', 'NCAAB']

#: Surfaces whose unit of account spans sports, so a per-sport record is not a
#: smaller true number — it is a meaningless one. Such a surface reports its
#: ALL aggregate under every sport key, so no caller can read a
#: wrong-by-construction figure. Add to this set only when the SURFACE's bet
#: itself crosses sports — not merely because it happens to cover several.
#:
#: ══ 2026-10-22 · 'ledger' REMOVED. THE PREMISE WAS 4% TRUE ══
#: Andy, 10-21: "findout why ledger says 3-3 in recupeiits for eveyr sport
#: somehting is off there" — then "I just want the ledger accurate."
#:
#: The 10-08 reasoning was that a chalk parlay DELIBERATELY pairs an NHL leg
#: with an MLB leg, so "the MLB ledger record" is a category error. Sound
#: reasoning. Tested by reading the sport inside each LEG rather than the
#: sport_scope label, across all 267 slips:
#:
#:     truly multi-sport (legs span 2+)     11   4.1%
#:     single-sport                        256  95.9%
#:        MLB 231 · NHL 22 · NBA 1 · NCAAF 1 · NFL 1
#:
#: So the per-sport record is well defined for 96% of slips. What made
#: October look cross-sport is that 23 of the 34 rows labelled
#: sport_scope='MULTI' were not multi-sport at all — 22 NHL-only, 1 NBA-only.
#: Migration 20261021r corrected those labels; the conclusion drawn from them
#: was narrower than it appeared.
#:
#: And the split is not a smaller version of the same number. It points the
#: other way:
#:     MLB    97-131  −10.68u
#:     NHL     14-8   +11.83u
#:     MULTI    2-9    −6.19u
#: The one sport currently winning on the Ledger was showing a losing global
#: record on its own tab.
#:
#: WHY THIS NEEDS NO BUILD, CHECKED RATHER THAN ASSUMED. The 10-08 note said
#: the live build "hardcodes sport='MLB'", which would have made this change
#: show those users MLB's ledger on the home card. That was already false
#: when it was written: `git show 657496fc~1` — the shipped 1.0.2 — reads
#: `.eq('sport', RECORD_SCOPE)` for the home Ledger card, changed on 10-04,
#: four days before. RECORD_SCOPE is 'ALL'. So:
#:   * home Ledger card, 1.0.2 and 1.0.3 — reads sport='ALL', UNCHANGED
#:   * Receipts tab, both builds — keys on `${sport}|ledger|${winKey}`, so it
#:     now shows that sport's real record instead of the global repeated
#:
#: The 11 genuinely multi-sport slips keep sport_scope='MULTI' and are
#: aggregated under that key (see LEDGER_EXTRA_SCOPES). No tab reads it, so
#: they appear only in ALL — which is correct: ALL is the total and the
#: per-sport rows are subsets that do not sum to it. That is the honest shape
#: for a surface where 4% of bets genuinely belong to no one sport.
CROSS_SPORT_SURFACES: set[str] = set()

#: Extra sport keys to aggregate for a given surface, beyond SPORTS + ALL.
#: 'MULTI' is a real sport_scope value on ledger_snapshots and the only
#: honest home for a parlay whose legs span sports. Written so the rows
#: EXIST and can be audited, not because a client reads them.
LEDGER_EXTRA_SCOPES = {'ledger': ('MULTI',)}
WINDOWS = ['mtd', 'prev_month', 'd7', 'd30', 'epoch', 'lifetime']
TIER_UNITS = {'PRIME': 2.0, 'STRONG': 1.5, 'LEAN': 1.0, 'COVERAGE': 0.0}

# ─── prop L5 leak quarantine (2026-10-03) ─────────────────────────────────────
# Until 2026-09-22, backfill_prop_lookback.fetch_mlb_player_recent had no upper
# date bound, so a prop's own game sat inside its L5/L10 window — and those
# counts feed the LR model that sets tier. Tier was therefore set partly by the
# outcome it was predicting. See project_prop_l5_leak_922.
#
# This gated on the MECHANISM, not the calendar, deliberately. A date window
# both over- and under-shoots: it left 16 contaminated August rows in and threw
# out clean never-enriched rows. The enrichment timestamp identifies exactly the
# rows whose features could see the answer.
#
# The gate proves itself on the leak's own fingerprint — PRIME rows where all 5
# of the last 5 hit ("5 of 5 hit" ⇒ the predicted game hit ⇒ already won):
#
#     all PRIME, l5==5    n=401   92.8% win   +46.6% ROI   <- tautology
#     clean PRIME, l5==5  n= 54   59.3% win   -13.2% ROI   <- gate applied
#
# and on the surface record it is here to fix:
#
#     PRIME all-time (ungated)   n=2,341  74.8%  +21.6% ROI  +505.0u
#     PRIME contaminated         n=1,707  82.4%  +33.0% ROI  +564.1u
#     PRIME clean (gated)        n=  634  54.3%   -9.3% ROI   -59.2u
#
# Do NOT relax this to a date constant. Do NOT remove it when the model is
# retrained — retraining fixes future rows; these rows stay contaminated.
#
# 2026-10-03 ANDY'S CALL: measured, presented, and deliberately NOT applied.
# The quarantine is OFF by default so the published record is unchanged:
#
#     prop_prime MLB lifetime   shown: 997-510-1  66.2%  +18.21%  +274.39u
#                               gated: 493-384-1  56.2%   -0.17%    -1.45u
#
# The displayed prop record is therefore known-inflated by ~276u. This is a
# conscious product decision, not an undetected defect — do not "fix" it as a
# bug, and do not quote the ungated prop record as evidence of edge.
# Flip with PROP_LEAK_QUARANTINE=on. See
# feedback_split_the_leak_window_before_quoting.
PROP_LOOKBACK_FIX_DATE = '2026-09-22'
PROP_LEAK_QUARANTINE = os.environ.get('PROP_LEAK_QUARANTINE', 'off').lower() in ('on', '1', 'true')


def _prop_lookback_leaked(row: dict) -> bool:
    """True if this prop's L5/L10 features could see its own outcome.

    Contaminated iff the lookback was written on/after game day while the
    fetch was still unbounded. Rows never enriched are clean (no leaked
    feature existed); rows enriched after the fix are clean (fetch bounded).
    """
    if not PROP_LEAK_QUARANTINE:
        return False
    # A .get() on an unselected column reads as NULL, which would silently
    # turn this whole quarantine into a no-op and quietly restore the +21.6%
    # headline. Absent key is a bug; present-and-NULL is legitimate data.
    # See feedback_dict_get_on_a_guessed_column.
    if 'player_lookback_updated_at' not in row:
        raise RuntimeError(
            'prop row is missing player_lookback_updated_at — the L5 leak '
            'quarantine cannot be evaluated. Add the column back to the '
            'select; do not drop the gate. See project_prop_l5_leak_922.')
    ts = row.get('player_lookback_updated_at')
    gd = row.get('game_date')
    if not ts or not gd:
        return False
    if gd > PROP_LOOKBACK_FIX_DATE:
        return False
    return str(ts)[:10] >= str(gd)


# ─── helpers ──────────────────────────────────────────────────────────────────

def _american_win_payout(odds) -> float:
    """Return decimal profit per 1u risked. -110 → 0.909; +150 → 1.5."""
    try:
        o = int(odds)
    except (TypeError, ValueError):
        return 0.909
    if o == 0:
        return 0.909
    if o > 0:
        return o / 100.0
    return 100.0 / abs(o)


def _fetch_publish_locks(sport_market_pairs: list[tuple[str, str]]) -> dict:
    """Return {(sport, market, source_id): {tier_at_publish, conviction_at_publish, published_at}}.

    Paginated pull of `publish_lock` rows for the requested (sport,
    market) filters. Empty result on API error — grader falls through
    to live tier for any keys not present in the map.
    """
    out: dict = {}
    for sport, market in sport_market_pairs:
        url = (f'{SB}/rest/v1/publish_lock'
               f'?sport=eq.{sport}&market=eq.{market}'
               f'&select=source_id,tier_at_publish,conviction_at_publish,published_at')
        try:
            for row in _paged(url):
                sid = str(row.get('source_id'))
                out[(sport, market, sid)] = row
        except Exception:
            continue
    return out


def _classify(result) -> str | None:
    if not result:
        return None
    r = str(result).strip().lower()
    if r in ('win', 'w'): return 'win'
    if r in ('loss', 'l'): return 'loss'
    if r in ('push', 'p'): return 'push'
    return None


def _et_today() -> dt.date:
    """Today's date in ET, not on the runner's clock.

    2026-10-21: every window here was built from the runner's local date,
    which on a UTC runner is TOMORROW's date for the four-to-five hours a
    night that UTC and ET disagree. Two of our crons land in that gap
    (nfl_pipeline's `0 */6` fires at 00:00 UTC = 8pm ET; mlb_grade_overnight
    at 04:10 UTC), and whichever of them ran last owned the stored numbers.

    What it cost, measured on the row Andy saw: d7_start = today - 6 days
    became 10-16 instead of 10-15, so the Ledger's seven-day record dropped
    its earliest day and read 3-3 (+1.10u) when the slips in the real window
    are 4-4 (+1.75u). Every surface shares `_windows_today`, so every d7 on
    the Receipts tab was short a day whenever one of those runs went last.

    The worse case is still ahead of it: `mtd_start = today.replace(day=1)`
    means a 00:00-UTC run on the 1st - 8pm ET on the LAST day of the month -
    resets month-to-date to near zero while the month still has four hours
    to run.

    zoneinfo handles the DST change on 2026-11-01 that a fixed -4 offset
    would get wrong for the 04:00-05:00 UTC runs; the fallback only applies
    if tzdata is missing, and it errs toward the previous ET day, which is
    the safe direction for a window that must not reach past today.
    """
    now_utc = dt.datetime.now(dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now_utc.astimezone(ZoneInfo('America/New_York')).date()
    except Exception:
        return (now_utc - dt.timedelta(hours=5)).date()


def _iso(d: dt.date) -> str:
    return d.isoformat()


def _windows_today(today: dt.date) -> dict[str, tuple[dt.date, dt.date]]:
    """Absolute date ranges for each window ending today (inclusive).

    `epoch` window starts at SHARP_RECORD_EPOCH so the Sharp Card can sum
    sides + props on the same time floor. Prevents the 8/1-mtd-props +
    8/20-mtd-sides drift that produced misleading combined tallies.
    """
    mtd_start = today.replace(day=1)
    d7_start  = today - dt.timedelta(days=6)
    d30_start = today - dt.timedelta(days=29)
    lifetime_floor = dt.date(2020, 1, 1)
    # == 2026-11-10 . THE APP WAS SUBTRACTING TWO WINDOWS TO GET LAST MONTH ==
    # index.tsx derived previous-month as `d30 - mtd` with a comment calling
    # it a "temporary proxy until server exposes 'prev_month' explicitly".
    # It is not a proxy, it is a different window. On 2026-11-10 mtd covers
    # Nov 1-10 and d30 covers Oct 12 - Nov 10, so the difference is
    # Oct 12-31 -- twenty days, not October. Measured on the ledger surface
    # that day:
    #
    #     shown as "October"   10-25  (-11.98u)   = Oct 12-31 exactly
    #     true October         22-34   (-4.57u)
    #
    # It silently dropped Oct 1-11, which was 12-9, so it showed Andy his
    # worst stretch as the whole month: 28.6% instead of 39.3%. The error
    # also grows through the month and collapses to 0-0 at month end, when
    # d30 and mtd converge. And `Math.max(0, d30 - mtd)` meant any window
    # disagreement clamped to zero rather than showing anything was wrong.
    #
    # A calendar month is an absolute range, so it is computed as one. Note
    # this is the only window whose end is NOT today; _aggregate takes an
    # explicit (start, end) so that needs nothing special.
    prev_month_end = mtd_start - dt.timedelta(days=1)
    prev_month_start = prev_month_end.replace(day=1)
    return {
        'mtd':        (mtd_start,          today),
        'prev_month': (prev_month_start,   prev_month_end),
        'd7':         (d7_start,           today),
        'd30':        (d30_start,          today),
        'epoch':      (SHARP_RECORD_EPOCH, today),
        'lifetime':   (lifetime_floor,     today),
    }


def _paged(url: str, chunk: int = 1000):
    off = 0
    while True:
        r = requests.get(f'{url}&offset={off}&limit={chunk}',
                         headers={**H, 'Prefer': 'count=exact'}, timeout=45)
        r.raise_for_status()
        rows = r.json()
        if not rows:
            return
        for row in rows:
            yield row
        if len(rows) < chunk:
            return
        off += chunk


# ─── surface pickers — each returns list of dicts with normalized fields ──────
# Normalized shape:
#   {sport, date (dt.date), result ('win'/'loss'/'push'), stake_units, win_payout}

def pick_sharp() -> list[dict]:
    """Sharp Card SIDES component — sources from the SAME primary_play tier
    filter that aggregate_daily_records.agg_sharp_card uses (frozen at grade
    time via mlb_game_results.primary_play, tier IN PRIME/STRONG).

    ROOT-CAUSE FIX 2026-09-05 (launch day): prior version read jerry_reads
    conviction>=60 which is a BROADER set than what actually ships on Sharp
    Card. That produced surface_records.sharp counts + units that did NOT
    match daily_surface_records.sharp_card sides. Combined with .prop, the
    app displayed 228-104 (+134u) while the true Sharp Card record was
    254-146 (+75u) — 59u overstatement, ~5pp hit-rate overstatement.

    Now sources from mlb_game_results.primary_play (frozen snapshot at grade
    time) tier IN PRIME/STRONG. Same _grade_side + stake logic as
    agg_sharp_card so sums reconcile exactly: surface_records.sharp +
    surface_records.prop = sum(daily_surface_records.sharp_card).

    Sizing mirrors SHARP_STAKE_CUTOVER (2026-08-31): pre-cutover 2u flat
    for PRIME/STRONG (matches historical writes); post-cutover reads
    recommended_stake from primary_play (1u default, 2u LOCK on high-hit
    signals).
    """
    from datetime import date as _date_cls
    _CUTOVER = _date_cls.fromisoformat('2026-08-31')
    out = []
    url = (f'{SB}/rest/v1/mlb_game_results'
           f'?select=game_id,game_date,home_team,away_team,home_score,away_score,'
           f'home_win,run_line_result,total_result,spread_result,primary_play'
           f'&primary_play.not.is.null'
           f'&order=game_date.desc')
    for row in _paged(url):
        pp = row.get('primary_play') or {}
        if not isinstance(pp, dict): continue
        if pp.get('tier') not in ('PRIME', 'STRONG'): continue
        try:
            d = _date_cls.fromisoformat(row['game_date'])
        except Exception:
            continue
        if d < SHARP_RECORD_EPOCH: continue
        verdict = _grade_side_lite(pp, row)
        if verdict is None: continue
        # Stake sizing — pre/post cutover
        if d >= _CUTOVER:
            try: stake = float(pp.get('recommended_stake') or 1.0)
            except (TypeError, ValueError): stake = 1.0
        else:
            stake = 2.0
        # Payout: ML uses close_home_ml/close_away_ml (best-effort), else -110.
        # For consistency with agg_sharp_card which uses flat -110 for MLB sides,
        # we do the same here so numbers reconcile row-for-row.
        payout = 0.909   # -110 default
        cls = {'W': 'win', 'L': 'loss', 'P': 'push'}.get(verdict)
        if cls is None: continue
        out.append({'sport': 'MLB', 'date': d, 'result': cls,
                    'stake': stake, 'payout': payout})
    return out


def _grade_side_lite(pp: dict, game: dict) -> str | None:
    """Mirror of aggregate_daily_records._grade_side, inlined here so this
    module doesn't hard-import the other. Keep in sync when the source changes.
    Returns 'W'/'L'/'P'/None."""
    hs = game.get('home_score'); as_ = game.get('away_score')
    if hs is None or as_ is None: return None
    home = (game.get('home_team') or '').lower()
    away = (game.get('away_team') or '').lower()
    m = (pp.get('type') or '').lower()
    label = (pp.get('label') or '').lower()
    picked_home = home in label; picked_away = away in label
    if m == 'ml':
        if picked_home: return 'W' if hs > as_ else 'L' if hs < as_ else 'P'
        if picked_away: return 'W' if as_ > hs else 'L' if as_ < hs else 'P'
    elif m == 'rl':
        rl = (game.get('run_line_result') or '').lower()
        if picked_home and '+1.5' in label: return 'W' if rl != 'home' else 'L'
        if picked_home: return 'W' if rl == 'home' else 'L'
        if picked_away and '+1.5' in label: return 'W' if rl != 'away' else 'L'
        if picked_away: return 'W' if rl == 'away' else 'L'
    elif m in ('total', 'over', 'under'):
        tr = (game.get('total_result') or '').lower()
        if 'over' in label: return 'W' if tr == 'over' else 'L' if tr == 'under' else 'P'
        if 'under' in label: return 'W' if tr == 'under' else 'L' if tr == 'over' else 'P'
    return None


def pick_prop() -> list[dict]:
    """Props — PRIME + STRONG only, with full discipline applied.

    CRITICAL 2026-08-28 FIX: was reading `book_line` (the OVER/UNDER prop
    line, e.g. 0.5) as American odds. Because int(0.5)==0, every prop win
    got flat -110 payout instead of the real juiced odds. Fixed to read
    book_over_odds / book_under_odds based on direction — which is where
    the actual American odds live in mlb_pipeline_props.
    """
    from datetime import date as _date_cls
    _CUTOVER = _date_cls.fromisoformat('2026-08-31')
    out = []
    # 2026-09-08 add game_date lower bound to prevent 57014 statement
    # timeout as tables grow. Lifetime picks lifetime data anyway; a
    # 2-year cutover is more than enough for tier calibration.
    _LIFETIME_LOWER = '2024-01-01'
    # 2026-09-17 apply ban policy — see _pick_prop_tier docstring for full
    # rationale. Legacy 'prop' surface (PRIME+STRONG combined) needs the
    # same filter or it double-counts historically-published-but-now-banned
    # families.
    try:
        from prop_ban_policy import is_banned_mlb_prop
    except ImportError:
        is_banned_mlb_prop = lambda pt, tier=None: False
    # 2026-09-17: publish-lock JOIN. Any prop row that appeared on a
    # user surface (Sweat Card / Sharp Card / POTD / Prop Jerry etc)
    # has a row in `publish_lock` with the tier + conviction at first-
    # publish time. Grader prefers the LOCKED tier when present; falls
    # back to live tier for legacy rows or rows that never got locked
    # (early exits, etc.). Result: mid-day mutations to live tier
    # (generate_props --force wipes, LR override yo-yo) can never change
    # what the record counts. "What you saw is what we grade."
    #
    # See supabase/migrations/20260917e_prop_tier_publish_lock.sql for
    # publish_lock schema. Publishers write via prop_publish_lock.py.
    try:
        lock_map = _fetch_publish_locks(sport_market_pairs=[
            ('MLB', 'prop'), ('NFL', 'prop'),
        ])
    except Exception:
        lock_map = {}
    # 2026-10-02: NHL and NBA added. Their prop tables were absent, so even
    # once grade_props started writing NHL results (85439fd1) the rollup
    # produced ZERO surface_records rows for them — grading without recording
    # is still not a product. Verified all columns in the select below exist on
    # both tables first; a missing column 400s and the bare `except` around
    # this loop would have swallowed it silently.
    for tbl, sport in [('mlb_pipeline_props', 'MLB'), ('nfl_pipeline_props', 'NFL'),
                       ('nhl_pipeline_props', 'NHL'), ('nba_pipeline_props', 'NBA')]:
        url = (f'{SB}/rest/v1/{tbl}'
               f'?select=id,game_date,result,tier,conviction,direction,prop_type,book_over_odds,book_under_odds'
               f',player_lookback_updated_at'
               f'&result=not.is.null'
               f'&game_date=gte.{_LIFETIME_LOWER}'
               f'&order=game_date.desc')
        try:
            for r in _paged(url):
                cls = _classify(r.get('result'))
                if cls is None: continue
                # 2026-10-02: preseason is GRADED for modelling but must not
                # be counted here — see _is_preseason.
                if _is_preseason(sport, r.get('game_date')): continue
                # 2026-10-03 L5 leak quarantine — see _prop_lookback_leaked.
                # These rows' tier was set partly by the outcome; counting
                # them inflates PRIME from -9.3% to +21.6% ROI.
                if _prop_lookback_leaked(r): continue
                # Prefer publish-lock over live tier when the row was
                # actually published to a user surface. Fallback for
                # legacy/unpublished rows: use live tier (backward compat).
                locked = lock_map.get((sport, 'prop', str(r.get('id'))))
                if locked:
                    effective_tier = (locked.get('tier_at_publish') or '').upper()
                    effective_conv = locked.get('conviction_at_publish')
                else:
                    effective_tier = (r.get('tier') or '').upper()
                    effective_conv = r.get('conviction')
                if effective_tier not in ('PRIME', 'STRONG'):
                    continue
                if effective_conv == 0: continue
                # Apply current ban policy so historical rollups reflect
                # the pool users see today (MLB only — NFL props table
                # has no batter-family bans).
                if sport == 'MLB' and is_banned_mlb_prop(r.get('prop_type'), effective_tier):
                    continue
                try:
                    d = dt.date.fromisoformat(r['game_date'])
                except Exception:
                    continue
                # Odds enforcement mirrors agg_sharp_card: props with odds
                # outside [-300, +150] are excluded (feedback_prop_jerry_odds).
                direction = (r.get('direction') or '').lower()
                if direction == 'over':
                    odds_val = r.get('book_over_odds')
                elif direction == 'under':
                    odds_val = r.get('book_under_odds')
                else:
                    odds_val = None
                if odds_val is not None:
                    try:
                        oi = int(odds_val)
                        if oi < -300 or oi > 150: continue
                    except (TypeError, ValueError):
                        pass
                # 2026-09-05 ROOT-CAUSE FIX: stake sizing must mirror
                # aggregate_daily_records.agg_sharp_card exactly so
                # surface_records.prop reconciles with daily_surface_records.
                # Prior TIER_UNITS map (2u PRIME / 1.5u STRONG) + juice halving
                # inflated units_won by ~65% vs the actual sharp_card record.
                # Now: 1u flat post-cutover, 2u flat pre-cutover — same rule
                # agg_sharp_card applies at write time.
                stake = 1.0 if d >= _CUTOVER else 2.0
                if odds_val is None:
                    payout = 0.909
                else:
                    try:
                        o = int(odds_val)
                        payout = _american_win_payout(o)
                    except (TypeError, ValueError):
                        payout = 0.909
                out.append({'sport': sport, 'date': d, 'result': cls,
                            'stake': stake, 'payout': payout})
        except requests.HTTPError as e:
            print(f'  prop:{tbl} skipped ({e})', file=sys.stderr)
    return out


def pick_ladder() -> list[dict]:
    """ladder_rung — cross-sport."""
    url = (f'{SB}/rest/v1/ladder_rung'
           f'?select=sport,game_date,result,tier,conviction,odds_american'
           f'&result=not.is.null&order=game_date.desc')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls is None: continue
        if r.get('conviction') == 0 or (r.get('tier') or '').upper() == 'COVERAGE':
            continue
        try:
            d = dt.date.fromisoformat(r['game_date'])
        except Exception:
            continue
        sp = (r.get('sport') or '').upper() or 'MLB'
        # Ladder = one play per day; unit stake always 1.0
        stake = 1.0
        payout = _american_win_payout(r.get('odds_american'))
        out.append({'sport': sp, 'date': d, 'result': cls,
                    'stake': stake, 'payout': payout})
    return out


def pick_ledger() -> list[dict]:
    """ledger_snapshots — FROZEN teasers/parlays at generation time.

    2026-08-29: switched from ledger_suggestions to ledger_snapshots.
    grade_ledger_snapshots.py writes results ONLY to ledger_snapshots
    (the immutable frozen-at-generation-time table), never to
    ledger_suggestions (the live-editable pick queue). Previous version
    read from ledger_suggestions.result and only found 6 graded picks
    since 8/20 — the grader had been writing results downstream to the
    wrong-for-this-purpose sibling table for 9 days. Fix: read the
    graded table directly.
    """
    url = (f'{SB}/rest/v1/ledger_snapshots'
           f'?select=sport_scope,game_date,result,combined_odds,unit_pnl'
           f'&result=not.is.null&order=game_date.desc')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls is None: continue
        try:
            d = dt.date.fromisoformat(r['game_date'])
        except Exception:
            continue
        sp = (r.get('sport_scope') or '').upper() or 'MLB'
        stake = 1.0
        # Prefer grader's unit_pnl (accounts for pushed legs); fall back
        # to combined_odds win math for older rows.
        pnl = r.get('unit_pnl')
        if pnl is not None:
            try:
                pnl = float(pnl)
                # Convert to (win_payout, was_win) shape expected downstream.
                if cls == 'W':
                    payout = pnl   # unit_pnl is profit per 1u stake on wins
                else:
                    payout = _american_win_payout(r.get('combined_odds'))
            except (TypeError, ValueError):
                payout = _american_win_payout(r.get('combined_odds'))
        else:
            payout = _american_win_payout(r.get('combined_odds'))
        out.append({'sport': sp, 'date': d, 'result': cls,
                    'stake': stake, 'payout': payout})
    return out


def pick_potd() -> list[dict]:
    """daily_best_bet_history — Play of the Day, cross-sport.

    2026-08-27: now uses real odds_american snapshotted at write time (see
    play_of_day.py POTD writer). Rows predating that (migration
    20260827c_potd_odds_capture.sql backfills MLB ML picks; totals/spreads
    stay NULL) fall back to -110.
    """
    url = (f'{SB}/rest/v1/daily_best_bet_history'
           f'?select=bet_date,result,sport,odds_american'
           f'&result=not.is.null&order=bet_date.desc')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls is None: continue
        try:
            d = dt.date.fromisoformat(r['bet_date'])
        except Exception:
            continue
        sp = (r.get('sport') or '').upper() or 'MLB'
        payout = _american_win_payout(r.get('odds_american'))
        out.append({'sport': sp, 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': payout})
    return out


def pick_dawg() -> list[dict]:
    """daily_dawg — Dawg of the Day (MLB-only currently).

    2026-09-02: added per audit follow-up. DoD was missing from
    surface_records aggregation — Receipts total under-counted by
    excluding Dawg P/L.

    Schema note: daily_dawg has no `sport` or `odds_american` columns
    (unlike daily_best_bet_history). Defaults: sport='MLB', payout=-110
    (0.909). If DoD ever extends cross-sport OR captures odds, update
    both this function and the daily_dawg schema/writer together.
    """
    url = (f'{SB}/rest/v1/daily_dawg'
           f'?select=game_date,result'
           f'&result=not.is.null&order=game_date.desc')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls is None: continue
        try:
            d = dt.date.fromisoformat(r['game_date'])
        except Exception:
            continue
        out.append({'sport': 'MLB', 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': 0.909})
    return out


def pick_ncaaf_sides() -> list[dict]:
    """ncaaf_game_context.primary_play graded against ncaaf_game_results
    outcomes (2026-08-30). No persistence — grades inline at aggregation
    time. Only PRIME/STRONG/LEAN counted; COVERAGE/PASS/SKIP filtered.
    Pushed spreads/totals grade as P.

    Grades:
      type='ml':    pick side wins iff home_win == (side=='HOME')
      type='rl':    home_covers → HOME wins RL; away_covers → AWAY wins;
                    push → P
      type='total': OVER wins iff total_result=='Over' (case-insensitive
                    match); UNDER inversely; Push → P
    """
    # Pull ctx + results in bulk (both tables are small, <2000 rows/season)
    ctx_url = (f'{SB}/rest/v1/ncaaf_game_context'
               f'?select=game_id,game_date,primary_play&primary_play=not.is.null')
    res_url = (f'{SB}/rest/v1/ncaaf_game_results'
               f'?select=game_id,home_win,spread_result,total_result')

    ctx_rows = list(_paged(ctx_url))
    res_map = {r['game_id']: r for r in _paged(res_url) if r.get('game_id')}

    out = []
    for c in ctx_rows:
        pp = c.get('primary_play') or {}
        tier = (pp.get('tier') or '').upper()
        if tier not in ('PRIME', 'STRONG', 'LEAN'):
            continue
        gid = c.get('game_id')
        res = res_map.get(gid)
        if not res:
            continue   # game hasn't been graded yet
        ptype = (pp.get('type') or '').lower()
        side  = (pp.get('side') or '').upper()
        cls = None
        if ptype == 'ml':
            hw = res.get('home_win')
            if hw is None: continue
            cls = 'win' if ((side == 'HOME' and hw) or (side == 'AWAY' and not hw)) else 'loss'
        elif ptype in ('rl', 'spread'):
            sr = (res.get('spread_result') or '').lower()
            if sr == 'push': cls = 'push'
            elif sr == 'home_covered': cls = 'win' if side == 'HOME' else 'loss'
            elif sr == 'away_covered': cls = 'win' if side == 'AWAY' else 'loss'
            else: continue
        elif ptype == 'total':
            tr = (res.get('total_result') or '').lower()
            if tr == 'push': cls = 'push'
            elif tr == 'over':  cls = 'win' if side == 'OVER' else 'loss'
            elif tr == 'under': cls = 'win' if side == 'UNDER' else 'loss'
            else: continue
        else:
            continue
        try: d = dt.date.fromisoformat(c['game_date'])
        except Exception: continue
        # Use flat -110 payout — NCAAF spread/total juice is uniform; ML
        # varies but ctx doesn't store the close ML for the pick side yet.
        out.append({'sport': 'NCAAF', 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': 0.909})
    return out


_SEASON_START_CACHE: dict | None = None


def _is_preseason(sport: str, game_date) -> bool:
    """True when `game_date` falls before that sport's declared season start.

    ══ 2026-10-02 · THE SPORT-UNIVERSAL VERSION OF _is_nhl_preseason ══
    _is_nhl_preseason below reads the game TYPE out of the NHL game id, which
    only NHL encodes. Its own docstring flags the hole: "NBA (opens 10-03) and
    MLB spring training have the same exposure and cannot be detected this way
    — they need a season_type column."

    sport_registry.season_start is that missing column, and it already exists:
    NBA 2026-10-21 (state preseason), NCAAB 2026-11-03, NHL 2026-09-29. It is
    the same source sport_season_gate uses to withhold PICKS, so records and
    publishing now agree rather than contradicting each other.

    WHY A DATE FILTER HERE RATHER THAN A GRADING BLOCK:
    Andy wants preseason COLLECTED and RECORDED for modelling — it is the only
    outcome data those games will ever produce. So grade_props grades it and
    this declines to count it. Both halves are required; drop this one and
    preseason walks into the published record.

    Fails CLOSED toward counting (returns False) when the registry cannot be
    read, so a registry outage can never silently empty a sport's record.
    """
    global _SEASON_START_CACHE
    if _SEASON_START_CACHE is None:
        _SEASON_START_CACHE = {}
        try:
            r = requests.get(f'{SB}/rest/v1/sport_registry', headers=H,
                             params={'select': 'sport,season_start'}, timeout=20)
            for row in (r.json() or []):
                if row.get('season_start'):
                    _SEASON_START_CACHE[str(row['sport']).upper()] = \
                        str(row['season_start'])[:10]
        except Exception as e:
            print(f'  ⚠ sport_registry unreadable ({type(e).__name__}) — '
                  f'preseason filter inactive this run')
    start = _SEASON_START_CACHE.get((sport or '').upper())
    if not start or not game_date:
        return False
    return str(game_date)[:10] < start


def _is_nhl_preseason(game_id) -> bool:
    """True for an NHL PRESEASON game, read off the NHL game id.

    2026-09-30. NHL ids are YYYY + TT + NNNN where TT is the game type:
    01 preseason, 02 regular season, 03 playoffs. e.g. 2026010042 is
    preseason; 2026020001 is the first regular-season game.

    WHY THIS EXISTS. Measured 2026-09-30: every one of NHL's 43 graded
    jerry_reads was type 01, and surface_records was publishing
    'NHL 33-18, +12.0 units, lifetime' built ENTIRELY on preseason. NHL
    preseason is played by prospects and AHL call-ups on partial starter
    minutes with no game-planning — it is not a track record, and putting it
    on Receipts under 'lifetime' tells a subscriber something untrue.

    Excluding it makes the published NHL record look WORSE (it removes a
    25-18 sample), which is the honest direction. The regular season began
    2026-09-29, so it rebuilds on real games within weeks.

    NOTE: only NHL is filtered here, because only NHL encodes the type in its
    id. NBA (opens 10-03) and MLB spring training have the same exposure and
    cannot be detected this way — they need a season_type column. Logged, not
    silently assumed away.
    """
    s = str(game_id or '')
    return len(s) >= 10 and s.isdigit() and s[4:6] == '01'


_COLCHECK: dict = {}


def _mkt(sport: str) -> str:
    """The sport's word for the spread market in its column names."""
    return 'puckline' if sport == 'NHL' else 'spread'


def _column_exists(table: str, col: str) -> bool:
    """One cached probe per (table, col). Fails CLOSED: on any error we
    report absent, so grading falls back to -110 rather than raising and
    blanking the surface.

    2026-10-01: wrote this against `H_READ`, which does not exist in this
    module (the header here is `H`). The broad `except Exception` swallowed
    the NameError and returned False for EVERY column, so the probe would
    have reported the price columns missing forever — including after the
    migration landed — and the -110 fallback would have looked like correct
    behaviour. Caught only by probing a column known to exist
    (`close_total`) and getting False. Any fail-closed guard needs a
    positive control, or it cannot be distinguished from a broken one.
    """
    ck = (table, col)
    if ck in _COLCHECK:
        return _COLCHECK[ck]

    # ══ 2026-11-20 · ASK FOR THE COLUMN LIST, NOT FOUR 400s ══
    # The probe itself is right and stays: it removes the ordering
    # dependency between a SQL paste and a deploy. What was wrong is that
    # it asked ONE COLUMN AT A TIME, so every column a sport does not have
    # cost a 400. Four price columns across five sports is 20 requests per
    # run, 15 of them failures, and daily_card runs ~14 times a day.
    #
    # Measured in Andy's postgres logs on 2026-11-20, a 57-minute window:
    # ~109 of ~115 errors were `42703 column does not exist`, and the
    # biggest single contributor was this block of 4 columns x 4 tables
    # repeating five times. On a 262 MB instance already spending 149s of
    # every 300s checkpointing, those round-trips compete for the
    # connections the app needs -- the day PostgREST stopped answering
    # inside Cloudflare's 20s budget and the app served 522.
    #
    # `select=*&limit=1` returns one row whose KEYS are the full column
    # list, so one SUCCESSFUL request answers all four questions and logs
    # nothing. Cached per table.
    cols = _table_columns(table)
    if cols is not None:
        ok = col in cols
        _COLCHECK[ck] = ok
        return ok

    # Fall back to the single-column probe when the column list is
    # unavailable -- an EMPTY table returns no row and therefore no keys,
    # which says nothing about the schema and must not be read as "absent"
    # ([[feedback_select_star_before_concluding_absent]]).
    try:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                         params={'select': col, 'limit': 1}, timeout=15)
        ok = r.status_code == 200
    except Exception as e:
        print(f'  ⚠ column probe failed for {table}.{col}: {e}')
        ok = False
    _COLCHECK[ck] = ok
    return ok


#: table -> frozenset of column names, or None when it could not be
#: determined. None is NOT "no columns": it means fall back to probing.
_TABLECOLS: dict = {}


def _table_columns(table: str):
    """Every column on `table`, from one `select=*&limit=1`.

    Returns None — never an empty set — when the answer is unknown, so a
    caller cannot mistake "I could not tell" for "the column is absent".
    That distinction is the whole reason the 2026-10-01 NameError bug was
    invisible: a fail-closed guard with no positive control reads exactly
    like a working one.
    """
    if table in _TABLECOLS:
        return _TABLECOLS[table]
    out = None
    try:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                         params={'select': '*', 'limit': 1}, timeout=15)
        if r.status_code == 200:
            body = r.json()
            if isinstance(body, list) and body and isinstance(body[0], dict):
                out = frozenset(body[0].keys())
    except Exception as e:                                 # noqa: BLE001
        print(f'  ⚠ column list failed for {table}: {e}')
    _TABLECOLS[table] = out
    return out


def _side_price(res: dict, ctx: dict, keys: dict, side: str, market: str):
    """American price for the picked side of an rl/total bet, or None.

    2026-10-01. Returns None (caller falls back to -110) whenever the sport's
    migration hasn't landed - keys carries no entry - or the book didn't quote
    that side. None means UNKNOWN, never "it was -110".

    == 2026-12-03 . B296 . THE PRICE IS NOT ALWAYS ON THE RESULTS ROW ==
    This read the results table only, and NCAAB keeps its spread and total
    prices on the CONTEXT row: close_spread_home_price and friends are 100%
    filled there for December and absent from ncaab_game_results entirely.
    So every NCAAB side was graded at an assumed -110 while the real price
    sat one table over - 0 of 141 priced, publishing roi=+1.46. A flat price
    has already inverted a record here twice
    (feedback_a_flat_price_assumption_inverts_a_record, B294).
    Results first (NHL carries its own columns), then context.
    """
    which = {
        ('spread', 'HOME'):  'spread_home_price',
        ('spread', 'AWAY'):  'spread_away_price',
        ('total',  'OVER'):  'total_over_price',
        ('total',  'UNDER'): 'total_under_price',
    }.get((market, side))
    if not which:
        return None
    col = keys.get(which)
    if col and res.get(col) is not None:
        return res.get(col)
    ccol = keys.get('ctx_' + which)
    if ccol and (ctx or {}).get(ccol) is not None:
        return ctx.get(ccol)
    return None


def _pick_generic_sides(sport: str, ctx_table: str, res_table: str,
                         result_key_map: dict = None,
                         skip_game=None) -> list[dict]:
    """2026-09-09 UNIFORM sides picker for all sports.

    Root fix for Receipts inconsistency — MLB had no {sport}_sides
    surface, NCAAF had ncaaf_sides, others had nothing. Result:
    Receipts couldn't consistently show "engine record for sport X"
    because the surface didn't exist for most sports.

    This helper grades every primary_play from the sport's game_context
    against its results table. Follows the ncaaf_sides pattern.

    Args:
        sport:       'MLB' | 'NFL' | 'NBA' | 'NHL' | 'NCAAB' | 'UFC'
        ctx_table:   e.g. 'mlb_game_context'
        res_table:   e.g. 'mlb_game_results'
        result_key_map: optional overrides for columns in res_table
                        (some sports use win/loss vs home_win)

    Filters: tier in PRIME/STRONG/LEAN. Skips COVERAGE/PASS/SKIP.
    Payout: flat -110 unless res table has close ML odds (future work).
    """
    # ══ 2026-10-01 · ML MUST NOT BE PRICED AT -110 ══
    # The docstring below still says "flat -110 unless res table has close ML
    # odds (future work)". Every results table HAS carried close ML the whole
    # time; nothing was blocking this but the lookup.
    #
    # It is not a rounding issue. NHL's published sides record is 100% moneyline
    # (88 of 88 publishable picks), and 9/30's two LEAN plays were COL -180 and
    # PHI -130. Priced flat they read 1-1 / -0.09u; priced honestly COL returns
    # +0.556 on a win, so the same 1-1 is -0.444u. A heavy favourite that wins
    # half its games LOSES money, and flat -110 reports that as break-even —
    # the exact artifact that made NCAAF COVERAGE look like a 60% winner
    # (project_ncaaf_ml_path_is_the_leak_930) and the reason
    # project_sharp_money_football_opposite_930 says never grade ML at -110.
    #
    # COLUMN NAMES DIVERGE AND THAT IS THE TRAP: MLB and NCAAB spell it
    # home_ml_close / away_ml_close; NFL, NCAAF, NHL and NBA spell it
    # close_home_ml / close_away_ml. NCAAB carries BOTH. Defaulting to the
    # majority spelling and overriding MLB through the existing result_key_map
    # keeps this in one place instead of per-sport branching.
    keys = {
        'home_win': 'home_win',
        'spread_result': 'spread_result',
        'total_result': 'total_result',
        'home_ml': 'close_home_ml',
        'away_ml': 'close_away_ml',
        **(result_key_map or {}),
    }
    # 2026-09-11 game_id-mismatch fix. NFL (and any sport with divergent
    # id conventions between game_context and game_results) had
    # res_map.get(ctx.game_id) always return None because ctx uses the
    # Odds API hash while results use schedule format. Every non-MLB
    # sport's sides surface silently reported 0 graded picks since
    # launch. Fix: join by (away_team, home_team, week_bucket) tuple
    # instead of raw game_id. MLB and NCAAF (whose game_id conventions
    # already match across their two tables) stay compatible because
    # the tuple is unique per matchup+week regardless.
    ctx_url = (f'{SB}/rest/v1/{ctx_table}'
               f'?select=game_id,game_date,away_team,home_team,primary_play&primary_play=not.is.null')
    # ══ 2026-10-01 · PROBE, DON'T ASSUME, THE PRICE COLUMNS ══
    # Only NHL has spread/total price columns today (20261001a). Hardcoding
    # them into the select would 400 for every other sport, and because the
    # fetch now RAISES on failure that would blank each sport's sides record
    # until its own migration landed — an ordering dependency between a SQL
    # paste and a deploy. Probing removes it: each sport picks the columns up
    # by itself the moment they exist, in either order.
    _price_cols = {
        'spread_home_price': f'close_{_mkt(sport)}_home_price',
        'spread_away_price': f'close_{_mkt(sport)}_away_price',
        'total_over_price':  'close_total_over_price',
        'total_under_price': 'close_total_under_price',
    }
    for _logical, _col in _price_cols.items():
        if _col not in keys and _column_exists(res_table, _col):
            keys[_logical] = _col
    _price_sel = ''.join(f',{keys[k]}' for k in _price_cols if k in keys)
    # ...and probe the CONTEXT table for the same four (B296). NCAAB keeps
    # them there, not on its results row, so every NCAAB side graded at an
    # assumed -110 while the real price sat one table over. Probed rather
    # than hardcoded for the same reason as above: a column that does not
    # exist 400s the whole sport's record until its migration lands.
    for _logical, _col in _price_cols.items():
        if _column_exists(ctx_table, _col):
            keys['ctx_' + _logical] = _col
    _ctx_price_sel = ''.join(f",{keys['ctx_' + k]}" for k in _price_cols
                             if ('ctx_' + k) in keys)
    if _ctx_price_sel:
        ctx_url = ctx_url.replace('&primary_play=not.is.null',
                                  _ctx_price_sel + '&primary_play=not.is.null')
    res_url = (f'{SB}/rest/v1/{res_table}'
               f'?select=game_id,game_date,away_team,home_team,'
               f'{keys["home_win"]},{keys["spread_result"]},{keys["total_result"]},'
               f'{keys["home_ml"]},{keys["away_ml"]}{_price_sel}')
    # 2026-09-30: these two used to `return []` on a fetch failure, which made
    # a broken query indistinguishable from a sport that genuinely has no graded
    # picks. That ambiguity is why the stale-row prune below could not be
    # written safely — clearing on empty would have destroyed good records every
    # time a query hiccupped. Raising lets build_rows tell the two apart.
    try:
        ctx_rows = list(_paged(ctx_url))
    except Exception as e:
        raise RuntimeError(f'{sport} ctx fetch failed: {e}') from e
    try:
        res_rows = list(_paged(res_url))
    except Exception as e:
        raise RuntimeError(f'{sport} results fetch failed: {e}') from e

    def _week_bucket(dstr):
        try:
            d = dt.date.fromisoformat(dstr)
        except Exception:
            return ''
        # Snap to most-recent Thursday (NFL) or use date as-is for
        # sports without a Thu-based week (still gives a stable
        # per-day bucket since same-day rematches don't happen).
        if sport in ('NFL', 'NCAAF'):
            return (d - dt.timedelta(days=(d.weekday() - 3 + 7) % 7)).isoformat()
        return d.isoformat()

    res_map = {}
    for r in res_rows:
        if not isinstance(r, dict): continue
        key = (r.get('away_team'), r.get('home_team'),
               _week_bucket(r.get('game_date') or ''))
        # Prefer the row with actual scores over a schedule-only skeleton
        existing = res_map.get(key)
        if existing is None or (existing.get(keys['home_win']) is None
                                and r.get(keys['home_win']) is not None):
            res_map[key] = r
    out = []
    skipped_pre = 0
    ml_priced = 0        # graded off a real moneyline price
    ml_flat = 0          # fell back to -110 because no price was available
    nonml_priced = 0     # rl/total graded off a real price
    nonml_flat = 0       # rl/total fell back to -110
    for c in ctx_rows:
        # 2026-09-30: sport-specific exclusion, currently NHL preseason. Applied
        # BEFORE the tier filter so the count below reports every excluded game,
        # not only the ones that would have graded.
        if skip_game is not None and skip_game(c.get('game_id')):
            skipped_pre += 1
            continue
        pp = c.get('primary_play') or {}
        if not isinstance(pp, dict): continue
        tier = (pp.get('tier') or '').upper()
        if tier not in ('PRIME', 'STRONG', 'LEAN'):
            continue
        key = (c.get('away_team'), c.get('home_team'),
               _week_bucket(c.get('game_date') or ''))
        res = res_map.get(key)
        if not res: continue
        ptype = (pp.get('type') or '').lower()
        side  = (pp.get('side') or '').upper()
        cls = None
        payout = 0.909            # -110, correct for rl/spread/total
        priced = False            # True only when a REAL price was found
        if ptype == 'ml':
            hw = res.get(keys['home_win'])
            if hw is None: continue
            cls = 'win' if ((side == 'HOME' and hw) or (side == 'AWAY' and not hw)) else 'loss'
            # Prefer the price AT PICK TIME — that is the price we actually
            # published and carries no look-ahead. Fall back to the close,
            # which is the standard benchmark, and only then to -110.
            # _ml_price_at_pick coverage measured 2026-10-01: MLB 0/72,
            # NFL 8/95, NCAAF 29/63, NHL 12/88 — so the close carries most of
            # this and the at-pick price is the exception, not the rule.
            px = pp.get('_ml_price_at_pick')
            if px is None:
                px = res.get(keys['home_ml'] if side == 'HOME' else keys['away_ml'])
            if px is None:
                ml_flat += 1
            else:
                ml_priced += 1
                priced = True
                payout = _american_win_payout(px)
        elif ptype in ('rl', 'spread'):
            sr = (res.get(keys['spread_result']) or '').lower()
            if sr == 'push': cls = 'push'
            elif sr == 'home_covered': cls = 'win' if side == 'HOME' else 'loss'
            elif sr == 'away_covered': cls = 'win' if side == 'AWAY' else 'loss'
            else: continue
            # ══ 2026-10-01 · AN NHL PUCK LINE IS NOT -110 ══
            # -110 is close enough for a football spread. It is nowhere near an
            # NHL puck line: measured off 27 live boards this date, taking +1.5
            # ran a MEDIAN of -216 (range -276..-126, breakeven 68.4%) while
            # laying -1.5 paid +177 (breakeven 36.1%). Grading both at -110
            # makes a 72% +1.5 winner look like a monster and a 36% -1.5 bet
            # look like a disaster, when the two are nearly the same edge.
            # Priced only where the column exists (NHL today), else -110.
            px = _side_price(res, c, keys, side, 'spread')
            if px is None:
                nonml_flat += 1
            else:
                nonml_priced += 1
                priced = True
                payout = _american_win_payout(px)
        elif ptype == 'total':
            tr = (res.get(keys['total_result']) or '').lower()
            if tr == 'push': cls = 'push'
            elif tr == 'over':  cls = 'win' if side == 'OVER' else 'loss'
            elif tr == 'under': cls = 'win' if side == 'UNDER' else 'loss'
            else: continue
            # Totals DO sit near -110 (measured -110 both ways, breakeven
            # 52.4%), so this changes little — but it removes the assumption.
            px = _side_price(res, c, keys, side, 'total')
            if px is None:
                nonml_flat += 1
            else:
                nonml_priced += 1
                priced = True
                payout = _american_win_payout(px)
        else:
            continue
        try: d = dt.date.fromisoformat(c['game_date'])
        except Exception: continue
        out.append({'sport': sport, 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': payout, 'priced': priced})
    if skipped_pre:
        print(f'  {sport} sides: excluded {skipped_pre} preseason game(s) '
              f'from the published record')
    if ml_priced or ml_flat:
        print(f'  {sport} sides: {ml_priced} ML graded on a real price, '
              f'{ml_flat} fell back to -110')
    if nonml_priced or nonml_flat:
        print(f'  {sport} sides: {nonml_priced} rl/total graded on a real '
              f'price, {nonml_flat} fell back to -110')
    return out


def pick_mlb_sides() -> list[dict]:
    """MLB full engine sides record — every graded primary_play, all tiers.
    Complements 'sharp' (PRIME/STRONG only) and 'sharp_card' (curated slice)."""
    # MLB spells the closing moneyline home_ml_close / away_ml_close, where
    # every other sport uses close_home_ml / close_away_ml. Without this
    # override the select 400s and the whole surface raises.
    return _pick_generic_sides('MLB', 'mlb_game_context', 'mlb_game_results',
                               result_key_map={'home_ml': 'home_ml_close',
                                               'away_ml': 'away_ml_close'})


def pick_nfl_sides() -> list[dict]:
    return _pick_generic_sides('NFL', 'nfl_game_context', 'nfl_game_results')


def pick_nba_sides() -> list[dict]:
    return _pick_generic_sides('NBA', 'nba_game_context', 'nba_game_results')


def pick_nhl_sides() -> list[dict]:
    # skip_game excludes PRESEASON — see _is_nhl_preseason. Without it the
    # published NHL record was 100% preseason.
    return _pick_generic_sides('NHL', 'nhl_game_context', 'nhl_game_results',
                               skip_game=_is_nhl_preseason)


def pick_ncaab_sides() -> list[dict]:
    # ══ 2026-12-03 · B296 · THE DEFAULT ML SPELLING IS EMPTY FOR NCAAB ══
    # The shared default is close_home_ml / close_away_ml, and on
    # ncaab_game_results those two are filled on 0 of 1,728 rows. The
    # populated spelling is home_ml_close / away_ml_close (1,249 of 1,728).
    # So every NCAAB moneyline read NULL and fell back to -110 -- a second,
    # independent cause of B296 alongside the prices living on the context
    # row. The context table carries BOTH spellings, which is what made the
    # shared comment say NCAAB does; the results table does not.
    return _pick_generic_sides(
        'NCAAB', 'ncaab_game_context', 'ncaab_game_results',
        result_key_map={'home_ml': 'home_ml_close',
                        'away_ml': 'away_ml_close'})


def pick_ufc_sides() -> list[dict]:
    """UFC winner-pick surface — ufc_picks has recommended_side + winner_actual
    inline (no separate results table). PRIME/STRONG/LEAN tiers only, matching
    the mlb_sides pattern. Payout flat -110 like other sides."""
    url = (f'{SB}/rest/v1/ufc_picks'
           f'?select=event_date,tier_winner,recommended_side,winner_actual'
           f'&winner_actual=not.is.null')
    try:
        rows = list(_paged(url))
    except Exception:
        return []
    out = []
    for r in rows:
        t = (r.get('tier_winner') or '').upper()
        if t not in ('PRIME', 'STRONG', 'LEAN'): continue
        rs = r.get('recommended_side')
        wa = r.get('winner_actual')
        if not rs or not wa: continue
        try: d = dt.date.fromisoformat(r['event_date'])
        except Exception: continue
        cls = 'win' if rs.lower() == wa.lower() else 'loss'
        out.append({'sport': 'UFC', 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': 0.909})
    return out


# ══ SHARP LEGACY CUTOVER (2026-10-05, Andy's call) ══
# Andy: "I dont care about unverifiable ... what counts is verifiable record
# from here on out but changing the record by 30 units is unsat. I want the
# record to reflect the +100ish unit that users have seen all week."
#
# WHAT ACTUALLY HAPPENED, so nobody re-derives the wrong lesson later. The
# all-time Sharp figure did not fall because we lost. It fell because the
# METHOD changed underneath it on 10-04:
#
#   old  agg_sharp_card                 jerry_cache.sharp_card_{date}, flat -110
#   new  agg_sharp_card_from_receipts   public_receipts, the REAL price
#
# Flat -110 pays every win 0.909 units. The Sharp ships a lot of MLB
# favourites, and a -200 favourite pays 0.50 — so every favourite win was
# credited with up to 80% more than it actually returned. The receipt number
# is the honest one and it is LOWER. Measured:
#
#   legacy era  08-20..09-02  169-119-1  +32.22u   (cache, flat -110)
#   receipt era 09-03..10-04  333-234-1  +19.74u   (receipts, real prices)
#
# Rewriting published history onto the lower basis made a methodology change
# look to paying users like a 30-unit losing day, which is the one thing it
# definitely was not.
#
# So: history is FROZEN at what was published, and everything after the
# cutover is receipt-verified. The frozen figure is the MLB slice exactly as
# the shipped app displayed it on 10-04, recorded in app/index.tsx:
#
#     MLB 455-297-9, +110.73u, +14.7%
#
# HONESTY CONDITIONS, non-negotiable:
#   * the frozen portion is flat-priced and therefore OVERSTATES. It must
#     never be cited as proven edge or quoted as an ROI we achieved.
#   * basis='legacy_flat_110' is stamped on every frozen pick so the two eras
#     can always be separated again.
#   * only MLB is frozen, because MLB is the only slice the shipped app has
#     ever shown as the headline. NCAAF/NFL/NHL keep their receipt-based
#     history untouched, which puts ALL near +96u.
# Set SHARP_LEGACY_FREEZE = False to return to a single receipt-only basis.
#
# ══ 2026-10-23 · FLIPPED TO False, ON ANDY'S EXPLICIT CALL ═════════════════
# Andy: "For the sharp record i want the sides and props record to match the
# overall, that's what i want, so if changing it does that cool."
#
# It is the only way to get it. The frozen block is a single aggregate with NO
# leg-level detail, so it cannot be split into sides and props — while the
# freeze was on, sides+props could never equal the headline BY CONSTRUCTION,
# no matter how the splitter was written.
#
# Measured cost of the flip, before making it:
#     freeze ON   530-384-10   58.0%   +81.21u   ROI +8.89%
#     freeze OFF  543-402-3    57.5%   +36.77u   ROI +3.20%
# The W-L barely moves. What halves is units/ROI — exactly as the note above
# predicts, because the frozen era was priced flat -110 and overstated every
# favourite win. We are not reporting a worse record; we are reporting the
# same record at the real prices.
#
# This also satisfies the HONESTY CONDITIONS above by removing the thing they
# were protecting against: there is no longer a flat-priced portion that
# "must never be cited as proven edge."
# ══════════════════════════════════════════════════════════════════════════
# ══ 2026-10-24 · BACK TO True. THE TRADE-OFF WAS NEVER REAL ══════════════
# Andy: "I literally asked yetseday to juts ensue the record mathced between
# overla dnd side andprop not change the units" -- and "anybody keeping up
# wihtt hat would see a hige red flags".
#
# Both correct. He authorised the IDENTITY (overall == sides + props). Turning
# the freeze off also moved the published headline from +81.21u to +36.77u,
# which is a change to the record users track, and it was never asked for. The
# cost was measured BEFORE the change and written into the comment below
# instead of being put in front of him while he was deciding.
#
# The justification for the flip was that the frozen block "is a single
# aggregate with NO leg-level detail, so it cannot be split into sides and
# props -- while the freeze was on, sides+props could never equal the headline
# BY CONSTRUCTION". That is FALSE, and checking it took one query:
# daily_surface_records carries legs on 119 of 119 pre-cutover day-rows --
# 1,931 legs with types (prop 1240, ml 338, game 169, total 128, rl 56).
#
# So the identity and the units were never in conflict. split_sharp_card_
# record.py now reconciles its buckets to the headline explicitly, so
# sides+props == overall holds for ANY basis instead of only when the basis
# happens to agree. The honesty conditions above still bind: the frozen
# portion is flat-priced, it OVERSTATES, and it must never be cited as proven
# edge or quoted as an ROI we achieved.
# ══ 2026-10-24 · BACK TO False. I WAS WRONG TWICE; THE TRADE-OFF IS REAL ══
# I set this to True believing the note above was mistaken. It was not, and
# the correction matters more than the original claim.
#
# What I checked: daily_surface_records carries legs on 119 of 119
# pre-cutover day-rows -- 1,931 of them, typed (prop 1240, ml 338, game 169,
# total 128, rl 56). I concluded the frozen block therefore COULD be split and
# that Andy was never facing a trade-off between the units and the identity.
#
# What I failed to check: whether those legs SUM TO the frozen constant. They
# do not, and not by a little. With the freeze on:
#     headline (frozen constant + receipt era)   531-384-10   +81.72u
#     legs the splitter can actually find        313-261-2    -23.45u
# ~218 picks of the frozen MLB aggregate (455-297-9) have no corresponding
# legs. So the frozen number is a DIFFERENT POPULATION from the legs, not the
# same population on a different basis -- which is exactly what the original
# note said, and why sides+props cannot equal the headline while it is on.
#
# Legs existing was necessary for the split, not sufficient. Finding them and
# stopping there is the same error as reading a column's fill rate and
# calling it wired.
#
# So the conflict is genuine and it is ANDY'S CALL, not a bug to code around:
#   freeze OFF  543-402-3  +36.77u  ROI +3.20%  -- identity HOLDS, real prices
#   freeze ON   530-384-10 +81.21u  ROI +8.89%  -- identity CANNOT hold
# Left OFF because that is the only self-consistent published state: with it
# on, the card shows a headline its own breakdown contradicts, which is the
# complaint split_sharp_card_record.py exists to answer.
# ══ 2026-10-24 · ON, AND IT STAYS ON. ANDY'S EXPLICIT DIRECTIVE ══════════
# "the units need to make sense for what they ahve ebeen since launch,
#  ddudcting 30+ units overnight with no epxlaination is fucking unsat ...
#  It slosers users trust, and it makes it seem liek eveythign we do is
#  smoke and mirrors"  /  "THIS CANNOT STAY THE FUCKING SAME"
#
# The published headline must stay continuous with what subscribers have
# tracked since launch. A 44-unit overnight drop with no on-screen
# explanation is a trust event, and it is worse than carrying a basis that
# overstates: the overstatement is disclosed and stable, while the drop reads
# as either a catastrophic day or a fabrication.
#
# I flipped this off on 10-23 to deliver the sides+props identity and did not
# put the unit cost in front of him while he was deciding. That was the
# error; this is the correction.
#
# The cost stays documented, not hidden:
#   freeze ON   530-384-10  +81.21u  ROI +8.89%
#   freeze OFF  543-402-3   +36.77u  ROI +3.20%
# The W-L is nearly identical. The gap is pricing: the pre-10-04 era is flat
# -110, which credits a -200 favourite win 0.909u when it returned 0.50u.
#
# HONESTY CONDITIONS, binding: the frozen portion OVERSTATES,
# basis='legacy_flat_110' stays stamped on every frozen pick, and this figure
# is never cited as proven edge or quoted as an ROI we achieved.
#
# The frozen block is a DIFFERENT POPULATION from the leg detail (~218 of its
# 761 picks have no legs), so sides+props cannot be derived from legs alone.
# split_sharp_card_record.py allocates the frozen residual across the two
# buckets by the observed leg composition of that same era, so the breakdown
# adds up to the headline instead of visibly contradicting it. That
# allocation is an ESTIMATE and is labelled as one in the stored rows.
SHARP_LEGACY_FREEZE = True
SHARP_LEGACY_CUTOVER = dt.date(2026, 10, 4)      # inclusive last legacy day
#: Where the frozen block is DATED. It represents 08-20..10-04 history, and
#: dating it on the cutover put all 761 of its picks inside the recent
#: windows: with the freeze on, mtd read 508-360-10 for October when
#: October's real receipt record is 59-67-1, and d30 read 512-373-10. A
#: pre-launch aggregate reported as this month's performance is a
#: fabrication a subscriber can catch by counting the slate.
#: Dating it at the ERA START keeps it in epoch/lifetime (where it belongs,
#: and where Andy needs the launch-continuous total) and out of d7/d30/mtd,
#: which then show the receipt era at real prices.
SHARP_LEGACY_ERA_START = dt.date(2026, 8, 20)
SHARP_LEGACY_FROZEN = {'MLB': (455, 297, 9, 110.73)}


def _pick_game_read(market: str) -> list[dict]:
    """The per-game READ on game detail, split BY MARKET. One market per call.

    ══ 2026-11-29 · ONE POOLED ROW HID TWO SURFACES THAT DISAGREE ══════════
    `pick_game_read` above already measures this surface (B74a, 2026-10-10)
    and is not being replaced — it stays exactly as it is. What it cannot do
    is answer the question Andy asked on 11-28, because of two choices in it:

      1. IT POOLS EVERY MARKET into one row per sport. Measured separately on
         NCAAB public_receipts, PRICED rows only, the halves point opposite
         ways at nearly identical hit rates:

             NCAAB  game_read  total   53.8%  n=249  ROI  +2.72%
             NCAAB  game_read  ml      54.1%  n=294  ROI -13.08%
             NCAAB  game_read  rl      48.6%  n=144  ROI  -7.24%

         The ML read clears the -110 break-even on volume and still loses
         13%, because it is all chalk at real prices. It is how
         `Southern Illinois ML, conviction 72` at -270 became a parlay leg.
         Pooled, these cancel ([[feedback_one_weight_cannot_carry_two_markets]]).

      2. IT GRADES EVERYTHING AT A FLAT -110, and says so: "pick_odds exists
         but is sparse on this surface, and assuming a price we do not have
         is exactly the B73c mistake." That reasoning is sound for a totals
         read, where -110 IS the posted price. It is not sound for a
         moneyline: an ML at -270 scored as -110 is credited 0.909u per win
         instead of 0.370u
         ([[feedback_an_unpriced_moneyline_rate_is_not_a_record]]). Measured,
         the same NCAAB ml rows read:

             priced at the posted odds   54.1%  n=294  ROI -13.08%
             graded at a flat -110       64.7%  n=408  ROI +23.52%

         A 36-point ROI swing, and the flat-110 version is the one the app
         has been showing. The pooled NCAAB `game_read` row reads +9.49% on
         n=884 while EVERY market inside it is negative or barely positive.

    So this picker is the PRICED, PER-MARKET view, and the two coexist: the
    pooled flat-110 row keeps the larger denominator, this one keeps the real
    price. Anyone comparing them must expect different n — stated here
    because two records for one surface is otherwise a drift bug
    ([[feedback_two_writers_two_words_for_a_flip]]).

    PRICED ROWS ONLY, and the drop count is printed every run. 148 of the ml
    rows and 391 of the total rows carry no `pick_odds`; they are reported
    and excluded rather than assigned a price that was never posted. That is
    why game_read_total is materially smaller than the pooled surface.

    `surface` is free text and the primary key is (sport, surface,
    window_key), so `game_read_ml` / `game_read_total` need no migration.

    COVERAGE IS KEPT HERE, deliberately, against this module's own rule that
    "coverage stubs never counted". That rule is right for a published-pick
    surface, where COVERAGE means the engine declined and counting it would
    invent a record for a bet nobody was offered. A game read is different:
    it is a per-game informational read, app/index.tsx states "COVERAGE is
    not a publishable tier", and on this surface COVERAGE is not a rejected
    play — it IS the population. `pick_game_read` already makes the same
    choice by not filtering on tier.

    conviction 0 IS still excluded: that is a withdrawal, not a low score
    ([[feedback_conviction_zero_is_a_withdrawal_not_a_low_score]]). On this
    surface that exclusion matters more than usual — the 27 withdrawn NCAAB
    ml rows went **26-1 (96.3%)**, so leaving them in lifts the pooled hit
    rate on a population the engine had explicitly declined.

    Preseason is excluded through the shared `_is_preseason` gate, same as
    `pick_game_read` — 24 NFL game_read rows were preseason.
    """
    url = (f'{SB}/rest/v1/public_receipts'
           f'?surface=eq.game_read&market=eq.{market}'
           f'&result=in.(Win,Loss,Push,WIN,LOSS,PUSH)'
           f'&select=id,sport,game_date,market,tier,conviction,pick_odds,result'
           # OFFSET paging with no ORDER BY can repeat or skip a row
           # ([[feedback_offset_paging_on_a_nonunique_key_fabricates]]).
           f'&order=id.asc')
    out: list[dict] = []
    no_price = withdrawn = preseason = 0
    try:
        rows = list(_paged(url))
    except Exception as e:                                     # noqa: BLE001
        print(f'  ⚠ game_read_{market}: fetch failed ({type(e).__name__}) — '
              f'emitting no rows rather than a partial record')
        return []
    for r in rows:
        cls = _classify(r.get('result'))
        if cls is None:
            continue
        try:
            if r.get('conviction') is not None and float(r['conviction']) <= 0:
                withdrawn += 1
                continue
        except (TypeError, ValueError):
            pass
        if r.get('pick_odds') is None:
            no_price += 1
            continue
        sport = str(r.get('sport') or '').upper()
        if not sport:
            continue
        try:
            d = dt.date.fromisoformat(str(r['game_date'])[:10])
        except Exception:
            continue
        if _is_preseason(sport, d):
            preseason += 1
            continue
        out.append({'sport': sport, 'date': d,
                    'result': cls, 'stake': 1.0,
                    'payout': _american_win_payout(r.get('pick_odds'))})
    if no_price or withdrawn or preseason:
        print(f'  game_read_{market}: {len(out)} priced+graded · '
              f'{no_price} dropped for no price · '
              f'{withdrawn} withdrawn (conviction 0) · '
              f'{preseason} preseason')
    return out


def pick_game_read_ml() -> list[dict]:
    return _pick_game_read('ml')


def pick_game_read_total() -> list[dict]:
    return _pick_game_read('total')


def pick_game_read_rl() -> list[dict]:
    return _pick_game_read('rl')


def pick_game_read_spread() -> list[dict]:
    return _pick_game_read('spread')


def pick_sharp_card() -> list[dict]:
    """Sharp Card composite (sides + props combined) — reads directly from
    daily_surface_records.sharp_card, the authoritative per-day rollup
    written by aggregate_daily_records.agg_sharp_card (which now sources
    from jerry_cache.sharp_card_YYYY-MM-DD, source of truth for what
    actually shipped).

    2026-09-05 NEW surface. App should read surface_records.sharp_card
    for the Sharp Card record display — this row = single source of
    truth that reconciles across Receipts + Steam Room + rollups.
    Prior split (surface_records.sharp + .prop combined at read time)
    always risked drift.
    """
    url = (f'{SB}/rest/v1/daily_surface_records'
           f'?surface=eq.sharp_card'
           f'&select=sport,record_date,wins,losses,pushes,units_bet,units_won,pick_count'
           f'&order=record_date.desc')
    out = []
    for r in _paged(url):
        try:
            d = dt.date.fromisoformat(r['record_date'])
        except Exception:
            continue
        if d < SHARP_RECORD_EPOCH: continue
        sp = (r.get('sport') or 'MLB').upper()
        # ══ 2026-10-05: THE DOUBLE COUNT ══
        # aggregate_daily_records writes BOTH a per-sport row AND an 'ALL'
        # rollup row per date. This loop took every row with
        # surface=sharp_card regardless of sport, so on any date carrying
        # both, every pick was counted TWICE — once in its sport, once in ALL.
        #
        # It stayed invisible while no ALL rows existed. Backfilling 35 days
        # on 10-04 created 31 of them and the published all-time record jumped
        # to a population that never happened:
        #
        #     per-sport rows only   502-351-2   +53.96u
        #     ALL rows only         333-232-1   +21.74u   (== receipts)
        #     summed, i.e. shipped  835-583-3   +75.70u   <- wrong
        #
        # _aggregate below builds its own ALL rollup from the per-sport
        # entries, so the ALL rows must be skipped here, not summed.
        if sp == 'ALL':
            continue
        # Frozen sports contribute a fixed block for everything up to the
        # cutover (emitted after this loop), so their daily rows inside that
        # window must not be counted a second time.
        if (SHARP_LEGACY_FREEZE and sp in SHARP_LEGACY_FROZEN
                and d <= SHARP_LEGACY_CUTOVER):
            continue
        # Emit one entry per (win, loss, push) so the aggregator's
        # bucket-into-window logic (in _aggregate) sees individual picks.
        # units are already computed at day-level — divide evenly across picks
        # for accurate window rollup.
        w = r.get('wins') or 0
        l = r.get('losses') or 0
        p_ = r.get('pushes') or 0
        n = w + l + p_
        if n == 0: continue
        # Emit synthetic per-pick rows preserving day-level unit totals
        # by attaching the units_won proportionally.
        won = float(r.get('units_won') or 0)
        # Aggregator math (see _aggregate below):
        #   units += stake*payout  on 'win'
        #   units -= stake         on 'loss'
        # Losses are already -stake, so per-win payout must total (won + l)
        # to leave the day at exactly `won` net units. Emit w win rows with
        # payout=(won+l)/w and l loss rows with stake=1.
        per_win_payout = (won + l) / w if w > 0 else 0
        for _ in range(w):
            out.append({'sport': sp, 'date': d, 'result': 'win',
                        'stake': 1.0, 'payout': per_win_payout})
        for _ in range(l):
            out.append({'sport': sp, 'date': d, 'result': 'loss',
                        'stake': 1.0, 'payout': 0.909})
        for _ in range(p_):
            out.append({'sport': sp, 'date': d, 'result': 'push',
                        'stake': 1.0, 'payout': 0.909})

    if SHARP_LEGACY_FREEZE:
        # The frozen pre-cutover block, emitted as synthetic picks dated ON
        # the cutover using the same payout trick as above so every window
        # rollup lands on exactly the published unit total.
        for sp, (w, l, p_, won) in SHARP_LEGACY_FROZEN.items():
            if w <= 0:
                continue
            per_win = (won + l) / w
            for _ in range(w):
                out.append({'sport': sp, 'date': SHARP_LEGACY_ERA_START,
                            'result': 'win', 'stake': 1.0, 'payout': per_win,
                            'basis': 'legacy_flat_110'})
            for _ in range(l):
                out.append({'sport': sp, 'date': SHARP_LEGACY_ERA_START,
                            'result': 'loss', 'stake': 1.0, 'payout': 0.909,
                            'basis': 'legacy_flat_110'})
            for _ in range(p_):
                out.append({'sport': sp, 'date': SHARP_LEGACY_ERA_START,
                            'result': 'push', 'stake': 1.0, 'payout': 0.909,
                            'basis': 'legacy_flat_110'})
    return out


def _pick_prop_tier(tier_filter: str) -> list[dict]:
    """2026-09-09: tier-specific prop picker for LEAN/COVERAGE surfaces.

    Mirrors pick_prop() but with tier=in.({tier_filter}) instead of
    hard-coded PRIME/STRONG. Root fix for "Receipts LEAN props 0-0" bug —
    surface_records had no rollup for non-PRIME prop tiers even though
    result column populates for all tiers.

    2026-09-17: apply current ban policy (prop_ban_policy.is_banned_mlb_prop)
    so historical rollups reflect the pool users can actually see today.
    Without this filter, surface_records.prop_prime included ~1,075 wins
    from batter families that were briefly un-banned then re-banned — a
    published stat off this rollup would misrepresent the current product.
    Voids already excluded via _classify returning None for non-W/L/P.
    """
    from datetime import date as _date_cls
    _CUTOVER = _date_cls.fromisoformat('2026-08-31')
    out = []
    # 2026-09-08 lifetime lower bound to prevent 57014 statement timeout.
    _LIFETIME_LOWER = '2024-01-01'
    # Import ban policy once — falls back to no-filter if module missing
    # (backward-compat for older environments).
    try:
        from prop_ban_policy import is_banned_mlb_prop
    except ImportError:
        is_banned_mlb_prop = lambda pt, tier=None: False
    # 2026-10-02: NHL/NBA added here too. This is the picker that feeds the
    # tier-specific surfaces, and prop_coverage is the ONLY one NHL can reach
    # today — every nhl_pipeline_props row is tier='COVERAGE', so pick_prop()
    # above (PRIME/STRONG only) correctly yields nothing for it.
    for tbl, sport in [('mlb_pipeline_props', 'MLB'), ('nfl_pipeline_props', 'NFL'),
                       ('nhl_pipeline_props', 'NHL'), ('nba_pipeline_props', 'NBA')]:
        url = (f'{SB}/rest/v1/{tbl}'
               f'?select=game_date,result,tier,conviction,direction,prop_type,book_over_odds,book_under_odds'
               f',player_lookback_updated_at'
               f'&result=not.is.null&tier=in.({tier_filter})'
               f'&game_date=gte.{_LIFETIME_LOWER}'
               f'&order=game_date.desc')
        try:
            for r in _paged(url):
                cls = _classify(r.get('result'))
                if cls is None: continue
                # 2026-10-02: preseason graded for modelling, not counted here.
                if _is_preseason(sport, r.get('game_date')): continue
                # 2026-10-03 L5 leak quarantine — see _prop_lookback_leaked.
                if _prop_lookback_leaked(r): continue
                # 2026-09-17 apply prop-family ban policy so historical
                # rollups match the pool users see today (see docstring).
                if sport == 'MLB' and is_banned_mlb_prop(r.get('prop_type'), r.get('tier')):
                    continue
                try:
                    d = dt.date.fromisoformat(r['game_date'])
                except Exception:
                    continue
                direction = (r.get('direction') or '').lower()
                odds_val = r.get('book_over_odds') if direction == 'over' else r.get('book_under_odds')
                if odds_val is not None:
                    try:
                        oi = int(odds_val)
                        if oi < -300 or oi > 150: continue
                    except (TypeError, ValueError):
                        pass
                stake = 1.0  # LEAN/COVERAGE flat 1u
                if odds_val is None:
                    payout = 0.909  # flat -110 fallback
                else:
                    try:
                        oi = int(odds_val)
                        payout = (oi / 100.0) if oi > 0 else (100.0 / abs(oi))
                    except (TypeError, ValueError):
                        payout = 0.909
                out.append({'sport': sport, 'date': d, 'result': cls,
                            'stake': stake, 'payout': payout})
        except Exception:
            continue
    return out


def pick_prop_lean() -> list[dict]:
    """LEAN-tier prop rollup — separate surface from PRIME."""
    return _pick_prop_tier('LEAN')


def pick_prop_strong() -> list[dict]:
    """STRONG-tier prop rollup — between PRIME and LEAN.

    Legacy 'prop' surface bundles PRIME+STRONG. Splitting STRONG out
    so Receipts can show tier-by-tier without recomputing.
    """
    return _pick_prop_tier('STRONG')


def pick_prop_prime() -> list[dict]:
    """PRIME-tier-only prop rollup — the sharpest bucket.

    Complements legacy 'prop' surface (PRIME+STRONG combined) with a
    pure PRIME cut. Lets Receipts show 'PRIME props' as its own line.
    """
    return _pick_prop_tier('PRIME')


def pick_prop_coverage() -> list[dict]:
    """COVERAGE-tier prop rollup — separate surface from PRIME/LEAN."""
    return _pick_prop_tier('COVERAGE')


def pick_prop_jerry() -> list[dict]:
    """Prop Jerry's per-prop read — graded, published, and rolled up by nothing.

    ══ 2026-12-14 · B370 · THE B74a PATTERN ON A SECOND SURFACE ═══════════
    Found while checking whether the B369 grade corrections moved a
    user-visible number. They did not, because there was no aggregate to
    move: `surface_records` held **0 rows** for `prop_jerry` across every
    sport, because it was never in SURFACES — while `public_receipts` held
    82,662 non-null prop_jerry rows, 9,248 of them classifiable win/loss.
    Exactly what B74a fixed for `game_read`: "the record already existed and
    was already graded — it was simply never rolled up". `pick_game_read`'s
    own docstring still lists prop_jerry among the 34 surfaces
    surface_records supposedly held, which had stopped being true.

    Reads `public_receipts` rather than re-deriving from `prop_jerry_reads`,
    for the same reason pick_game_read does: receipts are the FROZEN
    published claim, and re-deriving risks grading a different pick than the
    one that shipped.

    ── FOUR GATES, AND THEY DECIDE THE WHOLE NUMBER ──────────────────────
    Measured 2026-12-14 (2026-07-31 → 2026-12-13), cumulative:

        all classifiable          5027-4221  54.4%  -162.86u  -1.76%
        drop tier=SKIP   (-950)   4657-3641  56.1%   +95.14u  +1.15%
        drop conviction=0(-993)   4174-3131  57.1%  +122.59u  +1.68%
        drop PASS        (-205)   4077-3023  57.4%  +149.26u  +2.10%
        drop out-of-band (-314)   3835-2951  56.5%  +139.73u  +2.06%

    **Dropping SKIP alone moves units from -162.86u to +95.14u**, so a naive
    rollup of everything graded would have published a losing record for a
    winning surface. Each gate is the same one this file already applies
    elsewhere, not a filter invented to flatter the number:

    1. `tier='SKIP'` — 950 rows at **370-580 (38.9%)**. A SKIP is a prop the
       system decided NOT to play; it is not a published claim. 242 of them
       even carry `audit.call_verdict='PASS'`.
    2. `conviction=0` — withdrawn, the same treatment pick_game_read gives
       ("withdrawn (conviction 0)" in its own tally).
    3. `audit.call_verdict='PASS'` — a PASS is not a bet. See
       feedback_no_action_means_pass_not_a_failed_grade: PASS grades to
       NO_ACTION, which `_classify` drops anyway. The 205 that survive to
       here carry a real Win/Loss on a PASS read, which is itself an
       inconsistency worth chasing — gated out rather than counted.
    4. Odds outside **[-300, +150]** — the published prop band
       (feedback_prop_jerry_odds), identical to the `_pick_prop_tier` gate.

    PRESEASON excluded via the shared `_is_preseason` gate, same as
    pick_game_read and pick_sweat_card.

    ── UNITS ARE NOT APPROXIMATE HERE ────────────────────────────────────
    Unlike pick_sweat_card (35% price coverage, mixed basis), **6,679 of
    6,786 rows carry a real pick_odds (98.4%)**, so units are computed at
    each row's own price with the -110 default on 107 rows only. The hit
    rate and the units are both trustworthy on this surface.

    ── DELIBERATELY NOT MERGED WITH prop_prime/strong/lean/coverage ──────
    Those read `<sport>_pipeline_props` by tier — the raw prop board. This is
    Jerry's READ of a prop. Two different claims on two different
    denominators, and conflating them is the sweat_card-vs-The Sharp mistake
    in a new place (feedback_sweat_card_vs_sharp_card).

    ── READ THE PER-SPORT SPLIT, NOT THE POOLED LINE ─────────────────────
    Pooled 3835-2951 (56.5%) hides that the two sports disagree sharply:
    MLB 2305-1479 = **60.9%, +256.33u**; NFL 1524-1467 = **51.0%, -116.44u**.
    NBA is 6-5 (n=11) and is below the n>=30 reporting gate — present in the
    rollup, not a number to quote.
    """
    url = (f'{SB}/rest/v1/public_receipts'
           f'?select=sport,game_date,result,pick_odds,tier,conviction,audit'
           f'&surface=eq.prop_jerry&result=not.is.null')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls not in ('win', 'loss', 'push'):
            continue
        # Gate 1 — a SKIP is not a published claim (370-580 = 38.9%).
        if str(r.get('tier') or '').upper() == 'SKIP':
            continue
        # Gate 2 — conviction 0 is withdrawn, as in pick_game_read.
        try:
            if int(r.get('conviction') or 0) == 0:
                continue
        except (TypeError, ValueError):
            continue
        # Gate 3 — a PASS is not a bet.
        audit = r.get('audit') if isinstance(r.get('audit'), dict) else {}
        if str(audit.get('call_verdict') or '').upper() == 'PASS':
            continue
        sport = str(r.get('sport') or '').upper()
        if not sport:
            continue
        try:
            d = dt.date.fromisoformat(str(r['game_date'])[:10])
        except Exception:
            continue
        if _is_preseason(sport, d):
            continue
        # Gate 4 — published prop odds band.
        odds = r.get('pick_odds')
        payout = 0.909
        if odds is not None:
            try:
                oi = int(odds)
            except (TypeError, ValueError):
                oi = None
            if oi is not None:
                if oi < -300 or oi > 150:
                    continue
                payout = _american_win_payout(oi)
        out.append({'sport': sport, 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': payout})
    return out


def pick_game_read() -> list[dict]:
    """Jerry's PER-GAME analysis — the read that publishes in game detail.

    ══ 2026-10-10 · B74a · THE ONE PUBLISHED SURFACE WITH NO SCOREBOARD ══
    Andy: "add to list adding to jerry recipet tab Jerry by game analysis
    record, anything that published in game detail across every sport".

    The record already existed and was already graded — it was simply never
    rolled up. surface_records held 293 rows across 34 surfaces (sharp_card,
    prop_jerry, potd, dawg, ledger, ladder, <sport>_sides, panel_consensus,
    prop_prime/strong/lean/coverage, model_*, voter_*) and NOT ONE game_read
    row. So nothing aggregated it, and the app had nothing to query:
    AdaptiveRecordChips, HomeStreakBanner and the Receipts surfaces all read
    surface_records.

    Reads public_receipts directly rather than re-deriving from jerry_reads.
    That is deliberate: public_receipts is the FROZEN published claim, and
    after B74b every gradeable game_read row is graded there (the grader's
    new game_context bridge resolved the 26 NFL rows whose game_id was in a
    different ID space). Re-deriving would risk grading a different pick than
    the one that shipped.

    DELIBERATELY NOT folded into the existing <sport>_sides surfaces. Those
    are the ENGINE's primary_play side picks; this is Jerry's read. Two
    different claims, and conflating them is the sweat_card-vs-sharp mistake
    (feedback_sweat_card_vs_sharp_card) in a new place.

    PRESEASON IS EXCLUDED via the shared _is_preseason gate. 24 NFL game_read
    rows were preseason (season_type=PRE, weeks 2-4) and are now VOID; this
    gate means that even if preseason rows arrive graded in future they never
    reach a published record — the lesson from
    project_nhl_preseason_record_930, where an NHL record turned out to be
    100% preseason.

    VOID and ungraded rows fall out naturally: _classify returns None for
    anything that is not win/loss/push.

    Payout is the flat -110 (0.909). public_receipts.pick_odds exists but is
    sparse on this surface, and assuming a price we do not have is exactly
    the B73c mistake — so the hit rate is the number to trust here and ROI
    should be read as an approximation.
    """
    url = (f'{SB}/rest/v1/public_receipts'
           f'?select=sport,game_date,result,market,pick_side'
           f'&surface=eq.game_read&result=not.is.null')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls not in ('win', 'loss', 'push'):
            continue
        sport = str(r.get('sport') or '').upper()
        if not sport:
            continue
        try:
            d = dt.date.fromisoformat(str(r['game_date'])[:10])
        except Exception:
            continue
        if _is_preseason(sport, d):
            continue
        out.append({'sport': sport, 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': 0.909})
    return out


def pick_sweat_card() -> list[dict]:
    """The Sweat Card (dashboard) — 988 graded picks with no record.

    ══ 2026-10-10 · B74d · Andy concurred with rolling this up ══
    Found by the B74d audit alongside game_read: graded and unrolled.
    public_receipts.surface='sweat_card' holds 1,056 rows, 988 graded, and
    surface_records had no sweat_card row — so the dashboard's own record
    existed pick-by-pick and was never summed. Measured before wiring:
    584-404 = 59.1%, MLB 935 / NCAAF 37 / NFL 16, 2026-05-22 onward.

    NOT the same surface as sharp_card and deliberately not merged with it.
    Sweat Card is the dashboard top-8; The Sharp is the Steam Room slate.
    Different denominators, different discipline — feedback_sweat_card_vs
    _sharp_card. pick_sharp_card above reads daily_surface_records; this
    reads public_receipts, because that is where the sweat_card claim was
    actually frozen at publish time.

    ⚠ UNITS ARE APPROXIMATE AND THE HIT RATE IS NOT. Only 350 of the 988
    graded picks carry pick_odds (35%). Real price is used where present and
    the -110 default where not, which means units_net is a MIXED BASIS.
    That is stated here rather than hidden because this file already records
    what happens when a price basis changes silently: switching The Sharp
    from flat -110 to real receipt prices on 10-04 moved all-time units from
    +32.22u to +19.74u, and "rewriting published history onto the lower basis
    made a methodology change look to paying users like a 30-unit losing
    day". Flat -110 pays every win 0.909 while a -200 favourite returns 0.50,
    and the Sweat Card ships MLB favourites — so a pure flat basis would
    OVERSTATE units by up to 80% on those wins.

    So: wins/losses/hit_rate are exact and complete; units_net is the best
    available estimate and improves as pick_odds coverage does. Not resolved
    by dropping the 65% unpriced rows, because that would silently shrink a
    published record from 988 picks to 350.

    Preseason excluded via the shared gate, same as pick_game_read.
    """
    url = (f'{SB}/rest/v1/public_receipts'
           f'?select=sport,game_date,result,pick_odds'
           f'&surface=eq.sweat_card&result=not.is.null')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls not in ('win', 'loss', 'push'):
            continue
        sport = str(r.get('sport') or '').upper()
        if not sport:
            continue
        try:
            d = dt.date.fromisoformat(str(r['game_date'])[:10])
        except Exception:
            continue
        if _is_preseason(sport, d):
            continue
        odds = r.get('pick_odds')
        payout = 0.909
        if odds is not None:
            try:
                payout = _american_win_payout(int(odds))
            except (TypeError, ValueError):
                payout = 0.909
        out.append({'sport': sport, 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': payout})
    return out


def pick_fade() -> list[dict]:
    """The Fade — plays that go AGAINST the public. See generate_the_fade.py.

    ══ 2026-10-19 · THIS REPLACES THE SPLIT ══
    ANDY, 10-01: "The Split needs to be reworked or changed ... the record on
    the split doesn't make any sense". ANDY, 10-19: "we discussed changin to
    the fade and strictly being plays passed through a filter of certain
    cirteria that is against the public, almost like the sharp set up wise ...
    and a running record like the sharp."

    The Split's record is BLANK today, exactly as predicted on 10-01:
    agg_split carries `if not mlb_gids: return []` and MLB has ended, so
    surface_records holds zero split surfaces.

    This reads public_receipts where surface='fade', the same way
    pick_game_read and pick_sweat_card read theirs - the frozen published
    claim, not a re-derivation. Re-deriving would risk grading a different
    play than the one that shipped.

    PAYOUT IS THE FLAT -110 (0.909) and that is correct here rather than a
    compromise: the surface is spreads and totals only, which are priced at
    about -110 on both sides. Moneylines are deliberately excluded from the
    surface itself, because there the breakeven moves with the public
    percentage - follow bets>=80 hits 70.1% against a 68.1% breakeven - so a
    flat payout would misstate them badly.

    PRESEASON excluded via the shared gate, per
    project_nhl_preseason_record_930.
    """
    url = (f'{SB}/rest/v1/public_receipts'
           f'?select=sport,game_date,result,market,pick_side'
           f'&surface=eq.fade&result=not.is.null')
    out = []
    for r in _paged(url):
        cls = _classify(r.get('result'))
        if cls not in ('win', 'loss', 'push'):
            continue
        sport = str(r.get('sport') or '').upper()
        if not sport:
            continue
        try:
            d = dt.date.fromisoformat(str(r['game_date'])[:10])
        except Exception:                                      # noqa: BLE001
            continue
        if _is_preseason(sport, d):
            continue
        out.append({'sport': sport, 'date': d, 'result': cls,
                    'stake': 1.0, 'payout': 0.909})
    return out


SURFACES = {
    'sharp':       pick_sharp,      # legacy — MLB sides only from primary_play
    # 2026-10-10 B74a — Jerry's per-game read, see pick_game_read
    'game_read':   pick_game_read,
    # 2026-10-10 B74d — the dashboard's own record, see pick_sweat_card.
    # daily_degen was found in the same audit and deliberately NOT added: it
    # is a 4-LEG PARLAY surface (25-119 = 17.4%) with ZERO prices on all 144
    # graded picks. A 4-leg parlay at ~52% legs hits ~7.3% naturally, so
    # 17.4% is beating that by a wide margin and could be strongly
    # profitable — but with no prices the honest number (ROI) cannot be
    # computed, and publishing "17.4%" beside surfaces at 55-60% would
    # misrepresent it badly. Andy's call: capture leg prices first. It has
    # also produced nothing since 2026-09-19.
    'sweat_card':  pick_sweat_card,
    # 2026-10-19 — The Fade replaces The Split. The Split's record is blank:
    # agg_split is MLB-only and MLB has ended. See pick_fade.
    'fade':        pick_fade,
    'prop':        pick_prop,       # legacy — props from mlb_pipeline_props
    'sharp_card':  pick_sharp_card, # 2026-09-05 authoritative combined (sides+props from cache)
    'ladder': pick_ladder,
    'ledger': pick_ledger,
    'potd':   pick_potd,
    'dawg':   pick_dawg,   # 2026-09-02: added per audit finding
    'ncaaf_sides': pick_ncaaf_sides,
    # 2026-09-09: per-tier prop rollups so Receipts can show each tier
    # separately. Legacy 'prop' surface bundles PRIME+STRONG; new surfaces
    # split them out so users see tier-by-tier records.
    'prop_prime':    pick_prop_prime,
    'prop_strong':   pick_prop_strong,
    'prop_lean':     pick_prop_lean,
    'prop_coverage': pick_prop_coverage,
    # 2026-12-14 B370 — Jerry's per-prop read, see pick_prop_jerry. Graded
    # and published since 07-31 with 0 surface_records rows until now.
    'prop_jerry':    pick_prop_jerry,
    # 2026-09-09 UNIFORM: <sport>_sides surface for every sport.
    # Fixes Receipts inconsistency (MLB had no mlb_sides, others had nothing).
    # Every sport now gets identical structure — Receipts renders same shape.
    # Pickers no-op gracefully when results/context tables don't exist.
    'mlb_sides':   pick_mlb_sides,
    'nfl_sides':   pick_nfl_sides,
    'nba_sides':   pick_nba_sides,
    'nhl_sides':   pick_nhl_sides,
    'ncaab_sides': pick_ncaab_sides,
    'ufc_sides':   pick_ufc_sides,
    # ══ 2026-11-29 · the per-game READ, split by market AND priced ════════
    # `game_read` above stays as it is: pooled across markets, flat -110.
    # These are the per-market view at the real posted price, because pooled
    # and flat-110 are exactly what hid NCAAB ml at 64.8%/-8.80% beside
    # total at 54.9%/+5.48%. See _pick_game_read for the full reasoning and
    # for why the denominators differ from the pooled row.
    'game_read_ml':     pick_game_read_ml,
    'game_read_total':  pick_game_read_total,
    'game_read_rl':     pick_game_read_rl,
    'game_read_spread': pick_game_read_spread,
}


# ─── aggregation ──────────────────────────────────────────────────────────────

def _aggregate(rows: Iterable[dict], sport: str, window: tuple[dt.date, dt.date]):
    start, end = window
    w = l = p = 0
    pw = pl = 0          # wins/losses graded on a REAL price (B296)
    units = 0.0
    last_date = None
    epoch_start = None
    for r in rows:
        if sport != 'ALL' and r['sport'] != sport: continue
        if r['date'] < start or r['date'] > end: continue
        if epoch_start is None or r['date'] < epoch_start:
            epoch_start = r['date']
        if last_date is None or r['date'] > last_date:
            last_date = r['date']
        # ══ 2026-12-03 · B296 · AN ASSUMED PRICE MUST NOT REACH THE ROI ══
        # A pick carries priced=False when no real price was found and the
        # caller fell back to -110. W-L and hit rate do not depend on a
        # price, so they count every pick; units and ROI count only the
        # priced ones, and roi_pct comes back None when none are priced.
        # NCAAB sides published roi=+1.46 off 0 of 141 real prices, and a
        # flat assumption has inverted a record here twice already.
        # Rows from surfaces that carry their own odds have no 'priced'
        # key and default to True, so nothing else moves.
        _priced = r.get('priced', True)
        if r['result'] == 'win':
            w += 1
            if _priced:
                pw += 1; units += r['stake'] * r['payout']
        elif r['result'] == 'loss':
            l += 1
            if _priced:
                pl += 1; units -= r['stake']
        elif r['result'] == 'push':
            p += 1
    total = w + l + p
    if total == 0:
        return None
    hit = (w / (w + l)) if (w + l) else None
    total_stake = sum(1.0 for _ in ())  # placeholder; risk sum happens inline
    # Compute total staked for ROI
    risk = 0.0
    for r in rows:
        if sport != 'ALL' and r['sport'] != sport: continue
        if r['date'] < start or r['date'] > end: continue
        if r['result'] in ('win', 'loss') and r.get('priced', True):
            risk += r['stake']
    roi = (units / risk * 100.0) if risk else None
    return {
        'wins': w, 'losses': l, 'pushes': p,
        # units_net is NOT NULL on this table, and it is already 0.0 when
        # nothing was priced because only priced picks move it. roi_pct is
        # nullable and is where 'no real price' is said.
        'units_net': round(units, 2),
        'picks_count': total,
        'priced_count': pw + pl,
        'hit_rate': round(hit, 3) if hit is not None else None,
        'roi_pct': round(roi, 2) if roi is not None else None,
        'epoch_start': _iso(epoch_start) if epoch_start else None,
        'last_pick_date': _iso(last_date) if last_date else None,
    }


def build_rows():
    """Returns (rows, computed_ok, run_started_at).

    computed_ok is the set of surfaces whose picker ran WITHOUT error — only
    those are safe to prune stale rows from. A surface whose picker raised is
    left completely alone, because an empty result there means "the query
    broke", not "there are no picks".

    run_started_at stamps every row from this run with ONE timestamp, so the
    prune can delete exactly the rows this run did not refresh.
    """
    today = _et_today()
    windows = _windows_today(today)
    run_started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    out_rows = []
    computed_ok = set()
    for surface_name, picker in SURFACES.items():
        try:
            rows = picker()
        except Exception as e:
            print(f'  {surface_name}: PICKER FAILED ({e}) — leaving existing '
                  f'rows untouched', file=sys.stderr)
            continue
        computed_ok.add(surface_name)
        print(f'  {surface_name}: {len(rows)} graded picks', file=sys.stderr)
        _scopes = (SPORTS + ['ALL']
                   + list(LEDGER_EXTRA_SCOPES.get(surface_name, ())))
        for sport in _scopes:
            for wname, wrange in windows.items():
                # ══ 2026-10-08 · A CROSS-SPORT SURFACE HAS NO PER-SPORT SPLIT ══
                # Andy: the app showed the Ledger as 1-0 / +1.15u for October
                # and it never moved, while the real record was 9-5 / +7.21u.
                #
                # Not a display bug and not a grading bug. ledger_snapshots IS
                # graded daily. The bug is this data model: a chalk parlay
                # DELIBERATELY combines legs across sports, so October's rows
                # carry sport_scope='MULTI'. _aggregate then matches none of
                # them to 'MLB', and the MLB row held the single MLB-only
                # parlay of the month — frozen at 1-0 by construction.
                #
                # "The MLB ledger record" is a CATEGORY ERROR. There is no
                # such thing, the same way there is no MLB-only record for a
                # two-sport parlay. Splitting this surface by sport invents a
                # dimension the product does not have, and whichever client
                # asks for a sport gets a number that is wrong by definition.
                #
                # So the fix is to remove the dimension, not to paper over the
                # read: a cross-sport surface reports its ALL aggregate under
                # every sport key. Same number whoever asks. This also means
                # the live v1.0.2 build — which hardcodes sport='MLB' because
                # it predates the RECORD_SCOPE change by six days — shows the
                # correct figure WITHOUT an App Store submission.
                agg = _aggregate(rows,
                                 'ALL' if surface_name in CROSS_SPORT_SURFACES
                                 else sport,
                                 wrange)
                if agg is None: continue
                out_rows.append({
                    'sport': sport, 'surface': surface_name, 'window_key': wname,
                    **agg,
                    'last_computed_at': run_started_at,
                })
    return out_rows, computed_ok, run_started_at


def upsert(rows: list[dict]):
    """Upsert into surface_records; PostgREST needs on-conflict spec."""
    if not rows: return
    # B296 adds priced_count. Drop it when the column is not there yet, so a
    # deploy that lands before 20261203b does not 400 and blank EVERY record
    # on EVERY surface - the same ordering dependency the price probe above
    # exists to avoid.
    if not _column_exists('surface_records', 'priced_count'):
        rows = [{k: v for k, v in r.items() if k != 'priced_count'}
                for r in rows]
    # PostgREST resolves ON CONFLICT via the composite PK when we set the header
    r = requests.post(
        f'{SB}/rest/v1/surface_records?on_conflict=sport,surface,window_key',
        headers={**H, 'Prefer': 'resolution=merge-duplicates,return=minimal'},
        json=rows, timeout=90,
    )
    if not r.ok:
        print(f'upsert failed: {r.status_code} {r.text[:400]}', file=sys.stderr)
        r.raise_for_status()


def prune_stale(computed_ok: set, run_started_at: str, dry_run: bool = False,
                would_write: list = None):
    """Delete rows this run did NOT refresh, for surfaces that computed cleanly.

    2026-09-30. WHY: upsert() returns early on an empty list and _aggregate()
    returns None for a window with no picks, so a surface or window that stops
    producing rows keeps publishing its last known record FOREVER. Measured that
    day, before this existed:

        NHL  nhl_sides        33-18 +12.0u "lifetime" — 100% preseason, and it
                              SURVIVED being excluded because the recompute
                              produced 0 rows and the old ones just stayed
        MLB  sharp_card_*     frozen at 09-24 for six days (separate cause —
                              its writer was never scheduled)
        NCAAF ledger d7       frozen 09-17
        NFL   potd   d7       frozen 09-19

    A frozen record is indistinguishable from a correct one on the surface that
    renders it, which is what makes it dangerous.

    SAFETY: only surfaces in computed_ok are pruned. A picker that raised is
    skipped entirely — otherwise a transient query failure would delete a real
    record, which is a far worse outcome than a stale one.
    """
    if not computed_ok:
        return
    # NOTE: the filter goes through requests' params, NOT f-stringed into the
    # URL. An ISO timestamp ends in '+00:00' and a raw '+' in a query string is
    # decoded as a SPACE, so the embedded version silently matched nothing and
    # the dry run printed an empty list that read like "nothing to prune".
    for surface in sorted(computed_ok):
        base = f'{SB}/rest/v1/surface_records'
        filt = {'surface': f'eq.{surface}',
                'last_computed_at': f'lt.{run_started_at}'}
        if dry_run:
            # A dry run writes nothing, so filtering on last_computed_at would
            # flag EVERY existing row as stale — an alarming and useless
            # preview. Compare against the keys this run WOULD write instead:
            # anything present for this surface but absent from that set is what
            # the live prune would actually remove.
            keep = {(r['sport'], r['surface'], r['window_key'])
                    for r in (would_write or []) if r['surface'] == surface}
            r = requests.get(base, headers=H,
                             params={'surface': f'eq.{surface}',
                                     'select': 'sport,surface,window_key'},
                             timeout=30)
            existing = r.json() if r.ok and isinstance(r.json(), list) else []
            for x in existing:
                if (x['sport'], x['surface'], x['window_key']) in keep:
                    continue
                print(f'  [DRY] would prune {x["sport"]:5s} {x["surface"]:18s} '
                      f'{x["window_key"]}', file=sys.stderr)
            continue
        r = requests.delete(base, headers={**H, 'Prefer': 'return=representation'},
                            params=filt, timeout=30)
        if r.ok:
            try:
                n = len(r.json()) if isinstance(r.json(), list) else 0
            except Exception:
                n = 0
            if n:
                print(f'  pruned {n} stale row(s) from {surface}', file=sys.stderr)
        else:
            print(f'  prune failed for {surface}: {r.status_code} '
                  f'{r.text[:160]}', file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--json', action='store_true', help='print rows as JSON')
    args = ap.parse_args()

    print(f'compute_surface_records @ {_et_today()} ET', file=sys.stderr)
    rows, computed_ok, run_started_at = build_rows()
    print(f'built {len(rows)} rows', file=sys.stderr)

    if args.json:
        import json
        print(json.dumps(rows, indent=2, default=str))

    if args.dry_run:
        # Preview a few for sanity
        for r in rows[:8]:
            print(f'  {r["sport"]:6s} {r["surface"]:6s} {r["window_key"]:8s}  '
                  f'{r["wins"]}-{r["losses"]}-{r["pushes"]}  '
                  f'{r["units_net"]:+.2f}u  hit={r["hit_rate"]}', file=sys.stderr)
        prune_stale(computed_ok, run_started_at, dry_run=True,
                    would_write=rows)
        return

    upsert(rows)
    print('surface_records upserted', file=sys.stderr)
    # Prune AFTER the upsert, so a row this run refreshed is never a prune
    # candidate. Ordering matters: pruning first would briefly empty a surface.
    prune_stale(computed_ok, run_started_at)


if __name__ == '__main__':
    main()
