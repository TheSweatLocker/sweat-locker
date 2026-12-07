#!/usr/bin/env python3
"""Find every evidence LABEL whose condition is a row COUNT and nothing else.

== WHY (2026-12-07) ====================================================
B317: generate_the_fade.graded_record set `confidence = 'established'` once a
POOLED count of fade receipts crossed 150. n=218 of anything says nothing
about whether the football fade works, and that one figure averaged NCAAF rl
+15.14% with NBA total -18.05%. Andy: "now fix the other surfaces that label
themselves off a count."

So this is the detector for the class, not another hand search. A string
scan cannot do it -- it would match the prose in this docstring, and it
cannot tell a label gated on `n >= 50` from one gated on `n >= 50 and
roi > 2*se`. Both contain the count.

== WHAT COUNTS AS THE DEFECT ===========================================
Three buckets, because they are not equally wrong:

  COUNT_ONLY    the label's condition references a count and NOTHING that
                measures performance. This is B317 exactly: a sample-size
                floor standing in for evidence.
  NO_DISPERSION the condition has a rate or an ROI but no standard error,
                z, confidence interval or split-half. It measures, but it
                cannot tell +15% on n=73 (2SE 22.04) from a real edge.
  OK            the condition carries a count, a measurement AND a
                dispersion term.

A floor answers "have we seen enough?". It never answers "did it work?".
"""
from __future__ import annotations
import argparse
import ast
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: Words that assert the evidence is settled (or explicitly not yet). A TIER
#: word like PRIME or STRONG is a ranking, not an evidence claim, so it is
#: deliberately absent -- those are B314's problem, not this one.
LABEL_WORDS = {
    'established', 'validated', 'unvalidated', 'anti_validated', 'proven',
    'verified', 'reliable', 'trusted', 'settled', 'tracking',
    'discovery', 'provisional', 'candidate',
}

#: == THE DIRECTION DECIDES WHETHER A COUNT IS WRONG (2026-12-07) =======
#: The first run of this detector reported 8 COUNT_ONLY sites and 7 of them
#: assigned `unvalidated`. That is the gate WORKING: refusing to claim
#: because n is too small is exactly what a sample floor is for
#: (feedback_a_missing_tier_can_be_the_gate_working). The defect is the
#: other direction -- PROMOTING to a settled label on a count alone, which
#: is what B317 found on the fade. So a count-only condition is only a
#: finding when the branch asserts a PROMOTING label.
PROMOTING = {'established', 'validated', 'proven', 'verified', 'reliable',
             'trusted', 'settled'}
WITHHOLDING = {'unvalidated', 'tracking', 'discovery', 'provisional',
               'candidate', 'anti_validated'}
#: 'confirmed' is deliberately NOT a label word. In this repo it names a
#: factual roster state far more often than an evidence claim --
#: lineup_state 'confirmed' in generate_props, a confirmed goalie in
#: generate_nhl_game_reads -- which is a fact about the world, not a claim
#: about evidence. Including it reported `if confirmed_game` as a finding,
#: and a detector that cries wolf on the intentional case is how a real one
#: stops being read (feedback_a_detector_can_be_the_defect).

#: Names and calls that are a COUNT of rows. `len(...)` is handled as a call.
COUNT_RE = re.compile(
    r'(^|_)(n|nn|cnt|count|counts|graded|rows|size|total|samples?|sample_n|'
    r'n_\w+|\w+_n|games?|legs?|obs|plays?)($|_)', re.I)
COUNT_HINT_RE = re.compile(r'(min_n|min_sample|min_rows|min_games|min_obs|'
                           r'sample_n|n_dec|n_total|n_priced|^n$)', re.I)

#: Names that MEASURE performance.
MEASURE_RE = re.compile(
    r'(hit|rate|roi|pct|percent|units|edge|win|cover|accuracy|acc|mae|corr|'
    r'prob|p_|ev\b|yield|profit|margin|score|'
    # hit rates in this repo are also written `hr`, `fade_hr`, `hr_rel`,
    # and edges as `disc_pp` / `edge_pp`. Without these the detector called
    # `fade_hr >= 0.65 and n >= 20` a COUNT_ONLY finding, which is wrong:
    # it measures, it just never quantifies the uncertainty.
    r'(^|_)hr($|_)|(^|_)pp($|_)|lift|diff|gap)', re.I)

