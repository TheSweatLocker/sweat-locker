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
    SB, H, esc, f, gm, num, pct, plain, ts,
)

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

CSS = """
body{font:14px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
 margin:0;padding:24px;background:#0f1115;color:#e6e8ec;max-width:1180px}
h1,h2{color:#fff;margin:28px 0 8px}h1{margin-top:0;font-size:24px}
h2{font-size:17px;border-bottom:1px solid #262a33;padding-bottom:6px}
h3{margin:4px 0 2px;font-size:16px;color:#fff}
table{border-collapse:collapse;width:100%;margin:6px 0 14px}
th,td{padding:4px 8px;text-align:right;border-bottom:1px solid #1d2129}
th{text-align:left;font-weight:500;color:#aab1bd}
td.bl{border-left:1px solid #262a33}
td.win{color:#4ade80;font-weight:600}
.n{color:#8b93a1}.gm{color:#8b93a1;font-size:12px}
.card{background:#151821;border:1px solid #222733;border-radius:8px;
 padding:14px 16px;margin:12px 0}
.hd{display:flex;justify-content:space-between;align-items:baseline;
 gap:12px;flex-wrap:wrap}
.px{color:#aab1bd;font-size:13px}
.tag{display:inline-block;font-size:11px;padding:1px 7px;border-radius:9px;
 border:1px solid #2d3340;color:#aab1bd;margin-left:6px}
.warn{border-color:#5a4520;color:#fbbf24}
.ok{border-color:#1f4d2e;color:#4ade80}
.eng{color:#c7ccd6;margin:6px 0}
p.note{color:#8b93a1;font-size:13px}
code{background:#1a1e26;padding:1px 5px;border-radius:4px}
"""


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


def row_html(label, a_val, h_val, higher_better, flag='') -> str:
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

    def _fmt(v):
        if v is None:
            return '&mdash;'
        t = f'{v:.{dp}f}'
        return t.rstrip('0').rstrip('.') if '.' in t else t

    gap = ('' if None in (av, hv) else
           (lambda t: t.rstrip('0').rstrip('.') if '.' in t else t)(
               f'{abs(av - hv):.{dp}f}'))
    return (f'      <tr><th>{esc(label)}{flag}</th>'
            f'<td class="bl{" win" if win == "a" else ""}">{_fmt(av)}</td>'
            f'<td class="{"win" if win == "h" else ""}">{_fmt(hv)}</td>'
            f'<td class="n gm">{esc(gap)}</td></tr>\n')


