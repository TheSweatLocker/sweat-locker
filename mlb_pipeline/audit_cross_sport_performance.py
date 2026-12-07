#!/usr/bin/env python3
"""What are we actually good at, per sport and per market, at the price we got?

== WHY (2026-12-06) ======================================================
Andy: "we need to fix the ladder and assess pefromance across
nhl/ufc/nba/ncaab/nfl. Were not doing enough with what we have."

B304 established that the Steam Room ladder is not broken -- it is
TIER-STARVED. Of 49 candidates scanned on 12-06, 48 were refused for
being below LEAN, because every in-season engine caps its own output:
NCAAB ML by NCAAB_ML_TIER_CAP, NCAAB totals by NCAAB_TOTAL_TIER_CAP. 60
of the 67 rungs ever cut were MLB, which is out of season.

So the question is not "why is the ladder stuck" but "what, in the sports
that ARE in season, actually beats the price?" This answers that from the
record rather than from the tier labels, which is the point: a tier is our
opinion, a graded receipt at a stored price is an outcome.

== THE DISCIPLINES THIS ENFORCES =========================================
Each of these is a trap this repo has already paid for:

  * PRICED AT THE POSTED ODDS, never a flat -110. The same NCAAB rows
    read +23.52% flat and -13.08% at posted odds -- the assumption
    INVERTED the sign ([[feedback_a_flat_price_assumption_inverts_a_record]]).
  * NEVER POOLED ACROSS MARKETS. game_read published at +9.49% while
    every market inside it was negative
    ([[feedback_a_label_is_not_a_market]]).
  * EVERY RATE CARRIES ITS n, and nothing under --min-n is called
    anything ([[feedback_verdicts_issued_without_a_sample_size]]).
  * UNPRICED ROWS ARE COUNTED AND REPORTED SEPARATELY, never silently
    dropped and never assumed -110
    ([[feedback_an_unpriced_moneyline_rate_is_not_a_record]]).
  * A PUSH returns the stake: 0 to ROI, and out of the hit% denominator
    but inside the ROI denominator.
  * 2 STANDARD ERRORS, computed from the actual per-bet returns, not from
    a coin-flip variance -- a +EV cell at n=40 usually is not one.

== WHAT IT CANNOT TELL YOU ===============================================
This is OUR OWN PUBLISHED PICKS, so it measures the engine's selection,
not a market edge: only about 7% of the registry is control-testable
([[feedback_the_registry_measures_our_picks]]). A positive cell says "the
plays we actually shipped here made money", which is the right question
for deciding what a ladder may draw on -- and the wrong question for
deciding whether a signal predicts anything.

It also cannot see a pick we never published, so a capped surface looks
empty here whether the cap is right or wrong.

    python audit_cross_sport_performance.py
    python audit_cross_sport_performance.py --since 2026-10-01
    python audit_cross_sport_performance.py --sport NBA --by-prop
    python audit_cross_sport_performance.py --self-test
"""
from __future__ import annotations

import argparse
import collections
import math
import os
import sys
from pathlib import Path

import requests

_envf = Path(__file__).with_name('.env')
if _envf.exists():
    for _l in _envf.read_text(encoding='utf-8', errors='replace').split('\n'):
        if '=' in _l and not _l.lstrip().startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ.get('SUPABASE_URL')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY'))
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

WIN = {'win', 'w'}
LOSS = {'loss', 'l'}
PUSH = {'push', 'p'}
#: Not outcomes. VOID is a withdrawal, NO_ACTION never ran, UNGRADEABLE
#: could not be decided -- none of them is a result and none belongs in a
#: denominator ([[feedback_a_record_is_a_count_verify_the_denominator]]).
NOT_A_RESULT = {'void', 'voided', 'no_action', 'no action', 'ungradeable',
                'tracked_elsewhere', 'no play', 'pending', ''}


def payout(american) -> float | None:
    """Profit on a 1u win at American odds. -110 -> 0.909, +150 -> 1.5."""
    try:
        o = float(american)
    except (TypeError, ValueError):
        return None
    if o == 0:
        return None
    return o / 100.0 if o > 0 else 100.0 / abs(o)


def outcome(result) -> str | None:
    s = str(result or '').strip().lower()
    if s in WIN:
        return 'W'
    if s in LOSS:
        return 'L'
    if s in PUSH:
        return 'P'
    return None


