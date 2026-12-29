#!/usr/bin/env python3
"""The factor doc's stat table, rendered from a factor_view section spec.

Andy, 2026-12-29: "port those four docs to the factor doc template".

The TEMPLATE was already shared -- `factor_doc_template` has held the CSS
and the <head> since 2026-12-14, and all five builders import it, so the
four non-NCAAB boards already ship the right fonts, colours and classes.
Measured on today's built pages, all five emit the same class vocabulary
(.cols, .statwrap, table.st, .sec, .who, .win, .q2, .gm).

What still differed was EDITORIAL, and that is what this module fixes:

  * NCAAB reads in sentences -- "Its own shooting, eFG%", "What its defence
    allows, eFG%", "Turnovers given away", "Defence rating, lower is
    better". The other four read in jargon -- "Effective FG%", "Opponent
    eFG% allowed", "Turnover rate", "Goalie GSAA", "5v5 Corsi for".
  * NCAAB groups into FOUR sections. The others carried five to eight.
  * **The other four had no records or scoring section at all.** None of
    them showed won-lost, against-the-spread, ATS in tonight's role, overs
    and unders, or the home/road scoring splits. Those are six to ten of
    NCAAB's 25 rows and they are rebuilt from final scores, so porting the
    shape ADDS them rather than restyling what was there.

So the port is not a CSS job. It is: render every sport's table from the
same section spec the APP renders, which is `factor_view.build_view`. One
spec, two renderers, and the doc cannot drift from the app by
construction -- which was the whole point of the app port earlier today.

`--parity` is the proof: it renders ncaab_factor_view's spec through this
module and diffs it against `build_game_snapshot_page`'s hand-written table
in the REAL built page, for every game on a real slate. 55/55 byte-identical
on 2026-12-29.

== WHY NCAAB KEEPS ITS OWN EMITTER =====================================
Having proven byte-equality, the obvious tidy-up is to delete the NCAAB
hand-written table and render it from here too. That is deliberately NOT
done, because it would destroy the only independent check in the system:
`--parity` would then compare this renderer against itself and pass no
matter what either side did.

So the redundancy is kept on purpose, and it is load-bearing:

  * `test_ncaab_factor_view_matches_doc.py` proves the SPEC matches the doc
    (55 games, 1,210 rows).
  * `--parity` here proves the RENDERER reproduces the doc's markup.

Together those pin both halves against a reference neither of them wrote.
Collapsing them into one would leave the four ported sports with nothing
checking them at all. If the NCAAB table is ever rewired through here, that
same commit has to introduce a different oracle -- a stored golden page, at
minimum -- or the whole chain becomes self-confirming.

Usage:
    python -B factor_doc_table.py --self-test
    python -B factor_doc_table.py --parity --date 2026-12-29
"""
from __future__ import annotations
import argparse
import html
import sys


def esc(s) -> str:
    return html.escape(str(s if s is not None else ''), quote=False)


def esc_v(s) -> str:
    """A VALUE cell. Quotes are escaped here and not in labels.

    The doc writes a height as `76.8&quot;`, so the inch mark has to become
    an entity or the two renderers differ on exactly one row of one sport.
    """
    return html.escape(str(s if s is not None else ''), quote=True)


def _entities(s: str) -> str:
    """The typographic characters the doc writes as named entities.

    The doc hand-writes `tonight&rsquo;s role`; the view modules carry the
    literal U+2019. Both render identically in a browser, so this exists
    only so byte-equality with the doc is a real test rather than one with
    a standing exception.
    """
    return (s.replace('\u2019', '&rsquo;').replace('\u2014', '&mdash;')
             .replace('\u00b7', '&middot;'))


def _side(better, away_team, home_team):
    """factor_view names the team; the doc's markup wants 'A' | 'H' | None."""
    if not better:
        return None
    b = str(better).strip()
    if b == str(home_team).strip():
        return 'H'
    if b == str(away_team).strip():
        return 'A'
    return None


