"""
NCAAB game reads — server-side Jerry.

For each NCAAB game in the next 5 days (CBB cadence is daily so horizon
is tighter than NCAAF's 10), assembles per-game context from
ncaab_game_context (adj_em, four-factors, tempo, projected spread/total,
confluence, sweat, primary_play) + market lines, feeds it to Claude
with the NCAAB prompt template, writes {narrative, struct} to
jerry_cache keyed game_read_<game_id>_<ET date>, sport='ncaab'.

Depends on ncaab_game_context.py having populated projections first.

Mirrors generate_ncaaf_game_reads.py structure. NCAAB rules template
falls back to NBA (both are pace-based basketball; the reads speak the
same language). Cross-sport Jerry audit (queued) will unify all sports'
prompt structure.

Usage: python generate_ncaab_game_reads.py [--force] [--limit N]
"""
import argparse
import os
import sys
import json
from datetime import datetime, timedelta, timezone
from typing import Optional
import requests
from dotenv import load_dotenv

from jerry_reads_dual_write import parse_synthesis, upsert_jerry_read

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


# == 2026-11-24 . A PLACEHOLDER MUST NOT REACH THE PROMPT AS A REAL RATE ==
# 161 ncaab_game_context rows carry to_o = 100.0 and efg_d = 100.0 or 200.0
# with efg_o = NULL -- a preseason snapshot written 2026-10-30..11-15, before
# the four-factor feed had real numbers, that nothing re-derives.
# ncaab_team_stats itself is clean in all three seasons (to_o 10.09..30.40)
# and the same teams are correct in their other rows.
#
# _f() only coerces, so build_struct fed 'to_o': 100.0 straight into the LLM
# prompt. A turnover rate cannot be 100%, and Jerry quotes what the struct
# gives him -- the universal template says "Jerry's mouth is bounded by the
# struct", so a junk input becomes a junk published sentence.
#
# 147 of the 161 are PAST games and are deliberately NOT repaired: current
# team stats include the results of those very games, so writing them back
# would be retroactive feature leakage and would make any backtest on them
# look better than reality (feedback_walk_forward_misses_feature_leak). The
# other 14 are future games outside the 5-day refresh horizon, and the
# pipeline rewrites them with real numbers as the slate nears -- verified: of
# 45 rows dated after today, the 29 refreshed today all carry a real to_o.
#
# So the durable protection is here, at the point of USE: a four-factor value
# outside its possible range is None, exactly as a missing one is. Per-factor
# bounds, because one cap does not fit columns whose medians are 18, 33, 38
# and 52 -- a single >= 40 rule silently discards every normal FTR and eFG%
# row (feedback_one_sentinel_cap_across_scales).
_FF_MAX = {'to_o': 40.0, 'or_o': 70.0, 'ftr_o': 99.0,
           'efg_o': 80.0, 'efg_d': 80.0}


def _ff(ctx, key):
    """A four-factor value, or None when it is absent OR impossible.

    `key` is the full column name, e.g. 'home_to_o'.
    """
    v = _f(ctx.get(key))
    if v is None:
        return None
    cap = next((c for suffix, c in _FF_MAX.items() if key.endswith(suffix)),
               None)
    if cap is not None and (v <= 0.0 or v >= cap):
        return None
    return v


def sb_get(path, params=None):
    qs = '&'.join(f'{k}={v}' for k, v in (params or {}).items())
    url = f"{SUPABASE_URL}/rest/v1/{path}{'?' if qs else ''}{qs}"
    r = requests.get(url, headers=SB_READ, timeout=20)
    return r.json() if r.status_code == 200 else []


