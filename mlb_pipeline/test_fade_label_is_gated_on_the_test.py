#!/usr/bin/env python3
"""The fade surface's `established` label must be a MEASUREMENT, not a count.

== WHY (2026-12-07) ====================================================
generate_the_fade.graded_record() gated `confidence` on TRACKING_MIN_N = 150
applied to a POOLED count of every fade receipt in every sport and market.
On 2026-12-07 that pool held 218 graded legs, so the tab had already stopped
saying `tracking` and was presenting 115-102-3 / 53.0% as settled. Inside
that one figure:

    NCAAF rl    44-29    n$=73   +15.14%   <- the actual hypothesis
    NBA   rl    40-35    n$=75    +1.97%
    NHL   total 16-14-3  n$=33    +4.42%
    NBA   total 12-16    n$=28   -18.05%

A count of 218 says nothing about whether the football fade works, and one
weight cannot carry two markets. Andy, 2026-12-07, chose options (a)+(b) of
the three forward_test_fade.SPEC printed: run the test across two football
seasons, and keep the surface `tracking` until it PASSES.

So this file pins three things that are easy to undo by accident:
  1. confidence is derived from FADE_FORWARD_TEST['status'], never from a
     receipt count, and the gate ACTS in both directions.
  2. the flat -110 is gone from the record -- it was computing units at
     100/110 while pick_odds sat in the same query, and a flat price
     assumption has inverted a record in this repo before.
  3. hit_rate and roi_pct share ONE denominator and unpriced legs are
     counted and excluded, never priced.

AST, not a string scan: a string scan of this file would match its own
comments above (feedback_a_detector_can_be_the_defect).
"""
from __future__ import annotations
import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

REQUIRED_FT_KEYS = ('spec_hash', 'test_hash', 'status', 'window_start',
                    'first_read', 'hard_stop', 'verdict_min_n',
                    'passed_cells')


def func_node(src: str, name: str):
    """The FunctionDef node for `name`, or None."""
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return n
    return None


def names_in(node) -> set:
    """Every Name id referenced under a node. Comments cannot appear here."""
    return {x.id for x in ast.walk(node) if isinstance(x, ast.Name)}


def ratio_literals(node) -> list:
    """Numeric a/b divisions written in CODE under a node.

    Catches the flat-price shape 100 / 110 (and 100/110.0) wherever it is
    written as a literal division. A number inside a STRING is not a
    division node, so prose about -110 cannot trip this.
    """
    out = []
    for x in ast.walk(node):
        if (isinstance(x, ast.BinOp) and isinstance(x.op, ast.Div)
                and isinstance(x.left, ast.Constant)
                and isinstance(x.right, ast.Constant)
                and isinstance(x.left.value, (int, float))
                and isinstance(x.right.value, (int, float))):
            out.append((x.left.value, x.right.value))
    return out


def keyword_to(node, fn: str, kw: str):
    """The value node of keyword/dict key `kw` in a call to `fn` under node."""
    for x in ast.walk(node):
        if not isinstance(x, ast.Call):
            continue
        f = x.func
        if getattr(f, 'id', None) != fn and getattr(f, 'attr', None) != fn:
            continue
        for a in x.args:
            if isinstance(a, ast.Dict):
                for k, v in zip(a.keys, a.values):
                    if isinstance(k, ast.Constant) and k.value == kw:
                        return v
    return None


def assigned_strings(node, target: str) -> set:
    """Every string constant under an out['target'] style assignment.

    Deliberately a REACHABILITY test: it answers "can this key still
    take both labels", not "which strings are the labels". Callers
    use >=, because the condition's own strings come along too.
    """
    out = set()
    for x in ast.walk(node):
        if not isinstance(x, ast.Assign):
            continue
        for t in x.targets:
            if (isinstance(t, ast.Subscript)
                    and isinstance(t.slice, ast.Constant)
                    and t.slice.value == target):
                for c in ast.walk(x.value):
                    if isinstance(c, ast.Constant) and isinstance(c.value, str):
                        out.add(c.value)
    return out


def confidence_expr(fn_node):
    """The value node assigned to the 'confidence' key, however written."""
    for x in ast.walk(fn_node):
        if (isinstance(x, ast.Assign) and len(x.targets) == 1
                and isinstance(x.targets[0], ast.Subscript)
                and isinstance(x.targets[0].slice, ast.Constant)
                and x.targets[0].slice.value == 'confidence'):
            return x.value
    # or as a dict literal key in the return
    for x in ast.walk(fn_node):
        if isinstance(x, ast.Dict):
            for k, v in zip(x.keys, x.values):
                if isinstance(k, ast.Constant) and k.value == 'confidence':
                    return v
    return None


