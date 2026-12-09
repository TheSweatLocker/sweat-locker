"""Aggregate daily surface records (2026-08-20).

Nightly job. For each surface (sharp_card, sweat_card, ledger_*, ladder,
dawg_of_day, daily_degen, potd), compute yesterday's:
  - wins / losses / pushes
  - units_bet / units_won (real BFO/book odds where available)
  - pick count

Writes one row per (surface, sport, date) to daily_surface_records.
User caught on 8/20 audit that Sharp Card had NO daily record persisted
anywhere — this closes the gap.

CLI:
  python aggregate_daily_records.py                 # yesterday ET
  python aggregate_daily_records.py --date YYYY-MM-DD
  python aggregate_daily_records.py --backfill 21   # last 21 days
  python aggregate_daily_records.py --dry-run
"""
from __future__ import annotations
import argparse, os, sys, json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import defaultdict

import requests


def _et_shift_dst():
    """UTC->ET offset, DST-correct: 4h in EDT, 5h in EST.

    2026-11-03. This file derived its own day as
    `(now_utc - _et_shift_dst()).date()`. Sweeping every UTC hour of 2026
    shows that disagrees with the true ET date in exactly one hour --
    04:00-04:59 UTC, on 127 days a year (the EST half) -- where it is a DAY
    AHEAD. Outside that hour this change is byte-identical.

    That hour is not idle: mlb_grade_overnight fires at 04:10 UTC and
    mlb_prop_calibration at 04:30 UTC, and the nightly chain the first runs
    includes the graders and the void sweep. A day-ahead date on a grader is
    feedback_window_from_runner_clock_is_a_day_ahead.

    Falls back to the old constant if sweat_dates or tzdata is unavailable,
    so this can never be the reason a job fails.
    """
    try:
        from sweat_dates import et_shift
        return et_shift()
    except Exception:                                        # noqa: BLE001
        import datetime as _d
        return _d.timedelta(hours=4)

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ  = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}


def _et_yesterday() -> str:
    return ((datetime.now(timezone.utc) - _et_shift_dst()).date()
            - timedelta(days=1)).isoformat()


def _american_payout(odds) -> float:
    """1u win payout for American odds. -110 → 0.909, +130 → 1.30."""
    if odds is None: return 0.909
    try: o = int(odds)
    except (TypeError, ValueError): return 0.909
    return (o / 100.0) if o >= 100 else (100.0 / abs(o))


def _grade_side(pp: dict, game: dict) -> str | None:
    """Grade an ML/RL/total pick. Returns W/L/P/None."""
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
        # 2026-09-19: a MISSING run_line/spread result used to fall through
        # to 'L' — `rl == 'home'` is False for an empty string, so an
        # ungraded game silently counted as a loss. Oregon -56.5 on 9/18
        # won 84-0 and was booked as a Loss because ncaaf_game_results
        # .spread_result was NULL (the NCAAF resolver can't match FCS
        # opponents in CFBD). Unknown is not a loss — return None so the
        # pick stays pending and visibly unresolved.
        if not rl:
            # Fall back to deriving it from the score + line when we have
            # both, rather than giving up on data we actually hold.
            hs_, as_2 = game.get('home_score'), game.get('away_score')
            cs = game.get('close_spread')
            if hs_ is None or as_2 is None or cs is None:
                return None
            try: cs = float(cs)
            except (TypeError, ValueError): return None
            margin = (hs_ - as_2) + cs      # >0 means home covered
            if abs(margin) < 0.01: return 'P'
            rl = 'home' if margin > 0 else 'away'
        if picked_home and '+1.5' in label: return 'W' if rl != 'home' else 'L'
        if picked_home: return 'W' if rl == 'home' else 'L'
        if picked_away and '+1.5' in label: return 'W' if rl != 'away' else 'L'
        if picked_away: return 'W' if rl == 'away' else 'L'
    elif m in ('total','over','under'):
        tr = (game.get('total_result') or '').lower()
        if 'over' in label: return 'W' if tr == 'over' else 'L' if tr == 'under' else 'P'
        if 'under' in label: return 'W' if tr == 'under' else 'L' if tr == 'over' else 'P'
    return None


# ─────────────────────────────────────────────────────────────
# SURFACE AGGREGATORS
# ─────────────────────────────────────────────────────────────

# 2026-08-31: Sharp Card sizing cutover date.
# BEFORE this date: use the legacy hardcoded 2u/PRIME + 2u/STRONG map
#   so historical records match what was actually recommended (per user:
#   "historical should stay where it is").
# ON/AFTER this date: use primary_play.recommended_stake (1u default,
#   2u LOCK gate — see game_context.compute_recommended_stake). Uniform
#   sizing that reflects the true published play.
SHARP_STAKE_CUTOVER = '2026-08-31'


def _load_game_results_by_sport(date: str, sport: str) -> dict:
    """Load game_results rows for one sport → matchup-keyed dict for
    downstream Sharp Card grading. Normalizes spread column so grading
    is sport-agnostic downstream."""
    # 2026-09-30: NHL ADDED. It was missing from this map, and `if not table:
    # return {}` below meant every NHL side on the Sharp Card graded as PENDING
    # FOREVER, no matter what was in nhl_game_results. Symptom Andy saw on the
    # morning of 09-30: The Sharp showed 8-0 for 09-29 while nine items shipped,
    # and daily_surface_records held NHL 0-0-0 n=1 — the leg was counted as
    # shipped and never gradeable. NHL went live 09-29, so this was wrong from
    # the sport's first night.
    #
    # The 2026-09-07 multi-sport extension added NFL/NCAAF/NCAAB/NBA here and
    # NHL was simply left out. Same shape as the POTD_SPORTS and PROP_SPORT
    # registries: a per-sport map that has to be edited in lockstep every time a
    # sport ships, with nothing failing loudly when it is not.
    _RESULTS_TABLE = {
        'MLB': 'mlb_game_results', 'NFL': 'nfl_game_results',
        'NCAAF': 'ncaaf_game_results', 'NCAAB': 'ncaab_game_results',
        'NBA': 'nba_game_results', 'NHL': 'nhl_game_results',
    }
    _SPREAD_COL = {
        'MLB': 'run_line_result,total_result,spread_result',
        'NFL': 'spread_result,total_result',
        'NCAAF': 'spread_result,total_result',
        'NCAAB': 'spread_result,total_result',
        'NBA': 'spread_result,total_result',
        'NHL': 'spread_result,total_result',
    }
    # The closing spread column is NOT named the same in every sport: hockey
    # calls it close_puckline. Selecting close_spread against nhl_game_results
    # returns 42703 and the whole fetch fails, so adding the table alone would
    # not have been enough.
    _SPREAD_LINE_COL = {'NHL': 'close_puckline'}
    table = _RESULTS_TABLE.get(sport)
    if not table: return {}
    cols = _SPREAD_COL.get(sport, 'spread_result,total_result')
    line_col = _SPREAD_LINE_COL.get(sport, 'close_spread')
    r = requests.get(f'{SB}/rest/v1/{table}',
        headers=H_READ,
        params={'game_date': f'eq.{date}',
                # close_spread added 2026-09-19 so _grade_side can derive an
                # rl verdict from score+line when the resolver left
                # spread_result/run_line_result NULL, instead of defaulting
                # a real cover to a Loss.
                'select': f'game_id,home_team,away_team,home_score,away_score,'
                          f'home_win,{line_col},{cols}'},
        timeout=15)
    if r.status_code != 200:
        print(f'  [agg_sharp_card] {sport} results fetch failed: {r.status_code} {str(r.text)[:120]}')
        return {}
    by_matchup = {}
    for g in (r.json() if isinstance(r.json(), list) else []):
        # Normalize: alias spread_result → run_line_result so _grade_side
        # works uniformly for both baseball and other sports.
        if sport != 'MLB' and g.get('spread_result') is not None:
            sp = str(g.get('spread_result','')).lower()
            if 'home' in sp and 'covered' in sp:  g['run_line_result'] = 'home'
            elif 'away' in sp and 'covered' in sp: g['run_line_result'] = 'away'
            elif 'push' in sp: g['run_line_result'] = 'push'
        # Alias the sport's spread-line column to close_spread so _grade_side
        # (which derives an rl verdict from score + line when spread_result is
        # NULL) works unchanged for hockey.
        if line_col != 'close_spread' and g.get(line_col) is not None:
            g['close_spread'] = g[line_col]
        key = f"{(g.get('away_team') or '').lower()} @ {(g.get('home_team') or '').lower()}"
        # 2026-09-30: PREFER THE SCORED ROW. This was a bare `by_matchup[key] = g`
        # — last write wins — and nhl_game_results carries DUPLICATE rows for the
        # same game under two id schemes: the numeric NHL id (2026020001, scored)
        # and an 'nhl_YYYYMMDD_Away_Home' slug (home_win NULL). Whichever came
        # last won, so a scored row was being overwritten by an empty skeleton
        # and every NHL side graded PENDING even after nhl_resolve_results had
        # written 5/5 finals.
        #
        # Logged the night before as "inert because _pick_generic_sides already
        # prefers the scored row when deduping" — true there, and wrong here:
        # this loader had no such preference. A duplicate is only harmless in the
        # readers that defend against it.
        existing = by_matchup.get(key)
        if existing is None or (existing.get('home_win') is None
                                and g.get('home_win') is not None):
            by_matchup[key] = g
    return by_matchup


