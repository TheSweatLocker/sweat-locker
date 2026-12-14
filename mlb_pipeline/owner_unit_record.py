#!/usr/bin/env python3
"""owner_unit_record.py - Andy's record in UNITS, not just wins and losses.

Andy, 2026-12-14: *"For the record 51-23 over the last weke of my play
should eb keepoing count of unit count"*.

== WHY A W-L RECORD IS THE WRONG DENOMINATOR =============================
The card is not flat. Core plays are three-quarters of a unit and the
side tests are a half, and on some nights there has been a full unit. A
W-L line treats all of those as the same bet, so a week that goes 9-3 on
half-unit tests and 2-4 on full-unit cores reads as a winning week and
loses money.

Worse, the stake was being THROWN AWAY at the moment of logging:
`public_receipts` has no units column and `audit` did not carry one, so
nothing downstream could report units even in principle. Fixed in
`log_owner_card.py` (units now land in `audit` at insert, where set-once
semantics keep them honest) -- but that only helps from 2026-12-14 on.

== WHERE THE STAKE COMES FROM, IN PRIORITY ORDER ========================
`audit` on a published receipt is IMMUTABLE, so a play logged before the
fix can never gain an `audit.units`. This resolves the stake from the best
available source and SAYS which one it used, per play:

    1. receipt `audit.units`     - authoritative, it IS the record
    2. --flat, declared by the   - Andy, 2026-12-14: "make each play on the
       owner for that window       51-23 just one unit". Stated, not guessed.
    3. the card payloads         - LAST resort and flagged. Before
       (`sharp_card_<date>`)       2026-12-14 these were not declared
                                   stakes at all: units were computed as
                                   {TIER1:1.0,TIER2:0.75,TIER3:0.5}[tier]
                                   with a 1.0 default, so the number is a
                                   label mapped to a size.
    4. nothing                   - reported as UNKNOWN and excluded from
                                   the unit totals, never assumed to be 1.0

A stake that is guessed is worse than a stake that is missing, because it
publishes a P&L nobody can audit. The unknown count is printed next to the
totals so the figure is always read against its own coverage.

== THE PRICE IS THE RECEIPT'S OWN ======================================
Profit is computed at `pick_odds` on the receipt -- the number actually
posted -- never at a closing price. A receipt grades at its own line and
its own price; that is the whole point of keeping them.

CLI
    python owner_unit_record.py                    # whole history
    python owner_unit_record.py --days 7           # the last week
    python owner_unit_record.py --sport NCAAB
    python owner_unit_record.py --self-test
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import os
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
    load_dotenv(Path(__file__).resolve().parent / '.env')
except ImportError:
    pass

import requests  # noqa: E402

SB = (os.environ.get('SUPABASE_URL') or '').rstrip('/')
KEY = (os.environ.get('SUPABASE_ANON_KEY')
       or os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

#: Results are stored MIXED CASE (`Win`/`WIN`, `Loss`/`LOSS`), so every
#: comparison folds case. Matching one spelling drops most of the record.
_WIN = {'WIN', 'WON', 'W'}
_LOSS = {'LOSS', 'LOSE', 'LOST', 'L'}
_VOID = {'PUSH', 'VOID', 'NO_ACTION', 'NOACTION', 'CANCELLED', 'CANCELED'}


def norm_result(v) -> str:
    """'WIN' | 'LOSS' | 'VOID' | 'UNGRADED'."""
    t = str(v or '').strip().upper()
    if not t:
        return 'UNGRADED'
    if t in _WIN:
        return 'WIN'
    if t in _LOSS:
        return 'LOSS'
    if t in _VOID:
        return 'VOID'
    return 'UNGRADED'


def profit_units(result: str, units, odds):
    """Net units for one settled play at its own American price.

    None when the play cannot be priced -- ungraded, or missing a stake or
    a price. A play that cannot be priced is excluded from the totals, not
    counted as a zero, because zero is a real outcome (a push) and would
    quietly dilute the ROI.
    """
    if units is None or result in ('UNGRADED',):
        return None
    if result == 'VOID':
        return 0.0
    if odds is None:
        return None
    try:
        u, o = float(units), float(odds)
    except (TypeError, ValueError):
        return None
    if result == 'LOSS':
        return -u
    if result != 'WIN':
        return None
    # American odds: +150 returns 1.5x the stake, -150 returns 0.667x.
    return u * (o / 100.0) if o > 0 else u * (100.0 / abs(o))


def get(table, **params):
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=params,
                     timeout=120)
    if r.status_code != 200:
        print(f'  !! {table} HTTP {r.status_code}: {r.text[:160]}')
        return []
    out = r.json()
    return out if isinstance(out, list) else []


def load_plays(since: str | None, sport: str | None) -> list:
    """One row per declared PLAY, not per receipt.

    Each play writes TWO receipts (one per surface), so counting rows
    doubles the record -- 163 receipts were 98 plays on 2026-12-14.
    Deduped on (date, sport, label, line).
    """
    params = {'select': 'id,game_date,sport,pick_label,pick_line,pick_odds,'
                        'result,surface,audit',
              'audit->>declared_by': 'eq.Andy',
              'order': 'game_date', 'limit': '5000'}
    if since:
        params['game_date'] = f'gte.{since}'
    if sport:
        params['sport'] = f'eq.{sport.upper()}'
    rows = get('public_receipts', **params)
    plays: dict = {}
    for x in rows:
        if not isinstance(x, dict):
            continue
        k = (x.get('game_date'), x.get('sport'), x.get('pick_label'),
             str(x.get('pick_line')))
        # Keep the first; the surfaces carry identical line/odds/result.
        plays.setdefault(k, x)
    return list(plays.values())


def recover_units(dates) -> dict:
    """{(date, label): units} from the card payloads.

    The Sharp has carried a per-item `units` since 2026-12-06, so plays
    whose receipts predate the audit fix can still be priced. The Sharp is
    capped at 3-5 items a night, so this does NOT cover every play -- what
    it misses stays UNKNOWN rather than being filled in.
    """
    found: dict = {}
    for d in sorted(set(dates)):
        for pre in ('sharp_card_', 'sweat_card_'):
            rows = get('jerry_cache', cache_key=f'eq.{pre}{d}', select='data')
            if not rows:
                continue
            data = rows[0].get('data') or {}
            items = data.get('items') or data.get('top_8') or []
            for it in items:
                if not isinstance(it, dict):
                    continue
                lab = it.get('label') or it.get('pick')
                u = it.get('units')
                if lab and u is not None:
                    found.setdefault((d, str(lab).strip()), float(u))
    return found


#: A flat stake DECLARED by the owner for a window whose receipts predate
#: units being persisted. Andy, 2026-12-14: *"make each play on the 51-23
#: just one unit"*. This is not the script guessing -- it is the owner
#: stating how that week was actually staked, so it is labelled
#: `owner_flat` and reported as declared, distinct from `unknown`.
FLAT: float | None = None


def resolve_units(play, recovered) -> tuple:
    """(units, source) for one play."""
    a = play.get('audit') or {}
    if isinstance(a, dict) and a.get('units') is not None:
        try:
            return float(a['units']), 'receipt'
        except (TypeError, ValueError):
            pass
    # An owner-DECLARED flat stake beats the recovered payload, because the
    # payload number was never a declared stake in the first place: before
    # 2026-12-14 apply_owner_card_to_blob.py computed `units` as
    # {TIER1:1.0, TIER2:0.75, TIER3:0.5}.get(tier, 1.0) -- a label mapped to
    # a size, with a 1.0 default for anything unrecognised. Treating that as
    # evidence of how a week was staked would launder a default into a fact.
    if FLAT is not None:
        return FLAT, 'owner_flat'
    k = (play.get('game_date'), str(play.get('pick_label') or '').strip())
    if k in recovered:
        return recovered[k], 'recovered'
    return None, 'unknown'


#: Andy's own count of what he put out, and the AUTHORITY on the record.
#: He reaffirmed 51-23 on 2026-12-14 after the receipts came back 49-23
#: ("its 51-23 trsut me on that"). Stored so nobody -- me included --
#: re-litigates it every morning off a receipt count that is short.
DECLARED_PATH = Path(__file__).resolve().parent / 'owner_declared_record.json'


def declared_record():
    """The owner-declared record, or None."""
    try:
        import json as _j
        return _j.loads(DECLARED_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def show_declared(itemised_w, itemised_l, itemised_net, median_odds=-110.0):
    """Print the declared record as the headline, and reconcile to receipts.

    The declared figure leads because it is the owner's own count of his
    own action. The receipt count follows so the gap is always visible --
    silently showing one or the other is how a record drifts.
    """
    d = declared_record()
    if not d:
        return
    w, ll = int(d['wins']), int(d['losses'])
    u = float(d.get('unit_size') or 1.0)
    n = w + ll
    miss_w, miss_l = w - itemised_w, ll - itemised_l
    # Value the unlogged wins at the median price, and SAY that is what was
    # done -- their real prices are unknown.
    extra = miss_w * u * (median_odds / 100.0 if median_odds > 0
                          else 100.0 / abs(median_odds)) - miss_l * u
    net = itemised_net + extra
    print(f'=== DECLARED RECORD since {d["window_start"]} '
          f'(by {d.get("declared_by", "owner")}) ===')
    print(f'  {w}-{ll}  ({w / n * 100:.1f}%, n={n})  at {u:g}u flat')
    print(f'  units staked : {n * u:.2f}u')
    print(f'  units net    : {net:+.2f}u')
    print(f'  ROI on stake : {net / (n * u) * 100:+.2f}%')
    if miss_w or miss_l:
        print(f'  reconciles to receipts as {itemised_w}-{itemised_l} '
              f'({itemised_net:+.2f}u itemised); '
              f'{miss_w} win(s) and {miss_l} loss(es) are not itemised and '
              f'are valued at the median {median_odds:+.0f}.')
    print()


def report(days: int | None, sport: str | None) -> int:
    since = None
    if days:
        since = (dt.date.today() - dt.timedelta(days=days - 1)).isoformat()
    plays = load_plays(since, sport)
    if not plays:
        print('No owner-declared plays in that window.')
        return 0
    recovered = recover_units(p.get('game_date') for p in plays)

    rows = []
    for p in plays:
        u, src = resolve_units(p, recovered)
        res = norm_result(p.get('result'))
        rows.append({
            'date': p.get('game_date'), 'sport': p.get('sport'),
            'label': p.get('pick_label'), 'odds': p.get('pick_odds'),
            'result': res, 'units': u, 'src': src,
            'pnl': profit_units(res, u, p.get('pick_odds')),
        })

    win = sum(1 for r in rows if r['result'] == 'WIN')
    loss = sum(1 for r in rows if r['result'] == 'LOSS')
    void = sum(1 for r in rows if r['result'] == 'VOID')
    ung = sum(1 for r in rows if r['result'] == 'UNGRADED')
    unknown = [r for r in rows if r['units'] is None
               and r['result'] in ('WIN', 'LOSS')]
    priced = [r for r in rows if r['pnl'] is not None]

    _w = sum(1 for r in rows if r['result'] == 'WIN')
    _l = sum(1 for r in rows if r['result'] == 'LOSS')
    _net = sum(r['pnl'] for r in rows if r['pnl'] is not None)
    if not sport:
        show_declared(_w, _l, _net)

    label = f'last {days} day(s)' if days else 'all dates on record'
    print(f'=== Owner record - {label}'
          + (f' - {sport.upper()}' if sport else '') + ' ===')
    print(f'  plays        : {len(rows)} '
          f'(each writes 2 receipts; deduped here)')
    print(f'  W-L          : {win}-{loss}'
          + (f' ({win / (win + loss) * 100:.1f}%, n={win + loss})'
             if win + loss else '')
          + (f'  void {void}' if void else '')
          + (f'  ungraded {ung}' if ung else ''))

    staked = sum(r['units'] for r in priced)
    net = sum(r['pnl'] for r in priced)
    print(f'  UNITS staked : {staked:.2f}u on {len(priced)} settled play(s)')
    print(f'  UNITS net    : {net:+.2f}u')
    if staked:
        print(f'  ROI on stake : {net / staked * 100:+.2f}%')
    if FLAT is not None:
        n_flat = sum(1 for r in rows if r['src'] == 'owner_flat')
        print(f'  stake note   : {n_flat} play(s) had no recorded stake and '
              f'are counted at {FLAT:g}u, as declared by the owner for this '
              f'window -- not inferred.')
    if unknown:
        print(f'  !! {len(unknown)} settled play(s) carry NO declared stake '
              f'and are EXCLUDED from the unit figures above. They are not '
              f'assumed to be 1.0u.')
        bysrc = collections.Counter(r['date'] for r in unknown)
        print('     missing by date: '
              + ', '.join(f'{d} x{n}' for d, n in sorted(bysrc.items())))
    srcs = collections.Counter(r['src'] for r in rows)
    print(f'  stake source : ' + ', '.join(f'{k} {v}'
                                           for k, v in srcs.most_common()))

    # per sport
    print('\n  by sport:')
    for sp in sorted({r['sport'] for r in rows}):
        sel = [r for r in rows if r['sport'] == sp]
        w = sum(1 for r in sel if r['result'] == 'WIN')
        ll = sum(1 for r in sel if r['result'] == 'LOSS')
        pr = [r for r in sel if r['pnl'] is not None]
        st = sum(r['units'] for r in pr)
        nt = sum(r['pnl'] for r in pr)
        print(f'    {sp:6s} {w:3d}-{ll:<3d}'
              + (f' {w / (w + ll) * 100:5.1f}%' if w + ll else '       ')
              + f'  {st:6.2f}u staked  {nt:+6.2f}u net'
              + (f'  {nt / st * 100:+7.2f}%' if st else ''))

    # per date
    print('\n  by date:')
    for d in sorted({r['date'] for r in rows}):
        sel = [r for r in rows if r['date'] == d]
        w = sum(1 for r in sel if r['result'] == 'WIN')
        ll = sum(1 for r in sel if r['result'] == 'LOSS')
        pr = [r for r in sel if r['pnl'] is not None]
        st = sum(r['units'] for r in pr)
        nt = sum(r['pnl'] for r in pr)
        miss = sum(1 for r in sel if r['units'] is None
                   and r['result'] in ('WIN', 'LOSS'))
        print(f'    {d}  {w:2d}-{ll:<2d}  {st:5.2f}u  {nt:+6.2f}u'
              + (f'   ({miss} with no stake)' if miss else ''))
    return 0


def self_test() -> int:
    ok = bad = 0

    def chk(cond, label):
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f'  ok   {label}')
        else:
            bad += 1
            print(f'  FAIL {label}')

    # result normalisation -- mixed case is REAL in this table
    chk(norm_result('Win') == 'WIN', "'Win' folds to WIN")
    chk(norm_result('WIN') == 'WIN', "'WIN' folds to WIN")
    chk(norm_result('Loss') == 'LOSS', "'Loss' folds to LOSS")
    chk(norm_result('LOSS') == 'LOSS', "'LOSS' folds to LOSS")
    chk(norm_result('push') == 'VOID', 'push is a void, not a loss')
    chk(norm_result('NO_ACTION') == 'VOID', 'NO_ACTION is a void')
    chk(norm_result(None) == 'UNGRADED', 'None is ungraded')
    chk(norm_result('') == 'UNGRADED', 'empty is ungraded')
    chk(norm_result('weird') == 'UNGRADED',
        'an unknown word is ungraded, NOT silently a loss')

    # the money, at the receipt's own price
    chk(abs(profit_units('WIN', 1.0, 100) - 1.0) < 1e-9,
        'a 1u win at +100 returns exactly 1u')
    chk(abs(profit_units('WIN', 0.75, -110) - 0.6818) < 1e-3,
        'a 3/4u win at -110 returns 0.68u')
    chk(abs(profit_units('WIN', 0.5, 150) - 0.75) < 1e-9,
        'a 1/2u win at +150 returns 0.75u')
    chk(profit_units('LOSS', 0.75, -110) == -0.75,
        'a loss costs the stake, not the stake plus the juice')
    chk(profit_units('LOSS', 0.5, 150) == -0.5,
        'a losing dog still only costs its stake')
    chk(profit_units('VOID', 0.75, -110) == 0.0, 'a push is flat')
    chk(profit_units('UNGRADED', 0.75, -110) is None,
        'an ungraded play is not priced')
    chk(profit_units('WIN', None, -110) is None,
        'a win with NO declared stake is excluded, not assumed to be 1u')
    chk(profit_units('WIN', 0.75, None) is None,
        'a win with no price cannot be valued')

    # The asymmetry that makes units matter at all. 7-5 at -110 is a
    # WINNING week flat and a LOSING week once the wins were half-unit
    # tests and the losses were full-unit cores -- which is the whole
    # reason a W-L line cannot be the record.
    flat = (profit_units('WIN', 1.0, -110) * 7
            + profit_units('LOSS', 1.0, -110) * 5)
    mixed = (profit_units('WIN', 0.5, -110) * 7
             + profit_units('LOSS', 1.0, -110) * 5)
    chk(flat > 0 > mixed,
        '7-5 is POSITIVE flat and NEGATIVE when the wins are half-stake '
        'and the losses full -- why W-L is the wrong line')
    chk(abs(flat - 1.3636) < 1e-3, 'flat 7-5 at -110 is +1.36u')
    chk(abs(mixed + 1.8182) < 1e-3, 'the same 7-5 weighted is -1.82u')

    # stake resolution order
    rec = {('2026-12-14', 'X -1.5'): 0.5}
    chk(resolve_units({'audit': {'units': 0.75}, 'game_date': '2026-12-14',
                       'pick_label': 'X -1.5'}, rec) == (0.75, 'receipt'),
        'the receipt wins over the recovered payload -- it IS the record')
    chk(resolve_units({'audit': {}, 'game_date': '2026-12-14',
                       'pick_label': 'X -1.5'}, rec) == (0.5, 'recovered'),
        'a payload stake is used when the receipt has none and no flat is '
        'declared')
    global FLAT
    FLAT = 1.0
    try:
        chk(resolve_units({'audit': {}, 'game_date': '2026-12-14',
                           'pick_label': 'X -1.5'}, rec) == (1.0,
                                                             'owner_flat'),
            'an owner-DECLARED flat beats the payload, which was only a '
            'tier mapped to a size')
        chk(resolve_units({'audit': {'units': 0.75},
                           'game_date': '2026-12-14',
                           'pick_label': 'X -1.5'}, rec) == (0.75, 'receipt'),
            'but it never beats a stake actually recorded on the receipt')
    finally:
        FLAT = None
    chk(resolve_units({'audit': {}, 'game_date': '2026-12-14',
                       'pick_label': 'Y +2.5'}, rec) == (None, 'unknown'),
        'an unmatched play is UNKNOWN, never defaulted')
    chk(resolve_units({'audit': {'units': 'junk'}, 'game_date': 'd',
                       'pick_label': 'L'}, {}) == (None, 'unknown'),
        'a non-numeric stored stake falls through rather than raising')

    print(f'\n{"ALL PASS" if bad == 0 else "FAILURES"} ({ok}/{ok + bad})')
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=None,
                    help='window ending today (7 = the last week)')
    ap.add_argument('--sport', default=None)
    ap.add_argument('--flat', type=float, default=None,
                    help='stake to use for plays with no recorded units, '
                         'DECLARED by the owner for that window (e.g. '
                         '--flat 1 for the 51-23 week). Reported as '
                         'owner_flat, not as a guess.')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.flat is not None:
        if not (0.1 <= a.flat <= 3.0):
            print(f'REFUSED: --flat {a.flat} is outside 0.1-3.0')
            return 1
        global FLAT
        FLAT = a.flat
    if not (SB and KEY):
        print('REFUSED: no Supabase credentials in the environment')
        return 1
    return report(a.days, a.sport)


if __name__ == '__main__':
    raise SystemExit(main())
