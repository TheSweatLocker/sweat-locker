"""Every scheduled script must import without a `.env` file present.

══ WHY THIS EXISTS ═══════════════════════════════════════════════════════
`.env` is gitignored, so it does NOT exist on a GitHub runner. The workflows
inject SUPABASE_URL / SUPABASE_KEY as step `env:` instead. A module that
reads `.env` with a bare `open()` therefore raises FileNotFoundError at
IMPORT time on every CI run, before a single line of its own logic executes.

Measured on 2026-12-06 from workflow_heartbeat:

    ncaab_engine_score.py - exit 1 after 0s

on EVERY ncaab_pipeline full/card_only run from 2026-12-01 onward, i.e. every
run since the file was added on 2026-11-30 (d43a456a). It had never once
written a row from CI. ncaab_game_context.engine_score read 0/24 on 12-03 and
14/18 on 12-04; the dates that looked healthy (12-01, 12-02, 12-05, 12-06)
were hand runs from Andy's machine, which HAS a .env.

The step carries `continue-on-error: true`, so the run stayed green the whole
time. `exit 1 after 0s` is the signature of an import crash, not a data
problem ([[feedback_exit_1_after_0s_is_an_import_crash]]) - the 0s duration
is the tell, and it sat in the heartbeat table for five days unread.

WHY A GREP WAS NOT ENOUGH. Fixing `ncaab_engine_score.py` alone did not fix
the outage. It loads `ncaab_engine_v1.py` through importlib at run time, and
THAT file carried the same bare open() spelled differently
(`open(Path(__file__).parent / '.env')` vs `open(_HERE / '.env')`), so a grep
for one spelling missed the other. Only actually importing the module with no
.env on disk finds every instance, including the ones reached indirectly.

So this test does that: for each script a workflow schedules, it runs
`python -c "import <mod>"` in a scratch directory that has no .env, with
credentials supplied through the environment exactly as CI does. A
FileNotFoundError naming .env is a failure. Anything else - including a
missing optional dependency or a module that legitimately refuses to run
outside its season - is not this test's business and is reported as a skip.

Usage:
    python test_dotenv_optional_in_ci.py            # scheduled scripts
    python test_dotenv_optional_in_ci.py --all       # every non-scratch .py
    python test_dotenv_optional_in_ci.py --self-test
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
WORKFLOWS = REPO / '.github' / 'workflows'

#: Scripts whose module-level code is deliberately heavy or interactive, so
#: importing them is not a cheap check. Each still has to be guarded; they are
#: covered by the static scan below instead of by an actual import.
IMPORT_SKIP: frozenset[str] = frozenset()

#: `mlb_pipeline/_*.py` is the gitignored scratch convention (CLAUDE.md).
#: Those files never run in CI, so an unguarded .env in one is harmless.
SCRATCH_PREFIX = '_'


def scheduled_scripts() -> list[str]:
    """Every `python <name>.py` a workflow file runs, deduped and sorted."""
    names: set[str] = set()
    if not WORKFLOWS.is_dir():
        return []
    for wf in sorted(WORKFLOWS.glob('*.yml')) + sorted(WORKFLOWS.glob('*.yaml')):
        text = wf.read_text(encoding='utf-8', errors='replace')
        for m in re.finditer(r'python3?\s+([A-Za-z0-9_]+\.py)', text):
            names.add(m.group(1))
    return sorted(n for n in names
                  if (HERE / n).exists() and not n.startswith(SCRATCH_PREFIX))


def unguarded_dotenv_opens(path: Path) -> list[tuple[int, str]]:
    """Lines that open a `.env` with no `exists()` guard nearby.

    The window runs 6 lines BACK and 3 lines FORWARD, because this codebase
    writes the guard both ways and a backward-only window is wrong:

        if _env.exists():                      # guard above
            for l in open(_HERE / '.env'):

        for _l in (open(os.path.join(_HERE, '.env'), encoding='utf-8')
                   if os.path.exists(...) else []):   # guard BELOW

    A backward-only scan reported 5 false positives on 2026-12-06
    (price_picks, promote_playbook_conviction, settle_prop_receipts,
    split_sharp_card_record, watchdog_external_sources) - every one of them
    already correct, with the conditional on the continuation line.

    This is the static half of the check; the import half below is what
    actually catches the indirect cases a text scan cannot see.
    """
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').split('\n')
    except OSError:
        return []
    out = []
    for i, line in enumerate(lines):
        # `[^'"]*` not `[^)]*`: the real spellings nest parentheses
        # (`open(Path(__file__).parent / '.env')`,
        # `open(os.path.join(_HERE, '.env'))`), and a paren-excluding class
        # silently misses exactly those - which is how ncaab_engine_v1.py
        # survived the first grep.
        if re.search(r"""open\([^'"]*['"]\.env['"]""", line) is None:
            continue
        window = '\n'.join(lines[max(0, i - 6):i + 4])
        # `exists(` not `exists()`: the guard is usually called with an
        # argument (`os.path.exists(os.path.join(_HERE, '.env'))`), so
        # matching the empty-paren spelling misses every os.path form and
        # reports it as unguarded.
        if ('exists(' in window or 'try:' in window
                or 'isfile' in window or 'load_dotenv' in window):
            continue
        out.append((i + 1, line.strip()))
    return out


def import_without_dotenv(name: str, timeout: int = 120) -> tuple[str, str]:
    """('pass'|'fail'|'skip', detail) for importing `name` with no .env.

    Runs in a temp directory holding a copy of the package so that
    `Path(__file__).parent / '.env'` resolves to a directory we control and
    can guarantee is .env-free. Copying the whole directory is the only way
    to be faithful: several modules importlib-load siblings by path at run
    time, and that indirect hop is exactly what a grep missed.
    """
    env = dict(os.environ)
    # Credentials as the workflow injects them. Absent from the real
    # environment, a placeholder still proves the .env read is optional,
    # which is all this test measures.
    env.setdefault('SUPABASE_URL', 'https://example.invalid')
    env.setdefault('SUPABASE_KEY', 'test-key-not-used')
    env.setdefault('SUPABASE_SERVICE_ROLE_KEY', 'test-key-not-used')
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    # A module that reaches the network at import time would make this test
    # slow and flaky rather than wrong; none currently do, and this keeps it
    # that way if one is added.
    env['SWEAT_IMPORT_CHECK'] = '1'

    with tempfile.TemporaryDirectory() as tmp:
        dst = Path(tmp) / 'pkg'
        shutil.copytree(HERE, dst,
                        ignore=shutil.ignore_patterns(
                            '.env', '*.env', '__pycache__', '*.pyc',
                            '.git', 'node_modules'))
        for stray in dst.rglob('.env'):
            stray.unlink()
        assert not (dst / '.env').exists()
        try:
            r = subprocess.run(
                [sys.executable, '-c',
                 f'import importlib.util,sys;'
                 f'spec=importlib.util.spec_from_file_location('
                 f'"m",r"{dst / name}");'
                 f'm=importlib.util.module_from_spec(spec);'
                 f'sys.modules["m"]=m;spec.loader.exec_module(m)'],
                cwd=str(dst), env=env, capture_output=True, text=True,
                timeout=timeout)
        except subprocess.TimeoutExpired:
            return 'skip', f'import exceeded {timeout}s'

    if r.returncode == 0:
        return 'pass', ''
    tail = (r.stderr or '')[-4000:]
    if 'FileNotFoundError' in tail and '.env' in tail:
        culprit = ''
        for ln in reversed(tail.split('\n')):
            m = re.search(r'File "([^"]+)", line (\d+)', ln)
            if m:
                culprit = f'{Path(m.group(1)).name}:{m.group(2)}'
                break
        return 'fail', f'FileNotFoundError on .env at {culprit or "?"}'
    first = next((l for l in reversed(tail.split('\n')) if l.strip()), '')
    return 'skip', f'other import error ({first.strip()[:90]})'


def _self_test() -> int:
    """Drives the static scanner over literals, so it is testable offline."""
    cases = []
    with tempfile.TemporaryDirectory() as tmp:
        def write(body: str) -> Path:
            p = Path(tmp) / f'c{len(cases)}.py'
            p.write_text(body, encoding='utf-8')
            return p

        cases.append(('bare open is flagged', bool(unguarded_dotenv_opens(
            write("for l in open(_HERE / '.env').read().split('\\n'):\n    pass\n")))))
        cases.append(('exists() guard passes', not unguarded_dotenv_opens(
            write("if _env.exists():\n"
                  "    for l in open(_HERE / '.env'):\n        pass\n"))))
        cases.append(('try/except guard passes', not unguarded_dotenv_opens(
            write("try:\n    open('.env')\nexcept OSError:\n    pass\n"))))
        cases.append(('load_dotenv nearby passes', not unguarded_dotenv_opens(
            write("load_dotenv()\nopen('.env')\n"))))
        cases.append(('Path spelling is flagged too', bool(
            unguarded_dotenv_opens(write(
                "for l in open(Path(__file__).parent / '.env').read():\n"
                "    pass\n")))))
        cases.append(('os.path.join spelling is flagged', bool(
            unguarded_dotenv_opens(write(
                "open(os.path.join(_HERE, '.env'), encoding='utf-8')\n")))))
        # The real shape of 5 files this scanner once false-positived on.
        cases.append(('a guard on the CONTINUATION line passes', not
                      unguarded_dotenv_opens(write(
                          "for _l in (open(os.path.join(_HERE, '.env'), "
                          "encoding='utf-8')\n"
                          "              if os.path.exists("
                          "os.path.join(_HERE, '.env')) else []):\n"
                          "    pass\n"))))
        # ...but a guard 10 lines BELOW is a different statement, not a guard.
        cases.append(('a distant forward guard does not count', bool(
            unguarded_dotenv_opens(write(
                "open('.env')\n" + ('y = 2\n' * 10)
                + "if os.path.exists('.env'):\n    pass\n")))))
        cases.append(('no .env read at all passes', not
                      unguarded_dotenv_opens(write("import os\n"))))
        # A guard 20 lines up must NOT count: that is a different code path.
        far = "if _env.exists():\n    pass\n" + ('x = 1\n' * 20) + \
              "open('.env')\n"
        cases.append(('a distant guard does not count',
                      bool(unguarded_dotenv_opens(write(far)))))
        cases.append(('scheduled_scripts finds real names',
                      'ncaab_engine_score.py' in scheduled_scripts()))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--all', action='store_true',
                    help='check every non-scratch .py, not just scheduled')
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--static-only', action='store_true',
                    help='skip the import probe (fast)')
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:                                          # noqa: BLE001
        pass
    if a.self_test:
        return _self_test()

    if a.all:
        targets = sorted(p.name for p in HERE.glob('*.py')
                         if not p.name.startswith(SCRATCH_PREFIX))
    else:
        targets = scheduled_scripts()
    print(f'=== .env must be optional · {len(targets)} '
          f'{"non-scratch" if a.all else "scheduled"} scripts ===')

    static_hits = {}
    for n in targets:
        hits = unguarded_dotenv_opens(HERE / n)
        if hits:
            static_hits[n] = hits
    if static_hits:
        print(f'\n  STATIC · {len(static_hits)} file(s) open .env unguarded:')
        for n, hits in sorted(static_hits.items()):
            for ln, txt in hits:
                print(f'    {n}:{ln}  {txt[:88]}')
    else:
        print('\n  STATIC · no unguarded .env open in any target')

    import_fails, skips = {}, {}
    if not a.static_only:
        print(f'\n  IMPORT · running {len(targets)} imports with no .env '
              f'on disk')
        for n in targets:
            verdict, detail = import_without_dotenv(n)
            if verdict == 'fail':
                import_fails[n] = detail
                print(f'    FAIL  {n}  {detail}')
            elif verdict == 'skip':
                skips[n] = detail
        if not import_fails:
            print('    no module raised FileNotFoundError on .env')
        if skips:
            print(f'\n  {len(skips)} import(s) failed for an unrelated '
                  f'reason and are NOT this test\'s finding:')
            for n, d in sorted(skips.items())[:12]:
                print(f'    skip  {n}  {d}')
            if len(skips) > 12:
                print(f'    ... and {len(skips) - 12} more')

    bad = set(static_hits) | set(import_fails)
    print(f'\n  {len(targets) - len(bad)}/{len(targets)} clean')
    if bad:
        print(f'  FINDING: {len(bad)} script(s) require a .env that CI does '
              f'not have: {", ".join(sorted(bad))}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