class Cell:
    __slots__ = ('w', 'l', 'p', 'rets', 'unpriced', 'odds')

    def __init__(self):
        self.w = self.l = self.p = 0
        self.rets: list[float] = []
        self.unpriced = 0
        self.odds: list[float] = []

    def add(self, res: str, american) -> None:
        if res == 'W':
            self.w += 1
        elif res == 'L':
            self.l += 1
        else:
            self.p += 1
        pay = payout(american)
        if pay is None:
            self.unpriced += 1
            return
        self.odds.append(float(american))
        self.rets.append(pay if res == 'W' else (-1.0 if res == 'L' else 0.0))

    @property
    def graded(self) -> int:
        return self.w + self.l + self.p

    @property
    def decided(self) -> int:
        return self.w + self.l

    @property
    def hit(self) -> float | None:
        return (100.0 * self.w / self.decided) if self.decided else None

    @property
    def n_priced(self) -> int:
        return len(self.rets)

    @property
    def roi(self) -> float | None:
        return (100.0 * sum(self.rets) / len(self.rets)) if self.rets else None

    @property
    def se(self) -> float | None:
        """SE of mean return, in ROI percentage points."""
        n = len(self.rets)
        if n < 2:
            return None
        m = sum(self.rets) / n
        var = sum((r - m) ** 2 for r in self.rets) / (n - 1)
        return 100.0 * math.sqrt(var / n)

    @property
    def median_odds(self) -> float | None:
        if not self.odds:
            return None
        s = sorted(self.odds)
        k = len(s) // 2
        return s[k] if len(s) % 2 else (s[k - 1] + s[k]) / 2.0

    def verdict(self, min_n: int) -> str:
        if self.n_priced < min_n:
            return f'n<{min_n}'
        roi, se = self.roi, self.se
        if roi is None or se is None or se == 0:
            return '-'
        z = roi / se
        if z >= 2:
            return f'CLEARS +2SE (z=+{z:.2f})'
        if z <= -2:
            return f'NEGATIVE -2SE (z={z:.2f})'
        return f'inside 2SE (z={z:+.2f})'


#: Price bands. The NFL prop edge was measured to be a PRICE BAND, not a
#: prop type: -300..-150 ran -9.90% while +100..+130 ran +12.85%
#: ([[feedback_nfl_prop_tier_is_inverted]]). A band view is therefore the
#: first thing to look at, not the last, and it is the only lead in this
#: file with a prior independent measurement behind it.
BANDS = [(-100000, -300, '<= -300'), (-300, -200, '-300..-201'),
         (-200, -150, '-200..-151'), (-150, -120, '-150..-121'),
         (-120, -100, '-120..-101'), (-100, 100, '-100..+100'),
         (100, 130, '+100..+129'), (130, 200, '+130..+199'),
         (200, 100000, '>= +200')]


def band_of(american):
    try:
        o = float(american)
    except (TypeError, ValueError):
        return None
    for lo, hi, name in BANDS:
        if lo <= o < hi:
            return name
    return None


def fetch(since: str | None, sports: list[str] | None) -> list[dict]:
    rows, off = [], 0
    params = {'select': 'sport,surface,market,prop_type,result,pick_odds,'
                        'game_date,tier',
              'order': 'id', 'limit': '1000'}
    if since:
        params['game_date'] = f'gte.{since}'
    while True:
        p = dict(params, offset=str(off))
        r = requests.get(f'{SB}/rest/v1/public_receipts', headers=H,
                         params=p, timeout=90)
        if r.status_code != 200:
            print(f'read failed {r.status_code}: {r.text[:200]}')
            sys.exit(2)
        j = r.json() or []
        rows += j
        if len(j) < 1000:
            break
        off += 1000
        if off > 200000:
            break
    if sports:
        up = {s.upper() for s in sports}
        rows = [x for x in rows if str(x.get('sport') or '').upper() in up]
    return rows


def tabulate(rows, keyfn, min_n):
    cells = collections.defaultdict(Cell)
    skipped = collections.Counter()
    for x in rows:
        res = outcome(x.get('result'))
        if res is None:
            skipped[str(x.get('result') or 'NULL')] += 1
            continue
        cells[keyfn(x)].add(res, x.get('pick_odds'))
    return cells, skipped


