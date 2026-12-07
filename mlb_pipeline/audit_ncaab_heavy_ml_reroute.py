#!/usr/bin/env python3
"""Would routing our heavy-favourite NCAAB moneylines to the spread help?

== WHY (2026-12-07) ========================================================
Andy: "I have no interest in parking the ladder ... i have interest in
putting forth the effort to fix it."

The ladder sat parked on 12-07 and the scan blamed the tier. Instrumented
`check_qualifier` to report its own refusal reason instead of inferring one,
and the real tally was:

    8x  price -350 / -670 / -2000 / -3000 / -10000 / -20000 / -50000 / -100000
        is past the -250 compounding juice cap
   11x  tier=COVERAGE and rank below 65
    1x  1 of 5 gates (MC probability missing, edge sentinel -999)
    1x  total needs 5+ sharp scenario matches, has 0

So the single largest cause of the park is that the NCAAB engine nominates
the MONEYLINE of an enormous favourite. Those are unbettable by our own
rules and they are also our worst high-volume cell in the receipt record:
NCAAB ml -13.90% ROI on n=443 while HITTING 62.3% (B309). A 62% winner that
loses 14% is the heavy-favourite trap, priced.

THE MECHANISM TO FIX IT ALREADY EXISTS AND IS NOT CONNECTED.
`defensive_gates.apply_heavy_ml_reroute` expresses a juiced ML on the spread
instead. Measured over 2026-11-01..12-07 primary_play ML picks:

    NCAAF   206 of 206  stamped `_heavy_ml_reroute_refused`
    NHL     132 of 133  stamped
    NCAAB   712 of 713  NO MARK AT ALL          <- never called

NCAAB is in LR_REROUTE_BLOCKED_SPORTS, and the refusal basis recorded on the
row cites NCAAF (n=49) and NHL (n=33) only -- there is no NCAAB number
behind the block. It was never measured, and the function is not reached on
the NCAAB path anyway, so the block is doubly unexamined.

And the spread is now PRICEABLE on NCAAB, which it was not when the ladder's
moneyline-only comment was written on 11-08: `close_spread_home_price` /
`_away_price` are filled 301/327 since 12-01 (migration 20261129a +
write_context_spread_juice.py, 11-29).

WHAT THIS SCRIPT DOES
For every graded NCAAB moneyline receipt on a favourite at or past a price
bar, it grades two legs on the SAME game:

    ML      the leg we actually shipped, at the price we actually got
    SPREAD  the same team against close_spread, at the stored spread price

and reports both with n, hit%, ROI, 2SE. Three price bars (-200/-250/-300)
because the bar is a choice and it should be made against numbers.

WHAT IT REFUSES TO DO
  * No flat -110. Unpriced legs are COUNTED AND EXCLUDED, never defaulted:
    a flat price assumption has inverted a record in this repo before
    (feedback_a_flat_price_assumption_inverts_a_record).
  * No pooling of the two markets. A label is not a market
    (feedback_a_label_is_not_a_market) -- grading an ML as a spread at the
    spread price once reported +18.84% on a cell that was really -1.30%.
    That is the exact error this comparison could make, so the two legs are
    reported SEPARATELY and the paired difference is shown explicitly.
  * No verdict under n=30, and none inside 2SE.
  * The spread outcome is recomputed FROM FINAL SCORES, not read from
    `spread_result`, and the two are cross-checked. A stored column in this
    repo has disagreed with the scores before.
  * `close_spread` is a HOME HANDICAP on NCAAB per spread_convention.py; the
    sign is taken from there, never guessed.

LIMITATION, STATED NOT HIDDEN
Our ML leg is graded at the price we got; the spread leg can only be graded
at the stored CLOSE price, because no spread price was captured at pick
time. So the pair is not perfectly like-for-like. The script therefore also
reports the ML leg AT ITS OWN CLOSE PRICE, which is the only strictly
comparable pair, and shows all three.
"""
from __future__ import annotations
import argparse
import os
import sys
from pathlib import Path

import requests

_env = Path(__file__).resolve().parent / '.env'
if _env.exists():
    for _line in _env.read_text().split('\n'):
        if '=' in _line and not _line.startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY'])
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

from audit_cross_sport_performance import Cell, outcome, payout   # noqa: E402

BARS = (-200, -250, -300)


