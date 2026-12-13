#!/usr/bin/env python3
"""Re-resolve past Sweat Card rows so their stored grades stop lying.

WHY (2026-10-04)
----------------
Andy, pointing at two numbers on the same screen: the Home strip read
"YESTERDAY 3-2" while the recap below it read 5-2.

Both were ours, and the 3-2 was the stale one. `jerry_cache.sweat_card_{date}`
stores `top_8` with a per-pick `result` and a `top_8_summary` rollup, both
FROZEN AT BUILD TIME. Yesterday's row still said:

    top_8_summary  {"wins":3, "losses":2, "pending":2, "resolved":5}
    Shohei Ohtani Under 1.5 Hits -> Pending
    Ha-Seong Kim  Under 0.5 Hits -> Pending

Both of those props won. Today's card recomputes a `yesterday_recap` and got
5-2 right, but nothing ever went back and fixed the 10-03 ROW. So the historical
record on the home screen is permanently whatever happened to have resolved by
the time the card was built.

That is not one bad day. app/components/RecapStrip.tsx builds BOTH the
yesterday figure AND the "CARD L30D" rollup by summing `top_8_summary` across
the last 30 `sweat_card_%` rows — so every pick that resolved after its own
card was built is missing from the 30-day number too.

WHAT THIS DOES
--------------
For each card row in the window, re-resolves every top_8 pick against the
graded prop tables and rewrites `result` + `top_8_summary`. Nothing else in the
blob is touched.

Resolution order, all read-only against graded sources:
  1. exact (player, prop_type) from the sport's prop table
  2. THE COMPLEMENT — a published `hits_under` settles off the stored
     `hits_over` row, inverted. At one line the two directions are exact
     opposites, and this is precisely why Ohtani and Kim sat Pending: the card
     published the under while only the over row existed.
  3. public_receipts, which is append-only and survives a pruned prop row.

A pick that cannot be resolved stays exactly as it was. This never invents a
grade and never overwrites a result that is already decided — it only fills
Pending.

    python refresh_card_grades.py --days 35
    python refresh_card_grades.py --days 35 --apply
"""
from __future__ import annotations
import argparse, json, os, re, sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
_HERE = Path(__file__).parent
_env = _HERE / '.env'
if _env.exists():
    for _l in _env.read_text(encoding='utf-8').split('\n'):
        if '=' in _l and not _l.startswith('#'):
            k, v = _l.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_W = {**H, 'Content-Type': 'application/json', 'Prefer': 'return=representation'}

PROP_TABLES = ('mlb_pipeline_props', 'nfl_pipeline_props',
               'nhl_pipeline_props', 'nba_pipeline_props')
_PENDING = ('', 'pending', 'none', 'null')
_FLIP = {'win': 'Loss', 'loss': 'Win', 'push': 'Push'}


def _page(table: str, params: dict) -> list:
    out, off = [], 0
    while True:
        q = dict(params); q.update({'limit': 1000, 'offset': off})
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=q, timeout=90)
        if r.status_code != 200:
            return out
        chunk = r.json()
        out += chunk
        if len(chunk) < 1000:
            return out
        off += 1000


def build_lookup(game_date: str) -> dict:
    """{(player_lower, prop_type_lower): 'Win'|'Loss'|'Push'} for one date."""
    look: dict = {}
    for tbl in PROP_TABLES:
        for p in _page(tbl, {'select': 'player_name,prop_type,result',
                             'game_date': f'eq.{game_date}'}):
            res = p.get('result')
            if not res:
                continue
            nm = str(p.get('player_name') or '').strip().lower()
            ty = str(p.get('prop_type') or '').strip().lower()
            if not nm or not ty:
                continue
            look.setdefault((nm, ty), str(res).title())
            # The complement — see the module docstring.
            if '_' in ty:
                stem, direction = ty.rsplit('_', 1)
                opp = {'over': 'under', 'under': 'over'}.get(direction)
                inv = _FLIP.get(str(res).strip().lower())
                if opp and inv:
                    look.setdefault((nm, f'{stem}_{opp}'), inv)
    # Receipts last: append-only, survives a pruned prop row.
    for rc in _page('public_receipts', {'select': 'player_name,prop_type,result',
                                        'game_date': f'eq.{game_date}',
                                        'result': 'not.is.null',
                                        'prop_type': 'not.is.null'}):
        nm = str(rc.get('player_name') or '').strip().lower()
        ty = str(rc.get('prop_type') or '').strip().lower()
        res = str(rc.get('result') or '').strip()
        if nm and ty and res:
            look.setdefault((nm, ty), res.title())
    return look


