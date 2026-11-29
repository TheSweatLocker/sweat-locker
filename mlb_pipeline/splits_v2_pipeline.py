"""Public Splits v2 pipeline — source-agnostic normalizer + aggregator.

Reads existing per-source tables (public_splits_archive for OC, fadereport_signals,
cleatz_signals), normalizes into long-form rows in public_splits_v2, then aggregates
per-game into game_context.splits_summary JSONB.

Ships Phase 1 of the splits schema v2 sprint (2026-08-23). Once app cuts over
(Phase 4) to reading splits_summary, source-specific reads
(game_context.oddscrowd_snapshot, fadereport_signals joins) can be deprecated.

Usage:
    python splits_v2_pipeline.py                          # today, all sports
    python splits_v2_pipeline.py --date 2026-08-23
    python splits_v2_pipeline.py --sport MLB
    python splits_v2_pipeline.py --backfill 2026-06-24    # backfill from date
    python splits_v2_pipeline.py --dry-run
"""
import argparse, os, sys, json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

load_dotenv()
SB = os.environ.get("SUPABASE_URL")
K = os.environ.get("SUPABASE_KEY")
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try: sys.stdout.reconfigure(encoding="utf-8")
    except Exception: pass

H_READ = {"apikey": K, "Authorization": f"Bearer {K}"}
H_WRITE = {**H_READ, "Content-Type": "application/json",
           "Prefer": "resolution=merge-duplicates,return=minimal"}


def today_et() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime("%Y-%m-%d")


# Module-level so the collapse can be measured against its own absence on
# IDENTICAL inputs. Flipping it is the only honest before/after: re-running
# the whole aggregator also pulls fresh feed data and mixes the two effects.
COLLAPSE_RELABELLED = True

SPORT_CTX_TABLE = {
    "MLB":   "mlb_game_context",
    "NFL":   "nfl_game_context",
    "NCAAF": "ncaaf_game_context",
    "NCAAB": "ncaab_game_context",
    "NBA":   "nba_game_context",
    "NHL":   "nhl_game_context",
}

# 2026-08-23 Phase 3 audit updated the coverage map based on what each
# source ACTUALLY produces per fadereport_signals / cleatz_signals row
# counts. Prior state assumed FR was MLB-only per the proposal doc — but
# FR scraper's SPORT_URL dict already covers all 6 sports and DB has
# NFL 207 + NCAAF 192 rows for Aug 2026. Same story on CZ.
SOURCE_COVERAGE = {
    "oc": {"MLB", "NFL", "NCAAF", "NCAAB", "NBA", "NHL"},
    "fr": {"MLB", "NFL", "NCAAF", "NCAAB", "NBA", "NHL"},   # site covers all; NBA/NHL/NCAAB rows land in-season
    "cz": {"MLB", "NFL", "NCAAF", "NCAAB", "NBA"},          # site covers 5 sports (no NHL — 404)
    "so": {"MLB", "NFL", "NCAAF", "NCAAB", "NBA", "NHL"},   # Phase 2 scraper handles all 6 via SPORT_URL dict
}


def _flip(side: str) -> str:
    return {"HOME": "AWAY", "AWAY": "HOME", "OVER": "UNDER", "UNDER": "OVER"}.get(side, side)


def normalize_from_public_splits_archive(sport: str, game_date: str) -> list[dict]:
    """OddsCrowd is stored pivoted in public_splits_archive. Expand to long-form.
    2026-09-10: for football, widen captured_at window backward 7 days — the
    prior filter (captured_at >= game_date T00:00) drops pre-game scrapes."""
    from datetime import datetime as _dt, timedelta as _td
    if sport.upper() in ('NFL', 'NCAAF'):
        try:
            gd = _dt.strptime(game_date, "%Y-%m-%d").date()
            start = (gd - _td(days=7)).isoformat()
            captured_filter = f"gte.{start}T00:00:00"
        except ValueError:
            captured_filter = f"gte.{game_date}T00:00:00"
    else:
        captured_filter = f"gte.{game_date}T00:00:00"
    r = requests.get(f"{SB}/rest/v1/public_splits_archive",
                     headers=H_READ,
                     params={"sport": f"eq.{sport}",
                             "captured_at": captured_filter,
                             "select": "game_id,market,pick_side,oc_money_pct,oc_bets_pct,"
                                       "oc_divergence,fr_handle_pct,fr_bettors_pct,captured_at",
                             "limit": 2000},
                     timeout=20)
    if r.status_code != 200:
        # B153: never swallow a non-200 silently -- name it.
        print(f'  ! HTTP {r.status_code} {r.url} :: {r.text[:180]}')
        return []
    rows = []
    for row in r.json() or []:
        if not isinstance(row, dict): continue
        gid = row.get("game_id"); mkt = str(row.get("market","")).lower()
        side = str(row.get("pick_side","")).upper()
        if not (gid and mkt and side): continue
        ts = row.get("captured_at")
        # OddsCrowd rows
        for metric, val in (("money_pct", row.get("oc_money_pct")),
                            ("bets_pct",  row.get("oc_bets_pct")),
                            ("divergence", row.get("oc_divergence"))):
            if val is not None:
                rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                             "market": mkt, "side": side, "source": "oc",
                             "metric": metric, "value": float(val)})
                # Mirror the OTHER side for money/bets so aggregator sees both sides
                if metric in ("money_pct", "bets_pct"):
                    rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                                 "market": mkt, "side": _flip(side), "source": "oc",
                                 "metric": metric, "value": round(100.0 - float(val), 1)})
        # Fadereport rows also in this table (denormalized from fadereport_signals)
        for metric, val in (("handle_pct", row.get("fr_handle_pct")),
                            ("bets_pct",   row.get("fr_bettors_pct"))):
            if val is not None:
                rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                             "market": mkt, "side": side, "source": "fr",
                             "metric": metric, "value": float(val)})
                if metric == "bets_pct":
                    rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                                 "market": mkt, "side": _flip(side), "source": "fr",
                                 "metric": "bets_pct", "value": round(100.0 - float(val), 1)})
    return rows


