"""Server-side Play of the Day write-up generator.

Reads jerry_cache.best_bet_<today> (written by play_of_day.py with a
placeholder narrative + the POTD context block), builds an attribution-
safe prompt mirroring the one generate_mlb_game_reads.py uses for per-game
reads, calls Claude, writes the narrative back into both the row's
`narrative` column AND `data.narrative` (the app reads from data.narrative).

Eliminates the client-side narrative generation that ran in the app on
first POTD view — single source of truth on the server.

Trigger: 2026-05-28 CHC@PIT POTD wrote "Colin Rea's 5.17 xERA is getting
torched against a Cubs lineup" — Rea IS the Cubs pitcher; he faces the
Pirates. The app prompt was missing the "pitches FOR / FACES lineup"
attribution that generate_mlb_game_reads._pitcher_block already exposes.
Same attribution-bug class as the 5/16 Suarez/Luzardo + 5/8 Eovaldi/NYY
incidents — covered in [[feedback_verify_pitcher_attribution]].

Run order: AFTER play_of_day.py in both 6am + 2pm crons. Idempotent —
if play_of_day overrides the POTD later (afternoon line move), this
re-runs and replaces the narrative.

Usage:
    python generate_potd_narrative.py [--date YYYY-MM-DD] [--force]
"""
import os
import sys
import json
import argparse
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

SB = os.environ["SUPABASE_URL"]
KEY = os.environ["SUPABASE_KEY"]
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY")
H_READ = {"apikey": KEY, "Authorization": f"Bearer {KEY}"}
H_WRITE = {**H_READ, "Content-Type": "application/json", "Prefer": "return=minimal"}
# 2026-12-14: was claude-haiku-4-5. With the facts block finally carrying
# the factor numbers, haiku-4-5 still INVERTED a stated fact twice on the
# same prompt -- it wrote that Northwestern St. "faced softer competition"
# (rank 239 vs the pick side's 318) and then that it "has built a stronger
# resume" (sor_rank 294 vs 110). Both directions were spelled out at both
# ends in the fact line it was reading. claude-sonnet-5-5 on the identical
# prompt got all six cited numbers and both caveats right. This is one call
# a day on the POTD write-up, which is the most-read text in the app.
MODEL = "claude-sonnet-5-5"

# Treated as "still the placeholder" so we re-generate. play_of_day.py
# always writes the short form 'Play of the Day: AWAY @ HOME | LEAN' to
# the narrative column. Anything matching that template OR a short
# (<60 char) string means we still need a real write-up.
PLACEHOLDER_PREFIX = "Play of the Day:"


def today_et():
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime("%Y-%m-%d")


def is_placeholder(narrative):
    if not narrative:
        return True
    n = narrative.strip()
    if len(n) < 80:
        return True
    if n.startswith(PLACEHOLDER_PREFIX) and "\n" not in n:
        return True
    return False


def call_claude(prompt):
    """Narrative text, or None on a transient failure.

    2026-09-29: was a hand-rolled urllib POST with a bare `except Exception`
    that turned EVERY failure into None, including a dead key and a $0 balance.
    POTD is one pick a day, so a swallowed fatal meant the day's marquee play
    shipped with no narrative and the run still exited 0.

    Now routed through anthropic_guard, which separates fatal from transient,
    retries the transient with the server's own Retry-After, and sits behind the
    provider seam so a switch is an env var rather than an edit here.
    FatalLLMError propagates on purpose.
    """
    if not ANTHROPIC_KEY:
        print("  ⚠️  ANTHROPIC_API_KEY missing — skipping narrative generation")
        return None
    from anthropic_guard import call as _llm_call, FatalLLMError
    try:
        return _llm_call(prompt, model=MODEL, max_tokens=300,
                         timeout=30, label='potd_narrative')
    except FatalLLMError:
        raise
    except Exception as e:
        print(f"  ⚠️  Claude call failed: {e}")
        return None