def _load_props_by_sport(date: str, sport: str) -> dict:
    """Load prop rows for one sport → composite-key dict for Sharp Card
    prop grading.

    2026-09-12 PAGINATION FIX. Single-request fetch capped at PostgREST's
    1000-row default; daily prop inventory exceeds that (3173 on 9/11
    MLB). The first 1000 rows (sorted arbitrarily but usually low-id
    SKIP-tier batter props) were the only ones in by_key. Sharp Card
    PRIME pitcher props at higher ids never matched → aggregator
    silently graded 0 props → user saw sharp_card 4-2-1 (sides only)
    with 8 pending props that were actually already Win/Loss in DB.
    Same class of bug as grade_props (fixed 77f138eb). Paginate via
    Range header in 1000-row chunks.
    """
    # 2026-09-30: nhl_pipeline_props added for the same reason NHL was added to
    # _RESULTS_TABLE above — a shipped NHL prop would otherwise be permanently
    # PENDING. Harmless if the table is empty.
    _PROPS_TABLE = {
        'MLB': 'mlb_pipeline_props', 'NFL': 'nfl_pipeline_props',
        'NHL': 'nhl_pipeline_props',
    }
    table = _PROPS_TABLE.get(sport)
    if not table: return {}
    by_key = {}
    _page = 0
    while True:
        _lo = _page * 1000
        _hi = _lo + 999
        r = requests.get(f'{SB}/rest/v1/{table}',
            headers={**H_READ, 'Range-Unit': 'items', 'Range': f'{_lo}-{_hi}'},
            params={'game_date': f'eq.{date}',
                    'select': 'player_name,prop_type,direction,tier,result,book_over_odds,book_under_odds',
                    'order': 'id.asc'},
            timeout=20)
        if r.status_code not in (200, 206):
            print(f'  [agg_sharp_card] {sport} props fetch page {_page} failed: {r.status_code}')
            break
        chunk = r.json() if isinstance(r.json(), list) else []
        for p in chunk:
            pkey = (str(p.get('player_name') or '').lower(),
                    str(p.get('prop_type') or '').lower(),
                    str(p.get('direction') or '').lower())
            by_key[pkey] = p
        if len(chunk) < 1000: break
        _page += 1
        if _page > 20: break  # safety cap
    return by_key


def _card_record_from_receipts(date: str, surface: str) -> list[dict] | None:
    """A curated card's record, counted from public_receipts, not re-graded.

    Parameterized by surface on 2026-12-09. sweat_card had NO aggregator at
    all, so daily_surface_records held zero rows for the dashboard Andy
    curates every day -- only the rolled-up windows in surface_records. The
    counting logic is identical for both cards, so it is shared rather than
    copied; sharp_card's behaviour is unchanged.

    The two surfaces stay SEPARATE rows and are never summed: a play on both
    cards is one wager with two receipts (they differ only in `surface`), so
    pooling them double-counts. Different denominators, different discipline.

    ══ 2026-10-04 · AN IMMUTABLE RECORD CANNOT BE DERIVED FROM A MUTABLE ONE ══
    Andy: "still not seeing all plays from the Sharp yesterday graded, only see
    yesterday record as 3-2 when there was like 17 plays."

    Both halves of that were real:

      public_receipts 10-03   23 rows   NCAAF 13 (7-6) · MLB 7 (5-2) · NHL 3 (2-1)
      daily_surface_records   18 picks  NCAAF 13 (7-6) · MLB 5 (3-2) · NHL ABSENT

    agg_sharp_card re-grades `jerry_cache.sharp_card_{date}.items`. That cache
    row is REGENERATED — by the time this ran, it held 18 items and no NHL at
    all, while the receipts written when the card actually shipped held 23. The
    aggregator was faithfully counting a document that had changed underneath
    it. Nothing was broken in the grading; the SOURCE was wrong.

    (The 3-2 the app showed is the MLB-only row. agg_sharp_card's own comment
    admits this — "App reads MLB row today but can flip to ALL" — so the client
    is reading a per-sport slice as if it were the headline. That part is a
    client change and is NOT fixed here.)

    So this counts receipts instead, and grades nothing. public_receipts is
    append-only, is what the user was actually shown, and is graded by
    grade_public_receipts — which already owns every recovery path including
    the box-score settle. One grading path, one source of truth, and a pick
    that is graded cannot fail to be counted.
    """
    rows, _off = [], 0
    while True:
        _r = requests.get(
            f'{SB}/rest/v1/public_receipts', headers=H_READ, timeout=45,
            params={'select': 'sport,market,pick_label,tier,result,pick_odds',
                    'game_date': f'eq.{date}', 'surface': f'eq.{surface}',
                    'limit': 1000, 'offset': _off})
        if _r.status_code != 200:
            print(f'  ⚠ {surface} receipts read {_r.status_code} — not aggregating')
            return None
        _chunk = _r.json()
        rows += _chunk
        if len(_chunk) < 1000:
            break
        _off += 1000
    if not rows:
        return None
    per_sport: dict = {}
    for rc in rows:
        sport = str(rc.get('sport') or 'MLB').upper()
        b = per_sport.setdefault(sport, {'w': 0, 'l': 0, 'p': 0, 'pending': 0,
                                         'shipped': 0, 'bet': 0.0, 'won': 0.0,
                                         'detail': []})
        b['shipped'] += 1
        res = str(rc.get('result') or '').strip().upper()
        stake = 1.0
        odds = rc.get('pick_odds')
        if res in ('WIN', 'W'):
            b['w'] += 1; b['bet'] += stake; b['won'] += stake * _american_payout(odds)
        elif res in ('LOSS', 'L'):
            b['l'] += 1; b['bet'] += stake; b['won'] -= stake
        elif res in ('PUSH', 'P'):
            b['p'] += 1; b['bet'] += stake
        else:
            # NO_ACTION and ungraded both land here: counted as shipped so the
            # denominator is honest, excluded from W/L so the record is not.
            b['pending'] += 1
        b['detail'].append({'pick': str(rc.get('pick_label'))[:80],
                            'verdict': res or 'PENDING', 'stake': stake,
                            'odds': odds, 'sport': sport,
                            'type': rc.get('market')})
    out = []
    t = {'w': 0, 'l': 0, 'p': 0, 'pending': 0, 'shipped': 0, 'bet': 0.0,
         'won': 0.0, 'detail': []}
    for sport, b in sorted(per_sport.items()):
        out.append({
            'surface': surface, 'sport': sport, 'record_date': date,
            'wins': b['w'], 'losses': b['l'], 'pushes': b['p'],
            'units_bet': round(b['bet'], 2), 'units_won': round(b['won'], 2),
            'pick_count': b['shipped'],
            'detail': {'legs': b['detail'][:400], 'source': 'public_receipts',
                       'pending': b['pending'],
                       'graded': b['w'] + b['l'] + b['p'],
                       'shipped': b['shipped']},
        })
        for k in ('w', 'l', 'p', 'pending', 'shipped'):
            t[k] += b[k]
        t['bet'] += b['bet']; t['won'] += b['won']; t['detail'] += b['detail']
    # ALWAYS emit ALL, even on a single-sport day. The app reads one row for
    # the headline; if ALL only appears on multi-sport days then a one-sport
    # day silently falls back to a per-sport slice and the headline changes
    # meaning without anything looking broken.
    if per_sport:
        out.append({
            'surface': surface, 'sport': 'ALL', 'record_date': date,
            'wins': t['w'], 'losses': t['l'], 'pushes': t['p'],
            'units_bet': round(t['bet'], 2), 'units_won': round(t['won'], 2),
            'pick_count': t['shipped'],
            'detail': {'legs': t['detail'][:400], 'source': 'public_receipts',
                       'pending': t['pending'],
                       'graded': t['w'] + t['l'] + t['p'],
                       'shipped': t['shipped']},
        })
    return out or None


