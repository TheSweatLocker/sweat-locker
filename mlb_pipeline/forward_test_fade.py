#!/usr/bin/env python3
"""PRE-REGISTERED forward test of the football public fade.

== WHY (2026-12-07) ========================================================
Andy: "set up the forward test on the football fade."

The public fade is the only candidate edge in this product that has ever
survived a split-half and a monotonicity check. Every other "edge" here has
died on re-measurement, and the two most recent deaths are instructive:

  * The money-flow +7.55% was a POST-KICKOFF leak. Pooled over 2,296 games
    money flow is a coin flip (feedback_the_collapse_is_not_the_table).
  * MLB runs_under +17.21% and total_bases_under +16.26%, both halves
    positive and clearing 2SE, live ENTIRELY in the L5 leak era
    (feedback_a_backtest_of_rows_that_never_shipped).

So this file does not re-measure history. It FREEZES a rule, a population, a
target and a success criterion BEFORE the evidence exists, and then reads
only receipts dated after registration. A hypothesis written down in advance
is the one thing none of those dead edges had.

== WHY IT NEEDS NO NEW TABLE ===============================================
public_receipts is already an immutable priced ledger -- `pick_line` is
set-once and a PATCH to it returns 200 and silently keeps the old value
(feedback_a_published_receipts_line_is_immutable). The Fade already writes
to it at entry prices, 223 rows since 2026-10-19. So the evidence store
exists and cannot be rewritten; what was missing is a spec that cannot be
rewritten either. That is SPEC below, hashed, in git.

== THE DRIFT GUARD, WHICH IS THE POINT =====================================
A forward test measures whatever the generator happens to do. If someone
moves FADE_MIN_PUBLIC from 65 to 55, the series silently becomes a test of a
different rule and the n keeps climbing as though nothing happened. So
--register ASSERTS generate_the_fade's live constants still equal the
registered ones, and --report refuses to print a record if they do not.

== THE PRIOR, STATED SO IT CANNOT BE REVISED LATER =========================
Measured on SHIPPED fade receipts at stored odds, 2026-10-19..12-06, before
this test opens:

    NCAAF rl    n$=73  60.3%  +15.14%  2SE 22.04  halves +26.9 / +3.7
    NBA  (all)  n$=103 50.5%   -3.47%  2SE 18.93  halves  +1.5 / -8.3
    NHL  (all)  n$=33  53.3%   +4.42%  2SE 33.18  halves  -6.9 / +15.1
    NFL  (all)  n$=8   12.5%  -76.14%            n<30

The football spread fade reproduces the claimed +12.4% in DIRECTION and
MAGNITUDE on what actually shipped, with both halves positive -- and does
not clear 2SE at n=73. That is the whole reason to run this forward rather
than argue about it.
"""
from __future__ import annotations
import argparse
import collections
import hashlib
import json
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
_env = HERE / '.env'
if _env.exists():
    for _l in _env.read_text().split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

sys.path.insert(0, str(HERE))
from audit_cross_sport_performance import outcome, payout      # noqa: E402

