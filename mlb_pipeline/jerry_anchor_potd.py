"""Jerry-anchored POTD (2026-07-31 · Sweat Card swap).

Runs AFTER generate_jerry_synthesis.py in the cron chain. Reads jerry_reads
for today, picks the highest-conviction call (>= threshold), and overwrites
best_bet_YYYY-MM-DD in jerry_cache with the Jerry-anchored payload.

Keeps the SAME jerry_cache schema so downstream (generate_tonight_card.py,
Sweat Card app render) continue reading without change — just now the pick
selection is based on jerry_reads.conviction instead of primary_play.tier
+ confluence composite.

Threshold policy (2026-07-31 user decision):
  - conviction >= 70 → eligible for POTD (POTD = MAX conviction across slate)
  - conviction 60-69 → no POTD (Jerry passes on the day, discipline preserved)
  - MARKET=pass rows never eligible

Sport support: MLB only for v1. NBA/NFL/NCAAF/NCAAB add when their Jerry
synthesizers ship.

Usage:
    python jerry_anchor_potd.py [--date YYYY-MM-DD] [--threshold 70] [--dry-run]
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests
from dotenv import load_dotenv
# Single source of truth for market display text: rl -> RL in MLB, PL in NHL,
# ATS in football. Imported rather than reimplemented so the two cannot drift.
from ensemble_scorer import _market_label
from flip_markers import flip_record, was_flipped

load_dotenv()
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try: sys.stdout.reconfigure(encoding="utf-8")
    except Exception: pass

H_READ = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
H_WRITE = {**H_READ, "Content-Type": "application/json",
           "Prefer": "resolution=merge-duplicates,return=minimal"}


def today_et() -> str:
    # Same -4 defect as the hard lock below: between 00:00 and 01:00 ET in
    # EST this lands on TOMORROW and the whole run targets the wrong slate
    # (feedback_window_from_runner_clock_is_a_day_ahead).
    try:
        from sweat_dates import et_today as _et_today_shared
        return _et_today_shared()
    except Exception:                                          # noqa: BLE001
        return (datetime.now(timezone.utc)
                - timedelta(hours=4)).strftime("%Y-%m-%d")


# Sport → game context table registry (2026-08-03 sport-universalization).
# Add rows here as each sport's game_context table ships. Fallback path
# handles POTD winners from sports without a context table (best-effort;
# skips juice gate + context-details fetch, but still writes the POTD).
CONTEXT_TABLE_BY_SPORT = {
    "MLB": "mlb_game_context",
    "NFL": "nfl_game_context",        # migration applied 2026-08-03
    # ══ 2026-10-30 · THESE WERE COMMENTED OUT AND IT ABORTED THE POTD ══
    # The winner path does `if not ctx_table: return`, so a commented-out row
    # here is not the "best-effort fallback" the note above describes — it
    # kills the POTD outright. Today's winner (NHL Florida Panthers ML,
    # conviction 64, the top of NHL's own range) was selected and then
    # dropped on "no context table registered for sport=NHL".
    # All four tables exist and the only columns this path selects are
    # home_team and away_team, which every one of them carries.
    "NBA": "nba_game_context",
    "NHL": "nhl_game_context",
    "NCAAF": "ncaaf_game_context",
    "NCAAB": "ncaab_game_context",
    # "UFC": "ufc_fight_context",     # fight_context shape differs; left out
}


#: ══ 2026-11-25 · DEFAULT FLIPPED TO OFF, SAME DAY IT SHIPPED ══
#: This shipped ON a few hours earlier on the strength of a one-pick-per-day
#: replay over the game_read pool (rule B: +10.34%, positive in both halves)
#: plus the frozen-firing dog measurement.
#:
#: It is now OFF by default because the SAME method, applied to matchup
#: history later the same day, produced a result that a DIRECTION-ONLY
#: CONTROL destroyed: "back AWAY when the home team won 0-1 of the last 5"
#: returned +29.19u / +13.21% on n=221 and looked like an edge -- until
#: backing AWAY in EVERY eligible game returned +5.80% on n=716, NCAAF's
#: control alone returned +16.34%, and in NHL the h2h filter made the result
#: WORSE than the control (+2.74% vs +13.25%). The pool replay that
#: justified rule B was never given that control: I never measured what
#: refusing an arbitrary candidate does, so I cannot presently separate
#: "refusing dogs helps" from "refusing anything shifts the pick toward a
#: price band that happened to run well in this window"
#: ([[feedback_signal_needs_a_direction_control]]).
#:
#: The dog evidence may well survive that test -- it has three datasets
#: behind it -- but it has not been given it, and an ungated surface as
#: prominent as the POTD is the wrong place to carry an untested rule
#: ([[feedback_the_ungated_surface_is_the_dangerous_one]]).
#: POTD_DOG_GATE=1 turns it back on with no deploy.
_POTD_DOG_GATE = os.environ.get('POTD_DOG_GATE', '0').strip().lower() \
    in ('1', 'on', 'true', 'yes')


def _potd_price_missing(r: dict) -> bool:
    """True when no american price could be resolved for this candidate.

    Reads the CACHED `_potd_price` key, so it must be called only after the
    resolution loop has run. A candidate whose price is genuinely absent is
    demoted and counted, never silently treated as priced
    ([[feedback_dict_get_on_a_guessed_column]]).
    """
    return r.get('_potd_price') is None


def _context_table(sport: str) -> Optional[str]:
    return CONTEXT_TABLE_BY_SPORT.get((sport or "").upper())


def _conviction_tier(conv: int) -> str:
    """Match downstream label shape (line 140 of generate_tonight_card.py:
       'Tier: {confidence.upper()} | Jerry {score}/100').

    ══ 2026-11-03 · "solid" WAS A TIER NO GATE HAD EVER HEARD OF ══
    ANDY: "i want to make sure we like POTD ... it is surfacing to live users
    right now". We did not like it, and this is why.

    The 60-69 band returned "solid". That word appears in NO other part of
    the system:

        _DG_TIER_RANK            PASS SKIP LIGHT COVERAGE LEAN STRONG PRIME
        publishable set          ('PRIME','STRONG','LEAN')
        apply_stored_edge_cap    acts on ('PRIME','STRONG','LEAN') only
        lock_publish docstring   "PRIME / STRONG / LEAN / COVERAGE / SKIP / PASS"

    And this value is passed straight into lock_publish, whose locked tier a
    DB TRIGGER then reverts primary_play.tier to -- so an invented word
    propagated from a display label into the gating tier of a live pick.

    apply_stored_edge_cap is the chokepoint that caps a bettable tier whose
    own stored model edge is non-positive. Because 'SOLID' is not in its
    whitelist it returned early, and the edge was never capped. Measured:
    exactly TWO rows in the entire database have ever carried tier 'SOLID',
    and both are POTDs with NEGATIVE model edge --

        2026-11-03  Montreal Canadiens ML  edge -2.96pp   (live when found)
        2026-11-02  Houston Rockets ML     edge -6.33pp

    It only ever bit non-MLB because only non-MLB conviction lands in 60-69:
    MLB POTDs ran 70-95 and so got 'strong'/'prime' and met the gate
    (project_conviction_is_a_baseball_scale_1027). The day POTD went
    cross-sport it started bypassing the EV gate silently.

    60-69 now returns "lean" -- below the 70 STRONG threshold this function
    already uses, so no threshold moves; it just stops inventing vocabulary.
    feedback_parse_a_pick_by_shape_not_vocabulary.
    """
    if conv >= 80: return "prime"
    if conv >= 70: return "strong"
    return "lean"


def _conviction_tier_for(sport, conv: int) -> str:
    """Sport-aware wrapper. A conviction that is a calibrated PROBABILITY
    must not mint a tier: P(win) is highest on the heaviest chalk, so a
    de-vigged -600 favourite would read "prime" and hand itself to the POTD
    publish lock -- the third time a display value became a gating tier
    ([[feedback_conviction_is_a_probability_or_an_edge]]).

    Today the -250 juice gate happens to cap a publishable NCAAB pick at
    conviction 69, so "prime" is unreachable by arithmetic. That is a
    coincidence between two numbers in two files, not a guarantee: loosen
    the juice cap and the tier appears. State the invariant here instead.
    """
    try:
        import conviction_scale as _cs
        if _cs.is_probability_conviction(sport):
            return "lean"
    except Exception:                                        # noqa: BLE001
        pass
    return _conviction_tier(conv)


LR_GATE_MIN = 0.60
LR_GATE_MIN_RL = 0.55


def _revalidate_locked_potd_lr(gd: str, locked_data: dict, dry_run: bool = False) -> None:
    """Re-check LR support on an already-locked POTD against the FRESHEST
    primary_play._lr_*_shadow values. If support has dropped below gate
    since lock time, WRITE a warning flag to jerry_cache.data so the app
    can render reduced-confidence messaging without flipping the pick.

    Never auto-swaps the locked pick — the morning-committed POTD stays
    for user-trust reasons. Only surfaces the discrepancy.

    Root cause context: jerry_anchor_potd runs at workflow L2045 which is
    BEFORE the final primary_play recompute at L2219. LR shadows can move
    materially between those two steps as close lines lock. When later
    crons hit the publish-lock, they used to early-return without checking
    whether the LR-support-at-lock still holds. 2026-09-15 fix.
    """
    pick_sport = (locked_data.get('sport') or 'MLB').upper()
    ctx_table = _context_table(pick_sport)
    if not ctx_table:
        return
    game_id = locked_data.get('game_id') or (locked_data.get('game') or {}).get('game_id')
    if not game_id:
        return
    # Pick market + side from locked data
    pick = locked_data.get('pick') or {}
    call_mkt = str(pick.get('market') or pick.get('call_market') or
                   locked_data.get('call_market') or '').lower()
    call_side = str(pick.get('side') or pick.get('call_side') or
                    locked_data.get('call_side') or '').upper()

    r = requests.get(f"{SUPABASE_URL}/rest/v1/{ctx_table}",
        headers=H_READ,
        params={"game_id": f"eq.{game_id}", "game_date": f"eq.{gd}",
                "select": "primary_play"},
        timeout=10)
    if r.status_code != 200 or not r.json():
        return
    pp = r.json()[0].get('primary_play') or {}
    if isinstance(pp, str):
        try: import json as _j; pp = _j.loads(pp)
        except Exception: pp = {}
    pp = pp or {}
    ml_shadow = pp.get('_lr_ml_shadow') or {}
    tot_shadow = pp.get('_lr_total_shadow') or {}

    p_support = None
    gate = LR_GATE_MIN
    if call_mkt == 'ml' and ml_shadow.get('p_home_win') is not None:
        p_home = float(ml_shadow['p_home_win'])
        p_support = p_home if call_side == 'HOME' else (1 - p_home)
    elif call_mkt == 'total' and tot_shadow.get('p_over') is not None:
        p_over = float(tot_shadow['p_over'])
        p_support = p_over if call_side == 'OVER' else (1 - p_over)
    elif call_mkt in ('rl', 'spread') and ml_shadow.get('p_home_win') is not None:
        p_home = float(ml_shadow['p_home_win'])
        p_support = p_home if call_side == 'HOME' else (1 - p_home)
        gate = LR_GATE_MIN_RL

    if p_support is None:
        return

    lr_gate_flip = p_support < gate
    if not lr_gate_flip:
        print(f"  ✓ locked POTD LR re-validate: p_support={p_support:.3f} >= gate={gate} — still passing")
        return

    print(f"  ⚠ locked POTD LR-GATE FLIP: {call_side} {call_mkt} p_support={p_support:.3f} < gate={gate}")

    if dry_run:
        print("  [dry-run] would write lr_gate_flip=True to jerry_cache.data")
        return

    # Write warning flag to jerry_cache.data without changing the pick
    from datetime import datetime as _dt, timezone as _tz
    _iso = _dt.now(_tz.utc).isoformat()
    patched_data = dict(locked_data)
    patched_data['lr_gate_flip'] = True
    patched_data['lr_gate_flip_details'] = {
        'current_p_support': round(p_support, 4),
        'gate_min': gate,
        'call_market': call_mkt,
        'call_side': call_side,
        'detected_at': _iso,
        'note': 'LR shadow softened after morning lock; pick unchanged — sizing recommended smaller',
    }
    H_W = {**H_READ, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}
    pr = requests.patch(
        f"{SUPABASE_URL}/rest/v1/jerry_cache?cache_key=eq.best_bet_{gd}",
        headers=H_W, json={'data': patched_data}, timeout=15,
    )
    if pr.status_code in (200, 204):
        print(f"  ✓ wrote lr_gate_flip warning to jerry_cache.best_bet_{gd}")
    else:
        print(f"  ⚠ warning-flag write failed: {pr.status_code} {pr.text[:150]}")


# 2026-09-09 POTD SOURCE EXPANSION — user directive from surface walkthrough.
# Prior behavior: only considered jerry_reads (LLM narrative conviction,
# capped 40-68 many days). Missed PRIMARY_PLAY (real resolved pick from
# ensemble + LR override, conv 76+) AND all props entirely — POTD couldn't
# select a prop even if it was the top-conviction play on the slate.
# New: pool candidates from THREE sources per day, apply same threshold +
# LR + juice gates on the merged set.
PROP_TABLE_BY_SPORT = {
    'MLB': 'mlb_pipeline_props',
    'NFL': 'nfl_pipeline_props',
}


def _load_primary_play_candidates(gd: str, sports: list) -> list:
    """Return primary_play from each sport's game_context as pseudo-jerry_reads.

    Emits candidates with fields matching jerry_reads schema (sport, game_id,
    call_market, call_side, call_line, conviction, short_read, call_text)
    so the downstream threshold + gate pipeline can process them uniformly.
    Only surfaces PRIME + STRONG plays; LEAN not POTD-worthy.

    2026-09-10 KICKOFF FILTER: excludes games that have already started —
    prevents POTD from picking a game played last night when its UTC date
    happens to be today. NE @ SEA TNF 9/9 8:20 PM ET was UTC 00:20 9/10
    → had game_date 2026-09-10 → became "today" POTD candidate → picked
    9/10 morning even though game was already final. Now we require
    kickoff to be in the future (grace: within 15 min of now to allow
    small clock skew, but no games already played).
    """
    from datetime import datetime as _dt, timezone as _tz
    now_utc = _dt.now(_tz.utc)
    out = []
    for sport in sports:
        ctx_table = CONTEXT_TABLE_BY_SPORT.get(sport)
        if not ctx_table: continue
        try:
            # 2026-09-11: mlb_game_context has NO commence_time column
            # (schema stores just game_date). Selecting it caused ~thousands
            # of 42703 errors/day in Supabase logs — every POTD compute pass.
            # Fix: MLB skips the kickoff filter (game_date match is enough
            # for MLB slates that are all today anyway); NFL/NCAAF use
            # kickoff_utc for cross-day/night-game filtering.
            kickoff_col = 'kickoff_utc' if sport in ('NFL', 'NCAAF') else None
            select = (f"game_id,primary_play,home_team,away_team,{kickoff_col}"
                      if kickoff_col else "game_id,primary_play,home_team,away_team")
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/{ctx_table}",
                headers=H_READ,
                params={"game_date": f"eq.{gd}",
                        "primary_play": "not.is.null",
                        "select": select},
                timeout=15,
            )
            rows = r.json() if r.status_code == 200 else []
        except Exception as e:
            print(f"  ⚠ {sport} primary_play load failed: {e}")
            continue
        skipped_past = 0
        for row in rows:
            # 2026-09-10 KICKOFF FILTER — skip games already started/played
            kickoff_str = row.get('kickoff_utc') or row.get('commence_time')
            if kickoff_str:
                try:
                    ko = _dt.fromisoformat(str(kickoff_str).replace('Z','+00:00'))
                    if ko.tzinfo is None: ko = ko.replace(tzinfo=_tz.utc)
                    # Grace: 15-min slack for late lock windows
                    from datetime import timedelta as _td
                    if ko < now_utc - _td(minutes=15):
                        skipped_past += 1
                        continue
                except Exception: pass  # bad timestamp — allow through
            pp = row.get('primary_play') or {}
            if isinstance(pp, str):
                try: pp = json.loads(pp)
                except Exception: pp = {}
            if not isinstance(pp, dict): continue
            tier = str(pp.get('tier') or '').upper()
            if tier not in ('PRIME', 'STRONG'): continue
            # ══ 2026-10-23 · POTD NEVER TAKES A FLIPPED PICK ══
            # flip_football_spreads.py inverts our own short NCAAF spread call
            # at the source, so the read, the Sharp and the Sweat Card all
            # agree on one side. Andy's standing instruction is that POTD is
            # not to change, and a source-level flip would otherwise walk
            # straight into it: a flipped STRONG short spread satisfies the
            # tier test immediately above. `_flipped_from` is the marker the
            # flip leaves behind, and this is the gate that honours that
            # instruction.
            # 2026-11-14: honour the instruction for EVERY flip gate.
            # defensive_gates' oddscrowd fade writes `_oc_flipped`, so a
            # flipped STRONG pick could still reach POTD through that key.
            # flip_markers.py holds the one list of markers.
            if was_flipped(pp):
                continue
            conv = int(pp.get('conviction') or 0)
            side = str(pp.get('side') or '').upper()
            market = str(pp.get('type') or pp.get('market') or '').lower()
            label = pp.get('label') or ''
            out.append({
                'sport': sport,
                'game_id': row['game_id'],
                'call_market': market,
                'call_side': side,
                'call_line': pp.get('line'),
                'conviction': conv,
                'call_text': label,
                'short_read': pp.get('sub') or pp.get('audit_note') or '',
                'long_read': '',
                'generated_at': None,
                '_source': 'primary_play',
            })
        if skipped_past:
            print(f"  ⏭  {sport} primary_play: skipped {skipped_past} games with kickoff in past")
    return out


def _load_top_prop_candidates(gd: str, min_conv: int = 80) -> list:
    """Return top PRIME props (MLB + NFL) as POTD candidates.

    Props are typically higher-variance than sides/totals, so require a
    higher conviction floor (default 80) to be POTD-eligible. Same LR gate
    later — props without _lr_ml_shadow pass through, but the refit_conviction
    field acts as a proxy quality check.

    2026-09-10 KICKOFF FILTER: join with game_context to get kickoff time
    per game, exclude props for games already played. Prevents NFL props
    like "Arroyo receptions Under 1.5 conv 95" from being picked as POTD
    the morning AFTER TNF because prop game_date=2026-09-10 (UTC).
    """
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    now_utc = _dt.now(_tz.utc)

    # Preload kickoff times for today's games across all sports we care about.
    # 2026-09-11 same fix as above — MLB has no commence_time column, only NFL/NCAAF
    # ctx tables carry kickoff_utc. For MLB, kickoff_by_gid stays empty (all today).
    kickoff_by_gid = {}
    for sport, ctx_table in CONTEXT_TABLE_BY_SPORT.items():
        if not ctx_table: continue
        if sport not in ('NFL', 'NCAAF'):
            continue  # only weekly sports need kickoff-time filter
        try:
            kc = 'kickoff_utc'
            rr = requests.get(f"{SUPABASE_URL}/rest/v1/{ctx_table}", headers=H_READ,
                params={'game_date': f'eq.{gd}', 'select': f'game_id,{kc}'}, timeout=10)
            for row in (rr.json() if rr.status_code == 200 else []):
                if isinstance(row, dict) and row.get('game_id'):
                    kickoff_by_gid[row['game_id']] = row.get('kickoff_utc') or row.get('commence_time')
        except Exception: continue

    out = []
    for sport, tbl in PROP_TABLE_BY_SPORT.items():
        try:
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/{tbl}",
                headers=H_READ,
                params={"game_date": f"eq.{gd}",
                        "tier": "eq.PRIME",
                        "select": "game_id,player_name,prop_type,direction,prop_line,"
                                  "book_over_odds,book_under_odds,conviction,refit_conviction,matchup",
                        "order": "conviction.desc",
                        "limit": "10"},
                timeout=15,
            )
            rows = r.json() if r.status_code == 200 else []
        except Exception as e:
            print(f"  ⚠ {sport} prop candidates load failed: {e}")
            continue
        # ══ 2026-09-29 · THE REAL WRITE-UP ALREADY EXISTS. LOAD IT. ══
        # Andy: "POTD write is not there." The POTD rendered as
        # 'outs_over over · conv 85' because the loop below SYNTHESIZED that
        # string as short_read and set long_read to ''. Meanwhile
        # prop_jerry_reads held a 606-character write-up for that exact tuple
        # (Michael King · Outs Recorded OVER 14.5 @ -145, signal coverage 5/5,
        # L5 17.4 / L10 17.9 / season 17.43, ten-game form log).
        #
        # So this is the same defect as the NHL Jerry lookup earlier today: the
        # prose was generated, stored, and never read. generate_potd_narrative
        # would have papered over it with a fresh Claude call, but that costs a
        # request to rewrite text we already paid to produce — and it only runs
        # after this, so a failure here (like today's) leaves the slug visible.
        #
        # Keyed on the tuple rather than the props-table id because
        # prop_jerry_reads carries no foreign key to it.
        read_by_key = {}
        try:
            rj = requests.get(
                f"{SUPABASE_URL}/rest/v1/prop_jerry_reads",
                headers=H_READ,
                params={"game_date": f"eq.{gd}", "sport": f"eq.{sport}",
                        "select": "player_name,prop_type,direction,prop_line,"
                                  "short_read,conviction"},
                timeout=15,
            )
            for rr_ in (rj.json() if rj.status_code == 200 else []):
                if not isinstance(rr_, dict):
                    continue
                read_by_key[(rr_.get('player_name'), rr_.get('prop_type'),
                             rr_.get('direction'), rr_.get('prop_line'))] = rr_
            if rj.status_code != 200:
                print(f"  ⚠ {sport} prop_jerry_reads {rj.status_code}: {rj.text[:120]}")
        except Exception as e:
            print(f"  ⚠ {sport} prop_jerry_reads load failed: {e}")

        skipped_past = 0
        for row in rows:
            # 2026-09-10 KICKOFF FILTER — same as primary_play loader
            kickoff_str = kickoff_by_gid.get(row.get('game_id'))
            if kickoff_str:
                try:
                    ko = _dt.fromisoformat(str(kickoff_str).replace('Z','+00:00'))
                    if ko.tzinfo is None: ko = ko.replace(tzinfo=_tz.utc)
                    if ko < now_utc - _td(minutes=15):
                        skipped_past += 1
                        continue
                except Exception: pass
            conv = int(row.get('conviction') or 0)
            refit = row.get('refit_conviction')
            # Prefer refit when present — it's the calibrated probability
            effective_conv = int(refit) if refit is not None else conv
            if effective_conv < min_conv: continue
            # 2026-09-11 KILL hits_over from POTD pool per user directive.
            # "I dont think i want over .5 hits as POTD material, write up
            # looks bad anyway." Batter hits O 0.5 is the classic juice
            # trap (see feedback_batter_hits_juice_trap_803); even Over 1.5
            # hits is high-variance one-game noise, not POTD material.
            # POTD needs stable prop shapes — pitcher outs/Ks, receiver yds,
            # rush yds. This filter fires ONLY for POTD selection; the
            # underlying prop still lives on the props tab.
            _pt = str(row.get('prop_type', '')).lower()
            if _pt in ('hits_over', 'hits_under'):
                continue
            # 2026-09-17 SHARED POLICY via prop_ban_policy.py — single
            # source of truth for batter-family bans across every
            # composer. Same import used by prop_jerry_synth, sweat_card,
            # sharp_card, daily_degen.
            from prop_ban_policy import is_banned_mlb_prop
            if sport == 'MLB' and is_banned_mlb_prop(_pt, row.get('tier')):
                continue
            direction = str(row.get('direction') or '').upper()
            odds = row.get('book_over_odds') if direction == 'OVER' else row.get('book_under_odds')
            # 2026-09-10 · strip direction suffix from prop_type in the display
            # string. DB stores prop_type as 'outs_under' / 'hits_over' /
            # 'ha_over' etc. — direction is already rendered separately, so
            # 'Jared Jones Under 15.5 outs_under' was showing the direction
            # twice. Drop the trailing _over/_under and pretty-print the stem.
            _raw_type = str(row.get('prop_type', '') or '')
            _stem = _raw_type.rsplit('_', 1)[0] if _raw_type.endswith(('_over','_under')) else _raw_type
            _PROP_LABEL = {'outs': 'Outs', 'hits': 'Hits', 'er': 'Earned Runs',
                           'ha': 'Hits Allowed', 'ks': 'Strikeouts', 'k': 'Strikeouts',
                           'tb': 'Total Bases', 'rbi': 'RBIs', 'r': 'Runs',
                           'sb': 'Stolen Bases', 'bb': 'Walks'}
            _pretty_type = _PROP_LABEL.get(_stem.lower(), _stem.replace('_', ' ').title())
            call_text = f"{row.get('player_name','?')} {direction.title()} {row.get('prop_line','?')} {_pretty_type}"
            out.append({
                'sport': sport,
                'game_id': row['game_id'],
                'call_market': 'prop',
                'call_side': direction,
                'call_line': row.get('prop_line'),
                'conviction': effective_conv,
                'call_text': call_text,
                # Real write-up when we have one; the old synthesized slug
                # stays as the fallback so a prop with no read still produces
                # a POTD rather than an empty card.
                'short_read': ((read_by_key.get((row.get('player_name'),
                                                 row.get('prop_type'),
                                                 row.get('direction'),
                                                 row.get('prop_line'))) or {}
                                ).get('short_read')
                               or f"{row.get('prop_type','')} {direction.lower()} · conv {effective_conv}"),
                'long_read': '',
                'generated_at': None,
                # Top level as well as in _prop_meta: _potd_odds reads one
                # key regardless of which candidate path produced the winner.
                'price_american': odds,
                '_prop_meta': {
                    'player_name': row.get('player_name'),
                    'prop_type': row.get('prop_type'),
                    'odds': odds,
                    'matchup': row.get('matchup'),
                },
                '_source': 'top_prop',
            })
        if skipped_past:
            print(f"  ⏭  {sport} top_prop: skipped {skipped_past} props for games already played")
    return out


def _potd_odds(winner: dict, gd: str) -> int | None:
    """The american price for the POTD pick, or None.

    2026-10-28. The three candidate paths carry a price in three different
    places, and primary_play often carries none at all -- of 473 recent
    primary_play blobs only 166 hold `_ml_price_at_pick`. So this tries each
    in turn and finally asks jerry_reads, which is the best-populated source
    (MLB/NCAAF 97%, NFL 89%, NHL 79%, NBA 70%).

    Returns None rather than a guess. A NULL price is visibly absent and
    backfill_receipt_prices can still fill it; a fabricated -110 silently
    becomes a number in a published ROI.
    """
    def _as_int(v):
        try:
            iv = int(float(v))
        except (TypeError, ValueError):
            return None
        return iv or None          # 0 is not a price

    for v in (winner.get('price_american'),
              (winner.get('_prop_meta') or {}).get('odds'),
              winner.get('_ml_price_at_pick')):
        iv = _as_int(v)
        if iv is not None:
            return iv

    gid = winner.get('game_id')
    if not gid:
        return None
    try:
        rr = requests.get(
            f"{SUPABASE_URL}/rest/v1/jerry_reads",
            headers=H_READ,
            params={"game_date": f"eq.{gd}", "game_id": f"eq.{gid}",
                    "select": "price_american,call_market",
                    "limit": "5"},
            timeout=8,
        )
        # == 2026-10-28 . THE MARKET MUST MATCH ==========================
        # This selected `call_market` and then never read it, so the
        # fallback would hand a POTD whatever price the first jerry_reads
        # row for that game happened to carry. A POTD is often a PROP
        # ("Logan Henderson Over 14.5 Outs") while the read for the same
        # game is a moneyline -- so the prop would have shipped at the
        # game's ML price, which is a fabricated number in a published
        # ROI, not an approximation of one.
        #
        # Same shape as the spread picks shown at -650 tonight, and as the
        # POTD select bug this function was written to fix. Fetching a
        # column and not using it is the tell.
        _want = str(winner.get('call_market') or '').strip().lower()
        for row in (rr.json() if rr.status_code == 200 else []):
            _got = str(row.get('call_market') or '').strip().lower()
            if _want and _got and _want != _got:
                continue
            iv = _as_int(row.get('price_american'))
            if iv is not None:
                return iv
    except Exception as e:                                    # noqa: BLE001
        print(f"  ⚠ POTD price lookup failed: {e}")

    # ══ 2026-11-09 · THE PRICE IS ON THE CONTEXT ROW, UNDER ANOTHER NAME ══
    # Today's winner, `Atlanta Hawks ML`, came back unpriced from every
    # path above, so the POTD published with odds_american NULL and
    # receipt_invariants refused its own receipt. The price was sitting on
    # the context row the whole time: nba_game_context.home_ml_close = 110.
    #
    # The other writers look for `close_home_ml` -- which is what NFL and
    # NCAAB call it. NBA and NHL store the SAME field as `home_ml_close`.
    # One market, two column names, and the lookup only knew one, so a
    # +110 dog read as "unbettable"
    # (feedback_list_the_columns_before_declaring_data_lost).
    #
    # Tries both spellings, and the spread price for a rl pick, because an
    # rl POTD has the same problem.
    try:
        _sport = str(winner.get('sport') or '').upper()
        _tbl = _context_table(_sport)
        # the winner dict keys the side as `call_side` (see run()); reading
        # `side` here returned '' and silently skipped this whole fallback
        # (feedback_dict_get_on_a_guessed_column)
        _side = str(winner.get('call_side')
                    or winner.get('side') or '').upper()
        _mkt = str(winner.get('call_market') or '').strip().lower()
        if _tbl and gid and _side in ('HOME', 'AWAY'):
            _h = _side == 'HOME'
            if _mkt == 'ml':
                _cands = (['close_home_ml', 'home_ml_close'] if _h
                          else ['close_away_ml', 'away_ml_close'])
            elif _mkt in ('rl', 'spread'):
                _cands = (['close_spread_home_price',
                           'close_puckline_home_price'] if _h
                          else ['close_spread_away_price',
                                'close_puckline_away_price'])
            else:
                _cands = []
            if _cands:
                # SELECT *, not the candidate list. Naming the columns is
                # what broke the first version of this fallback: NBA has
                # `home_ml_close` and NOT `close_home_ml`, and asking for
                # both 400s the WHOLE query on 42703 -- so a row that held
                # the price returned nothing at all and the POTD read as
                # unpriced (feedback_select_star_before_concluding_absent).
                cr = requests.get(
                    f"{SUPABASE_URL}/rest/v1/{_tbl}",
                    headers=H_READ,
                    params={"game_id": f"eq.{gid}",
                            "game_date": f"eq.{gd}",
                            "select": "*", "limit": "1"},
                    timeout=8,
                )
                if cr.status_code != 200:
                    print(f"  ⚠ POTD ctx price lookup {cr.status_code}: "
                          f"{cr.text[:120]}")
                for row in (cr.json() if cr.status_code == 200 else []):
                    for _c in _cands:
                        iv = _as_int(row.get(_c))
                        if iv is not None:
                            print(f"  POTD price {iv:+d} from {_tbl}.{_c}")
                            return iv
    except Exception as e:                                    # noqa: BLE001
        print(f"  ⚠ POTD ctx price lookup failed: {e}")
    return None


#: == 2026-11-16 - "GOLDEN STATE WARRIORS ATS" HAS NO NUMBER TO BET =======
#: ANDY, on tonight's POTD: "POTD says Golden State ATS, the spread could
#: chnage right? So it should be an actual spread".
#:
#: He is right, and it is not cosmetic. The read itself (jerry_reads
#: id=20840) says 'Golden State Warriors -3.5' with call_line=-3.5 -- but
#: it only said that from 23:01Z, when the alignment backfill filled the
#: number in. THE POTD PUBLISHED AT 13:34Z, when call_line was still NULL,
#: so the rl branch below rendered the bare market word and the potd
#: receipt went out with pick_line NULL and pick_side NULL.
#:
#: That is the exact shape of 2026-10-31, when twelve NBA receipts on
#: finished dates were a line market with no line and could never be
#: graded (defensive_gates._recover_spread_from_close, written for it).
#: On the most prominent play in the app it is worse than ungradeable: a
#: spread moves, so "Golden State ATS" tells a user to bet whatever number
#: the book is showing them, which is not the bet we made.
#:
#: THE SIGN IS THE WHOLE RISK, so it is not guessed. The convention comes
#: from the ONE proven table, consistency_watchdog._CLOSE_HOME_POSITIVE,
#: read rather than re-typed ([[feedback_a_blocklist_duplicating_a_lookup_table]],
#: [[feedback_fix_every_writer_to_the_table]]) -- defensive_gates already
#: had a hand-kept second copy of it and that copy drifted. A sport absent
#: from the table is SKIPPED and the label stays bare, which is why NHL is
#: safe here: NHL is absent, and its 'rl' is the fixed +/-1.5 puckline
#: whose labels deliberately carry no number, so recovering one would
#: invent a bet ([[feedback_consensus_line_must_be_posted]]).
#:
#: VERIFIED ON THIS GAME, two independent ways: close_spread +3.5 with NBA
#: home-positive=False gives a home line of +3.5 and an away line of -3.5,
#: which matches both the read's own later call_line (-3.5) and
#: away_ml_close -161 (Golden State is the favourite, so its spread must be
#: negative). [[feedback_magnitude_cannot_express_a_side]]
def _recovered_spread_line(ctx: dict, side: str,
                           sport: Optional[str]) -> Optional[float]:
    """ctx.close_spread as THIS side's own betting line, or None."""
    try:
        from consistency_watchdog import _CLOSE_HOME_POSITIVE
    except Exception as _e:                                    # noqa: BLE001
        print(f'  ! close_spread conventions not importable '
              f'({type(_e).__name__}) - POTD label left bare')
        return None
    hp = dict(_CLOSE_HOME_POSITIVE).get(str(sport or '').upper())
    if hp is None:
        print(f'  ! sport={sport!r} has no PROVEN close_spread orientation '
              f'- POTD label left bare rather than guessing the sign')
        return None
    sd = str(side or '').upper()
    if sd not in ('HOME', 'AWAY'):
        return None
    raw = ctx.get('close_spread')
    try:
        cs = float(raw)
    except (TypeError, ValueError):
        print(f'  ! POTD spread has no call_line and no close_spread '
              f'({raw!r}) - label left bare')
        return None
    # hp True  => a POSITIVE close_spread means HOME is favoured, so the
    #             home team's own line is the negation.
    # hp False => a NEGATIVE close_spread means HOME is favoured, so the
    #             home team's line is close_spread as stored.
    home_line = -cs if hp else cs
    line = home_line if sd == 'HOME' else -home_line
    print(f'  - POTD spread had NO call_line; recovered {line:+g} for '
          f'{sd} from close_spread={cs:+g} ({sport} home-positive={hp})')
    return line


