#!/usr/bin/env python3
"""The factor doc's presentation, for the four sports that are not NCAAB.

Andy, 2026-12-29: "port the other four sports ... How do we ensure it looks
just like the factor doc but in app".

The answer is structural, and it is the whole design: there is ONE app
renderer and it is driven entirely by the section-and-row spec these modules
emit. It knows nothing about any sport. So every sport looks the same in the
app by construction, and the NCAAB spec is pinned to the real doc by
`test_ncaab_factor_view_matches_doc.py` (55 games, 1,210 rows, 0 mismatches,
mutation tested). NCAAB looks like the doc because it is tested against it;
the other four look like NCAAB because they share its renderer and its row
shape, which `self_test` asserts directly.

What is NOT claimed: that these four match THEIR OWN current docs. Those are
on the plainer board template -- CLAUDE.md carries porting them as an open
item -- so there is nothing doc-shaped to test them against yet. They are
built to the NCAAB doc's shape, which is what Andy called the standard.

== THE SECTIONS ARE PER SPORT BECAUSE THE DATA IS ======================
Measured 2026-12-29 rather than assumed, and the measurements changed the
design three times:

  * `nba_game_context` has NO points-per-game pair at all, only pace. So
    the scoring section is rebuilt from final scores by `factor_forms`, for
    every sport, exactly as the NCAAB doc does it -- which is also what
    makes it walk-forward safe.
  * NBA and NHL store rates as FRACTIONS (efg 0.54, sv% 0.90) while NCAAB
    and NCAAF store percents (efg 53.2, third down 41.7). A spec row
    therefore carries its own display scale; without it NBA shooting would
    render as "0.5%" and no gap would ever clear a threshold.
  * `nhl_game_results` has no `close_spread`, so NHL has no ATS record. It
    is omitted rather than faked from the context table's puck line, which
    would mean something different from every other sport's ATS row.

== THE THRESHOLDS ARE SCALE-BASED, NOT VALIDATED =======================
Each `thr` is about the median home-away gap on that metric over the last
120 games, so `better` marks an above-typical edge rather than noise. They
are NOT win-rate-validated, and implying otherwise would be the exact
failure the FADE PUBLIC tooltip was fixed for earlier today. That is the
same standing as the doc's own two tracked factors, which it says plainly
have no proven hit rate yet.

== ONE BRAND RULE IS LOAD-BEARING HERE =================================
`nfl_game_context` carries `madden_off/def/ovr`, 100% filled. CLAUDE.md
forbids that name on anything user-facing, so the row is labelled "Sweat
Stats team rating". The column keeps its name; the label never reaches a
user as Madden. A self-test asserts no spec label contains it.

Usage:
    python -B factor_view.py --self-test
    python -B factor_view.py --verify-columns      # hits the DB
"""
from __future__ import annotations
import argparse
import json
import sys

import factor_forms
from ncaab_factor_view import (
    NOTE_SOR, NOTE_THIN, publishable_note, build_lens, _f, _row, _named,
    unit,
)

VIEW_VERSION = 'factor_view_v1_2026-12-29'


def R(label, stem, thr, hi, mult=1.0, dp=1, sfx='', rev=False):
    """A comparable row. `mult` converts stored scale to displayed scale.

    `rev` means the columns are `<stem>_home` / `<stem>_away` instead of
    `home_<stem>` / `away_<stem>`. Measured 2026-12-29: `elo` is spelled
    that way in BOTH nba_game_context and nhl_game_context, and nothing
    else in those two tables is -- which is exactly why a coverage grep for
    `home_*` missed the NHL doc's Elo row and nearly dropped it from the
    port. nfl has `madden_off_gap_home` and ncaaf `ol_dl_weight_gap_home`
    on the same pattern; neither is a stat row today.
    """
    return {'label': label, 'stem': stem, 'thr': thr, 'hi': hi,
            'mult': mult, 'dp': dp, 'sfx': sfx, 'rev': rev}


def _keys(r):
    """(away_key, home_key) for a spec row, honouring `rev`."""
    st = r['stem']
    if r.get('rev'):
        return f'{st}_away', f'{st}_home'
    return f'away_{st}', f'home_{st}'


def S(label, stem, thr, note, mult=1.0, dp=1, sfx=''):
    """A style row: shows both numbers, never names a winner."""
    return {'label': label, 'stem': stem, 'thr': thr, 'hi': None,
            'mult': mult, 'dp': dp, 'sfx': sfx, 'rev': False,
            'style_note': note}


def B(label, stem, note=None):
    """A FLAG row: yes/no, never a winner.

    NBA's back-to-back is the case. The doc renders it yes/no and marks no
    side, because a flag is not a quantity -- a team on no rest is not
    "better" at rest, it is in a described situation.
    """
    return {'label': label, 'stem': stem, 'thr': None, 'hi': None,
            'mult': 1.0, 'dp': 0, 'sfx': '', 'flag': True, 'rev': False,
            'style_note': note}


