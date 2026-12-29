"""
NCAAF game reads — server-side Jerry.

For each NCAAF game in the next 10 days, assembles per-game context
from ncaaf_game_context (SP+, EPA, projected spread/total, confluence,
sweat score, primary_play) + market lines, feeds it to Claude with the
NCAAF prompt template, writes {narrative, struct} to jerry_cache keyed
game_read_<game_id>_<ET date>, sport='ncaaf'.

Depends on ncaaf_game_context.py having populated projections first.

Mirrors generate_nfl_game_reads.py structure. The cross-sport Jerry
audit (queued) will unify all sports' prompt structure — this file
follows the current NFL pattern so it's audit-compatible.

Usage: python generate_ncaaf_game_reads.py [--force] [--limit N]
"""
import argparse
import os
import sys
import json
from datetime import datetime, timedelta, timezone
from typing import Optional
import requests
from anthropic_guard import call as _guarded_call  # noqa: F401

import matchup_story
from dotenv import load_dotenv

from jerry_reads_dual_write import parse_synthesis, upsert_jerry_read
from flip_markers import flip_record, was_flipped

# 2026-10-27 · conviction band gate on the COVERAGE→LEAN promotion.
# SHADOW ONLY (False). The pooled band finding is real and split-half
# validated, but the NCAAF subset this would act on is NOT: the refused set
# runs +8.09% in the first half and -42.07% in the second (n=35/36), and the
# promotion cell itself is n=23 at -1.14%. Recorded on every read as
# primary_play._conviction_band_shadow; flip to True only once the refused
# population is negative in BOTH halves.
BAND_GATE_PROMOTION = False


# 2026-09-12 CROSS-SPORT VOCAB SCRUB. Andy caught Jerry writing
# "Texas bats last" in an Ohio State @ Texas NCAAF read — baseball
# vocab in a football prose block. Root cause is LLM occasionally
# reaching for familiar sports metaphors when the prompt is thin,
# especially early-season when signals are sparse.
#
# This scrub redacts full sentences that contain any wrong-sport
# vocab (baseball, hockey, basketball terms in football reads).
# Sentence-level rather than word-level so we don't leave grammatical
# rubble ("Texas at last" if we just delete "bats"). Logs each
# redaction so we can audit + tune prompt if the pattern recurs.
#
# Same set can be reused for NFL reads by importing from here.
_BASEBALL_VOCAB = (
    'bats last', 'at bat', 'batting order', 'strike zone', 'hitters',
    'innings', 'runs batted', 'bullpen', 'starting rotation',
    ' era ', ' era.', ' era,', 'whip', 'xera', 'wrc+', 'wrc ',
    'lineup card', 'on the mound', 'pitching change', 'plate appearance',
    'ninth inning', 'top of the', 'bottom of the',
)
_BASKETBALL_VOCAB = (
    'field goal percentage', 'three-pointer', 'free throws',
    'rebounds', 'assists', 'turnover ratio', ' paint ',
)
_HOCKEY_VOCAB = (
    'power play', 'penalty kill', 'faceoff', 'save percentage',
    'shots on goal', 'goaltender', 'net minder',
)
_WRONG_SPORT_ALL = _BASEBALL_VOCAB + _BASKETBALL_VOCAB + _HOCKEY_VOCAB

def _scrub_wrong_sport_vocab(text: str, sport: str = 'NCAAF') -> tuple[str, int]:
    """Redact sentences containing wrong-sport vocab. Returns
    (scrubbed_text, redacted_count). Sentence boundary heuristic:
    split on '. ' + newlines. Rebuild without offending sentences."""
    if not text: return text, 0
    import re as _re
    # Sport-safe vocab depends on current sport
    if sport in ('NFL', 'NCAAF'):
        bad = _WRONG_SPORT_ALL
    elif sport in ('NBA', 'NCAAB'):
        bad = _BASEBALL_VOCAB + _HOCKEY_VOCAB
    elif sport == 'NHL':
        bad = _BASEBALL_VOCAB + _BASKETBALL_VOCAB
    else:  # MLB — keep baseball vocab, only strip others
        bad = _BASKETBALL_VOCAB + _HOCKEY_VOCAB
    # Split into sentences (keep paragraph breaks)
    paras = text.split('\n')
    out_paras = []
    redacted = 0
    for p in paras:
        sents = _re.split(r'(?<=[.!?])\s+', p)
        keep = []
        for s in sents:
            s_low = s.lower()
            if any(term in s_low for term in bad):
                redacted += 1
                print(f'    ⚠ {sport} vocab-scrub: dropped sentence "{s[:80]}..."')
                continue
            keep.append(s)
        out_paras.append(' '.join(keep))
    return '\n'.join(out_paras), redacted

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SUPABASE_URL = os.environ.get('SUPABASE_URL')
SUPABASE_KEY = os.environ.get('SUPABASE_KEY')
ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY')

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

SB_READ = {'apikey': SUPABASE_KEY, 'Authorization': f'Bearer {SUPABASE_KEY}'}
SB_WRITE = {**SB_READ, 'Content-Type': 'application/json',
            'Prefer': 'resolution=merge-duplicates,return=minimal'}
MODEL = 'claude-haiku-4-5-20251001'


def today_et():
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime('%Y-%m-%d')


def now_et_human():
    d = datetime.now(timezone.utc) - timedelta(hours=4)
    return f"{d.strftime('%A, %B')} {d.day}, {d.year}"


def _f(v):
    try: return float(v) if v is not None else None
    except (TypeError, ValueError): return None


def sb_get(path, params=None):
    qs = '&'.join(f'{k}={v}' for k, v in (params or {}).items())
    url = f"{SUPABASE_URL}/rest/v1/{path}{'?' if qs else ''}{qs}"
    r = requests.get(url, headers=SB_READ, timeout=20)
    return r.json() if r.status_code == 200 else []


def load_templates():
    """Load wrapper + universal + sport-specific rules templates.
    NCAAF rules template falls back to NFL if NCAAF row doesn't exist
    yet (unified by post-launch Jerry read audit)."""
    rows = sb_get('prompt_templates', {
        'name': 'in.(game_read_wrapper,game_read_universal,game_read_rules)',
        'is_active': 'is.true',
        'select': 'name,sport,template',
    })
    out = {(r['name'], r['sport']): r['template'] for r in rows}
    wrapper = out.get(('game_read_wrapper', 'ALL'))
    universal = out.get(('game_read_universal', 'ALL'))
    # Prefer NCAAF, fall back to NFL rules (structurally similar; both spread/total/ML markets)
    rules = out.get(('game_read_rules', 'NCAAF')) or out.get(('game_read_rules', 'NFL'))
    if not (wrapper and universal and rules):
        print(f'  ⚠ missing prompt_templates rows — have: {list(out.keys())}')
        return None
    return {'wrapper': wrapper, 'universal': universal, 'rules': rules}


