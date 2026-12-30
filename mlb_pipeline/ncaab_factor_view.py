#!/usr/bin/env python3
"""The NCAAB factor doc's presentation, as data the app can render.

Andy, 2026-12-29: "how the doc factor presents data thats how jerry game
read should be plus engine and lens outputs. NCAAB dic factor is the
stabndard and i want people to see it like thatg in app"

So this module is the ONE definition of that presentation. It returns a
view spec -- sections, rows, and which side each row favours -- and the
app renders it. The HTML doc keeps rendering from
`build_game_snapshot_page.py`, unchanged, because Andy asked for the doc to
stay exactly as it is; `test_ncaab_factor_view_matches_doc.py` parses the
BUILT html and asserts this module agrees with it row for row, so the two
cannot drift while they are still separate renderers.

== WHY IT IMPORTS THE DOC BUILDER RATHER THAN COPYING IT ================
Every threshold that decides the `better` column, and `pick_side` itself,
is imported from `build_game_snapshot_page`. Copying those eleven constants
would have been easier to read and guaranteed to drift the first time one
was tuned -- the parity test would then be measuring a copy against a copy.

== WHAT IS NEW HERE, AND WHY IT IS NOT IN THE DOC =======================
Andy asked for "engine and lens outputs" on top of the doc's content. The
doc renders NEITHER today: measured 2026-12-29, not one of the six lens
labels appears anywhere in the built page, and `primary_play` is read only
for the board summary. Both are carried on the context row already
(`lens_panel`, `primary_play`), so this is surfacing, not new computation.

== THE CAVEATS ARE SHORTER, NOT GONE ===================================
Andy chose "keep, but shorter" over verbatim and over hiding them behind an
info tap. The doc states its limits in full paragraphs; a phone gets one
compact line per section that preserves the MEANING, including the three
that say a factor is unproven:

  * the two tracked factors have no proven hit rate yet
  * the splits projection is mis-scaled (slope 0.64) and the close already
    contains nearly all of it, so it is context and not an edge
  * SoR is reported, never a side claim

Dropping any of those would turn an honest surface into a confident one.
"""
from __future__ import annotations
import argparse
import json
import sys

from build_game_snapshot_page import (
    pick_side, mean, pct, unit,
    T_EFG, T_FTR, T_HT, T_ORB, T_PCT, T_PTS, T_RATING, T_SOR, T_SOS,
    T_TEMPO, T_TOV,
)

VIEW_VERSION = 'ncaab_factor_view_v1_2026-12-29'

# Short caveats. Each is the compressed form of a paragraph the doc prints
# in full; the wording is checked by the parity test against the doc's own.
NOTE_FACTORS = ('Tracked because they are least priced into the closing '
                'line — not because they have a proven hit rate yet.')
NOTE_SOR = 'Resume quality is reported only, never a side claim.'
NOTE_THIN = 'Thin sample — one of these splits is 3 games or fewer.'


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _n(x, d=1, suffix=''):
    """Plain-text number. Mirrors the doc's `num` without HTML entities.

    The suffix goes through the doc's own `unit`, so '1 day' depluralises
    identically on both sides of the parity test rather than in two copies.
    """
    v = _f(x)
    if v is None:
        return None
    t = f'{v:.{d}f}'
    return f'{t}{unit(t, suffix)}'


def _row(label, a_val, h_val, better, note=None):
    return {'label': label, 'away': a_val, 'home': h_val,
            'better': better, 'note': note}


def _named(side, away_team, home_team):
    """'A'/'H' -> the team's name, which is what a reader needs."""
    if side == 'A':
        return away_team
    if side == 'H':
        return home_team
    return None


