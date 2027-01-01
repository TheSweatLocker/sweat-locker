"""The Ledger — auto-suggested chalk parlays + teasers (2026-08-17).

Cross-sport combo builder. Reads today's ensemble picks across all
sports and produces 2-4 suggestions of:
  * CHALK PARLAY: 2-3 ML favorites combined for +100 to +150 even money
  * TEASER:       spread or total moved into higher-probability zone
                  + correlated pair for even money math

Writes to ledger_suggestions table. App renders in Steam Room 4th tab.

Payout math (American odds combined):
  odds → decimal → multiply → back to American
  e.g. -140 + -160 + -180 → 1.71 * 1.63 * 1.56 = 4.35 → +335

Teaser conversion for totals/spreads:
  Standard MLB teaser: 0.5-1.5 runs, roughly -170 to -110 per leg
  Standard NFL teaser: 6-7 points, -110 to +100 depending on new juice

CLI:
    python generate_ledger.py               # today, all sports
    python generate_ledger.py --sport MLB
    python generate_ledger.py --dry-run
"""
from __future__ import annotations
import argparse, json, os, re, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import requests


def _signed_spread_from_label(label: str, fallback: float | None) -> float | None:
    """Extract the SIGNED spread magnitude from the pick label (e.g.
    "Arizona Diamondbacks -1.5" → -1.5, "Texas Rangers +1.5" → +1.5).

    2026-09-11 bug: upstream primary_play.line is inconsistent — some
    rows store signed (-1.5), others store the magnitude (1.5) even
    when the pick side is negative. tease_leg() previously did
    `orig_line + step` which is only correct if the input is signed —
    for a fav stored as +1.5 (unsigned) it produced 3.0 (deep fav)
    instead of 0.0 (teased to pk). Result: ledger shipped combos like
    "Arizona Diamondbacks -1.5 → 3.0" alongside a "Texas Rangers +1.5"
    POTD (same game, contradictory sides).

    Sign is unambiguous in the label text. Parse it there; only
    fall back to the numeric field when the label has no signed
    trailer (should be rare — labels are user-facing).
    """
    if isinstance(label, str):
        m = re.search(r'([+-])\s*(\d+(?:\.\d+)?)\s*$', label.strip())
        if m:
            sign = -1.0 if m.group(1) == '-' else 1.0
            return sign * float(m.group(2))
    try:
        return float(fallback) if fallback is not None else None
    except (TypeError, ValueError):
        return None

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
H_WRITE = {**H_READ, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}

#: Per-sport ML column aliases, in preference order, for the chalk-stack read.
#: Every name is verified present on that sport's *_game_context table (live,
#: 2026-11-28), so the select cannot 42703 and the read cannot miss a column
#: it asked for. Add a sport here rather than branching on sport inline.
_ML_ALIASES = {
    'MLB':   (('home_ml_close', 'home_ml_odds'),
              ('away_ml_close', 'away_ml_odds')),
    # nfl_game_context has close_home_ml, home_ml_close AND home_ml_odds, but
    # NOT away_ml_close -- so the two sides do not mirror each other.
    'NFL':   (('close_home_ml', 'home_ml_close', 'home_ml_odds'),
              ('close_away_ml', 'away_ml_odds')),
    'NCAAF': (('close_home_ml',), ('close_away_ml',)),
    'NCAAB': (('home_ml_close', 'close_home_ml'),
              ('away_ml_close', 'close_away_ml')),
    'NBA':   (('home_ml_close',), ('away_ml_close',)),
    'NHL':   (('home_ml_close', 'close_home_ml'),
              ('away_ml_close', 'close_away_ml')),
}


def _first_ml(row: dict, aliases):
    """First non-null alias. Reads only names the select asked for."""
    for c in aliases:
        v = row.get(c)
        if v is not None:
            return v
    return None


# Sport → game_context table
# 2026-09-03: added NBA + NHL for Steam Room expansion. UFC uses jerry_reads
# not a context table so it's handled separately in build_ufc_parlay below.
CTX_TABLE = {
    'MLB':   'mlb_game_context',
    'NFL':   'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NCAAB': 'ncaab_game_context',
    'NBA':   'nba_game_context',
    'NHL':   'nhl_game_context',
}
# Teaser step per sport (points/runs moved from original line)
TEASER_STEP = {
    'MLB':   1.5,   # 8.0 total → 6.5, or +1.5 spread → +3.0
    'NFL':   6.0,   # standard NFL teaser
    'NCAAF': 6.0,
    'NCAAB': 4.0,
    'NBA':   4.0,   # standard NBA teaser step
    'NHL':   1.5,   # puckline shift
}


# ═══════════════════════════════════════════════════════════════════════
# ODDS MATH
# ═══════════════════════════════════════════════════════════════════════

def _american_to_decimal(american: int | float) -> float:
    """Convert American odds to decimal payout multiplier (for a 1u stake)."""
    if american is None: return 1.91
    try: a = float(american)
    except (TypeError, ValueError): return 1.91
    if a >= 100: return 1 + a / 100.0
    if a <= -100: return 1 + 100.0 / abs(a)
    return 1.91


def _decimal_to_american(decimal: float) -> int:
    """Convert decimal odds back to American format."""
    if decimal >= 2.0: return int(round((decimal - 1) * 100))
    if decimal > 1.0: return int(round(-100 / (decimal - 1)))
    return -10000  # near-lock, cap


def combined_american_odds(american_list: list[int | float]) -> int:
    """Combined parlay odds from a list of American odds."""
    decimal = 1.0
    for a in american_list:
        decimal *= _american_to_decimal(a)
    return _decimal_to_american(decimal)


# ═══════════════════════════════════════════════════════════════════════
# TEASER PRICING (approximation)
# ═══════════════════════════════════════════════════════════════════════

def teaser_price(sport: str, market: str, original_odds: int | float,
                 line_move: float) -> int:
    """Approximate teaser leg pricing after moving the line `line_move`
    points in the favorable direction.

    Real books use lookup tables. This is a linear approximation good
    enough for suggestion math — final price should be verified at book.
    Approximation calibrated to typical DraftKings/FanDuel teaser tables:
      * MLB 1.5-run tease: adds ~140-180 juice to a -110 leg
      * NFL 6-point tease: makes -3 into +3, roughly -110 → -110 (even
        after tease because the market rebalances)

    Rough rule: each point/run of movement adds ~40-60 juice to the leg."""
    juice_per_point = {
        'MLB':   90.0,  # MLB moves are big — 1.5 run tease is significant
        'NFL':   25.0,  # NFL 6pt tease keeps close to even juice
        'NCAAF': 25.0,
        'NCAAB': 35.0,
    }.get(sport, 40.0)
    add_juice = int(line_move * juice_per_point)
    try:
        base = float(original_odds)
    except (TypeError, ValueError):
        base = -110
    # Move toward more negative (worse odds for us) by add_juice
    new_odds = base - abs(add_juice)
    if new_odds > -100:
        # Odds crossed into positive, convert conservatively
        new_odds = int(-100 - abs(add_juice))
    return int(new_odds)


# ═══════════════════════════════════════════════════════════════════════
# FETCH TODAY'S PICKS
# ═══════════════════════════════════════════════════════════════════════

#: Today's published positions across every play surface, loaded once.
_PUB_POS_CACHE: dict | None = None


def _opposing_published(sport, away, home, team) -> list:
    """[(surface, label)] already published on the OTHER side of this game.

    Fails OPEN, like _potd_game_ids below: an empty mapping reads as "no
    conflict known", so a lookup problem never blocks the whole build.
    Shared with generate_the_fade and consistency_watchdog — one set of
    play surfaces, one label parser, one answer.
    """
    global _PUB_POS_CACHE
    if _PUB_POS_CACHE is None:
        try:
            from published_positions import published_positions
            import datetime as _dt
            _PUB_POS_CACHE = published_positions(_dt.date.today().isoformat())
            print(f'  published positions today: {len(_PUB_POS_CACHE)} '
                  f'game(s) already staked on a play surface')
        except Exception as e:                                 # noqa: BLE001
            print(f'  ⚠ published_positions unavailable '
                  f'({type(e).__name__}: {e}) — the own-play guard is INERT '
                  f'this run; falling back to the tier/POTD test only')
            _PUB_POS_CACHE = {}
    try:
        from published_positions import opposing
        return opposing(_PUB_POS_CACHE, sport, away, home, team)
    except Exception:                                          # noqa: BLE001
        return []


_POTD_GIDS_CACHE: set | None = None


def _potd_game_ids() -> set:
    """game_ids featured as a Play of the Day today. Cached per run.

    2026-10-03: the Ledger needs to know what the headline surface is
    already on, so a chalk leg cannot be published against our own POTD.
    A POTD's primary_play tier can sit at COVERAGE (the 10-03 White Sox
    were COVERAGE/55) so tier alone does not identify it -- it has to be
    asked for directly. Empty set on any failure: the guard then falls
    back to the published-tier test and never blocks the whole build.
    """
    global _POTD_GIDS_CACHE
    if _POTD_GIDS_CACHE is not None:
        return _POTD_GIDS_CACHE
    out: set = set()
    try:
        r = requests.post(f'{SB}/rest/v1/rpc/get_todays_potd',
                          headers={**H_READ, 'Content-Type': 'application/json'},
                          json={}, timeout=20)
        if r.status_code == 200:
            body = r.json()
            for row in (body if isinstance(body, list) else [body]):
                if not isinstance(row, dict):
                    continue
                dat = row.get('data') or {}
                gm = dat.get('game') if isinstance(dat, dict) else None
                # The rpc's own game_id is a cache key ("best_bet_<date>"),
                # not a real game_id, so resolve by team names instead.
                if isinstance(gm, dict) and gm.get('home_team'):
                    out.add(('TEAMS', gm.get('away_team'), gm.get('home_team')))
    except Exception as e:
        print(f'  ⚠ POTD lookup failed ({type(e).__name__}) — chalk guard '
              f'falls back to published-tier only')
    _POTD_GIDS_CACHE = out
    return out


