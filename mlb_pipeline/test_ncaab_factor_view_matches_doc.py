#!/usr/bin/env python3
"""Assert `ncaab_factor_view` says exactly what the BUILT doc says.

Andy wants the app's game read to present data the way the NCAAB factor doc
does, and he wants the doc itself left exactly as it is. That means two
renderers over one dataset for as long as the doc keeps its own HTML path,
and two renderers drift. This test is the thing that stops them.

It parses the BUILT html -- not the generator -- because a generator cannot
audit itself: checking the module against the same functions the module
imports would prove only that Python is deterministic. The doc file is the
artifact Andy actually reads, so that is the thing to agree with.

What it compares, per game, per stat row:
    * the away value and the home value, as rendered
    * which side the `better` column names

Known parser hazards, each one handled explicitly below, because a careless
parser invents mismatches faster than the code under test creates them:
    * `&mdash;` is the doc's empty value; the module uses None
    * `&quot;` is the inch mark on the height row
    * `<span class="gm">N gm</span>` is a sample-size suffix, which the
      module splits into `away_n`/`home_n`
    * `<span class="gm">#85</span>` is a rank suffix, split into
      `away_rank`/`home_rank`
    * `<span class="gm">on the road</span>` qualifies the ATS-role row
    * `<span class="q2">rating · rank of 365</span>` decorates two LABELS
    * the `better` cell holds a team NAME, and on the pace row it holds
      "<team> wants it faster" instead

Usage:
    python -B test_ncaab_factor_view_matches_doc.py --date 2026-12-29 \
        --doc _ncaab_board_2026-12-29.html
"""
from __future__ import annotations
import argparse
import html as _html
import re
import sys

import build_game_snapshot_page as DOC
import ncaab_factor_view as VIEW

GM = re.compile(r'<span class="gm">(.*?)</span>', re.S)
Q2 = re.compile(r'<span class="q2">.*?</span>', re.S)
TAG = re.compile(r'<[^>]+>')


def _clean(s: str) -> str:
    s = Q2.sub('', s or '')
    s = GM.sub('', s)
    s = TAG.sub('', s)
    return _html.unescape(s).replace('’', "'").strip()


def _suffixes(s: str) -> list[str]:
    return [_html.unescape(TAG.sub('', x)).strip() for x in GM.findall(s or '')]


def parse_doc_rows(blk: str) -> dict:
    """{label: {'away','home','better','away_sfx','home_sfx'}} from one game."""
    out = {}
    for m in re.finditer(
            r'<tr class="r[^"]*">\s*<th>(.*?)</th>\s*'
            r'<td([^>]*)>(.*?)</td>\s*<td([^>]*)>(.*?)</td>\s*'
            r'<td class="who">(.*?)</td>\s*</tr>', blk, re.S):
        label, a_attr, a_val, h_attr, h_val, who = m.groups()
        lab = _clean(label)
        out[lab] = {
            'away': _clean(a_val),
            'home': _clean(h_val),
            'away_sfx': _suffixes(a_val),
            'home_sfx': _suffixes(h_val),
            'away_win': 'win' in a_attr,
            'home_win': 'win' in h_attr,
            'who': _clean(who),
        }
    return out