def run(game_date: str | None = None, threshold: int = 70,
        dry_run: bool = False, force: bool = False) -> None:
    gd = game_date or today_et()
    print(f"=== jerry_anchor_potd · {gd} (threshold={threshold}) ===")

    # 2026-09-09 POTD PUBLISH LOCK. Root fix for the user-reported
    # "POTD flipped 3 times today (Marlins → noPlay → Tigers)" bug.
    # Multiple crons in a day = multiple anchor writes = last-writer-wins
    # → user bets on morning POTD, sees different pick at 2pm.
    #
    # Once jerry_anchor_potd has published a Jerry-anchored decision for
    # a day (anchor='jerry_synthesis_v1'), subsequent crons SKIP the
    # re-anchor. First cron of the day wins. Same pattern as Sharp Card
    # publish lock (c6912775).
    #
    # Override with --force flag OR POTD_ALLOW_REPUBLISH=1 env var.
    # Bypass conditions: dry_run always runs; force respects user intent.
    #
    # 2026-09-12 HARD LOCK — same rule as Sharp Card. Past HARD_LOCK_ET_HOUR
    # (default 11am ET), POTD is IMMUTABLE regardless of --force or env
    # bypass. User trust + Ledger integrity requires that once users see
    # the POTD, it can't flip mid-day. Emergency override:
    # POTD_EMERGENCY_UNLOCK=1 (distinct env so --force can't slip past).
    from datetime import datetime as _dt2, timedelta as _td2, timezone as _tz2
    # ══ 2026-11-02 · THIRD PRIVATE COPY OF THE ET CONVERSION TODAY ══════
    # Was `utcnow() - 4h`. EST began 2026-11-01, so the constant reads an
    # hour fast and this HARD LOCK -- the one that refuses even --force --
    # sealed the day's headline play from 11:00 ET instead of 12:00.
    #
    # Caught by it refusing a correction Andy had just approved: at 11:25 ET
    # it printed "12:00 ET past 12:00 lock. Republish REFUSED even with
    # --force". potd_publish_lock.py had the identical bug and was fixed
    # minutes earlier; this file does not call it, it reimplements it. That
    # is feedback_fix_every_writer_to_the_table, and sweat_dates.et_date_of
    # was the first of the three today.
    try:
        from sweat_dates import et_now as _et_now_shared
        _et_hour = _et_now_shared().hour
    except Exception:                                          # noqa: BLE001
        _et_hour = (_dt2.now(_tz2.utc) - _td2(hours=4)).hour
    # 2026-09-18 Andy approved: bump lock 11 → 15 ET. Matches Sharp/Sweat
    # card lock bump — late-morning corrections land before freeze.
    # 2026-09-19 Andy: morning output stays. 15 → 12, in step with the
    # Sweat Card, Sharp Card and MLB_PICK_LOCK_ET_HOUR. POTD rides on the
    # Sweat Card, so a later lock here would let the headline play move
    # after the card holding it had already frozen.
    _HARD_LOCK_HOUR = int(os.environ.get('POTD_HARD_LOCK_ET_HOUR', '12'))
    _emergency = os.environ.get('POTD_EMERGENCY_UNLOCK') == '1'
    if not dry_run and not _emergency and _et_hour >= _HARD_LOCK_HOUR:
        try:
            _ex = requests.get(f"{SUPABASE_URL}/rest/v1/jerry_cache", headers=H_READ,
                params={"cache_key": f"eq.best_bet_{gd}", "select": "data,fetched_at"},
                timeout=10)
            if _ex.status_code == 200 and _ex.json():
                _row = _ex.json()[0]
                _data = _row.get('data') or {}
                if isinstance(_data, str):
                    try: import json as _j; _data = _j.loads(_data)
                    except Exception: _data = {}
                # 2026-10-25: `or _is_manual_potd` added. This tested only
                # for this script's own anchor, so a hand-set POTD was not
                # covered by the hard lock at all.
                if ((_data or {}).get('anchor') == 'jerry_synthesis_v1'
                        or _is_manual_potd(_data)):
                    print(f"  🔒🔒 best_bet_{gd} HARD-LOCK — {_et_hour:02d}:00 ET past "
                          f"{_HARD_LOCK_HOUR:02d}:00 lock. Republish REFUSED even with "
                          f"--force. Emergency override: POTD_EMERGENCY_UNLOCK=1")
                    return
        except Exception as _e:
            print(f"  ⚠ hard-lock check failed: {_e} — proceeding")

    _allow_republish = force or os.environ.get('POTD_ALLOW_REPUBLISH') == '1'
    if not dry_run and not _allow_republish:
        try:
            _existing = requests.get(
                f"{SUPABASE_URL}/rest/v1/jerry_cache",
                headers=H_READ,
                params={"cache_key": f"eq.best_bet_{gd}",
                        "select": "data,fetched_at"},
                timeout=10,
            )
            if _existing.status_code == 200 and _existing.json():
                _row = _existing.json()[0]
                _data = _row.get('data') or {}
                if isinstance(_data, str):
                    try:
                        import json as _j
                        _data = _j.loads(_data)
                    except Exception:
                        _data = {}
                _anchor = (_data or {}).get('anchor')
                # 2026-10-25: a manual POTD is a publication too. Same miss
                # as the hard lock above — see _MANUAL_ANCHORS.
                if _is_manual_potd(_data):
                    print(f"  🔒 best_bet_{gd} is a MANUAL POTD "
                          f"({(_data or {}).get('leanDisplay')!r}, set by "
                          f"{((_data or {}).get('_manual') or {}).get('by')}) — "
                          f"skipping republish. --force does NOT override a "
                          f"hand-set play; clear it by hand first.")
                    return
                if _anchor == 'jerry_synthesis_v1':
                    print(f"  🔒 best_bet_{gd} already Jerry-anchored "
                          f"({(_row.get('fetched_at') or '?')[:19]}) — skipping "
                          f"republish. Use --force or POTD_ALLOW_REPUBLISH=1 "
                          f"to override.")
                    # 2026-09-15 LR RE-VALIDATION on publish-lock hit. Root
                    # cause of LAD@CIN 9/15 POTD keeping p_over=0.472 despite
                    # our 0.60 gate: jerry_anchor_potd locks at workflow L2045
                    # BEFORE the final recompute at L2219 refreshes LR shadow.
                    # When later crons re-check, they hit publish-lock and
                    # early-return WITHOUT re-verifying the LR gate against
                    # the fresh shadow. Users end up with a POTD whose LR
                    # support has since dropped below gate.
                    #
                    # Fix: even when publish-locked, re-fetch fresh LR shadow
                    # for the locked pick. If support < 0.60, WRITE a
                    # warning flag (lr_gate_flip=True + fresh_lr_support)
                    # to jerry_cache.data so the app can surface a "reduced
                    # confidence — LR softened after lock" note without
                    # flipping the pick. Never auto-swap the pick post-lock
                    # (user trust in the morning-committed play).
                    try:
                        _revalidate_locked_potd_lr(gd, _data, dry_run=dry_run)
                    except Exception as _re:
                        print(f"  ⚠ LR re-validation on locked POTD failed: {_re}")
                    return
        except Exception as _e:
            print(f"  ⚠ publish-lock check failed: {_e} — proceeding")

    # Pull Jerry reads across all eligible sports (POTD_SPORTS below).
    # UFC intentionally excluded per user 2026-07-31 — UFC stays a
    # standalone tab destination, not a cross-sport POTD candidate.
    #
    # 2026-09-30 NBA + NCAAB REMOVED. Andy: "Concur with redacting nba".
    #
    # POTD is the single most prominent pick in the product — one a day, shown
    # free on the home screen, and graded onto the Receipts calendar. A sport
    # should not be able to supply it before it has ANY graded track record.
    # Measured 2026-09-30, graded jerry_reads per sport:
    #
    #     MLB    707 graded   420-287 (59.4%)  z=+5.00
    #     NCAAF  228 graded   117-111 (51.3%)  z=+0.40
    #     NFL     40 graded    25-15 (62.5%)   z=+1.58
    #     NBA      0 graded    -- eligible anyway, and opens 2026-10-03
    #     NCAAB    0 graded    -- eligible anyway, opens ~Nov 3
    #
    # NBA tips 10-03 with zero graded picks, no current team stats, no SOS and
    # no externals (project_incoming_sports_readiness_926). Left in, it could
    # have won Play of the Day on day one on an ungraded model.
    #
    # THE BAR TO RE-ADD: a real graded sample in that sport — order of 40+
    # decided picks, which is roughly where NFL sits — and reads that are not
    # drifting from the card. Re-add by putting the sport back in this list;
    # nothing else needs changing.
    #
    # NHL is deliberately still absent: its 43 graded reads are 100% PRESEASON
    # (game-id type 01), and its v3 + Monte Carlo projections only began on
    # 2026-09-29, so the stack that would pick for it has never been graded.
    # Andy 2026-09-30: "would like to give it a week before we add nhl to potd
    # selection, see how we are, do some calibration."
    # ══ 2026-10-30 · NBA AND NHL ADDED — ANDY, EXPLICITLY ══
    # "NBA and NHL are daily matchups right now and going forward, with NFL
    # and NCAAF on select days... we need to have NBA takes and reads, and
    # some need conviction... both can be eligible for POTD. WE NEED A POTD
    # every day."
    #
    # The 9/30 "give it a week before we add NHL" note above is a month old
    # and NHL has 293 reads now. Excluding the only two nightly sports from
    # the pool is why POTD returned noPlay on a 16-game Friday. Eligibility
    # inside the pool is per-sport via conviction_scale, because NBA never
    # reaches an absolute 70 (0 of 127 reads) and NHL almost never does.
    # ══ 2026-12-07 · NBA WAS SUSPENDED FROM THE CARD, NOT FROM HERE ══════
    # generate_sweat_card._SWEAT_CARD_EXCLUDED gained 'NBA' at 17:00 ET on
    # measurement (sweat_card -13.91% on n$=69 all-time; 12-25 / -39.35% on
    # n$=37 over the last 14 slates, which clears its 2SE). That constant
    # gates the CARD only. This list is the POTD chooser, and it still had
    # NBA — so at 19:28 ET a pipeline run made "Under 208.5 (Jerry 53/100)"
    # the headline pick of the day, overwriting a hand-set POTD.
    #
    # POTD-specific NBA record, at the prices we got: 8-9, 47.1%, -12.28%
    # on n$=17; NBA dotd is 0-5 at -100.00%. Suspending one surface and
    # leaving the other is feedback_fix_every_writer_to_the_table: the
    # headline pick is the LAST place a suspended sport should still reach.
    #
    # Restore by removing 'NBA' from SUSPENDED once it clears a measured bar.
    POTD_SUSPENDED = {"NBA"}
    POTD_SPORTS = [s for s in ("MLB", "NFL", "NCAAF", "NBA", "NHL")
                   if s not in POTD_SUSPENDED]
    if POTD_SUSPENDED:
        print(f"  POTD sports: {POTD_SPORTS}  "
              f"(suspended on measurement: {sorted(POTD_SUSPENDED)})")
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/jerry_reads",
        headers=H_READ,
        params={"sport": f"in.({','.join(POTD_SPORTS)})",
                "game_date": f"eq.{gd}",
                # ══ 2026-10-28 · price_american WAS ONE COLUMN AWAY ══
                # This select took call_market/call_side/call_line and left
                # price_american behind, so the POTD mirror and its receipt
                # were both written with no price. 108 of 156 real POTD picks
                # (69%) have NULL odds_american, which means every POTD ROI
                # we have quoted was computed at an assumed -110 on a surface
                # that is mostly moneylines and props -- and a flat -110
                # overstates every ML figure, because ML books average
                # -120..-203 (feedback_flat_110_inflates_every_ml_figure).
                #
                # Exactly the 10-04 bug in backfill_public_receipts: "price_
                # american and the snapshot matchup were NOT selected, so
                # every game_read receipt was written with pick_odds and
                # matchup NULL -- 895 of 895 since 09-01."
                "select": "sport,game_id,call_text,call_market,call_side,call_line,"
                          "conviction,short_read,long_read,generated_at,"
                          "price_american",
                "order": "conviction.desc"},
        timeout=15,
    )
    reads = r.json() if r.status_code == 200 else []
    print(f"  {len(reads)} jerry_reads on the slate")

    # 2026-09-09: expand candidate pool with primary_play (real resolved
    # pick post ensemble+LR override) + top PRIME props. Prior version
    # limited POTD to jerry_reads narrative conviction which capped at
    # 40-68 many days, missing PRIME plays that had 76+ conviction
    # elsewhere in the pipeline.
    primary_candidates = _load_primary_play_candidates(gd, POTD_SPORTS)
    prop_candidates = _load_top_prop_candidates(gd, min_conv=80)
    print(f"  + {len(primary_candidates)} primary_play candidates (PRIME/STRONG across sports)")
    print(f"  + {len(prop_candidates)} top PRIME prop candidates (conv >= 80)")
    reads = list(reads) + primary_candidates + prop_candidates

    if not reads:
        print("  ⚠ no reads — POTD unchanged (falls back to whatever play_of_day picked)")
        return

    # Filter to eligible: conviction >= threshold, not a PASS or LEAN.
    # 2026-08-04: exclude 'lean' — Jerry's hedge state (conv 40-64) is not
    # POTD-worthy. POTD requires active PLAY conviction (≥ threshold, default 70).
    # ══ 2026-10-30 · ONE BAR PER SPORT, NOT ONE NUMBER FOR ALL ══
    # Andy: "NBA and NHL are daily matchups right now... NBA and NHL
    # conviction needs to be established so we can tune as we go... both can
    # be eligible for POTD. WE NEED A POTD every day."
    #
    # A flat 70 made this unreachable for exactly the two sports that play
    # nightly: NBA hit 70 on 0 of 127 reads ever, NHL on 2.0%. A 64 in NHL is
    # its 90th percentile; a 64 in MLB is below its median. conviction_scale
    # maps each sport's own distribution onto a shared axis (p50->50,
    # p75->70, p90->85) and the bar is applied there. MLB and NCAAF keep
    # their absolute 70 via SPORT_ABSOLUTE_GATE, unchanged.
    #
    # The WINNER must also be chosen on the scaled axis — ranking raw
    # conviction across sports hands every day to whichever sport happens to
    # use the biggest numbers.
    import conviction_scale as _cs
    for _r in reads:
        _r["_conv_scaled"] = _cs.scaled(_r.get("sport"), _r.get("conviction"))
    eligible = [r for r in reads
                if _cs.potd_eligible(r.get("sport"), r.get("conviction"))
                and (r.get("call_market") or "").lower() not in ("pass", "lean")]
    eligible.sort(key=lambda r: -_cs.rank_key(r.get("sport"), r.get("conviction")))
    # 2026-11-13 · say WHY a sport is absent. A sport whose conviction is a
    # calibrated probability is excluded on purpose (ranking it selects the
    # worst price on the board) and a silent absence reads as "no games".
    try:
        _excl = sorted({str(r.get("sport") or "").upper() for r in reads
                        if _cs.is_probability_conviction(r.get("sport"))})
        if _excl:
            print(f"  POTD excludes {', '.join(_excl)}: "
                  f"{_cs.PROBABILITY_CONVICTION_REASON}")
    except AttributeError:
        pass          # older conviction_scale without the guard
    if eligible:
        print(f"  per-sport bar: {len(eligible)} eligible of {len(reads)} reads")
        for _r in eligible[:6]:
            print(f"      {str(_r.get('sport')):6s} {str(_r.get('call_text'))[:28]:28s} "
                  f"raw={_r.get('conviction')} scaled={_r.get('_conv_scaled'):.0f}")
    if not eligible:
        print(f"  ⚠ no read clears its own sport's bar "
              f"(scaled >= {_cs.POTD_MIN_SCALED:.0f}; MLB/NCAAF absolute "
              f"{_cs.SPORT_ABSOLUTE_GATE}) — Jerry passing on POTD today")
        _write_no_play(gd, dry_run, reads)
        return

    # POTD JUICE GATE (2026-08-03 user directive): "-200 or juicier ML shouldn't
    # be POTD — they're often anti-consensus plays priced heavy by books."
    # Fetch ML for each eligible ML pick and filter out ones at -200+ juice.
    # Non-ML picks (total/rl/prop) unaffected.
    # ══ 2026-11-25 · THE JUICE GATE WAS DEAD IN NFL AND NCAAF ══════════
    # The block this replaces fetched prices with
    #     select=game_id,home_ml_close,away_ml_close
    # against each sport's context table. nfl_game_context has no
    # `away_ml_close` and ncaaf_game_context has neither spelling, so
    # PostgREST answered 42703 on the WHOLE query, `rows` became [], the
    # lookup stayed empty, `pick_ml` was None, and `pick_ml is not None and
    # pick_ml <= -200` was False for every football moneyline ever offered
    # to it. The -200 cap had never once applied in those two sports.
    #
    # That is not theoretical: Oregon State ML went out as the POTD on
    # 2026-11-07 at **-225** (receipt 5484768, LOSS), straight through a cap
    # that reads -200. Measured fill behind the old select, 11-01 onward:
    #     nfl_game_context   home_ml_close   0/164   away_ml_close ABSENT
    #     ncaaf_game_context BOTH SPELLINGS ABSENT
    #     nhl 173/209 · nba 181/193 · ncaab 787/1000   (these three worked)
    # A gate reading a column its table does not have always passes
    # ([[feedback_a_gate_reading_an_unselected_column_always_passes]],
    #  [[feedback_football_and_the_rest_name_columns_differently]],
    #  [[feedback_select_star_before_concluding_absent]]).
    #
    # So the price is no longer resolved here at all. `_potd_odds` already
    # solves this exact problem for the winner -- it tries both spellings,
    # selects *, matches call_market, and falls back to jerry_reads -- and a
    # second hand-kept copy of a lookup is what drifted in the first place
    # ([[feedback_fix_every_writer_to_the_table]]). It is called once per
    # eligible candidate and the result is cached on the row, so the gates
    # below, the ranking, and the receipt all read ONE price.
    for _r in eligible:
        if "_potd_price" not in _r:
            _r["_potd_price"] = _potd_odds(_r, gd)

    def _implied(odds):
        """Implied win probability of an american price, or None."""
        try:
            o = float(odds)
        except (TypeError, ValueError):
            return None
        if o == 0 or -100 < o < 100:
            return None          # not a quotable american price
        return (-o / (-o + 100.0)) if o < 0 else (100.0 / (o + 100.0))

    _unpriced = [r for r in eligible if _potd_price_missing(r)]

    # ══ 2026-11-25 · THE DOG GATE, MEASURED TWICE ══════════════════════
    # ANDY: "we need to be better at picking POTD".
    #
    # The POTD is a SELECTION, so its own hit rate cannot say whether the
    # selection adds value. Measured against the pool it draws from -- the
    # same-day same-sport game_read receipts -- it SUBTRACTS value in the
    # live sports:
    #     POTD live        n= 32  hit 43.8%  implied 54.8%  ROI -21.31%
    #     POOL live        n=436  hit 55.7%  implied 57.5%  ROI  -3.33%
    # Picking at random from its own candidates would have beaten it by
    # ~18pp. In MLB the same chooser returns +2.05% on n=142, which is the
    # now-familiar shape: fitted to MLB
    # ([[feedback_conviction_was_fitted_to_mlb]]).
    #
    # Replaying one-pick-per-day selectors over 73 live-sport pool days,
    # each split early/late at the window midpoint so a fit shows itself:
    #     A  top conv pct (the rule today)   n=73  63.0%  ROI  +2.13%
    #                                        early  +6.0% / late  -1.6%
    #     B  A + no dogs (implied >= 0.50)   n=73  68.5%  ROI +10.34%
    #                                        early +15.0% / late  +5.8%
    #     F  sides only, 50-65%              n=68  69.1%  ROI +17.55%
    #                                        early +55.3% / late -14.1%  FIT
    #     H  totals only, 50-65%             n=39  35.9%  ROI -32.22%
    # F and C score higher and INVERT between halves, so they are fits and
    # are not shipped. B is the only positive rule positive in both halves,
    # and it was not discovered here: the dog refusal was already measured
    # on 2,130 frozen ensemble firings (worse than +186 went 2 for 60,
    # -54.01u) and this is a second, disjoint dataset agreeing
    # ([[feedback_signals_firing_on_dogs_went_2_for_60]]).
    #
    # The live POTD receipts say it a third way -- plus-money POTDs went
    # 1-4: USF +112 L, Ole Miss +120 L, Hawks +110 L, Sabres -1.5 +180 L,
    # 76ers +105 W.
    #
    # AN UNPRICED CANDIDATE IS NOT REFUSED, it is DEMOTED below every
    # priced one, so it can still carry a day on which nothing priced is
    # eligible ("WE NEED A POTD every day"). Refusing it would make the
    # gate decide on absence, and the count is printed every run rather
    # than passed in silence ([[feedback_a_null_never_reaches_a_gate]]).
    if _POTD_DOG_GATE:
        _kept, _dogs = [], []
        for r in eligible:
            p = _implied(r.get("_potd_price"))
            if p is not None and p < 0.50:
                _dogs.append(f"{(r.get('call_text') or '?')[:30]} "
                             f"at {r['_potd_price']:+d} "
                             f"(implied {p * 100:.1f}% < 50%)")
                continue
            _kept.append(r)
        if _dogs:
            print(f"  🚫 POTD dog gate: refused {len(_dogs)} plus-money "
                  f"candidate(s) — measured 2-for-60 worse than +186")
            for s in _dogs[:5]:
                print(f"      · {s}")
        if not _kept and eligible:
            print(f"  ⚠ POTD dog gate refused EVERY eligible candidate "
                  f"({len(eligible)}) — passing rather than taking a dog")
        eligible = _kept
    else:
        print("  ⓘ POTD dog gate OFF (POTD_DOG_GATE=0)")

    # The -200 ML cap, now reading the resolved price so it applies in all
    # six sports. Threshold and rationale unchanged from 2026-09-29 below.
    #
    # ══ 2026-09-29 · BACK TO -200, BY ANDY'S CALL ══
    # This was loosened -200 → -250 on 2026-09-12 on the grounds that
    # -200 tossed legitimate plays: Brewers ML conv 100 @ -207 (won
    # 9/11, LR 1.00) and Dodgers ML conv 91 @ -209 (won, LR 0.91),
    # with the LR ≥ 0.60 gate downstream holding EV positive.
    #
    # Reverted because the evidence is lopsided the other way. The
    # loosening rested on two winning anecdotes. Against it sit two
    # systematic measurements already in the record: heavy-fav ML at
    # -200+ is a documented trap (29% cover on the -1.5), and the NFL
    # fav-ML study found 65.2% win rate but -4.9% ROI overall and
    # -22.8% on PRIME — the engine picks favourites it cannot price.
    # n=2 wins do not outweigh that.
    #
    # It also ends a real inconsistency: generate_sweat_card has
    # refused ML at <= -200 since 2026-08-04, with a comment claiming
    # "same principle as jerry_anchor_potd" that stopped being true on
    # 9/12. Today it bit — POTD published Atlanta ML -205 while the
    # Sweat Card rejected that exact play, so the headline pick was one
    # the card itself would not carry. One threshold now, both surfaces.
    #
    # Cost of the tighter gate: some days Jerry passes on the POTD.
    # _write_no_play handles that, and an honest no-play is the
    # cheaper failure.
    filtered = []
    skipped_juice = []
    for r in eligible:
        if (r.get("call_market") or "").lower() != "ml":
            filtered.append(r)
            continue
        pick_ml = r.get("_potd_price")
        if pick_ml is not None and pick_ml <= -200:
            ct = (r.get('call_text') or '?')[:30]
            skipped_juice.append(f"{ct} at {pick_ml} (below -200 cap)")
            continue
        filtered.append(r)
    if skipped_juice:
        print(f"  🚫 POTD juice gate: skipped {len(skipped_juice)} "
              f"ML picks at -200+")
        for s in skipped_juice[:5]:
            print(f"      · {s}")
    eligible = filtered

    # Say how many candidates reached the price gates with NO price, every
    # run, named. This is the number that would make both gates dark, so it
    # is reported rather than inferred from a quiet pass.
    if _unpriced:
        print(f"  ⚠ POTD price unresolved on {len(_unpriced)} of "
              f"{len(_unpriced) + len([r for r in eligible if not _potd_price_missing(r)])}"
              f" eligible candidate(s) — these pass both price gates "
              f"and sort BELOW every priced candidate")
        for r in _unpriced[:5]:
            print(f"      · {str(r.get('sport')):6s} "
                  f"{str(r.get('call_text'))[:34]:34s} "
                  f"mkt={r.get('call_market')}")

    # Demote unpriced candidates: a priced play outranks an unpriced one at
    # equal standing, so the unpriced one only wins a day on which nothing
    # priced survived the gates. Ranking is otherwise UNCHANGED -- the
    # measurement says the gain is the dog refusal, and every re-ranking
    # that scored higher (F, G) inverted between halves.
    # `_lr_unverified` first: a pick the LR gate could not judge ranks below
    # one it cleared, for the same reason an unpriced pick does. Both are
    # demotions, not refusals, so a thin night still produces a POTD.
    eligible.sort(key=lambda r: (bool(r.get('_lr_unverified')),
                                 _potd_price_missing(r),
                                 -_cs.rank_key(r.get("sport"),
                                               r.get("conviction"))))

    if not eligible:
        print(f"  ⚠ no eligible reads after juice gate — Jerry passing")
        _write_no_play(gd, dry_run, reads)
        return

    # 2026-09-08 LR CONFIDENCE GATE (Option A per project_data_infrastructure_priorities_908).
    # Filter out picks whose underlying LR probability is < 0.60 — the pipeline
    # was surfacing coin-flip picks (LR 0.55-0.59) as POTD because sweat_score
    # inflated them. Users see "Jerry 86/100" but the model was actually 57%.
    # That's not honest stats-backed analysis; that's a display artifact
    # dressing up a coin flip.
    #
    # Fetches LR shadow probability from primary_play._lr_ml_shadow.p_home_win
    # (or ._lr_total_shadow.p_over) for each eligible pick's game. If the LR
    # probability supporting the pick side is < 0.60, skip. Non-LR-scored
    # picks (no _lr_*_shadow fields) pass through unchanged (backwards compat
    # — sports without LR wired stay eligible on conviction alone).
    #
    # 2026-09-09: Fixed field paths — was checking pp["_lr_p_home_win"]
    # which never existed; real path is pp["_lr_ml_shadow"]["p_home_win"].
    # Gate was silently no-op across entire slate before this fix.
    lr_gated = []
    lr_unverified = []
    lr_skipped = []
    coherence_skipped = []   # refused for contradicting our own projection
    for r in eligible:
        sport = (r.get("sport") or "MLB").upper()
        ctx_table = _context_table(sport)
        if not ctx_table:
            lr_gated.append(r); continue
        pp_resp = requests.get(
            f"{SUPABASE_URL}/rest/v1/{ctx_table}",
            headers=H_READ,
            params={"game_id": f"eq.{r.get('game_id')}",
                    "game_date": f"eq.{gd}",
                    # projected_spread joins the select because the coherence
                    # gate below needs it, and this is the one fetch per
                    # candidate -- see the gate's comment.
                    "select": "primary_play,projected_spread"},
            timeout=10,
        )
        pp_data = pp_resp.json() if pp_resp.status_code == 200 else []
        pp = pp_data[0].get("primary_play") if pp_data else None
        if isinstance(pp, str):
            try: pp = json.loads(pp)
            except (json.JSONDecodeError, TypeError): pp = {}
        pp = pp or {}
        _ctx_row = pp_data[0] if pp_data else {}
        call_mkt = (r.get("call_market") or "").lower()
        call_side = (r.get("call_side") or "").upper()

        # ══ 2026-11-08 · THE POTD HAD NO COHERENCE GATE ════════════════
        # Today's POTD was `Boston Celtics -12.5` at conviction 53. Our own
        # projected_spread had Boston by 8.4, so we were laying 12.5 on a
        # number our model does not cover -- and the published narrative
        # called a -752 favourite "a 12.5-point underdog", then argued that
        # a projection TIGHTER than the market was "real value in the away
        # side", which is the dog's argument, not the favourite's.
        #
        # The Sweat Card REFUSED that identical pick, by name, in the same
        # run:
        #   NBA card: REFUSED 'Boston Celtics -12.5' (COVERAGE) -
        #     projection has AWAY by 8.4 but the pick lays -12.5
        # along with Philadelphia -9.5 and Miami -8.5. So the engine's most
        # prominent surface published what its curated surface had already
        # thrown out. generate_daily_degen and generate_sweat_card both call
        # these gates; jerry_anchor_potd never did
        # (feedback_guard_belongs_at_the_chokepoint).
        #
        # Measured on today's 42 reads: 3 refusals, all NBA spreads laying
        # 4.1 / 5.0 / 5.2 points more than our own projection. Nothing else
        # on the slate is touched.
        #
        # Both gates are IMPORTED, never restated -- their sign table comes
        # from consistency_watchdog, and a sport whose convention is not
        # proven there is SKIPPED rather than guessed. Today that table
        # holds NCAAF and NBA only, so NFL, NHL and NCAAB pass through
        # untested; proving those conventions is the follow-up, and it is
        # why this gate is additive rather than a claim of full coverage.
        #
        # The gate judges THE PICK WE WOULD PUBLISH -- the candidate's own
        # call_market/call_side/call_line -- not the context row's
        # primary_play, which can differ from the read we are about to put
        # out (feedback_grade_the_side_we_published).
        try:
            from retier_from_sport_bars import (
                coherence_ok as _coh_potd, side_ok as _side_potd)
            _pp_published = {"type": call_mkt, "side": call_side,
                             "line": r.get("call_line")}
            _refused_why = None
            for _gate in (_side_potd, _coh_potd):
                _g_ok, _g_why = _gate(sport, _ctx_row, _pp_published)
                if not _g_ok:
                    _refused_why = _g_why
                    break
            if _refused_why:
                coherence_skipped.append(
                    f"{(r.get('call_text') or '?')[:34]} — {_refused_why}")
                continue
        except ImportError:
            print("  !! POTD coherence gate unavailable (import failed) — "
                  "selecting UNCHECKED")
        ml_shadow = pp.get("_lr_ml_shadow") or {}
        tot_shadow = pp.get("_lr_total_shadow") or {}
        p_support = None
        # ══ 2026-11-26 · AN ABSTENTION IS NOT A 0.50 VERDICT ═════════════
        # From today the LR shadow is recorded even when the model lands in
        # its coin-flip band and declines to pick a side, so this gate can
        # finally see those games -- NBA spreads were 23 of 25 blind.
        # But a recorded p of ~0.50 must NOT be read as "the model gives
        # this 50% support" and refused: the rl branch below wants >= 0.55
        # and the ml branch >= 0.60, so every abstention would be rejected.
        #
        # That is the error `defensive_gates` already refuses to make on
        # the other side of the wall, in Andy's 2026-10-29 ruling: "a coin
        # flip is not evidence against a measured edge. A second model
        # landing in [0.45, 0.55] means THAT model has no opinion; it is
        # not evidence the first one is wrong." Treating it as a verdict
        # here would re-introduce the same mistake in the POTD
        # ([[feedback_unmeasured_signal_must_not_outweigh_measured]]).
        #
        # So an abstention is UNJUDGED: the candidate is demoted below
        # every pick the gate actually cleared, exactly like a missing
        # shadow, and never refused on it.
        if pp.get("_lr_abstained"):
            p_support = None
        elif call_mkt == "ml" and ml_shadow.get("p_home_win") is not None:
            p_home = float(ml_shadow["p_home_win"])
            p_support = p_home if call_side == "HOME" else (1 - p_home)
        elif call_mkt == "total" and tot_shadow.get("p_over") is not None:
            p_over = float(tot_shadow["p_over"])
            p_support = p_over if call_side == "OVER" else (1 - p_over)
        # 2026-09-12 EXTEND LR gate to RL / spread. Prior gap: only ml/total
        # were checked, so RL picks bypassed the gate entirely. Root cause of
        # 9/11 POTD ("Rangers RL +1.5" conv 80 selected while every graded
        # ML/total >= conv 79 won). RL support = p_home_win (or 1-p_home_win)
        # since RL and ML share a directional prior. Slightly looser gate
        # (0.55 not 0.60) because RL +/- 1.5 has ~40% of the win margin
        # compared to pure ML, so the LR support needn't be as high to be
        # a positive-EV pick.
        elif call_mkt in ("rl", "spread") and ml_shadow.get("p_home_win") is not None:
            p_home = float(ml_shadow["p_home_win"])
            p_support = p_home if call_side == "HOME" else (1 - p_home)
            if p_support < 0.55:
                ct = (r.get('call_text') or '?')[:30]
                lr_skipped.append(f"{ct} RL p={p_support:.2f} (<0.55)")
                continue
            lr_gated.append(r); continue
        if p_support is not None and p_support < 0.60:
            ct = (r.get('call_text') or '?')[:30]
            lr_skipped.append(f"{ct} p={p_support:.2f}")
            continue
        # ══ 2026-11-26 · NO SHADOW MEANT NO GATE, SILENTLY ═══════════════
        # `p_support` stays None whenever the game carries no LR shadow for
        # the market being picked, and the line below then admitted the
        # candidate UNCHECKED with nothing said in the log. That is the
        # whole shape of a null never reaching a gate
        # ([[feedback_a_null_never_reaches_a_gate]]), and it is not rare:
        # measured 2026-11-25, NHL totals carry an applicable shadow on
        # 0 of 10 picks and NBA spreads on 3 of 20, so on those nights the
        # POTD's own confidence gate was dark.
        #
        # It is NOT fixed by refusing them. NHL has no total model at all
        # (`_LR_SHADOW_SPORTS` marks total: False), so a fail-closed gate
        # would refuse every NHL total POTD for a model that does not
        # exist, and a guard must not have a blast radius wider than what
        # it guards ([[feedback_a_guards_blast_radius]]).
        #
        # So an ungated candidate is DEMOTED, never dropped: it is ranked
        # below every candidate the gate actually cleared and wins a day
        # only if nothing verified survived. Same remedy, same function,
        # as the unpriced demotion of 404e9059
        # ([[feedback_unmeasured_signal_must_not_outweigh_measured]]).
        r['_lr_unverified'] = p_support is None
        if p_support is None:
            lr_unverified.append(
                f"{(r.get('call_text') or '?')[:30]} — no "
                f"{call_mkt or '?'} shadow on this game")
        lr_gated.append(r)
    if coherence_skipped:
        print(f"  🚫 POTD coherence gate: refused {len(coherence_skipped)} "
              f"pick(s) that contradict our own projection")
        for _c in coherence_skipped[:5]:
            print(f"      · {_c}")
    if lr_skipped:
        print(f"  🚫 POTD LR-confidence gate: skipped {len(lr_skipped)} picks with LR support < 0.60")
        for s in lr_skipped[:5]:
            print(f"      · {s}")
    if lr_unverified:
        # Printed whether or not it changes the pick: the defect this closes
        # was invisible precisely because nothing was printed.
        print(f"  ⚠ POTD LR gate could not judge {len(lr_unverified)} of "
              f"{len(lr_gated)} surviving pick(s) — no shadow for that "
              f"market on that game. Demoted below every gated pick, not "
              f"dropped.")
        for s in lr_unverified[:5]:
            print(f"      · {s}")
    eligible = lr_gated

    if not eligible:
        print(f"  ⚠ no eligible reads after LR gate — Jerry passing (stats-backed accuracy over false conviction)")
        _write_no_play(gd, dry_run, reads)
        return

    winner = eligible[0]
    gid = winner["game_id"]
    conv = winner["conviction"]
    winner_sport = (winner.get("sport") or "MLB").upper()

    # Reconstruct display text when call_text is None (2026-08-04).
    # Jerry's LLM output sometimes omits CALL_TEXT for prop reads even
    # though SIDE + LINE + market are populated. Fallback synthesizes a
    # sensible display so the app doesn't render literal "?" in the POTD
    # box (the whole point of the anchor is a headline play).
    def _synthesize_display(w):
        raw = w.get("call_text")
        if raw and raw.strip() and raw.strip() != "?":
            return raw
        mk = (w.get("call_market") or "").lower()
        side = w.get("call_side") or ""
        line = w.get("call_line")
        short = w.get("short_read") or ""
        if mk == "prop":
            # Extract player name from first sentence of short_read
            first_sent = short.split(".")[0].strip() if short else ""
            # Player name is usually the first 2-3 capitalized words
            import re as _re
            m = _re.match(r"^\**([A-Z][a-zA-ZÀ-ÿ.'-]+(?:\s+[A-Z][a-zA-ZÀ-ÿ.'-]+){0,3})", first_sent)
            player = m.group(1).strip() if m else "Prop"
            line_str = f" {line}" if line is not None else ""
            return f"{player} {side.title()}{line_str}"
        if mk == "total":
            return f"{side.title()} {line}" if line is not None else side.title()
        if mk == "ml":
            return f"{side.title()} ML"
        if mk == "rl":
            return f"{side.title()} RL{f' {line:+g}' if line is not None else ''}"
        return "Play of the Day"

    call = _synthesize_display(winner)
    print(f"  🏆 POTD winner: {call} (conviction={conv}, game_id={gid}, sport={winner_sport})")

    # Route to sport-specific context table (2026-08-03 universalization).
    # Select fields available across sports; MLB-specific (venue, temperature,
    # nrfi_score, lineup_confirmed) may be null for non-MLB but PostgREST
    # returns them anyway.
    ctx_table = _context_table(winner_sport)
    if not ctx_table:
        print(f"  ⚠ no context table registered for sport={winner_sport} — aborting")
        return
    gc = requests.get(
        f"{SUPABASE_URL}/rest/v1/{ctx_table}",
        headers=H_READ,
        params={"game_id": f"eq.{gid}", "game_date": f"eq.{gd}",
                "select": "home_team,away_team"},
        timeout=10,
    )
    ctx_rows = gc.json() if gc.status_code == 200 else []
    if not ctx_rows:
        print("  ⚠ no game_context for winner — abort")
        return
    ctx = ctx_rows[0]

    # Build the payload — matches existing jerry_cache best_bet schema
    # 2026-08-02: include `matchup` explicitly so generate_sweat_card's
    # play_signature dedup can collapse POTD with the plain Jerry-anchored
    # ML slot on the same game (both are the same bet). Without this,
    # game field on POTD ended up None and dedup missed.
    matchup_str = f"{ctx['away_team']} @ {ctx['home_team']}"

    # 2026-08-30 fix: ALWAYS derive team name from ctx + call_side, do
    # not trust stored call_text. Was: "only overwrite when call is
    # literal 'Home ML'/'Away ML'" — but a race today (Miami Marlins as
    # POTD) rendered "Washington Nationals ML (Jerry 97)" while Jerry's
    # actual call_side=AWAY (Miami). Root cause was call_text ending up
    # as the wrong team name via some earlier synth path. Single-source-
    # of-truth: ctx.away_team/home_team + call_side determines the team
    # name. call_text becomes a display fallback only.
    _mkt = (winner.get("call_market") or "").lower()
    _side = (winner.get("call_side") or "").upper()
    if _mkt == "ml":
        team = ctx["home_team"] if _side == "HOME" else ctx["away_team"] if _side == "AWAY" else None
        if team:
            call = f"{team} ML"
    elif _mkt == "rl":
        team = ctx["home_team"] if _side == "HOME" else ctx["away_team"] if _side == "AWAY" else None
        if team:
            # Preserve line suffix if present in original call; when the
            # read has not been given its number yet, recover it from the
            # posted close rather than publishing a bare market word.
            line = winner.get("call_line")
            if line is None:
                line = _recovered_spread_line(ctx, _side, winner_sport)
            line_str = f" {line:+g}" if line is not None else ""
            # 2026-10-04 · "RL" IS THE RUN LINE. Andy, on today's POTD: it read
            # "BUF RL -7" — baseball jargon on the most prominent play on the
            # app, for an NFL spread. jerry_reads.call_text was already clean
            # ('BUF -7'); the word was added right here. Three lines below,
            # `sport` was itself hardcoded 'MLB' until 2026-09-09 — same
            # function, same family of bug.
            call = f"{team} {_market_label('rl', winner_sport)}{line_str}"

    payload_data = {
        "sport": winner_sport,  # 2026-09-09: was hardcoded 'MLB'
        "matchup": matchup_str,
        "_source": winner.get('_source', 'jerry_reads'),  # 2026-09-09 source tracking
        "game": {
            "away_team": ctx["away_team"],
            "home_team": ctx["home_team"],
            "matchup": matchup_str,
            "commence_time": None,  # play_of_day carries this; Jerry doesn't need it
        },
        "leanDisplay": f"{call} (Jerry {conv}/100)",
        "score": {"total": conv, "source": "jerry_conviction"},
        "confidence": _conviction_tier_for(winner_sport, conv),
        # 2026-09-08 defense-in-depth: if jerry_pick_scrub left a stale
        # "Model recomputed to X" template in short_read pointing to a
        # different pick than what the POTD is actually calling, that
        # text would render as the POTD write-up and confuse users.
        # Root case: 9/8 POTD showed "Model recomputed to Houston +1.5"
        # for a Phillies ML pick. jerry_pick_scrub bug was the primary
        # fix but this belt-and-suspenders check catches any future
        # scrub-template contamination before it hits the narrative.
        # Fall back to leanDisplay in that case; generate_potd_narrative
        # will replace with a real Claude write-up when it next runs.
        "narrative": (
            (winner.get("short_read") or "")
            if "model recomputed to" not in (winner.get("short_read") or "").lower()
            else (winner.get("long_read") or "")
        ) or "",
        "context": {
            "venue": ctx.get("venue"),
            "temperature": ctx.get("temperature"),
            "nrfi_score": ctx.get("nrfi_score"),
            "lean_bet": winner.get("call_market"),
            "jerry_anchored": True,
            "conviction": conv,
        },
        "generatedAt": gd,
        "pipelineGenerated": True,
        "anchor": "jerry_synthesis_v1",
    }
    narrative_line = f"Play of the Day: {ctx['away_team']} @ {ctx['home_team']} | {call} (Jerry {conv})"

    # Resolved BEFORE the dry-run return on purpose. Computed after it, a
    # --dry-run could never reach this line, so the price path would be
    # unexercised by the only safe way to run this script -- which is how a
    # missing column survives for months.
    _potd_price = _potd_odds(winner, gd)
    if _potd_price is None:
        print('  ⚠ POTD has NO price from any source — odds_american '
              'stays NULL rather than assuming -110')
        # ══ 2026-11-09 · AN UNPRICEABLE POTD MUST NOT BE PUBLISHED ══════
        # Leaving odds_american NULL was the honest half of the fix, but
        # the pick still went out. Today it published `Atlanta Hawks ML`
        # with no price from any source, and receipt_invariants then
        # REFUSED its own receipt -- "a graded play with no price is
        # priced at a guess". So the app showed a POTD that by our own
        # rule could never be recorded or graded.
        #
        # play_of_day_multi_sport already applies this rule at selection
        # ("skip NBA 'Atlanta Hawks ML': ML with no stored price, cannot
        # be the POTD") and had published a PRICED alternative, NFL BUF
        # ML at -175 from close_away_ml. This writer runs later in
        # mlb_pipeline.yml, so it overwrote a priced POTD with an
        # unpriceable one -- two writers, two rules, last one wins
        # (feedback_three_writers_three_manual_markers).
        #
        # Aborting leaves the priced pick standing, which is strictly
        # better than replacing it with one we cannot grade. A day with no
        # anchor POTD is recoverable; a published play with no price
        # corrupts every ROI figure built on it.
        if not dry_run:
            print('  ⛔ ABORTING the anchor publish: a POTD we cannot price '
                  'cannot be graded. Leaving the existing priced POTD in '
                  'place rather than overwriting it with this one.')
            return
        print('  [DRY] would ABORT rather than publish an unpriced POTD')
    else:
        print(f'  POTD price {_potd_price:+d}')

    if dry_run:
        print(f"  [DRY] would upsert best_bet_{gd} · {narrative_line}")
        return

    # 2026-09-17: PUBLISH-LOCK. Snapshot POTD tier + conviction at
    # publish time. First-publisher-wins semantics via shared
    # publish_lock table (migration 20260917e). Grader honors this
    # lock regardless of later mutations to the live row. Fail-soft.
    try:
        from prop_publish_lock import lock_publish as _lock
        _mkt2 = (winner.get("call_market") or "").lower()
        _source_id = None
        if _mkt2 == "prop":
            # Prop POTD — resolve to mlb_pipeline_props.id via the
            # (player, prop_type, direction) key already on winner.
            _tbl = "mlb_pipeline_props" if winner_sport == "MLB" else "nfl_pipeline_props"
            try:
                _pr = requests.get(
                    f"{SUPABASE_URL}/rest/v1/{_tbl}",
                    headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
                    params={
                        "game_date": f"eq.{gd}",
                        "player_name": f"eq.{winner.get('player_name')}",
                        "prop_type": f"eq.{winner.get('prop_type') or winner.get('call_market')}",
                        "direction": f"eq.{(winner.get('call_side') or '').lower()}",
                        "select": "id", "limit": "1",
                    }, timeout=8,
                )
                _rows = _pr.json() if _pr.status_code == 200 else []
                _source_id = _rows[0]["id"] if _rows else None
            except Exception:
                _source_id = None
        else:
            _source_id = winner.get("game_id")
        if _source_id and _mkt2:
            _lock(winner_sport, _mkt2, _source_id,
                  _conviction_tier_for(winner_sport, conv).upper() if callable(_conviction_tier_for) else "PRIME",
                  conv,
                  "potd")
    except Exception as _e:
        print(f"  ⚠ publish_lock (potd) failed silently: {_e}")

    # Upsert jerry_cache best_bet — actual unique constraint is on cache_key
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/jerry_cache?on_conflict=cache_key",
        headers=H_WRITE,
        json={
            "cache_key": f"best_bet_{gd}",
            "game_id": f"best_bet_{gd}",
            # 2026-09-14: was hardcoded "MLB" — NFL POTDs got filed as MLB
            # in jerry_cache, breaking downstream sport-scoped queries.
            "sport": winner_sport,
            "narrative": narrative_line,
            "data": payload_data,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        },
        timeout=15,
    )
    if r.status_code not in (200, 201, 204):
        print(f"  ⚠ jerry_cache upsert {r.status_code}: {r.text[:200]}")
        return
    print(f"  ✅ jerry_cache best_bet_{gd} anchored to Jerry")

    # Mirror to daily_best_bet_history
    try:
        hr = requests.post(
            f"{SUPABASE_URL}/rest/v1/daily_best_bet_history?on_conflict=bet_date",
            headers=H_WRITE,
            json={
                "bet_date": gd,
                # 2026-09-14: was hardcoded "MLB" — daily_surface_records
                # filed every NFL POTD under sport=MLB in Receipts, and
                # the grader picked the wrong prop table.
                "sport": winner_sport,
                "game": f"{ctx['away_team']} @ {ctx['home_team']}",
                "lean": f"{call} (Jerry {conv}/100)",
                "sweat_score": conv,  # column name preserved; source is now Jerry
                # 2026-10-28: this payload had no price at all, and the live
                # receipt below is built from the same values, so pick_odds
                # was NULL too. See _potd_odds.
                "odds_american": _potd_price,
                "result": "Pending",
            },
            timeout=15,
        )
        if hr.status_code not in (200, 201, 204):
            print(f"  ⚠ history mirror {hr.status_code}: {hr.text[:200]}")
        else:
            print(f"  ✅ daily_best_bet_history mirrored")
            # 2026-09-20 LIVE RECEIPT — written only once the mirror
            # succeeded, off the same values that were just persisted, so
            # the receipt can never describe a POTD that failed to land.
            try:
                from public_receipt import capture as _capture
                from public_receipt import potd_rows as _potd_rows
                _capture(_potd_rows([{
                    'bet_date': gd,
                    'sport': winner_sport,
                    'game': f"{ctx['away_team']} @ {ctx['home_team']}",
                    'lean': f"{call} (Jerry {conv}/100)",
                    'sweat_score': conv,
                    # potd_rows maps this straight to pick_odds
                    'odds_american': _potd_price,
                    'result': 'Pending',
                }]), surface='potd')
            except Exception as _re:
                print(f"  ⚠ live receipt capture (potd) failed: {_re}")
    except Exception as e:
        print(f"  ⚠ history mirror failed: {e}")


