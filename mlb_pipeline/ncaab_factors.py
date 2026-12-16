#!/usr/bin/env python3
"""The ONE owner of NCAAB factor thresholds, claim labels and fact lines.

== WHY THIS FILE EXISTS ================================================
Andy, 2026-12-14: "You not connecting the dots from the data from factor
doc to use for the write up for the POTd is baffling to me be better, be
smarter" -- and, on the write-up that resulted: "writing a shit wirte up
for the POTD is cop out by saying only 55 conviction, thats retsraded".

Both complaints are the same defect. `build_game_snapshot_page.py` reads
eighteen factor columns out of `ncaab_game_context` and prints them on the
nightly factor doc. `generate_potd_narrative.py` loads THE SAME ROW with
`select=*` -- so every one of those columns was already sitting in its
`ctx` dict -- and then named not one of them in the prompt. Its five
"sport-neutral" lookups are the wrong names for this sport:

    prompt looked for          NCAAB actually stores
    home_net_rating            home_adj_oe / home_adj_de
    home_pace                  home_tempo
    elo_home                   (nothing)
    home_rest_days             (null on this slate)

Four of five resolved to None. What was left in the facts block that
sounded like support was CONVICTION -- so the model leaned on it and wrote
"the conviction level itself signals there is substantive backing here".
That is a cop-out the prompt engineered: a conviction score is a model
OUTPUT, not evidence for a side, and quoting it at a hand-curated pick is
already against CLAUDE.md. The fix is not a better instruction, it is
giving the write-up the numbers the doc already computed.

Keeping the thresholds here rather than re-typed in the narrative builder
follows the precedent already in generate_potd_narrative.py, which imports
_PROJ_HOME_POS instead of re-listing it: "A hand-kept second copy of a
lookup the real code owns drifts the moment the real one changes."

== THE CONVENTIONS THAT BITE ===========================================
  * Every factor here is a PERCENTAGE except adj_oe/adj_de (points per 100
    possessions), tempo (possessions per 40 min) and sos (a +/- rating).
  * adj_de and to_o are LOWER-IS-BETTER. `higher_better=False` carries it.
  * A gap under its threshold is a DIRECTION, NOT A MARGIN. The doc refuses
    to crown a team inside the threshold and so does this; the turnover
    factor was measured with no magnitude gradient at all (8-1 at a 0.03
    gap and 8-1 at a 10.30 gap), so a tenth of a point is noise.
  * SOS is reported but is NOT a claim in favour of a side on its own -- a
    tough schedule explains a weak record, it does not predict a cover.
"""
from __future__ import annotations

#: Minimum gap a factor must clear before either side is called better on it.
#: These are the doc's own numbers; build_game_snapshot_page imports them.
T_EFG, T_FTR, T_TOV, T_ORB = 2.0, 3.0, 1.5, 3.0
T_HT, T_RATING, T_TEMPO, T_PTS = 1.0, 3.0, 2.0, 3.0
T_SOS, T_PCT = 2.0, 0.15
#: Strength of RECORD. Same units and same bar as SOS -- both are rating
#: points on tonight's slate (SOR spans -9.4..+10.0, SOS -3.7..+4.8), so a
#: separate threshold would be a second number to keep in step for no gain.
T_SOR = 2.0

#: (column stem, prose label, threshold, higher_is_better, unit, plain name)
#: Order is the order the doc makes its claims in.
FACTORS = (
    ('efg_o',  'is the better shooting team',        T_EFG,    True,  '%',   'effective field-goal %'),
    ('efg_d',  'defends the shot better',            T_EFG,    False, '%',   'opponent effective FG%'),
    ('ftr_o',  'gets to the free-throw line more',   T_FTR,    True,  '%',   'free-throw rate'),
    ('to_o',   'takes better care of the ball',      T_TOV,    False, '%',   'turnover rate'),
    ('or_o',   'rebounds its own misses better',     T_ORB,    True,  '%',   'offensive rebound %'),
    ('adj_oe', 'has the better offence',             T_RATING, True,  '',    'adjusted offensive efficiency'),
    ('adj_de', 'has the better defence',             T_RATING, False, '',    'adjusted defensive efficiency'),
    ('tempo',  'plays faster',                       T_TEMPO,  True,  '',    'tempo'),
    ('sos',    'has played the tougher schedule',    T_SOS,    True,  '',    'strength of schedule'),
    ('sor',    'has the better resume',              T_SOR,    True,  '',    'strength of record'),
)