def split_games(doc: str) -> dict:
    """{(away, home): block} for every game card in the built page."""
    out = {}
    idxs = [m.start() for m in re.finditer(r'class="game', doc)]
    for i, s in enumerate(idxs):
        e = idxs[i + 1] if i + 1 < len(idxs) else len(doc)
        blk = doc[s:e]
        th = re.search(r'<thead><tr><th></th>\s*<th>(.*?)<span class="q2">'
                       r'away</span></th>\s*<th>(.*?)<span class="q2">'
                       r'home</span></th>', blk, re.S)
        if th:
            out[(_clean(th.group(1)), _clean(th.group(2)))] = blk
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--doc', required=True)
    ap.add_argument('--verbose', action='store_true')
    a = ap.parse_args()

    doc = open(a.doc, encoding='utf-8').read()
    blocks = split_games(doc)
    print(f'  doc {a.doc}: {len(blocks)} game block(s) parsed')
    if not blocks:
        print('  FAIL: parsed ZERO game blocks -- the parser is broken, '
              'not the module. A zero here would pass every later check '
              'vacuously.')
        return 1

    ctx = DOC.plain('ncaab_game_context',
                    {'select': '*', 'game_date': f'eq.{a.date}',
                     'order': 'game_time_et.asc', 'limit': '200'})
    season = str((ctx[0].get('season') or '')).strip()
    results = DOC.page('ncaab_game_results',
                       [('select', 'game_id,game_date,season,home_team,'
                                   'away_team,home_score,away_score,'
                                   'close_spread,close_total,total_points')],
                       key='game_id')
    di = DOC.di_teams(results, season)
    forms = DOC.build_forms(results, a.date, season, di)
    print(f'  context {len(ctx)} game(s), forms for {len(forms)} team(s)')

    checked = mismatch = skipped = 0
    rows_checked = 0
    problems = []
    for c in ctx:
        at = str(c.get('away_team') or '')
        ht = str(c.get('home_team') or '')
        blk = blocks.get((at, ht))
        if blk is None:
            skipped += 1
            continue
        checked += 1
        fh = forms.get(ht, DOC.Form())
        fa = forms.get(at, DOC.Form())
        v = VIEW.build_view(c, fa, fh)
        drows = parse_doc_rows(blk)
        for sec in v['sections']:
            for r in sec['rows']:
                lab = r['label'].replace('’', "'")
                d = drows.get(lab)
                if d is None:
                    problems.append(f'{at}@{ht}: row "{lab}" not in doc')
                    mismatch += 1
                    continue
                rows_checked += 1
                # value: the module's None is the doc's em dash
                mine_a = r['away'] if r['away'] is not None else '—'
                mine_h = r['home'] if r['home'] is not None else '—'
                if mine_a != d['away'] or mine_h != d['home']:
                    problems.append(
                        f'{at}@{ht}: "{lab}" value module=({mine_a}, {mine_h})'
                        f' doc=({d["away"]}, {d["home"]})')
                    mismatch += 1
                # better column: the doc marks the winning cell AND names it
                doc_better = (at if d['away_win'] else
                              ht if d['home_win'] else None)
                if r['better'] != doc_better:
                    problems.append(
                        f'{at}@{ht}: "{lab}" better module={r["better"]!r}'
                        f' doc={doc_better!r}')
                    mismatch += 1
                # sample sizes and ranks, where the module split them out
                if r.get('away_n') is not None:
                    want = f"{r['away_n']} gm" if r['away_n'] else None
                    if want and want not in d['away_sfx']:
                        problems.append(
                            f'{at}@{ht}: "{lab}" away n={want} not in '
                            f'{d["away_sfx"]}')
                        mismatch += 1
                if r.get('away_rank') is not None:
                    if f"#{r['away_rank']}" not in d['away_sfx']:
                        problems.append(
                            f'{at}@{ht}: "{lab}" away rank #{r["away_rank"]}'
                            f' not in {d["away_sfx"]}')
                        mismatch += 1

    print(f'  compared {checked} game(s), {rows_checked} row(s); '
          f'{skipped} context game(s) had no doc block')
    if problems:
        print(f'  MISMATCHES: {len(problems)}')
        for p in problems[:40]:
            print('   -', p)
        if len(problems) > 40:
            print(f'   ... and {len(problems) - 40} more')
        return 1
    if rows_checked == 0:
        print('  FAIL: zero rows compared -- vacuous pass')
        return 1
    print('  PASS: the view module matches the built doc on every row')
    return 0


if __name__ == '__main__':
    sys.exit(main())