def agg_sharp_card_from_receipts(date: str) -> list[dict] | None:
    """The Sharp (Steam Room slate) record, from receipts."""
    return _card_record_from_receipts(date, 'sharp_card')


def agg_sweat_card_from_receipts(date: str) -> list[dict] | None:
    """Sweat Card (dashboard top-8) record, from receipts.

    2026-12-09: added. aggregate_daily_records had aggregators for
    sharp_card, ledger, ladder, potd, dawg_of_day, daily_degen, ncaaf_card,
    the prop tiers and the transparency surfaces -- and none for sweat_card,
    so `daily_surface_records` held no sweat_card row on any date."""
    return _card_record_from_receipts(date, 'sweat_card')


def agg_sharp_card(date: str) -> list[dict] | None:
    """Sharp Card = items that SHIPPED to users on jerry_cache.sharp_card_YYYY-MM-DD.

    2026-09-05 ROOT-CAUSE FIX (launch-day credibility bug): prior version
    scanned mlb_game_results.primary_play + mlb_pipeline_props BROADLY for
    tier IN PRIME/STRONG. That over-counted by 27% (9/4: 75 graded picks
    vs 59 items actually on the card).

    The jerry_cache.sharp_card_{date} row written by generate_sharp_card.py
    IS the source of truth for what the user saw. Grade only those items.

    2026-09-07 MULTI-SPORT extension: prior version was MLB-only. Once
    NFL Week 1 hit the card (9/10+), NFL items would silently fail to
    grade — Sharp Card record would erode as NFL wins vanished.
    Now dispatches by item.sport, loads results/props per sport, and
    returns MULTIPLE daily_surface_records rows (per-sport + combined ALL).

    Item shape (see generate_sharp_card.py):
      {tier, type ('ml'/'total'/'rl'/'prop'), sport, pick (label),
       odds, units (stake), matchup, player_name?, prop_type?, direction?, line?}

    == 2026-11-16 - ROLLBACK IS NOT SAFE FOR PROP LEGS ==
    That item shape is the OLD one. The measured-cell prop path added on
    2026-11-01 emits `market: 'prop'` with no `type` key, and carries
    player_name but neither prop_type nor direction. This function reads
    `it.get('type')` only (so a prop leg falls out of the dispatch entirely)
    and its prop branch then requires player AND prop_type AND direction.
    Both gates miss the new shape, so reverting the record to this path would
    drop prop legs again by a second mechanism -- see
    feedback_a_record_counted_sides_and_dropped_props. Left unchanged on
    purpose: a half-tolerance here would look like coverage without being it.
    If this is ever re-wired, resolve the leg by its prop id
    (`it['id']` + `it['source_table']`), not by parsing the item.
    """
    # 1. Load the cached items — source of truth
    card = requests.get(f'{SB}/rest/v1/jerry_cache',
        headers=H_READ,
        params={'cache_key': f'eq.sharp_card_{date}', 'select': 'data'},
        timeout=15).json()
    if not (isinstance(card, list) and card):
        return None
    blob = card[0].get('data') or {}
    items = blob.get('items') or []
    if not items:
        return None

    # 2. Group items by sport so we only load results tables we need
    sports_in_card = set()
    for it in items:
        if isinstance(it, dict):
            sport = (it.get('sport') or 'MLB').upper()
            sports_in_card.add(sport)

    # 3. Preload per-sport grading sources
    games_by_sport = {}
    props_by_sport = {}
    for sport in sports_in_card:
        games_by_sport[sport] = _load_game_results_by_sport(date, sport)
        props_by_sport[sport] = _load_props_by_sport(date, sport)

    # Legacy dict names for the original grading loop (default to MLB
    # dicts so the loop below reads them cleanly for backward compat).
    games_by_matchup = games_by_sport.get('MLB', {})
    props_by_key = props_by_sport.get('MLB', {})

    # 4. Grade each item on the card — dispatch by item.sport so NFL/
    # NCAAF items look up in the correct results tables (multi-sport fix).
    # Accumulate per-sport tallies so we can emit one daily_surface_records
    # row per sport plus a combined ALL row for the app hero display.
    per_sport = {}   # sport → {w, l, p_ct, pending, shipped, units_bet, units_won, detail}
    def _bucket(s):
        return per_sport.setdefault(s, {'w':0,'l':0,'p_ct':0,'pending':0,'shipped':0,
                                         'units_bet':0.0,'units_won':0.0,'detail':[]})

    for it in items:
        if not isinstance(it, dict): continue
        item_sport = (it.get('sport') or 'MLB').upper()
        item_type = (it.get('type') or '').lower()
        stake = float(it.get('units') or 1.0)
        odds = it.get('odds')
        verdict = None
        pick_label = it.get('pick') or it.get('pick_label') or '?'
        # 2026-09-12 always count as shipped (was silently dropped when
        # ungraded — user saw The Sharp = 4-2-1 for 9/11 despite shipping
        # 16 items, because 8 of the props were pending grades). Bump
        # shipped BEFORE the continue paths so the total count survives.
        _b = _bucket(item_sport)
        _b['shipped'] += 1

        if item_type in ('ml', 'rl', 'total'):
            matchup = (it.get('matchup') or '').lower()
            games_dict = games_by_sport.get(item_sport, {})
            g = games_dict.get(matchup)
            if not g:
                _b['pending'] += 1  # 2026-09-12 track pending sides too
                _b['detail'].append({'type': item_type, 'pick': pick_label[:80],
                                     'verdict': 'PENDING', 'stake': stake,
                                     'odds': odds, 'sport': item_sport})
                continue
            fake_pp = {'type': item_type, 'label': pick_label}
            verdict = _grade_side(fake_pp, g)
        elif item_type == 'prop':
            player = it.get('player_name')
            ptype = it.get('prop_type')
            direction = it.get('direction')
            if not (player and ptype and direction):
                # Fallback — parse label like "Luis Castillo Under 15.5 OUTS"
                lbl = pick_label
                for ptype_upper, ptype_lc in [('KS','ks'), ('OUTS','outs'), ('ER','er'),
                                               ('HA','ha'), ('BB','bb'), ('HITS','hits')]:
                    if lbl.upper().endswith(f' {ptype_upper}'):
                        parts = lbl.rsplit(' ', 3)
                        if len(parts) >= 4:
                            player = ' '.join(parts[:-3])
                            direction = parts[-3].lower()
                            ptype = f'{ptype_lc}_{direction}'
                            break
            if not (player and ptype and direction):
                _b['pending'] += 1  # untagged prop → still shipped, mark pending
                _b['detail'].append({'type': item_type, 'pick': pick_label[:80],
                                     'verdict': 'PENDING', 'stake': stake,
                                     'odds': odds, 'sport': item_sport})
                continue
            pkey = (str(player).lower(), str(ptype).lower(), str(direction).lower())
            props_dict = props_by_sport.get(item_sport, {})
            pr = props_dict.get(pkey)
            if not pr or pr.get('result') is None:
                # 2026-09-12 ungraded prop = pending, not silently dropped.
                # Was root cause of "The Sharp 4-2-1" bug — 8 props still
                # awaiting pitcher-line grades vanished from the display.
                _b['pending'] += 1
                _b['detail'].append({'type': item_type, 'pick': pick_label[:80],
                                     'verdict': 'PENDING', 'stake': stake,
                                     'odds': odds, 'sport': item_sport})
                continue
            res_c = (pr.get('result') or '').upper()
            if res_c in ('WIN', 'W'): verdict = 'W'
            elif res_c in ('LOSS', 'L'): verdict = 'L'
            elif res_c in ('PUSH', 'P'): verdict = 'P'

        if verdict is None:
            _b['pending'] += 1
            _b['detail'].append({'type': item_type, 'pick': pick_label[:80],
                                 'verdict': 'PENDING', 'stake': stake,
                                 'odds': odds, 'sport': item_sport})
            continue
        _b['units_bet'] += stake
        payout = _american_payout(odds)
        if verdict == 'W': _b['w'] += 1; _b['units_won'] += stake * payout
        elif verdict == 'L': _b['l'] += 1; _b['units_won'] -= stake
        elif verdict == 'P': _b['p_ct'] += 1
        _b['detail'].append({'type': item_type, 'pick': pick_label[:80],
                            'verdict': verdict, 'stake': stake, 'odds': odds,
                            'sport': item_sport})

    if not per_sport: return None

    # 5. Emit one row per sport with data, plus a combined ALL row so the
    # app can show a single unified Sharp Card record OR filter per sport.
    rows = []
    all_w = all_l = all_p = all_pending = all_shipped = 0
    all_bet = all_won = 0.0
    all_detail = []
    for sport, b in per_sport.items():
        # 2026-09-12: emit row when ANY items shipped (graded OR pending).
        # Previously required at least one graded outcome, which suppressed
        # the whole day-row when all items were still pending — user saw
        # nothing under Sharp Card until first grade landed.
        if b['shipped'] == 0: continue
        rows.append({
            'surface':'sharp_card','sport':sport,'record_date':date,
            'wins':b['w'],'losses':b['l'],'pushes':b['p_ct'],
            'units_bet':round(b['units_bet'],2),
            'units_won':round(b['units_won'],2),
            # 2026-09-12: pick_count = total SHIPPED (incl. pending) so app
            # can render "4-2-1 · 8 pending" honestly. Consumers that need
            # only graded count use w+l+p directly.
            'pick_count':b['shipped'],
            # 2026-09-24: cap raised 50 -> 400. These legs are not decoration;
            # split_sharp_card_record.py derives the card's sides/props
            # breakdown from them, so a truncated day silently breaks the
            # arithmetic on the user-facing record. 2026-09-04 shipped 57
            # items, stored 50, and the epoch breakdown came up exactly 7
            # picks short of its own headline. 400 clears the largest day we
            # have ever shipped by a wide margin.
            'detail':{'legs':b['detail'][:400], 'source':'jerry_cache.sharp_card',
                       'pending':b['pending'], 'graded':b['w']+b['l']+b['p_ct'],
                       'shipped':b['shipped']},
        })
        all_w += b['w']; all_l += b['l']; all_p += b['p_ct']
        all_pending += b['pending']; all_shipped += b['shipped']
        all_bet += b['units_bet']; all_won += b['units_won']
        all_detail.extend(b['detail'])

    # Combined ALL row (only if multi-sport). App reads MLB row today but
    # can flip to ALL for the true combined figure once NFL/NCAAF ship.
    if len(per_sport) > 1:
        rows.append({
            'surface':'sharp_card','sport':'ALL','record_date':date,
            'wins':all_w,'losses':all_l,'pushes':all_p,
            'units_bet':round(all_bet,2),
            'units_won':round(all_won,2),
            # 2026-09-12: pick_count = total SHIPPED for the ALL row too.
            'pick_count':all_shipped,
            'detail':{'legs':all_detail[:400], 'source':'jerry_cache.sharp_card',
                       'sports_included': sorted(per_sport.keys()),
                       'pending':all_pending, 'graded':all_w+all_l+all_p,
                       'shipped':all_shipped},
        })
    return rows


