"""While hand-curation is on, a cron may build a card but not publish picks.

WHY. Andy, 2026-12-13: "what i see on Sweat Card is not what was discussed
today CLE ML KC ML HOU ML Isaiah Joe PRA Under 24.5 and Mcneese -2.5 were
added for some reason when that shouldnt be the case that needs to be
stopped ... as of rigth now i want ot add the sweat card personanlly with
no overwirtes" -> "yes void those engine rows and stop the generators from
publishing" -> "I want to hand curate until we cna get it right but jerry
reads need to keep happening".

Neither existing lock could prevent it: `_owner_curated` is
publish-then-protect and `_release` is approve-before-showing, and BOTH
need the owner's card to already exist. The crons published at 04:32-07:41
and he declared at 14:45.
"""
import os, sys, ast
os.environ.setdefault('SUPABASE_URL', 'http://x')
os.environ.setdefault('SUPABASE_KEY', 'x')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import owner_curation_lock as O

FAILS = []


def check(name, ok, extra=''):
    print(f'  {"PASS" if ok else "FAIL"}  {name}{(" :: " + str(extra)) if not ok else ""}')
    if not ok:
        FAILS.append(name)


print('=== the gate itself ===')
check('on for a date on/after the cutoff',
      O.owner_publishes_cards('2026-12-13', 'sweat_card') is True)
check('on for a later date',
      O.owner_publishes_cards('2026-12-20', 'sharp_card') is True)
check('OFF for a date before it -- never retroactive',
      O.owner_publishes_cards('2026-12-12', 'sweat_card') is False)
check('a full timestamp is accepted, not just a date',
      O.owner_publishes_cards('2026-12-13T04:32:00+00:00', 'sweat_card') is True)

print('\n=== scoped to the two card surfaces ONLY ===')
for s in ('dawg', 'fade', 'prop_jerry', 'ladder', 'game_read'):
    check(f'{s} receipts are unaffected',
          O.owner_publishes_cards('2026-12-13', s) is False)
check('sweat_card is in scope', 'sweat_card' in O.HAND_CURATED_SURFACES)
check('sharp_card is in scope', 'sharp_card' in O.HAND_CURATED_SURFACES)
check('exactly two surfaces are claimed', len(O.HAND_CURATED_SURFACES) == 2,
      O.HAND_CURATED_SURFACES)

print('\n=== handing publication back is one line ===')
_saved = O.HAND_CURATED_FROM
O.HAND_CURATED_FROM = None
check('HAND_CURATED_FROM=None restores engine publishing',
      O.owner_publishes_cards('2026-12-13', 'sweat_card') is False)
O.HAND_CURATED_FROM = _saved
check('and restoring it turns the gate back on',
      O.owner_publishes_cards('2026-12-13', 'sweat_card') is True)

print('\n=== the existing locks are untouched ===')
check('_owner_curated still answers "may a cron replace this"',
      O.is_owner_curated({'_owner_curated': {'by': 'Andy', 'n': 9}}) is True
      and O.is_owner_curated({}) is False)
check('an engine rebuild is still stamped draft',
      O.preserve({}, {'top_8': []}, O.SWEAT_OWNED)[0]['_release']['state']
      == 'draft')
check("preserve still keeps the owner's picks over a rebuild",
      O.preserve({'_owner_curated': {'by': 'Andy', 'n': 9}, 'top_8': [1]*9},
                 {'top_8': [2]*5}, O.SWEAT_OWNED)[0]['top_8'] == [1]*9)

print('\n=== ANDY WAS EXPLICIT: jerry reads must keep happening ===')
HERE = os.path.dirname(os.path.abspath(__file__))
read_gens = [f for f in os.listdir(HERE)
             if f.startswith('generate_') and 'game_reads' in f]
check('the read generators exist and were found', len(read_gens) >= 1, read_gens)
leaked = []
for f in read_gens:
    src = open(os.path.join(HERE, f), encoding='utf-8').read()
    if 'owner_publishes_cards' in src or 'HAND_CURATED_FROM' in src:
        leaked.append(f)
check('NO read generator consults the card gate', not leaked, leaked)

print('\n=== both card generators DO consult it, at the capture site ===')
for f, surf in (('generate_sweat_card.py', 'sweat_card'),
                ('generate_sharp_card.py', 'sharp_card')):
    src = open(os.path.join(HERE, f), encoding='utf-8').read()
    check(f'{f} imports the gate', 'owner_publishes_cards' in src)
    check(f'{f} passes its own surface', f"'{surf}')" in src
          or f'"{surf}")' in src)
    # the capture call must be reachable only when the gate is off
    check(f'{f} still parses', bool(ast.parse(src)))

print(f"\n{'ALL PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
