"""Re-apply the defensive gates to STORED primary_play rows.

══ 2026-10-02 · WHY A POST-PASS AND NOT JUST THE CALL SITE ══
Every sport's context builder already calls apply_all_defensive_gates, and
the gates are correct — verified directly on the stored NE @ BUF row:

    apply_heavy_ml_spread_reroute  ->  BUF ML -305  =>  BUF -7
    apply_all_defensive_gates      ->  BUF -7, tier COVERAGE

But the live row still read "BUF ML, LEAN, -305" after a full rebuild. The
gates run on the IN-FLIGHT row mid-build, and the market columns
(close_home_ml, close_spread) are not reliably populated at that point — so
a price-dependent gate silently finds nothing to act on and returns the pick
untouched. `_any()` in apply_unpriced_market_gate fails OPEN by design when
no price column EXISTS (correct for NCAAB, which has none), and an in-flight
row that has not been given its price columns yet looks exactly like that.

Measured after rebuilding all three sports with locks bypassed:
    NFL    40 of 69 ML picks still past -200  (incl. DET ML -225 PRIME)
    NCAAF  13 of 29 still past -200           (incl. Michigan ML -225 STRONG)
    NHL    28 of 48 picks unpriced but at a published tier

That is the lesson from this session restated: I validated the gate on the
population where prices exist (stored rows) rather than the population the
change actually runs against (in-flight rows).

This pass reads rows back AFTER the build, when every column is populated,
and applies the same gate chain.

NOT BLINDLY IDEMPOTENT, WHICH IS WHY IT ONLY DEMOTES. apply_all_defensive_gates
includes the LR override, and that can RAISE a tier — the first dry run here
surfaced LEAN -> STRONG promotions on NBA and MLB rows. A promotion arriving
through a plumbing job is a model change with no before/after behind it, so
only reroutes, unpriced caps and tier DEMOTIONS are written. Promotions are
counted and refused. With that guard the pass is safe to run every cycle.

NEVER TOUCHES A STARTED GAME. A pick on a game already under way is the
historical record of what was published; only future games are re-gated.
That rule was broken for three sports of six until 2026-12-06 -- see
START_COL below.

== 2026-12-06 . HOW A CORRECTION LANDS, AND WHEN IT MUST NOT ==============
This pass used to clear `pick_locked_at`, write, and re-stamp. That dance
had been a no-op since 2026-10-31 and it is gone; the write is one
statement. The rule now lives in enforce_pick_lock(), which cannot be
forgotten by a writer:

  * a TIER DEMOTION or cap keeps the label, so it has always landed;
  * a HEAVY-ML DE-RISK (ml -> rl/spread, same side, same team) is admitted
    while no side pick on the game has been published (20261206b);
  * once a side pick HAS shipped, the stored row must keep agreeing with an
    immutable receipt, so the change is refused. This pass does not attempt
    it -- it reports it under "GATE CORRECTION(S) BLOCKED BY A PUBLISHED
    RECEIPT", because the remedy is a void decision and that is Andy's.

Exit 1 only if a write was discarded on an UNPUBLISHED pick, which under
20261206b means the migration is not applied.

Dry run unless --apply.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo('America/New_York')
except Exception:                                    # pragma: no cover
    _ET = timezone(timedelta(hours=-5))

import requests
from dotenv import load_dotenv

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
load_dotenv('.env')
SB = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
RH = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
WH = {**RH, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}

TABLES = {
    'NFL':   'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NHL':   'nhl_game_context',
    'NBA':   'nba_game_context',
    'MLB':   'mlb_game_context',
    # 2026-11-18: NCAAB was the one sport missing from this dict AND the one
    # sport whose builder never calls apply_all_defensive_gates, so every
    # gate in that module was dark for it twice over -- which is how
    # "Kansas ML" shipped at -2100 on a 16.5 spread. Adding it here is the
    # cheaper half of the fix: this pass only demotes and reroutes, so it
    # cannot re-score the NCAAB board.
    'NCAAB': 'ncaab_game_context',
}
# == 2026-12-06 . THE STARTED FILTER WAS DEAD ON THREE SPORTS OF SIX =====
# This was a tuple of candidate names tried in order:
#     ('kickoff_utc', 'game_time_utc', 'start_time_utc', 'commence_time')
# `game_time_utc` and `start_time_utc` exist on NO context table. Checked
# against the live schema 2026-12-06:
#
#     NFL    kickoff_utc        matched
#     NCAAF  kickoff_utc        matched
#     NHL    commence_time      matched
#     NCAAB  game_time_et       NO MATCH -> _started() always False
#     NBA    commence_time_utc  NO MATCH -> _started() always False
#     MLB    (none)             NO MATCH -> _started() always False
#
# So this pass re-gated games that had ALREADY TIPPED on three sports, which
# its own docstring says it must never do ("NEVER TOUCHES A STARTED GAME").
# enforce_pick_lock() caught the writes -- 657 'game already started'
# refusals in pick_lock_drift -- but the pass believed it was allowed, and a
# refusal it does not expect is a refusal it does not report.
#
# A tuple of guesses hides a miss; a per-sport map cannot. This is the SAME
# map enforce_pick_lock() resolves in SQL, so there is one convention with
# two readers rather than two conventions
# ([[feedback_a_stub_can_outlive_its_blocker]]).
#
# ncaab's `game_time_et` really does store UTC -- verified on 1,369 of 1,369
# rows -- so it is compared RAW and never shifted
# ([[feedback_game_time_et_stores_utc]]).
START_COL = {
    'NFL':   'kickoff_utc',
    'NCAAF': 'kickoff_utc',
    'NCAAB': 'game_time_et',
    'NBA':   'commence_time_utc',
    'NHL':   'commence_time',
    'MLB':   None,      # no start timestamp exists -- date fallback below
}

# Markets that ARE the game's side. A published prop does not freeze a side
# pick, and a published side pick does.
SIDE_MARKETS = ('ml', 'rl', 'spread', 'puckline', 'pl')

# Tier ordering, best first. Used to tell a demotion from a promotion so this
# pass can refuse the latter.
_RANK = {'PRIME': 0, 'STRONG': 1, 'LEAN': 2, 'COVERAGE': 3, 'PASS': 4,
         'SKIP': 4, 'NONE': 5}

# The model's OPINION, as distinct from the pick. Persisted even when
# this pass refuses to change the pick -- see the note at the exits.
SHADOW_KEYS = ('_lr_ml_shadow', '_lr_total_shadow')


def paged(tbl: str, params: dict) -> list:
    out, off = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/{tbl}', headers=RH,
                         params=dict(params, limit='1000', offset=str(off)),
                         timeout=120)
        if r.status_code not in (200, 206):
            print(f'  ! {tbl} {r.status_code} {(r.text or "")[:140]}')
            return out
        body = r.json()
        if not isinstance(body, list):
            return out
        out += body
        if len(body) < 1000:
            return out
        off += 1000


def _started(row: dict, now: datetime, sport: str) -> bool:
    """Has this game begun? Reads the column THIS sport actually has.

    Falls back to the ET date only where no start timestamp exists (MLB) or
    the stored one will not parse -- the same fallback enforce_pick_lock()
    uses, and one day coarser than a real timestamp. Returning False on an
    unknown start time matches the trigger, which treats an unparseable
    value as not-started rather than throwing.
    """
    col = START_COL.get(sport)
    if col:
        v = row.get(col)
        if v:
            try:
                dt = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
            except ValueError:
                dt = None
            if dt is not None:
                if not dt.tzinfo:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt <= now
    gd = str(row.get('game_date') or '')[:10]
    if len(gd) == 10:
        try:
            return (datetime.strptime(gd, '%Y-%m-%d').date()
                    < now.astimezone(_ET).date())
        except ValueError:
            return False
    return False


def _identity(pp: dict) -> tuple:
    """(side, market, team) -- what enforce_pick_lock() compares.

    The team is the label with its LAST space-separated token removed, which
    is how the trigger does it: college names contain spaces, so taking the
    first token would read "Penn State" and "Penn Quakers" as one team. A
    single-token label keeps itself, matching regexp_replace's no-match.
    """
    lbl = str(pp.get('label') or '')
    team = ' '.join(lbl.split()[:-1]) or lbl
    return (str(pp.get('side') or ''), str(pp.get('type') or ''), team)


def _shipped_sides(sport: str, since: str) -> dict:
    """{game_id: [receipt, ...]} for SIDE picks already PUBLISHED.

    == 2026-12-06 . PUBLICATION IS THE BOUNDARY, NOT THE STAMP ==========
    A published receipt's line is immutable: PATCHing public_receipts
    returns 200 and silently keeps the old value, so a pick that has
    shipped can only be VOIDED, never restated
    ([[feedback_a_published_receipts_line_is_immutable]]). Once a side pick
    on a game has shipped, rewriting the stored row's side, market or team
    makes the row disagree with a receipt nobody can correct -- which is
    exactly the defect that broke 17 NCAAB rows on the morning of 12-06.

    So this pass does not ATTEMPT such a change. It reports it as needing a
    void decision, which is a human call. Where nothing has shipped the
    write goes through untouched -- enforce_pick_lock() admits the heavy-ML
    de-risk on an unpublished pick as of 20261206b.

    game_id here is the md5 key shared with the context tables, NOT
    source_id (the jerry_reads row id) -- keying on the wrong one is how a
    freeze printed "17 game(s) frozen" and skipped zero
    ([[feedback_two_tables_two_key_spaces]]).
    """
    out: dict = {}
    for r in paged('public_receipts',
                   {'select': 'game_id,surface,market,pick_label,pick_odds,'
                              'tier,published_at,result',
                    'sport': f'eq.{sport}',
                    'market': f'in.({",".join(SIDE_MARKETS)})',
                    'game_date': f'gte.{since}'}):
        if r.get('published_at'):
            out.setdefault(str(r.get('game_id')), []).append(r)
    return out


# ══ 2026-12-16 · A REFUSAL THE RULE MAKES IS NOT A BLOCKED WRITE ══════
#
# `BLOCKED` exits 1 and its comment said the refusal "cannot happen" under
# 20261206b. That is not what 20261206b does. It admits exactly ONE
# transition -- ml -> rl/spread, same side, same team, nothing published,
# not started -- and its own blast-radius table says it "keeps refusing
# 542, including all 356 side-or-team changes on unpublished picks".
#
# So the single most common refusal in this pipeline is one the migration
# was written to make, and this pass was scoring it as proof the migration
# is missing. Measured from `workflow_heartbeat` over 2026-12-10..12-16:
# **34 red runs across four workflows** -- nightly_cross_sport 13,
# mlb_grade_overnight 12, nfl_pipeline 9 (nba_pipeline 1) -- and today's
# 21:42 run is the shape exactly: `pick_lock_drift` holds
# "locked pick changed: side HOME->AWAY type rl->rl team ARI->NYJ",
# refused correctly, counted as BLOCKED, exit 1.
#
# The rule is NOT re-derived here -- a third copy of it is how the trigger
# and this pass drift apart (test_pick_lock_derisk.py guards exactly that).
# Instead the trigger's OWN reason is read back from `pick_lock_drift`,
# which 20261206b writes on every refusal precisely so "the next one is a
# query". A refusal with NO drift row is still unexplained and still
# exits 1 -- that was the point of B307 and it is kept.
def _refusal_reason(sport: str, gid: str) -> str:
    """The trigger's own words for the newest refusal on this game, or ''."""
    try:
        r = requests.get(f'{SB}/rest/v1/pick_lock_drift', headers=RH,
                         timeout=30,
                         params={'select': 'reason,wanted_label,kept_label,'
                                           'attempted_at',
                                 'game_id': f'eq.{gid}',
                                 'order': 'attempted_at.desc',
                                 'limit': '1'})
        if r.status_code != 200:
            return ''
        rows = r.json() or []
        return str((rows[0].get('reason') if rows else '') or '')
    except Exception:
        return ''