# ══════════════════════════════════════════════════════════════════════════
# THE SPEC. Frozen 2026-12-07. Editing any value here invalidates the test
# and changes SPEC_HASH, which --report prints on every run.
# ══════════════════════════════════════════════════════════════════════════
SPEC = {
    'registered_at': '2026-12-07',

    # Evidence starts the day AFTER registration, so today's already-built
    # slate cannot be swept in. Strictly forward.
    'window_start': '2026-12-08',

    'rule': (
        'Fade the publicly-backed side of a football SPREAD. A side '
        'qualifies when OddsCrowd/consensus public bets_pct on it is >= 65, '
        'the splits capture is <= 6h old, and the game has NOT started. The '
        'play is the OPPOSITE side at the stored price. Moneylines are '
        'excluded by design; totals are excluded for NCAAF (measured '
        '50.6%, -3.4%, n=170) and for every other sport in '
        'generate_the_fade.FADE_BANNED.'
    ),

    # The live generator constants this test is a test OF. --register
    # asserts these still match generate_the_fade.
    'generator': {
        'FADE_MIN_PUBLIC': 65.0,
        'FADE_MAX_LAG_H': 6.0,
        'FADE_MIN_LEAD_MIN': 0.0,
        'FADE_MARKETS': ['rl', 'spread', 'total'],
    },

    # One cell per (sport, market). NEVER pooled: one weight cannot carry
    # two markets, and pooling NCAAB game_read across markets once published
    # +9.49% while every market inside it was negative
    # (feedback_one_weight_cannot_carry_two_markets).
    'hypothesis_cells': [
        ['NCAAF', 'rl'], ['NCAAF', 'spread'],
        ['NFL', 'rl'], ['NFL', 'spread'],
    ],

    # Pre-declared CONTROLS. The same rule where we claim no edge. If the
    # fade prints positive here too it is a market-wide effect or a grading
    # artifact, not a football spread edge -- and that reading is only
    # available if the controls are named in advance.
    'control_cells': [
        ['NBA', 'rl'], ['NBA', 'spread'], ['NHL', 'spread'],
    ],

    'grading': (
        'At the pick_odds stored on the receipt, which is the price we got. '
        'A push returns the stake: 0 to ROI, inside the ROI denominator, '
        'outside the hit denominator. Unpriced legs are COUNTED and '
        'EXCLUDED, never defaulted to -110 -- a flat price assumption has '
        'inverted a record in this repo before. Receipts with result VOID, '
        'NO_ACTION or UNGRADEABLE are not evidence either way.'
    ),

    # == THE POWER CALCULATION, BECAUSE 150 COULD NEVER PASS ===========
    # A -110 spread leg returns +0.909 or -1.000. At a 60% hit rate that
    # is ROI +14.54% with sd 0.935, so 2SE = 200*0.935/sqrt(n) and the ROI
    # only exceeds it at n > 165. The generator's TRACKING_MIN_N of 150 is
    # its honesty LABEL, not a decision threshold: a test declaring a
    # verdict at n=150 would return 'positive but inside 2SE' even for a
    # genuinely good 60% fade -- a test designed to fail. 200 makes a PASS
    # attainable at the prior effect size with margin rather than by a
    # hair. Caught by this file's own self-test, not by reasoning about it.
    'verdict_min_n': 200,
    'checkpoints': [50, 100, 150, 200],
    'power_note': (
        'n=200 is the first point a PASS is attainable at the prior effect '
        'size (+15.14%). At 60%/-110 the ROI clears 2SE only from n>165; '
        'below that the only honest outputs are NO VERDICT or FAIL.'
    ),

    'success_criterion': (
        'PER CELL, on the forward window ALONE: ROI > 0 and |ROI| > 2SE of '
        'the per-bet returns, at n_priced >= 200 (see power_note). Anything '
        'else is NO VERDICT. A positive ROI inside 2SE is not a pass, and a '
        'good run at n=60 is not a pass.'
    ),

    'stopping_rule': (
        'There is no early stop on a good run. Reporting at the checkpoints '
        'is for progress only and carries no verdict. The test does not end '
        'because the number looks good; it ends at n >= 200 per cell, or it '
        'reports that the season ended first.'
    ),

    'what_would_falsify_it': (
        'ROI <= 0 at n >= 200 on the football spread cells, or the controls '
        'printing the same effect size as the hypothesis cells.'
    ),
}

SPEC_HASH = hashlib.sha256(
    json.dumps(SPEC, sort_keys=True, separators=(',', ':')).encode()
).hexdigest()[:16]

# ========================================================================
# AMENDMENTS. Append-only, and deliberately NOT part of SPEC.
#
# == WHY A SEPARATE RECORD AND NOT AN EDIT ==============================
# SPEC is frozen and its hash is pinned to a literal by this file's own
# self-test. The hash exists to stop the RULE and the CRITERION being tuned
# after the evidence arrives -- which is how every dead edge in this repo
# died. But SPEC itself enumerated three scheduling options for the case
# where the season cannot supply n=200, and choosing among options the spec
# printed in advance is not tuning: it is the spec working.
#
# So a decision is recorded here, with its date and what it selects, and
# `effective()` refuses to let an amendment touch anything SPEC already
# says. An amendment can set a SCHEDULE and a LABEL. It cannot move the
# rule, the cells, the grading, the window start or verdict_min_n -- try it
# and effective() raises, and a self-test proves it raises.
# ========================================================================

#: The only keys an amendment may introduce. Everything else, and anything
#: already present in SPEC, is refused.
AMENDMENT_ALLOWED = ('horizon', 'read_on', 'hard_stop', 'surface_label',
                     'season_split', 'rationale', 'selected_options')

AMENDMENTS = [
    {
        'decided_at': '2026-12-07',
        'decided_by': 'Andy',
        # The options as SPEC's projection printed them, verbatim:
        #   (a) run it across two seasons and read it in Sept 2027
        #   (b) read the checkpoints as PROGRESS only and keep the surface
        #       labelled tracking
        #   (c) widen the hypothesis to a sport with volume
        'selects': ['a', 'b'],
        'sets': {
            'horizon': 'two_football_seasons',

            # == THE SEPT 2027 DATE I QUOTED WAS WRONG ==================
            # I told Andy "read it in Sept 2027". Two football seasons does
            # not put 200 legs on the board by September: at the MEASURED
            # 11.5 graded legs/week, season 1 (2026-12-08..2027-02-14, ~10
            # football weeks) supplies ~111, and the remaining ~89 need
            # ~8 more football weeks. The 2027 CFB season opens late Aug,
            # so n=200 lands late Oct 2027 at the earliest. Reading in
            # September would be reading at ~n=130 -- below the power
            # threshold this spec exists to respect.
            'read_on': '2027-11-01',

            # If n=200 has still not arrived by the end of season 2, the
            # test reports INCOMPLETE and stops. It does not extend a third
            # time: an open-ended test is one that can never be wrong.
            'hard_stop': '2028-02-13',

            # Option (b). `established` is no longer a function of a receipt
            # COUNT -- it is a function of this test passing. See
            # generate_the_fade.FADE_FORWARD_TEST.
            'surface_label': 'tracking_until_pass',

            # Two seasons hands the test a split-half for free. Declaring it
            # NOW matters: a consistency reading invented in Oct 2027, after
            # the pooled number is visible, is a second degree of freedom.
            # It is a READING ONLY and carries no verdict -- the criterion
            # stays exactly as registered, per cell, on the pooled forward
            # window.
            'season_split': {'season_1': ['2026-12-08', '2027-07-31'],
                             'season_2': ['2027-08-01', '2028-02-13'],
                             'verdict_power': 'none - reported for '
                                              'consistency, never a gate'},
            'rationale': (
                'Andy, 2026-12-07, choosing (a) and (b) together after the '
                'projection showed the season reaching ~111 of 200. The '
                'alternative to a slow test is not a fast test, it is a '
                'claim with no test behind it.'
            ),
            'selected_options': 'a+b',
        },
    },
]