def qb_block(c, ht, at) -> str:
    """QB names and their record against THIS opponent, where we have it.

    vs-team splits are 10/15 filled, so each line is emitted only when its
    own value exists -- an absent split prints nothing rather than a zero
    that would read as 'no starts and bad'.
    """
    hq, aq = c.get('home_qb_name'), c.get('away_qb_name')
    if not hq and not aq:
        return ''
    L = [f'      <p class="eng">QB: {esc(at)} '
         f'<b>{esc(aq or "unknown")}</b>'
         + (' <span class="tag">top 10</span>'
            if c.get('away_qb_top10_flag') else '')
         + f' &middot; {esc(ht)} <b>{esc(hq or "unknown")}</b>'
         + (' <span class="tag">top 10</span>'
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
        rows += row_html(lbl, c.get(ac), c.get(hc), hb)
    if rows:
        L.append('      <table><tr><th>QB vs this opponent</th>'
                 f'<th class="bl">{esc(at)}</th><th>{esc(ht)}</th>'
                 '<th class="gm">gap</th></tr>\n' + rows + '</table>\n')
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
                    + (' <span class="tag warn">15+</span>' if w >= 15 else ''))
    wk = c.get('season_week') or c.get('week')
    if wk:
        bits.append(f'week {esc(wk)}')
    if not bits:
        return ''
    return '      <p class="gm">' + ' &middot; '.join(bits) + '</p>\n'


def game_card(c, forms) -> str:
    ht, at = c.get('home_team'), c.get('away_team')
    cs, os_ = f(c.get('close_spread')), f(c.get('open_spread'))
    ct, ot = f(c.get('close_total')), f(c.get('open_total'))
    hml, aml = f(c.get('close_home_ml')), f(c.get('close_away_ml'))
    kick = ts(c.get(TIP_COL))
    pre = features_pre_kick(c)

    L = []
    A = L.append
    A('    <div class="card">\n')
    A(f'      <div class="hd"><h3>{esc(at)} @ {esc(ht)}</h3>'
      f'<span class="px">{kick.strftime("%a %H:%M UTC") if kick else "?"}'
      f'</span></div>\n')

    px = []
    if cs is not None:
        # A POSITIVE close_spread means HOME IS FAVOURED by that many (see
        # the convention note at the imports). Betting display is the home
        # team's own line, so it is negated here: cs=+7 renders "KC -7".
        # Printing cs raw would show every favourite as a dog.
        px.append(f'{esc(ht)} {-cs:+.1f}'
                  + (f' (open {-os_:+.1f})' if os_ is not None
                     and abs(os_ - cs) > 1e-9 else ''))
    if ct is not None:
        px.append(f'total {ct:.1f}'
                  + (f' (open {ot:.1f})' if ot is not None
                     and abs(ot - ct) > 1e-9 else ''))
    if hml is not None or aml is not None:
        px.append(f'ML {num(aml, 0)} / {num(hml, 0)}')
    if px:
        A(f'      <p class="px">{esc(" &middot; ".join(px))}</p>\n'
          .replace('&amp;middot;', '&middot;'))

    A(situation_block(c))

    # projections against the market price
    proj = ''
    for col, lbl in PROJECTIONS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = ('' if cs is None else
                f' &middot; {abs(v - cs):.1f} off the close')
        proj += (f'      <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{-v:+.1f}</td>'
                 f'<td class="n gm" colspan="2">{edge}</td></tr>\n')
    for col, lbl in PROJ_TOTALS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = ('' if ct is None else
                f' &middot; {abs(v - ct):.1f} off the close')
        proj += (f'      <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{v:.1f}</td>'
                 f'<td class="n gm" colspan="2">{edge}</td></tr>\n')
    if proj:
        A('      <table><tr><th>Model</th><th class="bl">projection</th>'
          '<th class="gm" colspan="2">vs market</th></tr>\n'
          + proj + '</table>\n')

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
        A(f'      <p class="eng">Form from finals before this game &mdash; '
          f'{esc(at)} {_rec(fa)}; {esc(ht)} {_rec(fh)}</p>\n')

    A(qb_block(c, ht, at))

    rows = ''
    for lbl, hc, ac, hb in FACTOR_ROWS:
        flag = ''
        if lbl in REWRITTEN and pre is False:
            flag = ' <span class="tag warn">post-kick</span>'
        rows += row_html(lbl, c.get(ac), c.get(hc), hb, flag)
    if rows:
        A(f'      <table><tr><th>Factor</th><th class="bl">{esc(at)}</th>'
          f'<th>{esc(ht)}</th><th class="gm">gap</th></tr>\n'
          + rows + '</table>\n')
        if pre is False:
            A('      <p class="note">Season-to-date rows are marked '
              '<b>post-kick</b>: this game\'s features were computed after '
              'kickoff, and the NFL feature writer has no prior-game bound, '
              'so those numbers include this game. Read them as description, '
              'not as a pre-game signal.</p>\n')
        elif pre is None:
            A('      <p class="note">Stats timing unknown &mdash; '
              '<code>features_computed_at</code> or <code>kickoff_utc</code> '
              'is missing on this row, so nothing is claimed either way.</p>\n')

    A(flow_line(c, ht, at))
    A('    </div>\n')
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

    L = []
    A = L.append
    A('<!doctype html><html><head><meta charset="utf-8">'
      '<meta name="viewport" content="width=device-width,initial-scale=1">'
      f'<title>NFL Factor Board {esc(date)}</title>'
      f'<style>{CSS}</style></head><body>\n')
    A(f'<h1>NFL factor board &mdash; {esc(date)}</h1>\n')
    A(f'<p class="note">{len(ctx)} game(s). Built '
      f'{dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z. All times UTC.'
      f'</p>\n')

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
        A(game_card(c, forms))
    A('</body></html>\n')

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

    # direction marking
    r = row_html('x', 10, 20, True)
    chk('win' in r and r.index('win') > r.index('class="bl'),
        'higher-better marks the home side when home is higher')
    chk('win' not in row_html('x', 5, 5, True),
        'a tie marks neither side')
    chk('win' not in row_html('x', 5, 9, None),
        'a directionless factor marks neither side')
    chk(row_html('x', None, None, True) == '',
        'both sides missing -> no row at all')
    chk('&mdash;' in row_html('x', None, 3, True),
        'one side missing renders an em dash, not a zero')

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
    chk('    SB, H, esc' in _imports and 'spread_cover,' not in _imports,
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