# ══════════════════════════════════════════════════════════════════════
def self_test() -> list:
    """The helpers above, on sources whose answers are known."""
    c = []

    toy_bad = (
        "TRACKING_MIN_N = 150\n"
        "def graded_record():\n"
        "    out = {}\n"
        "    units = (w * (100 / 110.0)) - l\n"
        "    out['confidence'] = 'tracking' if n < TRACKING_MIN_N else 'ok'\n"
        "    return out\n")
    toy_good = (
        "FADE_FORWARD_TEST = {'status': 'running'}\n"
        "TRACKING_MIN_N = 150\n"
        "def graded_record():\n"
        "    # 100 / 110 and TRACKING_MIN_N named only in this comment\n"
        "    out = {'note': 'not a flat 100/110 assumption'}\n"
        "    out['confidence'] = ('established'\n"
        "                         if FADE_FORWARD_TEST['status'] == 'passed'\n"
        "                         else 'tracking')\n"
        "    return out\n")

    fb = func_node(toy_bad, 'graded_record')
    fg = func_node(toy_good, 'graded_record')
    c.append((fb is not None and fg is not None,
              'func_node finds the function in both toys'))
    c.append((func_node(toy_good, 'nope') is None,
              'func_node returns None for an absent function'))
    c.append(((100, 110.0) in ratio_literals(fb),
              'ratio_literals finds the flat 100/110 in code'))
    c.append((ratio_literals(fg) == [],
              'ratio_literals ignores 100/110 written in a comment or string'))
    c.append(('TRACKING_MIN_N' in names_in(confidence_expr(fb)),
              'the bad toy confidence reads TRACKING_MIN_N'))
    c.append(('TRACKING_MIN_N' not in names_in(confidence_expr(fg)),
              'the good toy confidence does not, despite the comment'))
    c.append(('FADE_FORWARD_TEST' in names_in(confidence_expr(fg)),
              'the good toy confidence reads FADE_FORWARD_TEST'))
    # The helper collects EVERY string under the assigned value, so the
    # set also holds 'status' and 'passed' from the condition. It is a
    # reachability test -- both labels present -- not an exact listing,
    # and the live check uses the same >= form.
    _lbl = assigned_strings(fg, 'confidence')
    c.append((_lbl >= {'established', 'tracking'},
              f'assigned_strings reads both label values ({sorted(_lbl)})'))
    c.append((assigned_strings(fg, 'nothing_here') == set(),
              'assigned_strings returns empty for an unassigned key'))
    c.append((keyword_to(fg, 'nothing', 'x') is None,
              'keyword_to returns None when the call is absent'))
    return c