def effective() -> dict:
    """SPEC plus every amendment, with the protection enforced.

    Raises if an amendment sets a key SPEC already defines, or a key outside
    AMENDMENT_ALLOWED. Callers read THIS, never a hand-merged dict.
    """
    out = dict(SPEC)
    for i, a in enumerate(AMENDMENTS):
        sets = a.get('sets') or {}
        bad_known = sorted(k for k in sets if k in SPEC)
        if bad_known:
            raise ValueError(
                f'amendment {i} ({a.get("decided_at")}) tries to overwrite '
                f'registered spec key(s) {bad_known} -- an amendment may '
                f'choose a schedule, never restate the test')
        bad_new = sorted(k for k in sets if k not in AMENDMENT_ALLOWED)
        if bad_new:
            raise ValueError(
                f'amendment {i} sets key(s) {bad_new} outside '
                f'AMENDMENT_ALLOWED {list(AMENDMENT_ALLOWED)}')
        out.update(sets)
    return out


#: The schedule in force. SPEC_HASH identifies the TEST; TEST_HASH
#: identifies the test plus the schedule decisions, so a report can never be
#: mistaken for one run under a different plan.
TEST_HASH = hashlib.sha256(
    (SPEC_HASH + json.dumps(AMENDMENTS, sort_keys=True,
                            separators=(',', ':'))).encode()
).hexdigest()[:16]

#: The prior, frozen with the spec. Shipped fade receipts 10-19..12-06.
PRIOR = {
    ('NCAAF', 'rl'): (73, 60.3, +15.14, 22.04),
    ('NFL', 'all'): (8, 12.5, -76.14, 47.73),
    ('NBA', 'all'): (103, 50.5, -3.47, 18.93),
    ('NHL', 'all'): (33, 53.3, +4.42, 33.18),
}


class Cell:
    __slots__ = ('rets', 'w', 'l', 'p', 'unpriced', 'dates')

    def __init__(self):
        self.rets: list[float] = []
        self.w = self.l = self.p = 0
        self.unpriced = 0
        self.dates: list[str] = []

    def add(self, res, odds, date):
        pay = payout(odds)
        if pay is None:
            self.unpriced += 1
            return
        if res == 'W':
            self.w += 1
            self.rets.append(pay)
        elif res == 'L':
            self.l += 1
            self.rets.append(-1.0)
        else:
            self.p += 1
            self.rets.append(0.0)
        self.dates.append(date)

    @property
    def n(self):
        return len(self.rets)

    @property
    def roi(self):
        return 100.0 * sum(self.rets) / self.n if self.n else None

    @property
    def hit(self):
        d = self.w + self.l
        return 100.0 * self.w / d if d else None

    @property
    def se2(self):
        if self.n < 2:
            return None
        m = sum(self.rets) / self.n
        var = sum((x - m) ** 2 for x in self.rets) / (self.n - 1)
        return 200.0 * ((var / self.n) ** 0.5)

    def window(self, lo: str, hi: str) -> tuple:
        """(n, roi) for priced legs with lo <= date <= hi.

        rets[i] pairs with dates[i] by construction: add() appends to
        both, and only after the unpriced early return.
        """
        sub = [r for r, d in zip(self.rets, self.dates) if lo <= d <= hi]
        if not sub:
            return (0, None)
        return (len(sub), 100.0 * sum(sub) / len(sub))
    def verdict(self):
        """The PRE-REGISTERED criterion. No other reading is permitted."""
        if self.n < SPEC['verdict_min_n']:
            return f'NO VERDICT (n={self.n} of {SPEC["verdict_min_n"]})'
        roi, s = self.roi, self.se2
        if roi is None or s is None:
            return 'NO VERDICT'
        if roi > 0 and abs(roi) > s:
            return 'PASS'
        if roi <= 0:
            return 'FAIL (ROI <= 0)'
        return 'FAIL (positive but inside 2SE)'


def check_drift() -> list[str]:
    """Live generator constants vs the registered ones. [] = no drift."""
    out = []
    try:
        import generate_the_fade as g
    except Exception as e:                                 # noqa: BLE001
        return [f'cannot import generate_the_fade: {e!r}']
    for k, want in SPEC['generator'].items():
        got = getattr(g, k, None)
        if isinstance(want, list):
            got = list(got) if got is not None else None
        if got != want:
            out.append(f'{k}: registered {want!r} but live value is {got!r}')
    return out


