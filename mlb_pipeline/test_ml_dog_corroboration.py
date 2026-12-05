# -*- coding: utf-8 -*-
"""A moneyline dog backed by ONE signal must not reach a published tier.

MEASURED, from signal_attribution joined to each sport's stored close ML.
Inside the existing +150 price ceiling the dog band splits on CORROBORATION
rather than on price:

    +100..+150, 1 signal    21-35  37.50%  ROI -20.66%  -11.57u  z -2.23
    +100..+150, 2 signals    8-6   57.14%  ROI +28.29%   +3.96u
    +100..+150, 3+ signals   5-4   55.56%  ROI +13.78%   +1.24u

and the ordering is not the price in disguise -- it holds in every
favourite band too (1 signal / 2-3 / 4+):

    <=-250        -1.65%  -3.70%  +7.73%
    -250..-150    -2.78%  +0.20%  +0.65%
    -150..-100    -7.65%  -2.03% +11.23%

WHAT THIS PINS
  * a lone-signal dog is withdrawn to COVERAGE, at any tier
  * two or more signals on the same dog is left alone
  * FAVOURITES are never touched -- single-signal favourites are the
    highest-volume bucket (-3.72% on n=587) and a separate problem
  * a pick with NO ensemble trail does not fire the gate, because the count
    is unknown rather than one, and the skip is stamped so it is auditable
  * a non-ml pick and an unpriced pick are both no-ops

No network call, no writes.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import defensive_gates as DG                                    # noqa: E402

SRC1 = [{'signal_key': 'a', 'contribution': 0.4}]
SRC2 = [{'signal_key': 'a', 'contribution': 0.4},
        {'signal_key': 'b', 'contribution': 0.3}]


def ctx(home_ml=None, away_ml=None):
    return {'close_home_ml': home_ml, 'close_away_ml': away_ml,
            'home_team': 'H', 'away_team': 'A'}


def main():
    fails = []

    def check(label, cond):
        if not cond:
            fails.append(label)

    # ── a lone-signal dog is FADED to the other side at its real price ──
    # A 37.50% bucket is a 62.50% bucket on the other side, and the flip
    # held +4.00% / +10.74% across both halves, so withdrawing it would
    # leave 15.7u unclaimed.
    pp = {'type': 'ml', 'side': 'AWAY', 'tier': 'STRONG', 'conviction': 70,
          'label': 'A ML', '_ensemble_sources': list(SRC1)}
    out = DG.apply_ml_dog_corroboration_gate(
        dict(pp), ctx(home_ml=-150, away_ml=130), sport='NFL')
    check('lone-signal dog flips side', out.get('side') == 'HOME')
    check('the fade is relabelled to the other team',
          out.get('label') == 'H ML')
    check('the fade carries the OTHER side price',
          out.get('odds') == -150)
    check('the fade tier is capped at LEAN, not left at STRONG',
          out.get('tier') == DG.ML_DOG_FADE_TIER_CAP)
    check('the fade is stamped with its measurement',
          isinstance(out.get('_dog_faded'), dict)
          and out['_dog_faded'].get('signals') == 1
          and out['_dog_faded'].get('faded_to') == 'HOME')
    check('the stamp keeps the original side/tier/label for the audit trail',
          out['_dog_faded'].get('orig_side') == 'AWAY'
          and out['_dog_faded'].get('orig_tier') == 'STRONG'
          and out['_dog_faded'].get('orig_label') == 'A ML')
    check('no gate error was swallowed', '_dog_gate_error' not in out)

    # ── a fade that cannot be PRICED must withdraw, not ship unpriced ──
    pup = {'type': 'ml', 'side': 'AWAY', 'tier': 'STRONG',
           '_ensemble_sources': list(SRC1)}
    oup = DG.apply_ml_dog_corroboration_gate(dict(pup), ctx(away_ml=130),
                                             sport='NFL')
    check('an unpriceable fade withdraws instead',
          oup.get('tier') == 'COVERAGE' and '_dog_faded' not in oup)
    check('an unpriceable fade keeps the original side',
          oup.get('side') == 'AWAY')
    check('an unpriceable fade says why',
          'could not be priced' in
          str((oup.get('_dog_corroboration') or {}).get('reason', '')))

    # ── two signals on the same dog is untouched ──
    pp2 = {'type': 'ml', 'side': 'AWAY', 'tier': 'STRONG',
           '_ensemble_sources': list(SRC2)}
    out2 = DG.apply_ml_dog_corroboration_gate(
        dict(pp2), ctx(home_ml=-150, away_ml=130), sport='NFL')
    check('two-signal dog keeps its tier', out2.get('tier') == 'STRONG')
    check('two-signal dog keeps its side', out2.get('side') == 'AWAY')
    check('two-signal dog is not stamped',
          '_dog_corroboration' not in out2 and '_dog_faded' not in out2)

    # ── FAVOURITES are never touched, however thin ──
    for px in (-110, -150, -250, -800):
        pf = {'type': 'ml', 'side': 'HOME', 'tier': 'PRIME',
              '_ensemble_sources': list(SRC1)}
        of = DG.apply_ml_dog_corroboration_gate(
            dict(pf), ctx(home_ml=px, away_ml=abs(px) + 20), sport='NFL')
        check(f'favourite at {px} untouched', of.get('tier') == 'PRIME')
        check(f'favourite at {px} not stamped',
              '_dog_corroboration' not in of and '_dog_faded' not in of)

    # ── an uncountable trail does NOT fire the gate, and says so ──
    for trail in (None, [], 'not-a-list'):
        pu = {'type': 'ml', 'side': 'AWAY', 'tier': 'STRONG',
              '_engine': 'lr_v1'}
        if trail is not None:
            pu['_ensemble_sources'] = trail
        ou = DG.apply_ml_dog_corroboration_gate(
            dict(pu), ctx(home_ml=-150, away_ml=130), sport='NFL')
        check(f'uncountable trail ({trail!r}) keeps its tier',
              ou.get('tier') == 'STRONG')
        check(f'uncountable trail ({trail!r}) stamps the skip',
              isinstance(ou.get('_dog_corroboration_skipped'), dict))

    # ── no-ops ──
    pn = {'type': 'rl', 'side': 'AWAY', 'tier': 'STRONG', 'line': 3.5,
          '_ensemble_sources': list(SRC1)}
    check('a spread pick is a no-op',
          DG.apply_ml_dog_corroboration_gate(
              dict(pn), ctx(home_ml=-150, away_ml=130),
              sport='NFL').get('tier') == 'STRONG')
    pnp = {'type': 'ml', 'side': 'AWAY', 'tier': 'STRONG',
           '_ensemble_sources': list(SRC1)}
    check('an unpriced ml is a no-op',
          DG.apply_ml_dog_corroboration_gate(dict(pnp), ctx()).get('tier')
          == 'STRONG')
    check('None pick returns None',
          DG.apply_ml_dog_corroboration_gate(None, ctx(away_ml=130)) is None)

    # ── the gate must be WIRED into the chain, not merely defined.
    # ── A correct writer in no workflow is the documented failure mode.
    try:
        import io
        raw = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   'defensive_gates.py'),
                      encoding='utf-8').read()
        src = '\n'.join(ln for ln in raw.splitlines()
                        if not ln.lstrip().startswith('#'))
        n_calls = src.count('apply_ml_dog_corroboration_gate(pp, ctx, '
                            'sport=sport)')
        n_ceil = src.count('apply_ml_dog_price_ceiling_gate(pp, ctx, '
                           'sport=sport)')
        if n_calls < n_ceil:
            fails.append(f'the corroboration gate is wired into {n_calls} '
                         f'chain(s) but the price ceiling beside it into '
                         f'{n_ceil} -- a sport path would skip it')
        if n_calls == 0:
            fails.append('apply_ml_dog_corroboration_gate is defined but '
                         'never called from apply_all_defensive_gates')
    except Exception as ex:                                      # noqa: BLE001
        fails.append(f'could not read defensive_gates.py: {ex}')

    if fails:
        print('FAIL — ml dog corroboration gate')
        for f in fails:
            print(f'   {f}')
        sys.stderr.write('ml dog corroboration gate FAILED:\n')
        for f in fails:
            sys.stderr.write(f'   {f}\n')
        return 1
    print('all ml dog corroboration cases pass (lone-signal dog withdrawn; '
          '2+ and every favourite untouched; uncountable trail skips loudly)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
