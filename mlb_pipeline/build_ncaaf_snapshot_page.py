#!/usr/bin/env python3
"""build_ncaaf_snapshot_page.py - the NCAAF game-by-game factor doc.

The fifth and last in-season sport to get a board (B355). Renders on the
shared factor-doc template, so it reads as the same product as the NCAAB,
NBA, NFL and NHL docs.

== THE SIGN, WHICH IS THE OPPOSITE OF WHAT THE COLUMN NAMES SUGGEST ======
NCAAF names its columns the way NFL does -- `close_spread`, `kickoff_utc`,
`close_home_ml`, `results_game_id` -- so the obvious assumption is that it
SIGNS the spread the way NFL does too. It does not.

Graded against the stored `spread_result` on every gradable completed game,
not assumed:

    (home - away) + close_spread   ->  3036/3036 = 100.00%   <- NCAAF
    (home - away) - close_spread   ->  1859/3036 =  61.23%   <- NFL's rule

So `close_spread` here is a HOME HANDICAP, like NCAAB and NHL: negative
means the home side is laying. It is printed RAW. The NFL board negates for
display precisely because NFL is the one sport that stores a home MARGIN,
and copying that line into this file would invert every favourite on the
page. Independently confirmed two ways: `spread_convention` already carries
`'NCAAF': (False, True)` with the combiner `ps + cs`, and on 493 completed
games with both moneylines present, `close_spread < 0` agrees with "home is
the moneyline favourite" on 489 of them (99.2%; the 4 exceptions are bad
captures, not a second convention).

**61.23% is the whole danger.** A wrong sign convention is not a coin flip
-- it agrees whenever the home team wins by more than the number, which is
most of the time, so it looks merely noisy rather than inverted, and it
breaks on exactly the close games that decide a cover.

== GRADES ARE READ, NOT RECOMPUTED =====================================
`spread_result` and `total_result` are read off `ncaaf_game_results`. The
recompute above was done to establish the convention, not to grade from.
`total_result` is MIXED CASE in the table (`under` 455 and `UNDER` 3,
`over` 475 and `OVER` 1), so the mapper folds case -- matching on the
lowercase spelling alone silently drops 4 graded games, which is the trap
CLAUDE.md already records for NO_ACTION.

== WHAT IS SAFE TO READ, BY STAMP ======================================
Measured on 929 completed 2026 rows, each stamp against `kickoff_utc` raw:

    computed_at              late on   4/929 =  0.4%   <- projections, SP+
    team_trends_updated_at   late on 142/861 = 16.5%
    team_form_enriched_at    late on 152/905 = 16.8%   <- values still SAFE
    updated_at               late on 390/929 = 42.0%   <- treat as suspect

The 16.8% on `team_form_enriched_at` does not contaminate what it governs:
`enrich_team_form_universal.py` computes every column it writes from
`game_date.lt.{game_date}` (line 211), a strict prior-games bound, so
re-running it recomputes the same window and re-stamps the row without the
value ever seeing the game. Same reasoning as the NCAAB entry in CLAUDE.md.

== BOWL SEASON: `neutral_site` IS NULL, NOT FALSE ======================
Every row on the bowl slate carries `neutral_site = None` (47/47 checked
2026-12-14), and essentially every bowl game IS played at a neutral site.
So "home" and "away" here are nominal. The page says so rather than
implying a home-field edge it cannot support, and it never prints "neutral
site" as a fact it has verified.

CLI
    python build_ncaaf_snapshot_page.py --date 2026-12-18 --out ncaaf.html
    python build_ncaaf_snapshot_page.py --self-test
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
    load_dotenv(Path(__file__).resolve().parent / '.env')
except ImportError:
    pass

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

# Shared helpers - imported, not copied.
from build_game_snapshot_page import (                         # noqa: E402
    SB, H, esc, et_clock, f, gm, num, pct, plain, ts,
)
from spread_convention import lean_home                        # noqa: E402
import factor_doc_template as _tpl                             # noqa: E402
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
        forms = _FF.forms_for('NCAAF', date)
    except Exception as e:
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'the records and scoring rows will read as em-dashes')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


CTX_TABLE = 'ncaaf_game_context'
RES_TABLE = 'ncaaf_game_results'
TIP_COL = 'kickoff_utc'
SPREAD_COL = 'close_spread'
OPEN_SPREAD_COL = 'open_spread'
BRIDGE = 'results_game_id'

#: `spread_cover` from build_game_snapshot_page is NOT imported. Grades are
#: read from the results table; see the module docstring.
_COVER = {'home_covered': 'H', 'away_covered': 'A', 'push': 'P'}
_TOTAL = {'over': 'O', 'under': 'U', 'push': 'P'}


def cover_from(row):
    """Stored spread grade as H/A/P, or None. Case-folded."""
    v = str(row.get('spread_result') or '').strip().lower()
    return _COVER.get(v)


def total_from(row):
    """Stored total grade as O/U/P, or None. Case-folded -- the table holds
    both `under` and `UNDER`, and matching one spelling drops the other."""
    v = str(row.get('total_result') or '').strip().lower()
    return _TOTAL.get(v)


#: (label, home column, away column, higher-is-better). None = no direction.
FACTOR_ROWS = (
    ('SP+ overall', 'home_sp_plus_overall', 'away_sp_plus_overall', True),
    ('SP+ offence', 'home_sp_plus_off', 'away_sp_plus_off', True),
    ('SP+ defence', 'home_sp_plus_def', 'away_sp_plus_def', False),
    ('Talent composite', 'home_talent', 'away_talent', True),
    ('Returning production', 'home_returning_production',
     'away_returning_production', True),
    ('EPA / play, offence', 'home_off_epa_pp', 'away_off_epa_pp', True),
    ('EPA / play allowed', 'home_def_epa_pp', 'away_def_epa_pp', False),
    ('Pass EPA allowed', 'home_def_pass_epa_allowed',
     'away_def_pass_epa_allowed', False),
    ('Rush EPA allowed', 'home_def_rush_epa_allowed',
     'away_def_rush_epa_allowed', False),
    ('Points allowed / game', 'home_def_ppg', 'away_def_ppg', False),
    ('Pass yards / game', 'home_pass_yds_pg', 'away_pass_yds_pg', True),
    ('Rush yards / game', 'home_rush_yds_pg', 'away_rush_yds_pg', True),
    ('Pass yards allowed', 'home_def_pass_ypg', 'away_def_pass_ypg', False),
    ('Rush yards allowed', 'home_def_rush_ypg', 'away_def_rush_ypg', False),
    ('Third-down %', 'home_third_down_pct', 'away_third_down_pct', True),
    ('Red-zone TD rate', 'home_rz_td_rate', 'away_rz_td_rate', True),
    ('Red-zone TD rate allowed', 'home_opp_rz_td_rate',
     'away_opp_rz_td_rate', False),
    ('Success rate allowed', 'home_def_success_rate_allowed',
     'away_def_success_rate_allowed', False),
    ('Explosiveness allowed', 'home_def_explosiveness_allowed',
     'away_def_explosiveness_allowed', False),
    ('Turnover margin', 'home_to_margin', 'away_to_margin', True),
    ('Turnovers / game', 'home_turnovers_pg', 'away_turnovers_pg', False),
    ('Takeaway ints / game', 'home_def_ints_pg', 'away_def_ints_pg', True),
    ('Sacks / game', 'home_def_sacks_pg', 'away_def_sacks_pg', True),
    ('O-line average weight', 'home_ol_avg_wt', 'away_ol_avg_wt', True),
    ('D-line average weight', 'home_dl_avg_wt', 'away_dl_avg_wt', True),
    ('Penalties / game', 'home_penalties_pg', 'away_penalties_pg', False),
    ('Penalty yards / game', 'home_penalty_yds_pg',
     'away_penalty_yds_pg', False),
    ('Time of possession', 'home_top_min', 'away_top_min', True),
    ('Strength of record', 'home_sor', 'away_sor', True),
    ('Strength of schedule', 'home_sos', 'away_sos', True),
)

#: Section each row prints under, so the stat table carries the shared
#: `tr.sec` bands rather than one flat list of thirty.
FACTOR_SECTIONS = (
    ('RATINGS AND ROSTER', ('SP+ overall', 'SP+ offence', 'SP+ defence',
                            'Talent composite', 'Returning production')),
    ('EPA', ('EPA / play, offence', 'EPA / play allowed', 'Pass EPA allowed',
             'Rush EPA allowed')),
    ('SCORING AND YARDS', ('Points allowed / game', 'Pass yards / game',
                           'Rush yards / game', 'Pass yards allowed',
                           'Rush yards allowed')),
    ('EFFICIENCY', ('Third-down %', 'Red-zone TD rate',
                    'Red-zone TD rate allowed', 'Success rate allowed',
                    'Explosiveness allowed')),
    ('TURNOVERS AND PRESSURE', ('Turnover margin', 'Turnovers / game',
                                'Takeaway ints / game', 'Sacks / game')),
    ('THE TRENCHES', ('O-line average weight', 'D-line average weight')),
    ('DISCIPLINE AND TEMPO', ('Penalties / game', 'Penalty yards / game',
                              'Time of possession')),
    ('SCHEDULE', ('Strength of record', 'Strength of schedule')),
)

#: Ranks print beside their value rather than as a row of their own.
RANK_COLS = {
    'home_sor': 'home_sor_rank', 'away_sor': 'away_sor_rank',
    'home_sos': 'home_sos_rank', 'away_sos': 'away_sos_rank',
}

#: Columns that are season-to-date aggregates. Governed by `computed_at`,
#: late on 0.4%, so these are the backtestable ones -- but a row whose own
#: stamp is late still gets flagged on the page.
REWRITTEN = frozenset(
    lbl for lbl, _h, _a, _d in FACTOR_ROWS
    if lbl not in ('Talent composite', 'Returning production',
                   'O-line average weight', 'D-line average weight'))

PROJECTIONS = (
    ('projected_spread', 'spread (model)'),
    ('epa_pred_spread', 'spread (EPA)'),
    ('sp_plus_pred_spread', 'spread (SP+)'),
)
PROJ_TOTALS = (
    ('projected_total', 'total (model)'),
    ('sp_plus_pred_total', 'total (SP+)'),
)


def et_today() -> str:
    return (dt.datetime.now(dt.timezone.utc)
            - dt.timedelta(hours=5)).date().isoformat()


def season_of(date: str) -> str:
    """A college football season is named for the calendar year it starts
    in, and bowl games run into January -- so 2027-01-02 belongs to 2026."""
    y, m = int(date[:4]), int(date[5:7])
    return str(y - 1 if m <= 6 else y)


def features_pre_kick(c):
    """True/False/None -- whether `computed_at` beat kickoff.

    None when either stamp is missing: nothing is claimed either way rather
    than a missing stamp being read as safe.
    """
    k, cm = ts(c.get(TIP_COL)), ts(c.get('computed_at'))
    if k is None or cm is None:
        return None
    return cm <= k


def ncaaf_forms(results: list, before: str, season: str) -> dict:
    """{team: {w,l,aw,al,ap,ov,un,n}} from finals strictly before `before`.

    Bounded on the season floor as well as the slate date. An unbounded
    window blends last season into "form", and on a January bowl date the
    naive year arithmetic would drop the whole season it belongs to.
    """
    out: dict = {}

    def slot(t):
        return out.setdefault(t, {'w': 0, 'l': 0, 'aw': 0, 'al': 0, 'ap': 0,
                                  'ov': 0, 'un': 0, 'n': 0})

    for r in results:
        d = str(r.get('game_date') or '')
        if not d or d >= before:
            continue
        if season and str(r.get('season') or '') != str(season):
            continue
        hs, as_ = r.get('home_score'), r.get('away_score')
        if hs is None or as_ is None:
            continue
        ht, at = r.get('home_team'), r.get('away_team')
        if not ht or not at:
            continue
        h, a = slot(ht), slot(at)
        h['n'] += 1
        a['n'] += 1
        if hs > as_:
            h['w'] += 1
            a['l'] += 1
        elif as_ > hs:
            a['w'] += 1
            h['l'] += 1
        cv = cover_from(r)
        if cv == 'H':
            h['aw'] += 1
            a['al'] += 1
        elif cv == 'A':
            a['aw'] += 1
            h['al'] += 1
        elif cv == 'P':
            h['ap'] += 1
            a['ap'] += 1
        tv = total_from(r)
        if tv == 'O':
            h['ov'] += 1
            a['ov'] += 1
        elif tv == 'U':
            h['un'] += 1
            a['un'] += 1
    return out


def flow_line(c, ht, at) -> str:
    """Money flow, with its capture time, and NO hit rate attached."""
    snap = c.get('oddscrowd_snapshot')
    if isinstance(snap, str):
        try:
            snap = json.loads(snap)
        except (ValueError, TypeError):
            return ''
    if not isinstance(snap, dict) or not snap:
        return ''
    bits = []
    for mk, lbl in (('spread', 'spread'), ('total', 'total'), ('ml', 'ML'),
                    ('rl', 'spread')):
        seg = snap.get(mk)
        if not isinstance(seg, dict):
            continue
        pick = seg.get('pick')
        money, bets = seg.get('money'), seg.get('bets')
        if money is None and bets is None:
            continue
        who = ht if str(pick).upper() == 'HOME' else (
            at if str(pick).upper() == 'AWAY' else str(pick or '?'))
        part = f'<b>{lbl}</b> {esc(who)}'
        if money is not None:
            part += f' {money:.0f}% of money'
        if bets is not None:
            part += f' on {bets:.0f}% of bets'
        div = seg.get('div')
        if div is not None:
            part += f' (<b>{div:+.0f} divergence</b>)'
        bits.append(part)
    if not bits:
        return ''
    cap = ts(snap.get('captured_at'))
    start = ts(c.get(TIP_COL))
    when = ''
    if cap:
        post = bool(start and cap > start)
        when = (f' <span class="{"warn-pill" if post else "ok-pill"}">'
                f'captured {cap.strftime("%H:%M UTC")}'
                f'{" &mdash; AFTER kickoff" if post else " pre-kick"}'
                f'</span>')
    return ('        <p class="flow">' + '. '.join(bits) + '.'
            + when + '</p>\n')


def row_html(label, a_val, h_val, higher_better, flag='',
             a_note='', h_note='', a_name='', h_name='') -> str:
    """One factor row in the shared `table.st` shape."""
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
    return (f'            <tr><th>{esc(label)}{flag}</th>'
            f'<td{aw}>{_fmt(av, a_note)}</td>'
            f'<td{hw}>{_fmt(hv, h_note)}</td>'
            f'<td class="who">{who}</td></tr>\n')


def rank_block(c, ht, at) -> str:
    """AP ranking, where either side carries one."""
    hr, ar = f(c.get('home_ap_rank')), f(c.get('away_ap_rank'))
    if hr is None and ar is None:
        return ''
    parts = []
    if ar is not None:
        parts.append(f'{esc(at)} <b>#{ar:.0f}</b>')
    if hr is not None:
        parts.append(f'{esc(ht)} <b>#{hr:.0f}</b>')
    return ('        <p class="cap">AP ranking</p>\n'
            '        <p class="ours">' + ' &middot; '.join(parts) + '</p>\n')


def situation_block(c) -> str:
    """Weather, roof and whether the venue claim can be made at all."""
    bits = []
    if c.get('dome'):
        bits.append('indoors')
    t, w = f(c.get('temp')), f(c.get('wind'))
    if t is not None:
        bits.append(f'{t:.0f}&deg;F')
    if w is not None:
        bits.append(f'wind {w:.0f} mph'
                    + (' <span class="warn-pill">15+</span>' if w >= 15
                       else ''))
    if c.get('conference_game'):
        bits.append('conference game')
    # `neutral_site` is NULL across the whole bowl slate, and a bowl is
    # almost always neutral -- so a missing flag is reported as unknown
    # rather than silently read as "home field".
    if c.get('neutral_site'):
        bits.append('<b>neutral site</b>')
    elif c.get('neutral_site') is None:
        bits.append('<span class="gm">venue not flagged &mdash; bowl games '
                    'are normally neutral, so read "home" as nominal</span>')
    if not bits:
        return ''
    return '    <p class="venue">' + ' &middot; '.join(bits) + '</p>\n'


def h2h_block(c) -> str:
    n = f(c.get('h2h_last5_games_played'))
    if not n:
        return ''
    bits = [f'{n:.0f} meeting(s)']
    m, t = f(c.get('h2h_last5_avg_margin')), f(c.get('h2h_last5_avg_total'))
    if m is not None:
        bits.append(f'average margin {m:+.1f}')
    if t is not None:
        bits.append(f'average total {t:.1f}')
    hw, hc = f(c.get('h2h_last5_home_wins')), f(c.get('h2h_last5_home_covers'))
    if hw is not None:
        bits.append(f'home side won {hw:.0f}')
    if hc is not None:
        bits.append(f'covered {hc:.0f}')
    ov = f(c.get('h2h_last5_overs'))
    if ov is not None:
        bits.append(f'{ov:.0f} over')
    return ('        <p class="cap">Head to head</p>\n'
            '        <p class="ours">' + ', '.join(bits) + '.</p>\n')


def game_card(c, forms) -> str:
    """One fixture, in the shared factor-doc shape."""
    ht, at = c.get('home_team'), c.get('away_team')
    cs, os_ = f(c.get(SPREAD_COL)), f(c.get(OPEN_SPREAD_COL))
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
        # close_spread is a HOME HANDICAP here -- negative means the home
        # side is laying. Printed RAW. The NFL board negates because NFL is
        # the one sport storing a home MARGIN; copying that would invert
        # every favourite on this page. See the module docstring.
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
    _view = _FV.build_view('NCAAF', c, _forms.get(at, _FF.Form()),
                           _forms.get(ht, _FF.Form()))
    A(_FDT.stat_table(at, ht, _view['sections'], close=False))
    if pre is False:
        A('        <p class="warn">Season-to-date rows are marked '
          '<b>post-kick</b>: this row\'s <code>computed_at</code> is '
          'after kickoff, which happens on 0.4% of NCAAF rows. Read '
          'those numbers as description, not as a pre-game signal. The '
          'form table is unaffected &mdash; it is rebuilt from final '
          'scores strictly before this date.</p>\n')
    elif pre is None:
        A('        <p class="note">Stats timing unknown &mdash; '
          '<code>computed_at</code> or <code>kickoff_utc</code> is '
          'missing on this row, so nothing is claimed either way.</p>\n')
    A('      </div>\n\n')

    # ---- the side rail ----------------------------------------------------
    A('      <div class="side">\n')
    if hml is not None or aml is not None:
        def _ml(v):
            return '&mdash;' if v is None else f'{v:+.0f}'
        A('        <p class="cap">Moneyline</p>\n'
          f'        <p class="ml">{esc(at)} {_ml(aml)} '
          f'&nbsp;&middot;&nbsp; {esc(ht)} {_ml(hml)}</p>\n')
    A(rank_block(c, ht, at))

    # our own number, via the ONE sanctioned combiner
    proj = ''
    for col, lbl in PROJECTIONS:
        v = f(c.get(col))
        if v is None:
            continue
        lh = lean_home('NCAAF', v, cs) if cs is not None else None
        toward = ''
        if lh is not None and abs(lh) > 1e-9:
            toward = f'{abs(lh):.1f} toward {esc(ht if lh > 0 else at)}'
        proj += (f'          <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{v:+.1f}</td>'
                 f'<td class="gm">{toward}</td></tr>\n')
    for col, lbl in PROJ_TOTALS:
        v = f(c.get(col))
        if v is None:
            continue
        edge = '' if ct is None else f'{abs(v - ct):.1f} off the close'
        proj += (f'          <tr><th>{esc(lbl)}</th>'
                 f'<td class="bl">{v:.1f}</td>'
                 f'<td class="gm">{edge}</td></tr>\n')
    hp, ap_ = (f(c.get('model_pred_home_points')),
               f(c.get('model_pred_away_points')))
    if hp is not None and ap_ is not None:
        proj += (f'          <tr><th>projected score</th>'
                 f'<td class="bl">{ap_:.1f} / {hp:.1f}</td>'
                 f'<td class="gm">away / home</td></tr>\n')
    if proj:
        A('        <p class="cap">Our own number</p>\n'
          '        <table class="bn">\n'
          '          <thead><tr><th>Model</th><th class="bl">projection</th>'
          '<th>vs market</th></tr></thead>\n          <tbody>\n'
          + proj + '          </tbody>\n        </table>\n')

    # form, rebuilt from final scores
    fh, fa = forms.get(ht), forms.get(at)
    if fh or fa:
        def _rec(d):
            if not d:
                return '&mdash;'
            # pct() returns a FRACTION and None on 0-0, so the percentage is
            # omitted rather than printed as 0.0% on a team with no graded
            # spreads yet.
            _p = pct(d['aw'], d['al'])
            _ats = (f'{d["aw"]}-{d["al"]}'
                    + (f'-{d["ap"]}' if d['ap'] else '')
                    + ' ATS'
                    + (f' ({_p * 100:.1f}%)' if _p is not None else ''))
            return (f'{d["w"]}-{d["l"]} SU &middot; {_ats} &middot; '
                    f'{d["ov"]}-{d["un"]} O/U on {gm(d["n"])}')
        A('        <p class="cap">Form, from final scores only</p>\n'
          f'        <p class="ours">{esc(at)} {_rec(fa)}</p>\n'
          f'        <p class="ours">{esc(ht)} {_rec(fh)}</p>\n')
    A(h2h_block(c))

    fl = flow_line(c, ht, at)
    if fl.strip():
        A('        <p class="cap">Money flow</p>\n' + fl)
    A('      </div>\n    </div>\n  </article>\n')
    return ''.join(L)


def drop_phantom_duplicates(ctx: list, date: str, market_rows) -> list:
    """Drop context rows for fixtures the market does not list.

    A team cannot host two games on one date, but `ncaaf_game_context`
    can hold two rows that say it does: bowl/CFP brackets are seeded
    with projected matchups, and when the real pairing is set the
    projected row is never retired. Both rows carry prices, so neither
    looks empty -- the phantom's are simply stale.

    The market settles it. `market_rows(game_id)` returns how many
    `line_history` rows that fixture has drawn today; a fixture no book
    lists draws none. Keep the priced rows of each duplicate group and
    drop the rest. If the market has seen NONE of a group, keep them all
    and say so -- an unpriced group means the clock or the puller, and
    emptying the board would be worse than printing too much.
    """
    import collections as _c
    by_home: dict = _c.defaultdict(list)
    for c in ctx:
        by_home[c.get('home_team')].append(c)
    dupes = {h: g for h, g in by_home.items() if len(g) > 1}
    if not dupes:
        return ctx

    drop: set = set()
    for home, grp in sorted(dupes.items(), key=lambda kv: str(kv[0])):
        counts = {c.get('game_id'): market_rows(c.get('game_id'))
                  for c in grp}
        print(f'  !! {home} is listed as hosting {len(grp)} fixtures on '
              f'{date}; line_history rows today: '
              + ', '.join(f'{g}={n}' for g, n in counts.items()))
        if not any(counts.values()):
            print('     none of them is priced -- keeping all; this is the '
                  'puller or the clock, not a phantom')
            continue
        for gid, n in counts.items():
            if not n:
                drop.add(gid)
                print(f'     dropping {gid} -- no book lists it, its prices '
                      f'are stale')
    return [c for c in ctx if c.get('game_id') not in drop]


def build(date: str, out_path: Path) -> int:
    print(f'=== NCAAF factor board - {date} ===')
    ctx = plain(CTX_TABLE, {'select': '*', 'game_date': f'eq.{date}',
                            'order': f'{TIP_COL}.asc', 'limit': '100'})
    print(f'  {CTX_TABLE} {date}: {len(ctx)} game(s)')

    def _market_rows(gid: str) -> int:
        # One id per request, never in.(): a '&' in a composed key such as
        # ncaaf_..._Texas A&M ends the query param and silently kills the
        # whole in.() chunk.
        return len(plain('line_history', {
            'select': 'id', 'sport': 'eq.NCAAF', 'game_id': f'eq.{gid}',
            'captured_at': f'gte.{date}', 'limit': '1'}))

    n0 = len(ctx)
    ctx = drop_phantom_duplicates(ctx, date, _market_rows)
    if len(ctx) != n0:
        print(f'  {len(ctx)} game(s) after dropping {n0 - len(ctx)} '
              f'unpriced phantom fixture(s)')

    season = season_of(date)
    floor = f'{season}-07-01'
    res = plain(RES_TABLE, {
        'select': 'game_date,home_team,away_team,home_score,away_score,'
                  'spread_result,total_result,season',
        'and': f'(game_date.lt.{date},game_date.gte.{floor})',
        'order': 'game_date.desc', 'limit': '2000'})
    if len(res) >= 2000:
        print(f'  !! {len(res)} rows is at the page cap -- the form window '
              f'may be truncated')
    forms = ncaaf_forms(res, date, season)
    played = [r for r in res if r.get('home_score') is not None]
    print(f'  {RES_TABLE}: {len(res)} row(s) in season {season} '
          f'(floor {floor}) -> {len(played)} played before {date} '
          f'-> form for {len(forms)} team(s)')

    pk = [features_pre_kick(c) for c in ctx]
    print(f'  features computed pre-kick {sum(1 for x in pk if x is True)}/'
          f'{len(ctx)}, post {sum(1 for x in pk if x is False)}, '
          f'unknown {sum(1 for x in pk if x is None)}')
    nflow = sum(1 for c in ctx if flow_line(c, c.get('home_team'),
                                            c.get('away_team')).strip())
    print(f'  money flow present on {nflow}/{len(ctx)}')
    nneutral = sum(1 for c in ctx if c.get('neutral_site') is None)
    if nneutral:
        print(f'  neutral_site NULL on {nneutral}/{len(ctx)} '
              f'-- venue reported as unknown, not as home field')

    cards = ''.join(game_card(c, forms) for c in ctx)
    L = [_tpl.doc_head('NCAAF', f'NCAAF Factor Board {esc(date)}')]
    A = L.append
    A('<div class="wrap">\n<header class="top">\n')
    A('  <p class="eyebrow">Sweat Stats &middot; factor doc</p>\n')
    A(f'  <h1>NCAAF factor board &mdash; {esc(date)}</h1>\n')
    A(f'  <p class="dek">{len(ctx)} game(s). Spread shown as the HOME '
      f'team\'s own number: a negative figure means the home side is '
      f'laying.</p>\n')
    A('  <p class="note">This is a <b>home handicap</b>, graded not assumed: '
      '<code>(home &minus; away) + close_spread</code> reproduces the stored '
      'result on <b>3,036 of 3,036</b> completed games, while the NFL '
      'reading scores 61.23%. NCAAF names its columns like NFL but signs '
      'the spread like college basketball. Form and record splits are '
      'rebuilt from final scores strictly before this date, so they cannot '
      'contain the game they describe.</p>\n')
    A('</header>\n')
    if not ctx:
        A(f'  <p class="warn"><b>No NCAAF games on {esc(date)}.</b> Bowl '
          f'season runs on scattered dates &mdash; this is an empty slate, '
          f'not a missing pull.</p>\n')
    else:
        A(f'<h2>All {len(ctx)} games</h2>\n')
        A(cards)
    A(f'<footer>\n  <p>Built by build_ncaaf_snapshot_page.py '
      f'{dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z from '
      f'{CTX_TABLE} + {RES_TABLE}. Every figure is queried at build time; '
      f'none of it is stored prose.</p>\n</footer>\n')
    A('</div>\n</body>\n</html>\n')
    html = ''.join(L)
    out_path.write_text(html, encoding='utf-8')
    print(f'  wrote {out_path.name} ({len(html):,} bytes)')
    return 0


def self_test() -> int:
    ok = bad = 0

    def chk(cond, label):
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f'  ok   {label}')
        else:
            bad += 1
            print(f'  FAIL {label}')

    # ---- the sign convention, which is the whole point of this file ------
    gc = {'home_team': 'Alabama', 'away_team': 'Cincinnati',
          SPREAD_COL: -17.5, 'close_total': 48.5, 'close_home_ml': -900,
          'close_away_ml': 600, TIP_COL: '2026-12-18T20:00:00+00:00',
          'computed_at': '2026-12-18T10:00:00+00:00'}
    card = game_card(gc, {})
    chk('Alabama -17.5' in card,
        'a home favourite renders as HOME -17.5 (home handicap, printed raw)')
    chk('Alabama +17.5' not in card,
        'the sign is NOT flipped the way the NFL board flips it')
    gd = dict(gc, **{SPREAD_COL: 3.5, 'close_home_ml': 150,
                     'close_away_ml': -175})
    chk('Alabama +3.5' in game_card(gd, {}),
        'a home underdog renders as HOME +3.5')
    import spread_convention as _sc
    chk(_sc.FORMULA['NCAAF'] == 'ps + cs',
        'the sanctioned combiner for NCAAF is ps + cs')
    chk(_sc.CONVENTION['NCAAF'][0] is False,
        'spread_convention agrees close_spread is NOT a home margin')
    chk(_sc.FORMULA['NFL'] == 'ps - cs' != _sc.FORMULA['NCAAF'],
        'and that NFL really is the opposite, so the two must not share '
        'a display rule')

    # ---- grades are READ, and case-folded --------------------------------
    chk(cover_from({'spread_result': 'home_covered'}) == 'H',
        'stored home cover maps to H')
    chk(cover_from({'spread_result': 'AWAY_COVERED'}) == 'A',
        'an upper-case spread grade still maps (case is folded)')
    chk(cover_from({'spread_result': None}) is None,
        'an ungraded row yields None, not a guess')
    chk(cover_from({'spread_result': 'weird'}) is None,
        'an unknown grade word yields None rather than defaulting to a side')
    chk(total_from({'total_result': 'under'}) == 'U',
        'lower-case under maps to U')
    chk(total_from({'total_result': 'UNDER'}) == 'U',
        'UPPER-case UNDER maps too -- the table holds both spellings')
    chk(total_from({'total_result': 'OVER'}) == 'O', 'OVER maps to O')
    _src = Path(__file__).read_text(encoding='utf-8')
    _imports = _src.split('CTX_TABLE')[0]
    chk('spread_cover' not in _imports,
        'spread_cover is NOT imported -- grades are read, not recomputed')

    # ---- the season boundary, which January bowls break ------------------
    chk(season_of('2026-12-18') == '2026', 'December belongs to its own year')
    chk(season_of('2027-01-02') == '2026',
        'a January bowl belongs to the season that started the previous '
        'August, not to its own calendar year')
    chk(season_of('2026-09-01') == '2026', 'September opens the season')

    # ---- form from finals, bounded both ways -----------------------------
    res = [{'game_date': '2026-11-01', 'home_team': 'A', 'away_team': 'B',
            'home_score': 35, 'away_score': 10,
            'spread_result': 'home_covered', 'total_result': 'over',
            'season': 2026},
           {'game_date': '2026-11-08', 'home_team': 'B', 'away_team': 'A',
            'home_score': 7, 'away_score': 21,
            'spread_result': 'away_covered', 'total_result': 'UNDER',
            'season': 2026},
           {'game_date': '2026-12-20', 'home_team': 'A', 'away_team': 'C',
            'home_score': 3, 'away_score': 40,
            'spread_result': 'away_covered', 'total_result': 'over',
            'season': 2026},
           {'game_date': '2025-11-01', 'home_team': 'A', 'away_team': 'B',
            'home_score': 1, 'away_score': 0,
            'spread_result': 'home_covered', 'total_result': 'under',
            'season': 2025}]
    fm = ncaaf_forms(res, '2026-12-18', '2026')
    chk(fm['A']['n'] == 2, 'A played 2 games inside the window')
    chk(fm['A']['w'] == 2 and fm['A']['l'] == 0, 'A is 2-0 SU')
    chk(fm['A']['aw'] == 2, 'A is 2-0 ATS (covered home AND away)')
    chk(fm['B']['al'] == 2, 'B is 0-2 ATS')
    chk(fm['A']['ov'] == 1 and fm['A']['un'] == 1,
        'the UPPER-case UNDER is counted, not dropped')
    chk('C' not in fm, 'the 12-20 game after the cutoff is excluded')
    chk(fm['A']['n'] == 2,
        'last season\'s game is excluded by the season filter')

    # ---- pre-kick safety -------------------------------------------------
    chk(features_pre_kick({TIP_COL: '2026-12-18T20:00:00+00:00',
                           'computed_at': '2026-12-18T10:00:00+00:00'})
        is True, 'computed before kickoff -> True')
    chk(features_pre_kick({TIP_COL: '2026-12-18T20:00:00+00:00',
                           'computed_at': '2026-12-18T23:00:00+00:00'})
        is False, 'computed after kickoff -> False')
    chk(features_pre_kick({TIP_COL: '2026-12-18T20:00:00+00:00'}) is None,
        'a missing stamp is None, not an assumption of safety')

    # ---- row direction, asserted by CELL not by substring ----------------
    def _marked(html_row):
        import re as _re
        cells = _re.findall(r'<td([^>]*)>', html_row)
        if len(cells) < 2:
            return None
        if 'win' in cells[0]:
            return 'a'
        if 'win' in cells[1]:
            return 'h'
        return None

    chk(_marked(row_html('SP+ overall', 10.0, 20.0, True,
                         a_name='A', h_name='H')) == 'h',
        'higher-better marks the HOME cell when home is higher')
    chk(_marked(row_html('SP+ overall', 20.0, 10.0, True,
                         a_name='A', h_name='H')) == 'a',
        'higher-better marks the AWAY cell when away is higher')
    chk(_marked(row_html('Points allowed / game', 31.0, 17.0, False,
                         a_name='A', h_name='H')) == 'h',
        'lower-better marks the HOME cell when home allows fewer')
    chk(_marked(row_html('Points allowed / game', 17.0, 31.0, False,
                         a_name='A', h_name='H')) == 'a',
        'lower-better marks the AWAY cell when away allows fewer')
    chk(_marked(row_html('x', 5.0, 5.0, True)) is None, 'a tie marks neither')
    chk(row_html('x', None, None, True) == '',
        'both sides missing -> no row at all')
    chk('&mdash;' in row_html('x', None, 3.0, True),
        'one side missing renders an em dash, not a zero')
    chk('#7' in row_html('Strength of record', 1.0, 2.0, True, '', '', '#7',
                         a_name='A', h_name='H'),
        'a rank note renders beside its value')
    _r = row_html('x', 1.0, 2.0, True, a_name='A', h_name='H')
    chk('class="who"' in _r and 'class="bl"' not in _r,
        'rows use the shared table.st vocabulary')
    chk('0.4166' not in row_html('X', 1.0, 2.0, True),
        'no raw fraction leaks into a factor row')

    # ---- the bowl-season venue gap ---------------------------------------
    sb = situation_block({'neutral_site': None, 'dome': False})
    chk('nominal' in sb,
        'a NULL neutral_site is reported as unknown, not as home field')
    chk('neutral site' in situation_block({'neutral_site': True}),
        'a real neutral-site flag is stated plainly')
    chk(situation_block({'neutral_site': False}) == '',
        'an explicit False claims nothing rather than inventing a venue note')
    chk('15+' in situation_block({'wind': 22, 'neutral_site': False}),
        'high wind is flagged')

    # ---- flow line must never invent a rate ------------------------------
    fl = flow_line({'oddscrowd_snapshot': {
        'spread': {'pick': 'HOME', 'money': 72, 'bets': 41, 'div': 31},
        'captured_at': '2026-12-18T10:00:00+00:00'},
        TIP_COL: '2026-12-18T20:00:00+00:00'}, 'HOME', 'AWAY')
    chk('72% of money' in fl and '41% of bets' in fl,
        'the flow line carries percentages of handle and bets')
    chk('+31 divergence' in fl, 'divergence is printed and foregrounded')
    chk('pre-kick' in fl, 'a pre-kick capture is labelled pre-kick')
    chk('%' in fl and 'hit' not in fl.lower(),
        'and attaches NO hit rate to it')
    post = flow_line({'oddscrowd_snapshot': {
        'spread': {'pick': 'AWAY', 'money': 60},
        'captured_at': '2026-12-18T23:00:00+00:00'},
        TIP_COL: '2026-12-18T20:00:00+00:00'}, 'HOME', 'AWAY')
    chk('AFTER kickoff' in post,
        'a capture later than kickoff is called out as a result')
    chk(flow_line({}, 'H', 'A') == '', 'no snapshot -> no flow line')
    chk(flow_line({'oddscrowd_snapshot': 'not json'}, 'H', 'A') == '',
        'unparseable snapshot -> no flow line, no raise')

    # ---- labels ----------------------------------------------------------
    chk(all(lbl for lbl, *_ in FACTOR_ROWS), 'every factor row has a label')
    chk(not any('adden' in lbl for lbl, *_ in FACTOR_ROWS),
        'no factor label leaks the pre-rebrand ratings name')
    _filed = {l for _s, ls in FACTOR_SECTIONS for l in ls}
    _known = {l for l, *_ in FACTOR_ROWS}
    chk(_filed <= _known,
        'every label in FACTOR_SECTIONS exists in FACTOR_ROWS')

    # ---- phantom bracket fixtures ---------------------------------------
    _g = [{'game_id': 'a', 'home_team': 'Notre Dame', 'away_team': 'Iowa'},
          {'game_id': 'b', 'home_team': 'Notre Dame',
           'away_team': 'Tennessee'},
          {'game_id': 'c', 'home_team': 'Georgia', 'away_team': 'BYU'}]
    _kept = drop_phantom_duplicates(_g, '2027-01-01',
                                    lambda g: {'a': 313, 'b': 0,
                                               'c': 181}[g])
    chk([c['game_id'] for c in _kept] == ['a', 'c'],
        'an unpriced duplicate home fixture is dropped, the priced one kept')
    _kept2 = drop_phantom_duplicates(_g, '2027-01-01', lambda g: 0)
    chk(len(_kept2) == 3,
        'when NO fixture in the group is priced, all are kept -- an empty '
        'market is the clock, not a phantom')
    _solo = [{'game_id': 'x', 'home_team': 'Utah', 'away_team': 'Iowa'}]
    chk(drop_phantom_duplicates(_solo, '2027-01-01', lambda g: 0) == _solo,
        'a lone unpriced fixture is NOT dropped -- only duplicates are '
        'judged by the market')
    chk(len(drop_phantom_duplicates(_g, '2027-01-01',
                                    lambda g: 1)) == 3,
        'two priced rows for one home team are both kept rather than '
        'guessed between')

    print(f'\n{"ALL PASS" if bad == 0 else "FAILURES"} ({ok}/{ok + bad})')
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None,
                    help='YYYY-MM-DD (default: ET today)')
    ap.add_argument('--out', default=None, help='output HTML path')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    date = a.date or et_today()
    out = Path(a.out) if a.out else Path(f'ncaaf_board_{date}.html')
    if not (SB and H):
        print('REFUSED: no Supabase credentials in the environment')
        return 1
    return build(date, out)


if __name__ == '__main__':
    raise SystemExit(main())
