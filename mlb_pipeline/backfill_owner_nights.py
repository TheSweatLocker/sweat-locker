#!/usr/bin/env python3
"""backfill_owner_nights.py -- put the 12-06 and 12-07 owner cards into
public_receipts, where they were never written.

WHY THIS IS NOT log_owner_card.py
---------------------------------
log_owner_card.py carries one hard refusal: a game that has already started
cannot get a receipt, because "a receipt now would be a backdated pick".
That guard is right and this script does not touch it. These two nights are
final, so their rows can never be a pre-tip claim and are never written as
one:

    capture_mode            'reconstructed'   (not 'live')
    audit.verified_pre_tip  False             (never True)
    audit.reconstructed     True
    audit.graded_from       'ncaab_game_results finals'

Every record reader can therefore tell a reconstructed row from a published
claim by one field. What IS still verified, and refused on failure:

  * the fixture resolves to exactly ONE ncaab_game_context row on that date
    (never guessed -- same rule as log_owner_card.verify)
  * the quoted line matches the stored close within LINE_TOL, or matches a
    per-book line captured that day. A line nobody offered is not a bet.
  * the quoted price sits inside the -300..+150 band
  * a final score exists, so the row is written already graded

Usage:  python backfill_owner_nights.py [--apply]
"""
from __future__ import annotations
import argparse, json, os, sys, datetime as dt

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
except Exception:
    pass
import requests

SB  = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H   = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
HW  = dict(H, **{'Content-Type': 'application/json', 'Prefer': 'return=representation'})

PRICE_MIN, PRICE_MAX = -300.0, 150.0
LINE_TOL = 1.0
SURFACE  = 'sharp_card'   # one surface only: no cross-listing, no invented top-N

# (tier, team, opp, line, price) -- opp from the resolved fixtures, lines and
# prices exactly as the analyst list quoted them.
CARDS = {
 '2026-12-06': [
  ('T1','Fairfield','Merrimack',7.5,-110), ('T1','Maryland','Ohio St.',7.5,-105),
  ('T1','Butler','North Carolina',6.5,-110), ('T1','Louisiana Tech','Jacksonville St.',2.5,-110),
  ('T2','Tulsa','Missouri St.',-10.5,-120), ('T2','Air Force','Navy',-7.5,-115),
  ('T2','Siena','Quinnipiac',-3.5,-120), ('T2','Charleston','Davidson',1.5,-111),
  ('T2','Wake Forest','Massachusetts',-10.5,-110), ('T2','Kansas','Missouri',-5.5,-115),
  ('T2','Tulane','Louisiana',-4.5,-110), ('T2','Vanderbilt','California',-9.5,-110),
  ('T3','Central Connecticut','Brown',4.5,-105), ('T3','Marist','Iona',5.5,-118),
  ('T3','Georgia Tech','Murray St.',8.5,-105), ('T3','Little Rock','Arkansas St.',10.5,-110),
  ('T3','North Dakota St.','Washington St.',10.5,-105), ('T3','Princeton','Northeastern',-1.5,105),
  ('T3','North Texas','Mississippi Valley St.',-23.5,-110), ('T3','Auburn','Eastern Kentucky',-29.5,-118),
 ],
 '2026-12-07': [
  ('T1','Indiana','Iowa',1.5,-105), ('T1','William & Mary','Mississippi',21.5,-110),
  ('T1','Coppin St.','Mercyhurst',2.5,-110), ('T2','Fairleigh Dickinson','Fordham',18.5,-115),
  ('T2','Incarnate Word','McNeese',17.5,-105), ('T2','Penn','Lafayette',-4.5,-118),
  ('T2','Seton Hall','NJIT',-23.5,-110), ('T3','Southeastern Louisiana','Houston Christian',1.5,-118),
 ],
}


def f(v):
    try:
        return None if v is None or v == '' else float(v)
    except (TypeError, ValueError):
        return None


def get(table, **params):
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=params, timeout=180)
    if r.status_code != 200:
        print(f'  !! {table} HTTP {r.status_code} {r.text[:200]}')
        return None
    return r.json()


def side_of(c, team):
    if str(c.get('home_team')) == team: return 'HOME'
    if str(c.get('away_team')) == team: return 'AWAY'
    return None