def fetch() -> list[dict]:
    rows, last = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/public_receipts', headers=H,
                         params=[('select', 'id,sport,market,surface,game_date,'
                                            'pick_odds,result,pick_label'),
                                 ('surface', 'eq.fade'),
                                 ('id', f'gt.{last}'),
                                 ('order', 'id.asc'), ('limit', '1000')],
                         timeout=120).json()
        if not isinstance(r, list):
            raise SystemExit(f'read failed: {str(r)[:200]}')
        if not r:
            break
        rows += r
        last = r[-1]['id']
        if len(r) < 1000:
            break
    return rows


def register() -> int:
    print('=' * 74)
    print(f'PRE-REGISTERED FORWARD TEST — football public fade')
    print(f'spec hash {SPEC_HASH} · registered {SPEC["registered_at"]}')
    print(f'test hash {TEST_HASH} (spec + schedule amendments)')
    print('=' * 74)
    print_schedule()
    for k in ('rule', 'grading', 'success_criterion', 'stopping_rule',
              'what_would_falsify_it'):
        print(f'\n{k.upper().replace("_", " ")}:\n  ' +
              '\n  '.join(_wrap(SPEC[k])))
    print(f'\nWINDOW: game_date >= {SPEC["window_start"]} (strictly forward)')
    print(f'VERDICT ONLY AT n >= {SPEC["verdict_min_n"]} per cell; '
          f'checkpoints {SPEC["checkpoints"]}')
    print('\nHYPOTHESIS CELLS: ' +
          ', '.join(f'{s}/{m}' for s, m in SPEC['hypothesis_cells']))
    print('CONTROL CELLS:    ' +
          ', '.join(f'{s}/{m}' for s, m in SPEC['control_cells']))
    print('\nPRIOR (shipped receipts 10-19..12-06, frozen with this spec):')
    for (sp, mk), (n, hit, roi, se) in PRIOR.items():
        print(f'  {sp:6} {mk:8} n$={n:<4} hit={hit:5.1f}%  '
              f'roi={roi:+7.2f}%  2SE={se:5.2f}')
    print('')
    print('POWER: ' + chr(10).join(_wrap(SPEC['power_note'])))
    projection()
    drift = check_drift()
    print('\nDRIFT GUARD: ' + ('no drift — live generator matches the spec'
                               if not drift else 'DRIFT DETECTED'))
    for d in drift:
        print(f'  !! {d}')
    return 1 if drift else 0


#: The weeks of the horizon in which FOOTBALL actually plays. A forward test
#: on football cannot accrue through the offseason, so counting calendar
#: weeks would promise a verdict in July that nothing can deliver. Season 2
#: opens with CFB week 1 (late Aug 2027) and closes at the Super Bowl.
FOOTBALL_WINDOWS = (('2026-12-08', '2027-02-14'),
                    ('2027-08-26', '2028-02-13'))


def football_weeks(d0: str, d1: str) -> float:
    """Football weeks between two ISO dates, offseason excluded."""
    import datetime as _dt
    a = _dt.date.fromisoformat(d0)
    b = _dt.date.fromisoformat(d1)
    if b <= a:
        return 0.0
    days = 0
    for s0, s1 in FOOTBALL_WINDOWS:
        w0 = max(a, _dt.date.fromisoformat(s0))
        w1 = min(b, _dt.date.fromisoformat(s1))
        if w1 > w0:
            days += (w1 - w0).days
    return days / 7.0


