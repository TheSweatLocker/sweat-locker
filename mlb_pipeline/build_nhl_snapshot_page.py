#!/usr/bin/env python3
"""The NHL factor board -- one card per game, every number sourced.

Mirrors build_game_snapshot_page.py (NCAAB) and build_nfl_snapshot_page.py
(NFL) in layout, so a reader moving between boards reads the same shapes.
What differs is hockey, and three things were MEASURED rather than assumed,
because each had already bitten a sibling board:

== 1. THE PUCK LINE IS A HOME HANDICAP -- the NCAAB convention, NOT NFL's ==
Graded against the `spread_result` nhl_game_results already stores, on all
3,050 settled rows that carry both a puck line and a grade:

    (hs - as) + close_puckline   ->  3050/3050 = 100.0%
    (hs - as) - close_puckline   ->  1809/3050 =  59.3%   (the NFL reading)

So a NEGATIVE close_puckline means the home side is laying that many goals,
and the line is printed RAW here. NFL's board negates for display because NFL
stores the opposite sign; doing that here would show every favourite as a
dog. `enrich_team_form_universal.py:97` states the same contract in words --
"NBA/NHL/NCAAB -- follow MLB convention (NEG = home favored)".

The 59.3% is the number that makes this dangerous. A wrong-sign reading is
not a coin flip: it agrees on every lopsided game and breaks only on close
ones, so the board would look almost right and be wrong exactly where the bet
is decided.

Rather than trust any convention, the form records below READ the stored
`spread_result` / `total_result`. That is graded truth and cannot drift.

== 2. THE KEYS JOIN DIRECTLY -- no bridge column, unlike NFL/NCAAF ==
nhl_game_context.game_id and nhl_game_results.game_id share a key space.
Measured: 2026-12-13 4/4, 2026-12-12 13/13, 2026-12-11 4/4 overlap. NFL needs
`results_game_id` to cross from an md5 to a composed slug; NHL does not, so no
bridge is read here and none is needed.

== 3. A LATE STAMP IS SAFE HERE, WHICH IS NOT TRUE ON THE NFL BOARD ==
Measured over 635 nhl_game_context rows, stamps landing AFTER commence_time:

    computed_at                   8/635  =  1.3%   <- governs xG, goalies,
                                                      PP/PK, Elo, SOR/SOS
    team_form_enriched_at        73/557  = 13.1%   <- prior-bounded, safe
    team_tendencies_updated_at   87/565  = 15.4%
    updated_at                  103/635  = 16.2%   <- prices, expected

The 13.1% does not contaminate what it governs: NHL form is written by
`enrich_team_form_universal.py`, which selects `game_date lt.{game_date}` (see
its lines 197/211/259) -- a strict prior-games bound, so re-running it
recomputes the same window and merely re-stamps the row. The ratings and
goalie columns come from `nhl_game_context.py` at slate build under
computed_at, late on 1.3%. So unlike the NFL board, no factor row here needs a
contamination flag -- and the board says so rather than staying silent.

Usage:
    python build_nhl_snapshot_page.py --date 2026-12-14 --out nhl.html
    python build_nhl_snapshot_page.py --self-test
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

from build_game_snapshot_page import (                         # noqa: E402
    SB, H, esc, f, gm, num, pct, plain, ts,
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
        forms = _FF.forms_for('NHL', date)
    except Exception as e:
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'the records and scoring rows will read as em-dashes')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


# `spread_cover` from build_game_snapshot_page is deliberately NOT imported.
# It returns 'H'/'A'/'P' and encodes the NCAAB handicap convention; even
# though NHL happens to share that sign, the stored grade is strictly better
# than any recomputation, so nothing here recomputes a cover.

#: nhl_game_results.spread_result vocabulary, measured 2026-12-14 over 3,458
#: settled rows: {'away_covered': 1620, 'home_covered': 1430, None: 408}.
#: Note there is no 'push' value in NHL spread grades — a puck line of ±1.5
#: cannot push. `run_line_result` is NULL on all 3,458 rows, so it is unused.
_COVER = {'home_covered': 'H', 'away_covered': 'A', 'push': 'P'}
#: total_result: {'over': 1492, 'under': 1491, 'push': 148, None: 327}
_TOTAL = {'over': 'O', 'under': 'U', 'push': 'P'}


def cover_from(row):
    """'H' | 'A' | 'P' | None, from the STORED grade — never recomputed."""
    return _COVER.get(str(row.get('spread_result') or '').strip().lower())


def total_from(row):
    """'O' | 'U' | 'P' | None, from the STORED grade."""
    return _TOTAL.get(str(row.get('total_result') or '').strip().lower())


CTX_TABLE = 'nhl_game_context'
RES_TABLE = 'nhl_game_results'
TIP_COL = 'commence_time'
SPREAD_COL = 'close_puckline'
OPEN_SPREAD_COL = 'open_puckline'

#: (label, home column, away column, higher-is-better)
#: Only columns verified present AND full on all 5 games of 2026-12-14.
#: higher_better=None means the factor has no direction, so no side is
#: highlighted as winning it.
FACTOR_ROWS = (
    ('Expected goals for / 60', 'home_xgf_per60', 'away_xgf_per60', True),
    ('Expected goals against / 60', 'home_xga_per60', 'away_xga_per60',
     False),
    ('5v5 Corsi for', 'home_5v5_cf', 'away_5v5_cf', True),
    ('High-danger chances for', 'home_high_danger_for',
     'away_high_danger_for', True),
    ('High-danger chances against', 'home_high_danger_against',
     'away_high_danger_against', False),
    ('Goals / game (L10)', 'home_l10_goals_per_game',
     'away_l10_goals_per_game', True),
    ('Goals against / game (L10)', 'home_l10_goals_against_per_game',
     'away_l10_goals_against_per_game', False),
    ('Power play %', 'home_pp_pct', 'away_pp_pct', True),
    ('Penalty kill %', 'home_pk_pct', 'away_pk_pct', True),
    ('Goalie save %', 'home_goalie_sv_pct', 'away_goalie_sv_pct', True),
    ('Goalie save % (last 5)', 'home_goalie_last5_sv_pct',
     'away_goalie_last5_sv_pct', True),
    ('Goalie GSAA', 'home_goalie_gsaa', 'away_goalie_gsaa', True),
    ('Elo', 'elo_home', 'elo_away', True),
    ('Strength of record', 'home_sor', 'away_sor', True),
    ('Strength of schedule', 'home_sos', 'away_sos', True),
    ('Covers as favourite %', 'home_covers_as_fav_pct',
     'away_covers_as_fav_pct', True),
    ('Covers as underdog %', 'home_covers_as_dog_pct',
     'away_covers_as_dog_pct', True),
    ('Days rest', 'home_rest_days', 'away_rest_days', True),
)

#: Section each factor row belongs under, so the stat table carries the
#: same `tr.sec` bands the NCAAB doc does rather than one flat list of 18.
FACTOR_SECTIONS = (
    ('EXPECTED GOALS AND CHANCES', ('Expected goals for / 60',
                                    'Expected goals against / 60',
                                    '5v5 Corsi for',
                                    'High-danger chances for',
                                    'High-danger chances against')),
    ('SCORING, LAST TEN', ('Goals / game (L10)',
                           'Goals against / game (L10)')),
    ('SPECIAL TEAMS', ('Power play %', 'Penalty kill %')),
    ('GOALTENDING', ('Goalie save %', 'Goalie save % (last 5)',
                     'Goalie GSAA')),
    ('RATINGS AND SCHEDULE', ('Elo', 'Strength of record',
                              'Strength of schedule', 'Days rest')),
    ('HOW THEY COVER', ('Covers as favourite %', 'Covers as underdog %')),
)

#: Ranks render as "n of 32" rather than as a bigger-is-better number, so
#: they are shown beside their value instead of as their own factor row.
RANK_COLS = {
    'home_sor': 'home_sor_rank', 'away_sor': 'away_sor_rank',
    'home_sos': 'home_sos_rank', 'away_sos': 'away_sos_rank',
}

#: Projection columns. All governed by computed_at, late on 1.3% of 635 rows,
#: so these are the backtestable ones.
PROJECTIONS = (
    ('projected_spread', 'puck line'),
    ('panel_pred_spread', 'puck line (panel)'),
)
PROJ_TOTALS = (
    ('projected_total', 'total'),
    ('panel_pred_total', 'total (panel)'),
)

# The page styling is NOT here. It lives in factor_doc_template, which
# every sport's board imports, because four copies of 200 lines of CSS
# are four docs that drift apart inside a fortnight -- and Andy reads
# them back to back.


def et_today() -> str:
    return (dt.datetime.now(dt.timezone.utc)
            - dt.timedelta(hours=5)).date().isoformat()


def features_pre_game(c):
    """True if the ratings were computed before puck drop, None if unknowable.

    Returns None rather than guessing when either stamp is missing — an
    absent stamp is not evidence of safety.
    """
    comp, start = ts(c.get('computed_at')), ts(c.get(TIP_COL))
    if comp is None or start is None:
        return None
    return comp <= start


def nhl_forms(results: list, before: str) -> dict:
    """Per-team record from FINALS before `before`, using stored grades.

    SU / puck-line / O-U, plus how many of the wins needed overtime, which is
    hockey-specific and changes how a record should be read: a team at 8-2
    whose wins are mostly OT has been closer to .500 than the record says.
    """
    out: dict = {}

    def slot(t):
        return out.setdefault(t, {'w': 0, 'l': 0, 'aw': 0, 'al': 0, 'ap': 0,
                                  'ov': 0, 'un': 0, 'n': 0, 'otw': 0})

    for r in results:
        gd = str(r.get('game_date') or '')
        if not gd or gd >= before:
            continue
        ht, at = r.get('home_team'), r.get('away_team')
        hs, as_ = f(r.get('home_score')), f(r.get('away_score'))
        if not ht or not at or hs is None or as_ is None:
            continue
        sh, sa = slot(ht), slot(at)
        sh['n'] += 1
        sa['n'] += 1
        if hs > as_:
            sh['w'] += 1
            sa['l'] += 1
            if r.get('went_to_ot') or r.get('went_to_so'):
                sh['otw'] += 1
        elif as_ > hs:
            sa['w'] += 1
            sh['l'] += 1
            if r.get('went_to_ot') or r.get('went_to_so'):
                sa['otw'] += 1

        cv = cover_from(r)
        if cv == 'H':
            sh['aw'] += 1
            sa['al'] += 1
        elif cv == 'A':
            sa['aw'] += 1
            sh['al'] += 1
        elif cv == 'P':
            sh['ap'] += 1
            sa['ap'] += 1

        tv = total_from(r)
        if tv == 'O':
            sh['ov'] += 1
            sa['ov'] += 1
        elif tv == 'U':
            sh['un'] += 1
            sa['un'] += 1
    return out


def flow_line(c, ht, at) -> str:
    """Money flow as INFORMATION, with the capture time next to it.

    No hit rate is attached. The capture time is printed because a split
    captured after puck drop is a result, not a signal.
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
    for key, lbl in (('rl', 'puck line'), ('total', 'total'), ('ml', 'ML')):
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
    start = ts(c.get(TIP_COL))
    when = ''
    if cap:
        post = (start and cap > start)
        when = (f' <span class="{"warn-pill" if post else "ok-pill"}">'
                f'captured {cap.strftime("%H:%M UTC")}'
                f'{" &mdash; AFTER puck drop" if post else " pre-game"}'
                f'</span>')
    return ('        <p class="flow">' + '. '.join(bits) + '.'
            + when + '</p>\n')


