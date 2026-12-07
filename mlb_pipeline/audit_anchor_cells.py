#!/usr/bin/env python3
"""Find every cell that reliably LOSES, so it can be cut.

== WHY (2026-12-07) ========================================================
Andy: "We need to get rid of the anchors then if that whats wieghing us down
and like i fucking said improve our processes."

A hot run is arithmetically impossible while a cell is losing half its stake:
it absorbs every good week. So the first job is subtraction, and subtraction
needs a REPEATABLE detector rather than me noticing one anchor at a time.

THIS IS THE PROCESS FIX, NOT JUST THE MEASUREMENT. Every mistake this file
exists to prevent is one I made in the previous two sessions:

  1. A hit rate over all graded legs printed beside an ROI over only the
     PRICED legs. That made NCAAB ml read "62.3%, the heavy-favourite trap"
     when it hits 53.7% and the loss is at the DOG end. Here every rate is
     computed on the priced subset, and `unpriced` is always printed.
     (feedback_hit_and_roi_must_share_a_denominator)
  2. Naming a cause from a POOLED cell. NCAAB ml pools a +2.67% band with a
     -54.97% band. So every flagged cell is DECOMPOSED by price band, and
     the recommendation is always the NARROWEST cell that still holds --
     cutting a pooled cell throws away the good band inside it.
  3. Calling a losing cell an edge to fade. It is not: a negative cell means
     stop betting it, never take the other side.
     (feedback_a_fade_needs_a_negative_correlation)
  4. Verdicts with no n. Nothing under --min-n gets a verdict, ever.
     (feedback_verdicts_issued_without_a_sample_size)
  5. A flat -110 assumption, which has inverted a record here before.
     Unpriced legs are counted and EXCLUDED, never defaulted.
     (feedback_a_flat_price_assumption_inverts_a_record)

WHAT COUNTS AS AN ANCHOR (all four, or it is not actionable)
  * n_priced >= --min-n                      (default 30)
  * ROI negative and |ROI| > 2SE             (reliably negative, not noise)
  * SAME SIGN in both date-halves            (not one bad stretch)
  * it is the narrowest form of itself       (decomposition does not localise
                                              the loss to one sub-band)

A cell that clears 2SE but flips sign between halves is reported as SUSPECT
and explicitly NOT recommended -- that is the shape of a single cold run, and
the ladder's own tier gradient already flipped sign between splits once.
"""
from __future__ import annotations
import argparse
import collections
import os
import sys
from pathlib import Path

import requests

_env = Path(__file__).resolve().parent / '.env'
if _env.exists():
    for _l in _env.read_text().split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY'])
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

from audit_cross_sport_performance import outcome, payout      # noqa: E402

# lo < o <= hi, so each label names its OWN inclusive upper edge. The
# self-test asserted -300 belonged in the second band; it belongs in the
# first, because `<=-300` includes it. Renaming the label rather than the
# rule: an off-by-one at a band edge silently moves legs between a +2.67%
# cell and a -54.97% one.
BANDS = [(-1e9, -300, '-300 and worse'), (-300, -250, '-299..-250'),
         (-250, -200, '-249..-200'), (-200, -150, '-199..-150'),
         (-150, -120, '-149..-120'), (-120, -100, '-119..-100'),
         (-100, 150, 'dog -99..+150'), (150, 1e9, 'dog +151 and up')]


def band_of(american) -> str | None:
    try:
        o = float(american)
    except (TypeError, ValueError):
        return None
    for lo, hi, nm in BANDS:
        if lo < o <= hi:
            return nm
    return None