def projection() -> None:
    """How long n=200 takes at the OBSERVED rate, against the DECIDED horizon.

    Stated up front because a forward test nobody can finish is worse than
    no test: it looks like progress for months and then quietly expires.
    The rate is MEASURED from shipped fade receipts, never assumed, and the
    horizon is the one the amendment selected -- not the calendar.
    """
    try:
        rows = fetch()
    except SystemExit:
        print('PROJECTION: could not read receipts')
        return
    eff = effective()
    hyp = {tuple(c) for c in SPEC['hypothesis_cells']}
    hist = [x for x in rows
            if (str(x.get('sport') or '').upper(),
                str(x.get('market') or '').lower()) in hyp
            and outcome(x.get('result')) is not None]
    if not hist:
        print('PROJECTION: no historical legs in the hypothesis cells')
        return
    ds = sorted(str(x.get('game_date')) for x in hist)
    import datetime as _dt
    d0 = _dt.date.fromisoformat(ds[0]); d1 = _dt.date.fromisoformat(ds[-1])
    weeks = max(1.0, (d1 - d0).days / 7.0)
    rate = len(hist) / weeks
    need = SPEC['verdict_min_n']
    w_start, read_on, hard = eff['window_start'], eff['read_on'], eff['hard_stop']

    print('')
    print('PROJECTION (football spread cells, measured not assumed):')
    print('  observed rate      %.1f graded legs/week (%d legs over %.1f '
          'weeks, %s..%s)' % (rate, len(hist), weeks, ds[0], ds[-1]))
    print('  horizon            %s (amendment %s, options %s)'
          % (eff['horizon'], AMENDMENTS[-1]['decided_at'],
             eff['selected_options']))
    for label, cut in (('season 1 ends 2027-02-14', '2027-02-14'),
                       (f'read_on {read_on}', read_on),
                       (f'hard stop {hard}', hard)):
        fw = football_weeks(w_start, cut)
        print('  %-26s %5.1f football weeks -> about %3d of %d legs'
              % (label, fw, int(rate * fw), need))

    by_read = int(rate * football_weeks(w_start, read_on))
    by_stop = int(rate * football_weeks(w_start, hard))
    if by_stop < need:
        print('  ** TWO SEASONS STILL CANNOT FINISH IT ** ~%d of %d by the '
              'hard stop. The only remaining lever is option (c), a '
              'DIFFERENT hypothesis with its own spec and hash -- not an '
              'edit to this one.' % (by_stop, need))
    elif by_read < need:
        wks_more = (need - by_read) / rate if rate else 0
        print('  NOTE: n=%d is reached AFTER read_on (%d by then, ~%.0f more '
              'football weeks). read_on is the first LOOK; the verdict '
              'still waits for n=%d or reports INCOMPLETE at the hard stop.'
              % (need, by_read, wks_more, need))
    else:
        print('  the horizon does allow %d legs by read_on %s'
              % (need, read_on))
    print('  season 1 alone would have reached ~%d of %d -- which is why '
          'this runs to %s and not to the Super Bowl.'
          % (int(rate * football_weeks(w_start, '2027-02-14')), need, hard))


def print_schedule() -> None:
    """The schedule in force, and which pre-declared options chose it."""
    eff = effective()
    for a in AMENDMENTS:
        print()
        print(f'AMENDMENT {a["decided_at"]} ({a["decided_by"]}) selects '
              f'option(s) {"+".join(a["selects"])} of the three that '
              f'SPEC printed in advance')
        for _ln in _wrap(a['sets']['rationale']):
            print(f'  {_ln}')
    print()
    print(f'HORIZON   {eff["horizon"]}')
    print(f'  window opens  {eff["window_start"]}')
    print(f'  season 1 ends 2027-02-14  (~111 of '
          f'{SPEC["verdict_min_n"]} legs -- NOT a read)')
    print(f'  FIRST READ    {eff["read_on"]}')
    print(f'  HARD STOP     {eff["hard_stop"]} -- if n < '
          f'{SPEC["verdict_min_n"]} by then the test reports INCOMPLETE '
          f'and ends. No third extension.')
    print(f'  SURFACE LABEL {eff["surface_label"]} -- the fade tab reads '
          f'`tracking` until this test PASSES, not until a receipt count '
          f'clears a floor (option b).')
    _sp = eff['season_split']
    print(f'  SEASON SPLIT  s1 {_sp["season_1"][0]}..{_sp["season_1"][1]} '
          f'· s2 {_sp["season_2"][0]}..{_sp["season_2"][1]} -- '
          f'{_sp["verdict_power"]}')
    print('  CHECKPOINTS   ' + str(SPEC['checkpoints']) +
          ' -- progress only, no verdict at any of them (option b)')

def _wrap(text, width=68):
    words, line, out = str(text).split(), '', []
    for w in words:
        if len(line) + len(w) + 1 > width:
            out.append(line)
            line = w
        else:
            line = f'{line} {w}'.strip()
    if line:
        out.append(line)
    return out


