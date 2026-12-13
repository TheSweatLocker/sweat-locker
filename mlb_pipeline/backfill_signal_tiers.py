"""Backfill signal_registry tiers from actual predictive power (2026-08-16).

For EVERY row in signal_sources, replay the last N days of resolved MLB
games: apply the condition_expr + side_expr, grade the picked side
against the actual outcome, compute hit rate + sample size. Assign a
tier based on evidence + write to signal_registry.

Tiering rule:
  VALIDATED     — n >= 50 AND hit_rate >= 55.0%  (proven edge, real n)
  DISCOVERY     — n >= 15 AND hit_rate >= 52.4%  (positive edge, thin n)
  UNVALIDATED   — n <  15  OR (n < 50 AND positive edge)
  ANTI_VALIDATED— n >= 25 AND hit_rate <= 48.0%  (proven fade — invert or drop)

The ensemble scorer reads these tiers via signal_registry.recommended_weight
and edge_weight() → real weights instead of the UNVALIDATED 0.20 floor.

Handler-based signals (split/scenario/external_pick) are skipped — they
already carry their own hit rates in their respective source tables.

CLI:
  python backfill_signal_tiers.py --days 60
  python backfill_signal_tiers.py --days 60 --dry-run
  python backfill_signal_tiers.py --days 60 --signal-key home_pitcher_on_heater  (single)
"""
from __future__ import annotations
import argparse, os, sys, json, math
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from collections import defaultdict

import requests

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

# 2026-10-11: one definition of "has this signal earned a tier", shared
# with refit_signal_registry, and one measured table of per-side base
# rates, shared with the scorer. Three copies of the flat 55%/47% rule
# existed before today and all three were side-blind.
try:
    from refit_signal_registry import _tier_for
    from ensemble_scorer import side_baseline as _side_baseline
except Exception:                                          # noqa: BLE001
    _tier_for = None
    _side_baseline = lambda *_a, **_k: None                # noqa: E731
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

from signal_expr import evaluate_bool, evaluate_str, AttrDict

# Handler classes skipped (they have their own historical hit rates elsewhere)
HANDLER_CLASSES = {'split', 'scenario', 'external_pick'}


def fetch_signals(sport: str = 'MLB') -> list[dict]:
    r = requests.get(f'{SB}/rest/v1/signal_sources',
                     headers=H_READ,
                     params={'select': '*', 'sport': f'eq.{sport}', 'enabled': 'eq.true'},
                     timeout=15)
    return r.json() if r.status_code == 200 else []


# Sport → (context_table, results_table)
# == 2026-11-16 - 'NBA' WAS MISSING, SO --sport NBA READ THE MLB TABLES ==
# SPORT_TABLES.get(sport, SPORT_TABLES['MLB']) means an absent key is not an
# error, it is a silent substitution. `--sport NBA` replayed 67 NBA
# signal_sources against mlb_game_context, matched nothing, and fell through
# to the "no games" branch below -- which SEEDED ALL 67 NBA SIGNALS AS
# UNVALIDATED weight 0.3, overwriting whatever refit_signal_registry had
# correctly computed earlier in the same pipeline. The NBA registry being
# 73-of-88 UNVALIDATED was this missing key, not the evidence.
# [[feedback_absent_key_makes_a_gate_dead]]
SPORT_TABLES = {
    'MLB':   ('mlb_game_context',   'mlb_game_results'),
    'NFL':   ('nfl_game_context',   'nfl_game_results'),
    'NCAAF': ('ncaaf_game_context', 'ncaaf_game_results'),
    'NCAAB': ('ncaab_game_context', 'ncaab_game_results'),
    'NHL':   ('nhl_game_context',   'nhl_game_results'),
    'NBA':   ('nba_game_context',   'nba_game_results'),
}

#: Sports whose context and results tables DO NOT share a game_id space.
#: NCAAB ctx is a 32-hex hash while its results key is
#: 'ncaab_20270307_Arizona_Houston'; NFL ctx is a hash while its results key
#: is '20270110_TB_NO'. An id join returns 0 of 683 and 0 of 133, and zero
#: rows read is a wiring error, not a finding. These bridge on the teams and
#: the date instead. [[feedback_join_on_resolved_names_not_a_composed_key]]
NAME_JOIN_SPORTS = {'NCAAB', 'NFL'}

#: Diagnostics from the last fetch so run() can tell an off-day from a broken
#: join. Seeding UNVALIDATED priors on a wiring error is how good tiers die.
LAST_FETCH = {'ctx_in_window': 0, 'joined': 0, 'strategy': None}