# Every threshold below is about the MEDIAN home-away gap on that metric,
# measured over the last 200 context rows per sport on 2026-12-29, so a
# `better` call marks an above-typical edge rather than noise. They are NOT
# win-rate-validated -- same standing as the doc's own tracked factors,
# which say plainly they have no proven hit rate yet.
SPORT_SPECS = {
    'NBA': {
        'scoring_title': 'POINTS SCORED AND ALLOWED',
        'sections': [
            ('SHOOTING', None, [
                R('Its own shooting, eFG%', 'efg_pct', 1.0, True,
                  100.0, 1, '%'),
                R('What its defence allows, eFG%', 'opp_efg_pct', 1.0, False,
                  100.0, 1, '%'),
                R('Free throws drawn, per shot', 'ft_rate', 2.0, True,
                  100.0, 1, '%'),
            ]),
            ('THE REST OF HOW THEY PLAY', None, [
                R('Turnovers given away', 'tov_pct', 1.0, False,
                  100.0, 1, '%'),
                R('Turnovers it forces', 'opp_tov_pct', 1.0, True,
                  100.0, 1, '%'),
                R('Offensive rebounding', 'orb_pct', 2.0, True,
                  100.0, 1, '%'),
                R('Offence rating, points per 100', 'off_rating', 3.0, True),
                R('Defence rating, lower is better', 'def_rating', 3.0, False),
                R('The two ratings together, net', 'net_rating', 6.1, True),
                S('Pace, possessions per game', 'pace', 2.0,
                  'wants it faster'),
            ]),
        ],
        'records_extra': [
            R('Days rest', 'rest_days', 1.0, True, 1.0, 0, ' days'),
            B('Playing a second night in a row', 'is_b2b'),
            R('Minutes lost to injury, lower is better', 'injury_impact',
              22.5, False, 1.0, 1),
        ],
        'ranked': [('Schedule faced so far', 'sos', 0.6),
                   ('Resume quality, SoR', 'sor', 3.0)],
        'rank_of': 30,
    },
    'NHL': {
        'scoring_title': 'GOALS FOR AND AGAINST',
        'sections': [
            ('THE CHANCES IT CREATES AND GIVES UP', None, [
                R('Expected goals for, per 60', 'xgf_per60', 0.20, True,
                  1.0, 2),
                R('Expected goals against, per 60', 'xga_per60', 0.20, False,
                  1.0, 2),
                R('High-danger chances for', 'high_danger_for', 10.0, True,
                  1.0, 0),
                R('High-danger chances against', 'high_danger_against', 10.0,
                  False, 1.0, 0),
                R('Share of 5-on-5 shot attempts', '5v5_cf', 2.0, True,
                  100.0, 1, '%'),
            ]),
            ('THE REST OF HOW THEY PLAY', None, [
                R('Goals a game, last 10', 'l10_goals_per_game', 0.60, True,
                  1.0, 2),
                R('Goals allowed a game, last 10',
                  'l10_goals_against_per_game', 0.60, False, 1.0, 2),
                R('Power play, scores on', 'pp_pct', 3.4, True, 1.0, 1, '%'),
                R('Penalty kill, kills off', 'pk_pct', 3.6, True,
                  1.0, 1, '%'),
                R('Goalie save %, season', 'goalie_sv_pct', 1.8, True,
                  100.0, 1, '%'),
                R('Goalie save %, last 5', 'goalie_last5_sv_pct', 2.0, True,
                  100.0, 1, '%'),
                R('Goals its goalie saves above average', 'goalie_gsaa',
                  7.2, True, 1.0, 1),
                R('Elo rating', 'elo', 47.0, True, 1.0, 0, rev=True),
            ]),
        ],
        'records_extra': [
            R('Days rest', 'rest_days', 1.0, True, 1.0, 0, ' days'),
            R('Covers when favoured', 'covers_as_fav_pct', 12.1, True,
              1.0, 1, '%'),
            R('Covers as the underdog', 'covers_as_dog_pct', 9.4, True,
              1.0, 1, '%'),
        ],
        'ranked': [('Schedule faced so far', 'sos', 0.06),
                   ('Resume quality, SoR', 'sor', 0.40)],
        'rank_of': 32,
    },
    'NFL': {
        'scoring_title': 'POINTS SCORED AND ALLOWED',
        'sections': [
            ('MOVING THE BALL, AND STOPPING IT', None, [
                R('Offence rating', 'off_rating', 4.0, True, 1.0, 2),
                R('Passing EPA a game', 'pass_epa_pg', 4.0, True, 1.0, 2),
                R('Rushing EPA a game', 'rush_epa_pg', 1.5, True, 1.0, 2),
                R('Passing EPA its defence allows', 'def_pass_epa_allowed',
                  0.80, False, 1.0, 2),
                R('Rushing EPA its defence allows', 'def_rush_epa_allowed',
                  0.30, False, 1.0, 2),
            ]),
            ('THE REST OF HOW THEY PLAY', None, [
                R('Points allowed a game', 'def_ppg', 4.0, False),
                R('Yards allowed a game', 'def_ypg', 9.7, False, 1.0, 0),
                R('Passing yards a game', 'pass_yds_pg', 30.0, True, 1.0, 0),
                R('Rushing yards a game', 'rush_yds_pg', 20.0, True, 1.0, 0),
                R('Passing yards it allows', 'def_pass_ypg', 7.5, False,
                  1.0, 0),
                R('Rushing yards it allows', 'def_rush_ypg', 4.6, False,
                  1.0, 0),
                R('Sacks it makes a game', 'def_sacks_pg', 0.50, True, 1.0, 2),
                R('Sacks it gives up a game', 'sacks_suffered_pg', 0.60,
                  False, 1.0, 2),
                R('Interceptions it throws a game', 'pass_ints_pg', 0.30,
                  False, 1.0, 2),
                R('Interceptions it takes a game', 'def_ints_pg', 0.28, True,
                  1.0, 2),
                R('Fumbles it forces a game', 'def_fumbles_pg', 0.25, True,
                  1.0, 2),
                R('Penalties a game', 'penalties_pg', 0.90, False, 1.0, 2),
                R('Penalty yards a game', 'penalty_yds_pg', 9.3, False,
                  1.0, 1),
                R('Completions over expected', 'pass_cpoe', 3.3, True,
                  1.0, 1, '%'),
            ]),
        ],
        'records_extra': [
            R('Days rest', 'rest', 1.0, True, 1.0, 0, ' days'),
            # Never "Madden" on a user-facing label. CLAUDE.md rule 5.
            R('Sweat Stats team rating', 'madden_ovr', 4.0, True, 1.0, 0),
            R('Sweat Stats offence', 'madden_off', 5.5, True, 1.0, 0),
            R('Sweat Stats defence', 'madden_def', 4.0, True, 1.0, 0),
            R('Players in the top 100', 'top100_count', 2.0, True, 1.0, 0),
        ],
        'ranked': [('Schedule faced so far', 'sos', 0.66),
                   ('Resume quality, SoR', 'sor', 4.0)],
        'rank_of': 32,
    },
    'NCAAF': {
        'scoring_title': 'POINTS SCORED AND ALLOWED',
        'sections': [
            ('EFFICIENCY', None, [
                R('Offence EPA a play', 'off_epa_pp', 0.09, True, 1.0, 2),
                R('Defence EPA a play allowed', 'def_epa_pp', 0.07, False,
                  1.0, 2),
                R('Passing EPA its defence allows', 'def_pass_epa_allowed',
                  0.04, False, 1.0, 2),
                R('Rushing EPA its defence allows', 'def_rush_epa_allowed',
                  0.02, False, 1.0, 2),
                R('SP+ overall', 'sp_plus_overall', 8.7, True),
                R('SP+ offence', 'sp_plus_off', 5.5, True),
                R('SP+ defence, lower is better', 'sp_plus_def', 4.4, False),
            ]),
            ('THE REST OF HOW THEY PLAY', None, [
                R('Third downs converted', 'third_down_pct', 6.0, True,
                  1.0, 1, '%'),
                R('Touchdowns from the red zone', 'rz_td_rate', 9.4, True,
                  100.0, 1, '%'),
                R('Red-zone touchdowns it allows', 'opp_rz_td_rate', 7.2,
                  False, 100.0, 1, '%'),
                R('Success rate its defence allows',
                  'def_success_rate_allowed', 1.0, False, 100.0, 1, '%'),
                R('Explosiveness its defence allows',
                  'def_explosiveness_allowed', 0.02, False, 1.0, 2),
                R('Points allowed a game', 'def_ppg', 4.0, False),
                R('Passing yards a game', 'pass_yds_pg', 30.0, True, 1.0, 0),
                R('Rushing yards a game', 'rush_yds_pg', 20.0, True, 1.0, 0),
                R('Passing yards it allows', 'def_pass_ypg', 13.6, False,
                  1.0, 0),
                R('Rushing yards it allows', 'def_rush_ypg', 10.2, False,
                  1.0, 0),
                R('Turnovers a game', 'turnovers_pg', 0.30, False, 1.0, 2),
                R('Turnover margin, season', 'to_margin', 6.0, True, 1.0, 0),
                R('Interceptions it takes a game', 'def_ints_pg', 0.26, True,
                  1.0, 2),
                R('Sacks it makes a game', 'def_sacks_pg', 0.50, True, 1.0, 2),
                R('Penalties a game', 'penalties_pg', 1.10, False, 1.0, 2),
                R('Penalty yards a game', 'penalty_yds_pg', 10.4, False,
                  1.0, 1),
                R('Time of possession, minutes', 'top_min', 2.0, True),
                R('Offensive line, average weight', 'ol_avg_wt', 6.1, True,
                  1.0, 0, ' lb'),
                R('Defensive line, average weight', 'dl_avg_wt', 10.9, True,
                  1.0, 0, ' lb'),
                R('Recruiting talent, composite', 'talent', 67.1, True,
                  1.0, 0),
                R('Production returning from last year',
                  'returning_production', 23.0, True, 100.0, 0, '%'),
            ]),
        ],
        'records_extra': [],
        'ranked': [('Schedule faced so far', 'sos', 1.04),
                   ('Resume quality, SoR', 'sor', 3.24)],
        'rank_of': 136,
    },
}