def _norm(name) -> str:
    """Lowercased, punctuation-light team name for the results join.

    Deliberately minimal: a heavier normaliser is how a last-word key let
    ('st.','st.') claim four different games
    (feedback_a_second_name_matcher_was_aiming_wrong). Unmatched rows are
    COUNTED and reported, never silently dropped.
    """
    s = str(name or '').strip().lower()
    for ch in ('.', "'", '-'):
        s = s.replace(ch, '')
    return ' '.join(s.split())


def page(table: str, params: list[tuple[str, str]], cap: int = 40000) -> list[dict]:
    """Keyset-free paging with an explicit order, 1000 at a time.

    Ordered by a UNIQUE key: offset paging on a non-unique column fabricates
    and drops rows (feedback_offset_paging_on_a_nonunique_key_fabricates).
    """
    out: list[dict] = []
    for off in range(0, cap, 1000):
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                         params=params + [('limit', '1000'), ('offset', str(off))],
                         timeout=90).json()
        if not isinstance(r, list):
            raise SystemExit(f'read failed on {table}: {str(r)[:200]}')
        out += r
        if len(r) < 1000:
            break
    return out


def spread_outcome(pick_is_home: bool, home_score, away_score, close_spread):
    """Did the picked side cover? NCAAB close_spread is a HOME HANDICAP.

    home covers when (home_score - away_score) + handicap > 0. Returns
    'W'/'L'/'P', or None when an input is missing.
    """
    try:
        hs, as_, h = float(home_score), float(away_score), float(close_spread)
    except (TypeError, ValueError):
        return None
    margin = (hs - as_) + h if pick_is_home else (as_ - hs) - h
    if abs(margin) < 1e-9:
        return 'P'
    return 'W' if margin > 0 else 'L'


def se2(c: Cell) -> float | None:
    n = c.n_priced
    if n < 2:
        return None
    m = sum(c.rets) / n
    var = sum((x - m) ** 2 for x in c.rets) / (n - 1)
    return 200.0 * ((var / n) ** 0.5)