def expected_line(c, side):
    """close_spread is the HOME handicap. Flip for the away side."""
    cs = f(c.get('close_spread'))
    if cs is None:
        cs = f(c.get('open_spread'))
    if cs is None:
        return None
    return cs if side == 'HOME' else -cs


def lh_key(date, c):
    """line_history keys NCAAB games as ncaab_<YYYYMMDD>_<Away>_<Home>, with
    spaces as underscores. ncaab_game_context keys them by md5. They are two
    key spaces -- a `game_id in {md5...}` test against line_history matches
    NOTHING, which is how this script first "proved" that Georgia Tech +8.5
    and Auburn -29.5 were never offered. Both were: the join was wrong, not
    the data. See feedback_two_tables_two_key_spaces."""
    d = str(date).replace('-', '')
    away = str(c.get('away_team') or '').replace(' ', '_')
    home = str(c.get('home_team') or '').replace(' ', '_')
    return f'ncaab_{d}_{away}_{home}'


def book_lines(date, ctx):
    """Per-book spread lines for these fixtures, by COMPOSED line_history key.

    Paged on captured_at: a single unbounded page returned only 12-05/12-06
    and so reported 0 rows for every 12-07 fixture. A zero-row read on a
    trimmed table is not absence."""
    want = {lh_key(date, c): c['game_id'] for c in ctx}
    out, keys = {}, sorted(want)
    for i in range(0, len(keys), 40):
        chunk = keys[i:i + 40]
        quoted = ','.join('"' + k.replace('"', '') + '"' for k in chunk)
        rows = get('line_history', select='game_id,market,side,line,price,book',
                   market='eq.spread', game_id=f'in.({quoted})',
                   limit='5000') or []
        for r in rows:
            gid = want.get(str(r.get('game_id')))
            if gid is None:
                continue
            out.setdefault(gid, []).append(
                (str(r.get('side') or '').lower(), f(r.get('line'))))
    return out


def grade(line, side, hs, aw):
    v = ((hs - aw) if side == 'HOME' else (aw - hs)) + float(line)
    return 'Push' if abs(v) < 1e-9 else ('Win' if v > 0 else 'Loss')


