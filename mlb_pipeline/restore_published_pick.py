"""Put `primary_play` back to the pick we actually PUBLISHED.

══ WHY THIS EXISTS ═══════════════════════════════════════════════════════
`ncaab_resolve_primary_play` guarded on TIP TIME (`_has_started`) and not on
PUBLICATION. Those are different events, usually most of a day apart. On
2026-12-06 the 01:55Z run published 17 NCAAB receipts; re-running the
resolver at ~17:50Z was legal under that guard, since the games had not
tipped, and it rewrote `primary_play` underneath them. 21 of 31 rows then
disagreed with `jerry_reads`, and the damage was not uniform:

  Siena @ Quinnipiac        receipt 'Siena ML' @ -195 -> ctx 'Quinnipiac ML'
                            OPPOSITE SIDES; one of them has to lose
  Sacred Heart @ St Peter's receipt + SHARP 'Saint Peter's +1.5' @ -125
                            -> ctx no pick at all; a published play erased
  Vanderbilt @ California   receipt 'Under 151.5' @ -114 -> ctx no pick
  Maryland @ Ohio St.       receipt 'Under 155.5' -> ctx 'Under 153.5'
                            same side, DIFFERENT NUMBER
  Vermont @ Florida         receipt 'Florida ML' -> ctx 'Under 140.5'
  Mt St Mary's @ Canisius   receipt 'Canisius +3.5' -> ctx 'Canisius ML'

THE DIRECTION OF THE REPAIR MATTERS. A receipt cannot be restated --
PATCHing `public_receipts.pick_line` returns 200 and silently keeps the old
value, so a published pick can only ever be VOIDED
([[feedback_a_published_receipts_line_is_immutable]]). Voiding on a data
problem of our own making would delete a real published record. So this
tool moves the MUTABLE side back to the IMMUTABLE one: `primary_play` is
restored from the receipt, and no receipt is touched. That makes the row,
the read and the receipt agree again on what we told the user.

It restores IDENTITY only -- market, side, label, line, odds, and the tier
and conviction the receipt carries -- and leaves every other key in the
blob alone, including the lens trail. It never invents a value the receipt
does not have, and it never writes a pick onto a game that has no receipt.

The permanent fix is in the resolver: publication now freezes a pick exactly
as tip-off does (`_published_games`). This tool is for rows already damaged.

Usage:
    python restore_published_pick.py --sport NCAAB                # dry run
    python restore_published_pick.py --sport NCAAB --apply
    python restore_published_pick.py --sport NCAAB --date 2026-12-06
    python restore_published_pick.py --self-test
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

import requests

_HERE = Path(__file__).parent
_env = _HERE / '.env'
if _env.exists():
    for _l in _env.read_text().split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ.get(
    'SUPABASE_KEY', '')
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=representation'}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

CTX_TABLE = {
    'NCAAB': 'ncaab_game_context',
    'NBA': 'nba_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NFL': 'nfl_game_context',
    'NHL': 'nhl_game_context',
}

#: Surfaces whose receipt is a PUBLISHED PLAY. A receipt from one of these
#: is the thing a user acted on, so `primary_play` must agree with it.
PLAY_SURFACES = ('sweat_card', 'sharp_card', 'potd', 'dotd', 'dawg', 'fade',
                 'ledger', 'game_read')

#: The keys that make a pick the bet it is. Everything else in the blob is
#: commentary and is left exactly as found.
IDENTITY = ('type', 'side', 'label', 'line', 'odds', 'tier', 'conviction')


def _norm_side(market: str, side) -> str:
    s = str(side or '').upper().strip()
    return s


def identity_from_receipt(rec: dict) -> dict:
    """The identity fields a receipt pins, with None left out."""
    out = {
        'type': (str(rec.get('market')).lower()
                 if rec.get('market') is not None else None),
        'side': _norm_side(rec.get('market'), rec.get('pick_side')) or None,
        'label': rec.get('pick_label'),
        'line': rec.get('pick_line'),
        'odds': rec.get('pick_odds'),
        'tier': rec.get('tier'),
        'conviction': rec.get('conviction'),
    }
    return {k: v for k, v in out.items() if v is not None}


def differs(pp, rec_id: dict) -> list:
    """Identity keys where the stored pick disagrees with the receipt."""
    pp = pp if isinstance(pp, dict) else {}
    bad = []
    for k, want in rec_id.items():
        got = pp.get(k)
        if k in ('line', 'odds', 'conviction'):
            try:
                if got is not None and float(got) == float(want):
                    continue
            except (TypeError, ValueError):
                pass
            if got is None or str(got) != str(want):
                bad.append(k)
            continue
        if str(got or '').upper() != str(want or '').upper():
            bad.append(k)
    return bad


def _page(table: str, params: dict) -> list:
    out, off = [], 0
    while True:
        p = dict(params, limit='1000', offset=str(off), order='id')
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=p,
                         timeout=60)
        if r.status_code != 200:
            raise RuntimeError(f'{table} HTTP {r.status_code}: {r.text[:200]}')
        d = r.json() or []
        out += d
        if len(d) < 1000:
            return out
        off += 1000
        if off > 20000:
            return out


def _self_test() -> int:
    cases = []
    rec = {'market': 'ml', 'pick_side': 'AWAY', 'pick_label': 'Siena ML',
           'pick_line': None, 'pick_odds': -195, 'tier': None,
           'conviction': 58}
    ident = identity_from_receipt(rec)
    cases.append(('a None line is not restored as a key',
                  'line' not in ident and ident['type'] == 'ml'))
    cases.append(('odds and conviction come through',
                  ident['odds'] == -195 and ident['conviction'] == 58))
    cases.append(('a None tier is left out', 'tier' not in ident))

    # the real 12-06 cases
    cases.append(('an opposite side is detected',
                  'side' in differs({'type': 'ml', 'side': 'HOME',
                                     'label': 'Quinnipiac ML'}, ident)))
    cases.append(('an identical pick reports no difference',
                  differs({'type': 'ml', 'side': 'AWAY',
                           'label': 'Siena ML', 'odds': -195,
                           'conviction': 58}, ident) == []))
    cases.append(('an EMPTY stored pick differs on every receipt key',
                  set(differs({}, ident)) == set(ident)))
    cases.append(('an absent stored pick is not treated as a match',
                  differs(None, ident) != []))

    tot = identity_from_receipt(
        {'market': 'total', 'pick_side': 'UNDER',
         'pick_label': 'Under 155.5', 'pick_line': 155.5,
         'pick_odds': None, 'tier': 'COVERAGE', 'conviction': 0})
    cases.append(('a moved total LINE is detected',
                  differs({'type': 'total', 'side': 'UNDER',
                           'label': 'Under 153.5', 'line': 153.5,
                           'tier': 'COVERAGE', 'conviction': 0},
                          tot) == ['label', 'line']))
    cases.append(('the same total line in str vs float still matches',
                  'line' not in differs(
                      {'type': 'total', 'side': 'UNDER',
                       'label': 'Under 155.5', 'line': '155.5',
                       'tier': 'COVERAGE', 'conviction': 0}, tot)))
    # conviction 0 is a WITHDRAWAL, not a missing value, so it must survive
    # a falsy check ([[feedback_conviction_zero_is_a_withdrawal_not_a_low_score]])
    cases.append(('conviction 0 is restored, not dropped as falsy',
                  tot.get('conviction') == 0))
    cases.append(('a market change is detected',
                  'type' in differs({'type': 'ml', 'side': 'HOME',
                                     'label': 'Florida ML'}, tot)))
    cases.append(('IDENTITY covers exactly what a receipt pins',
                  set(IDENTITY) == {'type', 'side', 'label', 'line', 'odds',
                                    'tier', 'conviction'}))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def run(sport: str, game_date: str, apply: bool) -> int:
    tbl = CTX_TABLE[sport]
    print(f'=== restore_published_pick · {sport} · {game_date} · '
          f'{"APPLY" if apply else "DRY RUN"} ===')
    recs = _page('public_receipts',
                 {'select': 'id,surface,game_id,matchup,market,pick_side,'
                            'pick_label,pick_line,pick_odds,tier,conviction,'
                            'published_at',
                  'game_date': f'eq.{game_date}', 'sport': f'eq.{sport}',
                  'surface': 'in.(%s)' % ','.join(PLAY_SURFACES)})
    ctx = _page(tbl, {'select': 'game_id,away_team,home_team,primary_play',
                      'game_date': f'eq.{game_date}'})
    by_gid = {r['game_id']: r for r in ctx}
    print(f'  {len(recs)} published play receipt(s), {len(ctx)} context row(s)')
    if not recs:
        print('  ° nothing published on this date — nothing to restore')
        return 0

    # One game can carry several receipts. They must agree with each other;
    # if they do not, that is a separate defect and this tool refuses rather
    # than picking one.
    per_game = {}
    for r in recs:
        per_game.setdefault(r.get('game_id'), []).append(r)

    fixed = ok = skipped = conflict = failed = 0
    for gid, group in per_game.items():
        c = by_gid.get(gid)
        name = (group[0].get('matchup')
                or (f"{c['away_team']} @ {c['home_team']}" if c else gid))
        if not c:
            skipped += 1
            print(f'  - {name}: receipt exists but no context row — skipped')
            continue
        idents = [identity_from_receipt(r) for r in group]
        base = idents[0]
        if any(i != base for i in idents[1:]):
            conflict += 1
            print(f'  ! {name}: its own receipts disagree — NOT restoring')
            for r, i in zip(group, idents):
                print(f'      {r["surface"]}: {json.dumps(i)}')
            continue
        pp = c.get('primary_play')
        bad = differs(pp, base)
        if not bad:
            ok += 1
            continue
        new_pp = dict(pp) if isinstance(pp, dict) else {}
        before = {k: new_pp.get(k) for k in bad}
        new_pp.update(base)
        new_pp['_restored_from_receipt'] = {
            'receipt_ids': sorted(r['id'] for r in group),
            'surfaces': sorted({str(r.get('surface')) for r in group}),
            'changed': bad, 'from': before, 'to': {k: base[k] for k in bad},
            'why': ('primary_play was rewritten after these receipts '
                    'published; a receipt cannot be restated, so the row is '
                    'moved back to the published pick'),
        }
        print(f'  {name}')
        for k in bad:
            print(f'      {k}: {before.get(k)!r} -> {base[k]!r}')
        if not apply:
            fixed += 1
            continue
        pr = requests.patch(f'{SB}/rest/v1/{tbl}', headers=H_WRITE, timeout=60,
                            params={'game_id': f'eq.{gid}'},
                            json={'primary_play': new_pp})
        good = False
        if pr.status_code in (200, 201):
            back = pr.json() or []
            got = (back[0].get('primary_play') or {}) if back else {}
            good = bool(back) and not differs(got, base)
        if good:
            fixed += 1
        else:
            failed += 1
            print(f'      ! NOT CONFIRMED (HTTP {pr.status_code}) — a lock '
                  f'trigger may be reverting it')

    print(f'\n  {"restored" if apply else "would restore"} {fixed}, '
          f'{ok} already matched, {skipped} had no context row, '
          f'{conflict} self-conflicting, {failed} failed')
    if not apply and fixed:
        print('  Re-run with --apply to write.')
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default='NCAAB', choices=sorted(CTX_TABLE))
    ap.add_argument('--date', default=None, help='YYYY-MM-DD; default ET today')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    if a.date:
        d = a.date
    else:
        from sweat_dates import et_today
        d = et_today()
    date.fromisoformat(d)
    return run(a.sport, d, a.apply)


if __name__ == '__main__':
    raise SystemExit(main())
