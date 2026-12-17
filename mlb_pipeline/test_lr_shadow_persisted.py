#!/usr/bin/env python3
"""Guard: the post-pass PERSISTS the LR shadow it computes, and persisting
it never changes a pick.

== WHY (2026-11-28 . B244) =============================================
consistency_watchdog.lr_shadow_coverage sat CRITICAL on every daily_card
run -- 8 of 8 on 11-28 -- so the one surface that reports this class had
been red long enough to stop being read. It was right. Measured since
11-01:

    NFL     152/156 both shadows        NCAAF  277/277
    NBA  rl  38/150 (26.6%)             NHL ml  95/114
    NBA  ml  18/31                      NHL tot  1/88 (1.6%)
                                        NHL rl   0/26

The cause is not a broken model. EVERY NBA and NHL LR feature is a
CLOSING PRICE -- NBA (close_spread, close_total, close_home_ml,
close_away_ml), NHL (close_puckline, close_total, close_home_ml,
close_away_ml). The context builder runs apply_all_defensive_gates on the
IN-FLIGHT row before prices land, so n_imputed == len(features),
`_is_blind` correctly returns True ("no data is not an opinion") and
`_lr_predict_ml` returns None -- and THAT EXIT RECORDS NOTHING. NFL also
carries home_rest/away_rest/div_game and so can never be fully blind,
which is the whole reason NFL and NCAAF looked healthy.

apply_pick_gates_post_pass.py reads rows back AFTER prices land and is the
only place the shadow is computable. It then threw it away on both of its
exits: a row whose only difference was a fresh `_lr_ml_shadow` compared
equal on (type, side, label, tier) and `continue`d as "unchanged", and a
row whose shadow raised the tier was refused as a promotion. So the
shadow was recomputed every cycle and discarded every cycle.

Downstream that is a gate failing OPEN: jerry_anchor_potd reads
primary_play._lr_ml_shadow, and with the key absent computes
p_support = None and admits the candidate UNCHECKED. 5 of 28 POTDs since
11-01 went through that way (2-3; n=5 is EXPOSURE, not evidence of harm).

Two things are pinned here:

1. REFUSING THE ACTION MUST NOT DISCARD THE EVIDENCE. The shadow is the
   model's opinion, not a pick change, and it survives both exits.

2. SNAPSHOT BEFORE THE MUTATION. The gate chain MUTATES pp in place on
   the LR abstain and coin-flip-overruled paths (`old_pp = pp`, then
   `old_pp['_lr_ml_shadow'] = pred`), so pp and the returned dict are the
   SAME OBJECT. The first version of this fix tested `pp.get(k) is None`
   AFTER the call -- comparing the dict with itself -- and silently missed
   3 of 9 live rows that had a perfectly good prediction. The snapshot is
   the fix, and it is the whole reason this test exists
   ([[feedback_snapshot_before_the_mutation]]).

OFFLINE. No network, no DB. Run: python test_lr_shadow_persisted.py
"""
from __future__ import annotations

import ast
import io
import sys
import types

FAILS: list = []


def check(cond: bool, label: str) -> None:
    print(('  PASS  ' if cond else '  FAIL  ') + label)
    if not cond:
        FAILS.append(label)


# Stub requests before import: this module reads SUPABASE_* at import time
# and must never reach the network from a guard.
_stub = types.ModuleType('requests')


def _boom(*_a, **_k):
    raise AssertionError('this guard must not touch the network')


_stub.get = _boom
_stub.patch = _boom
_stub.post = _boom
sys.modules.setdefault('requests', _stub)

import os                                                   # noqa: E402

os.environ.setdefault('SUPABASE_URL', 'http://guard.invalid')
os.environ.setdefault('SUPABASE_KEY', 'guard')

import apply_pick_gates_post_pass as PP                      # noqa: E402

print('== LR shadow persistence guard ==\n')

SRC = io.open(PP.__file__, encoding='utf-8').read()
TREE = ast.parse(SRC)

# ------------------------------------------------------- the key family
check(PP.SHADOW_KEYS == ('_lr_ml_shadow', '_lr_total_shadow'),
      'SHADOW_KEYS names BOTH shadows — the ML and the total gate each '
      'read their own key')

# ------------------------------------------- snapshot before the mutation
main = next(n for n in ast.walk(TREE)
            if isinstance(n, ast.FunctionDef) and n.name == 'main')
lines = {}
for node in ast.walk(main):
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if isinstance(t, ast.Name):
                lines.setdefault(t.id, node.lineno)
        if (isinstance(node.value, ast.Call)
                and getattr(node.value.func, 'id', '')
                == 'apply_all_defensive_gates'):
            lines['__gatecall__'] = node.lineno