def report(title, cells, min_n, sort_roi=True):
    print(f'\n{"=" * 100}\n  {title}\n{"=" * 100}')
    print(f'  {"cell":<30} {"n":>5} {"W-L-P":>12} {"hit%":>7} '
          f'{"n$":>5} {"ROI%":>8} {"+-2SE":>8}  {"med":>6}  verdict')
    print('  ' + '-' * 96)
    items = list(cells.items())
    if sort_roi:
        items.sort(key=lambda kv: (-(kv[1].roi if (kv[1].roi is not None
                                   and kv[1].n_priced >= min_n) else -999),
                                   -kv[1].n_priced))
    else:
        items.sort(key=lambda kv: -kv[1].graded)
    for k, c in items:
        name = k if isinstance(k, str) else ' '.join(str(p) for p in k)
        hit = f'{c.hit:.1f}' if c.hit is not None else '-'
        roi = f'{c.roi:+.2f}' if c.roi is not None else '-'
        se2 = f'{2 * c.se:.2f}' if c.se is not None else '-'
        med = f'{c.median_odds:+.0f}' if c.median_odds is not None else '-'
        flag = ''
        if c.unpriced:
            flag = f'  [{c.unpriced} UNPRICED, excluded from ROI]'
        print(f'  {name[:30]:<30} {c.graded:>5} '
              f'{c.w}-{c.l}-{c.p:<8} {hit:>7} {c.n_priced:>5} {roi:>8} '
              f'{se2:>8}  {med:>6}  {c.verdict(min_n)}{flag}')


def band_report(rows, min_n: int) -> None:
    """ROI by PRICE BAND, pooled and per sport.

    This is first, not last: the NFL prop edge was measured to be a
    price band rather than a prop type -- -300..-150 ran -9.90% while
    +100..+130 ran +12.85% ([[feedback_nfl_prop_tier_is_inverted]]).
    It is the only lead here with a prior independent measurement.
    """
    order = {n: i for i, (_, _, n) in enumerate(BANDS)}

    def show(title, subset):
        cs, _ = tabulate(subset, lambda x: (band_of(x.get('pick_odds')),),
                         min_n)
        cs.pop((None,), None)
        keep = {k: c for k, c in cs.items() if c.n_priced >= min_n}
        if not keep:
            return
        print('')
        print('  -- ' + title + ' --')
        for k in sorted(keep, key=lambda k: order.get(k[0], 99)):
            c = keep[k]
            hit = ('%.1f' % c.hit) if c.hit is not None else '-'
            wlp = '%d-%d-%d' % (c.w, c.l, c.p)
            print('  %-14s %6d %12s %7s %+9.2f %8.2f  %s'
                  % (k[0], c.n_priced, wlp, hit, c.roi, 2 * c.se,
                     c.verdict(min_n)))

    print('')
    print('=' * 100)
    print('  PRICE BAND (n>=%d priced). The BAND is the lead with prior '
          'evidence; the sport is not.' % min_n)
    print('=' * 100)
    print('  %-14s %6s %12s %7s %9s %8s  verdict'
          % ('band', 'n$', 'W-L-P', 'hit%', 'ROI%', '+-2SE'))
    print('  ' + '-' * 90)
    show('ALL SPORTS POOLED', rows)
    for sp in sorted({str(x.get('sport')) for x in rows}):
        show(sp, [x for x in rows if str(x.get('sport')) == sp])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--since', default=None, help='game_date >= (default: all)')
    ap.add_argument('--sport', action='append', default=None)
    ap.add_argument('--min-n', type=int, default=30,
                    help='priced rows needed before a cell gets a verdict')
    ap.add_argument('--by-prop', action='store_true',
                    help='also split prop markets by prop_type')
    ap.add_argument('--by-surface', action='store_true', default=True)
    ap.add_argument('--by-band', action='store_true',
                    help='split by PRICE BAND -- the one lead with a prior '
                         'independent measurement behind it')
    a = ap.parse_args()
    if not (SB and KEY):
        print('no SUPABASE env')
        return 2

    rows = fetch(a.since, a.sport)
    print(f'\nreceipts read: {len(rows)}'
          + (f'  (game_date >= {a.since})' if a.since else '  (all time)'))

    cells, skipped = tabulate(rows, lambda x: (x.get('sport'),
                                               x.get('market')), a.min_n)
    tot = sum(c.graded for c in cells.values())
    unpriced = sum(c.unpriced for c in cells.values())
    print(f'graded W/L/P: {tot}   priced: {tot - unpriced}   '
          f'UNPRICED: {unpriced} '
          f'({100.0 * unpriced / tot:.1f}% -- excluded from every ROI, '
          f'never assumed -110)')
    print('not a result (excluded): '
          + ', '.join(f'{k}={v}' for k, v in skipped.most_common(6)))

    report('SPORT x MARKET  (ROI at the odds we actually got)', cells, a.min_n)

    cells2, _ = tabulate(rows, lambda x: (x.get('sport'), x.get('surface'),
                                          x.get('market')), a.min_n)
    big = {k: c for k, c in cells2.items() if c.n_priced >= a.min_n}
    report(f'SPORT x SURFACE x MARKET  (only cells with n>={a.min_n} priced)',
           big, a.min_n)

    if a.by_prop:
        pr = [x for x in rows if str(x.get('market') or '') == 'prop']
        cells3, _ = tabulate(pr, lambda x: (x.get('sport'),
                                            x.get('prop_type')), a.min_n)
        big3 = {k: c for k, c in cells3.items() if c.n_priced >= a.min_n}
        report(f'PROPS: SPORT x prop_type  (n>={a.min_n} priced)',
               big3, a.min_n)

    if a.by_band:
        band_report(rows, a.min_n)

    print('\n  NOTE: these are OUR PUBLISHED PICKS, so this measures the')
    print('  engine selection, not a market edge. A positive cell answers')
    print('  "did what we shipped here make money" -- the right question for')
    print('  what a ladder may draw on, the wrong one for whether a signal')
    print('  predicts anything.')
    return 0


