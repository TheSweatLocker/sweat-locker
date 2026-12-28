# -*- coding: utf-8 -*-
"""Audit stored closing prices per season: coverage AND plausibility.

== WHY THIS EXISTS (2026-11-27) =========================================
Shipped beside the 2025-26 NCAAB closing-odds backfill. That run writes
~5,000 rows of market data into the exact columns grading compares against,
so it needs a check that is not "the script said it patched N rows".

Three questions, and coverage alone answers only the first:

  1. IS IT THERE? Per season, how many games carry a spread, a total, a
     moneyline pair, and a graded ATS/total result. This is the table that
     turned "NCAAB matchup history has no edge" into "97% of its eligible
     games sit in a season with no stored market" -- the whole 2025-26
     season was 0/5,521 on every price column while the registry quietly
     tiered NCAAB signals as if three seasons had been measured.

  2. IS IT COHERENT? A filled column is not necessarily a price. This repo
     has shipped on a stored value that could not be bet -- NHL
     close_puckline holding MONEYLINE prices (-290..+240) when a puck line
     is always +/-1.5. So every moneyline pair is scored by OVERROUND --
     implied(home) + implied(away). A real book sits near 1.02-1.08. Below
     1.00 is an arb nobody posted; far above it is a stale or mismatched
     pair.

     VALIDATE A PRICE BY ITS OVERROUND, NOT BY ITS SIGN OR ITS SIZE. Both
     of today's first guesses were wrong, and the overround settled both:

       * Two NEGATIVE moneylines are normal on a pickem -- -109/-110 sums
         to 1.045. I called 238 such NCAAB rows "an impossible market pair"
         from the sign alone.
       * An EXTREME price is not a placeholder. 452 NCAAB rows carry
         moneylines past +/-5000, out to -100000/+3300, and I called them
         placeholders. All 452 have a coherent overround (1.01-1.06), sit
         on a mean 26.6-point closing spread, and the favourite won 450 of
         452. They are real prices for real mismatches.

     That second one matters for weighting, not just for labelling.
     Dropping those rows from a breakeven BAR would remove precisely the
     prices a favourite signal cannot beat, flattering every such signal --
     cherry-picking in the exact direction that manufactures edge
     ([[feedback_the_bar_is_never_the_price_the_signal_fires_at]],
     [[feedback_a_juice_band_cannot_catch_a_market_error]]). So this audit
     reports them as EXTREME and does not count them against the sport, and
     refit_signal_registry deliberately keeps them in the bar.

  3. CAN IT BE PRICED? This section used to probe the RESULTS table, find no
     price column, and conclude "NONE. NCAAB stores the LINE and never the
     PRICE". That was a claim about a SPORT drawn from the wrong TABLE. The
     prices are real and live on <sport>_game_context. Measured 2026-12-28:

       sport   spread price / settled   trailing 30d   median
       NCAAB       923 / 1938  (47.6%)     88.8%        -105
       NBA         474 /  543  (87.3%)     99.5%        -110
       NHL         581 /  669  (86.8%)    100.0%    puck line, no baseline
       NFL          31 /  239  (13.0%)     43.7%        -110
       NCAAF        22 /  910  ( 2.4%)     24.7%        -105

     NCAAB's median is -105, CHEAPER than the -110 every NCAAB spread claim
     has been stated against -- so the assumption was understating the
     sport, not flattering it.

     BOTH numbers are reported because a late START looks exactly like a
     broken PULLER. Price capture began in December: NCAAB went Nov 4.2% ->
     Dec 93.7%, NCAAF and NFL were flat 0% Aug-Nov. So the lifetime figure
     answers "can I backtest the season priced?" and the trailing one answers
     "is it capturing now?", and one number cannot do both. They are
     independent conditions, not alternatives -- NFL at 13.0% lifetime and
     43.7% trailing is a late start AND an incomplete capture today.

     The historical half is NOT recoverable. Measured 2026-12-28 against
     every store we keep: line_snapshot.odds_pick is populated on market='ml'
     only (rl 16,807 rows / 0 priced, total 17,800 / 0);
     public_splits_archive.current_odds is 0% across all 272k rows; and
     line_history -- which IS fully priced and is what
     fill_ctx_close_from_line_history.py reads -- only reaches back 15 days,
     covering 5 of the 1,316 unpriced NCAAB games.

     The two families do not share a game_id in every sport, so the join is
     declared per sport: NBA/NHL/NCAAF direct, NFL via its results_game_id
     bridge, NCAAB composed as <sport>_<YYYYMMDD>_<away>_<home> with spaces
     as underscores. A broken join makes every count read "0 of 0 (n/a)",
     so the resolved count is asserted non-zero and exits 1 if it is not
     ([[feedback_an_empty_groupby_beside_a_zero_finding_is_the_tell]]).

     Pricing a signal at the bar it actually fires at is the whole point
     ([[feedback_ncaab_engine_weights_a_favourite_detector]],
     [[feedback_the_bar_is_never_the_price_the_signal_fires_at]]).

Paging is KEYSET on game_id ([[feedback_offset_paging_on_a_nonunique_key_fabricates]],
[[feedback_deep_offset_paging_times_out]]).

Exit 1 if any season has prices but more than --max-bad-pct of its
moneyline pairs implausible. A season with NO prices exits 0 with a loud
note -- that is a coverage gap to fix, not a corruption to block on.

    python audit_market_price_coverage.py --sport NCAAB
    python audit_market_price_coverage.py --sport NHL --verbose
"""
from __future__ import annotations

