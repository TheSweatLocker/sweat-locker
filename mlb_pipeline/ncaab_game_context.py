"""NCAAB game context pipeline — server-side analog of mlb_game_context.

Pulls today's NCAAB games from the Odds API, joins KenPom team stats
from ncaab_team_stats, computes model projections (spread, total) +
signal confluence + sweat score + primary_play, and upserts to
ncaab_game_context.

Model ported from the client-side calcGameSweatScore NCAAB branch
(2026-05-21) so app becomes a dumb renderer per the
feedback_backside_dictates_app_renders rule. Spreads/totals/ML only
for v1.0 — no NCAAB player props.

Offseason: this script can run year-round but produces 0 rows when the
Odds API has no NCAAB games. Cron activation deferred until November
when regular season starts. Built ahead so we have months to refine
with historical data backtests.

Naming: matches MLB convention (game_context = pick-time state for
today's slate, game_results = resolved outcomes).

Usage:
    python ncaab_game_context.py

Required env: SUPABASE_URL, SUPABASE_KEY, ODDS_API_KEY
"""
import os
import sys
import json
import requests
from datetime import datetime, date, timedelta, timezone
from dotenv import load_dotenv

load_dotenv()
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
ODDS_API_KEY = os.environ.get("ODDS_API_KEY")

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

READ_HEADERS = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
WRITE_HEADERS = {**READ_HEADERS, "Content-Type": "application/json",
                 "Prefer": "resolution=merge-duplicates,return=minimal"}

# 2026-10-21: season DERIVED, not pinned. This was hardcoded to last
# season and the 2026-27 opener is 2026-11-03, so every NCAAB card
# would have launched on 2025-26 final ratings. See ncaab_season.py.
from ncaab_season import season_label  # noqa: E402
from sweat_dates import et_date_of  # noqa: E402
from posted_line import posted_consensus as _posted_consensus  # noqa: E402
from posted_line import posted_price as _posted_price  # noqa: E402
import ncaab_team_resolver as _resolver   # the ONE name resolver (2026-11-12)
SEASON = season_label()
ODDS_SPORT_KEY = "basketball_ncaab"


# ─── data loaders ────────────────────────────────────────────────────────────

def today_et():
    et = datetime.now(timezone.utc) - timedelta(hours=4)
    return et.strftime("%Y-%m-%d")


def fetch_odds_games():
    """Today's NCAAB games + market lines from Odds API."""
    if not ODDS_API_KEY:
        print("  ⚠️ Missing ODDS_API_KEY")
        return []
    try:
        r = requests.get(
            f"https://api.the-odds-api.com/v4/sports/{ODDS_SPORT_KEY}/odds",
            params={
                "apiKey": ODDS_API_KEY,
                "regions": "us,us2",
                "markets": "spreads,totals,h2h",
                "oddsFormat": "american",
                "bookmakers": "hardrockbet,draftkings,fanduel,espnbet,betmgm,caesars",
            },
            timeout=20,
        )
        if r.status_code != 200:
            print(f"  Odds API HTTP {r.status_code}: {r.text[:200]}")
            return []
        return r.json() or []
    except Exception as e:
        print(f"  Odds API error: {e}")
        return []


def fetch_team_stats():
    """All NCAAB teams' KenPom snapshot for the current season."""
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/ncaab_team_stats",
        params={"season": f"eq.{SEASON}", "select": "*", "limit": "500"},
        headers=READ_HEADERS, timeout=15,
    )
    if r.status_code != 200:
        return {}
    rows = r.json() or []
    # ══ 2026-11-12 · RESOLVE BOTH SIDES OF THE JOIN ══════════════════════
    # Keying on the raw `team` string made this half of the join the one
    # spelling that had to be guessed at from the other side. Two of the
    # 365 rows disagree with the alias table's canonical form:
    #
    #     ncaab_team_stats.team      alias canonical_name
    #     'LSU New Orleans'          'New Orleans'
    #     'FIU'                      "Florida Int'l"
    #
    # so a context row naming either school missed its ratings no matter
    # how good the odds-side resolver got. Putting BOTH sides through
    # ncaab_team_resolver means the join is on one vocabulary, and a new
    # upstream spelling is one alias row rather than a code change.
    # The raw key is kept too, so a team the resolver does not know yet
    # still joins exactly as before.
    out = {}
    for row in rows:
        raw = row.get("team")
        out[raw] = row
        canon = _resolver.resolve(raw)
        if canon and canon != raw:
            out.setdefault(canon, row)
    return out


def fetch_alias_map():
    """odds_api_name → canonical_name lookup."""
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/ncaab_team_aliases",
        params={"select": "canonical_name,odds_api_name,alt_names"},
        headers=READ_HEADERS, timeout=15,
    )
    if r.status_code != 200:
        return {}
    out = {}
    for row in r.json() or []:
        canonical = row["canonical_name"]
        if row.get("odds_api_name"):
            out[row["odds_api_name"].lower()] = canonical
        for alt in (row.get("alt_names") or []):
            out[alt.lower()] = canonical
        out[canonical.lower()] = canonical
    return out


def canonical_team(odds_name, alias_map):
    """Normalize an Odds API team name to the canonical name used in
    ncaab_team_stats. Falls back to identity if no alias match found —
    the join just returns None for stats, which we surface as a missing
    pipeline match rather than silently mis-attributing.

    ══ 2026-11-12 · A TEN-MASCOT LIST DECIDED WHICH GAMES HAD RATINGS ════
    ANDY: "ncaab game details, name matching ... need more work."

    This used to be a SECOND resolver: an exact `alias_map` hit, then a
    hand-kept list of ten mascot suffixes (" wildcats", " bulldogs",
    " tigers", " eagles", " hawks", " bears", " lions", " spartans",
    " hurricanes", " sooners"). ncaab_team_resolver was sitting in the
    same directory with 1,458 lookup keys, a real normalize() and a guard
    against a strip that names a different school — and this module never
    imported it.

    Measured on tonight's 24-game slate, three away teams came back NULL
    on every rating, line, projection and primary_play:

        Loyola (MD) Greyhounds @ Towson          away_adj_em NULL
        Maryland-Eastern Shore Hawks @ Rhode I.  away_adj_em NULL
        West Florida Argonauts @ Alabama A&M     away_adj_em NULL

    All three HAVE current-season ratings in ncaab_team_stats
    (-18.57, -20.51, -18.47) and the resolver answers two of the three
    exactly. "Greyhounds" and "Argonauts" are simply not in the list of
    ten. "Hawks" IS — but the key is the raw lowercased string, so
    'maryland-eastern shore hawks' strips to 'maryland-eastern shore'
    with the HYPHEN intact and misses the 'maryland eastern shore' key,
    while resolver.normalize() folds the hyphen first.

    This is the same defect as the client-side stripMascot blocklist that
    gated the NCAAB stats panel (feedback_a_blocklist_duplicating_a_lookup_table),
    reached server-side through a different door. Resolve at the ONE
    chokepoint.

    The IDENTITY fallback is kept deliberately, per the contract above: a
    name we cannot resolve must produce a missing join, never a close
    match on the wrong school.
    """
    canon = _resolver.resolve(odds_name)
    if canon:
        return canon
    # alias_map is still consulted: it is built from the same table but
    # keyed on raw odds_api_name, so a row the resolver's normalizer
    # happens to miss can still land here.
    key = (odds_name or "").lower().strip()
    if key in alias_map:
        return alias_map[key]
    return odds_name


# ─── model: projections + confluence + sweat score ─────────────────────────

def _avg_market_line(bookmakers, market_key, outcome_filter=None):
    """The market line the MOST books posted (spread, total), or None.

    ══ 2026-11-02 · THIS AVERAGED, AND AN AVERAGE IS NOT A LINE ══════════
    It was `sum(vals) / len(vals)`. Average 157.5 and 158.0 across six books
    and you store 157.8333, which no book posted -- so a read taken from
    this column records a bet nobody could place.

    That is where the receipts voided on 11-02 came from:

        Under 157.83333333333334
        Under 154.16666666666666
        Under 149.25

    I attributed those to projected_total in the commit that voided them.
    The measurement says this column is enough on its own. Asked of every
    context table, "is the stored market number a multiple of 0.5":

        NFL     all four columns   ~316 rows      0 violations
        NBA     all four columns   ~114 rows      0
        NHL     open_total          230           4
        NCAAF   close_total         718           9
        NCAAB   close_spread         75          33
        NCAAB   close_total          75          46   <-- 61%

    NCAAB was the outlier because NCAAB was the sport that averaged.

    posted_line.posted_consensus takes the MODE instead -- the line the most
    books posted -- breaking ties toward the median and then toward the
    smaller magnitude, so the result is always a value that appears in the
    quotes. It does not round a genuine quarter-point board; the job is to
    stop inventing numbers, not to impose a convention on a real one.
    (feedback_consensus_line_must_be_posted,
     project_jerry_published_fake_lines_1019)

    ncaab_odds_pull.py writes these same columns and had the same bug; it is
    fixed in the same commit, because fixing one writer and leaving the
    other is feedback_fix_every_writer_to_the_table.
    """
    vals = []
    for bm in bookmakers or []:
        for mkt in bm.get("markets", []):
            if mkt.get("key") != market_key:
                continue
            for o in mkt.get("outcomes", []):
                if outcome_filter and not outcome_filter(o):
                    continue
                pt = o.get("point")
                if pt is not None:
                    vals.append(float(pt))
    return _posted_consensus(vals)


def _avg_ml(bookmakers, team_name):
    """The ML price to store for a team: an actually-quoted one, or None.

    Was `int(sum(vals) / len(vals))`. A mean price is less obviously fake
    than a mean LINE because prices move continuously, but it is still a
    price no book showed, and every ROI figure computed from it inherits
    that (feedback_flat_110_inflates_every_ml_figure). posted_price takes
    the quoted price nearest the median.
    """
    vals = []
    for bm in bookmakers or []:
        for mkt in bm.get("markets", []):
            if mkt.get("key") != "h2h":
                continue
            for o in mkt.get("outcomes", []):
                if o.get("name") == team_name and o.get("price") is not None:
                    vals.append(int(o["price"]))
    return _posted_price(vals)


#: adjEM differential -> expected game margin, fitted 2026-11-06 against two
#: independent targets (0.973 vs actual final margins n=134, 0.935 vs the
#: posted close_spread n=189) with NO venue term in the regression.
#:
#: SUPERSEDED 2026-11-29 and kept for provenance, not retired: the omitted
#: venue term biased this slope upward (see compute_projections.__doc__). The
#: live path uses ADJ_EM_SLOPE + NCAAB_HFA_POINTS below. `_client_parity_self_test`
#: still pins app/index.tsx to this value because the client's own fallback is
#: being moved to the pair in the same change; when the client no longer
#: declares NCAAB_ADJ_EM_TO_MARGIN the test moves with it.
ADJ_EM_TO_MARGIN = 0.97

#: ── 2026-11-29 · compute_projections HAD NO HOME-COURT TERM ───────────────
#: adj_em is a NEUTRAL-SITE per-100-possession efficiency margin. The line is
#: not neutral-site. Nothing here added a venue term, so every true home game
#: was projected as if played on neutral floor -- for the whole season.
#:
#: MEASURED on the 703 graded games from 11-06 with a stored snapshot, where
#: edge = projected_spread - market home margin:
#:
#:     true HOME games     n=531   mean edge -2.834   t=-13.4   leans home 25%
#:     NEUTRAL-SITE games  n=172   mean edge +0.179   t= +0.7   leans home 50%
#:
#: On neutral floors the projection is unbiased and splits its leans exactly
#: 86/172. On home floors it is ~3 points short and prefers the AWAY team on
#: three games in four. That is a missing venue term and nothing else.
#:
#: THIS WAS ALREADY KNOWN AND ROUTED AROUND, NOT FIXED. ncaab_conviction.py
#: says so in its own header -- "The HFA term is the find. compute_projections
#: has NO home-court term at all" -- and built margin_estimate() to recompute
#: from adj_em_gap rather than read this column. ncaab_mc_simulator carries
#: HFA_POINTS = 3.5. app/index.tsx:12806 DISPLAYS "HCA: 3.5 pts" to the user
#: while app/index.tsx applies none of it to its own projection. So three
#: siblings had the term and the column every surface actually reads did not
#: ([[feedback_a_writer_in_no_workflow]], [[feedback_fix_every_writer_to_the_table]]).
#:
#: WHY IT MATTERED. spread_edge = projected_spread + close_spread feeds
#: compute_sweat_score (:434) and compute_primary_play (:306). A projection
#: ~3 points short on home favourites makes |spread_edge| BIGGER, so 40 extra
#: games of 827 cleared the 2.0 PRIME gate on a phantom edge -- the same
#: failure mode as the /3 divisor, one third the size and only on home floors.
#: It did NOT corrupt the published pick side (76.1% home, and HIGHER on home
#: floors at 77.5% than on neutral at 71.4% -- the pick is chalk-driven), but
#: it did reach user-facing prose: generate_ncaab_game_reads.py renders
#: "Model likes {fav} by {x} more than market", which fired 499 times and
#: named the AWAY team 388 of them (78%). With the term: 240 home / 219 away.
#:
#: THE SLOPE MOVES WITH IT -- textbook omitted-variable bias. 0.97 was fitted
#: without a venue term, so the slope absorbed part of it. ncaab_conviction
#: fitted the pair JOINTLY (slope 0.8715, HFA +3.63) and that slope is
#: imported here rather than re-fitted, so there is one slope in the repo.
#:
#: THE MAGNITUDE IS FITTED AGAINST ACTUAL MARGINS, NOT THE LINE. Fitting this
#: against the close is exactly how projected_spread became a rescaled copy of
#: the line ([[feedback_our_own_projection_is_fit_to_the_line]]). Four
#: independent estimates of the NCAAB venue term:
#:
#:     2.21   11-07..11-28 pool, vs ACTUAL final margins   t=+3.7  n=531
#:     2.83   11-07..11-28 pool, vs the CLOSING LINE       t=+13.4 n=531
#:     3.63   ncaab_conviction.HFA_POINTS, jointly fitted 11-01..11-06
#:     3.50   ncaab_mc_simulator.HFA_POINTS, literature prior (~3-4)
#:
#: 2.5 is the midpoint of the two measured on this pool. Scored on
#: 11-07..11-28 (n=667) against actual margins, per-venue bias:
#:
#:     slope/HFA        HOME bias          NEUTRAL bias      mean |bias|
#:     0.9700 / 0.00    +1.022  t=+1.7     -0.971  t=-1.0        1.009
#:     0.8715 / 2.00    +0.007  t=+0.0     -0.780  t=-0.8        0.203
#:     0.8715 / 2.50    -0.493  t=-0.9     -0.780  t=-0.8        0.566
#:     0.8715 / 3.63    -1.623  t=-2.8     -0.780  t=-0.8        1.409
#:
#: 2.00 is the optimum ON THIS POOL and is NOT chosen: picking a pool optimum
#: below every independent prior is the curve-fit that produced the 0.97
#: ([[feedback_measure_the_rule_you_are_coding]]). 2.5 sits inside the band of
#: independent estimates, cuts mean per-venue |bias| from 1.009 to 0.566, and
#: leaves home-floor bias insignificant. The residual -0.78 on neutral floors
#: is a SLOPE/scale issue no venue term can fix and is left measured, not
#: patched.
#:
#: Re-tune ONLY these two numbers, and only against actual margins.
#:
#: Retained for the no-tempo fallback path only. The live path uses
#: NCAAB_HFA_POINTS_KP, below.
NCAAB_HFA_POINTS = 2.5