_NCAAB_CANON_CACHE: dict = {}


def _ncaab_canon(name):
    """Canonical NCAAB team name via ncaab_team_aliases, or None.

    None means "not in the table" — the caller skips that pair and never
    substitutes a close match. That is ncaab_team_resolver's documented
    contract and the reason this is a lookup, not fuzzy matching: a wrong
    school is a split on the wrong fixture.
    """
    if name in _NCAAB_CANON_CACHE:
        return _NCAAB_CANON_CACHE[name]
    try:
        from ncaab_team_resolver import resolve as _r
        v = _r(name)
    except Exception as e:
        # Loud, not silent: without the table every NCAAB pair falls back to
        # exact string match, which measured 3 of 11 on 2026-11-29.
        print(f'  ! ncaab_team_resolver unavailable ({e}) — NCAAB splits fall '
              f'back to EXACT name match (measured 3 of 11 pairs on 2026-11-29)')
        v = None
    _NCAAB_CANON_CACHE[name] = v
    return v


class _ResolvingIndex(dict):
    """{(away, home): value} that retries a miss through a canonicalizer.

    ══ WHY ══════════════════════════════════════════════════════════════
    The four splits feeds and ncaab_game_context disagree on one token:
    the feeds write 'Grambling State', ctx writes 'Grambling St.'. Every
    other sport got an alias layer (NFL 2026-09-09 from nfl_team_aliases,
    NCAAF 2026-09-10 from a hardcoded dict) and NCAAB never did, so its
    lookup was exact-string only.

    MEASURED 2026-11-29 on fadereport's NCAAB pairs for that day:
        exact-tuple match      3 of 11
        ncaab_team_resolver   11 of 11

    The 365-row alias table and its resolver already existed — nothing
    needed building, it needed calling. splits_summary was NULL on all 45
    NCAAB games that morning.

    Forward keys always win: `_cidx` is built in insertion order with
    setdefault, and `out` in _game_id_lookup lists forward pairs before
    reversed ones, so a reversed pair can never shadow a forward one.
    """

    def __init__(self, pairs, canon):
        super().__init__(pairs)
        self._canon = canon
        self._cidx: dict = {}
        for (a, h), v in self.items():
            ca, ch = canon(a), canon(h)
            if ca and ch:
                self._cidx.setdefault((ca, ch), v)

    def get(self, key, default=None):
        hit = super().get(key)
        if hit is not None:
            return hit
        if isinstance(key, tuple) and len(key) == 2:
            ca, ch = self._canon(key[0]), self._canon(key[1])
            if ca and ch:
                return self._cidx.get((ca, ch), default)
        return default