#: Stems measured BELOW the 80% fill bar on 2026-12-29 and shown anyway,
#: because the sport's doc already showed them and dropping a row to make a
#: gate green is the wrong trade. Listed with the fill so `--verify-columns`
#: still FAILS on any new thin column rather than shrugging at all of them.
KNOWN_THIN = {
    ('NHL', 'pp_pct'): 35.0,
    ('NHL', 'pk_pct'): 35.0,
    ('NHL', 'goalie_sv_pct'): 67.0,
    ('NHL', 'goalie_gsaa'): 67.0,
    ('NHL', 'goalie_last5_sv_pct'): 83.0,
    ('NHL', 'covers_as_fav_pct'): 78.0,
    ('NHL', 'covers_as_dog_pct'): 78.0,
    ('NCAAF', 'talent'): 59.5,
    ('NCAAF', 'rz_td_rate'): 59.5,
    ('NCAAF', 'opp_rz_td_rate'): 59.5,
}

NOTE_SCALE = ('These gaps mark an above-typical edge on each measure, '
              'not a proven betting edge.')


def _pick(a, h, thr, higher, mult=1.0):
    """('A'|'H'|None) when the gap clears `thr`. Mirrors the doc's rule.

    `thr` is in DISPLAYED units, so the stored value is scaled before the
    gap is measured. Without this an NBA eFG% gap of 0.033 is compared to a
    1.0 percentage-point bar and NO row in the sport can ever clear it --
    which is how the first run of this module behaved, four rows silent.
    """
    a, h = _f(a), _f(h)
    if a is None or h is None:
        return None
    a, h = a * mult, h * mult
    if abs(a - h) < thr:
        return None
    hi = h > a
    if higher is None:
        return 'H' if hi else 'A'
    return ('H' if hi else 'A') if higher else ('A' if hi else 'H')