#: ══ 2026-11-30 · FITTED ON A TIME-SPLIT HOLDOUT ═══════════════════════
#: train <= 2026-11-22 (n=806), holdout n=346. All three fitted on train
#: ONLY and reported on the holdout, so none of them has seen its own test.
#:
#: Our own stored tempo's league mean. NOT KenPom's published figure: the
#: possession formula has to be consistent with the inputs we feed it, and
#: borrowing a constant fitted to a different tempo population would put two
#: scales in one column.
NCAAB_LEAGUE_AVG_TEMPO = 70.501

#: Home edge for the possession-scaled spread. Larger than the 2.5 above
#: because a fixed slope was absorbing part of the home edge; once the slope
#: becomes this game's possessions, the venue term has to carry it alone.
#: Holdout: MAE 9.49, bias +0.83 (the fixed-slope form ran 9.71 / +0.82).
NCAAB_HFA_POINTS_KP = 4.553

#: ══ 2026-11-30 · THE SPREAD PICK TYPE, AND WHY IT IS CAPPED ══════════
#: Andy asked for the type because the engine scores off the spread edge and
#: could only express it as an ml or a total. The type now exists. It is NOT
#: bettable, and the measurement is why — n=1,113 graded games, breakeven
#: 52.38%:
#:
#:     ALL spread picks      49.3%  ROI  -5.84%
#:     backing the DOG       52.1%  ROI  -0.54%   n=691
#:     backing the FAVOURITE 44.8%  ROI -14.50%   n=422   <-- refused in code
#:
#: The favourite side is refused outright. What remains is a coin flip, so
#: the pick is computed, stored, shown and graded at COVERAGE while a shadow
#: record accumulates — the same discipline the total cap uses. Lift this on
#: the graded record, never on a hunch.
NCAAB_SPREAD_TIER_CAP = "COVERAGE"

#: The measured residual on the possession-scaled total. Fitted on train at
#: +0.676; the holdout keeps a -1.66 residual, so this is a PARTIAL
#: correction and is reported as one. It is not stable enough to call the
#: total unbiased -- only much less biased than the -4.76 it replaced.
NCAAB_TOTAL_DEBIAS = 0.676

try:
    from ncaab_conviction import ADJ_EM_SLOPE
except ImportError:                                            # pragma: no cover
    # ncaab_conviction imports nothing but `math`, so this should not fire.
    # If it ever does, a silent fallback to a DIFFERENT slope would put two
    # models in one column ([[feedback_a_derived_column_can_hold_two_models]]),
    # so the fallback is the same number with a loud note rather than 0.97.
    print('  ⚠ could not import ADJ_EM_SLOPE from ncaab_conviction — using '
          'the literal 0.8715; the two files are now free to drift')
    ADJ_EM_SLOPE = 0.8715


def compute_projections(home, away, neutral=False):
    """Compute projected_spread (positive = home favored), projected_total,
    pace, and per-team predicted points using KenPom efficiency formulas.

    `neutral` suppresses the home-court term. Default False, because the
    builder writes rows before enrich_ncaab_venue.py resolves the venue
    (ncaab_pipeline.yml runs this at step 349 and the venue enrichment at
    415) and 75.5% of the graded pool is a true home game — so an unknown
    venue is better served by applying the term than by omitting it. When the
    stored row already carries is_neutral_site the builder passes it through,
    and enrich_ncaab_venue re-derives projected_spread whenever it flips the
    flag, so a neutral-site row does not keep a home-court projection.

      predictedSpread = (home.adjEM - away.adjEM) * ADJ_EM_SLOPE
                        + (0 if neutral else NCAAB_HFA_POINTS)
      projectedTotal  = ((avg_oe + avg_de) / 2 / 100) * pace * 2

    == 2026-11-06 · THE /3 DIVISOR FABRICATED AN 11-POINT EDGE ON EVERY GAME
    The note this replaces said the /3 was "kept for parity until we collect
    server-side data". We have that data now, and /3 is wrong by about 3x.

    Fitted two INDEPENDENT targets, least squares with no intercept:

        adjEM gap -> ACTUAL final margin   slope 0.973  (n=134, median 0.980)
        adjEM gap -> posted close_spread   slope 0.935  (n=189, median 0.938)

    They land in the same place, which is the reassurance. Mean absolute
    error against the final margin: /3.0 gives 15.51 points, 0.973 gives
    8.96.

    WHY IT MATTERED MORE THAN THE PROJECTION ITSELF. compute_sweat_score and
    compute_primary_play both read `spread_edge = projected_spread +
    close_spread` (opposite conventions, so they cancel when model and
    market agree). Compressing the projection 3x meant they never cancelled:

        mean |spread_edge| with /3.0   11.77 points on EVERY game
        mean |spread_edge| with 0.973   2.74 points

    The sweat_score ladder is 4.0 / 3.0 / 2.0 / 1.0 and PRIME ML needs
    |spread_edge| >= 2.0, so an 11-point phantom edge maxed the top band on
    the entire board, every day. That is the engine believing it had a huge
    edge on every NCAAB game, which is how super-juiced chalk earned
    conviction. Andy, 11-06: "ncaab game ... probably still giving out super
    juiced chalk plays like ohio state ml."

    NOTE the theoretical check does NOT agree and the data wins: adjEM is a
    per-100-possession margin and a ~68-possession game would imply ~0.68,
    not ~0.95. Both empirical fits say ~0.95-0.98, so these adj_em values
    are evidently already closer to game scale than the name suggests. Left
    as a named constant so it is tunable when more of the season is graded.

    Convention is unchanged: POSITIVE = home favoured, which is the opposite
    of close_spread, and the two callers above depend on that."""
    h_em = home.get("adj_em")
    a_em = away.get("adj_em")
    h_oe = home.get("adj_oe")
    a_oe = away.get("adj_oe")
    h_de = home.get("adj_de")
    a_de = away.get("adj_de")
    h_tempo = home.get("tempo")
    a_tempo = away.get("tempo")

    out = {
        "projected_spread": None,
        "projected_total": None,
        "pace_avg": None,
        "model_pred_home_points": None,
        "model_pred_away_points": None,
        "adj_em_gap": None,
        # Not a table column — returned so callers and the self-test can see
        # which venue assumption produced this projection.
        "projection_hfa_applied": None,
    }
    if None in (h_em, a_em):
        return out
    out["adj_em_gap"] = round(float(h_em) - float(a_em), 2)
    # 2026-11-29: the venue term. See NCAAB_HFA_POINTS above for why it was
    # absent, what it cost, and why the magnitude is 2.5 rather than the
    # 3.63 its sibling module fitted against a different window.
    # ══ 2026-11-30 · PACE IS A POSSESSION MODEL, NOT AN AVERAGE MINUS 2.5 ══
    # Andy: "we are not meeting the mark on the kenpom data we have".
    # Measured on a TIME-SPLIT holdout (train <= 2026-11-22, n=806;
    # holdout n=346), predicting the ACTUAL total:
    #
    #   pace model                      holdout MAE    bias
    #   avg(tempo) - 2.5   (was here)       14.96     -4.76
    #   avg(tempo)                          14.60     +0.65
    #   KenPom  ht*at/lg_avg                13.95     -2.33
    #   KenPom  + 0.68 de-bias              13.89     -1.66
    #   the market's own close_total        13.59
    #
    # The `- 2.5` was a flat fudge and it was the ENTIRE source of a -4.76
    # point systematic bias: every NCAAB total we published was ~5 points
    # low, which manufactures UNDER leans that are an offset, not a read
    # ([[feedback_a_constant_offset_reads_like_an_edge]]). On Rider @
    # Connecticut it produced "138.4 vs line 138.5 -> lean UNDER"; de-biased
    # the same game projects ~144 and leans OVER.
    #
    # KenPom's possession formula is the principled replacement: two slow
    # teams produce a slower game than either plays alone, which an average
    # cannot express. LEAGUE_AVG_TEMPO is fitted on our own stored tempo, not
    # KenPom's published number -- consistency with our inputs is what the
    # formula needs.
    if None not in (h_tempo, a_tempo):
        pace = float(h_tempo) * float(a_tempo) / NCAAB_LEAGUE_AVG_TEMPO
        out["pace_avg"] = round(pace, 2)
    else:
        pace = None

    # ══ THE SPREAD USES PER-GAME POSSESSIONS, NOT A FIXED SLOPE ══
    # adj_em is a per-100-possession margin, so converting it to points
    # requires THIS game's possession count. A fixed slope is that
    # conversion frozen at one pace. Same holdout, predicting actual margin:
    #
    #   gap * 0.8715 + 2.5        (was here)   MAE 9.71   bias +0.82
    #   gap * pace/100 + 4.55                  MAE 9.49   bias +0.83
    #
    # The fitted HFA is larger (4.55 vs 2.5) because the slope no longer
    # absorbs part of the home edge. Falls back to the fixed slope when
    # tempo is missing -- a projection on the old constant beats none.
    _hfa = 0.0 if neutral else NCAAB_HFA_POINTS_KP
    if pace is not None:
        out["projected_spread"] = round(
            out["adj_em_gap"] * pace / 100.0 + _hfa, 2)
    else:
        _hfa = 0.0 if neutral else NCAAB_HFA_POINTS
        out["projected_spread"] = round(
            out["adj_em_gap"] * ADJ_EM_SLOPE + _hfa, 2)
    out["projection_hfa_applied"] = _hfa

    if pace is not None and None not in (h_oe, a_oe, h_de, a_de):
        # Symmetric efficiency: own offense vs opponent defense, at this
        # game's possessions. The de-bias constant is fitted on train and
        # validated on the holdout above; it is a measured offset, not a
        # tuning knob.
        h_pts = ((float(h_oe) + float(a_de)) / 2.0 / 100.0) * pace
        a_pts = ((float(a_oe) + float(h_de)) / 2.0 / 100.0) * pace
        total = h_pts + a_pts + NCAAB_TOTAL_DEBIAS
        out["projected_total"] = round(total, 1)
        # ══ ONE PROJECTION, NOT TWO ══════════════════════════════════════
        # These two columns used to be an INDEPENDENT estimate of the same
        # game, and the app showed both at once: on Rider @ Connecticut
        # Jerry's narrative read "Connecticut projects 76.8; Rider 61.6"
        # (margin 15.2) while the Predicted Score panel directly above it
        # read 91.2 - 47.2 (margin 44.0), both summing to the same total.
        # Two projections, one screen, 28.8 points apart.
        #
        # The per-team split was also the WEAKER estimator: predicting
        # actual margin it ran MAE 12.34 / bias -6.85 against the adj_em
        # form's 9.49 / +0.83. So the total is split BY the projected
        # spread rather than estimated separately -- the panel's arithmetic,
        # which was always the better number
        # ([[feedback_a_derived_column_can_hold_two_models]]).
        _ps = out["projected_spread"]
        out["model_pred_home_points"] = round((total + _ps) / 2.0, 1)
        out["model_pred_away_points"] = round((total - _ps) / 2.0, 1)
    return out


def compute_confluence(home, away):
    """Count signals that lean toward home vs away, mirror of MLB's
    signal_confluence_breakdown. Returns (net, breakdown_dict)."""
    breakdown = {}

    # adj_em — pure efficiency
    if home.get("adj_em") is not None and away.get("adj_em") is not None:
        if home["adj_em"] > away["adj_em"]:
            breakdown["adj_em"] = "home"
        elif away["adj_em"] > home["adj_em"]:
            breakdown["adj_em"] = "away"

    # Four-factor exploit edges (offense rank vs opp defense rank)
    # If home_off_rank is materially better than away_def_rank → home edge
    EXPLOIT = 100  # rank-points threshold for an exploitable edge
    for factor in ("efg", "to", "or", "ftr"):
        h_off = home.get(f"{factor}_o_rank")
        h_def = home.get(f"{factor}_d_rank")
        a_off = away.get(f"{factor}_o_rank")
        a_def = away.get(f"{factor}_d_rank")
        # home exploits = home_off significantly better than away_def
        if h_off is not None and a_def is not None and (a_def - h_off) >= EXPLOIT:
            breakdown[f"{factor}_exploit"] = "home"
        elif a_off is not None and h_def is not None and (h_def - a_off) >= EXPLOIT:
            breakdown[f"{factor}_exploit"] = "away"

    # Defense edge — adj_de_rank
    if home.get("adj_de_rank") is not None and away.get("adj_de_rank") is not None:
        if abs(home["adj_de_rank"] - away["adj_de_rank"]) >= 30:
            breakdown["defense"] = "home" if home["adj_de_rank"] < away["adj_de_rank"] else "away"

    # Tempo edge — slower team tends to control pace
    if home.get("tempo") is not None and away.get("tempo") is not None:
        if abs(home["tempo"] - away["tempo"]) >= 3:
            breakdown["tempo_control"] = "home" if home["tempo"] < away["tempo"] else "away"

    # SOS edge — strength of schedule
    if home.get("sos") is not None and away.get("sos") is not None:
        if abs(home["sos"] - away["sos"]) >= 2.5:
            breakdown["sos"] = "home" if home["sos"] > away["sos"] else "away"

    # Luck — negative luck is a positive regression signal
    h_luck = home.get("luck"); a_luck = away.get("luck")
    if h_luck is not None and a_luck is not None:
        if a_luck < -0.05 and h_luck > a_luck + 0.05:
            breakdown["luck"] = "away"  # away due to regress UP (was unlucky)
        elif h_luck < -0.05 and a_luck > h_luck + 0.05:
            breakdown["luck"] = "home"

    h = sum(1 for v in breakdown.values() if v == "home")
    a = sum(1 for v in breakdown.values() if v == "away")
    net = h - a  # positive = home leans, negative = away
    return net, breakdown