def agg_ledger(date: str) -> list[dict]:
    """Ledger — one record per kind (chalk_parlay, teased_*).

    2026-08-22: read from ledger_SNAPSHOTS not ledger_suggestions.
    Snapshots is the graded persistent table (result + unit_pnl written
    by grade_ledger_snapshots.py). Suggestions is the pre-game combo
    proposals — never graded, so agg was always returning empty.

    2026-09-05 ROOT-CAUSE FIX: multiple ledger_snapshots rows exist per
    (date, kind) — one per cron cycle (morning, afternoon, imminent).
    Prior version summed ALL snapshots per kind → 4 chalk_parlay
    snapshots became 4-0 record (n=4). User only ever saw ONE
    chalk_parlay on the app (rank=1 from ledger_suggestions). Real
    record was 1-0 (n=1), not 4-0. Same pattern for teasers.

    Fix: dedup by (kind) keeping only the LATEST snapshotted_at row per
    kind — that mirrors what shipped to users on the ledger tab (which
    reads the latest ledger_suggestions). One snapshot per kind per date.
    """
    rows = requests.get(f'{SB}/rest/v1/ledger_snapshots',
        headers=H_READ,
        params={'game_date': f'eq.{date}',
                'result': 'not.is.null',
                'select': 'kind,result,legs,combined_odds,unit_pnl,snapshotted_at'},
        timeout=15).json()
    if not isinstance(rows, list) or not rows: return []
    # Dedup by kind — keep the LATEST snapshotted_at per kind
    latest_by_kind: dict = {}
    for r in rows:
        k = (r.get('kind') or 'unknown').replace('_combo', '')
        cur = latest_by_kind.get(k)
        ts = r.get('snapshotted_at') or ''
        if cur is None or (ts and ts > (cur.get('snapshotted_at') or '')):
            latest_by_kind[k] = r
    rows = list(latest_by_kind.values())
    # 2026-08-22: collapse by kind so we get ONE record per ledger surface
    # per date (chalk_parlay, teased_spreads, teased_totals, etc), even
    # when multiple snapshots exist for the same kind on one day.
    from collections import defaultdict as _dd
    by_kind = _dd(lambda: {'w': 0, 'l': 0, 'p': 0, 'units_bet': 0.0,
                            'units_won': 0.0, 'legs_all': []})
    for r in rows:
        v = (r.get('result') or '').upper()
        if v not in ('W','L','P'): continue
        stake = 1.0
        odds = r.get('combined_odds')
        pnl = r.get('unit_pnl')
        if pnl is None:
            pnl = stake * _american_payout(odds) if v == 'W' else -stake if v == 'L' else 0
        kind = r.get('kind','unknown').replace('_combo','')
        agg = by_kind[kind]
        agg['units_bet'] += stake
        agg['units_won'] += float(pnl)
        if v == 'W': agg['w'] += 1
        elif v == 'L': agg['l'] += 1
        else: agg['p'] += 1
        agg['legs_all'].append({'legs': r.get('legs') or [], 'odds': odds, 'result': v})

    out = []
    for kind, agg in by_kind.items():
        out.append({
            'surface': f'ledger_{kind}', 'sport': 'MLB', 'record_date': date,
            'wins': agg['w'], 'losses': agg['l'], 'pushes': agg['p'],
            'units_bet': round(agg['units_bet'], 2),
            'units_won': round(agg['units_won'], 2),
            'pick_count': agg['w'] + agg['l'] + agg['p'],
            'detail': {'combos': agg['legs_all']},
        })
    return out