#: Measured per-market breakeven, mirroring refit_signal_registry's
#: _MARKET_BE_FALLBACK. A flat -110 (0.5238) is ~6 points light on a
#: moneyline, which is the whole of the favourite-bias mechanism.
_BE_FALLBACK = {'ml': 0.5833, 'rl': 0.5238, 'total': 0.5238}


def _norm_team(v) -> str:
    import re as _re
    return _re.sub(r'[^a-z0-9]', '', str(v or '').lower())


def _amer_to_be(odds):
    """Breakeven win rate implied by American odds, as a fraction."""
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if o == 0:
        return None
    return (-o) / ((-o) + 100.0) if o < 0 else 100.0 / (o + 100.0)


def fetch_games_with_results(days: int, sport: str = 'MLB') -> list[dict]:
    """Pull sport-appropriate game_context joined with results for window."""
    if sport == 'UFC':
        return fetch_ufc_fights(days)

    if sport not in SPORT_TABLES:
        raise SystemExit(f'no context/results tables registered for '
                         f'{sport!r} - add it to SPORT_TABLES rather '
                         f'than silently replaying another sport')
    ctx_table, res_table = SPORT_TABLES[sport]
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()

    ctx_rows = []
    for off in range(0, 10000, 1000):
        r = requests.get(
            f'{SB}/rest/v1/{ctx_table}'
            f'?game_date=gte.{cutoff}&game_date=lte.{yesterday}'
            f'&select=*&limit=1000&offset={off}',
            headers=H_READ, timeout=30)
        chunk = r.json() if r.status_code == 200 else []
        ctx_rows += chunk
        if len(chunk) < 1000: break

    results_rows = []
    for off in range(0, 10000, 1000):
        r = requests.get(
            f'{SB}/rest/v1/{res_table}'
            f'?game_date=gte.{cutoff}&game_date=lte.{yesterday}'
            f'&select=game_id,game_date,home_team,away_team,home_score,'
            f'away_score,close_home_ml,close_away_ml'
            f'&limit=1000&offset={off}',
            headers=H_READ, timeout=30)
        chunk = r.json() if r.status_code == 200 else []
        results_rows += chunk
        if len(chunk) < 1000: break

    def _attach(c, r):
        try:
            c['_home_score'] = int(r['home_score'])
            c['_away_score'] = int(r['away_score'])
        except (TypeError, ValueError, KeyError):
            return False
        # Carry the PRICE the side actually took, so the tier bar can be the
        # breakeven of that price instead of a flat -110 on a moneyline.
        for k in ('close_home_ml', 'close_away_ml'):
            if c.get(k) is None and r.get(k) is not None:
                c[k] = r[k]
        return True

    out = []
    by_id = {str(r['game_id']): r for r in results_rows}
    for c in ctx_rows:
        r = by_id.get(str(c.get('game_id')))
        if r and _attach(c, r):
            out.append(c)
    strategy = 'game_id'

    # == 2026-11-16 - AN ID JOIN ACROSS TWO ID SPACES RETURNS ZERO ==========
    # NCAAB matched 0 of 683 and NFL 0 of 133, because the results key is a
    # composed string while the context key is a hash. Both sports then fell
    # into the "no games" branch and had every signal seeded UNVALIDATED.
    # [[feedback_zero_rows_is_a_wiring_error]]
    if ctx_rows and (sport in NAME_JOIN_SPORTS
                     or len(out) < 0.2 * len(ctx_rows)):
        from collections import defaultdict as _dd
        byname = _dd(list)
        for r in results_rows:
            byname[(_norm_team(r.get('away_team')),
                    _norm_team(r.get('home_team')))].append(r)
        bridged = []
        for c in ctx_rows:
            cands = byname.get((_norm_team(c.get('away_team')),
                                _norm_team(c.get('home_team'))))
            if not cands:
                continue
            cd = str(c.get('game_date'))[:10]
            best, bd = None, None
            for r in cands:
                try:
                    d = (date.fromisoformat(str(r['game_date'])[:10])
                         - date.fromisoformat(cd)).days
                except Exception:
                    continue
                if bd is None or abs(d) < abs(bd):
                    bd, best = d, r
            # +/-1 day only. A results row two days out is a DIFFERENT meeting
            # of the same two teams, not this game.
            if best is not None and abs(bd) <= 1 and _attach(c, best):
                bridged.append(c)
        if len(bridged) > len(out):
            print(f'  join: game_id matched {len(out)}/{len(ctx_rows)}; '
                  f'name+date bridge matched {len(bridged)} - using the bridge')
            out, strategy = bridged, 'name+date'

    LAST_FETCH.update({'ctx_in_window': len(ctx_rows), 'joined': len(out),
                       'strategy': strategy})
    if ctx_rows:
        print(f'  join[{strategy}]: {len(out)}/{len(ctx_rows)} context rows '
              f'matched a graded result ({len(results_rows)} results read)')
    return out


