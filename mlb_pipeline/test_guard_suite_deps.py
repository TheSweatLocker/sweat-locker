"""Every guard suite must import under the deps daily_card.yml installs.

== 2026-12-06 . 14 RED RUNS IN ONE DAY FROM ONE MISSING PACKAGE ==========
`run_guard_tests.py` runs in exactly ONE workflow -- daily_card.yml -- which
installs:

    pip install requests python-dotenv python-dateutil pytz

The NCAAB MC dog-tail suite is `ncaab_mc_simulator.py --self-test`, and that
self-test is pure arithmetic: it drives calibrate_dog_tail with literals, no
sims and no numpy. But `import numpy as np` sat at MODULE level, so the
process died before main() ran:

    ModuleNotFoundError: No module named 'numpy'

Every daily_card run then failed the --gate step, turned red, and emailed
Andy: 14 on 12-06 alone, each exit 1 after 3-5 seconds. The duration is the
tell -- a suite that fails that fast never reached a test
([[feedback_exit_1_after_0s_is_an_import_crash]]).

WHY A LOCAL RUN CANNOT CATCH IT. This machine has numpy, scikit-learn and
bs4 installed, so the suite passes here and in a .env-stripped tree and in
any check that only varies the ENVIRONMENT VARIABLES. The variable that
matters is the installed PACKAGE SET, and nothing was comparing it to the
workflow's.

So this test reads the pip line out of daily_card.yml -- rather than
hardcoding it, which would drift the moment someone adds a package -- and
walks each suite's module-level imports transitively through local files.

WHAT IT DELIBERATELY ALLOWS: an import inside a function, a `try:` or an
`if:`. Those are the fix, not the bug -- numpy is now imported inside
simulate_game, which the self-test never calls.

USAGE
  python test_guard_suite_deps.py
  python test_guard_suite_deps.py --self-test
  python test_guard_suite_deps.py --verbose
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
RUNNER = HERE / 'run_guard_tests.py'
CARD = REPO / '.github' / 'workflows' / 'daily_card.yml'

# pip distribution name -> the name you actually import.
PIP_TO_IMPORT = {
    'python-dotenv': 'dotenv',
    'python-dateutil': 'dateutil',
    'beautifulsoup4': 'bs4',
    'scikit-learn': 'sklearn',
    'pillow': 'PIL',
    'pyyaml': 'yaml',
    'msgpack-python': 'msgpack',
}

_fail: list = []


def ck(cond, label, detail=''):
    if cond:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}' + (f' :: {detail}' if detail else ''))
        _fail.append(label)
    return bool(cond)


def read(p: Path) -> str:
    return io.open(p, encoding='utf-8').read()


def installed_imports(yml_text: str) -> set:
    """Import names daily_card.yml makes available."""
    names = set()
    for line in yml_text.split('\n'):
        m = re.search(r'pip install\s+(?:--\S+\s+)*(.+)$', line)
        if not m or 'upgrade pip' in line:
            continue
        for tok in m.group(1).split():
            if tok.startswith('-') or '=' in tok or '/' in tok:
                continue
            tok = tok.strip().lower()
            names.add(PIP_TO_IMPORT.get(tok, tok.replace('-', '_')))
    return names


def suite_scripts(runner_text: str) -> list:
    """The .py files run_guard_tests.py launches as subprocesses."""
    out = []
    for m in re.finditer(r"\[sys\.executable,\s*'([^']+\.py)'", runner_text):
        out.append(m.group(1))
    return sorted(set(out))


def toplevel_imports(src: str) -> set:
    """Module-level imports only.

    An import nested in a function, a `try:` or an `if:` is skipped on
    purpose: those degrade gracefully, which is what the fix looks like.
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    names = set()
    for node in tree.body:                 # body == module level, nothing nested
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module.split('.')[0])
    return names