check('_had_shadow' in lines,
      'the pass snapshots which shadows the STORED row already had')
check('__gatecall__' in lines, 'the gate chain is called in main()')
check(lines.get('_had_shadow', 10 ** 9) < lines.get('__gatecall__', 0),
      'the snapshot is taken BEFORE apply_all_defensive_gates runs — the '
      'chain mutates pp in place, so a check made after it compares the '
      'dict with itself')

# The membership test must read the snapshot, never the (mutated) pp.
add_src = [ln for ln in SRC.splitlines() if '_shadow_add = {' in ln
           or ('_had_shadow[k]' in ln and 'SHADOW_KEYS' not in ln)]
check(any('_had_shadow[k]' in ln for ln in add_src),
      '_shadow_add is computed against the snapshot')
# Comment text is excluded deliberately: the fix's own note QUOTES the
# broken test to explain it, and a guard that cannot tell code from the
# comment describing it fires on the documentation
# ([[feedback_a_handler_sentinel_is_not_a_dead_expression]]).
_code = [ln for ln in SRC.splitlines() if not ln.lstrip().startswith('#')]
check(not any('pp.get(k) is None' in ln for ln in _code),
      'the discredited post-hoc test `pp.get(k) is None` is gone from the '
      'CODE (its note still quotes it, which is the point)')

# ------------------------------------------- both exits keep the evidence
# Count the exits that append to shadow_only: the "unchanged" one and the
# refused-promotion one. Either dropping it re-opens the gate hole.
check(SRC.count('shadow_only.append((ctx, pp, _shadow_add))') == 2,
      'BOTH exits (unchanged, refused promotion) keep the shadow — '
      'refusing the action must not discard the evidence')

# ------------------------------------------- the write changes no pick
# The shadow write merges onto the STORED pp, so tier/side/label/sub come
# from the row and cannot be altered by this path.
# 2026-12-16 . THIS PIN WENT STALE AND UNSAFE ON THE SAME DAY.
# It required the literal `merged = dict(pp)` as the proxy for "merges onto
# the stored pick". That proxy held only by accident: the path was once
# reachable ONLY from `before == after`, where pp could not differ from the
# row. The gate chain MUTATES pp IN PLACE (apply_pick_gates_post_pass.py
# ~372 -- "pp and the returned new are the SAME object"), so the moment the
# refused-change exit started feeding this loop, `dict(pp)` could carry the
# very pick the lock had just refused and PATCH it through a door labelled
# "changing no pick" -- evidence in the log, a side flip in the database.
#
# So the guarantee is asserted DIRECTLY now, in three parts, and the old
# spelling is BANNED rather than required. This is the same reasoning the
# --shadow-only note below already records: pinning a spelling makes a test
# that fails on a safe refactor and passes on an unsafe one with the same
# words.
_shadow_tail = SRC.split('---- shadow-only rows')[-1]
# The ban is tested against _code, not SRC: the note in the post-pass
# QUOTES `merged = dict(pp)` to explain why it is wrong, and a ban that
# fires on its own documentation is the dead-sentinel bug this file
# already guards against above
# ([[feedback_a_handler_sentinel_is_not_a_dead_expression]]).
check('merged = dict(stored)' in _shadow_tail
      and not any('merged = dict(pp)' in ln for ln in _code),
      'the shadow write merges onto a FRESH READ of the stored pick, never '
      'onto pp -- the gate chain mutates pp in place')
check('if k in SHADOW_KEYS' in _shadow_tail,
      'and it merges ONLY the shadow keys, so a polluted `add` cannot carry '
      'a tier or a side in with it')
check('_identity(merged) != _identity(stored)' in _shadow_tail
      and "merged.get('tier') != stored.get('tier')" in _shadow_tail,
      'and identity AND tier are asserted equal before the PATCH, so no '
      'tier, side, label or conviction can change through it')
check("json={'primary_play': merged}" in SRC,
      'the shadow write sends the merged pick')
check('pick_locked_at' not in SRC.split('---- shadow-only rows')[-1],
      'the shadow write does NOT clear the pick lock — '
      'enforce_pick_lock() compares LABELS and this write touches none')

# A read-back is mandatory: a 204 means "statement ran", not "value changed".
tail = SRC.split('---- shadow-only rows')[-1]
check('rb = requests.get(' in tail and 'got.get(k) is not None' in tail,
      'every shadow write is READ BACK before it is counted')