try:
    import ufc_asof_rates as _asof
except Exception:                                   # pragma: no cover
    _asof = None


def fetch_ufc_fights(days: int) -> list[dict]:
    """Pull graded UFC fights + enrich each fight with fighter stats
    (SLpM, str_def, td_acc/def, etc.) so signal_sources referencing
    ctx.slpm_a / ctx.str_def_b etc. can fire during backfill.

    Rate columns are AS-OF the fight date (ufc_asof_rates); only record and
    physical columns come from the ufc_fighter_stats snapshot. See the note
    in the enrichment loop."""
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    rows = []
    for off in range(0, 10000, 1000):
        r = requests.get(
            f'{SB}/rest/v1/ufc_picks'
            f'?event_date=gte.{cutoff}&graded_at=not.is.null'
            f'&select=*&limit=1000&offset={off}',
            headers=H_READ, timeout=30)
        chunk = r.json() if r.status_code == 200 else []
        rows += chunk
        if len(chunk) < 1000: break

    # Bulk-fetch ALL fighter stats once — much faster than per-game HTTP
    fighter_stats: dict[str, dict] = {}
    try:
        for off in range(0, 5000, 1000):
            r = requests.get(f'{SB}/rest/v1/ufc_fighter_stats'
                             '?select=fighter_name,total_wins,total_losses,'
                             'total_draws,wins_by_dec,finishing_rate,reach,height,stance'
                             f'&limit=1000&offset={off}',
                             headers=H_READ, timeout=30)
            chunk = r.json() if r.status_code == 200 else []
            for f in chunk:
                key = str(f.get('fighter_name') or '').strip().lower()
                if key: fighter_stats[key] = f
            if len(chunk) < 1000: break
    except Exception:
        pass

    def _lookup_by_name(name: str) -> dict:
        if not name: return {}
        n = name.strip().lower()
        if n in fighter_stats: return fighter_stats[n]
        # Fallback: match by last name
        last = n.split(' ')[-1]
        for k, v in fighter_stats.items():
            if k.endswith(' ' + last): return v
        return {}

    # Enrich each fight with fighter A/B stats + normalize _winner
    out = []
    for c in rows:
        winner = c.get('winner_actual')
        if not winner: continue
        # ══ 2026-10-21 · THIS COMPARED A SIDE CODE TO A NAME ══
        # ufc_picks.winner_actual holds 'a' / 'b', NOT a fighter name —
        # measured across all 140 graded rows: 65 'a', 75 'b', and ZERO
        # matching fighter_a by name. So the equality was false on every row
        # and _winner was 'B' for all 140 fights.
        #
        # What that produced, live in signal_registry with WEIGHT 0.50:
        #     ufc_pipeline_pick_b  100.0%  n=20  edge +47.6  DISCOVERY
        #     ufc_pipeline_pick_a    0.0%  n=24  edge -52.4
        # A fabricated perfect signal and its mirror, and 65 of 140 fights
        # (46%) graded backwards — every one where A actually won.
        #
        # Same trap as feedback_a_name_check_needs_the_right_row, and the same
        # one that made a throwaway audit report "0-95 at exactly 0.0%" this
        # morning. A 0% or 100% rate on a binary outcome is a wiring error
        # until proven otherwise.
        #
        # Accepts the side code and a name, and returns None rather than
        # guessing when it is neither - an ungradeable row must not silently
        # become a loss for side A.
        _w = str(winner).strip().lower()
        _na = str(c.get('fighter_a') or '').strip().lower()
        _nb = str(c.get('fighter_b') or '').strip().lower()
        if _w in ('a', _na) and _na:
            c['_winner'] = 'A'
        elif _w in ('b', _nb) and _nb:
            c['_winner'] = 'B'
        elif _w == 'a':
            c['_winner'] = 'A'
        elif _w == 'b':
            c['_winner'] = 'B'
        else:
            continue          # draw / no_contest / unrecognised - not gradeable
        # ══ 2026-12-12 · RATES COME FROM THE AS-OF PATH, NOT THE SNAPSHOT ══
        #
        # This function tiers HISTORICAL fights, so reading rates from
        # ufc_fighter_stats was the worst version of B29: every fight was
        # scored with stats that already contain that fight's result. The
        # leak is measured, not assumed - on 1,524-row ledgers the winner's
        # snapshot str_acc runs +0.935 pp above the loser's (t=+4.76) and
        # total_wins +1.204, purely because winning is what moved the
        # column. Six of the seven live UFC signal_sources read rate keys
        # (ufc_striking_edge_a/_b, ufc_str_def_a/_b, ufc_td_edge_a/_b), so
        # any hit_rate they recorded here would have been fitted on the
        # outcome. They currently hold hit_rate_pct=None / sample_n=None,
        # so nothing published off this - this change lands BEFORE the
        # first backfill rather than retracting a number after it.
        #
        # rates_pct(), not the raw fractions: those conditions are written
        # on the snapshot's 0-100 scale (`ctx.str_def_a >= 60`), and a
        # fraction there is unreachable, not merely wrong.
        #
        # rates_for_name REFUSES an ambiguous name rather than guessing.
        # _lookup_by_name's `k.endswith(' ' + last)` fallback did guess, and
        # ufc_fighter_stats holds two Kopylovs. On a refusal the declared
        # DEFAULTS are used and _asof_prior_* is 0, so a caller can gate.
        #
        # STILL LEAKED, deliberately left for a separate change: the
        # ufc_5rd_conditioning_a condition sums total_wins+total_losses,
        # which is a CURRENT record and so counts the graded fight itself.
        # _asof_prior_a/_b below is the correct as-of fight count for it to
        # read instead; rewriting a live signal_sources row is its own
        # change. Tracked as B40.
        _when = str(c.get('event_date') or '')[:10]
        for suffix, name in (('a', c.get('fighter_a')), ('b', c.get('fighter_b'))):
            fs = _lookup_by_name(name)
            for k, v in fs.items():
                if k == 'fighter_name': continue
                c[f'{k}_{suffix}'] = v
            if _asof is None:
                continue
            _r, _n = (_asof.rates_for_name(name, _when)
                      if (name and _when) else (None, 0))
            if _r is None:
                _r, _n = dict(_asof.DEFAULTS), 0
            for k, v in _asof.rates_pct(_r).items():
                c[f'{k}_{suffix}'] = v
            c[f'_asof_prior_{suffix}'] = _n
            # no as-of source exists for sub_avg; declare the default
            # rather than reach back into the snapshot for one column
            c[f'sub_avg_{suffix}'] = _asof.DEFAULTS.get('sub_avg', 0.3)
        out.append(c)

    # ══ 2026-12-12 · fight_order == 1 IS THE CARD OPENER, NOT THE MAIN ══
    #
    # ufc_card_scraper_v3 line ~166 already documents this: "ESPN returns
    # fights in prelim->main event order, so i==0 is the OPENER not the main
    # event ... main event is the LAST fight", and ufc_score_card writes
    # fight_order as `i + 1`. So the MAIN EVENT IS max(fight_order), and the
    # ufc_5rd_conditioning_a condition's `ctx.fight_order == 1` selected the
    # 3-round opener -- the one bout on the card that can never go 5.
    #
    # Measured over 400 days (191 graded fights, 22 events): the old
    # condition fired 1 time total, and 0 times on an actual main event.
    # That is a dead signal wearing a live one's name.
    #
    # There is no scheduled-rounds column to read instead. ufc_picks has no
    # such field, and p_round_4 / p_round_5 are NOT a proxy -- they are
    # non-zero on 199 of 211 rows, because the round model puts mass in
    # rounds 4-5 on 3-round fights too (it measures 30.2% against a 44.1%
    # baseline, so this is that pathology showing up, not a rounds flag).
    #
    # condition_expr is evaluated one row at a time and cannot see the rest
    # of the card, so the card-relative fact has to be precomputed here.
    # Gaps in the numbering from re-scrape renumbering (documented in
    # generate_ufc_fight_synthesis ~line 369) do not matter: max() is still
    # the last fight as long as the last fight is present.
    _max_order: dict = {}
    for c in out:
        _ev, _fo = c.get('event_date'), c.get('fight_order')
        if _ev is None or _fo is None:
            continue
        if _fo > _max_order.get(_ev, -1):
            _max_order[_ev] = _fo
    for c in out:
        _ev, _fo = c.get('event_date'), c.get('fight_order')
        c['_is_main_event'] = bool(
            _ev is not None and _fo is not None
            and _fo == _max_order.get(_ev))
    return out