def fetch_upcoming_games():
    """Pull ncaaf_game_context rows through the end of next play-week.

    2026-08-09 fix: dict-based query string collapsed both game_date filters
    to only the second (lte.horizon), pulling PAST games too. Build URL by
    hand so both filters land as separate query params.

    2026-09-29: was `now + 10 days`. Replaced with season_calendar.read_horizon
    so the window is the app's own display window by construction, not a
    constant that has to be kept in sync by hand. NCAAF happened to be safe at
    10 days (Wed→Tue play-week, games cluster Thu-Sat) but NFL was not — see
    the play-week block in season_calendar.py for the measurement.
    """
    today = today_et()
    from season_calendar import read_horizon
    _today_et = (datetime.now(timezone.utc) - timedelta(hours=4)).date()
    horizon = read_horizon('NCAAF', on=_today_et).strftime('%Y-%m-%d')
    # 2026-09-05: raised limit 50 → 200 to cover full Sat slate. Sat NCAAF has
    # 80+ games; prior cap left 30-40 games with "Analysis pending" stub placeholders
    # (Norfolk State @ Old Dominion class). Claude Haiku ~$0.001/call at ~600 tokens
    # per read → +$0.05 per big Sat slate. Trivial cost, kills stub coverage gap.
    # ══ 2026-10-23 · ORDER BY DATE FIRST, THEN INTEREST ══
    # This ordered by sweat_score alone, so a run that does not finish writes
    # the most INTERESTING games in the window rather than the SOONEST. Found
    # by Andy: "Umass Uconn game in ncaaf is missing all data in card."
    #
    # Measured at the time: all 5 games kicking off that night had NO
    # jerry_cache row, while 16 of the next day's 44 did. In score order
    # tonight's games sat at #8, #24, #33, #42 and #43 of 49, interleaved
    # behind Saturday's slate, so the games closest to kickoff were last in
    # line. A partial run therefore starves exactly the games a user is about
    # to open, and the low-profile ones first -- UMass @ UConn scores 71
    # against a Saturday field topping out at 81.
    #
    # game_date ascending puts every imminent game ahead of every later one,
    # and sweat_score still ranks within a date, so an unfinished run now
    # degrades by dropping the FURTHEST-OUT games, which have days left to be
    # picked up by the next cron.
    url = (f"{SUPABASE_URL}/rest/v1/ncaaf_game_context"
           f"?game_date=gte.{today}&game_date=lte.{horizon}"
           f"&select=*&order=game_date.asc,sweat_score.desc.nullslast"
           f"&limit=200")
    r = requests.get(url, headers=SB_READ, timeout=20)
    return r.json() if r.status_code == 200 else []


def _build_casual_summary(ctx):
    """Lean 4-headline summary for the app's collapsed view."""
    headlines = []
    close_sp = _f(ctx.get('close_spread'))
    close_tot = _f(ctx.get('close_total'))
    proj_sp = _f(ctx.get('projected_spread'))
    proj_tot = _f(ctx.get('projected_total'))
    home = ctx.get('home_team') or 'Home'
    away = ctx.get('away_team') or 'Away'
    home_sp = _f(ctx.get('home_sp_overall'))
    away_sp = _f(ctx.get('away_sp_overall'))

    # SP+ gap
    if home_sp is not None and away_sp is not None:
        gap = home_sp - away_sp
        stronger = home if gap > 0 else away
        headlines.append((6, f'✓ SP+ favors {stronger} by {abs(gap):.1f}'))

    # Model vs market gap.
    #
    # 2026-09-20 SIGN FIX. This read `proj_sp - close_sp`, which
    # DOUBLE-COUNTS: NCAAF stores projected_spread POSITIVE = home favored
    # but close_spread NEGATIVE = home favored, so the two must be ADDED to
    # difference them. Subtracting named the wrong team in 126 of 159 live
    # games (79%) and inflated the magnitude absurdly — Miami (OH) @
    # Cincinnati (proj +13.2, close -15.5) published "Model likes
    # Cincinnati by 28.7 more than market" when the model actually leans
    # Miami (OH) by 2.3. It also over-fired the headline, 130 games vs 92.
    #
    # Same bug, same line, already fixed elsewhere and missed here:
    #   generate_ncaab_game_reads.py:117 carries the correct `+` with this
    #   exact comment, and _seed_ncaaf_spread_rl_2026-08-28 documents the
    #   NCAAF signal-source version ("26.26 - (-30.5) = 56.76").
    #
    # NFL is NOT the same: there close_spread is positive = home favored,
    # so NFL would subtract. Do not copy this line across sports blind.
    if proj_sp is not None and close_sp is not None:
        edge = proj_sp + close_sp
        if abs(edge) >= 3:
            fav = home if edge > 0 else away
            headlines.append((7, f'⚡ Model likes {fav} by {abs(edge):.1f} more than market'))

    # Primary play
    pp = ctx.get('primary_play') or {}
    if pp.get('label'):
        tier = pp.get('tier', 'PLAY')
        headlines.append((8, f'🎯 {tier}: {pp["label"]}'))

    # Market snapshot
    if close_sp is not None:
        headlines.append((3, f'📊 {home} {"+" if close_sp>0 else ""}{close_sp}, total {close_tot or "N/A"}'))

    headlines.sort(key=lambda x: -x[0])
    return {
        'headlines': [h[1] for h in headlines[:4]],
        'bottom_line': (pp.get('sub') if pp else 'Model tracking — no primary play yet'),
    }



# 2026-09-26: raw cohort keys must never reach the model — see the call site.
# Mirrors ensemble_scorer._humanize_signal_key, plus the numeric band
# suffixes that only NCAAF cohorts carry (_7_13, _14, _14plus).
def _humanize_cohort_tag(key) -> str:
    if not key or not isinstance(key, str):
        return str(key or '')
    s = key
    for pfx in ('nfl_', 'ncaaf_', 'mlb_', 'nba_', 'nhl_', 'ncaab_', 'ufc_'):
        if s.lower().startswith(pfx):
            s = s[len(pfx):]
            break
    s = s.replace('heavy_home_dog_7_13', 'heavy home underdog (7-13 pts)')
    s = s.replace('heavy_home_dog_14plus', 'heavy home underdog (14+ pts)')
    s = s.replace('heavy_home_dog_14', 'heavy home underdog (14+ pts)')
    s = s.replace('heavy_home_dog', 'heavy home underdog')
    s = s.replace('_', ' ').strip()
    return s[0].upper() + s[1:] if s and s[0].isalpha() else s


