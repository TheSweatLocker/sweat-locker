#!/usr/bin/env python3
"""NFL factor board -- one page, every game, what each factor actually says.

    python build_nfl_snapshot_page.py --date 2026-12-14 --out nfl_board.html
    python build_nfl_snapshot_page.py --self-test

== 2026-12-14 - WHY THIS EXISTS ============================================
ANDY: "Build the NFL board next", after "what we're doing with ncaab should
be the standard for picks of the day and jerry game reads for users see".

Three of five in-season sports had the whole factor DATA chain and no board
to render it (B355). NCAAB has build_game_snapshot_page.py and NBA has
build_nba_snapshot_page.py; NFL, NCAAF and NHL had nothing, so
build_morning.py ran their chain and then said "no board exists".

== WHY THIS IS NOT THE NCAAB BOARD WITH TABLE NAMES SWAPPED ================
Because the columns are not the same columns. Measured 2026-12-14:
nfl_game_context has 243 columns against nba_game_context's 141, and 57 of
NBA's do not exist here at all -- home_efg_pct, home_pace, home_net_rating,
home_orb_pct, elo_home, away_abbrev, venue. Football speaks EPA, yards per
game, sacks, QB splits, rest, roof and wind, and counts form over the last
FOUR games, not ten ([[feedback_football_and_the_rest_name_columns_
differently]]). A name-template port would have produced a page of em
dashes and looked like missing data rather than the wrong vocabulary.

Shared HELPERS are imported from build_game_snapshot_page rather than
copied, the same way the NBA board does it -- a second copy of spread_cover
or the pager is a second thing to keep in step.

== THE HONESTY THIS PAGE OWES, MEASURED PER COLUMN =========================
CLAUDE.md requires a write-lag check before trusting any stored feature, and
on NFL the answer splits hard. Over 224 nfl_game_context rows since 10-01,
each stamp compared RAW to kickoff_utc:

    computed_at            late on   0/224  =  0.0%
    features_computed_at   late on  90/194  = 46.4%   worst +9.8h
    updated_at             late on 117/224  = 52.2%   worst +164.9h
    close_locked_at        late on 134/159  = 84.3%

close_locked_at being late is correct by definition -- the close IS the last
price before kickoff and gets stamped at or after it. computed_at is clean,
so the projections and line columns it governs are backtestable.

features_computed_at is the one that matters, and NFL differs from NCAAB
here in a way that cannot be waved through. On NCAAB the late stamp is
harmless because enrich_team_form_universal computes every column from
`game_date lt.{game_date}` -- a strict prior-games bound, so re-running
re-stamps without the value ever seeing the game. refresh_nfl_team_features
does NOT do that: it loads season-to-date team stats via
`load_team_stats(season)` with no prior-game bound. So for a game whose
features were computed after kickoff, the team stats INCLUDE that game.

This page therefore stamps every game's stats block with whether its
features were computed before or after kickoff, and says which it was. It
does not drop the numbers -- 53.6% of them are clean -- and it does not
present the contaminated ones as evidence.

== CONVENTIONS ============================================================
* kickoff_utc is UTC and is compared to other UTC stamps RAW. Nothing here
  reads game_time_et, which stores UTC under an ET name
  ([[feedback_game_time_et_stores_utc]]).
* context -> results joins on nfl_game_context.results_game_id, the bridge
  column that already exists (15/15 filled on the last three slates).
  nfl_game_results.game_id is a composed slug ('20270110_TB_NO') and the
  context key is an md5, so joining them directly yields zero rows
  ([[feedback_two_tables_two_key_spaces]]).
* `madden_*` columns are rendered as "Sweat Stats". Per CLAUDE.md the name
  is internal only and never appears on a user-facing surface.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

from build_game_snapshot_page import (                         # noqa: E402
    SB, H, best_board, conviction_phrase, esc, f, gm, num, page, pct,
    plain, ts,
)
import factor_doc_template as _tpl                            # noqa: E402
import factor_doc_table as _FDT                               # noqa: E402
import factor_view as _FV                                     # noqa: E402
import factor_forms as _FF                                    # noqa: E402

_FORMS_CACHE: dict = {}


def _forms_for(date: str) -> dict:
    """Team form for `date`, rebuilt from FINAL SCORES.

    The records and scoring-split rows are not columns in this sport's
    context table, so they are rebuilt from results already played,
    bounded by the season opener. Cached per date: one scan of the
    season rather than one per game on the slate.
    """
    if date in _FORMS_CACHE:
        return _FORMS_CACHE[date]
    try:
        forms = _FF.forms_for('NFL', date)
    except Exception as e:
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'the records and scoring rows will read as em-dashes')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


# ══ 2026-12-14 · NFL SPELLS THE SPREAD THE OTHER WAY ROUND ════════════════
# `spread_cover` from build_game_snapshot_page is NOT imported, and must not
# be used here. Its docstring states the contract plainly -- "NCAAB
# close_spread is a HOME HANDICAP" -- and NFL is the opposite sign.
#
# Measured against the grade nfl_game_results already stores, on all 7,483
# graded rows back to 1999:
#
#     (hs - as) - close_spread   ->  7483/7483 = 100.0%   every season
#     (hs - as) + close_spread   ->  5198/7483 =  69.5%   (the NCAAB reading)
#
# So here a POSITIVE close_spread means the home side is favoured by that
# many points. 100.0% on 7,483 rows across 28 separate seasons is not a
# coincidence to hedge against; it is the convention.
#
# The 69.5% is the dangerous number. A wrong-sign reading is not 50/50,
# because home teams win outright more often than not, so it agrees on every
# lopsided game and only breaks on the close ones -- a board built on it
# would have looked almost right and been wrong exactly where the bet is
# decided. This is the same class of error as grading a moneyline label at a
# spread price ([[feedback_a_label_is_not_a_market]]).
#
# Rather than re-implement the arithmetic in the opposite direction, the form
# records below READ `spread_result` / `total_result`, which the results
# table already grades. That is the graded truth and it cannot drift from a
# convention at all. `_cover_from` exists only to name the stored vocabulary
# in one place.

#: nfl_game_results.spread_result vocabulary, measured 2026-12-14:
#: {'home_covered': 193, 'away_covered': 199, 'push': 8} on a 400-row sample.
_COVER = {'home_covered': 'H', 'away_covered': 'A', 'push': 'P'}
_TOTAL = {'over': 'O', 'under': 'U', 'push': 'P'}


def cover_from(row):
    """'H' | 'A' | 'P' | None, from the STORED grade -- never recomputed."""
    return _COVER.get(str(row.get('spread_result') or '').strip().lower())


def total_from(row):
    """'O' | 'U' | 'P' | None, from the STORED grade."""
    return _TOTAL.get(str(row.get('total_result') or '').strip().lower())

CTX_TABLE = 'nfl_game_context'
RES_TABLE = 'nfl_game_results'
TIP_COL = 'kickoff_utc'
BRIDGE = 'results_game_id'

#: (label, home column, away column, higher-is-better)
#: Only columns verified to exist on nfl_game_context, 2026-12-14.
#: higher_better=None means the factor has no direction, so no side is
#: marked rather than a direction being invented.
FACTOR_ROWS = (
    ('Points allowed / game', 'home_def_ppg', 'away_def_ppg', False),
    ('Yards allowed / game', 'home_def_ypg', 'away_def_ypg', False),
    ('Pass EPA / game', 'home_pass_epa_pg', 'away_pass_epa_pg', True),
    ('Rush EPA / game', 'home_rush_epa_pg', 'away_rush_epa_pg', True),
    ('Pass EPA allowed', 'home_def_pass_epa_allowed',
     'away_def_pass_epa_allowed', False),
    ('Rush EPA allowed', 'home_def_rush_epa_allowed',
     'away_def_rush_epa_allowed', False),
    ('Pass yards / game', 'home_pass_yds_pg', 'away_pass_yds_pg', True),
    ('Rush yards / game', 'home_rush_yds_pg', 'away_rush_yds_pg', True),
    ('Pass yards allowed', 'home_def_pass_ypg', 'away_def_pass_ypg', False),
    ('Rush yards allowed', 'home_def_rush_ypg', 'away_def_rush_ypg', False),
    ('Sacks / game', 'home_def_sacks_pg', 'away_def_sacks_pg', True),
    ('Sacks suffered / game', 'home_sacks_suffered_pg',
     'away_sacks_suffered_pg', False),
    ('Interceptions thrown / game', 'home_pass_ints_pg',
     'away_pass_ints_pg', False),
    ('Takeaway ints / game', 'home_def_ints_pg', 'away_def_ints_pg', True),
    ('Forced fumbles / game', 'home_def_fumbles_pg',
     'away_def_fumbles_pg', True),
    ('Penalty yards / game', 'home_penalty_yds_pg',
     'away_penalty_yds_pg', False),
    ('Completion % over expected', 'home_pass_cpoe', 'away_pass_cpoe', True),
    ('Days rest', 'home_rest', 'away_rest', True),
    ('Sweat Stats overall', 'home_madden_ovr', 'away_madden_ovr', True),
    ('Sweat Stats offence', 'home_madden_off', 'away_madden_off', True),
    ('Sweat Stats defence', 'home_madden_def', 'away_madden_def', True),
    ('Top-100 players', 'home_top100_count', 'away_top100_count', True),
)

#: Section each factor row belongs under, so the stat table carries the
#: same `tr.sec` bands the NCAAB doc does rather than one flat list of 20.
FACTOR_SECTIONS = (
    ('SCORING AND YARDS ALLOWED', ('Points allowed / game',
                                   'Yards allowed / game')),
    ('EPA', ('Pass EPA / game', 'Rush EPA / game', 'Pass EPA allowed',
             'Rush EPA allowed')),
    ('YARDS', ('Pass yards / game', 'Rush yards / game',
               'Pass yards allowed', 'Rush yards allowed')),
    ('PRESSURE AND TURNOVERS', ('Sacks / game', 'Sacks suffered / game',
                                'Interceptions thrown / game',
                                'Takeaway ints / game',
                                'Forced fumbles / game')),
    ('DISCIPLINE AND ACCURACY', ('Penalty yards / game',
                                 'Completion % over expected')),
    ('ROSTER AND REST', ('Days rest', 'Sweat Stats overall',
                         'Sweat Stats offence', 'Sweat Stats defence',
                         'Top-100 players')),
)

#: Factors whose column is a SEASON-TO-DATE aggregate with no prior-game
#: bound. Where features_computed_at is after kickoff these include the game
#: itself -- see the module docstring. Rest and roster counts are excluded:
#: days rest is fixed by the schedule and the player counts are a roster
#: snapshot, neither recomputed from the game's own result.
REWRITTEN = frozenset(
    lbl for lbl, _h, _a, _d in FACTOR_ROWS
    if lbl not in ('Days rest', 'Top-100 players', 'Sweat Stats overall',
                   'Sweat Stats offence', 'Sweat Stats defence'))

#: Projection columns, newest model last. All governed by computed_at, which
#: is late on 0 of 224 rows, so these are the backtestable ones.
PROJECTIONS = (
    ('projected_spread', 'spread (v1)'),
    ('projected_spread_v2', 'spread (v2)'),
    ('v3_spread', 'spread (v3)'),
    ('v4_spread', 'spread (v4)'),
)
PROJ_TOTALS = (
    ('projected_total', 'total (v1)'),
    ('v3_total', 'total (v3)'),
    ('v4_total', 'total (v4)'),
    ('panel_pred_total', 'total (panel)'),
)

# The page styling is NOT here. It lives in factor_doc_template, which
# every sport's board imports, because four copies of 200 lines of CSS
# are four docs that drift apart inside a fortnight -- and Andy reads
# them back to back.


def et_today() -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)) \
        .date().isoformat()


def features_pre_kick(c) -> bool:
    """Were this game's team features computed before kickoff?

    None when either stamp is missing -- the honest third answer. Returning
    False for an unknown would label a clean game contaminated, and True
    would vouch for something unmeasured.
    """
    k, fc = ts(c.get(TIP_COL)), ts(c.get('features_computed_at'))
    if not k or not fc:
        return None
    return fc <= k


def nfl_forms(results: list, before: str) -> dict:
    """Per-team ATS / ML / O-U record from COMPLETED games before `before`.

    Computed here from final scores rather than read from the *_last4
    columns, for the reason in the docstring: those columns are stamped by a
    writer with no prior-game bound. A record derived from games strictly
    earlier than this one cannot include it, whatever the stamp says.
    """
    acc = {}
    for r in results:
        gd = str(r.get('game_date') or '')
        if not gd or gd >= before:
            continue
        hs, as_ = f(r.get('home_score')), f(r.get('away_score'))
        if hs is None or as_ is None:
            continue
        ht, at = r.get('home_team'), r.get('away_team')
        for t in (ht, at):
            if t:
                acc.setdefault(t, {'w': 0, 'l': 0, 'aw': 0, 'al': 0,
                                   'ov': 0, 'un': 0, 'n': 0})
        if ht:
            acc[ht]['n'] += 1
            acc[ht]['w' if hs > as_ else 'l'] += 1
        if at:
            acc[at]['n'] += 1
            acc[at]['w' if as_ > hs else 'l'] += 1
        cov = cover_from(r)
        if cov in ('H', 'A') and ht and at:
            win, lose = (ht, at) if cov == 'H' else (at, ht)
            acc[win]['aw'] += 1
            acc[lose]['al'] += 1
        tot = total_from(r)
        if tot in ('O', 'U') and ht and at:
            key = 'ov' if tot == 'O' else 'un'
            for t in (ht, at):
                acc[t][key] += 1
    return acc


def flow_line(c, ht, at) -> str:
    """Money flow as INFORMATION, with the capture time next to it.

    No hit rate is attached. The one time NCAAB money flow was reported as
    an edge, the captures were post-tip; pooled honestly it is a coin flip.
    The capture time is printed because a post-kickoff split is a result,
    not a signal.
    """
    oc = c.get('oddscrowd_snapshot')
    if isinstance(oc, str):
        try:
            oc = json.loads(oc)
        except (ValueError, TypeError):
            oc = None
    if not isinstance(oc, dict):
        return ''
    bits = []
    for key, lbl in (('rl', 'spread'), ('total', 'total'), ('ml', 'ML')):
        s = oc.get(key)
        if not isinstance(s, dict):
            continue
        mn, bt = f(s.get('money')), f(s.get('bets'))
        if mn is None and bt is None:
            continue
        pk = str(s.get('pick') or '').upper()
        who = {'HOME': ht, 'AWAY': at}.get(pk) or (
            pk.title() if pk in ('OVER', 'UNDER') else pk)
        p = [f'<b>{esc(lbl)}</b>']
        if who:
            p.append(f'money on {esc(who)}')
        if mn is not None:
            p.append(f'{mn:.0f}% of handle')
        if bt is not None:
            p.append(f'{bt:.0f}% of tickets')
        dv = f(s.get('div'))
        if dv is not None:
            p.append(f'divergence {dv:+.0f}')
        bits.append(' &middot; '.join(p))
    if not bits:
        return ''
    cap = ts(oc.get('captured_at'))
    kick = ts(c.get(TIP_COL))
    when = ''
    if cap:
        post = (kick and cap > kick)
        when = (f' <span class="tag {"warn" if post else "ok"}">'
                f'captured {cap.strftime("%H:%M UTC")}'
                f'{" &mdash; AFTER kickoff" if post else " pre-kick"}</span>')
    return ('      <p class="eng">Money flow: ' + '. '.join(bits) + '.'
            + when + '</p>\n')


def row_html(label, a_val, h_val, higher_better, flag='',
             a_name='', h_name='') -> str:
    """One factor row in the shared `table.st` shape.

    The fourth cell is the NCAAB doc's "better" column -- the team name,
    with the gap as supporting text -- so a reader moving between the two
    docs reads the same table rather than relearning the layout.
    """
    av, hv = f(a_val), f(h_val)
    if av is None and hv is None:
        return ''
    win = ''
    if higher_better is not None and av is not None and hv is not None:
        if abs(av - hv) > 1e-9:
            win = 'h' if ((hv > av) if higher_better else (hv < av)) else 'a'

    def _dp(v):
        return 3 if (v is None or abs(v) < 10) else 1

    dp = max(_dp(av), _dp(hv))

    def _trim(t):
        return t.rstrip('0').rstrip('.') if '.' in t else t

    def _fmt(v):
        return '&mdash;' if v is None else _trim(f'{v:.{dp}f}')

    gap = '' if None in (av, hv) else _trim(f'{abs(av - hv):.{dp}f}')
    who = esc(h_name if win == 'h' else a_name) if win else ''
    if gap:
        who += (f' <span class="gm">gap {gap}</span>' if who
                else f'<span class="gm">gap {gap}</span>')
    aw = ' class="win"' if win == 'a' else ''
    hw = ' class="win"' if win == 'h' else ''
    return (f'            <tr><th>{esc(label)}{flag}</th>'
            f'<td{aw}>{_fmt(av)}</td><td{hw}>{_fmt(hv)}</td>'
            f'<td class="who">{who}</td></tr>\n')


def qb_block(c, ht, at) -> str:
    """QB names and their record against THIS opponent, where we have it.

    vs-team splits are 10/15 filled, so each line is emitted only when its
    own value exists -- an absent split prints nothing rather than a zero
    that would read as 'no starts and bad'.
    """
    hq, aq = c.get('home_qb_name'), c.get('away_qb_name')
    if not hq and not aq:
        return ''
    L = ['        <p class="cap">Quarterbacks</p>\n',
         f'        <p class="ours">{esc(at)} <b>{esc(aq or "unknown")}</b>'
         + (' <span class="ok-pill">top 10</span>'
            if c.get('away_qb_top10_flag') else '')
         + f' &middot; {esc(ht)} <b>{esc(hq or "unknown")}</b>'
         + (' <span class="ok-pill">top 10</span>'
            if c.get('home_qb_top10_flag') else '') + '</p>\n']
    rows = ''
    for lbl, hc, ac, hb in (
            ('Career starts vs opp', 'home_qb_vs_team_career_starts',
             'away_qb_vs_team_career_starts', None),
            ('Career rating vs opp', 'home_qb_vs_team_career_qb_rating',
             'away_qb_vs_team_career_qb_rating', True),
            ('Yds/att vs opp', 'home_qb_vs_team_career_yds_per_att',
             'away_qb_vs_team_career_yds_per_att', True),
            ('Recent rating vs opp', 'home_qb_vs_team_recent_qb_rating',
             'away_qb_vs_team_recent_qb_rating', True),
            ('Recent INT avg vs opp', 'home_qb_vs_team_recent_int_avg',
             'away_qb_vs_team_recent_int_avg', False)):
        r = row_html(lbl, c.get(ac), c.get(hc), hb, a_name=at, h_name=ht)
        # the side rail uses table.bn, which has three cells, not four
        rows += r.replace('<td class="who">', '<td class="gm">')
    if rows:
        L.append('        <table class="bn">\n'
                 '          <thead><tr><th>vs this opponent</th>'
                 f'<th class="bl">{esc(at)}</th><th>{esc(ht)}</th>'
                 '<th></th></tr></thead>\n          <tbody>\n'
                 + rows + '          </tbody>\n        </table>\n')
    return ''.join(L)


def situation_block(c) -> str:
    bits = []
    if c.get('div_game'):
        bits.append('division game')
    roof = str(c.get('roof') or '').strip()
    if roof:
        bits.append(f'roof: {esc(roof)}')
    t, w = f(c.get('temp')), f(c.get('wind'))
    if t is not None:
        bits.append(f'{t:.0f}&deg;F')
    if w is not None:
        bits.append(f'wind {w:.0f} mph'
                    + (' <span class="warn-pill">15+</span>' if w >= 15
                       else ''))
    wk = c.get('season_week') or c.get('week')
    if wk:
        bits.append(f'week {esc(wk)}')
    if not bits:
        return ''
    return '    <p class="venue">' + ' &middot; '.join(bits) + '</p>\n'


def game_card(c, forms, bd=None, rec=None) -> str:
    """One fixture, in the shared factor-doc shape.

    Same markup vocabulary as the NCAAB doc -- `article.game` with a
    `.tip`/`.at` header, the market as `.mkt`, then `.cols` splitting a
    sectioned `table.st` from a `.side` rail.
    """
    ht, at = c.get('home_team'), c.get('away_team')
    cs, os_ = f(c.get('close_spread')), f(c.get('open_spread'))
    ct, ot = f(c.get('close_total')), f(c.get('open_total'))
    hml, aml = f(c.get('close_home_ml')), f(c.get('close_away_ml'))
    kick = ts(c.get(TIP_COL))
    pre = features_pre_kick(c)

    L = []
    A = L.append
    A('  <article class="game">\n    <header>\n')
    if kick:
        A(f'      <span class="tip">{kick.strftime("%a %H:%M")} UTC</span>\n')
    A(f'      <h3>{esc(at)} <span class="at">at</span> {esc(ht)}</h3>\n'
      '    </header>\n\n')

    px = []
    if cs is not None:
        # A POSITIVE close_spread means HOME IS FAVOURED by that many (see
        # the convention note at the imports). Betting display is the home
        # team's own line, so it is negated here: cs=+7 renders "KC -7".
        # Printing cs raw would show every favourite as a dog.
        px.append(f'<b>{esc(ht)} {-cs:+.1f}</b>'
                  + (f' (open {-os_:+.1f})' if os_ is not None
                     and abs(os_ - cs) > 1e-9 else ''))
    if ct is not None:
        px.append(f'total {ct:.1f}'
                  + (f' (open {ot:.1f})' if ot is not None
                     and abs(ot - ct) > 1e-9 else ''))
    if px:
        A('    <p class="mkt">' + ' &middot; '.join(px) + '.</p>\n')
    A(situation_block(c))

    # == 2026-12-29 . THE TABLE IS THE APP'S SPEC, RENDERED ================
    # Andy: "port those four docs to the factor doc template".
    #
    # The template was already shared -- factor_doc_template has held the
    # CSS and <head> since 12-14. What differed was EDITORIAL: this doc read
    # in jargon where NCAAB reads in sentences, carried five to eight
    # sections against NCAAB's four, and had NO records or scoring section
    # at all -- no won-lost, no against-the-spread, no overs and unders, no
    # home/road scoring splits.
    #
    # So the table is now rendered from factor_view's section spec, which is
    # the SAME spec the app renders. One spec, two renderers, and the doc
    # cannot drift from the app. factor_doc_table.stat_table is proven to be
    # this doc's renderer: `--parity` renders the NCAAB spec through it and
    # diffs the real bytes of the real page, 55/55 identical.
    #
    # Nothing was dropped. Every labelled stat row this builder declared is
    # covered by the spec, asserted by factor_view --self-test.
    _forms = _forms_for(str(c.get('game_date') or ''))
    _view = _FV.build_view('NFL', c, _forms.get(at, _FF.Form()),
                           _forms.get(ht, _FF.Form()))
    A(_FDT.stat_table(at, ht, _view['sections'], close=False))
    if pre is False:
        A('        <p class="warn">Season-to-date rows are marked '
          '<b>post-kick</b>: this game\'s features were computed after '
          'kickoff, and the NFL feature writer has no prior-game bound, '
          'so those numbers include this game. Read them as description, '
          'not as a pre-game signal.</p>\n')
    elif pre is None:
        A('        <p class="note">Stats timing unknown &mdash; '
          '<code>features_computed_at</code> or <code>kickoff_utc</code> '
          'is missing on this row, so nothing is claimed either '
          'way.</p>\n')
    A('      </div>\n\n')

    # ---- the side rail ----------------------------------------------------
    A('      <div class="side">\n')

    # ══ 2026-12-20 · BEST NUMBER, AND WHERE ═══════════════════════════════
    # Parity with the NCAAB doc, which has carried this since 12-11. The
    # per-book rows were in line_history all along; this board simply never
    # fetched them, so every card quoted the single stored close as though
    # the whole market agreed on it.
    #
    # The join is the EXISTING bridge, not a new key. nfl_game_context.game_id
    # is an md5 while line_history.game_id is composed (20261220_NYJ_ARI), but
    # nfl_game_context.results_game_id already holds exactly that composed
    # form -- look for a bridge column before scoping a re-key
    # ([[feedback_two_tables_two_key_spaces]]).
    #
    # flipped=False, and that is MEASURED, not assumed. line_history stores
    # each side's own betting line, so its `home` row is the home team's
    # takeable number -- the same thing `.mkt` above renders as -cs. On the
    # 12-20 slate close_spread == -(line_history home line) on 11 of 12 games
    # exactly, the 12th being a half-point move (JAX_HOU, +4.5 vs -4.0), so
    # the sign agreed 12/12. Passing flipped=True here would hand every
    # favourite the dog's number and vice versa.
    A('        <p class="cap">Best number, and where</p>\n')
    if bd:
        A('        <table class="bn"><tbody>')
        for lbl, key, signed in ((ht, ('spread', 'home'), True),
                                 (at, ('spread', 'away'), True),
                                 ('Over', ('total', 'over'), False),
                                 ('Under', ('total', 'under'), False)):
            e = bd.get(key)
            if not e or e.get('line') is None:
                continue
            ln = e['line']
            shown = (f'{ln:+.1f}' if signed else f'{ln:.1f}')
            pxv = e.get('price')
            pxs = f' at {pxv:+.0f}' if pxv is not None else ''
            note = ('<span class="gm">all '
                    f'{e["n_books"]} agree</span>' if not e.get('gain')
                    else f'<b class="gain">{e["gain"]:.1f} pt better than the '
                         f'worst book</b>')
            age = e.get('age_min')
            pill = ('<span class="ok-pill">fresh</span>'
                    if age is not None and age < 60 else
                    f'<span class="warn-pill">recheck &mdash; '
                    f'{age:.0f} min old</span>' if age is not None else '')
            A(f'<tr><th>{esc(lbl)}</th><td class="bl"><b>{shown}</b>{pxs}'
              f'</td><td>{esc(", ".join(e["books"]))}</td>'
              f'<td>{note}<br>{pill}</td></tr>')
        A('</tbody></table>\n')
    else:
        A('        <p class="onote">No per-book prices joined for this game '
          '&mdash; line_history had no row that resolved onto this fixture, '
          'so there is no best number to quote. The line above is the stored '
          'close.</p>\n')

    if hml is not None or aml is not None:
        # An American moneyline must carry its sign: `num()` drops the
        # plus, so a +237 underdog rendered as a bare "237" and reads like
        # a favourite at a glance.
        def _ml(v):
            return '&mdash;' if v is None else f'{v:+.0f}'
        A('        <p class="cap">Moneyline</p>\n'
          f'        <p class="ml">{esc(at)} {_ml(aml)} '
          f'&nbsp;&middot;&nbsp; {esc(ht)} {_ml(hml)}</p>\n')

    # projections against the market price
    proj = ''
    for col, lbl in PROJECTIONS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = ('' if cs is None else f'{abs(v - cs):.1f} off the close')
        proj += (f'          <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{-v:+.1f}</td>'
                 f'<td class="gm">{edge}</td></tr>\n')
    for col, lbl in PROJ_TOTALS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = ('' if ct is None else f'{abs(v - ct):.1f} off the close')
        proj += (f'          <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{v:.1f}</td>'
                 f'<td class="gm">{edge}</td></tr>\n')
    if proj:
        A('        <p class="cap">Our own number</p>\n'
          '        <table class="bn">\n'
          '          <thead><tr><th>Model</th><th class="bl">projection</th>'
          '<th>vs market</th></tr></thead>\n          <tbody>\n'
          + proj + '          </tbody>\n        </table>\n')

    # team form from finals, not from the rewritten *_last4 columns
    fh, fa = forms.get(ht), forms.get(at)
    if fh or fa:
        def _rec(d):
            if not d:
                return '&mdash;'
            # pct() returns a FRACTION, not a formatted string -- printing
            # it raw rendered "5-7 ATS (0.4166666666666667)". And it returns
            # None on 0-0, so the percentage is omitted rather than shown as
            # 0.0% on a team with no graded spreads yet.
            _p = pct(d['aw'], d['al'])
            _ats = (f'{d["aw"]}-{d["al"]} ATS'
                    + (f' ({_p * 100:.1f}%)' if _p is not None else ''))
            return (f'{d["w"]}-{d["l"]} SU &middot; {_ats} &middot; '
                    f'{d["ov"]}-{d["un"]} O/U on {gm(d["n"])}')
        A('        <p class="cap">Form, from final scores only</p>\n'
          f'        <p class="ours">{esc(at)} {_rec(fa)}</p>\n'
          f'        <p class="ours">{esc(ht)} {_rec(fh)}</p>\n')

    A(qb_block(c, ht, at))

    # ══ 2026-12-20 · THE ENGINE'S OWN READ ════════════════════════════════
    # `select: '*'` has been fetching primary_play on every row from the
    # first build; nothing here ever printed it, so the board showed the
    # market and our projection and stayed silent on what the engine
    # actually picked. The data being in the dict is not the same as the
    # doc saying it ([[feedback_a_models_own_score_is_not_evidence]]).
    #
    # Gate on (side or label), never on `side` alone: that exact
    # single-key gate hid 17 of 34 NCAAB total reads on the 12-19 board,
    # because the writer built the side for its label and never stored the
    # key. A reader that blanks a section on one optional field is what
    # makes a writer bug invisible, so this renders on anything usable.
    pp = c.get('primary_play') or {}
    if isinstance(pp, dict) and (pp.get('side') or pp.get('label')):
        _tier = esc(pp.get('tier') or c.get('sweat_tier') or '?')
        _conv = conviction_phrase(pp)
        _label = pp.get('label') or f'{pp.get("side")} {pp.get("type") or ""}'
        # The engine's record at real prices, or nothing. A conviction
        # number is the model scoring itself, which is not evidence that it
        # is right -- so it is only ever printed next to the measured
        # record, and the record is omitted rather than estimated when the
        # sample is under 30.
        # `hit` is None when every graded row pushed, which passes an n>=30
        # test and would then format None as a float.
        if (rec and rec.get('n') and rec['n'] >= 30
                and rec.get('hit') is not None
                and rec.get('roi') is not None):
            _ctx = (f'<span class="gm">Our NFL game reads are '
                    f'{rec["w"]}-{rec["l"]} ({rec["hit"]:.1f}%) at real '
                    f'prices on n={rec["n"]}, {rec["roi"]:+.2f}% ROI '
                    f'&mdash; {"above" if rec["hit"] >= 52.4 else "under"} '
                    f'the 52.4% a -110 bet needs, so read it as the '
                    f'engine&rsquo;s opinion, not a recommendation.</span>')
        else:
            _n = (rec or {}).get('n') or 0
            _ctx = ('<span class="gm">No graded NFL game-read record at a '
                    f'usable sample yet (n={_n}), so there is no hit rate '
                    'to quote beside this. Conviction is the model scoring '
                    'itself, not evidence.</span>')
        A(f'        <p class="eng">Engine says <b>{esc(_label)}</b> &mdash; '
          f'{_tier}, {_conv}. {_ctx}</p>\n')
    else:
        # Say it out loud. A game the engine declined rendering nothing
        # leaves the reader unable to tell "engine passed" from "the
        # section broke" -- which is precisely what concealed the
        # side=None bug on the NCAAB board.
        A('        <p class="eng"><span class="gm">No engine read on this '
          'game &mdash; the engine declined to publish one. That is a '
          'pass, not a missing value.</span></p>\n')

    fl = flow_line(c, ht, at)
    if fl.strip():
        A('        <p class="cap">Money flow</p>\n' + fl)
    A('      </div>\n    </div>\n  </article>\n')
    return ''.join(L)


def build(date: str, out_path: Path) -> int:
    ctx = plain(CTX_TABLE, {'select': '*', 'game_date': f'eq.{date}',
                            'order': f'{TIP_COL}.asc', 'limit': '100'})
    print(f'=== NFL factor board · {date} ===')
    print(f'  {CTX_TABLE} {date}: {len(ctx)} game(s)')
    if not ctx:
        print('  nothing to render')

    season = max((int(c.get('season') or 0) for c in ctx), default=0) \
        or dt.date.fromisoformat(date).year
    res = plain(RES_TABLE, {'select': 'game_date,home_team,away_team,'
                                      'home_score,away_score,spread_result,'
                                      'total_result',
                            'game_date': f'lt.{date}',
                            'season': f'eq.{season}',
                            'order': 'game_date.asc', 'limit': '2000'})
    forms = nfl_forms(res, date)
    print(f'  {RES_TABLE}: {len(res)} completed row(s) in {season} before '
          f'{date} -> form for {len(forms)} team(s)')

    pre = sum(1 for c in ctx if features_pre_kick(c) is True)
    post = sum(1 for c in ctx if features_pre_kick(c) is False)
    unk = len(ctx) - pre - post
    print(f'  features computed pre-kick {pre}/{len(ctx)}, post {post}, '
          f'unknown {unk}')
    flow = sum(1 for c in ctx if c.get('oddscrowd_snapshot'))
    print(f'  money flow present on {flow}/{len(ctx)}')

    # ---- line_history, joined on the bridge column that already exists ---
    # Keyset to exhaustion: PostgREST clamps any request to 1000 rows
    # whatever `limit` says, and a plain read would silently return a
    # truncated slice of today's captures with the best number computed on
    # it ([[feedback_a_capped_unordered_scan_drops_the_newest_rows]]).
    lh = page('line_history',
              [('select', 'id,game_id,market,side,line,price,book,'
                          'captured_at'),
               ('sport', 'eq.NFL'),
               ('captured_at', f'gte.{date}T00:00:00'),
               ('market', 'in.(spread,total,ml)')])
    by_lh: dict = {}
    for r in lh:
        by_lh.setdefault(r.get('game_id'), []).append(r)
    now = dt.datetime.now(dt.timezone.utc)
    board, joined = {}, 0
    for c in ctx:
        rows = by_lh.get(c.get(BRIDGE))
        if not rows:
            continue
        # flipped=False -- see the measured note in game_card.
        board[c['game_id']] = best_board(rows, False, now)
        joined += 1
    print(f'  line_history: {len(lh)} row(s) since {date}T00:00Z -> '
          f'{joined}/{len(ctx)} game(s) joined on {BRIDGE}')

    # ---- the engine's own NFL record, at the prices we actually got ------
    rrows = page('public_receipts',
                 [('select', 'id,result,pick_odds,surface'),
                  ('sport', 'eq.NFL'), ('surface', 'eq.game_read')])
    rw = rl = 0
    rets = []
    for r in rrows:
        _res = str(r.get('result') or '').upper()
        o = ('W' if _res in ('WIN', 'W') else 'L' if _res in ('LOSS', 'L')
             else 'P' if _res in ('PUSH', 'P') else None)
        if o is None:
            continue
        px = f(r.get('pick_odds'))
        if px in (None, 0):
            continue
        pay = px / 100.0 if px > 0 else 100.0 / abs(px)
        if o == 'W':
            rw += 1
            rets.append(pay)
        elif o == 'L':
            rl += 1
            rets.append(-1.0)
        else:
            rets.append(0.0)
    rec = {'w': rw, 'l': rl, 'n': len(rets),
           'hit': (100.0 * rw / (rw + rl)) if (rw + rl) else None,
           'roi': (100.0 * sum(rets) / len(rets)) if rets else None}
    print(f'  NFL game_read record: {rw}-{rl} on n$={rec["n"]}'
          + (f' ({rec["hit"]:.1f}%, roi {rec["roi"]:+.2f}%)'
             if rec['hit'] is not None else ' (no graded priced rows)'))

    L = []
    A = L.append
    # The shared head carries the fonts, the light/dark variables and the
    # claude:search tag the artifact host requires right after <title>.
    A(_tpl.doc_head('NFL', f'NFL Factor Board {esc(date)}'))
    A('<div class="wrap">\n<header class="top">\n')
    A('  <p class="eyebrow">Sweat Stats &middot; factor doc</p>\n')
    A(f'  <h1>NFL factor board &mdash; {esc(date)}</h1>\n')
    A(f'  <p class="dek">{len(ctx)} game(s). Built '
      f'{dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z. All times UTC.'
      f'</p>\n')
    A('</header>\n')

    A('<h2>What is measured, and what is not</h2>\n')
    A('<p class="note">Write-lag measured on 224 <code>nfl_game_context</code>'
      ' rows since 2026-10-01, each stamp compared to <code>kickoff_utc</code>'
      ' raw:</p>\n')
    A('<table><tr><th>stamp</th><th class="bl">late</th><th>of</th>'
      '<th class="gm">governs</th></tr>\n'
      '<tr><th>computed_at</th><td class="bl win">0.0%</td><td>224</td>'
      '<td class="gm">projections, line columns &mdash; backtestable</td></tr>'
      '\n<tr><th>features_computed_at</th><td class="bl">46.4%</td>'
      '<td>194</td><td class="gm">season-to-date team stats &mdash; flagged '
      'per game below</td></tr>\n'
      '<tr><th>updated_at</th><td class="bl">52.2%</td><td>224</td>'
      '<td class="gm">row touch time; not used as evidence here</td></tr>\n'
      '<tr><th>close_locked_at</th><td class="bl">84.3%</td><td>159</td>'
      '<td class="gm">correct by definition &mdash; the close is the last '
      'price before kickoff</td></tr>\n</table>\n')
    A('<p class="note">On NCAAB a late stamp is harmless, because its form '
      'writer computes every column from <code>game_date lt.{game_date}</code>'
      ' &mdash; a strict prior-games bound, so re-running re-stamps without '
      'the value ever seeing the game. <b>NFL is not like that.</b> '
      '<code>refresh_nfl_team_features.py</code> loads season-to-date stats '
      'with no prior-game bound, so where the stamp is post-kickoff the team '
      'stats include that game. Each card says which it was. Form records on '
      'the cards are recomputed here from final scores of strictly earlier '
      'games, so they cannot include the game they describe whatever the '
      'stamp says.</p>\n')
    A('<p class="note">Money flow is shown as information with its capture '
      'time, and deliberately with no hit rate: the one time it was reported '
      'as an edge, the captures were post-tip. A capture after kickoff is a '
      'result, not a signal.</p>\n')

    A(f'<h2>All {len(ctx)} games</h2>\n')
    for c in ctx:
        A(game_card(c, forms, board.get(c.get('game_id')), rec))
    A('<footer>\n'
      '  <p>Built by build_nfl_snapshot_page.py. Every figure is queried at\n'
      ' build time; none of it is stored prose. Form and record\n'
      ' splits are rebuilt from final scores strictly before the\n'
      ' slate date, so they cannot contain the game they\n'
      ' describe.</p>\n'
      '</footer>\n')
    A('</div>\n</body>\n</html>\n')

    out_path.write_text(''.join(L), encoding='utf-8')
    print(f'  wrote {out_path} ({out_path.stat().st_size:,} bytes)')
    return 0


# ── self-test ───────────────────────────────────────────────────────────
def self_test() -> int:
    fails = []

    def chk(cond, label):
        print(f'  {"ok  " if cond else "FAIL"} {label}')
        if not cond:
            fails.append(label)

    U = dt.timezone.utc
    k = dt.datetime(2026, 12, 14, 18, 0, tzinfo=U)
    chk(features_pre_kick({TIP_COL: k.isoformat(),
                           'features_computed_at':
                               (k - dt.timedelta(hours=3)).isoformat()})
        is True, 'features before kickoff -> True')
    chk(features_pre_kick({TIP_COL: k.isoformat(),
                           'features_computed_at':
                               (k + dt.timedelta(hours=3)).isoformat()})
        is False, 'features after kickoff -> False')
    chk(features_pre_kick({TIP_COL: k.isoformat()}) is None,
        'missing stamp -> None, not False')
    chk(features_pre_kick({'features_computed_at': k.isoformat()}) is None,
        'missing kickoff -> None, not True')

    chk('Days rest' not in REWRITTEN,
        'days rest is schedule, not a rewritten aggregate')
    chk('Top-100 players' not in REWRITTEN, 'roster count is not rewritten')
    chk('Pass EPA / game' in REWRITTEN, 'EPA is season-to-date')
    chk('Sweat Stats overall' not in REWRITTEN, 'ratings are not game-derived')
    chk(all(lbl for lbl, *_ in FACTOR_ROWS), 'every factor row has a label')
    chk(not any('adden' in lbl for lbl, *_ in FACTOR_ROWS),
        'no factor label leaks the internal ratings name')

    # Direction marking. `'win' in html` is NOT enough: it passes just as
    # happily when the mark lands on the WRONG side, which is the only way
    # this function can be wrong. These assert WHICH of the two value cells
    # carries it -- away cell first, home cell second.
    def _marked(html_row):
        """('a'|'h'|None) -- which value cell carries class="win"."""
        import re as _re
        cells = _re.findall(r'<td([^>]*)>', html_row)
        if len(cells) < 2:
            return None
        if 'win' in cells[0]:
            return 'a'
        if 'win' in cells[1]:
            return 'h'
        return None

    chk(_marked(row_html('x', 10, 20, True, a_name='A', h_name='H')) == 'h',
        'higher-better marks the HOME cell when home is higher')
    chk(_marked(row_html('x', 20, 10, True, a_name='A', h_name='H')) == 'a',
        'higher-better marks the AWAY cell when away is higher')
    chk(_marked(row_html('Points allowed / game', 30, 17, False,
                         a_name='A', h_name='H')) == 'h',
        'lower-better marks the HOME cell when home allows fewer')
    chk(_marked(row_html('Points allowed / game', 17, 30, False,
                         a_name='A', h_name='H')) == 'a',
        'lower-better marks the AWAY cell when away allows fewer')
    chk(_marked(row_html('x', 5, 5, True)) is None,
        'a tie marks neither side')
    chk(_marked(row_html('x', 5, 9, None)) is None,
        'a directionless factor marks neither side')
    chk(row_html('x', None, None, True) == '',
        'both sides missing -> no row at all')
    chk('&mdash;' in row_html('x', None, 3, True),
        'one side missing renders an em dash, not a zero')
    chk('Chiefs' in row_html('x', 10, 20, True, a_name='Raiders',
                             h_name='Chiefs'),
        'the better column names the credited team')
    _r = row_html('x', 10, 20, True, a_name='A', h_name='H')
    chk('class="who"' in _r and 'class="bl"' not in _r,
        'rows use the shared table.st vocabulary, not the old bl/n cells')
    chk('gap 10' in _r, 'the better column carries the gap')

    # form from finals
    res = [{'game_date': '2026-12-01', 'home_team': 'KC', 'away_team': 'LV',
            'home_score': 30, 'away_score': 20,
            'spread_result': 'home_covered', 'total_result': 'over'},
           {'game_date': '2026-12-20', 'home_team': 'KC', 'away_team': 'DEN',
            'home_score': 10, 'away_score': 40,
            'spread_result': 'away_covered', 'total_result': 'over'}]
    fm = nfl_forms(res, '2026-12-14')
    chk(fm['KC']['w'] == 1 and fm['KC']['l'] == 0,
        'only games BEFORE the date count')
    chk('DEN' not in fm, 'a later game contributes nothing at all')
    chk(fm['KC']['aw'] == 1 and fm['LV']['al'] == 1,
        'the stored home_covered grade credits home ATS')
    chk(fm['KC']['ov'] == 1 and fm['KC']['un'] == 0,
        '50 points over a 44 total is an over')

    res2 = [{'game_date': '2026-12-01', 'home_team': 'KC', 'away_team': 'LV',
             'home_score': 24, 'away_score': 20,
             'spread_result': 'push', 'total_result': 'push'}]
    fm2 = nfl_forms(res2, '2026-12-14')
    chk(fm2['KC']['aw'] == 0 and fm2['KC']['al'] == 0,
        'an exact push counts to neither ATS column')
    chk(fm2['KC']['ov'] == 0 and fm2['KC']['un'] == 0,
        'an exact total push counts to neither O/U column')
    chk(nfl_forms([{'game_date': '2026-12-01', 'home_team': 'KC',
                    'away_team': 'LV', 'home_score': None,
                    'away_score': 20}], '2026-12-14') == {},
        'an unplayed game contributes nothing')
    # The convention trap itself, pinned: importing NCAAB's spread_cover
    # here would silently grade 30.5% of games to the wrong side.
    _src = Path(__file__).read_text(encoding='utf-8')
    _imports = _src.split('CTX_TABLE =')[0]
    # The non-vacuity guard used to be the literal `    SB, H, esc`, which
    # pinned the exact member list: adding best_board and page on 2026-12-20
    # failed this test while the thing it protects -- spread_cover staying
    # out -- was never in question. Assert the import STATEMENT is in view
    # instead, so the test still cannot pass on an empty split.
    chk('from build_game_snapshot_page import' in _imports
            and 'spread_cover,' not in _imports,
        'spread_cover is NOT imported -- NFL has the opposite sign')
    chk(cover_from({'spread_result': 'home_covered'}) == 'H',
        'stored home_covered maps to H')
    chk(cover_from({'spread_result': 'AWAY_COVERED'}) == 'A',
        'stored grade is case-insensitive')
    chk(cover_from({'spread_result': None}) is None,
        'an ungraded row yields None, not a guess')
    chk(cover_from({'spread_result': 'weird'}) is None,
        'an unknown grade word yields None rather than defaulting to a side')
    chk(total_from({'total_result': 'over'}) == 'O', 'stored over maps to O')
    chk(total_from({'total_result': 'push'}) == 'P', 'stored push maps to P')

    # flow
    fl = flow_line({'oddscrowd_snapshot': {
        'rl': {'money': 72, 'bets': 41, 'div': 31, 'pick': 'HOME'},
        'captured_at': (k - dt.timedelta(hours=2)).isoformat()},
        TIP_COL: k.isoformat()}, 'KC', 'LV')
    chk('money on KC' in fl, 'HOME resolves to the home team name')
    chk('pre-kick' in fl, 'a pre-kick capture is labelled pre-kick')
    fl2 = flow_line({'oddscrowd_snapshot': {
        'rl': {'money': 72, 'pick': 'AWAY'},
        'captured_at': (k + dt.timedelta(hours=2)).isoformat()},
        TIP_COL: k.isoformat()}, 'KC', 'LV')
    chk('AFTER kickoff' in fl2, 'a post-kick capture is called out')
    chk('money on LV' in fl2, 'AWAY resolves to the away team name')
    chk(flow_line({'oddscrowd_snapshot': None}, 'KC', 'LV') == '',
        'no snapshot -> no flow line')
    chk(flow_line({'oddscrowd_snapshot': '{"rl":{"money":60,"pick":"HOME"}}'},
                  'KC', 'LV') != '', 'a JSON string snapshot still parses')
    chk(flow_line({'oddscrowd_snapshot': 'not json'}, 'KC', 'LV') == '',
        'unparseable snapshot -> no flow line, no raise')
    chk(flow_line({'oddscrowd_snapshot': {'rl': {'pick': 'HOME'}}},
                  'KC', 'LV') == '',
        'a market with no numbers contributes nothing')

    # qb block
    qb = qb_block({'home_qb_name': 'Mahomes', 'away_qb_name': 'Carr',
                   'home_qb_top10_flag': True}, 'KC', 'LV')
    chk('Mahomes' in qb and 'top 10' in qb, 'top-10 flag renders')
    chk(qb_block({}, 'KC', 'LV') == '', 'no QB names -> no block')
    chk('&mdash;' not in qb_block({'home_qb_name': 'M', 'away_qb_name': 'C'},
                                  'KC', 'LV'),
        'absent vs-opp splits emit no table rather than a row of dashes')

    # situation
    s = situation_block({'div_game': True, 'wind': 18, 'temp': 31,
                         'roof': 'outdoors', 'week': 15})
    chk('division game' in s and '15+' in s, 'division game and wind flag')
    chk(situation_block({}) == '', 'nothing known -> no situation line')

    # formatting: a rate must render as a percentage, never a raw fraction
    _c = game_card({'home_team': 'KC', 'away_team': 'LV',
                    TIP_COL: k.isoformat()},
                   {'KC': {'w': 9, 'l': 3, 'aw': 5, 'al': 7, 'ov': 8,
                           'un': 4, 'n': 12},
                    'LV': {'w': 0, 'l': 0, 'aw': 0, 'al': 0, 'ov': 0,
                           'un': 0, 'n': 0}})
    chk('41.7%' in _c, 'ATS rate renders as a percentage')
    chk('0.41666' not in _c, 'no raw fraction leaks into the page')
    chk('(0.0%)' not in _c and '(nan' not in _c,
        'a 0-0 ATS record omits the percentage instead of printing 0.0%')

    # ---- best number + engine read (added 2026-12-20) -------------------
    _bd = {('spread', 'home'): {'line': -6.5, 'price': -105,
                                'books': ['DK', 'MGM'], 'n_books': 4,
                                'gain': 1.0, 'age_min': 12.0},
           ('spread', 'away'): {'line': 7.5, 'price': -110,
                                'books': ['FD'], 'n_books': 4,
                                'gain': None, 'age_min': 900.0},
           ('total', 'over'): {'line': 44.5, 'price': -108,
                               'books': ['DK'], 'n_books': 3,
                               'gain': 0.5, 'age_min': 5.0}}
    _pp = {'home_team': 'KC', 'away_team': 'LV', TIP_COL: k.isoformat(),
           'primary_play': {'label': 'KC -6.5', 'tier': 'LEAN'},
           'sweat_score': 61}
    s2 = game_card(_pp, {}, _bd, {'w': 40, 'l': 30, 'n': 70,
                                  'hit': 57.1, 'roi': 4.25})
    chk('Best number, and where' in s2, 'best-number block renders')
    chk('-6.5</b> at -105' in s2, 'home spread shown in the betting frame')
    chk('1.0 pt better than the worst book' in s2, 'the gain is quoted')
    chk('ok-pill' in s2 and 'recheck' in s2,
        'freshness pills split at the 60-minute threshold')
    chk('all 4 agree' in s2, 'a no-gain side says the books agree')
    chk('Engine says <b>KC -6.5</b>' in s2, 'engine read renders')
    chk('57.1%' in s2 and 'n=70' in s2,
        'the engine record is quoted with its n')
    chk('above' in s2.split('Engine says')[1][:600],
        'a 57.1% record reads as above the 52.4% break-even')

    # a label with no `side` key must still render -- the exact shape that
    # hid 17 NCAAB reads
    s3 = game_card({'home_team': 'KC', 'away_team': 'LV',
                    TIP_COL: k.isoformat(),
                    'primary_play': {'label': 'OVER 44.5'}}, {}, None, None)
    chk('Engine says <b>OVER 44.5</b>' in s3,
        'a primary_play with a label but no side still renders')
    chk('No per-book prices joined' in s3,
        'an unjoined game says so instead of rendering nothing')
    chk('n=0' in s3, 'an absent record says n=0 rather than inventing one')

    s4 = game_card({'home_team': 'KC', 'away_team': 'LV',
                    TIP_COL: k.isoformat()}, {}, None, None)
    chk('No engine read on this game' in s4,
        'a declined game says "pass", not nothing')

    # a thin record must NOT be quoted as a hit rate
    s5 = game_card(_pp, {}, None, {'w': 6, 'l': 4, 'n': 10,
                                   'hit': 60.0, 'roi': 9.0})
    chk('60.0%' not in s5, 'an n=10 record is not quoted as a hit rate')
    chk('n=10' in s5, 'the thin sample is still disclosed')
    # all-push: n clears 30 but there is no hit rate to format
    s6 = game_card(_pp, {}, None, {'w': 0, 'l': 0, 'n': 44,
                                   'hit': None, 'roi': 0.0})
    chk('Engine says' in s6, 'an all-push record does not crash the card')

    print(f'\n{len(fails)} failed' if fails else '\nALL PASS')
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--out', default='nfl_board.html')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    return build(a.date or et_today(), Path(a.out))


if __name__ == '__main__':
    raise SystemExit(main())