#: Refusals the live rule is SUPPOSED to make. Matched on the trigger's
#: own reason text, which 20261206b owns, so adding a refusal class to the
#: SQL cannot leave this list silently stale -- an unrecognised reason
#: falls through to BLOCKED and still exits 1.
#: Order matters: the shipped-receipt and started reasons arrive EMBEDDED
#: in a "locked pick changed" sentence, so the specific needles are tested
#: first or the generic one swallows them and reports the vaguer meaning.
EXPECTED_REFUSALS = (
    ('a side pick has already shipped',
                             'de-risk refused because a receipt shipped -- '
                             'a published line is immutable; void it or '
                             'leave it'),
    ('game already started', 'the trigger reads this game as STARTED while '
                             'this pass read it as upcoming -- the two '
                             'start-column maps DISAGREE'),
    ('locked pick changed',  'side/market/team change on a stamped pick -- '
                             'refused by design; the remedy is a void '
                             'decision or the SQL unlock hatch'),
)


def _classify_refusal(reason: str) -> tuple[bool, str]:
    """(expected?, what it means). Unknown or missing -> not expected."""
    low = reason.lower()
    for needle, meaning in EXPECTED_REFUSALS:
        if needle.lower() in low:
            return True, meaning
    return False, (f'unrecognised refusal: {reason[:160]}' if reason
                   else 'NO pick_lock_drift row -- the write was discarded '
                        'with no recorded reason')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', help='limit to one sport')
    ap.add_argument('--apply', action='store_true')
    # 2026-11-28 . The two halves of this pass have different blast
    # radii. Recording an LR shadow changes no tier, side or label and
    # is safe on a live slate; writing the DEMOTIONS changes published
    # picks. The pass had never run for NHL at all, so its first
    # --apply would have demoted 8 picks mid-slate as a side effect of
    # a plumbing fix. Those are separate decisions and now take
    # separate flags.
    ap.add_argument('--shadow-only', action='store_true',
                    help='write ONLY the LR shadow evidence; make no '
                         'tier/side/label change')
    ap.add_argument('--limit', type=int, default=80,
                    help='how many changes to print (default 80)')
    args = ap.parse_args()

    from defensive_gates import apply_all_defensive_gates

    now = datetime.now(timezone.utc)
    # == 2026-12-06 . THE SLATE IS AN ET DAY, NOT A UTC ONE ==============
    # This was str(now.date()) -- the UTC date -- and `game_date` is an ET
    # date. Between 00:00 and 04:59 UTC the two disagree, so for five hours
    # every night the `game_date >= today` filter excluded the slate that
    # was actually in play. Measured at 2026-12-07T00:11Z / 2026-12-06
    # 19:11 ET: 'today' read 2026-12-07 and both live NFL games vanished
    # from an 80-row read, which is 7pm-midnight ET -- prime time
    # ([[feedback_resolve_the_slate_not_the_clock]]).
    today = str(now.astimezone(_ET).date())
    sports = ([args.sport.upper()] if args.sport else list(TABLES))
    grand = Counter()

    for sport in sports:
        tbl = TABLES.get(sport)
        if not tbl:
            continue
        rows = paged(tbl, {'select': '*', 'game_date': f'gte.{today}'})
        if not rows:
            continue
        changed, skipped_started, nopick, same = [], 0, 0, 0
        shadow_only = []
        refused_promo = 0
        sub_fixed = 0
        for ctx in rows:
            pp = ctx.get('primary_play')
            if not isinstance(pp, dict) or not pp.get('type'):
                nopick += 1
                continue
            if _started(ctx, now, sport):
                skipped_started += 1
                continue
            # 2026-11-28 . SNAPSHOT BEFORE THE MUTATION. The gate chain
            # MUTATES pp in place on several paths -- the LR abstain and
            # coin-flip-overruled branches do `old_pp = pp` and then
            # `old_pp['_lr_ml_shadow'] = pred`, so pp and the returned
            # new are the SAME object. Testing `pp.get(k) is None` after
            # the call therefore compares the dict with itself and finds
            # nothing new, while `before == after` is trivially true --
            # so the row counted as unchanged and the freshly computed
            # shadow was dropped. Caught on 3 live rows that had a
            # perfectly good prediction
            # ([[feedback_snapshot_before_the_mutation]]).
            _had_shadow = {k: pp.get(k) is not None for k in SHADOW_KEYS}
            try:
                new = apply_all_defensive_gates(pp, ctx, sport=sport)
                # 2026-10-03 · the edge check runs AFTER the gates in every
                # context builder (see model_edge.apply_to_pick — it exists
                # separately because the LR path covers only lr_v1, and
                # ensemble_v2 produced 263 of 319 picks). This pass has to
                # mirror that order or a stored row never receives the cap:
                # the 10-03 non-positive-edge change would have been inert on
                # all 16 affected live picks without it.
                try:
                    from model_edge import apply_to_pick as _edge_apply
                    new = _edge_apply(new, ctx) or new
                except ImportError:
                    pass
            except Exception as e:
                print(f'  ! gate raised on {ctx.get("game_id")}: '
                      f'{type(e).__name__}: {e}')
                continue
            if not isinstance(new, dict):
                continue
            before = (pp.get('type'), pp.get('side'), pp.get('label'),
                      pp.get('tier'))
            after = (new.get('type'), new.get('side'), new.get('label'),
                     new.get('tier'))
            # 2026-10-02 · A STALE SUBTITLE IS A USER-VISIBLE DEFECT, so it
            # has to count as a change. This tuple was (type, side, label,
            # tier) only, which meant the pass reported CHANGED 0 on rows
            # whose `sub` still named the old market: Auburn @ Tennessee read
            # "Tennessee ML: Model projects 8.72-point edge" under a pick
            # labelled Tennessee -6.5. Comparing the subtitle's leading label
            # against the pick's own label catches exactly that, without
            # treating ordinary prose differences as changes.
            def _stale_ml_sub(d):
                """True only for the ML->spread reroute artifact.

                NARROW ON PURPOSE. A first attempt rewrote any subtitle whose
                prefix differed from the label, which would have CORRUPTED two
                live rows: PHI ML and Missouri ML carry
                    "⚠ Downgraded to LEAN: MC sim at 42%"
                — an intentional, user-facing gate disclosure that merely
                happens to contain a colon. Rewriting it to "PHI ML: MC sim at
                42%" would delete the warning.

                So the test is the artifact's exact shape: the subtitle leads
                with "<team> ML" while the pick is no longer a moneyline, and
                the team still matches. Anything else is left alone.
                """
                s, lb = d.get('sub'), d.get('label')
                if not isinstance(s, str) or not lb or ':' not in s:
                    return False
                pre, lb = s.split(':', 1)[0].strip(), str(lb).strip()
                if not pre.endswith(' ML') or lb.endswith(' ML'):
                    return False
                return lb.startswith(pre[:-3].strip())

            # REPAIR, don't just detect. apply_heavy_ml_spread_reroute fixes
            # the subtitle when it reroutes, but a row rerouted on an earlier
            # run returns early from that gate (already 'rl'), so its stale
            # subtitle can only be repaired here.
            if _stale_ml_sub(new):
                _s = new['sub']
                new = dict(new)
                new['sub'] = f"{new['label']}:{_s.split(':', 1)[1]}"
                sub_fixed += 1

            # ══ 2026-11-18 · THE MONEYLINE'S IMPLIED % ON A SPREAD PICK ══
            # apply_heavy_ml_spread_reroute now drops this clause when it
            # reroutes, but for exactly the reason the repair above exists, a
            # row rerouted on an EARLIER run comes back as type 'rl' and
            # returns early from that gate -- so a row already carrying the
            # artifact can only be repaired here.
            #
            # Measured 2026-11-18, stored rows from 11-01: 46 non-ml picks
            # state a moneyline implied probability as their reason -- NFL 41,
            # NBA 5. The 11-18 Sharp's 1.8u top play was one of them,
            # "65% vs 73% implied -- the market is shorter than we are" on a
            # SPREAD, where 73% is the OKC moneyline at about -250. NFL's
            # variant asserts a negative number outright: "SEA - 63% vs 69%
            # implied - -6.2pp edge".
            #
            # conviction is a probability of WINNING; a spread needs a cover
            # probability, which the pipeline does not compute. So the clause
            # is not stale, it is a category error -- model_edge.edge_pp()
            # refuses non-ML picks for this very reason. The spread is
            # UNEVALUATED, not short, and the repair says so while keeping
            # the model's own number, which is still true.
            #
            # NARROW, like _stale_ml_sub: only a non-ml pick whose sub
            # carries " vs N% implied".
            def _ml_implied_on_non_ml(d):
                s = d.get('sub')
                if not isinstance(s, str):
                    return False
                if str(d.get('type') or '').lower() == 'ml':
                    return False
                return '% implied' in s and ' vs ' in s

            if _ml_implied_on_non_ml(new):
                _s = new['sub']
                _lead = _s.split(' vs ', 1)[0].rstrip(' ·-—')
                if _lead:
                    new = dict(new)
                    new['sub'] = (
                        f'{_lead} — expressed on the spread, so no cover '
                        f'probability and no edge is claimed')
                    new['_ml_implied_prose_dropped'] = {
                        'was': _s, 'repaired_by': 'apply_pick_gates_post_pass',
                        'basis': 'conviction is a win probability; a spread '
                                 'needs a cover probability. model_edge.'
                                 'edge_pp() refuses non-ML picks for the '
                                 'same reason.',
                    }
                    sub_fixed += 1

            # == 2026-11-28 . REFUSING THE ACTION MUST NOT DISCARD THE
            #                EVIDENCE =======================================
            # The LR shadow is the model's OPINION, not a pick change, and
            # this pass dropped it on BOTH of its exits. A row whose only
            # difference was a freshly computed `_lr_ml_shadow` compared
            # equal on (type, side, label, tier) and hit `continue` as
            # "unchanged"; a row whose shadow also raised the tier was
            # refused as a promotion. So the shadow was recomputed every
            # cycle and thrown away every cycle.
            #
            # That is what turned the POTD's own LR gate off. The gate reads
            # primary_play._lr_ml_shadow; with the key absent it computes
            # p_support = None and admits the candidate UNCHECKED, in
            # silence ([[feedback_a_null_never_reaches_a_gate]]). Measured
            # 2026-11-28: 5 of 28 POTDs since 11-01 were admitted that way.
            #
            # WHY the key is absent at build time and computable here: every
            # NBA and NHL LR feature is a CLOSING PRICE -- NBA (close_spread,
            # close_total, close_home_ml, close_away_ml), NHL
            # (close_puckline, close_total, close_home_ml, close_away_ml).
            # The context builder runs the gates on the in-flight row BEFORE
            # prices land, so n_imputed == len(features), `_is_blind`
            # correctly returns True and `_lr_predict_ml` returns None -- and
            # that exit records nothing. NFL also carries
            # home_rest/away_rest/div_game and so can never be fully blind,
            # which is exactly why NFL and NCAAF sat at ~100% coverage while
            # NBA `rl` ran 26.6% and NHL totals 1.6%. This pass reads rows
            # back AFTER prices land, so it is the only place the shadow can
            # be computed at all.
            #
            # The shadow is therefore persisted ON ITS OWN, with NO tier,
            # side, label, sub or conviction change. It needs no pick-lock
            # dance either: enforce_pick_lock() compares LABELS and this
            # write does not touch one.
            _shadow_add = {k: new.get(k) for k in SHADOW_KEYS
                           if new.get(k) is not None and not _had_shadow[k]}

            if before == after and new.get('sub') == pp.get('sub'):
                same += 1
                if _shadow_add:
                    shadow_only.append((ctx, pp, _shadow_add))
                continue
            # 2026-10-02 · DEMOTIONS AND REROUTES ONLY.
            # apply_all_defensive_gates includes the LR override, which can
            # RAISE a tier — so re-running the chain is not idempotent for
            # those paths. The first dry run surfaced LEAN -> STRONG
            # promotions on NBA and MLB rows. This pass exists to apply
            # defect fixes to stored rows, not to re-score the board, so a
            # promotion is refused: it would be a model change arriving
            # through a plumbing job, with no before/after behind it.
            if not (new.get('_heavy_ml_reroute') or new.get('_unpriced_market')):
                if _RANK.get(str(after[3]).upper(), 9) < \
                        _RANK.get(str(before[3]).upper(), 9):
                    refused_promo += 1
                    # The promotion is still refused; only the evidence
                    # for it is kept, so the POTD gate can judge.
                    if _shadow_add:
                        shadow_only.append((ctx, pp, _shadow_add))
                    continue
            # == 2026-12-16 . THE THIRD EXIT THAT DROPPED THE EVIDENCE ==
            # The two `continue`s above already learned on 11-28 that
            # refusing the ACTION must not discard the OPINION. A
            # change the pick lock then refuses is a third exit with
            # the same shape, and it was missed: the row ends up with
            # neither the new pick nor the shadow, so the POTD's LR
            # gate reads None and admits the candidate unchecked.
            #
            # Measured on the 12-16 NHL slate: Rangers @ Flyers was
            # the ONLY game of 4 with no `_lr_ml_shadow`, and it is
            # the same game `pick_lock_drift` shows refused seven
            # times (kept 'New York Rangers ML', wanted 'Philadelphia
            # Flyers ML'). One game, one mechanism -- and it is why
            # consistency_watchdog's lr_shadow_coverage check has been
            # CRITICAL on every run.
            #
            # So the shadow travels WITH the change now, and the write
            # loop hands it to the shadow_only path on either refusal.
            changed.append((ctx, pp, new, before, after, _shadow_add))

        print(f'\n=== {sport} === {len(rows)} forward rows · no pick {nopick} '
              f'· started/skipped {skipped_started} · unchanged {same} '
              f'· refused promotions {refused_promo} · subtitle fixes {sub_fixed}'
              f' · CHANGED {len(changed)}')
        # 2026-10-07: was changed[:12]. This is the only review surface for a
        # pass that rewrites stored picks, and on the first NFL run it hid 41
        # of 53 changes behind "… and 41 more" — so nobody could see what they
        # were approving. --limit keeps output sane on a huge catch-up run.
        for ctx, pp, new, b, a, _sh in changed[:args.limit]:
            rr = ' [reroute]' if new.get('_heavy_ml_reroute') else ''
            up = ' [unpriced]' if new.get('_unpriced_market') else ''
            print(f"   {str(ctx.get('away_team'))[:13]:13s}@"
                  f"{str(ctx.get('home_team'))[:13]:13s} "
                  f"{b[0]}/{str(b[2])[:18]:18s}/{b[3]:8s} -> "
                  f"{a[0]}/{str(a[2])[:18]:18s}/{a[3]}{rr}{up}")
        # Was hardcoded to 12 alongside the old slice, so after --limit landed
        # it still announced "… and 41 more" on a run that had printed all 53.
        # A review surface that misreports its own completeness is worse than
        # one that truncates honestly.
        if len(changed) > args.limit:
            print(f'   … and {len(changed) - args.limit} more '
                  f'(raise --limit to see them)')

        grand['changed'] += len(changed)
        grand['started'] += skipped_started

        if changed and args.shadow_only:
            # == 2026-12-16 . --shadow-only DROPPED THE SHADOW IT PROMISES ==
            # The flag says "write ONLY the LR shadow evidence; make no
            # tier/side/label change" -- and then skipped the whole write
            # block, which is where a CHANGED row's shadow was being held.
            # So in this mode a row that wanted a pick change got neither
            # the change (correct) nor the shadow (the opposite of what the
            # flag is for). nhl_pipeline is the one workflow that runs with
            # it, so NHL is where the gap showed: Rangers @ Flyers, the one
            # game of 4 carrying no `_lr_ml_shadow` on 12-16.
            _sh_held = [(ctx, pp, sh) for ctx, pp, _n, _b, _a, sh
                        in changed if sh]
            shadow_only.extend(_sh_held)
            print(f'   [shadow-only] {len(changed)} pick change(s) '
                  f'NOT written — drop --shadow-only to apply them'
                  + (f'; keeping the LR shadow on {len(_sh_held)} of them'
                     if _sh_held else ''))
        if changed and not args.shadow_only:
            # == 2026-12-06 . THE BYPASS NEVER BYPASSED ANYTHING =========
            # This block used to write every pick in THREE statements:
            # clear `pick_locked_at`, write `primary_play`, re-stamp. The
            # comment called it "the escape hatch 20260926b documented and
            # 20260929d actually made work".
            #
            # It has been a no-op since 2026-10-31. 20260929d made the
            # stamp clearable by deliberately NOT restoring it in the
            # identical-label branch; 20261007a reintroduced that exact
            # line, 20261031a re-applied it, 20261206a carried it forward.
            # A PATCH of {"pick_locked_at": null} changes no label, so it
            # lands in that branch and has its stamp written straight back.
            #
            # PROVEN ON A LIVE ROW rather than inferred: this pass
            # attempted the clear on DET@ATL 57 times on 12-06.
            # `pick_locked_at` still reads 2026-11-25T21:57:19, the value
            # it held before the first attempt.
            #
            # So the dance is gone and the write is one statement. What
            # replaces the unlock is a RULE, in the one place a writer
            # cannot forget it: enforce_pick_lock() admits the heavy-ML
            # de-risk (ml -> rl/spread, same side, same team) while no side
            # pick on the game has been published, and refuses it after
            # ([[feedback_enforcement_without_a_stamper_is_half_a_guard]]).
            #
            # Measured over all 667 locked-pick refusals before the rule
            # was written: it admits 125 across 8 games and keeps refusing
            # 542, including every side-or-team change. The blast radius
            # was measured BEFORE shipping because a gate reading a
            # plausible-but-wrong column reads green while withdrawing
            # nothing ([[feedback_zero_audit_rows_prove_a_guard_never_fired]]).
            shipped = _shipped_sides(sport, today)
            ok = blocked = 0
            needs_void = []
            by_rule: list = []        # refused BY the rule, not despite it
            for ctx, pp, new, b, a, sh in changed:
                gid = str(ctx['game_id'])
                q = urllib.parse.quote(gid, safe='')
                # A pick that has SHIPPED cannot be restated, only voided.
                # Do not attempt the write: a refusal we predicted is a
                # finding, and an attempt would bury it among real ones.
                ident_moved = _identity(pp) != _identity(new)
                ship = shipped.get(gid) or []
                if ident_moved and ship:
                    needs_void.append((ctx, pp, new, ship))
                    # The void decision is Andy's; the model's opinion is
                    # not waiting on it. Same rule as the two exits above.
                    if sh:
                        shadow_only.append((ctx, pp, sh))
                    continue
                if not args.apply:
                    continue
                # ══ ONE STATEMENT, VERIFIED BY READ-BACK ══
                # A 204 from PostgREST means "statement ran", not "value
                # changed" -- trusting it is how an earlier pass reported
                # patched=103 while the database discarded all 103.
                requests.patch(f'{SB}/rest/v1/{tbl}?game_id=eq.{q}',
                               headers=WH, json={'primary_play': new},
                               timeout=40)
                rb = requests.get(f'{SB}/rest/v1/{tbl}', headers=RH, params={
                    'select': 'primary_play', 'game_id': f'eq.{gid}'},
                    timeout=40)
                got = (rb.json() or [{}])[0].get('primary_play') or {}                     if rb.status_code == 200 else {}
                if (got.get('type'), got.get('label')) == (a[0], a[2]):
                    ok += 1
                else:
                    # Ask the TRIGGER why, do not assume. A refusal the
                    # rule is built to make is a finding, not a failure.
                    why = _refusal_reason(sport, gid)
                    expected, meaning = _classify_refusal(why)
                    if expected:
                        by_rule.append((gid, pp, new, meaning, why))
                        # The pick stays as it was. The shadow is NOT a
                        # pick -- enforce_pick_lock() compares labels and
                        # this write touches none -- so the evidence lands
                        # even though the correction cannot.
                        if sh:
                            shadow_only.append((ctx, pp, sh))
                    else:
                        blocked += 1
                        if blocked <= 3:
                            print(f'  ! {gid}: write did NOT stick — still '
                                  f'{got.get("type")}/{got.get("label")}'
                                  f' — {meaning}')
            if args.apply:
                print(f'   patched {ok}/'
                      f'{len(changed) - len(needs_void)} attempted'
                      + (f'  refused by rule {len(by_rule)}'
                         if by_rule else '')
                      + (f'  ✖ BLOCKED {blocked}'
                         if blocked else ''))
                grand['patched'] += ok
                grand['blocked'] += blocked
                grand['by_rule'] += len(by_rule)
                if by_rule:
                    print(f'   {len(by_rule)} change(s) the pick lock '
                          f'refused BY DESIGN — no code change admits '
                          f'these; each needs a void decision or the SQL '
                          f'hatch:')
                    for gid, _pp, _new, meaning, why in by_rule[:args.limit]:
                        print(f'     · {gid}: {meaning}')
                        print(f'       trigger said: {why[:150]}')
            grand['needs_void'] += len(needs_void)

            # ── the finding, stated where someone will read it ──────────
            # 140 of these were refused over five weeks and the only
            # witness was a BLOCKED counter in a log nobody opened. A
            # correction that CANNOT land must say so in words, name the
            # receipt standing in its way, and name the remedy
            # ([[feedback_refusing_an_action_must_not_discard_the_evidence]]).
            if needs_void:
                print(f'\n   *** {len(needs_void)} GATE '
                      f'CORRECTION(S) '
                      f'BLOCKED BY A PUBLISHED RECEIPT — {sport} ***')
                print('   The stored pick cannot be restated: the receipt '
                      'is immutable. Void it or leave it; do not rewrite.')
                for ctx, pp, want, ship in needs_void[:args.limit]:
                    print(f"   · {str(ctx.get('away_team'))[:13]:13s}@"
                          f"{str(ctx.get('home_team'))[:13]:13s} "
                          f"gate wants {pp.get('type')}/{pp.get('label')}"
                          f" -> {want.get('type')}/{want.get('label')}")
                    for x in ship:
                        print(f"       published {x.get('surface')} "
                              f"{x.get('market')} {x.get('pick_label')} "
                              f"@{x.get('pick_odds')} tier={x.get('tier')} "
                              f"result={x.get('result')} "
                              f"({str(x.get('published_at'))[:16]})")
                if len(needs_void) > args.limit:
                    print(f'   … and {len(needs_void) - args.limit} more')

        # ---- shadow-only rows: evidence, no pick change ----------------
        if shadow_only:
            print(f'   LR shadow computable here but absent from the stored '
                  f'row on {len(shadow_only)} pick(s) - recording the '
                  f'opinion, changing no pick:')
            for ctx, pp, add in shadow_only[:args.limit]:
                _ps = []
                for k, v in add.items():
                    v = v or {}
                    _nm = k.replace('_lr_', '').replace('_shadow', '')
                    _ps.append(f'{_nm}='
                               f'{v.get("p_home_win", v.get("p_over"))}'
                               f'/{v.get("suggested_side")}')
                print(f"     + {str(ctx.get('away_team'))[:13]:13s}@"
                      f"{str(ctx.get('home_team'))[:13]:13s} "
                      f"{pp.get('type')}/{pp.get('side')} "
                      f"{str(pp.get('tier')):9s} " + ' '.join(_ps))
            if len(shadow_only) > args.limit:
                print(f'     ... and {len(shadow_only) - args.limit} more')
        grand['shadow_rows'] += len(shadow_only)
        if args.apply and shadow_only:
            sok = sbad = 0
            for ctx, pp, add in shadow_only:
                gid = str(ctx['game_id'])
                q = urllib.parse.quote(gid, safe='')
                # ══ 2026-12-16 · MERGE ONTO THE STORED ROW, NEVER ONTO pp ══
                # `merged = dict(pp)` was safe only by accident. The gate
                # chain MUTATES pp IN PLACE on several paths -- the comment
                # at the top of this loop says so: "pp and the returned new
                # are the SAME object" -- and this path was reachable only
                # from `before == after`, where that could not matter.
                #
                # It is reachable from a REFUSED change as of today, and
                # there pp may already hold the pick the lock refused. A
                # write of dict(pp) would then ship that pick through a door
                # labelled "changing no pick", which is the worst possible
                # shape for a bug: it would look like evidence in the log and
                # be a side flip in the database.
                #
                # So the shadow is merged onto a FRESH read of the stored
                # primary_play and nothing else, and the identity is asserted
                # before the PATCH. That makes a pick change impossible here
                # BY CONSTRUCTION, on this path and on the two older ones.
                pre = requests.get(f'{SB}/rest/v1/{tbl}', headers=RH,
                                   timeout=40,
                                   params={'select': 'primary_play',
                                           'game_id': f'eq.{gid}'})
                stored = (pre.json() or [{}])[0].get('primary_play') or {} \
                    if pre.status_code == 200 else None
                if isinstance(stored, str):
                    try:
                        stored = json.loads(stored)
                    except Exception:
                        stored = None
                if not isinstance(stored, dict) or not stored.get('type'):
                    sbad += 1
                    print(f'  ! {gid}: could not re-read the stored pick '
                          f'(HTTP {pre.status_code}) — shadow NOT written')
                    continue
                merged = dict(stored)
                merged.update({k: v for k, v in add.items()
                               if k in SHADOW_KEYS})
                if _identity(merged) != _identity(stored) or \
                        merged.get('tier') != stored.get('tier'):
                    sbad += 1
                    print(f'  ! {gid}: a shadow write would have moved the '
                          f'pick — REFUSED by this pass, not the database')
                    continue
                requests.patch(f'{SB}/rest/v1/{tbl}?game_id=eq.{q}',
                               headers=WH, json={'primary_play': merged},
                               timeout=40)
                # Read back: a 204 means "statement ran", not "value
                # changed" -- the same trap the pick write above documents.
                rb = requests.get(f'{SB}/rest/v1/{tbl}', headers=RH,
                                  timeout=40,
                                  params={'select': 'primary_play',
                                          'game_id': f'eq.{gid}'})
                got = (rb.json() or [{}])[0].get('primary_play') or {} \
                    if rb.status_code == 200 else {}
                if isinstance(got, str):
                    try:
                        got = json.loads(got)
                    except Exception:
                        got = {}
                if all(got.get(k) is not None for k in add):
                    sok += 1
                else:
                    sbad += 1
                    if sbad <= 3:
                        print(f'  ! {gid}: shadow write did NOT stick')
            print(f'   shadow recorded {sok}/{len(shadow_only)}'
                  + (f'  x DISCARDED {sbad}' if sbad else ''))
            grand['shadow_written'] += sok

    print(f'\n{"=" * 56}')
    print(f'changed {grand["changed"]} · patched {grand["patched"]} · '
          f'refused by rule {grand["by_rule"]} · '
          f'BLOCKED {grand["blocked"]} · skipped started '
          f'{grand["started"]} · needs void {grand["needs_void"]}')
    print(f'LR shadow recorded on {grand["shadow_written"]} of '
          f'{grand["shadow_rows"]} pick(s) that carried none '
          f'(merged onto the STORED pick, so no tier/side/label moved)')
    if not args.apply:
        print('[dry] nothing written — pass --apply')

    # == 2026-12-06 . AN UNEXPLAINED REFUSAL IS A FAILURE =================
    # `BLOCKED` used to be one line in a log. 140 heavy-ML reroutes were
    # refused over five weeks and nobody looked, because nothing ever
    # treated a refusal as an EVENT. There are now two kinds, and only one
    # of them is normal:
    #
    #   needs_void  a side pick on the game has shipped. The refusal is
    #               CORRECT -- a published receipt can only be voided, not
    #               restated -- and the remedy is a human decision. It is
    #               reported in words above and exits 0.
    #   by_rule     the database refused it and SAID WHY, and the reason is
    #               one 20261206b is built to give (a side/market/team
    #               change on a stamped pick, a de-risk after the receipt
    #               shipped, or a game the trigger reads as started). No
    #               code change admits these. Reported in words, exits 0.
    #               2026-12-16: this class used to be scored as BLOCKED and
    #               cost 34 red runs in seven days across four workflows,
    #               on the strength of a comment that claimed 20261206b
    #               admits what its own blast-radius table says it refuses.
    #   BLOCKED     the write was discarded and the trigger recorded NO
    #               reason, or a reason nothing recognises. THAT is the
    #               unexplained refusal B307 is about. Exit 1.
    if grand['by_rule']:
        print(f'\n{grand["by_rule"]} change(s) refused by the pick lock as '
              f'designed. Not a failure: 20261206b admits only the '
              f'ml->rl/spread same-team de-risk on an unpublished, '
              f'unstarted game and refuses every other identity change.')
    if grand['blocked']:
        print(f'\n*** {grand["blocked"]} write(s) discarded with NO reason '
              f'recorded by enforce_pick_lock(), or a reason nothing here '
              f'recognises. An unexplained refusal is the failure.')
        print('*** Verify the migration is live: '
              'python test_pick_lock_derisk.py --live')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