_FORMS_CACHE: dict = {}


def _forms_for(date: str) -> dict:
    """Team form for `date`, rebuilt from FINAL SCORES, as the doc does it.

    2026-12-29: Andy asked for the app's game read to present data the way
    the NCAAB factor doc does, then "port the other four sports". Several
    of the doc's rows -- the home/road scoring splits, the records, the
    ATS-in-tonight's-role line and the over/under line -- are not columns
    at all. `nba_game_context` has no points-per-game pair whatsoever. So
    the read generator rebuilds them from results already played, which is
    also what keeps them walk-forward safe.

    Fails open: a missing form set drops the two form-fed sections rather
    than taking the whole read down.
    """
    if date in _FORMS_CACHE:
        return _FORMS_CACHE[date]
    try:
        import factor_forms as _FF
        forms = _FF.forms_for('NCAAF', date)
        print(f'  team form rebuilt from results: {len(forms)} team(s)')
    except Exception as e:
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'factor_view will omit the form-fed sections')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


def build_struct(ctx):
    home = ctx.get('home_team'); away = ctx.get('away_team')
    struct = {
        'matchup': f'{away} @ {home}',
        'game_id': ctx.get('game_id'),
        'commence_time': ctx.get('kickoff_utc'),
        'season': ctx.get('season'),
        'week': ctx.get('week'),
        'season_type': ctx.get('season_type'),
        'neutral_site': ctx.get('neutral_site'),
        'conference_game': ctx.get('conference_game'),
        'market': {
            'spread': _f(ctx.get('close_spread')),
            'open_spread': _f(ctx.get('open_spread')),
            'total': _f(ctx.get('close_total')),
            'open_total': _f(ctx.get('open_total')),
            'home_ml': ctx.get('close_home_ml'),
            'away_ml': ctx.get('close_away_ml'),
        },
        'model': {
            'projected_spread': _f(ctx.get('projected_spread')),
            'projected_total': _f(ctx.get('projected_total')),
            'model_pred_home_points': _f(ctx.get('model_pred_home_points')),
            'model_pred_away_points': _f(ctx.get('model_pred_away_points')),
            'sp_gap': _f(ctx.get('sp_gap')),
        },
        'efficiency': {
            'home': {
                'sp_overall': _f(ctx.get('home_sp_overall')),
                'off_epa_pp': _f(ctx.get('home_off_epa_pp')),
                'def_epa_pp': _f(ctx.get('home_def_epa_pp')),
            },
            'away': {
                'sp_overall': _f(ctx.get('away_sp_overall')),
                'off_epa_pp': _f(ctx.get('away_off_epa_pp')),
                'def_epa_pp': _f(ctx.get('away_def_epa_pp')),
            },
        },
        'confluence': {
            'net': ctx.get('signal_confluence_net'),
            'breakdown': ctx.get('signal_confluence_breakdown'),
        },
        'primary_play': ctx.get('primary_play'),
        'sweat': {
            'score': ctx.get('sweat_score'),
            'tier': ctx.get('sweat_tier'),
        },
        # 2026-09-26: cohort tags reached the LLM as raw snake_case, and it
        # quoted them straight into the read — "lands in the
        # heavy_home_dog_7_13 cohort". The chip row on the same card renders
        # the same cohort correctly as "Heavy Home Underdog", so the display
        # name existed; the prompt just never got it. Humanise before the
        # model sees it, because anything we hand it can end up in prose.
        'cohort_tags': [_humanize_cohort_tag(t) for t in (ctx.get('cohort_tags') or [])],
        'meta': {
            'game_date': today_et(),
            'game_has_not_been_played': True,
            'generated_at': datetime.now(timezone.utc).isoformat(),
            'sport': 'NCAAF',
        },
    }
    struct['casual_summary'] = _build_casual_summary(ctx)

    # 2026-09-07 ANTI-HALLUCINATION PRE-PARSE — mirror of NFL v3 / MLB
    # patterns (d0feecf4 + 0add7e7c). Kills sign-convention guessing +
    # dual-total citation + odds paraphrasing that hit NFL Jerry pre-fix.
    # Same three-layer pattern: (a) English-string facts here, (b) render
    # hoists to CONFIRMED FACTS top of prompt + redacts raw fields,
    # (c) migration 20260907g appends anti-hallucination rules to NCAAF
    # game_read_rules template.
    facts = {}
    hml = ctx.get('close_home_ml'); aml = ctx.get('close_away_ml')
    _fav_team = _dog_team = None
    if hml is not None and aml is not None:
        try:
            hml_i, aml_i = int(hml), int(aml)
            if aml_i < 0 and hml_i > 0:
                _fav_team, _dog_team = away, home
                facts["moneyline_verbatim"] = f"{away} {aml_i:+d} / {home} {hml_i:+d}"
                facts["moneyline_favorite"] = f"{away} at {aml_i:+d}"
                facts["moneyline_dog"] = f"{home} at {hml_i:+d}"
            elif hml_i < 0 and aml_i > 0:
                _fav_team, _dog_team = home, away
                facts["moneyline_verbatim"] = f"{away} {aml_i:+d} / {home} {hml_i:+d}"
                facts["moneyline_favorite"] = f"{home} at {hml_i:+d}"
                facts["moneyline_dog"] = f"{away} at {aml_i:+d}"
        except (TypeError, ValueError): pass
    sp = ctx.get('close_spread')
    if sp is not None and _fav_team:
        try:
            mag = abs(float(sp))
            facts["market_spread_verbatim"] = f"{_fav_team} {-mag:+.1f} / {_dog_team} {+mag:+.1f}"
            facts["market_favors"] = f"{_fav_team} by {mag:.1f} points"
        except (TypeError, ValueError): pass
    # Model direction — prefer model_pred_home/away_points, fall back to projected_spread
    hp = _f(ctx.get('model_pred_home_points')); ap = _f(ctx.get('model_pred_away_points'))
    if hp is not None and ap is not None:
        _mw = home if hp > ap else away
        _margin = abs(hp - ap)
        facts["model_favors"] = f"{_mw} by {_margin:.1f} points ({home} {hp:.1f} vs {away} {ap:.1f})"
        if _fav_team and sp is not None:
            try:
                mkt_mag = abs(float(sp))
                model_margin_fav = (hp - ap) if _fav_team == home else (ap - hp)
                edge = model_margin_fav - mkt_mag
                if edge >= 0.5:
                    _edge_team = _fav_team
                    facts["edge_side"] = f"{_fav_team} — model favors them by {abs(edge):.1f} MORE points than market"
                elif edge <= -0.5:
                    _edge_team = _dog_team
                    facts["edge_side"] = f"{_dog_team} — model has {_fav_team} winning by less than market ({abs(edge):.1f} pt gap → take {_dog_team} with points)"
                else:
                    _edge_team = None
                    facts["edge_side"] = f"none — model and market within {abs(edge):.1f} pt"
                # 2026-10-02 · edge_side MUST NOT CONTRADICT THE PUBLISHED CALL.
                # Measured on the 10-02 slate: edge_side named the opposite
                # team from primary_play.side on 2 of 3 games, and because it
                # sits inside the "quote these VERBATIM" contract — ahead of
                # the ENGINE PICK block — the read argued the losing side of
                # its own pick. Pitt@VT published "Virginia Tech -3" and
                # closed with "Pittsburgh +2.5 has the edge"; Liberty@Delaware
                # published "Liberty ML" and said "the gap favors Delaware's
                # plus-6.5 as the better value".
                #
                # Root cause: edge_side is derived from model-vs-market SPREAD
                # while the call can come from an LR override (_engine=lr_v1
                # flipped a HOME/LEAN into an AWAY ML on both games). The
                # override moves the call and leaves edge_side pointing the
                # old way. Reconcile here rather than hoping the prose layer
                # resolves two contradictory instructions.
                _edge_fix = matchup_story.reconcile_edge_side(
                    ctx, home, away, _edge_team, facts.get("edge_side"))
                if _edge_fix:
                    facts["edge_side"] = _edge_fix
            except (TypeError, ValueError): pass
    elif ctx.get('projected_spread') is not None:
        try:
            ps_f = float(ctx.get('projected_spread'))
            facts["model_favors_ambiguous"] = (
                f"projected_spread={ps_f:+.2f} — DO NOT interpret sign without model_pred_*_points confirmation. "
                "If you cite this, quote the raw number and say 'thin model coverage'."
            )
        except (TypeError, ValueError): pass
    # Total canonical
    pt = _f(ctx.get('projected_total')); ct = _f(ctx.get('close_total'))
    if pt is not None:
        facts["total_canonical"] = f"{pt:.2f} (projected)"
        if ct is not None:
            _delta = pt - ct
            facts["total_market_delta"] = (
                f"Model {pt:.2f} vs market {ct:.1f} — "
                f"{'OVER lean' if _delta > 0 else 'UNDER lean' if _delta < 0 else 'flat'} of {abs(_delta):.2f} pts"
            )
    # 2026-09-26 · SP+ AS A STATED FACT, NOT A RAW FIELD.
    # Vanderbilt @ Auburn: the prompt carried home_sp_overall=11.6,
    # away_sp_overall=9.7, sp_gap=1.9, and the read still said "Auburn's
    # SP+ sits around 24-26 ... Vanderbilt closer to 8-12 — that 12-15
    # point efficiency gap mirrors the 10-point spread." The data was
    # there; it arrived as raw JSON under `efficiency`, so the model
    # re-derived it from memory. Every later sentence ("model and market
    # alignment here is clean") was reasoning from the invented gap.
    # Same disease the moneyline/spread facts already cure, same cure.
    _h_sp, _a_sp = _f(ctx.get('home_sp_overall')), _f(ctx.get('away_sp_overall'))
    if _h_sp is not None and _a_sp is not None:
        _sp_lead = home if _h_sp > _a_sp else away
        facts['sp_plus_verbatim'] = (
            f'{home} SP+ {_h_sp:+.1f}, {away} SP+ {_a_sp:+.1f} — '
            f'a {abs(_h_sp - _a_sp):.1f} point gap favouring {_sp_lead}. '
            f'These are the only SP+ figures for this game; do not cite any other.')

    # 2026-09-26 · THE STAT SHEET, READ FOR THE USER.
    # Andy: "all that data tells a story and that's what Jerry should be
    # talking about ... top rushing team facing bottom run defense ...
    # SOS/SOR. It all tells a story." The comparison is arithmetic, so it
    # is done in Python against the same rows the card renders — the read
    # and the stats section then cannot contradict each other, which is
    # the failure mode that produced the 12-15 point gap above.
    # 2026-10-02 · say what the Sweat Score IS before the model narrates it.
    # The 10-02 Penn State read wrote "Sweat Score of 60 reflects LIGHT_LEAN
    # conviction" on a pick whose conviction was 85, because the prompt hands
    # over a key literally called `tier`. See matchup_story.market_edge_fact.
    _mef = matchup_story.market_edge_fact(ctx.get('sweat_score'),
                                          ctx.get('sweat_tier'))
    if _mef:
        facts['market_edge_score'] = _mef

    try:
        _stats = _team_stats_cache(ctx.get('season') or 2026)
        _story = matchup_story.build_story('NCAAF', home, away, _stats)
        if _story.get('dominance'):
            facts['stat_sheet_verdict'] = _story['dominance']
        if _story.get('lines'):
            facts['stat_matchups'] = ' | '.join(_story['lines'][:6])
    except Exception as _e:
        print(f'  ⚠ matchup story unavailable ({type(_e).__name__}: {_e})')

    # 2026-09-26 · MONEY FLOW, EXPLAINED RATHER THAN HANDED OVER RAW.
    # Andy: "Jerry should explain the why — if sharp money in certain
    # buckets in comparison to market and bets, along with previously seen
    # edges. Jerry should explain it coherently and without
    # hallucinations." The dict was already in the prompt; the comparison
    # is now done in Python so there is nothing left to paraphrase.
    try:
        _mf = matchup_story.money_flow_story(
            'NCAAF', home, away, ctx.get('splits_summary'),
            _signal_records_cache())
        if _mf:
            facts['money_flow'] = ' | '.join(_mf[:5])
    except Exception as _e:
        print(f'  ⚠ money-flow story unavailable ({type(_e).__name__}: {_e})')

    _tc = _total_context_fact(ctx.get('close_total'))
    if _tc:
        facts['total_board_context'] = _tc

    if facts:
        struct["pre_parsed_facts"] = facts

    # 2026-12-29 - THE DOC'S PRESENTATION, AS DATA ---------------------
    # `factor_view` is the factor doc's section/row layout plus the engine
    # and lens blocks. The app renders it with ONE renderer shared by every
    # sport, so all five look alike by construction; NCAAB's spec is pinned
    # to the real doc by test_ncaab_factor_view_matches_doc.py.
    try:
        import factor_view as _FV
        import factor_forms as _FF
        _forms = _forms_for(str(ctx.get('game_date') or ''))
        _fa = _forms.get(ctx.get('away_team'), _FF.Form())
        _fh = _forms.get(ctx.get('home_team'), _FF.Form())
        struct['factor_view'] = _FV.build_view('NCAAF', ctx, _fa, _fh)
    except Exception as e:
        print(f'  factor_view not built for {ctx.get("game_id")}: '
              f'{type(e).__name__}: {e}')


    return struct