# Sports whose context game_id shares a key space with line_history.game_id
# (the composed `<sport>_<date>_<away>_<home>` form). NCAAB/NBA/NHL context
# ids are md5 hashes, so a line_history join on them matches NOTHING and a
# market-activity test there would drop every leg.
_COMPOSED_KEY_SPORTS = {'NCAAF', 'NFL'}


def drop_unpriced_duplicate_fixtures(sport: str, game_date: str,
                                     rows: list) -> list:
    """Drop context rows for bracket fixtures no book lists.

    2027-01-01. A team cannot host two games on one date, but
    `ncaaf_game_context` held six rows for the CFP quarterfinals showing
    Notre Dame, Georgia and Wake Forest each hosting twice: the bracket is
    seeded with PROJECTED matchups and the projected row is never retired
    once the real pairing is set. Both rows carry prices -- the phantom's
    are simply stale -- so `fetch_chalk_candidates` could not tell them
    apart and the ledger published two chalk_parlay receipts with legs on
    `ncaaf_20270101_Tennessee_Notre Dame`, a fixture no book has ever
    priced. Receipt 5554338 carried Notre Dame ML TWICE, once per
    game_id, and priced them as independent legs (+106).

    The market settles it: the real fixture draws line_history rows today,
    the phantom draws none. Only duplicate-home groups are judged, and
    only for sports whose ids can actually join line_history. If NO row in
    a group is priced, all are kept -- that means the puller or the clock,
    and dropping the slate would be worse.
    """
    import collections as _c
    by_home = _c.defaultdict(list)
    for row in rows:
        by_home[row.get('home_team')].append(row)
    dupes = {h: g for h, g in by_home.items() if len(g) > 1}
    if not dupes:
        return rows
    if sport not in _COMPOSED_KEY_SPORTS:
        for home, grp in sorted(dupes.items(), key=lambda kv: str(kv[0])):
            print(f'  ! {sport}: {home} listed as hosting {len(grp)} '
                  f'fixtures on {game_date}; cannot market-test ({sport} '
                  f'ids do not join line_history) -- keeping all')
        return rows

    drop = set()
    for home, grp in sorted(dupes.items(), key=lambda kv: str(kv[0])):
        counts = {}
        for row in grp:
            gid = row.get('game_id')
            n = 0
            try:
                # One id per request, never in.(): a '&' in a composed key
                # such as ncaaf_..._Texas A&M ends the query param and kills
                # the whole in.() chunk.
                rr = requests.get(
                    f'{SB}/rest/v1/line_history', headers=H_READ,
                    params={'select': 'id', 'sport': f'eq.{sport}',
                            'game_id': f'eq.{gid}',
                            'captured_at': f'gte.{game_date}',
                            'limit': '1'}, timeout=15)
                if rr.status_code == 200 and isinstance(rr.json(), list):
                    n = len(rr.json())
                else:
                    # Could not test -> do not drop anything in this group.
                    print(f'  ! {sport}: market test for {gid} returned '
                          f'{rr.status_code}; keeping the whole group')
                    counts = {}
                    break
            except Exception as e:                             # noqa: BLE001
                print(f'  ! {sport}: market test for {gid} raised {e}; '
                      f'keeping the whole group')
                counts = {}
                break
            counts[gid] = n
        if not counts:
            continue
        print(f'  ! {sport}: {home} listed as hosting {len(grp)} fixtures '
              f'on {game_date}; line_history rows today: '
              + ', '.join(f'{g}={n}' for g, n in counts.items()))
        if not any(counts.values()):
            print('    none priced -- keeping all (puller or clock, '
                  'not a phantom)')
            continue
        for gid, n in counts.items():
            if not n:
                drop.add(gid)
                print(f'    dropping {gid} -- no book lists it, its prices '
                      f'are stale')
    if not drop:
        return rows
    return [r for r in rows if r.get('game_id') not in drop]


def fetch_chalk_candidates(game_date: str, sports: list[str]) -> list[dict]:
    """Pull every game's chalk favorite ML (regardless of ensemble pick side).
    Feeds build_chalk_parlay so we can compose chalk trios even when the
    ensemble is backing dogs. 2026-08-18 addition per user redesign.

    Excludes games where the chalk ML is a coin flip (-100 to -124) — those
    aren't real chalk. Also excludes games with no close ML posted."""
    out = []
    for sport in sports:
        table = CTX_TABLE.get(sport)
        if not table: continue
        # 2026-09-08 sport-specific ML col SELECT to avoid 42703.
        # 2026-11-28 THE SELECT AND THE READ NAMED DIFFERENT COLUMNS.
        # The NFL/NCAAF branch selected `close_home_ml,close_away_ml` and the
        # loop below read `home_ml_close` then fell back to `home_ml_odds` --
        # neither of which was in that select. `row.get` on an unselected
        # column is None, so `if hml is None: continue` fired on EVERY NFL and
        # NCAAF row and the ledger could never produce a chalk candidate for
        # either sport. The 2026-08-22 "fall back to live ml_odds" fix was dead
        # for the same reason on all six sports: home_ml_odds was never
        # selected ([[feedback_a_gate_reading_an_unselected_column_always_passes]],
        # [[feedback_fallback_select_must_degrade_per_column]]).
        #
        # Aliases verified against the LIVE schema 2026-11-28 -- every name
        # below exists on that sport's context table, so none of these can
        # 42703, and `_first_ml` reads through the same list it selected:
        #   mlb    home_ml_close away_ml_close home_ml_odds away_ml_odds
        #   nfl    close_home_ml close_away_ml home_ml_close home_ml_odds
        #          away_ml_odds        (NOTE: away_ml_close is ABSENT)
        #   ncaaf  close_home_ml close_away_ml            (no *_ml_odds)
        #   ncaab  home_ml_close away_ml_close close_home_ml close_away_ml
        #   nba    home_ml_close away_ml_close            (nothing else)
        #   nhl    home_ml_close away_ml_close close_home_ml close_away_ml
        home_aliases, away_aliases = _ML_ALIASES.get(
            sport, (('home_ml_close',), ('away_ml_close',)))
        ml_cols = ','.join(home_aliases + away_aliases)
        try:
            r = requests.get(
                f'{SB}/rest/v1/{table}',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}',
                        'select': f'game_id,home_team,away_team,{ml_cols},primary_play'},
                timeout=15)
            if r.status_code != 200:
                # A 400 here is a schema drift, not an empty slate. Returning
                # [] made the sport silently contribute no candidates.
                print(f'  ! {sport} {table} chalk read {r.status_code} '
                      f'- {(r.text or "")[:140]}')
                continue
            rows = r.json()
        except Exception as e:                                 # noqa: BLE001
            print(f'  ! {sport} {table} chalk read raised: {e}')
            continue
        rows = drop_unpriced_duplicate_fixtures(sport, game_date, rows)
        for row in rows:
            # 2026-08-22: fall back to live ml_odds when close hasn't
            # snapshotted yet (close only populates at game start; pre-game
            # ledger generation was silently returning 0 chalk candidates
            # because every row had ml_close=None).
            hml = _first_ml(row, home_aliases)
            aml = _first_ml(row, away_aliases)
            if hml is None or aml is None: continue
            try: hml_i = int(hml); aml_i = int(aml)
            except (TypeError, ValueError): continue
            # Determine chalk side
            if hml_i < aml_i:
                chalk_side, chalk_odds = 'HOME', hml_i
                chalk_team = row.get('home_team')
            else:
                chalk_side, chalk_odds = 'AWAY', aml_i
                chalk_team = row.get('away_team')
            # Only include actual chalk (-125 or more juice)
            if chalk_odds > -125: continue
            # Determine a proxy tier: if ensemble picked the SAME side, promote;
            # if ensemble picked the DOG side, mark as CHALK_ONLY (not our edge
            # but a real chalk stack candidate).
            pp = row.get('primary_play') or {}
            if isinstance(pp, str):
                try: pp = json.loads(pp)
                except: pp = {}
            pp_side = (pp.get('side') or '').upper() if isinstance(pp, dict) else ''
            pp_type = (pp.get('type') or '').lower() if isinstance(pp, dict) else ''
            aligned = pp_type == 'ml' and pp_side == chalk_side
            # ══ 2026-10-03 · NEVER TAKE THE OTHER SIDE OF OUR OWN PICK ══
            # Andy, from the app: "White Sox is our POTD but in game detail
            # downgraded to lean low conviction, then in Ledger tab Guardians
            # is one of the legs in chalk duo, seems off."
            #
            # It was. On 10-03 we published BOTH sides of one game:
            #   POTD      "Play of the Day: Chicago White Sox ... ML"  (AWAY)
            #   Ledger    chalk_parlay leg "Cleveland Guardians ML"    (HOME)
            # same game_id 5d13b613a334, both live, both user-facing.
            #
            # Not an accident — the comment in build_chalk_parlay says
            # CHALK_ONLY exists so a parlay "composes even on nights where
            # ensemble backs the dog side of every game". That is exactly a
            # licence to oppose ourselves, and nobody connected it to the two
            # surfaces sitting a tab apart. `aligned` was already computed
            # here; the not-aligned branch just relabelled and kept the leg.
            #
            # Only a DIRECT ML contradiction is excluded. Not-aligned also
            # covers the harmless case where our pick is a spread or a total
            # in the same game, and a chalk ML next to our own total is a
            # different bet, not a hedge against ourselves.
            #
            # Deliberately NOT changing which side we like: Andy's call stands
            # ("I dont want POTD changed"). The Ledger yields instead, because
            # a chalk leg is a hit-rate filler and the POTD is the headline.
            # PUBLISHED is the test, not merely "the engine leaned". A first
            # pass excluded on any opposing ML side and over-shot: it dropped
            # Brewers ML because primary_play held "San Diego Padres ML" at
            # tier COVERAGE, conviction 0, whose own sub reads "⚠ Engine
            # passed: MC sim has our side at 22%". A pick the engine passed on
            # is not a position we hold, and treating it as one shrinks the
            # chalk pool for nothing.
            #
            # So: a published TIER (LEAN or better), or being today's POTD —
            # which is how the White Sox qualify. Their primary_play is
            # COVERAGE/55 too, but it is the Play of the Day, which is as
            # published as anything we ship.
            # ══ 2026-11-16 · "PUBLISHED IS THE TEST" — NOW IT ACTUALLY IS
            # The three tests below asked the ENGINE what it liked
            # (primary_play.tier) or whether the game was the POTD. The
            # Dawg does not go through primary_play's tier -- it is an
            # underdog surface publishing on its own authority -- so
            # tonight "Washington Wizards ML +146" was live on the Dawg
            # AND the Sweat Card while this function published two chalk
            # legs on Memphis Grizzlies ML. Both sides, one game, one tab
            # apart.
            #
            # This comment already said the right thing in 10-03:
            # "PUBLISHED is the test, not merely 'the engine leaned'".
            # It just had no way to ask. published_positions reads the one
            # record of what we published -- live receipts on play
            # surfaces -- and is shared with The Fade's identical guard
            # and with the watchdog that reports the failure, so a
            # detector and its gate cannot disagree.
            # [[feedback_fix_every_writer_to_the_table]]
            _pub_opp = _opposing_published(row.get('sport'),
                                           row.get('away_team'),
                                           row.get('home_team'), chalk_team)
            if _pub_opp:
                _srcs = ', '.join(sorted({s for s, _ in _pub_opp}))
                print(f'    ⊘ chalk skip {chalk_team} ML — we PUBLISH '
                      f'{_pub_opp[0][1]!r} in this game ({_srcs})')
                continue
            _opp_ml = pp_type == 'ml' and pp_side and pp_side != chalk_side
            if _opp_ml:
                _pub_tier = str(pp.get('tier') or '').upper() in (
                    'PRIME', 'STRONG', 'LEAN')
                _is_potd = ('TEAMS', row.get('away_team'),
                            row.get('home_team')) in _potd_game_ids()
                if _pub_tier or _is_potd:
                    _why = 'POTD' if _is_potd else f"tier {pp.get('tier')}"
                    print(f'    ⊘ chalk skip {chalk_team} ML — we publish '
                          f'{pp.get("label") or pp_side} in this game ({_why})')
                    continue
            tier = pp.get('tier') if aligned else 'CHALK_ONLY'
            conviction = pp.get('conviction', 0) if aligned else 55  # neutral proxy
            out.append({
                'sport': sport,
                'game_id': row.get('game_id'),
                'matchup': f"{row.get('away_team')} @ {row.get('home_team')}",
                'market': 'ml',
                'pick': f'{chalk_team} ML',
                'side': chalk_side,
                'original_line': None,
                'original_odds': chalk_odds,
                'tier': tier if tier in ('PRIME','STRONG','LEAN','CHALK_ONLY') else 'CHALK_ONLY',
                'conviction': conviction,
            })
    return out


