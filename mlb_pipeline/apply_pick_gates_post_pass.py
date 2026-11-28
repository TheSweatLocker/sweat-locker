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

Dry run unless --apply.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from collections import Counter
from datetime import datetime, timezone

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
# Field on each table that carries kickoff/first-pitch, for the started check.
START_COLS = ('kickoff_utc', 'game_time_utc', 'start_time_utc', 'commence_time')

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


def _started(row: dict, now: datetime) -> bool:
    for c in START_COLS:
        v = row.get(c)
        if not v:
            continue
        try:
            dt = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
        except ValueError:
            continue
        if not dt.tzinfo:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt <= now
    return False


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
    today = str(now.date())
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
            if _started(ctx, now):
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
            changed.append((ctx, pp, new, before, after))

        print(f'\n=== {sport} === {len(rows)} forward rows · no pick {nopick} '
              f'· started/skipped {skipped_started} · unchanged {same} '
              f'· refused promotions {refused_promo} · subtitle fixes {sub_fixed}'
              f' · CHANGED {len(changed)}')
        # 2026-10-07: was changed[:12]. This is the only review surface for a
        # pass that rewrites stored picks, and on the first NFL run it hid 41
        # of 53 changes behind "… and 41 more" — so nobody could see what they
        # were approving. --limit keeps output sane on a huge catch-up run.
        for ctx, pp, new, b, a in changed[:args.limit]:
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

        if args.apply and changed and args.shadow_only:
            print(f'   [shadow-only] {len(changed)} pick change(s) '
                  f'NOT written — drop --shadow-only to apply them')
        if args.apply and changed and not args.shadow_only:
            ok = blocked = 0
            for ctx, pp, new, b, a in changed:
                gid = str(ctx['game_id'])
                q = urllib.parse.quote(gid, safe='')
                # ══ TWO-STEP, AND VERIFIED BY READ-BACK ══
                # enforce_pick_lock() is a DB trigger: it refuses a
                # primary_play LABEL change on a stamped game and RETURNS 204
                # anyway. Clearing the stamp in the SAME statement is also
                # refused, because the trigger compares labels first and that
                # branch writes OLD.pick_locked_at straight back.
                #
                # So the stamp must be cleared in its own statement, then the
                # pick written. This is the escape hatch 20260926b documented
                # and 20260929d actually made work; the clear is logged to
                # pick_lock_drift, so "who unlocked this and when" stays a
                # query rather than a guess.
                #
                # Every write is then READ BACK. A 204 from PostgREST means
                # "statement ran", not "value changed" — trusting it is how an
                # earlier pass in this session reported patched=103 while the
                # database discarded all 103.
                requests.patch(f'{SB}/rest/v1/{tbl}?game_id=eq.{q}',
                               headers=WH, json={'pick_locked_at': None},
                               timeout=40)
                requests.patch(f'{SB}/rest/v1/{tbl}?game_id=eq.{q}',
                               headers=WH, json={'primary_play': new},
                               timeout=40)
                # Re-stamp: the corrected pick is now the published one and
                # deserves the same protection the old one had.
                requests.patch(
                    f'{SB}/rest/v1/{tbl}?game_id=eq.{q}', headers=WH,
                    json={'pick_locked_at':
                          datetime.now(timezone.utc).isoformat()}, timeout=40)
                rb = requests.get(f'{SB}/rest/v1/{tbl}', headers=RH, params={
                    'select': 'primary_play', 'game_id': f'eq.{gid}'},
                    timeout=40)
                got = (rb.json() or [{}])[0].get('primary_play') or {} \
                    if rb.status_code == 200 else {}
                if (got.get('type'), got.get('label')) == (a[0], a[2]):
                    ok += 1
                else:
                    blocked += 1
                    if blocked <= 3:
                        print(f'  ! {gid}: write did NOT stick — still '
                              f'{got.get("type")}/{got.get("label")}')
            print(f'   patched {ok}/{len(changed)}'
                  + (f'  ✖ BLOCKED {blocked}' if blocked else ''))
            grand['patched'] += ok
            grand['blocked'] += blocked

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
                merged = dict(pp)
                merged.update(add)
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
          f'BLOCKED {grand["blocked"]} · skipped started {grand["started"]}')
    print(f'LR shadow recorded on {grand["shadow_written"]} of '
          f'{grand["shadow_rows"]} pick(s) that carried none '
          f'(no tier/side/label change on any of them)')
    if not args.apply:
        print('[dry] nothing written — pass --apply')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
