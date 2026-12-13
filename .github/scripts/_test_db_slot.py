#!/usr/bin/env python3
"""Pins db_slot_probe.summarize() — the arithmetic the gate decides on.

Run: python .github/scripts/_test_db_slot.py
"""
import importlib.util
import pathlib
import sys

_p = pathlib.Path(__file__).with_name('db_slot_probe.py')
_spec = importlib.util.spec_from_file_location('db_slot_probe', _p)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

fails = []


def check(name, got, want):
    ok = got == want
    print(('  ok   ' if ok else '  FAIL ') + name)
    if not ok:
        print(f'         got  {got!r}\n         want {want!r}')
        fails.append(name)


def runs(*specs):
    return {'workflow_runs': [
        {'id': i, 'path': f'.github/workflows/{f}', 'name': n}
        for i, f, n in specs]}


print('db_slot probe')

# --- membership -------------------------------------------------------------
check('only heavy workflows count',
      m.summarize(runs((10, 'mlb_pipeline.yml', 'MLB'),
                       (11, 'the_fade.yml', 'Fade'),
                       (12, 'pregame_lines.yml', 'Pre')), self_id=99),
      '1|1|MLB')

check('a path with no directory still resolves',
      m.summarize({'workflow_runs': [
          {'id': 10, 'path': 'mlb_pipeline.yml', 'name': 'MLB'}]}, self_id=99),
      '1|1|MLB')

check('empty slate reads zero',
      m.summarize({'workflow_runs': []}, self_id=99), '0|0|')

check('a missing workflow_runs key is zero, not a crash',
      m.summarize({}, self_id=99), '0|0|')

# --- self-exclusion ---------------------------------------------------------
check('this run never counts itself',
      m.summarize(runs((50, 'mlb_pipeline.yml', 'MLB'),
                       (51, 'daily_card.yml', 'Card')), self_id=50),
      '1|0|Card')

check('self id compares across int/str',
      m.summarize(runs((50, 'mlb_pipeline.yml', 'MLB')), self_id='50'),
      '0|0|')

# --- the age rank that breaks the start-together tie ------------------------
# Two jobs start in the same second with cap 2. Each sees 2 others. Without a
# rank both would wait and a slot would idle; with it, the two OLDEST proceed
# and the youngest waits — and each reaches that answer on its own.
three = runs((100, 'mlb_pipeline.yml', 'MLB'),
             (200, 'nfl_pipeline.yml', 'NFL'),
             (300, 'nightly_cross_sport.yml', 'Nightly'))
check('oldest of three: rank 0 -> proceeds under cap 2',
      m.summarize(three, self_id=100), '2|0|NFL, Nightly')
check('middle of three: rank 1 -> proceeds under cap 2',
      m.summarize(three, self_id=200), '2|1|MLB, Nightly')
check('youngest of three: rank 2 -> waits under cap 2',
      m.summarize(three, self_id=300), '2|2|MLB, NFL')

# Exactly cap-many proceed: ranks 0 and 1 only.
proceed = [sid for sid in (100, 200, 300)
           if int(m.summarize(three, self_id=sid).split('|')[1]) < 2]
check('exactly 2 of 3 proceed under cap 2', proceed, [100, 200])

# --- degenerate ids ---------------------------------------------------------
check('an unparseable self id counts everyone ahead (waits, not barges)',
      m.summarize(runs((100, 'mlb_pipeline.yml', 'MLB'),
                       (200, 'nfl_pipeline.yml', 'NFL')), self_id='abc'),
      '2|2|MLB, NFL')

check('a run with a null id is treated as ahead, never as absent',
      m.summarize({'workflow_runs': [
          {'id': None, 'path': '.github/workflows/mlb_pipeline.yml',
           'name': 'MLB'}]}, self_id=50),
      '1|1|MLB')

print()
if fails:
    print(f'db_slot probe: {len(fails)} FAILED')
    sys.exit(1)
print('db_slot probe: all cases pass')