def run(apply: bool) -> int:
    print(f"=== owner-night backfill · {'APPLY' if apply else 'DRY RUN'} ===")
    total_ok = total_ref = wrote = 0
    for date, plays in CARDS.items():
        ctx = get('ncaab_game_context',
                  select='game_id,game_date,home_team,away_team,close_spread,'
                         'open_spread,sweat_score,game_time_et',
                  game_date=f'eq.{date}', limit='500') or []
        fin = get('ncaab_game_results',
                  select='home_team,away_team,home_score,away_score',
                  game_date=f'eq.{date}', limit='500') or []
        books = book_lines(date, ctx)
        print(f'\n-- {date}: {len(plays)} plays · {len(ctx)} context rows · '
              f'{len(fin)} finals · per-book lines on {len(books)} game(s)')
        ok_rows, refused = [], []
        for tier, team, opp, line, price in plays:
            bad = []
            hits = [c for c in ctx
                    if {str(c.get('home_team')), str(c.get('away_team'))} == {team, opp}]
            if len(hits) != 1:
                refused.append((team, [f'fixture matched {len(hits)} context rows '
                                       f'({team} vs {opp}) -- never guessed at']))
                continue
            c = hits[0]
            side = side_of(c, team)
            if side is None:
                refused.append((team, ['not a participant in the matched row'])); continue

            if not (PRICE_MIN <= price <= PRICE_MAX):
                bad.append(f'price {price:+.0f} outside {PRICE_MIN:+.0f}..{PRICE_MAX:+.0f}')

            exp = expected_line(c, side)
            offered = [ln for sd, ln in books.get(c['game_id'], [])
                       if sd == side.lower() and ln is not None]
            near_close = exp is not None and abs(line - exp) <= LINE_TOL
            near_book = any(abs(line - o) <= 1e-9 for o in offered)
            if not (near_close or near_book):
                bad.append(f'line {line:+.1f} matches neither the stored close '
                           f'({"none" if exp is None else format(exp, "+.1f")}) nor any '
                           f'per-book line ({sorted(set(offered)) or "none captured"})')

            fh = [g for g in fin
                  if {str(g.get('home_team')), str(g.get('away_team'))} == {team, opp}
                  and g.get('home_score') is not None]
            if len(fh) != 1:
                bad.append(f'{len(fh)} final score rows -- cannot grade')

            if bad:
                refused.append((team, bad)); continue
            g = fh[0]
            res = grade(line, side, float(g['home_score']), float(g['away_score']))
            ok_rows.append((tier, team, line, price, side, c, res, exp, offered))

        for tier, team, line, price, side, c, res, exp, offered in ok_rows:
            src = 'close' if (exp is not None and abs(line - exp) <= LINE_TOL) else 'book'
            print(f'   OK  {tier} {team+" "+format(line,"+g"):30} {price:>5} '
                  f'{res:5} line via {src}')
        for team, reasons in refused:
            print(f'   REFUSED  {team}: {reasons[0]}')
        print(f'   -> {len(ok_rows)} writable, {len(refused)} refused')
        total_ok += len(ok_rows); total_ref += len(refused)

        if apply:
            pending = []
            for tier, team, line, price, side, c, res, exp, offered in ok_rows:
                row = {
                    'sport': 'NCAAB', 'surface': SURFACE, 'market': 'spread',
                    'game_date': date, 'pick_side': side, 'pick_line': float(line),
                    'pick_odds': int(round(price)),
                    'matchup': f"{c.get('away_team')} @ {c.get('home_team')}",
                    'pick_label': f"{team} {float(line):+g}",
                    'tier': 'COVERAGE', 'conviction': c.get('sweat_score'),
                    'result': res,
                    'source_table': 'ncaab_game_context',
                    'source_id': f"ownerbf:spread:{c['game_id']}:{SURFACE}",
                    'game_id': c['game_id'],
                    'capture_mode': 'reconstructed',
                    'audit': {
                        'captured_by': 'backfill_owner_nights',
                        'declared_by': 'Andy',
                        'owner_tier': tier,
                        'reconstructed': True,
                        'verified_pre_tip': False,
                        'graded_from': 'ncaab_game_results finals',
                        'line_verified_against': ('stored close'
                            if (exp is not None and abs(line - exp) <= LINE_TOL)
                            else 'per-book line captured that day'),
                        'note': 'declared on the analyst tiered list for this '
                                'date; never written to receipts at the time',
                    },
                }
                pending.append((row, res))

            # ══ 2026-12-27 · SCREEN BEFORE WRITING ══════════════════════
            # This was the SIXTH unscreened inserter into public_receipts
            # and it duplicated a wager the same way log_owner_card.py did:
            # on 2026-12-07 the engine's `Indiana +1.5 -105` (id 5547935)
            # was already live and this file minted it again (id 5549820)
            # under source_id 'ownerbf:spread:193bbfbe...'. The prefix is
            # what hid it -- uniqueness keys on source_id, so a reconstruct
            # of a bet that WAS recorded looks like a new source.
            #
            # This file's whole purpose is nights that were "never written
            # to receipts at the time", so a night that WAS written is
            # exactly the case it must skip. Screening is not a limitation
            # here, it is the premise.
            if pending:
                from public_receipt import screen_for_write
                fresh, _st = screen_for_write([r for r, _ in pending],
                                              label='owner_backfill')
                if fresh is None:
                    print('  !! could not read existing receipts — REFUSING '
                          'to write (an empty read would duplicate every '
                          'night). Re-run when the DB answers.')
                    return 1
                keep = {id(r) for r in fresh}
                for r, _res in pending:
                    if id(r) not in keep:
                        print(f'    skip  {r["pick_label"]:28} '
                              f'already in the record')
                pending = [(r, x) for r, x in pending if id(r) in keep]

            for row, res in pending:
                r = requests.post(f'{SB}/rest/v1/public_receipts', headers=HW,
                                  timeout=180, data=json.dumps(row))
                if r.status_code in (200, 201):
                    wrote += 1
                    print(f'    wrote {row["pick_label"]:28} {res:5} '
                          f'id {r.json()[0]["id"]}')
                else:
                    print(f'    !! {row["pick_label"]}: HTTP {r.status_code} {r.text[:140]}')

    print(f'\n  writable {total_ok} · refused {total_ref}'
          + (f' · WROTE {wrote}' if apply else ' · dry run, nothing written'))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()
    return run(a.apply)


if __name__ == '__main__':
    sys.exit(main())