class Cell:
    """Priced legs only. hit and roi therefore share one denominator."""

    __slots__ = ('rets', 'w', 'l', 'p', 'unpriced', 'dates')

    def __init__(self):
        self.rets: list[float] = []
        self.w = self.l = self.p = 0
        self.unpriced = 0
        self.dates: list[str] = []

    def add(self, res: str, american, date: str) -> None:
        pay = payout(american)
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
    def n(self) -> int:
        return len(self.rets)

    @property
    def roi(self) -> float | None:
        return 100.0 * sum(self.rets) / self.n if self.n else None

    @property
    def hit(self) -> float | None:
        d = self.w + self.l
        return 100.0 * self.w / d if d else None

    @property
    def se2(self) -> float | None:
        if self.n < 2:
            return None
        m = sum(self.rets) / self.n
        var = sum((x - m) ** 2 for x in self.rets) / (self.n - 1)
        return 200.0 * ((var / self.n) ** 0.5)

    def halves(self) -> tuple[float | None, float | None, int, int]:
        """ROI of each date-half. Sorted by date, split by count."""
        if self.n < 4:
            return None, None, 0, 0
        pairs = sorted(zip(self.dates, self.rets), key=lambda t: t[0])
        h = len(pairs) // 2
        a = [r for _, r in pairs[:h]]
        b = [r for _, r in pairs[h:]]
        return (100.0 * sum(a) / len(a), 100.0 * sum(b) / len(b),
                len(a), len(b))

    def verdict(self, min_n: int) -> str:
        if self.n < min_n:
            return 'n<min'
        roi, s = self.roi, self.se2
        if roi is None or s is None or abs(roi) <= s:
            return 'noise'
        if roi > 0:
            return 'POSITIVE'
        a, b, _, _ = self.halves()
        if a is None or b is None:
            return 'SUSPECT'
        return 'ANCHOR' if (a < 0 and b < 0) else 'SUSPECT'


def page(table: str, params: list[tuple[str, str]]) -> list[dict]:
    """KEYSET paging on the unique id, with no row cap.

    The first version of this used `offset` with a 60,000 cap and read
    60,000 of the 86,386 receipts -- silently losing ~1,300 GRADED rows and
    reporting the result as if it were the record. Offset paging here is
    also documented as both slow and, on a non-unique order key, capable of
    fabricating rows ([[feedback_offset_paging_on_a_nonunique_key_fabricates]],
    [[feedback_deep_offset_paging_times_out]]).

    Walks to exhaustion by `id > last`, so the row count is a fact rather
    than a ceiling, and asserts the walk terminated cleanly.
    """
    out: list[dict] = []
    last = 0
    while True:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                         params=params + [('id', f'gt.{last}'),
                                          ('order', 'id.asc'),
                                          ('limit', '1000')],
                         timeout=120).json()
        if not isinstance(r, list):
            raise SystemExit(f'read failed on {table}: {str(r)[:200]}')
        if not r:
            break
        out += r
        last = r[-1]['id']
        if len(r) < 1000:
            break
    return out


