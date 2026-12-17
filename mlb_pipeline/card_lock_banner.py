#!/usr/bin/env python3
"""Provisional-then-locked: when a card goes live, say when it stops moving.

== 2026-12-14 - WHY ========================================================
ANDY: "There should be a way to note to user live that Sweat Card and Sharp
dont lock until a certain times, so that users go into app and see something
and know it could change based on data before tipoff, kickoff etc."
-> then, asked to choose between hidden-until-final and provisional-then-
locked: "provisional then locked, build the banner".

So the release gates shipped earlier today (20261210a, 20261214a, 20261214b)
keep doing exactly what they do -- nothing shows until Andy approves. What
changes is what happens AFTER approval: the card goes live EARLY, carrying a
visible notice that it is not final yet, and the notice disappears by itself
when the card locks.

== WHY home_banners AND NOT A NEW FIELD ====================================
The app has ZERO references to `_release` (grep across app/*.tsx) -- that is
the whole reason an engine draft rendered as an approved card this morning.
Anything keyed on a new payload field would need a client build and would
only protect users who update. `home_banners` is already server-driven: the
client reads it on mount and polls every 5 minutes (app/index.tsx:13950,
HomeStreakBanner), it has a starts_at/expires_at window, and it is unique on
(kind, origin) so a re-run upserts instead of duplicating. The banner can
therefore EXPIRE ITSELF at lock time with no cron to clean it up and no
client change at all.

== WHY NO THIRD RELEASE STATE ==============================================
The obvious move is `_release.state = 'provisional'`. It was not taken. The
three gates admit only `state = 'live'`, so adding a state means editing
three pieces of SQL -- two already applied to production -- and any one of
them left behind would either leak a draft or hide an approved card. The
state stays binary and the WHEN rides alongside it as `locks_at`. A card is
either approved or it is not; "still moving" is a property of time, not of
approval.

== THE LOCK TIME COMES FROM THE SLATE, NOT A CLOCK =========================
A card whose first tip is 12:00 ET has to lock earlier than one whose first
game is 19:00, so a fixed hour would be wrong on most days in both
directions. `locks_at` is the EARLIEST commence_time across the card's own
games, minus a margin. Measured reason to take it from `line_history`: it
carries `game_id`, `sport` and `commence_time` in one table for every sport,
so a multi-sport card needs one query rather than one per sport table --
and the sport-specific contexts disagree on column names anyway
([[feedback_football_and_the_rest_name_columns_differently]]).

commence_time is UTC. It is NOT compared to `game_time_et`, which stores UTC
under an ET name ([[feedback_game_time_et_stores_utc]]).

== 2026-12-17 - THAT ONE QUERY DOES NOT COVER EVERY SPORT ==================
The paragraph above is why line_history was chosen and it is still the first
pass, but "one query rather than one per sport table" was never measured.
It resolves NCAAB 0/14, NHL 4/8 and NBA 2/3 on the 12-17 slate, and the
2026-12-17 card locked 6:40 PM ET while its own POTD tipped at 6:00 because
the Murray St. md5 id had no row there and was silently dropped. So:
`lock_time_for_card` falls back to each sport's own tip column (TIP_COLUMN,
and NCAAB's `game_time_et` IS read here, raw) and REFUSES -- returns None --
when any one pick on the card still cannot be timed. See those two functions.
"""
from __future__ import annotations

import datetime as dt
import json
import os

#: Minutes before the first game that the card stops moving.
LOCK_MARGIN_MIN = 30

#: Dedupe key for the banner row. origin='auto' marks it replaceable.
BANNER_KIND = 'card_provisional'
BANNER_ORIGIN = 'auto'


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat()


def commence_times(get, game_ids) -> list:
    """UTC commence_time for each game_id we can find one for.

    `get` is injected so this is testable without a network: it takes
    (table, **params) and returns a list of rows, matching the helper every
    other script in here already uses.

    Chunked because a game_id list goes into an `in.()` filter and a long
    one makes an unreasonable URL. 60 per chunk, well under the limit that
    bit NCAAF when an ampersand in 'Texas A&M' truncated a whole chunk
    ([[feedback_a_composed_key_can_break_its_own_query]]) -- these are md5
    and composed slugs, not team names, but the chunking is the same shape.
    """
    ids = [str(g) for g in game_ids if g]
    out = []
    for i in range(0, len(ids), 60):
        chunk = ids[i:i + 60]
        rows = get('line_history', select='game_id,commence_time',
                   game_id=f'in.({",".join(chunk)})', limit='4000')
        out.extend(r.get('commence_time') for r in (rows or [])
                   if r.get('commence_time'))
    return [x for x in out if x]