# 2026-09-26: one read of team_stats_rolling per run, shared by every game
# on the slate. Andy: "injected in current processes not adding workflow."
_TS_CACHE: dict = {}


def _team_stats_cache(season):
    # load_team_stats withholds rows whose refreshed_at has gone stale, so a
    # frozen writer cannot publish a wrong per-game rate as a CONFIRMED FACT.
    # Age is measured against NOW inside that function, not the slate date —
    # see its docstring; reads run up to a month ahead and scoring against a
    # future kickoff discards data that is genuinely the latest available.
    key = int(season)
    if key not in _TS_CACHE:
        _TS_CACHE[key] = matchup_story.load_team_stats('NCAAF', key)
        print(f'  · loaded {len(_TS_CACHE[key])} NCAAF stat rows for the story layer')
    return _TS_CACHE[key]


# 2026-09-26 · give the model the comparison so it stops inventing one.
# Andy: "'54.5 is notably under what you'd expect for two Power 4 teams.'
# 54.5 is at or above the typical SEC number. Another adjective not
# checked against the value." The prompt handed over a bare total and no
# baseline, so "notably under" was a guess dressed as analysis. One read
# of the slate gives it something real to compare against.
_TOTAL_BASELINE: dict = {}
_SIGREC_CACHE: dict = {}