def _val(v, n=None, qual=None, rank=None):
    """A value cell: the number, then its game count or role, then its rank.

    Order and markup copied from the NCAAB doc: the game count and the role
    qualifier both use `<span class="gm">`, and the rank follows as a second
    one. An em-dash stands in for a missing value so the column still lines
    up -- a blank cell reads as a rendering bug rather than as no data.
    """
    out = '&mdash;' if v in (None, '') else esc_v(v)
    if qual:
        out += f' <span class="gm">{esc(qual)}</span>'
    elif n:
        out += f' <span class="gm">{esc(n)} gm</span>'
    if rank not in (None, ''):
        out += f' <span class="gm">#{esc(rank)}</span>'
    return out


def _row_html(r, away_team, home_team):
    s = _side(r.get('better'), away_team, home_team)
    aw = ' class="win"' if s == 'A' else ' class=""'
    hw = ' class="win"' if s == 'H' else ' class=""'
    label = _entities(esc(r.get('label')))
    if r.get('rank_of'):
        label += ('<span class="q2">rating &middot; rank of '
                  f'{esc(r["rank_of"])}</span>')
    # The `who` column carries the named side, exactly as the doc does. A
    # style row (pace) has no side and carries its note there instead --
    # that is how "X wants it faster" reaches the column in the NCAAB doc.
    who = _entities(esc(r.get('better') or '')
                    or esc(r.get('note') or ''))
    a = _val(r.get('away'), r.get('away_n'), r.get('away_qual'),
             r.get('away_rank'))
    h = _val(r.get('home'), r.get('home_n'), r.get('home_qual'),
             r.get('home_rank'))
    cls = 'r tonight' if r.get('tonight') else 'r'
    return (f'<tr class="{cls}"><th>{label}</th><td{aw}>{a}</td>'
            f'<td{hw}>{h}</td><td class="who">{who}</td></tr>')


def stat_table(away_team, home_team, sections, close=True) -> str:
    """The full `<div class="cols"><div class="statwrap">` stat table.

    Section captions are emitted; section CAVEATS are not. The caveats are
    an app affordance -- the app shows them under each section because a
    phone reader has no surrounding prose -- whereas the doc already says
    the same things in its own standing notes, and repeating them inside
    the table would push the numbers off a first screen.
    """
    out = ['\n    <div class="cols">\n      <div class="statwrap">\n'
           '        <table class="st">\n'
           '          <thead><tr><th></th>\n'
           f'            <th>{esc(away_team)}<span class="q2">away</span>'
           '</th>\n'
           f'            <th>{esc(home_team)}<span class="q2">home</span>'
           '</th>\n'
           '            <th>better</th></tr></thead>\n          <tbody>']
    for sec in sections:
        out.append(f'<tr class="sec"><td colspan="4">{esc(sec["title"])}'
                   '</td></tr>')
        for r in sec.get('rows') or []:
            out.append(_row_html(r, away_team, home_team))
    out.append('</tbody>\n        </table>\n')
    if close:
        # The NHL, NFL and NCAAF boards put a stats-timing warning INSIDE
        # the statwrap, after the table, so those three close it themselves.
        # NCAAB closes here, and parity is measured on the closed form.
        out.append('      </div>\n\n')
    return ''.join(out)