def lock_time(times, margin_min: int = LOCK_MARGIN_MIN):
    """Earliest commence_time minus the margin, or None if nothing is known.

    Returns None rather than guessing. A card whose games we cannot time is
    a card we cannot promise a lock for, and inventing one would put a
    confident wrong time in front of users -- the banner would expire while
    the card was still moving, which is worse than no banner.
    """
    parsed = []
    for t in times or []:
        try:
            s = str(t).replace('Z', '+00:00')
            d = dt.datetime.fromisoformat(s)
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            parsed.append(d)
        except (ValueError, TypeError):
            continue
    if not parsed:
        return None
    return min(parsed) - dt.timedelta(minutes=margin_min)


#: sport -> (context table, UTC tip column). Verified against the live
#: PostgREST schema 2026-12-17, never assumed: the sports disagree on the
#: name AND one of them lies about the zone -- NCAAB's `game_time_et`
#: stores UTC under an ET name ([[feedback_game_time_et_stores_utc]]), so
#: it is read RAW here exactly like the others and never shifted.
#:
#: MLB is deliberately absent. mlb_game_context carries no tip column at
#: all (checked 2026-12-17: timezone_change, rain_prob_at_kickoff and
#: pitcher fields only), so an MLB id that line_history cannot time has no
#: fallback and lock_time_for_card refuses rather than guessing.
TIP_COLUMN = {
    'NCAAB': ('ncaab_game_context', 'game_time_et'),
    'NCAAF': ('ncaaf_game_context', 'kickoff_utc'),
    'NFL': ('nfl_game_context', 'kickoff_utc'),
    'NBA': ('nba_game_context', 'commence_time_utc'),
    'NHL': ('nhl_game_context', 'commence_time'),
}


def commence_times_by_id(get, items) -> dict:
    """{game_id: UTC tip} for every (game_id, sport) pair we can time.

    == 2026-12-17 - WHY line_history IS NOT ENOUGH =====================
    The module docstring above picks line_history because it times every
    sport from one table. Measured today, it does not. Of this card's own
    three game_ids it timed two, and across the whole 2026-12-17 slate:

        NCAAB  0/14      NHL  4/8      NBA  2/3

    NCAAB is keyed by md5 in the context tables and by the odds-API id in
    line_history -- two key spaces with no bridge column
    ([[feedback_two_tables_two_key_spaces]]).

    That matters because NCAAB tips EARLIEST on most multi-sport nights,
    so the one game that should SET the lock is the one that silently
    drops out of it. On 12-17 the card locked 6:40 PM ET while its own
    POTD (Murray St.) tipped at 6:00.

    line_history therefore stays the first pass -- one query for the whole
    card, and right whenever it answers -- and whatever it misses is
    looked up in that sport's own context table, one query per sport.
    """
    ids = [(str(g), str(s or '').upper()) for g, s in (items or []) if g]
    found = {}
    for i in range(0, len(ids), 60):
        chunk = [g for g, _ in ids[i:i + 60]]
        rows = get('line_history', select='game_id,commence_time',
                   game_id=f'in.({",".join(chunk)})', limit='4000')
        for r in (rows or []):
            if r.get('game_id') and r.get('commence_time'):
                found.setdefault(str(r['game_id']), r['commence_time'])
    missing = {}
    for g, sport in ids:
        if g not in found:
            missing.setdefault(sport, []).append(g)
    for sport, gs in missing.items():
        spec = TIP_COLUMN.get(sport)
        if not spec:
            continue                 # no fallback for this sport; refuse
        table, col = spec
        for i in range(0, len(gs), 60):
            chunk = gs[i:i + 60]
            rows = get(table, select=f'game_id,{col}',
                       game_id=f'in.({",".join(chunk)})', limit='4000')
            for r in (rows or []):
                if r.get('game_id') and r.get(col):
                    found.setdefault(str(r['game_id']), r[col])
    return found


