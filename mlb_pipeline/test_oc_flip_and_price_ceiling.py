# -*- coding: utf-8 -*-
"""Guards for the three 2026-12-02 gate fixes.

All three were found from one shipped play: on 2026-12-01 the OC-dissent
flip moved `Michigan ML` (sim 99.4%, home, laying 40.5) onto
`Mississippi Valley St. ML` (0-6, +3300) and it lost, receipt 5539553.

What this file pins down, and why each check exists:

 1. THE KEY CENSUS. apply_oc_flip_gate's MC block read `mc_p_home_win` /
    `mc_home_win_prob` / `mc_p_away_win` / `mc_away_win_prob` / `mc_p_under`,
    and those names appear on 0 of 2,154 context rows holding an
    mc_probabilities object. The block therefore never fired once: ZERO rows
    carry `_oc_flip_blocked` against 100 carrying `_oc_flipped`. The guard
    asserts the reader works off the names the writers ACTUALLY use, so the
    same dead-key regression cannot return silently.

 2. THE UNPRICED FLIP. The 77% "money" that triggered the flip was on a
    moneyline whose close_home_ml AND close_away_ml are both NULL. A money
    split cannot inform a side nobody quotes.

 3. THE CEILING IS A WITHDRAWAL. apply_juice_trap_gate already named a
    long-dog trap and could not help: it returns early unless the tier is
    PRIME or STRONG, and the pick was already COVERAGE. A cap is not a gate.

Every positive check is paired with a CONTROL, because a gate that fires on
everything is not a gate either -- the flip must still flip when it should,
and a fair price must come through untouched.
"""
import sys

FAILURES = []


def fail(check, msg):
    FAILURES.append(f'{check}: {msg}')
    print(f'  FAIL {check}: {msg}')