def self_test() -> int:
    fails = []

    def ck(c, label):
        print(('  ok   ' if c else '  FAIL ') + label)
        if not c:
            fails.append(label)

    ck(abs(payout(-110) - 0.9090909) < 1e-6, 'payout(-110) = 0.909')
    ck(abs(payout(100) - 1.0) < 1e-9, 'payout(+100) = 1.0')
    ck(abs(payout(150) - 1.5) < 1e-9, 'payout(+150) = 1.5')
    ck(abs(payout(-200) - 0.5) < 1e-9, 'payout(-200) = 0.5')
    ck(payout(None) is None and payout('') is None and payout(0) is None,
       'no price yields None, never a default -- an assumed -110 inverted a '
       'real NCAAB record')
    ck(outcome('WIN') == 'W' and outcome('Loss') == 'L'
       and outcome('PUSH') == 'P', 'outcomes are read case-insensitively')
    ck(outcome('VOID') is None and outcome('NO_ACTION') is None
       and outcome(None) is None,
       'VOID / NO_ACTION / NULL are not outcomes')

    # a break-even book at -110: 52.38% wins exactly returns 0
    c = Cell()
    for _ in range(1100):
        c.add('W', -110)
    for _ in range(1000):
        c.add('L', -110)
    ck(abs(c.roi) < 0.5, f'1100-1000 at -110 is ~0% ROI (got {c.roi:+.3f})')
    ck(abs(c.hit - 52.380952) < 1e-4, 'hit% is 52.38 there')

    # a push is 0 to ROI and out of the hit denominator
    c2 = Cell()
    c2.add('W', 100)
    c2.add('L', 100)
    c2.add('P', 100)
    ck(c2.graded == 3 and c2.decided == 2, 'a push is graded but not decided')
    ck(abs(c2.hit - 50.0) < 1e-9, 'hit% ignores the push')
    ck(abs(c2.roi) < 1e-9,
       'ROI is 0 over THREE bets: the push returns the stake and stays in '
       'the ROI denominator')

    # unpriced rows are counted, not dropped and not defaulted
    c3 = Cell()
    c3.add('W', None)
    c3.add('W', 100)
    ck(c3.graded == 2 and c3.n_priced == 1 and c3.unpriced == 1,
       'an unpriced row is graded, excluded from ROI, and REPORTED')
    ck(abs(c3.roi - 100.0) < 1e-9, 'ROI uses only the priced row')

    # the verdict gate
    c4 = Cell()
    for _ in range(10):
        c4.add('W', 100)
    ck(c4.verdict(30).startswith('n<30'),
       'a 10-0 cell gets NO verdict under min-n, however good it looks')
    c5 = Cell()
    for _ in range(60):
        c5.add('W', 100)
    for _ in range(40):
        c5.add('L', 100)
    ck('CLEARS' in c5.verdict(30), f'60-40 at +100 clears 2SE ({c5.verdict(30)})')
    c6 = Cell()
    for _ in range(52):
        c6.add('W', -110)
    for _ in range(48):
        c6.add('L', -110)
    ck('inside 2SE' in c6.verdict(30),
       f'52-48 at -110 does NOT clear (got {c6.verdict(30)})')

    ck(Cell().median_odds is None and Cell().roi is None
       and Cell().hit is None, 'an empty cell reports nothing, not zero')

    print()
    if fails:
        print(f'{len(fails)} SELF-TEST FAILURE(S)')
        for f in fails:
            print(f'  - {f}')
        return 1
    print('SELF-TEST OK (18 checks)')
    return 0


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        sys.exit(self_test())
    sys.exit(main())