def lock_time_for_card(get, items, margin_min: int = LOCK_MARGIN_MIN):
    """(locks_at, timed, untimed_ids). None unless EVERY pick is timed.

    == WHY A PARTIAL RESOLUTION MUST REFUSE ============================
    lock_time() returns None when it can time NOTHING, and its docstring
    says inventing a time "would put a confident wrong time in front of
    users". A PARTIAL resolution does exactly that, and was not guarded:
    min() over the survivors is always LATER than the true first tip, so
    the banner promises the card is still moving when it has already
    started. Refusing costs the banner; guessing costs the disclosure.

    `items` is (game_id, sport) pairs -- the sport is required because the
    fallback is per-sport. Passing bare ids would silently lose it.
    """
    ids = [(str(g), s) for g, s in (items or []) if g]
    if not ids:
        return None, {}, []
    timed = commence_times_by_id(get, ids)
    untimed = [g for g, _ in ids if g not in timed]
    if untimed:
        return None, timed, untimed
    return lock_time(list(timed.values()), margin_min), timed, []


def et_label(t: dt.datetime) -> str:
    """'11:30 AM ET'. EST fixed at UTC-5 -- every sport on these cards is in
    season between November and March, so DST never applies. Stated rather
    than handled, because a tz database lookup that silently shifts an hour
    is how a lock notice ends up an hour wrong."""
    e = t.astimezone(dt.timezone.utc) - dt.timedelta(hours=5)
    h = e.hour % 12 or 12
    return f'{h}:{e.minute:02d} {"AM" if e.hour < 12 else "PM"} ET'


def banner_message(locks: dt.datetime, n_picks: int, surface: str) -> str:
    return (f'{surface} is live with {n_picks} play'
            f'{"" if n_picks == 1 else "s"} — still provisional. '
            f'Picks can change as money and lines move. '
            f'Locks {et_label(locks)}.')


def banner_row(locks_at, n_picks: int, surface: str = 'Today’s card',
               deep_link=None) -> dict:
    """The home_banners row. expires_at IS locks_at, so it clears itself."""
    return {
        'icon': '⏳',
        'message': banner_message(locks_at, n_picks, surface),
        'deep_link': deep_link,
        'sport': None,                 # every viewer, not one sport
        'route': 'home',
        'priority': 85,                # above streak banners, below critical
        'starts_at': _iso(dt.datetime.now(dt.timezone.utc)),
        'expires_at': _iso(locks_at),
        'origin': BANNER_ORIGIN,
        'kind': BANNER_KIND,
        'dismissible': False,
    }


def upsert_banner(sb_url: str, headers: dict, row: dict, requests_mod=None):
    """Upsert on (kind, origin). Returns (ok, detail).

    Never raises. A banner is a NOTICE about a card that is already
    published; a failure here must not look like a failed publish, and must
    not stop the card write that precedes it.
    """
    rq = requests_mod
    if rq is None:
        import requests as rq           # noqa: PLC0415
    h = dict(headers)
    h['Content-Type'] = 'application/json'
    h['Prefer'] = 'resolution=merge-duplicates,return=representation'
    try:
        r = rq.post(f'{sb_url.rstrip("/")}/rest/v1/home_banners'
                    f'?on_conflict=kind,origin',
                    headers=h, data=json.dumps([row]), timeout=60)
    except Exception as e:              # noqa: BLE001
        return False, f'{type(e).__name__}: {e}'
    if r.status_code not in (200, 201):
        return False, f'HTTP {r.status_code}: {r.text[:200]}'
    return True, r.text[:200]


def clear_banner(sb_url: str, headers: dict, requests_mod=None):
    """Expire the notice now -- the card has locked or been withdrawn."""
    rq = requests_mod
    if rq is None:
        import requests as rq           # noqa: PLC0415
    h = dict(headers)
    h['Content-Type'] = 'application/json'
    try:
        r = rq.patch(
            f'{sb_url.rstrip("/")}/rest/v1/home_banners'
            f'?kind=eq.{BANNER_KIND}&origin=eq.{BANNER_ORIGIN}',
            headers=h,
            data=json.dumps({'expires_at': _iso(
                dt.datetime.now(dt.timezone.utc))}), timeout=60)
    except Exception as e:              # noqa: BLE001
        return False, f'{type(e).__name__}: {e}'
    return r.status_code in (200, 204), f'HTTP {r.status_code}'