def _game_id_lookup_fwd(sport: str, game_date: str) -> dict:
    """Return {(away_team, home_team): game_id} for a sport's game_context
    in a 10-day horizon starting at game_date.
    Used when source-specific tables (fadereport_signals, cleatz_signals)
    don't populate game_id for non-MLB sports (scraper gap 2026-08-23).
    2026-08-23: extended to horizon so preview-mode picks (source scraper
    runs Aug 23 with snapshot_date=today for games on Aug 29) correlate.

    2026-09-09 NFL ALIASES ENRICHMENT: cleatz uses "MIA Dolphins" / fadereport
    uses "Dolphins" / nfl_game_context uses "MIA". Prior version returned only
    canonical-abbrev pairs so no source lookups matched → splits_summary NULL
    for every NFL game (money-flow badge never rendered). For NFL, look up
    all variants from nfl_team_aliases (canonical + full_name + mascot + city
    + alt_names + "canonical mascot" combo) and add every away/home cross
    pair to the return dict so any format hits the same game_id."""
    tbl = SPORT_CTX_TABLE.get(sport.upper())
    if not tbl: return {}
    from datetime import datetime as _dt, timedelta as _td
    try:
        start = _dt.strptime(game_date, "%Y-%m-%d").date()
    except ValueError:
        start = _dt.now().date()
    end = (start + _td(days=10)).isoformat()
    # 2026-11-29: limit=200 TRUNCATED this read. The horizon is 10 days and
    # NCAAB plays 45-80 games a day, so the cap cut the index to roughly the
    # first three days and every later game silently lost its lookup. Paged
    # on game_id (unique per ctx row) rather than a bare offset, so the walk
    # cannot repeat or skip a row (feedback_offset_paging_on_a_nonunique_key).
    rows = []
    for _off in range(0, 6000, 1000):
        r = requests.get(f"{SB}/rest/v1/{tbl}",
                         headers=H_READ,
                         params={"and": f"(game_date.gte.{start.isoformat()},game_date.lte.{end})",
                                 "select": "game_id,home_team,away_team",
                                 "order": "game_id.asc",
                                 "limit": 1000, "offset": _off},
                         timeout=30)
        if r.status_code != 200:
            print(f'  ! {tbl} horizon read HTTP {r.status_code}: {r.text[:160]}')
            break
        chunk = r.json() or []
        if not isinstance(chunk, list):
            break
        rows += chunk
        if len(chunk) < 1000:
            break
    base = {(row.get("away_team"), row.get("home_team")): row.get("game_id")
            for row in rows if isinstance(row, dict) and row.get("game_id")}

    # 2026-09-10 NCAAF ALIAS EXPANSION.
    # Same class of bug as NFL had (fixed 2026-09-09): splits scrapers use
    # different name conventions than ncaaf_game_context. User hit this on
    # Miami tonight — Florida A&M @ Miami had no money flow because
    # fadereport uses "Miami (FL)"/cleatz uses "Miami FL"/ctx uses "Miami".
    # UConn/Connecticut, Hawai'i/Hawaii, ULM/Louisiana Monroe same problem.
    # Hardcoded aliases below cover the 23 mismatches surveyed on 2026-09-10;
    # move to ncaaf_team_aliases table when we do the v1.0.1 team-display
    # config refactor.
    if sport.upper() == "NCAAF":
        _NCAAF_SPLIT_ALIASES = {
            'Miami':               {'Miami (FL)', 'Miami FL'},
            'Miami (OH)':          {'Miami OH'},
            'Connecticut':         {'UConn'},
            'Hawaii':              {"Hawai'i"},
            'Louisiana Monroe':    {'Louisiana-Monroe', 'ULM'},
            'Albany':              {'Albany NY', 'University at Albany'},
            'Alcorn State':        {'Alcorn'},
            'Nicholls':            {'Nicholls State'},
            'Idaho State':         {'Idaho'},   # ambiguous with FBS Idaho; ok as fuzzy fallback only
            'The Citadel':         {'Citadel'},
            'Bethune-Cookman':     {'Bethune Cookman'},
            'Arkansas-Pine Bluff': {'Arkansas Pine Bluff', 'UAPB'},
            'North Carolina A&T':  {'NC A&T', 'North Carolina AT'},
            'Houston Christian':   {'Houston Baptist'},   # school renamed
            'LIU':                 {'Long Island'},
        }
        enriched = dict(base)
        for (away, home), gid in base.items():
            aw_forms = {away} | _NCAAF_SPLIT_ALIASES.get(away, set())
            hm_forms = {home} | _NCAAF_SPLIT_ALIASES.get(home, set())
            for a in aw_forms:
                for h in hm_forms:
                    enriched[(a, h)] = gid
        return enriched

    # NCAAB — resolve through ncaab_team_aliases (365 rows) instead of
    # exact-string. See _ResolvingIndex: 3 of 11 -> 11 of 11 on 2026-11-29.
    if sport.upper() == "NCAAB":
        return _ResolvingIndex(base, _ncaab_canon)

    if sport.upper() != "NFL":
        return base

    # NFL — build variant map from nfl_team_aliases + explode base pairs
    try:
        r2 = requests.get(f"{SB}/rest/v1/nfl_team_aliases",
                          headers=H_READ,
                          params={"select": "canonical_name,full_name,city,mascot,odds_api_name,espn_name,alt_names"},
                          timeout=15)
        aliases = r2.json() if r2.status_code == 200 else []
    except Exception:
        return base
    variants: dict[str, set] = {}
    for a in aliases:
        if not isinstance(a, dict): continue
        canon = a.get("canonical_name")
        if not canon: continue
        forms = {canon}
        for k in ("full_name", "mascot", "city", "odds_api_name", "espn_name"):
            v = a.get(k)
            if v: forms.add(v)
        for alt in (a.get("alt_names") or []):
            if alt: forms.add(alt)
        # cleatz "MIA Dolphins" format
        if a.get("mascot"):
            forms.add(f"{canon} {a['mascot']}")
        variants[canon] = forms

    enriched = dict(base)
    for (away, home), gid in base.items():
        aw_forms = variants.get(away, {away})
        hm_forms = variants.get(home, {home})
        for a in aw_forms:
            for h in hm_forms:
                enriched[(a, h)] = gid
    return enriched