def _fmt(v, mult, dp, sfx):
    """Displayed value. The suffix depluralises through the doc's `unit`."""
    v = _f(v)
    if v is None:
        return None
    t = f'{v * mult:.{dp}f}'
    return f'{t}{unit(t, sfx)}'


def _pct(w, l):
    d = w + l
    return (w / d) if d else None


def _mean(xs):
    return (sum(xs) / len(xs)) if xs else None


def _flag_row(r, av, hv):
    """yes / no, and never a side.

    A flag is not a quantity: a team on no rest is not "better" at rest, it
    is in a described situation. The doc marks no winner on back-to-back
    for exactly that reason, so neither does this.
    """
    def t(v):
        return None if v is None else ('yes' if v else 'no')
    return _row(r['label'], t(av), t(hv), None, r.get('style_note'))


def build_sections(sport, c, fa, fh, at, ht):
    spec = SPORT_SPECS[sport]
    out = []
    for title, note, rows in spec['sections']:
        built = []
        for r in rows:
            _ak, _hk = _keys(r)
            av, hv = c.get(_ak), c.get(_hk)
            if r.get('flag'):
                built.append(_flag_row(r, av, hv))
                continue
            s = _pick(av, hv, r['thr'], r['hi'], r['mult'])
            a_txt = _fmt(av, r['mult'], r['dp'], r['sfx'])
            h_txt = _fmt(hv, r['mult'], r['dp'], r['sfx'])
            if r.get('style_note'):
                built.append(_row(
                    r['label'], a_txt, h_txt, None,
                    (f"{_named(s, at, ht)} {r['style_note']}") if s else None))
            else:
                built.append(_row(r['label'], a_txt, h_txt,
                                  _named(s, at, ht)))
        out.append({'title': title, 'note': note or NOTE_SCALE,
                    'rows': built})

    # ---- scoring, rebuilt from final scores (see factor_forms)
    rows = []
    for lbl, av, ac, hv, hc in (
            ('Scored at home', _mean(fa.h_for), len(fa.h_for),
             _mean(fh.h_for), len(fh.h_for)),
            ('Allowed at home', _mean(fa.h_ag), len(fa.h_ag),
             _mean(fh.h_ag), len(fh.h_ag)),
            ('Scored on the road', _mean(fa.a_for), len(fa.a_for),
             _mean(fh.a_for), len(fh.a_for)),
            ('Allowed on the road', _mean(fa.a_ag), len(fa.a_ag),
             _mean(fh.a_ag), len(fh.a_ag))):
        r = _row(lbl, _fmt(av, 1.0, 1, ''), _fmt(hv, 1.0, 1, ''), None)
        r['away_n'], r['home_n'] = ac, hc
        # `tonight` is the doc's own marker on the four home/road
        # split rows -- `tr.tonight th` darkens the label, because
        # these four describe the venue THIS game is played at.
        # Carried in the spec so factor_doc_table reproduces the
        # doc byte-for-byte instead of approximating it.
        r['tonight'] = True
        rows.append(r)
    for lbl, av, hv, hi in (
            ('Scored, all games', _mean(fa.all_for()), _mean(fh.all_for()),
             True),
            ('Allowed, all games', _mean(fa.all_ag()), _mean(fh.all_ag()),
             False)):
        s = _pick(av, hv, 3.0, hi)
        rows.append(_row(lbl, _fmt(av, 1.0, 1, ''), _fmt(hv, 1.0, 1, ''),
                         _named(s, at, ht)))
    thin = min(len(fa.a_for), len(fh.h_for)) <= 3
    out.append({'title': spec['scoring_title'],
                'note': NOTE_THIN if thin else None, 'rows': rows})

    # ---- records
    rows = []
    s = _pick(_pct(fa.w, fa.l), _pct(fh.w, fh.l), 0.15, True)
    rows.append(_row('Won-lost', f'{fa.w}-{fa.l}', f'{fh.w}-{fh.l}',
                     _named(s, at, ht)))
    if getattr(fa, 'has_ats', True) and getattr(fh, 'has_ats', True):
        s = _pick(_pct(fa.ats_w, fa.ats_l), _pct(fh.ats_w, fh.ats_l),
                  0.15, True)
        rows.append(_row('Against the spread, all games',
                         f'{fa.ats_w}-{fa.ats_l}', f'{fh.ats_w}-{fh.ats_l}',
                         _named(s, at, ht)))
        s = _pick(_pct(fa.ats_a_w, fa.ats_a_l), _pct(fh.ats_h_w, fh.ats_h_l),
                  0.15, True)
        r = _row('Against the spread, in tonight’s role',
                 f'{fa.ats_a_w}-{fa.ats_a_l}', f'{fh.ats_h_w}-{fh.ats_h_l}',
                 _named(s, at, ht))
        r['away_qual'], r['home_qual'] = 'on the road', 'at home'
        rows.append(r)
    s = _pick(_pct(fa.ov, fa.un), _pct(fh.ov, fh.un), 0.15, True)
    rows.append(_row('Overs and unders', f'{fa.ov}-{fa.un}',
                     f'{fh.ov}-{fh.un}', _named(s, at, ht)))
    for r in spec['records_extra']:
        _ak, _hk = _keys(r)
        av, hv = c.get(_ak), c.get(_hk)
        if r.get('flag'):
            rows.append(_flag_row(r, av, hv))
            continue
        s = _pick(av, hv, r['thr'], r['hi'], r['mult'])
        rows.append(_row(r['label'], _fmt(av, r['mult'], r['dp'], r['sfx']),
                         _fmt(hv, r['mult'], r['dp'], r['sfx']),
                         _named(s, at, ht)))
    for label, stem, thr in spec['ranked']:
        av, hv = c.get(f'away_{stem}'), c.get(f'home_{stem}')
        s = _pick(av, hv, thr, True)
        r = _row(label, _fmt(av, 1.0, 2, ''), _fmt(hv, 1.0, 2, ''),
                 _named(s, at, ht))
        r['away_rank'] = _fmt(c.get(f'away_{stem}_rank'), 1.0, 0, '')
        r['home_rank'] = _fmt(c.get(f'home_{stem}_rank'), 1.0, 0, '')
        r['rank_of'] = spec['rank_of']
        rows.append(r)
    out.append({'title': 'RECORDS AND SITUATIONS', 'note': NOTE_SOR,
                'rows': rows})
    return out