def fetch_hits_over_legs(game_date: str) -> list[dict]:
    """Pull hits_over 0.5 candidates for Ledger parlay legs (MLB only, 2026-08-28).

    hits_over 0.5 was moved off Sharp Card (see backfill_prop_lookback.py)
    because at real juice -180 to -280 it hits ~60-70% as a standalone
    which is break-even at best. Ideal as parlay legs though — correlated
    same-team hits multiply into positive-EV chalk.

    Selection: L10 >= 8 (loose — need 3-4 candidates to build parlay);
    book_over_odds populated (no null-juice); odds tighter than -300
    (per user's feedback_prop_jerry_odds range).
    """
    try:
        r = requests.get(
            f'{SB}/rest/v1/mlb_pipeline_props',
            headers=H_READ,
            params={
                'game_date': f'eq.{game_date}',
                'prop_type': 'eq.hits_over',
                'direction': 'eq.over',
                'player_l10_hit_count': 'gte.8',
                'book_over_odds': 'gte.-300',
                'select': 'game_id,matchup,player_name,player_team,prop_line,'
                          'book_over_odds,player_l10_hit_count,player_l5_hit_count,conviction',
                'order': 'player_l10_hit_count.desc,book_over_odds.desc',
                'limit': '30',
            },
            timeout=15,
        )
        rows = r.json() if r.status_code == 200 else []
    except Exception as e:
        print(f'  hits_over fetch failed: {e}')
        return []
    legs = []
    for row in rows:
        odds = row.get('book_over_odds')
        if odds is None: continue
        legs.append({
            'sport': 'MLB',
            'game_id': row.get('game_id'),
            'matchup': row.get('matchup'),
            'market': 'prop_hits_over',
            'pick': f"{row.get('player_name')} Over 0.5 Hits",
            'side': 'OVER',
            'original_line': row.get('prop_line'),
            'original_odds': int(odds),
            'tier': 'PROP',
            'conviction': row.get('conviction') or 0,
            'player_l10': row.get('player_l10_hit_count'),
            'player_l5': row.get('player_l5_hit_count'),
            'player_team': row.get('player_team'),
        })
    return legs


def build_hits_parlay(hit_legs: list[dict],
                      target_odds_range: tuple = (100, 400)) -> Optional[dict]:
    """Combine 2-3 highest-L10 hits_over 0.5 legs into a parlay in the
    target odds range. Prefers multi-team legs (avoid single-game
    correlation smoothing profit) unless slate forces single-team.
    """
    if len(hit_legs) < 2: return None
    # Try 3-leg first, fall back to 2-leg
    for n in (3, 2):
        # Take top L10 legs, prefer multi-team
        seen_teams = set()
        pick_slots = []
        for leg in hit_legs:
            team = (leg.get('player_team') or '').lower()
            if team in seen_teams and len(pick_slots) >= n - 1:
                continue
            pick_slots.append(leg)
            seen_teams.add(team)
            if len(pick_slots) == n: break
        if len(pick_slots) < n: continue
        combined = combined_american_odds([l['original_odds'] for l in pick_slots])
        if not (target_odds_range[0] <= combined <= target_odds_range[1]):
            continue
        return {
            'kind': 'hits_parlay',
            'sport_scope': 'MLB',
            'legs': pick_slots,
            'combined_odds': combined,
            'combined_prob': None,
            'reasoning': (f'{n}-leg hits O 0.5 parlay from L10-locked bats '
                          f'(L10 >= 8). Correlated-hits math turns juice into value.'),
            'auto_generated': True,
        }
    return None


def _kickoff_by_gid(sport: str, game_date: str) -> dict:
    """For weekly sports (NFL/NCAAF), fetch the true kickoff_utc so we can
    cross-check prop rows whose game_date was written as today but whose
    real game is a day off. Returns {game_id: kickoff_utc_iso}.

    2026-09-10 guard: NE@SEA appeared on today's Ledger tagged 2026-09-10
    even though the game is Thursday 9/11 8:20pm ET. Both prop and ctx
    game_date were 9/10, so a game_date match alone can't screen this.
    """
    if sport not in ('NFL', 'NCAAF'): return {}
    tbl = {'NFL': 'nfl_game_context', 'NCAAF': 'ncaaf_game_context'}[sport]
    try:
        r = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'select': 'game_id,kickoff_utc',
                    'limit': '500'}, timeout=15)
        if r.status_code != 200: return {}
        return {row.get('game_id'): row.get('kickoff_utc')
                for row in (r.json() or []) if isinstance(row, dict) and row.get('game_id')}
    except Exception:
        return {}