def load_templates():
    """NCAAB rules template falls back to NBA (both spread/total/ML markets +
    pace-based scoring). Cross-sport Jerry audit will unify later."""
    rows = sb_get('prompt_templates', {
        'name': 'in.(game_read_wrapper,game_read_universal,game_read_rules)',
        'is_active': 'is.true',
        'select': 'name,sport,template',
    })
    out = {(r['name'], r['sport']): r['template'] for r in rows}
    wrapper = out.get(('game_read_wrapper', 'ALL'))
    universal = out.get(('game_read_universal', 'ALL'))
    rules = out.get(('game_read_rules', 'NCAAB')) or out.get(('game_read_rules', 'NBA'))
    if not (wrapper and universal and rules):
        print(f'  ⚠ missing prompt_templates rows — have: {list(out.keys())}')
        return None
    return {'wrapper': wrapper, 'universal': universal, 'rules': rules}


def fetch_upcoming_games(only_game_ids=None):
    """ncaab_game_context rows for today + next 5 days (CBB is daily-cadence).

    == 2026-12-12 - limit=80 SILENTLY DROPPED THE TAIL OF A BIG SLATE ====
    The window is ordered by sweat_score desc and capped at 80. On a
    91-game Saturday the eleven LOWEST-scoring games therefore get no read
    written at all - not a stale read, none - and nothing said so; the log
    printed "upcoming games: 80" as though that were the slate.
    Found because Andy declared a play on one of them (Florida St. +6.5,
    sweat 45) and its badge stayed empty while the other eleven updated.
    A named game is now fetched by id, outside the ranked window, so a
    curated play can never be out of reach of its own read.
    """
    if only_game_ids:
        ids = ','.join('"%s"' % g for g in only_game_ids)
        url = (f'{SUPABASE_URL}/rest/v1/ncaab_game_context'
               f'?game_id=in.({ids})&select=*')
        r = requests.get(url, headers=SB_READ, timeout=20)
        return r.json() if r.status_code == 200 else []
    today = today_et()
    horizon = (datetime.now(timezone.utc) + timedelta(days=5) - timedelta(hours=4)).strftime('%Y-%m-%d')
    # PostgREST needs two separate operators, chain manually
    url = (f'{SUPABASE_URL}/rest/v1/ncaab_game_context'
           f'?game_date=gte.{today}&game_date=lte.{horizon}'
           f'&select=*&order=sweat_score.desc.nullslast&limit=80')
    r = requests.get(url, headers=SB_READ, timeout=20)
    rows = r.json() if r.status_code == 200 else []
    if isinstance(rows, list) and len(rows) >= 80:
        print('  ! the 80-row window is FULL - games below the 80th '
              'sweat_score get no read. Name them with --game-id.')
    return rows


def _build_casual_summary(ctx):
    """Lean 4-headline summary for the app's collapsed view."""
    headlines = []
    close_sp = _f(ctx.get('close_spread'))
    close_tot = _f(ctx.get('close_total'))
    proj_sp = _f(ctx.get('projected_spread'))
    proj_tot = _f(ctx.get('projected_total'))
    home = ctx.get('home_team') or 'Home'
    away = ctx.get('away_team') or 'Away'
    h_em = _f(ctx.get('home_adj_em'))
    a_em = _f(ctx.get('away_adj_em'))

    # adj_em gap (efficiency headline)
    if h_em is not None and a_em is not None:
        gap = h_em - a_em
        stronger = home if gap > 0 else away
        # 2026-10-30: source name scrubbed from user-facing prose (R72),
        # same rule as the Madden -> 'Sweat Stats' rebrand and the
        # feedback_tos_scrub_source_names convention. The METRIC is the
        # point, not whose feed it came from; column lineage (adj_em,
        # adj_de) stays untouched internally.
        headlines.append((6, f'✓ Efficiency ratings favor {stronger} by {abs(gap):.1f}'))

    # Model vs market gap (NCAAB: proj_spread positive=home fav, close_spread negative=home fav → edge = proj_sp + close_sp)
    if proj_sp is not None and close_sp is not None:
        edge = proj_sp + close_sp
        if abs(edge) >= 2:
            fav = home if edge > 0 else away
            headlines.append((7, f'⚡ Model likes {fav} by {abs(edge):.1f} more than market'))

    # Total lean
    if proj_tot is not None and close_tot is not None:
        tot_edge = proj_tot - close_tot
        if abs(tot_edge) >= 4:
            side = 'OVER' if tot_edge > 0 else 'UNDER'
            headlines.append((5, f'📈 Total leans {side} ({tot_edge:+.1f})'))

    # Primary play
    pp = ctx.get('primary_play') or {}
    if pp.get('label'):
        tier = pp.get('tier', 'PLAY')
        headlines.append((8, f'🎯 {tier}: {pp["label"]}'))

    # Market snapshot
    if close_sp is not None:
        # Display in casual: negative close_spread means home favored
        home_display = f'{home} {close_sp:+.1f}' if close_sp < 0 else f'{away} {-close_sp:+.1f}'
        headlines.append((3, f'📊 {home_display}, total {close_tot or "N/A"}'))

    headlines.sort(key=lambda x: -x[0])
    return {
        'headlines': [h[1] for h in headlines[:4]],
        'bottom_line': (pp.get('sub') if pp else 'Model tracking — no primary play yet'),
    }