#: The two factors the nightly doc tracks as its signal, because they are the
#: least priced into the closing line. They do NOT have a proven hit rate --
#: the doc says so in those words and so must anything built on them.
SIGNAL_STEMS = ('ftr_o', 'or_o')

#: Factors that describe a team's resume rather than argue a side.
#: 2026-12-15: `sor` joins them. Strength of RECORD is the most tempting
#: column on the page to argue from -- it is literally a quality rating and
#: it reads like merit -- which is exactly why it is declared here. A good
#: resume is already in the closing line, and nothing in the NCAAB input
#: families scanned forward against ATS covers
#: ([[project_ncaab_ats_has_no_forward_signal]]). It is REPORTED, with its
#: national rank, and it argues for no side.
NOT_A_SIDE_CLAIM = ('sos', 'tempo', 'sor')


def fnum(x):
    """float or None, never a raise."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v                       # NaN


def pick_side(a, h, thresh, higher_better=True):
    """('A'|'H'|None) when the gap clears `thresh`. The doc's own rule."""
    a, h = fnum(a), fnum(h)
    if a is None or h is None or abs(a - h) < thresh:
        return None
    hi = h > a
    return ('H' if hi else 'A') if higher_better else ('A' if hi else 'H')


def claims(ctx: dict) -> dict:
    """{'H': [label, ...], 'A': [...]} -- who is better at what, per the
    doc's thresholds. Side claims only; SOS and tempo are excluded."""
    out = {'H': [], 'A': []}
    for stem, label, th, hi, _u, _n in FACTORS:
        if stem in NOT_A_SIDE_CLAIM:
            continue
        s = pick_side(ctx.get(f'away_{stem}'), ctx.get(f'home_{stem}'), th, hi)
        if s:
            out[s].append(label)
    return out


def factor_lines(ctx: dict, home: str, away: str) -> list:
    """Prompt fact lines: both raw values, the called winner, and whether the
    gap cleared its threshold. Every number a write-up may cite, named."""
    lines = []
    for stem, label, th, hi, unit, plain in FACTORS:
        hv = fnum(ctx.get(f'home_{stem}'))
        av = fnum(ctx.get(f'away_{stem}'))
        if hv is None or av is None:
            continue
        s = pick_side(av, hv, th, hi)
        gap = abs(hv - av)
        who = home if s == 'H' else (away if s == 'A' else None)
        d = 1 if unit == '%' else 1
        txt = (f'{plain} ({"lower is better" if not hi else "higher is better"})'
               f' - {home}: {hv:.{d}f}{unit}, {away}: {av:.{d}f}{unit}')
        if who and stem not in NOT_A_SIDE_CLAIM:
            txt += f' -> {who} {label}, by {gap:.1f}'
        elif who:
            txt += f' -> {who} {label} ({gap:.1f})'
        else:
            txt += (f' -> gap of {gap:.1f} does NOT clear the {th:g} threshold:'
                    f' this is a direction, not a margin. Do not argue from it.')
        lines.append(txt)
    return lines


#: Rank columns: LOWER is better, and a rank is a resume fact, not a side
#: claim -- a 318th-rated schedule explains a gaudy record, it does not
#: predict a cover. Reported so a write-up can carry the honest caveat.
#: (column stem, prose label, what rank 1 means, what a HIGH number means)
#: 2026-12-14: these first said only "LOWER is better", and the generator
#: promptly inverted it -- it wrote that Northwestern St. "faced softer
#: competition" when Northwestern St. is rank 239 and Tennessee Martin is
#: 318, i.e. the SOFTER schedule belongs to the pick side. "Better" is
#: meaningless on a schedule rank (a tough schedule is not good for a team,
#: it just explains its record), so each rank now spells out both ends and
#: the comparison is computed here rather than left to the prose.
RANKS = (
    ('sos_rank', 'strength-of-schedule rank',
     'rank 1 = TOUGHEST schedule played',
     'a HIGHER number means a SOFTER schedule'),
    ('sor_rank', 'strength-of-record rank',
     'rank 1 = BEST record relative to schedule',
     'a HIGHER number means a WEAKER resume'),
)


