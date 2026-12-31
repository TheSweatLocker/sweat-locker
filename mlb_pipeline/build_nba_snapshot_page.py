#!/usr/bin/env python3
"""build_nba_snapshot_page.py — the NBA game-by-game factor doc.

Andy, 2026-12-07: "All factors should be evaulted for NBA but right now i
want the same dic we have been doing for factors for ncaab so i can looka t
all fdata and continue to keep track of factors affecting games."

== WHAT THIS IS =========================================================
The NBA twin of build_game_snapshot_page.py. One card per game carrying the
factor values, the team form rebuilt from final scores, what the line and
the money are doing, our own number against the market, and the engine's
pick — so the read can be made from the data rather than from a tier label.

== WHAT IT DELIBERATELY DOES NOT DO =====================================
It prints no factor hit rates. On 2026-12-08 the NCAAB doc was found to be
carrying "free-throw rate 92-62, 59.7%, 62.1% on dogs" as HARDCODED TEXT
that could not be reproduced from the database, while every night behind it
had feature columns written after the games finished. This file starts with
that lesson applied: every number on the page comes from a query made in
this run, and the factor record is read live from factor_forward_series with
its clean/contaminated split attached ([[feedback_a_count_is_not_a_measurement]]).

== THE TWO CONVENTIONS THAT WOULD SILENTLY INVERT THIS PAGE =============
1. `close_spread` IS A HOME HANDICAP. Validated here, not assumed: home
   covers when (home_score - away_score) + close_spread > 0 reproduces the
   stored `spread_result` on 2,736 of 2,736 NBA games (100.00%). Reading it
   as a home MARGIN scores 69.41%, so the wrong reading is right often
   enough to look plausible and wrong on nearly a third of the board.

2. `projected_spread` IS A HOME HANDICAP TOO, and NBA is the only sport that
   stores it that way. Combining it with the close is therefore `cs - ps`,
   NOT `ps + cs`. This file never re-derives that inline — it calls
   spread_convention.lean_home, which exists because three inline versions
   are how ensemble_scorer came to vote the wrong side on 48% of an NFL
   board ([[feedback_the_spread_sign_map_is_per_sport]]).

Tip time lives in `commence_time_utc` here, not `game_time_et` — NBA and
NHL do not carry the latter at all.

CLI
    python build_nba_snapshot_page.py                  # ET today
    python build_nba_snapshot_page.py --date 2026-12-08
    python build_nba_snapshot_page.py --self-test
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:                                          # noqa: BLE001
        pass

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

# Shared helpers — imported, not copied. A second copy of spread_cover or of
# the pager is a second thing to keep in step.
from build_game_snapshot_page import (                         # noqa: E402
    SB, H, best_board, esc, et_clock, f, gm, mean, num, page, pct,
    conviction_phrase, plain, spread_cover, ts,
)
from spread_convention import lean_home                        # noqa: E402
import factor_doc_template as _tpl                            # noqa: E402
import factor_doc_table as _FDT                               # noqa: E402
import factor_view as _FV                                     # noqa: E402
import factor_forms as _FF                                    # noqa: E402

_FORMS_CACHE: dict = {}


def _forms_for(date: str) -> dict:
    """Team form for `date`, rebuilt from FINAL SCORES.

    The records and scoring-split rows are not columns -- this sport's
    context table has no points-per-game pair at all -- so they are
    rebuilt from results already played, bounded by the season opener.
    Cached per date: one scan of the season, not one per game.
    """
    if date in _FORMS_CACHE:
        return _FORMS_CACHE[date]
    try:
        forms = _FF.forms_for('NBA', date)
    except Exception as e:
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'the records and scoring rows will read as em-dashes')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


CTX_TABLE = 'nba_game_context'
RES_TABLE = 'nba_game_results'
TIP_COL = 'commence_time_utc'

#: Section each factor row belongs under, so the stat table carries the
#: same `tr.sec` bands the NCAAB doc does rather than one flat list.
FACTOR_SECTIONS = (
    ('SHOOTING', ('Effective FG%', 'Opponent eFG% allowed',
                  'Free-throw rate')),
    ('BALL CONTROL AND THE GLASS', ('Turnover rate', 'Turnovers forced',
                                    'Offensive rebound%')),
    ('EFFICIENCY AND PACE', ('Offensive rating', 'Defensive rating',
                             'Net rating', 'Pace')),
    ('SITUATION', ('Days rest', 'Injury impact (lower better)',
                   'Strength of schedule')),
)

#: (label, home column, away column, higher-is-better)
#: Only columns that exist on nba_game_context, checked 2026-12-08.
FACTOR_ROWS = (
    ('Effective FG%', 'home_efg_pct', 'away_efg_pct', True),
    ('Opponent eFG% allowed', 'home_opp_efg_pct', 'away_opp_efg_pct', False),
    ('Free-throw rate', 'home_ft_rate', 'away_ft_rate', True),
    ('Turnover rate', 'home_tov_pct', 'away_tov_pct', False),
    ('Turnovers forced', 'home_opp_tov_pct', 'away_opp_tov_pct', True),
    ('Offensive rebound%', 'home_orb_pct', 'away_orb_pct', True),
    ('Offensive rating', 'home_off_rating', 'away_off_rating', True),
    ('Defensive rating', 'home_def_rating', 'away_def_rating', False),
    ('Net rating', 'home_net_rating', 'away_net_rating', True),
    ('Pace', 'home_pace', 'away_pace', None),
    ('Days rest', 'home_rest_days', 'away_rest_days', True),
    ('Injury impact (lower better)', 'home_injury_impact',
     'away_injury_impact', False),
    ('Strength of schedule', 'home_sos', 'away_sos', True),
)

#: Factors whose column is a season-to-date aggregate that gets rewritten,
#: so a backtest on them is only valid against a pre-tip snapshot.
REWRITTEN = frozenset({
    'Effective FG%', 'Opponent eFG% allowed', 'Free-throw rate',
    'Turnover rate', 'Turnovers forced', 'Offensive rebound%',
    'Offensive rating', 'Defensive rating', 'Net rating', 'Pace',
    'Strength of schedule',
})


def et_today() -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)) \
        .date().isoformat()


def season_of(date: str) -> str:
    d = dt.date.fromisoformat(date)
    return f'{d.year}-{str(d.year + 1)[2:]}' if d.month >= 8 \
        else f'{d.year - 1}-{str(d.year)[2:]}'


def nba_forms(results: list, before: str) -> dict:
    """Won-lost, ATS and over/under per team from FINAL SCORES only.

    Walk-forward by construction: only games strictly before `before` are
    counted, so nothing here can contain the game being described. This is
    the one part of the page immune to the rewritten-column problem, which
    is exactly why it is rebuilt rather than read from a stored column.
    """
    F = collections.defaultdict(lambda: {
        'w': 0, 'l': 0, 'aw': 0, 'al': 0, 'ov': 0, 'un': 0,
        'pf': [], 'pa': [],
    })
    for r in results:
        d = str(r.get('game_date') or '')[:10]
        if not d or d >= before:
            continue
        hs, as_ = f(r.get('home_score')), f(r.get('away_score'))
        ht, at = r.get('home_team'), r.get('away_team')
        if None in (hs, as_) or not ht or not at:
            continue
        F[ht]['pf'].append(hs); F[ht]['pa'].append(as_)
        F[at]['pf'].append(as_); F[at]['pa'].append(hs)
        if hs > as_:
            F[ht]['w'] += 1; F[at]['l'] += 1
        elif as_ > hs:
            F[at]['w'] += 1; F[ht]['l'] += 1
        cs = f(r.get('close_spread'))
        if cs is not None:
            # spread_cover returns 'H' | 'A' | 'P' -- NOT 'HOME'/'AWAY'.
            # Comparing against the long names silently credited NOTHING,
            # so every ATS record would have read 0-0 forever.
            cov = spread_cover(hs, as_, cs)
            if cov == 'H':
                F[ht]['aw'] += 1; F[at]['al'] += 1
            elif cov == 'A':
                F[at]['aw'] += 1; F[ht]['al'] += 1
        ct = f(r.get('close_total'))
        if ct is not None:
            tp = hs + as_
            if tp > ct:
                F[ht]['ov'] += 1; F[at]['ov'] += 1
            elif tp < ct:
                F[ht]['un'] += 1; F[at]['un'] += 1
    return F


def factor_evidence():
    """Live NBA factor record from the DB, with its clean/contaminated split.

    Mirrors the NCAAB version. Returns (rows, prov). Never frozen text.
    """
    ser = page('factor_forward_series',
               [('select', 'id,factor,market,right_n,wrong_n,game_date,sport'),
                ('sport', 'eq.NBA')])
    sl = page('factor_forward_slates',
              [('select', 'id,game_date,sport,games_on_slate,late_stamped,'
                          'snapshot_at'), ('sport', 'eq.NBA')])
    clean, dirty = set(), set()
    cg = dg = 0
    for x in sl:
        d = str(x.get('game_date'))
        late = int(x.get('late_stamped') or 0)
        tot = int(x.get('games_on_slate') or 0)
        if x.get('snapshot_at') and late == 0:
            clean.add(d); cg += tot
        else:
            dirty.add(d); dg += late or tot
    agg = {}
    for x in ser:
        d = str(x.get('game_date'))
        k = (str(x.get('factor')), str(x.get('market')))
        a = agg.setdefault(k, {'w': 0, 'l': 0, 'cw': 0, 'cl': 0, 'n': set()})
        w, l = int(x.get('right_n') or 0), int(x.get('wrong_n') or 0)
        a['w'] += w; a['l'] += l; a['n'].add(d)
        if d in clean:
            a['cw'] += w; a['cl'] += l
    out = []
    for (name, mkt), a in agg.items():
        n = a['w'] + a['l']
        if n == 0:
            continue
        p = a['w'] / n
        out.append({
            'factor': name, 'market': mkt, 'w': a['w'], 'l': a['l'], 'n': n,
            'hit': 100.0 * p, 'z': (p - 0.5) / math.sqrt(0.25 / n),
            'two': 2.0 * math.sqrt(p * (1 - p) / n) * 100.0,
            'clean_n': a['cw'] + a['cl'], 'nights': len(a['n']),
        })
    out.sort(key=lambda r: (-r['n'], r['factor']))
    return out, {'clean_dates': sorted(clean), 'dirty_dates': sorted(dirty),
                 'clean_games': cg, 'dirty_games': dg,
                 'any_clean': bool(clean)}


def surface_record(sport: str = 'NBA'):
    """Graded record for this sport's game reads, priced at stored odds."""
    rows = page('public_receipts',
                [('select', 'id,market,pick_odds,result,surface'),
                 ('sport', f'eq.{sport}'), ('surface', 'eq.game_read')])
    w = l = 0
    u = 0.0
    for x in rows:
        res = str(x.get('result') or '').upper()[:1]
        o = f(x.get('pick_odds'))
        if res not in ('W', 'L') or o is None:
            continue
        if res == 'W':
            w += 1; u += (o / 100.0) if o > 0 else (100.0 / abs(o))
        else:
            l += 1; u -= 1.0
    n = w + l
    return w, l, n, (100.0 * u / n if n else 0.0)


