#!/usr/bin/env python3
"""Guard: the orientation detector classifies correctly, and the price
writer can no longer desync a row from its own names.

== WHY (2026-11-28 . B252) =============================================
Two things are guarded here, because fixing B252 took both:

1. audit_orientation_agreement.classify must call a DESYNC a DESYNC and a
   neutral-site CONVENTION difference NOT a failure. 27 of 27 NCAAB
   disagreements were is_neutral_site=True against a 19.4% base rate, so a
   detector that fails on any disagreement fires on ~11% of neutral games
   forever and gets muted. The verdict boundary IS the detector.

2. ncaab_odds_pull.patch_context must align its price patch to the stored
   row's orientation. It used to key on game_id alone, so when the book
   revised which team it called home -- which only happens at a neutral
   site -- the away team's price landed in home_ml_close while home_team
   still named the other team. That left 17 rows disagreeing with
   themselves.

Also pins the alias FAMILY resolution: resolving home and away
independently returned the mismatched pair home_ml_close/close_away_ml on
nfl_game_context, which has home_ml_close but no away_ml_close. Two
different columns with different fill, compared as the two sides of one
market. The detector found that on its own first run.

OFFLINE. No network, no DB. Run: python test_orientation_detector.py
"""
from __future__ import annotations

import sys
import types

FAILS: list = []


def check(cond: bool, label: str) -> None:
    print(('  PASS  ' if cond else '  FAIL  ') + label)
    if not cond:
        FAILS.append(label)


# Stub requests before importing either module, so an accidental network
# call in module scope is a loud AttributeError rather than a real request.
_stub = types.ModuleType('requests')


def _boom(*_a, **_k):
    raise AssertionError('this guard must not touch the network')


_stub.get = _boom
_stub.patch = _boom
_stub.post = _boom
sys.modules.setdefault('requests', _stub)

import audit_orientation_agreement as A      # noqa: E402
import ncaab_odds_pull as P                  # noqa: E402

print('== orientation detector guard ==\n')

# ---------------------------------------------------------------- classify
CH, CA, RH, RA = 'home_ml_close', 'away_ml_close', 'home_ml_close', 'away_ml_close'

# A DESYNC: the two tables hold IDENTICAL prices per slot while the names
# are opposite -- so context's prices came from the other orientation.
ctx = {'home_team': 'North Dakota St.', 'away_team': 'North Texas',
       'home_ml_close': -154, 'away_ml_close': 128}
res = {'home_team': 'North Texas', 'away_team': 'North Dakota St.',
       'home_ml_close': -154, 'away_ml_close': 128}
check(A.classify(ctx, res, CH, CA, RH, RA, True) == 'DESYNC',
      'slot-identical prices + opposite names -> DESYNC')

# A CONVENTION difference: each team keeps ITS OWN price, so the row is
# internally consistent and only the nominal home differs. Real case,
# Jacksonville St./Pacific 2026-11-25.
ctx = {'home_team': 'Jacksonville St.', 'away_team': 'Pacific',
       'home_ml_close': 150, 'away_ml_close': -180}
res = {'home_team': 'Pacific', 'away_team': 'Jacksonville St.',
       'home_ml_close': -185, 'away_ml_close': 150}
check(A.classify(ctx, res, CH, CA, RH, RA, True) == 'CONVENTION',
      'price follows the team -> CONVENTION, not a failure')

# NULL on either side decides nothing.
ctx = {'home_team': 'Oregon', 'away_team': 'Maryland',
       'home_ml_close': None, 'away_ml_close': None}
res = {'home_team': 'Maryland', 'away_team': 'Oregon',
       'home_ml_close': 140, 'away_ml_close': -166}
check(A.classify(ctx, res, CH, CA, RH, RA, True) == 'UNADJUDICABLE',
      'a NULL price -> UNADJUDICABLE, never a guess')

# A table with no usable ML family cannot classify, and must not pretend to.
check(A.classify(ctx, res, None, None, None, None, False) == 'UNADJUDICABLE',
      'no ML family -> UNADJUDICABLE rather than a silent verdict')

# --------------------------------------------------------- alias families
nfl_ctx = {'home_team', 'away_team', 'game_date', 'home_ml_close',
           'close_home_ml', 'close_away_ml', 'home_ml_odds'}
h, a = A._ml_family(nfl_ctx)
check((h, a) == ('close_home_ml', 'close_away_ml'),
      f'nfl_game_context resolves the COMPLETE family, got {h}/{a}')
check(not (h == 'home_ml_close' and a == 'close_away_ml'),
      'never the split pair home_ml_close/close_away_ml')

for cols, want in [
    ({'home_ml_close', 'away_ml_close'}, ('home_ml_close', 'away_ml_close')),
    ({'close_home_ml', 'close_away_ml'}, ('close_home_ml', 'close_away_ml')),
    ({'home_ml_odds', 'away_ml_odds'}, ('home_ml_odds', 'away_ml_odds')),
]:
    check(A._ml_family(cols) == want, f'{sorted(cols)} -> {want}')

check(A._ml_family({'home_ml_close'}) == (None, None),
      'a half-present family resolves to NOTHING, not to half a pair')
check(A._ml_family(set()) == (None, None), 'no columns -> (None, None)')

# Every family must be a true home/away pair, not two spellings of a side.
for fh, fa in A.ML_FAMILIES:
    check(fh.count('home') == 1 and fa.count('away') == 1,
          f'family ({fh}, {fa}) names one home col and one away col')

# ------------------------------------------------------------- thresholds
check(A.MAX_DESYNC == 0,
      'MAX_DESYNC is 0 -- a row contradicting its own prices is never ok')
