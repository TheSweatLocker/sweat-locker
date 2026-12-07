#!/usr/bin/env python3
"""A pattern's POTD weight must come from a measurement, not a tier word.

== WHY (2026-12-07) ====================================================
Andy, after B317: "now fix the other surfaces that label themselves off a
count." audit_labels_gated_on_counts.py found COUNT_ONLY = 0 at the writers
and pointed here, where the same disease sat one stage on:

    mine_line_patterns   DISCOVERY -> VALIDATED at n >= 50 and
                         hit_rate >= BASELINE + 5, BASELINE = 50.0
    play_of_day          weight = 4 if tier == 'VALIDATED' else 2

Three measured facts, all in pattern_tier_standard's docstring:
  * 2SE at n=50 is +/-14.1pp, so +5pp could never clear it (55% needs n>396)
  * the bar was a COINFLIP; the bet costs -110, break-even 52.38%. 35 of the
    48 VALIDATED patterns do not beat the price.
  * 76.2% of the graded NCAAF sample was captured AFTER kickoff, because
    _dedupe_latest_per_game keeps the LATEST capture per game.

This pins the repair in both files, and pins that the promoting branch is
still REACHABLE -- a gate that can only refuse is not a gate, and the
pre-tip filter is meant to restore weight 4 by one frozenset.

AST, never a string scan: this file's own docstring contains every phrase a
scan would look for (feedback_a_detector_can_be_the_defect).
"""
from __future__ import annotations
import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def tree_of(name: str):
    return ast.parse((HERE / name).read_text(encoding='utf-8'))


def names_under(node) -> set:
    out = set()
    for x in ast.walk(node):
        if isinstance(x, ast.Name):
            out.add(x.id)
        elif isinstance(x, ast.Attribute):
            out.add(x.attr)
    return out


def assigns_to(tree, target: str) -> list:
    """Every value node assigned to `target`, including tuple unpacking.

    `a, b = f()` binds a through a Tuple target, so matching only bare
    Name targets missed `new_tier, _why = _pattern_tier(...)` and the
    check read as a failure while the code was correct.
    """
    out = []
    for x in ast.walk(tree):
        if not isinstance(x, ast.Assign):
            continue
        for t in x.targets:
            flat = (list(t.elts) if isinstance(t, (ast.Tuple, ast.List))
                    else [t])
            if any(isinstance(e, ast.Name) and e.id == target
                   for e in flat):
                out.append(x.value)
    return out


def nearest_if(tree):
    """{id(stmt): the If whose OWN body holds it} for every statement.

    Walking an If's body recursively attributes a nested branch's
    assignment to the outer condition -- which reported the DECAYED
    branch's `new_tier = 'VALIDATED'` against `current_tier == 'DECAYED'`
    instead of against the `_rt == 'VALIDATED'` that actually guards it.
    """
    owner = {}
    for x in ast.walk(tree):
        if not isinstance(x, ast.If):
            continue
        for st in list(x.body) + list(x.orelse):
            for sub in ast.walk(st):
                if isinstance(sub, ast.stmt):
                    # a deeper If claims its own statements afterwards,
                    # because ast.walk reaches it later; so only record
                    # the FIRST (outermost) claim, then let inner If
                    # bodies overwrite it.
                    owner[id(sub)] = x
    # second pass: inner wins
    for x in ast.walk(tree):
        if not isinstance(x, ast.If):
            continue
        for st in list(x.body) + list(x.orelse):
            for sub in ast.walk(st):
                if isinstance(sub, ast.stmt):
                    cur = owner.get(id(sub))
                    if cur is None or _depth(tree, x) >= _depth(tree, cur):
                        owner[id(sub)] = x
    return owner


def _depth(tree, node) -> int:
    """How many If statements enclose `node`, itself included."""
    best = 0
    for x in ast.walk(tree):
        if isinstance(x, ast.If) and any(y is node for y in ast.walk(x)):
            best += 1
    return best