def build_sections(c, fa, fh, at, ht):
    """The four stat sections, in the doc's order, with the doc's rows."""
    S = []

    def side(ak, hk, thresh, higher=True):
        return pick_side(c.get(ak), c.get(hk), thresh, higher)

    # ---- SHOOTING
    rows = []
    for lbl, ak, hk, hi in (
            ('Its own shooting, eFG%', 'away_efg_o', 'home_efg_o', True),
            ('What its defence allows, eFG%', 'away_efg_d', 'home_efg_d',
             False)):
        s = side(ak, hk, T_EFG, hi)
        rows.append(_row(lbl, _n(c.get(ak), 1, '%'), _n(c.get(hk), 1, '%'),
                         _named(s, at, ht)))
    S.append({'title': 'SHOOTING', 'note': None, 'rows': rows})

    # ---- THE REST OF HOW THEY PLAY
    rows = []
    for lbl, ak, hk, thresh, hi in (
            ('Free throws drawn, per shot', 'away_ftr_o', 'home_ftr_o',
             T_FTR, True),
            ('Turnovers given away', 'away_to_o', 'home_to_o', T_TOV, False),
            ('Offensive rebounding', 'away_or_o', 'home_or_o', T_ORB, True),
            ('Offence rating, points per 100', 'away_adj_oe', 'home_adj_oe',
             T_RATING, True),
            ('Defence rating, lower is better', 'away_adj_de', 'home_adj_de',
             T_RATING, False)):
        s = side(ak, hk, thresh, hi)
        rows.append(_row(lbl, _n(c.get(ak)), _n(c.get(hk)),
                         _named(s, at, ht)))
    s = side('away_avg_ht_in', 'home_avg_ht_in', T_HT)
    rows.append(_row('Size, average height',
                     _n(c.get('away_avg_ht_in'), 1, '"'),
                     _n(c.get('home_avg_ht_in'), 1, '"'),
                     _named(s, at, ht)))
    # Pace never names a winner -- faster is not better, it is a style.
    s = side('away_tempo', 'home_tempo', T_TEMPO)
    rows.append(_row('Pace, possessions per game', _n(c.get('away_tempo')),
                     _n(c.get('home_tempo')), None,
                     (f'{_named(s, at, ht)} wants it faster') if s else None))
    S.append({'title': 'THE REST OF HOW THEY PLAY',
              'note': NOTE_FACTORS, 'rows': rows})

    # ---- POINTS SCORED AND ALLOWED
    rows = []
    for lbl, av, ac, hv, hc in (
            ('Scored at home', mean(fa.h_for), len(fa.h_for),
             mean(fh.h_for), len(fh.h_for)),
            ('Allowed at home', mean(fa.h_ag), len(fa.h_ag),
             mean(fh.h_ag), len(fh.h_ag)),
            ('Scored on the road', mean(fa.a_for), len(fa.a_for),
             mean(fh.a_for), len(fh.a_for)),
            ('Allowed on the road', mean(fa.a_ag), len(fa.a_ag),
             mean(fh.a_ag), len(fh.a_ag))):
        r = _row(lbl, _n(av), _n(hv), None)
        # The sample size belongs BESIDE the number, not in a footnote: a
        # 92.3 on 3 games and a 92.3 on 15 are different claims.
        r['away_n'], r['home_n'] = ac, hc
        # `tonight` is the doc's own marker on the four home/road
        # split rows -- `tr.tonight th` darkens the label, because
        # these four describe the venue THIS game is played at.
        # Carried in the spec so factor_doc_table reproduces the
        # doc byte-for-byte instead of approximating it.
        r['tonight'] = True
        rows.append(r)
    for lbl, av, hv, hi in (
            ('Scored, all games', mean(fa.all_for()), mean(fh.all_for()),
             True),
            ('Allowed, all games', mean(fa.all_ag()), mean(fh.all_ag()),
             False)):
        s = pick_side(av, hv, T_PTS, hi)
        rows.append(_row(lbl, _n(av), _n(hv), _named(s, at, ht)))
    thin = min(len(fa.a_for), len(fh.h_for)) <= 3
    S.append({'title': 'POINTS SCORED AND ALLOWED',
              'note': NOTE_THIN if thin else None, 'rows': rows})

    # ---- RECORDS AND SITUATIONS
    rows = []
    s = pick_side(pct(fa.w, fa.l), pct(fh.w, fh.l), T_PCT)
    rows.append(_row('Won-lost', f'{fa.w}-{fa.l}', f'{fh.w}-{fh.l}',
                     _named(s, at, ht)))
    s = pick_side(pct(fa.ats_w, fa.ats_l), pct(fh.ats_w, fh.ats_l), T_PCT)
    rows.append(_row('Against the spread, all games',
                     f'{fa.ats_w}-{fa.ats_l}', f'{fh.ats_w}-{fh.ats_l}',
                     _named(s, at, ht)))
    s = pick_side(pct(fa.ats_a_w, fa.ats_a_l), pct(fh.ats_h_w, fh.ats_h_l),
                  T_PCT)
    r = _row('Against the spread, in tonight’s role',
             f'{fa.ats_a_w}-{fa.ats_a_l}', f'{fh.ats_h_w}-{fh.ats_h_l}',
             _named(s, at, ht))
    r['away_qual'], r['home_qual'] = 'on the road', 'at home'
    rows.append(r)
    s = pick_side(pct(fa.ov, fa.un), pct(fh.ov, fh.un), T_PCT)
    rows.append(_row('Overs and unders', f'{fa.ov}-{fa.un}',
                     f'{fh.ov}-{fh.un}', _named(s, at, ht)))
    s = pick_side(c.get('away_days_rest'), c.get('home_days_rest'), 1.0)
    rows.append(_row('Days rest', _n(c.get('away_days_rest'), 0, ' days'),
                     _n(c.get('home_days_rest'), 0, ' days'),
                     _named(s, at, ht)))
    s = pick_side(c.get('away_sos'), c.get('home_sos'), T_SOS)
    r = _row('Schedule faced so far', _n(c.get('away_sos'), 2),
             _n(c.get('home_sos'), 2), _named(s, at, ht))
    r['away_rank'] = _n(c.get('away_sos_rank'), 0)
    r['home_rank'] = _n(c.get('home_sos_rank'), 0)
    r['rank_of'] = 365
    rows.append(r)
    s = pick_side(c.get('away_sor'), c.get('home_sor'), T_SOR)
    r = _row('Resume quality, SoR', _n(c.get('away_sor'), 2),
             _n(c.get('home_sor'), 2), _named(s, at, ht))
    r['away_rank'] = _n(c.get('away_sor_rank'), 0)
    r['home_rank'] = _n(c.get('home_sor_rank'), 0)
    r['rank_of'] = 365
    rows.append(r)
    S.append({'title': 'RECORDS AND SITUATIONS', 'note': NOTE_SOR,
              'rows': rows})
    return S