def main():
    sys.path.insert(0, __file__.rsplit('\\', 1)[0] if '\\' in __file__ else '.')
    try:
        from defensive_gates import (
            _mc_prob_for_side, apply_oc_flip_gate,
            apply_ml_dog_price_ceiling_gate, ML_DOG_PRICE_CEILING,
        )
    except ImportError as e:
        fail('import', f'cannot import the gates under test: {e}')
        return

    # ── 1. the reader must work off the names the writers actually use ──
    # Measured present: mc_p_home 2154/2154, mc_p_away 1659/2154,
    # mc_p_over_line 1207, mc_p_over 430 (NHL). Measured ABSENT (0/2154):
    # mc_p_home_win, mc_home_win_prob, mc_p_away_win, mc_away_win_prob,
    # mc_p_under.
    real = {'mc_p_away': 0.0061, 'mc_p_home': 0.9939, 'mc_p_over_line': 0.5381}
    got = _mc_prob_for_side(real, 'ml', 'HOME')
    if got is None or abs(got - 0.9939) > 1e-9:
        fail('live-key ml HOME',
             f'returned {got!r} on the real 12-01 blob; the gate is dead again')
    got = _mc_prob_for_side(real, 'ml', 'AWAY')
    if got is None or abs(got - 0.0061) > 1e-9:
        fail('live-key ml AWAY', f'returned {got!r}, expected 0.0061')
    # NHL writes mc_p_home only, so an away pick must come off the complement
    got = _mc_prob_for_side({'mc_p_home': 0.62}, 'ml', 'AWAY')
    if got is None or abs(got - 0.38) > 1e-9:
        fail('nhl complement',
             f'returned {got!r} with mc_p_home only; NHL away picks unreadable')
    # ONE-SIDED BLOBS, and they are the only cases that pin the DIRECT read.
    # Added after mutation testing: with both mc_p_home and mc_p_away present,
    # deleting the live name from either branch is masked by the complement
    # path, so a mutant that re-broke ml HOME went undetected. A blob with
    # only the side being asked for has no complement to fall back on.
    got = _mc_prob_for_side({'mc_p_home': 0.9939}, 'ml', 'HOME')
    if got is None or abs(got - 0.9939) > 1e-9:
        fail('home-only direct read',
             f'returned {got!r} from a blob holding ONLY mc_p_home -- the '
             f'direct read is broken and no complement can cover it')
    got = _mc_prob_for_side({'mc_p_away': 0.0061}, 'ml', 'AWAY')
    if got is None or abs(got - 0.0061) > 1e-9:
        fail('away-only direct read',
             f'returned {got!r} from a blob holding ONLY mc_p_away')
    got = _mc_prob_for_side({'mc_p_over_line': 0.5381}, 'total', 'OVER')
    if got is None or abs(got - 0.5381) > 1e-9:
        fail('over_line direct read',
             f'returned {got!r} from a blob holding ONLY mc_p_over_line, '
             f'which is the only totals spelling outside NHL')
    # totals: only mc_p_over_line exists outside NHL, so UNDER is a complement
    got = _mc_prob_for_side(real, 'total', 'UNDER')
    if got is None or abs(got - (1 - 0.5381)) > 1e-9:
        fail('total complement', f'returned {got!r}, expected 0.4619')
    # and it must not invent a reading for a market nobody measured
    if _mc_prob_for_side(real, 'rl', 'HOME') is not None:
        fail('rl unguarded',
             'returns a probability for rl; the cover keys are spelled '
             'differently and no caller was measured on it')
    if _mc_prob_for_side(None, 'ml', 'HOME') is not None:
        fail('no blob', 'a missing mc_probabilities must read None')

    OC = {'ml': {'pick': 'AWAY', 'money': 77, 'bets': 76, 'div': 1}}

    def pick(tier='COVERAGE'):
        return {'_engine': 'ensemble_v2', 'type': 'ml', 'side': 'HOME',
                'label': 'Michigan ML', 'tier': tier, 'line': None}

    # ── 2. the real 12-01 row: an unposted moneyline must refuse the flip ──
    r = apply_oc_flip_gate(pick(), {
        'home_team': 'Michigan', 'away_team': 'Mississippi Valley St.',
        'oddscrowd_snapshot': OC, 'mc_probabilities': real,
        'close_home_ml': None, 'close_away_ml': None})
    if r.get('side') != 'HOME' or '_oc_flipped' in r:
        fail('unpriced flip',
             f'flipped into an unposted moneyline: side={r.get("side")!r} '
             f'label={r.get("label")!r}')
    if '_oc_flip_blocked' not in r:
        fail('unpriced audit', 'refused without recording _oc_flip_blocked')

    # THE UNPRICED REFUSAL, TESTED ON ITS OWN. Added after mutation testing:
    # on the real 12-01 inputs the MC block ALSO stops the flip, so deleting
    # the unpriced refusal entirely left the case above passing. This row has
    # an unposted moneyline and a sim that does NOT back our side, so only
    # the price check can refuse it.
    r = apply_oc_flip_gate(pick(), {
        'home_team': 'A', 'away_team': 'B', 'oddscrowd_snapshot': OC,
        'mc_probabilities': {'mc_p_home': 0.51, 'mc_p_away': 0.49},
        'close_home_ml': None, 'close_away_ml': None})
    if r.get('side') != 'HOME' or '_oc_flipped' in r:
        fail('unpriced flip, mc neutral',
             f'flipped into an unposted moneyline when the sim was neutral: '
             f'side={r.get("side")!r}')
    why = str((r.get('_oc_flip_blocked') or {}).get('reason', ''))
    if 'no posted moneyline' not in why:
        fail('unpriced reason',
             f'refused for the wrong reason: {why[:90]!r} -- the two blocks '
             f'must stay distinguishable in the audit trail')

    # ── 3. priced, but the sim backs the side we were abandoning ──
    r = apply_oc_flip_gate(pick(), {
        'home_team': 'Michigan', 'away_team': 'Mississippi Valley St.',
        'oddscrowd_snapshot': OC, 'mc_probabilities': real,
        'close_home_ml': -20000, 'close_away_ml': 3300})
    if r.get('side') != 'HOME' or '_oc_flipped' in r:
        fail('mc block',
             f'flipped away from a 99.4% side: side={r.get("side")!r}')
    if '_oc_flip_blocked' not in r:
        fail('mc block audit', 'blocked without recording _oc_flip_blocked')

    # ── 4. CONTROL: the rule must still fire when nothing vetoes it ──
    r = apply_oc_flip_gate(pick(), {
        'home_team': 'A', 'away_team': 'B', 'oddscrowd_snapshot': OC,
        'mc_probabilities': {'mc_p_home': 0.51, 'mc_p_away': 0.49},
        'close_home_ml': -120, 'close_away_ml': 100})
    if r.get('side') != 'AWAY' or '_oc_flipped' not in r:
        fail('CONTROL flip still works',
             f'the gate no longer flips a genuine dissent: side={r.get("side")!r}')

    # ── 5. CONTROL: no dissent at all leaves the pick alone ──
    r = apply_oc_flip_gate(pick(), {
        'home_team': 'A', 'away_team': 'B',
        'oddscrowd_snapshot': {'ml': {'pick': 'HOME', 'money': 77}},
        'mc_probabilities': real, 'close_home_ml': -120, 'close_away_ml': 100})
    if '_oc_flipped' in r or '_oc_flip_blocked' in r:
        fail('CONTROL agreement untouched',
             'a pick OC agrees with was marked by the flip gate')

    # ── 6. the long-dog ceiling withdraws at ANY tier ──
    if ML_DOG_PRICE_CEILING != 150:
        fail('ceiling value',
             f'ceiling is {ML_DOG_PRICE_CEILING}, measured band breaks at +150')
    for tier in ('COVERAGE', 'LEAN', 'STRONG', 'PRIME'):
        r = apply_ml_dog_price_ceiling_gate(
            {'type': 'ml', 'side': 'AWAY', 'tier': tier, 'label': 'X ML'},
            {'close_away_ml': 3300})
        if r.get('tier') != 'COVERAGE' or '_price_ceiling' not in r:
            fail(f'ceiling at {tier}',
                 f'+3300 survived as tier={r.get("tier")!r} -- this is the '
                 f'cap-is-not-a-gate failure the gate exists for')

    # ── 7. CONTROLS: the measured break-even range must come through ──
    for px in (150, 140, -110, -400, -2100):
        r = apply_ml_dog_price_ceiling_gate(
            {'type': 'ml', 'side': 'AWAY', 'tier': 'PRIME', 'label': 'X ML'},
            {'close_away_ml': px})
        if r.get('tier') != 'PRIME' or '_price_ceiling' in r:
            fail(f'CONTROL price {px}',
                 f'withdrawn at {px}, which is inside the measured '
                 f'break-even range (-400..+150)')
    r = apply_ml_dog_price_ceiling_gate(
        {'type': 'ml', 'side': 'AWAY', 'tier': 'PRIME'}, {})
    if r.get('tier') != 'PRIME':
        fail('CONTROL absent price',
             'withdrew a pick with no quoted price; that is '
             'posted_market_gate\'s job and guessing a number here gates '
             'games on a price nobody posted')
    r = apply_ml_dog_price_ceiling_gate(
        {'type': 'total', 'side': 'OVER', 'tier': 'PRIME'},
        {'close_away_ml': 3300})
    if r.get('tier') != 'PRIME':
        fail('CONTROL total', 'an ml price ceiling withdrew a TOTAL')
    if 151 <= ML_DOG_PRICE_CEILING:
        pass
    r = apply_ml_dog_price_ceiling_gate(
        {'type': 'ml', 'side': 'AWAY', 'tier': 'PRIME'},
        {'close_away_ml': 151})
    if r.get('tier') != 'COVERAGE':
        fail('boundary +151', '+151 is past the ceiling and must withdraw')

    # ── 8. the cold-league gate's constants ──
    try:
        import ncaab_resolve_primary_play as M
        from datetime import date
        if M.LEAGUE_MATURITY_MIN != 2:
            fail('maturity threshold',
                 f'is {M.LEAGUE_MATURITY_MIN}; measured bias is -13.4 at a '
                 f'league median of 1 and -1.2 at 2, so the break is at 2')
        if M._season_start(date(2027, 1, 15)) != date(2026, 9, 1):
            fail('season start',
                 'January must resolve to the PREVIOUS September, or a '
                 'mid-season counter reads the whole prior season')
        if M._season_start(date(2026, 11, 2)) != date(2026, 9, 1):
            fail('season start nov', 'November must resolve to that September')
    except Exception as e:                                       # noqa: BLE001
        # Deliberately broad. ncaab_resolve_primary_play reads
        # os.environ['SUPABASE_URL'] at module scope, so on a runner with no
        # DB secrets this import raises KeyError, not ImportError -- and a
        # unit guard that dies on absent credentials fails the whole suite
        # for a reason that has nothing to do with what it guards
        # (feedback_exit_1_after_0s_is_an_import_crash).
        print(f'  SKIP cold-league constants: resolver not importable here '
              f'({type(e).__name__}: {e})')

    if FAILURES:
        print(f'\n{len(FAILURES)} check(s) failed')
        sys.exit(1)
    print('  all OC-flip, price-ceiling and cold-league cases pass')


if __name__ == '__main__':
    main()