def report() -> int:
    drift = check_drift()
    if drift:
        print('REFUSING TO REPORT — the live rule no longer matches the '
              'registered one, so the series is not a test of this spec:')
        for d in drift:
            print(f'  !! {d}')
        print('\nEither revert the generator, or open a NEW spec (new hash) '
              'and start the window again. Do not silently keep counting.')
        return 1

    rows = fetch()
    start = SPEC['window_start']
    fwd = [x for x in rows if str(x.get('game_date') or '') >= start]
    eff = effective()
    print(f'spec {SPEC_HASH} · test {TEST_HASH} · window >= {start} · '
          f'fade receipts total {len(rows)}, in window {len(fwd)}')
    print(f'horizon {eff["horizon"]} · first read {eff["read_on"]} · hard '
          f'stop {eff["hard_stop"]} · surface label {eff["surface_label"]}')
    import datetime as _dt
    _today = _dt.date.today().isoformat()
    if _today < eff['read_on']:
        print(f'STATUS: RUNNING — {_today} is before the first read '
              f'{eff["read_on"]}. Every number below is PROGRESS, not a '
              f'result (option b).')
    elif _today < eff['hard_stop']:
        print(f'STATUS: READABLE — past {eff["read_on"]}. A cell at '
              f'n >= {SPEC["verdict_min_n"]} may be read; the rest still '
              f'may not.')
    else:
        print(f'STATUS: PAST HARD STOP {eff["hard_stop"]} — any cell still '
              f'under n={SPEC["verdict_min_n"]} is INCOMPLETE, not pending.')

    cells: dict = collections.defaultdict(Cell)
    ungraded = 0
    for x in fwd:
        o = outcome(x.get('result'))
        if o is None:
            ungraded += 1
            continue
        key = (str(x.get('sport') or '?').upper(),
               str(x.get('market') or '?').lower())
        cells[key].add(o, x.get('pick_odds'), str(x.get('game_date') or ''))
    print(f'ungraded in window (not evidence either way): {ungraded}\n')

    def block(title, keys):
        print(f'== {title} ==')
        any_row = False
        for sp, mk in keys:
            c = cells.get((sp, mk))
            if not c or c.n == 0:
                print(f'  {sp:6} {mk:8} no priced legs yet'
                      + (f' (unpriced {c.unpriced})' if c else ''))
                continue
            any_row = True
            se = f'{c.se2:6.2f}' if c.se2 is not None else '   n/a'
            hit = f'{c.hit:5.1f}%' if c.hit is not None else '    ?'
            print(f'  {sp:6} {mk:8} n$={c.n:<4} {c.w}-{c.l}-{c.p:<3} '
                  f'hit={hit} roi={c.roi:+7.2f}% 2SE={se}  '
                  f'{c.verdict()}  unpriced={c.unpriced}')
        if not any_row:
            print('  (nothing graded in the window yet)')
        print()

    block('HYPOTHESIS — football spreads',
          [tuple(k) for k in SPEC['hypothesis_cells']])
    # Option (b): the checkpoints are PROGRESS. Printed as a fraction of
    # the verdict threshold so nobody can read a checkpoint as a result.
    print('== PROGRESS toward the verdict threshold (no verdict here) ==')
    _need = SPEC['verdict_min_n']
    for sp, mk in (tuple(k) for k in SPEC['hypothesis_cells']):
        c = cells.get((sp, mk))
        _n = c.n if c else 0
        _nxt = next((x for x in SPEC['checkpoints'] if x > _n), None)
        print(f'  {sp:6} {mk:8} n$={_n:<4} of {_need} '
              f'({100.0 * _n / _need:5.1f}%)  next checkpoint '
              f'{_nxt if _nxt else "none - at threshold"}')
    print()

    # Declared in the 2026-12-07 amendment, BEFORE the pooled number is
    # visible, and carrying no verdict power. A consistency reading
    # invented in Oct 2027 would be a second degree of freedom.
    _sp2 = eff['season_split']
    print('== SEASON SPLIT (declared in advance, '
          f'{_sp2["verdict_power"]}) ==')
    for sp, mk in (tuple(k) for k in SPEC['hypothesis_cells']):
        c = cells.get((sp, mk))
        if not c or c.n == 0:
            continue
        parts = []
        for _lbl in ('season_1', 'season_2'):
            _n, _roi = c.window(_sp2[_lbl][0], _sp2[_lbl][1])
            parts.append(f'{_lbl[-1]}: n$={_n:<4} '
                         + (f'roi={_roi:+7.2f}%' if _roi is not None
                            else 'roi=      -'))
        print(f'  {sp:6} {mk:8} ' + '  ·  '.join(parts))
    print()
    block('CONTROLS — same rule where no edge is claimed',
          [tuple(k) for k in SPEC['control_cells']])

    reg = {tuple(k) for k in SPEC['hypothesis_cells']} | \
          {tuple(k) for k in SPEC['control_cells']}
    extra = [k for k in cells if k not in reg]
    if extra:
        print('== UNREGISTERED cells the generator also shipped ==')
        print('   (reported for visibility; they are NOT part of the test, '
              'and must not be added to it after the fact)')
        for k in sorted(extra):
            c = cells[k]
            if c.n:
                print(f'  {k[0]:6} {k[1]:8} n$={c.n:<4} roi={c.roi:+7.2f}%')
        print()

    print('REMINDER: a positive ROI inside 2SE is NOT a pass, and no cell '
          f'may be read as a result before n={SPEC["verdict_min_n"]}.')
    return 0