def rank_lines(ctx: dict, home: str, away: str) -> list:
    """Prompt fact lines for the rank columns, direction spelled out at both
    ends and the comparison already resolved to a named team."""
    out = []
    for stem, plain, low, high in RANKS:
        hv, av = ctx.get(f'home_{stem}'), ctx.get(f'away_{stem}')
        try:
            hv = int(hv) if hv is not None else None
            av = int(av) if av is not None else None
        except (TypeError, ValueError):
            continue
        if hv is None or av is None:
            continue
        # Resolved here so no subtraction is left for the prose to invert.
        if stem == 'sos_rank':
            softer = home if hv > av else (away if av > hv else None)
            tail = (f' -> {softer} has played the SOFTER schedule of the two'
                    if softer else ' -> the two are level here')
        else:
            weaker = home if hv > av else (away if av > hv else None)
            tail = (f' -> {weaker} has the WEAKER resume of the two'
                    if weaker else ' -> the two are level here')
        out.append(
            f'{plain} ({low}; {high}; a rank is CONTEXT, not a side claim)'
            f' - {home}: {hv}, {away}: {av}.{tail}')
    return out


def signal_read(ctx: dict, home: str, away: str, fav_name: str) -> str:
    """The doc's two-factor signal box, as one prompt line.

    Mirrors build_game_snapshot_page.game_card: agreement is called on
    DIRECTION at any gap, but a gap under threshold is flagged as one
    factor rather than two, because betting a 0.3 gap as though it were a
    7.2 assumes a magnitude gradient we checked for and did not find.
    """
    ft = pick_side(ctx.get('away_ftr_o'), ctx.get('home_ftr_o'), 0.001)
    orb = pick_side(ctx.get('away_or_o'), ctx.get('home_or_o'), 0.001)
    hf, af = fnum(ctx.get('home_ftr_o')), fnum(ctx.get('away_ftr_o'))
    ho, ao = fnum(ctx.get('home_or_o')), fnum(ctx.get('away_or_o'))
    ft_gap = None if None in (hf, af) else abs(hf - af)
    or_gap = None if None in (ho, ao) else abs(ho - ao)
    if not (ft and orb):
        return ('The two factors this page tracks do not agree on these two, '
                'so there is no signal read. Do not claim one.')
    if ft != orb:
        return ('Free-throw rate and offensive rebounding point at OPPOSITE '
                'sides here. Do not claim the factors agree.')
    who = home if ft == 'H' else away
    thin = [n for n, g, t in (('free-throw rate', ft_gap, T_FTR),
                              ('rebounding', or_gap, T_ORB))
            if g is not None and g < t]
    s = (f'Both factors the nightly doc tracks point at {who}'
         f'{" (the underdog)" if who != fav_name else " (the favourite)"}'
         f' - free-throw gap {ft_gap:.1f}, rebounding gap {or_gap:.1f}.')
    if thin:
        s += (' READ THIS AS ONE FACTOR, NOT TWO: '
              + ' and '.join(thin) + ' agrees by a gap under its threshold.')
    s += (' These two are tracked because they are the least priced into the '
          'closing line, NOT because they have a proven hit rate - they do '
          'not have one yet. Do not state a hit rate for them.')
    return s