def _game_id_lookup(sport: str, game_date: str) -> dict:
    """{(away, home): (game_id, flipped)} — adds NEUTRAL-SITE orientation.

    2026-10-10. Andy: "i need net flow spread and ml avaiable for texas ou
    gam only see total".

    Red River is played at a neutral site, so fadereport lists it as
    "Texas @ Oklahoma" while ncaaf_game_context holds "Oklahoma @ Texas".
    Every key built by _game_id_lookup_fwd is FORWARD-only, so no alias can
    rescue a reversed pair — the game gets no game_id and its ml/rl rows are
    dropped on the floor. Its total survived only because a second source
    happened to list that game the same way we do.

    Measured on 2026-10-10: of 46 NCAAF games fadereport matched 45, and the
    single miss was this game. All 25 of its null-game_id rows belonged to
    just three matchups, and the other two (UConn@Temple, Hawai'i@Arizona
    State) already resolve through the alias table. Orientation was the only
    unhandled case.

    ⚠ A REVERSED MATCH INVERTS HOME/AWAY — the source's "HOME" is our AWAY.
    Mapping it silently would repeat project_external_handler_sport_blind_1003,
    where inverted externals corrupted 11,646 rows. So this returns a
    (game_id, flipped) PAIR and the caller MUST flip HOME/AWAY when flipped
    is True. OVER/UNDER are orientation-independent and must NOT be flipped.

    Forward keys always win: a reversed pair is registered only where no
    forward key already claims it, so a genuine A@H plus H@A in the same
    horizon can never shadow one another.
    """
    base = _game_id_lookup_fwd(sport, game_date)
    out = {k: (gid, False) for k, gid in base.items()}
    for (a, h), gid in base.items():
        if (h, a) not in base:
            out.setdefault((h, a), (gid, True))
    # Rebuilding as a plain dict would DISCARD the NCAAB alias layer, which is
    # how a fix lands in _fwd and changes nothing downstream. Forward pairs are
    # inserted before reversed ones above, so canonical keys keep that priority.
    if isinstance(base, _ResolvingIndex):
        return _ResolvingIndex(out, _ncaab_canon)
    return out


def _resolve_gid(gid_idx: dict, away, home):
    """(game_id, flipped) for a source's (away, home), or (None, False)."""
    hit = gid_idx.get((away, home))
    if not hit:
        return None, False
    if isinstance(hit, tuple):
        return hit[0], bool(hit[1])
    return hit, False          # tolerate a plain-dict index


def _orient(side: str, flipped: bool) -> str:
    """Flip HOME/AWAY for a reversed-orientation match. Never OVER/UNDER."""
    if not flipped:
        return side
    return _flip(side) if side in ("HOME", "AWAY") else side


def _snapshot_window(sport: str, game_date: str) -> str:
    """2026-09-10 · pre-game snapshot window per sport.

    Original filter: snapshot_date=eq.{game_date}. Correct for MLB (daily
    scrape aligns with same-day play) but WRONG for NFL/NCAAF where fadereport
    + cleatz scrape lines 2-7 days ahead of kickoff. Result: 60 fresh cleatz
    NFL rows for 9/13 games were being silently dropped because they were
    captured 9/09 (snapshot_date=eq.2026-09-13 → 0 rows).

    Returns a PostgREST filter value like 'gte.2026-09-03' for NFL/NCAAF and
    the same 'eq.2026-09-10' for MLB/other sports.
    """
    from datetime import datetime as _dt, timedelta as _td
    if sport.upper() not in ('NFL', 'NCAAF'):
        return f"eq.{game_date}"
    try:
        gd = _dt.strptime(game_date, "%Y-%m-%d").date()
    except ValueError:
        return f"eq.{game_date}"
    # Look back 7 days for scrapes captured ahead of kickoff.
    start = (gd - _td(days=7)).isoformat()
    return f"gte.{start}"


def normalize_from_fadereport_signals(sport: str, game_date: str) -> list[dict]:
    """Fadereport native table. sharp_side_norm + bets/money splits both sides given.
    2026-08-23: fallback game_id lookup for non-MLB where scraper leaves gid null.
    2026-09-10: widened snapshot window for football (pre-game scrapes)."""
    r = requests.get(f"{SB}/rest/v1/fadereport_signals",
                     headers=H_READ,
                     params={"sport": f"eq.{sport}",
                             "snapshot_date": _snapshot_window(sport, game_date),
                             "select": "game_id,market,sharp_side_norm,bets_side_pct,"
                                       "money_side_pct,bets_other_pct,money_other_pct,"
                                       "strength_pts,fetched_at,home_team,away_team",
                             "limit": 2000},
                     timeout=20)
    if r.status_code != 200:
        # B153: never swallow a non-200 silently -- name it.
        print(f'  ! HTTP {r.status_code} {r.url} :: {r.text[:180]}')
        return []
    gid_idx = _game_id_lookup(sport, game_date) if sport != "MLB" else {}
    rows = []
    for row in r.json() or []:
        if not isinstance(row, dict): continue
        gid = row.get("game_id"); mkt = str(row.get("market","")).lower()
        sharp = str(row.get("sharp_side_norm","")).upper()
        # Fallback: lookup gid via (away, home) team names when scraper left it
        # null. 2026-10-10: the index now also carries REVERSED pairs for
        # neutral-site games, so a hit can require inverting HOME/AWAY — see
        # _game_id_lookup. Without this, Red River matched nothing and its ml
        # and rl rows were silently dropped.
        _flp = False
        if not gid and row.get("home_team") and row.get("away_team"):
            gid, _flp = _resolve_gid(gid_idx, row["away_team"], row["home_team"])
        if not (gid and mkt and sharp): continue
        sharp = _orient(sharp, _flp)
        ts = row.get("fetched_at")
        # sharp side gets bets_side_pct / money_side_pct
        for metric, val in (("bets_pct", row.get("bets_side_pct")),
                            ("money_pct", row.get("money_side_pct"))):
            if val is not None:
                rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                             "market": mkt, "side": sharp, "source": "fr",
                             "metric": metric, "value": float(val)})
        # other side
        for metric, val in (("bets_pct", row.get("bets_other_pct")),
                            ("money_pct", row.get("money_other_pct"))):
            if val is not None:
                rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                             "market": mkt, "side": _flip(sharp), "source": "fr",
                             "metric": metric, "value": float(val)})
        # Strength as a computed metric on the sharp side
        if row.get("strength_pts") is not None:
            rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                         "market": mkt, "side": sharp, "source": "fr",
                         "metric": "strength_pts", "value": float(row["strength_pts"])})
    return rows