def agg_ladder(date: str) -> dict | None:
    """Ladder — one rung per day."""
    rows = requests.get(f'{SB}/rest/v1/ladder_rung',
        headers=H_READ,
        params={'game_date': f'eq.{date}',
                'select': 'sport,result,pick_side,odds_american,market'},
        timeout=15).json()
    if not isinstance(rows, list) or not rows: return None
    total = defaultdict(lambda: {'w':0,'l':0,'p':0,'units_bet':0.0,'units_won':0.0,'detail':[]})
    for r in rows:
        v = (r.get('result') or '').upper()
        if v not in ('W','L','P','WIN','LOSS','PUSH'): continue
        v = v[:1]
        sport = r.get('sport') or 'MLB'
        stake = 1.0
        odds = r.get('odds_american')
        total[sport]['units_bet'] += stake
        if v == 'W': total[sport]['w']+=1; total[sport]['units_won'] += stake * _american_payout(odds)
        elif v == 'L': total[sport]['l']+=1; total[sport]['units_won'] -= stake
        elif v == 'P': total[sport]['p']+=1
        total[sport]['detail'].append({'pick':r.get('pick_side'),'market':r.get('market'),'verdict':v,'odds':odds})
    if not total: return None
    # Combine into one 'ALL' sport summary + emit
    all_w = sum(s['w'] for s in total.values())
    all_l = sum(s['l'] for s in total.values())
    all_p = sum(s['p'] for s in total.values())
    all_bet = sum(s['units_bet'] for s in total.values())
    all_won = sum(s['units_won'] for s in total.values())
    return {'surface':'ladder','sport':'ALL','record_date':date,
            'wins':all_w,'losses':all_l,'pushes':all_p,
            'units_bet':round(all_bet,2),'units_won':round(all_won,2),
            'pick_count':all_w+all_l+all_p,
            'detail':{sp: v['detail'] for sp, v in total.items()}}


def agg_potd(date: str) -> dict | None:
    # 2026-08-23 fix: POTD data lives in daily_best_bet_history, NOT the
    # long-deprecated play_of_the_day table (404). This agg had been
    # silently returning None for months — POTD never appeared in
    # daily_surface_records. Now reads the correct table + immutable
    # snapshot pattern (has created_at + resolved_at, no updated_at).
    r = requests.get(f'{SB}/rest/v1/daily_best_bet_history',
        headers=H_READ,
        params={'bet_date': f'eq.{date}', 'select': '*',
                'order': 'created_at.desc', 'limit': '1'},
        timeout=10)
    if r.status_code != 200: return None
    rows = r.json()
    if not rows: return None
    row = rows[0]
    # 2026-09-14: was `.upper()[:1]` — mapped "Pending" → "P" and silently
    # classified un-graded rows as pushes. Explicit word-map so only real
    # Win/Loss/Push land in the record; "no-pick", "No Play", "Pending"
    # all correctly return None.
    _v_raw = (row.get('result') or '').strip().upper()
    v = {'WIN': 'W', 'LOSS': 'L', 'PUSH': 'P',
         'W': 'W', 'L': 'L', 'P': 'P'}.get(_v_raw)
    if v not in ('W','L','P'): return None
    stake = 2.0
    odds = row.get('odds_american') or row.get('odds')
    units_won = stake * _american_payout(odds) if v == 'W' else -stake if v == 'L' else 0
    return {'surface':'potd','sport':row.get('sport') or 'MLB','record_date':date,
            'wins':1 if v=='W' else 0,'losses':1 if v=='L' else 0,'pushes':1 if v=='P' else 0,
            'units_bet':stake,'units_won':round(units_won,2),'pick_count':1,
            'detail':{'pick':row.get('lean') or row.get('game'),'tier':row.get('sweat_score'),'odds':odds}}


def agg_dawg_of_day(date: str) -> dict | None:
    r = requests.get(f'{SB}/rest/v1/daily_dawg',
        headers=H_READ,
        params={'game_date': f'eq.{date}', 'select': '*', 'limit': '1'},
        timeout=10)
    if r.status_code != 200: return None
    rows = r.json()
    if not rows: return None
    row = rows[0]
    # 2026-09-14: was `.upper()[:1]` — mapped "Pending" → "P" and silently
    # classified un-graded rows as pushes. Explicit word-map so only real
    # Win/Loss/Push land in the record; "no-pick", "No Play", "Pending"
    # all correctly return None.
    _v_raw = (row.get('result') or '').strip().upper()
    v = {'WIN': 'W', 'LOSS': 'L', 'PUSH': 'P',
         'W': 'W', 'L': 'L', 'P': 'P'}.get(_v_raw)
    if v not in ('W','L','P'): return None
    stake = 1.0
    odds = row.get('odds')  # dawg has +100 to +250 range
    units_won = stake * _american_payout(odds) if v == 'W' else -stake if v == 'L' else 0
    return {'surface':'dawg_of_day','sport':'MLB','record_date':date,
            'wins':1 if v=='W' else 0,'losses':1 if v=='L' else 0,'pushes':1 if v=='P' else 0,
            'units_bet':stake,'units_won':round(units_won,2),'pick_count':1,
            'detail':{'team':row.get('team'),'odds':odds}}


def agg_daily_degen(date: str) -> dict | None:
    r = requests.get(f'{SB}/rest/v1/daily_degen',
        headers=H_READ,
        params={'game_date': f'eq.{date}', 'select': '*', 'limit': '1'},
        timeout=10)
    if r.status_code != 200: return None
    rows = r.json()
    if not rows: return None
    row = rows[0]
    # 2026-09-14: was `.upper()[:1]` — mapped "Pending" → "P" and silently
    # classified un-graded rows as pushes. Explicit word-map so only real
    # Win/Loss/Push land in the record; "no-pick", "No Play", "Pending"
    # all correctly return None.
    _v_raw = (row.get('result') or '').strip().upper()
    v = {'WIN': 'W', 'LOSS': 'L', 'PUSH': 'P',
         'W': 'W', 'L': 'L', 'P': 'P'}.get(_v_raw)
    if v not in ('W','L','P'): return None
    stake = 1.0
    # Combined parlay odds — approximate from legs if not stored
    payout_est = 3.5  # 3-leg parlay typical combined payout
    units_won = stake * payout_est if v == 'W' else -stake if v == 'L' else 0
    return {'surface':'daily_degen','sport':'MULTI','record_date':date,
            'wins':1 if v=='W' else 0,'losses':1 if v=='L' else 0,'pushes':1 if v=='P' else 0,
            'units_bet':stake,'units_won':round(units_won,2),'pick_count':1,
            'detail':{'legs':row.get('legs') or [],'combined_est_payout':payout_est}}


