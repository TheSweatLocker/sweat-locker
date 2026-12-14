"""Make the home-screen card recap agree with the receipts.

== 2026-10-31 . A 5-0 NIGHT RENDERED AS 2-0 ==============================
ANDY: "Noticed sweat card recap only ahs 3 plays and not graded on home
page."

Both halves of that are real, and they are the same cause. For 2026-10-30:

    public_receipts (surface=sweat_card)   5 WIN + 1 VOID
    jerry_cache.sweat_card_2026-10-30
        unified_top_picks                  3 items   <- the 3 he can see
        top_8                              2 items
        top_8_summary   {"wins":2,"losses":0,"pushes":0,"pending":0,"resolved":2}

RecapStrip.tsx builds BOTH the yesterday figure and the CARD L30D rollup by
summing `top_8_summary` across the last 30 `sweat_card_%` rows, so the home
screen reports a 5-0 card as 2-0 and the 30-day number carries the same
shortfall on every day this has happened.

WHY THE PICKS ARE MISSING. The row's `fetched_at` is 22:20:34, the exact
second Minnesota -7.5 was published -- a recompose replaced Orlando Magic
+5.5 and Golden State Warriors +3.5 in the same slots. The blob keeps only
the FINAL composition; the receipts keep every pick that was ever live.
Andy's 10-30 ruling settles which is right: "unvoid so they grade", because
"the card really did show five picks to whoever was looking across the
evening". A record that drops the plays it later replaced is not a record.

refresh_card_grades.py cannot fix this. It re-resolves PENDING grades on the
picks already in the blob, and all three of these already read 'Win'. The
defect is the composition, not the grading.

WHAT THIS DOES. For each card date in the window, adds back every sweat_card
receipt that is missing from the blob, using the RECEIPT's own line, odds,
tier and result -- the frozen row is authoritative and is not re-derived
(feedback_grade_the_leg_from_the_row_it_came_from). Then recomputes
`top_8_summary` from the union.

WHAT IT DOES NOT DO:
  * VOIDED receipts stay out. Houston Rockets -6.5 was withdrawn for failing
    coherence -- our own projection had Houston by 5.5 while we laid -6.5 --
    which is a property of the pick, not bookkeeping.
  * it never changes a result that is already decided, and never invents one.
    A receipt with a null result is added as Pending so refresh_card_grades
    can settle it later.
  * it does not remove anything. A pick in the blob with no receipt is left
    alone and reported, because the missing receipt is its own bug.

USAGE
  python reconcile_card_recap_to_receipts.py --date 2026-10-30
  python reconcile_card_recap_to_receipts.py --date 2026-10-30 --apply
  python reconcile_card_recap_to_receipts.py --days 30 --apply
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:                                              # noqa: BLE001
    pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ['SUPABASE_KEY'])
H_R = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_W = {**H_R, 'Content-Type': 'application/json',
       'Prefer': 'return=representation'}

VOIDS = ('VOID', 'VOIDED')
WON = ('WIN', 'W', 'WON')
LOST = ('LOSS', 'L', 'LOST')
PUSHED = ('PUSH', 'TIE')
#: the two lists RecapStrip and the home card read
# ══ 2026-10-31 · ADDITION AND REMOVAL ARE NOT SYMMETRIC ══════════════
# A card blob has three lists (card_summaries.CARD_LISTS) and a WITHDRAWAL
# must touch all three, because public_receipt.sweat_card_rows reads
# ('top_8', 'football_picks') and leaving a pick in football_picks lets the
# backfill re-mint its receipt -- which is exactly how a -385 ML and a
# duplicate came back three hours after being pulled.
#
# ADDING is different. football_picks is a SPORT-SPECIFIC list (it is the
# NFL/NCAAF appendix) and it is a receipt source, so restoring an NBA or
# NHL pick into it would both misfile it and mint a receipt for it. This
# script only ever adds, so it stays on the two rendered lists.
BLOBS = ('top_8', 'unified_top_picks')

#: Result strings that mean "not decided yet". Matches
#: refresh_card_grades._PENDING so a pick is never read as
#: graded by one tool and pending by the other.
_PENDING = ('', 'pending', 'none', 'null')
from card_summaries import PAIRS as _PAIRS


def _et_shift_dst():
    """UTC->ET offset, DST-correct: 4h in EDT, 5h in EST.

    2026-11-03. This file derived its own day as
    `(now_utc - _et_shift_dst()).date()`. Sweeping every UTC hour of 2026
    shows that disagrees with the true ET date in exactly one hour --
    04:00-04:59 UTC, on 127 days a year (the EST half) -- where it is a DAY
    AHEAD. Outside that hour this change is byte-identical.

    That hour is not idle: mlb_grade_overnight fires at 04:10 UTC and
    mlb_prop_calibration at 04:30 UTC, and the nightly chain the first runs
    includes the graders and the void sweep. A day-ahead date on a grader is
    feedback_window_from_runner_clock_is_a_day_ahead.

    Falls back to the old constant if sweat_dates or tzdata is unavailable,
    so this can never be the reason a job fails.
    """
    try:
        from sweat_dates import et_shift
        return et_shift()
    except Exception:                                        # noqa: BLE001
        import datetime as _d
        return _d.timedelta(hours=4)


def _et_today() -> str:
    return (dt.datetime.now(dt.timezone.utc)
            - _et_shift_dst()).date().isoformat()


def _is_owner_curated(blob) -> bool:
    """True when this payload was hand-filled. Delegates to the one module
    that owns the question so a second definition cannot drift from it."""
    try:
        from owner_curation_lock import is_owner_curated
    except Exception:                                       # noqa: BLE001
        # Fail CLOSED: if the lock cannot be imported we must not conclude
        # "not curated" and start appending to someone's hand-made card.
        return bool(isinstance(blob, dict) and blob.get('_owner_curated'))
    return is_owner_curated(blob)


def _is_owner_receipt(x) -> bool:
    a = x.get('audit') if isinstance(x, dict) else None
    return isinstance(a, dict) and bool(a.get('declared_by'))


def norm(lbl) -> str:
    """Compare a receipt label to a blob pick on the text alone, lowercased
    and whitespace-collapsed. No number stripping: the NUMBER is part of the
    identity here -- 'Warriors +1.5' and 'Warriors +3.5' were two different
    published quotes on 10-30 and must not collapse into one."""
    return ' '.join(str(lbl or '').split()).lower()


def result_word(res) -> str:
    r = str(res or '').upper()
    if r in WON:
        return 'Win'
    if r in LOST:
        return 'Loss'
    if r in PUSHED:
        return 'Push'
    return 'Pending'


def anchor_fields(x) -> dict:
    """Carry the receipt's IDENTITY onto the item, not just its text.

    == 2026-10-31 . THIS SCRIPT MINTED 3 DUPLICATE RECEIPTS ==============
    The first version of this function did not exist: an added item carried
    only pick/line/odds/tier/result. public_receipt.sweat_card_rows anchors
    a card item with

        anchor = source_key or game_id or id      (':' prefix stripped)
        if not anchor: anchor = f'{game}|{label}'
        source_id = f'{market}:{anchor}'

    and the duplicate guard is a PARTIAL UNIQUE INDEX on
    (sport, surface, game_date, source_id). With no game_id my items
    anchored on the fallback, so a pick already in the table as

        3981656  rl:401909279               capture_mode=live

    came back from backfill_public_receipts a second time as

        3982789  rl:|Detroit Pistons -8.5   capture_mode=reconstructed

    Different key, same bet. The index could not see the twin, so the insert
    was legal. Three 10-30 NBA WINs duplicated that way, and because both
    copies read WIN, the card record and the receipts AGREED on a number
    that was 3 wins too high -- a blob-vs-receipts check cannot catch it
    (feedback_dedupe_key_shape_must_match).

    So the dedupe key has to match in SHAPE, which means copying the anchor
    the card itself uses. For a prop that anchor is the structured identity
    "{player}|{prop_type}|{line}", which is also what lets
    grade_public_receipts find the row at all (the 2026-10-04 lesson quoted
    inside sweat_card_rows).
    """
    out = {}
    if x.get('game_id'):
        out['game_id'] = x['game_id']
    if x.get('matchup'):
        out['game'] = x['matchup']
    if x.get('conviction') is not None:
        out['conviction'] = x['conviction']
    # native items key off `label`; sweat_card_rows reads label-then-pick
    if x.get('pick_label'):
        out['label'] = x['pick_label']
    if str(x.get('market') or '').lower() in ('prop', 'props') \
            and x.get('player_name') and x.get('prop_type'):
        out['source_key'] = '%s|%s|%s' % (x['player_name'], x['prop_type'],
                                          x.get('pick_line'))
    return out


def summarise(items) -> dict:
    w = l = p = pend = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        r = str(it.get('result') or '').upper()
        if r in WON:
            w += 1
        elif r in LOST:
            l += 1
        elif r in PUSHED:
            p += 1
        else:
            pend += 1
    return {'wins': w, 'losses': l, 'pushes': p, 'pending': pend,
            'resolved': w + l + p}


def run_date(date: str, apply: bool) -> int:
    key = f'sweat_card_{date}'
    cr = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H_R, timeout=60,
                      params={'select': 'cache_key,data',
                              'cache_key': f'eq.{key}'})
    if cr.status_code != 200:
        print(f'  ! {key} HTTP {cr.status_code} {cr.text[:120]} '
              f'-- CANNOT VERIFY')
        return 1
    rows = cr.json()
    if not rows:
        print(f'  {date}: no {key} row')
        return 0
    blob = rows[0].get('data')
    if isinstance(blob, str):
        blob = json.loads(blob)
    if not isinstance(blob, dict):
        print(f'  {date}: {key} data is not an object')
        return 1

    rr = requests.get(f'{SB}/rest/v1/public_receipts', headers=H_R, timeout=60,
                      params={'select': 'id,sport,market,tier,pick_label,'
                                        'pick_line,pick_odds,result,'
                                        'published_at,game_id,matchup,'
                                        'conviction,player_name,prop_type,'
                                        # `audit` carries declared_by, which
                                        # is how an owner receipt is told
                                        # from an engine one.
                                        'audit',
                              'game_date': f'eq.{date}',
                              'surface': 'eq.sweat_card',
                              'order': 'published_at.asc'})
    if rr.status_code != 200:
        print(f'  ! receipts HTTP {rr.status_code} {rr.text[:120]} '
              f'-- CANNOT VERIFY')
        return 1
    receipts = [x for x in rr.json()
                if str(x.get('result') or '').upper() not in VOIDS]
    voided = len(rr.json()) - len(receipts)

    changed = False
    for name in BLOBS:
        items = blob.get(name)
        if not isinstance(items, list):
            continue
        have = {norm(it.get('pick') or it.get('label'))
                for it in items if isinstance(it, dict)}
        # ══ 2026-11-04 · THE CURRENT POTD, SO A RETIRED ONE IS NOT ADDED ══
        # A sweat_card receipt with market='potd' is only the POTD if it is
        # still the POTD. Receipts are per-publish and never retracted, so
        # every POTD the day ever had leaves one behind.
        #
        # Live case today: the overnight cross-sport POTD (NHL Buffalo) was
        # captured at 06:38 and again at 07:48, then Jerry replaced it at
        # 12:58 with NBA Houston. This loop then added BOTH Buffalo receipts
        # back as type='POTD', so the card carried three POTD rows - the
        # real one and two retired copies of a different sport.
        #
        # Worse, both retired copies are frozen at the pre-fix vintage:
        # pick_label 'Buffalo Sabres RL (NHL LEAN 56/100)' with no line and
        # pick_odds -110, when that play is Buffalo -1.5 at +180. Receipt
        # columns are frozen on purpose, so this would re-inject daily.
        # The card's potd block carries its name in `leanDisplay`; `label`
        # and `pick` are absent (the same key that read null on all 201
        # cards ever built, per the 11-03 POTD tracking work). Check
        # leanDisplay FIRST or this guard silently never fires.
        _pb = blob.get('potd') if isinstance(blob.get('potd'), dict) else {}
        _cur_potd = norm(_pb.get('leanDisplay') or _pb.get('label')
                         or _pb.get('pick') or '')
        added = []
        _skipped_potd = []
        # ══ 2026-12-13 · AN OWNER-CURATED CARD IS NOT A CARD WITH GAPS ═══
        # ANDY: "what i see on Sweat Card is not what was discussed today
        # CLE ML KC ML HOU ML Isaiah Joe PRA Under 24.5 and Mcneese -2.5
        # were added for some reason when that shouldnt be the case".
        #
        # He is describing THIS loop. On 12-13 the chain was:
        #   04:32-07:41  the crons publish the ENGINE's receipts
        #   14:45        he declares 9 plays; log_owner_card appends them
        #   16:25        apply_owner_card_to_blob correctly sets top_8 to
        #                HIS 9 and stamps _owner_curated{'n': 9}
        #   21:07        THIS SCRIPT reads every sweat_card receipt for the
        #                date -- all 14 -- decides 5 are "missing from the
        #                card", and appends them back
        # leaving a card whose own marker says n=9 above a list of 14, with
        # McNeese on it twice at two different numbers (-2.5 and -3.5).
        #
        # This file had NO notion of owner curation: no reference to
        # _owner_curated, is_owner_curated or declared_by anywhere in it. It
        # treats "receipt exists but is not on the card" as a defect to
        # repair, which is right for an engine card and exactly backwards
        # for a hand-curated one -- there, a receipt the owner did not
        # declare is the thing that should NOT appear.
        #
        # Grades are still mirrored below: a hand-declared pick must still
        # settle. What is refused is changing MEMBERSHIP.
        # [[feedback_one_pick_lives_in_four_stores]]
        if _is_owner_curated(blob):
            _m = blob.get('_owner_curated') or {}
            _nd = len([x for x in receipts if _is_owner_receipt(x)])
            print(f'  {key}: owner-curated by {_m.get("by") or "?"} '
                  f'({_m.get("n")} declared, {_nd} owner receipt(s) found) '
                  f'-- NOT adding any receipt to the card; grades only')
            receipts_for_adding = []
        else:
            receipts_for_adding = receipts
        for x in receipts_for_adding:
            # A VOIDED receipt must never be put onto a card. The void IS
            # the retraction -- a published line is immutable, so void is
            # the only remedy a receipt has -- and re-adding one puts a
            # withdrawn pick back in front of users
            # ([[feedback_a_published_receipts_line_is_immutable]]).
            if str(x.get('result') or '').strip().lower() == 'void':
                continue
            if norm(x.get('pick_label')) in have:
                # ══ 2026-11-04 · `have` WAS NEVER UPDATED AS WE ADDED ════
                # Computed once from the blob, so two receipts carrying the
                # SAME pick both passed this check and both were appended.
                # That is the duplicate 'Buffalo Sabres RL' pair on today's
                # card - same play, same price, twice, from receipt ids
                # 4530795 and 4544121.
                continue
            if (str(x.get('market') or '').lower() == 'potd'
                    and _cur_potd and norm(x.get('pick_label')) != _cur_potd):
                _skipped_potd.append(x.get('pick_label'))
                continue
            item = {
                'sport': x.get('sport'),
                'type': ('POTD' if str(x.get('market') or '').lower() == 'potd'
                         else str(x.get('market') or '').lower()),
                'pick': x.get('pick_label'),
                'line': x.get('pick_line'),
                'odds': x.get('pick_odds'),
                'tier': x.get('tier'),
                'result': result_word(x.get('result')),
                '_from_receipt': x.get('id'),
                '_added_by': 'reconcile_card_recap_to_receipts',
            }
            item.update(anchor_fields(x))
            added.append(item)
            have.add(norm(x.get('pick_label')))
        orphans = [norm(it.get('pick') or it.get('label'))
                   for it in items if isinstance(it, dict)
                   and norm(it.get('pick') or it.get('label'))
                   not in {norm(x.get('pick_label')) for x in receipts}]
        # == ALSO MIRROR THE GRADE OF PICKS ALREADY IN THE BLOB ========
        # Adding the missing picks is only half of it. A pick that IS in the
        # blob can still carry a stale result, and refresh_card_grades
        # reported "written" on Texas -6.5 while the blob kept reading
        # 'Pending' -- it trusted the status code. The receipts are the
        # authority on a grade, so where the blob disagrees with its own
        # receipt the receipt wins. Only fills or corrects against a
        # receipt that HAS a decided result; a null receipt result never
        # overwrites a decided blob result.
        by_label = {norm(x.get('pick_label')): x for x in receipts}
        regraded = []
        for it in items:
            if not isinstance(it, dict):
                continue
            rx = by_label.get(norm(it.get('pick') or it.get('label')))
            if not rx or not rx.get('result'):
                continue
            want = result_word(rx.get('result'))
            if str(it.get('result') or '') == want:
                continue
            regraded.append((it.get('pick') or it.get('label'),
                             it.get('result'), want))
            it['result'] = want
            it['_grade_from_receipt'] = rx.get('id')
        if regraded:
            changed = True
            for lbl, was, now in regraded:
                print(f'      ~ {lbl!r} result {was!r} -> {now!r} '
                      f'(from its receipt)')
        if added:
            blob[name] = items + added
            changed = True
        print(f'  {date} {name}: {len(items)} -> {len(items) + len(added)} '
              f'({len(added)} added from receipts)')
        if _skipped_potd:
            print(f'      skipped {len(_skipped_potd)} RETIRED potd receipt(s) '
                  f'- superseded by the current POTD: '
                  + ', '.join(str(_p)[:40] for _p in _skipped_potd[:3]))
        for a in added:
            print(f'      + {a["pick"]!r} line={a["line"]} odds={a["odds"]} '
                  f'{a["result"]} (receipt {a["_from_receipt"]})')
        if orphans:
            print(f'      ! {len(orphans)} blob pick(s) with NO receipt, '
                  f'left alone: {orphans}')

    # ══ 2026-10-31 · BOTH SUMMARIES, OR THE SCREEN CONTRADICTS ITSELF ══
    # This used to recompute top_8_summary only. The blob carries TWO
    # lists and TWO summaries, and the app reads both: RecapStrip takes
    # the yesterday headline from top_8_summary, index.tsx:13904 takes the
    # CARD RESULT line under the visible list from unified_summary. Adding
    # picks to both lists and re-summarising one left 10-30 showing a 5-0
    # headline above a five-pick list whose own record read 3-0.
    from card_summaries import recompute as _recompute
    _sum_changes = _recompute(blob)
    if _sum_changes:
        changed = True
    for _k, _old, _new in _sum_changes:
        print(f'  {date} {_k}: {json.dumps(_old)} -> {json.dumps(_new)}')
    if not _sum_changes:
        print(f'  {date} summaries already match their lists')
    print(f'  {date} ({voided} voided receipt(s) excluded)')
    new_sum = blob.get('top_8_summary')

    if not changed:
        print(f'  {date}: already consistent, nothing to write')
        return 0
    if not apply:
        return 0
    blob['_recap_reconciled_at'] = dt.datetime.now(
        dt.timezone.utc).isoformat()
    pr = requests.patch(f'{SB}/rest/v1/jerry_cache', headers=H_W, timeout=60,
                        params={'cache_key': f'eq.{key}'},
                        json={'data': blob})
    back = pr.json() if pr.status_code in (200, 201) else []
    ok = False
    if back:
        b = back[0].get('data')
        if isinstance(b, str):
            b = json.loads(b)
        # verify BOTH summaries landed, not just the headline one
        ok = all((b or {}).get(_k) == blob.get(_k)
                 for _lk, _k in _PAIRS)
    if not ok:                       # readback, never the status code
        g = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H_R, timeout=60,
                         params={'cache_key': f'eq.{key}', 'select': 'data'})
        gj = g.json() if g.status_code == 200 else []
        if gj:
            b = gj[0].get('data')
            if isinstance(b, str):
                b = json.loads(b)
            # verify BOTH summaries landed, not just the headline one
        ok = all((b or {}).get(_k) == blob.get(_k)
                 for _lk, _k in _PAIRS)
    print(f'  {date} HTTP {pr.status_code} '
          f'{"CONFIRMED" if ok else "NOT CONFIRMED -- nothing changed"}')
    return 0 if ok else 1


def run_date_sharp(date: str, apply: bool) -> int:
    """Mirror sharp_card receipt grades onto The Sharp's `items`.

    == 2026-12-13 · THE SHARP'S PAYLOAD WAS NEVER GRADED (B351) ===========
    ANDY: "fix the sharp grading".

    Found while repairing B348. After the receipts settled and the Sweat
    Card correctly read 7-2, `sharp_card_2026-12-13` still showed all nine
    items `pending`. Nothing grades it:

      * this file read `surface=eq.sweat_card` and only ever wrote
        `sweat_card_<date>`;
      * `refresh_card_grades.py` -- the tool whose whole job is mirroring
        receipt grades onto a card -- contains ZERO references to
        sharp_card (`grep -c` = 0).

    So the RECORD was always right (receipts are the ledger and they graded
    7-2) while the surface a user reads showed nothing resolved, on every
    Sharp card ever built ([[feedback_backside_dictates_app_renders]]).

    GRADES ONLY, NEVER MEMBERSHIP -- for an owner-curated AND an
    engine-built Sharp alike. The Sweat Card pass adds missing receipts back
    because `sweat_card_rows` splits picks across top_8/football_picks and
    they genuinely go missing. The Sharp has no such split: its `items` list
    IS the published card, written once by its generator or by
    apply_owner_card_to_blob. Adding to it would re-introduce exactly the
    defect B348 fixed, from the other file. A receipt with no matching item
    is REPORTED, never injected.

    A VOID receipt decides nothing and is skipped, same as the Sweat Card
    pass.
    """
    key = f'sharp_card_{date}'
    r = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H_R, timeout=60,
                     params={'select': 'cache_key,data',
                             'cache_key': f'eq.{key}'})
    rows = r.json() if r.status_code == 200 else []
    if not rows:
        print(f'  {key}: no row -- nothing to grade')
        return 0
    blob = rows[0].get('data')
    if isinstance(blob, str):
        blob = json.loads(blob)
    if not isinstance(blob, dict):
        print(f'  {key}: payload is not an object -- left alone')
        return 0
    items = blob.get('items')
    if not isinstance(items, list) or not items:
        print(f'  {key}: no items -- nothing to grade')
        return 0

    rr = requests.get(f'{SB}/rest/v1/public_receipts', headers=H_R, timeout=60,
                      params={'select': 'id,pick_label,result,market,audit',
                              'game_date': f'eq.{date}',
                              'surface': 'eq.sharp_card',
                              'order': 'published_at.asc'})
    receipts = rr.json() if rr.status_code == 200 else []
    if rr.status_code != 200:
        print(f'  {key}: receipt read HTTP {rr.status_code} -- skipping')
        return 1
    voided = sum(1 for x in receipts
                 if str(x.get('result') or '').strip().lower() == 'void')
    by_label = {}
    for x in receipts:
        if str(x.get('result') or '').strip().lower() == 'void':
            continue
        w = result_word(x.get('result'))
        if w and w.lower() not in _PENDING:
            by_label.setdefault(norm(x.get('pick_label')), (w, x.get('id')))

    changed = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        cur = str(it.get('result') or '').strip()
        if cur and cur.lower() not in _PENDING:
            continue                      # already decided; never overwrite
        hit = by_label.get(norm(it.get('pick') or it.get('label')))
        if not hit:
            continue
        w, rid = hit
        print(f"      ~ {str(it.get('pick') or it.get('label'))!r} "
              f"result {it.get('result')!r} -> {w!r} (receipt {rid})")
        it['result'] = w
        it['_grade_from_receipt'] = rid
        changed += 1

    orphan_items = [str(it.get('pick') or it.get('label')) for it in items
                    if isinstance(it, dict)
                    and norm(it.get('pick') or it.get('label')) not in
                    {norm(x.get('pick_label')) for x in receipts}]
    orphan_rcpt = [str(x.get('pick_label')) for x in receipts
                   if str(x.get('result') or '').strip().lower() != 'void'
                   and norm(x.get('pick_label')) not in
                   {norm(it.get('pick') or it.get('label'))
                    for it in items if isinstance(it, dict)}]
    if orphan_items:
        print(f'      ! {len(orphan_items)} item(s) with NO receipt: '
              f'{orphan_items}')
    if orphan_rcpt:
        # REPORTED, never injected -- see the docstring.
        print(f'      ! {len(orphan_rcpt)} receipt(s) with NO item, NOT '
              f'added to the card: {orphan_rcpt}')
    _m = blob.get('_owner_curated') or {}
    print(f'  {key}: {len(items)} item(s), {changed} graded from receipts'
          + (f', owner-curated by {_m.get("by")} (n={_m.get("n")})' if _m
             else '')
          + (f', {voided} voided receipt(s) excluded' if voided else ''))
    if not changed:
        return 0
    if not apply:
        return 0
    blob['_grades_reconciled_at'] = dt.datetime.now(
        dt.timezone.utc).isoformat()
    pr = requests.patch(f'{SB}/rest/v1/jerry_cache', headers=H_W, timeout=60,
                        params={'cache_key': f'eq.{key}'},
                        json={'data': blob})
    # READ-BACK, never the status code: a 200 does not prove a jsonb column
    # moved ([[feedback_one_pick_lives_in_four_stores]]).
    g = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H_R, timeout=60,
                     params={'cache_key': f'eq.{key}', 'select': 'data'})
    gj = g.json() if g.status_code == 200 else []
    ok = False
    if gj:
        b = gj[0].get('data')
        if isinstance(b, str):
            b = json.loads(b)
        got = {norm(i.get('pick') or i.get('label')): str(i.get('result'))
               for i in (b or {}).get('items') or [] if isinstance(i, dict)}
        want = {norm(i.get('pick') or i.get('label')): str(i.get('result'))
                for i in items if isinstance(i, dict)}
        ok = got == want
    print(f'  {key} HTTP {pr.status_code} '
          f'{"CONFIRMED" if ok else "NOT CONFIRMED -- nothing changed"}')
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--days', type=int, default=1)
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()
    anchor = dt.date.fromisoformat(a.date or _et_today())
    print(f'=== reconcile card recap to receipts '
          f'[{"APPLY" if a.apply else "DRY RUN"}] ===')
    bad = 0
    for i in range(a.days):
        _d = (anchor - dt.timedelta(days=i)).isoformat()
        bad += run_date(_d, a.apply)
        # B351: The Sharp's payload had no grader at all. Run it in the same
        # pass so one invocation settles both surfaces -- a second tool that
        # has to be remembered separately is how this went ungraded for
        # every Sharp card ever built.
        bad += run_date_sharp(_d, a.apply)
    if not a.apply:
        print('\nRe-run with --apply to write.')
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