def compute_sweat_score(projected_spread, close_spread, confluence_net, projected_total, close_total):
    """Single sweat score 0-100. Mirror of MLB structure: blend of model
    edge magnitude + signal confluence + total disagreement.

    Tier cutoffs match MLB / play_of_day._sweat_tier:
      PRIME ≥ 80 | STRONG ≥ 65 | LIGHT ≥ 50 | PASS < 50
    """
    score = 45  # base

    # Spread edge — model vs market
    if projected_spread is not None and close_spread is not None:
        # close_spread is home perspective: negative = home favored
        # projected_spread positive = home favored → match signs
        spread_edge = abs(projected_spread + close_spread)  # MLB convention
        if spread_edge >= 4.0:
            score += 25
        elif spread_edge >= 3.0:
            score += 18
        elif spread_edge >= 2.0:
            score += 12
        elif spread_edge >= 1.0:
            score += 6

    # Confluence — multi-signal stacking
    abs_conf = abs(confluence_net)
    if abs_conf >= 5:
        score += 18
    elif abs_conf >= 4:
        score += 12
    elif abs_conf >= 3:
        score += 8
    elif abs_conf >= 2:
        score += 4

    # Total edge
    if projected_total is not None and close_total is not None:
        total_edge = abs(projected_total - close_total)
        if total_edge >= 8.0:
            score += 8
        elif total_edge >= 5.0:
            score += 5
        elif total_edge >= 3.0:
            score += 3

    return min(100, max(0, score))


def sweat_tier(score):
    if score >= 80: return "PRIME"
    if score >= 65: return "STRONG"
    if score >= 50: return "LIGHT_LEAN"
    return "PASS"


#: Tier ceiling for an NCAAB total. 'COVERAGE' keeps the pick visible on the
#: game card with its number stated honestly, while stopping every curated
#: surface from treating it as a play (they filter PRIME/STRONG). Raise this
#: only when NCAAB totals have a graded record that clears breakeven.
NCAAB_TOTAL_TIER_CAP = "COVERAGE"

#: Tier ceiling for an NCAAB MONEYLINE, same mechanism and same reason as
#: the totals cap above.
#:
#: ══ 2026-11-02 · 62 OF 119 GAMES CARRIED A "STRONG" ML AT A LOCK PRICE ══
#: These rows were invisible until today because ncaab_game_context filed
#: every game under the job run date. Correcting that put the real slate on
#: the board and the badges with it:
#:
#:     primary_play type=ml on 2026-11-02:  69 rows
#:        tier STRONG 62,  LIGHT_LEAN 7
#:        61 carry a price: range -100000 .. -105, MEDIAN -10000
#:        50 of 61 worse than -300;  55 of 61 worse than -200
#:        ten at -100000 -- risk 1,000 to win 1 -- on 28.5 to 40.5 point
#:        favourites: "Illinois ML lean", STRONG, spread -40.5
#:
#: A STRONG badge on a 40-point favourite's moneyline is not a play, and
#: "2/4 lens lean" is not a reason to make one.
#:
#: MEASURED, and it is not a juice problem -- it is the whole market.
#: 4,981 NCAAB favourite-ML plays carrying a close price and a final score,
#: ROI at each row's own price:
#:
#:     price band          n     win%   breakeven   edge pp     ROI
#:     -100000..-1000    930   95.70%     95.78%     -0.08    -0.10%
#:       -1000..-500     573   86.04%     87.13%     -1.10    -1.22%
#:        -500..-300     769   77.89%     79.00%     -1.11    -1.41%
#:        -300..-250     390   70.26%     73.40%     -3.14    -4.29%
#:        -250..-200     501   69.26%     69.23%     +0.03    +0.01%
#:        -200..-150     853   60.38%     63.26%     -2.88    -4.44%
#:        -150..-100     959   53.49%     56.37%     -2.88    -5.08%
#:
#: NOT ONE BAND CLEARS BREAKEVEN. The heavy end holds split-half by date
#: (-1.20% n=1136 early, -0.45% n=1136 late): fairly priced, so a "lean"
#: adds nothing but vig. There is no price at which to let this through, so
#: a juice threshold would have been the wrong fix.
#:
#: AND THE ENGINE'S OWN SELECTION CANNOT BE MEASURED. ncaab_game_results
#: carries projected_spread on 0 of 11,529 rows, and projected_total,
#: home_adj_em, away_adj_em and adj_em_gap on 0 as well -- so there is no
#: way to reconstruct which side this function would have taken on a past
#: game, and no way to show it beats the blanket control above. An
#: unmeasured selection must not outweigh a measured one
#: (feedback_unmeasured_signal_must_not_outweigh_measured), and it
#: certainly must not outweigh a measured NEGATIVE.
#:
#: Capped rather than deleted, for the same reason as the totals: the pick
#: is still computed, still stored and still shown on the game card with its
#: side and number, so a shadow record accumulates and this lifts on
#: evidence. Raise it only when NCAAB ML has a graded record of OUR picks
#: that clears breakeven -- which first requires persisting projected_spread
#: into ncaab_game_results so the question can be asked at all.
NCAAB_ML_TIER_CAP = "COVERAGE"

#: ══ 2026-11-18 · THE TIER CAP ABOVE WAS NEVER A GATE ══════════════════
#:
#: Andy, 2026-11-18: "I am still seeing jerry reads with juiced up ml plays
#: like Kansas ... model said KU by 22.3 but play was KU ml when they were
#: 16.5 point favorites. why is this still happening, when I bring up items
#: why are things never fixed."
#:
#: He is right, and the receipt is exact. UNLV @ Kansas, 2026-11-17:
#:
#:     model.projected_spread    22.3      (KU by 22.3)
#:     market.close_spread      -16.5      (KU laying 16.5)
#:     market.close_home_ml     -2100      <- what we put up
#:     primary_play              "Kansas ML", type ml, PRIME->COVERAGE
#:
#: The displayed read even argued the spread: "The model projects a 22-point
#: Kansas win; market is laying only 16.5 ... that 5.8-point edge between
#: projection and spread ... Edge lives there." The 5.8 points live on the
#: SPREAD. We recommended the moneyline at -2100, where breakeven is 95.5%.
#:
#: WHY THE CAP DID NOT STOP IT. The measurement in NCAAB_ML_TIER_CAP's own
#: docstring is correct and damning -- 4,981 favourite-ML plays, not one
#: price band clears breakeven, and it concludes "there is no price at which
#: to let this through". The implementation then let it through at EVERY
#: price and changed the badge from PRIME to COVERAGE. A tier is a label;
#: it does not remove the play from the read. This is exactly
#: feedback_a_display_label_became_a_gating_tier, and it is the same shape
#: as the 11-17 finding that zeroing conviction while leaving the tier bars
#: alone was cosmetic.
#:
#: MEASURED COST, read surface, since 2026-11-10: 123 of 334 ML primary
#: plays were priced past -300 (NCAAB 73, NCAAF 48, NBA 2), ten of them at
#: -100000 -- a price no book posts, i.e. a sentinel for "no moneyline
#: offered" that we rendered as a recommendation. 18 reached graded
#: receipts: 13-5, 72.2%, ROI -15.8%. They LIFT the displayed hit rate by
#: ~1pp while losing money, which is feedback_flat_110_inflates_every_ml_figure
#: and feedback_the_engine_scores_winners_not_prices in one row.
#:
#: WHY HERE AND NOT ONLY AT THE CHOKEPOINT. `defensive_gates` already owns
#: `_ml_odds_too_juiced` (-300, and it correctly treats unknown odds on a
#: >20pt favourite as juiced) and `reroute_ml_if_trapped`, which is the
#: reroute-to-the-spread Andy asked for on 2026-09-03: "make sure no heavy
#: juice chalk being promoted". Both are reachable ONLY from the LR-override
#: branch, and NCAAB is the one sport that never calls
#: apply_all_defensive_gates at all -- MLB, NBA, NHL, NFL and NCAAF all do.
#: So for NCAAB every gate in that module is dark. Wiring NCAAB into the
#: chokepoint is the right structural fix and it carries the LR override
#: with it, so it needs a shadow run and Andy's sign-off; it is NOT a 6pm
#: change on a live slate. This constant closes the hole at the SOURCE in
#: the meantime, which is the repo's own source+chokepoint pattern.
#:
#: -300 adds no new threshold. It is the number already enforced in
#: ncaab_resolve_primary_play.ML_JUICE_MAX, defensive_gates._ml_odds_too_juiced,
#: SOLE_PICK_ML_JUICE_MAX and apply_ml_juice_cap_to_card, with POTD stricter
#: at -250. The sibling resolver suppressed its three ML branches on the same
#: reasoning and recorded why the fallthrough is safe: "blocking the three ML
#: branches lets the same game fall through to its total branches, which is
#: strictly better than publishing an unplayable moneyline: the game keeps
#: coverage, just not a fake recommendation." Same chain shape here -- the
#: branches are early-returns in priority order, so a blocked ML falls to
#: rule 2/4 totals.
#:
#: AN UNKNOWN PRICE DOES NOT BLOCK, WITH ONE EXCEPTION THAT THE DATA FORCED.
#: In general an absent number is not evidence of a bad one, and refusing on
#: unknown would delete coverage on every game the odds feed has not yet
#: reached (feedback_column_presence_is_not_contamination). My first draft of
#: this gate stopped there and called `_ml_odds_too_juiced`'s ">20pt
#: favourite with no price" rule a guess. Shadowing 256 contexts over
#: 11-14..11-19 showed it is not a guess: of the 8 ML plays that survived on
#: an unknown price, SEVEN were favourites laying 32.5 to 46.5 points --
#: USC -46.5, Vanderbilt -40.5, Missouri -40.5, Maryland -35.5, Baylor -34.5,
#: Minnesota -33.5, Nebraska -32.5. The price is NULL on exactly those games
#: *because* no book writes the moneyline; NULL is the sentinel, the same way
#: -100000 is. Letting them through on "unknown" would have reproduced the
#: whole defect through the one door left open, which is the partial fix Andy
#: is objecting to. So a favourite past _UNKNOWN_PRICE_FAV_SPREAD blocks too,
#: matching _ml_odds_too_juiced exactly rather than inventing a second rule.
#: A DOG with an unknown price still passes -- a dog's absent price is a feed
#: gap, not a sentinel.
NCAAB_ML_JUICE_MAX = -300.0

#: Shortest price NCAAB will SELECT on a moneyline, i.e. the DOG bar. A price
#: strictly ABOVE this (-99, +114, +215) is an underdog moneyline; -100 itself
#: passes, matching the resolver's `>` comparison exactly.
#:
#: == 2026-12-15 . WRITER PARITY ONLY -- THIS CHANGES NOTHING TODAY ========
#: `ncaab_resolve_primary_play.ML_DOG_MIN` has refused dog moneylines since
#: 2026-12-07; this builder had no such bar, and the two writers disagreeing
#: on a gate is how the resolver once published a moneyline the builder had
#: already refused ([[feedback_fix_every_writer_to_the_table]]). This closes
#: that asymmetry.
#:
#: BE HONEST ABOUT ITS EFFECT. A/B-replayed across all 1,905 stored contexts
#: with the bar on and off, it changes **0 of 1,905 outputs**. Reproducing
#: build-time conditions on the five games that shipped a dog ML (Iona +114,
#: Little Rock +144, Santa Clara +155, Tulane +145, NJIT +145) it changes
#: **0 of 5**: this function emits the dog SPREAD on all of them, with or
#: without the bar. So it does NOT explain, and does not fix, the 9 dog
#: moneylines that reached `game_read` on and after 2026-12-07. That cause is
#: still open -- the stored `primary_play` on those rows reads `<home> ML`
#: while this builder emits `<home> +3.5`, so a later writer replaced it, and
#: `resolve()` returns None under reproduction so it was not pinned down.
#:
#: The cell it would refuse, if the ML branch ever reached it with a dog
#: price: priced-only, non-owner NCAAB ml receipts go 13-49 / -54.97% ROI on
#: n$=62, clearing 2SE; independently reproduced 2026-12-15 on the
#: +100-or-better band at 15-52 = 22.39% against the 39.97% those prices
#: require, -51.94% ROI (n=67).
#:
#: A sibling guard that ALSO refused a dog ML whose price had not posted yet
#: was written and REVERTED the same day: `ml_blocked = True` cascades, and
#: it turned `Wisconsin +6.5` into `Over 130.5` and `Maryland +15.5` into no
#: play -- suppressing dog SPREADS, the exact exposure we want to keep. Do
#: not reintroduce it without tracing that cascade first.
#:
#: Refuses a MARKET; never flips a side, never invents a dog opinion
#: ([[feedback_a_fade_needs_a_negative_correlation]]). Must stay equal to
#: ncaab_resolve_primary_play.ML_DOG_MIN.
NCAAB_ML_DOG_MIN = -100.0


#: Spread magnitude past which a favourite's MISSING moneyline is read as
#: "no book will write it" rather than "not fetched yet".
#:
#: 2026-12-08: was 20.0, justified by "7 rows" and by matching
#: defensive_gates._ml_odds_too_juiced. Neither is a measurement of THIS
#: threshold, and 20.0 let an unknown price through on every game inside 20
#: points -- 1,207 of which carry a favourite the books price past -300.
#: Re-measured on n=2,780 NCAAB games with both a spread and a favourite
#: moneyline: 0.0% are past -300 under 6 points, 7.6% at 6-7, 93.3% at 7-8
#: and 100.0% past 7.5. The full table is beside
#: ncaab_resolve_primary_play.UNKNOWN_PRICE_FAV_SPREAD, which this must stay
#: equal to -- the two writers disagreeing on it is how the resolver
#: published a moneyline the builder had already refused
#: ([[feedback_fix_every_writer_to_the_table]]).
_UNKNOWN_PRICE_FAV_SPREAD = 7.0


#: Key the suppression paths write onto the context so a DELIBERATE
#: withdrawal is distinguishable from an absent pick. Never a DB column —
#: `upsert_context` pops it before the payload is assembled.
WITHDRAWN_KEY = '_pick_withdrawn'
_SUPPRESS_KEY = '_suppressed_reason'