def normalize_from_cleatz_signals(sport: str, game_date: str) -> list[dict]:
    """Cleatz native table. sharp_side_norm + handle/bets splits both sides given.
    2026-08-23: fallback game_id lookup for non-MLB where scraper leaves gid null.
    2026-09-10: widened snapshot window for football (pre-game scrapes)."""
    r = requests.get(f"{SB}/rest/v1/cleatz_signals",
                     headers=H_READ,
                     params={"sport": f"eq.{sport}",
                             "snapshot_date": _snapshot_window(sport, game_date),
                             "select": "game_id,market,sharp_side_norm,sharp_bets_pct,"
                                       "sharp_handle_pct,other_bets_pct,other_handle_pct,"
                                       "divergence,fetched_at,home_team,away_team",
                             "limit": 2000},
                     timeout=20)
    if r.status_code != 200:
        # B153: never swallow a non-200 silently -- name it.
        print(f'  ! HTTP {r.status_code} {r.url} :: {r.text[:180]}')
        return []
    gid_idx = _game_id_lookup(sport, game_date) if sport != "MLB" else {}
    rows = []
    for row in r.json() or []:
        if not isinstance(row, dict): continue
        gid = row.get("game_id"); mkt = str(row.get("market","")).lower()
        sharp = str(row.get("sharp_side_norm","")).upper()
        # 2026-10-10: reversed-orientation hits invert HOME/AWAY — see
        # _game_id_lookup.
        _flp = False
        if not gid and row.get("home_team") and row.get("away_team"):
            gid, _flp = _resolve_gid(gid_idx, row["away_team"], row["home_team"])
        if not (gid and mkt and sharp): continue
        sharp = _orient(sharp, _flp)
        ts = row.get("fetched_at")
        for metric, val in (("bets_pct", row.get("sharp_bets_pct")),
                            ("handle_pct", row.get("sharp_handle_pct"))):
            if val is not None:
                rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                             "market": mkt, "side": sharp, "source": "cz",
                             "metric": metric, "value": float(val)})
        for metric, val in (("bets_pct", row.get("other_bets_pct")),
                            ("handle_pct", row.get("other_handle_pct"))):
            if val is not None:
                rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                             "market": mkt, "side": _flip(sharp), "source": "cz",
                             "metric": metric, "value": float(val)})
        if row.get("divergence") is not None:
            rows.append({"snapshot_ts": ts, "sport": sport, "game_id": gid,
                         "market": mkt, "side": sharp, "source": "cz",
                         "metric": "divergence", "value": float(row["divergence"])})
    return rows


def upsert_v2_rows(rows: list[dict], dry: bool) -> int:
    if not rows: return 0
    # In-batch dedupe: unique constraint is (game_id, market, side, source,
    # metric, snapshot_ts). Source tables can produce multiple rows at the
    # same captured_at (multiple snapshots stamped identically) — keep the
    # LATEST occurrence per key so the batch itself passes 21000.
    deduped: dict[tuple, dict] = {}
    for row in rows:
        key = (row.get("game_id"), row.get("market"), row.get("side"),
               row.get("source"), row.get("metric"), row.get("snapshot_ts"))
        deduped[key] = row
    rows = list(deduped.values())
    if dry:
        print(f"    [DRY] would upsert {len(rows)} v2 rows (deduped)")
        return 0
    written = 0
    CHUNK = 500
    for i in range(0, len(rows), CHUNK):
        batch = rows[i:i+CHUNK]
        r = requests.post(f"{SB}/rest/v1/public_splits_v2?on_conflict=game_id,market,side,source,metric,snapshot_ts",
                          headers=H_WRITE, json=batch, timeout=30)
        if r.status_code in (200, 201, 204):
            written += len(batch)
        else:
            print(f"    ⚠ upsert failed HTTP {r.status_code}: {r.text[:150]}")
            break
    return written