def build_mlb_prompt(potd):
    game = potd.get("game") or {}
    ctx = potd.get("context") or {}
    score = potd.get("score") or {}
    home = game.get("home_team") or "Home"
    away = game.get("away_team") or "Away"
    lean = potd.get("leanDisplay") or "Model Edge"

    # Pre-compute who-benefits framing so Claude can't reinvent it. Bad xERA
    # = the OPPOSING offense scores more. Good xERA = the OPPOSING offense
    # suppressed. We tell Claude the directional relationship explicitly.
    h_p = ctx.get("home_pitcher")
    a_p = ctx.get("away_pitcher")
    h_x = ctx.get("home_sp_xera")
    a_x = ctx.get("away_sp_xera")

    def _xera_frame(name, xera, own_team, opp_team):
        if name is None or xera is None:
            return None
        try:
            x = float(xera)
        except (ValueError, TypeError):
            return None
        if x >= 5.0:
            return f"{name} ({own_team}) has a SHAKY {x} xERA → the {opp_team} offense (which bats against {name}) will score on him."
        if x >= 4.0:
            return f"{name} ({own_team}) has an AVERAGE {x} xERA → the {opp_team} offense gets normal scoring chances against him."
        if x >= 3.0:
            return f"{name} ({own_team}) has a SOLID {x} xERA → he suppresses the {opp_team} offense."
        return f"{name} ({own_team}) has an ELITE {x} xERA → the {opp_team} offense gets shut down."

    home_frame = _xera_frame(h_p, h_x, home, away)
    away_frame = _xera_frame(a_p, a_x, away, home)

    # 2026-09-08 MARKET-AWARE PROMPT. The pick type drives which data is
    # relevant. Prior version dumped projected_total + spread_delta + both
    # pitcher xERAs regardless of pick — Claude then reached for whatever
    # number felt most quantitative and often wrote total-analysis for
    # ML picks (e.g. "The Phillies are undervalued because model projects
    # 9.3-run total but market prices 1.72 lower..." — total edge tells
    # you NOTHING about which team wins).
    #
    # New structure: extract market from leanDisplay, surface ONLY the
    # signals relevant to that market, add explicit rules about what
    # NOT to cite. Removes the temptation for Claude to grab off-market
    # numbers.
    #
    # 2026-09-10 PROP DETECTION FIX. Prior version had two holes:
    #   (1) startswith('over'/'under') missed prop picks like "Jared Jones
    #       Under 15.5 outs" — the pick starts with the player name, not
    #       'over'/'under'. Detection fell through to market='ml' default.
    #   (2) No prop-market branch. Prop picks were being fed ML prompt
    #       (bullpen ERAs, LR win probability, wRC+) which had nothing to
    #       do with a pitcher-outs or batter-hits prop. Result 2026-09-10:
    #       Jared Jones Under 15.5 outs POTD shipped with narrative arguing
    #       "LR heavily favors Pittsburgh at 85%, keeping Jones on the
    #       mound well past 15 outs" — inverting the UNDER pick.
    lean_lower = lean.lower()
    # Prop signals: pitcher props (outs, strikeouts, ks), batter props (hits,
    # home_runs/hr, total_bases, rbis, runs), plus generic 'prop'/'player_'.
    prop_markers = ('outs', 'strikeouts', 'ks_over', 'ks_under', 'total_bases',
                    'hits ', ' hits(', 'home_runs', 'home run', 'hr over', 'hr under',
                    'rbis', 'runs scored', 'runs_scored', 'player_', 'prop')
    is_prop = any(m in lean_lower for m in prop_markers)
    if is_prop:
        market = 'prop'
    elif ' ml' in lean_lower or 'moneyline' in lean_lower:
        market = 'ml'
    # Detect over/under ANYWHERE in the string, not just at start (was missing
    # prop-style picks entirely — the `is_prop` branch catches them, but this
    # keeps game-total picks correct even if phrasing shifts).
    elif ' over ' in f' {lean_lower} ' or ' under ' in f' {lean_lower} ' or \
         lean_lower.startswith('over') or lean_lower.startswith('under'):
        market = 'total'
    elif '+' in lean or '-' in lean.replace('- ', '').replace('--', ''):
        market = 'spread'  # e.g. "Astros +1.5"
    else:
        market = 'ml'  # default

    # Prop direction sniff — extracted from leanDisplay so the prompt can
    # explicitly tell Claude which SIDE the pick argues.
    prop_direction = None
    if market == 'prop':
        if ' under ' in f' {lean_lower} ' or 'outs_under' in lean_lower or '_under' in lean_lower.replace('under_', ''):
            prop_direction = 'UNDER'
        elif ' over ' in f' {lean_lower} ' or 'outs_over' in lean_lower or '_over' in lean_lower.replace('over_', ''):
            prop_direction = 'OVER'

    parts = [
        "You are Jerry, a sharp sports analyst for The Sweat Locker app.",
        "Write 2-3 sentences (no more) explaining today's MLB Play of the Day. You have all the data you need below — do NOT hedge, do NOT say you lack information.",
        "",
        f"Game: {away} @ {home}",
        f"Play: {lean}",
        f"Market type: {market.upper()}",
        f"Sweat Score: {score.get('total', 'N/A')}/100",
    ]
    if score.get("isNRFI"):
        parts.append(f"PLAY TYPE: NRFI (No Run First Inning) — NRFI Score {score.get('nrfiScore')}/100")
    parts.append("")
    parts.append("PITCHER ↔ OFFENSE ATTRIBUTION (CRITICAL — DO NOT GET WRONG):")
    parts.append(f"- The {away} (away) offense BATS AGAINST {h_p or 'the home starter'} ({home}'s pitcher).")
    parts.append(f"- The {home} (home) offense BATS AGAINST {a_p or 'the away starter'} ({away}'s pitcher).")
    if home_frame: parts.append(f"- {home_frame}")
    if away_frame: parts.append(f"- {away_frame}")
    parts.append(f"DO NOT confuse this. {h_p or 'The home pitcher'} CANNOT give his own {home} teammates 'scoring chances' — only the {away} offense bats against him.")
    parts.append("")

    # ─── MARKET-SPECIFIC SIGNAL BLOCK ───────────────────────────────
    if market == 'ml':
        # ML picks: WHO WINS. Spread delta tells us margin edge. Total
        # is IRRELEVANT (a high total means both sides score; doesn't
        # advantage either side of the ML). Pitcher + BULLPEN + offense
        # all contribute to which team wins.
        parts.append("RELEVANT SIGNALS FOR THIS MONEYLINE PICK:")
        if ctx.get("spread_delta") is not None:
            parts.append(f"- Spread delta vs market: {ctx['spread_delta']} runs (positive = home side edge; negative = away side edge)")
        if ctx.get("close_spread") is not None:
            parts.append(f"- Market close spread: {ctx['close_spread']} (negative = home favorite)")
        # 2026-09-08 signal expansion for ML picks. Prior version only
        # sent pitcher xERA + spread delta; Claude reasoned from that
        # thin set and often produced narratives contradicting the pick
        # (9/8 Phillies ML case where pitcher matchup favored Astros,
        # but Phillies bullpen was the actual pick basis).
        home_bp  = ctx.get("home_bullpen_era")
        away_bp  = ctx.get("away_bullpen_era")
        home_wrc = ctx.get("home_wrc_plus")
        away_wrc = ctx.get("away_wrc_plus")
        lr_p_home = ctx.get("lr_p_home_win") or ctx.get("_lr_p_home_win")
        if home_bp is not None or away_bp is not None:
            parts.append(f"- Bullpen ERAs: {home} {home_bp}, {away} {away_bp} (lower is better; a bullpen edge often decides tight ML picks)")
        if home_wrc is not None or away_wrc is not None:
            parts.append(f"- Team offense wRC+: {home} {home_wrc}, {away} {away_wrc} (100 = league average; +10 pts is a big edge)")
        if lr_p_home is not None:
            # 2026-09-13 FORMATTING FIX: previously sent p_home_win=0.80 as a
            # bare decimal, which the LLM rendered as "8%" in prose (dropped
            # the leading 0 when interpreting the string). Pre-format as
            # explicit whole-number percentages for BOTH teams — no room for
            # decimal-vs-percent ambiguity. Anchor with fav side + pct so the
            # LLM can't invert or mis-scale.
            try:
                _p_home_pct = int(round(float(lr_p_home) * 100))
            except (TypeError, ValueError):
                _p_home_pct = None
            if _p_home_pct is not None:
                _p_away_pct = 100 - _p_home_pct
                fav_side = home if _p_home_pct >= 50 else away
                fav_pct = max(_p_home_pct, _p_away_pct)
                parts.append(
                    f"- LR model win probability: {home} {_p_home_pct}% · "
                    f"{away} {_p_away_pct}% → favors {fav_side} at {fav_pct}% "
                    "(these percentages are ALREADY IN PERCENT FORM — do NOT "
                    "multiply, divide, or reformat; cite them verbatim)"
                )
        if ctx.get("venue"):
            parts.append(f"- Venue: {ctx['venue']}{(' · Temp ' + str(ctx.get('temperature')) + '°F') if ctx.get('temperature') is not None else ''}")
        parts.append("- DO NOT cite projected_total or over/under numbers — TOTAL IS IRRELEVANT for ML picks (a 12-run total helps neither side).")
        parts.append("")
        parts.append("HONESTY RULES (do not violate):")
        parts.append("- ONLY cite specific numbers that appear in the RELEVANT SIGNALS block above. NEVER invent numbers or edges (no 'model has line at -3.22' unless the exact -3.22 was given to you).")
        parts.append("- If the pitcher matchup or spread delta argues AGAINST the pick side, acknowledge that upfront and cite the ACTUAL edge supporting the pick (usually bullpen or LR model). Example: 'Wesneski is the better starter, but the Phillies bullpen 0.55 ERA edge (3.96 vs 4.51) closes the gap in late innings — LR model still leans HOME at 57%.'")
        parts.append("- If NO signal supports the pick (all data argues the other way), say EXACTLY that: 'This is a contrarian model call — every visible signal favors {other side}, but our LR model gives {pick} a slight edge at {p}%'. Do not fake supporting analysis.")
        parts.append("- 'The market is overvaluing the home team' means spread_delta > 0 (i.e., our projected spread has home favored by LESS than the market). Verify signs before writing this.")
    elif market == 'total':
        # Total picks: how many total runs. Both pitchers' xERAs matter
        # equally. Spread delta is IRRELEVANT.
        parts.append("RELEVANT SIGNALS FOR THIS TOTAL PICK:")
        if ctx.get("projected_total") is not None:
            parts.append(f"- Model projected total: {ctx['projected_total']}")
        if ctx.get("close_total") is not None:
            parts.append(f"- Market close total: {ctx['close_total']}")
        if ctx.get("venue"):
            parts.append(f"- Venue: {ctx['venue']}{(' · Temp ' + str(ctx.get('temperature')) + '°F') if ctx.get('temperature') is not None else ''}")
        parts.append("- DO NOT cite spread_delta or ML edge — SPREAD IS IRRELEVANT for total picks.")
        parts.append("- Focus on: both pitchers' xERAs combined, park run factor, weather (wind out = OVER, in = UNDER).")
    elif market == 'prop':
        # Prop picks: player-specific, direction-locked. Team win probability
        # and bullpen ERAs may INDIRECTLY matter (blowout = pitcher pulled
        # early; game state = batter sits) but the narrative MUST argue the
        # PROP DIRECTION, not team outcome. Give Claude an explicit direction
        # anchor and forbid it from inverting.
        parts.append("RELEVANT SIGNALS FOR THIS PLAYER PROP PICK:")
        parts.append(f"- PICK DIRECTION: **{prop_direction or 'READ FROM LEAN STRING ABOVE'}**")
        parts.append(f"- The pick argues the player will finish BELOW the line if UNDER, ABOVE if OVER.")
        parts.append(f"- Your narrative MUST support the pick direction. If your reasoning ends up arguing the OTHER side, STOP — you have the direction wrong.")
        # Pitcher-prop context (outs / strikeouts): pitcher's own xERA + opp
        # offense wRC+ against tell the story. NOT team ML win prob.
        if 'outs' in lean_lower or 'strikeout' in lean_lower or 'ks_' in lean_lower:
            # Pitcher prop: figure out which starter is the subject
            subject_pitcher = None
            subject_side = None  # 'home' or 'away'
            if h_p and h_p.lower() in lean_lower:
                subject_pitcher, subject_side = h_p, 'home'
            elif a_p and a_p.lower() in lean_lower:
                subject_pitcher, subject_side = a_p, 'away'
            if subject_pitcher:
                opp_offense = away if subject_side == 'home' else home
                own_team = home if subject_side == 'home' else away
                opp_wrc = ctx.get(f'{("away" if subject_side=="home" else "home")}_wrc_plus')
                own_xera = ctx.get(f'{subject_side}_sp_xera')
                parts.append(f"- SUBJECT PITCHER: {subject_pitcher} ({own_team}) — his line is {lean}")
                parts.append(f"- He is FACING the {opp_offense} lineup (wRC+ {opp_wrc}).")
                if own_xera is not None:
                    parts.append(f"- {subject_pitcher}'s season xERA: {own_xera} (lower = better; better xERA = more outs recorded per appearance in a normal game).")
                if prop_direction == 'UNDER':
                    parts.append(f"- UNDER outs argues: {subject_pitcher} does NOT go deep. Reasons: (a) shaky xERA + tough opposing offense drives up pitch count; (b) manager quick hook; (c) opposing offense high wRC+ shortens outings; (d) recent short outings trend.")
                    parts.append(f"- DO NOT argue that {subject_pitcher}'s good stuff keeps him in the game — that is the OVER case, opposite the pick.")
                elif prop_direction == 'OVER':
                    parts.append(f"- OVER outs argues: {subject_pitcher} DOES go deep. Reasons: (a) elite xERA suppresses opposing wRC+; (b) manager will ride him with the game in hand; (c) low-wRC+ opposing offense shortens innings so pitch count stays low.")
        # Batter-prop context (hits / HR / total bases): batter vs opposing SP
        # xERA + own team wRC+ + opposing bullpen for late-game ABs.
        else:
            parts.append("- Batter prop: subject batter is named in the lean; opposing pitcher's xERA and bullpen ERA drive projected AB quality.")
        if ctx.get("venue"):
            parts.append(f"- Venue: {ctx['venue']}{(' · Temp ' + str(ctx.get('temperature')) + '°F') if ctx.get('temperature') is not None else ''}")
        parts.append("- DO NOT cite team ML win probability, LR probability, spread_delta, or projected_total — the prop pays on the PLAYER'S line, not the team's outcome.")
        parts.append("")
        parts.append("HONESTY RULES (do not violate):")
        parts.append(f"- The pick is {prop_direction or 'as stated above'}. Every sentence must argue that side or acknowledge honest counter-signal.")
        parts.append("- ONLY cite specific numbers that appear in the RELEVANT SIGNALS block above. NEVER invent numbers.")
        parts.append("- If a signal genuinely argues the OTHER side, name it honestly and cite the ACTUAL edge supporting the pick (e.g., 'Opposing wRC+ is average, but Jones's L3 starts averaged 4.2 IP — early hook trend').")
    else:  # spread / RL
        parts.append("RELEVANT SIGNALS FOR THIS RUN-LINE / SPREAD PICK:")
        if ctx.get("spread_delta") is not None:
            parts.append(f"- Spread delta vs market: {ctx['spread_delta']} runs")
        if ctx.get("close_spread") is not None:
            parts.append(f"- Market close spread: {ctx['close_spread']}")
        if ctx.get("venue"):
            parts.append(f"- Venue: {ctx['venue']}{(' · Temp ' + str(ctx.get('temperature')) + '°F') if ctx.get('temperature') is not None else ''}")
        parts.append("- Focus on: margin projection, ability to cover the number, pitcher matchup skewing margin.")

    if ctx.get("nrfi_score") is not None and score.get("isNRFI"):
        parts.append(f"NRFI score: {ctx['nrfi_score']}")
    parts.append("")
    parts.append("Rules:")
    parts.append("- Lead with the play in **bold** ('**Play of the Day: <Away> @ <Home> <Lean>**')")
    parts.append("- 2-3 sentences explaining the edge using SPECIFIC numbers from above")
    parts.append("- ONLY cite signals from the RELEVANT SIGNALS block above — do NOT reach for numbers outside it")
    parts.append("- When citing a pitcher's xERA, frame the impact as 'the [opposing offense] scores/gets suppressed' — never 'the pitcher's own team gets scoring chances'")
    parts.append("- End with a one-line conviction stamp like '**That's the play.**' or '**Model sits there.**'")
    parts.append("- NEVER say 'I don't have data', 'let me verify', or hedge")
    parts.append("- Sound like a sharp friend who already did the homework")
    return "\n".join(parts)