import argparse
import collections
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for _line in _env.read_text().split('\n'):
        if '=' in _line and not _line.startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ.get('SUPABASE_URL') or ''
KEY = os.environ.get('SUPABASE_KEY') or ''
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

# ══ 2026-12-28 · THIS AUDIT RAN ON ONE SPORT OF FIVE ══
# Every entry below used to be just {table, line}, and the select was built
# with a hardcoded `home_ml_close,away_ml_close,season`. Only NCAAB's results
# table has those names, so NBA/NFL/NCAAF 400'd with 42703 on home_ml_close
# and NHL 400'd on `season` -- all four printed "read failed" and returned 2.
# The detector that exists to prove a price is trustworthy was itself dead on
# 80% of the board, and a `return 2` reads like a config problem, not a bug.
#
# `ml` is a FALLBACK CHAIN, not a name. ncaab_game_results carries BOTH
# spellings -- close_home_ml at 0/2348 and home_ml_close at 1998/2348 -- so a
# single name is a coin flip per sport. Measured 2026-12-28:
#
#   table                 close_*_ml   *_ml_close
#   ncaab_game_results         0          1998     <- canonical is *_ml_close
#   nba_game_results         492       (absent)
#   nhl_game_results         626       (absent)
#   nfl_game_results         278       (absent)
#   ncaaf_game_results       934       (absent)
#
# `season` is absent on nhl_game_results only; derive it from game_date there.
# `juice_table`/`join` exist because the spread and total PRICES are not on
# the results table at all -- see the SPREAD/TOTAL JUICE section.
SPORTS = {
    'NCAAB': {'table': 'ncaab_game_results', 'line': 'close_spread',
              'ml': (('home_ml_close', 'away_ml_close'),
                     ('close_home_ml', 'close_away_ml')),
              'season': True,
              'juice_table': 'ncaab_game_context', 'join': 'compose'},
    'NBA': {'table': 'nba_game_results', 'line': 'close_spread',
            'ml': (('close_home_ml', 'close_away_ml'),
                   ('home_ml_close', 'away_ml_close')),
            'season': True,
            'juice_table': 'nba_game_context', 'join': 'direct'},
    'NHL': {'table': 'nhl_game_results', 'line': 'close_puckline',
            'ml': (('close_home_ml', 'close_away_ml'),
                   ('home_ml_close', 'away_ml_close')),
            'season': False,
            'juice_table': 'nhl_game_context', 'join': 'direct'},
    'NFL': {'table': 'nfl_game_results', 'line': 'close_spread',
            'ml': (('close_home_ml', 'close_away_ml'),
                   ('home_ml_close', 'away_ml_close')),
            'season': True,
            'juice_table': 'nfl_game_context', 'join': 'bridge'},
    'NCAAF': {'table': 'ncaaf_game_results', 'line': 'close_spread',
              'ml': (('close_home_ml', 'close_away_ml'),
                     ('home_ml_close', 'away_ml_close')),
              'season': True,
              'juice_table': 'ncaaf_game_context', 'join': 'direct'},
}

# The spread/total price columns, which live on the CONTEXT table. NHL's
# spread is a puck line and is named for it; it carries both spellings, so
# probe in order and take the first that a SELECT returns.
JUICE_COLS = (('close_spread_home_price', 'close_spread_away_price'),
              ('close_puckline_home_price', 'close_puckline_away_price'))
TOTAL_JUICE = ('close_total_over_price', 'close_total_under_price')