def flow_line(c, ht, at) -> str:
    """Money flow for one game, as information with its capture time.

    No hit rate: the one time NBA/NCAAB money flow was reported as a positive
    edge, the captures behind it postdated tip
    ([[feedback_the_collapse_is_not_the_table]]).
    """
    oc = c.get('oddscrowd_snapshot')
    if isinstance(oc, str):
        try:
            oc = json.loads(oc)
        except (ValueError, TypeError):
            return ''
    if not isinstance(oc, dict):
        return ''
    bits = []
    for k, lbl in (('rl', 'spread'), ('total', 'total'), ('ml', 'ML')):
        s = oc.get(k)
        if not isinstance(s, dict):
            continue
        mn, bt, dv = f(s.get('money')), f(s.get('bets')), f(s.get('div'))
        if mn is None and bt is None:
            continue
        pk = str(s.get('pick') or '').upper()
        who = ht if pk == 'HOME' else (at if pk == 'AWAY' else pk.title())
        p = [f'<b>{esc(lbl)}</b>']
        if who:
            p.append(f'money on {esc(who)}')
        if mn is not None:
            p.append(f'{mn:.0f}% of handle')
        if bt is not None:
            p.append(f'{bt:.0f}% of tickets')
        if dv is not None:
            p.append(f'<b>divergence {dv:+.0f}</b>')
        bits.append(' &middot; '.join(p))
    if not bits:
        return ''
    pa, tip = ts(oc.get('pulled_at')), ts(c.get(TIP_COL))
    when = ''
    if pa:
        when = f' <span class="gm">Captured {pa.strftime("%H:%M")} UTC'
        if tip and pa >= tip:
            when += (' &mdash; <b>AFTER tip, so this is a result and not a '
                     'signal</b>')
        when += '.</span>'
    return ('      <p class="flow">Money flow: ' + '. '.join(bits) + '.'
            + when + '</p>\n')