def _withdraw(ctx, reason: str) -> None:
    """Record WHY a market was suppressed, for the publish lock to read.

    == WHY THIS EXISTS (2026-11-30) =====================================
    Andy, on the Rider @ Connecticut screen: the app was showing
    'Connecticut ML' on a team laying 44.5 with no posted moneyline. The
    engine had already stopped picking it — a rebuild returned None for
    that game and for two others — and `pick_lock.preserve_published`
    handed all three back:

        [LOCK] keeping published 'Connecticut ML' (rebuild wanted 'None')
        [LOCK] keeping published 'Fairleigh Dickinson ML' (wanted 'None')
        [LOCK] keeping published 'Montana St. ML'        (wanted 'None')

    The lock is right to hold a published pick against a rebuild — that is
    the whole point of it ([[feedback_frozen_artifact_vs_live_reference]]).
    But it could not tell these apart:

        rebuild returned None because the feed was empty   -> HOLD
        rebuild returned None because we SUPPRESSED it     -> RELEASE

    A bare None is ambiguous, and treating every None as a withdrawal
    would let one feed outage wipe every published pick on the slate. So
    the withdrawal has to say so out loud. Same shape as the existing
    TOP_PICK_BARRED release in pick_lock: a suppression that any
    'keep what we had' path can undo is not a suppression.
    """
    if isinstance(ctx, dict) and reason:
        ctx[_SUPPRESS_KEY] = reason


# ══ 2026-12-03 · B302 — A TOTAL PLAY OUTLIVES THE NUMBER IT WAS PICKED AT ══
# compute_primary_play reads `close_total`, which is correct at the moment it
# runs. But freeze_closing_lines.py says it in its own docstring: close_total
# "was overwritten by whatever pull ran most recently". The play is computed
# against an early capture, the column is later corrected, and the play is
# never revisited.
#
# Measured over 2026-11-01..12-02: the stored play's line is more than 1pt
# from close_total on 191 of 299 total reads (64%), and it is OUTSIDE the
# open-to-close range on 136 of 229 -- so it is not line movement. It is not
# an index shift either (neighbour offsets scatter: 13 of 165) and there are
# zero duplicate fixture rows.
#
# The damage is not cosmetic, because the SIDE is chosen against that number.
# Marshall @ Youngstown St. 11-14 stored "Over 142.5" with open 159.5 and
# close 157.5; at the real number that is an UNDER. And the error is not
# symmetric: we take OVER precisely when the captured total reads unusually
# LOW, so the correction moves against us every time. UNDER picks sit +7.36
# above the eventual close, OVER picks -14.42 below it, and the offset
# favours the pick on 160 of 191 = 83.8%. Grading at the stored line turned
# 90-170 into 140-120.
#
# This revalidates a stored play against the CURRENT total. It touches TOTAL
# plays only -- spreads from the same writer are clean (mean |pub|-|close|
# +0.08, off by >1pt on 10/194) and a guard must not reach past what it
# guards ([[feedback_a_guards_blast_radius]]).
TOTAL_LINE_TOLERANCE = 1.0


def revalidate_total_play(ctx, pp=None, tol=TOTAL_LINE_TOLERANCE):
    """Re-derive a stored TOTAL primary_play against the current market total.

    Returns (play, action). `action` is one of:
      'unchanged'  nothing to do, or not judgeable (no current total)
      'relined'    same side, line and label refreshed to the real number
      'flipped'    the real number puts the edge on the OTHER side
      'withdrawn'  at the real number the edge no longer clears the bar

    A withdrawal returns tier 'PASS', which is the shape the reads writer
    already treats as "nothing to publish" -- it does not invent a new
    tier for a downstream reader to mishandle.
    """
    if pp is None:
        pp = ctx.get('primary_play')
    if not isinstance(pp, dict) or str(pp.get('type')) != 'total':
        return pp, 'unchanged'
    stored = pp.get('line')
    current = ctx.get('close_total')
    if current is None:
        current = ctx.get('open_total')
    proj = ctx.get('projected_total')
    if stored is None or current is None or proj is None:
        return pp, 'unchanged'
    try:
        stored_f, current_f, proj_f = float(stored), float(current), float(proj)
    except (TypeError, ValueError):
        return pp, 'unchanged'
    if abs(stored_f - current_f) <= tol:
        return pp, 'unchanged'

    edge = round(proj_f - current_f, 2)
    old_side = str(pp.get('side') or '').upper()
    out = dict(pp)
    out['_line_repair'] = {'was': stored_f, 'now': current_f,
                           'edge_was': pp.get('_edge'), 'edge_now': edge,
                           'why': 'B302 stored line is not the market line'}
    if abs(edge) < 5.0:
        out['tier'] = 'PASS'
        out['side'] = None
        out['line'] = current_f
        out['label'] = None
        out['sub'] = (f'Withdrawn — this play was selected against a total of '
                      f'{stored_f:g}; the market total is {current_f:g}, where '
                      f'the model edge is {edge:+.1f} and no longer clears the '
                      f'5-point bar.')
        return out, 'withdrawn'

    side = 'Over' if edge > 0 else 'Under'
    out['side'] = side.upper()
    out['line'] = current_f
    out['label'] = f'{side} {current_f:g}'
    out['_edge'] = edge
    out['sub'] = (f'Model projects {proj_f:.1f} vs market {current_f:g} '
                  f'({edge:+.1f}) — INFO ONLY: NCAAB totals measured '
                  f"{'45.5% in the 155-165 band' if 155 <= current_f < 165 else '49.4%'}"
                  f' vs 52.38% breakeven, and this projection has no graded '
                  f'record. Reselected at the market total (was {stored_f:g}).')
    return out, ('flipped' if side.upper() != old_side else 'relined')



# ══ 2026-12-17 · THE TOTAL READ WAS 94% UNDER, AND THAT IS THE MODEL ═════
# ANDY: "I can't stress enough ... it needs to be able to read signals
# better. Something has to give every day, its excuses on why it can't be
# done."
#
# He is right and the number is damning. Over 1,954 context rows
# (2026-11-01..12-17) this file's compute_primary_play returned:
#
#     total UNDER   711  36.4%        spread AWAY  563  28.8%
#     NO PLAY       464  23.7%        spread HOME  122   6.2%
#     ml HOME        49   2.5%        total OVER    44   2.3%
#
# **94.2% of every total pick is an UNDER** (711 of 755). That is not a
# read of 755 games. `projected_total - close_total` has median -4.60 and
# is negative on 85.2% of 1,835 rows: the projection sits ~4.6 points below
# market as a constant, so `abs(total_edge) >= 3.0` mostly measures the
# OFFSET. Rule 2's own note already saw one night of this ("it does not
# find five edges -- it restates one calibration bias five times") and
# capped the tier instead of fixing the signal.
#
# CENTRING IT IS WORTH REAL ACCURACY, graded on final scores, walk-forward
# (trailing median from games strictly BEFORE each date, n>=30):
#
#     RAW       edge >= 3   n=1184   588-596   49.66%
#     CENTRED   edge >= 3   n= 876   450-426   51.37%     +1.71pp
#
# and the side split goes 94.2% UNDER -> 50.0% (447/447 on a 7-day window).
# Breakeven is 52.38%, so this is NOT a bettable total and the COVERAGE cap
# stays exactly where it is. What changes is that the read now says
# something about the game instead of about the model.
#
# ══ AND THE SAME TREATMENT MAKES THE SPREAD WORSE ════════════════════════
# Measured the identical way, same games, same walk-forward median:
#
#     spread RAW      all n=968  48.86%   DOG n=590  50.34%
#     spread CENTRED  all n=979  47.50%   DOG n=456  48.46%
#
# So the spread edge is NOT centred. Its -0.89 median is carrying something;
# removing it costs 1.36pp overall and 1.88pp on the dog side, which is the
# only cell this sport has ever had near breakeven. One correction, applied
# per signal because it was measured per signal -- a single rule for "the
# edges" would have quietly cost more than it gained
# ([[feedback_measure_the_feature_at_its_writer_not_the_nearest_table]]).
NCAAB_TOTAL_CENTRE_DAYS = 7
NCAAB_TOTAL_CENTRE_MIN_N = 30
_TOTAL_CENTRE_CACHE: dict = {}


def ncaab_total_edge_centre(game_date, fetch=None):
    """Trailing median of (projected_total - close_total), or None.

    WALK-FORWARD BY CONSTRUCTION: only games with `game_date <` the slate's
    own date are read, so a centre computed for tonight never contains
    tonight. This repo has paid for the other kind more than once
    ([[feedback_check_computed_at_before_backtesting_a_column]]).

    Returns None -- and callers then use the RAW edge -- when fewer than
    NCAAB_TOTAL_CENTRE_MIN_N prior games are available. Failing open to
    today's behaviour is the right default for a correction: a thin median
    is a worse estimate of the offset than no correction at all, and an
    early-season slate has nothing to centre on.
    """
    if not game_date:
        return None
    key = str(game_date)[:10]
    if key in _TOTAL_CENTRE_CACHE:
        return _TOTAL_CENTRE_CACHE[key]
    centre = None
    try:
        import datetime as _dt
        import statistics as _st
        d0 = _dt.date.fromisoformat(key)
        lo = (d0 - _dt.timedelta(days=NCAAB_TOTAL_CENTRE_DAYS)).isoformat()
        if fetch is None:
            def fetch(**params):
                r = requests.get(f'{SUPABASE_URL}/rest/v1/ncaab_game_context',
                                 headers=READ_HEADERS, params=params,
                                 timeout=30)
                return r.json() if r.status_code == 200 else []
        rows = fetch(select='projected_total,close_total,open_total',
                     game_date=f'gte.{lo}',
                     **{'and': f'(game_date.lt.{key})'}, limit='4000')
        vals = []
        for x in (rows or []):
            ct = x.get('close_total')
            if ct is None:
                ct = x.get('open_total')
            if x.get('projected_total') is None or ct is None:
                continue
            try:
                vals.append(float(x['projected_total']) - float(ct))
            except (TypeError, ValueError):
                continue
        if len(vals) >= NCAAB_TOTAL_CENTRE_MIN_N:
            centre = round(_st.median(vals), 2)
            print(f'    total-edge centre for {key}: {centre:+.2f} '
                  f'(median of {len(vals)} prior games, '
                  f'{NCAAB_TOTAL_CENTRE_DAYS}d)')
        else:
            print(f'    total-edge centre for {key}: NOT APPLIED — only '
                  f'{len(vals)} prior games (< {NCAAB_TOTAL_CENTRE_MIN_N}); '
                  f'reads fall back to the RAW edge')
    except Exception as e:                                     # noqa: BLE001
        print(f'    total-edge centre raised {type(e).__name__}: {e} — '
              f'reads fall back to the RAW edge')
    _TOTAL_CENTRE_CACHE[key] = centre
    return centre


def ncaab_spread_candidate(ctx, spread_edge=None):
    """The NCAAB spread read, as ONE definition both writers call.

    Returns (play | None, refusal | None). Pure: reads ctx, writes nothing,
    never raises.

    == 2026-12-08 - WHY THIS IS A FUNCTION AND NOT A SECOND COPY ==========
    This rule used to live only inside compute_primary_play. The 4-lens
    resolver runs AFTER that builder and REPLACES primary_play, and it has
    no spread branch at all -- so on 2026-12-08 the builder emitted a spread
    read on 17 of 43 games and the resolver overwrote every one of them with
    a moneyline, including `spread: Penn St. +8.5` -> `ml: Nebraska ML` at a
    price past our own -300 cap.

    Copying the rule into the resolver would have made it two rules that
    drift, which is the defect this codebase has already paid for more than
    once ([[feedback_fix_every_writer_to_the_table]],
    [[feedback_two_writers_two_words_for_a_flip]]). So the rule moves here
    and both callers import it. Changing the spread policy now means
    changing this function, and there is nowhere else it can disagree.

    THE MEASUREMENT IS UNCHANGED (n=1,113 graded, breakeven 52.38%):
        ALL spread picks      n=1113   49.3%   ROI  -5.84%
        we back the FAVOURITE n= 422   44.8%   ROI -14.50%   ~3 SE -> REFUSED
        we back the DOG       n= 691   52.1%   ROI  -0.54%   coin flip
    Edge SIZE does not replicate out of sample, so it decides only THAT
    there is a read, never how strongly to tier it. The dog side is capped
    at COVERAGE: computed, stored, visible, graded, and not bettable until a
    forward record earns it.
    """
    try:
        close_spread = ctx.get('close_spread')
        if close_spread is None:
            close_spread = ctx.get('open_spread')
        proj = ctx.get('projected_spread')
        if close_spread is None or proj is None:
            return None, None
        if spread_edge is None:
            spread_edge = round(float(proj) + float(close_spread), 2)
        abs_edge = abs(spread_edge)
        if abs_edge < 2.0:
            return None, None
        side = "HOME" if spread_edge > 0 else "AWAY"
        team = (ctx.get('home_team') or 'Home') if side == "HOME"             else (ctx.get('away_team') or 'Away')
        line = (float(close_spread) if side == "HOME"
                else -float(close_spread))
        if line < 0:
            return None, (f"spread on the FAVOURITE ({team} {line:+g}) — "
                          f"measured 44.8% on n=422, ~3 SE below the 52.38% "
                          f"breakeven")
        return {
            "type": "spread",
            "tier": NCAAB_SPREAD_TIER_CAP,
            "side": side,
            "line": line,
            "label": f"{team} {line:+g}",
            "sub": (f"Model projects {float(proj):+.1f} "
                    f"vs market {-float(close_spread):+.1f} "
                    f"({abs_edge:.1f} pts) — INFO ONLY: our NCAAB spread "
                    f"read runs 52.1% on n=691 backing dogs, against a "
                    f"52.38% breakeven, and has no graded record yet"),
            "signal_floor": 70,
            "_spread_cap": {
                "from": "STRONG", "to": NCAAB_SPREAD_TIER_CAP,
                "basis": "n=1113 all 49.3% / -5.84%; dog side 52.1% "
                         "n=691; favourite side 44.8% n=422 and is "
                         "refused outright; edge-size bands do not "
                         "replicate out of sample"},
        }, None
    except (TypeError, ValueError):
        return None, None