#: Anchors that represent a HUMAN decision rather than this script's output.
#: 2026-10-25: the two publish locks below both tested
#: `anchor == 'jerry_synthesis_v1'` — this script's OWN string. A POTD set by
#: set_potd_manual.py carries `anchor='manual_owner_pick'` plus a `_manual`
#: stamp, so it matched neither guard and was invisible to the lock that
#: exists to protect a published headline play. Measured: Andy's ARI +5 POTD
#: was published, then wiped at 14:54Z by a scheduled run of this script,
#: which wrote noPlay=True over it. The narrative field survived because the
#: no-play writer does not set one, leaving daily_best_bet_history holding
#: lean='No Play (discipline pass)' ALONGSIDE the full Arizona write-up — a
#: row that argued for a play it said we did not make.
_MANUAL_ANCHORS = ('manual_owner_pick',)


def _is_manual_potd(data) -> bool:
    """True when this payload records a human POTD decision."""
    if not isinstance(data, dict):
        return False
    if isinstance(data.get('_manual'), dict):
        return True
    return str(data.get('anchor') or '') in _MANUAL_ANCHORS


def _read_potd_payload(gd: str):
    """The stored best_bet payload for `gd`, parsed, or None."""
    try:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/jerry_cache", headers=H_READ,
                         params={"cache_key": f"eq.best_bet_{gd}",
                                 "select": "data,fetched_at"}, timeout=10)
        if r.status_code != 200 or not r.json():
            return None
        d = r.json()[0].get('data') or {}
        if isinstance(d, str):
            import json as _j
            try: d = _j.loads(d)
            except Exception: return None
        return d if isinstance(d, dict) else None
    except Exception as _e:                                    # noqa: BLE001
        print(f"  ⚠ manual-POTD check failed: {_e} — proceeding")
        return None