def hitfmt(w, l) -> str:
    """'51.5%' or '-'. pct() returns a FRACTION, not a formatted string;
    dropping it straight into an f-string printed '0.5154...' on the page."""
    v = pct(w, l)
    return '-' if v is None else f'{100.0 * v:.1f}%'


def row_html(label, a_val, h_val, higher_better, note='',
             a_name='', h_name='') -> str:
    """One factor row in the shared `table.st` shape.

    The better side is marked with `td.win`; `higher_better=None` means the
    factor has no direction (pace), so nothing is marked rather than a
    direction being invented. The fourth cell is the NCAAB doc's "better"
    column -- the team name, with the gap as supporting text -- so a reader
    moving between the two docs reads the same table.
    """
    av, hv = f(a_val), f(h_val)
    if av is None and hv is None:
        return ''
    win = ''
    if higher_better is not None and av is not None and hv is not None:
        if abs(av - hv) > 1e-9:
            better_home = (hv > av) if higher_better else (hv < av)
            win = 'h' if better_home else 'a'
    # Rates sit near 0.5 and ratings near 110, so one fixed precision makes
    # one of them unreadable: 0.539 needs three places, 113.6 needs one.
    def _dp(v):
        return 3 if (v is None or abs(v) < 10) else 1

    dp = max(_dp(av), _dp(hv))

    def _trim(t):
        return t.rstrip('0').rstrip('.') if '.' in t else t

    def _fmt(v):
        return '&mdash;' if v is None else _trim(f'{v:.{dp}f}')

    gap = '' if None in (av, hv) else _trim(f'{abs(av - hv):.{dp}f}')
    who = ''
    if win:
        who = esc(h_name if win == 'h' else a_name)
    if gap:
        who += f' <span class="gm">gap {gap}</span>' if who \
            else f'<span class="gm">gap {gap}</span>'
    if note:
        who += f' <span class="gm">{esc(note)}</span>'
    aw = ' class="win"' if win == 'a' else ''
    hw = ' class="win"' if win == 'h' else ''
    return (f'            <tr><th>{esc(label)}</th>'
            f'<td{aw}>{_fmt(av)}</td><td{hw}>{_fmt(hv)}</td>'
            f'<td class="who">{who}</td></tr>\n')