# Market words carried in a label but not part of the pick's identity. The
# SAME play is written "BUF ATS -7" on the card and "BUF RL -7" on its
# receipt, so the market word has to come out before the two can be compared.
_MARKET_WORDS = re.compile(
    r'\b(ml|rl|ats|spread|puck\s*line|run\s*line|moneyline)\b', re.I)


def _norm_label(s) -> str:
    s = re.sub(r'\s*\([^)]*\)\s*$', '', str(s or ''))   # drop "(Jerry 70/100)"
    s = _MARKET_WORDS.sub(' ', s)
    s = re.sub(r'[^a-z0-9+\-. ]', '', s.lower())
    return re.sub(r'\s+', ' ', s).strip()


def _norm_game(s) -> str:
    s = re.sub(r'[^a-z0-9 @]', '', str(s or '').lower())
    return re.sub(r'\s+', ' ', s).strip()


_AMBIGUOUS = object()


def build_side_lookup(game_date: str) -> dict:
    """Graded SIDE results for one date, read from public_receipts.

    Card side picks (ML / RL / ATS / total / POTD) settle in
    resolve_game_results._resolve_sweat_card_top8, which is bounded at
    yesterday — so today's card sat 'Pending' hours after BUF ATS -7 and
    PHI +3 had both lost and their receipts had graded. public_receipts is
    the immutable, already-verified record, so settling sides from it needs
    no second box-score read and covers every sport at once.

    Keyed two ways: (sport, game, label) first, then (sport, label) for cards
    whose `game` string differs from the receipt's matchup. A key that two
    receipts disagree on is marked ambiguous and refused rather than guessed.
    """
    look: dict = {}

    def _put(key, res):
        if key in look and look[key] != res:
            look[key] = _AMBIGUOUS
        else:
            look.setdefault(key, res)

    for rc in _page('public_receipts', {
            'select': 'sport,matchup,pick_label,result,prop_type',
            'game_date': f'eq.{game_date}',
            'result': 'not.is.null',
            'prop_type': 'is.null'}):
        res = str(rc.get('result') or '').strip()
        if res.upper() not in ('WIN', 'LOSS', 'PUSH'):
            continue           # NO_ACTION / VOID decide nothing
        sport = str(rc.get('sport') or '').upper()
        lbl = _norm_label(rc.get('pick_label'))
        if not lbl:
            continue
        _put((sport, _norm_game(rc.get('matchup')), lbl), res.title())
        _put((sport, lbl), res.title())
    return look


def resolve_pick(pick: dict, look: dict, side_look: dict | None = None) -> str | None:
    """New result for a pending pick, or None to leave it alone."""
    cur = str(pick.get('result') or '').strip()
    if cur.lower() not in _PENDING:
        return None                      # already decided; never overwrite
    label = str(pick.get('label') or '')
    ptype = str(pick.get('type') or '')
    if not ptype.startswith('prop_'):
        if side_look is None:
            return None                  # sides settle elsewhere
        sport = str(pick.get('sport') or '').upper()
        lbl = _norm_label(label)
        if not lbl:
            return None
        for key in ((sport, _norm_game(pick.get('game')), lbl), (sport, lbl)):
            hit = side_look.get(key)
            if hit is _AMBIGUOUS:
                return None              # two receipts disagree — never guess
            if hit:
                return hit
        return None
    stat = ptype[len('prop_'):].lower()
    # "Shohei Ohtani Under 1.5 Hits" -> player is everything before the side
    low = label.lower()
    cut = min((low.find(w) for w in (' under ', ' over ') if low.find(w) > 0),
              default=-1)
    if cut <= 0:
        return None
    player = label[:cut].strip().lower()
    return look.get((player, stat))


