"""Guard: the ledger must not build a leg on a fixture no book lists.

2027-01-01. The CFP bracket seeds `ncaaf_game_context` with PROJECTED
matchups and never retires the projected row once the real pairing is
set, so Notre Dame, Georgia and Wake Forest each appeared as host twice
on 01-01. Both rows carry prices, so fetch_chalk_candidates could not
tell them apart and the ledger published two chalk_parlay receipts with
a Notre Dame ML leg on `ncaaf_20270101_Tennessee_Notre Dame` -- a
fixture that has never been priced. Receipt 5554338 carried Notre Dame
ML twice, once per game_id, priced as two independent legs (+106).

USAGE:  python -B test_ledger_phantom_fixtures.py
"""
import sys
import types

import generate_ledger as G


class _Resp:
    def __init__(self, rows, code=200):
        self._rows, self.status_code, self.text = rows, code, ''

    def json(self):
        return self._rows


def run() -> int:
    ok = bad = 0

    def chk(cond, label):
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f'  ok   {label}')
        else:
            bad += 1
            print(f'  FAIL {label}')

    real = {'game_id': 'ncaaf_20270101_Iowa_Notre Dame',
            'home_team': 'Notre Dame', 'away_team': 'Iowa'}
    phantom = {'game_id': 'ncaaf_20270101_Tennessee_Notre Dame',
               'home_team': 'Notre Dame', 'away_team': 'Tennessee'}
    solo = {'game_id': 'ncaaf_20270101_BYU_Georgia',
            'home_team': 'Georgia', 'away_team': 'BYU'}

    priced = {'ncaaf_20270101_Iowa_Notre Dame': [{'id': 1}]}
    orig = G.requests

    def fake(url, headers=None, params=None, timeout=None):
        gid = (params or {}).get('game_id', '').removeprefix('eq.')
        return _Resp(priced.get(gid, []))

    G.requests = types.SimpleNamespace(get=fake)
    try:
        kept = G.drop_unpriced_duplicate_fixtures(
            'NCAAF', '2027-01-01', [real, phantom, solo])
        ids = [r['game_id'] for r in kept]
        chk('ncaaf_20270101_Tennessee_Notre Dame' not in ids,
            'the unpriced phantom is dropped')
        chk('ncaaf_20270101_Iowa_Notre Dame' in ids,
            'the priced fixture of the same host is kept')
        chk('ncaaf_20270101_BYU_Georgia' in ids,
            'a lone unpriced fixture is NOT dropped -- only duplicates '
            'are judged by the market')

        # nothing priced -> keep all
        priced.clear()
        kept2 = G.drop_unpriced_duplicate_fixtures(
            'NCAAF', '2027-01-01', [real, phantom])
        chk(len(kept2) == 2,
            'when NO fixture in the group is priced, all are kept -- that '
            'is the puller or the clock, not a phantom')

        # md5-keyed sports must never be market-tested
        calls = []

        def fake2(url, headers=None, params=None, timeout=None):
            calls.append(params)
            return _Resp([])

        G.requests = types.SimpleNamespace(get=fake2)
        ncaab = [{'game_id': 'abc123', 'home_team': 'Manhattan',
                  'away_team': 'Merrimack'},
                 {'game_id': 'def456', 'home_team': 'Manhattan',
                  'away_team': 'Iona'}]
        kept3 = G.drop_unpriced_duplicate_fixtures(
            'NCAAB', '2027-01-01', ncaab)
        chk(len(kept3) == 2 and not calls,
            'NCAAB duplicates are reported but never dropped, and no '
            'line_history call is made (md5 ids cannot join it)')

        # a failed market test must not drop anything
        G.requests = types.SimpleNamespace(
            get=lambda *a, **k: _Resp([], code=500))
        kept4 = G.drop_unpriced_duplicate_fixtures(
            'NCAAF', '2027-01-01', [real, phantom])
        chk(len(kept4) == 2,
            'a non-200 market test keeps the whole group rather than '
            'guessing')
    finally:
        G.requests = orig

    print(f'\n{"ALL PASS" if bad == 0 else "FAILURES"} ({ok}/{ok + bad})')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(run())
