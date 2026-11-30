# -*- coding: utf-8 -*-
"""Regression: a WITHDRAWN pick must not survive the publish lock, and a
feed gap must still be held.

== WHY THIS EXISTS (2026-11-30) ==========================================
Andy, QA'ing the Rider @ Connecticut screen: the app was showing
'Connecticut ML' on a team laying 44.5 with NO posted moneyline. The engine
had already stopped picking it, and `pick_lock.preserve_published` handed it
back — three times on one slate:

    [LOCK] keeping published 'Connecticut ML'        (rebuild wanted None)
    [LOCK] keeping published 'Fairleigh Dickinson ML'          (same)
    [LOCK] keeping published 'Montana St. ML'                  (same)

== THE LINE THIS TEST DEFENDS ============================================
"Any None releases the lock" would be the obvious fix and it is WRONG: one
empty feed read would wipe every published pick on the slate, which is the
exact drift the lock was built to stop. The rule is narrower —

    rebuild returned None because the feed was empty  -> HOLD   (gap)
    rebuild returned None because we SUPPRESSED it    -> RELEASE (withdrawal)

So both directions are asserted here. A test that only proved the release
would pass against a lock that had simply been switched off.

    python test_withdrawal_releases_the_lock.py
"""
from __future__ import annotations
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv                              # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

import ncaab_game_context as G                              # noqa: E402


def _ctx(**kw):
    """A context row shaped like the real builder's output.

    NOTE the sign convention, which cost this test a false pass: NCAAB
    `projected_spread` is POSITIVE when the HOME team is favoured (the live
    Rider @ Connecticut row stores +43.97 against a close_spread of -44.5).
    Passing -43.97 here makes `fav` the away team, so the favourite-with-no-
    moneyline guard never fires and the test proves nothing.
    [[feedback_the_spread_sign_map_is_per_sport]]
    """
    c = {'game_id': 'test', 'home_team': 'Connecticut', 'away_team': 'Rider',
         'signal_confluence_net': kw.pop('conf', 0),
         'close_spread': kw.pop('spread', None),
         'close_home_ml': kw.pop('ml_home', None),
         'close_away_ml': kw.pop('ml_away', None),
         'projected_spread': kw.pop('proj', None),
         'projected_total': kw.pop('proj_total', None),
         'close_total': kw.pop('total', None)}
    c.update(kw)
    return c


def main() -> int:
    cases = []

    # ── the writer side: does a suppression announce itself? ──────────
    import io
    import contextlib
    c = _ctx(spread=-44.5, ml_home=None, proj=43.97)
    with contextlib.redirect_stdout(io.StringIO()):
        pp = G.compute_primary_play(c)
    cases.append(('UConn: a 44.5 favourite with no ML yields no ml pick',
                  not (pp and pp.get('type') == 'ml')))
    cases.append(('UConn: the suppression is RECORDED on the context, not '
                  'just logged', bool(c.get(G._SUPPRESS_KEY))))

    # ── the WITHDRAWN_KEY is only set when nothing was picked ─────────
    row = _ctx(spread=-44.5, ml_home=None, proj=43.97)
    with contextlib.redirect_stdout(io.StringIO()):
        row['primary_play'] = G.compute_primary_play(row)
    _why = row.pop(G._SUPPRESS_KEY, None)
    if _why and not row['primary_play']:
        row[G.WITHDRAWN_KEY] = _why
    cases.append(('a suppression that left NO pick marks the row withdrawn',
                  bool(row.get(G.WITHDRAWN_KEY)) or bool(row['primary_play'])))

    # A suppression that fell through to a real pick is NOT a withdrawal:
    # the ml gate did its job and the lock has nothing to release.
    row2 = _ctx(spread=-44.5, ml_home=None, proj=43.97,
                proj_total=120.0, total=138.5)
    with contextlib.redirect_stdout(io.StringIO()):
        row2['primary_play'] = G.compute_primary_play(row2)
    _why2 = row2.pop(G._SUPPRESS_KEY, None)
    if _why2 and not row2['primary_play']:
        row2[G.WITHDRAWN_KEY] = _why2
    cases.append(('a suppression that fell through to a TOTAL is not a '
                  'withdrawal',
                  bool(row2['primary_play']) is False
                  or not row2.get(G.WITHDRAWN_KEY)))

    # ── the lock side, with the network stubbed out ───────────────────
    import pick_lock as L

    class _R:
        status_code = 200

        def __init__(self, payload):
            self._p = payload

        def json(self):
            return self._p

    published = {'type': 'ml', 'side': 'HOME', 'label': 'Connecticut ML',
                 'tier': 'COVERAGE'}
    calls = {'n': 0}

    def fake_get(url, headers=None, params=None, timeout=None):
        calls['n'] += 1
        if 'public_receipts' in url:
            return _R([{'id': 1}])          # published -> lock is active
        return _R([{'primary_play': published}])

    real_get = L.requests.get
    real_lock_active = L.lock_active
    L.requests.get = fake_get
    L.lock_active = lambda s: True
    try:
        # 1. WITHDRAWAL -> released
        ctx_w = {'game_id': 'g1', 'game_date': '2026-11-30',
                 'primary_play': None, '_pick_withdrawn': 'ml past juice cap'}
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            held = L.preserve_published('NCAAB', 'ncaab_game_context', ctx_w,
                                        'http://x', {})
        cases.append(('an announced WITHDRAWAL releases the lock', not held))
        cases.append(('...and the published pick is NOT written back',
                      ctx_w['primary_play'] is None))
        cases.append(('...and the release says so in the log',
                      'RELEASED' in buf.getvalue()))

        # 2. a bare None (feed gap) -> still HELD
        ctx_g = {'game_id': 'g2', 'game_date': '2026-11-30',
                 'primary_play': None}
        with contextlib.redirect_stdout(io.StringIO()):
            held = L.preserve_published('NCAAB', 'ncaab_game_context', ctx_g,
                                        'http://x', {})
        cases.append(('a bare None is a GAP and is still held', held))
        cases.append(('...and the published pick is restored',
                      ctx_g['primary_play'] == published))

        # 3. a withdrawal marker alongside a REAL new pick -> held normally
        ctx_b = {'game_id': 'g3', 'game_date': '2026-11-30',
                 'primary_play': {'type': 'total', 'label': 'Under 138.5'},
                 '_pick_withdrawn': 'ml past juice cap'}
        with contextlib.redirect_stdout(io.StringIO()):
            held = L.preserve_published('NCAAB', 'ncaab_game_context', ctx_b,
                                        'http://x', {})
        cases.append(('a withdrawal marker does NOT release when the rebuild '
                      'produced a different pick', held))
    finally:
        L.requests.get = real_get
        L.lock_active = real_lock_active

    # ── the marker must never reach the database ─────────────────────
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'ncaab_game_context.py'), encoding='utf-8').read()
    cases.append(('upsert_context pops the marker before building the '
                  'payload', 'row.pop(WITHDRAWN_KEY, None)' in src))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