#: == 2026-11-16 - `close_spread` CARRIES TWO OPPOSITE CONVENTIONS =========
#: Measured by correlating each sport's ctx.close_spread against the actual
#: home margin (home_score - away_score) over every joined graded game:
#:
#:     NFL     n=147  corr +0.598  mean  +0.88   HOME MARGIN (+ = home fav)
#:     NCAAF   n=771  corr -0.771  mean -10.24   home line   (- = home fav)
#:     NCAAB   n=481  corr -0.755  mean -13.17   home line
#:     NBA     n=204  corr -0.560  mean  -0.86   home line
#:     NHL     n=325  corr -0.233  mean  -0.33   home line
#:
#: grade_side below does `adjusted = margin + line`, which is correct ONLY
#: for the home-line convention. For NFL it inverted every spread grade, and
#: the error is not even a constant bias -- for a home favourite it marks a
#: cover whenever home loses by less than the line (far too generous), and
#: for a home dog it demands home WIN by the line (far too harsh). So it
#: scrambled rather than shifted.
#:
#: What it cost: nfl_home_spread_edge was recorded at 15.8% (n=38) and
#: nfl_away_spread_edge_v3 at 17.8% (n=45). An independent replay of the
#: same conditions against the same finals, grading on the measured
#: convention, gives 36.4% (16/44) and 50.0% (27/54). Both had been written
#: ANTI_VALIDATED, and ensemble_scorer auto-flips any ANTI signal with
#: n>=25 and hr<=0.47 AND PROMOTES IT TO VALIDATED -- so a scrambled grade
#: was about to ship as an ~84% ATS signal at full weight.
#:
#: NOT fixed by negating close_spread at the fetch: the NFL condition_exprs
#: are written against the home-margin convention and read the column
#: directly (nfl_home_spread_edge is `(v4_spread - close_spread) >= 2.0`,
#: and v4_spread is home-margin too), so flipping the column would break
#: the conditions while fixing the grade. The convention is declared here
#: instead, so a sport has to say which one it uses.
#: [[feedback_one_column_two_side_conventions]]
#: [[feedback_check_which_side_a_column_indexes]]
#: [[feedback_magnitude_cannot_express_a_side]]
SPREAD_IS_HOME_MARGIN = {'NFL'}