def owner_overlay(game_date: str) -> dict:
    """{game_id: primary_play-shaped dict} for plays Andy declared himself.

    == 2026-12-12 - THE READ ARGUED AGAINST THE PUBLISHED CARD ==========
    ANDY: "All those plays i juts mention go on the sharp and the sweat
    card. Ensure game reads match them."

    On 12-12 six of his twelve plays had a game read calling the OTHER
    side, the POTD among them: the card said Boston University -4.5 and the
    read said Maine. The read is generated from `primary_play`, which still
    held the engine's pick.

    The obvious fix - write his play into primary_play - is CORRECTLY
    refused by the pick-lock trigger: his plays are published receipts, and
    restating a stored pick under a published receipt is the defect that
    lock exists to stop (20261206b). Measured on these very rows: 9 of 12
    PATCHes returned 200 and moved nothing. Its only hatch is a session
    setting PostgREST cannot send, by design.

    So the pick is overlaid HERE, in memory, for the one consumer that
    needs it. The locked column is never touched, the receipt stays the
    record, and the prose is GENERATED from his side rather than aligned
    afterwards - which is the trap audit_read_pick_consistency warns about:
    a badge rewritten over prose that still argues the other way moves the
    contradiction instead of removing it.
    """
    try:
        r = requests.get(
            f'{SUPABASE_URL}/rest/v1/public_receipts',
            headers=SB_READ,
            # 2026-12-29: was surface='eq.sweat_card'. log_owner_card writes
            # each declared play to BOTH sweat_card and sharp_card, so one
            # surface sufficed -- until the engine published the same (game,
            # market, side) first and the owner's sweat_card copy was
            # correctly deduped away. On 12-29 that left Andy's POTD, Florida
            # St. +2.5, with only a sharp_card receipt, so this lookup could
            # not see it and the read for the POTD itself would have argued
            # the engine's Florida St. +1.5 instead -- the exact badge-over-
            # contrary-prose contradiction the docstring above warns about.
            # Read both owner surfaces; the dedupe below prefers sweat_card.
            params={'game_date': f'eq.{game_date}', 'sport': 'eq.NCAAB',
                    'surface': 'in.(sweat_card,sharp_card)',
                    'select': 'game_id,surface,pick_label,market,pick_line,'
                              'pick_side,pick_odds,audit'},
            timeout=20)
        if r.status_code != 200:
            print(f'  ! owner overlay lookup HTTP {r.status_code} - '
                  f'falling back to primary_play')
            return {}
        rows = r.json()
    except Exception as ex:                                 # noqa: BLE001
        print(f'  ! owner overlay lookup failed ({ex}) - '
              f'falling back to primary_play')
        return {}
    out = {}
    for x in rows if isinstance(rows, list) else []:
        aud = x.get('audit') or {}
        if aud.get('captured_by') != 'log_owner_card':
            continue          # engine-written receipt, not a declared play
        gid = x.get('game_id')
        if not gid:
            continue
        # Both owner surfaces are read now, so the same play can arrive
        # twice with identical content. Prefer sweat_card so the result is
        # deterministic rather than row-order dependent.
        if gid in out and x.get('surface') != 'sweat_card':
            continue
        out[gid] = {
            'sub': aud.get('why'),
            'line': x.get('pick_line'),
            'side': x.get('pick_side'),
            'tier': 'COVERAGE',
            'type': str(x.get('market') or 'spread'),
            'label': x.get('pick_label'),
            '_owner': True,
            '_owner_price': x.get('pick_odds'),
            '_owner_books': aud.get('books'),
        }
    return out