def live_test() -> list:
    c = []
    src = (HERE / 'generate_the_fade.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    import generate_the_fade as g
    import forward_test_fade as ft

    # --- 1. the declaration ------------------------------------------
    ftd = getattr(g, 'FADE_FORWARD_TEST', None)
    c.append((isinstance(ftd, dict), 'FADE_FORWARD_TEST is declared'))
    c.append((isinstance(ftd, dict)
              and all(k in ftd for k in REQUIRED_FT_KEYS),
              f'it carries every required key {list(REQUIRED_FT_KEYS)}'))
    c.append((isinstance(ftd, dict) and ftd.get('status') in
              ('running', 'passed', 'failed', 'incomplete'),
              f'status is a known value ({ftd.get("status") if ftd else None})'))
    c.append((isinstance(ftd, dict)
              and ftd.get('spec_hash') == ft.SPEC_HASH
              and ftd.get('test_hash') == ft.TEST_HASH,
              'it cites the live spec AND schedule hashes'))

    # --- 2. the label is not a count ---------------------------------
    fn = func_node(src, 'graded_record')
    c.append((fn is not None, 'graded_record parses'))
    ce = confidence_expr(fn) if fn else None
    c.append((ce is not None, 'graded_record assigns a confidence label'))
    if ce is not None:
        nm = names_in(ce)
        c.append(('FADE_FORWARD_TEST' in nm,
                  'confidence is derived from FADE_FORWARD_TEST'))
        c.append(('TRACKING_MIN_N' not in nm,
                  'confidence does NOT read TRACKING_MIN_N (the count)'))
        c.append((assigned_strings(fn, 'confidence') >= {'established',
                                                         'tracking'},
                  'both labels are still reachable -- the gate acts in '
                  'both directions, it does not hardcode tracking'))

    # TRACKING_MIN_N may be PUBLISHED but must gate nothing: no comparison
    # against it anywhere in the function.
    cmps = []
    if fn:
        for x in ast.walk(fn):
            if isinstance(x, ast.Compare) and 'TRACKING_MIN_N' in names_in(x):
                cmps.append(ast.dump(x)[:60])
    c.append((not cmps, f'TRACKING_MIN_N is compared nowhere in '
                        f'graded_record ({len(cmps)} found)'))

    # --- 3. no flat price --------------------------------------------
    flats = ratio_literals(fn) if fn else []
    c.append((not any(abs(a / b - 100 / 110.0) < 1e-9
                      for a, b in flats if b),
              f'no flat -110 ratio in graded_record ({flats})'))
    sel = keyword_to(fn, 'page', 'select') if fn else None
    c.append((sel is not None and isinstance(sel, ast.Constant)
              and 'pick_odds' in sel.value,
              'the record still SELECTS pick_odds'))
    c.append((fn is not None and 'pick_odds' in
              {x.value for x in ast.walk(fn)
               if isinstance(x, ast.Constant) and isinstance(x.value, str)}
              and sum(1 for x in ast.walk(fn)
                      if isinstance(x, ast.Constant)
                      and x.value == 'pick_odds') >= 1,
              'and reads it rather than leaving it in the select'))

    # offset paging is only deterministic under an order, and this table
    # grows for two seasons from here.
    order = keyword_to(fn, 'page', 'order') if fn else None
    c.append((order is not None, 'the record read passes an order to page()'))

    # --- 4. one denominator, and the cells ---------------------------
    keys = set()
    if fn:
        for x in ast.walk(fn):
            if isinstance(x, ast.Constant) and isinstance(x.value, str):
                keys.add(x.value)
    for k in ('n_priced', 'unpriced', 'by_cell', 'roi_basis'):
        c.append((k in keys, f'the payload carries {k}'))

    # --- 5. behaviour, on a fixture: the gate acts both ways ---------
    fixture = [
        {'result': 'WIN', 'pick_odds': -110, 'game_date': '2026-12-10',
         'sport': 'NCAAF', 'market': 'rl'},
        {'result': 'LOSS', 'pick_odds': -110, 'game_date': '2026-12-10',
         'sport': 'NCAAF', 'market': 'rl'},
        {'result': 'WIN', 'pick_odds': +120, 'game_date': '2026-12-10',
         'sport': 'NBA', 'market': 'rl'},
        {'result': 'LOSS', 'pick_odds': None, 'game_date': '2026-12-10',
         'sport': 'NBA', 'market': 'rl'},
        {'result': 'PENDING', 'pick_odds': -110, 'game_date': '2026-12-10',
         'sport': 'NBA', 'market': 'rl'},
    ]
    _page, _ft = g.page, dict(g.FADE_FORWARD_TEST)
    try:
        g.page = lambda t, p: list(fixture)
        g.FADE_FORWARD_TEST['status'] = 'running'
        r_run = g.graded_record()
        g.FADE_FORWARD_TEST['status'] = 'passed'
        r_pass = g.graded_record()
    finally:
        g.page = _page
        g.FADE_FORWARD_TEST.clear()
        g.FADE_FORWARD_TEST.update(_ft)

    c.append((r_run['confidence'] == 'tracking',
              'status=running -> the surface reads tracking'))
    c.append((r_pass['confidence'] == 'established',
              'status=passed  -> and established, so the gate is not a '
              'hardcoded label'))
    c.append((r_run['unpriced'] == 1 and r_run['n_priced'] == 3,
              f'the unpriced leg is COUNTED and EXCLUDED '
              f'(unpriced={r_run["unpriced"]}, n_priced={r_run["n_priced"]})'))
    c.append((r_run['graded'] == 3,
              f'the ungraded PENDING row is not evidence '
              f'(graded={r_run["graded"]})'))
    # hit and roi on the SAME rows: 2 wins / 3 priced decisions
    c.append((abs(r_run['hit_rate'] - 66.7) < 0.1,
              f'hit_rate is on the priced denominator '
              f'({r_run["hit_rate"]}%, expected 66.7)'))
    exp_roi = round(100 * (100 / 110.0 - 1.0 + 1.2) / 3, 1)
    c.append((abs(r_run['roi_pct'] - exp_roi) < 0.1,
              f'roi is at the stored odds, not a flat price '
              f'({r_run["roi_pct"]}%, expected {exp_roi})'))
    c.append((set(r_run['by_cell']) == {'NCAAF/rl', 'NBA/rl'},
              f'by_cell splits the pool ({sorted(r_run["by_cell"])})'))
    c.append((r_run['by_cell']['NCAAF/rl']['n_priced'] == 2
              and r_run['by_cell']['NBA/rl']['n_priced'] == 1,
              'and each cell counts only its own legs'))
    c.append((r_run['forward_test']['status'] == 'running'
              and r_run['forward_test'] is not g.FADE_FORWARD_TEST,
              'forward_test is published as a COPY, so a consumer cannot '
              'mutate the module constant'))
    return c


def main() -> int:
    rows = [('self-test', self_test()), ('live', live_test())]
    bad = 0
    for label, checks in rows:
        print(f'== {label} ==')
        for ok, m in checks:
            print(('  ok   ' if ok else '  FAIL ') + m)
            bad += 0 if ok else 1
    tot = sum(len(x) for _, x in rows)
    print(f'{tot - bad}/{tot} checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