def _home_line(ctx: dict, sport: str | None) -> float | None:
    """ctx.close_spread normalised to the HOME LINE (negative = home fav)."""
    try:
        v = float(ctx.get('close_spread'))
    except (TypeError, ValueError):
        return None
    return -v if str(sport or '').upper() in SPREAD_IS_HOME_MARGIN else v


def grade_side(side: str, ctx: dict, sport: str | None = None) -> str | None:
    """Grade a candidate side against the game result. Returns 'W'|'L'|'P'|None."""
    # UFC fight candidates use _winner ('A'|'B')
    if side in ('FIGHTER_A_ML', 'FIGHTER_B_ML'):
        winner = ctx.get('_winner')
        if winner is None: return None
        want = 'A' if side == 'FIGHTER_A_ML' else 'B'
        return 'W' if winner == want else 'L'

    hs = ctx.get('_home_score')
    as_ = ctx.get('_away_score')
    if hs is None or as_ is None:
        return None
    total = hs + as_
    home_won = hs > as_
    away_won = as_ > hs

    if side == 'HOME_ML':
        return 'W' if home_won else 'L' if away_won else 'P'
    if side == 'AWAY_ML':
        return 'W' if away_won else 'L' if home_won else 'P'
    if side == 'HOME_RL':
        # HOME -1.5 covers if margin > 1.5, i.e. home wins by 2+
        margin = hs - as_
        line = _home_line(ctx, sport)
        if line is None: line = -1.5
        adjusted = margin + line  # home gets `line` (negative if favored)
        if adjusted > 0: return 'W'
        if adjusted < 0: return 'L'
        return 'P'
    if side == 'AWAY_RL':
        margin = as_ - hs
        _hl = _home_line(ctx, sport)
        line = 1.5 if _hl is None else -_hl   # away's line = -home_line
        adjusted = margin + line
        if adjusted > 0: return 'W'
        if adjusted < 0: return 'L'
        return 'P'
    if side == 'OVER':
        try: line = float(ctx.get('close_total') or 0)
        except (TypeError, ValueError): return None
        if line == 0: return None
        if abs(total - line) < 0.01: return 'P'
        return 'W' if total > line else 'L'
    if side == 'UNDER':
        try: line = float(ctx.get('close_total') or 0)
        except (TypeError, ValueError): return None
        if line == 0: return None
        if abs(total - line) < 0.01: return 'P'
        return 'W' if total < line else 'L'
    return None