#: lists a graded pick can live in. top_8 feeds top_8_summary; football_picks
#: is graded too (see the note at the resolve loop) and is a receipt source.
#
# == 2026-11-03 . THE LIST THE APP RENDERS WAS NOT IN HERE ==============
# ANDY: "yesterday sweat card recap is missing the POTD grade as well".
#
# Measured on sweat_card_2026-11-02 after this script reported "written":
#     top_8[0]             Houston Rockets ML   result 'Win'      <- patched
#     unified_top_picks[0] Houston Rockets ML   result 'Pending'  <- not
#
# index.tsx:2017 builds cardPicks by PREFERRING unified_top_picks and only
# falling back to top_8, so the one list this script never touched is the
# one on screen. The grade was correct in the payload and Pending in the
# app, which is indistinguishable from "the grader did not run".
#
# unified_top_picks is still excluded from the top_8_summary rollup below --
# that figure is defined on top_8 and double-counting it would inflate every
# card record. This adds the list to GRADING, not to COUNTING.
# feedback_fix_every_writer_to_the_table.
_GRADED_LISTS = ('top_8', 'football_picks', 'unified_top_picks')


def _confirm_written(key: str, want_summary: dict, want_results: dict):
    """Re-READ the row and check every change actually landed.

    == 2026-10-31 . R116 . "written" OVER A ROW THAT NEVER CHANGED ======
    This script printed

        Texas -6.5    None -> Loss
        written

    while jerry_cache kept reading 'Pending'. The old check was

        body = pr.json() if pr.content else []
        ok = (pr.status_code in (200, 204) and body
              and (body[0]['data'].get('top_8_summary') or {})
                  .get('wins') == w)

    and it passes while nothing is written, for three separate reasons:

      * IT ASSERTS A FIGURE THAT WAS ALREADY TRUE. A pending -> Loss
        transition does not change `wins`, so the OLD row satisfies the
        test. Every grade that is not a win is unverified by it.
      * IT READS THE PATCH'S OWN ECHO. `Prefer: return=representation`
        returns the row the server ended up with, so if a trigger reverts
        the write it echoes the PRE-write row and the assertion is made
        against the state we were trying to change
        (feedback_204_is_not_a_write).
      * A 204 HAS NO BODY, so `body` is empty, `ok` is falsy, and a
        successful minimal-return write printed "WRITE FAILED".

    So: an independent GET, and assert the thing that was supposed to
    change -- each pick's new result, by label -- not an aggregate that
    may be identical either way.
    """
    r = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H, timeout=60,
                     params={'select': 'data', 'cache_key': f'eq.{key}'})
    if r.status_code != 200:
        return False, f'readback HTTP {r.status_code}'
    rows = r.json()
    if not rows:
        return False, 'readback found no row'
    data = rows[0].get('data')
    if isinstance(data, str):            # the column can come back as text
        try:
            data = json.loads(data)
        except Exception:                                      # noqa: BLE001
            return False, 'readback data is not parseable JSON'
    if not isinstance(data, dict):
        return False, 'readback data is not an object'
    got = {}
    for name in _GRADED_LISTS:
        for it in (data.get(name) or []):
            if isinstance(it, dict):
                got[_norm_label(it.get('label') or it.get('pick'))] = \
                    str(it.get('result') or '')
    missing = [lbl for lbl in want_results if lbl not in got]
    if missing:
        return False, f'{len(missing)} pick(s) not found on readback'
    wrong = [(lbl, got[lbl], wanted)
             for lbl, wanted in want_results.items()
             if got[lbl] != wanted]
    if wrong:
        lbl, g, wanted = wrong[0]
        return False, (f'{len(wrong)} pick(s) still wrong, e.g. {lbl!r} '
                       f'reads {g!r}, wanted {wanted!r}')
    if (data.get('top_8_summary') or {}) != want_summary:
        return False, (f'top_8_summary is '
                       f'{json.dumps(data.get("top_8_summary"))}, wanted '
                       f'{json.dumps(want_summary)}')
    return True, ''