_FORMS_CACHE: dict = {}


def _forms_for(date: str) -> dict:
    """Team form for `date`, built exactly the way the factor doc builds it.

    2026-12-29: Andy asked for the app's game read to present data the way
    the NCAAB factor doc does. Four of the doc's rows -- the home/road
    scoring splits, the records, the ATS-in-tonight's-role line and the
    over/under line -- are not columns at all; the doc rebuilds them from
    FINAL SCORES of games already played. So the read generator has to do
    the same, and it does it by calling the doc's own `build_forms` rather
    than reimplementing a walk over results: a second implementation of a
    prior-games-only window is exactly where a leak gets introduced.

    Cached per date because it is one scan of every result in the season
    and the loop below runs it once per game otherwise.
    """
    if date in _FORMS_CACHE:
        return _FORMS_CACHE[date]
    try:
        import build_game_snapshot_page as _DOC
        results = _DOC.page(
            'ncaab_game_results',
            [('select', 'game_id,game_date,season,home_team,away_team,'
                        'home_score,away_score,close_spread,close_total,'
                        'total_points')], key='game_id')
        season = ''
        for r in results:
            if str(r.get('game_date') or '') == date:
                season = str(r.get('season') or '')
                break
        if not season:
            seasons = [str(r.get('season') or '') for r in results
                       if str(r.get('game_date') or '') < date]
            season = max(seasons) if seasons else ''
        di = _DOC.di_teams(results, season)
        forms = _DOC.build_forms(results, date, season, di)
        print(f'  team form rebuilt from results: {len(forms)} team(s), '
              f'season {season or "?"}')
    except Exception as e:
        # A missing form set must not take the whole read down -- the
        # factor_view simply ships without the two form-fed sections.
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'factor_view will omit the form-fed sections')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