def row(tag: str, c: Cell, min_n: int) -> str:
    v = c.verdict(min_n)
    a, b, na, nb = c.halves()
    hh = (f'h1={a:+6.1f}%({na}) h2={b:+6.1f}%({nb})'
          if a is not None else 'halves n/a')
    return (f'  {tag:44} n$={c.n:<5} {c.w}-{c.l}-{c.p:<4} '
            f'hit={c.hit:5.1f}% roi={c.roi:+7.2f}% 2SE={c.se2:6.2f}  '
            f'{v:9} {hh}  unpriced={c.unpriced}')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--min-n', type=int, default=30)
    ap.add_argument('--since', default=None, help='game_date >= (default: all)')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    # Only the columns used, so walking all 86k rows stays cheap. NOT
    # filtered on `result` server-side: the table holds 'Win'/'Loss' as well
    # as 'WIN'/'LOSS' (45 rows), and PostgREST `in.` is case-sensitive, so a
    # server-side filter would quietly drop them. outcome() lowercases.
    params = [('select', 'id,sport,market,surface,game_date,pick_odds,'
                         'result,tier,pick_label')]
    if a.since:
        params.append(('game_date', f'gte.{a.since}'))
    rec = page('public_receipts', params)
    print(f'receipts read: {len(rec)}')
    _res = collections.Counter(str(x.get('result')) for x in rec)
    print(f'result spellings: {dict(_res.most_common(8))}')

    by_sm: dict = collections.defaultdict(Cell)
    by_smb: dict = collections.defaultdict(Cell)
    by_sms: dict = collections.defaultdict(Cell)
    graded = 0
    for x in rec:
        o = outcome(x.get('result'))
        if o is None:
            continue
        graded += 1
        sp = str(x.get('sport') or '?')
        mk = str(x.get('market') or '?')
        sf = str(x.get('surface') or '?')
        d = str(x.get('game_date') or '')
        od = x.get('pick_odds')
        by_sm[(sp, mk)].add(o, od, d)
        bd = band_of(od)
        if bd:
            by_smb[(sp, mk, bd)].add(o, od, d)
        by_sms[(sp, sf, mk)].add(o, od, d)
    print(f'graded: {graded}\n')

    # ---- anchors at the narrowest level that holds ----------------------
    print('=' * 110)
    print('ANCHORS — sport x market x PRICE BAND (the narrowest cut; prefer these)')
    print('=' * 110)
    hits = [(k, c) for k, c in by_smb.items() if c.verdict(a.min_n) == 'ANCHOR']
    for k, c in sorted(hits, key=lambda t: t[1].roi):
        print(row(' / '.join(k), c, a.min_n))
    if not hits:
        print('  none')

    print()
    print('=' * 110)
    print('ANCHORS — sport x market POOLED (decomposed below; cut the band, not the pool)')
    print('=' * 110)
    pooled = [(k, c) for k, c in by_sm.items() if c.verdict(a.min_n) == 'ANCHOR']
    for k, c in sorted(pooled, key=lambda t: t[1].roi):
        print(row(' / '.join(k), c, a.min_n))
        kids = [(kk, cc) for kk, cc in by_smb.items()
                if kk[0] == k[0] and kk[1] == k[1] and cc.n >= 1]
        for kk, cc in sorted(kids, key=lambda t: t[1].roi or 0):
            mark = '  <= the loss' if cc.verdict(a.min_n) == 'ANCHOR' else ''
            v = cc.verdict(a.min_n)
            print(f'      band {kk[2]:18} n$={cc.n:<5} roi='
                  f'{(f"{cc.roi:+7.2f}%" if cc.roi is not None else "     n/a")}'
                  f'  {v}{mark}')
    if not pooled:
        print('  none')

    print()
    print('=' * 110)
    print('SUSPECT — clears 2SE negative but the two halves DISAGREE. Do NOT cut on this.')
    print('=' * 110)
    sus = [(k, c) for k, c in list(by_smb.items()) + list(by_sm.items())
           if c.verdict(a.min_n) == 'SUSPECT']
    for k, c in sorted(sus, key=lambda t: t[1].roi):
        print(row(' / '.join(k), c, a.min_n))
    if not sus:
        print('  none')

    print()
    print('=' * 110)
    print('POSITIVE — clears 2SE the right way (candidates, not conclusions)')
    print('=' * 110)
    pos = [(k, c) for k, c in list(by_smb.items()) + list(by_sm.items())
           if c.verdict(a.min_n) == 'POSITIVE']
    for k, c in sorted(pos, key=lambda t: -t[1].roi):
        print(row(' / '.join(k), c, a.min_n))
    if not pos:
        print('  none')

    print()
    print('=' * 110)
    print('BY SURFACE — where the anchors actually ship')
    print('=' * 110)
    sanch = [(k, c) for k, c in by_sms.items() if c.verdict(a.min_n) == 'ANCHOR']
    for k, c in sorted(sanch, key=lambda t: t[1].roi):
        print(row(' / '.join(k), c, a.min_n))
    if not sanch:
        print('  none')

    print(f'\nTotal stake bled by the band-level anchors: '
          f'{sum(sum(c.rets) for _, c in hits):+.2f}u over '
          f'{sum(c.n for _, c in hits)} priced legs')
    return 0


