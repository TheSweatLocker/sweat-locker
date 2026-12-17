"""A crashed watchdog check must not read as a pass.

Measured 2026-12-16, all three from the SAME root cause -- the resolve sweep
keyed on ABSENCE from the active set rather than on a check having run and
come back clean:

  1. a check that raised printed "all N checks passed" and exited 0;
  2. it wrote no alert row, so nothing recorded that it had not run;
  3. its OUTSTANDING alert was marked resolved -- the crash erased the
     finding it existed to re-confirm.

And because watchdog_alerts is SHARED with consistency_watchdog.py (which
writes and never resolves), the same predicate cleared every foreign alert
on every run: 61/61 over 30 days, median 1.2h after it was written, against
35%/19.9h for this script's own checks.
"""
import contextlib
import io
import sys

import watchdogs as W

FAILS = []


def check(cond, label):
    print(f'  {"PASS" if cond else "FAIL"}  {label}')
    if not cond:
        FAILS.append(label)


class _Resp:
    status_code = 200
    text = ''

    def __init__(self, payload=None):
        self._p = payload if payload is not None else []

    def json(self):
        return self._p


def _run(checks, unresolved):
    """Run run_all over `checks` with the HTTP layer faked out."""
    seen = {'patch': [], 'post': []}
    real = (W.requests.get, W.requests.patch, W.requests.post)
    W.requests.get = lambda url, **kw: _Resp(unresolved)
    W.requests.patch = lambda url, **kw: (seen['patch'].append(url), _Resp())[1]
    W.requests.post = lambda url, **kw: (seen['post'].append(kw.get('json')),
                                         _Resp())[1]
    orig = W.CHECKS
    try:
        W.CHECKS = checks
        # run_all prints ✓/🚨 to stdout. run_guard_tests.py captures a
        # suite's output and decodes it with the PARENT's locale encoding,
        # which on Windows is cp1252 and cannot decode an emoji -- the
        # reader thread then dies and the failure tail is lost for the one
        # suite that most needs it. Swallow the inner output; this test
        # asserts on the RETURN VALUE and the faked HTTP calls, never on
        # what was printed.
        with contextlib.redirect_stdout(io.StringIO()):
            rank, crashed = W.run_all(dry_run=False)
    finally:
        W.CHECKS = orig
        W.requests.get, W.requests.patch, W.requests.post = real
    return rank, crashed, seen


def _named(fn, name):
    fn.__name__ = f'check_{name}'
    return fn


print('=== watchdog: a crashed check is not a pass ===\n')

# ---------------------------------------------------------- a crash
crasher = _named(lambda: (_ for _ in ()).throw(RuntimeError('boom')), 'simulated')
rank, crashed, seen = _run([crasher], [{'id': 1, 'check_name': 'simulated'}])
check(crashed == ['simulated'],
      'a check that RAISES is reported in `crashed`, not swallowed')
check(seen['patch'] == [],
      'and its outstanding alert is NOT marked resolved — a crash may not '
      'erase the finding it was meant to re-confirm')
check(len(seen['post']) == 1
      and (seen['post'][0] or {}).get('severity') == 'CRITICAL'
      and (seen['post'][0] or {}).get('detail', {}).get('crashed') is True,
      'and it WRITES a CRITICAL alert row flagged crashed, so the gap is '
      'visible in watchdog_alerts too')

# ------------------------------------------------- a clean check resolves
clean = _named(lambda: None, 'simulated')
rank, crashed, seen = _run([clean], [{'id': 1, 'check_name': 'simulated'}])
check(crashed == [] and len(seen['patch']) == 1,
      'a check that RUNS AND PASSES does still resolve its own alert')

# ------------------------------------------- a foreign alert is untouched
rank, crashed, seen = _run([clean], [{'id': 7, 'check_name': 'badge_detail_drift'}])
check(seen['patch'] == [],
      'an alert this script does not own is left alone — watchdog_alerts is '
      'shared with consistency_watchdog.py, which never resolves anything')

# -------------------------------- --check X must not resolve the other 22
owned = sorted(c.__name__.replace('check_', '') for c in W.CHECKS)
rank, crashed, seen = _run([clean],
                           [{'id': i, 'check_name': n}
                            for i, n in enumerate(owned)])
check(seen['patch'] == [],
      'a single-check run resolves none of the other checks it did not run')

# ------------------------------------------------------ the exit contract
SRC = io.open('watchdogs.py', encoding='utf-8').read()
_code = [ln for ln in SRC.splitlines() if not ln.lstrip().startswith('#')]
check(any('rank == 3 or crashed' in ln for ln in _code),
      'main() exits non-zero when a check could not run — the 08-20 policy '
      'note promised this for four months and no line of code did it')
# Pin the PREDICATE LINE, not the prose. The first version banned the
# string 'not in active_check_names' across _code and went red on the
# docstring that EXPLAINS the fix -- docstring lines do not start with '#',
# so the comment stripper does not reach them. Same dead-sentinel shape as
# [[feedback_a_handler_sentinel_is_not_a_dead_expression]], and the second
# time it bit today.
_pred = [ln for ln in _code if "a.get('check_name')" in ln]
check(len(_pred) == 1
      and 'in passed_check_names' in _pred[0]
      and ' not in ' not in _pred[0],
      'the resolve predicate tests membership in the PASSED set, not '
      'absence from the active set')

# --------------------------------------- the assumption the sweep rests on
# `passed` is built from the FUNCTION name while alert rows carry
# result['check_name']. Resolving by function name is only correct if the
# two agree for every check that can trip.
mismatch = [c.__name__ for c in W.CHECKS
            if f"'check_name': '{c.__name__.replace('check_', '')}'" not in SRC
            and f'"check_name": "{c.__name__.replace("check_", "")}"' not in SRC]
check(not mismatch,
      f'every check names its alert after its own function, so resolving by '
      f'function name is sound ({len(W.CHECKS)} checks)')

print()
if FAILS:
    msg = f'*** {len(FAILS)} check(s) FAILED ***\n' + '\n'.join(
        f'  - {f}' for f in FAILS)
    print(msg)
    sys.stderr.write(msg + '\n')
    sys.exit(1)
print('all watchdog crash-handling guards pass')