def build_engine(c):
    """Same contract as the NCAAB one: labelled by source, note guarded.

    See ncaab_factor_view.build_engine for why the note goes through
    `publishable_note` -- the owner override prepends an LLM prompt frame
    that names Andy and a price, and this field renders verbatim.
    """
    pp = c.get('primary_play')
    if isinstance(pp, str):
        try:
            pp = json.loads(pp)
        except ValueError:
            return None
    if not isinstance(pp, dict):
        return None
    return {
        'label': pp.get('label'), 'market': pp.get('type'),
        'side': pp.get('side'), 'line': pp.get('line'),
        'tier': pp.get('tier'), 'conviction': pp.get('conviction'),
        'note': publishable_note(pp.get('sub')),
        'source': 'owner' if pp.get('_owner') else 'engine',
        'sweat_tier': c.get('sweat_tier'),
    }


START_COL = {'NBA': 'commence_time_utc', 'NHL': 'commence_time',
             'NFL': 'kickoff_utc', 'NCAAF': 'kickoff_utc'}

CTX_TABLE = {'NBA': 'nba_game_context', 'NHL': 'nhl_game_context',
             'NFL': 'nfl_game_context', 'NCAAF': 'ncaaf_game_context'}


def ctx_columns(sport):
    """Every context column this sport's spec reads, home_/away_ included.

    Exported so a generator with an EXPLICIT select can derive its column
    list from the spec instead of hand-copying 30 names. The NFL read
    generator is the one that needs it; the other three select *. Hand
    copies drift, and the failure mode is silent: PostgREST hands back a
    row missing the key, `.get` returns None, and every row in the section
    renders blank with no error anywhere.
    """
    sport = sport.upper()
    spec = SPORT_SPECS[sport]
    srows = [r for _t, _n, rs in spec['sections'] for r in rs]
    srows += list(spec['records_extra'])
    cols = []
    for r in srows:
        ak, hk = _keys(r)
        cols += [hk, ak]
    for _l, stem, _t in spec['ranked']:
        cols += [f'home_{stem}', f'away_{stem}',
                 f'home_{stem}_rank', f'away_{stem}_rank']
    cols += ['game_id', 'game_date', 'home_team', 'away_team',
             'close_spread', 'open_spread', 'close_total', 'open_total',
             'primary_play', 'sweat_tier', START_COL[sport]]
    seen, out = set(), []
    for c in cols:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def build_view(sport, c, fa, fh):
    sport = sport.upper()
    at = str(c.get('away_team') or '')
    ht = str(c.get('home_team') or '')
    return {
        'view_version': VIEW_VERSION,
        'sport': sport,
        'game_id': c.get('game_id'),
        'game_date': c.get('game_date'),
        'away_team': at,
        'home_team': ht,
        'tip_utc': c.get(START_COL.get(sport, 'commence_time')),
        'market': {
            'close_spread': _f(c.get('close_spread')),
            'open_spread': _f(c.get('open_spread')),
            'close_total': _f(c.get('close_total')),
            'open_total': _f(c.get('open_total')),
            'home_ml': c.get('close_home_ml') or c.get('home_ml_close'),
            'away_ml': c.get('close_away_ml') or c.get('away_ml_close'),
        },
        'sections': build_sections(sport, c, fa, fh, at, ht),
        'engine': build_engine(c),
        'lens': build_lens(c),
    }