#: Names that quantify UNCERTAINTY -- the thing that separates +15% on n=73
#: from an edge.
DISPERSION_RE = re.compile(
    r'(\bse\b|se2|stderr|std|sigma|\bz\b|z_|zscore|ci\b|conf_int|'
    r'two_se|2se|halves|split_half|pvalue|p_val|significan|variance|var\b|'
    r'verdict|passed)', re.I)


def classify_term(t: str) -> set:
    """The roles a single identifier plays. A name can be more than one."""
    roles = set()
    if DISPERSION_RE.search(t):
        roles.add('dispersion')
    if MEASURE_RE.search(t):
        roles.add('measure')
    if COUNT_HINT_RE.search(t) or COUNT_RE.search(t):
        roles.add('count')
    # A dispersion or measure reading wins over an accidental count match:
    # `hit_rate` contains no count, but `sample_n` and `n_dec` do, and
    # `n_priced` is a count even though "priced" is not a measure.
    if 'dispersion' in roles or 'measure' in roles:
        roles.discard('count') if not COUNT_HINT_RE.search(t) else None
    return roles


def terms_of(node) -> list:
    """Every identifier-ish term in a condition: names, attributes, calls."""
    out = []
    for x in ast.walk(node):
        if isinstance(x, ast.Name):
            out.append(x.id)
        elif isinstance(x, ast.Attribute):
            out.append(x.attr)
        elif isinstance(x, ast.Call):
            f = x.func
            nm = getattr(f, 'id', None) or getattr(f, 'attr', None)
            if nm:
                out.append('count__len' if nm == 'len' else nm)
        elif (isinstance(x, ast.Subscript)
              and isinstance(x.slice, ast.Constant)
              and isinstance(x.slice.value, str)):
            # A dict key like r['sample_n'] IS the term's real name. Only
            # the key, never every string in the condition: reading all of
            # them made `name in ('ncaab_projected_total', ...)` classify as
            # a count, because the signal's NAME contains the word total.
            out.append(x.slice.value)
    return out


def label_strings(node) -> set:
    """LABEL_WORDS asserted as string constants under a node."""
    out = set()
    for x in ast.walk(node):
        if isinstance(x, ast.Constant) and isinstance(x.value, str):
            v = x.value.strip().lower()
            if v in LABEL_WORDS:
                out.add(v)
    return out


def findings_for(src: str, path: str) -> list:
    """Every (if / ifexp) that asserts a label, with its condition's roles."""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [{'path': path, 'line': 0, 'bucket': 'PARSE_ERROR',
                 'labels': set(), 'roles': set(), 'cond': repr(e)[:80]}]
    out = []
    for x in ast.walk(tree):
        if isinstance(x, ast.IfExp):
            cond, bodies = x.test, [x.body, x.orelse]
        elif isinstance(x, ast.If):
            cond, bodies = x.test, list(x.body)
        else:
            continue
        # Labels asserted DIRECTLY by this branch. Walking the whole body of
        # a big `if` would attribute a nested branch's label to the outer
        # condition, so only the statements that assign or return are read.
        labels = set()
        for b in bodies:
            for st in ast.walk(b) if isinstance(b, ast.stmt) else [b]:
                if isinstance(st, (ast.Assign, ast.Return, ast.AugAssign)):
                    labels |= label_strings(st)
                elif isinstance(st, (ast.Constant, ast.IfExp, ast.Dict,
                                     ast.Call, ast.JoinedStr)):
                    labels |= label_strings(st)
        if not labels:
            continue
        roles = set()
        for t in terms_of(cond):
            roles |= classify_term(t)
        promotes = bool(labels & PROMOTING)
        if 'count' in roles and 'measure' not in roles:
            # A count may REFUSE a claim all day. It may not grant one.
            bucket = 'COUNT_ONLY' if promotes else 'REFUSAL_ON_COUNT'
        elif 'measure' in roles and 'dispersion' not in roles:
            bucket = ('NO_DISPERSION' if promotes
                      else 'REFUSAL_ON_MEASURE')
        elif 'measure' in roles:
            bucket = 'OK'
        else:
            bucket = 'NO_COUNT_NO_MEASURE'
        out.append({'path': path, 'line': getattr(x, 'lineno', 0),
                    'promotes': bool(labels & PROMOTING),
                    'bucket': bucket, 'labels': labels, 'roles': roles,
                    'cond': ast.unparse(cond)[:110]})
    return out