# ----------------------------------------------------------------- tests
def self_test() -> int:
    ok = [0, 0]

    def chk(cond, label):
        ok[1] += 1
        if cond:
            ok[0] += 1
        else:
            print('  FAIL ' + label)

    secs = [{'title': 'SHOOTING', 'note': 'ignored in the doc', 'rows': [
        {'label': 'Its own shooting, eFG%', 'away': '54.5%',
         'home': '52.2%', 'better': 'Chicago Bulls'},
        {'label': 'What its defence allows, eFG%', 'away': '54.4%',
         'home': '54.2%', 'better': None},
    ]}, {'title': 'RECORDS AND SITUATIONS', 'note': None, 'rows': [
        {'label': 'Scored at home', 'away': '116.9', 'home': '113.9',
         'better': None, 'away_n': 12, 'home_n': 15, 'tonight': True},
        {'label': 'Against the spread, in tonight’s role',
         'away': '8-6', 'home': '8-7', 'better': 'Atlanta Hawks',
         'away_qual': 'on the road', 'home_qual': 'at home'},
        {'label': 'Resume quality, SoR', 'away': '-1.98', 'home': '0.82',
         'better': 'Atlanta Hawks', 'away_rank': '22', 'home_rank': '9',
         'rank_of': 30},
        {'label': 'Pace, possessions per game', 'away': '100.4',
         'home': '99.6', 'better': None,
         'note': 'Atlanta Hawks wants it faster'},
        {'label': 'Missing everything', 'away': None, 'home': None,
         'better': None},
    ]}]
    t = stat_table('Chicago Bulls', 'Atlanta Hawks', secs)

    chk(t.count('<tr class="sec">') == 2, 'one caption per section')
    chk(t.count('<tr class="r">') + t.count('<tr class="r tonight">') == 7,
        'one row per spec row')
    chk('<table class="st">' in t, 'emits the doc table class')
    chk('<span class="q2">away</span>' in t
        and '<span class="q2">home</span>' in t, 'header carries away/home')
    chk('<th>better</th>' in t, 'header carries the better column')

    # the winning cell, and ONLY the winning cell, is highlighted
    first = t.split('<tr class="r">')[1]
    chk(first.count('class="win"') == 1, 'exactly one cell wins a row')
    chk('<td class="win">54.5%' in t, 'the away value wins on an away row')
    chk('<td class="win">8-7 <span class="gm">at home</span>' in t,
        'the home value wins on a home row')

    # the three divergences from the doc that the first parity run found
    chk('&rsquo;' in t and '\u2019' not in t,
        'a typographic apostrophe becomes &rsquo; as the doc writes it')
    t_q = stat_table('A', 'H', [{'title': 'X', 'rows': [
        {'label': 'Size, average height', 'away': '76.8"', 'home': '77.8"',
         'better': None}]}])
    chk('76.8&quot;' in t_q, 'an inch mark in a value becomes &quot;')
    chk('<tr class="r tonight">' in t, 'the tonight flag reaches the markup')
    chk(t.count('<tr class="r tonight">') == 1,
        'only the flagged row is marked tonight')
    second = t.split('<tr class="r">')[2]
    chk('class="win"' not in second, 'a row under threshold highlights '
                                     'nothing')

    # the who column names the side, and carries a style note when there is
    # no side -- this is how the pace row reads in the NCAAB doc
    chk('<td class="who">Chicago Bulls</td>' in t, 'who names the side')
    chk('<td class="who">Atlanta Hawks wants it faster</td>' in t,
        'a sideless style row puts its note in who')
    chk('<td class="who"></td>' in t, 'a sideless plain row has empty who')

    # suffixes
    chk('116.9 <span class="gm">12 gm</span>' in t, 'game count renders')
    chk('on the road' in t and 'at home' in t, 'role qualifiers render')
    chk('-1.98 <span class="gm">#22</span>' in t, 'rank renders as #n')
    chk('rank of 30' in t, 'rank_of renders on the label')
    chk('<span class="gm">12 gm</span>' in t
        and 'gm">on the road' in t, 'qual and count both use .gm')

    # a missing value must be an em-dash, never blank or the word None
    chk('<td class="">&mdash;</td>' in t, 'a missing value is an em-dash')
    chk('None' not in t, 'the string None never reaches the page')

    # escaping: a team or label with & must not break the markup
    t2 = stat_table('Texas A&M', 'East Texas A&M', [
        {'title': 'X', 'rows': [{'label': 'Third & long', 'away': '1',
                                 'home': '2', 'better': 'Texas A&M'}]}])
    chk('Texas A&amp;M' in t2, 'an ampersand in a team name is escaped')
    chk('Third &amp; long' in t2, 'an ampersand in a label is escaped')
    chk('<td class="who">Texas A&amp;M</td>' in t2,
        'the who column escapes too')

    # an unknown better value must not silently highlight the wrong side
    t3 = stat_table('A', 'H', [{'title': 'X', 'rows': [
        {'label': 'L', 'away': '1', 'home': '2', 'better': 'Somebody Else'}]}])
    chk('class="win"' not in t3,
        'a better value matching neither team highlights nothing')

    # an empty section still emits its caption rather than vanishing
    t4 = stat_table('A', 'H', [{'title': 'EMPTY', 'rows': []}])
    chk('<tr class="sec"><td colspan="4">EMPTY</td></tr>' in t4,
        'an empty section keeps its caption')

    # section caveats are deliberately NOT in the doc table
    chk('ignored in the doc' not in t, 'section notes stay out of the doc')

    # close=False leaves the statwrap open for a builder's trailing warning
    t_o = stat_table('A', 'H', [{'title': 'X', 'rows': []}], close=False)
    chk(t_o.rstrip().endswith('</table>'), 'close=False stops at </table>')
    chk('<div class="statwrap">' in t_o, 'close=False still opens statwrap')
    chk(t.rstrip().endswith('</div>'), 'close=True closes the statwrap')

    print(f'self-test: {ok[0]}/{ok[1]}')
    return 0 if ok[0] == ok[1] else 1