def compute_splits_summary(sport: str, game_id: str) -> dict:
    """Read all v2 rows for a game, aggregate into the summary JSONB.

    Output shape:
      {
        "captured_at": <most recent snapshot_ts>,
        "sources_present": ["oc","fr","cz"],
        "ml": {
          "HOME": {"money_pct_avg": 65, "bets_pct_avg": 71, "sources_agree": 3},
          "AWAY": {...}
        },
        "rl":  {...},
        "total": {...},
        "triple_confirmed": ["ml_HOME"],
        "dissent_flags":    ["oc_dissents_ml"]
      }
    """
    r = requests.get(f"{SB}/rest/v1/public_splits_v2",
                     headers=H_READ,
                     params={"sport": f"eq.{sport}",
                             "game_id": f"eq.{game_id}",
                             "select": "market,side,source,metric,value,snapshot_ts",
                             "order": "snapshot_ts.desc",
                             "limit": 500},
                     timeout=15)
    if r.status_code != 200: return {}
    rows = [x for x in (r.json() or []) if isinstance(x, dict)]
    if not rows: return {}

    # Keep the MOST RECENT value per (market, side, source, metric)
    latest = {}
    for row in rows:
        key = (row["market"], row["side"], row["source"], row["metric"])
        if key not in latest:
            latest[key] = row
    ts_max = max((row["snapshot_ts"] for row in latest.values() if row.get("snapshot_ts")), default=None)

    # ══ 2026-10-07 · ONE BAD SOURCE POISONS A FLAT MEAN ══
    # `*_avg` below is an unweighted mean over every source, and
    # matchup_story.money_flow_story quotes it VERBATIM into a read ("65% of
    # the money is on X but only 71% of the bets"). `sources_agree` from the
    # same loop drives `triple_confirmed`. So a garbage source does not just
    # add noise — it moves a number we state as fact and can manufacture a
    # "3 sources agree" flag.
    #
    # Andy, on a college card: "i saw 100 percent on over for one of the
    # games". He was right, and it is one source. Measured on every NCAAF
    # split value captured 10/07-10/09:
    #
    #     source   values exactly 0.0 or 100.0
    #     fr        0 of 42    0.0%
    #     ftp       0 of 64    0.0%
    #     cz       18 of 74   24.3%     <- unusable
    #
    # Three separate failures, all cz: it saturates at the boundary; it
    # reports BOTH sides at 100% in the same game (Missouri State @ WKU had
    # ml HOME 100/100 AND total UNDER 100/100, so the numbers are not shares
    # of anything); and it duplicates its ml row into rl identically every
    # game (NMSU @ FIU: ml AWAY 33/69 and rl AWAY 33/69), so any "the spread
    # money is on X" sourced from it is really the moneyline.
    #
    # compute_fade_records already reached this conclusion independently —
    # its own note records cz "worse than mislabelled" and averaging it
    # "producing readings like Liberty 71.3% from cz 100.0". The Fade excluded
    # it; this aggregation never did.
    #
    # EXCLUDED FROM THE AVERAGES AND THE AGREEMENT COUNT, NOT FROM THE DATA.
    # It stays in `sources_present` and its rows keep landing in
    # public_splits_archive, so nothing is lost and per-source display can
    # still show it. Drop from this set once the scraper is fixed — it reads
    # cleatz_signals.sharp_bets_pct, which is the root of all three symptoms.
    UNRELIABLE_SOURCES = {"cz"}

    # ══ 2026-11-29 · `oc` IS A RELABELLED COPY OF `so` ══════════════════
    # write_line_snapshot.py reads <sport>_game_context.oddscrowd_snapshot and
    # stamps EVERY row 'source': 'oddscrowd' (line 193). That column stopped
    # being OddsCrowd-only long ago: its payload now carries the real source
    # inside `raw`, and for college basketball it is ScoresAndOdds on every
    # row — 928 of 928 NCAAB line_snapshot rows under source='oddscrowd'
    # carry raw.source='so' since 2026-11-01 (NBA 93%, NHL 83%, NFL 0%).
    # archive_public_splits then reads those back into oc_* columns, so the
    # same feed arrives here twice under two names.
    #
    # MEASURED: on a shared NCAAB game, 41 of 41 game_ids overlap and 8 of 8
    # values are byte-identical. `sources_present` listed BOTH on 45.5% of
    # NCAAB / 50.7% of NBA / 57.3% of NHL written summaries.
    #
    # WHAT IT COST, measured by running this function twice on IDENTICAL v2
    # rows with COLLAPSE_RELABELLED off then on (2026-11-29, 66 games):
    #
    #   sources_agree fell on 30 of 294 cells, ALWAYS downward
    #     3 -> 2 on 28,  2 -> 1 on 2      (NBA 26, NHL 4, NCAAB 0 today)
    #   triple_confirmed shrank on 12 games (10 NBA, 2 NHL)
    #   money/bets averages moved on 78 cells: mean 0.37pp, max 1.8pp
    #
    # I first wrote here that the averages were SAFE because averaging a value
    # with an identical copy returns the same mean. That is wrong whenever a
    # THIRD source is present: mean(oc=V, so=V, fr=X) double-weights V, while
    # mean(so=V, fr=X) weights each voice once. The shift is small but real,
    # and it was always in the direction of over-weighting ScoresAndOdds.
    #
    # The vote count is the serious part. `triple_confirmed` fires at >= 3,
    # so a TWO-voice game could reach the three-voice flag on a duplicate.
    #
    # NCAAB shows 0 changed cells today only because its archive window
    # (captured_at >= game_date T00:00 UTC = 7pm ET the night before) pulls
    # the PREVIOUS evening's slate, so today's oc rows carry yesterday's
    # game_ids. Historically both names were listed on 45.5% of NCAAB rows.
    #
    # Collapsed on EVIDENCE, not on the name: an 'oc' reading is dropped only
    # where 'so' reports the SAME (market, side, metric) with an equal value.
    # NFL's oc rows are genuine OddsCrowd and differ, so they survive — a
    # blanket oc->so rename would have thrown away a real source
    # (feedback_a_guards_blast_radius).
    _dupes = 0
    for (mkt, side, src, metric), row in list(latest.items()):
        if src != "oc" or not COLLAPSE_RELABELLED:
            continue
        twin = latest.get((mkt, side, "so", metric))
        if twin is not None and twin.get("value") == row.get("value"):
            del latest[(mkt, side, src, metric)]
            _dupes += 1
    if _dupes:
        summary_dupe_note = _dupes
    else:
        summary_dupe_note = 0

    # Aggregate per (market, side)
    summary = {"captured_at": ts_max}
    sources_present = set()
    by_market = defaultdict(lambda: defaultdict(dict))  # market -> side -> {metric: [values], sources: set}
    for (mkt, side, src, metric), row in latest.items():
        sources_present.add(src)          # stays honest about what was pulled
        if src in UNRELIABLE_SOURCES:
            continue                      # see UNRELIABLE_SOURCES for why
        entry = by_market[mkt][side]
        entry.setdefault(f"{metric}_vals", []).append(row["value"])
        entry.setdefault("sources", set()).add(src)

    for mkt, sides in by_market.items():
        summary[mkt] = {}
        for side, entry in sides.items():
            side_out = {"sources_agree": len(entry.get("sources", set()))}
            for k in ("money_pct", "bets_pct", "handle_pct", "divergence", "strength_pts"):
                vals = entry.get(f"{k}_vals") or []
                if vals:
                    side_out[f"{k}_avg"] = round(sum(vals) / len(vals), 1)
            summary[mkt][side] = side_out

    summary["sources_present"] = sorted(sources_present)
    if summary_dupe_note:
        # Auditable: a reader can tell a two-voice game from one that only
        # looked like three.
        summary["relabelled_duplicates_dropped"] = summary_dupe_note

    # Triple-confirmed flags: 3+ sources with money OR bets on same side
    triple = []
    for mkt in ("ml", "rl", "spread", "total", "moneyline"):
        if mkt not in summary: continue
        for side, out in summary[mkt].items():
            if out.get("sources_agree", 0) >= 3:
                triple.append(f"{mkt}_{side}")
    summary["triple_confirmed"] = triple

    # Dissent: OC opposite of majority. For each market, if OC's picked side
    # (higher money_pct) differs from what FR+CZ agree on, flag it.
    dissent = []
    for mkt in ("ml", "rl", "spread", "total", "moneyline"):
        if mkt not in summary: continue
        # Which side does each source pick?
        picks_by_source = {}
        for side, out in summary[mkt].items():
            for src in ("oc", "fr", "cz", "so"):
                # need to check per-source money_pct — v1 aggregation stored only avg. Fall back
                # to reading raw rows again just for this
                pass
        # Simpler: dissent inferred from triple-confirmed set — if triple exists on ONE side
        # and OC's per-source value on OTHER side is >= 55% money, that's dissent.
        # For now, mark bare-bones dissent as "OC row present + no triple_confirmed on either side"
        # Real implementation delayed to Phase 4 when app cutover shows what's actually needed.
    summary["dissent_flags"] = dissent  # populated more richly later

    return summary