def backfill_signal(source: dict, games: list[dict]) -> dict:
    """Run one signal against all games, return {n, w, l, p, hit_rate, tier}."""
    cls = source.get('class', '')
    if cls in HANDLER_CLASSES:
        return {'skipped': True, 'reason': f'handler class {cls}'}

    condition = source.get('condition_expr', '')
    side_expr = source.get('side_expr', '')
    if not condition or not side_expr:
        return {'skipped': True, 'reason': 'missing expr'}

    w = l = p = 0
    fires = 0
    blind_sum = 0.0
    blind_n = 0
    be_sum = 0.0
    be_n = 0
    mkt_n = defaultdict(int)
    _sport = source.get('sport')
    for game in games:
        ctx_attr = AttrDict(game)
        if not evaluate_bool(condition, ctx_attr):
            continue
        fires += 1
        side = evaluate_str(side_expr, ctx_attr)
        if not side:
            continue
        result = grade_side(side, game, _sport)
        if result == 'W': w += 1
        elif result == 'L': l += 1
        elif result == 'P': p += 1
        # What a BLIND bet on the same side would have returned. See the
        # tier block below for why this is needed.
        if result in ('W', 'L'):
            _s = str(side).upper()
            _mkt = ('ml' if _s.endswith('_ML')
                    else 'rl' if _s.endswith('_RL') else None)
            if _mkt:
                mkt_n[_mkt] += 1
                _b = _side_baseline(_sport, _mkt, _s)
                if _b is not None:
                    blind_sum += _b
                    blind_n += 1
                # == 2026-11-16 - THE BAR IS THE PRICE, NOT A FLAT -110 =====
                # _tier_for already accepts a price-aware `be_frac` and
                # refit_signal_registry has passed one since 10-29. THIS
                # caller never did, so every moneyline signal was judged
                # against 0.5238 -- ~6 points light. NCAAB OFF_RATING_GAP sat
                # VALIDATED on hit 78.08% vs a 58.57% side baseline, a
                # +19.5pp "edge" that is pure favourite bias: the same input
                # is 49.2% ATS. A favourite detector scored +19.5pp and got
                # promoted. [[feedback_flat_110_inflates_every_ml_figure]]
                if _mkt == 'ml':
                    _col = ('close_home_ml' if _s.startswith('HOME')
                            else 'close_away_ml')
                    _be = _amer_to_be(game.get(_col))
                    if _be is not None:
                        be_sum += _be
                        be_n += 1

    n_dec = w + l  # exclude pushes from hit rate math
    hit_rate = round(100 * w / n_dec, 1) if n_dec else None

    # ══ 2026-10-11 · THIS TIER LADDER WAS SIDE-BLIND TOO ══
    # >=55% earned VALIDATED whatever side the signal backs. NCAAF home
    # wins 58.9% of moneylines and covers 51.6% ATS, so a home signal
    # collected the base rate as if it were edge. Today this stamped
    # ncaaf_home_underdog_bark VALIDATED at 56.9% on n=51 — +5.3pp over
    # its own side against a 2SE of ±14, i.e. nothing — while an
    # independent audit of its ACTUAL firings had it at 23.5%, the worst
    # signal on the board.
    #
    # Third place this same defect lived: edge_weight's benchmark
    # (fe806500), refit_signal_registry's thresholds (584be7c8), and here.
    # _tier_for is IMPORTED rather than reimplemented so a fourth copy
    # cannot drift away again.
    #
    # NOTE the two measurements answer different questions and both are
    # kept: this replays condition_expr over every resolved game (what the
    # signal WOULD have said), while audit_football_signals counts what it
    # actually contributed in _ensemble_sources. Replay has more n;
    # firings reflect what reached production. They should agree, and
    # where they do not that gap is itself the finding.
    blind = (blind_sum / blind_n) if blind_n >= max(10, int(n_dec * 0.8)) else None
    # ══ 2026-10-29 · A FLAT-52.4 "EDGE" IS NOT AN EDGE OVER ITS OWN SIDE ══
    # The fallback was `hit_rate - 52.4`, i.e. the flat -110 breakeven, which
    # is wrong twice over. It is not a DIRECTION control at all -- a home-ML
    # signal at 56% scored +3.6 "edge" while a blind home ML bet already
    # returns 53.5-57.6% by sport -- and 52.4 is not even the right
    # breakeven for a moneyline, where the real bar is 56-58%
    # (feedback_flat_110_inflates_every_ml_figure).
    #
    # So an uncontrolled row published a positive edge_pp that read exactly
    # like a measured one. edge_pp is now NULL when there is no baseline,
    # and baseline_pct is written beside it, so the pair always comes from
    # ONE computation and NULL unambiguously means "flat rule, no control".
    #
    # Mattered because this writer runs AFTER refit_signal_registry in
    # mlb_pipeline (step 1466 vs 692) and upserts the same (signal_name,
    # sport) key. A merge-duplicates upsert leaves columns it omits intact,
    # so it was replacing the refit's hit_rate/tier/weight while leaving the
    # refit's baseline_pct behind it -- a MISMATCHED pair, one half from
    # each system (feedback_a_pair_needs_same_measure_and_scale).
    edge_pp = (round(hit_rate - blind * 100, 1)
               if (hit_rate is not None and blind is not None)
               else None)
    if n_dec < 15 or hit_rate is None:
        tier = 'UNVALIDATED'
    elif _tier_for is not None:
        # Same 80% coverage bar refit uses: a breakeven computed from a
        # fifth of the firings is not this signal's breakeven. Falls back to
        # the measured per-market median, still far closer than a flat -110.
        if be_n >= max(10, int(n_dec * 0.8)):
            be_frac = be_sum / be_n
        else:
            _dom = max(mkt_n.items(), key=lambda z: z[1])[0] if mkt_n else ''
            be_frac = _BE_FALLBACK.get(_dom)
        tier = _tier_for(n_dec, hit_rate / 100.0, blind, be_frac)
    else:
        # Import failed — fall back to the original flat ladder rather
        # than crash a nightly job. Side-blind, and noisy by design.
        print('  ⚠ _tier_for unavailable — using the legacy flat ladder')
        if n_dec >= 25 and hit_rate <= 48.0:   tier = 'ANTI_VALIDATED'
        elif n_dec >= 50 and hit_rate >= 55.0: tier = 'VALIDATED'
        elif hit_rate >= 52.4:                 tier = 'DISCOVERY'
        else:                                  tier = 'UNVALIDATED'

    weight = {'VALIDATED': 1.0, 'DISCOVERY': 0.5,
              'UNVALIDATED': 0.3, 'ANTI_VALIDATED': 0.0}[tier]

    return {
        'fires': fires, 'w': w, 'l': l, 'p': p, 'n_dec': n_dec,
        'hit_rate': hit_rate, 'edge_pp': edge_pp, 'tier': tier,
        'baseline_pct': (round(blind * 100, 2)
                         if blind is not None else None),
        'recommended_weight': weight,
    }


