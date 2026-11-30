"""pick_lock — one publish lock, every sport.

Andy's directive, first given for MLB ("whatever comes out in the morning
stays") and repeated for NFL ("make sure aren't overwritten, want model /
LR / primary play ready to go and not overwritable"). Both were
implemented, separately, and nothing else was:

    MLB     game_context.pick_lock_active()          8 refs
    NFL     generate_nfl_game_reads.nfl_week_write_locked()   3 refs
    NCAAF   none
    NHL     none
    NBA     none
    NCAAB   none
    UFC     none          <- and it stayed none until 2026-09-29, because UFC
                             was not even in the list above. See _WEEKLY_LOCK.

So on four sports — including NCAAF, in season right now — any later cron
run silently rewrites a pick that has already been published. That is
directly at odds with showing the receipts: the receipt keeps what we
published, the card starts showing something else, and the two disagree
with no record of the change.

TWO SHAPES OF LOCK, because the sports differ:

  * DAILY sports (MLB, NHL, NBA, NCAAB) lock by time of day — once the
    morning publishing window closes, the slate is frozen.
  * WEEKLY sports (NFL, NCAAF) lock by day of week — frozen from the
    first kickoff of the week through the last game.

MLB and NFL delegate to their existing functions rather than
reimplementing the comparison. Two copies of an hour check is two chances
to drift, and a lock active in one writer but not another is worse than no
lock: it just changes which job wins the race.

WHAT A LOCK DOES AND DOESN'T DO. It preserves the PUBLISHED pick and lets
every other column refresh — lineups, odds, weather, goalies. Picks
freeze; data does not. A game with no published pick yet is still
writable, because a gap is not a change: late additions and delayed
pipelines still get one.
"""
from __future__ import annotations
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests

# Hour (ET) after which a daily sport's slate is frozen. Overridable per
# sport so a late-starting league can publish later without touching code.
_DAILY_LOCK_HOUR = {
    'MLB': 12,
    'NHL': 12,
    'NBA': 12,
    'NCAAB': 12,
}

# Weekly sports: (lock_start_dow, lock_start_hour_et, lock_end_dow).
# dow: Mon=0 .. Sun=6. Locked from start through end inclusive.
#
# NFL: Thu 8am ET -> Mon night. Tue/Wed are the free generation window.
# NCAAF: plays Thu/Fri/Sat, so the freeze has to begin before Thursday
# kickoff — Thu 8am ET through Sunday, leaving Mon-Wed to build the week.
#
# UFC: Andy 2026-09-29, "UFC once a week on Thursday to have weekend picks
# and stats good to go". Events are Saturday, so the shape matches NCAAF.
# Generation moved to Thu 10am ET (ufc_pipeline primary cron), and the lock
# opens at Thu 2pm ET so a slow run still finishes inside the free window.
#
# UFC had NO lock of any kind before this — lock_active('UFC') fell through
# to the unknown-sport branch and returned False, and nothing called it.
# That was not harmless: ufc_compute_ev.py writes ev_recommended_side and
# ev_tier, and it runs on the Fri 10am line-move cron as well as the primary
# one, so a published UFC pick could silently flip sides the day before the
# card. Hooked in ufc_compute_ev for real, not just declared here — this
# file previously listed four sports as having "none" and the fix was to
# wire them, not to add config.
_WEEKLY_LOCK = {
    'NFL':   (3, 8, 0),    # Thu 8am -> Mon
    'NCAAF': (3, 8, 6),    # Thu 8am -> Sun
    'UFC':   (3, 14, 6),   # Thu 2pm -> Sun
}


def _et_now() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=4)


def lock_active(sport: str) -> bool:
    """True when this sport's published picks must not be rewritten."""
    sport = (sport or '').upper()

    # Global escape hatch, and a per-sport one. Deliberately env vars
    # rather than a --force flag: pipelines pass --force on routine steps,
    # so honouring it would leave the lock open on exactly the runs it
    # exists to stop. Same convention the MLB and NFL locks already use.
    if os.environ.get('PICK_EMERGENCY_UNLOCK') == '1':
        return False
    if os.environ.get(f'{sport}_PICK_EMERGENCY_UNLOCK') == '1':
        return False

    # Delegate where a lock already exists, so behaviour cannot diverge.
    if sport == 'MLB':
        try:
            from game_context import pick_lock_active
            return pick_lock_active()
        except Exception:
            pass
    if sport == 'NFL':
        try:
            from generate_nfl_game_reads import nfl_week_write_locked
            return nfl_week_write_locked()
        except Exception:
            pass

    if sport in _WEEKLY_LOCK:
        start_dow, start_hour, end_dow = _WEEKLY_LOCK[sport]
        now = _et_now()
        dow = now.weekday()
        # Window wraps the week boundary when end_dow < start_dow.
        if start_dow <= end_dow:
            in_window = start_dow <= dow <= end_dow
        else:
            in_window = dow >= start_dow or dow <= end_dow
        if not in_window:
            return False
        if dow == start_dow and now.hour < start_hour:
            return False
        return True

    hour = _DAILY_LOCK_HOUR.get(sport)
    if hour is None:
        return False          # unknown sport — never claim a lock
    hour = int(os.environ.get(f'{sport}_PICK_LOCK_ET_HOUR', hour))
    return _et_now().hour >= hour