def fetch_prime_props(game_date: str, sport: str = 'MLB') -> list[dict]:
    """Pull PRIME/STRONG props at published lines for chalk-mode parlays.

    2026-09-09: adds prop content to the Ledger per surface walkthrough.
    Previously the Ledger only touched sides (chalk trio, teased spreads,
    hits_parlay). Chalk-mode prop parlay = 2-4 PRIME/STRONG props at
    PUBLISHED lines, target combined +100 to +400 (chalkier than the
    hits_parlay's +100 to +400 range). Uses real book odds — no alt-line
    synthesis. Alt-line prop pulls are queued (needs pull_alt_lines.py
    extension to support alternate_player_* markets from Odds API).
    """
    tbl_by_sport = {
        'MLB': 'mlb_pipeline_props',
        'NFL': 'nfl_pipeline_props',
    }
    tbl = tbl_by_sport.get(sport)
    if not tbl: return []
    r = requests.get(
        f'{SB}/rest/v1/{tbl}',
        headers=H_READ,
        params={'game_date': f'eq.{game_date}',
                'tier': 'in.(PRIME,STRONG)',
                'select': ('game_id,player_name,player_team,matchup,prop_type,'
                           'direction,prop_line,book_over_odds,book_under_odds,'
                           'tier,conviction,refit_conviction'),
                'order': 'conviction.desc.nullslast',
                'limit': '30'},
        timeout=15)
    if r.status_code != 200: return []
    # 2026-09-10 guard for NFL/NCAAF: verify each prop's game actually kicks
    # off today ET. Root issue upstream: NE@SEA was tagged game_date=2026-09-10
    # on both props + ctx even though kickoff is 9/11 night — Ledger built a
    # SEA chalk_prop_parlay on today's card when there's no NFL game today.
    # Compare kickoff_utc → ET date; drop props whose true ET date != game_date.
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    _kick = _kickoff_by_gid(sport, game_date)
    _valid_gids = set()
    if _kick:
        try:
            _target = _dt.fromisoformat(f'{game_date}T00:00:00').date()
            for gid, ko in _kick.items():
                if not ko: continue
                try:
                    _u = _dt.fromisoformat(ko.replace('Z', '+00:00'))
                    _et = (_u - _td(hours=4)).date()
                    if _et == _target:
                        _valid_gids.add(gid)
                except (ValueError, TypeError): pass
        except Exception:
            _valid_gids = set(_kick.keys())  # fail-open if parse blows up
    out = []
    for row in (r.json() or []):
        if not isinstance(row, dict): continue
        # NFL/NCAAF weekly-sport guard — skip props whose kickoff isn't
        # actually today ET (root-cause upstream game_date mislabel).
        if sport in ('NFL', 'NCAAF') and _kick and row.get('game_id') not in _valid_gids:
            continue
        direction = str(row.get('direction') or '').upper()
        odds = (row.get('book_over_odds') if direction == 'OVER'
                else row.get('book_under_odds'))
        if odds is None: continue
        try:
            odds_i = int(odds)
        except (TypeError, ValueError): continue
        # Chalk-mode filter: skip picks juicier than -300 (heavy dog anchor)
        # AND skip picks that are unpriced dogs (+300 or higher — those
        # belong in Daily Degen, not the chalk-mode Ledger).
        if odds_i < -300 or odds_i > 300: continue
        conv = int(row.get('refit_conviction') or row.get('conviction') or 0)
        # 2026-09-10: prettify prop_type so the leg text reads "Jared Jones
        # Under 15.5 Outs" instead of "Jared Jones Under 15.5 outs_under" —
        # DB stores prop_type with a redundant direction suffix that duplicated
        # the "Under" word already in the leg text. Same fix pattern as
        # jerry_anchor_potd._load_top_prop_candidates.
        _raw_type = str(row.get('prop_type') or '')
        _stem = _raw_type.rsplit('_', 1)[0] if _raw_type.endswith(('_over','_under')) else _raw_type
        _PROP_LABEL = {'outs':'Outs','hits':'Hits','er':'Earned Runs','ha':'Hits Allowed',
                       'ks':'Strikeouts','k':'Strikeouts','tb':'Total Bases','rbi':'RBIs',
                       'r':'Runs','sb':'Stolen Bases','bb':'Walks'}
        _pretty_type = _PROP_LABEL.get(_stem.lower(), _stem.replace('_',' ').title())
        out.append({
            'game_id': row.get('game_id'),
            'sport': sport,
            'matchup': row.get('matchup') or '',
            'player_name': row.get('player_name'),
            'player_team': row.get('player_team'),
            'market': 'prop',
            'tier': row.get('tier'),
            'conviction': conv,
            'prop_type': row.get('prop_type'),
            'direction': direction,
            'pick': f"{row.get('player_name')} {direction.title()} {row.get('prop_line')} {_pretty_type}",
            'original_line': row.get('prop_line'),
            'original_odds': odds_i,
            'teased_line': None,
            'teased_odds': None,
        })
    return out


def build_chalk_prop_parlay(props: list[dict], exclude_games: set = None,
                             target_odds_range: tuple = (100, 400),
                             max_legs: int = 4) -> Optional[dict]:
    """Combine PRIME/STRONG props into a chalk-mode parlay targeting +100 to +400.

    2026-09-09 per user directive from surface walkthrough:
      "The Ledger needs to be more chalkier in some varieties... for ncaab
      its going to be alot of alternates and juiced for sure MLs."

    Prefers multi-game legs (avoid single-game correlation risk); allows
    same-game if slate forces it (e.g., single-pitcher day). Sorts props
    by conviction desc, picks top N that fit the odds range.
    """
    if len(props) < 2: return None
    exclude_games = exclude_games or set()
    eligible = [p for p in props if p.get('game_id') not in exclude_games]
    if len(eligible) < 2: return None

    # Try 4 → 2 legs, take the highest-conviction combo that fits target range
    for n in (max_legs, 3, 2):
        if len(eligible) < n: continue
        # Prefer multi-game — enforce distinct games where possible
        seen_games = set()
        slots = []
        for p in eligible:  # already sorted by conviction desc
            gid = p.get('game_id')
            if gid in seen_games and len(slots) < n - 1:
                # Allow same game only when we can't fill without it
                continue
            slots.append(p); seen_games.add(gid)
            if len(slots) == n: break
        if len(slots) < n: continue
        combined = combined_american_odds([s['original_odds'] for s in slots])
        if not (target_odds_range[0] <= combined <= target_odds_range[1]):
            continue
        return {
            'kind': 'chalk_prop_parlay',
            'sport_scope': slots[0].get('sport', 'MLB'),
            'legs': slots,
            'combined_odds': combined,
            'combined_prob': None,
            'reasoning': (
                f'{n}-leg chalk prop parlay from PRIME/STRONG picks at published '
                f'lines. Combined payout {combined:+d} on high-probability legs — '
                f'chalk-mode Ledger content per surface walkthrough.'),
            'auto_generated': True,
        }
    return None


def fetch_picks(game_date: str, sports: list[str]) -> list[dict]:
    """Pull all PRIME/STRONG picks with a real primary_play across sports.
    Returns list of leg-shaped dicts."""
    picks = []
    for sport in sports:
        table = CTX_TABLE.get(sport)
        if not table: continue
        # == 2026-11-28 . THE SECOND CALL SITE OF THE SAME DEFECT =========
        # 41688f85 (today, 08:58) fixed the alias dispatch in the function
        # above and left THIS one hardcoded. For NFL/NCAAF it selected
        # close_home_ml/close_away_ml while the reader below asked
        # row.get('home_ml_close') -- a column the select never requested,
        # so `odds` was None for every NFL and NCAAF moneyline leg and the
        # price silently read as missing. Same field, two call sites, one
        # fixed: [[feedback_validate_data_reaches_new_code]],
        # [[feedback_a_gate_reading_an_unselected_column_always_passes]].
        # Both sides now come from _ML_ALIASES and are READ through the
        # same tuple that was SELECTED, so the two can no longer drift.
        home_aliases, away_aliases = _ML_ALIASES.get(
            sport, (('home_ml_close',), ('away_ml_close',)))
        ml_cols = ','.join(home_aliases + away_aliases)
        try:
            r = requests.get(
                f'{SB}/rest/v1/{table}',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}',
                        'select': f'game_id,home_team,away_team,close_spread,close_total,'
                                  f'{ml_cols},primary_play'},
                timeout=15)
            rows = r.json() if r.status_code == 200 else []
        except Exception:
            continue
        for row in rows:
            pp = row.get('primary_play')
            if isinstance(pp, str):
                try: pp = json.loads(pp)
                except: continue
            if not isinstance(pp, dict): continue
            tier = pp.get('tier')
            if tier not in ('PRIME', 'STRONG', 'LEAN'): continue
            side = pp.get('side')
            pick_type = pp.get('type', '').lower()
            label = pp.get('label')
            if not label: continue
            # Determine odds based on market
            odds = None
            line = None
            if pick_type == 'ml':
                odds = (_first_ml(row, home_aliases) if side == 'HOME'
                        else _first_ml(row, away_aliases))
            elif pick_type == 'rl' or pick_type == 'spread':
                # Sign from the label — see _signed_spread_from_label docstring.
                # Upstream `pp.get('line')` is inconsistent between signed and
                # magnitude; the pick text ("Team -1.5" / "Team +1.5") is not.
                raw_line = pp.get('line') if pp.get('line') is not None else row.get('close_spread')
                line = _signed_spread_from_label(label, raw_line)
                odds = -110  # rl typically -110
            elif pick_type == 'total':
                line = pp.get('line') or row.get('close_total')
                odds = -110
            picks.append({
                'sport': sport,
                'game_id': row.get('game_id'),
                'matchup': f"{row.get('away_team')} @ {row.get('home_team')}",
                'market': pick_type,
                'pick': label,
                'side': side,
                'original_line': line,
                'original_odds': odds,
                'tier': tier,
                'conviction': pp.get('conviction', 0),
                # 2026-09-15: propagate LR shadows into the pick dict so
                # build_prime_teased_single can gate on LR agreement without
                # re-fetching primary_play per candidate. Matches the POTD
                # LR-agreement gate pattern (jerry_anchor_potd d07e8425).
                '_lr_ml_shadow': pp.get('_lr_ml_shadow'),
                '_lr_total_shadow': pp.get('_lr_total_shadow'),
            })
    return picks


# ═══════════════════════════════════════════════════════════════════════
# BUILDER FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════

def _dec(american) -> float | None:
    """American -> decimal. Even money is 2.00 on this scale, which is the
    only scale on which "distance to even money" is a continuous quantity:
    -101 and +101 are the same bet but sit 202 apart in american odds.
    """
    try:
        o = int(american)
    except (TypeError, ValueError):
        return None
    if o == 0:
        return None
    return 1.0 + (o / 100.0 if o > 0 else 100.0 / abs(o))