def write_registry(source: dict, stats: dict, dry_run: bool = False) -> bool:
    """Write tier + hit_rate to signal_registry."""
    if dry_run: return True
    now_iso = datetime.now(timezone.utc).isoformat()

    # signal_registry unique key is (signal_name, sport, market_scope)
    payload = {
        'signal_name': source['signal_key'],
        'sport': source['sport'],
        'market_scope': source.get('market_scope', 'multi'),
        'category': source['class'],
        'description': source.get('description') or source.get('display_prose_template') or '',
        'hit_rate': stats['hit_rate'],
        'sample_n': stats['n_dec'],
        'edge_pp': stats['edge_pp'],
        # NULL here MEANS "flat rule, no direction control" -- see the
        # note where blind is computed. Written beside edge_pp so the
        # two can never come from different computations.
        'baseline_pct': stats['baseline_pct'],
        'tier': stats['tier'],
        'recommended_weight': stats['recommended_weight'],
        'direction_hint': 'FADE' if stats['tier'] == 'ANTI_VALIDATED' else 'FOLLOW',
        'origin': f'BACKFILL_{date.today().isoformat()}',
        'last_computed_at': now_iso,
        'updated_at': now_iso,
    }
    pr = requests.post(
        f'{SB}/rest/v1/signal_registry?on_conflict=signal_name,sport,market_scope',
        headers=H_WRITE, json=[payload], timeout=15)
    if pr.status_code not in (200, 201, 204):
        print(f'    ✗ write failed: {pr.status_code} {pr.text[:150]}')
        return False
    return True