# ── self-test ───────────────────────────────────────────────────────────
def _self_test() -> int:
    fails = []

    def chk(cond, label):
        print(f'  {"ok  " if cond else "FAIL"} {label}')
        if not cond:
            fails.append(label)

    U = dt.timezone.utc
    t1 = dt.datetime(2026, 12, 14, 17, 0, tzinfo=U)   # 12:00 ET
    t2 = dt.datetime(2026, 12, 15, 0, 30, tzinfo=U)   # 19:30 ET

    lk = lock_time([_iso(t2), _iso(t1)])
    chk(lk == t1 - dt.timedelta(minutes=30), 'earliest game drives the lock')
    chk(lock_time([]) is None, 'no times -> None, never a guess')
    chk(lock_time(None) is None, 'None input -> None')
    chk(lock_time(['not a date']) is None, 'unparseable -> None')
    chk(lock_time([_iso(t1), 'junk']) == t1 - dt.timedelta(minutes=30),
        'one bad value does not discard the good ones')
    chk(lock_time([t1]) == t1 - dt.timedelta(minutes=30),
        'accepts datetime as well as str')
    naive = dt.datetime(2026, 12, 14, 17, 0)
    chk(lock_time([naive.isoformat()]) == t1 - dt.timedelta(minutes=30),
        'naive timestamp is read as UTC, not local')
    chk(lock_time([_iso(t1).replace('+00:00', 'Z')])
        == t1 - dt.timedelta(minutes=30), 'Z suffix parses')
    chk(lock_time([_iso(t1)], margin_min=0) == t1, 'margin is honoured')

    chk(et_label(dt.datetime(2026, 12, 14, 16, 30, tzinfo=U)) == '11:30 AM ET',
        'UTC 16:30 -> 11:30 AM ET')
    chk(et_label(dt.datetime(2026, 12, 15, 0, 5, tzinfo=U)) == '7:05 PM ET',
        'UTC 00:05 next day -> 7:05 PM ET')
    chk(et_label(dt.datetime(2026, 12, 14, 17, 0, tzinfo=U)) == '12:00 PM ET',
        'noon ET is 12 PM, not 0 PM')
    chk(et_label(dt.datetime(2026, 12, 14, 5, 0, tzinfo=U)) == '12:00 AM ET',
        'midnight ET is 12 AM, not 0 AM')

    m = banner_message(t1, 1, 'The Sharp')
    chk('1 play ' in m and '1 plays' not in m, 'singular play')
    chk('9 plays' in banner_message(t1, 9, 'x'), 'plural plays')
    chk('provisional' in m.lower(), 'says provisional')

    row = banner_row(t1, 5)
    # starts_at is now(), so the window check needs a lock in the FUTURE.
    # It used to assert against the fixed t1 (2026-12-14) and so began
    # failing for everyone on 2026-12-15 -- a red suite that hides the next
    # real regression. Caught 2026-12-17 while adding the fallback tests.
    _future = banner_row(dt.datetime.now(dt.timezone.utc)
                         + dt.timedelta(hours=3), 5)
    chk(row['expires_at'] == _iso(t1),
        'expires_at IS the lock time -- the banner clears itself')
    chk(row['kind'] == BANNER_KIND and row['origin'] == 'auto',
        'dedupe key set so a re-run upserts')
    chk(row['route'] == 'home' and row['sport'] is None,
        'home route, every sport')
    chk(row['dismissible'] is False, 'not dismissible -- it is a disclosure')
    chk(dt.datetime.fromisoformat(_future['starts_at'])
        < dt.datetime.fromisoformat(_future['expires_at']),
        'starts before it expires')

    # commence_times: chunking and the injected getter
    seen = []

    def fake_get(table, **p):
        seen.append(p['game_id'])
        n = p['game_id'].count(',') + 1
        return [{'game_id': f'g{i}', 'commence_time': _iso(t1)}
                for i in range(n)]

    got = commence_times(fake_get, [f'g{i}' for i in range(130)])
    chk(len(seen) == 3, f'130 ids chunked into 3 calls, got {len(seen)}')
    chk(len(got) == 130, f'all rows returned, got {len(got)}')
    seen.clear()
    chk(commence_times(fake_get, []) == [] and not seen,
        'no ids -> no query at all')
    chk(commence_times(lambda t, **p: None, ['g1']) == [],
        'a getter returning None does not raise')
    chk(commence_times(lambda t, **p: [{'game_id': 'g'}], ['g1']) == [],
        'rows without commence_time are dropped, not None-filled')

    # ── 2026-12-17 · the per-sport fallback and the partial refusal ──────
    calls = []

    def ctx_get(table, **p):
        """line_history times only the NBA id; NCAAB/NHL need the fallback."""
        calls.append(table)
        ids = p['game_id'].split('in.(')[1].rstrip(')').split(',')
        if table == 'line_history':
            return [{'game_id': g, 'commence_time': _iso(t1)}
                    for g in ids if g == 'nba1']
        if table == 'ncaab_game_context':
            # EARLIER than the NBA game -- this is the id that must win
            return [{'game_id': g,
                     'game_time_et': _iso(t1 - dt.timedelta(hours=2))}
                    for g in ids]
        if table == 'nhl_game_context':
            return [{'game_id': g, 'commence_time': _iso(t1)} for g in ids]
        return []

    pairs = [('ncaab1', 'NCAAB'), ('nhl1', 'NHL'), ('nba1', 'NBA')]
    locks, timed, untimed = lock_time_for_card(ctx_get, pairs)
    chk(len(timed) == 3 and not untimed,
        f'all three timed via the fallback, got {len(timed)} '
        f'untimed={untimed}')
    chk('ncaab_game_context' in calls and 'nhl_game_context' in calls,
        'the sports line_history missed were looked up in their own table')
    chk(locks == t1 - dt.timedelta(hours=2, minutes=LOCK_MARGIN_MIN),
        'the EARLIEST tip sets the lock -- the NCAAB game line_history '
        f'could not see; got {locks}')

    # the 12-17 bug itself: an untimed pick must refuse, not min() the rest
    def partial_get(table, **p):
        ids = p['game_id'].split('in.(')[1].rstrip(')').split(',')
        if table == 'line_history':
            return [{'game_id': g, 'commence_time': _iso(t1)}
                    for g in ids if g == 'nba1']
        return []                      # the context fallback finds nothing

    locks2, timed2, untimed2 = lock_time_for_card(
        partial_get, [('ncaab1', 'NCAAB'), ('nba1', 'NBA')])
    chk(locks2 is None, 'a PARTIAL resolution refuses rather than promising '
        f'a too-late lock; got {locks2}')
    chk(untimed2 == ['ncaab1'], f'it names what it could not time, '
        f'got {untimed2}')
    chk(timed2 == {'nba1': _iso(t1)},
        'and still reports what it DID time, for the operator')

    chk(lock_time_for_card(ctx_get, []) == (None, {}, []),
        'no picks -> no lock, no query')
    chk(lock_time_for_card(lambda t, **p: None,
                           [('x', 'NBA')])[0] is None,
        'a getter returning None does not raise')
    chk(lock_time_for_card(ctx_get, [('mlb1', 'MLB')])[2] == ['mlb1'],
        'MLB has no fallback column, so an untimed MLB id refuses')
    chk('MLB' not in TIP_COLUMN,
        'MLB absence from TIP_COLUMN is deliberate, not an oversight')
    chk(TIP_COLUMN['NCAAB'][1] == 'game_time_et',
        'NCAAB is read from game_time_et, which stores UTC')

    ok, _ = upsert_banner('http://x', {},
                          banner_row(t1, 1),
                          requests_mod=type('R', (), {
                              'post': staticmethod(
                                  lambda *a, **k: (_ for _ in ()).throw(
                                      RuntimeError('down')))})())
    chk(ok is False, 'a dead endpoint returns False, never raises')

    print(f'\n{len(fails)} failed' if fails else '\nALL PASS')
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(_self_test())