# ------------------------------------------ shadow-only must not demote
check('--shadow-only' in SRC,
      '--shadow-only exists, so the evidence half can run on a live slate '
      'without the demotion half')
# 2026-12-06: this used to pin the literal
#   'if args.apply and changed and not args.shadow_only:'
# and it correctly went red when that line became
#   'if changed and not args.shadow_only:'
# so the block could CLASSIFY in dry-run and report the picks a published
# receipt blocks. The guarantee it protects is unchanged -- a --shadow-only
# run must write no pick change, and a dry run must write nothing -- so the
# test now asserts the guarantee in its two halves instead of one spelling.
# Pinning a spelling makes a test that fails on a safe refactor and passes
# on an unsafe one with the same words.
check('if changed and not args.shadow_only:' in SRC
      or 'if args.apply and changed and not args.shadow_only:' in SRC,
      'the PICK block is gated on `not args.shadow_only` — the pass had '
      'never run for NHL, so an unrestricted first --apply would have '
      'demoted 8 picks mid-slate as a side effect of a plumbing fix')
_pickblk = SRC[SRC.index('and not args.shadow_only:'):]     if 'and not args.shadow_only:' in SRC else ''
_pickblk = _pickblk[:_pickblk.index("grand['needs_void']")]     if "grand['needs_void']" in _pickblk else _pickblk
check('if not args.apply:' in _pickblk and 'continue' in _pickblk,
      'and inside it the WRITE itself still requires --apply, so a dry run '
      'classifies without touching a row')
# 2026-12-16 . THE MIRROR OF THE PIN ABOVE, STALE FOR THE MIRROR REASON.
# This required `if args.apply and changed and args.shadow_only:`. The line
# is now `if changed and args.shadow_only:` so that a DRY RUN also reports
# what it withheld and -- the actual 12-16 bug -- so that the branch KEEPS
# the LR shadow of a withheld change instead of discarding it with the
# change. (Rangers @ Flyers was the one NHL game of four carrying no
# `_lr_ml_shadow`, because nhl_pipeline is the workflow that runs with the
# flag.) Dropping `args.apply` widens REPORTING, not writing: the shadow
# PATCH is separately gated, which the third check below pins.
check('if changed and args.shadow_only:' in SRC
      or 'if args.apply and changed and args.shadow_only:' in SRC,
      'there is a --shadow-only branch for the withheld pick changes')
check('[shadow-only]' in SRC and 'NOT written' in SRC,
      'and it SAYS how many pick changes it withheld, rather than '
      'silently skipping them')
check('if args.apply and shadow_only:' in SRC,
      'and the shadow PATCH itself still requires --apply, so a dry run '
      'writes nothing')

# ----------------------------------------------- the counters are honest
check("grand['shadow_rows']" in SRC and "grand['shadow_written']" in SRC,
      'rows-found and rows-written are counted separately, so a discarded '
      'write cannot read as a success '
      '([[feedback_a_record_is_a_count_verify_the_denominator]])')

# ------------------------------- the watchdog check this exists to satisfy
import consistency_watchdog as W                             # noqa: E402

check('NBA' in W._LR_SHADOW_SPORTS and 'NHL' in W._LR_SHADOW_SPORTS,
      'the watchdog measures NBA and NHL, the two sports whose features '
      'are entirely prices')
check(W._LR_SHADOW_SPORTS['NHL']['total'] is False
      and W._LR_SHADOW_SPORTS['NBA']['total'] is False,
      'NHL and NBA are declared to have NO total model, so the check '
      'cannot demand a total shadow neither sport can produce')

# The models' features are the root cause; pin that they are price columns
# so a future refit that adds a non-price feature is a visible change.
import defensive_gates as D                                  # noqa: E402

for sp, m in (('NBA', D._LR_MODEL_NBA_ML), ('NHL', D._LR_MODEL_NHL_ML)):
    if m is None:
        continue
    check(all(f.startswith(('close_', 'open_')) for f in m['features']),
          f'{sp} LR features are ALL market prices ({len(m["features"])}) '
          f'— which is WHY the build-time call is blind and the post-pass '
          f'is the only place the shadow exists')
if D._LR_MODEL_NFL_ML:
    check(any(not f.startswith(('close_', 'open_'))
              for f in D._LR_MODEL_NFL_ML['features']),
          'NFL carries at least one NON-price feature, so it can never be '
          'fully blind — the measured reason NFL/NCAAF looked healthy')

print()
if FAILS:
    print(f'FAIL: {len(FAILS)} check(s)')
    for f in FAILS:
        print(f'  - {f}')
    raise SystemExit(1)
print('all LR shadow persistence guards pass')
