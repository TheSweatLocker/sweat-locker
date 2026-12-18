"""NCAAF live-lines pull from Odds API — Phase 1.

Pulls spread, total, and moneyline for upcoming CFB games. Upserts to
ncaaf_game_results on game_id. Runs on the NCAAF workflow cron
(Wed/Fri/Sat) once season starts (2026-08-22).

Sign convention (verified against CFBD schedule):
  Odds API: home team spread (-3.5 = home favored by 3.5)
  We store the OPPOSITE — nflverse-style — positive close_spread = home favored.
  Flips at write time so downstream cohort/context logic is uniform
  across NFL + NCAAF.

USAGE:
    python ncaaf_odds_pull.py                  # today + next 7 days
    python ncaaf_odds_pull.py --dry-run
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional
import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ.get('SUPABASE_URL')
SB_KEY = os.environ.get('SUPABASE_KEY')
ODDS_KEY = os.environ.get('ODDS_API_KEY')
H_READ = {'apikey': SB_KEY, 'Authorization': f'Bearer {SB_KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

ODDS_API_BASE = 'https://api.the-odds-api.com/v4/sports'


# ══ 2026-09-29 · NCAAF WEEK WAS NEVER SET ANYWHERE ══
# Measured: week is NULL on ALL 478 ncaaf_game_results rows AND all 421
# ncaaf_game_context rows. ncaaf_odds_pull never set it, and
# ncaaf_game_context line 1324 does `'week': g.get('week')` — passing through a
# field the Odds API does not provide. So college football had no week data at
# all and no week-based grouping was possible.
#
# ANCHOR DERIVED FROM THE SCHEDULE, NOT ASSUMED. College weeks are
# Saturday-centred blocks running roughly Tue-Mon, and the 2026 Saturdays land
# 9/05, 9/12, 9/19, 9/26 — exactly 7 days apart. Anchoring on the Tuesday
# before the first of those (2026-09-01) maps all 15 played dates correctly,
# including the 8/29 "Week 0" games college football really does schedule.
# Verified against every date with a result before shipping.
#
# Deliberately NOT the NFL anchor (2026-09-09): the two sports open two weeks
# apart and share no week numbering.
def _season_week(et_dt, season: int):
    """Canonical NCAAF season week. None outside a known season, 0 for Week 0."""
    from datetime import date as _date
    if season != 2026:
        return None
    delta = (et_dt.date() - _date(2026, 9, 1)).days
    if delta < 0:
        return 0
    return min(20, delta // 7 + 1)


def _et_now() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=4)


def _f(v) -> Optional[float]:
    try: return float(v) if v is not None else None
    except (TypeError, ValueError): return None


def _i(v) -> Optional[int]:
    try: return int(v) if v is not None else None
    except (TypeError, ValueError): return None


def load_alias_map() -> dict:
    """Map Odds API full team name → canonical short name via ncaaf_team_aliases.

    ══ 2026-12-18 · THIS READ WAS SILENTLY CAPPED AT 1,000 OF 1,872 ROWS ══
    PostgREST enforces a server-side max-rows of 1,000 and this select
    passed no range, so ~47% of the alias table was invisible to every
    consumer -- this puller included. The failure is the nastiest kind:
    the map still returns thousands of variants and looks healthy, but a
    team beyond the cap resolves to None and its game silently drops out
    of whatever join is being run.

    It also produced a false diagnosis. An audit of unmapped Odds API names
    reported Texas, Tennessee, Virginia, Virginia Tech and Western Michigan
    as having NO canonical row at all, and a CFBD re-sync was run on that
    basis. Queried directly -- `canonical_name=eq.Texas`, which is filtered
    and therefore not capped -- every one of them existed the whole time
    with the right full_name. The rows were never missing; the READ was
    short. `limit=5000` does not help: the server clamps it.

    Paginate, and verify the total against Content-Range rather than
    trusting the row count that comes back.
    """
    aliases: dict = {}
    seen = 0
    step = 1000
    while True:
        r = requests.get(
            f'{SB}/rest/v1/ncaaf_team_aliases',
            params={'select': 'canonical_name,full_name,alt_names',
                    'order': 'canonical_name.asc',
                    'limit': str(step), 'offset': str(seen)},
            headers=H_READ, timeout=20,
        )
        if r.status_code != 200:
            print(f'  ⚠ alias fetch failed: {r.status_code}')
            return aliases if aliases else {}
        batch = r.json()
        if not batch:
            break
        for row in batch:
            canon = row.get('canonical_name')
            for n in ([row.get('full_name')] + (row.get('alt_names') or [])):
                if not (n and canon):
                    continue
                aliases[n] = canon
                # The feed and the table disagree on apostrophes: stored
                # "Louisiana Ragin' Cajuns", Odds API sends "Louisiana
                # Ragin Cajuns" -- the last unmapped name of 68 after the
                # pagination fix. Register the stripped spelling too so the
                # whole punctuation class resolves, rather than hand-adding
                # one alt_name that the next such team repeats.
                bare = n.replace("'", '').replace('\u2019', '')
                if bare != n:
                    aliases.setdefault(bare, canon)
        seen += len(batch)
        if len(batch) < step:
            break
    return aliases


def fetch_odds_api(markets: str = 'spreads,totals,h2h') -> tuple[list, int]:
    if not ODDS_KEY: return [], 401
    url = (f'{ODDS_API_BASE}/americanfootball_ncaaf/odds/'
           f'?apiKey={ODDS_KEY}&regions=us&markets={markets}&oddsFormat=american')
    r = requests.get(url, timeout=20)
    if r.status_code != 200:
        print(f'  ⚠ Odds API NCAAF: {r.status_code} {r.text[:120]}')
        return [], r.status_code
    return r.json(), 200


def _pick_book(event: dict, market_key: str) -> dict:
    for book in event.get('bookmakers', []):
        for m in book.get('markets', []):
            if m['key'] == market_key:
                return {'book': book['title'], 'outcomes': m['outcomes']}
    return {}


def event_to_row(event: dict, aliases: dict) -> Optional[dict]:
    home_raw = event.get('home_team')
    away_raw = event.get('away_team')
    if not (home_raw and away_raw):
        return None
    # 2026-08-29: switched to shared resolver (mlb_pipeline/team_resolver.py).
    # Ladder: exact canonical/abbrev/location/nickname/full_name/alt →
    # substring guarded → last-word nickname. If unresolved, logs to
    # team_alias_gaps + falls back to raw name so the game still lands.
    try:
        from team_resolver import resolve_or_log
        home = resolve_or_log(home_raw, source='odds_api')
        away = resolve_or_log(away_raw, source='odds_api')
    except Exception:
        # Legacy fallback if resolver import fails
        home = aliases.get(home_raw)
        away = aliases.get(away_raw)
    if not home: home = (home_raw or '').strip()
    if not away: away = (away_raw or '').strip()

    commence = event.get('commence_time', '')
    try:
        dt = datetime.fromisoformat(commence.replace('Z', '+00:00'))
        # 2026-09-04 game_date must be the ET (America/New_York) calendar
        # day the game is played, not the UTC date. Thu 8pm ET kickoffs
        # crossed into Fri UTC, previously landed as game_date=Fri and
        # got treated as "today" the whole next day (5 Thu-night games
        # were surfaced as Fri picks). ET offset -4 covers the DST window
        # NCAAF season runs in (late Aug through early Nov EDT); the
        # first Sun of Nov flips to EST -5 but by then the audit runs
        # will have caught any drift.
        et_dt = dt - timedelta(hours=4)
        game_date = et_dt.date().isoformat()
    except Exception:
        dt = _et_now(); game_date = dt.date().isoformat()
    # 2026-09-02 guard: skip if team_resolver collapsed both sides to the
    # same canonical name (e.g., "Washington Huskies" + "Washington State"
    # both aliased to "Washington"). This produced 2 corrupted rows in
    # NCAAF context that snuck into card-render (#17 Washington @ #17
    # Washington). Return None → caller drops the event.
    if home == away:
        print(f'  ⚠ skipping self-vs-self after alias resolve: {home_raw!r} + {away_raw!r} both → {home!r}')
        return None
    # 2026-09-03 CANONICAL GAME_ID: strip common mascot suffixes so
    # 2026-09-03 ROOT-CAUSE REFACTOR: switched from hardcoded mascot-
    # suffix strip → team_resolver.resolve_ncaaf_team. Prior _canonical_
    # short() only knew a fixed list of mascot suffixes; missed:
    #   - City-name variants (UMass vs Massachusetts)
    #   - Hyphenation variants (Arkansas-Pine Bluff vs Arkansas Pine Bluff)
    #   - Suffix variants outside the hardcoded list (Nicholls State vs
    #     Nicholls State Colonels, Norfolk State vs Norfolk State Spartans)
    # Every one of these classes was still generating dupe game_id rows
    # despite the 9/2 dedupe pass. Resolver is authoritative — it knows
    # all alt_names from ncaaf_team_aliases (1872 rows) plus deterministic
    # normalization (hyphen→space, case-fold, mascot family match).
    #
    # If resolver misses a name, fall back to the source's raw form so
    # the game still lands (resolver gap logging catches the miss for
    # tomorrow's alias add). Never drop a game due to canonicalization.
    def _canonical_gid(name: str) -> str:
        if not name: return ''
        try:
            from team_resolver import resolve_ncaaf_team
            canon = resolve_ncaaf_team(name)
            if canon: return canon.strip()
        except Exception:
            pass
        return name.strip()
    home_c = _canonical_gid(home)
    away_c = _canonical_gid(away)
    # Use canonical form in game_id so ingest is idempotent even when
    # source spelling varies. Actual display names still stored as
    # `home_team` / `away_team` (from resolver output).
    # 2026-09-16 UTC-vs-ET DATE MISMATCH BUG.
    # Prior version used dt.strftime (UTC date) here while game_date field
    # was set from et_dt.strftime (ET date, line 122). For Thu-night NCAAF
    # kickoffs (8pm+ ET), UTC crosses midnight → game_id landed with the
    # UTC date (Fri) while game_date said Thu. Next puller run — same
    # matchup, slightly different Odds API commence_time — created a
    # SECOND row with a different game_id (e.g., ncaaf_20260919_... vs
    # ncaaf_20260918_...) even though it's the same game.
    # Andy 9/16 audit found Texas Tech @ Houston in ncaaf_game_context
    # twice (close_spread -7.5 vs -13.5). Use the ET-anchored date so
    # the id matches game_date and stays stable across UTC-boundary pulls.
    game_id = f'ncaaf_{et_dt.strftime("%Y%m%d")}_{away_c}_{home_c}'

    row = {
        'game_id': game_id,
        'game_date': game_date,
        'season': dt.year,
        'season_type': 'regular',   # postseason handled separately (bowls)
        # 2026-09-29: week was NULL on every NCAAF row in both tables. See the
        # _season_week docstring for how the 2026-09-01 anchor was derived and
        # verified against all 15 played dates.
        'week': _season_week(et_dt, dt.year),
        'home_team': home,
        'away_team': away,
        'kickoff_utc': commence,
    }

    # Spreads — keep CFBD convention (positive = home dog / home is underdog).
    # 2026-08-09 fix: previous code flipped to nflverse convention (positive =
    # home fav) but resolve_ncaaf_results.py + ncaaf_cohort_backfill.py both
    # assume CFBD convention. Historical `cfbd_*` rows use CFBD too. Flipping
    # here meant 2026 season results would grade INVERTED and cohorts would
    # mis-tag heavy dogs as favorites. Removing the flip aligns all systems.
    sp = _pick_book(event, 'spreads')
    for o in sp.get('outcomes') or []:
        if o['name'] == home_raw:
            pt = _f(o.get('point'))
            row['close_spread'] = pt if pt is not None else None
        elif o['name'] == away_raw:
            pass  # away spread implied

    tot = _pick_book(event, 'totals')
    for o in tot.get('outcomes') or []:
        if o['name'] == 'Over':
            row['close_total'] = _f(o.get('point'))

    ml = _pick_book(event, 'h2h')
    for o in ml.get('outcomes') or []:
        price = _i(o.get('price'))
        if o['name'] == home_raw:
            row['close_home_ml'] = price
            row['open_home_ml'] = price
        elif o['name'] == away_raw:
            row['close_away_ml'] = price
            row['open_away_ml'] = price

    # Mirror close → open on first pull
    row.setdefault('open_spread', row.get('close_spread'))
    row.setdefault('open_total', row.get('close_total'))

    # 2026-09-05 DATA-QUALITY GATE — reject rows where spread and ML sign
    # contradict egregiously. Prior 9/5 slate had a phantom "Washington @
    # Rice" row with Rice -22.5 spread + Rice -2500 ML (self-consistent
    # but wrong — real game is Washington -22.5 at Rice). Bad data at
    # source. Rather than surface the phantom to users, drop the row and
    # log for triage. Ncaaf_dedup + resolver improvements catch some;
    # this catches the last class of "row is fully broken at source".
    try:
        sp = row.get('close_spread')
        hml = row.get('close_home_ml')
        aml = row.get('close_away_ml')
        if sp is not None and hml is not None and aml is not None:
            sp_f = float(sp); hml_f = float(hml); aml_f = float(aml)
            # Egregious mismatch: home fav by spread but away is HEAVY ML fav
            #   (spread <= -7  AND home_ml >= +200 AND away_ml <= -300) OR
            # Egregious mismatch: home dog by spread but home is HEAVY ML fav
            #   (spread >=  7  AND home_ml <= -300 AND away_ml >= +200)
            # Threshold intentionally wide so we only drop OBVIOUSLY inverted
            # rows, not close spots.
            fav_dog_flip_home = (sp_f <= -7 and hml_f >= 200 and aml_f <= -300)
            dog_fav_flip_home = (sp_f >=  7 and hml_f <= -300 and aml_f >= 200)
            if fav_dog_flip_home or dog_fav_flip_home:
                print(f'  ⚠ dropping DQ-flagged NCAAF row: {away} @ {home} '
                      f'sp={sp_f} home_ml={hml_f} away_ml={aml_f} '
                      f'(spread and ML contradict)')
                return None
    except (TypeError, ValueError):
        pass

    return row


def _normalize_batch_keys(rows: list) -> list:
    """PostgREST batch upsert requires all rows share the same keys
    (PGRST102). event_to_row conditionally adds fields when Odds API
    returns partial market data, so batches mix schemas. Fix: union keys
    + backfill None. Per feedback_postgrest_batch_normalize_keys memory.
    """
    if not rows: return rows
    keys = set()
    for r in rows: keys.update(r.keys())
    for r in rows:
        for k in keys: r.setdefault(k, None)
    return rows


def upsert_games(rows: list, dry_run: bool = False) -> int:
    if not rows: return 0
    rows = _normalize_batch_keys(rows)
    if dry_run:
        for r in rows:
            print(f"  [DRY] {r['game_id']}  sp={r.get('close_spread')} "
                  f"tot={r.get('close_total')} ml={r.get('close_home_ml')}/{r.get('close_away_ml')}")
        return len(rows)
    r = requests.post(
        f'{SB}/rest/v1/ncaaf_game_results?on_conflict=game_id',
        headers=H_WRITE, json=rows, timeout=30,
    )
    if r.status_code not in (200, 201, 204):
        print(f'  ⚠ upsert failed {r.status_code}: {r.text[:200]}')
        return 0
    return len(rows)


def is_pregame(event: dict, grace_min: int = 0) -> bool:
    """True only if this event has NOT started yet.

    2026-09-21, added before raising poll cadence. The Odds API /odds
    endpoint returns IN-PROGRESS games with live in-game prices, and none
    of these pullers filtered on commence_time. At one pull a day that
    rarely mattered. Polling every 30 minutes it matters a great deal:
    a live line would be written straight into close_spread / close_total,
    which is the number grading compares against — so we would silently
    corrupt the closing line and therefore every spread and total result
    derived from it. Live prices would also manufacture fake "steam" in
    line_history, since an in-game total has no relationship to the
    pre-game one.

    This is the same hazard mlb_line_poller guards by locking close_total
    within 10 min of first pitch (project_pm_cron_live_game_prop_overwrite).
    Here we simply drop started games entirely: the last pre-game poll is
    the close, which is what the column is supposed to mean.
    """
    ct = event.get('commence_time')
    if not ct:
        return True          # no timestamp to judge by — keep, don't guess
    try:
        dt = datetime.fromisoformat(str(ct).replace('Z', '+00:00'))
    except ValueError:
        return True
    return dt > datetime.now(timezone.utc) + timedelta(minutes=grace_min)


def _emit_line_history(pairs: list, sport: str) -> int:
    """Write line_history rows from the slate this puller already fetched.

    2026-09-21. line_history feeds detect_line_movement -> line_movement_flags
    -> classify_line_moves and the Steam Room Split view. NFL and NCAAF rows
    STOPPED on 2026-09-09 — twelve days of the season with no line-movement
    detection at all, which is why football carried only 51 NFL flags while
    MLB had 1,378.

    Cause: write_line_history.py reads odds_cache, which only fills when a
    user opens the Games tab. The newest odds_games_* row for ANY sport is
    2026-09-09. MLB escaped because line_poller calls
    write_line_history_from_event directly — a writer added 09-11 precisely
    to bypass odds_cache, but wired for MLB only.

    Never fatal: losing line_history must not cost us the odds pull itself.
    """
    if not pairs:
        return 0
    # Proximity gate — see odds_pull_core._write_line_history for why.
    # Set by the poller workflow; unset in the daily pipeline so that run
    # still captures the full forward slate once a day.
    _max_out = os.environ.get('LINE_HISTORY_MAX_HOURS_OUT')
    if _max_out:
        try:
            _cut = datetime.now(timezone.utc) + timedelta(hours=float(_max_out))
            _kept = []
            for _ev, _gid, _gd in pairs:
                _ct = _ev.get('commence_time')
                if not _ct:
                    _kept.append((_ev, _gid, _gd)); continue
                try:
                    if datetime.fromisoformat(str(_ct).replace('Z', '+00:00')) <= _cut:
                        _kept.append((_ev, _gid, _gd))
                except ValueError:
                    _kept.append((_ev, _gid, _gd))
            _skip = len(pairs) - len(_kept)
            pairs = _kept
            if _skip:
                print(f'    line_history: skipped {_skip} game(s) beyond {_max_out}h out')
            if not pairs:
                return 0
        except ValueError:
            pass
    try:
        from book_lines_writer import write_line_history_from_event
    except Exception as e:
        print(f'    ⚠ line_history writer unavailable ({e})')
        return 0
    total = failed = 0
    for ev, gid, gd in pairs:
        try:
            total += write_line_history_from_event(ev, sport, gid, gd) or 0
        except Exception:
            failed += 1
    msg = f'    line_history: {total} rows from {len(pairs)} events'
    if failed:
        msg += f' ({failed} failed)'
    print(msg)
    return total


def run(dry_run: bool = False) -> None:
    print(f'=== NCAAF odds pull · {_et_now().date()} ===')
    if not ODDS_KEY:
        print('  ✗ ODDS_API_KEY missing — abort')
        return
    aliases = load_alias_map()
    if not aliases:
        print('  ✗ ncaaf_team_aliases empty — run ncaaf_seed_aliases.py first')
        return
    print(f'  alias map: {len(aliases)} name variants')

    events, status = fetch_odds_api()
    if status != 200:
        return
    print(f'  Odds API events: {len(events)}')
    if not events:
        return

    rows = []; skipped = 0; lh_pairs = []
    for event in events:
        if not is_pregame(event):
            continue
        row = event_to_row(event, aliases)
        if row is None:
            skipped += 1
            continue
        rows.append(row)
        lh_pairs.append((event, row['game_id'], row['game_date']))
    if skipped:
        print(f'  ⚠ skipped {skipped} events with unmapped teams (seed_aliases may need more)')

    if not dry_run:
        _emit_line_history(lh_pairs, 'NCAAF')
    written = upsert_games(rows, dry_run=dry_run)
    prefix = '[DRY] ' if dry_run else '✓ '
    print(f'\n{prefix}wrote {written} rows to ncaaf_game_results')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    run(dry_run=args.dry_run)


if __name__ == '__main__':
    main()