def _et_today_date() -> date:
    """Today in ET, not on the runner's clock.

    2026-10-21: backward windows across this project were built from the
    runner's local date, which is TOMORROW in ET for the four-to-five hours
    a night UTC and ET disagree. Measured on compute_surface_records the
    same day, that silently dropped the oldest day of every d7 and d30 the
    Receipts tab showed. zoneinfo so 2026-11-01's DST change does not
    reintroduce it.
    """
    now_utc = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now_utc.astimezone(ZoneInfo('America/New_York')).date()
    except Exception:
        return (now_utc - timedelta(hours=5)).date()



# ══ 2026-12-13 · THE RECAP IS A THIRD FROZEN COPY ═════════════════════
# Andy: "grade murray state play yesterday recap in sweat card."
#
# Murray St. -3.5 (12-12) graded WIN in public_receipts AND in
# sweat_card_2026-12-12 itself (9-3, resolved 12). But the TODAY card
# carries `yesterday_recap`, a SNAPSHOT of yesterday copied at build
# time, and that copy still read:
#       Murray St. -3.5 -> "Pending"
#       top_8_summary    -> 8-3, pending 1, resolved 11
# So the home screen showed 8-3 for a 9-3 night, and the play he won read
# as ungraded.
#
# This is the same class of bug this script was written for, one level
# deeper: the figures live in THREE places (receipts, the day's own card
# row, and the next day's recap snapshot) and only the first two were
# ever re-resolved. Any play that settles after the next card is built
# lands here, so it recurs daily rather than being a one-off.
#
# The recap describes date-1, so it is resolved against THAT date's
# lookup, not the row's own. Results and the rollup only -- composition,
# order and shape are left exactly as built.
_RECAP_SUBKEYS = ('potd', 'dawg')


def refresh_recap(blob: dict) -> tuple[list, dict | None, str | None]:
    """Fill Pending grades inside blob['yesterday_recap'].

    -> (fixes, new_summary, recap_date). Mutates `blob` in place.
    Returns ([], None, date) when there is nothing pending to settle.
    """
    rec = blob.get('yesterday_recap')
    if not isinstance(rec, dict):
        return [], None, None
    rdate = str(rec.get('date') or '')[:10]
    if not rdate:
        return [], None, None
    rpicks = [x for x in (rec.get('top_8') or []) if isinstance(x, dict)]
    subs = [rec[k] for k in _RECAP_SUBKEYS if isinstance(rec.get(k), dict)]
    cands = rpicks + subs
    if not cands:
        return [], None, rdate
    if not any(str(x.get('result') or '').strip().lower() in _PENDING
               for x in cands):
        return [], None, rdate
    look = build_lookup(rdate)
    side_look = build_side_lookup(rdate)
    # ── the recap entries carry NO `sport`, and `pick` instead of `label` ──
    # resolve_pick keys on (sport, label) / (sport, game, label), so an
    # entry with neither resolves to None no matter how well the receipt
    # is graded -- which is why Murray St. sat Pending with its own key
    # ('NCAAB', 'murray st. -3.5') sitting in side_look. The recap's
    # trimmed shape (game/rank/tier/type/label/result) is what the app
    # reads, so rather than widen it, derive the sport from side_look and
    # resolve against a COPY. AMBIGUOUS LABELS ARE SKIPPED, not guessed:
    # if one label appears under two sports we cannot know which game
    # settled it. potd/dawg name the play `pick`, so that is mapped too.
    by_label: dict = {}
    for key in side_look:
        if isinstance(key, tuple) and len(key) >= 2:
            by_label.setdefault(str(key[-1]), set()).add(str(key[0]))
    fixes = []
    for x in cands:
        if str(x.get('result') or '').strip().lower() not in _PENDING:
            continue
        probe = dict(x)
        if not probe.get('label') and probe.get('pick'):
            probe['label'] = probe['pick']
        if not probe.get('sport'):
            sports = by_label.get(_norm_label(probe.get('label')) or '', set())
            if len(sports) == 1:
                probe['sport'] = next(iter(sports))
        nv = resolve_pick(probe, look, side_look)
        if nv:
            fixes.append((x.get('label') or x.get('pick'),
                          x.get('result'), nv))
            x['result'] = nv
    if not fixes:
        return [], None, rdate
    w = sum(1 for x in rpicks if str(x.get('result')).lower() == 'win')
    l = sum(1 for x in rpicks if str(x.get('result')).lower() == 'loss')
    pu = sum(1 for x in rpicks if str(x.get('result')).lower() == 'push')
    still = sum(1 for x in rpicks
                if str(x.get('result') or '').strip().lower() in _PENDING)
    new = {'wins': w, 'losses': l, 'pushes': pu, 'pending': still,
           'resolved': w + l + pu}
    rec['top_8_summary'] = new
    return fixes, new, rdate