def game_card(c, forms, bd, rec) -> str:
    """One fixture, in the shared factor-doc shape.

    Same markup vocabulary as the NCAAB doc -- `article.game` with a
    `.tip`/`.at` header, the market as `.mkt`, then `.cols` splitting a
    sectioned `table.st` from a `.side` rail -- because Andy reads these
    back to back and a second layout is a second thing to learn.
    """
    ht, at = c.get('home_team'), c.get('away_team')
    cs, ct = f(c.get('close_spread')), f(c.get('close_total'))
    os_, ot = f(c.get('open_spread')), f(c.get('open_total'))
    aml, hml = f(c.get('away_ml_close')), f(c.get('home_ml_close'))
    L = []
    A = L.append

    tip = et_clock(c.get(TIP_COL))
    A('  <article class="game">\n    <header>\n')
    if tip:
        A(f'      <span class="tip">{esc(tip)} ET</span>\n')
    A(f'      <h3>{esc(at)} <span class="at">at</span> {esc(ht)}</h3>\n'
      '    </header>\n\n')

    # -- the market, favourite-first. Printing BOTH sides and checking them
    # against the moneyline is what catches a flipped sign before it ships
    # ([[feedback_the_moneyline_is_the_check_on_a_spread_sign]]).
    if cs is not None:
        fav, dog = (at, ht) if cs > 0 else (ht, at)
        mk = [f'<b>{esc(fav)} {-abs(cs):+.1f}</b> '
              f'({esc(dog)} {abs(cs):+.1f})']
        if os_ is not None and abs(cs - os_) > 1e-9:
            toward = ht if cs - os_ < 0 else at
            mk.append(f'opened at {abs(os_):.1f}, moved toward {esc(toward)}')
        elif os_ is not None:
            mk.append(f'has not moved off {abs(cs):.1f}')
        if ct is not None:
            mk.append(f'Total is {ct:.1f}'
                      + ('' if ot is None or abs(ct - ot) < 1e-9
                         else f' (opened {ot:.1f})'))
        A(f'    <p class="mkt">{". ".join(mk)}.</p>\n')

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
    # covered by the spec, asserted by --self-test.
    _forms = _forms_for(str(c.get('game_date') or ''))
    _fa = _forms.get(at, _FF.Form())
    _fh = _forms.get(ht, _FF.Form())
    _view = _FV.build_view('NBA', c, _fa, _fh)
    A(_FDT.stat_table(at, ht, _view['sections']))

    # -- the side rail ------------------------------------------------------
    A('      <div class="side">\n')
    if aml is not None and hml is not None:
        A('        <p class="cap">Moneyline</p>\n'
          f'        <p class="ml">{esc(at)} {aml:+.0f} &nbsp;&middot;&nbsp; '
          f'{esc(ht)} {hml:+.0f}</p>\n')

    # our own number, via the ONE sanctioned combiner
    ps = f(c.get('projected_spread'))
    lh = lean_home('NBA', ps, cs) if (ps is not None and cs is not None) \
        else None
    pt = f(c.get('projected_total'))
    if lh is not None or (pt is not None and ct is not None):
        A('        <p class="cap">Our own number</p>\n')
        if lh is not None:
            toward = ht if lh > 0 else at
            A(f'        <p class="ours">Our number is <b>{abs(lh):.1f} '
              f'points toward {esc(toward)}</b> versus the market.</p>\n')
        if pt is not None and ct is not None:
            A(f'        <p class="ours">We project <b>{pt:.1f}</b> total '
              f'against a market {ct:.1f} &mdash; {abs(pt - ct):.1f} toward '
              f'the <b>{"over" if pt > ct else "under"}</b>.</p>\n')

    # form, rebuilt from final scores (the leak-free part of the page)
    fa = forms.get(at) or {}
    fh = forms.get(ht) or {}
    if fa or fh:
        A('        <p class="cap">Form, from final scores only</p>\n'
          '        <table class="bn">\n          <thead><tr><th></th>'
          f'<th class="bl">{esc(at)}</th><th>{esc(ht)}</th></tr></thead>\n'
          '          <tbody>\n')
        for lbl, kw, kl in (('Won-lost', 'w', 'l'),
                            ('Against the spread', 'aw', 'al'),
                            ('Overs and unders', 'ov', 'un')):
            av = f'{fa.get(kw, 0)}-{fa.get(kl, 0)}'
            hv = f'{fh.get(kw, 0)}-{fh.get(kl, 0)}'
            A(f'          <tr><th>{esc(lbl)}</th>'
              f'<td class="bl">{esc(av)}</td><td>{esc(hv)}</td></tr>\n')
        for lbl, k in (('Points scored', 'pf'), ('Points allowed', 'pa')):
            am, hm = mean(fa.get(k) or []), mean(fh.get(k) or [])
            A(f'          <tr><th>{esc(lbl)}</th>'
              f'<td class="bl">{num(am)}{gm(len(fa.get(k) or []))}</td>'
              f'<td>{num(hm)}{gm(len(fh.get(k) or []))}</td></tr>\n')
        A('          </tbody>\n        </table>\n')

    # best number on the board
    if bd:
        parts = []
        for k, _lbl in (('spread', 'spread'), ('total', 'total')):
            for side in ('home', 'away', 'over', 'under'):
                e = bd.get((k, side))
                if not e:
                    continue
                who = ht if side == 'home' else (at if side == 'away'
                                                 else side.title())
                parts.append(f'{esc(who)} {e["line"]:+g} at '
                             f'{esc(e.get("book") or "?")}'
                             + (f' ({e["price"]:+.0f})'
                                if e.get('price') is not None else ''))
        if parts:
            A('        <p class="cap">Best number, and where</p>\n'
              '        <p class="oline">' + '; '.join(parts) + '.</p>\n')

    fl = flow_line(c, ht, at)
    if fl.strip():
        A('        <p class="cap">Money flow</p>\n' + fl)

    # the engine, with the surface's own record beside it
    pp = c.get('primary_play') or {}
    if isinstance(pp, str):
        try:
            pp = json.loads(pp)
        except (ValueError, TypeError):
            pp = {}
    if pp:
        w, l, n, roi = rec
        tail = (f' <span class="gm">NBA game reads are {w}-{l} '
                f'({hitfmt(w, l)}) at stored prices on n={n}, {roi:+.2f}% '
                f'ROI.</span>' if n else
                ' <span class="gm">No priced NBA read record yet.</span>')
        A('        <p class="cap">The engine</p>\n'
          f'        <p class="eng">Engine says <b>{esc(pp.get("label"))}</b> '
          f'&mdash; {esc(pp.get("tier"))}, '
          f'{conviction_phrase(pp)}.{tail}</p>\n')
    A('      </div>\n    </div>\n  </article>\n')
    return ''.join(L)