def ncaab_floor_read(ctx, spread_edge=None, total_edge=None,
                     total_centre=None):
    """The read of last resort: a DIRECTION, tiered so it cannot be bet.

    == 2026-12-17 · WHY A THRESHOLD DOES NOT BELONG ON THE READ PATH ====
    ANDY, twice: "jerry read should have a take regardless then we promote
    our bets ones via features like POTD, ladder, Sweat card, the sharp",
    and then "I can't stress enough ... something has to give every day".

    Measured on 333 context rows (12-08..12-17): compute_primary_play
    returned None on 50 of them, 15.0%. **The inputs were never missing.**
    All 50 carried both a spread and a total:

        |spread edge| < 2.0, and |total edge| < 3.0      37
        spread edge >= 2.0 but the FAVOURITE side        13
        either input absent                               0

    So the silence was made entirely by the thresholds. A threshold on the
    READ path conflates "no confident view" with "no view": the engine
    always holds a direction, because a projection against a posted number
    IS one. The gating belongs on the BET path, where it already lives and
    is already measured -- COVERAGE plus `_unactionable` keeps a pick out
    of the records, off the cards and out of market_edge_map.

    WHAT IT WILL NOT DO. It will not manufacture the one side that is
    measured to lose. The favourite spread stays refused (44.8% on n=422,
    ~3 SE under breakeven), and when the spread points there the read falls
    to the total, whose sign exists on every one of these games. And the
    total it falls to is the CENTRED one -- falling to the raw edge would
    have produced UNDER on 27 of these 50 against OVER on 9, which is the
    -4.60 offset wearing a read's clothes.

    THE REASON STRINGS STATE A FACT, NOT AN INEQUALITY. They used to read
    "|total edge| 3.60 < 3.0" -- false, because this function has a SECOND
    caller: ncaab_resolve_primary_play invokes it on a lens HOLDOUT, where
    the edge can sit above the rule's own bar and still not be published.
    A reason that asserts a comparison it never made is the kind of text
    that gets quoted back as evidence.

    This is a READ, not an edge. Nothing here is claimed to be profitable;
    at these magnitudes (median |spread| 1.35, |total| 1.60) it is not even
    measured. It exists so the app shows what the engine thinks, which is
    the thing that was missing.
    """
    close_spread = ctx.get('close_spread')
    if close_spread is None:
        close_spread = ctx.get('open_spread')
    close_total = ctx.get('close_total') or ctx.get('open_total')
    home_team = ctx.get('home_team') or 'Home'
    away_team = ctx.get('away_team') or 'Away'

    def _mark(pp, why):
        pp['tier'] = NCAAB_SPREAD_TIER_CAP          # COVERAGE
        pp['_floor_read'] = True
        # The established "visible but never bettable" marker, not a new
        # word -- consistency_watchdog, market_edge_map and the card
        # builders all already honour it, and inventing a tier is how a
        # display label became a gating one once before
        # ([[feedback_a_display_label_became_a_gating_tier]]).
        pp['_unactionable'] = f'floor read: {why}'
        try:
            from sweat_dates import et_today as _et
            pp['_unactionable_at'] = _et()
        except Exception:                                      # noqa: BLE001
            pass
        pp['signal_floor'] = 0
        return pp

    # 1. the spread, DOG side only -- any magnitude
    if spread_edge is not None and close_spread is not None:
        try:
            _cs = float(close_spread)
        except (TypeError, ValueError):
            _cs = None
        if _cs is not None:
            side = 'HOME' if spread_edge > 0 else 'AWAY'
            home_is_fav = _cs < 0
            backing_fav = ((side == 'HOME' and home_is_fav)
                           or (side == 'AWAY' and not home_is_fav))
            if not backing_fav:
                team = home_team if side == 'HOME' else away_team
                line = _cs if side == 'HOME' else -_cs
                return _mark({
                    'type': 'spread',
                    'side': side,
                    'line': round(line, 1),
                    'label': f'{team} {line:+g}',
                    'sub': (f'Thin read — model {abs(spread_edge):.1f} off '
                            f'the number, below what the spread rule '
                            f'publishes. Dog side; not a bet.'),
                }, f'spread edge {abs(spread_edge):.2f}, not selected by '
                   f'the spread rule')

    # 2. the total, CENTRED -- the spread either agreed with the market or
    #    pointed at the favourite
    if total_edge is not None and close_total is not None:
        side = 'OVER' if total_edge > 0 else 'UNDER'
        return _mark({
            'type': 'total',
            'side': side,
            'line': close_total,
            'label': f'{side.title()} {close_total}',
            'sub': (f'Thin read — {abs(total_edge):.1f} off the model\'s '
                    + (f'own {float(total_centre):+.1f} baseline'
                       if total_centre is not None else 'projection')
                    + ', below what the total rule publishes. Not a bet.'),
        }, f'total edge {abs(total_edge):.2f}, not selected by the total '
           f'rule')

    # 3. nothing numeric to read. On live data this has never fired, but a
    #    game with no spread AND no total genuinely has no read, and
    #    inventing one would be the fabrication this is meant to avoid.
    return None


def compute_primary_play(ctx, alias_map=None, total_centre=None):
    """Analog of mlb_game_context.compute_primary_play. Spreads/totals/ML
    only (no NCAAB props in v1).

    Priority order:
      1. PRIME ML — confluence ≥+4 AND |spread_edge| ≥ 2.0 (matches MLB trap zone audit)
      2. STRONG OVER/UNDER — model total vs market diff ≥ 5 points
      3. STRONG ML — confluence ≥+2 AND |spread_edge| ≥ 1.5
      4. LIGHT total lean — diff ≥ 3 points
    """
    conf = ctx.get("signal_confluence_net") or 0
    proj_spread = ctx.get("projected_spread")
    close_spread = ctx.get("close_spread") or ctx.get("open_spread")
    home_team = ctx.get("home_team") or "Home"
    away_team = ctx.get("away_team") or "Away"

    spread_edge = None
    if proj_spread is not None and close_spread is not None:
        # MLB convention: spread_edge = proj_spread + close_spread (opposite signs cancel/stack)
        spread_edge = round(float(proj_spread) + float(close_spread), 2)
    abs_edge = abs(spread_edge) if spread_edge is not None else 0.0
    fav = home_team if (proj_spread is not None and float(proj_spread) > 0) else away_team
    # == 2026-10-30 . NCAAB PICKS HAD NO `side`, SO THEY COULD NOT BE BET ==
    # ANDY: "The Steam Room needs to find a way to play nba, ncaab when
    # online and all other sports when live. THIS IS A MUST."
    #
    # The Sharp dropped 100% of NCAAB picks as "ML pick with no book
    # moneyline". Half of that was prices never reaching this table (fixed
    # in ncaab_odds_pull.patch_context). The other half is here: every dict
    # this function returns carries type/tier/label/sub and NO `side`, so
    # generate_sharp_card line ~1583 computes
    #     side_ml = home_ml if side == 'HOME' else away_ml if ... else None
    # which is None for every NCAAB row, and the no-price gate then refuses
    # a pick whose price was sitting right there on the row.
    #
    # `label` alone cannot stand in for it: parsing "Gonzaga ML lean" back
    # into a side is exactly feedback_parse_a_pick_by_shape_not_vocabulary.
    # The side is known HERE -- it is whether `fav` is the home team -- so
    # it is recorded here. Every other sport stores it and NCAAB is the
    # only one that did not.
    ml_side = 'HOME' if fav == home_team else 'AWAY'

    proj_total = ctx.get("projected_total")
    close_total = ctx.get("close_total") or ctx.get("open_total")
    total_edge = None
    total_edge_raw = None
    if proj_total is not None and close_total is not None:
        total_edge_raw = round(float(proj_total) - float(close_total), 2)
        # See NCAAB_TOTAL_CENTRE_DAYS. `total_centre` is the trailing
        # median of this same quantity over PRIOR games; subtracting it
        # turns "the model is 4.6 under the market, as always" into "this
        # game is N points off where the model usually sits". None means
        # too few prior games, and then the raw edge is used unchanged.
        total_edge = (round(total_edge_raw - float(total_centre), 2)
                      if total_centre is not None else total_edge_raw)

    # ── 2026-11-18 · AN OUT-OF-BAND MONEYLINE IS NOT SELECTED ──────────
    # See NCAAB_ML_JUICE_MAX. Column names are tried in the order the
    # context tables actually use them; NCAAB carries both spellings, and
    # `_ml_odds_too_juiced` reads a third (`*_ml_odds`), so all three are
    # accepted here rather than assuming one
    # (feedback_a_zero_fill_column_can_have_a_populated_twin).
    _ml_price = None
    _cands = (("close_home_ml", "home_ml_odds", "home_ml_close")
              if ml_side == "HOME" else
              ("close_away_ml", "away_ml_odds", "away_ml_close"))
    for _c in _cands:
        _v = ctx.get(_c)
        if _v is None:
            continue
        try:
            _ml_price = float(_v)
        except (TypeError, ValueError):
            _ml_price = None
        if _ml_price is not None:
            break
    ml_blocked = _ml_price is not None and _ml_price < NCAAB_ML_JUICE_MAX
    #: A DOG moneyline is refused here too, for parity with the resolver's
    #: ML_DOG_MIN. A/B-verified to change 0 of 1,905 outputs -- see the
    #: constant: it does NOT explain the 9 dog MLs that shipped on
    #: game_read after 2026-12-07.
    #: STRICTLY greater, matching ncaab_resolve_primary_play line 666
    #: exactly. At -100 the two writers must agree, and the resolver treats
    #: even money as passable ("a price ABOVE this ... is an underdog").
    ml_dog_blocked = (not ml_blocked and _ml_price is not None
                      and _ml_price > NCAAB_ML_DOG_MIN)
    if ml_blocked:
        print(f"    ml suppressed: {ml_side} at {_ml_price:g} is past the "
              f"{NCAAB_ML_JUICE_MAX:g} juice cap (breakeven "
              f"{100.0 * abs(_ml_price) / (abs(_ml_price) + 100.0):.1f}%) "
              f"— falling through to totals")
        _withdraw(ctx, f"ml past the {NCAAB_ML_JUICE_MAX:g} juice cap "
                       f"at {_ml_price:g}")
    elif ml_dog_blocked:
        ml_blocked = True
        print(f"    ml suppressed: {ml_side} at {_ml_price:+g} is a DOG "
              f"moneyline (bar {NCAAB_ML_DOG_MIN:g}); that cell is 13-49 "
              f"for -54.97% ROI — falling through to totals")
        _withdraw(ctx, f"dog ml at {_ml_price:+g}, past the "
                       f"{NCAAB_ML_DOG_MIN:g} dog bar")
    # A FAVOURITE with NO price past the spread threshold: the missing price
    # is the sentinel, not a feed gap. See the constant's note.
    elif _ml_price is None and close_spread is not None:
        try:
            _spr = float(close_spread)
        except (TypeError, ValueError):
            _spr = None
        if _spr is not None:
            _home_is_fav = _spr < 0
            _picking_fav = ((ml_side == "HOME" and _home_is_fav)
                            or (ml_side == "AWAY" and not _home_is_fav))
            if _picking_fav and abs(_spr) > _UNKNOWN_PRICE_FAV_SPREAD:
                ml_blocked = True
                print(f"    ml suppressed: {ml_side} favourite laying "
                      f"{abs(_spr):g} has NO posted moneyline — treated as "
                      f"past the juice cap, not as a feed gap "
                      f"— falling through to totals")
                _withdraw(ctx, f"ml on a favourite laying {abs(_spr):g} "
                               f"with no posted moneyline")

    # ══ 0. THE SPREAD — the read the engine actually computes ═════════
    # Andy, 2026-11-30: "add the spread pick type too".
    #
    # Until now compute_primary_play could return only "ml" or "total".
    # Conviction is driven by the SPREAD edge, so the engine computed a
    # spread read, scored off it, and then had to express it as something
    # else: on Rider @ Connecticut a 10.3-point spread edge scored PRIME 91
    # and came out as "Under 139.5", a 3.6-point total edge. A model that
    # cannot say the thing it believes is not a model anyone can grade.
    #
    # ══ WHAT THE SPREAD READ IS ACTUALLY WORTH ════════════════════════
    # Backtested with the possession model on every graded game that
    # carries efficiency and a close (n=1,113). Breakeven is 52.38%:
    #
    #   ALL spread picks          n=1113   49.3%   ROI  -5.84%
    #   we back the FAVOURITE     n= 422   44.8%   ROI -14.50%   <-- ~3 SE
    #   we back the DOG           n= 691   52.1%   ROI  -0.54%
    #   dog AND edge >= 2         n= 388   52.6%   ROI  +0.37%
    #
    # And on a held-out slice the model never saw (n=335) the edge BANDS
    # do not line up with the train bands at all -- train's best cell
    # (3-5 pts, +3.95%) is holdout's worst (-12.19%), and holdout's best
    # (2-3 pts, +9.83%) is train's -3.82%. Edge SIZE is noise here
    # ([[feedback_measure_the_inputs_before_reweighting]]), so it is not
    # used to tier the pick, only to decide there is one.
    #
    # So two things follow, and neither is optional:
    #   * The favourite side is REFUSED. 44.8% on n=422 is about three
    #     standard errors below breakeven -- the clearest losing cell in
    #     this sport we have measured.
    #   * What is left (the dog side) is a COIN FLIP, not an edge. It is
    #     capped at COVERAGE exactly like ml and total: computed, stored,
    #     visible, graded -- and NOT bettable until a shadow record earns
    #     it. Adding the type makes the read expressible and measurable;
    #     it does not assert the read is profitable, because it is not.
    #
    # Placed FIRST because the spread is the primary read. An ml or total
    # fallback below is a weaker expression of the same view.
    # The rule itself now lives in ncaab_spread_candidate() above, so the
    # 4-lens resolver can apply the SAME one instead of having none.
    _sp_play, _sp_refusal = ncaab_spread_candidate(ctx, spread_edge)
    if _sp_refusal:
        # Backing the favourite: the measured losing cell. Refuse and say
        # so, so the publish lock can tell this from a feed gap.
        _withdraw(ctx, _sp_refusal)
        print(f"    spread suppressed: {_sp_refusal}")
    elif _sp_play:
        return _sp_play

    # 1. PRIME ML — confluence + meaningful spread edge above trap zone
    if conf >= 4 and abs_edge >= 2.0 and not ml_blocked:
        return {
            "type": "ml",
            "tier": NCAAB_ML_TIER_CAP,
            "side": ml_side,
            "label": f"{fav} ML",
            "sub": f"PRIME confluence ({conf} signals, {abs_edge:.1f} edge)",
            "signal_floor": 85,
            "_ml_cap": {"from": "PRIME", "to": NCAAB_ML_TIER_CAP,
                        "why": "NCAAB favourite ML is negative or flat in "
                               "every price band, n=4,981; and our own "
                               "selection is unmeasurable (projected_spread "
                               "0 of 11,529 result rows)"},
        }

    # 2. TOTAL — COVERAGE ONLY. See NCAAB_TOTAL_TIER_CAP.
    # ══ 2026-10-30 · THIS RULE MANUFACTURED FIVE IDENTICAL PICKS ═══════
    # Forced the chain early, two days before the 11-01 season gate opens,
    # and this rule produced 6 PRIME/STRONG plays of which 5 were UNDERS
    # projecting 6.7-9.2 points below market. The rule fires on
    # abs(total_edge) >= 5.0 and the model sits systematically ~7-9 points
    # LOW, so it does not find five edges -- it restates one calibration
    # bias five times.
    #
    # The projection behind it has never been graded: projected_total is 0%
    # populated across all 11,439 rows of ncaab_game_results, as is every
    # KenPom field. And the market CAN be measured, on the 5,027 games of
    # 2024-25 carrying a close spread, a close total and a final score:
    #
    #   UNDER hits 49.38%  (-3.00pp)     OVER hits 50.62%  (-1.76pp)
    #   totals posted 155-165: UNDER 45.49% on n=576, CI[41.5,49.6]
    #
    # That band is the only cell in the whole study whose confidence
    # interval clears breakeven on either side, and it clears it on the
    # LOSING side -- an upper bound of 49.6% against a 52.38% breakeven.
    # Tonight's five UNDERs posted at 154.75, 155.25, 155.7 and 160.5, i.e.
    # concentrated in the worst measured total band in the sport.
    #
    # Capped rather than deleted: the pick is still computed, still stored
    # and still visible on the game card, so the shadow record accumulates
    # and this lifts on evidence instead of a hunch -- the same discipline
    # the football totals bar uses. TOP_PICK_BARRED also now holds
    # NCAAB:total, but that gate only governs ensemble_scorer and this
    # builder has its OWN compute_primary_play, so the cap has to live here
    # too (feedback_fix_every_writer_to_the_table).
    if total_edge is not None and abs(total_edge) >= 5.0:
        side = "Over" if total_edge > 0 else "Under"
        return {
            "type": "total",
            "tier": NCAAB_TOTAL_TIER_CAP,
            "side": side.upper(),
            "line": close_total,
            "label": f"{side} {close_total}",
            "sub": (f"Model projects {ctx.get('projected_total'):.1f} vs market "
                    f"{close_total} ({total_edge_raw:+.1f} raw"
                    + (f", {total_edge:+.1f} vs the model's own "
                       f"{float(total_centre):+.1f} baseline"
                       if total_centre is not None else "")
                    + f") — INFO ONLY: NCAAB "
                    f"totals measured {'45.5% in the 155-165 band' if (close_total is not None and 155 <= float(close_total) < 165) else '49.4%'} "
                    f"vs 52.38% breakeven, and this projection has no graded record"),
            "signal_floor": 72,
            "_total_cap": {"from": "STRONG", "to": NCAAB_TOTAL_TIER_CAP,
                           "basis": "ncaab 2024-25 n=5027: UNDER 49.38%, "
                                    "155-165 band 45.49% n=576 CI[41.5,49.6]"},
            "_total_centre": total_centre,
            "_total_edge_raw": total_edge_raw,
        }

    # 3. STRONG ML — moderate confluence + meaningful spread edge
    if conf >= 2 and abs_edge >= 1.5 and not ml_blocked:
        return {
            "type": "ml",
            "tier": NCAAB_ML_TIER_CAP,
            "side": ml_side,
            "label": f"{fav} ML lean",
            "sub": f"STRONG confluence ({conf} signals, {abs_edge:.1f} edge)",
            "signal_floor": 70,
            "_ml_cap": {"from": "STRONG", "to": NCAAB_ML_TIER_CAP,
                        "why": "NCAAB favourite ML is negative or flat in "
                               "every price band, n=4,981; and our own "
                               "selection is unmeasurable (projected_spread "
                               "0 of 11,529 result rows)"},
        }

    # 4. LIGHT total — same cap, same reason as rule 2 above.
    if total_edge is not None and abs(total_edge) >= 3.0:
        side = "Over" if total_edge > 0 else "Under"
        return {
            "type": "total",
            "tier": NCAAB_TOTAL_TIER_CAP,
            "side": side.upper(),
            "line": close_total,
            "label": f"{side} {close_total}",
            "sub": (f"Model {ctx.get('projected_total'):.1f} vs line "
                    f"{close_total} ({total_edge:+.1f}"
                    + (" centred)" if total_centre is not None else " raw)")),
            "signal_floor": 60,
            "_total_centre": total_centre,
            "_total_edge_raw": total_edge_raw,
        }

    # ══ 5. THE FLOOR READ — there is always a take ════════════════════
    # See ncaab_floor_read. Returns None only when the game carries no
    # number at all to read, which on live data is never.
    _floor = ncaab_floor_read(ctx, spread_edge, total_edge, total_centre)
    if _floor:
        return _floor

    return None