def self_test() -> int:
    bad = []
    # tonight's real row, 2026-12-14 Northwestern St. @ Tennessee Martin
    ctx = {'home_efg_o': 53.2609, 'away_efg_o': 46.1358,
           'home_efg_d': 46.6912, 'away_efg_d': 50.54,
           'home_ftr_o': 48.6166, 'away_ftr_o': 45.4333,
           'home_to_o': 21.0913, 'away_to_o': 17.9281,
           'home_or_o': 37.5405, 'away_or_o': 26.9231,
           'home_adj_oe': 105.795, 'away_adj_oe': 99.7916,
           'home_adj_de': 106.178, 'away_adj_de': 109.452,
           'home_tempo': 66.0118, 'away_tempo': 64.0536,
           'home_sos': -2.204, 'away_sos': -1.107,
           # 2026-12-15: the two SOR values of that same real row. Without
           # them factor_lines emitted 9 of 10 and the count assertion below
           # failed the moment `sor` joined FACTORS.
           'home_sor': 2.295, 'away_sor': -4.198}
    H, A = 'Tennessee Martin', 'Northwestern St.'
    c = claims(ctx)
    # shooting: 53.3 vs 46.1, gap 7.1 > 2.0 -> home
    if 'is the better shooting team' not in c['H']:
        bad.append('home should be called the better shooting team')
    # efg_d LOWER is better: home 46.7 vs away 50.5 -> home defends better
    if 'defends the shot better' not in c['H']:
        bad.append('home should be called the better shot defence')
    # to_o LOWER is better: home 21.1 vs away 17.9 -> AWAY cares for ball
    if 'takes better care of the ball' not in c['A']:
        bad.append('away should win the turnover claim (lower is better)')
    # rebounding 37.5 vs 26.9 -> home
    if 'rebounds its own misses better' not in c['H']:
        bad.append('home should win the rebounding claim')
    # SOS must never be a side claim
    if any('schedule' in x for x in c['H'] + c['A']):
        bad.append('SOS leaked into the side claims')
    # tempo too
    if any('faster' in x for x in c['H'] + c['A']):
        bad.append('tempo leaked into the side claims')
    # and SOR -- the most tempting rating on the page to argue from
    if any('resume' in x for x in c['H'] + c['A']):
        bad.append('SOR leaked into the side claims')
    rl = rank_lines(dict(ctx, home_sos_rank=318, away_sos_rank=239,
                         home_sor_rank=110, away_sor_rank=294), H, A)
    if len(rl) != 2:
        bad.append(f'expected 2 rank lines, got {len(rl)}')
    if not any('318' in x and 'SOFTER' in x for x in rl):
        bad.append('sos rank must spell out what a high number means')
    # home 318 vs away 239 -> the HOME side played the softer schedule. This
    # is the exact inversion the generator made on 2026-12-14.
    _sos = [x for x in rl if 'schedule' in x][0]
    if f'{H} has played the SOFTER schedule' not in _sos:
        bad.append(f'sos comparison must name {H} as the softer schedule, '
                   f'got: {_sos}')
    if f'{A} has played the SOFTER schedule' in _sos:
        bad.append('sos comparison is INVERTED')
    _sor = [x for x in rl if 'resume' in x][0]
    if f'{A} has the WEAKER resume' not in _sor:
        bad.append(f'sor comparison must name {A} (294) as weaker, got: {_sor}')
    if rank_lines({}, H, A) != []:
        bad.append('an empty ctx should yield no rank lines')
    lines = factor_lines(ctx, H, A)
    if len(lines) != len(FACTORS):
        bad.append(f'expected {len(FACTORS)} fact lines, got {len(lines)}')
    if not any('strength of schedule' in x for x in lines):
        bad.append('SOS must still be REPORTED even though it is not a claim')
    if not any('strength of record' in x for x in lines):
        bad.append('SOR must still be REPORTED even though it is not a claim')
    # reported WITHOUT the 'by N' side-claim phrasing NOT_A_SIDE_CLAIM strips
    _sorl = [x for x in lines if 'strength of record' in x][0]
    if 'has the better resume (' not in _sorl:
        bad.append(f'SOR must read as context, not a margin: {_sorl}')
    # ftr gap is 3.18 (clears 3.0), orb gap 10.6 -> both point home, no thin flag
    sr = signal_read(ctx, H, A, H)
    if 'Both factors' not in sr or H not in sr:
        bad.append('signal read should call both factors for the home side')
    if 'ONE FACTOR, NOT TWO' in sr:
        bad.append('ftr gap 3.2 clears 3.0 -- should not be flagged thin')
    if 'proven hit rate' not in sr:
        bad.append('signal read must carry the no-proven-rate caveat')
    # a sub-threshold gap MUST be refused as a margin
    thin_ctx = dict(ctx, home_ftr_o=45.7, away_ftr_o=45.4)
    if 'ONE FACTOR, NOT TWO' not in signal_read(thin_ctx, H, A, H):
        bad.append('a 0.3 ftr gap must be flagged as one factor, not two')
    # missing columns must drop silently, never raise
    if factor_lines({}, H, A) != []:
        bad.append('an empty ctx should yield no fact lines')
    if claims({}) != {'H': [], 'A': []}:
        bad.append('an empty ctx should yield no claims')
    for e in bad:
        print(f'FAIL: {e}')
    print('ncaab_factors self-test:', 'FAIL' if bad else 'PASS',
          f'({len(bad)} problem(s))')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(self_test())