def literal_ifexp_on(tree, const) -> list:
    """IfExp nodes whose body or orelse is the literal `const`."""
    out = []
    for x in ast.walk(tree):
        if isinstance(x, ast.IfExp):
            for side in (x.body, x.orelse):
                if isinstance(side, ast.Constant) and side.value == const:
                    out.append(x)
    return out


def self_test() -> list:
    c = []
    toy_bad = ("def f(pat):\n"
               "    weight = 4 if pat.get('tier') == 'VALIDATED' else 2\n"
               "    return weight\n")
    toy_good = ("def f(pat):\n"
                "    # 4 if tier == 'VALIDATED' -- only in this comment\n"
                "    weight = _pattern_weight(pat)\n"
                "    return weight\n")
    tb, tg = ast.parse(toy_bad), ast.parse(toy_good)
    c.append((len(assigns_to(tb, 'weight')) == 1
              and len(assigns_to(tg, 'weight')) == 1,
              'assigns_to finds the weight assignment in both toys'))
    c.append((bool(literal_ifexp_on(tb, 4)),
              'literal_ifexp_on finds the bad 4-or-2 conditional'))
    c.append((not literal_ifexp_on(tg, 4),
              'and finds none in the fixed toy, despite the comment'))
    c.append(('_pattern_weight' in names_under(assigns_to(tg, 'weight')[0]),
              'the fixed toy derives weight from the helper'))
    c.append(('VALIDATED' not in names_under(assigns_to(tg, 'weight')[0]),
              'and references no tier word in the expression'))
    _N = chr(10)
    tup = ast.parse('def f():' + _N + '    new_tier, why = g()' + _N)
    c.append((len(assigns_to(tup, 'new_tier')) == 1,
              'assigns_to sees a tuple-unpacking target'))
    nest = ast.parse('def f(a, b):' + _N
                     + "    if a == 'DECAYED':" + _N
                     + "        if b == 'VALIDATED':" + _N
                     + "            t = 'VALIDATED'" + _N)
    _own = nearest_if(nest)
    _asg = [x for x in ast.walk(nest) if isinstance(x, ast.Assign)][0]
    c.append(('b' in names_under(_own[id(_asg)].test),
              'nearest_if attributes the assignment to the INNER guard'))
    c.append((assigns_to(tg, 'nothing') == [],
              'assigns_to returns empty for an absent target'))
    return c