_SPORT_CTX_TABLE = {
    'NBA': 'nba_game_context', 'NHL': 'nhl_game_context',
    'NCAAB': 'ncaab_game_context', 'NFL': 'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
}


def _load_sport_ctx(potd) -> dict:
    """Fetch the real context row for a non-MLB POTD.

    ══ 2026-10-21 · THE NBA POTD'S FACTS BLOCK WAS BASEBALL ══
    QA caught the 10-21 POTD claiming Toronto "consistently exploited
    opponents over their last five games" on the SECOND DAY of the season.
    Those games do not exist. It is the same hallucination class as the
    fictitious head coach and invented DVOA that build_football_prompt was
    written for on 09-13 — and it happened because NBA never got that
    treatment, in two compounding ways.

    First, build_prompt routed everything except MLB/NFL/NCAAF to a fallback
    whose own comment said "minimal fallback (still tighten later)". It handed
    the model two team names, a pick and a score, then asked for
    "sport-specific metrics" — a vacuum, filled from training-data recall.

    Second, and worse, potd["context"] is built MLB-shaped regardless of
    sport. Dumped for the 10-21 NBA POTD it held:

        away_pitcher, away_sp_xera, home_pitcher, home_sp_xera,
        nrfi_score, temperature, venue,
        projected_spread = None, projected_total = None

    Baseball fields on a basketball game, and the two numbers that ARE
    sport-neutral were both null. So even the hardened prompt would have been
    given nothing to cite. Tightening the prompt alone would have produced a
    narrative with no content rather than one with invented content.

    This loads the sport's own row by team + date and returns the real
    numbers. Returns {} on any failure — the caller merges, so a miss leaves
    the facts block thinner but never wrong.
    """
    sport = (potd.get('sport') or '').upper()
    tbl = _SPORT_CTX_TABLE.get(sport)
    game = potd.get('game') or {}
    home, away = game.get('home_team'), game.get('away_team')
    if not tbl or not home or not away:
        return {}
    # ══ 2026-12-14 · A UTC TIMESTAMP SLICED TO A SLATE DATE ═════════════
    # `commence_time` is a real UTC instant. A 7:00 PM ET tip is stored as
    # 2026-12-15T00:00:00+00:00, so [:10] yielded '2026-12-15' while
    # game_date holds the ET slate date '2026-12-14'. The equality filter
    # matched ZERO rows, this function returned {} through the swallow
    # below, and build_football_prompt lost the ENTIRE context block --
    # market, total, moneylines and all eighteen factor columns. The facts
    # block for the 2026-12-14 NCAAB POTD was reduced to matchup, pick and
    # conviction, which is why the write-up argued from the conviction score.
    #
    # It is the same class as [[feedback_game_time_et_stores_utc]] inverted:
    # there a column NAMED et holds UTC, here a genuine UTC value was read as
    # though it were already ET. Every POTD tipping at or after 7 PM ET hit
    # it; afternoon tips did not, which is why it survived.
    #
    # ET is UTC-5 (the pipeline uses a fixed offset throughout; see
    # today_et). The dated match is still tried first because it is the
    # correct, unambiguous key -- the undated retry only runs when the date
    # misses, and accepts the row ONLY if the team pair is unique, so a
    # repeat meeting can never silently resolve to the wrong night.
    gd = ''
    _ct = str(game.get('commence_time') or '')
    if _ct:
        try:
            _t = datetime.fromisoformat(_ct.replace('Z', '+00:00'))
            if _t.tzinfo is None:
                _t = _t.replace(tzinfo=timezone.utc)
            # -5 (EST), not today_et's -4: this runs in December and a -4
            # offset mis-dates any tip stamped 04:00-05:00 UTC. The undated
            # retry below covers the DST seam either way.
            gd = (_t.astimezone(timezone.utc)
                  - timedelta(hours=5)).date().isoformat()
        except (ValueError, TypeError):
            gd = _ct[:10]
    base = (f"{SB}/rest/v1/{tbl}?select=*"
            f"&home_team=eq.{urllib.parse.quote(str(home))}"
            f"&away_team=eq.{urllib.parse.quote(str(away))}")
    try:
        rows = []
        if gd:
            rows = json.loads(urllib.request.urlopen(
                urllib.request.Request(f"{base}&game_date=eq.{gd}",
                                       headers=H_READ), timeout=15).read())
        if not rows:
            alt = json.loads(urllib.request.urlopen(
                urllib.request.Request(base, headers=H_READ),
                timeout=15).read())
            # Exactly one meeting between these two -- no ambiguity to guess
            # at. More than one and we refuse rather than pick a night.
            rows = alt if len(alt) == 1 else []
            if rows and gd:
                print(f"[potd-narrative] {sport} context for {away} @ {home} "
                      f"did not match game_date={gd}; resolved by unique team "
                      f"pair to {rows[0].get('game_date')}", file=sys.stderr)
        if not rows:
            print(f"[potd-narrative] WARNING: no {tbl} row for {away} @ "
                  f"{home} (date {gd or 'unknown'}) - the facts block will "
                  f"carry no market and no factors", file=sys.stderr)
        return rows[0] if rows else {}
    except Exception as _e:                                    # noqa: BLE001
        # Still never wrong, but no longer silent: an empty return here
        # guts the whole facts block, so it has to be visible in the log.
        print(f"[potd-narrative] WARNING: {tbl} lookup failed for {away} @ "
              f"{home}: {type(_e).__name__}: {_e}", file=sys.stderr)
        return {}