def row_html(label, a_val, h_val, higher_better, a_note='', h_note='',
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

    def _fmt(v, note):
        if v is None:
            return '&mdash;'
        t = _trim(f'{v:.{dp}f}')
        return t + (f' <span class="gm">{esc(note)}</span>' if note else '')

    gap = '' if None in (av, hv) else _trim(f'{abs(av - hv):.{dp}f}')
    who = esc(h_name if win == 'h' else a_name) if win else ''
    if gap:
        who += (f' <span class="gm">gap {gap}</span>' if who
                else f'<span class="gm">gap {gap}</span>')
    aw = ' class="win"' if win == 'a' else ''
    hw = ' class="win"' if win == 'h' else ''
    return (f'            <tr><th>{esc(label)}</th>'
            f'<td{aw}>{_fmt(av, a_note)}</td>'
            f'<td{hw}>{_fmt(hv, h_note)}</td>'
            f'<td class="who">{who}</td></tr>\n')


def goalie_block(c, ht, at) -> str:
    """Starting goalies, and whether the start is CONFIRMED or projected.

    The confirmation flag is the point. A goalie board that reads the same
    whether the start is announced or guessed is worse than no goalie board,
    because every other number on the card is conditioned on who is in net.
    """
    out = []
    for side, team in (('away', at), ('home', ht)):
        g = c.get(f'{side}_goalie')
        if not g:
            continue
        conf = c.get(f'{side}_goalie_confirmed')
        tag = ('<span class="ok-pill">confirmed</span>' if conf
               else '<span class="warn-pill">projected</span>')
        sv = f(c.get(f'{side}_goalie_sv_pct'))
        l5 = f(c.get(f'{side}_goalie_last5_sv_pct'))
        gs = f(c.get(f'{side}_goalie_gsaa'))
        extra = []
        if sv is not None:
            extra.append(f'sv% {sv:.3f}')
        if l5 is not None:
            extra.append(f'L5 {l5:.3f}')
        if gs is not None:
            extra.append(f'GSAA {gs:+.1f}')
        out.append(f'{esc(team)}: <b>{esc(g)}</b> {tag}'
                   + (f' <span class="gm">{esc(" · ".join(extra))}</span>'
                      if extra else ''))
    if not out:
        return ''
    return ('        <p class="cap">In net</p>\n'
            '        <p class="ours">' + '; '.join(out)
            + '</p>\n')


def situation_block(c) -> str:
    """Schedule spots: back-to-backs, rest, road legs, neutral site."""
    bits = []
    for side, lbl in (('home', 'Home'), ('away', 'Away')):
        s = []
        if c.get(f'{side}_back_to_back'):
            s.append('<b>back-to-back</b>')
        rd = f(c.get(f'{side}_rest_days'))
        if rd is not None:
            s.append(f'{rd:.0f}d rest')
        cr = f(c.get(f'{side}_consecutive_road_games'))
        if cr is not None and cr > 0:
            s.append(f'road game {cr:.0f} of a trip')
        tk = f(c.get(f'{side}_travel_km'))
        if tk is not None and tk > 0:
            s.append(f'{tk:,.0f} km travelled')
        if s:
            bits.append(f'{lbl} &mdash; ' + ', '.join(s))
    if c.get('is_neutral_site'):
        bits.append('<b>neutral site</b>')
    v = c.get('venue')
    if v:
        bits.append(esc(str(v)))
    if not bits:
        return ''
    return f'    <p class="venue">{"; ".join(bits)}</p>\n'


def h2h_block(c) -> str:
    n = f(c.get('h2h_last5_games_played'))
    if n is None or n <= 0:
        return ''
    bits = [f'{n:.0f} meeting(s)']
    hw, hc = f(c.get('h2h_last5_home_wins')), f(c.get('h2h_last5_home_covers'))
    ov = f(c.get('h2h_last5_overs'))
    am, at_ = (f(c.get('h2h_last5_avg_margin')),
               f(c.get('h2h_last5_avg_total')))
    if hw is not None:
        bits.append(f'home {hw:.0f}-{n - hw:.0f} SU')
    if hc is not None:
        bits.append(f'home {hc:.0f}-{n - hc:.0f} on the puck line')
    if ov is not None:
        bits.append(f'{ov:.0f}-{n - ov:.0f} O/U')
    if am is not None:
        bits.append(f'avg margin {am:+.1f}')
    if at_ is not None:
        bits.append(f'avg total {at_:.1f}')
    return (f'        <p class="cap">Head to head</p>\n'
            f'        <p class="ours">'
            f'{esc(" · ".join(bits))}</p>\n')


def game_card(c, forms) -> str:
    """One fixture, in the shared factor-doc shape.

    Same markup vocabulary as the NCAAB doc -- `article.game` with a
    `.tip`/`.at` header, the market as `.mkt`, then `.cols` splitting a
    sectioned `table.st` from a `.side` rail.
    """
    ht, at = c.get('home_team'), c.get('away_team')
    cs, os_ = f(c.get(SPREAD_COL)), f(c.get(OPEN_SPREAD_COL))
    ct, ot = f(c.get('close_total')), f(c.get('open_total'))
    hml, aml = f(c.get('close_home_ml')), f(c.get('close_away_ml'))
    start = ts(c.get(TIP_COL))
    pre = features_pre_game(c)

    L = []
    A = L.append
    A('  <article class="game">\n    <header>\n')
    if start:
        A(f'      <span class="tip">{start.strftime("%a %H:%M")} UTC</span>\n')
    A(f'      <h3>{esc(at)} <span class="at">at</span> {esc(ht)}</h3>\n'
      '    </header>\n\n')

    px = []
    if cs is not None:
        # close_puckline is a HOME HANDICAP: negative means the home side is
        # laying. Printed RAW -- see the convention note in the docstring.
        # The NFL board negates here because NFL stores the opposite sign.
        px.append(f'<b>{esc(ht)} {cs:+.1f}</b>'
                  + (f' (open {os_:+.1f})' if os_ is not None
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
    _view = _FV.build_view('NHL', c, _forms.get(at, _FF.Form()),
                           _forms.get(ht, _FF.Form()))
    A(_FDT.stat_table(at, ht, _view['sections'], close=False))
    if pre is False:
        A('        <p class="warn">This row\'s <code>computed_at</code> '
          'is after puck drop, which happens on 1.3% of NHL rows. The '
          'form columns are still safe &mdash; the NHL form writer '
          'bounds on <code>game_date lt. this game</code> &mdash; but '
          'the ratings were stamped late, so read them as '
          'description.</p>\n')
    elif pre is None:
        A('        <p class="note">Stats timing unknown &mdash; '
          '<code>computed_at</code> or <code>commence_time</code> is '
          'missing on this row, so nothing is claimed either way.</p>\n')
    A('      </div>\n\n')

    # ---- the side rail ----------------------------------------------------
    A('      <div class="side">\n')
    if hml is not None or aml is not None:
        # An American moneyline must carry its sign: `num()` drops the
        # plus, so a +237 underdog rendered as a bare "237" and reads like
        # a favourite at a glance.
        def _ml(v):
            return '&mdash;' if v is None else f'{v:+.0f}'
        A('        <p class="cap">Moneyline</p>\n'
          f'        <p class="ml">{esc(at)} {_ml(aml)} '
          f'&nbsp;&middot;&nbsp; {esc(ht)} {_ml(hml)}</p>\n')
    A(goalie_block(c, ht, at))
    A(h2h_block(c))

    proj = ''
    for col, lbl in PROJECTIONS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = '' if cs is None else f'{abs(v - cs):.1f} off the close'
        proj += (f'          <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{v:+.1f}</td>'
                 f'<td class="gm">{edge}</td></tr>\n')
    for col, lbl in PROJ_TOTALS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = '' if ct is None else f'{abs(v - ct):.1f} off the close'
        proj += (f'          <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{v:.1f}</td>'
                 f'<td class="gm">{edge}</td></tr>\n')
    hg, ag = f(c.get('projected_home_goals')), f(c.get('projected_away_goals'))
    if hg is not None and ag is not None:
        proj += (f'          <tr><th>projected score</th>'
                 f'<td class="bl">{ag:.2f} / {hg:.2f}</td>'
                 f'<td class="gm">away / home</td></tr>\n')
    wp = f(c.get('projected_home_wp'))
    if wp is not None:
        pm = f(c.get('projected_home_ml'))
        proj += (f'          <tr><th>home win prob</th>'
                 f'<td class="bl">{wp * 100 if wp <= 1 else wp:.1f}%</td>'
                 f'<td class="gm">'
                 f'{"fair ML " + num(pm, 0) if pm is not None else ""}'
                 f'</td></tr>\n')
    if proj:
        A('        <p class="cap">Our own number</p>\n'
          '        <table class="bn">\n'
          '          <thead><tr><th>Model</th><th class="bl">projection</th>'
          '<th>vs market</th></tr></thead>\n          <tbody>\n'
          + proj + '          </tbody>\n        </table>\n')

    fh, fa = forms.get(ht), forms.get(at)
    if fh or fa:
        def _rec(d):
            if not d:
                return '&mdash;'
            # pct() returns a FRACTION and returns None on 0-0, so the
            # percentage is omitted rather than printed as 0.0% on a team
            # with no graded puck lines yet.
            _p = pct(d['aw'], d['al'])
            _pl = (f'{d["aw"]}-{d["al"]}'
                   + (f'-{d["ap"]}' if d['ap'] else '')
                   + ' PL'
                   + (f' ({_p * 100:.1f}%)' if _p is not None else ''))
            _ot = (f' ({d["otw"]} in OT/SO)' if d['otw'] else '')
            return (f'{d["w"]}-{d["l"]} SU{_ot} &middot; {_pl} &middot; '
                    f'{d["ov"]}-{d["un"]} O/U on {gm(d["n"])}')
        A('        <p class="cap">Form, from final scores only</p>\n'
          f'        <p class="ours">{esc(at)} {_rec(fa)}</p>\n'
          f'        <p class="ours">{esc(ht)} {_rec(fh)}</p>\n')

    fl = flow_line(c, ht, at)
    if fl.strip():
        A('        <p class="cap">Money flow</p>\n' + fl)
    A('      </div>\n    </div>\n  </article>\n')
    return ''.join(L)


def build(date: str, out_path: Path) -> int:
    ctx = plain(CTX_TABLE, {'select': '*', 'game_date': f'eq.{date}',
                            'order': f'{TIP_COL}.asc', 'limit': '100'})
    print(f'=== NHL factor board · {date} ===')
    print(f'  {CTX_TABLE} {date}: {len(ctx)} game(s)')
    if not ctx:
        print('  nothing to render')
        return 1

    season = ctx[0].get('season')
    # ══ THE FORM WINDOW MUST BE BOUNDED TO THIS SEASON ════════════════
    # An unbounded `game_date lt.{date}` with a 1,000-row cap reaches back
    # to 2026-03-07 -- the back half of the PREVIOUS season. Measured: the
    # off-season gap in nhl_game_results is 2026-06-14 -> 2026-09-19, so a
    # 1,000-row window silently blended two seasons into every form record.
    # Ordering desc kept the NEWEST rows (so this was not the capped-scan
    # trap), but it still counted last season's games as this season's form.
    # September 1 of the season year is a safe floor: the NHL never starts
    # before September.
    floor = f'{season}-09-01' if season else f'{int(date[:4]) - 1}-09-01'
    res = plain(RES_TABLE, {
        'select': 'game_date,home_team,away_team,home_score,away_score,'
                  'spread_result,total_result,went_to_ot,went_to_so,'
                  'close_puckline,close_total',
        'home_score': 'not.is.null',
        'and': f'(game_date.lt.{date},game_date.gte.{floor})',
        'order': 'game_date.desc', 'limit': '2000'})
    played = [r for r in res if floor <= str(r.get('game_date') or '') < date]
    forms = nhl_forms(played, date)
    span = (f'{min(r["game_date"] for r in played)}..'
            f'{max(r["game_date"] for r in played)}') if played else 'none'
    print(f'  {RES_TABLE}: {len(res)} row(s) in season {season} -> '
          f'{len(played)} played before {date} ({span}) -> form for '
          f'{len(forms)} team(s)')
    if len(res) >= 1000:
        print(f'  !! {len(res)} rows is at the page cap -- the form window '
              f'may be truncated; widen the pager before trusting records')

    pre_n = sum(1 for c in ctx if features_pre_game(c) is True)
    post_n = sum(1 for c in ctx if features_pre_game(c) is False)
    unk_n = len(ctx) - pre_n - post_n
    print(f'  ratings computed pre-game {pre_n}/{len(ctx)}, post {post_n}, '
          f'unknown {unk_n}')

    flow_n = sum(1 for c in ctx if c.get('oddscrowd_snapshot'))
    print(f'  money flow present on {flow_n}/{len(ctx)}')
    gconf = sum(1 for c in ctx if c.get('home_goalie_confirmed')
                and c.get('away_goalie_confirmed'))
    print(f'  both goalies confirmed on {gconf}/{len(ctx)}')

    cards = ''.join(game_card(c, forms) for c in ctx)
    # The shared head carries the fonts, the light/dark variables and the
    # claude:search tag the artifact host requires right after <title>.
    html = (_tpl.doc_head('NHL', f'NHL factor board {esc(date)}')
            + '<div class="wrap">\n<header class="top">\n'
            + '  <p class="eyebrow">Sweat Stats &middot; factor doc</p>\n'
            + f'  <h1>NHL factor board &mdash; {esc(date)}</h1>\n'
            + f'  <p class="dek">{len(ctx)} game(s). Puck line shown as the '
              f'HOME team\'s own number: a negative figure means the home '
              f'side is laying.</p>\n'
            + f'  <p class="note">Form records come from stored grades in '
              f'<code>{RES_TABLE}</code>, never recomputed. Money flow '
              f'carries its capture time; nothing on this page attaches a '
              f'hit rate to it.</p>\n'
            + '</header>\n'
            + f'<h2>Games</h2>\n{cards}'
            + f'<footer>\n  <p>Built by build_nhl_snapshot_page.py '
              f'{dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z from '
              f'{CTX_TABLE} + {RES_TABLE}. Every figure is queried at build '
              f'time; none of it is stored prose.</p>\n</footer>\n'
            + '</div>\n</body>\n</html>\n')
    out_path.write_text(html, encoding='utf-8')
    print(f'  wrote {out_path.name} ({len(html):,} bytes)')
    return 0


def self_test() -> int:
    ok = [0, 0]

    def chk(cond, label):
        ok[1] += 1
        if cond:
            ok[0] += 1
        print(f'  {"ok  " if cond else "FAIL"} {label}')

    # stored-grade vocabulary
    chk(cover_from({'spread_result': 'home_covered'}) == 'H',
        'home_covered -> H')
    chk(cover_from({'spread_result': 'AWAY_COVERED'}) == 'A',
        'case-insensitive away_covered -> A')
    chk(cover_from({'spread_result': None}) is None, 'None grade -> None')
    chk(cover_from({'spread_result': 'nonsense'}) is None,
        'an unknown grade is None, never silently a cover')
    chk(total_from({'total_result': 'over'}) == 'O', 'over -> O')
    chk(total_from({'total_result': 'push'}) == 'P', 'total push -> P')

    # the convention must not be re-implemented via the NCAAB helper
    src = Path(__file__).read_text(encoding='utf-8')
    imports = re.search(r'from build_game_snapshot_page import \(([^)]*)\)',
                        src)
    body = re.sub(r'#.*', '', imports.group(1)) if imports else ''
    imported = {x.strip() for x in body.split(',') if x.strip()}
    chk('spread_cover' not in imported,
        f'spread_cover is NOT imported (imports: {sorted(imported)})')
    # The needle is assembled rather than written out, so this assertion
    # cannot match its own source text and fail forever.
    needle = 'spread_' + 'cover' + '('
    chk(needle not in src,
        'the NCAAB cover helper is never CALLED -- grades are read instead')

    # form counting
    rows = [
        {'game_date': '2026-12-01', 'home_team': 'A', 'away_team': 'B',
         'home_score': 4, 'away_score': 2, 'spread_result': 'home_covered',
         'total_result': 'over', 'went_to_ot': False, 'went_to_so': False},
        {'game_date': '2026-12-02', 'home_team': 'B', 'away_team': 'A',
         'home_score': 3, 'away_score': 2, 'spread_result': 'away_covered',
         'total_result': 'under', 'went_to_ot': True, 'went_to_so': False},
        # after the cutoff -- must be ignored entirely
        {'game_date': '2026-12-20', 'home_team': 'A', 'away_team': 'B',
         'home_score': 9, 'away_score': 0, 'spread_result': 'home_covered',
         'total_result': 'over', 'went_to_ot': False, 'went_to_so': False},
    ]
    fm = nhl_forms(rows, '2026-12-10')
    chk(fm['A']['n'] == 2, 'A played 2 games before the cutoff')
    chk(fm['A']['w'] == 1 and fm['A']['l'] == 1, 'A is 1-1 SU')
    chk(fm['A']['aw'] == 2 and fm['A']['al'] == 0,
        'A is 2-0 on the puck line (won it home AND away)')
    chk(fm['B']['aw'] == 0 and fm['B']['al'] == 2, 'B is 0-2 on the puck line')
    chk(fm['A']['ov'] == 1 and fm['A']['un'] == 1, 'A is 1-1 O/U')
    chk(fm['B']['otw'] == 1,
        "B's win is flagged as an OT win, which an SU record alone hides")
    chk('A' in fm and fm['A']['n'] == 2,
        'the 12-20 game after the cutoff is excluded')

    # the puck line prints RAW, unlike the NFL board
    card = game_card({'home_team': 'HOME', 'away_team': 'AWAY',
                      'close_puckline': -1.5, 'close_total': 6.0,
                      'commence_time': '2026-12-14T23:00:00Z',
                      'computed_at': '2026-12-14T12:00:00Z'}, {})
    chk('HOME -1.5' in card,
        'a home favourite renders as HOME -1.5, not +1.5 (home handicap)')
    chk('+1.5' not in card.split('total')[0],
        'the sign is not flipped the way the NFL board flips it')

    # pre-game detection
    chk(features_pre_game({'computed_at': '2026-12-14T12:00:00Z',
                           'commence_time': '2026-12-14T23:00:00Z'}) is True,
        'computed before puck drop -> True')
    chk(features_pre_game({'computed_at': '2026-12-15T02:00:00Z',
                           'commence_time': '2026-12-14T23:00:00Z'}) is False,
        'computed after puck drop -> False')
    chk(features_pre_game({'commence_time': '2026-12-14T23:00:00Z'}) is None,
        'a missing stamp is None, not an assumption of safety')

    # goalie confirmation must be visible
    gb = goalie_block({'home_goalie': 'Keeper H', 'away_goalie': 'Keeper A',
                       'home_goalie_confirmed': True,
                       'away_goalie_confirmed': False,
                       'home_goalie_sv_pct': 0.915}, 'HOME', 'AWAY')
    chk('confirmed' in gb and 'projected' in gb,
        'a confirmed start and a projected start are labelled differently')

    # rate formatting -- the bug this board inherited from the NFL one
    r = row_html('X', 1.0, 2.0, True)
    chk('0.4166' not in r, 'no raw fraction leaks into a factor row')

    # Direction marking. `'win' in html` would pass just as happily when the
    # mark lands on the WRONG side, which is the only way this can be wrong,
    # so these assert WHICH value cell carries it -- away first, home second.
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

    chk(_marked(row_html('Expected goals for / 60', 2.4, 3.1, True,
                         a_name='A', h_name='H')) == 'h',
        'higher-better marks the HOME cell when home is higher')
    chk(_marked(row_html('Expected goals for / 60', 3.1, 2.4, True,
                         a_name='A', h_name='H')) == 'a',
        'higher-better marks the AWAY cell when away is higher')
    chk(_marked(row_html('Expected goals against / 60', 3.1, 2.4, False,
                         a_name='A', h_name='H')) == 'h',
        'lower-better marks the HOME cell when home concedes fewer')
    chk(_marked(row_html('Expected goals against / 60', 2.4, 3.1, False,
                         a_name='A', h_name='H')) == 'a',
        'lower-better marks the AWAY cell when away concedes fewer')
    chk(_marked(row_html('X', 2.0, 2.0, True)) is None,
        'an exact tie marks neither side')
    chk(row_html('X', None, None, True) == '',
        'both sides missing -> no row at all')
    chk('Flyers' in row_html('X', 1.0, 2.0, True, a_name='Devils',
                             h_name='Flyers'),
        'the better column names the credited team')
    _r = row_html('X', 1.0, 2.0, True, a_name='A', h_name='H')
    chk('class="who"' in _r and 'class="bl"' not in _r,
        'rows use the shared table.st vocabulary, not the old bl/n cells')
    # the rank note must survive the port: the "#7" beside a value
    chk('#7' in row_html('Strength of record', 1.0, 2.0, True, '', '#7',
                         a_name='A', h_name='H'),
        'a rank note still renders beside its value')
    fm2 = nhl_forms([], '2026-12-10')
    chk(fm2 == {}, 'no games means no teams, not a 0-0 row')

    print(f'\n{"ALL PASS" if ok[0] == ok[1] else f"{ok[1]-ok[0]} FAILED"} '
          f'({ok[0]}/{ok[1]})')
    return 0 if ok[0] == ok[1] else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--date', default=None, help='YYYY-MM-DD (default: ET today)')
    ap.add_argument('--out', default=None, help='output HTML path')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    date = a.date or et_today()
    out = Path(a.out) if a.out else _HERE / f'nhl_board_{date}.html'
    return build(date, out)


if __name__ == '__main__':
    raise SystemExit(main())