def build_chalk_parlay(picks: list[dict], target_odds_range: tuple = (-180, 175),
                        exclude_games: set = None) -> Optional[dict]:
    """Combine 2-3 ML CHALK favorites into a parlay near even money.
    2026-08-18 REDESIGN per user: 'high-confidence chalky parlays that
    roughly equal even money, -140 even alright' — not longshot dogs.

    Target: 2-3 favorites at -125 to -300 each → combined -180 to -100.
    Prior version targeted +100 to +200 (light dog territory) which
    conflicts with the Ledger's chalk-confidence identity. Bold-dog
    combos live nowhere now (dog_parlay killed 2026-08-18).

    exclude_games: set of game_ids already used in prior suggestions this
    run — prevents Reds appearing in multiple suggestions."""
    exclude_games = exclude_games or set()
    # 2026-08-18: accept CHALK_ONLY tier alongside PRIME/STRONG/LEAN so
    # the trio composes even on nights where ensemble backs the dog side
    # of every game. Ledger's chalk product is about HIT-RATE stacks, not
    # ensemble edge — chalk favorites are inherently high hit-rate.
    # ══ 2026-11-28 · THE PER-LEG CAP MADE EVEN MONEY UNREACHABLE ══════
    # Andy's method, in his words: "3 juiced plays that we fairly confident
    # in that equal even money ... a -300 to -500 ml". The cap here was -300,
    # and three legs at -300 compound to decimal 1.3333^3 = 2.370, i.e. +137.
    # So the 3-leg path could NEVER produce an even-money ticket; it produced
    # plus money by construction and the docstring's "-140 even alright" was
    # unreachable. Reaching 2.00 on three legs needs about -385 each.
    # Floor stays -125 so the 2-leg path (which needs ~-241 each) is intact.
    candidates = [p for p in picks
                  if p['market'] == 'ml'
                  and p['original_odds'] is not None
                  and -500 <= float(p['original_odds']) <= -125
                  and p['tier'] in ('PRIME', 'STRONG', 'LEAN', 'CHALK_ONLY')
                  and p.get('game_id') not in exclude_games]
    # Prefer ensemble-aligned chalks first, then CHALK_ONLY
    tier_rank = {'PRIME': 0, 'STRONG': 1, 'LEAN': 2, 'CHALK_ONLY': 3}
    candidates.sort(key=lambda p: (tier_rank.get(p['tier'], 9), -p.get('conviction', 0)))

    # 2026-08-20: dedupe by game_id BEFORE slicing. Bug: chalk trio could
    # pick 'Tampa Bay Rays ML' twice if the pool had multiple rows for the
    # same game (e.g., ensemble output surfacing both primary_play and
    # supplementary market on same game). One team per trio.
    seen_games = set()
    dedup_candidates = []
    for c in candidates:
        gid = c.get('game_id')
        if gid and gid in seen_games: continue
        if gid: seen_games.add(gid)
        dedup_candidates.append(c)
    candidates = dedup_candidates
    # 2026-08-26: combinatorial search across top candidates. Prior code
    # only tried candidates[:n_legs] (best-by-tier), which failed when the
    # top-2 combined odds were outside the target range even though other
    # 2-leg combos fit. Real example: 8/26 top-2 (SD -128 + CLE -145) =
    # +201 (out), but CLE + MIL = +170 (in range, both STRONG). Now: try
    # all C(k, n) combinations from the top ~6 candidates, prefer the
    # combination with the tightest odds toward +100 among those in range.
    from itertools import combinations
    POOL = candidates[:6]  # cap pool at 6 → max C(6,3)=20 combos, fast
    for n_legs in (3, 2):
        if len(POOL) < n_legs: continue
        valid = []
        for combo in combinations(POOL, n_legs):
            odds_list = [p['original_odds'] for p in combo]
            combined = combined_american_odds(odds_list)
            if target_odds_range[0] <= combined <= target_odds_range[1]:
                # ══ 2026-11-28 · "DISTANCE TO EVEN MONEY" WAS MEASURED IN
                # AMERICAN ODDS, WHICH ARE DISCONTINUOUS ACROSS ZERO ══════
                # It was abs(combined - 100). On that scale -101 scores 201
                # and +160 scores 60, so a +160 ticket beat a -101 ticket
                # every time -- the metric preferred PLUS money while
                # claiming to target even money, and no minus-money combo
                # could ever win the sort. -101 and +101 are the same bet.
                # Decimal is the continuous scale: even money is exactly
                # 2.00, so -101 -> 0.010 and +160 -> 0.600.
                _d = _dec(combined)
                distance = abs(_d - 2.0) * 100.0 if _d else 999.0
                # Bonus for higher-tier legs (STRONG > LEAN > CHALK_ONLY).
                # Rescaled with the metric: 5 american points was ~2.5% of a
                # typical distance, so keep the same relative weight on the
                # new scale rather than silently making tier dominant.
                tier_score = sum({'PRIME': 3, 'STRONG': 2, 'LEAN': 1,
                                  'CHALK_ONLY': 0}.get(p['tier'], 0) for p in combo)
                valid.append((distance - tier_score * 1.5, combo, combined))
        if valid:
            valid.sort(key=lambda x: x[0])
            _, best_combo, combined = valid[0]
            legs = list(best_combo)
            return {
                'kind': 'chalk_parlay',
                'sport_scope': 'MLB' if all(l['sport']=='MLB' for l in legs) else 'MULTI',
                'legs': [{
                    'sport': l['sport'], 'game_id': l.get('game_id'),
                    'matchup': l['matchup'], 'market': l['market'],
                    'pick': l['pick'], 'original_odds': l['original_odds'],
                    'original_line': l['original_line'],
                    'teased_line': None, 'teased_odds': None,
                    'tier': l['tier'], 'conviction': l.get('conviction'),
                } for l in legs],
                'combined_odds': combined,
                'reasoning': f'{n_legs}-leg chalk stack: {" · ".join(l["pick"] for l in legs)}. '
                             f'Combined {combined:+d} — chalk favorites at near-even money.',
            }
    return None


def fetch_alt_line(game_id: str, market: str, side: str, target_line: float,
                    game_date: str) -> Optional[int]:
    """Look up real Odds API alt-line price at target_line (exact match).
    Returns None if not cached — caller falls back to teaser_price estimator.
    market: 'alternate_totals' | 'alternate_spreads'
    side:   'OVER' | 'UNDER' | 'HOME' | 'AWAY'
    """
    try:
        r = requests.get(f'{SB}/rest/v1/alt_line_snapshots',
                         headers=H_READ,
                         params={
                             'game_id': f'eq.{game_id}',
                             'market': f'eq.{market}',
                             'side': f'eq.{side}',
                             'line': f'eq.{target_line}',
                             'snapshot_date': f'eq.{game_date}',
                             'select': 'price', 'limit': '1'},
                         timeout=8)
        rows = r.json() if r.status_code == 200 else []
        return int(rows[0]['price']) if rows else None
    except Exception:
        return None


def build_teased_totals_combo(picks: list[dict], exclude_games: set = None) -> Optional[dict]:
    """Pair TWO total picks — tease each by 1.5-2 into higher-hit zones —
    combined for near-even money. 2026-08-18 per user: 'Red Sox game
    teased down to O 6.5 or 5.5 depending on value with another total
    we liked teased up or down.'

    This is the highest-EV Ledger product because both legs move to
    easier lines simultaneously. Only PRIME/STRONG total picks eligible."""
    exclude_games = exclude_games or set()
    # 2026-08-18: include LEAN totals — playbook total picks land LEAN on
    # v4-fallback games where MC probabilities are unavailable. Teasing
    # LEAN totals to easier lines still produces a defensible combo since
    # the tease itself moves us into higher-hit-rate territory.
    # 2026-09-11 PRIME-only gate. User directive: "the ledger should be
    # prime plays that are teased". Prior filter accepted PRIME/STRONG/LEAN
    # → 30d record was 7-13 (-2.95u); teasing lower-conviction totals into
    # "safer" zones didn't clear the -110 combined juice. Restrict to PRIME
    # so we're only teasing legs we already believe in.
    tease_candidates = [p for p in picks
                        if p['market'] == 'total'
                        and p['original_line'] is not None
                        and p['tier'] == 'PRIME'
                        and p.get('game_id') not in exclude_games]
    tease_candidates.sort(key=lambda p: -p.get('conviction', 0))
    if len(tease_candidates) < 2: return None

    def tease_leg(p, game_date):
        sport = p['sport']
        step = TEASER_STEP.get(sport, 1.5)
        orig_line = float(p['original_line'])
        orig_odds = p['original_odds']
        side = (p.get('side') or '').upper()
        if side == 'OVER': teased_line = orig_line - step
        else:              teased_line = orig_line + step
        # 2026-08-18: prefer REAL alt-line price from cache (pull_alt_lines.py)
        # over teaser_price estimator. Falls back to estimator if not cached.
        real_price = fetch_alt_line(p.get('game_id',''), 'alternate_totals',
                                     side, teased_line, game_date)
        teased_odds = real_price if real_price is not None \
                     else teaser_price(sport, 'total', orig_odds, step)
        price_source = 'book' if real_price is not None else 'estimator'
        return ({
            'sport': sport, 'game_id': p.get('game_id'),
            'matchup': p['matchup'], 'market': 'total',
            'pick': p['pick'], 'side': side,
            'original_odds': orig_odds,
            'original_line': orig_line, 'teased_line': teased_line,
            'teased_odds': teased_odds, 'price_source': price_source,
            'tier': p['tier'], 'conviction': p.get('conviction'),
        })

    gd = tease_candidates[0].get('game_date') or _et_today()
    leg_a = tease_leg(tease_candidates[0], gd)
    leg_b = tease_leg(tease_candidates[1], gd)
    combined = combined_american_odds([leg_a['teased_odds'], leg_b['teased_odds']])
    sports_in = {leg_a['sport'], leg_b['sport']}
    real_count = sum(1 for l in (leg_a, leg_b) if l.get('price_source') == 'book')
    return {
        'kind': 'teased_totals_combo',
        'sport_scope': next(iter(sports_in)) if len(sports_in) == 1 else 'MULTI',
        'legs': [leg_a, leg_b],
        'combined_odds': combined,
        'reasoning': f'Teased totals combo: {leg_a["pick"]} → {leg_a["teased_line"]} + '
                     f'{leg_b["pick"]} → {leg_b["teased_line"]}. '
                     f'Combined {combined:+d}. '
                     f'({real_count}/2 legs at real book prices, rest estimated.)',
    }