def line(name: str, c: Cell, min_n: int, priced_hit: float | None = None) -> str:
    """One row. hit% and ROI MUST share a denominator.

    Cell counts W/L on every graded leg but only accumulates returns on
    PRICED ones, so printing c.hit beside the ROI put a 134-leg hit rate
    next to a 43-leg ROI and read as one measurement of one thing. The
    spread leg is unpriced on two thirds of this population, which is
    exactly where that gap does its damage, so the hit rate shown here is
    the PRICED subset's (feedback_a_record_is_a_count_verify_the_denominator).
    """
    if c.n_priced == 0:
        return f'  {name:28} no priced legs   unpriced={c.unpriced}'
    roi = 100.0 * sum(c.rets) / c.n_priced
    s = se2(c)
    v = ''
    if c.n_priced < min_n:
        v = f'  (n<{min_n}, no verdict)'
    elif s is not None:
        v = '  CLEARS 2SE' if abs(roi) > s else '  inside 2SE'
    h = f'{priced_hit:5.1f}%' if priced_hit is not None else '    ?'
    return (f'  {name:28} n$={c.n_priced:<4}  hit={h}  roi={roi:+6.2f}%  '
            f'2SE={s:5.2f}{v}   unpriced={c.unpriced}')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--min-n', type=int, default=30)
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    rec = [x for x in page('public_receipts',
                           [('sport', 'eq.NCAAB'), ('market', 'eq.ml'),
                            ('select', '*'), ('order', 'id.asc')])
           if outcome(x.get('result')) is not None]
    print(f'NCAAB moneyline receipts, graded: {len(rec)}')

    # ══ TWO KEY SPACES, AND THE JOIN GOES THROUGH CONTEXT ══════════════
    # public_receipts.game_id and ncaab_game_context.game_id are the same
    # md5 key; ncaab_game_results keys on a NAME SLUG
    # (`ncaab_20270307_Arizona_Houston`). A direct receipts->results join
    # misses 568 of 568 and reads as "no data"
    # (feedback_two_tables_two_key_spaces). So: receipts -> context by id,
    # then context -> results on the RESOLVED NAMES plus the date, never on
    # a slug recomposed here (feedback_join_on_resolved_names_not_a_composed_key
    # -- a composed key is also how the ncaaf double-insert happened).
    ctx = {x['game_id']: x for x in page('ncaab_game_context',
                                         [('select', 'game_id,game_date,home_team,'
                                                     'away_team,close_spread,'
                                                     'close_spread_home_price,'
                                                     'close_spread_away_price,'
                                                     'close_home_ml,close_away_ml'),
                                          ('order', 'game_id.asc')])}
    res: dict = {}
    for x in page('ncaab_game_results',
                  [('select', 'game_id,game_date,home_team,away_team,'
                              'home_score,away_score,close_spread,spread_result'),
                   ('order', 'game_id.asc')]):
        res[(str(x.get('game_date')), _norm(x.get('home_team')),
             _norm(x.get('away_team')))] = x
    print(f'results rows {len(res)} · context rows {len(ctx)}')

    skip = {'no_context_row': 0, 'no_result_row': 0, 'no_scores': 0,
            'no_close_spread': 0, 'side_unresolved': 0, 'no_ml_price': 0,
            'spread_result_mismatch': 0}
    kept = []
    for x in rec:
        c = ctx.get(x.get('game_id'))
        if not c:
            skip['no_context_row'] += 1
            continue
        r = res.get((str(c.get('game_date')), _norm(c.get('home_team')),
                     _norm(c.get('away_team'))))
        if not r:
            skip['no_result_row'] += 1
            continue
        if r.get('home_score') is None or r.get('away_score') is None:
            skip['no_scores'] += 1
            continue
        # The reroute rebuilds the line from the CONTEXT row, so prefer
        # that number; results' copy is the fallback.
        cs = c.get('close_spread')
        if cs is None:
            cs = r.get('close_spread')
        if cs is None:
            skip['no_close_spread'] += 1
            continue
        lab = str(x.get('pick_label') or '').lower()
        ht = str(c.get('home_team') or '').lower()
        at = str(c.get('away_team') or '').lower()
        side = str(x.get('pick_side') or '').upper()
        if side in ('HOME', 'AWAY'):
            is_home = side == 'HOME'
        elif ht and ht in lab:
            is_home = True
        elif at and at in lab:
            is_home = False
        else:
            skip['side_unresolved'] += 1
            continue
        try:
            ml_got = int(x.get('pick_odds'))
        except (TypeError, ValueError):
            skip['no_ml_price'] += 1
            continue
        ml_close = c.get('close_home_ml') if is_home else c.get('close_away_ml')
        sp_price = (c.get('close_spread_home_price') if is_home
                    else c.get('close_spread_away_price'))
        so = spread_outcome(is_home, r['home_score'], r['away_score'], cs)
        if so is None:
            skip['no_close_spread'] += 1
            continue
        # Cross-check the recomputed cover against the stored column.
        sr = str(r.get('spread_result') or '').lower()
        if sr in ('home', 'away'):
            stored_home_cover = sr == 'home'
            mine_home_cover = (so == 'W') if is_home else (so == 'L')
            if so != 'P' and stored_home_cover != mine_home_cover:
                skip['spread_result_mismatch'] += 1
        kept.append({'ml_res': outcome(x.get('result')), 'ml_got': ml_got,
                     'ml_close': ml_close, 'sp_res': so, 'sp_price': sp_price,
                     'is_home': is_home})

    print('excluded:', {k: v for k, v in skip.items() if v})
    print(f'usable paired legs: {len(kept)}\n')

    for bar in BARS:
        pool = [k for k in kept if k['ml_got'] <= bar]
        if not pool:
            continue
        ml_got = Cell(); ml_cl = Cell(); sp = Cell()
        hits = {'got': [0, 0], 'cl': [0, 0], 'sp': [0, 0]}
        for k in pool:
            for tag, cell, res, price in (
                    ('got', ml_got, k['ml_res'], k['ml_got']),
                    ('cl', ml_cl, k['ml_res'], k['ml_close']),
                    ('sp', sp, k['sp_res'], k['sp_price'])):
                cell.add(res, price)
                if payout(price) is not None and res in ('W', 'L'):
                    hits[tag][1] += 1
                    if res == 'W':
                        hits[tag][0] += 1
        def _h(tag):
            w, d = hits[tag]
            return (100.0 * w / d) if d else None
        print(f'== favourites at {bar} or worse · {len(pool)} receipts ==')
        print(line('ML, price we got', ml_got, a.min_n, _h('got')))
        print(line('ML, at close (comparable)', ml_cl, a.min_n, _h('cl')))
        print(line('SPREAD, reroute target', sp, a.min_n, _h('sp')))

        # ══ A PAIRED TEST NEEDS BOTH LEGS ON THE SAME GAME ═══════════════
        # Differencing a 134-leg ML ROI against a 43-leg spread ROI is not a
        # comparison of two strategies, it is a comparison of two
        # populations: the 43 games whose spread price happens to be stored
        # are not a random sample of the 134. So the paired number below is
        # computed ONLY over receipts where BOTH legs carry a real price,
        # and the unpaired remainder is reported as what it is.
        both = [k for k in pool
                if payout(k['ml_close']) is not None
                and payout(k['sp_price']) is not None]
        print(f'  paired subset (both legs priced): {len(both)} of {len(pool)}'
              f' — {len(pool) - len(both)} dropped for a missing price')
        if len(both) >= a.min_n:
            pml = Cell(); psp = Cell()
            for k in both:
                pml.add(k['ml_res'], k['ml_close'])
                psp.add(k['sp_res'], k['sp_price'])
            diffs = [b - m for m, b in zip(pml.rets, psp.rets)]
            md = sum(diffs) / len(diffs)
            var = (sum((d - md) ** 2 for d in diffs) / (len(diffs) - 1)
                   if len(diffs) > 1 else 0.0)
            s2 = 200.0 * ((var / len(diffs)) ** 0.5)
            verdict = ('CLEARS 2SE' if abs(100.0 * md) > s2 else 'inside 2SE')
            print(line('  paired ML @ close', pml, a.min_n))
            print(line('  paired SPREAD', psp, a.min_n))
            print(f'  -> reroute moves ROI {100.0 * md:+.2f}pp on the SAME '
                  f'{len(both)} games, 2SE={s2:.2f} -> {verdict}')
        else:
            print(f'  -> NO VERDICT: the paired subset is {len(both)}, '
                  f'under the n={a.min_n} floor. The spread price is missing '
                  f'on too much of this population to answer the question.')
        print()
    return 0