# ─── orchestration ──────────────────────────────────────────────────────────

def fetch_stored_orientation(event_ids):
    """game_id -> (home_team, away_team, is_neutral_site) for existing rows.

    B252: the builder must not flip an existing row's home/away, so it has
    to know which way the stored row faces.

    2026-11-29: the third element is the venue flag, read here because
    compute_projections now needs it and this is already the one batched read
    of the stored rows. enrich_ncaab_venue.py owns WRITING that column; this
    only reads whatever it last resolved, so a row whose venue is already
    known is projected correctly on the very first rebuild instead of waiting
    for the enrichment step 66 lines later in the workflow.

    Batched `in.()` rather than one
    request per game, and a batch that errors is SKIPPED rather than
    treated as "no stored row" — reading a failure as absence would re-
    enable the very flip this prevents
    ([[feedback_a_null_never_reaches_a_gate]]).
    """
    out = {}
    ids = [str(i) for i in event_ids if i]
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        quoted = ','.join(f'"{c}"' for c in chunk)
        try:
            r = requests.get(
                f'{SUPABASE_URL}/rest/v1/ncaab_game_context',
                headers=READ_HEADERS, timeout=30,
                params={'select': 'game_id,home_team,away_team,'
                                  'is_neutral_site',
                        'game_id': f'in.({quoted})'})
        except Exception as e:                                 # noqa: BLE001
            print(f'  ⚠ stored-orientation batch {i // 100} raised '
                  f'{type(e).__name__} — those rows keep their stored '
                  f'orientation only if it is re-read next run')
            continue
        if r.status_code != 200:
            print(f'  ⚠ stored-orientation batch {i // 100} HTTP '
                  f'{r.status_code} — skipped, NOT read as "no row"')
            continue
        for row in (r.json() or []):
            out[str(row.get('game_id'))] = (row.get('home_team'),
                                            row.get('away_team'),
                                            row.get('is_neutral_site'))
    return out


def build_context_row(event, team_stats, alias_map, stored_orientation=None):
    """Build a single ncaab_game_context row from an Odds API event.

    `stored_orientation` maps game_id -> (home_team, away_team,
    is_neutral_site) as already stored. When the stored row is oriented the
    other way round, the raw team names are swapped before anything is
    computed, so this row never flips an existing row's home/away. See the
    B252 block below. The venue flag is read for compute_projections' home-
    court term and is orientation-independent.
    """
    away_raw = event.get("away_team")
    home_raw = event.get("home_team")
    if not away_raw or not home_raw:
        return None

    # ══ 2026-11-02 · game_date WAS THE RUN DATE, NOT THE GAME DATE ════════
    # This row used `"game_date": today_et()`. The Odds API /odds endpoint
    # returns every UPCOMING event, not today's slate, so every game it
    # knows about was filed under the day the job happened to run.
    #
    # MEASURED, the whole table (_ncaab_datebug.py):
    #   138 rows, ALL stamped game_date = 2026-11-01
    #   136 of 138 disagree with their own game_time_et
    #   real tip dates span 2026-11-01 .. 2027-03-06
    #   e.g. Duke @ Florida tips 2026-12-01 and was filed as 11-01
    #
    # Three things broke downstream, and I had mis-diagnosed all three:
    #
    #  * The line fill could not join. line_history NCAAB holds 78 distinct
    #    games over 11-01/11-02; joining on (ET date, resolved teams) matched
    #    1. Not a name problem — the alias resolver returns 0 unresolved on
    #    both sides. The DATES simply never lined up. On 11-02 I wrote that
    #    bridging the keys "needs a team-name alias layer" and that building
    #    one by guess was the risk. ncaab_team_aliases already IS that layer
    #    (365 rows, 361 with odds_api_name AND espn_id) and it resolves
    #    98.8% of ctx names / 100% of line_history names as-is.
    #
    #  * "close_spread NULL on 46% of rows" was not a scrape failure. Most of
    #    those rows are games weeks or months away that have no close yet.
    #    I reported it as a gap in the data; it was a gap in the DATE.
    #
    #  * Anything asking for "today's NCAAB slate" by game_date got 119 games
    #    plus a scattering out to March 2027.
    #
    # Same family as project_align_status_daily_default_1029 (a daily default
    # on a weekly sport) and the three cases in sweat_dates' own docstring.
    # The fix is the one that already exists: et_date_of, which is now
    # zoneinfo-backed because two NCAAB games tip at 04:59 UTC and the -4
    # constant put them on the wrong day.
    #
    # No date -> no row. A wrong date is worse than a missing one, because a
    # missing one announces itself and this one did not for months.
    game_date = et_date_of(event.get("commence_time"))
    if not game_date:
        print(f'  ⚠ skipped {away_raw} @ {home_raw}: commence_time '
              f'{event.get("commence_time")!r} is unparseable, so there is no '
              f'play date. Not guessing one.')
        return None

    away_canonical = canonical_team(away_raw, alias_map)
    home_canonical = canonical_team(home_raw, alias_map)

    # ══ 2026-11-28 · ORIENTATION IS SET ONCE AND NEVER FLIPPED (B252) ════
    # At a neutral site there is no home team: the book designates one by
    # convention and REVISES it between pulls. This row carries ~40
    # side-keyed model columns (home_adj_em, adj_em_gap, projected_spread,
    # …) all aligned to whichever team this event calls home, while the
    # MARKET prices are written separately by ncaab_odds_pull.patch_context.
    # So a run that re-upserts the names in the book's NEW orientation,
    # leaving prices written under the OLD one, leaves the row disagreeing
    # with itself — and in ncaab_pipeline.yml the odds pull runs at step 334
    # and this builder at 349, so that happens inside a single run.
    #
    # MEASURED: 27 of 1,135 matched NCAAB games disagreed with
    # ncaab_game_results on the home team; 27 of 27 were is_neutral_site,
    # against a 19.4% base rate, and 0 of 893 true home games disagreed.
    # 17 had prices from the opposite orientation to their own names.
    #
    # THE SWAP IS DONE HERE, AT THE SOURCE, not on the finished payload.
    # Re-orienting 40 derived columns after the fact is precisely the
    # judgment call that produced this bug; swapping the two raw team names
    # before anything is computed makes every derived column come out
    # aligned by construction ([[feedback_source_gate_pattern]]).
    #
    # Since orientation at a neutral site is arbitrary either way, there is
    # nothing to gain by tracking the book's revisions and a self-
    # contradicting row to lose. Cross-source differences are a JOIN
    # problem, solved by matching on the sorted team pair.
    _stored = (stored_orientation or {}).get(str(event.get('id')))
    if _stored:
        _sh, _sa = str(_stored[0] or ''), str(_stored[1] or '')
        if _sh == str(away_canonical) and _sa == str(home_canonical):
            print(f'  ~ {away_canonical} @ {home_canonical}: stored row is '
                  f'oriented "{_sa} @ {_sh}" — keeping the stored '
                  f'orientation so prices and model columns stay aligned '
                  f'(B252)')
            away_raw, home_raw = home_raw, away_raw
            away_canonical, home_canonical = home_canonical, away_canonical

    away_stats = team_stats.get(away_canonical) or {}
    home_stats = team_stats.get(home_canonical) or {}

    bookmakers = event.get("bookmakers", [])

    # Market lines — average across books
    open_total = _avg_market_line(bookmakers, "totals")
    open_spread_home = _avg_market_line(
        bookmakers, "spreads",
        outcome_filter=lambda o: o.get("name") == home_raw,
    )
    away_ml = _avg_ml(bookmakers, away_raw)
    home_ml = _avg_ml(bookmakers, home_raw)

    # 2026-11-29 · the venue term needs the venue. `is_neutral_site` is a
    # property of the building, so the B252 orientation swap above cannot
    # change it. None means "not resolved yet" -> treated as a home game,
    # which is right 75.5% of the time and corrected by
    # enrich_ncaab_venue.py when it resolves the venue (and that step
    # re-derives projected_spread, so the wrong assumption does not persist).
    # len() guarded: a caller passing the old 2-tuple must not raise here.
    _neutral = bool(_stored[2]) if (_stored and len(_stored) > 2) else False

    proj = compute_projections(home_stats, away_stats, neutral=_neutral)
    conf_net, conf_breakdown = compute_confluence(home_stats, away_stats)

    sweat = compute_sweat_score(
        proj.get("projected_spread"),
        open_spread_home,
        conf_net,
        proj.get("projected_total"),
        open_total,
    )
    tier = sweat_tier(sweat)

    row = {
        "game_id": event.get("id"),
        "game_date": game_date,
        "season": SEASON,
        "home_team": home_canonical,
        "away_team": away_canonical,
        "conference_home": home_stats.get("conference"),
        "conference_away": away_stats.get("conference"),
        "home_adj_em": home_stats.get("adj_em"),
        "away_adj_em": away_stats.get("adj_em"),
        "adj_em_gap": proj.get("adj_em_gap"),
        "home_adj_oe": home_stats.get("adj_oe"),
        "away_adj_oe": away_stats.get("adj_oe"),
        "home_adj_de": home_stats.get("adj_de"),
        "away_adj_de": away_stats.get("adj_de"),
        "pace_avg": proj.get("pace_avg"),
        "home_tempo": home_stats.get("tempo"),
        "away_tempo": away_stats.get("tempo"),
        "home_efg_o": home_stats.get("efg_o"),
        "away_efg_o": away_stats.get("efg_o"),
        "home_efg_d": home_stats.get("efg_d"),
        "away_efg_d": away_stats.get("efg_d"),
        "home_to_o": home_stats.get("to_o"),
        "away_to_o": away_stats.get("to_o"),
        "home_or_o": home_stats.get("or_o"),
        "away_or_o": away_stats.get("or_o"),
        "home_ftr_o": home_stats.get("ftr_o"),
        "away_ftr_o": away_stats.get("ftr_o"),
        "home_record": f"{home_stats.get('wins', '?')}-{home_stats.get('losses', '?')}" if home_stats else None,
        "away_record": f"{away_stats.get('wins', '?')}-{away_stats.get('losses', '?')}" if away_stats else None,
        "open_total": open_total,
        "open_spread": open_spread_home,
        "home_ml_open": home_ml,
        "away_ml_open": away_ml,
        "projected_total": proj.get("projected_total"),
        "projected_spread": proj.get("projected_spread"),
        "model_pred_home_points": proj.get("model_pred_home_points"),
        "model_pred_away_points": proj.get("model_pred_away_points"),
        "signal_confluence_net": conf_net,
        "signal_confluence_breakdown": conf_breakdown,
        "game_time_et": event.get("commence_time"),
        "sweat_score": sweat,
        "sweat_tier": tier,
    }
    # The total-edge centre is per-DATE and cached, so this is one query
    # per slate, not one per game. Passed rather than looked up inside
    # compute_primary_play so that function stays pure and testable.
    row["primary_play"] = compute_primary_play(
        row, alias_map,
        total_centre=ncaab_total_edge_centre(row.get("game_date")))
    # A suppression only counts as a WITHDRAWAL if it actually left us with
    # no pick. When the engine fell through to a total and picked one, the
    # ml suppression did its job and the lock has nothing to release.
    _why = row.pop(_SUPPRESS_KEY, None)
    if _why and not row["primary_play"]:
        row[WITHDRAWN_KEY] = _why
    return row