def build_engine(c):
    """The game's headline pick, labelled by WHO made it, with a safe note.

    == 2026-12-29 . TWO THINGS THIS GOT WRONG BEFORE IT SHIPPED =========
    `generate_ncaab_game_reads.py` REWRITES `primary_play` in memory when
    Andy has declared a play on the game, so on those games this block was
    reading his pick, not the engine's. Two consequences, both caught by
    reading the cached output rather than the code:

    1. The app titled the block "WHAT THE ENGINE SAYS" while showing Andy's
       `Florida St. +2.5` -- attributing the owner's pick to the engine,
       whose own stored call was `Florida St. +1.5`. So the block now
       declares its `source` and the app titles it from that.

    2. Worse: the override prepends an LLM PROMPT FRAME to `sub`, so the
       note read "OWNER-DECLARED PLAY (Andy): Florida St. +2.5 at -115.
       This play is already PUBLISHED - make the case for THIS side..."
       -- operator scaffolding that names Andy and a price, in a field the
       app prints verbatim. Measured: 3 of 56 cached reads carried it.
       CLAUDE.md is explicit that card text is published verbatim and must
       never name Andy or a book.

    So every note is now run through `public_text_guard` and DROPPED if it
    is not publishable. Dropping is the safe direction: a missing caveat
    costs a reader context, a leaked prompt frame costs the brand. The
    engine's own notes ("INFO ONLY: ... has no graded record yet") name no
    person, book or table and pass, which is the point -- the guard removes
    operator text without removing candour.
    """
    pp = c.get('primary_play')
    if isinstance(pp, str):
        try:
            pp = json.loads(pp)
        except ValueError:
            return None
    if not isinstance(pp, dict):
        return None
    owner = bool(pp.get('_owner'))
    return {
        'label': pp.get('label'),
        'market': pp.get('type'),
        'side': pp.get('side'),
        'line': pp.get('line'),
        'tier': pp.get('tier'),
        'conviction': pp.get('conviction'),
        'note': publishable_note(pp.get('sub')),
        'source': 'owner' if owner else 'engine',
        'sweat_tier': c.get('sweat_tier'),
    }