def transitive(script: str, seen=None) -> set:
    """Third-party module-level imports reachable through LOCAL files."""
    seen = seen if seen is not None else set()
    p = HERE / script
    if script in seen or not p.exists():
        return set()
    seen.add(script)
    third = set()
    for name in toplevel_imports(read(p)):
        if name in sys.stdlib_module_names or name == '__future__':
            continue
        local = HERE / f'{name}.py'
        if local.exists():
            third |= transitive(f'{name}.py', seen)
        else:
            third.add(name)
    return third


def main_test(verbose: bool) -> None:
    print('== guard suites vs the packages daily_card.yml installs ==')
    if not ck(RUNNER.exists(), 'run_guard_tests.py exists'):
        return
    if not ck(CARD.exists(), 'daily_card.yml exists'):
        return
    allowed = installed_imports(read(CARD))
    print(f'  --   daily_card installs: {sorted(allowed)}')
    ck('requests' in allowed and 'dotenv' in allowed,
       'the pip line parsed (requests + dotenv found)',
       f'parsed {sorted(allowed)}')

    scripts = suite_scripts(read(RUNNER))
    ck(len(scripts) >= 20, f'found {len(scripts)} registered suites')

    bad = {}
    for s in scripts:
        missing = transitive(s) - allowed
        if verbose:
            print(f'  --   {s}: third-party {sorted(transitive(s))}')
        if missing:
            bad[s] = sorted(missing)
    ck(not bad,
       'every registered suite imports with only daily_card.yml deps',
       '; '.join(f'{k} needs {v}' for k, v in bad.items()))

    # The one that caused it, named so a regression is obvious.
    mc = HERE / 'ncaab_mc_simulator.py'
    if mc.exists():
        ck('numpy' not in toplevel_imports(read(mc)),
           'ncaab_mc_simulator imports numpy lazily, not at module level')
        ck('import numpy' in read(mc),
           'and it still imports numpy somewhere (the sims need it)')


def self_test() -> None:
    print('== self-test: can this detector FAIL? ==')
    ck(installed_imports('          pip install requests python-dotenv pytz')
       == {'requests', 'dotenv', 'pytz'},
       'pip line maps python-dotenv -> dotenv')
    ck('sklearn' in installed_imports('pip install scikit-learn numpy'),
       'scikit-learn -> sklearn')
    ck(installed_imports('python -m pip install --upgrade pip') == set(),
       'the "upgrade pip" line is not read as a package')
    ck(toplevel_imports('import numpy as np\n') == {'numpy'},
       'a module-level import is seen')
    ck(toplevel_imports('def f():\n    import numpy\n') == set(),
       'an import INSIDE a function is not flagged (that is the fix)')
    ck(toplevel_imports('try:\n    import numpy\nexcept ImportError:\n'
                        '    numpy = None\n') == set(),
       'a guarded import is not flagged')
    ck(toplevel_imports('from bs4 import BeautifulSoup\n') == {'bs4'},
       'a from-import is seen')
    ck(toplevel_imports('import os, sys\n') == {'os', 'sys'},
       'multiple names on one line are all seen')
    ck('os' in sys.stdlib_module_names and
       'numpy' not in sys.stdlib_module_names,
       'stdlib detection distinguishes os from numpy')
    ck(suite_scripts("('x', [sys.executable, 'test_a.py']),\n"
                     "('y', [sys.executable, 'test_b.py', '--self-test']),")
       == ['test_a.py', 'test_b.py'],
       'registered suites are found with or without extra args')
    ck(suite_scripts('nothing here') == [],
       'and an empty runner yields nothing (so the count check has teeth)')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--verbose', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        self_test()
    else:
        main_test(a.verbose)
    n = len(_fail)
    print(f'\n{"=" * 56}\n{"FAILED " + str(n) if n else "ALL PASS"}')
    for f in _fail:
        print(f'  - {f}')
    return 1 if n else 0


if __name__ == '__main__':
    raise SystemExit(main())