def live_test() -> list:
    c = []
    import pattern_tier_standard as P

    # --- the standard itself -----------------------------------------
    c.append((abs(P.breakeven_pct(-110) - 52.3809) < 0.001,
              'the standard prices -110 at 52.38%, not a coinflip'))
    c.append((P.COINFLIP_PCT == 50.0,
              'the coinflip is kept, labelled descriptive-only'))
    c.append((P.clears_price(55.0, 50) is False,
              'the OLD bar (55% at n=50) does not clear the price'))
    c.append((P.clears_price(None, 50) is None,
              'an unmeasurable pattern is None, not False'))
    c.append((P.PRETIP_VERIFIED == frozenset(),
              'PRETIP_VERIFIED is empty while the pre-tip filter is absent'))
    c.append((P.WEIGHT_VALIDATED == 4 and P.WEIGHT_UNPROVEN == 2,
              'the two weights are the ones POTD used'))

    # the promoting branch must remain reachable
    _save = P.PRETIP_VERIFIED
    try:
        P.PRETIP_VERIFIED = frozenset({'x'})
        t, _ = P.tier_for('x', 66.7, 165)
        promoted = (t == 'VALIDATED'
                    and P.weight_for({'name': 'x', 'hit_rate': 66.7,
                                      'n': 165}) == 4)
    finally:
        P.PRETIP_VERIFIED = _save
    c.append((promoted,
              'the gate still PROMOTES on a pre-tip verified powered '
              'sample -- it refuses, it is not switched off'))
    c.append((P.PRETIP_VERIFIED == frozenset(),
              'and the frozenset is restored'))

    # --- play_of_day --------------------------------------------------
    pod = tree_of('play_of_day.py')
    ws = assigns_to(pod, 'weight')
    c.append((bool(ws), 'play_of_day still assigns a pattern weight'))
    bad4 = [x for x in literal_ifexp_on(pod, 4)
            if 'VALIDATED' in {n.value for n in ast.walk(x)
                               if isinstance(n, ast.Constant)
                               and isinstance(n.value, str)}]
    c.append((not bad4,
              f'no `4 if tier == VALIDATED else 2` remains ({len(bad4)})'))
    uses_helper = any('_pattern_weight' in names_under(v) for v in ws)
    c.append((uses_helper,
              'the pattern weight comes from _pattern_weight'))
    # the import fallback must degrade to the CONSERVATIVE weight
    fb = [f for f in ast.walk(pod)
          if isinstance(f, ast.FunctionDef) and f.name == '_pattern_weight']
    c.append((len(fb) == 1, 'there is exactly one fallback _pattern_weight'))
    if fb:
        rets = [r.value.value for r in ast.walk(fb[0])
                if isinstance(r, ast.Return) and isinstance(r.value,
                                                            ast.Constant)]
        c.append((rets == [2],
                  f'and it degrades to the unproven weight 2, never 4 '
                  f'({rets})'))

    # --- mine_line_patterns -------------------------------------------
    mlp = tree_of('mine_line_patterns.py')
    nt = assigns_to(mlp, 'new_tier')
    c.append((bool(nt), 'mine_line_patterns still assigns new_tier'))
    # no promotion to VALIDATED from a bare threshold any more
    owner = nearest_if(mlp)
    promo = []
    for a in ast.walk(mlp):
        if not (isinstance(a, ast.Assign)
                and isinstance(a.value, ast.Constant)
                and a.value.value == 'VALIDATED'):
            continue
        guard = owner.get(id(a))
        terms = names_under(guard.test) if guard is not None else set()
        if not (terms & {'_pattern_tier', '_rt'}):
            promo.append((getattr(a, 'lineno', 0), sorted(terms)))
    c.append((not promo,
              f'every VALIDATED promotion goes through the standard '
              f'({promo})'))
    c.append((any('_pattern_tier' in names_under(v) for v in nt),
              'the DISCOVERY path calls _pattern_tier'))
    imports = {a.asname or a.name
               for x in ast.walk(mlp) if isinstance(x, ast.ImportFrom)
               and x.module == 'pattern_tier_standard' for a in x.names}
    c.append((bool(imports),
              f'it imports the standard ({sorted(imports)})'))

    # --- behaviour on the rows that are actually stored ---------------
    # Every one of the 48 rows stored VALIDATED on 2026-12-07 must now get
    # the unproven weight, because the measurement is read and not the word.
    for hit, n, label in ((66.7, 165, 'the best stored pattern'),
                          (55.7, 932, 'the largest stored sample'),
                          (53.5, 1669, 'the largest n of all')):
        w = P.weight_for({'name': 'auto_x', 'hit_rate': hit, 'n': n,
                          'tier': 'VALIDATED'})
        c.append((w == 2, f'{label} ({hit}% n={n}) votes at 2, not 4'))
    c.append((P.weight_for({'tier': 'VALIDATED'}) == 2,
              'a row with a tier word and no measurement votes at 2'))
    c.append((P.weight_for(None) == 2, 'junk votes at 2 and does not raise'))
    return c


def main() -> int:
    bad = 0
    tot = 0
    for label, rows in (('self-test', self_test()), ('live', live_test())):
        print(f'== {label} ==')
        for ok, m in rows:
            print(('  ok   ' if ok else '  FAIL ') + m)
            bad += 0 if ok else 1
            tot += 1
    print(f'{tot - bad}/{tot} checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