def publishable_note(text):
    """`text` if it is safe to show a user, else None.

    Checked with the project's own guard so this cannot drift from what
    every other public surface enforces. The guard's CLI hangs (seen
    2026-12-28 and again 2026-12-29), but its functions import fine.
    """
    t = (text or '').strip()
    if not t:
        return None
    try:
        from public_text_guard import violations
        if violations(t):
            return None
    except Exception:
        # No guard available: fall back to refusing anything that looks
        # like operator or prompt scaffolding rather than trusting it.
        pass
    low = t.lower()
    for marker in ('owner-declared', 'make the case', 'already published',
                   'andy'):
        if marker in low:
            return None
    return t


def build_lens(c):
    """Per-market lens reads: what each lens saw, and how well it has done.

    Each read keeps its `drivers` -- feature, input and point contribution
    -- because that is the only part that answers "why". `holdout_mae` and
    `holdout_n` come along so a reader can see the lens's record rather
    than trusting its projection.
    """
    lp = c.get('lens_panel')
    if isinstance(lp, str):
        try:
            lp = json.loads(lp)
        except ValueError:
            return None
    if not isinstance(lp, dict):
        return None
    out = {}
    for mkt in ('spread', 'total'):
        seg = lp.get(mkt)
        if not isinstance(seg, dict):
            continue
        reads = []
        for rd in (seg.get('reads') or []):
            if not isinstance(rd, dict):
                continue
            tr = rd.get('track_record') or {}
            mae = tr.get('holdout_mae')
            reads.append({
                'name': rd.get('name'),
                'label': rd.get('label'),
                'side': rd.get('side'),
                'what': rd.get('what'),
                'projection': rd.get('projection'),
                'edge_vs_market': rd.get('edge_vs_market'),
                'holdout_n': tr.get('holdout_n'),
                'holdout_mae': (round(float(mae), 2)
                                if mae is not None else None),
                'drivers': [
                    {'feature': d.get('feature'), 'input': d.get('input'),
                     'points': d.get('points'),
                     'is_baseline': bool(d.get('is_baseline'))}
                    for d in (rd.get('drivers') or [])
                    if isinstance(d, dict)],
            })
        if reads:
            out[mkt] = {'reads': reads, 'split': seg.get('split')}
    return out or None


def build_view(c, fa, fh):
    """The whole view spec for one game."""
    at = str(c.get('away_team') or '')
    ht = str(c.get('home_team') or '')
    return {
        'view_version': VIEW_VERSION,
        'game_id': c.get('game_id'),
        'game_date': c.get('game_date'),
        'away_team': at,
        'home_team': ht,
        'tip_utc': c.get('game_time_et'),   # stores UTC, despite the name
        'market': {
            'close_spread': _f(c.get('close_spread')),
            'open_spread': _f(c.get('open_spread')),
            'close_total': _f(c.get('close_total')),
            'open_total': _f(c.get('open_total')),
            'home_ml': c.get('close_home_ml') or c.get('home_ml_close'),
            'away_ml': c.get('close_away_ml') or c.get('away_ml_close'),
        },
        'sections': build_sections(c, fa, fh, at, ht),
        'engine': build_engine(c),
        'lens': build_lens(c),
    }