def _proj_home_positive(sport: str):
    """True/False if this sport's projected_spread is POSITIVE/NEGATIVE when
    the HOME side is favoured; None when it has never been established.

    Imported from the one table the coherence gate and the watchdog already
    share rather than re-listed here. A hand-kept second copy of a lookup
    the real code owns drifts the moment the real one changes
    (feedback_a_blocklist_duplicating_a_lookup_table), and this one decides
    which SIDE a sentence claims.
    """
    try:
        from retier_from_sport_bars import _PROJ_HOME_POS
        return _PROJ_HOME_POS.get(str(sport or '').upper())
    except Exception:                                          # noqa: BLE001
        try:
            from consistency_watchdog import _PROJ_HOME_POSITIVE
            return _PROJ_HOME_POSITIVE.get(str(sport or '').upper())
        except Exception:                                      # noqa: BLE001
            return None


def _close_home_positive(sport: str):
    """True/False if this sport's close_spread is POSITIVE/NEGATIVE when the
    HOME side is favoured; None when never established.

    Same single-owner rule as _proj_home_positive above: read the table
    consistency_watchdog proved, never re-list it here.
    """
    try:
        from consistency_watchdog import _CLOSE_HOME_POSITIVE
        return _CLOSE_HOME_POSITIVE.get(str(sport or '').upper())
    except Exception:                                          # noqa: BLE001
        return None