def build_teased_spreads_combo(picks: list[dict], exclude_games: set = None) -> Optional[dict]:
    """Pair TWO spread/RL picks — tease each into safer coverage zone.
    2026-08-18 per user: 'Could also tease spreads across sports like
    Reds +2.5.' Mirror of teased_totals_combo for run-line / point-spread.

    Tease direction:
      Favorite (line < 0): move toward 0 or positive (e.g., -1.5 → +0.5)
      Dog (line > 0):     move to more coverage (e.g., +1.5 → +3.0)
    Cross-sport eligible (MLB RL, NFL/NCAAF/NCAAB spread) — TEASER_STEP
    per sport keeps the math sane."""
    exclude_games = exclude_games or set()
    # 2026-09-11 PRIME-only gate (same rationale as build_teased_totals_combo).
    # Prior filter took LEAN/STRONG which pushed the 30d record to 4-5 (-3.10u)
    # once real book prices got locked in via alt-line lookup.
    tease_candidates = [p for p in picks
                        if p['market'] in ('rl', 'spread', 'runline')
                        and p['original_line'] is not None
                        and p['tier'] == 'PRIME'
                        and p.get('game_id') not in exclude_games]
    tease_candidates.sort(key=lambda p: -p.get('conviction', 0))
    if len(tease_candidates) < 2: return None

    def tease_leg(p, game_date):
        sport = p['sport']
        step = TEASER_STEP.get(sport, 1.5)
        # 2026-09-11 defense-in-depth. Re-sign from label even after
        # fetch_picks normalized it — some ledger builders receive picks
        # from other paths (chalk_parlay legs propagated as spread candidates,
        # or future refactors). "Team -1.5" must always end teased at
        # something ≤ orig, not deeper into fav territory.
        orig_line = _signed_spread_from_label(p.get('pick', ''), p['original_line'])
        if orig_line is None:
            orig_line = float(p['original_line'])
        orig_odds = p['original_odds']
        # orig_line is now signed: dog +1.5 → teased +3.0, fav -1.5 → teased 0.0
        teased_line = orig_line + step
        side = (p.get('side') or '').upper()
        real_price = fetch_alt_line(p.get('game_id',''), 'alternate_spreads',
                                     side, teased_line, game_date)
        teased_odds = real_price if real_price is not None \
                     else teaser_price(sport, p['market'], orig_odds, step)
        price_source = 'book' if real_price is not None else 'estimator'
        return {
            'sport': sport, 'game_id': p.get('game_id'),
            'matchup': p['matchup'], 'market': p['market'],
            'pick': p['pick'], 'side': side,
            'original_odds': orig_odds,
            'original_line': orig_line, 'teased_line': teased_line,
            'teased_odds': teased_odds, 'price_source': price_source,
            'tier': p['tier'], 'conviction': p.get('conviction'),
        }

    gd = tease_candidates[0].get('game_date') or _et_today()
    leg_a = tease_leg(tease_candidates[0], gd)
    leg_b = tease_leg(tease_candidates[1], gd)
    combined = combined_american_odds([leg_a['teased_odds'], leg_b['teased_odds']])
    # 2026-09-10 pricing gate. teased_spreads_combo was 4-5 (44%, -3.09u)
    # over 30d at avg combined -165 — upside-down math: risk 1u to win
    # ~0.6u at 44% is guaranteed to bleed. Require combined ≥ -110 to
    # publish; when the alt-line juice on both legs pushes the combined
    # below that, the combo shouldn't run.
    if combined < -110:
        return None
    sports_in = {leg_a['sport'], leg_b['sport']}
    real_count = sum(1 for l in (leg_a, leg_b) if l.get('price_source') == 'book')
    return {
        'kind': 'teased_spreads_combo',
        'sport_scope': next(iter(sports_in)) if len(sports_in) == 1 else 'MULTI',
        'legs': [leg_a, leg_b],
        'combined_odds': combined,
        'reasoning': f'Teased spreads combo: {leg_a["pick"]} → {leg_a["teased_line"]:+g} + '
                     f'{leg_b["pick"]} → {leg_b["teased_line"]:+g}. '
                     f'Combined {combined:+d}. '
                     f'({real_count}/2 legs at real book prices.)',
    }


def _dead_dog_parlay_KILLED(picks: list[dict], target_odds_range: tuple = (250, 700)) -> Optional[dict]:
    """DEPRECATED 2026-08-18: user feedback: 'bold dog does not make the
    cut in what should be chalky high confidence parlays and plays.'
    Kept only as a marker so future me doesn't reintroduce dog parlays.
    Ledger is the CHALK CONFIDENCE product. Dog moonshots don't fit."""
    return None


def _dead_dog_parlay_original(picks: list[dict], target_odds_range: tuple = (250, 700)) -> Optional[dict]:
    """Placeholder for the deleted dog-parlay body — real code lived here.
    See _dead_dog_parlay_KILLED for the rationale."""
    candidates = [p for p in picks
                  if p['market'] == 'ml'
                  and p['original_odds'] is not None
                  and 100 <= float(p['original_odds']) <= 220
                  and p['tier'] in ('PRIME', 'STRONG', 'LEAN')]
    tier_rank = {'PRIME': 0, 'STRONG': 1, 'LEAN': 2}
    candidates.sort(key=lambda p: (tier_rank.get(p['tier'], 9), -p.get('conviction', 0)))
    for n_legs in (3, 2):
        if len(candidates) < n_legs: continue
        legs = candidates[:n_legs]
        combined = combined_american_odds([p['original_odds'] for p in legs])
        if target_odds_range[0] <= combined <= target_odds_range[1]:
            sports_in = set(l['sport'] for l in legs)
            return {
                'kind': 'dog_parlay',
                'sport_scope': legs[0]['sport'] if len(sports_in) == 1 else 'MULTI',
                'legs': [{
                    'sport': l['sport'], 'game_id': l.get('game_id'),
                    'matchup': l['matchup'], 'market': l['market'],
                    'pick': l['pick'], 'original_odds': l['original_odds'],
                    'original_line': l['original_line'],
                    'teased_line': None, 'teased_odds': None,
                    'tier': l['tier'], 'conviction': l.get('conviction'),
                } for l in legs],
                'combined_odds': combined,
                'reasoning': f'{n_legs}-leg dog parlay: {" · ".join(l["pick"] for l in legs)}. '
                             f'Combined +{combined} — smaller hit but bigger payoff. '
                             f'All legs ensemble-endorsed at PRIME/STRONG/LEAN tier.',
            }
    return None


def build_mixed_parlay(picks: list[dict], target_odds_range: tuple = (150, 400)) -> Optional[dict]:
    """Combine 2-3 picks of mixed types (favs + dogs + totals + RLs) into a
    parlay landing in target_odds_range. Correlation-agnostic — takes best
    tier-ranked picks that produce clean parlay math. Filler when chalk +
    dog specialized parlays don't fire but the slate has good legs."""
    candidates = [p for p in picks
                  if p['original_odds'] is not None
                  and -350 <= float(p['original_odds']) <= 250
                  and p['tier'] in ('PRIME', 'STRONG', 'LEAN')]
    # Dedupe by game — no two legs from same game (correlation risk)
    seen_games = set()
    unique = []
    tier_rank = {'PRIME': 0, 'STRONG': 1, 'LEAN': 2}
    candidates.sort(key=lambda p: (tier_rank.get(p['tier'], 9), -p.get('conviction', 0)))
    for p in candidates:
        gid = p.get('game_id')
        if gid and gid in seen_games: continue
        seen_games.add(gid)
        unique.append(p)
    for n_legs in (3, 2):
        if len(unique) < n_legs: continue
        legs = unique[:n_legs]
        combined = combined_american_odds([p['original_odds'] for p in legs])
        if target_odds_range[0] <= combined <= target_odds_range[1]:
            sports_in = set(l['sport'] for l in legs)
            return {
                'kind': 'mixed_parlay',
                'sport_scope': legs[0]['sport'] if len(sports_in) == 1 else 'MULTI',
                'legs': [{
                    'sport': l['sport'], 'game_id': l.get('game_id'),
                    'matchup': l['matchup'], 'market': l['market'],
                    'pick': l['pick'], 'original_odds': l['original_odds'],
                    'original_line': l['original_line'],
                    'teased_line': None, 'teased_odds': None,
                    'tier': l['tier'], 'conviction': l.get('conviction'),
                } for l in legs],
                'combined_odds': combined,
                'reasoning': f'{n_legs}-leg mixed parlay: {" · ".join(l["pick"] for l in legs)}. '
                             f'Combined {"+" if combined > 0 else ""}{combined} — '
                             f'cross-market/cross-game ensemble picks.',
            }
    return None


def _teaser_meets_strict_criteria(p: dict) -> bool:
    """2026-09-10 gate. Teasers were 14-25 (36%, -2.57u) over 30d; -5.77u
    in the last 14 days alone. Root: teasing lines that don't move enough
    to justify. Require:
      - PRIME tier (drop STRONG-only teasers; the -5.77u bleed was in
        STRONG teasers where the model isn't confident enough for the
        payout hit that teasing takes).
      - Total picks: original line must be within key-number bracket
        so a step move crosses at least one common landing (MLB 7/8/9,
        NFL 41/44/47/51, NCAAF 45/49/52/56).
      - Spread/RL picks: fav ≥ 6 in NFL/NCAAF (step 6pts), or MLB RL fav
        (any). Small-fav teases don't gain enough coverage.
    """
    market = p['market']
    tier = p['tier']
    sport = p['sport']
    line = p.get('original_line')
    if line is None: return False
    if tier != 'PRIME':
        return False  # tier gate — the -5.77u bleed was mostly STRONG teasers
    try: line_f = float(line)
    except (TypeError, ValueError): return False
    if market == 'total':
        # Key-number bracket check: does a step move cross one?
        step = TEASER_STEP.get(sport, 1.5)
        side = str(p.get('side') or '').upper()
        teased = line_f - step if side == 'OVER' else line_f + step
        key_nums = {'MLB': (7, 7.5, 8, 8.5, 9),
                    'NFL': (41, 44, 47, 51),
                    'NCAAF': (45, 49, 52, 56)}.get(sport, ())
        # true if original is on one side of a key and teased is on the other
        for k in key_nums:
            if (line_f < k < teased) or (teased < k < line_f):
                return True
        return False
    if market in ('rl', 'spread', 'runline'):
        if sport in ('NFL', 'NCAAF'):
            return abs(line_f) >= 6.0  # need real spread to matter
        if sport == 'MLB':
            return line_f < 0  # RL fav only (fav -1.5 → +0.5 = huge)
        return False
    return False


