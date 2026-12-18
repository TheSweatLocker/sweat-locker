#!/usr/bin/env python3
"""A UFC pass carries the model's take, and that take never becomes a bet.

== 2026-12-17 · WHAT WAS MEASURED ========================================
ANDY: "I can't stress enough of training the engine/jerry reads to have a
take on every game ... something has to give, every day its excuses on why
it can't be done."

113 of 153 UFC reads (73.9%) were `call_market='pass'` with `call_side`
NULL -- and **113 of 113 carried `model_pick_side`, `win_probability_pct`
and a conviction in the snapshot written beside them**, 103 of 113 a price
too. The call_text even named the fighter. `ev_tier` was SKIP on every one,
so the pass was an EV/price judgement, not an absence of a view. The
direction was in the row and the surface showed nothing.

WHICH SIDE, graded on ufc_fight_results for settled passed fights:

    model_pick_side      35-35   50.0%   n=70
    ev_recommended_side  23-35   39.7%   n=58

Only post-2026-07 results count: every row before that is winner='a' (1,198
of them), a backfill orientation artifact. So the read carries the WIN-
PROBABILITY model's pick, and 50.0% is a coin flip that must never reach a
betting surface -- which is the half this file mostly exists to pin, since
`backfill_public_receipts` skips ONLY `call_market='pass'` and would
otherwise have started cutting 113 receipts.

    python test_ufc_pass_still_has_a_take.py
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

FAILS = []


def chk(cond, label):
    print(f'  {"ok  " if cond else "FAIL"} {label}')
    if not cond:
        FAILS.append(label)


def _src(n):
    return io.open(Path(__file__).parent / n, encoding='utf-8').read()


def _body(n):
    """Source with comment lines stripped -- a gate named only in a comment
    is how `_unactionable` sat unread for six weeks."""
    return '\n'.join(ln for ln in _src(n).splitlines()
                     if not ln.lstrip().startswith('#'))


def test_synthesis():
    print('\n== the pass keeps the model\'s direction ==')
    import generate_ufc_fight_synthesis as S

    sent = {}

    class _R:
        status_code = 201
        text = ''

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.clear()
        sent.update(json or {})
        return _R()

    _orig = S.requests.post
    S.requests.post = fake_post
    try:
        fight = {'event_date': '2026-12-20', 'fight_order': 3,
                 'recommended_side': 'A',
                 'odds_a_median': 1.55, 'odds_b_median': 2.6,
                 'odds_a_best': 1.6, 'odds_b_best': 2.7}
        struct = {'model_pick_side': 'B', 'model_pick_fighter': 'Jane Doe',
                  'win_probability_pct': 57.4, 'ev_tier': 'SKIP',
                  'ev_recommended_side': 'A',
                  'fighter_a': 'John Roe', 'fighter_b': 'Jane Doe'}
        parsed = {'call_verdict': 'PASS', 'conviction': 21,
                  'call_text': 'Pass', 'short_read': 'Pass - EV insufficient.'}
        S.upsert_read(fight, parsed, struct)

        chk(sent.get('call_market') == 'fight',
            f"a PASS verdict publishes a market, not 'pass'; got "
            f"{sent.get('call_market')!r}")
        chk(sent.get('call_side') == 'B',
            'and the side is the WIN-PROBABILITY model pick (B), not the EV '
            f"layer's (A) which grades 39.7% vs 50.0%; got "
            f"{sent.get('call_side')!r}")
        chk('Jane Doe' in str(sent.get('call_text')),
            f'the text names the fighter; got {sent.get("call_text")!r}')
        chk(sent.get('conviction') == 21,
            'the conviction stays the model\'s own -- thin is the honest '
            f'signal, not something to inflate; got {sent.get("conviction")}')
        chk('insufficient' not in str(sent.get('short_read')).lower(),
            'prose that argued for a pass is rewritten, as the NFL and '
            f'NCAAB promoters already do; got {sent.get("short_read")!r}')
        snap = sent.get('input_snapshot') or {}
        chk(snap.get('_floor_read') is True and snap.get('_floor_read_why'),
            'and it is marked a floor read, with a reason')
        chk(snap.get('model_pick_side') == 'B',
            'the original snapshot survives the marker')
        # priced off the side we publish, not the model's other side
        chk(sent.get('price_american') is not None,
            'a floor read is still priced, so its shadow record can be ROI')

        # a BACK verdict is untouched and carries NO floor marker
        sent.clear()
        S.upsert_read(fight, {'call_verdict': 'BACK', 'conviction': 68,
                              'call_text': 'John Roe', 'short_read': 'x' * 80},
                      dict(struct))
        chk(sent.get('call_market') == 'fight' and sent.get('call_side') == 'A',
            'BACK still takes recommended_side')
        chk(not (sent.get('input_snapshot') or {}).get('_floor_read'),
            'and a real BACK is NOT marked a floor read')

        # no model side -> still a genuine pass, nothing invented
        sent.clear()
        S.upsert_read(fight, {'call_verdict': 'PASS', 'conviction': 10,
                              'call_text': 'Pass'},
                      {'ev_tier': 'SKIP'})
        chk(sent.get('call_market') == 'pass' and sent.get('call_side') is None,
            'with no model_pick_side there is nothing to show, and nothing '
            'is invented')
    finally:
        S.requests.post = _orig


def test_gates():
    print('\n== and it never reaches a betting surface ==')
    rb = _body('backfill_public_receipts.py')
    chk('_floor_read' in _src('backfill_public_receipts.py'),
        'the receipt builder SELECTS the marker')
    chk(re.search(r"row\.get\('floor_read'\)", rb),
        'and READS it -- without this the 113 passes would start cutting '
        'receipts, because the skip beside it tests only call_market==pass')
    chk("if market == 'pass':" in rb,
        'the original pass skip is still there, not replaced')

    sc = _body('generate_sharp_card.py')
    chk(re.search(r"_floor_read'\)\)\]?\s*$", sc, re.M)
        or re.search(r"not \(.*_floor_read", sc, re.S),
        'the Sharp filters floor reads explicitly (an `or "_floor_read" in '
        'src` fallback was too weak to catch a deleted filter), not only by '
        'the conviction >= 55 floor it happens to sit under')
    chk("'conviction': 'gte.55'" in sc,
        'and the conviction floor is kept as well, not traded away')

    import generate_dawg_multisport as D
    chk('fight' not in D.PLAYABLE_MARKETS,
        "Dawg needs no change: PLAYABLE_MARKETS is "
        f"{D.PLAYABLE_MARKETS} and never admits a fight")


def main():
    test_synthesis()
    test_gates()
    print(f'\n{len(FAILS)} failed' if FAILS else '\nALL PASS')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