# ------------------------------------------------------------- verify cols
def verify_columns():
    """Every stem a spec names must EXIST and be populated. No guesses.

    This is the gate against the standing trap: a column map is a guess
    until a select returns it, and a present-but-empty column fails
    silently. Asking PostgREST for an absent column 400s the whole select,
    so the spec is checked against the live key set instead.
    """
    import os
    import urllib.request
    from dotenv import load_dotenv
    load_dotenv('.env')
    url = os.environ['SUPABASE_URL']
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
           or os.environ['SUPABASE_KEY'])
    bad = 0
    for sport, tbl in CTX_TABLE.items():
        req = urllib.request.Request(
            f'{url}/rest/v1/{tbl}?select=*&order=game_date.desc&limit=200',
            headers={'apikey': key, 'Authorization': 'Bearer ' + key})
        with urllib.request.urlopen(req) as fh_:
            rows = json.loads(fh_.read().decode())
        cols = set(rows[0].keys()) if rows else set()
        spec = SPORT_SPECS[sport]
        srows = [r for _t, _n, rs in spec['sections'] for r in rs]
        srows += list(spec['records_extra'])
        srows += [R(l, st, t, True) for l, st, t in spec['ranked']]
        ranked = [s for _l, s, _t in spec['ranked']]
        print(f'\n=== {sport} ({tbl}, {len(rows)} rows read)')
        for _r in srows:
            stem = _r['stem']
            _ak, _hk = _keys(_r)
            miss = [s for s in (_hk, _ak) if s not in cols]
            if miss:
                print(f'   MISSING  {stem}: {miss}')
                bad += 1
                continue
            filled = sum(1 for r in rows
                         if r.get(_hk) is not None
                         and r.get(_ak) is not None)
            pc = 100.0 * filled / len(rows) if rows else 0.0
            if pc >= 80:
                print(f'   {pc:5.1f}%  {stem}')
            elif (sport, stem) in KNOWN_THIN:
                # Declared sparse and shown anyway, because the sport's doc
                # already showed it. Dropping a row to make a gate green is
                # the wrong trade; declaring it keeps the gate meaningful
                # for every column that is NOT declared.
                print(f'   {pc:5.1f}%  {stem}   (thin, declared)')
            else:
                bad += 1
                print(f'   {pc:5.1f}%  {stem}   <-- THIN AND UNDECLARED')
        for stem in ranked:
            for rc in (f'home_{stem}_rank', f'away_{stem}_rank'):
                if rc not in cols:
                    print(f'   MISSING  {rc}')
                    bad += 1
        if START_COL[sport] not in cols:
            print(f'   MISSING  start column {START_COL[sport]}')
            bad += 1
    print(f'\n{"FAIL" if bad else "OK"}: {bad} problem(s)')
    return 1 if bad else 0


# ------------------------------------------------------------------ tests
def _nba_ctx():
    return {'away_team': 'Celtics', 'home_team': 'Lakers',
            'away_efg_pct': 0.561, 'home_efg_pct': 0.528,
            'away_opp_efg_pct': 0.540, 'home_opp_efg_pct': 0.551,
            'away_ft_rate': 0.21, 'home_ft_rate': 0.26,
            'away_tov_pct': 0.130, 'home_tov_pct': 0.121,
            'away_opp_tov_pct': 0.125, 'home_opp_tov_pct': 0.140,
            'away_orb_pct': 0.262, 'home_orb_pct': 0.301,
            'away_off_rating': 118.2, 'home_off_rating': 112.0,
            'away_def_rating': 110.1, 'home_def_rating': 115.4,
            'away_pace': 96.5, 'home_pace': 100.2,
            'away_rest_days': 1, 'home_rest_days': 3,
            'away_sos': 0.44, 'home_sos': -0.31,
            'away_sos_rank': 7, 'home_sos_rank': 22,
            'away_sor': 4.10, 'home_sor': -1.80,
            'away_sor_rank': 3, 'home_sor_rank': 19}


def _nhl_ctx():
    return {'away_team': 'Bruins', 'home_team': 'Kings',
            'away_xgf_per60': 2.91, 'home_xgf_per60': 2.44,
            'away_xga_per60': 2.30, 'home_xga_per60': 2.72,
            'away_high_danger_for': 62, 'home_high_danger_for': 48,
            'away_high_danger_against': 44, 'home_high_danger_against': 59,
            'away_5v5_cf': 0.536, 'home_5v5_cf': 0.489,
            'away_l10_goals_per_game': 3.4, 'home_l10_goals_per_game': 2.6,
            'away_l10_goals_against_per_game': 2.5,
            'home_l10_goals_against_per_game': 3.3,
            'away_goalie_last5_sv_pct': 0.924,
            'home_goalie_last5_sv_pct': 0.889,
            'away_rest_days': 1, 'home_rest_days': 3,
            'away_sos': 0.05, 'home_sos': -0.04,
            'away_sos_rank': 9, 'home_sos_rank': 21,
            'away_sor': 0.60, 'home_sor': -0.10,
            'away_sor_rank': 5, 'home_sor_rank': 20}