def run(days: int = 60, dry_run: bool = False,
         signal_key_filter: str | None = None, sport: str = 'MLB'):
    print(f'=== signal backfill-to-tier · {sport} · last {days} days ===\n')
    signals = fetch_signals(sport=sport)
    if signal_key_filter:
        signals = [s for s in signals if s['signal_key'] == signal_key_filter]
    print(f'  {len(signals)} signal_sources rows to evaluate')

    games = fetch_games_with_results(days, sport=sport)
    print(f'  {len(games)} games with results in window\n')
    if not games:
        # 2026-08-25: pre-season sports (NFL/NCAAF/NCAAB/NHL/NBA before
        # Week 1) have no graded games yet. Instead of skipping, seed the
        # registry with UNVALIDATED rows (weight 0.3) so the ensemble knows
        # the signals exist. Once games grade, the next backfill will
        # overwrite with real hit rates + tier upgrades.
        #
        # == 2026-11-16 - BUT "NO GAMES" HAD TWO CAUSES, AND ONE IS A BUG ===
        # This branch cannot tell a genuine off-day from a join that matched
        # nothing, and it WRITES either way. NBA (missing SPORT_TABLES key),
        # NCAAB and NFL (ctx/results in different id spaces) all arrived here
        # with a FULL slate of graded games, and all three had every signal
        # overwritten as UNVALIDATED weight 0.3 -- erasing what
        # refit_signal_registry computed correctly earlier in the same
        # pipeline. A prior is a statement about absent evidence; writing one
        # over evidence we failed to READ is a lie about the evidence.
        # [[feedback_zero_rows_is_a_wiring_error]],
        # [[feedback_any_null_finding_must_be_investigated]]
        if LAST_FETCH.get('ctx_in_window'):
            print(f'  !! REFUSING TO SEED: {LAST_FETCH["ctx_in_window"]} '
                  f'{sport} context row(s) in the window but '
                  f'{LAST_FETCH["joined"]} matched a graded result '
                  f'(join={LAST_FETCH["strategy"]}).')
            print('     That is a BROKEN JOIN, not an off-day. Seeding '
                  'UNVALIDATED priors here would overwrite real measured '
                  'tiers with a prior. Nothing written.')
            return 1
        print('  no games — seeding registry with UNVALIDATED priors (weight 0.3)')
        empty_stats = {'fires': 0, 'w': 0, 'l': 0, 'p': 0, 'n_dec': 0,
                       'hit_rate': None, 'edge_pp': None,
                       'tier': 'UNVALIDATED', 'recommended_weight': 0.3}
        seeded = 0
        for source in signals:
            if source.get('class') == 'external_pick':
                continue
            if write_registry(source, empty_stats, dry_run=dry_run):
                seeded += 1
        print(f'  {"[DRY] " if dry_run else ""}seeded {seeded} UNVALIDATED rows')
        return

    tier_counts = defaultdict(int)
    written = 0
    for source in signals:
        cls = source.get('class', '')
        key = source['signal_key']
        stats = backfill_signal(source, games)
        if stats.get('skipped'):
            print(f'  {key:<40} [{cls:<12}] SKIP ({stats["reason"]})')
            continue

        hr = stats['hit_rate']
        n = stats['n_dec']
        fires = stats['fires']
        tier = stats['tier']
        edge = stats['edge_pp']

        hr_str = f'{hr}%' if hr is not None else '--'
        edge_str = f'{edge:+.1f}pp' if edge is not None else ''
        print(f'  {key:<40} [{cls:<12}] fires={fires:>3} n={n:>3} '
              f'{stats["w"]}-{stats["l"]}-{stats["p"]}  '
              f'HR={hr_str:<7} {edge_str:<8} tier={tier}')

        tier_counts[tier] += 1
        if not dry_run:
            if write_registry(source, stats, dry_run=dry_run):
                written += 1

    print(f'\n--- summary ---')
    for tier, count in sorted(tier_counts.items()):
        print(f'  {tier:<16} {count}')
    print(f'\n  ✓ {written} signal_registry rows updated{" (dry-run)" if dry_run else ""}')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--days', type=int, default=60)
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--signal-key', default=None)
    p.add_argument('--sport', default='MLB',
                   choices=['MLB', 'NFL', 'NCAAF', 'NCAAB', 'NBA', 'NHL', 'UFC', 'ALL'])
    args = p.parse_args()
    if args.sport == 'ALL':
        for s in ('MLB', 'NFL', 'NCAAF', 'NCAAB', 'NBA', 'NHL', 'UFC'):
            try:
                run(days=args.days, dry_run=args.dry_run,
                    signal_key_filter=args.signal_key, sport=s)
            except Exception as e:
                print(f'  ✗ {s} failed: {e}')
    else:
        run(days=args.days, dry_run=args.dry_run,
            signal_key_filter=args.signal_key, sport=args.sport)


if __name__ == '__main__':
    main()