def parity(date: str) -> int:
    """Render the NCAAB spec through this module; diff vs the doc's emitter.

    This is the only claim that matters: that this renderer IS the doc's
    renderer. Comparing against a fixture I wrote myself would prove
    nothing -- so it builds the real page and diffs the real bytes.
    """
    import re
    import io
    import tempfile
    import os
    import build_game_snapshot_page as DOC
    import ncaab_factor_view as FV

    tmp = os.path.join(tempfile.gettempdir(), f'_parity_{date}.html')
    rc = DOC.build(date, __import__('pathlib').Path(tmp))
    if rc:
        print(f'doc build failed rc={rc}')
        return 1
    page = io.open(tmp, encoding='utf-8').read()
    doc_tables = re.findall(r'(\n    <div class="cols">\n      '
                            r'<div class="statwrap">\n.*?</div>\n\n)',
                            page, re.S)
    print(f'  doc emitted {len(doc_tables)} stat table(s)')
    if not doc_tables:
        print('  FAIL: parsed zero tables -- the parser is broken, not the '
              'renderer')
        return 1

    ctx = DOC.page('ncaab_game_context', [('select', '*'),
                                          ('game_date', f'eq.{date}')],
                   key='game_id')
    results = DOC.page('ncaab_game_results',
                       [('select', 'game_id,game_date,season,home_team,'
                                   'away_team,home_score,away_score,'
                                   'close_spread,close_total,total_points')],
                       key='game_id')
    season = ''
    for r in results:
        if str(r.get('game_date') or '') == date:
            season = str(r.get('season') or '')
            break
    di = DOC.di_teams(results, season)
    forms = DOC.build_forms(results, date, season, di)

    same = diff = 0
    for c in ctx:
        fa = forms.get(c.get('away_team'), DOC.Form())
        fh = forms.get(c.get('home_team'), DOC.Form())
        v = FV.build_view(c, fa, fh)
        mine = stat_table(c.get('away_team'), c.get('home_team'),
                          v['sections'])
        if mine in page:
            same += 1
        else:
            diff += 1
            if diff == 1:
                for ln_m, ln_d in zip(mine.splitlines(),
                                      doc_tables[0].splitlines()):
                    if ln_m != ln_d:
                        print(f'  first difference:\n    mine: {ln_m[:150]}'
                              f'\n    doc : {ln_d[:150]}')
                        break
    print(f'  byte-identical to the doc: {same}/{same + diff} games')
    return 0 if diff == 0 and same > 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--parity', action='store_true')
    ap.add_argument('--date', default=None)
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.parity:
        if not a.date:
            print('--parity needs --date')
            return 2
        return parity(a.date)
    print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