def self_test():
    ok = fail = 0

    def allrows(v):
        """Every row by label, regardless of which section holds it.

        The tests used to index a section then a label, so moving a row
        between sections broke six assertions that were testing nothing
        about sections. What the tests actually assert is the VALUE and the
        `better` call, so they look the row up by label alone.
        """
        out = {}
        for sec in v['sections']:
            for r in sec['rows']:
                out[r['label']] = r
        return out

    def chk(name, got, want):
        nonlocal ok, fail
        if got == want:
            ok += 1
        else:
            fail += 1
            print(f'  FAIL {name}: got {got!r} want {want!r}')

    fa = factor_forms.Form(True)
    fh = factor_forms.Form(True)
    fa.h_for = [110.0, 108.0]
    fa.h_ag = [100.0, 99.0]
    fa.a_for = [101.0]
    fa.a_ag = [112.0]
    fa.w, fa.l = 2, 1
    fa.ats_w, fa.ats_l = 2, 1
    fa.ats_a_w, fa.ats_a_l = 1, 0
    fa.ov, fa.un = 2, 1
    fh.h_for = [120.0] * 5
    fh.h_ag = [110.0] * 5
    fh.a_for = [115.0] * 4
    fh.a_ag = [112.0] * 4
    fh.w, fh.l = 7, 2
    fh.ats_w, fh.ats_l = 5, 4
    fh.ats_h_w, fh.ats_h_l = 3, 2
    fh.ov, fh.un = 4, 5

    # ---- NBA: the fraction scale is the thing most likely to break
    v = build_view('NBA', _nba_ctx(), fa, fh)
    secs = {s['title']: s for s in v['sections']}
    chk('nba four sections', len(v['sections']), 4)
    chk('nba section order', [s['title'] for s in v['sections']],
        ['SHOOTING', 'THE REST OF HOW THEY PLAY',
         'POINTS SCORED AND ALLOWED', 'RECORDS AND SITUATIONS'])
    R_ = allrows(v)
    # 0.561 must display as 56.1%, not 0.6%
    chk('nba efg displayed as percent',
        R_['Its own shooting, eFG%']['away'], '56.1%')
    chk('nba efg better', R_['Its own shooting, eFG%']['better'], 'Celtics')
    # opp efg 54.0 vs 55.1, gap 1.1 clears 1.0, LOWER better -> away
    chk('nba opp efg better',
        R_['What its defence allows, eFG%']['better'], 'Celtics')
    rest = R_
    chk('nba ft rate value', rest['Free throws drawn, per shot']['home'],
        '26.0%')
    chk('nba ft rate better', rest['Free throws drawn, per shot']['better'],
        'Lakers')
    # tov 13.0 vs 12.1, gap 0.9 < 1.0 -> nobody
    chk('nba tov under threshold', rest['Turnovers given away']['better'],
        None)
    chk('nba forced tov better', rest['Turnovers it forces']['better'],
        'Lakers')
    chk('nba pace never wins', rest['Pace, possessions per game']['better'],
        None)
    chk('nba pace note', rest['Pace, possessions per game']['note'],
        'Lakers wants it faster')
    # fixture rest is away 1 / home 3 -> the singular case reaches a real row
    chk('nba rest singular', rest['Days rest']['away'], '1 day')
    chk('nba rest plural', rest['Days rest']['home'], '3 days')
    recs = allrows(v)
    chk('nba has ats row', 'Against the spread, all games' in recs, True)
    chk('nba rank_of', recs['Resume quality, SoR']['rank_of'], 30)
    chk('nba rank value', recs['Resume quality, SoR']['away_rank'], '3')
    pts = secs['POINTS SCORED AND ALLOWED']['rows']
    chk('nba scoring carries n', pts[0]['away_n'], 2)
    chk('nba thin note', secs['POINTS SCORED AND ALLOWED']['note'], NOTE_THIN)

    # ---- NHL: no ATS rows at all, fractions scaled
    nfa, nfh = factor_forms.Form(False), factor_forms.Form(False)
    nfa.h_for = [3.0, 4.0]
    nfa.h_ag = [2.0, 1.0]
    nfa.a_for = [2.0] * 5
    nfa.a_ag = [3.0] * 5
    nfa.w, nfa.l = 4, 3
    nfa.ov, nfa.un = 3, 4
    nfh.h_for = [5.0] * 6
    nfh.h_ag = [2.0] * 6
    nfh.a_for = [3.0] * 5
    nfh.a_ag = [3.0] * 5
    nfh.w, nfh.l = 6, 5
    nfh.ov, nfh.un = 5, 6
    nv = build_view('NHL', _nhl_ctx(), nfa, nfh)
    nsecs = {s['title']: s for s in nv['sections']}
    chk('nhl scoring title', 'GOALS FOR AND AGAINST' in nsecs, True)
    nrecs = allrows(nv)
    chk('nhl omits ats', 'Against the spread, all games' in nrecs, False)
    chk('nhl omits ats role',
        'Against the spread, in tonight’s role' in nrecs, False)
    chk('nhl keeps won-lost', nrecs['Won-lost']['away'], '4-3')
    chk('nhl keeps ou', 'Overs and unders' in nrecs, True)
    nch = allrows(nv)
    chk('nhl xgf 2dp', nch['Expected goals for, per 60']['away'], '2.91')
    chk('nhl xgf better', nch['Expected goals for, per 60']['better'],
        'Bruins')
    chk('nhl xga lower better',
        nch['Expected goals against, per 60']['better'], 'Bruins')
    nrest = allrows(nv)
    chk('nhl sv% scaled', nrest['Goalie save %, last 5']['away'], '92.4%')

    # ---- NFL: the brand rule, and the other rank denominator
    def spec_labels(sp):
        """EVERY label in a spec, sections and records_extra and ranked.

        The brand assertion used to scan `sections` only, and when the
        Sweat Stats rows moved into records_extra it went on passing while
        checking a set that no longer contained them. A rule that can only
        see part of the thing it guards is not a guard.
        """
        sp = SPORT_SPECS[sp]
        out = [r['label'] for _t, _n, rs in sp['sections'] for r in rs]
        out += [r['label'] for r in sp['records_extra']]
        out += [l for l, _s, _t in sp['ranked']]
        return out

    labels = spec_labels('NFL')
    chk('nfl never says madden',
        any('madden' in l.lower() for l in labels), False)
    chk('nfl says sweat stats',
        any('Sweat Stats' in l for l in labels), True)
    # no sport may leak the forbidden name, on any row of any kind
    for _sp in SPORT_SPECS:
        chk(f'{_sp} never says madden',
            any('madden' in l.lower() for l in spec_labels(_sp)), False)
    nflv = build_view('NFL', {'away_team': 'Lions', 'home_team': 'Bears',
                              'away_madden_ovr': 88, 'home_madden_ovr': 79},
                      fa, fh)
    nflrest = allrows(nflv)
    chk('nfl rating better', nflrest['Sweat Stats team rating']['better'],
        'Lions')
    chk('nfl rank_of', [r for r in nflv['sections'][3]['rows']
                        if r['label'] == 'Resume quality, SoR'][0]['rank_of'],
        32)

    # ---- every sport emits the SAME SHAPE; this is what makes the app look
    #      identical across sports, since one renderer consumes all of them
    for sp in ('NBA', 'NHL', 'NFL', 'NCAAF'):
        vv = build_view(sp, {'away_team': 'A', 'home_team': 'H'},
                        factor_forms.Form(True), factor_forms.Form(True))
        chk(f'{sp} section count', len(vv['sections']), 4)
        chk(f'{sp} last section is records',
            vv['sections'][-1]['title'], 'RECORDS AND SITUATIONS')
        for sec in vv['sections']:
            chk(f'{sp} section keys', sorted(sec.keys()),
                ['note', 'rows', 'title'])
            for rr in sec['rows']:
                chk(f'{sp} row keys',
                    [k for k in ('label', 'away', 'home', 'better')
                     if k not in rr], [])
        chk(f'{sp} missing data -> no winner',
            all(r['better'] is None for r in vv['sections'][0]['rows']), True)
        chk(f'{sp} missing data -> no value',
            all(r['away'] is None for r in vv['sections'][0]['rows']), True)

    # ---- the engine note must still be guarded here, not just in NCAAB
    e = build_engine({'primary_play': {
        'label': 'X -3', '_owner': True,
        'sub': 'OWNER-DECLARED PLAY (Andy): X -3 at -110. Make the case.'}})
    chk('engine owner source', e['source'], 'owner')
    chk('engine frame dropped', e['note'], None)
    e2 = build_engine({'primary_play': {
        'label': 'Y -3', 'sub': 'INFO ONLY: no graded record yet'}})
    chk('engine candour kept', e2['note'], 'INFO ONLY: no graded record yet')

    # ---- the caveat must disclaim rather than imply an edge
    chk('scale note disclaims', 'not a proven betting edge' in NOTE_SCALE,
        True)

    # ---- the threshold is in DISPLAYED units. This is the bug the first
    #      run of this module had: a 0.033 fraction gap measured against a
    #      1.0 percentage-point bar silenced every scaled row in NBA.
    chk('thr scaled: fraction gap clears', _pick(0.561, 0.528, 1.0, True,
                                                 100.0), 'A')
    chk('thr unscaled would not have', _pick(0.561, 0.528, 1.0, True), None)
    chk('thr scaled: small gap still under', _pick(0.531, 0.528, 1.0, True,
                                                   100.0), None)
    chk('thr scaled: lower-better flips', _pick(0.561, 0.528, 1.0, False,
                                                100.0), 'H')

    # ---- reversed column names. `elo` is `elo_home`/`elo_away` in both NBA
    #      and NHL and nothing else in those tables is, which is how a
    #      coverage grep for home_* missed the NHL doc's Elo row.
    chk('rev keys flip', _keys(R('L', 'elo', 1, True, rev=True)),
        ('elo_away', 'elo_home'))
    chk('normal keys', _keys(R('L', 'pace', 1, True)),
        ('away_pace', 'home_pace'))
    chk('flag rows have rev', _keys(B('L', 'is_b2b')),
        ('away_is_b2b', 'home_is_b2b'))
    chk('style rows have rev', _keys(S('L', 'pace', 1, 'n')),
        ('away_pace', 'home_pace'))
    _elo = build_view('NHL', {'away_team': 'A', 'home_team': 'H',
                              'elo_away': 1400, 'elo_home': 1460}, 
                      factor_forms.Form(False), factor_forms.Form(False))
    _er = {r['label']: r for s_ in _elo['sections'] for r in s_['rows']}
    chk('rev row reads its own columns', _er['Elo rating']['home'], '1460')
    chk('rev row picks a side', _er['Elo rating']['better'], 'H')

    # ---- every spec names a start column we can actually read
    for sp in SPORT_SPECS:
        chk(f'{sp} has start col', sp in START_COL, True)

    # ---- ctx_columns must cover every stem the spec reads, or an explicit
    #      select silently drops a section
    for sp in SPORT_SPECS:
        cols = set(ctx_columns(sp))
        spec = SPORT_SPECS[sp]
        srows = [r for _t, _n, rs in spec['sections'] for r in rs]
        srows += list(spec['records_extra'])
        srows += [R(l, st, t, True) for l, st, t in spec['ranked']]
        missing = [r['stem'] for r in srows
                   if _keys(r)[0] not in cols or _keys(r)[1] not in cols]
        chk(f'{sp} ctx_columns covers spec', missing, [])
        chk(f'{sp} ctx_columns has start', START_COL[sp] in cols, True)
        chk(f'{sp} ctx_columns has primary_play', 'primary_play' in cols,
            True)
        chk(f'{sp} ctx_columns deduped',
            len(cols), len(ctx_columns(sp)))

    print(f'self-test: {ok} ok, {fail} failed')
    return 0 if fail == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--verify-columns', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.verify_columns:
        return verify_columns()
    print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