def build_teaser(picks: list[dict], sport_filter: Optional[str] = None) -> Optional[dict]:
    """Build a teaser: move total or spread pick to higher-prob zone,
    pair with correlated leg to get even-money math.

    2026-09-10: added _teaser_meets_strict_criteria gate. Teasers 30d
    were 14-25 (36%, -2.57u), 14d -5.77u. Restrict to PRIME picks whose
    tease crosses a key number (total) or is a real spread (≥6 NFL/NCAAF).
    """
    # 2026-09-11 PRIME-only gate. Prior filter allowed STRONG legs; that
    # pushed 14d teaser record to -5.77u even with the strict-criteria
    # key-number check. User directive: "prime plays that are teased".
    tease_candidates = [p for p in picks
                        if p['market'] in ('total', 'rl', 'spread')
                        and p['original_line'] is not None
                        and p['tier'] == 'PRIME'
                        and (sport_filter is None or p['sport'] == sport_filter)
                        and _teaser_meets_strict_criteria(p)]
    if not tease_candidates: return None

    # Take strongest teaser candidate (highest conviction wins)
    tease_candidates.sort(key=lambda p: -p.get('conviction', 0))
    tease_pick = tease_candidates[0]
    sport = tease_pick['sport']
    step = TEASER_STEP.get(sport, 1.5)

    # Compute teased line + odds
    orig_line = float(tease_pick['original_line'])
    orig_odds = tease_pick['original_odds']
    side = (tease_pick.get('side') or '').upper()
    market = tease_pick['market']
    # Which direction is favorable?
    if market == 'total':
        # UNDER favors LOWER line, OVER favors LOWER line? No — over benefits from
        # LOWER line too... wait: teasing an OVER means bringing the line DOWN
        # (over 8.0 → over 6.5 is easier), UNDER means bringing UP (under 8.0
        # → under 9.5 is easier). Line move is toward the pick side.
        line_move = step
        if side == 'OVER': teased_line = orig_line - line_move
        else:               teased_line = orig_line + line_move
    elif market in ('rl', 'spread'):
        # RL fav (-1.5) teased to (+0.0 or +1.5) — line moves toward pick's advantage
        # Dog (+1.5) teased to (+3.0) — line moves toward more coverage
        line_move = step
        if orig_line < 0:  # favorite
            teased_line = orig_line + line_move
        else:              # dog
            teased_line = orig_line + line_move
    else:
        return None

    teased_odds = teaser_price(sport, market, orig_odds, line_move)

    # Pair with correlated leg: another PRIME pick in the same sport.
    # 2026-09-11: tightened from PRIME/STRONG to PRIME-only (see above).
    pair_candidates = [p for p in picks
                       if p['sport'] == sport and p['game_id'] != tease_pick['game_id']
                       and p['tier'] == 'PRIME'
                       and p['original_odds'] is not None
                       and -200 <= float(p['original_odds']) <= 150]
    if not pair_candidates: return None
    pair_candidates.sort(key=lambda p: -p.get('conviction', 0))
    pair = pair_candidates[0]

    legs_out = [
        {
            'sport': sport, 'game_id': tease_pick.get('game_id'),
            'matchup': tease_pick['matchup'], 'market': market,
            'pick': tease_pick['pick'], 'original_odds': orig_odds,
            'original_line': orig_line, 'teased_line': teased_line,
            'teased_odds': teased_odds, 'tier': tease_pick['tier'],
            'conviction': tease_pick.get('conviction'),
        },
        {
            'sport': sport, 'game_id': pair.get('game_id'),
            'matchup': pair['matchup'], 'market': pair['market'],
            'pick': pair['pick'], 'original_odds': pair['original_odds'],
            'original_line': pair['original_line'],
            'teased_line': None, 'teased_odds': None,
            'tier': pair['tier'], 'conviction': pair.get('conviction'),
        },
    ]
    combined = combined_american_odds([teased_odds, pair['original_odds']])

    return {
        'kind': 'teaser',
        'sport_scope': sport,
        'legs': legs_out,
        'combined_odds': combined,
        'reasoning': f'Teaser: {tease_pick["pick"]} → {teased_line} (higher hit %). '
                     f'Paired with {pair["pick"]} for {"+" if combined>0 else ""}{combined} even-money math.',
    }


def build_prime_teased_single(picks: list[dict], exclude_games: set = None) -> Optional[dict]:
    """Build a SINGLE-leg teased play on the highest-conviction PRIME
    total/spread pick — the "cheat the line for more juice + better hit
    probability" pattern Andy asked for on 2026-09-15.

    Unlike build_teaser (which requires a paired PRIME leg and often
    silently no-ops when the slate has only one strong pick), this
    returns a single-leg suggestion suitable as a solo Ledger play.

    Gate: PRIME tier ONLY, market in (total, rl, spread), original_line
    present, absolute teased_odds cap at -300 (juice ceiling — beyond
    that even the improved hit prob doesn't clear break-even).

    Rationale: recent 50-pick Ledger audit found chalk_parlay +0.75u
    ONLY positive kind. Everything else (teased_totals_combo,
    teased_spreads_combo, teaser) lost money. User directive: kill the
    losers but avoid empty Ledger days. Single-leg PRIME teased fills
    the gap with the family that has EV structurally — cheated PRIMEs.
    """
    exclude_games = exclude_games or set()
    tease_candidates = [
        p for p in picks
        if p.get('tier') == 'PRIME'
        and p.get('market') in ('total', 'rl', 'spread')
        and p.get('original_line') is not None
        and p.get('original_odds') is not None
        and p.get('game_id') not in exclude_games
    ]
    if not tease_candidates:
        return None

    # Highest conviction wins; break ties toward totals over spreads
    # (totals crossing key numbers reliably, spreads have more variance).
    tease_candidates.sort(key=lambda p: (-p.get('conviction', 0),
                                         0 if p['market'] == 'total' else 1))

    # 2026-09-15 LR-agreement gate. Same rationale as the POTD gate
    # (d07e8425) — LR total shadow is our proven-85%-L30 signal. If LR
    # disagrees with a candidate PRIME pick's side, skip. Walk down the
    # sorted list until we find a candidate LR agrees with (or run out).
    #
    # LR direction rule: for totals, p_over >= 0.60 supports OVER,
    # p_over <= 0.40 supports UNDER. For ML/RL/spread, p_home_win
    # >= 0.60 supports HOME, <= 0.40 supports AWAY. Gate uses the
    # side-appropriate p threshold; skips silently if LR shadow is
    # absent (rare — most PRIME picks carry one).
    LR_GATE = 0.60
    pick = None
    skipped_lr = []
    for cand in tease_candidates:
        side = (cand.get('side') or '').upper()
        market = cand.get('market')
        p_support = None
        if market == 'total':
            lts = cand.get('_lr_total_shadow') or {}
            p_over = lts.get('p_over') if isinstance(lts, dict) else None
            if p_over is not None:
                p_over = float(p_over)
                p_support = p_over if side == 'OVER' else (1 - p_over)
        elif market in ('rl', 'spread'):
            lms = cand.get('_lr_ml_shadow') or {}
            p_home = lms.get('p_home_win') if isinstance(lms, dict) else None
            if p_home is not None:
                p_home = float(p_home)
                p_support = p_home if side == 'HOME' else (1 - p_home)
        # No LR data → let it through (backward-compat with sports that
        # don't have LR wired yet). Only DROP when LR is present and
        # below gate.
        if p_support is not None and p_support < LR_GATE:
            skipped_lr.append(f"{cand.get('pick')} p={p_support:.2f}")
            continue
        pick = cand
        break

    if pick is None:
        if skipped_lr:
            print(f'  ⏸ PRIME teased single: {len(skipped_lr)} candidates skipped by LR gate — no eligible pick')
        return None
    sport = pick['sport']
    step = TEASER_STEP.get(sport, 1.5)
    orig_line = float(pick['original_line'])
    orig_odds = pick['original_odds']
    side = (pick.get('side') or '').upper()
    market = pick['market']

    if market == 'total':
        if side == 'OVER': teased_line = orig_line - step
        else:              teased_line = orig_line + step
    elif market in ('rl', 'spread'):
        # Move toward pick's coverage regardless of fav/dog
        teased_line = orig_line + step if orig_line < 0 else orig_line + step
    else:
        return None

    teased_odds = teaser_price(sport, market, orig_odds, step)
    # Juice ceiling: even PRIME EV can't survive worse than -300.
    if teased_odds is None or teased_odds < -300:
        return None

    return {
        'kind': 'prime_teased_single',
        'sport_scope': sport,
        'legs': [{
            'sport': sport, 'game_id': pick.get('game_id'),
            'matchup': pick['matchup'], 'market': market,
            'pick': pick['pick'], 'original_odds': orig_odds,
            'original_line': orig_line, 'teased_line': teased_line,
            'teased_odds': teased_odds, 'tier': pick['tier'],
            'conviction': pick.get('conviction'),
            'side': side or None,
        }],
        'combined_odds': teased_odds,
        'reasoning': (
            f'PRIME teased single: {pick["pick"]} → {teased_line} @ '
            f'{"+" if teased_odds > 0 else ""}{teased_odds}. Cheated {step} '
            f'{"runs" if sport == "MLB" else "points"} off the line for higher '
            f'hit prob at PRIME conviction {pick.get("conviction")}.'
        ),
    }


# ═══════════════════════════════════════════════════════════════════════
# WRITE + RUN
# ═══════════════════════════════════════════════════════════════════════

def clear_todays(game_date: str) -> None:
    """Delete today's auto-generated suggestions so re-runs replace cleanly."""
    try:
        requests.delete(f'{SB}/rest/v1/ledger_suggestions'
                        f'?game_date=eq.{game_date}&auto_generated=eq.true',
                        headers={**H_WRITE}, timeout=10)
    except Exception: pass