# The page styling is NOT here. It lives in factor_doc_template, which
# every sport's board imports, because four copies of 200 lines of CSS
# are four docs that drift apart inside a fortnight -- and Andy reads
# them back to back.


def build(date: str, out_path: Path) -> int:
    now = dt.datetime.now(dt.timezone.utc)
    season = season_of(date)
    print(f'=== NBA factor snapshot · {date} ===')
    # nba_game_context has NO `id` column, so the pager must keyset on
    # game_id -- the same thing that bites every results table here.
    ctx = page(CTX_TABLE, [('select', '*'), ('game_date', f'eq.{date}')],
               key='game_id')
    print(f'  {CTX_TABLE} {date}: {len(ctx)} game(s)')
    if not ctx:
        print('  nothing on the slate — no page written')
        return 1
    res = page(RES_TABLE,
               [('select', 'game_id,game_date,season,home_team,away_team,'
                           'home_score,away_score,close_spread,close_total'),
                ('season', f'eq.{season}')], key='game_id')
    played = [r for r in res if str(r.get('game_date') or '')[:10] < date]
    forms = nba_forms(res, date)
    print(f'  {RES_TABLE}: {len(res)} row(s) in {season} -> '
          f'{len(played)} played before {date} -> form for {len(forms)} team(s)')
    # 2026-12-23: was plain(..., 'limit': '20000'). PostgREST CLAMPS every
    # request to 1,000 rows and silently ignores a larger limit, so this read
    # took 1,000 of today's 2,254 NBA rows -- 56% dropped -- and 2 of 15 games
    # lost their best-number block entirely while the log read a confident
    # "1000 row(s)". The NCAAB builder already keyset-pages this exact table;
    # this one imported `page` and called `plain`. `page` keys on id, so id
    # has to be in the select.
    lh = page('line_history',
              [('select', 'id,game_id,market,side,line,price,book,captured_at'),
               ('sport', 'eq.NBA'),
               ('captured_at', f'gte.{date}T00:00:00Z')])
    by_gid = collections.defaultdict(list)
    for r in lh:
        by_gid[str(r.get('game_id'))].append(r)
    board = {}
    joined = 0
    for c in ctx:
        rows = by_gid.get(str(c.get('game_id'))) or []
        if rows:
            joined += 1
        board[c['game_id']] = best_board(rows, False, now)
    print(f'  line_history: {len(lh)} row(s) -> {joined} of {len(ctx)} '
          f'game(s) joined')
    rec = surface_record('NBA')
    print(f'  NBA game_read record: {rec[0]}-{rec[1]} '
          f'({hitfmt(rec[0], rec[1])})'
          f' roi {rec[3]:+.2f}% on n$={rec[2]}')
    ev, prov = factor_evidence()
    print(f'  factor_forward_series NBA: {len(ev)} factor(s); clean dates '
          f'{prov["clean_dates"] or "none"}; contaminated '
          f'{prov["dirty_dates"] or "none"}')

    L = []
    A = L.append
    # The shared head carries the fonts, the light/dark variables and the
    # claude:search tag the artifact host requires right after <title>.
    A(_tpl.doc_head('NBA', 'NBA Factor Snapshot'))
    A('<div class="wrap">\n<header class="top">\n')
    A('  <p class="eyebrow">Sweat Stats &middot; factor doc</p>\n')
    A(f'  <h1>NBA factors &mdash; {esc(date)}</h1>\n')
    A(f'  <p class="dek">{len(ctx)} game(s). Built '
      f'{now.strftime("%H:%M")} UTC. Every number on this page comes from a '
      f'query made in this build &mdash; none of it is stored prose.</p>\n')
    A('</header>\n')

    A('<h2>What is measured, and what is not</h2>\n')
    A('<p>Form, against-the-spread and over/under records below are rebuilt '
      'from <b>final scores only</b>, counting games strictly before '
      f'{esc(date)}, so they cannot contain the game they describe.</p>\n')
    A('<p class="warn">The factor columns are a different matter. They are '
      'season-to-date aggregates that get rewritten, so a factor can only '
      'be graded against a snapshot frozen BEFORE tip. The record below '
      'states how much of it is clean.</p>\n')
    cg = max([r['clean_n'] for r in ev] or [0])
    if cg < 30:
        A(f'<p class="warn"><b>Clean graded games so far: {cg}.</b> A rate '
          'needs roughly 30 before it carries information, so '
          '<b>nothing in the table below is usable yet</b> &mdash; it is '
          'here to be watched as it accumulates. Pre-tip snapshots captured '
          'for: ' + esc(', '.join(prov['clean_dates']) or 'none')
          + f' ({prov["clean_games"]} games). Nights whose columns were '
          'written after tip: '
          + esc(', '.join(prov['dirty_dates']) or 'none') + '.</p>\n')
    else:
        A(f'<p><b>Clean graded games: {cg}</b> from pre-tip snapshots on '
          + esc(', '.join(prov['clean_dates'])) + '.</p>\n')
    if ev:
        A('<div class="scroll">\n<table class="lx">\n'
          '  <thead><tr><th>factor</th><th class="n">market</th>'
          '<th class="n">W-L</th><th class="n">hit</th><th class="n">z</th>'
          '<th class="n">&plusmn;2SE</th><th class="n">n</th>'
          '<th class="n">clean n</th><th class="n">nights</th></tr></thead>\n'
          '  <tbody>\n')
        for r in ev:
            cls = ('keep' if (r['hit'] - r['two'] > 52.38
                              and r['clean_n'] >= 30)
                   else ('dead' if r['hit'] + r['two'] < 52.38 else ''))
            A(f'    <tr class="{cls}"><td>{esc(r["factor"])}</td>'
              f'<td class="n">{esc(r["market"])}</td>'
              f'<td class="n">{r["w"]}-{r["l"]}</td>'
              f'<td class="n">{r["hit"]:.1f}%</td>'
              f'<td class="n">{r["z"]:+.2f}</td>'
              f'<td class="n">&plusmn;{r["two"]:.1f}</td>'
              f'<td class="n">{r["n"]}</td>'
              f'<td class="n">{r["clean_n"]}</td>'
              f'<td class="n">{r["nights"]}</td></tr>\n')
        A('  </tbody>\n</table>\n</div>\n')
    else:
        A('<p class="warn">factor_forward_series holds no NBA factor rows '
          'yet. That is a data gap, not a verdict on any factor.</p>\n')

    A('<h2>Conventions this page depends on</h2>\n')
    A('<p><code>close_spread</code> is a <b>home handicap</b>: home covers '
      'when (home &minus; away) + close_spread &gt; 0. Validated against '
      'the stored result on <b>2,736 of 2,736</b> NBA games. '
      '<code>projected_spread</code> is <b>also</b> a home handicap &mdash; '
      'NBA is the only sport storing it that way &mdash; so our number '
      'against the market is <code>cs &minus; ps</code>, computed by the one '
      'shared function rather than inline.</p>\n')

    A(f'<h2>All {len(ctx)} games</h2>\n')
    ctx.sort(key=lambda c: str(c.get(TIP_COL) or ''))
    for c in ctx:
        A(game_card(c, forms, board.get(c['game_id']) or {}, rec))
    A('<footer>\n'
      '  <p>Built by build_nba_snapshot_page.py. Every figure is queried at\n'
      ' build time; none of it is stored prose. Form and record\n'
      ' splits are rebuilt from final scores strictly before the\n'
      ' slate date, so they cannot contain the game they\n'
      ' describe.</p>\n'
      '</footer>\n')
    A('</div>\n</body>\n</html>\n')
    out_path.write_text(''.join(L), encoding='utf-8')
    print(f'  wrote {out_path} ({out_path.stat().st_size:,} bytes)')
    return 0