def agg_split(date: str) -> list[dict]:
    """Split — grades sharp-signal flags against game outcomes.

    2026-08-22: builds a historical record for the Split sub-tab so users
    can see if triple-confirmed / confirmed / lean signals actually cash
    when surfaced. Prior: Split showed live signals but no track record —
    users had no way to gauge signal reliability.

    Grades each SHARP_MOVE_* flag by comparing the sharp side against
    the actual market winner (ml/rl/total from mlb_game_results). One
    record per tier level: split_sharp_triple, split_sharp_confirmed,
    split_sharp_lean. -110 assumed vig.
    """
    # 2026-08-22: filter by first_seen_at instead of classified_at.
    # classified_at gets refreshed whenever the classifier reruns, so an
    # 8/21 flag re-classified on 8/22 would be counted on 8/22 not 8/21.
    # first_seen_at is when the movement was detected — the honest date.
    # Multiple filters on same column require PostgREST's and=(...) syntax
    # since dict keys can't repeat.
    and_filter = (f'(classification.like.SHARP_MOVE_*,'
                  f'first_seen_at.gte.{date}T00:00:00,'
                  f'first_seen_at.lt.{date}T23:59:59)')
    r = requests.get(f'{SB}/rest/v1/line_movement_flags',
        headers=H_READ,
        params={'select': 'game_id,sport,market,side,classification',
                'and': and_filter},
        timeout=15).json()
    if not isinstance(r, list) or not r: return []

    # Pull results for these games (MLB only for now; extend as other sports
    # accumulate line-movement history).
    mlb_gids = list({f['game_id'] for f in r if f.get('sport') == 'MLB'})
    if not mlb_gids: return []
    ids_csv = ','.join(f'"{g}"' for g in mlb_gids)
    res = requests.get(f'{SB}/rest/v1/mlb_game_results',
        headers=H_READ,
        params={'game_id': f'in.({ids_csv})',
                'select': 'game_id,home_score,away_score,close_spread,close_total'},
        timeout=15).json()
    res_by_gid = {row['game_id']: row for row in (res if isinstance(res, list) else [])}

    def _sharp_side_won(flag: dict) -> str | None:
        """Return 'W' if the sharp side won its market, 'L' if lost, None if push/unresolved."""
        g = res_by_gid.get(flag['game_id'])
        if not g: return None
        hs, as_ = g.get('home_score'), g.get('away_score')
        if hs is None or as_ is None: return None
        market = str(flag.get('market') or '').lower()
        side = str(flag.get('side') or '').lower()
        if market == 'ml':
            if hs > as_: winner = 'home'
            elif as_ > hs: winner = 'away'
            else: return None
            return 'W' if side == winner else 'L'
        if market == 'rl':
            cs = g.get('close_spread')
            if cs is None: return None
            try: cs = float(cs)
            except: return None
            margin = hs - as_ + cs
            if abs(margin) < 0.01: return None
            home_covers = margin > 0
            return 'W' if (side == 'home' and home_covers) or (side == 'away' and not home_covers) else 'L'
        if market == 'total':
            ct = g.get('close_total')
            if ct is None: return None
            try: ct = float(ct)
            except: return None
            total = hs + as_
            if abs(total - ct) < 0.01: return None
            went_over = total > ct
            return 'W' if (side == 'over' and went_over) or (side == 'under' and not went_over) else 'L'
        return None

    # Bucket by classification tier
    tier_agg = defaultdict(lambda: {'w': 0, 'l': 0})
    for flag in r:
        result = _sharp_side_won(flag)
        if result not in ('W', 'L'): continue
        cls = str(flag.get('classification') or '')
        if 'TRIPLE_CONFIRMED' in cls: bucket = 'triple'
        elif '_CONFIRMED' in cls:      bucket = 'confirmed'
        elif '_LEAN' in cls:           bucket = 'lean'
        else: continue
        tier_agg[bucket][result.lower()] += 1

    # 2026-08-31: quarantine LEAN + CONFIRMED tier buckets. 30d audit
    # showed both hit below breakeven (LEAN 34%, CONFIRMED 42%) and the
    # ensemble + app already stopped surfacing them. Aggregator was
    # still writing daily rows though — keeps polluting the records
    # ledger with signals users no longer see. Only TRIPLE aggregates.
    _PUBLISHED_BUCKETS = {'triple'}

    out = []
    for bucket, agg in tier_agg.items():
        if bucket not in _PUBLISHED_BUCKETS:
            continue
        w, l = agg['w'], agg['l']
        stake = 1.0
        # -110 standard vig (Split signals are always +/-110 range for
        # ML/RL/Total sharp side; approximation for units math)
        units_won = round((w * (100/110)) - l, 2) if (w or l) else 0
        out.append({
            'surface': f'split_sharp_{bucket}', 'sport': 'MLB', 'record_date': date,
            'wins': w, 'losses': l, 'pushes': 0,
            'units_bet': float(w + l), 'units_won': units_won,
            'pick_count': w + l,
            'detail': {'tier': bucket, 'assumed_odds': -110},
        })
    return out


def agg_ncaaf_card(date: str) -> dict | None:
    """NCAAF picks graded (2026-08-30). Reads ncaaf_game_context.primary_play
    + ncaaf_game_results outcomes. Only PRIME/STRONG/LEAN counted.
    Flat -110 payout since NCAAF ctx doesn't store per-side ML close yet.
    """
    ctx = requests.get(f'{SB}/rest/v1/ncaaf_game_context',
        headers=H_READ,
        params={'game_date': f'eq.{date}', 'primary_play': 'not.is.null',
                'select': 'game_id,primary_play'}, timeout=15).json()
    if not (isinstance(ctx, list) and ctx): return None
    gids = ",".join(g['game_id'] for g in ctx if g.get('game_id'))
    if not gids: return None
    res = requests.get(f'{SB}/rest/v1/ncaaf_game_results',
        headers=H_READ,
        params={'game_id': f'in.({gids})',
                'select': 'game_id,home_win,spread_result,total_result'}, timeout=15).json()
    res_map = {r['game_id']: r for r in (res if isinstance(res, list) else []) if r.get('game_id')}

    w = l = p = 0; units_bet = 0.0; units_won = 0.0; detail = []
    for c in ctx:
        pp = c.get('primary_play') or {}
        tier = (pp.get('tier') or '').upper()
        if tier not in ('PRIME', 'STRONG', 'LEAN'): continue
        r = res_map.get(c['game_id'])
        if not r: continue
        ptype = (pp.get('type') or '').lower()
        side  = (pp.get('side') or '').upper()
        v = None
        if ptype == 'ml':
            hw = r.get('home_win')
            if hw is None: continue
            v = 'W' if ((side == 'HOME' and hw) or (side == 'AWAY' and not hw)) else 'L'
        elif ptype in ('rl', 'spread'):
            sr = (r.get('spread_result') or '').lower()
            if sr == 'push': v = 'P'
            elif sr == 'home_covered': v = 'W' if side == 'HOME' else 'L'
            elif sr == 'away_covered': v = 'W' if side == 'AWAY' else 'L'
            else: continue
        elif ptype == 'total':
            tr = (r.get('total_result') or '').lower()
            if tr == 'push': v = 'P'
            elif tr == 'over':  v = 'W' if side == 'OVER' else 'L'
            elif tr == 'under': v = 'W' if side == 'UNDER' else 'L'
            else: continue
        else: continue
        stake = 2.0 if tier in ('PRIME', 'STRONG') else 1.0
        units_bet += stake
        if v == 'W': w += 1; units_won += stake * _american_payout(-110)
        elif v == 'L': l += 1; units_won -= stake
        elif v == 'P': p += 1
        detail.append({'pick': pp.get('label'), 'tier': tier, 'verdict': v, 'stake': stake})

    if not detail: return None
    return {'surface': 'ncaaf_card', 'sport': 'NCAAF', 'record_date': date,
            'wins': w, 'losses': l, 'pushes': p,
            'units_bet': round(units_bet, 2), 'units_won': round(units_won, 2),
            'pick_count': w + l + p,
            'detail': {'legs': detail[:50]}}


