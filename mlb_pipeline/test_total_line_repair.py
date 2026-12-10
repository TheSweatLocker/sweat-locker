"""A total pick's `line` comes from its LABEL, never from the current close.

══ WHY THIS EXISTS ═══════════════════════════════════════════════════════
`ncaab_resolve_primary_play` built total picks as
`'label': f'{side} {close_total}'` and never set `'line'`. posted_market_gate
then stamped them NO_LINE, so they could not publish and could not grade.

Measured 2026-12-06 over 2026-11-01..12-06:

    NCAAB   147 stored picks with line=None   (100 total, 46 rl, 1 bare total)
    NBA       0
    NCAAF     0
    NFL       0
    NHL       0

All 100 totals had close_total present and a label that already printed the
number. The other four sports were clean because repair_spread_labels.py is
scheduled for them -- and NCAAB was the only sport missing from its CFG
*and* totals the only pick shape it skipped, so registering NCAAB alone
would have repaired none of the 100.

THE RULE THIS PINS. The spread path rebuilds BOTH line and label from the
current close, which is correct for a label built before any line landed. A
total is the opposite case: the label already carries the number that was
PUBLISHED, and the close moves afterwards. Wyoming @ Denver on 2026-11-14
reads label 'Under 149.5' against a close_total now 150.5. Taking the close
would restate a published pick at a number nobody was offered, and a win at
a line nobody could take is not a win
([[feedback_grade_at_the_published_line]],
[[feedback_a_published_receipts_line_is_immutable]]).

So: parse the label; fall back to the close ONLY when the label carries no
number; and never rewrite a label that already had one.

No network, no writes.

Usage:
    python test_total_line_repair.py
"""
from __future__ import annotations