def write_summary_to_ctx(sport: str, game_id: str, summary: dict, dry: bool) -> bool:
    tbl = SPORT_CTX_TABLE.get(sport.upper())
    if not tbl or not summary: return False

    # ══ 2026-09-29 · DO NOT OVERWRITE A PRE-GAME CAPTURE WITH A POST-GAME ONE ══
    # splits_summary is a single JSONB per game with no history, so the LAST
    # write wins — and measured across 2026, the last write is usually after
    # kickoff:
    #
    #     NCAAF  272 of 334 captures (81%) were AFTER kickoff, median 6.6h late
    #     NFL     47 of  63 captures (75%) were AFTER kickoff, median 7.6h late
    #
    # Mechanism: the Saturday-morning cron captures a usable pre-game state, and
    # then the Sunday cron (and any later run) re-captures and PATCHes over it.
    # Money flow is a pre-game signal by definition; a post-kickoff snapshot is
    # worthless for prediction AND it destroys the only version that was not.
    #
    # Two things this was silently costing:
    #   1. Money flow could not be assessed at all. Guarding on
    #      captured_at < kickoff_utc left 28 usable observations out of 316 —
    #      too few to conclude anything, which is why that gap stayed open.
    #   2. The app's Money Flow panel for a played game shows post-game splits
    #      while presenting them as the pre-game read.
    #
    # Same structural flaw as team_stats_rolling holding only a current value.
    # Fixed the cheap way: refuse the write once kickoff has passed, so the
    # pre-game capture survives. A splits history table would be better and is
    # the real fix; this stops the bleeding without a migration.
    try:
        _kt = 'kickoff_utc'
        _r = requests.get(f"{SB}/rest/v1/{tbl}", headers=H_READ,
                          params={"game_id": f"eq.{game_id}",
                                  "select": f"{_kt},splits_summary"}, timeout=15)
        if _r.status_code == 200 and _r.json():
            _row = _r.json()[0]
            _ko = _row.get(_kt)
            if _ko:
                from datetime import datetime as _dt, timezone as _tz
                _k = _dt.fromisoformat(str(_ko).replace('Z', '+00:00'))
                if _k.tzinfo is None:
                    _k = _k.replace(tzinfo=_tz.utc)
                if _dt.now(_tz.utc) >= _k:
                    # Only refuse if something is already stored. A game with no
                    # splits at all is better served by a late capture than by
                    # nothing — the app gates the panel on presence.
                    if _row.get('splits_summary'):
                        print(f"    ⏭  {game_id[:28]}: kickoff passed, keeping the "
                              f"pre-game capture (refusing post-game overwrite)")
                        return False
    except Exception as _e:
        pass  # never block a write on the guard's own failure

    if dry:
        print(f"    [DRY] would write splits_summary to {tbl} game_id={game_id[:8]}...")
        return False
    # 2026-09-10 URL-encoding fix: NCAAF game_ids like
    # "ncaaf_20260911_Florida A&M_Miami" carry ampersands + spaces that
    # get interpreted as query-param delimiters when embedded in the
    # URL path. Result: PATCH silently no-oped (200 but 0 rows updated),
    # every FCS-mascot game with & in the name had splits_summary=null.
    # Fix: pass game_id via params so requests handles escaping.
    r = requests.patch(f"{SB}/rest/v1/{tbl}",
                       headers=H_WRITE,
                       params={"game_id": f"eq.{game_id}"},
                       json={"splits_summary": summary},
                       timeout=15)
    return r.status_code in (200, 204)