def agg_prop_by_tier(date: str) -> list:
    """2026-09-09: dedicated per-tier prop track records.

    Root fix for the "Receipts shows LEAN props 0-0" bug. The existing
    'prop' surface record only counted PRIMES that made the Sharp Card.
    LEAN props are graded (mlb_pipeline_props.result populates) but no
    aggregator was rolling them into daily_surface_records → Receipts
    LEAN row stayed 0-0 forever despite 250+ graded LEAN props/week.

    Emits one record per (tier, sport) pair. Tiers: PRIME, STRONG, LEAN,
    COVERAGE. Only tiers with ≥1 graded pick emit a record. Uses flat
    -110 payout as a proxy since prop odds vary widely per player.

    2026-09-12: added NFL now that resolve_nfl_props.py + ESPN box-score
    grader populate nfl_pipeline_props.result. Andy spec — every prop
    Prop Jerry shipped for a graded game needs to land on Receipts.
    NCAAF intentionally excluded (per feedback_college_sports_no_props
    policy: no college props anywhere).
    """
    out = []
    for sport, table in [
        ('MLB', 'mlb_pipeline_props'),
        ('NFL', 'nfl_pipeline_props'),
    ]:
        r = requests.get(f'{SB}/rest/v1/{table}',
            headers=H_READ,
            params={'game_date': f'eq.{date}',
                    'result': 'in.(Win,Loss,Push,win,loss,push)',
                    'select': 'tier,result,refit_conviction,tier',
                    'limit': '2000'},
            timeout=15)
        rows = r.json() if r.status_code == 200 else []
        if not (isinstance(rows, list) and rows):
            continue
        by_tier: dict = {}
        for row in rows:
            t = (row.get('tier') or '').upper()
            if t not in ('PRIME', 'STRONG', 'LEAN', 'COVERAGE'):
                continue
            res = (row.get('result') or '').upper()[:1]
            if res not in ('W', 'L', 'P'):
                continue
            b = by_tier.setdefault(t, {'w':0,'l':0,'p':0})
            if res == 'W': b['w'] += 1
            elif res == 'L': b['l'] += 1
            else: b['p'] += 1
        for tier, d in by_tier.items():
            n = d['w'] + d['l']
            if n == 0:
                continue
            # Stake mapping: PRIME/STRONG = 2u (Sharp Card sizing), LEAN/COVERAGE = 1u
            stake = 2.0 if tier in ('PRIME', 'STRONG') else 1.0
            units_bet = stake * (d['w'] + d['l'] + d['p'])
            payout = _american_payout(-110)  # flat -110 proxy
            units_won = round(stake * (d['w'] * payout - d['l']), 2)
            out.append({
                'surface': f'prop_{tier.lower()}',
                'sport': sport,
                'record_date': date,
                'wins': d['w'], 'losses': d['l'], 'pushes': d['p'],
                'units_bet': round(units_bet, 2),
                'units_won': units_won,
                'pick_count': d['w'] + d['l'] + d['p'],
                'detail': {'tier': tier, 'stake_per': stake, 'payout_assumed': '-110'},
            })
    return out


def agg_side_transparency(date: str) -> list[dict]:
    """2026-09-12: PASS-count transparency stat per Andy spec.

    Existing surface records count only Wins/Losses/Pushes on shipped
    picks. A PASS'd game (call_market='pass') isn't a bet so shouldn't
    affect W-L — but hiding the pass count makes the record look
    cherry-picked ("we only showed 6 games all week!").

    This aggregator counts per (sport, date):
      - shipped   = jerry_reads rows with call_market in {ml,spread,rl,total}
      - passed    = jerry_reads rows with call_market='pass'
      - pct_shipped = shipped / (shipped + passed)

    Writes to daily_surface_records with surface=<sport-lower>_transparency
    and detail = {shipped, passed, pct_shipped, note}. App renders
    "NFL Week 2: 15 shipped calls, 12 passed, 7-5 on shipped" from this.

    Sport scope: MLB, NFL, NCAAF. NBA/NHL/NCAAB will populate when
    their slates run.
    """
    out = []
    for sport in ('MLB', 'NFL', 'NCAAF'):
        r = requests.get(f'{SB}/rest/v1/jerry_reads',
            headers=H_READ,
            params={'sport': f'eq.{sport}', 'game_date': f'eq.{date}',
                    'select': 'call_market'},
            timeout=15)
        if r.status_code != 200: continue
        rows = r.json() if isinstance(r.json(), list) else []
        if not rows: continue
        shipped = sum(1 for r_ in rows
                      if str(r_.get('call_market') or '').lower()
                      in ('ml', 'spread', 'rl', 'total'))
        passed = sum(1 for r_ in rows
                     if str(r_.get('call_market') or '').lower() == 'pass')
        total = shipped + passed
        if total == 0: continue
        out.append({
            'surface': f'{sport.lower()}_transparency',
            'sport': sport,
            'record_date': date,
            'wins': 0, 'losses': 0, 'pushes': 0,
            'units_bet': 0.0, 'units_won': 0.0,
            'pick_count': total,
            'detail': {
                'shipped': shipped,
                'passed': passed,
                'pct_shipped': round(shipped / total, 3) if total else None,
                'note': (
                    f'{sport} {date}: {shipped} shipped calls, {passed} passed '
                    f'({int(100*shipped/total) if total else 0}% shipped)'
                ),
            },
        })
    return out


def agg_split_antipublic(date: str) -> list[dict] | None:
    """The Split · Anti-Public sub-lens (2026-09-09).

    A pick qualifies as "anti-public" when public tickets (bets_pct) heavily
    favor ONE side (≥ 70%) BUT sharp money (handle_pct) is on the OTHER
    side (≤ 40% on the public side = ≥ 60% on the anti-public side).
    Signal: the market is siding with the money, not the tickets.

    Grade the anti-public (sharp) side against actual market winner.
    Records under surface='split_antipublic'. -110 vig assumed.

    Multi-sport per game_context table. Handles ml/spread/total markets.
    """
    from collections import defaultdict as _dd
    SPORT_CTX = {
        'MLB':   ('mlb_game_context',   'mlb_game_results'),
        'NFL':   ('nfl_game_context',   'nfl_game_results'),
        'NCAAF': ('ncaaf_game_context', 'ncaaf_game_results'),
        'NBA':   ('nba_game_context',   'nba_game_results'),
        'NCAAB': ('ncaab_game_context', 'ncaab_game_results'),
        'NHL':   ('nhl_game_context',   'nhl_game_results'),
    }
    out_records: list[dict] = []
    for sport, (ctx_tbl, res_tbl) in SPORT_CTX.items():
        try:
            r = requests.get(
                f'{SB}/rest/v1/{ctx_tbl}',
                headers=H_READ,
                params={'game_date': f'eq.{date}',
                        'splits_summary': 'not.is.null',
                        'select': 'game_id,home_team,away_team,splits_summary'},
                timeout=15)
            rows = r.json() if r.status_code == 200 else []
        except Exception:
            continue
        if not rows:
            continue

        # Pull results in bulk
        gids = [row['game_id'] for row in rows]
        ids_csv = ','.join(f'"{g}"' for g in gids)
        try:
            res_r = requests.get(
                f'{SB}/rest/v1/{res_tbl}',
                headers=H_READ,
                params={'game_id': f'in.({ids_csv})',
                        'select': 'game_id,home_score,away_score,close_spread,close_total'},
                timeout=15)
            res_by_gid = {r['game_id']: r for r in (res_r.json() or [])
                          if isinstance(r, dict) and r.get('game_id')}
        except Exception:
            res_by_gid = {}

        agg = {'w': 0, 'l': 0, 'p': 0}
        for row in rows:
            ss = row.get('splits_summary') or {}
            if not isinstance(ss, dict):
                continue
            res = res_by_gid.get(row['game_id']) or {}
            hs = res.get('home_score'); as_ = res.get('away_score')
            if hs is None or as_ is None:
                continue

            for market in ('ml', 'spread', 'total'):
                mkt_data = ss.get(market) or {}
                if not isinstance(mkt_data, dict): continue
                # Detect anti-public: any side with bets_pct >= 70 AND handle_pct
                # on that side <= 40 (money on OTHER side by 30+pp divergence)
                for public_side in list(mkt_data.keys()):
                    side_data = mkt_data.get(public_side)
                    if not isinstance(side_data, dict): continue
                    bets = side_data.get('bets_pct_avg')
                    handle = side_data.get('handle_pct_avg')
                    if bets is None or handle is None: continue
                    try:
                        bets_f = float(bets); handle_f = float(handle)
                    except (TypeError, ValueError): continue
                    if bets_f < 70 or handle_f > 40: continue
                    # Anti-public trigger — sharp side is the OPPOSITE
                    sharp_side = ('AWAY' if public_side == 'HOME'
                                  else 'HOME' if public_side == 'AWAY'
                                  else 'UNDER' if public_side == 'OVER'
                                  else 'OVER' if public_side == 'UNDER'
                                  else None)
                    if sharp_side is None: continue
                    # Grade sharp side against actual result
                    result = _grade_side_by_market(market, sharp_side, hs, as_,
                                          res.get('close_spread'), res.get('close_total'))
                    if result not in ('W','L','P'): continue
                    if result == 'P': agg['p'] += 1
                    else: agg[result.lower()] += 1

        if agg['w'] + agg['l'] + agg['p'] == 0:
            continue
        w, l, p = agg['w'], agg['l'], agg['p']
        stake = 1.0
        units_won = round((w * (100/110)) - l, 2) if (w or l) else 0
        out_records.append({
            'surface': 'split_antipublic',
            'sport': sport,
            'record_date': date,
            'wins': w, 'losses': l, 'pushes': p,
            'units_bet': float(w + l + p) * stake,
            'units_won': units_won,
            'pick_count': w + l + p,
            'detail': {'lens': 'anti_public', 'triggers': 'bets_pct>=70 & handle_pct<=40',
                       'assumed_odds': -110},
        })
    return out_records or None