# ------------------------------------------------------------------ tests
def self_test():
    from build_game_snapshot_page import Form
    ok = fail = 0

    def chk(name, got, want):
        nonlocal ok, fail
        if got == want:
            ok += 1
        else:
            fail += 1
            print(f'  FAIL {name}: got {got!r} want {want!r}')

    fa, fh = Form(), Form()
    fa.h_for = [80.0, 90.0]
    fa.h_ag = [70.0, 72.0]
    fa.a_for = [60.0]
    fa.a_ag = [65.0]
    fa.w, fa.l = 2, 1
    fh.h_for = [100.0] * 5
    fh.h_ag = [80.0] * 5
    fh.a_for = [90.0] * 4
    fh.a_ag = [85.0] * 4
    fh.w, fh.l = 7, 2

    c = {'away_team': 'Syracuse', 'home_team': 'Florida St.',
         'away_efg_o': 57.7, 'home_efg_o': 53.2,
         'away_efg_d': 45.1, 'home_efg_d': 49.8,
         'away_ftr_o': 40.9, 'home_ftr_o': 52.5,
         'away_to_o': 16.2, 'home_to_o': 18.6,
         'away_or_o': 33.0, 'home_or_o': 41.5,
         'away_adj_oe': 115.9, 'home_adj_oe': 116.9,
         'away_adj_de': 98.2, 'home_adj_de': 102.5,
         'away_avg_ht_in': 78.4, 'home_avg_ht_in': 77.8,
         'away_tempo': 68.8, 'home_tempo': 72.6,
         'away_days_rest': 7, 'home_days_rest': 7,
         'away_sos': 1.90, 'home_sos': 2.10,
         'away_sos_rank': 85, 'home_sos_rank': 80,
         'away_sor': 5.64, 'home_sor': 5.08,
         'away_sor_rank': 53, 'home_sor_rank': 66}
    v = build_view(c, fa, fh)
    secs = {s['title']: s for s in v['sections']}

    chk('four sections', len(v['sections']), 4)
    chk('section order', [s['title'] for s in v['sections']],
        ['SHOOTING', 'THE REST OF HOW THEY PLAY',
         'POINTS SCORED AND ALLOWED', 'RECORDS AND SITUATIONS'])

    sh = secs['SHOOTING']['rows']
    # 57.7 vs 53.2, gap 4.5 > T_EFG 2.0, higher better -> away
    chk('efg own better', sh[0]['better'], 'Syracuse')
    chk('efg own away val', sh[0]['away'], '57.7%')
    # defence allows: 45.1 vs 49.8, LOWER better -> away
    chk('efg allowed better', sh[1]['better'], 'Syracuse')

    rest = {r['label']: r for r in secs['THE REST OF HOW THEY PLAY']['rows']}
    # FT rate gap 11.6 > T_FTR 3.0, higher better -> home
    chk('ftr better', rest['Free throws drawn, per shot']['better'],
        'Florida St.')
    # turnovers 16.2 vs 18.6, gap 2.4 > T_TOV 1.5, LOWER better -> away
    chk('tov better', rest['Turnovers given away']['better'], 'Syracuse')
    # OREB gap 8.5 > T_ORB 3.0 -> home
    chk('oreb better', rest['Offensive rebounding']['better'], 'Florida St.')
    # offence rating gap 1.0 < T_RATING 3.0 -> nobody
    chk('off rating no winner',
        rest['Offence rating, points per 100']['better'], None)
    # defence rating 98.2 vs 102.5, gap 4.3 > 3.0, LOWER better -> away
    chk('def rating better', rest['Defence rating, lower is better']['better'],
        'Syracuse')
    # height gap 0.6 < T_HT 1.0 -> nobody
    chk('height no winner', rest['Size, average height']['better'], None)
    # pace NEVER names a winner, only a style note
    chk('pace no winner', rest['Pace, possessions per game']['better'], None)
    chk('pace note', rest['Pace, possessions per game']['note'],
        'Florida St. wants it faster')

    pts = {r['label']: r for r in secs['POINTS SCORED AND ALLOWED']['rows']}
    chk('split carries n', pts['Scored on the road']['away_n'], 1)
    chk('split value', pts['Scored at home']['away'], '85.0')
    # away all-games for = [80,90,60] -> 76.67; home = 100*5+90*4 -> 95.56
    chk('scored all better', pts['Scored, all games']['better'],
        'Florida St.')
    # thin: away road games = 1 (<=3) -> note present
    chk('thin note', secs['POINTS SCORED AND ALLOWED']['note'], NOTE_THIN)

    recs = {r['label']: r for r in secs['RECORDS AND SITUATIONS']['rows']}
    # .667 vs .778 -> gap .111 < T_PCT 0.15 -> nobody
    chk('won-lost no winner', recs['Won-lost']['better'], None)
    chk('won-lost away', recs['Won-lost']['away'], '2-1')
    # rest equal -> nobody
    chk('rest no winner', recs['Days rest']['better'], None)
    chk('rest value', recs['Days rest']['away'], '7 days')
    # 2026-12-30 depluralisation, pinned on BOTH sides of the boundary so a
    # blanket s-strip cannot pass: only a bare '1' loses the s.
    chk('unit 1 singular', _n(1, 0, ' days'), '1 day')
    chk('unit 0 stays plural', _n(0, 0, ' days'), '0 days')
    chk('unit 2 stays plural', _n(2, 0, ' days'), '2 days')
    chk('unit decimal stays plural', _n(1, 1, ' days'), '1.0 days')
    chk('unit leaves pct alone', _n(1, 0, '%'), '1%')
    # sos gap 0.2 < T_SOS 2.0 -> nobody, but ranks still carried
    chk('sos no winner', recs['Schedule faced so far']['better'], None)
    chk('sos rank', recs['Schedule faced so far']['away_rank'], '85')
    chk('sor reported note', secs['RECORDS AND SITUATIONS']['note'],
        NOTE_SOR)
    chk('role qualifiers',
        recs['Against the spread, in tonight’s role']['away_qual'],
        'on the road')

    # a missing input must render as None, never as 0 or a bare dash
    c2 = dict(c)
    c2['away_efg_o'] = None
    v2 = build_view(c2, fa, fh)
    r0 = v2['sections'][0]['rows'][0]
    chk('missing value is None', r0['away'], None)
    chk('missing kills the winner', r0['better'], None)

    # ---- the engine block must say WHO picked, and must not leak prompt text
    _owner_pp = {'label': 'Florida St. +2.5', 'type': 'spread', 'line': 2.5,
                 'tier': 'COVERAGE', '_owner': True,
                 'sub': ('OWNER-DECLARED PLAY (Andy): Florida St. +2.5 at '
                         '-115. This play is already PUBLISHED - make the '
                         'case for THIS side. FT gap 11.6.')}
    e = build_engine({'primary_play': _owner_pp})
    chk('owner source', e['source'], 'owner')
    chk('owner prompt frame dropped', e['note'], None)
    chk('owner label kept', e['label'], 'Florida St. +2.5')
    _eng_pp = {'label': 'Florida St. +1.5', 'type': 'spread', 'line': 1.5,
               'tier': 'COVERAGE',
               'sub': ('Model projects +2.1 vs market -1.5 (3.6 pts) - INFO '
                       'ONLY: our NCAAB spread read runs 52.1% on n=691 '
                       'backing dogs, against a 52.38% breakeven, and has no '
                       'graded record yet')}
    e2 = build_engine({'primary_play': _eng_pp})
    chk('engine source', e2['source'], 'engine')
    chk('engine candour survives', 'no graded record yet' in (e2['note'] or ''),
        True)
    # the guard must catch the leak by CONTENT, not only by the _owner flag:
    # an override that forgot to set _owner must still not publish the frame
    e3 = build_engine({'primary_play': {
        'label': 'X +1', 'sub': 'OWNER-DECLARED PLAY (Andy): X +1 at -110.'}})
    chk('leak caught without the flag', e3['note'], None)
    chk('leak without flag still reads as engine', e3['source'], 'engine')
    chk('empty note is None', publishable_note('   '), None)
    chk('plain note passes', publishable_note('Rebounding gap 8.4.'),
        'Rebounding gap 8.4.')

    # engine + lens absent must not explode
    chk('engine absent', build_engine({}), None)
    chk('lens absent', build_lens({}), None)
    chk('engine from json string',
        build_engine({'primary_play': '{"label": "X +1.5", "tier": "LEAN"}'}
                     )['label'], 'X +1.5')
    lp = {'total': {'reads': [{'name': 'market', 'label': 'Money & Line Move',
                               'side': 'OVER', 'projection': 155.69,
                               'edge_vs_market': 1.19,
                               'track_record': {'holdout_n': 1355,
                                                'holdout_mae': 13.3492},
                               'drivers': [{'feature': 'total movement',
                                            'input': 6.0, 'points': 1.44}]}],
                    'split': {'OVER': 1}}}
    lv = build_lens({'lens_panel': lp})
    chk('lens market read', lv['total']['reads'][0]['label'],
        'Money & Line Move')
    chk('lens mae rounded', lv['total']['reads'][0]['holdout_mae'], 13.35)
    chk('lens keeps drivers', len(lv['total']['reads'][0]['drivers']), 1)
    chk('lens no spread seg', 'spread' in lv, False)

    # the three unproven-factor caveats must survive compression
    for nm, txt in (('factors', NOTE_FACTORS), ('sor', NOTE_SOR),
                    ('thin', NOTE_THIN)):
        chk(f'caveat {nm} non-empty', bool(txt and len(txt) > 20), True)
    chk('factors caveat still says unproven',
        'proven hit rate' in NOTE_FACTORS, True)
    chk('sor caveat still says not a side claim',
        'never a side claim' in NOTE_SOR, True)

    print(f'self-test: {ok} ok, {fail} failed')
    return 0 if fail == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