def process_sport(sport: str, game_date: str, dry: bool) -> tuple[int, int]:
    """Normalize all sources for a sport → upsert v2 → aggregate per game.
    Returns (v2_rows_written, ctx_summaries_written)."""
    print(f"\n=== {sport} {game_date} ===")
    all_rows: list[dict] = []
    if sport in SOURCE_COVERAGE.get("oc", set()) or sport in SOURCE_COVERAGE.get("fr", set()):
        rows = normalize_from_public_splits_archive(sport, game_date)
        print(f"  public_splits_archive: {len(rows)} normalized rows")
        all_rows.extend(rows)
    if sport in SOURCE_COVERAGE.get("fr", set()):
        rows = normalize_from_fadereport_signals(sport, game_date)
        print(f"  fadereport_signals:    {len(rows)} normalized rows")
        all_rows.extend(rows)
    if sport in SOURCE_COVERAGE.get("cz", set()):
        rows = normalize_from_cleatz_signals(sport, game_date)
        print(f"  cleatz_signals:        {len(rows)} normalized rows")
        all_rows.extend(rows)

    v2_written = upsert_v2_rows(all_rows, dry)
    print(f"  → v2 upserted: {v2_written}")

    # ══ 2026-09-28 · AGGREGATE EVERY GAME WITH v2 ROWS, NOT JUST THE ONES
    #    THIS RUN NORMALIZED ══
    # This was `{row["game_id"] for row in all_rows}` — the games normalized
    # from the source tables in THIS invocation. Any source that writes
    # public_splits_v2 DIRECTLY was therefore never summarized:
    # pull_scoresandodds.py does ("→ v2 upserted: N"), and so does the new
    # sbd_splits_scraper. Their rows landed in v2 and stopped there.
    #
    # That is why NHL showed 85 rows in public_splits_v2 while
    # splits_summary was empty on all 40 games, and why the Money Flow card
    # had nothing to render despite data existing two tables away. The
    # summary is what the app reads; a row in v2 that never reaches it is
    # invisible.
    #
    # Now: the union of what was just normalized and every game on this
    # date that already has v2 rows. compute_splits_summary is per-game and
    # idempotent, so the extra ids cost one read each and cannot double-count.
    game_ids = set(row["game_id"] for row in all_rows)
    try:
        _tbl = SPORT_CTX_TABLE.get(sport.upper())
        if _tbl:
            _r = requests.get(f"{SB}/rest/v1/{_tbl}", headers=H_READ,
                              params={"select": "game_id",
                                      "game_date": f"eq.{game_date}",
                                      "limit": "500"}, timeout=20)
            if _r.status_code == 200:
                _ids = [x["game_id"] for x in _r.json() if x.get("game_id")]
                for i in range(0, len(_ids), 50):
                    _chunk = ",".join(f'"{g}"' for g in _ids[i:i + 50])
                    _v = requests.get(f"{SB}/rest/v1/public_splits_v2",
                                      headers=H_READ,
                                      params={"select": "game_id",
                                              "sport": f"eq.{sport}",
                                              "game_id": f"in.({_chunk})",
                                              "limit": "2000"}, timeout=25)
                    if _v.status_code == 200:
                        game_ids.update(x["game_id"] for x in _v.json()
                                        if x.get("game_id"))
    except Exception as _e:
        print(f"  ⚠ v2 game-id sweep failed ({_e}) — "
              f"falling back to this run's rows only")
    game_ids = sorted(game_ids)
    ctx_written = 0
    for gid in game_ids:
        summary = compute_splits_summary(sport, gid)
        if summary and write_summary_to_ctx(sport, gid, summary, dry):
            ctx_written += 1
    print(f"  → splits_summary written to {ctx_written}/{len(game_ids)} game_contexts")
    return v2_written, ctx_written


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--date", default=today_et())
    p.add_argument("--sport", default="ALL")
    p.add_argument("--backfill", help="Start date for backfill (writes all dates from here to today)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    sports = [args.sport] if args.sport != "ALL" else list(SPORT_CTX_TABLE.keys())

    if args.backfill:
        start = datetime.strptime(args.backfill, "%Y-%m-%d")
        end = datetime.strptime(args.date, "%Y-%m-%d")
        cur = start
        while cur <= end:
            for s in sports:
                process_sport(s, cur.strftime("%Y-%m-%d"), args.dry_run)
            cur += timedelta(days=1)
    else:
        for s in sports:
            process_sport(s, args.date, args.dry_run)


if __name__ == "__main__":
    main()
