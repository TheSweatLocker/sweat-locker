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
under an ET name ([[feedback_game_time_et_stores_utc]]); nothing here reads
that column.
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
    chk(row['expires_at'] == _iso(t1),
        'expires_at IS the lock time -- the banner clears itself')
    chk(row['kind'] == BANNER_KIND and row['origin'] == 'auto',
        'dedupe key set so a re-run upserts')
    chk(row['route'] == 'home' and row['sport'] is None,
        'home route, every sport')
    chk(row['dismissible'] is False, 'not dismissible -- it is a disclosure')
    chk(dt.datetime.fromisoformat(row['starts_at']) <= t1,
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
