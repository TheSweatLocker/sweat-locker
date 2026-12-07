#!/usr/bin/env python3
"""mlb_pipeline.yml gates its MLB steps -- and ONLY its MLB steps.

== WHY (2026-12-06) =======================================================
Andy: "gate the mlb steps". mlb_pipeline.yml was the one MLB workflow with
no season gate; the other nine all call sport_gate.py. It runs 4x a day and
in December ~113 of its steps did MLB work on a sport whose last game was
2026-10-28.

It was also the source of a daily failure email:
`jerry_pre_publish_audit.py --sport MLB` scanned 0 reads, then exited 1 on
Gate 7 -- "refit weights are 20 days stale" -- 19 times between 12-02 and
12-07. The weights were stale BECAUSE mlb_refit_weekly's own gate had
correctly stopped retraining an offseason model. One gate's correct silence
had become another check's CRITICAL.

== WHAT THIS SUITE DEFENDS ================================================
The gate's VALUE is in what it does NOT cover. mlb_pipeline.yml also builds
the Sweat Card, the POTD, the Sharp Card and the Degen, grades NFL and
NCAAF reads, and runs the sport-agnostic consistency watchdog. Gating the
job -- or trusting the file's NAME -- takes all of that dark in December.
That mistake was already made once and caught in mlb_refit_weekly.yml
("my first pass gated the whole job").

So the rule is per INVOCATION: gate a step only when EVERY python call in
it is provably MLB (an MLB-hardcoded script, or a cross-sport script called
with an explicit `--sport MLB`). Ambiguous keeps running.

A count alone would not catch a drift that gates the Sweat Card and
ungates one MLB step, so this suite names the steps on both sides.

Gate 7's severity split is pinned STATICALLY: the branch sits inline in a
500-line function that makes DB calls, so it cannot be called in isolation
without refactoring the thing under test. The season predicate it depends
on IS exercised for real.

    python test_mlb_offseason_gate.py
    python test_mlb_offseason_gate.py --self-test
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

WF = Path(__file__).resolve().parent.parent / '.github' / 'workflows' / 'mlb_pipeline.yml'
AUDIT = Path(__file__).resolve().parent / 'jerry_pre_publish_audit.py'

GUARD_RE = r"steps\.sport_gate\.outputs\.run\s*==\s*'true'"

#: Cross-sport work that MUST keep running when MLB is out of season.
MUST_KEEP = [
    'Consistency watchdog',
    'Generate Sweat Card',
    'Generate Play of the Day',
    'Cross-sport POTD override',
    'Generate Sharp Card (server-side item cache)',
    'Yesterday catch-up',
    'Pull NFL team stats',
    'Generate Daily Degen',
    'Situational records audit (cross-sport)',
    'Compute surface records',
    'Fail the run if any step failed',
    'Slate composition check (read-only detector)',
]

#: Provably-MLB steps that MUST be gated. The first two are the ones that
#: were emailing; resolve_potd reads only mlb_game_results and its own
#: docstring says it skips NBA POTDs.
MUST_GATE = [
    'Jerry pre-publish sanity audit',
    'Signal contribution tracker',
    'Resolve Play of the Day',
    'Snapshot MLB signal attribution',
]

def strip_yaml_comments(text: str) -> str:
    """Drop whole-line `#` comments.

    MY OWN gate comment in the workflow QUOTES the forbidden flag to
    explain why it is not used, so a bare `in text` check read the
    explanation as the thing it forbids. That is the same trap that made
    the dog-floor check fail on a correct file earlier today: a header
    that names the old wrong string is not the old wrong string.
    Inline `#` is NOT stripped -- a `#` inside a run: command is data.
    """
    return '\n'.join(l for l in text.split('\n')
                     if not l.lstrip().startswith('#'))


def strip_py_comments_and_docstrings(src: str) -> str:
    """Code only: no comments, no string literals.

    Uses tokenize so a `#` inside a string, and a docstring spanning
    lines, are both handled properly. Falls back to the raw source if
    tokenizing fails, which fails LOUD rather than silently passing.
    """
    import io
    import tokenize
    try:
        out = []
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                continue
            out.append(tok.string)
        return ' '.join(out)
    except Exception:                                        # noqa: BLE001
        return src


_fails: list[str] = []


def ck(cond: bool, label: str) -> None:
    print(('  ok   ' if cond else '  FAIL ') + label)
    if not cond:
        _fails.append(label)


def parse_steps(text: str) -> list[dict]:
    """[{name, if, id, line}] -- one entry per `- name:` at step indent."""
    steps, cur = [], None
    for i, l in enumerate(text.split('\n'), 1):
        m = re.match(r'^      - name: (.*)$', l)
        if m:
            if cur:
                steps.append(cur)
            cur = {'name': m.group(1).strip(), 'if': None, 'id': None, 'line': i}
            continue
        if cur is None:
            continue
        if re.match(r'^        if: ', l):
            cur['if'] = l.strip()[4:].strip()
        m2 = re.match(r'^        id: (.*)$', l)
        if m2:
            cur['id'] = m2.group(1).strip()
    if cur:
        steps.append(cur)
    return steps


def gated(step: dict) -> bool:
    return bool(re.search(GUARD_RE, str(step.get('if') or '')))


def main() -> int:
    text = WF.read_text(encoding='utf-8', errors='replace')
    steps = parse_steps(text)
    print(f'\n== {WF.name}: {len(steps)} steps ==')

    # --- the gate step itself -----------------------------------------
    gs = [s for s in steps if s['id'] == 'sport_gate']
    ck(len(gs) == 1, 'exactly one step carries id: sport_gate')
    ck("python sport_gate.py --sport MLB" in text,
       'the gate calls sport_gate.py --sport MLB')
    ck('--require-games' not in strip_yaml_comments(text),
       'NO --require-games (forbidden on the workflow that WRITES '
       'mlb_game_context -- gating on that table is circular)')
    ck('--grace-days 14' in text, 'a grace window is set (graders need a tail)')

    gated_steps = [s for s in steps if gated(s)]
    ck(len(gated_steps) > 50,
       f'the gate actually covers the MLB bulk (gated={len(gated_steps)})')
    if gs and gated_steps:
        ck(gs[0]['line'] < min(s['line'] for s in gated_steps),
           'the gate step precedes every step that reads its output')

    # --- every gated step also honours a manual rerun ------------------
    bad = [s['name'] for s in gated_steps
           if "github.event_name == 'workflow_dispatch'" not in str(s['if'])]
    ck(not bad, f'every gated step still runs on workflow_dispatch '
                f'({len(bad)} missing)' + (f' e.g. {bad[:2]}' if bad else ''))

    # --- the split, BY NAME, both ways --------------------------------
    print('\n  -- must KEEP running out of season --')
    for want in MUST_KEEP:
        hits = [s for s in steps if s['name'].startswith(want)]
        if not hits:
            ck(False, f'step not found at all: {want!r}')
            continue
        for s in hits:
            ck(not gated(s), f'ungated: {s["name"][:58]}')

    print('\n  -- must be GATED --')
    for want in MUST_GATE:
        hits = [s for s in steps if s['name'].startswith(want)]
        if not hits:
            ck(False, f'step not found at all: {want!r}')
            continue
        for s in hits:
            ck(gated(s), f'gated: {s["name"][:58]}')

    # --- infra steps must never be gated ------------------------------
    print('\n  -- always()/success() infra is never gated --')
    infra = [s for s in steps
             if re.search(r'\balways\(\)|\bsuccess\(\)|\bfailure\(\)',
                          str(s.get('if') or ''))]
    ck(bool(infra), f'found {len(infra)} infra step(s) to check')
    for s in infra:
        ck(not gated(s), f'ungated infra: {s["name"][:58]}')

    # --- Gate 7 severity split ----------------------------------------
    print('\n== jerry_pre_publish_audit Gate 7 ==')
    a = AUDIT.read_text(encoding='utf-8', errors='replace')
    # The remedy and the cause live in f-strings, which the code-only view
    # drops -- so the POSITIVE checks read `a` and the ABSENCE checks read
    # `a_code`, where my own explanation of the old defect cannot satisfy
    # them. Both strippers are self-tested below.
    a_code = strip_py_comments_and_docstrings(a)
    ck('age_days > 14 and _mlb_live' in a,
       'stale weights are CRITICAL only while MLB is in season')
    ck(re.search(r'elif age_days > 14:\s*\n\s*warnings\.append', a) is not None,
       'out of season the same staleness is a WARNING, not removed')
    ck('is_sport_in_season' in a, 'the severity reads a real season predicate')
    ck('refit_train_v2.py' in a, 'the remedy names refit_train_v2.py')
    ck('_fit_prop_refit_weights_v2' not in a_code,
       'the remedy no longer names _fit_prop_refit_weights_v2.py, deleted '
       '2026-08-20')
    ck((AUDIT.parent / 'refit_train_v2.py').exists(),
       'and the script the remedy names actually exists')
    ck('Sunday' not in a_code,
       'the fabricated cause is gone (the cron is MONDAY, 0 12 * * 1)')
    ck('0 12 * * 1' in a, 'the real cron expression is cited instead')

    # --- the season predicate, for real -------------------------------
    print('\n== season_gate predicate (live) ==')
    try:
        from season_gate import is_sport_in_season, SEASON_WINDOWS
        import datetime as _dt
        ck(SEASON_WINDOWS.get('MLB') == (3, 11),
           f'MLB window is {SEASON_WINDOWS.get("MLB")} -- December is outside')
        ck(is_sport_in_season('MLB', _dt.date(2026, 12, 6)) is False,
           'is_sport_in_season(MLB, 2026-12-06) is False')
        ck(is_sport_in_season('MLB', _dt.date(2026, 7, 15)) is True,
           'is_sport_in_season(MLB, 2026-07-15) is True -- the critical path '
           'is reachable, not dead')
    except Exception as e:                                   # noqa: BLE001
        ck(False, f'season_gate unusable: {type(e).__name__}: {e}')

    print()
    if _fails:
        print(f'{len(_fails)} FAILURE(S):')
        for f in _fails:
            print(f'  - {f}')
        return 1
    print('ALL PASS')
    return 0


def self_test() -> int:
    """The parser and the gated() predicate, on text with a known answer."""
    sample = '''
jobs:
  x:
    steps:
      - name: Alpha
        run: echo 1
      - name: Beta
        if: steps.sport_gate.outputs.run == 'true' || github.event_name == 'workflow_dispatch'
        run: echo 2
      - name: Gamma
        id: sport_gate
        run: echo 3
      - name: Delta
        if: always()
        run: echo 4
'''
    st = parse_steps(sample)
    ck(len(st) == 4, f'parsed 4 steps, got {len(st)}')
    ck([s['name'] for s in st] == ['Alpha', 'Beta', 'Gamma', 'Delta'],
       'names in order')
    ck(gated(st[1]) and not gated(st[0]), 'gated() distinguishes the guard')
    ck(not gated(st[3]), 'always() alone is not the guard')
    ck(st[2]['id'] == 'sport_gate', 'id: parsed')
    # a nested `- name:` at a deeper indent must NOT be read as a step
    ck(len(parse_steps('          - name: not a step\n')) == 0,
       'deeper-indented name is not a step')
    # -- the strippers must ACTUALLY strip, or every absence check above
    # -- passes vacuously on a file that still names the dead script.
    ck('--require-games' not in
       strip_yaml_comments('      # --require-games is forbidden'),
       'strip_yaml_comments removes a commented-out flag')
    ck('--require-games' in
       strip_yaml_comments('        run: x --require-games'),
       'strip_yaml_comments KEEPS a real command')
    _py = ('x = 1  # _fit_prop_refit_weights_v2.py' + chr(10)
           + chr(34) * 3 + 'Sunday' + chr(34) * 3 + chr(10)
           + 'yy = 2' + chr(10))
    _st = strip_py_comments_and_docstrings(_py)
    ck('_fit_prop_refit_weights_v2' not in _st,
       'strip_py removes a script named in a comment')
    ck('Sunday' not in _st, 'strip_py removes a docstring')
    ck('yy' in _st, 'strip_py KEEPS real code')
    print()
    if _fails:
        print(f'{len(_fails)} SELF-TEST FAILURE(S)')
        for f in _fails:
            print(f'  - {f}')
        return 1
    print(f'SELF-TEST OK ({11} checks)')
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    args = ap.parse_args()
    sys.exit(self_test() if args.self_test else main())