def _signal_records_cache():
    if 'v' not in _SIGREC_CACHE:
        try:
            _SIGREC_CACHE['v'] = matchup_story.load_signal_records('NCAAF')
        except Exception:
            _SIGREC_CACHE['v'] = {}
    return _SIGREC_CACHE['v']


def _total_baseline():
    if 'v' not in _TOTAL_BASELINE:
        vals = []
        try:
            rows = sb_get('ncaaf_game_context',
                          {'select': 'close_total', 'limit': '400'})
            vals = sorted(float(r['close_total']) for r in rows
                          if r.get('close_total') is not None)
        except Exception as e:
            print(f'  ⚠ total baseline unavailable ({type(e).__name__})')
        _TOTAL_BASELINE['v'] = vals
    return _TOTAL_BASELINE['v']


def _total_context_fact(close_total) -> str:
    """Where this total actually sits on the current board."""
    ct = _f(close_total)
    vals = _total_baseline()
    if ct is None or len(vals) < 20:
        return ''
    med = vals[len(vals) // 2]
    below = sum(1 for v in vals if v < ct)
    pctile = 100.0 * below / len(vals)
    if pctile >= 70:
        where = 'one of the higher totals on the board'
    elif pctile <= 30:
        where = 'one of the lower totals on the board'
    else:
        where = 'a middling total for this board'
    return (f'{ct:.1f} is {where} — slate median {med:.1f}, '
            f'higher than {pctile:.0f}% of today\'s games (n={len(vals)}). '
            f'Do not describe it as high or low in any other terms.')


def render_prompt(templates, struct):
    ss = struct['sweat'].get('score')
    tier = struct['sweat'].get('tier') or '—'
    # 2026-09-26 · ONE NAME FOR THIS NUMBER.
    # Andy: "'Sweat Score at 53' — sixth name for this field (conv, score,
    # Jerry X/100, X% confidence, Model conviction X%, now Sweat Score)."
    # The prompt handed over a bare "sweat 53/100" and left the model to
    # name it, so it invented a new label every run. Naming it explicitly
    # — and saying it is the only permitted name — costs nothing and stops
    # the drift at the source.
    confidence_tier = (f'{tier} — Sweat Score {ss}/100 (SP+ + EPA rich lens). '
                       f'Call this number "Sweat Score" if you mention it; '
                       f'do not rename it to conviction, confidence or score.')
    # 2026-09-07: hoist pre_parsed_facts to CONFIRMED FACTS top-of-context
    # + redact ambiguous raw fields from JSON. Same pattern as NFL v3 (d0feecf4)
    # and MLB (0add7e7c). Kills sign-convention re-derivation + odds paraphrasing.
    _struct_for_json = dict(struct)
    _pf = _struct_for_json.pop('pre_parsed_facts', None)
    facts_block = ""
    if _pf:
        # 2026-09-26: strip raw sp_overall once it is stated as a fact.
        # Leaving both in lets the model pick the raw field and paraphrase
        # it — which is how "24-26" appeared next to a stored 11.6.
        if _pf.get('sp_plus_verbatim') and isinstance(_struct_for_json.get('efficiency'), dict):
            _eff = {}
            for _side, _vals in _struct_for_json['efficiency'].items():
                _eff[_side] = ({k: v for k, v in _vals.items() if k != 'sp_overall'}
                               if isinstance(_vals, dict) else _vals)
            _struct_for_json['efficiency'] = _eff
        if 'market' in _struct_for_json and isinstance(_struct_for_json['market'], dict):
            _mkt = dict(_struct_for_json['market'])
            for _k in ('spread', 'home_ml', 'away_ml'):
                _mkt.pop(_k, None)
            _struct_for_json['market'] = _mkt
        _lines = ["CONFIRMED FACTS (source of truth — quote these VERBATIM in prose, do not re-derive from other fields):"]
        for _k in ['moneyline_verbatim', 'moneyline_favorite', 'moneyline_dog',
                   'market_spread_verbatim', 'market_favors',
                   'model_favors', 'model_favors_ambiguous', 'edge_side',
                   'total_canonical', 'total_market_delta',
                   # 2026-09-26: SP+ and the stat-sheet story. Ordered last
                   # so the market facts still lead, but inside the same
                   # verbatim-quote contract.
                   'sp_plus_verbatim', 'stat_sheet_verdict', 'stat_matchups',
                   'market_edge_score',
                   'total_board_context', 'money_flow']:
            if _pf.get(_k):
                _lines.append(f"  - {_k}: {_pf[_k]}")
        # 2026-09-26 · constraints aimed at the exact failure modes Andy
        # catalogued on the Vanderbilt @ Auburn and Oklahoma @ Georgia
        # reads. Each line exists because a specific sentence shipped:
        #   "in a revenge spot (if they've played recently)" — hedging out
        #       loud on a fact the generator could have looked up.
        #   "injury torpedo", "straight chalk vibes" — register drift.
        #   "heavy road dog cohort ... when the model gap tops 12 points"
        #       while this card's own model gap was 4.42. The cohort name
        #       is real; the numeric condition was invented wholesale.
        #   "54.5 is notably under what you'd expect" — an adjective never
        #       checked against the value. total_board_context now supplies
        #       the comparison, so there is no reason to guess.
        _lines.append("")
        _lines.append("WRITING CONSTRAINTS (each of these has shipped as a "
                      "real error on this card):")
        _lines.append("  - Never invent a numeric condition, threshold or "
                      "hit rate for a cohort, trend or signal. Quote only "
                      "figures given above. Without the number, describe "
                      "the cohort without one.")
        _lines.append("  - Never hedge in prose about something you cannot "
                      "look up (\"if they've played recently\", \"assuming "
                      "health\"). Omit the point instead.")
        _lines.append("  - Do not call a line or total high, low, rich or "
                      "cheap unless a fact above says where it sits; use "
                      "that fact's wording.")
        _lines.append("  - Plain analyst register. No invented slang "
                      "(\"injury torpedo\", \"chalk vibes\").")
        facts_block = "\n".join(_lines) + "\n\n"
    # 2026-09-13 Phase 6 NCAAF port: ENGINE PICK block. Same rationale
    # as the NFL Phase 6 fix — Jerry sees primary_play buried in JSON,
    # writes analytical prose from his own read, then downstream
    # normalizes the CALL to match ensemble. Prose and badge could
    # contradict. Hoist the engine pick to the top so Jerry defends the
    # side rather than derives his own.
    engine_block = ""
    _pp = struct.get('primary_play') if isinstance(struct.get('primary_play'), dict) else None
    if _pp:
        _e_tier = str(_pp.get('tier') or '').upper()
        _e_market = _pp.get('type')
        _e_side = _pp.get('side')
        _e_label = _pp.get('label')
        _e_conv = _pp.get('conviction')
        _e_sub = _pp.get('sub')
        # Mirror the NFL COVERAGE→LEAN promotion so borderline picks
        # (COVERAGE tier + conv≥60 + valid shape) render as real picks
        # not PASS. Keeps engine block in sync with any downstream
        # normalization.
        _valid_pick_shape = (_e_market in ('ml', 'spread', 'rl', 'total')
                             and _e_side and _e_label)
        # ══ 2026-10-27 · THE PROMOTION IS GATED ON THE PRICE BAND ══════════
        # Promoting COVERAGE→LEAN on conviction alone manufactures the worst
        # measured cell in the product. On 689 graded game_read receipts,
        # splitting on conviction's median WITHIN each price band:
        #
        #   -180..-130   HI 72.2% n=72  ROI +19.20%   LO 59.1%  -1.53%
        #   -130..+100   HI 48.3% n=230 ROI  -8.99%   LO 50.9%  -3.19%
        #   NCAAF pick-em HI 43.2% n=118 ROI -17.97%  LO 53.5%  +1.80%
        #
        # and it inverts in BOTH halves of the season, not just one. NCAAF
        # reads are overwhelmingly spreads at standard juice, which lands in
        # the -130..+100 band — so this rule took the tier floor off exactly
        # the picks where conviction points the wrong way.
        #
        # The gate can only BLOCK a promotion the old code would have made;
        # it never promotes something new. ENABLE: set
        # BAND_GATE_PROMOTION = True (see the split-half note below first).
        # SHADOW ONLY as of 2026-10-27. The verdict is computed and recorded
        # on every read; it changes nothing until the population it acts on
        # survives a split-half. Today it does not:
        #
        #   NCAAF reads this gate would REFUSE
        #     pooled      43.7% n=71  ROI -17.34%
        #     EARLY half  57.1% n=35  ROI  +8.09%   <- PROFITABLE
        #     LATE  half  30.6% n=36  ROI -42.07%
        #
        # One bad half is not an edge. And the promotion cell itself is
        # n=23 at -1.14%, essentially flat — the -17.97% belongs to the
        # whole pick-em band at n=118, a different population. Enforcing on
        # this evidence would be the Fade shipping on totals again.
        _band_ok = True
        _band_why = 'shadow'
        _band_v = None
        try:
            from conviction_band_gate import verdict as _band_verdict
            _price = _pp.get('odds')
            if _price is None:
                _price = _pp.get('price_american')
            if _price is None:
                _price = -110            # standard spread juice
            _band_v, _band_why = _band_verdict(_price, _e_conv, 'NCAAF')
            if BAND_GATE_PROMOTION:
                _band_ok = (_band_v == 'PUBLISH')
        except Exception as _be:        # noqa: BLE001
            _band_why = 'band gate unavailable (%s)' % _be
            if BAND_GATE_PROMOTION:
                # Fail CLOSED only when actually enforcing.
                _band_ok = False
        if _band_v and isinstance(_pp, dict):
            # Same convention as the other shadows on this row.
            _pp['_conviction_band_shadow'] = {
                'verdict': _band_v, 'why': _band_why,
                'enforced': bool(BAND_GATE_PROMOTION),
            }

        _cov_promotable = (_e_tier == 'COVERAGE'
                           and isinstance(_e_conv, (int, float))
                           and int(_e_conv) >= 60
                           and _valid_pick_shape
                           and _band_ok)
        if _cov_promotable:
            _e_tier = 'LEAN'
        elif (_e_tier == 'COVERAGE'
                and isinstance(_e_conv, (int, float))
                and int(_e_conv) >= 60
                and _valid_pick_shape):
            print(f'  band gate: COVERAGE→LEAN promotion refused '
                  f'(conv={_e_conv}) — {_band_why}')
        elif _band_v and _band_v != 'PUBLISH' and _cov_promotable:
            print(f'  band gate SHADOW: would refuse this promotion '
                  f'(conv={_e_conv}, {_band_v}) — not enforcing')
        _is_pass = (_e_tier in ('COVERAGE', 'PASS', 'SKIP')) or not _valid_pick_shape
        if _is_pass:
            engine_block = (
                f"ENGINE PICK: PASS (tier={_e_tier}, conv={_e_conv}). "
                f"Reason: {_e_sub or 'no publishable edge'}. "
                f"Your prose must explain the PASS — do NOT argue for a side.\n\n"
            )
        else:
            _lines = [
                "ENGINE PICK (source of truth — your prose MUST argue FOR this side; do not derive a different pick):",
                f"  {_e_label} · market={_e_market} · side={_e_side} · tier={_e_tier} · conv={_e_conv}",
            ]
            if _e_sub:
                _lines.append(f"  Engine reason: {_e_sub}")
            # ══ A FLIPPED PICK MUST BE ARGUED AS A FADE OF OUR OWN NUMBER ══
            # Andy: "if were flipping we need ot make sure jerry read matches".
            # Without this the prose argues the flipped side as if the engine
            # had always liked it, and a user who saw the original pick this
            # morning -- or reads it on the Receipts tab, where the receipt is
            # frozen on the original side -- gets a silent reversal with no
            # explanation. The flip is defensible on the measurement; pretending
            # it never happened is not.
            # 2026-11-14: read EVERY flip marker, not just this one.
            # The oddscrowd fade writes `_oc_flipped` and was invisible
            # here, so 9 published flips since 10-01 lost the FADE
            # framing Andy asked for. See flip_markers.py.
            _flip = flip_record(_pp)
            if isinstance(_flip, dict):
                _lines.append(
                    f"  *** THIS IS A DELIBERATE FADE OF OUR OWN ENGINE. The "
                    f"engine's original call was {_flip.get('label')} "
                    f"(tier={_flip.get('tier')}) and we are now on the "
                    f"OPPOSITE side. Basis: {_flip.get('basis')}. Your prose "
                    f"MUST say plainly, in one sentence, that we are fading "
                    f"our own earlier number on this game and why -- do not "
                    f"present the flipped side as the engine's own read.")
                if _flip.get('receipt_frozen_on_original'):
                    _lines.append(
                        "  Our published receipt for this game is frozen on "
                        "the ORIGINAL side and will grade there, so the "
                        "record scores our worse side. Do not claim a record "
                        "or a closing-line edge for this pick.")
            # LR shadow for NCAAF (fields mirror NFL if present)
            _lr_ml = _pp.get('_lr_ml_shadow') or {}
            _lr_tot = _pp.get('_lr_total_shadow') or {}
            _lr_ml_p = _lr_ml.get('p_home_win') if isinstance(_lr_ml, dict) else None
            _lr_tot_p = _lr_tot.get('p_over') if isinstance(_lr_tot, dict) else None
            if _lr_ml_p is not None:
                try:
                    _pv = float(_lr_ml_p)
                    _lr_side = 'HOME' if _pv >= 0.55 else ('AWAY' if _pv < 0.45 else 'PASS')
                    _agrees = _lr_side == str(_e_side).upper()
                    _lines.append(
                        f"  LR shadow (ML): p_home_win={_pv:.2f} → {_lr_side} "
                        f"({'AGREES' if _agrees else 'DISAGREES' if _lr_side != 'PASS' else 'NEUTRAL'} with engine)"
                    )
                except (TypeError, ValueError):
                    pass
            if _lr_tot_p is not None:
                try:
                    _pv = float(_lr_tot_p)
                    _lr_tside = 'OVER' if _pv >= 0.55 else ('UNDER' if _pv < 0.45 else 'PASS')
                    _lines.append(f"  LR shadow (total): p_over={_pv:.2f} → {_lr_tside}")
                except (TypeError, ValueError):
                    pass
            engine_block = "\n".join(_lines) + "\n\n"

    context_block = (
        facts_block
        + engine_block
        + 'NCAAF GAME CONTEXT (analytical — do not search for scores; when raw fields conflict with CONFIRMED FACTS above, the facts win):\n'
        + json.dumps(_struct_for_json, indent=2, default=str)
    )
    m = struct['market']
    away, home = struct['matchup'].split(' @ ')
    pp = struct.get('primary_play') or {}
    return (
        templates['wrapper']
        .replace('{today_et}', now_et_human())
        .replace('{away_team}', away)
        .replace('{home_team}', home)
        .replace('{commence_time_et}', struct.get('commence_time') or 'soon')
        .replace('{sport}', 'NCAAF')
        .replace('{sweat_score}', str(ss or '—'))
        .replace('{sweat_tier_label}', tier)
        .replace('{spread_str}', str(m.get('spread') or 'N/A'))
        .replace('{total_str}', str(m.get('total') or 'N/A'))
        .replace('{model_lean}', pp.get('label') or 'no primary play')
        .replace('{confidence_tier}', confidence_tier)
        .replace('{tournament_floor_note}', '')
        .replace('{full_score_context}', '')
        .replace('{model_context}', '')
        .replace('{sport_context}', context_block)
        .replace('{sport_rules}', templates['rules'])
        .replace('{universal_rules}', templates['universal'])
        .replace('{data_quality_note}', '')
    )


def call_claude(prompt: str) -> Optional[str]:
    """Delegates to anthropic_guard so a dead key stops the run.

    ── WHY (2026-09-29) ──
    anthropic_guard.py was written 2026-09-28 for precisely this and NOTHING
    imported it. Proven by running it: the local key is the revoked one, and
    this generator answered a 401 "API key is invalid" — the most fatal error
    the API has — by printing a warning, skipping the game, doing that six more
    times, and EXITING 0. A workflow step reports success having written zero
    reads.

    That is the guard's own docstring describing itself: "the run wrote 50
    reads, silently abandoned 15, and EXITED 0 ... the failure mode this repo
    keeps rediscovering." Writing the module did not fix anything; importing it
    does. A fatal error now raises FatalLLMError on the FIRST call and is
    deliberately not caught, so the run dies loudly instead of greenly.

    Transient failures (429/5xx/timeout) still return None after backoff, so
    every existing skip-and-continue path behaves exactly as before.
    """
    return _guarded_call(prompt, MODEL, max_tokens=800, timeout=30,
                         api_key=ANTHROPIC_API_KEY)

def write_cache(game_id: str, sport: str, narrative: str, struct: dict) -> bool:
    cache_key = f'game_read_{game_id}_{today_et()}'
    # 2026-08-23: sanitize struct — remove non-JSON types (numpy scalars,
    # sets, NaN/Inf floats) that make PostgREST reject the write silently.
    # Also cap narrative at 10k chars to protect payload size.
    def _sanitize(v):
        import math
        if v is None or isinstance(v, (bool, str)): return v
        if isinstance(v, (int,)): return v
        if isinstance(v, float):
            if math.isnan(v) or math.isinf(v): return None
            return v
        if isinstance(v, (list, tuple)): return [_sanitize(x) for x in v]
        if isinstance(v, dict): return {str(k): _sanitize(x) for k, x in v.items()}
        # numpy / datetime / other → str fallback
        try: return str(v)
        except Exception: return None
    clean_struct = _sanitize(struct) if isinstance(struct, dict) else {}
    payload = {
        'cache_key': cache_key,
        'game_id': game_id,
        'sport': sport,
        'narrative': (narrative or '')[:10000],
        'data': clean_struct,
        'fetched_at': datetime.now(timezone.utc).isoformat(),
    }
    # 2026-08-23: jerry_cache has UNIQUE on (game_id, sport), not cache_key.
    # Prior on_conflict=cache_key caused every re-run to 409 silently after
    # the first row was written. Every NCAAF cache write since the beginning
    # was silently failing. Also caps observed on other sports' game_reads.
    r = requests.post(
        f'{SUPABASE_URL}/rest/v1/jerry_cache?on_conflict=game_id,sport',
        headers=SB_WRITE, json=payload, timeout=15,
    )
    if r.status_code not in (200, 201, 204):
        # Loud error so silent misses stop happening
        print(f'    ⚠ cache write HTTP {r.status_code}: {r.text[:200]}')
        return False
    return True


def run(force: bool = False, limit: Optional[int] = None,
        flipped_only: bool = False,
        game_ids: Optional[list] = None) -> None:
    print(f'=== NCAAF game reads · {today_et()} ===')
    templates = load_templates()
    if not templates:
        print('  ✗ templates unavailable — abort (populate prompt_templates table first)')
        return
    games = fetch_upcoming_games()
    print(f'  upcoming games: {len(games)}')
    if not games:
        print('  (no NCAAF games in horizon — offseason or slate not loaded)')
        return
    # ══ TARGETED REGENERATION AFTER A FLIP ══
    # flip_football_spreads.py rewrites primary_play, which is the ENGINE PICK
    # block this prompt argues from -- so every flipped game's read is stale
    # and arguing the side we just abandoned. Without a filter the only way to
    # fix those is to re-run all 44 games through Claude, which is slow enough
    # that it does not get done, which is how a read ends up contradicting its
    # own badge. --flipped-only regenerates exactly the games whose pick moved.
    if flipped_only or game_ids:
        want = {str(x) for x in (game_ids or [])}
        sel = []
        for c in games:
            pp = c.get('primary_play')
            if isinstance(pp, str):
                try:
                    pp = json.loads(pp)
                except ValueError:
                    pp = None
            is_flipped = was_flipped(pp)   # any flip marker (flip_markers.py)
            if (flipped_only and is_flipped) or str(c.get('game_id')) in want:
                sel.append(c)
        print(f'  filtered to {len(sel)} game(s)'
              + ('  [flipped picks]' if flipped_only else ''))
        games = sel
    if limit:
        games = games[:limit]

    success = 0
    for ctx in games:
        gid = ctx.get('game_id')
        away = ctx.get('away_team'); home = ctx.get('home_team')
        print(f'\n  {away} @ {home}  ({gid})')
        struct = build_struct(ctx)
        prompt = render_prompt(templates, struct)
        narrative = call_claude(prompt)
        if not narrative:
            print(f'    ⚠ claude returned empty — skipping cache write')
            continue
        # 2026-09-12 vocab scrub — catch Jerry reaching for baseball/basketball/
        # hockey terms in a football read (Andy: "Texas bats last" hallucination).
        # If more than 3 sentences got redacted, the read is too gutted — skip.
        narrative, _redacted = _scrub_wrong_sport_vocab(narrative, sport='NCAAF')
        if _redacted > 3:
            print(f'    ⚠ vocab-scrub gutted {_redacted} sentences — skipping cache write')
            continue
        # 2026-08-25 case fix: was 'ncaaf' (lowercase) — data audit found
        # consumers filter jerry_cache by sport='NCAAF' (uppercase per
        # sport_registry convention) so all writes were invisible. Existing
        # lowercase rows in DB need one-time UPDATE to match new convention.
        ok = write_cache(gid, 'NCAAF', narrative, struct)
        if ok:
            success += 1
            print(f'    ✓ wrote cache (narrative {len(narrative)} chars)')
        else:
            print(f'    ⚠ cache write failed')

        # 2026-08-25 Phase 2 dual-write. Structured pick to jerry_reads so
        # sweat card / fallback resolver can rank NCAAF alongside MLB + NFL.
        # 2026-09-08 GAME_DATE FIX: use ctx.game_date (game's actual date)
        # not today_et() (run date). Prior code stamped every jerry_read
        # with the day the synth RAN, not the day the GAME PLAYED. For
        # any weekday run (Tue/Wed/Fri) that generated reads for the
        # upcoming Sat slate, jerry_reads rows landed with game_date =
        # weekday. The grader looks up game_date = actual game day →
        # never finds those rows → 55/70 Sat games permanently ungraded
        # (see project_ncaaf_grading_gap_908). Fix: use the game's own
        # scheduled date so grader can find it.
        parsed = parse_synthesis(narrative)
        if parsed.get('short_read'):
            gd = ctx.get('game_date') or today_et()
            upsert_jerry_read(
                sport='NCAAF', game_id=gid, game_date=gd,
                struct=struct, parsed=parsed, narrative=narrative,
                prompt_version='ncaaf_game_read_v2_2026-08-25',
            )

    print(f'\n✓ {success}/{len(games)} game reads generated')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--flipped-only', action='store_true',
                    help='only games whose primary_play carries '
                         '_flipped_from (set by flip_football_spreads.py)')
    ap.add_argument('--game-id', action='append', default=None)
    args = ap.parse_args()
    run(force=args.force, limit=args.limit,
        flipped_only=args.flipped_only, game_ids=args.game_id)


if __name__ == '__main__':
    try:
        from season_gate import season_gate_or_exit
        season_gate_or_exit('NCAAF')
    except ImportError:
        pass
    main()