# ════════════════════════════════════════════════════════════════════════
def self_test() -> int:
    NL = chr(10)
    checks = []

    count_only = ("def f(n):\n"
                  "    return 'established' if n >= 150 else 'tracking'\n")
    with_rate = ("def f(n, hit_rate):\n"
                 "    if n >= 50 and hit_rate >= 55.0:\n"
                 "        tier = 'VALIDATED'\n"
                 "    return tier\n")
    powered = ("def f(n, roi, se2):\n"
               "    if n >= 200 and roi > 0 and abs(roi) > se2:\n"
               "        return 'established'\n"
               "    return 'tracking'\n")
    prose = ('"""A label gated on n >= 150 is established nonsense."""\n'
             "def f(x):\n"
             "    return x\n")
    tier_only = ("def f(n):\n"
                 "    return 'PRIME' if n >= 10 else 'LIGHT'\n")

    def one(src, want_bucket, msg, want_label=None):
        fs = findings_for(src, 't')
        if want_bucket is None:
            checks.append((not fs, msg))
            return
        got = [f for f in fs if f['bucket'] == want_bucket]
        ok = bool(got) and (want_label is None
                            or want_label in got[0]['labels'])
        checks.append((ok, msg + (f' (got {[f["bucket"] for f in fs]})'
                                  if not ok else '')))

    one(count_only, 'COUNT_ONLY', 'a label on n alone is COUNT_ONLY',
        'established')
    one(with_rate, 'NO_DISPERSION',
        'a label on n AND a hit rate is NO_DISPERSION', 'validated')
    one(powered, 'OK', 'a label on n, roi AND se2 is OK')
    one(prose, None, 'prose about a label in a docstring is not a finding')
    one(tier_only, None, 'a TIER word is not an evidence label')

    # len() must read as a count
    one("def f(rows):\n    return 'validated' if len(rows) > 30 else 'tracking'\n",
        'COUNT_ONLY', 'len(rows) reads as a count')
    # a dict-key condition must read its key, not the variable name
    one("def f(r):\n"
        "    return 'validated' if r['sample_n'] >= 50 else 'discovery'\n",
        'COUNT_ONLY', "r['sample_n'] reads as a count")
    one("def f(r):\n"
        "    return 'validated' if r['hit_rate'] >= 55 else 'discovery'\n",
        'NO_DISPERSION', "r['hit_rate'] reads as a measure")
    # an uppercase label in a different case still matches
    one("def f(n):\n    return 'Established' if n > 5 else 'x'\n",
        'COUNT_ONLY', 'the label match is case-insensitive')
    # a nested branch must not inherit the outer condition
    nested = ("def f(n, roi, se):\n"
              "    if n >= 30:\n"
              "        if roi > se:\n"
              "            return 'established'\n"
              "    return 'tracking'\n")
    fs = findings_for(nested, 't')
    checks.append((any(f['bucket'] == 'OK' for f in fs),
                   'the inner powered branch is recognised'))
    # classify_term
    checks.append(('count' in classify_term('sample_n'),
                   'sample_n classifies as a count'))
    checks.append(('measure' in classify_term('hit_rate')
                   and 'count' not in classify_term('hit_rate'),
                   'hit_rate is a measure and not a count'))
    checks.append(('dispersion' in classify_term('se2'),
                   'se2 classifies as dispersion'))
    checks.append(('count' in classify_term('n_priced'),
                   'n_priced is still a count despite "priced"'))
    checks.append((classify_term('matchup') == set(),
                   'an unrelated name classifies as nothing'))

    # the three classifier repairs, each named with the real case that
    # forced it, so a future edit cannot quietly undo one.
    one("def f(fade_hr, n):" + NL +
        "    return 'validated' if fade_hr >= 0.65 and n >= 20 else 'discovery'" + NL,
        'NO_DISPERSION', 'fade_hr reads as a measure, not a bare count')
    one("def f(hr_rel, n):" + NL +
        "    return 'validated' if hr_rel >= 0.033 and n >= 50 else 'discovery'" + NL,
        'NO_DISPERSION', 'hr_rel reads as a measure')
    one("def f(disc_pp, n):" + NL +
        "    return 'validated' if disc_pp <= -10.0 and n >= 30 else 'discovery'" + NL,
        'NO_DISPERSION', 'disc_pp reads as a measure')
    one("def f(name):" + NL +
        "    return 'anti_validated' if name in ('x_projected_total',) else 'x'" + NL,
        'NO_COUNT_NO_MEASURE',
        'a signal NAME containing the word total is not a row count')
    one("def f(confirmed_game):" + NL +
        "    return 'confirmed' if confirmed_game else 'projected'" + NL,
        None, 'a confirmed LINEUP is not an evidence label')
    checks.append(('count' not in classify_term('fade_hr'),
                   'fade_hr is not a count'))
    # the direction split: a count may refuse, never promote
    one("def f(n):" + NL +
        "    return 'unvalidated' if n < 15 else 'x'" + NL,
        'REFUSAL_ON_COUNT',
        'withholding a claim on a small n is the gate working')
    one("def f(n):" + NL +
        "    return 'validated' if n >= 50 else 'unvalidated'" + NL,
        'COUNT_ONLY',
        'granting a claim on a count alone is the finding')
    one("def f(n, hr):" + NL +
        "    return 'discovery' if hr < 0.5 else 'x'" + NL,
        'REFUSAL_ON_MEASURE',
        'withholding on a rate is not a promotion either')
    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} self-test checks pass')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--bucket', default='COUNT_ONLY',
                    help='COUNT_ONLY | NO_DISPERSION | OK | all')
    a = ap.parse_args()
    if a.self_test:
        return self_test()

    files = sorted(p for p in HERE.glob('*.py')
                   if not p.name.startswith(('test_', '_')))
    all_f = []
    for p in files:
        try:
            all_f += findings_for(p.read_text(encoding='utf-8', errors='ignore'),
                                  p.name)
        except OSError:
            continue

    buckets = {}
    for f in all_f:
        buckets.setdefault(f['bucket'], []).append(f)
    print(f'scanned {len(files)} files · {len(all_f)} label assertions')
    for b in ('COUNT_ONLY', 'NO_DISPERSION', 'OK',
              'REFUSAL_ON_COUNT', 'REFUSAL_ON_MEASURE',
              'NO_COUNT_NO_MEASURE', 'PARSE_ERROR'):
        print(f'  {b:21} {len(buckets.get(b, []))}')
    want = [b.strip() for b in (['COUNT_ONLY', 'NO_DISPERSION', 'OK',
                                 'REFUSAL_ON_COUNT',
                                 'REFUSAL_ON_MEASURE',
                                 'NO_COUNT_NO_MEASURE']
                                if a.bucket == 'all' else [a.bucket])]
    for b in want:
        rows = buckets.get(b, [])
        if not rows:
            continue
        print(f'\n== {b} ({len(rows)}) ==')
        for f in sorted(rows, key=lambda x: (x['path'], x['line'])):
            print(f'  {f["path"]}:{f["line"]}  {sorted(f["labels"])}')
            print(f'      if {f["cond"]}')
    # exit 1 = finding, the repo's detector convention
    return 1 if buckets.get('COUNT_ONLY') else 0


if __name__ == '__main__':
    raise SystemExit(main())