def self_test() -> int:
    checks = []

    # the spec hash must actually change when the spec changes
    import copy
    s2 = copy.deepcopy(SPEC)
    s2['verdict_min_n'] = 999
    h2 = hashlib.sha256(json.dumps(s2, sort_keys=True,
                                   separators=(',', ':')).encode()).hexdigest()[:16]
    checks.append((h2 != SPEC_HASH, 'editing the spec changes SPEC_HASH'))

    # window is strictly after registration
    checks.append((SPEC['window_start'] > SPEC['registered_at'],
                   'the evidence window opens AFTER registration'))

    # verdict machinery. Every bound is read from SPEC so these cannot go
    # stale the next time the threshold moves -- which is exactly what
    # happened when verdict_min_n went 150 -> 200 and three checks here
    # kept asserting 150.
    _vn = SPEC['verdict_min_n']
    c = Cell()
    for i in range(_vn - 1):
        c.add('W', +100, '2026-12-09')
    checks.append(('NO VERDICT' in c.verdict(),
                   'n=%d straight wins is still NO VERDICT (n<%d)'
                   % (_vn - 1, _vn)))
    c.add('W', +100, '2026-12-09')
    checks.append((c.verdict() == 'PASS',
                   'at n=%d a huge positive ROI passes' % _vn))

    c2 = Cell()
    for i in range(_vn):
        c2.add('W' if i % 2 else 'L', -110, '2026-12-09')
    checks.append((c2.verdict().startswith('FAIL'),
                   'a coin flip at n=%d FAILS, it is not "no verdict"' % _vn))

    # a THIN positive at full n must be a FAIL, never a pass: 55% at -110
    # is +5.0% ROI against a 2SE near 14, i.e. inside the noise.
    c4 = Cell()
    _k = int(round(_vn * 0.55))
    for i in range(_vn):
        c4.add('W' if i < _k else 'L', -110, '2026-12-09')
    checks.append((c4.roi > 0 and c4.verdict() == 'FAIL (positive but inside 2SE)',
                   'a thin positive (55%%) at n=%d is a FAIL, never a pass '
                   '(roi %+.2f%% vs 2SE %.2f)' % (_vn, c4.roi, c4.se2)))

    # and a cell short of the threshold is NO VERDICT however it looks
    c3 = Cell()
    for i in range(_vn - 40):
        c3.add('W' if i % 10 < 6 else 'L', -110, '2026-12-09')
    checks.append(('NO VERDICT' in c3.verdict(),
                   'a 60%% run %d short of the threshold is NO VERDICT' % 40))

    # push and unpriced handling
    c5 = Cell()
    c5.add('P', -110, '2026-12-09')
    checks.append((c5.n == 1 and c5.rets == [0.0] and c5.hit is None,
                   'a push returns the stake and leaves the hit denominator'))
    c6 = Cell()
    c6.add('W', None, '2026-12-09')
    checks.append((c6.unpriced == 1 and c6.n == 0,
                   'an unpriced leg is counted and excluded, never -110'))

    # verdict_min_n must be big enough that the PRIOR effect size CAN pass.
    # A threshold that cannot pass is a test designed to fail, and the
    # first draft of this spec had one: at n=150 a true 60%/-110 fade
    # returns 'positive but inside 2SE'.
    cp = Cell()
    _n = SPEC['verdict_min_n']
    _k = int(round(_n * 0.60))
    for _i in range(_n):
        cp.add('W' if _i < _k else 'L', -110, '2026-12-09')
    checks.append((cp.verdict() == 'PASS',
                   'a true 60%%/-110 fade CAN pass at the declared n=%d '
                   '(roi %+.2f%% vs 2SE %.2f)' % (_n, cp.roi, cp.se2)))
    checks.append((PRIOR[('NCAAF', 'rl')][2] > 0,
                   'the registered prior effect size is positive'))

    # the criterion TEXT must agree with the criterion VALUE. The first
    # draft said 'n_priced >= 150' in prose while verdict_min_n was 200 --
    # in a pre-registration a stale number IS the defect, because the
    # prose is what gets quoted later.
    _vn_s = str(SPEC['verdict_min_n'])
    for _f in ('success_criterion', 'stopping_rule', 'what_would_falsify_it'):
        checks.append((_vn_s in SPEC[_f],
                       'SPEC[%r] quotes the real threshold %s' % (_f, _vn_s)))
        checks.append(('150' not in SPEC[_f],
                       'SPEC[%r] carries no stale 150' % _f))

    # hypothesis and controls must be disjoint, or the control is worthless
    hyp = {tuple(k) for k in SPEC['hypothesis_cells']}
    ctl = {tuple(k) for k in SPEC['control_cells']}
    checks.append((not (hyp & ctl), 'hypothesis and control cells are disjoint'))
    checks.append((bool(ctl), 'at least one control cell is registered'))

    # no banned cell may be registered as a hypothesis
    try:
        from generate_the_fade import FADE_BANNED
        bad = [k for k in hyp if k in FADE_BANNED]
        checks.append((not bad,
                       f'no registered cell is in FADE_BANNED ({bad})'))
    except Exception as e:                                 # noqa: BLE001
        checks.append((False, f'could not read FADE_BANNED: {e!r}'))

    # drift guard must actually detect drift
    try:
        import generate_the_fade as g
        old = g.FADE_MIN_PUBLIC
        g.FADE_MIN_PUBLIC = 55.0
        d = check_drift()
        g.FADE_MIN_PUBLIC = old
        checks.append((any('FADE_MIN_PUBLIC' in x for x in d),
                       'the drift guard catches a moved threshold'))
        checks.append((check_drift() == [],
                       'and reports clean once it is restored'))
    except Exception as e:                                 # noqa: BLE001
        checks.append((False, f'drift guard self-test failed: {e!r}'))

    # == THE AMENDMENT MECHANISM ====================================
    # The spec hash is pinned to a LITERAL here. If anyone edits SPEC,
    # this fails -- which is the whole point of registering it. An
    # amendment is the only legal way to change the PLAN, and it may not
    # touch the test.
    checks.append((SPEC_HASH == '8698ea7321d5cc6c',
                   f'SPEC is unedited since registration '
                   f'(hash {SPEC_HASH} == pinned 8698ea7321d5cc6c)'))
    checks.append((TEST_HASH != SPEC_HASH,
                   'TEST_HASH (spec + schedule) is distinct from SPEC_HASH'))

    import copy as _copy
    _save = AMENDMENTS[:]
    try:
        for _bad, _why in (
                ({'verdict_min_n': 10}, 'a registered key'),
                ({'rule': 'fade everything'}, 'the rule'),
                ({'window_start': '2026-01-01'}, 'the window start'),
                ({'hypothesis_cells': [['MLB', 'total']]}, 'the cells'),
                ({'something_new': 1}, 'an unlisted key')):
            AMENDMENTS.append({'decided_at': 'x', 'decided_by': 'x',
                               'selects': ['a'], 'sets': _copy.deepcopy(_bad)})
            try:
                effective()
                _ok = False
            except ValueError:
                _ok = True
            AMENDMENTS.pop()
            checks.append((_ok, f'an amendment cannot change {_why}'))
    finally:
        AMENDMENTS[:] = _save
    checks.append((effective()['read_on'] == '2027-11-01',
                   'the amendment still parses after the tamper tests'))

    _eff = effective()
    checks.append((all(x in ('a', 'b', 'c') for a in AMENDMENTS
                       for x in a['selects']),
                   'every amendment selects only options SPEC enumerated'))
    checks.append((_eff['window_start'] < _eff['read_on'] < _eff['hard_stop'],
                   'window_start < read_on < hard_stop'))

    # The Sept 2027 date I first quoted could not reach n=200. The read
    # date must leave enough FOOTBALL weeks for the threshold at the
    # measured rate (11.5/wk); 200/11.5 = 17.4 weeks.
    _fw = football_weeks(_eff['window_start'], _eff['read_on'])
    checks.append((_fw >= SPEC['verdict_min_n'] / 11.5,
                   f'read_on leaves {_fw:.1f} football weeks, enough for '
                   f'n={SPEC["verdict_min_n"]} at the measured 11.5/wk '
                   f'({SPEC["verdict_min_n"] / 11.5:.1f} needed)'))
    checks.append((football_weeks('2027-03-01', '2027-08-01') == 0.0,
                   'football_weeks counts no offseason weeks'))
    checks.append((football_weeks(_eff['window_start'], '2027-02-14')
                   < SPEC['verdict_min_n'] / 11.5,
                   'season 1 alone is NOT enough -- which is why the '
                   'horizon is two seasons'))

    _ss = _eff['season_split']
    checks.append((_ss['season_1'][0] == _eff['window_start']
                   and _ss['season_2'][1] == _eff['hard_stop']
                   and _ss['season_1'][1] < _ss['season_2'][0],
                   'the season split covers the window with no gap or '
                   'overlap'))
    checks.append(('none' in _ss['verdict_power'],
                   'the season split is declared to carry NO verdict'))

    # Cell.window() must respect its bounds, or the split would report
    # legs from the wrong season.
    _wc = Cell()
    _wc.add('W', -110, '2027-01-05')
    _wc.add('L', -110, '2027-10-05')
    _w1 = _wc.window('2026-12-08', '2027-07-31')
    checks.append((_w1[0] == 1 and abs(_w1[1] - 90.909) < 0.01,
                   'Cell.window keeps only legs inside the range, priced at their own odds'))
    checks.append((_wc.window('2027-08-01', '2028-02-13')[0] == 1
                   and _wc.window('2027-08-01', '2028-02-13')[1] == -100.0,
                   'Cell.window prices the other season separately'))
    checks.append((_wc.window('2030-01-01', '2030-02-01') == (0, None),
                   'Cell.window returns (0, None) outside the data'))

    # == THE REVERSE DRIFT GUARD ====================================
    # check_drift() catches the GENERATOR moving under the test. This
    # catches the opposite: the generator claiming a label under a spec
    # or schedule that is not this one. Without it, `established` could
    # outlive the test that justified it.
    try:
        import generate_the_fade as _g
        _ft = getattr(_g, 'FADE_FORWARD_TEST', None)
        checks.append((isinstance(_ft, dict),
                       'generate_the_fade declares FADE_FORWARD_TEST'))
        checks.append((_ft and _ft.get('spec_hash') == SPEC_HASH,
                       'the generator cites THIS spec hash'))
        checks.append((_ft and _ft.get('test_hash') == TEST_HASH,
                       'the generator cites THIS schedule hash'))
        checks.append((_ft and _ft.get('verdict_min_n')
                       == SPEC['verdict_min_n'],
                       'the generator cites the registered verdict n'))
        checks.append((_ft and _ft.get('first_read') == _eff['read_on']
                       and _ft.get('hard_stop') == _eff['hard_stop'],
                       'the generator cites the amended read dates'))
        checks.append((_ft and (_ft.get('status') != 'passed'
                                or _ft.get('passed_cells')),
                       'the generator cannot claim passed with no cell'))
    except Exception as e:                                 # noqa: BLE001
        checks.append((False, f'reverse drift guard failed: {e!r}'))
    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} self-test checks pass')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--register', action='store_true')
    ap.add_argument('--report', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.register:
        return register()
    return report()


if __name__ == '__main__':
    sys.exit(main())