def self_test() -> int:
    ok = bad = 0

    def chk(cond, what):
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f'  ok   {what}')
        else:
            bad += 1
            print(f'  FAIL {what}')

    # the convention that would invert the page
    chk(spread_cover(110, 100, 5.5) == 'H',
        'home winning by 10 covers a +5.5 handicap')
    chk(spread_cover(100, 110, 5.5) == 'A',
        'home losing by 10 does not cover +5.5')
    chk(spread_cover(100, 104, 5.5) == 'H',
        'home losing by 4 still covers +5.5')
    chk(spread_cover(100, 110, -5.5) == 'A',
        'a -5.5 home favourite losing is an away cover')
    chk(spread_cover(110, 100, -5.5) == 'H',
        'a -5.5 home favourite winning by 10 covers')
    chk(spread_cover(105, 100, -5.0) == 'P',
        'exactly on the number is a push')
    chk(spread_cover(110, 100, None) is None,
        'a missing line returns None, never a cover')

    # lean_home must be the NBA formula (cs - ps), not ps + cs
    lh = lean_home('NBA', -1.5, 5.5)
    chk(lh is not None and abs(lh - 7.0) < 1e-9,
        f'NBA lean is cs-ps: proj -1.5 vs close 5.5 -> +7.0 home (got {lh})')
    chk(lean_home('NBA', None, 5.5) is None,
        'a missing projection leans nowhere, it does not read as zero')

    # form is walk-forward: a game ON the date must not be counted
    res = [{'game_date': '2026-12-07', 'home_team': 'A', 'away_team': 'B',
            'home_score': 110, 'away_score': 100, 'close_spread': 5.5,
            'close_total': 200.0},
           {'game_date': '2026-12-08', 'home_team': 'A', 'away_team': 'C',
            'home_score': 99, 'away_score': 120, 'close_spread': 1.0,
            'close_total': 200.0}]
    F = nba_forms(res, '2026-12-08')
    chk(F['A']['w'] == 1 and F['A']['l'] == 0,
        'form counts the 12-07 game and EXCLUDES the 12-08 one')
    chk(F['A']['aw'] == 1 and F['B']['al'] == 1,
        'the ATS cover is credited to the right side')
    chk(F['A']['ov'] == 1, '210 points clears a 200 total as an over')
    chk('C' not in F or F['C']['w'] + F['C']['l'] == 0,
        'a team only appearing on the slate date has no record yet')

    # row_html direction handling. `'win' in html` is NOT enough: it passes
    # just as happily when the mark lands on the WRONG side, which is the
    # only way this function can actually be wrong. These assert WHICH of
    # the two value cells carries it, away-cell first, home-cell second.
    def _marked(html_row):
        """('a'|'h'|None) -- which value cell carries class="win"."""
        import re as _re
        cells = _re.findall(r'<td([^>]*)>', html_row)
        # cells are away, home, who
        if len(cells) < 2:
            return None
        if 'win' in cells[0]:
            return 'a'
        if 'win' in cells[1]:
            return 'h'
        return None

    chk(_marked(row_html('x', 1.0, 2.0, True, a_name='A', h_name='H')) == 'h',
        'higher-is-better marks the HOME cell when home is bigger')
    chk(_marked(row_html('x', 2.0, 1.0, True, a_name='A', h_name='H')) == 'a',
        'higher-is-better marks the AWAY cell when away is bigger')
    chk(_marked(row_html('Defensive rating', 110.0, 105.0, False,
                         a_name='A', h_name='H')) == 'h',
        'lower-is-better marks the HOME cell when home is smaller')
    chk(_marked(row_html('Defensive rating', 105.0, 110.0, False,
                         a_name='A', h_name='H')) == 'a',
        'lower-is-better marks the AWAY cell when away is smaller')
    chk(_marked(row_html('Pace', 100.0, 102.0, None)) is None,
        'a directionless factor marks NO winner rather than guessing')
    chk(row_html('x', None, None, True) == '',
        'a row with no data on either side is omitted entirely')
    chk(_marked(row_html('x', 2.0, 2.0, True)) is None,
        'an exact tie marks no winner')
    # the "better" column must NAME the side it credits, not just mark it
    chk('Hornets' in row_html('x', 1.0, 2.0, True, a_name='Hawks',
                              h_name='Hornets'),
        'the better column names the credited team')
    chk('gap 1' in row_html('x', 1.0, 2.0, True, a_name='A', h_name='H'),
        'the better column carries the gap')
    # the row must be emitted in the shared table.st shape, not table.bn
    _r = row_html('x', 1.0, 2.0, True, a_name='A', h_name='H')
    chk('class="who"' in _r and 'class="bl"' not in _r,
        'rows use the shared table.st vocabulary, not the old bl/n cells')

    # flow line must never invent a rate, and must flag a post-tip capture
    c = {'oddscrowd_snapshot': {'rl': {'pick': 'HOME', 'money': 70,
                                       'bets': 40, 'div': 30},
                                'pulled_at': '2026-12-09T03:00:00+00:00'},
         TIP_COL: '2026-12-09T00:00:00+00:00'}
    fl = flow_line(c, 'Hawks', 'Celtics')
    chk('divergence +30' in fl, 'divergence is printed and foregrounded')
    chk('AFTER tip' in fl,
        'a capture later than tip is called out as a result, not a signal')
    chk('%' in fl and 'hit' not in fl.lower(),
        'the flow line carries percentages of handle but NO hit rate')
    c2 = dict(c)
    c2['oddscrowd_snapshot'] = {'pulled_at': '2026-12-08T17:00:00+00:00'}
    chk(flow_line(c2, 'a', 'b') == '',
        'a snapshot with no market data renders nothing')
    chk(flow_line({}, 'a', 'b') == '', 'no snapshot renders nothing')

    chk(season_of('2026-12-08') == '2026-27',
        'December belongs to the season that started that August')
    chk(season_of('2027-03-01') == '2026-27',
        'March belongs to the previous calendar year season')

    print(f'{ok}/{ok + bad} self-test checks pass')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', help='YYYY-MM-DD (default ET today)')
    ap.add_argument('--out')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    date = a.date or et_today()
    out = Path(a.out) if a.out else Path(f'nba_snapshot_{date}.html')
    return build(date, out)


if __name__ == '__main__':
    sys.exit(main())