def preserve_published(sport: str, table: str, context: dict,
                       supabase_url: str, headers: dict,
                       field: str = 'primary_play',
                       also_keep: tuple = ()) -> bool:
    """Restore the already-published `field` onto `context`, if locked.

    Returns True if a published value was preserved (i.e. the rebuild's
    value was discarded), False otherwise.

    Gated at the WRITE rather than in the scorer, because that is the one
    place every code path has to pass through — MLB learned this the hard
    way: its recompute script honoured the lock while the context builder
    wrote primary_play directly, so the afternoon pipeline overwrote the
    morning's pick before the lock ever ran.
    """
    gid = context.get('game_id')
    if not gid:
        return False
    # ══ 2026-10-21 · A RECEIPT IS PUBLICATION. THE CLOCK IS ONLY A PROXY ══
    # Found by rescoring the NBA slate at 9:30am ET, before NBA's daily lock
    # hour. lock_active('NBA') was correctly False — picks are still being
    # formed in the morning — so the rebuild was free to rewrite
    # primary_play, and on Indiana @ New Orleans it changed the chosen market
    # from `rl/HOME` to `total/UNDER`.
    #
    # Except that pick was ALREADY PUBLISHED. public_receipts row 3005502,
    # "New Orleans Pelicans +3.5", published 2026-10-19 and still ungraded,
    # and the jerry_read written 10-20 agreed with it. So a user had been
    # shown a spread pick for two days while the card silently became a
    # total — the exact "card and receipt disagree with no record of the
    # change" failure the 09-21 lock comment describes, arriving through the
    # one door the lock does not watch.
    #
    # The hour-based window assumes publication happens at the lock hour.
    # Receipts are written by other surfaces on their own schedules, so that
    # assumption is wrong whenever anything publishes early. A PUBLISHED
    # RECEIPT IS THE FACT; the clock was only ever standing in for it.
    #
    # So the lock is now the OR of the two: locked if the time window says
    # so, OR if this game already has a receipt. Fails OPEN on a lookup
    # error — refusing to write because a check failed would be worse than
    # the drift it prevents.
    #
    # SCOPED TO THE CURRENT SLATE, and the number is why. Applied to any
    # receipt at all, this locked 22 of 33 forward NBA games — a pick
    # published on Wednesday for a Saturday game would freeze for three days
    # while lines moved, which is heavier than the hour-based lock it
    # supplements and would stop the engine improving a pick nobody has seen
    # today. The failure this fixes is a card a user is looking at NOW
    # disagreeing with a receipt they were shown; a future slate still has
    # its normal lock hour ahead of it. So: receipt + game today or earlier.
    if not lock_active(sport):
        gd = str(context.get('game_date') or '')[:10]
        today = _et_now().date().isoformat()
        if not gd or gd > today:
            return False          # future slate — normal lock hour governs
        try:
            rr = requests.get(
                f'{supabase_url}/rest/v1/public_receipts', headers=headers,
                params={'game_id': f'eq.{gid}', 'select': 'id', 'limit': '1'},
                timeout=10)
            if rr.status_code != 200 or not rr.json():
                return False          # genuinely unpublished — writable
        except Exception:                                  # noqa: BLE001
            return False

    try:
        sel = ','.join([field, *also_keep]) or field
        r = requests.get(f'{supabase_url}/rest/v1/{table}', headers=headers,
                         params={'game_id': f'eq.{gid}', 'select': sel},
                         timeout=10)
        rows = r.json() if r.status_code == 200 else []
        if not rows:
            return False
        published = rows[0].get(field)
        if not published:
            return False      # a gap is not a change — still writable

        # 2026-09-29 · DO NOT RESTORE A PICK IN A BARRED MARKET.
        # A market that has been suppressed on measured evidence must not
        # survive because it happened to be yesterday's published pick.
        # Measured: 8 of 67 upcoming NCAAF rows held a `total` pick through
        # a full context rebuild — the engine re-scored every one of them to
        # ml or rl, and this function handed the total straight back.
        #
        # Same defect class as the market-selection stability gate, which
        # also restored a barred market because it was the prior pick. A
        # suppression that any 'keep what we had' path can undo is not a
        # suppression.
        try:
            from ensemble_scorer import TOP_PICK_BARRED
            _barred = TOP_PICK_BARRED.get(str(sport or '').upper(), set())
            _ptype = (str(published.get('type') or '').lower()
                      if isinstance(published, dict) else '')
            if _ptype in _barred:
                return False   # let the fresh pick through
        except Exception:
            pass  # never block the lock on this check failing

        # ══ 2026-11-30 · A WITHDRAWAL IS NOT A GAP ══════════════════════
        # Andy, on the Rider @ Connecticut screen: the app was showing
        # 'Connecticut ML' on a team laying 44.5 with NO posted moneyline.
        # The engine had already stopped picking it — the rebuild returned
        # None — and this function handed it straight back, three times on
        # one slate:
        #
        #   [LOCK] keeping published 'Connecticut ML' (rebuild wanted None)
        #   [LOCK] keeping published 'Fairleigh Dickinson ML'  (same)
        #   [LOCK] keeping published 'Montana St. ML'          (same)
        #
        # Holding a published pick against a rebuild is this function's
        # whole job, so the rule cannot be "any None releases": one empty
        # feed read would then wipe every published pick on the slate.
        # The distinction is whether the engine DECIDED to drop it.
        #
        # So the writer announces a deliberate suppression on the context
        # (WITHDRAWN_KEY) and the lock honours it. A bare None with no
        # announcement is still treated as a gap and still HELD — the
        # defensive default is unchanged. Exactly the TOP_PICK_BARRED
        # shape above: a suppression any 'keep what we had' path can undo
        # is not a suppression.
        _withdrawn = context.get('_pick_withdrawn')
        if _withdrawn and not context.get(field):
            _was = (published.get('label') if isinstance(published, dict)
                    else published)
            print(f'  [LOCK] RELEASED {gid}: the engine withdrew this pick '
                  f'({_withdrawn}) - a withdrawal is not a gap, so the '
                  f'published {_was!r} is NOT restored')
            return False
        new = context.get(field)
        old_lbl = published.get('label') if isinstance(published, dict) else published
        new_lbl = new.get('label') if isinstance(new, dict) else new

        # ══ 2026-10-21 · APPLY THE LOCK BEFORE ANNOUNCING IT ══
        # This assignment used to sit AFTER the print below, and the print
        # carried a lock emoji. On a cp1252 console (Windows, any run without
        # PYTHONIOENCODING=utf-8) that print raises UnicodeEncodeError, which
        # jumps to the handler at the bottom — so the lock SILENTLY FAILED
        # OPEN at the exact moment it had decided to hold a published pick,
        # and the handler's own warning then crashed on its warning glyph too.
        #
        # Caught while verifying the receipt-aware lock above: the traceback
        # proved the lock had already found the receipt and the published
        # value, and was one line from applying it.
        #
        # Nothing cosmetic may sit between a decision and its application.
        # The write happens first and the message is best-effort.
        context[field] = published
        # ══ 2026-10-23 · A LOCK MAY HOLD A PICK, NOT A MISSING NUMBER ══
        # ANDY, on today's Blackhawks game: "plays says over then below
        # published at 0 we beat market by 6.5. The otal would never publish
        # at 0 that makes nbo sense".
        #
        # The published pick was {type:'total', side:'OVER', line:null,
        # label:'Over'} -- made before close_total landed, so it never had a
        # number. recover_total_line fills that from close_total at the shared
        # defensive-gate chokepoint, but the gate runs on the REBUILD, and this
        # lock then discards the rebuild and restores the published row. So the
        # repair could never reach the stored pick and the card kept showing
        # "published at 0".
        #
        # Filling in the number is not changing the pick: the side stays OVER,
        # the market stays total, and 6.5 is the number the pick was always
        # implicitly against. What this lock exists to prevent is the CALL
        # moving after users have seen it, and that is untouched. So the
        # recovery is applied to the preserved pick as well.
        #
        # Wrapped, and placed strictly AFTER the restore, because of the note
        # directly above: nothing may sit between the lock's decision and its
        # application, and a missed recovery must never cost the lock.
        #
        # 2026-10-31: `sport` is now passed. Without it the recovery could
        # only parse a number already present in the label, so a bare
        # "Portland Trail Blazers ATS" stayed lineless and the lock kept it
        # over a rebuild that wanted "Portland Trail Blazers -7.5". The
        # close_spread fallback needs the sport to know the sign convention,
        # and refuses rather than guesses for a sport that has none proven.
        try:
            from defensive_gates import recover_total_line as _rtl
            context[field] = (_rtl(context[field], context, sport)
                              or context[field])
        except Exception:                                  # noqa: BLE001
            pass
        if old_lbl != new_lbl:
            try:
                print(f"  [LOCK] {sport} PICK LOCKED - keeping published "
                      f"'{old_lbl}' (rebuild wanted '{new_lbl}') "
                      f"for {str(gid)[:14]}")
            except Exception:                              # noqa: BLE001
                pass
        for k in also_keep:
            if rows[0].get(k) is not None:
                context[k] = rows[0][k]
        return True
    except Exception as e:
        # Never fail the write over the lock. A missed lock costs one
        # overwritten pick; a raised exception costs the whole context row.
        try:
            print(f'  [WARN] {sport} pick-lock check failed '
                  f'({type(e).__name__}) - write proceeding unlocked')
        except Exception:                                  # noqa: BLE001
            pass
        return False


if __name__ == '__main__':
    now = _et_now()
    print(f'ET now: {now:%Y-%m-%d %H:%M} (dow={now.weekday()})')
    for s in ('MLB', 'NFL', 'NCAAF', 'NHL', 'NBA', 'NCAAB', 'UFC'):
        print(f'  {s:<6} lock_active={lock_active(s)}')