def _grade_side_by_market(market: str, sharp_side: str, hs: int, as_: int,
                 close_spread, close_total) -> str | None:
    """Grade a sharp side (HOME/AWAY/OVER/UNDER) against final result.
    Returns 'W' | 'L' | 'P' | None (unresolved).

    2026-09-10 RENAMED from `_grade_side` — the original _grade_side at
    line 56 has signature (pp: dict, game: dict) used by agg_sharp_card.
    Same-name collision meant this def shadowed the original, breaking
    every agg_sharp_card call with TypeError since I shipped this 9/9.
    Fix: rename this to _grade_side_by_market so both coexist.
    """
    m = str(market or '').lower()
    ss = str(sharp_side or '').upper()
    if m == 'ml':
        if hs > as_: return 'W' if ss == 'HOME' else 'L'
        if as_ > hs: return 'W' if ss == 'AWAY' else 'L'
        return None  # regular-season MLB rare tie
    if m == 'spread':
        if close_spread is None: return None
        try: cs = float(close_spread)
        except (TypeError, ValueError): return None
        margin = hs - as_ + cs
        if abs(margin) < 0.01: return 'P'
        home_covers = margin > 0
        return 'W' if (ss == 'HOME' and home_covers) or (ss == 'AWAY' and not home_covers) else 'L'
    if m == 'total':
        if close_total is None: return None
        try: ct = float(close_total)
        except (TypeError, ValueError): return None
        total = hs + as_
        if abs(total - ct) < 0.01: return 'P'
        went_over = total > ct
        return 'W' if (ss == 'OVER' and went_over) or (ss == 'UNDER' and not went_over) else 'L'
    return None


AGGREGATORS = [
    # 2026-10-04: counted from public_receipts, not re-graded from the
    # jerry_cache row — that cache is regenerated, and on 10-03 it had shrunk
    # to 18 items with no NHL while the receipts written when the card shipped
    # held 23. agg_sharp_card is kept below for reference and rollback; it is
    # no longer the source of the record.
    ('sharp_card', agg_sharp_card_from_receipts),
    # 2026-12-09: the Sweat Card had no daily aggregator at all. Same
    # counting path as sharp_card, separate row -- never summed with it.
    ('sweat_card', agg_sweat_card_from_receipts),
    ('ledger', agg_ledger),        # returns LIST
    ('ladder', agg_ladder),
    ('potd', agg_potd),
    ('dawg_of_day', agg_dawg_of_day),
    ('daily_degen', agg_daily_degen),
    ('split', agg_split),          # returns LIST — 2026-08-22
    ('split_antipublic', agg_split_antipublic),  # 2026-09-09 — Anti-Public sub-lens
    ('ncaaf_card', agg_ncaaf_card), # 2026-08-30 — NCAAF picks graded
    ('prop_by_tier', agg_prop_by_tier), # 2026-09-09 — per-tier prop records
    ('side_transparency', agg_side_transparency), # 2026-09-12 — PASS-count transparency
]


def write_record(rec: dict, dry_run: bool = False) -> None:
    if dry_run:
        icon = '✓' if rec['units_won'] > 0 else '✗' if rec['units_won'] < 0 else '='
        print(f'  {icon} {rec["surface"]:22s} {rec["sport"]:5s} {rec["wins"]}-{rec["losses"]}-{rec["pushes"]} units {rec["units_won"]:+.2f}u [DRY]')
        return
    # 2026-08-22: delete-then-insert to keep this idempotent. Table has no
    # unique constraint on (surface, sport, record_date) so repeated cron
    # runs would otherwise stack duplicate rows and inflate the record.
    # Delete existing row for the key, then insert fresh — simpler than
    # a PATCH+POST dance and keeps computed_at reflecting the latest run.
    try:
        del_url = (f'{SB}/rest/v1/daily_surface_records'
                   f'?surface=eq.{rec["surface"]}'
                   f'&sport=eq.{rec["sport"]}'
                   f'&record_date=eq.{rec["record_date"]}')
        requests.delete(del_url, headers=H_WRITE, timeout=10)
    except Exception:
        pass  # best-effort — insert will still work, may just create dup
    payload = {**rec, 'computed_at': datetime.now(timezone.utc).isoformat()}
    r = requests.post(f'{SB}/rest/v1/daily_surface_records',
        headers=H_WRITE, json=payload, timeout=10)
    if r.status_code not in (200, 201, 204):
        print(f'    ✗ write failed {r.status_code}: {r.text[:120]}')
        return
    icon = '✓' if rec['units_won'] > 0 else '✗' if rec['units_won'] < 0 else '='
    print(f'  {icon} {rec["surface"]:22s} {rec["sport"]:5s} {rec["wins"]}-{rec["losses"]}-{rec["pushes"]} units {rec["units_won"]:+.2f}u')


def run_date(date: str, dry_run: bool = False) -> int:
    print(f'\n=== aggregate_daily_records · {date} · dry={dry_run} ===')
    total = 0
    for name, fn in AGGREGATORS:
        try:
            result = fn(date)
        except Exception as e:
            print(f'  ⚠ {name}: {type(e).__name__}: {e}')
            continue
        if result is None: continue
        if isinstance(result, list):
            for r in result:
                write_record(r, dry_run=dry_run); total += 1
        else:
            write_record(result, dry_run=dry_run); total += 1
    return total


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--date', help='YYYY-MM-DD (default: yesterday ET)')
    p.add_argument('--backfill', type=int, help='Backfill last N days')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()

    if args.backfill:
        end = datetime.strptime(args.date, '%Y-%m-%d').date() if args.date else \
              (datetime.now(timezone.utc) - _et_shift_dst()).date() - timedelta(days=1)
        total = 0
        for i in range(args.backfill):
            d = (end - timedelta(days=i)).isoformat()
            total += run_date(d, dry_run=args.dry_run)
        print(f'\ntotal records written: {total}')
    else:
        d = args.date or _et_yesterday()
        n = run_date(d, dry_run=args.dry_run)
        print(f'\n{n} records written')


if __name__ == '__main__':
    main()