def _write_no_play(game_date: str, dry_run: bool, reads: list) -> None:
    """Write a 'Jerry passing' payload when no read clears the threshold.
    Preserves the same shape play_of_day used for no-play days
    (top-level noPlay + reason keys)."""
    # A hand-set POTD outranks this script concluding "no play". Without this
    # the engine passing silently deletes a human decision, and because this
    # writer sets no `narrative` the history row is left self-contradictory.
    if not dry_run:
        _ex = _read_potd_payload(game_date)
        if _is_manual_potd(_ex):
            print(f"  🔒 best_bet_{game_date} is a MANUAL POTD "
                  f"({(_ex or {}).get('leanDisplay')!r}) — refusing to "
                  f"overwrite it with noPlay. Clear it by hand to pass.")
            return
    top_conv = max((r.get("conviction") or 0) for r in reads)
    reason = (f"Jerry's highest conviction today is {top_conv} — below the "
              f"POTD threshold. Full slate available; no headline play locked.")
    if dry_run:
        print(f"  [DRY] would upsert best_bet_{game_date} · noPlay=True · {reason}")
        return
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/jerry_cache?on_conflict=cache_key",
        headers=H_WRITE,
        json={
            "cache_key": f"best_bet_{game_date}",
            "game_id": f"best_bet_{game_date}",
            "sport": "MLB",
            "narrative": f"Jerry passing on POTD ({reason})",
            "data": {"noPlay": True, "reason": reason,
                     "anchor": "jerry_synthesis_v1", "generatedAt": game_date},
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        },
        timeout=15,
    )
    if r.status_code in (200, 201, 204):
        print(f"  ✅ POTD marked 'no play' by Jerry (top conv = {top_conv})")
    else:
        print(f"  ⚠ upsert {r.status_code}: {r.text[:200]}")

    # 2026-09-09 DUAL-WRITE FIX. Root fix for POTD source-of-truth
    # disagreement: jerry_cache said noPlay while daily_best_bet_history
    # still had a Marlins entry from earlier pipelineGenerated write.
    # Users saw "no play tonight" on home page but "today's POTD: Marlins"
    # on Receipts. Same drift class as grade_potd.py earlier tonight.
    # Now: when Jerry marks noPlay, also mark history to No Play so all
    # surfaces agree. Non-fatal — jerry_cache is authoritative anyway.
    try:
        hr = requests.patch(
            f"{SUPABASE_URL}/rest/v1/daily_best_bet_history",
            headers=H_WRITE,
            params={"bet_date": f"eq.{game_date}"},
            json={"lean": "No Play (discipline pass)",
                  "result": "No Play"},
            timeout=15,
        )
        if hr.status_code in (200, 204):
            print(f"  ✅ history mirrored to No Play")
        elif hr.status_code == 404:
            pass  # no history row for today — nothing to mirror
        else:
            print(f"  ⚠ history mirror failed {hr.status_code}: {hr.text[:120]}")
    except Exception as e:
        print(f"  ⚠ history mirror exception {e}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--date")
    p.add_argument("--threshold", type=int, default=70)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true",
                   help="Bypass publish lock — overwrites today's POTD "
                        "even if already Jerry-anchored. Admin-only.")
    args = p.parse_args()
    run(game_date=args.date, threshold=args.threshold,
        dry_run=args.dry_run, force=args.force)