def self_test() -> int:
    checks = []
    # NCAAB close_spread is a home handicap: -6.5 means home lays 6.5.
    checks.append((spread_outcome(True, 80, 70, -6.5) == 'W',
                   'home wins by 10 laying 6.5 -> cover'))
    checks.append((spread_outcome(True, 80, 75, -6.5) == 'L',
                   'home wins by 5 laying 6.5 -> no cover'))
    checks.append((spread_outcome(False, 80, 75, -6.5) == 'W',
                   'away +6.5 losing by 5 -> cover'))
    checks.append((spread_outcome(True, 80, 70, -10.0) == 'P',
                   'home wins by exactly the handicap -> push'))
    checks.append((spread_outcome(False, 80, 70, -10.0) == 'P',
                   'away side of the same game -> push'))
    checks.append((spread_outcome(True, 70, 80, +3.0) == 'L',
                   'home +3 losing by 10 -> no cover'))
    checks.append((spread_outcome(True, 78, 80, +3.0) == 'W',
                   'home +3 losing by 2 -> cover'))
    checks.append((spread_outcome(True, None, 80, -6.5) is None,
                   'missing score -> None, never a silent loss'))
    checks.append((spread_outcome(True, 80, 70, None) is None,
                   'missing handicap -> None'))
    # a push must return the stake: 0 to ROI, in the ROI denominator
    c = Cell(); c.add('P', -150)
    checks.append((c.n_priced == 1 and c.rets == [0.0],
                   'push returns the stake and stays in the denominator'))
    checks.append((c.decided == 0, 'push is out of the hit denominator'))
    # unpriced counted, never defaulted
    c2 = Cell(); c2.add('W', None)
    checks.append((c2.unpriced == 1 and c2.n_priced == 0,
                   'unpriced leg counted and excluded, not assumed -110'))
    # ROI sign sanity at a real price
    c3 = Cell()
    for _ in range(3):
        c3.add('W', -200)
    c3.add('L', -200)
    roi = 100.0 * sum(c3.rets) / c3.n_priced
    checks.append((abs(roi - 12.5) < 1e-9,
                   f'3-1 at -200 is +12.50% ROI, got {roi:+.2f}%'))
    c4 = Cell()
    for _ in range(6):
        c4.add('W', -300)
    for _ in range(4):
        c4.add('L', -300)
    roi4 = 100.0 * sum(c4.rets) / c4.n_priced
    checks.append((roi4 < 0,
                   f'60% at -300 must LOSE money, got {roi4:+.2f}%'))
    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