def _enrich_ncaab_rest_days(rows: list) -> None:
    """Populate home_days_rest / away_days_rest by walking recent
    ncaab_game_results (mirrors NHL / NFL pattern)."""
    from datetime import date, timedelta
    if not rows: return
    dates_in_slate = [r.get('game_date') for r in rows if r.get('game_date')]
    if not dates_in_slate: return
    # Coerce to date objects
    dobjs = []
    for d in dates_in_slate:
        if isinstance(d, str):
            try: dobjs.append(date.fromisoformat(d))
            except ValueError: continue
        elif isinstance(d, date):
            dobjs.append(d)
    if not dobjs: return
    lookback = (min(dobjs) - timedelta(days=14)).isoformat()

    # Bulk pull prior 14 days of results for date lookup
    try:
        r = requests.get(f'{SUPABASE_URL}/rest/v1/ncaab_game_results',
                         headers=READ_HEADERS,
                         params={'game_date': f'gte.{lookback}',
                                 'select': 'game_date,home_team,away_team'}, timeout=15)
        history = r.json() if r.status_code == 200 else []
    except Exception:
        history = []

    team_dates: dict = {}
    for h in history + rows:
        d = h.get('game_date')
        if isinstance(d, str):
            try: d = date.fromisoformat(d)
            except ValueError: continue
        if not d: continue
        for team in (h.get('home_team'), h.get('away_team')):
            if team:
                team_dates.setdefault(team, set()).add(d)

    for row in rows:
        d = row.get('game_date')
        if isinstance(d, str):
            try: d = date.fromisoformat(d)
            except ValueError: continue
        if not d: continue
        for prefix, team in (('home', row.get('home_team')),
                              ('away', row.get('away_team'))):
            if not team: continue
            prior = sorted(x for x in team_dates.get(team, set()) if x < d)
            row[f'{prefix}_days_rest'] = (d - prior[-1]).days if prior else None


def upsert_context(rows):
    if not rows:
        return 0
    n = 0
    # 2026-08-23 Wave 1b multi-sport: snapshot writer set up once
    try:
        from snapshot_writer import write_primary_play_snapshot
        _snap = write_primary_play_snapshot
    except Exception:
        _snap = None
    # ── 2026-09-21 PUBLISH LOCK ──────────────────────────────────────
    # NCAAB had no write lock. MLB and NFL each got one on Andy's
    # directive ("whatever comes out in the morning stays" / "make sure
    # aren't overwritten"); the other four sports were never covered, so
    # any later cron run silently rewrote an already-published pick while
    # the receipt kept the original. Card and receipt then disagree with
    # no record of the change.
    #
    # Placed before the payload is assembled — a lock applied after it
    # mutates `rows` and writes the pre-lock copy anyway.
    #
    # Preserves the published primary_play only; every other column still
    # refreshes. A game with no published pick is untouched.
    try:
        from pick_lock import preserve_published
        _locked = sum(1 for _r in rows
                      if preserve_published('NCAAB', 'ncaab_game_context', _r, SUPABASE_URL, WRITE_HEADERS))
        if _locked:
            print(f'  [LOCK] NCAAB publish lock: preserved {_locked} published pick(s)')
    except Exception as _e:
        print(f'  [WARN] NCAAB publish lock unavailable ({type(_e).__name__}) - writing unlocked')

    from pgrst_strip_retry import post_with_strip_retry
    _warned_once = False
    for row in rows:
        # Strip None values to preserve existing column values on re-runs.
        # WITHDRAWN_KEY is an in-process signal for the publish lock above,
        # not a column — popped here rather than left to the strip-retry,
        # which would cost a 400 round trip and a schema-lag warning that
        # is not true.
        _withdrawn = row.pop(WITHDRAWN_KEY, None)
        row.pop(_SUPPRESS_KEY, None)
        clean = {k: v for k, v in row.items() if v is not None}
        # ══ 2026-11-30 · THE None-STRIP IS A SECOND, SILENT LOCK ════════
        # Releasing the publish lock was not enough. `preserve_published`
        # correctly declined to restore 'Connecticut ML' and left
        # primary_play as None — and this comprehension then dropped the
        # key from the payload, so the upsert never mentioned the column
        # and the OLD value survived in the database. The row still read
        # 'Connecticut ML' after a run whose log said RELEASED.
        #
        # Omitting a key and writing NULL are different statements. The
        # strip exists so a partial rebuild cannot blank columns it did
        # not compute, which is right — but a DELIBERATE withdrawal has to
        # be able to say "there is no pick" out loud, or the guard against
        # accidental blanking becomes a guarantee that a dead pick is
        # immortal ([[feedback_a_dead_value_keyed_on_itself_is_immortal]]).
        #
        # Scoped to an announced withdrawal only: every other None still
        # strips exactly as before.
        if _withdrawn and row.get('primary_play') is None:
            clean['primary_play'] = None
        r, stripped = post_with_strip_retry(
            f"{SUPABASE_URL}/rest/v1/ncaab_game_context?on_conflict=game_id",
            WRITE_HEADERS, [clean], timeout=15)
        if stripped and r.status_code in (200, 201, 204) and not _warned_once:
            print(f"  ⚠ ncaab_game_context: stripped missing cols ({', '.join(stripped[:5])}) — schema lag, apply pending migrations")
            _warned_once = True
        if r.status_code in (200, 201, 204):
            n += 1
            if _snap:
                try: _snap(SUPABASE_URL, WRITE_HEADERS, 'NCAAB', row)
                except Exception: pass
        else:
            print(f"  upsert failed for {row.get('game_id')}: {r.status_code} {r.text[:200]}")
    return n


def run():
    print(f"NCAAB game context — {today_et()}")
    events = fetch_odds_games()
    # The /odds endpoint returns UPCOMING events, not a single slate — which
    # is exactly why game_date must come from commence_time (see
    # build_context_row). Saying "today" here is what made the old behaviour
    # look intentional.
    print(f"  {len(events)} upcoming games from Odds API")
    if not events:
        print("  (offseason or no upcoming games — nothing to write)")
        return
    team_stats = fetch_team_stats()
    print(f"  {len(team_stats)} teams loaded from ncaab_team_stats")
    alias_map = fetch_alias_map()
    print(f"  {len(alias_map)} aliases loaded")

    # B252: read how the existing rows face BEFORE building, so this run
    # cannot flip one. See build_context_row.
    stored_orientation = fetch_stored_orientation(
        [e.get('id') for e in events])
    print(f"  {len(stored_orientation)} existing rows' orientation read "
          f"(B252: this run will not flip any of them)")

    rows = []
    for event in events:
        row = build_context_row(event, team_stats, alias_map,
                                stored_orientation)
        if row:
            rows.append(row)

    # 2026-08-22 (silent-bug audit #15b): enrich home_days_rest / away_days_rest
    # so the ncaab_home_rest_edge signal (reads ctx.home_days_rest) can fire.
    try:
        _enrich_ncaab_rest_days(rows)
    except Exception as _e:
        print(f'  ⚠ NCAAB rest-days enrichment failed (non-fatal): {_e}')

    n = upsert_context(rows)
    print(f"  ✓ upserted {n}/{len(rows)} rows")
    # ══ 2026-10-30 · THIS LOG ANNOUNCED PLAYS THAT CANNOT PUBLISH ══════
    # It selected on `sweat_tier` and printed "Top plays (6 PRIME/STRONG)"
    # while all six stored primary_play.tier = COVERAGE and could not reach
    # a single curated surface. The two are different measurements sharing a
    # vocabulary: sweat_tier is how far our PROJECTION sits from the close,
    # primary_play.tier is the engine's confidence in the actual play after
    # the gates. generate_sweat_card carries the same warning for the same
    # reason. A log that calls a COVERAGE row a STRONG play is how someone
    # concludes a sport is live when it is not.
    _bettable = [r for r in rows
                 if str((r.get("primary_play") or {}).get("tier") or '').upper()
                 in ("PRIME", "STRONG")]
    _shadow = [r for r in rows if r.get("sweat_tier") in ("PRIME", "STRONG")]
    print(f"\n  BETTABLE (primary_play PRIME/STRONG): {len(_bettable)}")
    for r in sorted(_bettable, key=lambda x: -(x.get("sweat_score") or 0))[:5]:
        pp = r.get("primary_play") or {}
        print(f"    {r['away_team']} @ {r['home_team']} | "
              f"{pp.get('tier')} | {pp.get('label', '-')}")
    if _shadow:
        print(f"  shadow only (high sweat_tier, pick NOT bettable): "
              f"{len(_shadow)}")
        for r in sorted(_shadow, key=lambda x: -(x.get("sweat_score") or 0))[:5]:
            pp = r.get("primary_play") or {}
            print(f"    {r['away_team']} @ {r['home_team']} | "
                  f"sweat {r['sweat_tier']} {r['sweat_score']} -> pick "
                  f"{pp.get('tier') or 'none'} | {pp.get('label', '-')}")


def _juice_gate_self_test() -> int:
    """Pin the 2026-11-18 moneyline juice gate. No DB, no network.

    There is no pytest in this environment, so a gate with no self-test is a
    gate that regresses silently (feedback_no_unit_test_ran_in_ci). Run with
    `python ncaab_game_context.py --self-test`.
    """
    import io as _io
    import contextlib as _ctx

    def ctx(ml_home=None, ml_away=None, spread=-16.5, proj=22.3, conf=5,
            total=150.0, proj_total=150.0):
        return {
            "signal_confluence_net": conf, "projected_spread": proj,
            "close_spread": spread, "home_team": "Home", "away_team": "Away",
            "close_home_ml": ml_home, "close_away_ml": ml_away,
            "close_total": total, "projected_total": proj_total,
        }

    # (name, ctx, expect primary_play type is 'ml'?)
    cases = [
        # Andy's row: KU -2100 ML on a 16.5 spread, model by 22.3.
        ("juiced home fav -2100 is NOT ml", ctx(ml_home=-2100), False),
        ("in-band home fav -250 IS ml", ctx(ml_home=-250), True),
        ("boundary: exactly -300 IS ml", ctx(ml_home=-300), True),
        ("just past: -301 is NOT ml", ctx(ml_home=-301), False),
        # Unknown price. A favourite past _UNKNOWN_PRICE_FAV_SPREAD has no
        # posted ML because no book writes it; a shorter favourite may simply
        # not have been fetched yet.
        #
        # == 2026-12-11 . THIS CASE HARDCODED A THRESHOLD THAT WAS REMEASURED
        # It read "past 20 points" and asserted that a favourite laying 13.5
        # IS an ml -- true only while the threshold was 20.0. d9a9cd3f
        # lowered it to 7.0 on n=2,780 games (100% of favourites past 7.5
        # carry an ML priced past -300, so a NULL there is a sentinel) and
        # did NOT move this case. 13.5 became a correctly-blocked favourite,
        # the case failed, and because this self-test runs as the first
        # command of the "Build NCAAB game context" step it took the whole
        # slate down with it: 53 later steps skipped on every run from
        # 12-08T18:06Z, so NCAAB got no reads, no MC, no panel and no
        # resolver for three days. The gate was right; the test was stale.
        #
        # Stated against the constant now, with a pair that straddles it, so
        # the next re-measurement moves the cases with the rule instead of
        # failing the build. Edge is held at 4.5 on both so the ml branch
        # claims them rather than the >= 2.0 dog-side spread rule.
        ("unknown price, fav laying 35.5, NOT ml",
         ctx(ml_home=None, spread=-35.5, proj=30.0), False),
        ("unknown price, short fav inside the gate, IS ml",
         ctx(ml_home=None, spread=-(_UNKNOWN_PRICE_FAV_SPREAD - 3.5),
             proj=_UNKNOWN_PRICE_FAV_SPREAD + 1.0), True),
        ("unknown price, fav just past the gate, NOT ml",
         ctx(ml_home=None, spread=-(_UNKNOWN_PRICE_FAV_SPREAD + 0.5),
             proj=_UNKNOWN_PRICE_FAV_SPREAD + 5.0), False),
        # A DOG with no price is a feed gap, not a sentinel: still allowed.
        # Built carefully: close_spread -25.5 means HOME lays 25.5, and a
        # NEGATIVE projected_spread makes the model prefer AWAY, so the pick
        # is the 25.5-point DOG. My first draft of this case used
        # close_spread +25.5, which makes AWAY the favourite -- the gate
        # blocked it and was right to. The case was wrong, not the gate.
        # 2026-11-30: the spread pick type now runs BEFORE ml and claims
        # any dog-side read with an edge >= 2.0, so the original form of
        # this case (spread -25.5, proj -30.0) correctly returns `spread`.
        #
        # It cannot simply be re-tuned to a smaller edge on the same line,
        # and the arithmetic is worth writing down: edge = proj + close.
        # With close = -25.5, a SMALL edge needs proj ~ +23.8 -- a positive
        # projection, which makes our ml side the HOME FAVOURITE, which the
        # unknown-price rule then blocks (correctly). Keeping proj negative
        # to stay on the dog forces |edge| > 25.5, which the spread branch
        # claims. So on a big line there is no reachable dog-side ml.
        #
        # The case's real intent -- an unknown price on the DOG side is a
        # feed gap, not a sentinel -- survives on a SHORT line, where both
        # can be true at once: home laying 1.0, model on the away dog by
        # half a point, edge 1.5 (>= the STRONG ml bar, < the 2.0 spread
        # bar), and 1.0 is nowhere near the 20-point unknown-price rule.
        ("unknown price, DOG side, IS ml",
         ctx(ml_home=None, spread=-1.0, proj=-0.5, conf=2), True),
        ("dog read with a 2.0+ edge is a SPREAD, not an ml",
         ctx(ml_home=None, spread=-25.5, proj=-30.0), False),
    ]
    failures = 0
    for name, c, want_ml in cases:
        buf = _io.StringIO()
        with _ctx.redirect_stdout(buf):
            pp = compute_primary_play(c)
        got_ml = bool(pp) and pp.get("type") == "ml"
        ok = got_ml == want_ml
        if not ok:
            failures += 1
        print(f'  {"ok  " if ok else "FAIL"} {name} '
              f'(got {pp.get("type") if pp else "no play"})')
    print(f'\n{"PASS" if not failures else "FAIL"}: '
          f'{len(cases) - failures}/{len(cases)} juice-gate cases')
    return 1 if failures else 0


