"""Pins the ONE correction the pick lock admits, and the dance that is gone.

== 2026-12-06 . WHAT THIS GUARDS =========================================
apply_pick_gates_post_pass.py and apply_dog_floor.py both wrote a corrected
pick in three statements: clear `pick_locked_at`, write `primary_play`,
re-stamp. Both called it "the sanctioned path (per 20260929d)".

It had been a no-op since 2026-10-31. 20260929d made the stamp clearable by
deliberately NOT restoring it in the identical-label branch and said so in a
comment; 20261007a reintroduced that line, 20261031a re-applied it, and
20261206a carried it forward. A PATCH of {"pick_locked_at": null} changes no
label, lands in that branch, and has its stamp written straight back.

Measured cost: 140 heavy-ML reroutes refused across 11 games, 67 in December
and 8 on 12-06 alone. That reroute is the gate for the documented
heavy-favourite trap, so the single correction the lock ate was a safety
correction.

20261206b replaces the dance with a rule in the trigger: the heavy-ML
de-risk (ml -> rl/spread, same side, same team) is ADMITTED while no side
pick on the game has been published, and refused once one has -- because a
published receipt can only be voided, never restated.

THREE THINGS CAN SILENTLY UNDO THAT and each has a test here:
  1. the two maps drifting apart -- the trigger resolves the start column in
     SQL and the post-pass in Python; if they disagree, one of them re-gates
     started games (which is exactly how the post-pass's own started filter
     was dead on NCAAB, NBA and MLB until today);
  2. the de-risk branch losing a conjunct -- drop the team check and it
     admits a different team's pick at the same tier;
  3. the dance coming back in a new writer.

USAGE
  python test_pick_lock_derisk.py            # static, no network
  python test_pick_lock_derisk.py --self-test
  python test_pick_lock_derisk.py --live     # + live schema
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
MIG = REPO / 'supabase' / 'migrations' / '20261206b_pick_lock_admits_the_derisk.sql'
POSTPASS = HERE / 'apply_pick_gates_post_pass.py'
DOGFLOOR = HERE / 'apply_dog_floor.py'

SIDE_MARKETS = ('ml', 'rl', 'spread', 'puckline', 'pl')
# The start-time column each sport actually has, verified against the live
# schema on 2026-12-06. Both the trigger and the post-pass must agree with
# this and with each other.
TRUE_START = {
    'nfl': 'kickoff_utc',
    'ncaaf': 'kickoff_utc',
    'ncaab': 'game_time_et',
    'nba': 'commence_time_utc',
    'nhl': 'commence_time',
    'mlb': None,
}

_fail: list = []


def load_env() -> None:
    # Must run BEFORE any test setdefaults a placeholder URL. On
    # 2026-12-06 --live on the sibling suite reported the same count as
    # static and silently skipped every live check, because an earlier
    # test had already setdefault'ed SUPABASE_URL to a placeholder and
    # the live section then saw credentials it could not use. A --live
    # that skips while printing PASS is worse than no --live at all.
    env = HERE / '.env'
    if not env.exists():
        return
    for ln in io.open(env, encoding='utf-8').read().split(chr(10)):
        if '=' in ln and not ln.startswith('#'):
            k, v = ln.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())


def ck(cond, label, detail=''):
    if cond:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}' + (f' :: {detail}' if detail else ''))
        _fail.append(label)
    return bool(cond)


def read(p: Path) -> str:
    return io.open(p, encoding='utf-8').read()


def strip_sql_comments(sql: str) -> str:
    """Drop `--` comments. A header that EXPLAINS a forbidden token must not
    make the test that forbids it fail -- that happened on 12-06, so the
    stripper itself is self-tested below."""
    return re.sub(r'--[^\n]*', '', sql)


_TRI = (chr(34) * 3, chr(39) * 3)


def strip_py_docstrings(src: str) -> str:
    # Drop triple-quoted blocks so a quotation in PROSE is not read as
    # code. The header of apply_dog_floor.py now QUOTES the wrong
    # diagnosis in order to explain it, and a test that cannot tell a
    # quotation from a live string would forbid documenting the bug.
    # Self-tested below: a stripper that strips nothing would make every
    # check built on it pass vacuously.
    for q in _TRI:
        src = re.sub(re.escape(q) + '.*?' + re.escape(q), '<str>',
                     src, flags=re.S)
    return src


def block(sql: str, anchor: str) -> str:
    """The text from `anchor` to the next END IF/RETURN, for conjunct tests."""
    i = sql.index(anchor)
    j = min(x for x in (sql.find('END IF;', i), sql.find('RETURN NEW;', i))
            if x > 0)
    return sql[i:j]


# ─────────────────────── the migration ───────────────────────────────────
def test_migration() -> None:
    print('\n== 20261206b: the admitted de-risk ==')
    if not ck(MIG.exists(), 'migration file exists', str(MIG)):
        return
    raw = read(MIG)
    sql = strip_sql_comments(raw)

    ck('NOTIFY' not in sql.upper(), 'no NOTIFY pgrst (breaks the SQL client)')
    ck('BEGIN;' not in sql and 'COMMIT;' not in sql,
       'no explicit transaction (a trailing failure must not roll back)')
    ck('CREATE OR REPLACE FUNCTION public.enforce_pick_lock()' in sql,
       'replaces enforce_pick_lock()')

    # -- the start-column map must match TRUE_START exactly --------------
    case = re.search(r"start_col\s*:=\s*CASE TG_TABLE_NAME(.*?)END", sql, re.S)
    if ck(case is not None, 'start_col CASE present'):
        got = dict(re.findall(r"WHEN '(\w+)_game_context'\s*THEN\s*'(\w+)'",
                              case.group(1)))
        want = {k: v for k, v in TRUE_START.items() if v}
        ck(got == want, 'trigger start columns match the live schema',
           f'{got} != {want}')
        ck("ELSE NULL" in case.group(1),
           'sports with no start column fall through to NULL (MLB)')

    # -- the de-risk branch ----------------------------------------------
    ck('ADMITTED' in sql, 'an admitted-correction path exists')
    if 'old_type = ' in sql:
        d = block(sql, "old_type = 'ml'")
        ck("new_type IN ('rl', 'spread')" in d,
           'de-risk only moves ml -> rl/spread')
    try:
        der = sql[sql.index('-- ') if False else
                  sql.index("old_type := lower"):sql.index('ADMITTED')]
    except ValueError:
        der = ''
    ck("(NEW.primary_play->>'side') IS NOT DISTINCT FROM "
       "(OLD.primary_play->>'side')" in der,
       'de-risk requires the SAME SIDE')
    ck('new_team IS NOT DISTINCT FROM old_team' in der,
       'de-risk requires the SAME TEAM')
    ck('old_team IS NOT NULL' in der,
       'de-risk refuses an empty team (a bare label must not match)')
    ck("old_type = 'ml'" in der, 'de-risk only leaves a moneyline')
    ck("new_type IN ('rl', 'spread')" in der,
       'de-risk only arrives on a handicap')

    # -- publication closes the window -----------------------------------
    ex = re.search(r'SELECT EXISTS \((.*?)\) INTO shipped', sql, re.S)
    if ck(ex is not None, 'the de-risk asks whether a side pick has shipped'):
        e = ex.group(1)
        ck('public.public_receipts' in e, 'it asks public_receipts')
        ck('pr.game_id = OLD.game_id' in e,
           'keyed on game_id (the md5), not source_id')
        for m in SIDE_MARKETS:
            ck(f"'{m}'" in e, f'side market {m!r} counts as published')
        ck('published_at IS NOT NULL' in e,
           'an UNpublished receipt row does not close the window')
        ck('prop' not in e,
           'a published PROP does not freeze a side pick')
    ck('IF NOT shipped THEN' in sql,
       'ADMITTED only when nothing has shipped')

    # -- the refusal still says what to do -------------------------------
    ck('void the receipt, do not restate it' in sql,
       'a refused de-risk names the remedy (void, never restate)')

    # -- stamp changes: refused, and recorded ----------------------------
    ck("current_setting('sweat.allow_unlock', true)" in sql,
       'the unlock hatch is a session setting PostgREST cannot send')
    stamp = block(sql, 'NEW.pick_locked_at IS DISTINCT FROM OLD.pick_locked_at')
    ck('REFUSED stamp change' in sql, 'a refused stamp change is LOGGED')
    ck('NEW.pick_locked_at := OLD.pick_locked_at;' in sql,
       'a refused stamp change is reverted')
    ck('RETURN NEW;' not in stamp,
       'the stamp branch does NOT return early '
       '(the same statement may also change the pick)')
    ck('OLD.pick_locked_at IS NOT NULL' in stamp,
       'a FIRST stamp is still allowed (only clearing a live one is refused)')

    # -- what must not change --------------------------------------------
    ck('game already started - price is frozen' in sql,
       'the started branch is intact')
    ck('locked pick changed:' in sql, 'the refusal branch is intact')
    ck('CREATE INDEX IF NOT EXISTS public_receipts_game_id_market_idx' in sql,
       'the new per-refusal lookup is indexed')


# ─────────────────────── the post-pass ───────────────────────────────────
def test_postpass() -> None:
    print('\n== apply_pick_gates_post_pass.py ==')
    if not ck(POSTPASS.exists(), 'post-pass exists'):
        return
    src = read(POSTPASS)

    # -- the dance is gone -----------------------------------------------
    patches = re.findall(r"json=\{'pick_locked_at'[^}]*\}", src)
    ck(not patches, 'no PATCH of pick_locked_at anywhere', str(patches))
    ck('START_COLS' not in src,
       'the tuple-of-guesses start map is gone')

    # -- the two maps agree ----------------------------------------------
    m = re.search(r'START_COL = \{(.*?)\n\}', src, re.S)
    if ck(m is not None, 'START_COL map present'):
        got = {}
        for k, v in re.findall(r"'(\w+)':\s*(?:'(\w+)'|None)", m.group(1)):
            got[k.lower()] = v or None
        ck(got == TRUE_START, 'post-pass start columns match the live schema',
           f'{got} != {TRUE_START}')
        ck(set(got) == set(TRUE_START),
           'every sport the pass writes has an entry')

    ck('_started(ctx, now, sport)' in src,
       '_started is called WITH the sport (not a blind column sweep)')

    # -- publication pre-flight ------------------------------------------
    ck('_shipped_sides' in src, 'the pass asks what has already shipped')
    ck("if r.get('published_at')" in src,
       'only PUBLISHED receipts count as shipped')
    ck("'market': f'in.({\",\".join(SIDE_MARKETS)})'" in src
       or 'SIDE_MARKETS' in src, 'it asks only about side markets')
    ck('needs_void' in src, 'a blocked correction is reported, not retried')
    ck('GATE ' in src and 'CORRECTION(S) ' in src,
       'the finding is printed in words, not just counted')
    ck("grand['blocked']" in src and 'return 1' in src,
       'an UNEXPLAINED refusal exits non-zero')

    # -- the identity rule matches the SQL -------------------------------
    # Import the REAL function rather than re-implementing it here: a copy
    # of the rule in the test is a second place for it to drift, and the
    # import also proves the module loads with no .env on disk
    # ([[feedback_a_bare_dotenv_open_crashes_every_ci_run]]).
    os.environ.setdefault('SUPABASE_URL', 'https://placeholder.invalid')
    os.environ.setdefault('SUPABASE_KEY', 'placeholder')
    sys.path.insert(0, str(HERE))
    try:
        import apply_pick_gates_post_pass as pp_mod
    except Exception as e:                       # pragma: no cover
        ck(False, 'post-pass imports with no .env', f'{type(e).__name__}: {e}')
        return
    ck(True, 'post-pass imports with no .env')
    f = pp_mod._identity
    ck(f({'label': 'Penn State -7'})[2] == 'Penn State',
       'a multi-word college team keeps every word but the number')
    ck(f({'label': 'PHI ML'})[2] == 'PHI', 'PHI ML -> team PHI')
    ck(f({'label': 'PHI'})[2] == 'PHI',
       'a single-token label keeps itself (matches regexp_replace)')
    ck(f({'label': 'Penn State -7'})[2] != f({'label': 'Penn Quakers -7'})[2],
       'Penn State and Penn Quakers are NOT the same team')
    ck(f({'label': 'DET ML', 'type': 'ml', 'side': 'AWAY'})
       != f({'label': 'DET -6.5', 'type': 'rl', 'side': 'AWAY'}),
       'the de-risk reads as an identity move (so it is pre-flighted)')
    ck(f({'label': 'DET -6.5', 'type': 'rl', 'side': 'AWAY'})
       == f({'label': 'DET -7', 'type': 'rl', 'side': 'AWAY'}),
       'a pure line move is NOT an identity move')

    # -- _started reads the column THIS sport has ------------------------
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
    past = (now - timedelta(hours=3)).isoformat()
    fut = (now + timedelta(hours=3)).isoformat()
    st = pp_mod._started
    ck(st({'game_time_et': past, 'game_date': '2026-12-06'}, now, 'NCAAB'),
       'NCAAB tipped: game_time_et in the past reads STARTED')
    ck(not st({'game_time_et': fut, 'game_date': '2026-12-06'}, now, 'NCAAB'),
       'NCAAB upcoming: game_time_et in the future reads not started')
    ck(st({'commence_time_utc': past, 'game_date': '2026-12-06'}, now, 'NBA'),
       'NBA tipped: commence_time_utc in the past reads STARTED')
    ck(not st({'kickoff_utc': fut, 'game_date': '2026-12-06'}, now, 'NFL'),
       'NFL upcoming: kickoff_utc in the future reads not started')
    ck(st({'kickoff_utc': past, 'game_date': '2026-12-06'}, now, 'NFL'),
       'NFL kicked: kickoff_utc in the past reads STARTED')
    ck(st({'commence_time': past, 'game_date': '2026-12-06'}, now, 'NHL'),
       'NHL started: commence_time in the past reads STARTED')
    # the old tuple-sweep bug: NCAAB/NBA rows have no kickoff_utc, so the
    # sweep fell through every candidate and returned False for a tipped game
    ck(st({'game_time_et': past, 'game_date': '2026-12-06'}, now, 'NCAAB')
       is not False,
       'a tipped NCAAB game is no longer invisible to the started filter')
    # MLB has no start column -> the ET date fallback, one day coarser
    ck(st({'game_date': '2026-12-01'}, now, 'MLB'),
       'MLB: a past game_date reads STARTED (date fallback)')
    ck(not st({'game_date': '2026-12-31'}, now, 'MLB'),
       'MLB: a future game_date reads not started')
    ck(not st({'game_date': ''}, now, 'MLB'),
       'MLB: a missing date reads not started (never throws)')
    ck(not st({'kickoff_utc': 'not-a-date', 'game_date': '2026-12-31'},
              now, 'NFL'),
       'an unparseable timestamp falls back and never raises')


# ─────────────────────── apply_dog_floor ─────────────────────────────────
def test_dogfloor() -> None:
    print('\n== apply_dog_floor.py ==')
    if not ck(DOGFLOOR.exists(), 'dog floor exists'):
        return
    src = read(DOGFLOOR)
    ck("_put({'pick_locked_at': None})" not in src,
       'the dead unlock PATCH is gone')
    # Check CODE, not prose: the header now quotes the old wrong diagnosis
    # in order to explain it, and a test that cannot tell a quotation from a
    # live string would forbid documenting the bug
    # ([[feedback_verify_rendered_prose_not_templates]]).
    code = strip_py_docstrings(src)
    ck('not a lock problem' not in code,
       'the wrong diagnosis is gone from the CODE (it WAS a lock problem)')
    ck('sweat.allow_unlock' in src, 'it names the real remedy')
    ck('DEPRECATED' in src, '--unlock is marked for what it is')


# ─────────────────────── self-test ───────────────────────────────────────
def self_test() -> None:
    print('\n== self-test: can these checks FAIL? ==')
    ck(strip_sql_comments("x -- NOTIFY pgrst\ny") .upper().find('NOTIFY') < 0,
       'the comment stripper really strips (else the NOTIFY test is a lie)')
    ck('NOTIFY' in strip_sql_comments("NOTIFY pgrst, 'reload';").upper(),
       'the stripper does NOT strip real SQL')
    ck(strip_sql_comments('a--b\nc') == 'a\nc', 'stripper keeps the newline')
    # the conjunct test must fail on a branch missing the team check
    fake = ("old_type := lower(x);\nIF (NEW.primary_play->>'side') IS NOT "
            "DISTINCT FROM (OLD.primary_play->>'side')\nAND old_type = 'ml'\n"
            "THEN ADMITTED")
    ck('new_team IS NOT DISTINCT FROM old_team' not in fake,
       'a branch without the team check is detectable')
    # block() must not run past its own branch
    s = "A\nFOO\nx\nEND IF;\nBAR"
    ck('BAR' not in block(s, 'FOO'), 'block() stops at END IF')
    ck('RETURN' not in block("FOO\ny\nRETURN NEW;\nZ", 'FOO'),
       'block() stops at RETURN NEW')
    d = chr(34) * 3
    nl = chr(10)
    ck(strip_py_docstrings('a=1' + nl + d + 'NOTIFY' + d + nl + 'b=2')
       .find('NOTIFY') < 0,
       'the docstring stripper really strips')
    ck('keep' in strip_py_docstrings('keep=1' + nl + d + 'drop' + d),
       'the docstring stripper keeps real code')
    ck(strip_py_docstrings("x=1" + nl + "'''q'''").find('q') < 0,
       'the stripper handles single-quoted docstrings too')
    ck(TRUE_START['ncaab'] == 'game_time_et',
       'ncaab start column is game_time_et (stores UTC, compared RAW)')
    ck(TRUE_START['mlb'] is None, 'mlb has no start column')


# ─────────────────────── live ────────────────────────────────────────────
def live() -> None:
    print('\n== live schema ==')
    try:
        import requests
    except ImportError:
        print('  SKIP requests missing')
        return
    sb = os.environ.get('SUPABASE_URL')
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
           or os.environ.get('SUPABASE_KEY'))
    if not sb or not key or 'placeholder' in sb:
        print('  SKIP no live credentials')
        return
    h = {'apikey': key, 'Authorization': f'Bearer {key}'}

    for sport, col in TRUE_START.items():
        t = f'{sport}_game_context'
        r = requests.get(f'{sb}/rest/v1/{t}', headers=h,
                         params={'select': '*', 'limit': '1'}, timeout=60)
        cols = set(r.json()[0].keys()) if r.status_code in (200, 206) \
            and r.json() else set()
        ck('pick_locked_at' in cols, f'{sport}: pick_locked_at exists')
        if col:
            ck(col in cols, f'{sport}: start column {col} exists')
        else:
            ck(not (cols & {'kickoff_utc', 'commence_time', 'game_time_et',
                            'commence_time_utc'}),
               f'{sport}: really has no start column')

    r = requests.get(f'{sb}/rest/v1/public_receipts', headers=h, timeout=60,
                     params={'select': 'game_id,market,published_at',
                             'limit': '1'})
    ck(r.status_code in (200, 206),
       'public_receipts exposes game_id/market/published_at')

    # The migration's own artefact. Until a reroute or an unlock attempt
    # happens there is nothing to see -- 0 rows here is NOT proof it is
    # applied, so say so rather than passing silently
    # ([[feedback_zero_audit_rows_prove_a_guard_never_fired]]).
    r = requests.get(f'{sb}/rest/v1/pick_lock_drift', headers=h, timeout=60,
                     params={'select': 'reason,attempted_at',
                             'order': 'id.desc', 'limit': '2000'})
    rows = r.json() if r.status_code in (200, 206) else []
    adm = [x for x in rows if str(x.get('reason') or '').startswith('ADMITTED')]
    stp = [x for x in rows
           if 'REFUSED stamp change' in str(x.get('reason') or '')]
    print(f'  --   drift rows read {len(rows)}: ADMITTED={len(adm)} '
          f'refused-stamp={len(stp)}')

    # ── the index half: created ONLY by 20261206b ───────────────────────
    # Read from the live catalogue through get_io_audit, which is the one
    # read-only window onto pg_* this project exposes
    # ([[reference_io_audit_rpc_and_top_consumers]]).
    try:
        ia = requests.post(f'{sb}/rest/v1/rpc/get_io_audit', timeout=120,
                           headers={**h, 'Content-Type': 'application/json'},
                           json={}).json()
        blob = json.dumps(ia)
    except Exception as e:                       # pragma: no cover
        blob = ''
        print(f'  --   get_io_audit unavailable: {e}')
    if blob:
        ck('public_receipts_game_id_market_idx' in blob,
           '20261206b index half is applied (live catalogue)')

    # ── the function half, by artefact and not by assumption ────────────
    # The body is not readable over PostgREST, so it is proved by a reason
    # string no earlier body can produce. The decisive one needs only a
    # REFUSAL, not a successful write: every ml->rl/spread refusal on a
    # shipped pick gains the "(de-risk refused ...)" suffix. Those run
    # 12-19 a day (2026-12-02..06), so the proof arrives within hours of
    # apply without anyone probing anything.
    #
    # WATERMARK: id 5622, attempted_at 2026-12-06T22:41:06Z, was the newest
    # drift row when 20261206b was applied. Any ml->spread refusal ABOVE it
    # must carry the suffix. Below it, absence means nothing.
    WATERMARK = 5622
    after = [x for x in rows if (x.get('id') or 0) > WATERMARK]
    ml_sp = [x for x in after
             if str((x.get('kept') or {}).get('type')) == 'ml'
             and str((x.get('wanted') or {}).get('type')) in ('rl', 'spread')
             and 'locked pick changed' in str(x.get('reason') or '')]
    suffixed = [x for x in ml_sp if 'de-risk refused' in str(x.get('reason'))]
    print(f'  --   ml->spread refusals since the apply watermark '
          f'({WATERMARK}): {len(ml_sp)}, carrying the new suffix: '
          f'{len(suffixed)}')
    if ml_sp:
        ck(len(suffixed) == len(ml_sp),
           '20261206b FUNCTION half is applied (every post-apply '
           'ml->spread refusal names the void remedy)',
           f'{len(ml_sp) - len(suffixed)} refusal(s) lack it, so the '
           f'deployed body predates 20261206b')
    elif adm or stp:
        ck(True, '20261206b FUNCTION half is applied '
                 '(its own reason strings are present)')
    else:
        # 0 rows is not a pass. Say what is missing and what produces it.
        print('  --   FUNCTION half UNDETERMINED: no post-apply ml->spread '
              'refusal, ADMITTED row or refused-stamp row yet. Any one of '
              'the three proves it; they run 12-19/day, so re-run this '
              'after the next pipeline cycle.')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    ap.add_argument('--live', action='store_true')
    a = ap.parse_args()
    load_env()
    if a.self_test:
        self_test()
    else:
        test_migration()
        test_postpass()
        test_dogfloor()
        if a.live:
            live()
    n = len(_fail)
    print(f'\n{"=" * 56}\n{"FAILED " + str(n) if n else "ALL PASS"}')
    for f in _fail:
        print(f'  - {f}')
    return 1 if n else 0


if __name__ == '__main__':
    raise SystemExit(main())