def verify_recap(key: str, want: dict) -> tuple[bool, str]:
    """Independent GET: assert each recap label reads its new result."""
    r = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H, timeout=60,
                     params={'select': 'data', 'cache_key': f'eq.{key}'})
    if r.status_code != 200 or not r.json():
        return False, f'recap readback HTTP {r.status_code}'
    data = r.json()[0].get('data')
    if isinstance(data, str):
        data = json.loads(data)
    rec = (data or {}).get('yesterday_recap') or {}
    got = {}
    for x in (rec.get('top_8') or []):
        if isinstance(x, dict):
            got[_norm_label(x.get('label') or x.get('pick'))] = \
                str(x.get('result') or '')
    for k in _RECAP_SUBKEYS:
        x = rec.get(k)
        if isinstance(x, dict):
            got[_norm_label(x.get('label') or x.get('pick'))] = \
                str(x.get('result') or '')
    bad = [(lbl, got.get(lbl), wnt) for lbl, wnt in want.items()
           if got.get(lbl) != wnt]
    if bad:
        lbl, g, wnt = bad[0]
        return False, (f'{len(bad)} recap pick(s) wrong, e.g. {lbl!r} reads '
                       f'{g!r}, wanted {wnt!r}')
    return True, ''



def _write_blob(key: str, blob: dict, rec_fixes: list, apply: bool) -> bool:
    """PATCH a blob whose ONLY change is inside yesterday_recap.

    Separate from the main write because the main one asserts
    top_8_summary, which a recap-only change does not touch. Verified by
    an independent GET on the recap labels (a 204 has no body and a
    trigger can echo the pre-write row -- see verify_write above).
    """
    if not apply:
        print('    [DRY RUN] recap not written')
        return False
    want = {_norm_label(lbl): now for lbl, _was, now in rec_fixes}
    pr = requests.patch(f'{SB}/rest/v1/jerry_cache', headers=H_W, timeout=60,
                        params={'cache_key': f'eq.{key}'},
                        data=json.dumps({'data': blob}))
    if pr.status_code not in (200, 204):
        print(f'    RECAP WRITE FAILED HTTP {pr.status_code}')
        return False
    ok, why = verify_recap(key, want)
    print('    recap written and verified by read-back' if ok
          else f'    RECAP WRITE UNVERIFIED: {why}')
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=35)
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args()

    today = _et_today_date()
    changed_rows = 0
    changed_picks = 0
    failed_writes = 0
    print(f'=== refresh card grades · last {args.days} days ===\n')
    # 2026-10-04: the range started at 1, so TODAY's card was never
    # refreshed — `--days 1` looked only at yesterday. Today's card showed
    # BUF ATS -7 and PHI +3 as 'Pending' hours after both had lost and the
    # receipts had graded them. Starting at 0 is safe: a play whose receipt
    # is still ungraded has no entry in the lookup and so is left Pending.
    for i in range(0, args.days):
        d = (today - timedelta(days=i)).isoformat()
        key = f'sweat_card_{d}'
        r = requests.get(f'{SB}/rest/v1/jerry_cache', headers=H, timeout=60,
                         params={'select': 'cache_key,data', 'cache_key': f'eq.{key}'})
        if r.status_code != 200 or not r.json():
            continue
        blob = r.json()[0]['data']
        if isinstance(blob, str):
            blob = json.loads(blob)
        picks = blob.get('top_8') or []
        # football_picks items carry NO result key at all, so the football
        # side of the card was never graded in the payload. They settle the
        # same way; only top_8 feeds top_8_summary, so the rollup below
        # still counts `picks` alone.
        fb_picks = [p for p in (blob.get('football_picks') or [])
                    if isinstance(p, dict)]
        # 2026-11-03: unified_top_picks is what index.tsx actually renders
        # (see _GRADED_LISTS). Graded here, deliberately NOT counted in
        # top_8_summary below.
        uni_picks = [p for p in (blob.get('unified_top_picks') or [])
                     if isinstance(p, dict)]
        # 2026-12-13 · the recap is refreshed FIRST and unconditionally.
        # It describes date-1, so the row's own top_8 being all-Pending
        # (normal for today's card, pre-tip) must not skip it -- which
        # every `continue` below would have done.
        rec_fixes, rec_sum, rec_date = refresh_recap(blob)
        if rec_fixes:
            print(f'{d}: yesterday_recap ({rec_date}) -> '
                  f'{rec_sum["wins"]}-{rec_sum["losses"]} '
                  f'({rec_sum["pending"]}P)')
            for lbl, was, now in rec_fixes:
                print(f'    recap  {str(lbl)[:38]:38s} {was} -> {now}')
        if not picks and not fb_picks and not uni_picks:
            if rec_fixes:
                _write_blob(key, blob, rec_fixes, args.apply)
                changed_rows += 1
                changed_picks += len(rec_fixes)
            continue
        pending = [p for p in picks + fb_picks + uni_picks
                   if str(p.get('result') or '').strip().lower() in _PENDING]
        if not pending:
            if rec_fixes:
                _write_blob(key, blob, rec_fixes, args.apply)
                changed_rows += 1
                changed_picks += len(rec_fixes)
            continue
        look = build_lookup(d)
        side_look = build_side_lookup(d)
        fixed = []
        for p in picks + fb_picks + uni_picks:
            nv = resolve_pick(p, look, side_look)
            if nv:
                fixed.append((p.get('label'), p.get('result'), nv))
                p['result'] = nv
        if not fixed:
            print(f'{d}: {len(pending)} pending, none resolvable')
            if rec_fixes:
                _write_blob(key, blob, rec_fixes, args.apply)
                changed_rows += 1
                changed_picks += len(rec_fixes)
            continue
        w = sum(1 for p in picks if str(p.get('result')).lower() == 'win')
        l = sum(1 for p in picks if str(p.get('result')).lower() == 'loss')
        pu = sum(1 for p in picks if str(p.get('result')).lower() == 'push')
        still = sum(1 for p in picks
                    if str(p.get('result') or '').strip().lower() in _PENDING)
        old = blob.get('top_8_summary') or {}
        new = {'wins': w, 'losses': l, 'pushes': pu, 'pending': still,
               'resolved': w + l + pu}
        print(f'{d}: {old.get("wins")}-{old.get("losses")} '
              f'({old.get("pending")}P) -> {w}-{l} ({still}P)')
        for lbl, was, now in fixed:
            print(f'    {str(lbl)[:44]:44s} {was} -> {now}')
        blob['top_8_summary'] = new
        changed_rows += 1
        changed_picks += len(fixed)
        if args.apply:
            pr = requests.patch(f'{SB}/rest/v1/jerry_cache', headers=H_W, timeout=60,
                                params={'cache_key': f'eq.{key}'},
                                data=json.dumps({'data': blob}))
            want = {}
            for lbl, _was, now in fixed:
                want[_norm_label(lbl)] = now
            ok, why = _confirm_written(key, new, want)
            print(f'    {"written" if ok else "NOT CONFIRMED -- " + why}')
            if not ok:
                failed_writes += 1
    print(f'\n{changed_picks} pick(s) across {changed_rows} card(s) '
          f'{"updated" if args.apply else "would update"}')
    if not args.apply and changed_rows:
        print('re-run with --apply')
    # R116: a write this script could not CONFIRM must not exit 0. The
    # nightly chain reads the exit code, and "written" printed over a row
    # that never changed is the whole defect being fixed here.
    if failed_writes:
        print(f'!! {failed_writes} card write(s) NOT CONFIRMED on readback')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