def write_suggestion(sugg: dict, game_date: str, rank: int, dry_run: bool = False) -> bool:
    payload = {
        'game_date': game_date,
        'kind': sugg['kind'],
        'sport_scope': sugg['sport_scope'],
        'legs': sugg['legs'],
        'combined_odds': sugg['combined_odds'],
        'reasoning': sugg.get('reasoning', ''),
        'rank': rank,
        'auto_generated': True,
    }
    if dry_run: return True
    try:
        # 2026-09-17: request the inserted id back so publish_lock can
        # snapshot this ledger suggestion at publish time. market = the
        # ledger `kind` (chalk_parlay / prime_teased_single / etc).
        # Fail-soft on lock; the ledger write is what matters.
        r = requests.post(
            f'{SB}/rest/v1/ledger_suggestions',
            headers={**H_WRITE, 'Prefer': 'return=representation'},
            json=payload, timeout=10,
        )
        if r.status_code not in (200, 201, 204):
            return False
        try:
            _rows = r.json() if r.text else []
            _sid = _rows[0].get('id') if isinstance(_rows, list) and _rows else None
            if _sid:
                from prop_publish_lock import lock_publish as _lock
                _sport = (sugg.get('sport_scope') or 'ALL').upper()
                _lock(_sport, sugg['kind'], _sid,
                      None,   # ledger suggestions don't carry PRIME/STRONG tier
                      None,   # no per-suggestion conviction
                      'ledger')
        except Exception:
            pass
        return True
    except Exception:
        return False


def _et_today() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date().isoformat()


def run(game_date: Optional[str] = None, sports: Optional[list[str]] = None, dry_run: bool = False):
    gd = game_date or _et_today()
    sports = sports or list(CTX_TABLE.keys())
    print(f'=== generate_ledger · {gd} · {"/".join(sports)}{" [DRY]" if dry_run else ""} ===\n')

    picks = fetch_picks(gd, sports)
    chalk_pool = fetch_chalk_candidates(gd, sports)
    # Union: ensemble picks (for teasers + non-chalk) + chalk candidates
    # (for chalk trio when ensemble didn't back the fav side).
    combined_pool = picks + chalk_pool
    print(f'  fetched {len(picks)} ensemble picks + {len(chalk_pool)} chalk candidates')
    if not combined_pool:
        print('  no picks to build combos from — skipping')
        return

    if not dry_run:
        clear_todays(gd)

    suggestions = []
    # Track games used across suggestions so Reds ML doesn't appear in
    # 3 different combos when the slate has other viable picks (user's
    # 8/18 feedback: "two teaser options both on Reds when idk if Reds
    # was that high confident").
    used_games: set = set()

    def register(sugg):
        for l in sugg.get('legs', []):
            gid = l.get('game_id')
            if gid: used_games.add(gid)

    # 1. Chalk trio — 2-3 heavy favorites, combined near even money.
    # THIS IS THE FLAGSHIP LEDGER PRODUCT per 2026-08-18 user redesign.
    chalk = build_chalk_parlay(combined_pool, exclude_games=used_games)
    if chalk:
        suggestions.append(chalk); register(chalk)
        # Label from the actual leg count. The app fixed this on 09-03; this
        # log kept saying TRIO for a 2-leg parlay, so pipeline output disagreed
        # with what users saw.
        _n = len(chalk['legs'])
        _name = {2: 'DUO', 3: 'TRIO', 4: 'QUAD', 5: 'QUINT'}.get(_n, 'PARLAY')
        print(f'  ✓ CHALK {_name}: {chalk["combined_odds"]:+d} · {_n} legs')

    # 2026-09-15 LEDGER DISCIPLINE PASS. 50-pick audit found only
    # chalk_parlay positive (+0.75u). Every other kind bled:
    #   teased_totals_combo -1.45u (n=19 · 47%)
    #   teaser              -3.65u (n=6 · 17%)
    #   teased_spreads_combo -2.00u (n=2 · 0%)
    #   chalk_prop_parlay   -5.00u (already dead-pathed)
    # Total Ledger: -11.35u over 50 picks (-22.7% ROI).
    #
    # User directive 2026-09-15: kill the losers, avoid empty Ledger
    # days. Replace the 3 losing kinds with `build_prime_teased_single`
    # — a SINGLE-leg PRIME tease that cheats the line for higher hit
    # prob without the pair-math tax. Keeps Ledger at 1-2 plays/day
    # while dropping the losing kinds.
    LEDGER_MULTI_TEASE_KILL = True

    if not LEDGER_MULTI_TEASE_KILL:
        # DEAD PATH kept for archaeology + fast rollback. Re-enable by
        # flipping the flag above.
        teased_totals = build_teased_totals_combo(picks, exclude_games=used_games)
        if teased_totals:
            suggestions.append(teased_totals); register(teased_totals)
            print(f'  ✓ TEASED TOTALS COMBO: {teased_totals["combined_odds"]:+d}')
        teased_spreads = build_teased_spreads_combo(picks, exclude_games=used_games)
        if teased_spreads:
            suggestions.append(teased_spreads); register(teased_spreads)
            print(f'  ✓ TEASED SPREADS COMBO: {teased_spreads["combined_odds"]:+d}')
        for sf in ('MLB', 'NFL', 'NCAAF', 'NCAAB'):
            t = build_teaser(picks, sport_filter=sf)
            if t and all(l.get('game_id') not in used_games for l in t['legs']):
                suggestions.append(t); register(t)
                print(f'  ✓ {sf} TEASER: {t["combined_odds"]:+d}')

    # 2. Single-leg PRIME teased — KILLED 2026-09-24 per Andy.
    #
    # "the prime_teased_single for the ledger is useless — the point is a 2-3
    # leg parlay for about even money of plays we like but cheated."
    #
    # He is right, and the record agrees: 5-4 but -2.37u. A single teased leg
    # pays for the cheated line and gets nothing back, because there is no
    # parlay multiplier to cover the juice. Today's suggestion was a one-leg
    # tease at -245 — the exact opposite of the even-money target. The 09-15
    # note above called it "the winning cheat" on n=0 graded; nine days later it
    # is the second-worst kind in the set.
    #
    # It was introduced to "avoid empty Ledger days" after the three multi-leg
    # teasers were killed. That trade was wrong: shipping a -245 single to fill
    # a slot is worse than shipping nothing. An empty Ledger day is honest.
    #
    # WHAT REPLACES IT is the multi-leg teased combo Andy specced — 2-3 legs,
    # each teased in the FAVOURABLE direction (U46.5 -> U51.5, dog +6.5 ->
    # +14.5), priced together near even money. That is a real build, not a flag
    # flip, and the teaser edge lives in crossing key numbers (3 and 7 in
    # football; college basketball has no such clustering and is the better
    # fit). Until it exists and is measured, the Ledger ships chalk_parlay plus
    # whatever is entered by hand — see ledger_manual_entry.py.
    LEDGER_PRIME_TEASED_SINGLE_KILL = True

    if not LEDGER_PRIME_TEASED_SINGLE_KILL:
        # DEAD PATH kept for rollback, same convention as the multi-tease kill.
        prime_teased = build_prime_teased_single(picks, exclude_games=used_games)
        if prime_teased:
            suggestions.append(prime_teased); register(prime_teased)
            leg0 = prime_teased['legs'][0]
            print(f'  ✓ PRIME TEASED SINGLE: {leg0["pick"]} → {leg0["teased_line"]} '
                  f'@ {"+" if leg0["teased_odds"]>0 else ""}{leg0["teased_odds"]} '
                  f'(conv {leg0["conviction"]})')

    # 5. Hits parlay — KILLED 2026-09-10 per 30d audit.
    # Record: 1-3 (25%) at avg +188 = -0.60u. Occupying a Ledger slot that
    # should go to chalk_parlay (48% at +131 = +7.35u profitable). Users
    # get more value from a second chalk_parlay variant than from a hits
    # parlay whose small-sample negative is unlikely to reverse — hits_over
    # 0.5 is a coin-flip market pre-juice.
    if False and 'MLB' in sports:  # DEAD PATH — leaving for archaeology
        hit_legs = fetch_hits_over_legs(gd)
        if hit_legs:
            hits_parlay = build_hits_parlay(hit_legs)
            if hits_parlay:
                suggestions.append(hits_parlay)

    # 6. Chalk PROP parlay — KILLED 2026-09-11 per 30d audit.
    # Record: 3-7 (30%, -3.98u). Props can't be teased into safer zones the
    # way spreads/totals can, and combining 3+ prop legs at PRIME conviction
    # is still hostile parlay math. User directive: Ledger = "prime plays
    # that are teased" — props don't fit that model. Left as dead path
    # for archaeology; re-enable requires a teased-props approach.
    if False:  # DEAD PATH
        for prop_sport in ('MLB', 'NFL'):
            if prop_sport not in sports: continue
            prime_props = fetch_prime_props(gd, sport=prop_sport)
            if not prime_props: continue
            chalk_prop = build_chalk_prop_parlay(prime_props, exclude_games=used_games)
            if chalk_prop:
                suggestions.append(chalk_prop); register(chalk_prop)
                print(f'  ✓ {prop_sport} CHALK PROP PARLAY: {chalk_prop["combined_odds"]:+d} · '
                      f'{len(chalk_prop["legs"])} legs')

    written = 0
    for i, sugg in enumerate(suggestions, 1):
        if write_suggestion(sugg, gd, rank=i, dry_run=dry_run):
            written += 1

    print(f'\n  {"[DRY] " if dry_run else ""}wrote {written} suggestions')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--date', help='YYYY-MM-DD (default: today ET)')
    p.add_argument('--sport', help='Restrict to one sport (default: all)')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    sports = [args.sport] if args.sport else None
    run(game_date=args.date, sports=sports, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