def build_prompt(potd):
    sport = (potd.get("sport") or "MLB").upper()
    if sport == "MLB":
        return build_mlb_prompt(potd)
    # 2026-10-21: EVERY sport now goes through the hardened builder. The
    # "minimal fallback (still tighten later)" that used to live here gave the
    # model a vacuum and got "their last five games" on day 2 of the NBA
    # season. The builder's football-specific facts are all conditional on ctx
    # keys, so a basketball game simply omits roof/temp/wind.
    #
    # The sport's REAL context is merged in first, because potd["context"] is
    # MLB-shaped for every sport (see _load_sport_ctx).
    merged = dict(potd)
    real = _load_sport_ctx(potd)
    if real:
        merged['context'] = {**(potd.get('context') or {}), **real}
    return build_football_prompt(merged, sport)


def build_football_prompt(potd, sport):
    """Strict, hallucination-hardened prompt for NFL / NCAAF POTDs.

    2026-09-13 written after production POTD hallucinated a fictitious
    "Frank Thomas" head coach + invented DVOA + made-up player game log
    for Caleb Williams OVER 32.5 Pass Attempts pick. Root cause: the
    prior non-MLB fallback prompt gave the LLM zero guardrails — it
    filled the vacuum with training-data recall.

    Discipline this prompt enforces:
      - Only cite team/player names that appear in this prompt block
      - No made-up stats, ranks, or DVOA/EPA numbers
      - No tout language (no "printing money", no "lock", no
        "shootout script" unless it's in the model read)
      - Argue FOR the pick side; ban contradiction
      - Prop picks: only the subject player may be named
      - No head-coach / OC / OL / DL names invented from thin air
    """
    game = potd.get("game") or {}
    ctx  = potd.get("context") or {}
    home = game.get("home_team") or "Home"
    away = game.get("away_team") or "Away"
    lean = potd.get("leanDisplay") or "Model Edge"
    score = potd.get("score") or {}
    tier  = (score.get("tierLabel") or potd.get("tier") or "").upper()
    conv  = score.get("total") or potd.get("conviction")
    # Player prop detection — if pick starts with a player name (not a team),
    # treat as prop and lock the subject.
    is_prop = bool(potd.get("propType")) or "OVER" in lean.upper() or "UNDER" in lean.upper()
    prop_player = potd.get("propPlayer") or potd.get("player_name")

    facts = []
    facts.append(f"SPORT: {sport}")
    facts.append(f"MATCHUP (only these team names may appear in prose): {away} @ {home}")
    facts.append(f"PICK: {lean}")
    # Labelled so the prose cannot pass them off as evidence. See rule 11.
    if tier:  facts.append(f"TIER (a label, NOT a reason): {tier}")
    if conv is not None:
        facts.append(f"CONVICTION (a model score, NOT a reason): {conv}")
    if is_prop and prop_player:
        facts.append(f"PROP SUBJECT (the ONLY player name allowed in prose): {prop_player}")
    # Market
    if ctx.get("close_spread")  is not None:
        facts.append(f"Market spread: {ctx['close_spread']} "
                     f"(negative = {home} favoured)")
    if ctx.get("close_total")   is not None: facts.append(f"Market total: {ctx['close_total']}")
    if ctx.get("close_home_ml") is not None: facts.append(f"Home ML: {ctx['close_home_ml']}")
    if ctx.get("close_away_ml") is not None: facts.append(f"Away ML: {ctx['close_away_ml']}")
    if is_prop and ctx.get("prop_line") is not None:
        facts.append(f"Prop line: {ctx['prop_line']}")
    if is_prop and ctx.get("prop_odds") is not None:
        facts.append(f"Prop odds: {ctx['prop_odds']}")
    # Model
    # == 2026-11-10 . THE WRITE-UP INVERTED ITS OWN EDGE ==
    #
    # This handed the model two bare numbers -- "Market spread: -15.5" and
    # "Model projected spread: -16.2" -- with no sign convention and no
    # stated relationship, and left it to infer the direction. On the
    # 2026-11-10 NBA POTD it got it backwards and mis-rounded, twice:
    #
    #   "the model projects the spread to land at -16.2, a full point
    #    TIGHTER than market"                       (0.7, and WIDER)
    #   "-16.2 - a full 0.7 points tighter than the current market of -15.5"
    #
    # -16.2 is MORE home-favoured than -15.5 under NBA's convention, which
    # is the whole reason the pick is a play: the market is underpricing the
    # side we took. The sentence that explains the bet described the
    # opposite relationship. The jerry_reads writer for the same game got it
    # right ("just 0.7 points better than the current -15.5 ask") because it
    # computes the comparison in Python; only this prompt outsourced it.
    #
    # build_mlb_prompt already states its convention inline ("negative =
    # home favorite") and generate_nba_game_reads ships explicit
    # *_convention strings into its payload. This branch never got either.
    #
    # Two changes. The convention is stated on both numbers, and the
    # comparison itself is computed here and handed over as a finished
    # phrase, so there is no subtraction left for the model to get wrong
    # (feedback_magnitude_cannot_express_a_side: a magnitude cannot carry a
    # side, so the SIDE is named in the text).
    #
    # Where the sport's convention is not proven, no comparison is offered
    # at all and the prompt is told not to invent one. _PROJ_HOME_POSITIVE
    # covers NCAAF and NBA only; guessing for the rest is how a sign bug
    # ships.
    _proj_sp = ctx.get("projected_spread")
    _close_sp = ctx.get("close_spread")
    _home_pos = _proj_home_positive(sport)
    if _proj_sp is not None:
        if _home_pos is None:
            facts.append(f"Model projected spread: {_proj_sp} "
                         f"(sign convention for {sport} is NOT established - "
                         f"do not state which side it favours)")
        else:
            facts.append(
                f"Model projected spread: {_proj_sp} "
                f"({'positive' if _home_pos else 'negative'} = "
                f"{home} favoured)")
    _close_pos = _close_home_positive(sport)
    if (_proj_sp is not None and _close_sp is not None
            and _home_pos is not None and _close_pos is not None):
        try:
            _pf = float(_proj_sp)
            _cf = float(_close_sp)
            # ══ 2026-12-14 · TWO COLUMNS, TWO CONVENTIONS ═══════════════
            # The 2026-11-10 fix below normalised the PROJECTION's sign per
            # sport and then subtracted `close_spread` RAW, which silently
            # assumes both columns sign the home side the same way. They do
            # not. consistency_watchdog proved the two tables separately:
            #
            #   sport    projected_spread   close_spread
            #   NBA      negative = home    negative = home   -> agree
            #   NCAAB    POSITIVE = home    negative = home   -> OPPOSITE
            #   NCAAF    POSITIVE = home    negative = home   -> OPPOSITE
            #
            # So on NBA the old subtraction worked and on the two college
            # sports it ADDED the numbers. Measured on the 2026-12-14 NCAAB
            # POTD (projection 10.12, close -9.5): it produced "our number
            # likes Tennessee Martin by 19.6 MORE points than the market" on
            # a 9.5-point spread, with the instruction to use that magnitude
            # verbatim and not recompute it. The true edge is 0.62.
            #
            # No shipped instance was found in 189 stored narratives, so this
            # was latent rather than historical -- it fires the first time
            # this generator writes a college spread POTD with both numbers
            # present, which is most December nights.
            #
            # Both numbers are now converted to the SAME frame -- points the
            # HOME side is favoured by -- before they are compared, and the
            # comparison is refused outright unless both conventions are
            # established. A magnitude cannot carry a side
            # (feedback_magnitude_cannot_express_a_side), so the frame has to
            # be made explicit before the subtraction, not after.
            _proj_home_by = _pf if _home_pos else -_pf
            _close_home_by = _cf if _close_pos else -_cf
            _edge = _proj_home_by - _close_home_by
            _liked = home if _edge > 0 else away
            if abs(_edge) < 0.05:
                facts.append(
                    "Model vs market: our number and the market agree on "
                    "this spread (no edge either way). Say exactly that; do "
                    "not manufacture an edge.")
            else:
                facts.append(
                    f"Model vs market: our number likes {_liked} by "
                    f"{abs(_edge):.1f} MORE points than the market does "
                    f"(market {_cf:g}, model {_pf:g}). Use this sentence's "
                    f"direction and this magnitude verbatim - do NOT "
                    f"recompute it, do NOT describe the model number as "
                    f"'tighter' or 'wider', and do NOT round "
                    f"{abs(_edge):.1f} to a different number.")
        except (TypeError, ValueError):
            pass
    if ctx.get("projected_total")  is not None: facts.append(f"Model projected total: {ctx['projected_total']}")
    # Env
    if ctx.get("roof"): facts.append(f"Roof: {ctx['roof']}")
    if ctx.get("temp") is not None: facts.append(f"Temp: {ctx['temp']}°F")
    if ctx.get("wind") is not None: facts.append(f"Wind: {ctx['wind']} mph")
    if ctx.get("div_game"): facts.append("Division game: yes")
    # 2026-10-21 · sport-neutral facts, so basketball and hockey have
    # something REAL to argue from instead of an empty block. All conditional:
    # a sport without the column simply contributes nothing.
    if ctx.get("home_net_rating") is not None and ctx.get("away_net_rating") is not None:
        facts.append(f"Net rating — {home}: {ctx['home_net_rating']}, "
                     f"{away}: {ctx['away_net_rating']}")
    if ctx.get("home_pace") is not None and ctx.get("away_pace") is not None:
        facts.append(f"Pace — {home}: {ctx['home_pace']}, {away}: {ctx['away_pace']}")
    if ctx.get("elo_home") is not None and ctx.get("elo_away") is not None:
        facts.append(f"Elo — {home}: {ctx['elo_home']}, {away}: {ctx['elo_away']}")
    if ctx.get("home_rest_days") is not None and ctx.get("away_rest_days") is not None:
        facts.append(f"Rest days — {home}: {ctx['home_rest_days']}, "
                     f"{away}: {ctx['away_rest_days']}")
    for _side, _team in (("home", home), ("away", away)):
        _out = ctx.get(f"{_side}_starters_out")
        if isinstance(_out, list) and [x for x in _out if x]:
            # These ARE citable player names: they come from the context row,
            # not from the model. Rule 1 below allows only names in this block.
            facts.append(f"{_team} starters OUT: {', '.join(x for x in _out if x)}")
        _imp = ctx.get(f"{_side}_injury_impact")
        if _imp not in (None, 0):
            facts.append(f"{_team} scoring lost to players listed OUT: "
                         f"{_imp} ppg")
    # ══ 2026-12-14 · THE FACTOR DOC ALREADY COMPUTED ALL OF THIS ════════
    # Andy: "You not connecting the dots from the data from factor doc to use
    # for the write up for the POTd is baffling to me be better, be smarter."
    #
    # He is describing a real gap, not a style complaint. The five
    # sport-neutral lookups above are the WRONG COLUMN NAMES for basketball:
    # home_net_rating, home_pace, elo_home and home_rest_days were all None
    # on the 2026-12-14 NCAAB POTD, because this sport stores adj_oe/adj_de,
    # tempo and (on this slate) no rest. _load_sport_ctx pulls the row with
    # select=*, so all eighteen factor columns were ALREADY in `ctx` -- the
    # prompt simply never named one of them. The facts block therefore held
    # the matchup, the price, a Sweat Score and CONVICTION, and the model did
    # the only thing left available: it argued from the conviction number
    # ("the conviction level itself signals there is substantive backing
    # here"). That is the cop-out Andy called out, and the prompt caused it.
    #
    # The thresholds and labels come from ncaab_factors, which the nightly
    # factor doc also imports, so the write-up argues from the same bar the
    # doc prints and the two cannot drift apart.
    if sport == 'NCAAB':
        try:
            import ncaab_factors as _nf
            for _l in _nf.factor_lines(ctx, home, away):
                facts.append(_l)
            for _l in _nf.rank_lines(ctx, home, away):
                facts.append(_l)
            _fav = home
            _cs_conv = _close_home_positive(sport)
            if ctx.get('close_spread') is not None and _cs_conv is not None:
                try:
                    _csf = float(ctx['close_spread'])
                    _home_by = _csf if _cs_conv else -_csf
                    _fav = home if _home_by > 0 else away
                except (TypeError, ValueError):
                    pass
            facts.append(_nf.signal_read(ctx, home, away, _fav))
        except Exception:                                      # noqa: BLE001
            # A miss leaves the block thinner, never wrong -- same contract
            # as _load_sport_ctx.
            pass
    if ctx.get("sweat_score") is not None:
        facts.append(f"Sweat score: {ctx['sweat_score']} - this is a MODEL "
                     f"OUTPUT, not evidence. See rule 11: it may not be "
                     f"cited as a reason the pick is right.")

    # Cohort / confluence
    tags = ctx.get("cohort_tags") or []
    if tags: facts.append(f"Cohort tags: {', '.join(tags)}")
    cbd = ctx.get("signal_confluence_breakdown") or {}
    if isinstance(cbd, dict) and cbd:
        _sig = ', '.join(f"{k}→{v}" for k, v in cbd.items())
        facts.append(f"Confluence signals (lens→side): {_sig}")

    prompt_body = "\n".join(f"- {f}" for f in facts)

    return f"""You are writing the Play of the Day narrative for The Sweat Locker.

FACTS BLOCK (source of truth — cite ONLY numbers and names that appear below):
{prompt_body}

STRICT RULES — violating any of these ships a broken card:
1. NEVER invent player names, coach names, OC/OL/DL personnel, or stats not in the FACTS block.
   {"You may reference only " + prop_player + " (the prop subject). No other player names." if is_prop and prop_player else "You may name only the two teams above. No player names."}
2. NEVER cite DVOA, EPA rank, pressure rate, or any numeric stat not in the FACTS block.
3. NEVER use tout language: "printing money", "lock", "hammer", "smash", "gold mine", "gift",
   "free money". No "shoot-out script" or "run-heavy identity" unless a signal above supports it.
4. Argue FOR the pick side. If your reasoning ends up arguing the OPPOSITE side, STOP — you have
   the direction wrong.
5. If the model projection contradicts the pick side, cite the actual signal that DID support
   the pick (confluence lens, cohort tag, market side) — do not invent supporting narrative.
6. Numbers you cite MUST appear verbatim in the FACTS block. If you can't ground a claim in
   a listed fact, cut the claim.
7. NEVER describe recent form, streaks, or "last N games" unless a record or streak appears
   in the FACTS block. This rule exists because a live POTD claimed a team had "consistently
   exploited opponents over their last five games" on the SECOND DAY of the season, when no
   such games existed. If the block lists no form data, the team has no form you may cite.
8. NEVER describe a venue, crowd, travel or altitude effect that is not a listed fact.
9. A listed stat that FAVOURS THE OTHER SIDE may not be presented as support for the pick.
   Compare the two numbers before citing one. The first run of this prompt wrote "a -4.3 net
   rating anchors this pick" when the opponent's was -1.7 — i.e. it dressed the WORSE number
   as the reason. If the strongest listed facts favour the other side, say what the pick
   actually rests on (the confluence lenses, the market, the price) or write a shorter,
   flatter read. An honest thin read beats a confident wrong one.
10. Never repeat a word immediately ("60 conviction conviction level"). Read the sentence back.
11. CONVICTION, TIER and SWEAT SCORE ARE NOT REASONS. They are this engine's own outputs — scores
   derived from the facts, never evidence for them. You may not write that the conviction level
   "signals there is substantive backing", that a tier "reflects confidence", or any sentence
   where the model's own number is the support. The 2026-12-14 POTD shipped exactly that —
   "without additional statistical detail in the facts block to isolate the driver, the conviction
   level itself signals there is substantive backing here" — and the owner's verdict was that it
   "basically gives the user nothing on why" the pick was made. Cite the measured factors: the
   shooting, rebounding, turnover, free-throw, efficiency and schedule numbers listed above. If
   the block genuinely lists no factor, write a SHORT flat read naming the market and the price,
   and stop — do not reach for the conviction score to fill the space.
12. Name the strongest factor by its actual gap, and name what argues AGAINST the pick. A read
   that lists only supporting numbers is a tout sheet. Rule 9 already bans dressing the worse
   number as the reason; this goes further — where a listed factor favours the other side, say so
   in a clause. A caveat the reader can check is why they trust the next one.

FORMAT:
- Lead with the pick in bold: **{lean}**
- 2-3 sentences of grounded analysis (facts from above only)
- End with a single conviction stamp line: **That's the play.**

Do NOT include disclaimers, hedges, or "let me verify" language."""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=today_et(), help="Slate date (default today ET)")
    parser.add_argument("--force", action="store_true",
                        help="Regenerate even if a non-placeholder narrative is already present")
    args = parser.parse_args()

    date_str = args.date
    print(f"=== Generating POTD narrative for {date_str} ===")

    rows = json.loads(urllib.request.urlopen(
        urllib.request.Request(
            f"{SB}/rest/v1/jerry_cache?cache_key=eq.best_bet_{date_str}&select=data,narrative",
            headers=H_READ,
        ), timeout=15
    ).read())
    if not rows:
        print(f"  No best_bet_{date_str} row — nothing to do")
        return

    row = rows[0]
    potd = row.get("data") or {}
    if isinstance(potd, str):
        potd = json.loads(potd)
    if potd.get("noGames"):
        print("  noGames flag set — skipping")
        return

    # noPlay handling (fixed 2026-07-02).
    # When POTD selector returns noPlay (all tier-gate candidates rejected),
    # the game/context/score blocks are empty. Prior behavior sent Claude an
    # empty template and got back a broken "you didn't fill in the data"
    # narrative that shipped to production. Now we generate a proper REST DAY
    # narrative explaining why the gate rejected today's slate.
    if potd.get("noPlay"):
        reason = potd.get("reason") or "no_model_supported_lean"
        reason_text = {
            "no_model_supported_lean": (
                "No game on tonight's slate passed the tier discipline gate. "
                "Every candidate had contested signals across model, cohort, "
                "and Panel readings — none qualified as a Play of the Day."
            ),
        }.get(reason, "No qualified play surfaced on tonight's slate.")
        narrative = (
            f"REST DAY — no Play of the Day tonight.\n\n"
            f"{reason_text} "
            f"The gate exists to protect against forcing a play when the model, "
            f"cohort engine, and Panel don't converge. When they don't align, "
            f"we sit out and wait for a cleaner setup rather than chasing content."
        )
        potd["narrative"] = narrative
        req = urllib.request.Request(
            f"{SB}/rest/v1/jerry_cache?cache_key=eq.best_bet_{date_str}",
            data=json.dumps({"narrative": narrative, "data": potd}).encode(),
            headers=H_WRITE, method="PATCH"
        )
        try:
            resp = urllib.request.urlopen(req, timeout=15)
            print(f"  ✅ Wrote noPlay REST DAY narrative ({len(narrative)} chars, status {resp.status})")
            print()
            print(narrative)
        except urllib.error.HTTPError as e:
            print(f"  ⚠️  PATCH failed {e.code}: {e.read().decode()[:200]}")
        return

    existing_inner = (potd or {}).get("narrative")
    existing_col = row.get("narrative")

    # ══ 2026-12-14 · AN OWNER-CURATED POTD IS NOT THIS SCRIPT'S TO REWRITE ══
    # The present-narrative guard below is the only thing that has been
    # keeping Andy's hand-written POTD write-up alive, and it is the WRONG
    # guard for the job: this script's own docstring says it runs in the 6am
    # and 2pm crons and that "if play_of_day overrides the POTD later
    # (afternoon line move), this re-runs and replaces the narrative". The
    # moment play_of_day resets that field to a placeholder, the 2pm cron
    # regenerates and the owner's words are gone -- a --force run does it
    # outright.
    #
    # CLAUDE.md's overwrite protection for the card is `_owner_curated`, and
    # the POTD payload additionally carries `_manual` and
    # anchor='manual_owner_pick' when Andy has curated it
    # ([[feedback_one_pick_lives_in_four_stores]]). Any of the three means a
    # human wrote this on purpose. --force still wins, because a deliberate
    # re-run is how a bad owner narrative gets replaced, but it now has to be
    # asked for by name instead of happening on a cron.
    _owner_marks = [k for k, v in (
        ('_owner_curated', (potd or {}).get('_owner_curated')),
        ('_manual', (potd or {}).get('_manual')),
        ("anchor=manual_owner_pick",
         str((potd or {}).get('anchor') or '') == 'manual_owner_pick'),
    ) if v]
    if _owner_marks and not args.force:
        print(f"  Owner-curated POTD ({', '.join(_owner_marks)}) — this "
              f"script does not rewrite a hand-curated narrative. "
              f"Use --force only if you mean to replace Andy's words.")
        return

    if not args.force and not is_placeholder(existing_inner):
        print(f"  Real narrative already present ({len(existing_inner)} chars) — skip (use --force to overwrite)")
        return

    # 2026-08-24 SELF-HYDRATION FIX
    # play_of_day.py wrote a POTD context with all pitcher/venue/xERA fields
    # null (Phillies@Mariners 8/24 shipped context={"venue": null,
    # "temperature": null, "conviction": 93, ...}). Prompt fed to Claude had
    # no numbers → Claude correctly refused with "I need actual pitcher names"
    # → that refusal shipped to the app as the POTD narrative → home screen
    # rendered "" (see [[feedback_verify_pitcher_attribution]] +
    # [[project_jerry_attribution_validator]]).
    #
    # Instead of chasing every upstream context-write path, hydrate from
    # mlb_game_context here as a defensive backfill. That table has
    # home_pitcher / away_pitcher / home_sp_xera / away_sp_xera / venue /
    # projected_total / spread_delta populated by nightly cron. If the
    # incoming context is thin, we top it up. Silent no-op for non-MLB or
    # when ctx is already rich.
    if (potd.get("sport") or "MLB").upper() == "MLB":
        game = potd.get("game") or {}
        ctx = potd.get("context") or {}
        thin = not (ctx.get("home_pitcher") and ctx.get("away_pitcher"))
        if thin and game.get("home_team") and game.get("away_team"):
            try:
                qh = urllib.parse.quote(game["home_team"], safe="")
                qa = urllib.parse.quote(game["away_team"], safe="")
                # 2026-09-08: expanded hydration to include bullpen ERAs,
                # team wRC+, and LR win probability so market-aware prompt
                # (build_mlb_prompt) has real signals for ML picks.
                # Prior hydration only pulled pitcher + total/spread stats
                # → Claude couldn't reason honestly about ML picks that
                # were bullpen-driven or LR-driven.
                mgc_r = urllib.request.Request(
                    f"{SB}/rest/v1/mlb_game_context"
                    f"?game_date=eq.{date_str}"
                    f"&home_team=eq.{qh}&away_team=eq.{qa}"
                    f"&select=home_pitcher,away_pitcher,home_sp_xera,"
                    f"away_sp_xera,venue,temperature,projected_total,"
                    f"spread_delta,close_spread,close_total,"
                    f"home_bullpen_era,away_bullpen_era,"
                    f"home_wrc_plus,away_wrc_plus,primary_play",
                    headers=H_READ,
                )
                mgc_rows = json.loads(urllib.request.urlopen(mgc_r, timeout=10).read())
                if mgc_rows:
                    hydrated = mgc_rows[0]
                    # 2026-09-08: extract LR probability from primary_play
                    # (nested JSON) and surface at ctx top-level so the
                    # prompt builder can access it without JSON parsing.
                    pp = hydrated.pop("primary_play", None) or {}
                    if isinstance(pp, str):
                        try: pp = json.loads(pp)
                        except (json.JSONDecodeError, TypeError): pp = {}
                    for k in ("_lr_p_home_win", "_lr_p_over"):
                        if pp.get(k) is not None and ctx.get(k[1:]) is None:
                            ctx[k[1:]] = pp[k]  # drop leading underscore for readability
                    # Fill only NULL/missing keys — never overwrite
                    filled = []
                    for k, v in hydrated.items():
                        if v is not None and ctx.get(k) is None:
                            ctx[k] = v
                            filled.append(k)
                    if filled:
                        print(f"  🔧 hydrated context from mlb_game_context: {', '.join(filled)}")
                        potd["context"] = ctx
            except Exception as e:
                print(f"  ⚠️  hydration lookup failed (non-fatal): {e}")

    prompt = build_prompt(potd)
    narrative = call_claude(prompt)
    if not narrative:
        print("  No narrative returned")
        return

    # 2026-08-24 REFUSAL GUARD
    # If Claude refuses despite our hydration (rare — usually because a stat
    # is still missing or the model gets stubborn), DON'T ship the refusal
    # to production. Detect known refusal-prefix patterns and reject.
    # Leaves the placeholder in place; app renders a graceful fallback
    # instead of the "I appreciate the detailed setup but..." text.
    REFUSAL_PREFIXES = [
        "i appreciate", "i need to flag", "i can't", "i cannot",
        "unfortunately", "to deliver what", "i don't have", "let me flag",
    ]
    n_low = narrative.lower().lstrip()[:40]
    if any(n_low.startswith(p) for p in REFUSAL_PREFIXES):
        print(f"  🚫 refusal detected — NOT writing to DB. First 100ch: {narrative[:100]}")
        print(f"     App fallback will render instead. Fix upstream context data.")
        return

    # 2026-09-16: strip leading/trailing quote wrap. LLM sometimes wraps
    # the entire POTD in quotation marks (per "Play of the Day: ..."
    # style framing), and the client renders raw with visible " chars
    # on the home screen. Strip curly + straight quotes at boundaries.
    _n = narrative.strip()
    _quote_chars = ('"', '"', '"', "'", "'", "'")
    while _n and _n[0] in _quote_chars:
        _n = _n[1:].lstrip()
    while _n and _n[-1] in _quote_chars:
        _n = _n[:-1].rstrip()
    if _n != narrative.strip():
        print(f"  🔧 stripped surrounding quotes from narrative")
    narrative = _n

    # Write narrative into BOTH the data.narrative JSONB field (app reads from
    # there) and the narrative column (legacy + audit). Single update.
    potd["narrative"] = narrative
    req = urllib.request.Request(
        f"{SB}/rest/v1/jerry_cache?cache_key=eq.best_bet_{date_str}",
        data=json.dumps({"narrative": narrative, "data": potd}).encode(),
        headers=H_WRITE, method="PATCH"
    )
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        print(f"  ✅ Wrote narrative ({len(narrative)} chars, status {resp.status})")
        print()
        print(narrative)
    except urllib.error.HTTPError as e:
        print(f"  ⚠️  PATCH failed {e.code}: {e.read().decode()[:200]}")


if __name__ == "__main__":
    main()