def derive_season(game_date: str) -> str:
    """Season label for a sport whose results table has no season column."""
    try:
        y, m = int(game_date[:4]), int(game_date[5:7])
    except (TypeError, ValueError, IndexError):
        return '(none)'
    return f'{y}-{str(y + 1)[2:]}' if m >= 8 else f'{y - 1}-{str(y)[2:]}'

# A book's two-way moneyline. Outside this, the pair was not posted.
OV_LO, OV_HI = 1.00, 1.15
ML_ABS_MAX = 5000


def implied(odds):
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if o == 0 or -100 < o < 100:
        return None
    return (-o / (-o + 100.0)) if o < 0 else (100.0 / (o + 100.0))


def pct_of(n: int, d: int) -> str:
    return f'{100.0 * n / d:.1f}%' if d else 'n/a'


def live_columns(table: str):
    """The table's real column names, or None. Never trust a hardcoded map."""
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, timeout=30,
                     params={'select': '*', 'limit': 1})
    if r.status_code != 200:
        return None
    body = r.json()
    return set(body[0].keys()) if body else set()


def keyset(table: str, select: str, chunk: int = 1000) -> list:
    out, last = [], ''
    while True:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, timeout=120,
                         params={'select': select, 'order': 'game_id.asc',
                                 'limit': chunk, 'game_id': f'gt.{last}'})
        if r.status_code not in (200, 206):
            raise RuntimeError(f'{table} {r.status_code}: {r.text[:300]}')
        b = r.json()
        if not isinstance(b, list) or not b:
            break
        out += b
        if len(b) < chunk:
            break
        last = b[-1]['game_id']
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default='NCAAB', choices=sorted(SPORTS))
    ap.add_argument('--max-bad-pct', type=float, default=5.0,
                    help='fail if >this %% of a priced season is implausible')
    ap.add_argument('--verbose', action='store_true',
                    help='print example implausible rows')
    a = ap.parse_args()

    if not SB or not KEY:
        print('! SUPABASE_URL / SUPABASE_KEY not set')
        return 2

    cfg = SPORTS[a.sport]
    line_col = cfg['line']

    # Read the live column list before naming anything. Guessing is what
    # killed four of five sports here: a name that does not exist 400s the
    # WHOLE select, so one wrong column reports the sport as unreadable.
    live = live_columns(cfg['table'])
    if live is None:
        print(f'! could not read {cfg["table"]} at all')
        return 2

    ml_home = ml_away = None
    for cand_h, cand_a in cfg['ml']:
        if cand_h in live and cand_a in live:
            ml_home, ml_away = cand_h, cand_a
            break
    if not ml_home:
        print(f'! {cfg["table"]} has none of the known moneyline spellings: '
              f'{cfg["ml"]}')
        return 2

    has_season = 'season' in live
    want = ['game_id', 'game_date', 'home_team', 'away_team', 'home_score',
            line_col, 'close_total', ml_home, ml_away,
            'spread_result', 'total_result']
    if has_season:
        want.insert(2, 'season')
    missing = [c for c in want if c not in live]
    if missing:
        print(f'! {cfg["table"]} is missing declared columns: {missing}')
        return 2

    try:
        rows = keyset(cfg['table'], ','.join(want))
    except RuntimeError as e:
        print(f'! read failed on {cfg["table"]}:\n  {e}')
        return 2

    print('=' * 86)
    print(f'MARKET PRICE COVERAGE AND PLAUSIBILITY   {a.sport}   '
          f'{cfg["table"]}')
    print('=' * 86)
    print(f'\n{len(rows)} rows (keyset on game_id)')

    per = collections.defaultdict(lambda: collections.Counter())
    bad_examples = collections.defaultdict(list)
    ov_all = []
    for r in rows:
        s = (str(r.get('season')) if has_season and r.get('season')
             else derive_season(r.get('game_date') or ''))
        d = per[s]
        d['rows'] += 1
        if r.get('home_score') is None:
            d['unsettled'] += 1
            continue
        d['settled'] += 1
        if r.get(line_col) is not None:
            d['line'] += 1
        if r.get('close_total') is not None:
            d['total_line'] += 1
        if r.get('spread_result'):
            d['ats_graded'] += 1
        if r.get('total_result'):
            d['tot_graded'] += 1
        h, aw = r.get(ml_home), r.get(ml_away)
        if h is None or aw is None:
            continue
        d['ml_pair'] += 1
        ih, ia = implied(h), implied(aw)
        why = None
        if ih is None or ia is None:
            why = 'unparseable / inside +-100'
        else:
            ov = ih + ia
            ov_all.append(ov)
            if ov < OV_LO:
                why = f'overround {ov:.3f} < {OV_LO} (an arb nobody posted)'
            elif ov > OV_HI:
                why = f'overround {ov:.3f} > {OV_HI}'
        if why:
            d['ml_bad'] += 1
            if len(bad_examples[s]) < 4:
                bad_examples[s].append((r, why))
        else:
            d['ml_ok'] += 1
            # Real, coherent, and far outside a bettable stake. Counted so
            # a unit-ROI calculation can exclude them KNOWINGLY, never as
            # a data-quality reject.
            try:
                if (abs(float(h)) > ML_ABS_MAX
                        or abs(float(aw)) > ML_ABS_MAX):
                    d['ml_extreme'] += 1
            except (TypeError, ValueError):
                pass

    hdr = (f'  {"season":10s} {"settled":>8s} {"line":>7s} {"total":>7s} '
           f'{"ATS":>7s} {"totG":>7s} {"MLpair":>7s} {"MLok":>7s} '
           f'{"MLbad":>6s} {"extreme":>8s}')
    print('\n' + hdr)
    print('  ' + '-' * (len(hdr) - 2))
    rc = 0
    for s in sorted(per):
        d = per[s]
        print(f'  {s:10s} {d["settled"]:8d} {d["line"]:7d} '
              f'{d["total_line"]:7d} {d["ats_graded"]:7d} '
              f'{d["tot_graded"]:7d} {d["ml_pair"]:7d} {d["ml_ok"]:7d} '
              f'{d["ml_bad"]:6d} {d["ml_extreme"]:8d}')
        if d['settled'] and not (d['line'] or d['ml_pair']):
            print(f'      !! NO STORED MARKET AT ALL in {s} '
                  f'({d["settled"]} settled games). Nothing in this season '
                  f'can be graded against a close.')
            print('         Recover with backfill_historical_closing_odds.py '
                  f'--sport {a.sport}')
        if d['ml_pair']:
            pct = 100.0 * d['ml_bad'] / d['ml_pair']
            if pct > a.max_bad_pct:
                print(f'      !! {d["ml_bad"]} of {d["ml_pair"]} moneyline '
                      f'pairs implausible ({pct:.1f}%) -- over the '
                      f'{a.max_bad_pct}% bar')
                rc = 1
            elif d['ml_bad']:
                print(f'      ~  {d["ml_bad"]} of {d["ml_pair"]} implausible '
                      f'({pct:.1f}%), under the bar')
            if d['ml_extreme']:
                print(f'      i  {d["ml_extreme"]} pair(s) past '
                      f'+/-{ML_ABS_MAX} -- REAL prices on big mismatches, '
                      f'not rejects. Keep them in a\n         breakeven '
                      f'bar; exclude them from unit ROI only, and say so.')
            if a.verbose:
                for r, why in bad_examples[s]:
                    print(f'         {r["game_date"]} '
                          f'{str(r["away_team"])[:18]:18s} @ '
                          f'{str(r["home_team"])[:18]:18s} '
                          f'{r[ml_home]}/{r[ml_away]}  {why}')

    if ov_all:
        ov_all.sort()
        n = len(ov_all)
        print(f'\nOVERROUND on {n} plausible pairs  '
              f'(a real book sits ~1.02-1.08)')
        for lab, idx in (('p05', n // 20), ('median', n // 2),
                         ('p95', min(n - 1, 19 * n // 20))):
            print(f'    {lab:7s} {ov_all[idx]:.4f}')

    # The juice question, separate from the line question.
    # ══ 2026-12-28 · "NCAAB NEVER STORES THE PRICE" WAS THE WRONG TABLE ══
    # This block used to probe cfg['table'] -- the RESULTS table -- for a
    # column matching juice/vig/price, find none, and print "NONE. NCAAB
    # stores the LINE and never the PRICE". The spread and total prices are
    # real and they live on the CONTEXT table, under close_spread_*_price and
    # close_total_*_price. Measured 2026-12-28: ncaab_game_context carries 938
    # spread prices and 939 total prices, of which 923 join to an ATS-graded
    # result -- range -120..+115, MEDIAN -105.
    #
    # The false "NONE" is what licensed every NCAAB spread claim to be stated
    # against an assumed -110, and -105 is the cheaper number, so the
    # assumption was understating the sport's spread results, not flattering
    # them. A conclusion about a SPORT drawn from one TABLE is the trap this
    # repo already names: measure the feature at its writer.
    print('\nSPREAD / TOTAL JUICE')
    jt = cfg['juice_table']
    jlive = live_columns(jt)
    if jlive is None:
        print(f'    ! could not read {jt}')
        print('\n' + '=' * 86)
        return rc

    # ══ PROBE ORDER MATTERS WHERE BOTH SPELLINGS EXIST ══
    # nhl_game_context carries close_spread_*_price AND close_puckline_*_price.
    # Probing spread-first reported NHL at 2 of 669 (0.3%) while the puck line
    # -- the only spread NHL actually has -- sat at 588 rows right beside it.
    # The sport's declared `line` column settles which is canonical, so the
    # order is derived from it rather than from a second hand-kept list.
    order = (JUICE_COLS[::-1] if cfg['line'] == 'close_puckline'
             else JUICE_COLS)
    sp_h = sp_a = None
    for cand_h, cand_a in order:
        if cand_h in jlive and cand_a in jlive:
            sp_h, sp_a = cand_h, cand_a
            break
    # A second spelling that also exists is a duplicate column; say how full
    # it is so a near-empty one is never mistaken for the sport's coverage.
    sibling = next((h for h, _ in order if h in jlive and h != sp_h), None)
    tot_o, tot_u = TOTAL_JUICE
    has_tot = tot_o in jlive and tot_u in jlive
    if not sp_h and not has_tot:
        print(f'    NONE on {jt}. {a.sport} stores the LINE and never the '
              f'PRICE, so no spread or\n    total signal here can be priced '
              f'at the bar it actually fires at -- a rate\n    against a -110 '
              f'assumption is the most that can be claimed.')
        print('\n' + '=' * 86)
        return rc

    jsel = ['game_id', 'game_date', 'home_team', 'away_team']
    if cfg['join'] == 'bridge':
        jsel.append('results_game_id')
    if sp_h:
        jsel += [sp_h, sp_a]
    if sibling:
        jsel.append(sibling)
    if has_tot:
        jsel += [tot_o, tot_u]
    try:
        jrows = keyset(jt, ','.join(jsel))
    except RuntimeError as e:
        print(f'    ! read failed on {jt}: {e}')
        print('\n' + '=' * 86)
        return rc

    # Resolve each context row to its results key. Three key strategies
    # because the two families do not share an id in every sport (measured
    # 2026-12-28: NBA/NHL/NCAAF share it, NFL bridges, NCAAB composes).
    def to_results_key(cr):
        j = cfg['join']
        if j == 'direct':
            return cr['game_id']
        if j == 'bridge':
            return cr.get('results_game_id')
        und = lambda s: str(s).replace(' ', '_')          # noqa: E731
        d = str(cr.get('game_date') or '').replace('-', '')
        return (f'{a.sport.lower()}_{d}_{und(cr.get("away_team"))}'
                f'_{und(cr.get("home_team"))}')

    graded = {r['game_id']: r for r in rows
              if r.get('home_score') is not None}
    n_join = n_sp = n_tot = n_sib = 0
    sp_vals = []
    for cr in jrows:
        k = to_results_key(cr)
        if k not in graded:
            continue
        n_join += 1
        if sp_h and cr.get(sp_h) is not None:
            n_sp += 1
            sp_vals.append(cr[sp_h])
        if has_tot and cr.get(tot_o) is not None:
            n_tot += 1
        if sibling and cr.get(sibling) is not None:
            n_sib += 1

    print(f'    source: {jt}  (join: {cfg["join"]})')
    print(f'    context rows {len(jrows)}, resolving to a settled result: '
          f'{n_join}')
    # ══ ASSERT THE MATCH COUNT, NOT JUST THE FINDING ══
    # With a broken join every count below is "0 of 0 (n/a)", which reads as
    # "no prices stored" rather than "the join failed" -- the same vacuous
    # zero that an empty group-by produces
    # ([[feedback_an_empty_groupby_beside_a_zero_finding_is_the_tell]]).
    # Verified by mutation 2026-12-28: flipping NCAAB's join from compose to
    # direct takes 1938 -> 0, and without this line the output still looked
    # like an ordinary coverage report.
    if jrows and not n_join:
        print(f'    !! {len(jrows)} context rows and NONE resolved to a '
              f'settled result. The join is\n       broken, not the '
              f'coverage -- every count below is vacuous.')
        rc = 1
    if sp_h:
        print(f'    spread price ({sp_h}): {n_sp} of {n_join} settled '
              f'({pct_of(n_sp, n_join)})')
    else:
        print('    spread price: no such column on this sport')
    if has_tot:
        print(f'    total  price ({tot_o}): {n_tot} of {n_join} settled '
              f'({pct_of(n_tot, n_join)})')
    if sp_vals:
        sp_vals.sort()
        m = sp_vals[len(sp_vals) // 2]
        print(f'    spread price range {sp_vals[0]}..{sp_vals[-1]}, '
              f'median {m}')
        # The -110 comparison is only meaningful for a POINT SPREAD, which
        # sits near pick'em and carries its handicap in the line. A puck line
        # is always +/-1.5, so its price carries the handicap instead and
        # ranges -280..+228: calling +120 "cheaper than -110" compares a
        # handicap to a vig. Same trap as grading an ML label at a spread
        # price ([[feedback_a_label_is_not_a_market]]).
        if cfg['line'] == 'close_puckline':
            print('    i  puck line is always +/-1.5, so this price carries '
                  'the handicap, not just\n       vig. There is no -110 '
                  'baseline to compare it against.')
        elif m > -110:
            print(f'    i  median {m} is CHEAPER than the -110 assumption -- '
                  f'assuming -110 on\n       this sport understates its '
                  f'spread results.')
    if sibling:
        print(f'    i  duplicate column {sibling} also exists on this table: '
              f'{n_sib} of {n_join}\n       ({pct_of(n_sib, n_join)}). The '
              f'canonical one for this sport is {sp_h}.')
    # ══ A START DATE LOOKS EXACTLY LIKE A BROKEN PIPELINE ══
    # Season-wide, NCAAF spread price reads 2.4% and NFL 13.0%, which invites
    # "the puller is broken". It is not: price capture began in DECEMBER.
    # Measured 2026-12-28, spread price by month --
    #   NCAAB  Nov 4.2%  -> Dec 93.7%  -> last 14d 97.0%
    #   NCAAF  Aug-Nov 0% -> Dec 70.6% -> last 14d 80.7%
    #   NFL    Aug-Nov 0% -> Dec 53.2% -> last 14d 72.3%
    #   NBA    Oct 54.8%  -> Nov 99.5% -> last 14d 88.2%
    # So the lifetime number answers "can I backtest the whole season priced?"
    # (no) and the trailing number answers "is the pipeline capturing now?"
    # (yes). One number cannot do both, and reporting only the lifetime one is
    # what made me call a history gap a contamination bug at the top of this
    # session ([[feedback_a_capped_unordered_scan_drops_the_newest_rows]] is
    # the same shape: a lifetime figure hiding the state of the recent window).
    if sp_h and n_join:
        recent_cut = (datetime.now(timezone.utc) - timedelta(days=30)).date()
        rec = [cr for cr in jrows
               if str(cr.get('game_date') or '') >= str(recent_cut)
               and to_results_key(cr) in graded]
        rec_p = sum(1 for cr in rec if cr.get(sp_h) is not None)
        print(f'    trailing 30d: {rec_p} of {len(rec)} settled '
              f'({pct_of(rec_p, len(rec))})  <- is the pipeline capturing NOW')
        if len(rec) >= 20:
            life = 100.0 * n_sp / n_join
            now = 100.0 * rec_p / len(rec)
            # These two are INDEPENDENT, not alternatives. NFL reads lifetime
            # 13.0% / trailing 43.7% and NCAAF 2.4% / 24.7%: both are a late
            # start AND an incomplete capture today. An elif here printed
            # "not a broken puller" over a 24.7% live rate and suppressed the
            # warning that mattered.
            if now - life > 20:
                print(f'    i  lifetime {life:.1f}% vs trailing {now:.1f}% -- '
                      f'a HISTORY gap too (capture started\n       late). '
                      f'Season-wide priced backtests are not available here '
                      f'and no store\n       we keep can fill the back half.')
            if now < 70:
                print(f'    !! trailing 30d is only {now:.1f}% -- price is '
                      f'NOT being captured on most\n       games right now. '
                      f'Worth chasing regardless of the lifetime figure.')

    if n_join and n_sp == 0:
        print('    !! column exists and is empty on every settled game. That '
              'is a coverage\n       gap to fill, not a reason to assume '
              '-110 silently.')

    print('\n' + '=' * 86)
    return rc


if __name__ == '__main__':
    sys.exit(main())
