"""Server-side Sharp Card item composer.

User directive (2026-09-03): "The idea was to minimize client side: hard
notes, things like pick generation. In theory not every user will have
the same sharp plays in sharp tab if done client side, right?"

CORRECT. Sharp Card item composition was client-side in fetchSharpTab
(app/index.tsx:8869-9133). This generator moves ALL of that logic
server-side: reads every sport context + MLB props + prop_playbook +
UFC jerry_reads, applies the same unit-sizing / juice-cap / odds-gate
rules, writes ONE cached output to jerry_cache.cache_key='sharp_card_{today}'.

App becomes a dumb renderer: fetch one row, .items[], done.

Every user sees the SAME Sharp Card because they read the SAME row.
Threshold changes = single Python commit, no App Store update.

CACHE SHAPE:
  {
    "items": [
      {sport, matchup, tier, pick, type, reason, odds, line, units,
       playbook_lifted?, _raw_prop_key?},
      ...
    ],
    "generated_at": ISO,
    "count": N,
    "config_version": "2026-09-03",
  }

USAGE:
  python generate_sharp_card.py           # publish for today
  python generate_sharp_card.py --dry-run # print, don't write
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from flip_markers import flip_record, was_flipped

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
K = os.environ['SUPABASE_KEY']
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass


# ═══════════════════════════════════════════════════════════════════════
# CONFIG — must stay in sync with prior app-side logic
# ═══════════════════════════════════════════════════════════════════════

CONFIG_VERSION = '2026-09-05'

# Feature flag: prop playbook tier lift. Kept false until 14d shadow validates.
PROP_PLAYBOOK_ENABLED = False

# ─── 2026-09-05 SHARP CARD DISCIPLINE FLAGS ────────────────────────────
# User directive 9/5: Sharp Card at 100+ items dilutes the "sharp" brand.
# Handicapper industry standard is 3-15 picks/day. Trim to that with a
# 3-flag combo. Each flag has a REVERT sha noted for rollback if the
# trimmed card underperforms the volume-heavy card in W-L / units.
#
# REVERT: to restore pre-9/5 volume-heavy behavior, flip these 3 flags:
#   FOOTBALL_INCLUDE_LEAN = True
#   FOOTBALL_CHALK_SPREAD_MAX_MAGNITUDE = None  (or set very high)
#   SHARP_CARD_ITEM_CAP = None  (uncap)
# Or revert at git: pre-discipline SHA was `e2e2dced`.

# (1) Drop LEAN-tier picks from football (NCAAF/NFL) sections. MLB
# still includes LEAN props (historically profitable). Football LEAN is
# noisier + more visible on Sat slate.
#
# ══ 2026-11-02 · MEASURED, AND THE STATED REASON DOES NOT HOLD ═════════
# "Football LEAN is noisier" was never measured. It is now, on every graded
# football receipt carrying a real price since 08-01, ROI at each row's own
# odds (_measure_side_cells_1102.py):
#
#     NCAAF rl    STRONG -13.9% n=117    LEAN  +0.3% n=91
#     NFL   rl    STRONG -60.4% n= 19    LEAN +14.6% n=30
#     NCAAF ml    STRONG  +2.8% n= 97    LEAN  -7.7% n=28
#     NFL   ml    STRONG +10.5% n= 14    LEAN -20.2% n= 9
#
# On football SPREADS, LEAN beats STRONG on both sports. On MONEYLINES it
# is the other way round. So this flag drops the better spread tier and
# keeps the worse one — the tier inversion, applied as a publishing rule.
#
# IT IS STILL False, and this is the important part: that does NOT make
# football LEAN spreads a buy. NFL rl LEAN is n=30 with one split half at
# n=8, and NCAAF rl LEAN FAILS the split-half test (early +3.0% n=48, late
# -2.7% n=43). Football spreads are not profitable at ANY tier; flipping
# this flag would publish more of a measured-negative population to fill a
# tab. A dark Steam Room is a product problem, not a reason to bet.
#
# The Sunday fix is to give The Sharp football content that DOES measure
# positive — the allowlisted prop cells in _compose_non_mlb_props (R140),
# and the fade, which runs 26-12 / +30.3% on football spreads. Not a looser
# tier gate (feedback_dont_fade_prime_on_pattern_alone, and the standing
# rule that a slope is not a betting rule).
FOOTBALL_INCLUDE_LEAN = False

# (2) Fade the "chalky STRONG" trap — football STRONG picks where spread
# magnitude > this AND ML worse than the juice cap. Common Alabama -32
# / BYU -51 body-bag pattern where public loves the chalk but sharp
# fades. Set to None to disable.
FOOTBALL_CHALK_SPREAD_MAX_MAGNITUDE = 20   # points
FOOTBALL_CHALK_ML_JUICE_MAX = -1500        # if picked ML <= this, cap it

# (3) Total items cap. Uses PER-SPORT quotas so NCAAF picks don't get
# fully evicted by MLB PRIME abundance on Sat slates. Overflow beyond
# the quota drops by tier priority (LEAN first, then STRONG).
# Historical volume was 100+; new cap ~50 balances "sharp discipline"
# with "cross-sport coverage on Sat when 4 sports are live."
# ══ 2026-11-04 · ANDY SET THE BAND: "The Sharp should be like 3-5 every
# day." Measured over the prior 30 days it was in that band on only 13,
# sat at 0 on two, and emitted **29 on 2026-10-24** — the old cap of 36
# was never a product constraint, it was a backstop.
#
# So the cap is the top of the band and there is now a FLOOR as well.
# Change these two numbers to re-tune; nothing else needs touching.
SHARP_CARD_TARGET_MIN = 3
SHARP_CARD_ITEM_CAP = 5

# (4) 2026-09-06 juice cap on SOLE game picks (all sports). ML picks
# juicier than this get auto-swapped to the spread side of the same
# game so users don't stake 2u to win 0.5u on -400 chalk. Ledger
# (chalk parlays, teasers) intentionally keeps heavier chalks — the
# compounding math on a 3-leg parlay of -300 legs still pays +170,
# so a juiced fav is fine as a parlay leg, not as a sole play.
SOLE_PICK_ML_JUICE_MAX = -200

#: Does a POSITIVE close_spread mean the HOME team is favoured?
#:
#: == 2026-10-30 . THE JUICE SWAP ASSUMED ONE CONVENTION FOR EVERY SPORT =
#: The swap below converted an over-juiced ML into a spread with
#:     spread_line = -sp if side == 'HOME' else sp
#: and a comment asserting close_spread is "away-perspective (positive =
#: home favored)". That is the MLB/NFL convention. NCAAF, NBA and NCAAB
#: store the OPPOSITE sign, so on those sports the swap published the
#: pick-side line with its sign inverted -- Iowa St. would have shipped as
#: "+13.5" when the real line is -13.5. It only surfaced now because NCAAB
#: had no prices at all until tonight, so the swap could never fire.
#:
#: Base table is consistency_watchdog._CLOSE_HOME_POSITIVE, the proven one.
#: NCAAB is added here on direct evidence rather than inference: across all
#: 7 priced games the sign of close_spread agreed with the MONEYLINE about
#: which side is favoured 7 of 7 (ncaab_odds_pull keeps the Odds API home
#: sign, where a home favourite is negative). It belongs in the watchdog
#: table too, but that is a live CRITICAL detector and promoting it there
#: is a separate, reviewed change.
#:
#: A sport ABSENT here is SKIPPED, never guessed. Both sign bugs this repo
#: has shipped came from guessing (feedback_edge_formula_sign_audit).
try:
    from consistency_watchdog import _CLOSE_HOME_POSITIVE as _CHP_BASE
    _CLOSE_HOME_POSITIVE_SWAP = {**_CHP_BASE, "NCAAB": False}
except Exception:                                          # noqa: BLE001
    _CLOSE_HOME_POSITIVE_SWAP = {"NFL": True, "NCAAF": False,
                                 "NBA": False, "MLB": False,
                                 "NCAAB": False}
LEDGER_ML_JUICE_MAX    = -450  # ledger-only; documented for the composer that builds parlays
# 2026-09-11 TIGHTER CAPS. Prior 25/12/10/10 quotas + 50 global produced
# 46-item cards on active MLB days (see 9/11: 13 MLB sides + 32 MLB
# props + 1 NCAAF). User feedback: "46 plays is alot for the sharp" —
# curation failure. A user opening Sharp Card should see 15-20 real
# edges, not scroll a 46-pick backlog. Tighter caps rely on the existing
# tier-sort (PRIME first) to keep the deck loaded with high-conviction
# picks. STRONG picks still get a slot when PRIMEs don't fill the quota.
# Post-launch v2 (option 2 from user discussion): explicit PRIME-first
# rule that drops STRONGs entirely when PRIMEs exceed quota — deferred
# because on quiet slates it could produce a 2-3 item card.
SHARP_CARD_PER_SPORT_MAX = {
    'MLB':   15,   # daily bread — was 25
    'NCAAF': 20,   # Sat slate — 5 throttled the flips to a trickle (10-24)
    'NFL':   5,    # Sun slate — was 10
    'NCAAB': 5,    # was 10
    'NBA':   3,    # was 8
    'NHL':   3,    # was 8
    'UFC':   3,    # was 5 per-card
}

# 2026-09-17 MLB MARKET SPLIT (Andy audit: "if PRIME props doing so well
# why not more prime props in sharp?"). MLB sides run 45-55% hit rate at
# -110 juice — losing money. MLB PRIME props run 79-84% hit rate — real
# +EV even at prop juice. Data-driven allocation weights toward props.
#
# 30d surface_records:
#   MLB `prop`  MTD: 79% hit / +533u / +34% ROI (n=1554)
#   MLB `sharp` MTD: 51% hit / -10.37u / -5.58% ROI (n=193) — bleeding
#
# Reserving 10 of MLB's 15 slots for props (was implicit split ~6:9 by
# conviction sort, which favored sides when tiers matched). Sides get
# up to 5 slots — enough coverage for the day's clear game leans without
# loading the deck with juice traps.
#
# When props are short (early season / thin slate), unused prop slots
# spill to sides so total MLB output isn't reduced.
SHARP_CARD_MLB_PROPS_TARGET = 10
SHARP_CARD_MLB_SIDES_TARGET = 5

# 2026-09-09 COLD-STREAK AUTO-TIGHTENING (user directive from surface walkthrough).
# When Sharp Card is running cold, publish a smaller + higher-conviction deck.
# Read 7-day rolling hit rate from daily_surface_records.sharp_card; if
# < COLD_HIT_RATE_THRESHOLD over N>=COLD_MIN_SAMPLE plays, enter cold-mode:
#   • Cap total items at COLD_ITEM_CAP (from SHARP_CARD_ITEM_CAP)
#     2026-11-14: this line used to read "50 → 15". Both numbers are
#     stale — Andy set the band to 3-5 on 11-04, so the cap is 5 and
#     COLD_ITEM_CAP is the floor, 3. A comment quoting a config value
#     goes wrong the first time the value moves; read the constant.
#   • Tag the card with cold_state='cold' so app renders warning banner
# Auto-normalizes when 7d rolling ≥ WARM_HIT_RATE_THRESHOLD.
COLD_LOOKBACK_DAYS = 7
COLD_MIN_SAMPLE = 15         # need at least 15 plays to trust the sample
COLD_HIT_RATE_THRESHOLD = 0.50   # < 50% = cold
WARM_HIT_RATE_THRESHOLD = 0.55   # ≥ 55% = normal
# Cold mode tightens to the FLOOR, not to a separate larger number:
# the band is the product, and a cold streak is the last time to be
# publishing five.
COLD_ITEM_CAP = SHARP_CARD_TARGET_MIN
COLD_TIER_FILTER = {'PRIME', 'STRONG'}   # cold-mode: drop LEAN

_SPORT_PRIORITY = {'MLB': 0, 'NCAAF': 1, 'NFL': 2, 'NCAAB': 3, 'NBA': 4, 'NHL': 5, 'UFC': 6}
_TIER_PRIORITY = {'PRIME': 0, 'STRONG': 1, 'LEAN': 2}


def _compute_sharp_cold_state() -> dict:
    """Return {state, hit_rate, sample, window_start, window_end, message}.

    Reads last 7 days of daily_surface_records for surface='sharp_card',
    combines W+L across all sports (pushes excluded from rate denom).
    Returns state='cold' | 'warming' | 'normal' + rationale.

    Non-fatal: if the read fails or sample too small, returns state='normal'
    so the card publishes at full volume — better to over-publish than
    silently kill the card on a data hiccup.
    """
    from datetime import date as _date, timedelta as _td
    end = _date.today()
    start = end - _td(days=COLD_LOOKBACK_DAYS)
    try:
        r = requests.get(f'{SB}/rest/v1/daily_surface_records', headers=H_READ,
            params={'surface': 'eq.sharp_card',
                    'record_date': f'gte.{start.isoformat()}',
                    'select': 'record_date,sport,wins,losses,pushes,pick_count'},
            timeout=15)
        if r.status_code != 200:
            return {'state': 'normal', 'reason': f'lookup failed ({r.status_code})',
                    'hit_rate': None, 'sample': 0}
        rows = r.json() or []
    except Exception as e:
        return {'state': 'normal', 'reason': f'exception {e!r}',
                'hit_rate': None, 'sample': 0}
    total_w = sum(int(r.get('wins') or 0) for r in rows)
    total_l = sum(int(r.get('losses') or 0) for r in rows)
    total_p = sum(int(r.get('pushes') or 0) for r in rows)
    decisions = total_w + total_l  # pushes exclude from rate
    if decisions < COLD_MIN_SAMPLE:
        return {'state': 'normal', 'reason': f'insufficient sample n={decisions}',
                'hit_rate': None, 'sample': decisions}
    hit_rate = total_w / decisions
    if hit_rate < COLD_HIT_RATE_THRESHOLD:
        state = 'cold'
    elif hit_rate < WARM_HIT_RATE_THRESHOLD:
        state = 'warming'
    else:
        state = 'normal'
    return {
        'state': state,
        'hit_rate': round(hit_rate, 3),
        'sample': decisions,
        'wins': total_w, 'losses': total_l, 'pushes': total_p,
        'window_start': start.isoformat(),
        'window_end': end.isoformat(),
        'message': (
            f'🥶 Cold streak — tightening filters ({total_w}-{total_l} last 7 days)'
            if state == 'cold' else
            f'⚠ Warming up — cautious volume ({total_w}-{total_l} last 7 days)'
            if state == 'warming' else
            f'📈 Normal deck ({total_w}-{total_l} last 7 days)'
        ),
    }


def _today_et() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date().isoformat()


def _is_ps(tier: str | None) -> bool:
    return tier in ('PRIME', 'STRONG')


def _is_any_tier(tier: str | None) -> bool:
    return tier in ('PRIME', 'STRONG', 'LEAN')


def _resolve_tier(legacy: str | None, playbook: str | None,
                  playbook_side: str | None) -> str | None:
    """Match app resolveTier(). BACK-side lift only; FADE ignored."""
    if not PROP_PLAYBOOK_ENABLED:
        return legacy
    side = (playbook_side or 'BACK').upper()
    if side == 'FADE':
        return legacy
    rank = {'PRIME': 3, 'STRONG': 2, 'LEAN': 1}
    return playbook if rank.get(playbook or '', 0) > rank.get(legacy or '', 0) else legacy


# 2026-09-25 TIER-ORDERED SIZING. Was `2.0 if tier in (PRIME, STRONG) else 1.0`,
# which made unit size carry no information: 183 of 193 Sharp picks (94.8%) were
# 2.0u, PRIME and STRONG staked identically, and the 1.0 branch never fired
# because the Sharp card has effectively no LEAN. The 8 ones and 2 halves in
# that sample were juice-trap halvings, not sizing.
#
# Backtest, graded receipts carrying a tier and a price:
#     CURRENT       ROI +15.7%   (contaminated set, n=2094)
#     FLAT 1u       ROI +11.0%
#     ORDERED 3/2/1 ROI +18.7%
# and on the clean post-09-22 set, +12.4% / +12.7% / +14.0%.
#
# HONEST LIMIT: 98% of that history predates the L5 lookback-leak fix, which
# inflated PRIME props (76.3% pre-fix vs 66.7% after). The clean slice is 39
# graded picks — 30 PRIME, 9 STRONG, zero LEAN — which cannot settle a sizing
# question. Ordered 3/2/1 wins on both slices, so the DIRECTION is supported;
# the magnitudes are not yet earned.
#
# This raises max exposure 50% (2u -> 3u) on the top tier against n=30 of clean
# evidence. If that is too aggressive, 3.0/2.0/1.0 -> 2.0/1.5/1.0 keeps today's
# ceiling while still making the ladder informative — one-line change here.
# Revisit when ~150-200 clean graded picks exist (roughly two weeks at current
# volume) and size on measured inputs: directional edge and family record.
_TIER_UNITS = {'PRIME': 3.0, 'STRONG': 2.0, 'LEAN': 1.0}

# 2026-09-26 · STAKE FOLLOWS CONVICTION, NOT JUST THE TIER LABEL.
#
# Andy, looking at today's card: "everything says 3 units, have a feeling
# we are going to bleed in the sharp today — one was Maryland ML and they
# got beat 54-3."
#
# He is reading it correctly. Measured on the 09-26 card: 17 of 20 picks
# were PRIME and 16 of 20 were staked at the 3.0 maximum, so a PRIME at
# conviction 65 carried exactly the same stake as a PRIME at 91. At that
# rate the tier label has stopped discriminating and the ladder carries no
# information — every play is a max play.
#
# That is dangerous right now specifically because tier is NOT reliable:
# the same slate had props tiered PRIME at conviction 0 and 29. Flat-
# staking off a label that can be wrong is how a card bleeds.
#
# So the band still comes from the tier, but position WITHIN the band comes
# from conviction. A PRIME only earns the 3.0 ceiling near the top of its
# range. This is what the note above already called for — "size on
# measured inputs" — using the one measured input we have on every pick.
_TIER_UNIT_BAND = {
    # tier: (floor, ceiling, conviction that earns the floor, conv for ceiling)
    'PRIME':  (2.0, 3.0, 65, 90),
    'STRONG': (1.5, 2.0, 55, 75),
    'LEAN':   (1.0, 1.0, 0, 100),
}


def _units_for_tier(tier: str | None) -> float:
    return _TIER_UNITS.get(tier or '', 1.0)


def _units_for_tier_conv(tier: str | None, conviction: Any) -> float:
    """Tier sets the band; conviction sets the position inside it.

    Falls back to the flat tier stake when conviction is missing, so a
    pick we cannot size is never silently given the maximum.
    """
    band = _TIER_UNIT_BAND.get((tier or '').upper())
    if not band:
        return _units_for_tier(tier)
    lo, hi, c_lo, c_hi = band
    try:
        c = float(conviction)
    except (TypeError, ValueError):
        return lo          # unknown conviction sizes at the FLOOR, not the top
    if c <= c_lo:
        return lo
    if c >= c_hi:
        return hi
    frac = (c - c_lo) / float(c_hi - c_lo)
    return round(lo + frac * (hi - lo), 1)


def _units_for_pick(tier: str | None, type_: str | None, odds: Any,
                    side_price_american: Any = None,
                    prop_type: str | None = None,
                    conviction: Any = None) -> float:
    """Mirror app unitsForPick(). Returns unit stake or 0 for filtered picks."""
    base = _units_for_tier_conv(tier, conviction)
    if base == 0: return 0.0
    o = odds
    # Prop with no captured odds → skip
    is_prop_ctx = type_ == 'prop' or (type_ is None and prop_type)
    if o is None and is_prop_ctx: return 0.0
    # Prop hard gate: outside [-300, +150]
    if is_prop_ctx and o is not None:
        try:
            if float(o) < -300 or float(o) > 150: return 0.0
        except (TypeError, ValueError): return 0.0
    stake = base
    # Juice traps (any pick type)
    if o is not None:
        try:
            f = float(o)
            if f <= -250 or f >= 250: stake = stake / 2
        except (TypeError, ValueError): pass
    # ML regime traps
    if type_ == 'ml' and side_price_american is not None:
        try:
            ml = float(side_price_american)
            if ml <= -180 or ml >= 150: stake = stake / 2
        except (TypeError, ValueError): pass
    # Hits_over -200+ trap
    if prop_type and prop_type.lower() == 'hits_over' and o is not None:
        try:
            if float(o) <= -200: stake = stake / 2
        except (TypeError, ValueError): pass
    stake = max(0.0, min(base, round(stake * 2) / 2))
    return stake


def _prop_team_matches(player_team: str | None, matchup: str | None) -> bool:
    """Mirror app propTeamMatches(). Player_team must appear in matchup.

    2026-09-07 ROOT-CAUSE FIX: previously returned True when
    player_team was missing/UNKNOWN, on the theory that we shouldn't
    false-negative when team resolution was flaky. In practice this
    let orphan pitcher props through the composer — David Peterson
    (NYM) props stuck on the Cubs-vs-Brewers event because odds API
    mis-attached them; player_team='UNKNOWN' passed this gate → prop
    landed on The Sharp for a game the pitcher wasn't in. Flipped
    to REJECT unresolved-team props. Batter props are exempt because
    they arrive with team=None by design (enriched later via lineup
    attach step). Only PITCHER props are gated here — batter props
    reach this function only after their team was set upstream.
    """
    team = (player_team or '').strip().lower()
    if not team or team == 'unknown':
        return False
    m = (matchup or '').lower()
    if not m: return True
    short = team.split(' ')[-1] if team else ''
    if short == 'sox':  # Sox collision — require full name
        return team in m
    return short in m or team in m


# ─── 2026-09-06 PROP PUBLISHABILITY GATE ───────────────────────────────
# Universal helpers extracted to prop_publishability.py so every composer
# for every sport uses ONE source of truth. See that module for context
# and feedback_signal_gate_over_tier_906 memory.
from prop_publishability import (
    is_publishable as _is_prop_publishable,
    effective_tier as _effective_prop_tier,
)


# ═══════════════════════════════════════════════════════════════════════
# FETCH LAYER
# ═══════════════════════════════════════════════════════════════════════

def _get(url: str, params: dict = None, timeout: int = 30) -> list:
    try:
        r = requests.get(url, params=params, headers=H_READ, timeout=timeout)
        return r.json() if r.status_code == 200 else []
    except Exception as e:
        print(f'  ⚠ fetch failed: {url[:80]} — {e}')
        return []


# 2026-09-10 KICKOFF FILTER — added after user reported Sharp Card + Sweat
# Card still showing yesterday's NE @ SEA TNF picks on 9/10 morning. UTC-vs-ET
# crossover: kickoff was 00:20 UTC 9/10 (8:20 PM ET 9/9), so game_date=2026-09-10
# in the DB but the game was already played. Same class of bug as the POTD
# fix (jerry_anchor_potd.py 9/10). Filter out any game whose kickoff is
# already in the past (grace: 15 min for late lock windows).
def _future_only(rows: list, kickoff_col: str) -> list:
    """Drop any ctx row whose kickoff_col value is < now - 15min."""
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    now_utc = _dt.now(_tz.utc)
    cutoff = now_utc - _td(minutes=15)
    out = []
    dropped = 0
    for r in rows:
        ks = r.get(kickoff_col)
        if ks:
            try:
                ko = _dt.fromisoformat(str(ks).replace('Z','+00:00'))
                if ko.tzinfo is None: ko = ko.replace(tzinfo=_tz.utc)
                if ko < cutoff:
                    dropped += 1
                    continue
            except Exception: pass
        out.append(r)
    if dropped:
        print(f'  ⏭  kickoff filter dropped {dropped} already-played games')
    return out


def _fetch_all(today: str) -> dict:
    """One-shot fetch of every source, keyed for downstream composition."""
    out = {}
    # MLB doesn't need kickoff filter — game_date matches ET play date,
    # rarely crosses UTC midnight. Column commence_time isn't on
    # mlb_game_context anyway. Only NFL/NCAAF need the filter (TNF/MNF
    # kickoffs 8:20 PM ET = next-day UTC).
    out['mlb_ctx']   = _get(f'{SB}/rest/v1/mlb_game_context',
                            params={'select': 'game_id,home_team,away_team,primary_play,'
                                    'home_ml_close,away_ml_close,home_ml_odds,away_ml_odds,'
                                    'close_spread,close_total',
                                    'game_date': f'eq.{today}'})
    out['mlb_props'] = _get(f'{SB}/rest/v1/mlb_pipeline_props',
                            params={'select': 'player_name,player_team,matchup,prop_type,prop_line,'
                                    'direction,tier,conviction,refit_conviction,book_line,'
                                    'book_over_odds,book_under_odds,game_id,signals',
                                    'game_date': f'eq.{today}',
                                    'tier': 'in.(PRIME,STRONG,LEAN)'})
    # 2026-09-09 DEEP LOCK — via shared helper. Overlay prop_pick_snapshots
    # (source of truth once locked) onto live mlb_pipeline_props. See
    # prop_snapshot_overlay module docstring for full context. Every
    # composer that reads props uses this same helper so drift can't
    # differ between surfaces.
    try:
        from prop_snapshot_overlay import overlay_from_snapshots
        out['mlb_props'] = overlay_from_snapshots(out['mlb_props'], today, sport='MLB')
    except Exception:
        pass  # helper missing / snapshot fetch failed — fall through to live

    # 2026-09-17 SHARED POLICY via prop_ban_policy.py.
    from prop_ban_policy import filter_mlb_props
    _before = len(out['mlb_props'] or [])
    out['mlb_props'], _dropped = filter_mlb_props(out['mlb_props'] or [])
    if _dropped:
        print(f'  [sharp_card] ban filter dropped {_dropped} banned prop-family rows')
    # 2026-09-05 FIX: NCAAF/NFL use `close_home_ml`/`close_away_ml`; MLB
    # uses `home_ml_close`/`away_ml_close`. Prior version requested MLB
    # column names for every sport → PostgREST 400 → silent empty list →
    # zero NCAAF/NFL picks on Sharp Card despite PRIME/STRONG picks existing
    # in game_context. Sport-aware select fixes it. `_compose_other_sport_sides`
    # already reads either alias (`home_ml_close or home_ml_odds`).
    for sport, tbl in [('nfl','nfl_game_context'), ('ncaaf','ncaaf_game_context'),
                       ('ncaab','ncaab_game_context'), ('nba','nba_game_context'),
                       ('nhl','nhl_game_context')]:
        # 2026-09-08 SCHEMA DISPATCH — per-sport column names differ:
        #   NFL/NCAAF: close_home_ml + kickoff_utc
        #   NCAAB:     close_home_ml (no kickoff_utc column)
        #   NBA/NHL:   home_ml_close (no kickoff_utc column)
        # 2026-09-10a added kickoff_utc for football; landed 42703 errors
        # on NBA/NHL/NCAAB which don't have the column. Fix: dispatch per
        # sport, only include kickoff_utc for football (they're the only
        # ones with the "already played" stale-card bug). Basketball/hockey
        # tables also lack kickoff_utc — skip the future-only filter there.
        # 2026-09-13 FIX: SELECT was missing close_spread + close_total.
        # `_compose_other_sport_sides` reads close_spread for two decisions:
        #   1. chalky-STRONG fade (line 786): |spread| > 20 + juiced ML → drop
        #   2. sole-pick juice swap (line 809): ML < -300 → swap to spread
        # Without close_spread in the fetch, g.get('close_spread') returned
        # None on every football row, so the swap branch fell through to the
        # "no spread available → skip" `continue` — silently dropping every
        # heavy-fav ML pick. Root cause of missing PRIME/STRONG NFL picks on
        # Sharp Card 9/13 today: JAX (PRIME -470 ML), DET (STRONG -325 ML),
        # LAC (STRONG -500 ML) all invisible on the card despite valid
        # spreads of 8.5, 7.0, 9.5 respectively. Adding close_spread and
        # close_total fixes both discipline gates in one shot.
        if sport in ('nfl', 'ncaaf'):
            # 2026-09-13: added spread_anchor_weight for anchor-refuse gate
            # in _compose_other_sport_sides. Data (n=228, NCAAF 9/12): picks
            # with any anchor active hit 30% (12-28) — worse than random.
            # Refuse-anchored beats cap-to-LEAN because Sharp Card audience
            # is buying signal + FOOTBALL_INCLUDE_LEAN=False anyway; making
            # the drop explicit surfaces it in the discipline-drops log.
            cols = ('game_id,home_team,away_team,primary_play,'
                    'close_home_ml,close_away_ml,close_spread,close_total,'
                    # total_money_fade reads these two; a gate on an
                    # unselected column is a gate that always passes.
                    'projected_total,oddscrowd_snapshot,'
                    'spread_anchor_weight,'
                    # ══ 2026-11-08 · A GATE ON AN UNSELECTED COLUMN IS A
                    # GATE THAT ALWAYS PASSES. The coherence/side guards
                    # added to this composer today read projected_spread,
                    # and it was requested by NO branch of this select --
                    # so coherence_ok saw None, returned True by its own
                    # "convention unprovable, skip" rule, and the gate was
                    # dead on arrival. It let `Boston Celtics -12.5`
                    # through on the first run after being written.
                    #
                    # Probed one table at a time before adding (a single
                    # missing column 400s the WHOLE select and empties the
                    # sport): filled 13/13 NFL, 7/7 NBA, 6/6 NHL, 12/16
                    # NCAAB. NCAAF has no games today so it is unmeasured
                    # here, but the column answers 200.
                    'projected_spread,'
                    'kickoff_utc')
        elif sport == 'ncaab':
            cols = ('game_id,home_team,away_team,primary_play,'
                    'close_home_ml,close_away_ml,close_spread,close_total,'
                    # total_money_fade reads these two; a gate on an
                    # unselected column is a gate that always passes.
                    'projected_total,oddscrowd_snapshot,'
                    'projected_spread')
        elif sport == 'nhl':
            # ══ 2026-11-04 · THE PUCK-LINE PRICE WAS NEVER SELECTED ══════
            # NHL shared the NBA column list, so close_puckline_*_price
            # never arrived and every puck-line pick reached the composer
            # unpriced - receipt_invariants then refused it ("rl receipt
            # with no pick_odds") and the deck published ungradeable. Same
            # explicit-SELECT blank this block already documents twice
            # (close_home_ml in September, close_spread days later).
            #
            # NHL gets its own branch rather than joining the shared list:
            # nba_game_context has no puckline columns at all, and asking
            # for one is a 42703 that empties the whole sport.
            cols = ('game_id,home_team,away_team,primary_play,'
                    'home_ml_close,away_ml_close,close_spread,close_total,'
                    'projected_total,oddscrowd_snapshot,'
                    'projected_spread,'
                    'close_puckline,close_puckline_home,'
                    'close_puckline_home_price,close_puckline_away_price')
        else:  # nba
            cols = ('game_id,home_team,away_team,primary_play,'
                    'home_ml_close,away_ml_close,close_spread,close_total,'
                    'projected_total,oddscrowd_snapshot,'
                    'projected_spread')
        out[f'{sport}_ctx'] = _get(f'{SB}/rest/v1/{tbl}',
                                    params={'select': cols, 'game_date': f'eq.{today}'})
        # 2026-09-22 PRESEASON GATE (Andy directive: never bet preseason
        # hockey). NHL game_id encodes the game type in positions 4-5:
        #   01 = preseason   02 = regular season   03 = playoffs
        # Structural, so it needs no schedule lookup and no date maths
        # around a shifting opener.
        #
        # 9/22 shipped three 2-unit NHL PRESEASON moneylines on the Sharp
        # (Bruins / Sabres / Penguins), every one with odds=null because
        # no book prices these. Preseason hockey is close to unmodelable
        # — split squads, goalies rotating by period, starters playing a
        # single shift — and our own ratings are built from regular
        # season play, so the model has no business projecting it.
        if sport == 'nhl':
            _pre = [g for g in out['nhl_ctx']
                    if str(g.get('game_id') or '')[4:6] == '01']
            if _pre:
                out['nhl_ctx'] = [g for g in out['nhl_ctx']
                                  if str(g.get('game_id') or '')[4:6] != '01']
                print(f'  🚫 NHL preseason gate: dropped {len(_pre)} game(s) '
                      f'(game_id type 01) — not bettable')
        # Future-only filter only applies to football (only sports that ship
        # a kickoff_utc column — the NE@SEA stale-card bug was a football
        # cross-day-UTC issue that doesn't reproduce for NBA/NHL/NCAAB).
        if sport in ('nfl', 'ncaaf'):
            out[f'{sport}_ctx'] = _future_only(out[f'{sport}_ctx'], 'kickoff_utc')
    out['ufc_reads'] = _get(f'{SB}/rest/v1/jerry_reads',
                             params={'select': 'game_id,call_side,conviction,input_snapshot',
                                     'sport': 'eq.UFC',
                                     'game_date': f'eq.{today}',
                                     'call_market': 'eq.fight',
                                     'conviction': 'gte.55'})
    out['playbook']  = _get(f'{SB}/rest/v1/prop_playbook_decisions',
                             params={'select': 'player_name,prop_type,direction,prop_line,'
                                     'playbook_tier,playbook_side',
                                     'sport': 'eq.MLB',
                                     'game_date': f'eq.{today}'})
    return out


# ═══════════════════════════════════════════════════════════════════════
# COMPOSITION LAYER
# ═══════════════════════════════════════════════════════════════════════

def _lr_shadow_conflict(pp: dict) -> str | None:
    """Return a conflict reason if LR shadow STRONG-disagrees with pp side,
    else None. Rule: when the pipeline picked market X side S but the LR
    shadow on THAT MARKET has suggested_tier in {PRIME, STRONG} pointing
    to the opposite side, drop the pick — LR-shadow-vs-pipeline
    disagreement burned us on MIN@DET 9/7 (see project_lr_shadow_promotion_907).

    2026-09-08: added as a Sharp Card composer gate so users don't see
    conviction picks where our own LR overlay contradicts the pipeline.
    """
    pp_type = (pp.get('type') or '').lower()
    pp_side = (pp.get('side') or '').upper()
    if pp_type == 'ml':
        shadow = pp.get('_lr_ml_shadow') or {}
        shadow_tier = (shadow.get('suggested_tier') or '').upper()
        shadow_side = (shadow.get('suggested_side') or '').upper()
        if shadow_tier in ('PRIME', 'STRONG') and shadow_side and shadow_side != pp_side:
            return f'lr_ml_shadow_conflict:{shadow_tier}:{shadow_side}'
    elif pp_type == 'total':
        shadow = pp.get('_lr_total_shadow') or {}
        shadow_tier = (shadow.get('suggested_tier') or '').upper()
        shadow_side = (shadow.get('suggested_side') or '').upper()
        if shadow_tier in ('PRIME', 'STRONG') and shadow_side and shadow_side not in ('', 'NONE') and shadow_side != pp_side:
            return f'lr_total_shadow_conflict:{shadow_tier}:{shadow_side}'
    return None


def _ensure_mlb_market_floor(mlb_ctx: list, mlb_props: list,
                              sides_picks: list, props_picks: list) -> list[dict]:
    """Mutating backfill: guarantee ≥1 side + ≥1 total + ≥1 prop each day.

    2026-09-09 user directive: on days where primary_plays cluster in one
    market (e.g., all 15 games have ML primary → 0 totals), Sharp Card
    should still surface the strongest available total + prop even if
    convictions dipped below the normal 65 floor. Relaxed floor of 55
    (LEAN tier) — anything weaker isn't worth publishing.

    Mutates sides_picks + props_picks in place; returns list of added items
    for logging.
    """
    added = []
    have_side  = any(p.get('type') in ('ml','rl') for p in sides_picks)
    have_total = any(p.get('type') == 'total'    for p in sides_picks)
    have_prop  = bool(props_picks)

    # Backfill TOTAL: scan ctx for biggest sim vs market disagreement
    if not have_total:
        best = None
        best_edge = 0.0
        for g in mlb_ctx:
            mt = g.get('model_pred_total')
            ct = g.get('close_total')
            if mt is None or ct is None: continue
            edge = float(mt) - float(ct)
            if abs(edge) < 0.5: continue  # need meaningful edge
            if abs(edge) > best_edge:
                best_edge = abs(edge); best = (g, edge)
        if best:
            g, edge = best
            side = 'Over' if edge > 0 else 'Under'
            line = g.get('close_total')
            conv = min(72, 55 + int(abs(edge) * 4))  # 0.5→57, 2.0→63, 4.0→71
            tier = 'STRONG' if conv >= 70 else 'LEAN'
            item = {
                'sport': 'MLB',
                'matchup': f"{g.get('away_team')} @ {g.get('home_team')}",
                'tier': tier,
                'pick': f'{side} {line}',
                'type': 'total',
                'reason': f'Market floor · sim {g.get("model_pred_total"):.1f} vs close {line} · Δ{edge:+.1f}',
                'odds': -110,
                'line': line,
                'units': _units_for_pick(tier, 'total', -110, side_price_american=-110),
                '_floor_backfill': True,
            }
            if item['units'] > 0:
                sides_picks.append(item); added.append(item)

    # Backfill PROP: highest-conviction PRIME/STRONG prop even if publishability
    # gate would normally reject
    if not have_prop:
        best_prop = None
        best_conv = 0
        for p in mlb_props:
            tier = str(p.get('tier') or '').upper()
            if tier not in ('PRIME', 'STRONG'): continue
            conv = int(p.get('refit_conviction') or p.get('conviction') or 0)
            if conv < 55: continue
            if conv > best_conv:
                best_conv = conv; best_prop = p
        if best_prop:
            direction = str(best_prop.get('direction') or '').upper()
            odds = (best_prop.get('book_over_odds') if direction == 'OVER'
                    else best_prop.get('book_under_odds')) or -110
            item = {
                'sport': 'MLB',
                'matchup': best_prop.get('matchup') or '',
                'tier': best_prop.get('tier'),
                'pick': f"{best_prop.get('player_name')} {direction.title()} {best_prop.get('prop_line')} {best_prop.get('prop_type')}",
                'type': 'prop',
                'reason': f"Market floor · top prop conv {best_conv}",
                'odds': odds,
                'line': best_prop.get('prop_line'),
                'units': _units_for_pick(best_prop.get('tier'), 'prop', odds,
                                         side_price_american=odds,
                                         conviction=best_prop.get('conviction')),
                '_floor_backfill': True,
                'player_team': best_prop.get('player_team'),
                'playbook_lifted': False,
            }
            if item['units'] > 0:
                props_picks.append(item); added.append(item)

    return added


def _compose_mlb_sides(mlb_ctx: list) -> list[dict]:
    picks = []
    lr_conflict_drops = 0
    for g in mlb_ctx:
        pp = g.get('primary_play') or {}
        if not isinstance(pp, dict) or not _is_any_tier(pp.get('tier')): continue
        # 2026-09-08 LR SHADOW GATE. If LR shadow on the same market says
        # the OPPOSITE side with STRONG/PRIME conviction, drop the pick.
        # Rationale: MIN@DET 9/7 — pipeline picked Twins ML COVERAGE,
        # LR shadow said PRIME AWAY on the opposite → pipeline lost.
        # Small precision hit (fewer picks), meaningful accuracy gain.
        conflict = _lr_shadow_conflict(pp)
        if conflict:
            lr_conflict_drops += 1
            continue
        home_ml = g.get('home_ml_close') or g.get('home_ml_odds')
        away_ml = g.get('away_ml_close') or g.get('away_ml_odds')
        side = pp.get('side')
        side_ml = home_ml if side == 'HOME' else away_ml if side == 'AWAY' else None
        pp_type = (pp.get('type') or 'ml').lower()
        # 2026-09-06 readability fix — earlier version stored pick='Under'
        # with no line for TOTAL items (users saw a bare "Over"/"Under"
        # on the sharp card). Root cause: pp.label sometimes lacks the
        # line when apply_lr_total_override fires before close_total is
        # populated, so label falls back to just the side.title(). Also
        # line was picked from close_spread first, wrong for totals.
        # Rebuild pick + line per market type so both fields always
        # carry the full context.
        raw_label = pp.get('label') or ''
        pp_line = pp.get('line')
        if pp_type == 'total':
            line = pp_line if pp_line is not None else g.get('close_total')
            side_str = (side or '').title() if side else raw_label.split()[0] if raw_label else '—'
            pick = f'{side_str} {line}'.strip() if line is not None else (raw_label or side_str)
        elif pp_type in ('rl', 'spread'):
            line = pp_line if pp_line is not None else g.get('close_spread')
            pick = raw_label or (f'{g.get("home_team") if side=="HOME" else g.get("away_team")} '
                                 f'{"+" if (line or 0) > 0 else ""}{line}').strip()
        else:  # ml
            line = None
            pick = raw_label or f'{g.get("home_team") if side=="HOME" else g.get("away_team")} ML'
        # (5) 2026-09-06 juice cap on MLB sole ML picks too (parallel to
        # _compose_other_sport_sides). Swap to spread if ML < -300 and
        # close_spread present. MLB spread = run line ±1.5 so treat
        # differently — swap to RL of the same team.
        juice_swapped = False
        if pp_type == 'ml' and side_ml is not None:
            try:
                if float(side_ml) < SOLE_PICK_ML_JUICE_MAX and g.get('close_spread') is not None:
                    sp = float(g.get('close_spread'))
                    rl_line = -sp if side == 'HOME' else sp
                    team = g.get('home_team') if side == 'HOME' else g.get('away_team')
                    sign = '+' if rl_line > 0 else ''
                    pp_type = 'rl'
                    pick = f'{team} {sign}{rl_line:g}'
                    line = rl_line
                    side_ml = -110  # RL odds default
                    juice_swapped = True
            except (TypeError, ValueError):
                pass
        picks.append({
            'sport': 'MLB',
            'matchup': f"{g.get('away_team')} @ {g.get('home_team')}",
            'tier': pp.get('tier'),
            'pick': pick,
            'type': pp_type,
            'reason': pp.get('sub') or '',
            'odds': side_ml if pp_type == 'ml' else -110,
            'line': line,
            'units': _units_for_pick(pp.get('tier'), pp_type,
                                     side_ml if pp_type == 'ml' else -110,
                                     side_price_american=side_ml,
                                     conviction=pp.get('conviction')),
            # 2026-09-17: preserve conviction + game_id so publish_lock
            # at write-time can snapshot (sport, market, source_id) →
            # tier + conviction. See prop_publish_lock.py.
            'conviction': pp.get('conviction'),
            'game_id': g.get('game_id'),
        })
    if lr_conflict_drops:
        print(f'  ⛔ MLB sides dropped by LR shadow gate: {lr_conflict_drops}')
    return [p for p in picks if p['units'] > 0]


def _condense_prop_read(short_read) -> str:
    """One card-sized line of real evidence out of a prop write-up.

    short_read is a multi-line block: a header, a signal-coverage line, an
    averages line, then a ten-game form log. The averages line is the part
    that belongs on a card — "L5 avg 17.4 · L10 avg 17.9 · Season avg 17.43 ·
    Implied 59%" is exactly the receipt the brand promises, and it carries its
    own sample size. The form log is too long and the header repeats the pick.

    Returns '' when there is nothing usable, so the caller keeps its fallback
    rather than rendering an empty reason.
    """
    txt = str(short_read or '')
    if not txt:
        return ''
    for line in txt.splitlines():
        ln = line.strip()
        if ln.lower().startswith('l5 avg') or ' L5 avg' in line:
            return ln[:160]
    # No averages line (batter props sometimes differ) — fall back to the
    # signal-coverage line, which is still evidence rather than a debug slug.
    for line in txt.splitlines():
        ln = line.strip()
        if 'SIGNAL COVERAGE' in ln.upper():
            return ln.lstrip('✅⚠🚨 ').strip()[:160]
    return ''


def _compose_non_mlb_props(today: str) -> list[dict]:
    """Allowlisted NFL/NBA props for The Sharp. [] when none qualify.

    ══ 2026-11-02 · R140 · THE SHARP COULD NOT CARRY A FOOTBALL PROP ════
    ANDY, 10-23: "still need to ensure we are having plays on the nfl
    though on the sharp on sundays, it needs to not kill the sharp." On
    2026-11-01 — twelve NFL games — The Sharp published `count: 0,
    items: []`.

    Two separate reasons, and only one of them is a tier problem:

      * every football pick that day was COVERAGE or LEAN, and
        FOOTBALL_INCLUDE_LEAN is False, so the sides pool was empty; and
      * the prop fetch reads `mlb_pipeline_props` and nothing else
        (line 488), exactly as the Sweat Card did until 19046f8a. With no
        MLB slate the prop section was empty BY CONSTRUCTION.

    This fixes the second. It does NOT raise the football LEAN floor, and
    the measurement is why — see the note beside FOOTBALL_INCLUDE_LEAN.

    The gate is prop_cell_allowlist, the same measured one the Sweat Card
    and Prop Jerry use, and it is the only thing that decides eligibility:
    cells clear n>=30, ROI>0 at their own price, and positive in BOTH date
    halves. Ranked by the cell's measured ROI, never by conviction, which
    is measured INVERTED on NFL props (PRIME -8.4% vs LEAN -0.2% on 4,805
    priced rows). Validated on this surface's sibling population: kept rows
    +7.2% against dropped -7.8% on n=2,812.

    Deliberately NOT routed through _compose_mlb_props. That function
    carries the MLB playbook join, refit_conviction, the direction-flip
    guard against prop_jerry_reads and prop_ban_policy — all MLB-specific.
    Reusing it would mean faking those inputs for a sport they were never
    measured on, which is how a "fix" ships a loss.
    """
    try:
        from prop_cell_allowlist import PROP_TABLE, eligible, MAX_NON_MLB
    except ImportError as _e:                                  # noqa: BLE001
        print(f'  ⚠ prop_cell_allowlist unavailable ({_e}) — no non-MLB '
              f'props. Fix the import rather than ignoring this line.')
        return []

    out: list[dict] = []
    for sport in ('NFL', 'NBA', 'NHL'):
        tbl = PROP_TABLE.get(sport)
        if not tbl:
            continue
        # ONLY columns all three prop tables share. nba_/nhl_pipeline_props
        # have no player_team, opp_team or position, and naming one returns
        # 42703 — which reads back as an EMPTY SLATE, not an error. I
        # shipped exactly that bug in the Sweat Card version of this on
        # 11-01 (feedback_explicit_select_silent_blanks).
        rows = _get(f'{SB}/rest/v1/{tbl}',
                    params={'select': 'id,player_name,matchup,prop_type,'
                                      'prop_line,direction,tier,conviction,'
                                      'book_over_odds,book_under_odds,game_id,'
                                      'signals',
                            'game_date': f'eq.{today}',
                            'order': 'id.asc'})
        if not rows:
            print(f'  [sharp] {sport} props: 0 rows from {tbl} for {today}')
            continue
        # ══ 2026-11-05 · THIS PATH SKIPPED THE PUBLISHABILITY CHOKEPOINT ══
        # prop_publishability's own docstring says every composer for every
        # surface must route props through it, and this one never did: it
        # went straight from `eligible()` to a published pick, so a live
        # _coverage_kill_gate or an LR tier drift could not stop it. The
        # family ban was reachable only because `eligible` happens to sit
        # downstream of nothing. A guard that one of eight sources skips is
        # not a guard ([[feedback_guard_belongs_at_the_chokepoint]]).
        _kept = []
        for _r in rows:
            _ok, _why_drop = _is_prop_publishable(dict(_r, sport=sport))
            if not _ok:
                _kept.append(None)
                continue
            _kept.append(_r)
        _dropped = sum(1 for k in _kept if k is None)
        if _dropped:
            print(f'  [sharp] {sport} props: {_dropped} of {len(rows)} '
                  f'refused by prop_publishability')
        picked = eligible(sport, [k for k in _kept if k is not None])
        if not picked:
            print(f'  [sharp] {sport} props: {len(rows)} rows, no '
                  f'allowlisted cell (measured, not an oversight)')
            continue
        for r in picked:
            side = str(r.get('direction') or '').upper()
            line = r.get('prop_line')
            odds = r.get('_resolved_odds')
            _row_tier = (_effective_prop_tier(r) or r.get('tier')
                         or 'LEAN').upper()
            out.append({
                'sport': sport,
                'market': 'prop',
                'pick': (f"{r.get('player_name')} {side} {line} "
                         f"{r.get('prop_type')}"),
                'game': r.get('matchup'),
                'game_id': r.get('game_id'),
                # ══ 2026-11-05 · THE CELL'S RECORD IS NOT A TIER ═════════
                # This was `'tier': 'STRONG'`, hardcoded, with the row's real
                # tier pushed down into the `why` string. So on 2026-11-05
                # The Sharp displayed STRONG and staked 2.0u on two rows the
                # DB holds at LEAN / conviction 50, whose cell record is
                # +5.2% - a LEAN-grade number. A badge the data does not
                # support is the 9/5 bug this module exists to stop: "Sharp
                # card marketed 8 LEAN props as PRIME; all 8 lost."
                #
                # The tier shown is now the row's real tier and the stake
                # comes from its band. What the cell measurement buys is not
                # a bigger badge, it is ELIGIBILITY - `cell_measured` is an
                # explicit, named exemption carried through the tier gates,
                # never a label that sneaks past a whitelist
                # ([[feedback_a_display_label_became_a_gating_tier]]).
                'tier': _row_tier,
                'cell_measured': True,
                'why': (f"measured cell {r.get('prop_type')} / "
                        f"{_row_tier}: ROI "
                        f"{r.get('_cell_roi'):+.1f}% on n={r.get('_cell_n')}"),
                'odds': odds,
                'line': line,
                'player_name': r.get('player_name'),
                'units': _units_for_tier_conv(_row_tier, r.get('conviction')),
                'id': r.get('id'),
                'source_table': r.get('_source_table'),
                'cell_roi': r.get('_cell_roi'),
                'cell_n': r.get('_cell_n'),
            })
            print(f'  [sharp] {sport} prop eligible: {r.get("player_name")} '
                  f'{r.get("prop_type")} {line} @ {odds:+g} '
                  f'cell ROI {r.get("_cell_roi"):+.1f}% n={r.get("_cell_n")}')
    if len(out) > MAX_NON_MLB:
        print(f'  [sharp] non-MLB props capped {len(out)} -> {MAX_NON_MLB}')
        out = out[:MAX_NON_MLB]
    return out


def _compose_mlb_props(mlb_props: list, playbook: list) -> list[dict]:
    playbook_by_key = {}
    for d in playbook:
        k = f"{d.get('player_name')}|{d.get('prop_type')}|{d.get('direction')}|{d.get('prop_line')}"
        playbook_by_key[k] = d

    # 2026-09-12 DIRECTION-FLIP GUARD (v1.0.1 item #1 / feedback_fade_not_suppress_803).
    # apply_prop_refit + prop_tier_calibration can FLIP the winning direction
    # for a (player, family) — e.g. Alcantara ha_over PRIME → ha_under STRONG.
    # The flip lands in prop_jerry_reads with the new direction; the raw
    # mlb_pipeline_props row for the ORIGINAL direction stays at its old tier.
    # Prior composer iterated mp rows and could publish "Alcantara Over 5.5 HA"
    # while Jerry read said "fade the over". 14d audit: 102 such mismatches.
    #
    # Fix: fetch canonical direction per (player, family) from prop_jerry_reads.
    # If a mp row's direction doesn't match the canonical, skip it — the other
    # direction's mp row (if publishable) will surface with the correct side.
    _mlb_gd = None
    try:
        _mlb_gd = (mlb_props[0].get('game_date') if mlb_props else None) or _today_et()
    except Exception:
        _mlb_gd = _today_et()
    jerry_canonical: dict = {}   # (player_name, family) -> winning_direction
    jerry_reason: dict = {}      # (player, prop_type, dir, line) -> card reason
    try:
        _jr = requests.get(
            f'{SB}/rest/v1/prop_jerry_reads',
            params={'sport': 'eq.MLB', 'game_date': f'eq.{_mlb_gd}',
                    'call_verdict': 'in.(PRIME,STRONG,LEAN,BACK)',
                    # ══ 2026-09-29 · short_read + prop_line ADDED ══
                    # This fetch already had the rows the card needed and asked
                    # for four columns. Every prop on the Sharp Card therefore
                    # rendered reason="conv=72" — a debug string — while a
                    # 600-char write-up with L5/L10/season averages and signal
                    # coverage sat in short_read, unselected. Six of eleven
                    # plays on today's card had no reasoning text at all.
                    #
                    # Fourth time today an explicit SELECT produced a silent
                    # blank (NHL ctx splits_summary, the POTD prop join, my own
                    # audit query, this).
                    'select': 'player_name,prop_type,direction,prop_line,'
                              'conviction,short_read'},
            headers={'apikey': K, 'Authorization': f'Bearer {K}'},
            timeout=10)
        if _jr.status_code == 200:
            for jrow in (_jr.json() or []):
                if not isinstance(jrow, dict): continue
                _pt = jrow.get('prop_type') or ''
                _fam = _pt[:-len('_over')] if _pt.endswith('_over') else (
                       _pt[:-len('_under')] if _pt.endswith('_under') else _pt)
                _k = (jrow.get('player_name'), _fam)
                _dir = jrow.get('direction')
                # If multiple jerry_reads exist for the same family (rare), keep
                # the one with the higher conviction — that's the winner post-flip.
                _existing = jerry_canonical.get(_k)
                if _existing is None or (jrow.get('conviction') or 0) > _existing[1]:
                    jerry_canonical[_k] = (_dir, jrow.get('conviction') or 0)
                # Reason text, keyed on the FULL tuple (the canonical map above
                # is per-family and deliberately coarser).
                _rk = (jrow.get('player_name'), _pt, _dir, jrow.get('prop_line'))
                jerry_reason[_rk] = _condense_prop_read(jrow.get('short_read'))
    except Exception as _e:
        # Never block composition on the lookup failure — fall through to
        # legacy behavior (composer publishes based on mp row direction).
        print(f'  ⚠ direction-flip guard lookup failed (non-fatal): {_e}')

    picks = []
    # 2026-09-06 gate: track why props got dropped so we can spot silent
    # regressions (e.g., pipeline flooding kill_gate flags on real signal).
    dropped = {'coverage_kill': 0, 'playbook_gate': 0, 'lr_tier_drift': 0,
               'direction_flip': 0}
    for p in mlb_props:
        # 2026-09-12 DIRECTION-FLIP GUARD. Skip if a jerry_read for the same
        # (player, family) exists with a DIFFERENT direction — that's the
        # canonical winner post-flip. The other-direction mp row (if
        # publishable) surfaces with the correct side; if it isn't
        # publishable, we correctly drop this (player, family) entirely
        # rather than ship contradiction.
        _pt = p.get('prop_type') or ''
        _fam = _pt[:-len('_over')] if _pt.endswith('_over') else (
               _pt[:-len('_under')] if _pt.endswith('_under') else _pt)
        _canonical = jerry_canonical.get((p.get('player_name'), _fam))
        if _canonical is not None and _canonical[0] != p.get('direction'):
            dropped['direction_flip'] += 1
            continue
        # ── Hard gate: publishability (signal-quality flags trump tier) ──
        publishable, reason = _is_prop_publishable(p)
        if not publishable:
            if 'coverage_kill' in reason: dropped['coverage_kill'] += 1
            elif 'playbook_gate' in reason: dropped['playbook_gate'] += 1
            elif 'lr_tier_drift' in reason: dropped['lr_tier_drift'] += 1
            continue
        pb_key = f"{p.get('player_name')}|{p.get('prop_type')}|{p.get('direction')}|{p.get('prop_line')}"
        pb = playbook_by_key.get(pb_key)
        # Tier: conservative of stored + LR raw, then playbook resolve
        base_tier = _effective_prop_tier(p) or p.get('tier')
        effective_tier = _resolve_tier(base_tier,
                                        pb.get('playbook_tier') if pb else None,
                                        pb.get('playbook_side') if pb else None)
        if not _is_ps(effective_tier): continue
        if not _prop_team_matches(p.get('player_team'), p.get('matchup')): continue
        # 2026-09-09 CONVICTION FLOOR (Fix C). Sharp Card was picking
        # marginal PRIMEs — 9/8 audit: overall PRIME pool 32-4 (89%),
        # but Sharp Card's 20-PRIME subset went 10-9 (52%). Root cause:
        # composer surfaced PRIMEs with conv 65-72 that graded near-random,
        # while high-conv PRIMEs (>=73) hit 90%+. Floor at 73 removes the
        # noise band. Refit_conviction preferred over base conviction when
        # available (it's the calibrated version).
        _p_conv = p.get('refit_conviction') if p.get('refit_conviction') else p.get('conviction')
        if effective_tier == 'PRIME' and (_p_conv or 0) < 73:
            continue
        prop_odds = p.get('book_over_odds') if p.get('direction') == 'over' else p.get('book_under_odds')
        units = _units_for_pick(effective_tier, 'prop', prop_odds,
                                 prop_type=p.get('prop_type'),
                                 conviction=p.get('conviction'))
        if units <= 0: continue
        prop_short = (p.get('prop_type') or '').split('_')[0].upper()
        picks.append({
            'sport': 'MLB',
            'matchup': p.get('matchup') or '—',
            'tier': effective_tier,
            'pick': f"{p.get('player_name')} {'Over' if p.get('direction')=='over' else 'Under'} "
                    f"{p.get('prop_line')} {prop_short}",
            'type': 'prop',
            'reason': (jerry_reason.get((p.get('player_name'), p.get('prop_type'),
                                         p.get('direction'), p.get('prop_line')))
                       # Base conviction, matching the tier shown. refit is
                       # appended only when it exists and is LABELLED, so a
                       # reader is never shown one score dressed as the other
                       # (see the 'conviction' note below: r=+0.131).
                       or (f"conv={p.get('conviction')}"
                           + (f" · refit {p.get('refit_conviction')}"
                              if p.get('refit_conviction') is not None
                              else ""))),
            'odds': prop_odds,
            'line': p.get('prop_line'),
            # 2026-09-08: propagate player_team into composed item so
            # downstream (smoke test, render) can verify team assignment.
            # Prior composer stripped this field → every item had
            # player_team=null which made auditing orphan pitchers
            # impossible from the cache alone.
            'player_team': p.get('player_team'),
            # 2026-09-29: carry the player through so the correlated-leg
            # dedupe downstream does not have to parse it back out of the
            # 'pick' string.
            'player_name': p.get('player_name'),
            'units': units,
            # 2026-09-17: preserve mlb_pipeline_props.id + conviction so
            # publish_lock at write-time can snapshot the effective tier.
            'id': p.get('id'),
            # ══ 2026-10-06 · THE NUMBER MUST MATCH THE TIER IT SITS NEXT TO ══
            # This was `_p_conv`, which prefers refit_conviction, while `tier`
            # above is `effective_tier` — derived from BASE conviction. So The
            # Sharp printed a base-derived tier beside a refit number, and the
            # Sweat Card printed the same tier beside the base number. Andy saw
            # the result on Pivetta Over 3.5 K (2026-10-06):
            #     The Sharp   STRONG · conv 24     (refit 23.9)
            #     Sweat Card  STRONG · conv 65     (base)
            # Same play, same night, two tabs.
            #
            # It is not a rounding difference. Measured on 386 graded rows with
            # both scores since 09-22, base and refit correlate at r=+0.131 —
            # refit is NOT a recalibration of base, it is a nearly independent
            # second score. Different scales too: base median 21.5 vs refit
            # 46.5, and they fall in different tier bands on 70.4% of rows.
            #
            # So the displayed conviction is now the one the tier came from.
            # refit travels alongside, labelled, instead of silently replacing
            # it — the UI can show it as a second opinion and a reader can see
            # which is which.
            #
            # NOT changing what publishes. The evidence favours refit within
            # the families it covers (its ladder is monotonic in ROI,
            # +16.9/+1.6/-5.0/-6.1, where the base ladder is INVERTED at
            # PRIME -31.1% n=40 vs LEAN +1.1% n=87; and on the 267 rows where
            # they disagree, refit's side ran -1.6% against base's -14.9%).
            # But refit covers 3.8% of the board and 0% of every batter family,
            # and its PRIME bucket is n=5. Re-tiering off it is a money
            # decision on Andy's call, not a side effect of a display fix.
            'conviction': p.get('conviction'),
            'refit_conviction': p.get('refit_conviction'),
            'playbook_lifted': PROP_PLAYBOOK_ENABLED and pb and pb.get('playbook_tier')
                                and effective_tier != p.get('tier'),
        })
    if any(dropped.values()):
        print(f'  ⛔ Prop gate dropped: coverage_kill={dropped["coverage_kill"]} '
              f'playbook_gate={dropped["playbook_gate"]} lr_tier_drift={dropped["lr_tier_drift"]} '
              f'direction_flip={dropped["direction_flip"]}')
    return picks


def _spread_prices(sport: str, dates: set) -> dict:
    """game_id -> book price for the SPREAD, from jerry_reads.

    ══ 2026-10-03 · 10 OF 11 SPREAD PICKS SHIPPED WITH NO PRICE ══
    pick_odds was `side_ml if pick_type == 'ml' else None`, so every spread
    play published with odds=null. Consequences, all of them real:
      * units were sized off a tier default with no price in the maths
      * the pick could not be graded for ROI — the same hole that left 145
        of 160 reads ungradeable until price_picks was scheduled on 10-02
      * the card showed a bet with no number next to it
    The ML no-price gate right below this exists precisely because an
    unpriced ML "is not a bet"; a spread with no price is no different.

    price_picks.py now writes a real book price per read for the pick's own
    market (verified: Tennessee -6.5 at -115 across 8 books), so the data
    exists and the card simply was not reading it. Keyed on game_id, and
    only used when the read's market matches the card's market — a price
    belongs to a specific (market, side, line).
    """
    if not dates:
        return {}
    out: dict = {}
    for d in sorted(dates):
        rows = _get(f'{SB}/rest/v1/jerry_reads', {
            'select': 'game_id,call_market,call_side,call_line,price_american',
            'sport': f'eq.{sport}', 'game_date': f'eq.{d}', 'limit': '400'})
        for r in (rows or []):
            if r.get('price_american') is None:
                continue
            out[(r.get('game_id'), str(r.get('call_market') or '').lower())] = {
                'price': r['price_american'], 'line': r.get('call_line'),
                'side': r.get('call_side')}
    return out


def _median(vals: list) -> float:
    v = sorted(float(x) for x in vals)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def _lh_spread_quotes(sport: str) -> dict:
    """(resolved_away, resolved_home, side) -> {'line','price','n'} from
    line_history, for tonight's games only.

    ══ 2026-11-04 · THE NCAAB SPREAD PRICE EXISTED ALL ALONG ══════════════
    Last night I reported "NCAAB spreads have no price anywhere in the
    system" after checking ncaab_game_context (no price column; its only
    odds-ish field, oddscrowd_snapshot, carries bets/money/fade and no
    number) and jerry_reads.price_american (0 of 10 priced). Both true, and
    the conclusion was still wrong: line_history holds live two-sided
    spread quotes for NCAAB, captured minutes ago from fanduel, draftkings
    and 9 other books.

    What hid them was MASCOTS. line_history stores
    'Radford Highlanders @ California Golden Bears'; our picks say
    'Radford @ California'. Nothing resolved between the two, so a
    perfectly good price was invisible - the same stripMascot /
    ncaab_team_aliases split that gated the NCAAB stats panel on 11-03.
    ncaab_team_resolver bridges 7 of 7 of tonight's matchups.

    Keyed on the resolved PAIR plus side, not on game_id: line_history
    carries its own game_id and never shares ours.
    """
    out: dict = {}
    rows = _get(f'{SB}/rest/v1/line_history', params={
        'select': 'matchup,market,book,side,line,price,captured_at,commence_time',
        'sport': f'eq.{sport}', 'market': 'eq.spread',
        'order': 'captured_at.desc', 'limit': '1000'}) or []
    if not rows:
        return out
    _today = _today_et()
    _tomorrow = (datetime.fromisoformat(_today).date() + timedelta(days=1)).isoformat()
    _rv = None
    if sport == 'NCAAB':
        try:
            import ncaab_team_resolver as _R
            _R.load_aliases()
            _rv = _R.resolve
        except Exception as _e:                                   # noqa: BLE001
            print(f'  [sharp] NCAAB name resolver unavailable ({_e}) - '
                  f'line_history prices will match on raw names only')

    def norm(name):
        n = str(name or '').strip()
        if _rv:
            try:
                r = _rv(n)
                if r: return str(r).lower()
            except Exception: pass
        return n.lower()

    # newest quote per (pair, side, book), then median across books
    best: dict = {}
    for x in rows:
        ct = str(x.get('commence_time') or '')
        # A game tipping tonight ET lands on today OR tomorrow in UTC.
        if not ct.startswith((_today, _tomorrow)):
            continue
        mu = str(x.get('matchup') or '')
        if ' @ ' not in mu:
            continue
        a, h = [t.strip() for t in mu.split(' @ ', 1)]
        k = (norm(a), norm(h), str(x.get('side') or '').lower(), str(x.get('book') or ''))
        if k not in best or str(x.get('captured_at')) > str(best[k].get('captured_at')):
            best[k] = x
    agg: dict = {}
    for (a, h, sd, _bk), x in best.items():
        d = agg.setdefault((a, h, sd), {'lines': [], 'prices': []})
        if x.get('line') is not None:
            try: d['lines'].append(float(x['line']))
            except (TypeError, ValueError): pass
        if x.get('price') is not None:
            try: d['prices'].append(float(x['price']))
            except (TypeError, ValueError): pass
    for k, d in agg.items():
        # A price needs 2+ books, same bar _flip_prices uses: a lone book
        # is not a market.
        if len(d['prices']) < 2:
            continue
        out[k] = {'line': _median(d['lines']) if d['lines'] else None,
                  'price': int(round(_median(d['prices']))),
                  'n': len(d['prices'])}
    return out


# ══ 2026-10-23 · B156 REVISED · A SHORT FOOTBALL SPREAD IS A FLIP, NOT A BAN ══
# The 10-23 blanket ban was measured right and scoped wrong. Banning every
# football spread would have taken NFL off this surface entirely on three of
# the last four Sundays — not thinned it, DARK:
#
#   Sunday   plays before   ml+total left   short spreads banned
#   10-04         5                0                5
#   10-11         7                0                6
#   10-18         2                0                2
#
# Andy, 10-23: "still need to ensure we are having plays on the nfl though on
# the sharp on sundays, it needs to not kill the sharp".
#
# The fix is that "we lose on football spreads" is not one finding, it is two,
# and they split on the MAGNITUDE of the line. Measured on every football
# spread receipt we have published (435 unique picks, deduped on
# game_id+market+side+line, all four surfaces), flipped = the side we did NOT
# take:
#
#   band              ours      flipped   hit     n    95% CI
#   |line| <= 7      31-68      68-31    66.0%   103   [56.4, 74.4]
#   |line|  > 7     129-124    124-129   49.0%   253   [42.9, 55.1]
#
# The long band is a coin flip and stays banned. The short band clears
# breakeven with the whole interval above it, holds in both split halves, and
# holds again inside the clean-price window (>= 09-19, after the
# reconstructed-price era of project_reconstructed_prices_inflate_roi_1009).
#
# And it gets STRONGER on exactly the picks this surface publishes. The Sharp
# drops LEAN on football, so every short spread that reaches the card is
# STRONG+, and that subset is where the effect concentrates:
#
#   short spreads, tier=STRONG     ours 4-18   flipped 18-4   81.8%  n=22
#                                                             CI[61.5, 92.7]
#   short spreads, tier=none       ours 31-50  flipped 50-31  61.7%  n=81
#                                                             CI[50.8, 71.6]
#
# The weak-tier bucket does NOT clear breakeven (50.8 < 52.4), so this is not
# "flip every football spread". The more confident the engine is on a short
# football spread, the more wrong it is — the same animal as
# project_nfl_curated_spread_is_the_leak_1018 (curated NFL spread 27.1%, ROI
# -45.9%, no projection beating the close on any of six slope tests) and
# project_jerry_override_costs_the_edge_1007. Our conviction on this market is
# an anti-signal, so the tier gate STAYS: it is what selects the subset the
# flip works on.
#
# WHY THE FLIP RUNS LAST, not at the band gate. Every gate between that point
# and the append reads the pick as the ENGINE produced it: the no-edge gate
# matches on pp['sub'], and _lr_shadow_conflict compares pp['side'] to the
# shadow's suggested side. Flipping early would blank the refusal text and
# invert the shadow gate's meaning. The 81.8% was measured on receipts that
# PASSED those gates, so the flip is applied at the end, to the pick that
# would otherwise have been published.
#
# A flipped pick needs no grader change: grade_game_market_receipts reads the
# RECEIPT's own pick_side and pick_line and treats the line as already signed
# from the picked side's point of view (measured 97.2% on NCAAF n=246). It
# never re-derives the side from primary_play. That had to be true before
# touching this — feedback_grade_the_side_we_published records 641 of 692 fade
# receipts naming the side we did not take, because a flip inverts what "our
# pick" means and the grader did not know.
_FLIP_SPREAD_MAX_MAGNITUDE = 7.0
_FLIP_SPREAD_MIN_BOOKS = 2
#: sport -> max |line| eligible for the flip, None meaning every band.
# ══ THE BAND IS 10.5, MEASURED — AND THIS COPY WAS STILL `None` ══════════
# 2026-10-24. flip_football_spreads.py got the measured band (walking the
# cutoff: clears breakeven to |line| 10.5, 62.0% n=121, peak 71.0% n=69 at
# <=7) but this second copy still said None, meaning "flip every band". So
# the composer flipped Texas State -13.5 onto Utah State +14 -- 13.5 is well
# past where any edge exists in either direction. Two constants for one
# finding is how they drift.
_FLIP_BAND_BY_SPORT = {'NCAAF': 10.5, 'NFL': 10.5}
#: Points worse than the flip number we will still take. A board AHEAD of our
#: number is the same bet on better terms; materially short of it is not.
_FLIP_LINE_TOLERANCE = 0.5


def _amer_to_prob(o) -> float:
    o = float(o)
    return (-o / (-o + 100.0)) if o < 0 else (100.0 / (o + 100.0))


def _flip_prices(sport: str, game_ids: set) -> dict:
    """(game_id, side, line) -> a POSTED price for that exact side and line.

    The flip cannot reuse _spread_prices. That helper's own docstring says a
    price belongs to a specific (market, side, line), and the price it carries
    is the price of the side the READ took — the side we are now leaving.
    Quoting it on the opposite side would publish a number no book ever
    offered on the bet we actually made, which is the defect
    project_jerry_published_fake_lines_1019 found on 48% of game_read spreads.

    line_history stores one row per (book, side, line) with a real American
    price, so the opposite side is available as DATA and nothing has to be
    synthesised. Requires _FLIP_SPREAD_MIN_BOOKS books to post the exact
    flipped line; if they do not, the caller drops the pick rather than
    inventing a price.

    The returned price is always a real quote from one book, never an average:
    prices are ranked by implied probability and the upper-middle one taken,
    so we never advertise a better number than half the market offers.

    Scoped by commence_time over a two-day window rather than by game_id,
    because NCAAF game_ids are built from team names
    (project_ncaaf_five_team_name_mismatch_1021) and carry spaces, commas and
    parentheses an in.(...) filter would have to encode. The window is
    deliberately wide and the candidate set applied in Python — a window cut
    fine on the runner's clock is a day ahead in ET for part of every night
    (feedback_window_from_runner_clock_is_a_day_ahead).
    """
    if not game_ids:
        return {}
    try:
        d0 = datetime.fromisoformat(str(_today_et())).date()
    except (TypeError, ValueError):
        return {}
    lo = d0.isoformat()
    hi = (d0 + timedelta(days=2)).isoformat()
    # ══ 2026-10-30 · THE WINDOW HAD NO UPPER BOUND ON THE SERVER ══
    # `hi` was only ever applied in Python, after the fetch. The server saw
    # commence_time >= today with no ceiling and an ORDER BY captured_at
    # DESC, so it sorted every future-scheduled row in line_history — and as
    # the schedule filled out it started returning
    #   HTTP 500 57014 canceling statement due to statement timeout
    # on NCAAF, which this function reports and then returns {} for. A flip
    # with no prices is "no book posts the other side", so the 10-30 Sharp
    # dropped both NCAAF flip candidates and composed 0 items.
    # hi_excl is one day past the Python ceiling (which keeps
    # commence_time[:10] <= hi), so the bound can only ever discard rows
    # Python was going to discard anyway.
    hi_excl = (d0 + timedelta(days=3)).isoformat()
    want = {str(x) for x in game_ids if x}
    latest: dict = {}
    # ══ 2026-10-30 · DEEP OFFSET IS WHAT TIMED OUT ══
    # The window bound above was not enough: paging with offset=0..5000 and an
    # ORDER BY makes the server sort the whole matching set again for every
    # page, and the deep pages intermittently blow the statement timeout
    # (measured: offset 3000 took 2.6s against 0.36s at offset 0, and in
    # production it returned 57014 outright). Keyset paging on the primary key
    # walks the same rows with no sort and no re-scan, and the loop stops as
    # soon as every wanted game has a two-sided quote, so a 3-game Friday does
    # not pay for a 50-game Saturday.
    last_id = None
    for _pg in range(12):
        params = {'select': 'id,game_id,side,line,price,book,captured_at,'
                            'commence_time',
                  'sport': f'eq.{sport}', 'market': 'eq.spread',
                  'commence_time': [f'gte.{lo}', f'lt.{hi_excl}'],
                  'order': 'id.desc', 'limit': '1000'}
        if last_id is not None:
            params['id'] = f'lt.{last_id}'
        try:
            r = requests.get(f'{SB}/rest/v1/line_history', params=params,
                             headers=H_READ, timeout=30)
        except Exception as e:
            print(f'  ⚠ {sport} flip-price fetch failed — {e}')
            return {}
        # Reported, never swallowed. A 400 here would otherwise read as "no
        # book posts the other side" and silently drop every flipped pick,
        # which is feedback_green_step_that_writes_nothing exactly.
        if r.status_code != 200:
            print(f'  ⚠ {sport} flip-price fetch HTTP {r.status_code} — '
                  f'{str(r.text)[:160]}')
            return {}
        batch = r.json() or []
        for row in batch:
            gid = str(row.get('game_id'))
            if gid not in want:
                continue
            if str(row.get('commence_time') or '')[:10] > hi:
                continue
            try:
                ln = float(row.get('line'))
                pr = float(row.get('price'))
            except (TypeError, ValueError):
                continue
            k = (gid, str(row.get('side') or '').lower(), ln,
                 str(row.get('book')))
            # id.desc, and ids are assigned in capture order, so the first
            # time a (game, side, line, book) is seen it is the newest quote.
            if k not in latest:
                latest[k] = pr
        if batch:
            last_id = min(int(x['id']) for x in batch)
        if len(batch) < 1000:
            break
        # Stop as soon as every wanted game has a quote on both sides.
        _two_sided = set()
        for (gid, side, _ln, _bk) in latest:
            _two_sided.add(gid)
        if want and want <= _two_sided:
            break
    pool: dict = {}
    for (gid, side, ln, _book), pr in latest.items():
        pool.setdefault((gid, side, ln), []).append(pr)
    out: dict = {}
    for k, prices in pool.items():
        if len(prices) < _FLIP_SPREAD_MIN_BOOKS:
            continue
        ranked = sorted(prices, key=_amer_to_prob)
        out[k] = {'price': ranked[len(ranked) // 2], 'books': len(prices)}
    return out


def _flip_short_spread(pp: dict, g: dict, px: dict):
    """Invert a short football spread onto the side we did NOT take.

    Returns (side, line, label, price, books) or None with a reason. The line
    is negated rather than recomputed from close_spread: primary_play['line']
    is stored signed from the picked side's point of view, verified on live
    rows (LAC @ LV close_spread -5.5, side AWAY, line -5.5; IND @ HOU
    close_spread +5.5, side HOME, line -5.5), so the opposite side's handicap
    is exactly its negation. Deriving it from close_spread instead would mean
    re-establishing the per-sport orientation sign that
    project_situational_records_include_preseason_playoffs_1022 found inverted
    between sports, for no gain.
    """
    side = str(pp.get('side') or '').upper()
    opp = {'HOME': 'AWAY', 'AWAY': 'HOME'}.get(side)
    if opp is None:
        return None, f'side {side!r} is not HOME/AWAY'
    try:
        line = float(pp.get('line'))
    except (TypeError, ValueError):
        return None, 'no line to invert'
    new_line = -line
    team = str((g.get('home_team') if opp == 'HOME'
                else g.get('away_team')) or '')
    if not team:
        return None, 'no team name for the flipped side'
    # ══ 2026-10-23 · AN EXACT MATCH REFUSED A BETTER NUMBER ══
    # This demanded the board post our flipped number exactly, and so threw
    # away Georgia Tech -5.5 -> Boston College where the flip number was +5.5
    # and the board posts +6.5 -- a full point MORE in our favour, same side,
    # refused on a technicality. Andy: "If we knwo thes epicks are btter i
    # want to flip them to users, youre saying only flip one?"
    #
    # Now: take the most favourable posted line for the side we want, and
    # accept it unless it is more than _FLIP_LINE_TOLERANCE points short of
    # the number the thesis was measured at. Higher is always better for the
    # holder, so this is a plain signed comparison with no per-sport
    # convention in it. Still refuses a board that moved materially against
    # the flip: Texas -6.5 -> Ole Miss +6.5 with the board at +3.5 is three
    # points short and a different bet from the measured one.
    gid = str(g.get('game_id'))
    opts = [(ln, v) for (q_gid, q_side, ln), v in px.items()
            if q_gid == gid and q_side == opp.lower()]
    if not opts:
        return None, f'no {_FLIP_SPREAD_MIN_BOOKS}+ books post that side'
    best_line, quote = max(opts, key=lambda z: z[0])
    if best_line < new_line - _FLIP_LINE_TOLERANCE:
        return None, (f'board moved off the flip: best posted '
                      f'{best_line:+g} vs flipped {new_line:+g}')
    return {'side': opp, 'line': best_line,
            'label': f'{team} {best_line:+g}',
            'price': quote['price'], 'books': quote['books'],
            'from_side': side, 'from_line': line,
            'thesis_line': new_line,
            'from_label': pp.get('label')}, None


def _compose_other_sport_sides(rows: list, sport: str,
                               below_tier_out: list | None = None) -> list[dict]:
    is_football = sport in ('NCAAF', 'NFL')
    # Date comes from _today_et(), NOT from the rows. game_date is not in the
    # context SELECT lists (none of the three variants include it), so
    # g.get('game_date') is None on every row and deriving the date from them
    # produced an empty set — _spread_prices returned {} and every spread
    # stayed unpriced while the helper tested fine in isolation. Exactly the
    # missing-column-is-a-silent-blank trap this file already documents for
    # close_spread. The fetch is already scoped to eq.{today}, so the date is
    # known without reading it back.
    _px = _spread_prices(sport, {_today_et()})
    # Two-sided book quotes from line_history, resolver-matched on the team
    # PAIR. Used only where jerry_reads has no price for the pick's market.
    _lhq = _lh_spread_quotes(sport)
    _lh_rv = None
    if sport == 'NCAAB':
        try:
            import ncaab_team_resolver as _R2
            _R2.load_aliases()
            _lh_rv = _R2.resolve
        except Exception:                                         # noqa: BLE001
            pass

    def _lh_name(nm):
        n = str(nm or '').strip()
        if _lh_rv:
            try:
                r = _lh_rv(n)
                if r: return str(r).lower()
            except Exception: pass
        return n.lower()
    tier_gate = _is_ps if (is_football and not FOOTBALL_INCLUDE_LEAN) else _is_any_tier
    dropped_lean = dropped_chalk = dropped_pass = 0
    dropped_lr_conflict = 0
    dropped_anchor = 0
    dropped_no_price = 0
    dropped_no_edge = 0
    dropped_incoherent = 0   # our own projection does not cover the line
    dropped_ncaaf_total = 0
    dropped_football_spread = 0
    dropped_b209_nfl_spread = 0
    dropped_flip_unpriced = 0
    dropped_flip_contradiction = 0
    dropped_swap_unproven = 0
    flipped_spread = 0
    lean_flip_admitted = 0
    flip_skips: dict = {}
    # Candidate game_ids for the two-sided price fetch, gathered before the
    # loop so the flip costs ONE request per sport per run instead of one per
    # pick. The 10-21 outage was caused by exactly that shape of per-row
    # fetch, and project_anon_key_can_write_1021 / B154 are both about the
    # request budget, so a new surface does not get to add a per-pick call.
    _flip_need = set()
    if is_football:
        for _g in rows:
            _pp = _g.get('primary_play') or {}
            if not isinstance(_pp, dict):
                continue
            if str(_pp.get('type') or '').lower() not in ('rl', 'spread'):
                continue
            # 2026-10-24: this still filtered on the old short-only constant,
            # so a long-band game never had its two-sided quotes FETCHED and
            # then failed later with "no 2+ books post that side" — 25 of them
            # on the 10-24 slate. The pre-pass has to use the same per-sport
            # band the flip itself uses, or it starves the flip of prices.
            _pb = _FLIP_BAND_BY_SPORT.get(sport, _FLIP_SPREAD_MAX_MAGNITUDE)
            try:
                if _pb is None or abs(float(_pp.get('line'))) <= _pb:
                    _flip_need.add(str(_g.get('game_id')))
            except (TypeError, ValueError):
                continue
    _flip_px = _flip_prices(sport, _flip_need) if _flip_need else {}
    # == 2026-10-30 . A FLIP MUST BE ALL-OR-NOTHING ACROSS SURFACES ====
    # The flip exists twice: flip_football_spreads.py rewrites
    # primary_play at SOURCE and refuses a game whose side is already
    # published (it would show one number and grade another), and this
    # composer flips again at PUBLISH time. The guard below already
    # stops a double flip when the source one landed (_flipped_from).
    # The other direction was missing: when the source flip REFUSED,
    # this one went ahead, so the Sharp shipped the flipped side while
    # every surface reading primary_play shipped the original. Tonight
    # that put both sides of two NCAAF games on the record -- Sharp on
    # Kent State -7 and Charlotte +8.5, the Degen on Sacramento State
    # +8.5 and Tulane -8.5. Mutually exclusive; one surface had to lose.
    #
    # So this asks the SAME question the source flip asks, through the
    # same helper, rather than a second opinion about it. If the side is
    # already out there, the Sharp does not flip -- and does not publish
    # the engine's side either, because that is the 18.2% half of this
    # market. It drops the game, which is what the unpriced branch below
    # already does for the same reason.
    try:
        from flip_football_spreads import receipted as _flip_receipted
        _already_published = _flip_receipted(sport, _today_et())
    except Exception as _e:                                # noqa: BLE001
        # Fail CLOSED: an unknown publication state means we cannot
        # promise all-or-nothing, and a contradiction on the record is
        # worse than a missing pick.
        print(f'  ! cannot read published spread sides for {sport} '
              f'({type(_e).__name__}: {_e}) -- refusing every flip')
        _already_published = set(_flip_need)
    if _flip_need:
        print(f'  {sport} short-spread flip candidates: {len(_flip_need)} '
              f'games, two-sided quotes found: {len(_flip_px)}, '
              f'already published elsewhere: '
              f'{len(_flip_need & _already_published)}')
    picks = []
    dropped_unactionable = 0
    for g in rows:
        pp = g.get('primary_play') or {}
        if not isinstance(pp, dict): continue
        # 2026-09-13 ANCHOR REFUSE (football-only). Any pick where the
        # market spread anchor fired (weight > 0) is refused from the
        # Sharp Card entirely. Signal_attribution data as of 9/13: anchor-
        # fired picks hit 30% (12-28) — anchored picks are the ensemble
        # saying "market disagrees strongly, we're blending toward it"
        # and historically we lose that trade. Refuse > cap because Sharp
        # Card is our highest-conviction surface.
        if is_football:
            try:
                aw = float(g.get('spread_anchor_weight') or 0)
                if aw > 0:
                    dropped_anchor += 1
                    continue
            except (TypeError, ValueError):
                pass
        # 2026-09-06 sanitize: primary_play.type='pass' means Jerry chose
        # NO ACTION. Don't publish these — they'd render as broken items
        # on the sharp card. If we want a "no plays tonight" empty state
        # that's handled at render, not composition.
        if (pp.get('type') or '').lower() == 'pass':
            dropped_pass += 1
            continue
        # ══ 2026-12-17 · A WITHDRAWN PICK IS NOT A CANDIDATE ════════
        # `_unactionable` has been stamped on withdrawn picks since
        # 2026-11-05 and this file never read it; the COVERAGE demotion
        # that came with it only ranks a pick last, it does not exclude
        # one. 362 NCAAB context rows carry the marker.
        # See posted_market_gate.refuses_card_placement.
        try:
            from posted_market_gate import refuses_card_placement as _rcp
            _no, _why = _rcp(pp)
        except Exception:                                      # noqa: BLE001
            _no, _why = False, None
        # ══ 2026-12-17 · A COLLEGE TOTAL THAT SIDES WITH THE MONEY ═════
        # Measured: our NCAAB total pick hits 47.17% (n=265) when it agrees
        # with the pre-tip money and 54.13% (n=436) when it does not; NCAAF
        # 43.66% vs 49.67%. The sign REVERSES in NBA/NHL/NFL, so the module
        # scopes itself to the two college sports -- see total_money_fade.
        # Called HERE and not only at the context build because flow lands
        # midday-plus and the morning slate has none.
        if not _no:
            try:
                from total_money_fade import refuses_total as _rft
                _no, _why = _rft(g.get('sport') or sport, pp, g)
            except Exception:                                  # noqa: BLE001
                _no, _why = False, None
        if _no:
            dropped_unactionable += 1
            if dropped_unactionable <= 5:
                print(f"    refused {g.get('away_team')} @ "
                      f"{g.get('home_team')}: {_why}")
            continue
        # ══ 2026-10-09 · NO NCAAF TOTALS ON THE SHARP ══════════════════
        # Three independent measurements, not one thin sample:
        #   graded NCAAF total receipts   40.7% hit · -21.8% ROI · n=28
        #   the NCAAF totals model        30.8% hit · -16.09u   · n=39
        #   the MARKET itself             OVER 49.99% on 6,329 games
        # The third is the one that settles it: at n=6,329 the NCAAF
        # over/under is a coin flip to within ~1pp, so there is nothing to
        # select on. Our two surfaces then landed well BELOW that coin flip
        # while paying vig.
        #
        # This is a GUARD, not a cleanup: as of today the NCAAF slate
        # generates 46 spread + 24 ML picks and ZERO totals, so it removes
        # nothing from tomorrow's card. It exists so totals cannot come back
        # silently if an upstream change starts emitting them again — the
        # failure mode that produced the -21.8% in the first place.
        #
        # Deliberately NOT applied to NFL: NFL totals are a different
        # question and the wind lens (nfl_wind_total_lens.py) found the one
        # measured totals edge we have. Scope the gate to the sport the
        # evidence covers.
        if sport == 'NCAAF' and (pp.get('type') or '').lower() == 'total':
            dropped_ncaaf_total += 1
            continue
        # ══ 2026-10-23 · NO FOOTBALL SPREADS ON THE SHARP (B156) ═════════
        # Measured on the reconciled receipt basis, per sport x market:
        #
        #   NFL   rl   2-11-1   15.4%   -5.24u
        #   NCAAF rl  16-19     45.7%   -4.48u
        #                       ------  ------
        #   together  18-30-1           -9.72u  on n=49
        #
        # That is over HALF of every unit this surface has lost outside MLB
        # (non-MLB lifetime: 55-66-1, -19.07u), from a single market. NFL rl
        # at 15.4% is not variance at n=14 — it is the same signal as
        # project_nfl_curated_spread_is_the_leak_1018, which measured the
        # curated NFL spread at 27.1% CI[16.6,41.0] and ROI -45.9%, with NO
        # projection beating the close on any of six slope tests.
        #
        # ML is deliberately left alone: NFL ml is 5-3 (-0.36u, essentially
        # flat) and the 10-18 work found the NFL ML read at +10.7%. The
        # instruction from that finding was "cap spreads, never ML", and this
        # implements exactly that on the highest-conviction surface.
        #
        # Scoped to football only. NHL rl is also negative (6-11, -4.30u) but
        # the puckline is a different market with a different distribution,
        # and NHL belongs to the B141 assessment rather than this gate.
        #
        # ══ 2026-10-23 REVISED · BAND, NOT BLANKET. See _flip_prices. ══
        # Long spreads (|line| > 7) are refused outright: flipped they are
        # 124-129 (49.0%, n=253), which is a coin flip, and unflipped they are
        # the -9.72u this ban was written for. Short spreads (<= 7) fall
        # through to the flip block at the end of the loop, which publishes
        # the OPPOSITE side. A short spread with no usable line is refused
        # here rather than guessed at.
        if is_football and (pp.get('type') or '').lower() in ('rl', 'spread'):
            # ══ 2026-10-26 · B209 · NFL SPREADS REFUSED OUTRIGHT HERE ══
            # 5-13 (27.8%, ROI -47.31%) on this surface, priced at what we
            # published. The Sharp's lifetime profit is +6.25u and this
            # market alone costs it -8.51u, so refusing it more than
            # doubles the surface. NFL ML is untouched.
            try:
                from flip_football_spreads import (
                    CURATED_SPREAD_BANNED_SPORTS as _CSB)
            except ImportError:
                # A renamed import left the Sweat Card flip silently dead
                # for weeks (generate_sweat_card.py:1042). Fail LOUD rather
                # than quietly publishing a measured loser again.
                print('  !! B209 gate unavailable (import failed) -- '
                      'refusing NFL spreads by fallback')
                _CSB = {'NFL'}
            # ══ 2026-11-08 · ANDY'S 10-29 DECISION REACHED ONE SURFACE ══
            # ANDY, 10-29: "Banning nfl spread is a no go, that's why we
            # just changed engine right? ... we agreed to add them manually
            # that's why we discussed it."
            #
            # generate_sweat_card acted on that the same day and made the
            # refusal conditional. THIS composer never did, so the two
            # curated surfaces have disagreed about NFL spreads for ten
            # days, and on tonight's NFL Sunday board that cost The Sharp
            # every game pick it had: 9 NFL spreads refused outright, and
            # with NCAAB/NBA dropped for price and NHL for edge, the card
            # composed 0 game picks from 42 games and floor-filled instead
            # (feedback_fix_every_writer_to_the_table -- one surface fixed
            # is not the fix).
            #
            # The reasoning carries over unchanged, because so does the
            # measurement window: the 5-13 / -47.31% that justified the ban
            # here was logged 10-26, on picks produced BEFORE
            # apply_stored_edge_cap existed, when 17 of 19 NFL picks
            # carrying a model edge carried a NEGATIVE one. A population of
            # picks whose own model says the price is better than the model
            # SHOULD lose at that rate. n=18 is also far under the n>=30
            # gate, so it was never a rule in the first place.
            #
            # So the refusal now tests the thing that was actually wrong:
            #   * a HAND-SET pick is always admitted -- Andy asked twice.
            #   * an auto pick needs a POSITIVE stored model edge.
            #   * anything else is still refused, and says which test it
            #     failed rather than just naming the sport.
            # Identical rule to generate_sweat_card.py, so the two surfaces
            # can no longer disagree about the same game.
            #
            # On tonight's board this admits exactly one: HOU -6 at
            # +0.99pp. If positive-edge NFL spreads go on to lose, that is
            # a measurable claim on a clean population and the blanket
            # comes back on evidence.
            if sport in _CSB:
                _b209_manual = bool(pp.get('_manual_correction')
                                    or pp.get('_manual_override')
                                    or pp.get('_manual_pick'))
                _b209_edge = pp.get('_model_edge_pp')
                _b209_edge_ok = (isinstance(_b209_edge, (int, float))
                                 and float(_b209_edge) > 0)
                if not _b209_manual and not _b209_edge_ok:
                    # Its OWN counter: reusing dropped_football_spread made
                    # the run log say "LONG spreads refused (|line| > 7)"
                    # about a 4.5-point spread refused for being NFL at all.
                    # A counter that mislabels its own reason is the same
                    # defect as a silent default.
                    _b209_why = ('no stored model edge'
                                 if not isinstance(_b209_edge, (int, float))
                                 else f'edge {float(_b209_edge):+.2f}pp')
                    print(f'  B209: refused NFL spread {pp.get("label")} '
                          f'({_b209_why})')
                    dropped_b209_nfl_spread += 1
                    continue
                print(f'  B209 EXEMPT: NFL spread {pp.get("label")} '
                      + ('hand-set by Andy' if _b209_manual
                         else f'carries a positive edge '
                              f'{float(_b209_edge):+.2f}pp'))
            try:
                _mag = abs(float(pp.get('line')))
            except (TypeError, ValueError):
                dropped_football_spread += 1
                continue
            # ══ 2026-10-24 · THE BAND IS PER SPORT ══
            # NCAAF long (>7) flipped is 49.0% on n=253 — a coin flip on most
            # of its volume, so NCAAF stays short-only. NFL does not behave
            # that way: long flipped 64.3% (n=14), short 61.5% (n=39), and the
            # combined set 67.6% on n=68 with CI[55.8,77.6] clearing
            # breakeven. No band exclusion is justified for NFL, and applying
            # NCAAF's rule to it was discarding the better half of the
            # evidence.
            _band = _FLIP_BAND_BY_SPORT.get(sport, _FLIP_SPREAD_MAX_MAGNITUDE)
            if _band is not None and _mag > _band:
                dropped_football_spread += 1
                continue
        # ══ 2026-09-29 · A PICK THAT SAYS "NO EDGE" IS NOT A PICK ══
        # Today's Sharp Card published, verbatim:
        #
        #   Boston Bruins ML  -120  STRONG  conv=62
        #   "Bruins · 56% vs 55% implied — no edge"
        #
        # The engine wrote the refusal into its own sub-line and still emitted
        # tier STRONG, and the card published it at 1.5 units. A subscriber
        # reads the reason we gave them for the play and it tells them not to
        # make it.
        #
        # The 'pass' check above only catches type == 'pass'. This pick's type
        # is 'ml' — the ensemble declined on MAGNITUDE (1pp of edge, under its
        # own threshold) rather than on direction, and nothing downstream
        # treated that as a refusal.
        #
        # Gated here, at the publish surface, because that is where the harm
        # is: the upstream NHL ensemble emitting STRONG while printing "no
        # edge" is the real bug and wants its own fix, but until then no
        # amount of upstream tidying should let this reach a paying user.
        # Matched on the engine's own words so it cannot drift out of sync
        # with a threshold constant defined somewhere else.
        _sub = str(pp.get('sub') or '').lower()
        if 'no edge' in _sub:
            dropped_no_edge += 1
            continue
        # 2026-09-08 LR SHADOW GATE (parallel to _compose_mlb_sides).
        # For NCAAF this catches ~100% of shadow-endorsed conflicts since
        # NCAAF total LR runs in shadow-only mode by design. For NFL,
        # catches whatever shadow coverage exists (~41% today).
        if _lr_shadow_conflict(pp):
            dropped_lr_conflict += 1
            continue
        tier = pp.get('tier')
        # (1) LEAN gate for football
        # ══ 2026-10-24 · A LEAN FOOTBALL SPREAD IS ELIGIBLE *IF* FLIPPED ══
        # ANDY, week 7: "NFL enignw went like 2-9-1 last wekee ... you refuse
        # to change anything but hcoos to go into this wekekend with no change
        # and expect different results."
        #
        # The LEAN gate exists because a low-conviction football pick is not
        # worth publishing. That reasoning is sound for OUR side and backwards
        # for the flip, where our conviction is an anti-signal. Measured on
        # every graded NFL spread receipt:
        #
        #   as published, all tiers      22-46   32.4%
        #   FLIPPED, all tiers           46-22   67.6%  n=68  CI[55.8,77.6]
        #   FLIPPED, tier=STRONG         22-4    84.6%  n=26  CI[66.5,93.9]
        #   FLIPPED, untiered game_read  24-18   57.1%  n=42  CI[42.2,70.9]
        #
        # The 84.6% subset does not exist this week: the engine produced ZERO
        # STRONG football picks on the 10-25 slate, only LEAN and COVERAGE. So
        # holding the STRONG-only gate means NFL contributes nothing at all,
        # which is how a 4-9 week becomes another 4-9 week.
        #
        # Flipping is better than publishing on EVERY NFL subset measured —
        # 57% against 43% untiered, 85% against 15% at STRONG. The honest
        # read on a LEAN flip is "modestly positive, interval still spans
        # breakeven", and that is strictly better than shipping our own side
        # at 32%. So a LEAN football SPREAD survives this gate, and only
        # because the flip block at the end of the loop will invert it; a LEAN
        # ML or total is still dropped, because neither was measured.
        # 2026-10-24: widened from LEAN to EVERY tier, for spreads only.
        # Jerry's NCAAF went 0-5 yesterday with 3 of 3 spreads losing. A tier
        # gate that admits nothing while the surface goes 0-5 is not
        # discipline. Our conviction is an anti-signal on this market, so the
        # tier tells us nothing about whether to flip — only the market does.
        _lean_flip_ok = (is_football
                         and str(pp.get('type') or '').lower()
                         in ('rl', 'spread'))
        # ══ 2026-11-04 · FLOOR SINK ════════════════════════════════════
        # ANDY set the band at 3-5 a day. On a thin slate the tier gate can
        # take the whole card to 0 (it did twice in the last 30 days), so a
        # pick that fails ONLY this gate is carried through every remaining
        # guard — chalk fade, juice swap, price, no-edge, LR conflict — and
        # only then set aside as a floor candidate. PASS/SKIP never qualify.
        _below_tier = (not tier_gate(tier)) and (not _lean_flip_ok)
        if _below_tier and (below_tier_out is None
                            or tier in ('PASS', 'SKIP', '', 'None')):
            if is_football and tier == 'LEAN': dropped_lean += 1
            continue
        if _lean_flip_ok and not tier_gate(tier):
            lean_flip_admitted += 1
        # ══ 2026-11-08 · THE SHARP PUBLISHED WHAT TWO GATES REFUSED ══════
        # The floor fill put `Boston Celtics -12.5` on this card tonight --
        # the identical pick generate_sweat_card had just refused BY NAME in
        # the same run ("projection has AWAY by 8.4 but the pick lays
        # -12.5") and the identical pick jerry_anchor_potd was publishing as
        # Play of the Day. Three surfaces, one bad pick, and only one of
        # them was checking.
        #
        # The floor fill's own guards are real but orthogonal: cold-state
        # tier, the -200 ML trap, and whether the pick is priced. An `rl`
        # pick at -110 carrying tier COVERAGE clears all three, so nothing
        # there could ever have caught a self-contradicting line.
        #
        # The gate goes HERE, not in the floor block, because this is the
        # chokepoint both paths cross -- the earned path falls through to
        # picks.append() and the floor path to below_tier_out.append(), and
        # a guard on one of them is not a guard
        # (feedback_guard_belongs_at_the_chokepoint). Putting it above the
        # pricing work also means we never spend a line_history lookup on a
        # pick we are about to refuse.
        #
        # Imported, never restated, exactly as the Sweat Card does it: the
        # sign table lives in consistency_watchdog and a sport whose
        # convention is unproven there is SKIPPED rather than guessed
        # (today: NCAAF and NBA proven; NFL, NHL, NCAAB pass untested).
        # side_ok is included too -- coherence_ok returns True for every
        # moneyline, so on its own it cannot catch an ML on the wrong side
        # of our own projection.
        #
        # Measured on tonight's board: 3 refusals, all NBA spreads laying
        # 4.1 / 5.0 / 5.2 points more than our own projection.
        try:
            from retier_from_sport_bars import (
                coherence_ok as _coh_sharp, side_ok as _side_sharp)
            _inc_why = None
            for _g_fn in (_side_sharp, _coh_sharp):
                _g_ok, _g_why = _g_fn(sport, g, pp)
                if not _g_ok:
                    _inc_why = _g_why
                    break
            if _inc_why:
                dropped_incoherent += 1
                print(f'  ⛔ {sport} sharp: REFUSED {pp.get("label")!r} '
                      f'({tier}) — {_inc_why}')
                continue
        except ImportError:
            print('  !! sharp coherence gate unavailable — composing '
                  'UNCHECKED')
        # Sport-aware column aliases: MLB uses home_ml_close, NCAAF/NFL use close_home_ml
        home_ml = g.get('home_ml_close') or g.get('home_ml_odds') or g.get('close_home_ml')
        away_ml = g.get('away_ml_close') or g.get('away_ml_odds') or g.get('close_away_ml')
        side = pp.get('side')
        # (2) Chalky-STRONG fade — football only, big-spread + heavy ML juice
        if is_football and tier == 'STRONG' and FOOTBALL_CHALK_SPREAD_MAX_MAGNITUDE is not None:
            spread = g.get('close_spread')
            picked_ml = home_ml if side == 'HOME' else away_ml if side == 'AWAY' else None
            try:
                if (spread is not None and abs(float(spread)) > FOOTBALL_CHALK_SPREAD_MAX_MAGNITUDE
                    and picked_ml is not None and float(picked_ml) <= FOOTBALL_CHALK_ML_JUICE_MAX):
                    dropped_chalk += 1
                    continue
            except (TypeError, ValueError):
                pass
        side_ml = home_ml if side == 'HOME' else away_ml if side == 'AWAY' else None
        pick_type = pp.get('type') or 'ml'
        pick_label = pp.get('label') or '—'
        pick_line  = pp.get('line')
        pick_odds  = side_ml if pick_type == 'ml' else None
        # 2026-10-03 · price the spread, and say so when the line has moved.
        # See _spread_prices. The line itself is NOT silently rewritten to the
        # current market: the pick's edge was computed at pick_line, and moving
        # it would publish a bet we never evaluated. But showing a number the
        # book no longer offers is equally wrong, so the drift is surfaced and
        # the render/reader can see it. Measured today: 5 of 11 spread picks
        # had drifted a full point (Hawaii -2.5 vs market -3.5, James Madison
        # -19.5 vs -18.5), three of them in our favour.
        line_moved = None
        if pick_type in ('rl', 'spread'):
            _q = _px.get((g.get('game_id'), pick_type)) or \
                 _px.get((g.get('game_id'), 'rl')) or \
                 _px.get((g.get('game_id'), 'spread'))
            if _q and pick_odds is None:
                pick_odds = _q.get('price')
            # ══ 2026-11-04 · NHL's PUCK-LINE PRICE IS ON THE CTX ROW ═════
            # jerry_reads is the only price source here, and NHL has no
            # priced read today, so both puck-line picks were refused by
            # receipt_invariants ("rl receipt with no pick_odds") and the
            # deck published ungradeable. The price was on the same ctx row
            # the pick came from the whole time.
            #
            # This is not a -110 substitute: a puck line is plus money for
            # the favourite (tonight -1.5 home prices are +180, +103, +170,
            # +150), so defaulting it would misstate every ROI figure it
            # touches. Read the real number or stay unpriced.
            if pick_odds is None and sport == 'NHL':
                _pk = ('close_puckline_home_price'
                       if str(side or '').upper().startswith('HOME')
                       else 'close_puckline_away_price')
                _pv = g.get(_pk)
                if _pv is not None:
                    try: pick_odds = int(float(_pv))
                    except (TypeError, ValueError): pass
            # ══ 2026-11-04 · LAST RESORT: THE BOOKS THEMSELVES ═══════════
            # See _lh_spread_quotes. This is what makes an NCAAB spread
            # bettable and gradeable at all - its price lives nowhere else.
            # The line is NOT rewritten from here: the pick's edge was
            # computed at pick_line, so the drift is reported instead
            # (line_moved, below) and the number we published stands.
            if pick_odds is None and _lhq:
                _sd2 = ('home' if str(side or '').upper().startswith('HOME')
                        else 'away' if str(side or '').upper().startswith('AWAY')
                        else None)
                if _sd2:
                    _qq = _lhq.get((_lh_name(g.get('away_team')),
                                    _lh_name(g.get('home_team')), _sd2))
                    if _qq and _qq.get('price') is not None:
                        pick_odds = _qq['price']
                        print(f'    [price] {sport} {pick_label}: '
                              f'{pick_odds:+d} from line_history '
                              f'({_qq["n"]} books)')
            try:
                _mkt = g.get('close_spread')
                if _mkt is not None and pick_line is not None and \
                        abs(abs(float(_mkt)) - abs(float(pick_line))) >= 0.25:
                    # ══ 2026-11-18 · THE PAIR HAS TO BE THE SAME MEASURE ══
                    # The detection above is magnitude-based and right. The
                    # DISPLAY was not: it stored a SIGNED pick_line beside an
                    # UNSIGNED market_now, so today's OKC row read
                    # {'pick_line': -6.5, 'market_now': 7.5} — a reader sees
                    # fourteen points of movement on a line that moved one,
                    # and cannot tell which way it went.
                    #
                    # close_spread's own sign is not usable here: it is
                    # HOME-relative in NBA/NCAAF/NCAAB and AWAY-relative in
                    # NFL. So the magnitude is re-signed to the PICK's own
                    # convention, which is the only frame the two numbers
                    # share. Now -6.5 -> -7.5 reads as laying one more point,
                    # and +2.5 -> +1.5 as taking one fewer.
                    _m = abs(float(_mkt))
                    line_moved = {'pick_line': float(pick_line),
                                  'market_now': (_m if float(pick_line) >= 0
                                                 else -_m)}
            except (TypeError, ValueError):
                pass

        # 2026-09-22 NO-PRICE GATE. An ML pick with no market moneyline
        # was published anyway, carrying odds=null — the shape the three
        # NHL preseason plays shipped in. A moneyline with no moneyline
        # is not a bet: it cannot be staked, cannot be graded for ROI,
        # and cannot be sized (units fall back to a tier default, so it
        # looked like a confident 2u play).
        #
        # Note projected_home_ml is OUR projection, not a market price —
        # never substitute it here. If no book prices the game, we have
        # no edge to measure against and nothing to publish.
        if pick_type == 'ml' and side_ml is None:
            dropped_no_price += 1
            continue

        # ══ 2026-10-03 · NON-POSITIVE EDGE IS NOT A PLAY ══
        # Andy: "if its a known leak we need to fix, if we know the system is
        # bias we need to fix not just continue doing what we're doing."
        #
        # Measured on NHL: picks on the favourite 9-12 (42.9%, n=21) at
        # -37.7% ROI, and 7 of 16 live ML picks carried ZERO or NEGATIVE edge
        # against the price — Minnesota Wild -182 with conviction 62 against
        # 64.5% implied is -2.5pp, and it shipped onto this card at 0.5u.
        # A coin-flip hit rate times favourite juice is the whole leak.
        #
        # model_edge now caps a non-positive edge to COVERAGE, but that is
        # not sufficient HERE for two reasons:
        #   1. this composer gates NHL/NBA/NCAAB with _is_any_tier, so a
        #      COVERAGE pick still reaches the card;
        #   2. prop_publish_lock pins tier at first publish, so a pick
        #      already published at LEAN cannot be demoted retroactively —
        #      correct for record integrity, useless as a guard.
        # So the card decides from the PRICE AND CONVICTION in front of it,
        # which no lock can stale out.
        #
        # ML only: edge_pp is meaningless for a spread or total (it returns
        # None), and conviction on a rerouted pick is a win probability, not
        # a cover probability.
        if pick_type == 'ml':
            try:
                from model_edge import edge_pp as _epp
                _e = _epp(pp.get('conviction'), side_ml, 'ml')
                if _e is not None and _e <= 0:
                    dropped_no_edge += 1
                    continue
            except ImportError:
                pass

        # (5) 2026-09-06 sole-pick juice cap. If the primary_play is an ML
        # juicier than SOLE_PICK_ML_JUICE_MAX, auto-swap to the spread
        # side of the same team so users don't stake 2u to win 0.5u.
        # Ledger surface builds its own composer and keeps heavier chalks.
        # Requires close_spread to be present; else we skip the pick
        # rather than publish an over-juiced ML.
        juice_swapped = False
        if pick_type == 'ml' and side_ml is not None:
            try:
                if float(side_ml) < SOLE_PICK_ML_JUICE_MAX:
                    close_spread = g.get('close_spread')
                    _hp = _CLOSE_HOME_POSITIVE_SWAP.get(
                        str(sport or '').upper())
                    if _hp is None:
                        # Convention unproven for this sport -- refuse rather
                        # than publish a line whose sign we are guessing.
                        dropped_swap_unproven += 1
                        continue
                    if close_spread is not None:
                        # Pick-side line under the sport's OWN convention.
                        # hp True  (NFL): positive close_spread = home favoured
                        #   -> HOME lays -sp, AWAY takes +sp
                        # hp False (NCAAF/NBA/NCAAB): negative = home favoured
                        #   -> HOME lays  sp, AWAY takes -sp
                        sp = float(close_spread)
                        if _hp:
                            spread_line = -sp if side == 'HOME' else sp
                        else:
                            spread_line = sp if side == 'HOME' else -sp
                        team = g.get('home_team') if side == 'HOME' else g.get('away_team')
                        sign = '+' if spread_line > 0 else ''
                        pick_type = 'spread'
                        pick_label = f'{team} {sign}{spread_line:g}'
                        pick_line = spread_line
                        pick_odds = -110
                        juice_swapped = True
                    else:
                        # No spread available — skip rather than publish over-juiced ML
                        continue
            except (TypeError, ValueError):
                pass

        # ══ 2026-10-23 · THE FLIP. Last gate, by design — see _flip_prices.
        # Everything above has judged the pick as the engine produced it. What
        # survives to here is what WOULD have been published, and on a short
        # football spread that is the thing measured at 4-18 (flipped 18-4,
        # 81.8%, n=22). So the side, the line, the label and the price are all
        # replaced with the other side of the same bet.
        #
        # juice_swapped is excluded deliberately. That pick is a football ML
        # rerouted onto the spread for juice, and the ML read is our one
        # football market with a positive edge (+10.7%,
        # project_nfl_curated_spread_is_the_leak_1018, whose instruction was
        # "cap spreads, never ML"). Flipping it would fade the signal that
        # works. Only a pick the engine ITSELF called as a spread is flipped.
        flipped = None
        # ══ NEVER FLIP A PICK THAT WAS ALREADY FLIPPED AT SOURCE ══
        # flip_football_spreads.py --over-receipts now rewrites primary_play
        # itself, so Jerry's read and the badge argue the flipped side. This
        # composer flipping it a SECOND time would land the Sharp back on the
        # original number while the read argued the other one -- silently
        # undoing the whole thing and reintroducing the exact badge/read
        # contradiction. The marker is the only reliable signal: the line
        # alone cannot tell a flipped pick from one the engine made.
        # ══ NEVER FLIP A PICK ANDY SET BY HAND ══════════════════════════
        # 2026-10-24. The guard below checked only _flipped_from, so a MANUAL
        # override sailed straight into the flip and came out inverted: three
        # picks hand-curated minutes earlier were published as USC -2.5,
        # Utah State +14 and Georgia State -2.5 -- the exact opposite side of
        # what the owner chose. set_manual_pick.py's whole contract is that
        # the override reaches all three surfaces intact, and the flip broke
        # it silently because `manual` is a different key.
        #
        # An override is a deliberate decision with a recorded prior value.
        # It is never a candidate for a statistical inversion.
        # 2026-11-14: `_flipped_from` is not the only word for a flip.
        # defensive_gates writes `_oc_flipped` for the oddscrowd fade, so a
        # pick that gate had ALREADY inverted was still eligible here --
        # a double flip, landing back on the original side wearing the
        # flipped label. was_flipped() reads every marker (flip_markers.py).
        _src_flipped = (was_flipped(pp)
                        or bool(pp.get('manual'))
                        or isinstance(pp.get('_manual_correction'), dict)
                        or isinstance(pp.get('_unflipped_from'), dict))
        if (is_football and pick_type in ('rl', 'spread')
                and not juice_swapped and not _src_flipped):
            if str(g.get('game_id')) in _already_published:
                dropped_flip_contradiction += 1
                _k = 'side already published elsewhere'
                flip_skips[_k] = flip_skips.get(_k, 0) + 1
                continue
            flipped, _why = _flip_short_spread(pp, g, _flip_px)
            if flipped is None:
                # No honest price for the other side means no bet. Dropping
                # beats publishing the original side, which is the 18.2% half
                # of this market, and beats inventing a price.
                dropped_flip_unpriced += 1
                flip_skips[_why] = flip_skips.get(_why, 0) + 1
                continue
            side = flipped['side']
            pick_line = flipped['line']
            pick_label = flipped['label']
            pick_odds = flipped['price']
            side_ml = away_ml if flipped['side'] == 'AWAY' else home_ml
            flipped_spread += 1

        units = _units_for_pick(pp.get('tier'), pick_type,
                                 pick_odds,
                                 side_price_american=side_ml,
                                 conviction=pp.get('conviction'))
        if units <= 0: continue
        _it = {
            'sport': sport,
            'matchup': f"{g.get('away_team')} @ {g.get('home_team')}",
            'tier': pp.get('tier'),
            'pick': pick_label,
            'type': pick_type,
            'reason': (((f"fades our own {flipped['from_label']} read — "
                         f'short football spreads flipped are 18-4 (n=22)')
                        if flipped else (pp.get('sub') or ''))
                       + (' [juice-cap swap: ML→spread]' if juice_swapped else '')),
            'odds': pick_odds,
            'line': pick_line,
            'units': units,
            'juice_swapped': juice_swapped,
            'line_moved': line_moved,
            # ══ 2026-09-26 · game_id + conviction, for EVERY sport ══
            # _compose_mlb_sides has carried these since 2026-09-17 with the
            # note "preserve conviction + game_id so publish_lock at
            # write-time can snapshot (sport, market, source_id) → tier +
            # conviction". That fix was never applied here, so NCAAF, NFL,
            # NBA, NHL and NCAAB shipped every side pick with game_id=None.
            #
            # Three consequences, all live:
            #  1. publish_lock cannot key a football side, so the pick is
            #     free to change after users have seen it. Andy 09-26:
            #     "it was Clemson in the sharp but Cal ML was the take in
            #     app." Both were true — the card froze primary_play at
            #     15:53 and the read regenerated at 21:17 after the NCAAF
            #     LR pass flipped the side ("LR sees coin flip p=0.46 —
            #     legacy demoted"). Nothing reconciled them, and nothing
            #     could, because there was no id to lock.
            #  2. Grading by game_id join is impossible, which is why
            #     Clemson ML sat ungraded after the game finished.
            #  3. The card rendered conviction=None on every football pick
            #     while MLB showed 88/80/78.
            #
            # NHL opens 10-08 and NBA 10-21, so this had to land before
            # either sport puts a side on the Sharp.
            'conviction': pp.get('conviction'),
            'game_id': g.get('game_id'),
            # The published side, spelled out on the item, so the receipt
            # writer and the grader both read the side we actually took and
            # nothing downstream has to re-derive it from primary_play.
            'side': side,
            'flipped_from': ({'side': flipped['from_side'],
                              'line': flipped['from_line'],
                              'label': flipped['from_label'],
                              'books': flipped['books']}
                             if flipped else None),
        }
        if _below_tier:
            _it['_floor_candidate'] = True
            below_tier_out.append(_it)
            continue
        picks.append(_it)
    # ══ 2026-11-04 · A SILENT DROP READS AS "NO OPINION" ════════════════
    # This breakdown was gated on `is_football`, so for NBA, NHL and NCAAB
    # the composer could take 10 games to 0 items and print nothing but the
    # total. Tonight NCAAB had 10 games and 9 LEAN picks and contributed 0,
    # and there was no way to see which gate ate them without editing the
    # file. Report for every sport — the whole point of the counters is to
    # tell us which gate is responsible (feedback_green_step_that_writes_
    # nothing: assert the OUTPUT moved, and when it did not, say why).
    _drops = {
        'LEAN': dropped_lean, 'chalky-STRONG': dropped_chalk,
        'no-play': dropped_pass, 'anchor': dropped_anchor,
        'unactionable/floor': dropped_unactionable,
        'no-price': dropped_no_price, 'no-edge': dropped_no_edge,
        'incoherent': dropped_incoherent,
        'lr-conflict': dropped_lr_conflict,
        'swap-unproven': dropped_swap_unproven,
        'flip-unpriced': dropped_flip_unpriced,
        'flip-contradiction': dropped_flip_contradiction,
    }
    _nz = {k: v for k, v in _drops.items() if v}
    if _nz:
        print(f'  {sport} drops: '
              + '  '.join(f'{k}={v}' for k, v in sorted(_nz.items())))
    if dropped_lr_conflict:
        print(f'  {sport} LR-shadow-conflict drops: {dropped_lr_conflict}')
    if dropped_ncaaf_total:
        # Printed whenever it fires precisely BECAUSE it should normally be
        # zero. A nonzero count means something upstream started emitting
        # NCAAF totals again and wants looking at, not silently discarding.
        print(f'  {sport} totals refused: {dropped_ncaaf_total} '
              f'(NCAAF over/under is 49.99% on 6,329 games — nothing to pick)')
    if dropped_b209_nfl_spread:
        print(f'  B209: {dropped_b209_nfl_spread} NFL spread(s) refused '
              f'outright — curated NFL spreads are 5-13 (27.8%, '
              f'ROI -47.3%) on this surface')
    if dropped_football_spread:
        # Unlike the NCAAF totals guard, this one SHOULD fire — football
        # spreads are a live market the engine keeps producing. Printed so the
        # volume being refused is visible rather than silently absorbed.
        print(f'  {sport} LONG spreads refused: {dropped_football_spread} '
              f'(|line| > {_FLIP_SPREAD_MAX_MAGNITUDE:g}; flipped they are '
              f'49.0% on n=253 — a coin flip)')
    if lean_flip_admitted:
        print(f'  {sport} LEAN spreads admitted for flipping only: '
              f'{lean_flip_admitted} (our side of these is 32%; flipped 68%)')
    if flipped_spread:
        print(f'  {sport} SHORT spreads flipped onto the other side: '
              f'{flipped_spread} (our side of this band is 4-18, n=22)')
    if dropped_swap_unproven:
        print(f'  {sport}: {dropped_swap_unproven} over-juiced ML(s) '
              f'DROPPED - no proven close_spread sign convention for this '
              f'sport, so the juice swap would guess the line sign')
    if dropped_flip_contradiction:
        print(f'  {sport}: {dropped_flip_contradiction} short-spread '
              f'flip(s) DROPPED - the unflipped side is already '
              f'published on another surface, so flipping here would '
              f'put both sides of the game on the record')
    if dropped_flip_unpriced:
        # Printed with the reasons because the usual one is "no 2+ books post
        # the flipped line", which means the market moved off our number and
        # is a fact about the board, not a bug.
        print(f'  {sport} short spreads dropped for no two-sided price: '
              f'{dropped_flip_unpriced} {flip_skips}')
    if dropped_no_edge:
        # Printed unconditionally, not just for football: a pick refused for
        # declaring its own lack of edge is the engine contradicting itself,
        # and that belongs in the log rather than vanishing into a count.
        print(f'  {sport} self-declared-no-edge drops: {dropped_no_edge}')
    if dropped_no_price:
        print(f'  {sport} no-market-price drops: {dropped_no_price} '
              f'(ML pick with no book moneyline — unbettable)')
    return picks


#: Below this, odds_picked_side_median is DECIMAL, not American.
#: American prices never fall strictly between -100 and +100, so the band
#: is unambiguous and the test needs no feed-version flag.
_DECIMAL_ODDS_CEILING = 100.0

#: Apply SOLE_PICK_ML_JUICE_MAX to UFC moneylines. Set False to go back to
#: shadow-only (the log keeps printing the count either way). See the note
#: in _compose_ufc -- Andy promoted this on 2026-10-31.
UFC_ENFORCE_ML_JUICE_CAP = True


def _decimal_to_american(d: float) -> int:
    """Decimal price -> American. 1.375 -> -267, 2.50 -> +150.

    == 2026-10-31 . THE UFC FEED SPEAKS DECIMAL AND NOTHING TRANSLATED IT =
    `odds_picked_side_median` carries a DECIMAL price (1.24, 1.34, 1.375).
    _compose_ufc passed it straight through as if it were American, which
    broke four things at once and none of them raised:

      1. pick_odds stored 1.375 into an int column -> 1. A price of +1 is
         not a price any book posts, and settle() scores a WIN on it as
         +0.01u, so every UFC row quietly understated the Sharp's ROI.
      2. The label rendered "Zach Reese ML  (+1.24)" to users -- we showed
         a number no sportsbook has ever hung.
      3. `halve` tests `odds <= -180`. A decimal price is always POSITIVE,
         so the heavy-favourite stake cut could never fire, and -417 chalk
         went out at full units.
      4. SOLE_PICK_ML_JUICE_MAX (-300) never saw a real price either.

    Converted, tonight's four read -417 / -308 / -294 / -267, which match
    the same fights' game_read prices exactly -- that agreement is what
    confirms the field is decimal rather than a differently-scaled American.

    UFC's own live record is the reason this matters: 13-8, 61.9%, but
    ROI -12.83% (n=21, under the n>=30 gate, so directional only). Winning
    most of your bets and losing money is the heavy-favourite signature,
    and the juice cap is the control that exists to catch it.
    """
    if d <= 1.0:            # decimal 1.0 pays nothing; not a tradeable price
        return 0
    return int(round((d - 1.0) * 100.0)) if d >= 2.0         else -int(round(100.0 / (d - 1.0)))


def _compose_ufc(ufc_reads: list) -> list[dict]:
    picks = []
    shadow_juice = []
    for r in ufc_reads:
        inp = r.get('input_snapshot') or {}
        if not isinstance(inp, dict): continue
        side = r.get('call_side')
        picked = inp.get('fighter_a') if side == 'A' else inp.get('fighter_b')
        raw = inp.get('odds_picked_side_median')
        try:
            raw = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            raw = None
        # A decimal price converts; anything already outside the decimal band
        # is taken as American so a feed that switches units later still works.
        odds = None
        if raw is not None:
            odds = (_decimal_to_american(raw)
                    if abs(raw) < _DECIMAL_ODDS_CEILING else int(raw))
            if odds == 0:
                print(f'  ! UFC {picked}: unusable price {raw!r} -- dropped')
                continue
        base = _units_for_tier(inp.get('ev_tier'))
        halve = 0.5 if (odds is not None and odds <= -180) else 1.0
        units = base * halve
        if units <= 0: continue
        # == 2026-10-31 . ANDY PROMOTED THIS FROM SHADOW TO ENFORCED ====
        # Shipped as a shadow earlier today, because his standing rule was
        # that the Sharp must not get thinner. He then overrode it on
        # seeing what the decimal bug had put in front of users: "If picks
        # are incorrectly labeled in app causing users to act on somehting
        # that we dont believe in is unacceptable fix it."
        #
        # -417 IS something we do not believe in, and not as a matter of
        # taste -- SOLE_PICK_ML_JUICE_MAX is our own stated ceiling for a
        # sole ML play, and UFC's live record is the case for it: 13-8,
        # 61.9%, ROI -12.83% (n=21, under the n>=30 gate, so directional).
        # Winning most of your bets and losing money is what laying heavy
        # chalk looks like.
        #
        # The ceiling could never fire here before: a decimal price is
        # always positive, so no UFC pick had ever been tested against it.
        # Enforcing it costs volume -- tonight 2 of 4 UFC picks, taking the
        # Sharp from 9 items to 7 -- which is the trade he chose. Revert by
        # setting UFC_ENFORCE_ML_JUICE_CAP False; the shadow log stays
        # either way so the count is never lost.
        if odds is not None and odds < SOLE_PICK_ML_JUICE_MAX:
            shadow_juice.append(f'{picked} @ {odds}')
            if UFC_ENFORCE_ML_JUICE_CAP:
                print(f'  ! UFC {picked} @ {odds} is past '
                      f'SOLE_PICK_ML_JUICE_MAX ({SOLE_PICK_ML_JUICE_MAX}) '
                      f'-- DROPPED, a sole ML play at this juice is one we '
                      f'do not believe in')
                continue
        odds_str = f'  ({"+" if odds and odds > 0 else ""}{odds})' if odds else ''
        picks.append({
            'sport': 'UFC',
            'matchup': f"{inp.get('fighter_a')} vs {inp.get('fighter_b')}",
            'tier': inp.get('ev_tier') or '—',
            'pick': f'{picked} ML{odds_str}',
            'type': 'ml',
            'reason': f"Win prob {inp.get('win_probability_pct')}% @ {odds}",
            'odds': odds,
            'line': None,
            'units': units,
            # ══ 2026-11-14 · A PRIME LEG WITH NO CONFIDENCE NUMBER ══════
            # Every other sport's Sharp item carries `conviction`; this one
            # never did. The fetch at _fetch_all already SELECTS it and
            # gates on `conviction=gte.55`, so the value was in hand and
            # thrown away -- the two UFC legs on the 11-14 card shipped
            # tier=PRIME with the key absent entirely.
            #
            # Absent is the dangerous shape, not null: a consumer doing
            # `Number(conviction) || 55` renders "55% confidence" under a
            # PRIME badge, which is the exact fabrication that put an
            # invented tier on 58 live cards on 11-03
            # (feedback_falsy_zero_invented_a_tier_and_a_confidence).
            # Carry the real number so nothing downstream has to guess.
            'conviction': r.get('conviction'),
        })
    if shadow_juice:
        verb = 'DROPPED' if UFC_ENFORCE_ML_JUICE_CAP else 'kept (shadow only)'
        print(f'  UFC juice cap: {len(shadow_juice)} pick(s) past '
              f'SOLE_PICK_ML_JUICE_MAX ({SOLE_PICK_ML_JUICE_MAX}) {verb} '
              f'-- {", ".join(shadow_juice)}')
    return picks


# ═══════════════════════════════════════════════════════════════════════
# WRITE LAYER
# ═══════════════════════════════════════════════════════════════════════

def _publish(today: str, items: list[dict], dry_run: bool, force: bool = False,
             cold_state: dict | None = None, live_props: set | None = None,
             live_sides: dict | None = None):
    # 2026-09-09 PUBLISH LOCK.
    # Sharp Card was being overwritten on every cron cycle (~9 hours of
    # rewrites/day). Users bet based on 8am board, then 2pm cron shipped
    # different picks — trust destroyed. Once the card is published for
    # a given day, later crons skip the write. Odds/line updates still
    # flow via primary_play + jerry_reads elsewhere; the SHARP CARD
    # ITEMS themselves are what stay frozen for the user.
    #
    # Bypass with --force (manual admin correction) OR set env
    # SHARP_CARD_ALLOW_REPUBLISH=1 (rare emergency).
    #
    # 2026-09-12 HARD LOCK — added by Andy directive after NCAAF picks
    # flipped mid-day when I --force'd a republish at 11am ET to add
    # missing PRIME props. Users saw picks change — trust killer, and
    # Ledger would grade the LATEST pick, not what users saw. Fix: past
    # HARD_LOCK_ET_HOUR (default 11 = 11am ET), no republish is
    # accepted regardless of --force or SHARP_CARD_ALLOW_REPUBLISH.
    # Emergency override: SHARP_CARD_EMERGENCY_UNLOCK=1 (distinct env
    # so a stray --force can't sneak through). Once hard-locked, users
    # + Ledger + Ladder + POTD all agree on the same displayed picks
    # for the rest of the day. Backend re-scoring flows to tomorrow's
    # cron, not today's locked publication.
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    # == 2026-11-02 - THE LOCK HOUR WAS AN HOUR FAST IN EST ==========
    # Was `(utcnow() - 4h).hour`, carrying the comment
    # `# EDT - TODO: DST switch`. EST began 2026-11-01, so the constant
    # reads one hour fast and this lock sealed the card from 11:00 ET
    # instead of 12:00 ET, every day, through the winter.
    #
    # Caught live: at 12:05 ET it refused a republish saying
    # "13:00 ET past 12:00 lock". The republish it refused was today's
    # first-ever NBA prop content, after nba_pipeline had not run and
    # generate_prop_jerry_synthesis had NBA commented out of its
    # PROPS_TABLE. The hour it stole is an hour of correctable card.
    #
    # Fourth file today with a private copy of the ET conversion and the
    # same defect: sweat_dates.et_date_of, potd_publish_lock._et_hour,
    # jerry_anchor_potd, and here. 252 files still hold
    # `timedelta(hours=4)` (feedback_universal_vs_sport_specific).
    try:
        from sweat_dates import et_now as _et_now_shared
        _et_hour = _et_now_shared().hour
    except Exception:                                          # noqa: BLE001
        _et_hour = (_dt.now(_tz.utc) - _td(hours=4)).hour
    # 2026-09-18 Andy approved: bump lock 11 → 15 ET. Gives late-morning
    # window for view fixes / migration reloads to land before the card
    # freezes. Prior 11am lock trapped 5am cron output when a fix landed
    # after the lock hour (case: PRIME-honors-raw view migration 20260918c
    # applied ~13:00 ET, Sharp Card was already locked with stale PRIMEs).
    # 2026-09-19 Andy: "whatever comes out in the morning stays. No more
    # refreshing the sweat card, sharp, or jerry game analysis picks."
    # 15 → 12. Today's Sharp Card published 10:52 ET and republished at
    # 12:09 — legal under a 15:00 lock, and precisely the churn described
    # above. Kept in step with SWEAT_CARD_HARD_LOCK_ET_HOUR and
    # MLB_PICK_LOCK_ET_HOUR; if these three drift apart the card, the
    # pick and the read stop agreeing with each other.
    _HARD_LOCK_HOUR = int(os.environ.get('SHARP_CARD_HARD_LOCK_ET_HOUR', '12'))
    _emergency = os.environ.get('SHARP_CARD_EMERGENCY_UNLOCK') == '1'
    _past_lock = _et_hour >= _HARD_LOCK_HOUR

    allow_republish = force or os.environ.get('SHARP_CARD_ALLOW_REPUBLISH') == '1'
    if _past_lock and not _emergency and not dry_run:
        # Check if existing publication has real content — only hard-lock
        # a card that was actually published; empty-stub case still allows
        # first publish even past the lock hour (unusual but possible on
        # a cron reboot).
        try:
            r_ex = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H_READ,
                params={'cache_key': f'eq.sharp_card_{today}',
                        'select': 'fetched_at,data'}, timeout=10)
            if r_ex.status_code == 200 and r_ex.json():
                _ex_data = (r_ex.json()[0].get('data') or {})
                if (_ex_data.get('count') or 0) > 0:
                    print(f'  🔒🔒 sharp_card_{today} HARD-LOCK — {_et_hour:02d}:00 ET '
                          f'past {_HARD_LOCK_HOUR:02d}:00 lock. Republish REFUSED '
                          f'even with --force. Emergency override: '
                          f'SHARP_CARD_EMERGENCY_UNLOCK=1')
                    return
        except Exception as _e:
            print(f'  ⚠ hard-lock check failed: {_e} — proceeding')

    if not dry_run and not allow_republish:
        try:
            r_existing = requests.get(
                f'{SB}/rest/v1/jerry_cache',
                headers=H_READ,
                params={'cache_key': f'eq.sharp_card_{today}',
                        'select': 'fetched_at,data'},
                timeout=10,
            )
            if r_existing.status_code == 200 and r_existing.json():
                row = r_existing.json()[0]
                existing_count = ((row.get('data') or {}).get('count') or 0)
                # Only lock if existing card has real items (not an empty stub)
                if existing_count > 0:
                    # 2026-09-11 MATERIALLY-BETTER OVERRIDE. Prior lock was
                    # absolute — 8am cron published 2 PRIME + 13 STRONG props
                    # because pipeline was mid-landing, then 11am refit
                    # produced 15 PRIME survivors but lock blocked update.
                    # Result: user's Sharp tab showed STRONG props while a
                    # much stronger PRIME deck sat un-published. Fix: allow
                    # republish when new composition has MORE PRIME items
                    # than the existing card — that's a materially better
                    # deck, not churn. STRONG-count churn still locked.
                    # 2026-09-19: judge the DECK, not just the PRIME count.
                    #
                    # The old rule was `_new_primes > _existing_primes`. That
                    # blocks a materially better deck whenever the count is
                    # flat — e.g. 9/19, when 24 wrongly-demoted props were
                    # restored to PRIME but the card's 6 PRIMEs were all
                    # SIDES, so the comparison read "6 vs 6, no improvement"
                    # and held a deck of conviction-65 STRONG props in place.
                    # It also can't tell "same picks" from "completely
                    # different picks that happen to tier the same".
                    #
                    # Quality is compared as an ordered tuple:
                    #   (PRIME count, STRONG count, total conviction)
                    # Strictly better on that tuple => republish. Equal or
                    # worse => hold, which preserves the anti-churn intent:
                    # a merely DIFFERENT deck still does not get to flip
                    # picks out from under users mid-day.
                    def _deck_quality(_items):
                        _p = _s = 0
                        _conv = 0.0
                        _ids = set()
                        for _it in _items:
                            if not isinstance(_it, dict): continue
                            _t = str(_it.get('tier', '')).upper()
                            if _t == 'PRIME': _p += 1
                            elif _t == 'STRONG': _s += 1
                            try: _conv += float(_it.get('conviction') or 0)
                            except (TypeError, ValueError): pass
                            _ids.add(str(_it.get('pick') or _it.get('label') or ''))
                        return (_p, _s, round(_conv, 1)), _ids

                    _existing_items = (row.get('data') or {}).get('items') or []
                    _old_q, _old_ids = _deck_quality(_existing_items)
                    _new_q, _new_ids = _deck_quality(items)
                    _existing_primes, _new_primes = _old_q[0], _new_q[0]
                    _changed = len(_new_ids ^ _old_ids)

                    # 2026-09-22 UNBETTABLE PURGE — overrides the quality
                    # comparison. Removing a pick that cannot be bet is a
                    # CORRECTION, not churn, and the quality tuple reads it
                    # backwards: dropping the three NHL preseason plays took
                    # STRONG 6→3, so (12,3,1144) scored "not better" than
                    # (12,6,1138) and the unbettable deck stayed published.
                    #
                    # An ML with no moneyline is the signature: no price
                    # means no stake, no grade and no real sizing (units
                    # fell back to a tier default, so it rendered as a
                    # confident 2u play). Whenever the live deck contains
                    # one, replacing it is mandatory.
                    _unbettable = [
                        _it for _it in _existing_items
                        if isinstance(_it, dict)
                        and str(_it.get('type') or '').lower() == 'ml'
                        and _it.get('odds') is None
                    ]
                    # 2026-09-22 VOID-PICK PURGE. A published prop whose
                    # underlying row has vanished is equally unbettable,
                    # and the scratch sweep cannot catch it: that sweep
                    # reconciles the PROPS TABLE against the Stats API,
                    # and by the time a starter changes those prop rows
                    # are already deleted. Nothing reconciled the
                    # PUBLISHED DECK against reality, so the card kept
                    # serving the pick from its own snapshot.
                    #
                    # Live case: Jackson Kent was the listed Nationals
                    # starter when the deck was built; probables moved to
                    # Cornelio/Anderson, his prop rows were removed, and
                    # the Sharp went on showing "Jackson Kent Under 4.5
                    # HA" as a 2-unit PRIME play on a pitcher who was not
                    # going to throw.
                    #
                    # A pick is void when the fresh composition no longer
                    # contains it AND no PRIME/STRONG row backs it. The
                    # second half matters: a pick merely crowded out of
                    # today's deck is still a real play, not a void one.
                    _fresh_picks = {str(_it.get('pick') or '') for _it in items
                                    if isinstance(_it, dict)}
                    _live_props = live_props
                    _void = []
                    if _live_props:
                        for _it in _existing_items:
                            if not isinstance(_it, dict): continue
                            if str(_it.get('type') or '').lower() != 'prop': continue
                            _pk = str(_it.get('pick') or '')
                            if _pk in _fresh_picks: continue
                            if not any(_nm and _nm in _pk for _nm, _ in _live_props):
                                _void.append(_it)

                    # ══ 2026-11-04 · A STALE SIDE IS VOID TOO ══════════
                    # The void sweep above covers props only, and sides have
                    # exactly the same failure: _compose_other_sport_sides
                    # reads type/line/side straight off primary_play, so once
                    # a game is re-resolved the published pick can describe a
                    # market the engine no longer holds.
                    #
                    # Live case, tonight. The NCAAB hit_rate unit bug (a
                    # percent column written as fractions) sent every
                    # ANTI_VALIDATED NCAAB signal through the hr <= 0.47
                    # auto-fade. The deck published under those weights held
                    # Santa Clara -17.5 at conviction 62, Auburn -26.5 at 62
                    # and Saint Joseph's -9.5 at 60. After the fix those three
                    # games resolve to ML at conviction 50, so NOT ONE of the
                    # three picks existed in any read any more.
                    #
                    # And the quality tuple read it exactly backwards: the
                    # corrupted deck's inflated convictions summed to 292
                    # against the corrected deck's 213, so "not better than
                    # current" held the wrong picks in place. That is the
                    # documented lock trap in a new costume — ranking by
                    # aggregate means a correction always loses.
                    #
                    # Flagged ONLY when the game's row exists AND carries a
                    # primary_play whose pick label differs. A game crowded
                    # out of the fresh deck, or one whose read is temporarily
                    # missing, is not stale — same distinction the prop sweep
                    # draws.
                    # ══ 2026-11-04 · A PRICE APPEARING IS A CORRECTION ══
                    # Same pick, same line, but the published copy carries
                    # odds=null and the fresh one has a real number. The
                    # quality tuple is blind to it - (0,0,213.0) vs
                    # (0,0,213.0) read "not better" and held the UNPRICED
                    # deck, which receipt_invariants had already refused to
                    # capture, so those picks were published and
                    # ungradeable at once.
                    #
                    # Scoped deliberately to picks the fresh deck prices:
                    # tonight's NCAAB spreads have no stored price anywhere,
                    # and purging those would just empty the surface. A
                    # price arriving is strictly new information.
                    _newly_priced = []
                    _fresh_odds = {}
                    for _it in items:
                        if isinstance(_it, dict) and _it.get('odds') is not None:
                            _fresh_odds[str(_it.get('pick') or '')] = _it['odds']
                    for _it in _existing_items:
                        if not isinstance(_it, dict): continue
                        if _it.get('odds') is not None: continue
                        _px2 = _fresh_odds.get(str(_it.get('pick') or ''))
                        if _px2 is not None:
                            _newly_priced.append((_it, _px2))

                    _stale = []
                    if live_sides:
                        for _it in _existing_items:
                            if not isinstance(_it, dict): continue
                            if str(_it.get('type') or '').lower() == 'prop':
                                continue
                            _gid = str(_it.get('game_id') or '')
                            _now = live_sides.get(_gid)
                            if not _now: continue
                            _pk = str(_it.get('pick') or '')
                            if _pk and _pk not in _now:
                                _stale.append((_it, _now))

                    if _unbettable or _void or _stale or _newly_priced:
                        if _newly_priced:
                            print(f'  ⚠ sharp_card_{today} holds '
                                  f'{len(_newly_priced)} UNPRICED pick(s) that '
                                  f'now have a market price: '
                                  + ', '.join(f'{_it.get("pick")} @ {_px2:+d}'
                                              for _it, _px2 in _newly_priced[:4]))
                        if _stale:
                            print(f'  ⚠ sharp_card_{today} holds {len(_stale)} '
                                  f'STALE pick(s) (the read now holds a different '
                                  f'market/line): '
                                  + ', '.join(
                                      f'{_it.get("pick")} -> {sorted(_n)[0]}'
                                      for _it, _n in _stale[:4]))
                        if _unbettable:
                            print(f'  ⚠ sharp_card_{today} holds {len(_unbettable)} '
                                  f'UNBETTABLE pick(s) (ML with no market price): '
                                  + ', '.join(str(_it.get('pick')) for _it in _unbettable[:4]))
                        if _void:
                            print(f'  ⚠ sharp_card_{today} holds {len(_void)} '
                                  f'VOID pick(s) (no live PRIME/STRONG row — '
                                  f'scratched or pulled): '
                                  + ', '.join(str(_it.get('pick')) for _it in _void[:4]))
                        print(f'  🔓 republish FORCED — removing '
                              f'unbettable/void/stale picks or adding a real '
                              f'price overrides the deck-quality hold')
                    elif _new_q > _old_q:
                        print(f'  🔓 sharp_card_{today} republish allowed: '
                              f'PRIME {_old_q[0]}→{_new_q[0]}, STRONG {_old_q[1]}→{_new_q[1]}, '
                              f'conviction {_old_q[2]}→{_new_q[2]} '
                              f'({_changed} pick(s) differ) — materially better deck')
                    else:
                        print(f'  🔒 sharp_card_{today} already published '
                              f'({existing_count} items, {_existing_primes} PRIME '
                              f'@ {row["fetched_at"][:19]}) — new deck '
                              f'(PRIME {_new_q[0]}, STRONG {_new_q[1]}, conv {_new_q[2]}) '
                              f'is not better than current '
                              f'(PRIME {_old_q[0]}, STRONG {_old_q[1]}, conv {_old_q[2]}), '
                              f'skipping.')
                        return
        except Exception as _e:
            print(f'  ⚠ publish-lock check failed: {_e} — proceeding with write')

    payload = {
        'items': items,
        'count': len(items),
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'config_version': CONFIG_VERSION,
        # 2026-09-09: cold-streak banner state — app renders warning banner
        # when state != 'normal' so users see the auto-tightening.
        'cold_state': cold_state or {'state': 'normal'},
    }
    if dry_run:
        print(f'  [DRY] would write {len(items)} items to jerry_cache.sharp_card_{today}')
        by_sport = {}
        for p in items:
            by_sport.setdefault(p['sport'], 0)
            by_sport[p['sport']] += 1
        print(f'         breakdown: {by_sport}')
        return
    # 2026-09-17: PUBLISH-LOCK. Snapshot tier + conviction for every
    # item at the moment it lands on the Sharp Card. First-publisher-
    # wins semantics via shared publish_lock table (migration
    # 20260917e). Grader honors these locks so mid-day tier mutations
    # to the live row can never change what the record counts.
    # Fail-soft: any lock error stays silent so a Supabase hiccup
    # doesn't block the cache write.
    try:
        from prop_publish_lock import lock_publish as _lock
        for _it in items:
            if not isinstance(_it, dict): continue
            _t  = (_it.get('type') or '').lower()
            # 2026-10-09: 'spread' is the LEGACY spelling of 'rl'. The old
            # engine (legacy_nfl_compute_primary_play) emits type='spread'
            # while ensemble_v2 emits 'rl' — 16 NFL primary_plays carry the
            # legacy string, 2 of them PRIME. Without this alias they fell
            # through to `_market = None` and `continue`, so they SILENTLY
            # SKIPPED THE PUBLISH LOCK: the one mechanism that freezes a
            # published pick's tier/conviction against later drift. A pick
            # that is published but never locked is exactly the R1 root cause
            # (immutable receipts published from mutable tables).
            _ALIAS = {'spread': 'rl'}
            _t = _ALIAS.get(_t, _t)
            _market = _t if _t in ('prop','ml','rl','total') else None
            if not _market:
                # Loud, not silent — an unrecognised market means a pick went
                # out unlocked, and that must never pass unnoticed again.
                print(f'  ! publish_lock SKIPPED — unknown market type '
                      f'{(_it.get("type") or "")!r} on '
                      f'{_it.get("sport")} {_it.get("matchup")}')
                continue
            _sport = (_it.get('sport') or '').upper()
            if _market == 'prop':
                _sid = _it.get('id')
            else:
                _sid = _it.get('game_id')
            if not _sport or not _sid: continue
            _lock(_sport, _market, _sid,
                  (_it.get('tier') or '').upper(),
                  _it.get('conviction'),
                  'sharp_card')
    except Exception as _e:
        print(f'  ⚠ publish_lock (sharp_card) failed silently: {_e}')

    # ══ 2026-12-08 · AN OWNER-CURATED SHARP IS NOT REPLACED ═══════════
    # Same lock as the Sweat Card, same single definition. 6 of Andy's 16
    # declared plays live ONLY here (Tier 3 is Sharp-only), so a rebuild
    # over this payload loses them with no other copy on a surface.
    try:
        from owner_curation_lock import preserve, SHARP_OWNED
        _prev = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H_READ,
                             timeout=60,
                             params={'select': 'data',
                                     'cache_key': f'eq.sharp_card_{today}',
                                     'limit': '1'}).json()
        _pd = (_prev[0].get('data') if isinstance(_prev, list) and _prev
               else None)
        if isinstance(_pd, str):
            _pd = json.loads(_pd)
        payload, _lock_note = preserve(_pd, payload, SHARP_OWNED)
        if _lock_note:
            print(f'  🔒 {_lock_note}')
            items = payload.get('items') or items
    except Exception as _e:
        print(f'  ⚠ owner curation lock could not be applied: {_e}')

    row = {
        'game_id': f'sharp_card_{today}',
        'cache_key': f'sharp_card_{today}',
        'sport': 'ALL',
        'data': payload,
        'narrative': f'Sharp Card · {today} · {len(items)} plays',
        'fetched_at': datetime.now(timezone.utc).isoformat(),
    }
    r = requests.post(f'{SB}/rest/v1/jerry_cache?on_conflict=cache_key',
                      headers=H_WRITE, json=row, timeout=30)
    if r.status_code in (200, 201, 204):
        print(f'  ✓ published {len(items)} items → jerry_cache.sharp_card_{today}')
        # 2026-09-20 LIVE RECEIPTS. Only after the publish actually
        # succeeded — a receipt for a card that failed to publish would be
        # evidence of something users never saw, which is worse than no
        # receipt.
        #
        # The Sharp had ZERO receipts of any kind before this, while its
        # record is the one quoted publicly. Every one of the 12,774
        # existing receipts is 'reconstructed' (rebuilt after the fact
        # from mutable tables); this is the first surface to produce
        # 'live' evidence, written in the same breath as the publish.
        #
        # First-write-wins on (sport, surface, game_date, source_id), so a
        # later reconstruction can never overwrite it, and a republish is
        # idempotent. Fail-soft — never lose the card over an audit row —
        # but never silent.
        #
        # ══ 2026-11-16 · COUNT WHAT SHIPPED AGAINST WHAT WAS RECEIPTED ══
        # The builder read the market from it['type'] alone. The prop path
        # added 11-01 emits market='prop' with no type key, so every prop leg
        # hit a bare `continue` here: published to users, never receipted, and
        # therefore absent from daily_surface_records, which is where The
        # Sharp's PUBLIC RECORD is computed from. It ran 18 days and 13 legs
        # that way, and the record read BETTER than the product because the
        # legs it lost were losers (stated 52.6% / +2.0% ROI n=19 against
        # 46.4% / -10.2% n=28 for what actually shipped).
        #
        # Nothing caught it. assert_publish_invariant.py is the one
        # cross-surface check and it classifies "a surface has no row" as
        # INFO on purpose -- not every game reaches every surface -- so an
        # absence is indistinguishable from a legitimate gap there. An
        # agreement check cannot see a surface that is silently EMPTY.
        #
        # So count here, where the publisher still knows what it published.
        # A leg can be refused on purpose (receipt_invariants drops a
        # priceless rl, correctly), so this does not fail the publish; it
        # names the gap in the publisher's own log every time it happens.
        # feedback_a_green_step_that_writes_nothing.
        try:
            from public_receipt import capture as _capture
            from public_receipt import sharp_card_rows as _rows
            # ══ 2026-12-13 · HAND-CURATION MODE ══════════════════════════
            # See the twin block in generate_sweat_card.py. This cron put 4
            # engine plays on The Sharp at 04:56-07:42 on 12-13, before the
            # owner declared his own 9. The Sharp payload is still built and
            # still written; only receipt publication stops. jerry_reads is
            # untouched.
            from owner_curation_lock import owner_publishes_cards
            _hand = owner_publishes_cards(today, 'sharp_card')
            if _hand:
                print(f'  ⏸ hand-curation mode: NOT publishing sharp_card '
                      f'receipts for {today} — log_owner_card.py is the only '
                      f'writer while this is on (owner_curation_lock.'
                      f'HAND_CURATED_FROM)')
            _rcpt_rows = [] if _hand else _rows(items, today)
            if not _hand and len(_rcpt_rows) != len(items):
                _built = {str(r.get('pick_label')) for r in _rcpt_rows}
                _lost = [i for i in items if str(i.get('pick')) not in _built]
                print(f'  !! RECEIPT GAP: published {len(items)} leg(s) but '
                      f'built only {len(_rcpt_rows)} receipt row(s) — '
                      f'{len(_lost)} leg(s) would go unrecorded and drop out '
                      f'of the record for The Sharp')
                for _l in _lost[:6]:
                    print(f'       lost: {_l.get("sport")} '
                          f'type={_l.get("type")!r} market={_l.get("market")!r} '
                          f'{str(_l.get("pick"))[:48]!r}')
            _res = ({} if _hand
                    else _capture(_rcpt_rows, surface='sharp_card'))
            # `dup_bet` counts a leg already live under a DIFFERENT source_id
            # — recorded, so not a gap. `skipped` is the one to surface: it
            # holds the invariant refusals, which are intentional but still
            # mean the record will not carry that leg.
            _landed = (_res.get('written', 0) + _res.get('already', 0)
                       + _res.get('dup_bet', 0))
            if not _hand and _landed != len(items):
                print(f'  !! RECEIPT GAP: {len(items)} leg(s) published, '
                      f'{_landed} receipted — the record for The Sharp '
                      f'will count {_landed} of {len(items)} ({_res})')
        except Exception as _e:
            print(f'  ⚠ live receipt capture (sharp_card) failed: {_e}')
    else:
        print(f'  ✗ publish failed {r.status_code}: {r.text[:200]}')


def run(dry_run: bool = False, force: bool = False):
    today = _today_et()
    print(f'== Generate Sharp Card · {today} ==')

    # 2026-09-09 COLD-STREAK GATE — evaluate before compose. Cold-mode
    # tightens item cap + drops LEAN tier so the card publishes a smaller,
    # higher-conviction deck during losing runs. Auto-normalizes when
    # rolling 7-day hit rate climbs back.
    cold_state = _compute_sharp_cold_state()
    print(f'  cold-state check: state={cold_state["state"]} '
          f'hit_rate={cold_state.get("hit_rate")} '
          f'sample={cold_state["sample"]} · {cold_state.get("message","")}')

    # 2026-09-06 race guard. Sharp card was firing during partial pipeline
    # runs before apply_refit_verdict_override had stamped LR tiers today,
    # so the composed card saw stale tiers (props stuck at pre-LR values,
    # PRIMEs still marked LEAN/COVERAGE). All prop composers on this card
    # depend on `tier` and `signals._lr_tier_raw`, which that script sets.
    # Solution: self-run the override BEFORE composing. It's idempotent
    # (uses _coverage_kill_gate + _playbook_prop_gate tags to skip already-
    # processed rows), so calling it twice/day is safe. Cost is minimal
    # (~5-10s when everything's already tagged, ~30s on a fresh slate).
    # Cross-sport safe: when NFL/NCAAF prop composition wires into this
    # script, the same guarantee holds — tiers must be finalized before
    # composition regardless of which pipeline invoked us.
    print(f'  [guard] running apply_refit_verdict_override first (idempotent)')
    try:
        import subprocess as _sp
        _p = _sp.run(['python', str(Path(__file__).parent / 'apply_refit_verdict_override.py')],
                     capture_output=True, text=True, timeout=180)
        # Log summary only, not full noisy stdout
        _tail = '\n'.join((_p.stdout or '').splitlines()[-5:])
        print(f'  [guard] refit override completed rc={_p.returncode}')
        if _tail: print(f'  [guard] tail: {_tail}')
    except Exception as _e:
        print(f'  ⚠️  [guard] refit override call failed non-fatal: {_e}')

    # ══ 2026-10-30 · THE FLIP HAS TO HAPPEN AT THE ENGINE, NOT HERE ══
    # Andy: "why does the engine say Tulane -8.5 but you like Charlotte?"
    # Because the flip was happening in TWO places with different timing.
    # flip_football_spreads.py flips primary_play — the engine level, so every
    # surface inherits it — and runs in ncaaf_pipeline. This composer ALSO
    # flipped, at composition time, and it runs in mlb_pipeline. Two
    # independent workflows, so whichever fired first won:
    #   game_read / jerry_reads : Tulane -8.5   (engine, unflipped)
    #   Sharp Card              : Charlotte +8.5 (composer, flipped)
    # Opposite sides of one game on two surfaces. Worse, once this composer
    # wrote its receipt the engine flip then REFUSED the game — "receipt
    # already published, would show one number and grade another" — so the
    # engine could never catch up and the split was permanent.
    #
    # Fix: run the engine flip here as a guard first, idempotently, exactly
    # as the refit override above. primary_play is then already the flipped
    # side before anything is composed, so the Sharp, the reads and the
    # receipts all quote one number. Also wired into nfl_pipeline, which
    # never called it at all.
    print(f'  [guard] running flip_football_spreads first (idempotent)')
    try:
        import subprocess as _sp2
        _p2 = _sp2.run(['python', str(Path(__file__).parent / 'flip_football_spreads.py'),
                        '--apply'],
                       capture_output=True, text=True, timeout=300)
        _t2 = '\n'.join((_p2.stdout or '').splitlines()[-6:])
        print(f'  [guard] spread flip completed rc={_p2.returncode}')
        if _t2:
            print(f'  [guard] tail: {_t2}')
    except Exception as _e:
        print(f'  ⚠️  [guard] spread flip call failed non-fatal: {_e}')

    sources = _fetch_all(today)
    print(f'  fetched: MLB ctx={len(sources["mlb_ctx"])} props={len(sources["mlb_props"])} '
          f'NFL={len(sources["nfl_ctx"])} NCAAF={len(sources["ncaaf_ctx"])} '
          f'NCAAB={len(sources["ncaab_ctx"])} NBA={len(sources["nba_ctx"])} '
          f'NHL={len(sources["nhl_ctx"])} UFC={len(sources["ufc_reads"])} '
          f'playbook={len(sources["playbook"])}')

    mlb_sides = _compose_mlb_sides(sources['mlb_ctx'])
    mlb_props = _compose_mlb_props(sources['mlb_props'], sources['playbook'])
    # 2026-09-09 MARKET FLOOR (user directive from surface walkthrough):
    # Sharp Card should always render at least 1 side + 1 total + 1 prop
    # for MLB even on days where convictions cluster in one market. If the
    # normal composers left any market empty, backfill with the strongest
    # candidate for that market from ctx/props (relaxed conv floor to 55).
    _floor_added = _ensure_mlb_market_floor(sources['mlb_ctx'], sources['mlb_props'],
                                             mlb_sides, mlb_props)
    if _floor_added:
        print(f'  ✚ market floor added: {len(_floor_added)} backfill picks')

    # 2026-09-17 MLB MARKET SPLIT — pre-cap sides + props separately
    # so props (79% hit rate) get slot priority over sides (51% hit rate).
    # See SHARP_CARD_MLB_PROPS_TARGET / SHARP_CARD_MLB_SIDES_TARGET rationale.
    # Sort each pool by tier priority then conviction desc BEFORE capping so
    # we take the strongest of each market rather than a mixed-in ordering.
    def _rank(it):
        return (_TIER_PRIORITY.get(it.get('tier'), 9),
                -float(it.get('conviction') or it.get('units') or 0))
    _pre_sides = len(mlb_sides)
    _pre_props = len(mlb_props)
    mlb_sides = sorted(mlb_sides, key=_rank)
    mlb_props = sorted(mlb_props, key=_rank)
    # ══ 2026-09-29 · ONE PROP PER PLAYER. CORRELATED LEGS ARE NOT A DECK. ══
    # Today's card shipped Matthew Boyd THREE TIMES — Over 0.5 BB (-240,
    # 2.8u), Over 13.5 OUTS (-115, 2.8u), Over 3.5 HA (-155, 2.5u) — plus
    # Michael King twice and Chris Sale twice. Seven of eight props were three
    # pitchers, and with SD ML that put 6 of 14 plays on a single game.
    #
    # Those are not three opinions, they are one opinion with three tickets.
    # Every leg resolves off how long that starter lasts: pull Boyd in the
    # 3rd and OUTS-over, HA-over and (likely) BB-over all die together. The
    # card presented 8.1 units of one dependency as diversification, on the
    # day a best-of-3 Wild Card round started.
    #
    # There was a total item cap (20, or 15 when cold) and per-sport quotas,
    # but nothing whatsoever keyed on the PLAYER, so a pitcher with four
    # publishable props could take four slots.
    #
    # Keeps the highest-ranked leg per player — the pool is already sorted by
    # (tier, conviction) — so this trims the duplicate tickets, never the best
    # play. Deliberately not a per-GAME cap as well: two different pitchers in
    # one game are genuinely different bets, and stacking a same-game cap on
    # top of this would start emptying 4-game slates.
    _seen_players: dict = {}
    _dropped_corr: list = []
    _deduped: list = []
    for _it in mlb_props:
        _pl = (_it.get('player_name') or '').strip().lower()
        if _pl and _pl in _seen_players:
            _dropped_corr.append(_it)
            continue
        if _pl:
            _seen_players[_pl] = True
        _deduped.append(_it)
    if _dropped_corr:
        print(f'  🔗 correlated-leg dedupe: {len(mlb_props)} → {len(_deduped)} '
              f'(1 prop per player)')
        for _d in _dropped_corr:
            print(f"      dropped {_d.get('pick')} ({_d.get('tier')}, "
                  f"{_d.get('units')}u) — already have "
                  f"{_d.get('player_name')}")
    mlb_props = _deduped
    # Reserve prop slots first; unused prop capacity spills to sides.
    props_taken = mlb_props[:SHARP_CARD_MLB_PROPS_TARGET]
    prop_slack  = max(0, SHARP_CARD_MLB_PROPS_TARGET - len(props_taken))
    sides_cap   = SHARP_CARD_MLB_SIDES_TARGET + prop_slack
    sides_taken = mlb_sides[:sides_cap]
    if len(mlb_sides) > len(sides_taken) or len(mlb_props) > len(props_taken):
        print(f'  ⚖ MLB market split: sides {_pre_sides}→{len(sides_taken)} '
              f'(cap {sides_cap}), props {_pre_props}→{len(props_taken)} '
              f'(cap {SHARP_CARD_MLB_PROPS_TARGET}) — data-driven '
              f'prop-heavy allocation')
    mlb_sides = sides_taken
    mlb_props = props_taken
    # 2026-11-04: collect picks that fail ONLY the tier gate, so the band
    # floor can be reached without loosening the gate for everyone.
    _floor_pool: list = []
    nfl       = _compose_other_sport_sides(sources['nfl_ctx'], 'NFL', _floor_pool)
    ncaaf     = _compose_other_sport_sides(sources['ncaaf_ctx'], 'NCAAF', _floor_pool)
    ncaab     = _compose_other_sport_sides(sources['ncaab_ctx'], 'NCAAB', _floor_pool)
    nba       = _compose_other_sport_sides(sources['nba_ctx'], 'NBA', _floor_pool)
    nhl       = _compose_other_sport_sides(sources['nhl_ctx'], 'NHL', _floor_pool)
    ufc       = _compose_ufc(sources['ufc_reads'])

    # R140, 2026-11-02: the prop fetch above reads mlb_pipeline_props only,
    # so on a day with no MLB slate the prop section was empty by
    # construction and an NFL Sunday could produce `items: []`.
    other_props = _compose_non_mlb_props(today)

    all_items = [*mlb_sides, *mlb_props, *other_props,
                 *nfl, *ncaaf, *ncaab, *nba, *nhl, *ufc]

    print(f'  composed: MLB sides={len(mlb_sides)} MLB props={len(mlb_props)} '
          f'non-MLB props={len(other_props)} '
          f'NFL={len(nfl)} NCAAF={len(ncaaf)} NCAAB={len(ncaab)} '
          f'NBA={len(nba)} NHL={len(nhl)} UFC={len(ufc)}  TOTAL={len(all_items)}')

    # 2026-09-09 COLD-STREAK APPLIED HERE: drop LEAN when cold, and use
    # tighter cap. Runs BEFORE the normal cap so the cap logic sees the
    # already-filtered pool.
    if cold_state['state'] == 'cold':
        pre_cold = len(all_items)
        # ══ 2026-11-05 · COLD MODE DROPS A TIER WORD, NOT A MEASUREMENT ══
        # `cell_measured` rows are allowlisted on their own graded record at
        # their own price - n>=30, ROI>0, positive in BOTH date halves - and
        # the tier word on those rows is the ROW's tier, which is measured
        # INVERTED on football props (see FOOTBALL_INCLUDE_LEAN above: NFL rl
        # STRONG -60.4% vs LEAN +14.6%). Dropping the only measured-positive
        # object on the board because its row label reads LEAN is tier
        # superstition, and it would have left tonight's card holding nothing
        # but a floor fill. The exemption is named and carried on the item so
        # it is auditable, not inferred from a label.
        _kept_cold, _dropped_cold = [], 0
        for it in all_items:
            if str(it.get('tier', '')).upper() in COLD_TIER_FILTER:
                _kept_cold.append(it)
            elif it.get('cell_measured'):
                _kept_cold.append(it)
                print(f'  🥶 cold-mode exempt (cell-measured): '
                      f'{str(it.get("pick"))[:40]} '
                      f'[{it.get("tier")}, cell ROI {it.get("cell_roi")}% '
                      f'n={it.get("cell_n")}]')
            else:
                _dropped_cold += 1
        all_items = _kept_cold
        print(f'  🥶 COLD-MODE filter: {pre_cold} → {len(all_items)} '
              f'(dropped {_dropped_cold} below {sorted(COLD_TIER_FILTER)})')

    # Effective cap based on cold state
    _effective_cap = COLD_ITEM_CAP if cold_state['state'] == 'cold' else SHARP_CARD_ITEM_CAP

    # (3) Cap total items with per-sport quota + tier priority.
    # Step A: sort each sport bucket by (tier, -units).
    # Step B: take top N per sport per SHARP_CARD_PER_SPORT_MAX.
    # Step C: if still over _effective_cap, trim from lowest-tier
    #         of each sport proportionally.
    if _effective_cap is not None and len(all_items) > _effective_cap:
        pre = len(all_items)
        from collections import defaultdict as _dd
        by_sport: dict = _dd(list)
        for it in all_items:
            by_sport[it.get('sport') or '?'].append(it)
        capped: list = []
        for sport, items_s in by_sport.items():
            max_for_sport = SHARP_CARD_PER_SPORT_MAX.get(sport, 15)
            items_s.sort(key=lambda it: (
                _TIER_PRIORITY.get(it.get('tier'), 9),
                -float(it.get('units') or 0),
            ))
            capped.extend(items_s[:max_for_sport])
        # If per-sport quotas still overshoot total, sort combined and cap
        if len(capped) > _effective_cap:
            capped.sort(key=lambda it: (
                _TIER_PRIORITY.get(it.get('tier'), 9),
                _SPORT_PRIORITY.get(it.get('sport'), 9),
                -float(it.get('units') or 0),
            ))
            capped = capped[:_effective_cap]
        all_items = capped
        print(f'  cap applied: {pre} → {len(all_items)} (per-sport quotas + hard cap {_effective_cap})')

    # ══ 2026-11-04 · FLOOR FILL TO SHARP_CARD_TARGET_MIN ════════════════
    # The band is 3-5. The cap above handles the top; this handles the
    # bottom, which the card hit twice in the last 30 days (0 items) and
    # was below on 17 of 30. Candidates already survived every guard except
    # the tier gate.
    #
    # Same two disciplines as the Sweat Card floor: no -200+ moneyline (a
    # named CLAUDE.md trap) and priced candidates first, because an
    # unpriced pick cannot be graded for ROI at all. Each filled item keeps
    # its real tier and is stamped `_floor_fill`.
    if len(all_items) < SHARP_CARD_TARGET_MIN and _floor_pool:
        _have = {(str(i.get('sport') or '').upper(), str(i.get('game_id')))
                 for i in all_items}

        def _ml_trap(c):
            if str(c.get('type') or '').lower() != 'ml':
                return False
            try:
                return float(c.get('odds')) <= -200
            except (TypeError, ValueError):
                return False

        def _priced(c):
            try:
                return abs(float(c.get('odds'))) >= 100
            except (TypeError, ValueError):
                return False

        _cands = []
        for _c in _floor_pool:
            _k = (str(_c.get('sport') or '').upper(), str(_c.get('game_id')))
            if _k in _have:
                continue
            # ══ 2026-11-05 · THE FLOOR FILL UNDID THE COLD FILTER ═══════
            # The cold filter runs ABOVE this block, so on a cold night the
            # card dropped every LEAN and then this loop refilled it from a
            # pool that "already survived every guard except the tier gate" -
            # i.e. from BELOW the tier it had just raised. 2026-11-05 is the
            # proof: cold mode (10-12 L7) dropped LEAN, then the floor
            # injected `Illinois -30.5`, COVERAGE, conviction None, 1.0u.
            # Tightening the top and loosening the bottom in the same run
            # leaves the card looser than not being cold at all. A gate has
            # to fail CLOSED ([[feedback_a_display_label_became_a_gating_tier]],
            # [[feedback_gate_belongs_at_the_chokepoint]]).
            if cold_state['state'] == 'cold' and not (
                    str(_c.get('tier') or '').upper() in COLD_TIER_FILTER
                    or _c.get('cell_measured')):
                print(f'  = sharp floor: refused {str(_c.get("pick"))[:34]!r} '
                      f'— {_c.get("tier") or "no tier"} is below '
                      f'{sorted(COLD_TIER_FILTER)} and the card is COLD')
                continue
            if _ml_trap(_c):
                print(f'  = sharp floor: refused {str(_c.get("pick"))[:34]!r} '
                      f'@ {_c.get("odds")} — -200+ ML is a documented trap')
                continue
            _cands.append(_c)
        _cands.sort(key=lambda c: (not _priced(c),
                                   _TIER_PRIORITY.get(c.get('tier'), 9),
                                   -float(c.get('units') or 0)))
        # ══ 2026-11-06 · A FLOOR EXTENDS A CARD; IT MUST NOT INVENT ONE ══
        # Same bound as the Sweat Card got today, for the same measured
        # reason: across both surfaces the fill has produced 7 slots since
        # it shipped on 11-04 and **0 are graded**, so nothing defends it,
        # and the Sharp's own count hit 0 twice in nine nights -- on those
        # nights this block was free to compose the ENTIRE slate out of
        # picks that failed the tier gate.
        #
        # The floor may add at most as many items as actually qualified:
        # 0 earned -> 0 added. The cold filter above already learned that
        # tightening the top while loosening the bottom leaves the card
        # looser than not being cold at all; a floor that can fill from
        # nothing is the same defect with no ceiling
        # ([[feedback_fix_every_writer_to_the_table]] -- one surface fixed
        # is not the fix).
        _earned = len(all_items)
        _need = min(SHARP_CARD_TARGET_MIN - _earned, _earned)
        if _need <= 0:
            print(f'  = sharp floor: {_earned} qualifying item(s), so the '
                  f'floor may add at most {max(0, _earned)} — publishing '
                  f'what was earned rather than filling to '
                  f'{SHARP_CARD_TARGET_MIN}')
        _added = []
        for _c in _cands:
            if len(_added) >= _need:
                break
            _k = (str(_c.get('sport') or '').upper(), str(_c.get('game_id')))
            if _k in _have:
                continue
            _have.add(_k)
            _c['_floor_fill'] = True
            if not _priced(_c):
                _c['_floor_fill_unpriced'] = True
                print(f'  ⚠ sharp floor: filling with an UNPRICED pick '
                      f'{str(_c.get("pick"))[:34]!r} — ungradeable until a '
                      f'price lands')
            _added.append(_c)
        if _added:
            all_items = all_items + _added
            print(f'  ⬆ sharp floor fill: {len(all_items) - len(_added)} → '
                  f'{len(all_items)} to reach {SHARP_CARD_TARGET_MIN} '
                  f'(pool {len(_floor_pool)})')
            for _c in _added:
                print(f'      + {_c.get("sport")} {_c.get("tier")} '
                      f'{str(_c.get("pick"))[:40]}')
        else:
            print(f'  ⚠ sharp floor: no eligible candidate; staying at '
                  f'{len(all_items)} (pool {len(_floor_pool)})')
    elif len(all_items) < SHARP_CARD_TARGET_MIN:
        print(f'  ⚠ sharp below the {SHARP_CARD_TARGET_MIN} floor at '
              f'{len(all_items)} and the below-tier pool is EMPTY')

    # Live PRIME/STRONG prop identities, for the void-pick purge in
    # _publish — a published prop with no backing row is unbettable.
    _live_props = set()
    for _p in (sources.get('mlb_props') or []):
        if str(_p.get('tier') or '').upper() in ('PRIME', 'STRONG'):
            _live_props.add((_p.get('player_name'), _p.get('prop_type')))
    # game_id -> the pick label(s) the engine currently holds for that game,
    # so the lock can tell a published side that no longer exists from one
    # merely crowded out of tonight's deck. Built from the SAME ctx rows the
    # composers read, not a second fetch.
    _live_sides: dict = {}
    for _k in ('mlb_ctx', 'nfl_ctx', 'ncaaf_ctx', 'ncaab_ctx',
               'nba_ctx', 'nhl_ctx'):
        for _g in (sources.get(_k) or []):
            if not isinstance(_g, dict): continue
            _pp = _g.get('primary_play') or {}
            if isinstance(_pp, str):
                try: _pp = json.loads(_pp)
                except Exception: _pp = {}
            if not isinstance(_pp, dict) or not _pp: continue
            _lbl = str(_pp.get('label') or '').strip()
            if not _lbl: continue
            _live_sides.setdefault(str(_g.get('game_id') or ''), set()).add(_lbl)
    _publish(today, all_items, dry_run, force=force, cold_state=cold_state,
             live_props=_live_props, live_sides=_live_sides)
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--force', action='store_true',
                    help='Bypass the publish lock — overwrites today\'s '
                         'card even if already published. Reserved for '
                         'manual admin correction of a bad card. Normal '
                         'crons should NOT use this flag.')
    args = ap.parse_args()
    sys.exit(run(dry_run=args.dry_run, force=args.force))