import importlib.util
import io
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name: str):
    """Import a sibling by path with placeholder credentials.

    The module reads SUPABASE_* at import. A placeholder is enough: nothing
    here makes a request.
    """
    import os
    os.environ.setdefault('SUPABASE_URL', 'https://example.invalid')
    os.environ.setdefault('SUPABASE_KEY', 'test-key-not-used')
    spec = importlib.util.spec_from_file_location(name, str(HERE / f'{name}.py'))
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:                                          # noqa: BLE001
        pass
    cases = []
    rep = _load('repair_spread_labels')
    lfl = rep._line_from_label

    # ── the label parser ────────────────────────────────────────────────
    cases.append(("'Under 149.5' -> 149.5", lfl('Under 149.5') == 149.5))
    cases.append(("'Over 133.5' -> 133.5", lfl('Over 133.5') == 133.5))
    cases.append(("'Under 168' -> 168 (integer total)", lfl('Under 168') == 168.0))
    cases.append(("a bare 'Under' -> None", lfl('Under') is None))
    cases.append(('None label -> None', lfl(None) is None))
    cases.append(('empty label -> None', lfl('') is None))
    # A team name with a digit must not donate its digit to a total line.
    # (No NCAAB total label is shaped this way, but the regex is shared.)
    cases.append(("'Under 145.5' beats a trailing note",
                  lfl('Under 145.5 (2/3 lenses)') == 145.5))

    # ── the published-number rule ───────────────────────────────────────
    # This is the whole point: label 149.5, close 150.5 -> 149.5 wins.
    label, close = 'Under 149.5', 150.5
    picked = lfl(label) if lfl(label) is not None else close
    cases.append(('label 149.5 vs moved close 150.5 -> keeps 149.5',
                  picked == 149.5))
    # And the close is used only when the label has nothing.
    label2, close2 = 'Under', 151.5
    picked2 = lfl(label2) if lfl(label2) is not None else close2
    cases.append(('bare label falls back to the close', picked2 == 151.5))

    # ── config and wiring ──────────────────────────────────────────────
    cases.append(('NCAAB is registered in CFG', 'NCAAB' in rep.CFG))
    cases.append(('NCAAB has a total column',
                  rep.TOTAL_COL.get('NCAAB') == 'close_total'))
    cases.append(('every CFG sport has a total column',
                  all(s in rep.TOTAL_COL for s in rep.CFG)))
    cases.append(('every CFG sport has a market code',
                  all(s in rep.MARKET_CODE for s in rep.CFG)))
    cases.append(("--sport accepts NCAAB",
                  'NCAAB' in sorted(rep.CFG)))

    src = io.open(HERE / 'repair_spread_labels.py', encoding='utf-8').read()
    cases.append(("the totals branch handles type 'total'",
                  "_ptype == 'total'" in src))
    cases.append(('the totals branch does NOT rewrite the label',
                  "'to': pp.get('label')" in src))

    # ── the writer that caused it ──────────────────────────────────────
    w = io.open(HERE / 'ncaab_resolve_primary_play.py', encoding='utf-8').read()
    # Strip comments so an explanatory note cannot satisfy the assertion.
    code = '\n'.join(l for l in w.split('\n')
                     if not l.lstrip().startswith('#'))
    # ══ 2026-12-10 · COUNTING LITERALS WENT STALE, AS COUNTING DOES ═════
    # This asserted `2 labels and 2 line assignments`, matching the exact
    # text "'label': f'{side} {close_total}'" and "'line': close_total,".
    # The writer then grew a THIRD total dict -- the _ensemble_all_markets
    # alternate -- which carries both a line and the cap but spells its
    # label "{'Over' if total_edge > 0 else 'Under'} {close_total}". So the
    # count read 2 labels against 3 lines and failed on a correct writer,
    # while the structural check below could not see that dict at all
    # because it only scanned `primary_play = {`. A guard that fails when
    # the code gets MORE right teaches people to ignore the suite.
    #
    # Replaced by the invariant the 12-06 bug actually was: a total pick
    # whose LABEL carries the number while `line` is unset is stamped
    # NO_LINE and can neither publish nor grade. So every total literal
    # must set `line` FROM close_total, and its label must be built from
    # the same name -- then the two agree by construction, whatever words
    # the label uses ([[feedback_fix_every_writer_to_the_table]]).
    #
    # Every dict literal that builds a pick, checked structurally rather
    # than by counting. A character class like [^{}]* cannot do this: the
    # literals hold f-strings whose own braces ({side}, {close_total}) end
    # the match immediately and it silently finds zero blocks, which passes
    # an `all()` over an empty list.
    #
    # Both assignment targets are matched. `primary_play` is the published
    # pick; `_alts[...]` is the counterfactual shadow record of the markets
    # we did NOT pick, which exists so the caps can one day be lifted -- a
    # shadow record with no line is not a record, so it is held to the line
    # rule too. Only the published literals must carry `_total_cap`: the
    # alternates are built AT the cap and never demote a live tier, so
    # there is no demotion for them to record.
    found = []
    for m in re.finditer(r"(primary_play|_alts\[[^\]]+\]) = \{", code):
        i = code.index('{', m.start())
        depth, j = 0, i
        while j < len(code):
            if code[j] == '{':
                depth += 1
            elif code[j] == '}':
                depth -= 1
                if depth == 0:
                    break
            j += 1
        found.append((m.group(1), code[i:j + 1]))
    blocks = [b for _t, b in found]
    pub = [b for t, b in found if t == 'primary_play']
    totals = [b for b in blocks if "'type': 'total'" in b]
    pub_totals = [b for t, b in found
                  if t == 'primary_play' and "'type': 'total'" in b]
    shadow_totals = [b for t, b in found
                     if t != 'primary_play' and "'type': 'total'" in b]
    cases.append((f'brace matcher finds every pick literal '
                  f'({len(blocks)} found, {len(pub)} published, '
                  f'{len(totals)} of type total)',
                  len(blocks) >= 6 and len(pub) >= 5
                  and len(pub_totals) >= 2 and len(shadow_totals) >= 1))
    # Lower bounds, not equalities. A count that pins the number fails the
    # day a branch is legitimately ADDED -- which is exactly how this suite
    # broke. The bound's job is only to prove the brace matcher found the
    # literals at all, because every assertion below is an all() that a
    # zero-length list would pass silently.
    cases.append((f'every total pick literal carries a line '
                  f'({len(totals)} checked)',
                  bool(totals) and all("'line'" in b for b in totals)))
    # The invariant the 12-06 bug was: the label carried the number and
    # `line` did not. Both must come from the SAME name, so they cannot
    # drift apart again and no label spelling can go stale.
    cases.append((f'every total literal sets line FROM close_total '
                  f'({len(totals)} checked)',
                  bool(totals)
                  and all("'line': close_total," in b for b in totals)))
    cases.append((f'every total literal builds its label from close_total '
                  f'({len(totals)} checked)',
                  bool(totals)
                  and all(re.search(r"'label':[^,]*close_total", b)
                          for b in totals)))
    # The ML literals must NOT gain a line - a moneyline has no number.
    mls = [b for b in blocks if "'type': 'ml'" in b]
    cases.append((f'no ml literal carries a line ({len(mls)} found)',
                  bool(mls) and not any("'line'" in b for b in mls)))

    # ── the tier cap the missing line was accidentally enforcing ────────
    # ncaab_game_context applies NCAAB_TOTAL_TIER_CAP; ncaab_resolve_primary_play
    # runs AFTER it and REPLACES primary_play, and never applied the cap. That
    # went unnoticed only because the same picks carried line=None, so
    # posted_market_gate stamped them NO_LINE and force-demoted the tier to
    # COVERAGE. Setting `line` removed that masking and put 6 uncapped UNDER
    # totals at PRIME/STRONG on the 12-06 board, so the cap has to be real in
    # BOTH writers ([[feedback_fix_every_writer_to_the_table]]).
    #
    # The cap stands on a measurement, restated here so raising it requires
    # replacing the number: stored NCAAB total picks graded at their PUBLISHED
    # line are 123-121, 50.4% (+-3.2) on n=244 against a 52.38% breakeven, and
    # prices cover only 71 of 244 so the ROI on them is not a record.
    ctxsrc = io.open(HERE / 'ncaab_game_context.py', encoding='utf-8').read()
    cases.append(("NCAAB_TOTAL_TIER_CAP is still COVERAGE",
                  'NCAAB_TOTAL_TIER_CAP = "COVERAGE"' in ctxsrc))
    cases.append(('the resolver imports the totals cap',
                  'NCAAB_TOTAL_TIER_CAP' in code))
    cases.append(('every total pick literal uses the cap, not a live tier',
                  bool(totals)
                  and all("'tier': NCAAB_TOTAL_TIER_CAP" in b for b in totals)))
    cases.append(('no total literal sets a bare tier variable',
                  bool(totals)
                  and not any("'tier': tier" in b for b in totals)))
    cases.append((f'every PUBLISHED total literal records why it was '
                  f'capped ({len(pub_totals)} checked)',
                  bool(pub_totals)
                  and all("'_total_cap'" in b for b in pub_totals)))
    # The alternates are built AT the cap, so there is no demotion to
    # record -- but they must not carry a live tier either, which the
    # cap assertion above already checks across every total literal.

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