def _venue_term_self_test() -> int:
    """Pin the home-court term that compute_projections went a season without.

    A constant with no test is a constant that can be edited back to zero by
    anyone who finds it suspicious, and the evidence for it lives in a
    comment ([[feedback_comment_asserting_a_measurement]]). So: assert the
    term exists, that it is zero at a neutral site, and that its magnitude
    stays inside the band spanned by the four independent estimates. A future
    re-tune outside that band fails loudly instead of landing silently.
    """
    failures, checks = 0, []
    H = {'adj_em': 10.0, 'adj_oe': 110.0, 'adj_de': 100.0, 'tempo': 70.0}
    A = {'adj_em': 0.0, 'adj_oe': 105.0, 'adj_de': 105.0, 'tempo': 68.0}

    home = compute_projections(H, A, neutral=False)
    neut = compute_projections(H, A, neutral=True)
    ps_h, ps_n = home['projected_spread'], neut['projected_spread']

    checks.append((abs((ps_h - ps_n) - NCAAB_HFA_POINTS_KP) < 0.005 + 1e-9,
                   f'home court adds exactly NCAAB_HFA_POINTS_KP '
                   f'({NCAAB_HFA_POINTS_KP})',
                   f'home {ps_h} - neutral {ps_n} = {ps_h - ps_n}'))
    # projected_spread is round(…, 2), so the tolerance is half a cent, not
    # 1e-6 — and the comparison is against the ROUNDED expectation so this
    # cannot pass on a value that merely looks close.
    # 2026-11-30: the slope is now THIS GAME's possessions, not a constant.
    # adj_em is a per-100-possession margin, so the conversion to points is
    # pace/100 (holdout MAE 9.49 vs the fixed slope's 9.71, n=346).
    _pace = 70.0 * 68.0 / NCAAB_LEAGUE_AVG_TEMPO
    checks.append((ps_n == round(10.0 * _pace / 100.0, 2),
                   'neutral site is adj_em_gap scaled by THIS '
                   'game possessions, with no venue term',
                   f'got {ps_n}, expected {round(10.0 * _pace / 100.0, 2)}'))
    # Two below-average-tempo teams must produce a game slower than their
    # own average: that is the possession model, and an average cannot
    # express it. This is what the flat `-2.5` was standing in for.
    checks.append((home['pace_avg'] is not None
                   and home['pace_avg'] < (70.0 + 68.0) / 2.0,
                   'pace is a possession model, not an average',
                   f"pace {home['pace_avg']} vs mean {(70.0 + 68.0) / 2.0}"))
    checks.append((abs((home['model_pred_home_points']
                        + home['model_pred_away_points'])
                       - home['projected_total']) <= 0.2
                   and abs((home['model_pred_home_points']
                            - home['model_pred_away_points']) - ps_h) <= 0.2,
                   'ONE projection: per-team points reconcile to the stored '
                   'spread and total',
                   f"{home['model_pred_home_points']}/"
                   f"{home['model_pred_away_points']} vs "
                   f"{ps_h}/{home['projected_total']}"))
    # The band of independent estimates: 2.21 (vs actual margins) at the low
    # end, 3.63 (ncaab_conviction's joint fit) at the high end.
    # The possession-scaled form needs a LARGER venue term: the fixed slope
    # was absorbing part of the home edge, so once the slope becomes pace
    # the term has to carry it alone. Fitted 4.553 on train, holdout bias
    # +0.83. Band widened to span the fixed-slope estimates and this one.
    checks.append((2.2 <= NCAAB_HFA_POINTS_KP <= 5.0,
                   'NCAAB_HFA_POINTS_KP is inside the measured band '
                   '[2.2, 5.0]',
                   f'{NCAAB_HFA_POINTS_KP} is outside the evidence'))
    checks.append((NCAAB_TOTAL_DEBIAS > 0,
                   'the total de-bias RAISES the projection (it corrected a '
                   '-4.76 shortfall)',
                   f'{NCAAB_TOTAL_DEBIAS}'))
    checks.append((home['projection_hfa_applied'] == NCAAB_HFA_POINTS_KP
                   and neut['projection_hfa_applied'] == 0.0,
                   'projection_hfa_applied reports the venue assumption',
                   f"home={home['projection_hfa_applied']} "
                   f"neutral={neut['projection_hfa_applied']}"))
    # A home team with NO efficiency edge must still be projected to win, or
    # the term is not reaching the sign of the projection.
    even = compute_projections({'adj_em': 5.0}, {'adj_em': 5.0}, neutral=False)
    even_n = compute_projections({'adj_em': 5.0}, {'adj_em': 5.0}, neutral=True)
    checks.append((even['projected_spread'] > 0
                   and abs(even_n['projected_spread']) < 1e-6,
                   'two equal teams: home favoured on home floor, pick-em '
                   'at a neutral site',
                   f"home {even['projected_spread']} "
                   f"neutral {even_n['projected_spread']}"))
    # The slope must be the jointly-fitted one, not the venue-free 0.97 --
    # that pairing over-projects every favourite.
    checks.append((abs(ADJ_EM_SLOPE - 0.8715) < 1e-9,
                   'ADJ_EM_SLOPE is the jointly-fitted 0.8715',
                   f'got {ADJ_EM_SLOPE}'))

    for ok, name, detail in checks:
        if not ok:
            failures += 1
        print(f'  {"ok  " if ok else "FAIL"} {name}'
              f'{"" if ok else "  <- " + detail}')
    print(f'\n{"PASS" if not failures else "FAIL"}: '
          f'{len(checks) - failures}/{len(checks)} venue-term cases')
    return 1 if failures else 0


def _client_parity_self_test() -> int:
    """The client re-implements this module's spread math. Pin the two together.

    == 2026-11-19 . ONE CONSTANT, TWO WRITERS, THIRTEEN DAYS APART ==========
    ADJ_EM_TO_MARGIN replaced a /3.0 divisor here on 11-06 on measured
    grounds. `app/index.tsx` carried the SAME divisor in its own NCAAB branch
    and nobody changed it, so the client kept projecting a third of the real
    margin until 11-19 (feedback_fix_every_writer_to_the_table).

    The client also computed its spread edge as a DIFFERENCE where every
    other writer in the repo sums: `projected_spread` is a home MARGIN
    (positive = home favored) and `close_spread` is a home HANDICAP
    (negative = home favored), so agreement sums to zero. Measured on 454
    post-fix NCAAB games, subtracting read mean |edge| 26.22 pts where the
    real disagreement is 2.91, which pinned the client's spreadMismatchScore
    at its 85 ceiling on 83% of the slate -- 100% of every game with a spread
    of 6 or more (feedback_a_pair_needs_same_measure_and_scale,
    feedback_edge_formula_sign_audit).

    A comment asking two files to stay in step is not a guard
    (feedback_comment_asserting_a_measurement), so this reads the client.
    """
    import os
    import re
    here = os.path.dirname(os.path.abspath(__file__))
    client = os.path.join(os.path.dirname(here), "app", "index.tsx")
    if not os.path.exists(client):
        print(f"  skip  client not present at {client}")
        print("\nPASS: 0/0 client-parity cases (client absent)")
        return 0
    with open(client, "r", encoding="utf-8", errors="replace") as fh:
        src = fh.read()
    failures, checks = 0, []

    m = re.search(r"NCAAB_ADJ_EM_TO_MARGIN\s*=\s*([0-9.]+)", src)
    if m is None:
        checks.append((False, "client declares NCAAB_ADJ_EM_TO_MARGIN", "absent"))
    else:
        got = float(m.group(1))
        checks.append((abs(got - ADJ_EM_TO_MARGIN) < 1e-9,
                       f"client constant {got} == pipeline {ADJ_EM_TO_MARGIN}",
                       f"client={got} pipeline={ADJ_EM_TO_MARGIN}"))

    # ── 2026-11-29 · PIN THE VENUE TERM IN BOTH WRITERS ──────────────────
    # The /3 divisor survived here for thirteen days after the pipeline
    # dropped it, and the only reason it was ever caught is that this test
    # reads the client. A venue term added to one writer and not the other
    # is the same bug with a different constant, so both numbers are pinned
    # the moment they exist.
    for name, want in (("NCAAB_ADJ_EM_SLOPE", ADJ_EM_SLOPE),
                       ("NCAAB_HFA_POINTS", NCAAB_HFA_POINTS)):
        mm = re.search(name + r"\s*=\s*([0-9.]+)", src)
        if mm is None:
            checks.append((False, f"client declares {name}", "absent"))
        else:
            g = float(mm.group(1))
            checks.append((abs(g - want) < 1e-9,
                           f"client {name} {g} == pipeline {want}",
                           f"client={g} pipeline={want}"))

    # The client's adjEM fallback must actually ADD the term, not merely
    # declare the constant. A declared-and-unused constant is exactly the
    # state this file was already in: it PRINTS "HCA: 3.5 pts" to the user
    # while projecting none of it.
    checks.append((
        re.search(r"\*\s*NCAAB_ADJ_EM_SLOPE\s*\n?\s*\+\s*NCAAB_HFA_POINTS",
                  src) is not None,
        "client's adjEM projection adds NCAAB_HFA_POINTS",
        "constant declared but not in the projection expression"))

    # The superseded constant must not still be multiplying the adjEM gap.
    checks.append((
        "awayTeam.adjEM) * NCAAB_ADJ_EM_TO_MARGIN" not in src,
        "client no longer projects with the venue-free 0.97 slope",
        "the pre-venue-term slope is still in the projection"))

    # The divisor must be gone from the client's NCAAB branch.
    checks.append(("(homeTeam.adjEM - awayTeam.adjEM) / 3" not in src,
                   "client no longer divides adjEM gap by 3", "divisor present"))

    # ══ 2026-11-30 · THE NEW CONSTANTS MUST MATCH TOO ══════════════════
    # This block is the only thing standing between the server and the app
    # showing two different projections for the same game -- it is what
    # caught a /3 divisor sitting in the client for 13 days. Three new
    # constants and a new pace function arrived together, so all four are
    # pinned here rather than trusting that whoever changes one changes both.
    for _name, _val in (("NCAAB_LEAGUE_AVG_TEMPO", NCAAB_LEAGUE_AVG_TEMPO),
                        ("NCAAB_HFA_POINTS_KP", NCAAB_HFA_POINTS_KP),
                        ("NCAAB_TOTAL_DEBIAS", NCAAB_TOTAL_DEBIAS)):
        checks.append((f"const {_name} = {_val};" in src,
                       f"client {_name} == pipeline {_val}",
                       f"client does not declare {_name} = {_val}"))

    # The flat -2.5 pace fudge was the entire source of a -4.76 point bias
    # on every NCAAB total. It must not survive anywhere in the client.
    _fudge = re.findall(r"tempo\s*\)\s*/\s*2\s*-\s*2\.5", src)
    checks.append((not _fudge,
                   "client no longer uses the flat avg(tempo) - 2.5 pace",
                   f"{len(_fudge)} site(s) still subtract 2.5"))

    # And it must be projecting with possessions, not the frozen slope.
    checks.append(("ncaabPace(awayTeam.tempo, homeTeam.tempo)" in src,
                   "client scales by THIS game possessions",
                   "no ncaabPace() call found"))

    # Every spread-edge site must SUM. A difference on this pair doubles it.
    bad = re.findall(r"(?:predictedSpread|projectedSpread)\s*-\s*"
                     r"(?:postedSpread|sc\.marketSpread|marketSpread)", src)
    checks.append((not bad, "client sums projection + handicap (never subtracts)",
                   f"{len(bad)} subtraction site(s): {bad[:3]}"))

    for ok, name, detail in checks:
        if not ok:
            failures += 1
        print(f'  {"ok  " if ok else "FAIL"} {name}'
              f'{"" if ok else "  <- " + detail}')
    print(f'\n{"PASS" if not failures else "FAIL"}: '
          f'{len(checks) - failures}/{len(checks)} client-parity cases')
    return 1 if failures else 0


if __name__ == "__main__":
    import sys
    if "--self-test" in sys.argv:
        # Run BOTH, then combine. `a() or b()` short-circuits, so a failing
        # juice gate would skip client parity entirely and the run would
        # report one defect while hiding another
        # (feedback_early_bail_before_the_fixed_gate).
        _rc_juice = _juice_gate_self_test()
        _rc_venue = _venue_term_self_test()
        _rc_client = _client_parity_self_test()
        raise SystemExit(
            1 if (_rc_juice or _rc_venue or _rc_client) else 0)
    try:
        from season_gate import season_gate_or_exit
        season_gate_or_exit('NCAAB')
    except ImportError:
        pass
    run()