def build_struct(ctx, forms=None):
    home = ctx.get('home_team'); away = ctx.get('away_team')
    struct = {
        'matchup': f'{away} @ {home}',
        'game_id': ctx.get('game_id'),
        'commence_time': ctx.get('game_time_et'),
        'season': ctx.get('season'),
        'venue': ctx.get('venue'),
        'is_tournament': ctx.get('is_tournament'),
        'tournament_round': ctx.get('tournament_round'),
        'is_neutral_site': ctx.get('is_neutral_site'),
        'market': {
            'spread': _f(ctx.get('close_spread')),
            'open_spread': _f(ctx.get('open_spread')),
            'total': _f(ctx.get('close_total')),
            'open_total': _f(ctx.get('open_total')),
            'home_ml': ctx.get('home_ml_close'),
            'away_ml': ctx.get('away_ml_close'),
            'spread_convention': 'negative_close_spread_means_home_favored',
        },
        'model': {
            'projected_spread': _f(ctx.get('projected_spread')),
            'projected_total': _f(ctx.get('projected_total')),
            'projected_spread_convention': 'positive_projected_spread_means_home_wins_by_x',
            'model_pred_home_points': _f(ctx.get('model_pred_home_points')),
            'model_pred_away_points': _f(ctx.get('model_pred_away_points')),
            'adj_em_gap': _f(ctx.get('adj_em_gap')),
            'pace_avg': _f(ctx.get('pace_avg')),
        },
        'efficiency': {
            'home': {
                'adj_em': _f(ctx.get('home_adj_em')),
                'adj_oe': _f(ctx.get('home_adj_oe')),
                'adj_de': _f(ctx.get('home_adj_de')),
                'tempo':  _f(ctx.get('home_tempo')),
                'efg_o':  _ff(ctx, 'home_efg_o'),
                'efg_d':  _ff(ctx, 'home_efg_d'),
                'to_o':   _ff(ctx, 'home_to_o'),
                'or_o':   _ff(ctx, 'home_or_o'),
                'ftr_o':  _ff(ctx, 'home_ftr_o'),
            },
            'away': {
                'adj_em': _f(ctx.get('away_adj_em')),
                'adj_oe': _f(ctx.get('away_adj_oe')),
                'adj_de': _f(ctx.get('away_adj_de')),
                'tempo':  _f(ctx.get('away_tempo')),
                'efg_o':  _ff(ctx, 'away_efg_o'),
                'efg_d':  _ff(ctx, 'away_efg_d'),
                'to_o':   _ff(ctx, 'away_to_o'),
                'or_o':   _ff(ctx, 'away_or_o'),
                'ftr_o':  _ff(ctx, 'away_ftr_o'),
            },
        },
        'situational': {
            'home_days_rest': ctx.get('home_days_rest'),
            'away_days_rest': ctx.get('away_days_rest'),
            'home_record': ctx.get('home_record'),
            'away_record': ctx.get('away_record'),
            'home_l10': ctx.get('home_l10'),
            'away_l10': ctx.get('away_l10'),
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
        'meta': {
            'game_date': today_et(),
            'game_has_not_been_played': True,
            'generated_at': datetime.now(timezone.utc).isoformat(),
            'sport': 'NCAAB',
        },
    }
    struct['casual_summary'] = _build_casual_summary(ctx)
    # ── 2026-12-29 · THE DOC'S PRESENTATION, AS DATA ──────────────────
    # `factor_view` is the NCAAB factor doc's own section/row layout plus
    # the engine and lens blocks the doc does not carry. The app renders
    # this instead of its old label/value list.
    # test_ncaab_factor_view_matches_doc.py asserts, against the BUILT doc,
    # that every row and every `better` call here equals the doc's.
    try:
        import ncaab_factor_view as _FV
        from build_game_snapshot_page import Form as _Form
        _forms = forms if forms is not None else {}
        _fa = _forms.get(ctx.get('away_team'), _Form())
        _fh = _forms.get(ctx.get('home_team'), _Form())
        struct['factor_view'] = _FV.build_view(ctx, _fa, _fh)
    except Exception as e:
        print(f'  ⚠ factor_view not built for {ctx.get("game_id")}: '
              f'{type(e).__name__}: {e}')

    return struct


def render_prompt(templates, struct):
    ss = struct['sweat'].get('score')
    tier = struct['sweat'].get('tier') or '—'
    # R72: no source name in user-facing prose.
    confidence_tier = f'{tier} — sweat {ss}/100 (efficiency + four-factors lens)'
    context_block = (
        'NCAAB GAME CONTEXT (authoritative — analyze this, do not search for scores):\n'
        + json.dumps(struct, indent=2, default=str)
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
        .replace('{sport}', 'NCAAB')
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
    if not ANTHROPIC_API_KEY:
        return None
    # 2026-09-29: routed through anthropic_guard — fatal vs transient, and the
    # provider seam. NCAAB season opens in November with zero graded history,
    # so a silent LLM failure here would ship a brand-new sport with blank reads.
    from anthropic_guard import call as _llm_call, FatalLLMError
    try:
        return _llm_call(prompt, model=MODEL, max_tokens=800,
                         timeout=30, label='ncaab_game_reads')
    except FatalLLMError:
        raise
    except Exception as e:
        print(f'  ⚠ claude call failed: {e}')
        return None


def write_cache(game_id: str, sport: str, narrative: str, struct: dict) -> bool:
    cache_key = f'game_read_{game_id}_{today_et()}'
    payload = {
        'cache_key': cache_key,
        'game_id': game_id,
        'sport': sport,
        'narrative': narrative or '',
        'data': struct,
        'fetched_at': datetime.now(timezone.utc).isoformat(),
    }
    r = requests.post(
        # 2026-08-23: fixed on_conflict from cache_key to game_id,sport
        f'{SUPABASE_URL}/rest/v1/jerry_cache?on_conflict=game_id,sport',
        headers=SB_WRITE, json=payload, timeout=15,
    )
    return r.status_code in (200, 201, 204)


def _has_started(ctx: dict) -> bool:
    """True when this game's scheduled tip is already behind us.

    == 2026-11-06 . A REGENERATED READ ON A PLAYED GAME RESTATES HISTORY ==
    `--force` rewrote every read in the 5-day horizon, including games
    already in progress or finished. A published read is a record of what
    we said before the game, so regenerating it after tip-off restates it
    -- the same defect found the same day in ncaab_resolve_primary_play,
    which also had no started-game guard. At 19:16 ET on 11-06, 27 of 59
    games had already tipped.

    `game_time_et` is named ET and HOLDS A UTC TIMESTAMP (verified on the
    11-06 slate: 21:00:00..03:30:00 for a 4pm-10:30pm ET card), so it is
    compared against utcnow and never localised. An unknown tip counts as
    NOT started: regenerating a forward read is harmless, restating a
    played one is not.
    """
    raw = ctx.get('game_time_et')
    if not raw:
        return False
    try:
        ts = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts <= datetime.now(timezone.utc)


def run(force: bool = False, limit: Optional[int] = None,
        only_game_ids: Optional[list] = None) -> None:
    print(f'=== NCAAB game reads · {today_et()} ===')
    templates = load_templates()
    if not templates:
        print('  ✗ templates unavailable — abort (populate prompt_templates table first)')
        return
    games = fetch_upcoming_games(only_game_ids)
    print(f'  upcoming games: {len(games)}')
    if not games:
        print('  (offseason or no ncaab_game_context rows yet)'); return
    if only_game_ids:
        want = set(only_game_ids)
        games = [g for g in games if g.get('game_id') in want]
        missing = want - {g.get('game_id') for g in games}
        print(f'  scoped to {len(games)} of {len(want)} requested game(s)')
        if missing:
            print(f'  ! not on the upcoming slate (tipped, or no context '
                  f'row): {sorted(missing)}')
    # The owner's declared play outranks the engine's for every game he
    # curated. Keyed by game_id and applied before build_struct, so BOTH
    # the prompt and the casual summary see one and the same pick.
    _dates = {str(g.get('game_date'))[:10] for g in games
              if g.get('game_date')}
    _ov = {}
    for _d in sorted(_dates):
        _ov.update(owner_overlay(_d))
    _hit = 0
    for g in games:
        o = _ov.get(g.get('game_id'))
        if not o:
            continue
        o = dict(o)
        _was = (g.get('primary_play') or {}).get('label')
        # == 2026-12-12 - SWAPPING THE PICK LEFT THE PROSE ARGUING BACK ==
        # Overriding primary_play alone fixed the badge and produced an
        # incoherent write-up, because the REST of the context still holds
        # the engine's model edge. The POTD read came out as "Boston
        # University's rebounding edge ... flip the model 4.5 points
        # Maine's way against the 5.5 spread" under a badge saying Boston
        # University -4.5. That is the same contradiction one layer down.
        #
        # The model's disagreement is REAL and must not be hidden, so it is
        # reframed rather than dropped: argue the declared side, and carry
        # the engine's objection as the stated risk. An owner card that
        # disagrees with the engine is the normal case, not an error --
        # the engine's own NCAAB spread read runs below break-even.
        # The framing goes on EVERY owner play, not only the ones that
        # displace a different engine label. The weak branch cost us one:
        # Florida St. had no engine pick to displace, so the read was left
        # to adjudicate and came back "Pass on the declared +6.5" under a
        # badge reading Florida St. +6.5 - the exact badge-over-declining-
        # prose defect audit_read_pick_consistency was written to catch.
        # A read explains a PUBLISHED play; it does not re-decide it. The
        # counter-case is still printed, as the risk.
        _frame = (f"OWNER-DECLARED PLAY (Andy): {o.get('label')} at "
                  f"{o.get('_owner_price')}. This play is already PUBLISHED "
                  f"- make the case for THIS side and do NOT advise passing "
                  f"or taking the other side. State the strongest "
                  f"counter-argument as the RISK, honestly, but never as "
                  f"the lean. ")
        if _was and _was != o.get('label'):
            o['_engine_wants'] = _was
            _frame += (f"The engine disagrees and wants {_was}; that is the "
                       f"risk to state. Never present the model's edge as "
                       f"if it were our pick. ")
            print(f"  owner play overrides the read on "
                  f"{g.get('away_team')} @ {g.get('home_team')}: "
                  f"{_was!r} -> {o.get('label')!r}")
        o['sub'] = _frame + (o.get('sub') or '')
        g['primary_play'] = o
        _hit += 1
    if _ov:
        print(f'  owner-declared plays applied: {_hit} of {len(_ov)} found')
    if limit: games = games[:limit]

    written = 0; skipped = 0; started = 0
    for ctx in games:
        # A read published before tip is a historical record. See _has_started.
        if _has_started(ctx):
            started += 1
            continue
        struct = build_struct(ctx, _forms_for(str(ctx.get('game_date') or '')))
        prompt = render_prompt(templates, struct)
        narrative = call_claude(prompt)
        if narrative is None:
            print(f'  ✗ claude failed for {ctx.get("game_id")}'); skipped += 1; continue
        # 2026-08-25 case fix: was 'ncaab' (lowercase) — app queries
        # jerry_cache by sport='NCAAB' (uppercase per sport_registry).
        # Existing lowercase rows in DB need one-time UPDATE to match.
        ok = write_cache(ctx['game_id'], 'NCAAB', narrative, struct)
        if ok:
            written += 1
        else:
            skipped += 1

        # 2026-08-25 Phase 2 dual-write. Structured pick to jerry_reads.
        # 2026-09-08 GAME_DATE FIX: same fix as generate_ncaaf_game_reads —
        # use ctx.game_date (game's actual scheduled date) not today_et()
        # (run date). Prevents jerry_reads rows from stamping the day the
        # generator ran instead of the day the game plays. Grader looks up
        # by actual game date; if we stamp today, grader misses everything
        # generated ahead of the game day. See project_ncaaf_grading_gap_908.
        parsed = parse_synthesis(narrative)
        if parsed.get('short_read'):
            gd = ctx.get('game_date') or today_et()
            upsert_jerry_read(
                sport='NCAAB', game_id=ctx['game_id'], game_date=gd,
                struct=struct, parsed=parsed, narrative=narrative,
                prompt_version='ncaab_game_read_v2_2026-08-25',
            )

    if started:
        print(f'  · {started} game(s) already tipped — read left as published')
    print(f'\n✓ wrote {written} · skipped {skipped}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--game-id', action='append', default=None,
                    help='regenerate only these game_id(s); repeatable. '
                         'Without it EVERY upcoming game is regenerated, '
                         'which is one Claude call each.')
    args = ap.parse_args()
    run(force=args.force, limit=args.limit, only_game_ids=args.game_id)


if __name__ == '__main__':
    try:
        from season_gate import season_gate_or_exit
        season_gate_or_exit('NCAAB')
    except ImportError:
        pass
    main()