check(A.MAX_NONNEUTRAL_FLIPS == 0,
      'MAX_NONNEUTRAL_FLIPS is 0 -- base rate there was 0 of 893')

# ------------------------------------------------- the price-writer guard
pat = {'close_spread': -2.5, 'close_total': 141.5,
       'home_ml_close': -154, 'away_ml_close': 128,
       'close_home_ml': -154, 'close_away_ml': 128}
t = P._transpose_patch(pat)
check(t['home_ml_close'] == 128 and t['away_ml_close'] == -154,
      'transpose swaps home_ml_close/away_ml_close')
check(t['close_home_ml'] == 128 and t['close_away_ml'] == -154,
      'transpose swaps the close_* alias pair too (both are written)')
check(t['close_spread'] == 2.5,
      'close_spread is signed FROM HOME, so transposing negates it')
check(t['close_total'] == 141.5,
      'close_total is side-agnostic and is left alone')
check(pat['home_ml_close'] == -154,
      'transpose does not mutate the caller\'s dict')
check(P._transpose_patch({'close_spread': None, 'close_total': None,
                          'home_ml_close': None, 'away_ml_close': None,
                          'close_home_ml': None, 'close_away_ml': None}
                         )['close_spread'] is None,
      'a NULL spread negates to NULL, not to 0 or a crash')

# Transposing twice must be the identity, or the guard is lossy.
check(P._transpose_patch(P._transpose_patch(pat)) == pat,
      'transpose is its own inverse')

# ----------------------------------------- the patch carries team identity
import inspect                                              # noqa: E402

src = inspect.getsource(P.event_to_ctx_patch)
check('return eid, patch, (home_canon, away_canon)' in src,
      'event_to_ctx_patch returns the canonical names, so patch_context '
      'can compare orientation before writing')

psrc = inspect.getsource(P.patch_context)
check('for eid, patch, teams in pairs' in psrc,
      'patch_context unpacks the 3-tuple -- arity matches its producer')
check('_transpose_patch' in psrc,
      'patch_context actually calls the transpose, not just defines it')
check("'select': 'game_id,home_team,away_team'" in psrc,
      'patch_context READS the stored names before patching; a guard that '
      'does not select the column it checks always passes '
      '(feedback_a_gate_reading_an_unselected_column_always_passes)')
check(psrc.index("'select': 'game_id,home_team,away_team'")
      < psrc.index('requests.patch'),
      'the orientation read happens BEFORE the PATCH, not after')
check('name_mismatch' in psrc,
      'names matching neither side are refused and counted, not guessed')

# ------------------------------- the builder must not flip a stored row
import ncaab_game_context as B                              # noqa: E402

EVENT = {
    'id': 'deadbeef' * 4,
    'home_team': 'Duke Blue Devils',
    'away_team': 'Connecticut Huskies',
    'commence_time': '2026-11-25T23:00:00Z',
    'bookmakers': [],
}
ALIASES = {'Duke Blue Devils': 'Duke', 'Connecticut Huskies': 'Connecticut'}
STATS = {'Duke': {'adj_em': 25.0}, 'Connecticut': {'adj_em': 22.0}}

# canonical_team() delegates to ncaab_team_resolver, which loads the alias
# table over the network. Only the ORIENTATION SWAP is under test here, so
# the resolver is replaced with the plain alias lookup; every line of the
# swap itself still runs for real.
B.canonical_team = lambda name, amap: (amap or {}).get(name, name)

row = B.build_context_row(EVENT, STATS, ALIASES, None)
check(row is not None and row['home_team'] == 'Duke',
      'with no stored row, the builder uses the book orientation')

# Stored the other way round: the builder must KEEP the stored orientation.
row = B.build_context_row(EVENT, STATS, ALIASES,
                          {EVENT['id']: ('Connecticut', 'Duke')})
check(row is not None and row['home_team'] == 'Connecticut'
      and row['away_team'] == 'Duke',
      'a flipped stored row is PRESERVED, not overwritten')

# And the derived model columns must follow the swap, not stay behind --
# that is the whole reason the swap is done at the source.
check(row is not None and row.get('home_adj_em') == 22.0
      and row.get('away_adj_em') == 25.0,
      'home_adj_em follows the swapped orientation (source-side swap)')

# Agreeing stored orientation changes nothing.
row = B.build_context_row(EVENT, STATS, ALIASES,
                          {EVENT['id']: ('Duke', 'Connecticut')})
check(row is not None and row['home_team'] == 'Duke'
      and row.get('home_adj_em') == 25.0,
      'an agreeing stored row is a no-op')

# An unrelated stored pair must NOT trigger a swap.
row = B.build_context_row(EVENT, STATS, ALIASES,
                          {EVENT['id']: ('Kansas', 'Kentucky')})
check(row is not None and row['home_team'] == 'Duke',
      'stored names matching neither side do not trigger a swap')

bsrc = inspect.getsource(B.build_context_row)
check(bsrc.index('stored_orientation') < bsrc.index('away_stats ='),
      'the swap runs BEFORE team stats are looked up, so every derived '
      'column is aligned by construction, not patched afterwards')
fsrc = inspect.getsource(B.fetch_stored_orientation)
check('NOT read as "no row"' in fsrc,
      'a failed orientation read is skipped, never read as "no stored '
      'row" -- that would re-enable the flip (feedback_a_null_never_'
      'reaches_a_gate)')

print()
if FAILS:
    print(f'FAIL: {len(FAILS)} check(s)')
    for f in FAILS:
        print(f'  - {f}')
    raise SystemExit(1)
print('all orientation guards pass')