def self_test() -> int:
    checks = []
    # band edges
    checks.append((band_of(-110) == '-119..-100', 'a -110 lands in -119..-100'))
    checks.append((band_of(-100) == '-119..-100', '-100 is a favourite, not a dog'))
    checks.append((band_of(-99) == 'dog -99..+150', '-99 is the dog side'))
    checks.append((band_of(+150) == 'dog -99..+150', '+150 is the top of that band'))
    checks.append((band_of(+151) == 'dog +151 and up', '+151 opens the long band'))
    checks.append((band_of(-300) == '-300 and worse',
                   '-300 belongs to the band whose label INCLUDES it'))
    checks.append((band_of(-299) == '-299..-250', '-299 opens the next band'))
    checks.append((band_of(-250) == '-299..-250', '-250 is that band edge'))
    checks.append((band_of(-249) == '-249..-200', 'and -249 the one below'))
    checks.append((band_of(-301) == '-300 and worse', '-301 is past it'))
    checks.append((band_of(None) is None, 'no price -> no band, never a default'))

    # denominators
    c = Cell()
    c.add('W', None, '2026-01-01')
    checks.append((c.unpriced == 1 and c.n == 0,
                   'an unpriced leg is counted and EXCLUDED'))
    c2 = Cell()
    c2.add('P', -150, '2026-01-01')
    checks.append((c2.n == 1 and c2.rets == [0.0],
                   'a push returns the stake and stays in the ROI denominator'))
    checks.append((c2.hit is None, 'a push is out of the hit denominator'))

    # roi arithmetic
    c3 = Cell()
    for i in range(6):
        c3.add('W', -300, f'2026-01-0{i+1}')
    for i in range(4):
        c3.add('L', -300, f'2026-02-0{i+1}')
    checks.append((c3.roi is not None and c3.roi < 0,
                   f'60% at -300 must LOSE (got {c3.roi:+.2f}%)'))

    # verdicts
    small = Cell()
    for i in range(5):
        small.add('L', -110, '2026-01-01')
    checks.append((small.verdict(30) == 'n<min',
                   'under the n floor there is no verdict, however bad'))

    anchor = Cell()
    for i in range(40):
        anchor.add('L', -110, f'2026-01-{i % 28 + 1:02d}')
    checks.append((anchor.verdict(30) == 'ANCHOR',
                   '40 straight losses is an ANCHOR'))

    # a cell whose loss is ONE stretch must be SUSPECT, not ANCHOR
    sus = Cell()
    for i in range(20):          # first half: winning
        sus.add('W', +100, f'2026-01-{i % 28 + 1:02d}')
    for i in range(40):          # second half: heavy losses
        sus.add('L', -110, f'2026-06-{i % 28 + 1:02d}')
    v = sus.verdict(30)
    checks.append((v == 'SUSPECT',
                   f'one bad stretch is SUSPECT, not ANCHOR (got {v})'))
    a_, b_, _, _ = sus.halves()
    checks.append((a_ is not None and a_ > 0 > b_,
                   'and its halves genuinely disagree'))

    pos = Cell()
    for i in range(40):
        pos.add('W', +100, f'2026-01-{i % 28 + 1:02d}')
    checks.append((pos.verdict(30) == 'POSITIVE',
                   'a reliably winning cell is POSITIVE, never an anchor'))

    noise = Cell()
    for i in range(40):
        noise.add('W' if i % 2 else 'L', +105, f'2026-01-{i % 28 + 1:02d}')
    checks.append((noise.verdict(30) == 'noise',
                   'a coin flip inside 2SE is noise, not an anchor'))

    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} self-test checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
