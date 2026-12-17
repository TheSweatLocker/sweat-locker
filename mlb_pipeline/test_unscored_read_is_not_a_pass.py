#!/usr/bin/env python3
"""A read with no conviction still has a TAKE -- server and client halves.

== 2026-12-17 · WHAT THIS GUARDS ======================================
Measured on jerry_reads 12-16: conviction NULL on 31 of 42 NCAAB rows that
carry a real `call_side`, `call_market` AND `call_line`, against 0 of 41 on
NBA/NFL/NCAAF. Those rendered `NO PLAY` in the app over picks we had
ALREADY published a receipt for -- Coppin St. +21.5, Under 145.5,
Grambling St. +35.5 and five more on that one slate.

The cause was a COMPOSITION of two defensible halves:

  server  ncaab_resolve_primary_play freezes a published pick and used to
          `continue` before writing anything, so a game published while
          `primary_play` still held the context builder's bare blob could
          never acquire a conviction. 8 of 14 games on 12-17.
  client  `conv = jr.conviction || 0` then `isPass = ... || conv <= 0`
          collapses "not scored" into "declined".

Both halves are fixed, and both are pinned here, because fixing either one
alone leaves the board wrong: the server write is invisible without the
client carve-out, and the client carve-out shows a take with no number.

Pins are on the GUARANTEE, not the spelling -- a test that demands a
literal fails on a safe refactor and passes on an unsafe one with the same
words ([[feedback_a_generator_cannot_audit_itself]]). Bans are checked
against comment-stripped source, because a ban that fires on the comment
explaining it is the dead-sentinel bug
([[feedback_a_handler_sentinel_is_not_a_dead_expression]]).
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.normpath(os.path.join(HERE, '..', 'app'))

_fail = []


def check(cond, what):
    print(f'  {"ok  " if cond else "FAIL"} {what}')
    if not cond:
        _fail.append(what)


def _strip_py_comments(src: str) -> list:
    return [ln for ln in src.splitlines()
            if not ln.lstrip().startswith('#')]


def _strip_ts_comments(src: str) -> list:
    out, in_block = [], False
    for ln in src.splitlines():
        s = ln.strip()
        if in_block:
            if '*/' in s:
                in_block = False
            continue
        if s.startswith('/*') or s.startswith('{/*'):
            if '*/' not in s:
                in_block = True
            continue
        if s.startswith('//') or s.startswith('*'):
            continue
        out.append(ln)
    return out


print('=== server · a frozen pick still gets scored ===')
SRC = open(os.path.join(HERE, 'ncaab_resolve_primary_play.py'),
           encoding='utf-8').read()
_code = _strip_py_comments(SRC)
_codetxt = '\n'.join(_code)

# The rescue reads g['primary_play']. If that column is not SELECTED the
# gate reads None on every game and does nothing at all, while still
# printing a clean run -- the trap this file already carries twice.
_fields = re.search(r'fields = \((.*?)\)\n', SRC, re.S)
check(_fields is not None and 'primary_play' in _fields.group(1),
      'the games query SELECTS primary_play, so the rescue can read the '
      'live blob instead of silently reading None')

check('def _conviction_for_pp' in _codetxt,
      'there is a helper that scores the pick already in the row')

# It must score the LIVE blob, not the candidate the resolver wanted: on a
# frozen game those are different bets, so the resolver's _cal_conviction
# describes something nobody can bet.
_resc = _codetxt.split('already published as')[-1]
check('_conviction_for_pp(g, _live)' in _resc,
      'the freeze branch scores the LIVE blob (_live), not the rejected '
      'candidate whose conviction describes a different bet')

check("_live.get('conviction') is None" in _resc,
      'it only ADDS a conviction to a blob that has none -- it can never '
      'overwrite a conviction the engine already computed')

check("_live.get('side')" in _resc,
      'and only when the live blob names a side, so a genuine no-play is '
      'not given a number')

# The freeze exists to refuse a pick change. A write that moved the tier
# would smuggle a real change through it.
# Pinned on the PAYLOAD LINE, not the function text: the docstring
# explains the rule by naming sweat_score and sweat_tier, and a ban that
# reads its own documentation as a violation is the dead-sentinel bug --
# which bit this very file on its first run, and twice on 12-16. A
# docstring is not a `#` comment, so _strip_py_comments does not see it.
_patch = SRC.split('def _patch_primary_play')[1].split('\ndef ')[0]
_payload = [ln for ln in _patch.splitlines() if 'json=' in ln]
check(len(_payload) == 1
      and "'primary_play': pp" in _payload[0]
      and 'sweat_tier' not in _payload[0]
      and 'sweat_score' not in _payload[0],
      'the freeze-path write touches primary_play ONLY -- never tier or '
      'score, which enforce_pick_lock does not guard')

# No invented numbers: the helper must bail rather than default.
_help = SRC.split('def _conviction_for_pp')[1].split('\ndef ')[0]
check(_help.count('return None') >= 3,
      'the scorer returns None on an unknown market, a missing side or no '
      'module, rather than defaulting to a number nothing measured')
check('or 0' not in _strip_py_comments(_help).__str__()
      .replace("'conviction'", ''),
      'and it never falls back to `or 0`, the shape that put a fabricated '
      'confidence on 58 live cards')

print()
print('=== server · behaviour, not just spelling ===')
sys.path.insert(0, HERE)
try:
    import ncaab_resolve_primary_play as R
    _cfp = R._conviction_for_pp
    check(_cfp({}, {'type': 'spread', 'side': 'AWAY', 'line': 21.5}) == 50,
          'a spread at the two-way -110 assumption scores 50 -- an honest '
          '"no edge over the price" at W_MODEL=0, not a refusal')
    check(_cfp({}, {'type': 'total', 'side': 'UNDER', 'line': 145.5}) == 50,
          'and so does a total')
    check(_cfp({}, {'type': 'spread', 'side': None}) is None,
          'a blob with no side scores None, never a number')
    check(_cfp({}, {'type': 'prop', 'side': 'OVER'}) is None,
          'an unknown market scores None rather than assuming -110')
    check(_cfp({}, {'type': 'ml', 'side': 'HOME'}) is None,
          'an ML with NO posted moneyline scores None -- the unpriced case '
          'the module is explicit about')
    _ml = _cfp({'close_home_ml': -150, 'close_away_ml': +130},
               {'type': 'ml', 'side': 'HOME'})
    check(isinstance(_ml, int) and 50 < _ml < 70,
          f'a priced ML de-vigs to a real number, not 50 (got {_ml})')
except Exception as e:                                    # noqa: BLE001
    check(False, f'import/behaviour check raised {type(e).__name__}: {e}')

print()
print('=== client · "not scored" is not "declined" ===')
IDX = open(os.path.join(APP, 'index.tsx'), encoding='utf-8').read()
_ts = _strip_ts_comments(IDX)
_tstxt = '\n'.join(_ts)

# Both pass tests must carry the carve-out. The 2026-09-22 note exists
# because these two drifted apart once already; changing one alone
# reopens it mirrored.
_pass_lines = [ln for ln in _ts if 'const isPass' in ln or 'const _jrIsPass' in ln]
check(len(_pass_lines) >= 2,
      'both pass tests are still present and findable')

_idx_isPass = _tstxt.split('const isPass')[1].split(';')[0]
_idx_jrPass = _tstxt.split('const _jrIsPass')[1].split(';')[0]
for nm, blk in (('isPass', _idx_isPass), ('_jrIsPass', _idx_jrPass)):
    check('NotScored' in blk,
          f'{nm} distinguishes an unscored read from a declined one')
    check('call_side' in blk,
          f'{nm} treats an unscored read as a pass ONLY when it names no '
          f'side')
    check('<= 0' in blk,
          f'{nm} still passes on an EXPLICIT 0, so the 2026-09-22 '
          f'"why would there be a zero" class stays shut')

# The two must reach the same verdict. Ban the bare collapse in BOTH.
_bare = [ln for ln in _ts
         if re.search(r'conviction\s*(\|\||\?\?)\s*0', ln)
         and ('isPass' in ln or '_jrIsPass' in ln)]
check(not _bare,
      'neither pass test collapses null into 0 on its own line')

# A chip reading "Over 8.5 · 0" for a pick that was never scored is the
# same complaint from the other side.
check('convNotScored ? badgeText' in _tstxt,
      'an unscored read shows its call with NO number appended, rather '
      'than the "· 0" chip Andy caught on 2026-09-22')

print()
if _fail:
    print(f'FAILED {len(_fail)} check(s):')
    for f in _fail:
        print('  -', f)
    sys.exit(1)
print('all checks pass')
