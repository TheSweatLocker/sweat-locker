#!/usr/bin/env python3
"""Put the owner's declared card into the payload the APP renders.

== 2026-12-09 · THE RECEIPTS ARE NOT THE CARD ==============================
log_owner_card writes Andy's declared plays to `public_receipts`, which is
the RECORD. The app renders `jerry_cache.sweat_card_<date>`, which is a
different store, and nothing connected the two. Measured on 2026-12-09:

    public_receipts  NCAAB 12-09   24 rows (12 sweat_card + 12 sharp_card)
    jerry_cache      sweat_card    top_8 = 1 item, potd = Dallas Stars ML

So all 12 hand-declared NCAAB plays were on the books and NONE of them were
on the card, while the POTD on screen was the engine's own NHL pick.

`owner_curation_lock.is_owner_curated` already protects a payload carrying
`_owner_curated`, and generate_sweat_card / generate_sharp_card both honour
it -- but the only code that mentions `_owner_curated` anywhere in the repo
is that module's own self-tests. NOTHING WROTE IT. On 12-08 the key was set
by hand inside a session, which is why it survived one night and left no
writer behind ([[feedback_a_writer_in_no_workflow]]).

This is that writer.

WHAT IT WILL NOT DO
  * It never invents a play. Every field comes from the receipts
    log_owner_card already verified plus ncaab_game_context -- game_id,
    matchup and side are READ, never parsed off a label.
  * It refuses a date whose receipts are missing, rather than writing a
    half card.
  * It refuses to overwrite a payload already owner-curated by someone
    else unless --force, so two runs cannot fight.
  * It verifies by READ-BACK. A 200 from PostgREST does not prove a jsonb
    column changed ([[feedback_a_published_receipts_line_is_immutable]]).
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_env = HERE / '.env'
if _env.exists():
    for _l in _env.read_text(encoding='utf-8', errors='ignore').split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
HW = {**H, 'Content-Type': 'application/json',
      'Prefer': 'return=representation'}
ICON = {'NCAAB': '\U0001f3c0', 'NBA': '\U0001f3c0', 'NFL': '\U0001f3c8',
        'NCAAF': '\U0001f3c8', 'NHL': '\U0001f3d2', 'MLB': '⚾'}
TIER_CONV = {'TIER1': 70, 'TIER2': 55, 'TIER3': 45}


def get(table, **params):
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=params,
                     timeout=60)
    r.raise_for_status()
    return r.json()


def build(date: str, potd_label: str | None):
    """(top_8, potd, stats) from the receipts already written for `date`."""
    rec = get('public_receipts',
              select='id,sport,surface,market,pick_label,pick_side,pick_line,'
                     'pick_odds,matchup,audit,game_id',
              game_date=f'eq.{date}', surface='eq.sweat_card',
              order='id.asc', limit='200')
    own = [x for x in rec
           if isinstance(x.get('audit'), dict)
           and x['audit'].get('declared_by') == 'Andy']
    if not own:
        return None, None, {'reason': 'no owner receipts for that date'}
    # context rows, per sport, for matchup/venue/commence_time
    ctx = {}
    for sp in {str(x['sport']) for x in own}:
        tbl = f'{sp.lower()}_game_context'
        try:
            for g in get(tbl, select='game_id,home_team,away_team,'
                                     'game_time_et,venue',
                         game_date=f'eq.{date}', limit='400'):
                ctx[str(g['game_id'])] = g
        except Exception as e:                              # noqa: BLE001
            print(f'  ! {tbl} read failed: {str(e)[:70]}')
    order = {'TIER1': 0, 'TIER2': 1, 'TIER3': 2}
    own.sort(key=lambda x: (order.get((x['audit'] or {}).get('owner_tier'), 9),
                            x['id']))
    top, potd = [], None
    for i, x in enumerate(own, start=1):
        a = x.get('audit') or {}
        tier = a.get('owner_tier') or 'TIER2'
        g = ctx.get(str(x.get('game_id'))) or {}
        item = {
            'game': x.get('matchup'),
            'icon': ICON.get(str(x['sport']), '\U0001f3af'),
            'line': x.get('pick_line'),
            'odds': x.get('pick_odds'),
            'rank': i,
            'tier': tier,
            'type': 'OWNER',
            'label': x.get('pick_label'),
            'sport': x.get('sport'),
            'manual': True,
            'market': x.get('market'),
            'side': x.get('pick_side'),
            'game_id': x.get('game_id'),
            'conviction': TIER_CONV.get(tier, 50),
            'source_key': str(x['id']),
            '_owner_tier': tier,
            'tier_source': 'owner_declared',
            '_declared_by': 'Andy',
            'source_table': 'public_receipts',
            'narrative_hint': a.get('why'),
        }
        top.append(item)
        if potd_label and str(x.get('pick_label')).strip() == potd_label.strip():
            potd = {
                'game': {'matchup': x.get('matchup'),
                         'away_team': g.get('away_team'),
                         'home_team': g.get('home_team'),
                         'commence_time': g.get('game_time_et')},
                'line': x.get('pick_line'),
                'odds': x.get('pick_odds'),
                'pick': x.get('pick_label'),
                'score': {'total': TIER_CONV.get(tier, 50),
                          'source': 'owner_declared'},
                'sport': x.get('sport'),
                'anchor': 'manual_owner_pick',
                'market': x.get('market'),
                '_manual': {'by': 'andy', 'why': a.get('why')},
                '_source': 'manual',
                'result': 'Pending',
            }
    return top, potd, {'n': len(top), 'potd_found': potd is not None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--potd', default=None,
                    help='exact pick_label of the owner POTD')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--force', action='store_true',
                    help='overwrite a payload already owner-curated')
    a = ap.parse_args()
    key = f'sweat_card_{a.date}'
    top, potd, st = build(a.date, a.potd)
    if top is None:
        print(f'REFUSED: {st["reason"]}')
        return 1
    print(f'=== owner card -> blob · {a.date} · {len(top)} play(s) ===')
    for it in top:
        print(f'  {it["tier"]:6} {str(it["label"])[:30]:30} {it["odds"]:>+5} '
              f'rank {it["rank"]:2} receipt {it["source_key"]}')
    if a.potd:
        print(f'\n  POTD requested: {a.potd!r} -> '
              f'{"FOUND" if potd else "NOT AMONG THE OWNER PLAYS"}')
        if not potd:
            print('  REFUSED: a POTD that is not one of the declared plays '
                  'would be a pick nobody verified.')
            return 1
    rows = get('jerry_cache', select='data', cache_key=f'eq.{key}')
    if not rows:
        print(f'REFUSED: no jerry_cache row for {key}')
        return 1
    blob = rows[0]['data']
    if isinstance(blob, str):
        blob = json.loads(blob)
    cur = blob.get('_owner_curated')
    if isinstance(cur, dict) and cur.get('by') and not a.force:
        if str(cur.get('by')) != 'Andy':
            print(f'REFUSED: already curated by {cur.get("by")!r}; --force')
            return 1
    before = {'potd': (blob.get('potd') or {}).get('pick')
                      or (blob.get('potd') or {}).get('sport'),
              'top_8': len(blob.get('top_8') or [])}
    blob['top_8'] = top
    blob['unified_top_picks'] = top
    if potd:
        blob['potd'] = potd
    blob['_owner_curated'] = {
        'n': len(top), 'at': a.date, 'by': 'Andy',
        'note': 'hand-declared; every tuple DB-verified pre-tip by '
                'log_owner_card, then mirrored into the payload the app '
                'renders by apply_owner_card_to_blob.py',
        'applied_at': dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    print(f'\n  before: potd={before["potd"]!r} top_8={before["top_8"]}')
    print(f'  after : potd={(potd or blob.get("potd") or {}).get("pick")!r} '
          f'top_8={len(top)}')
    if not a.apply:
        print('\n  [DRY RUN] nothing written')
        return 0
    r = requests.patch(f'{SB}/rest/v1/jerry_cache?cache_key=eq.{key}',
                       headers=HW, data=json.dumps({'data': blob}),
                       timeout=120)
    if r.status_code not in (200, 204):
        print(f'  WRITE FAILED {r.status_code}: {r.text[:200]}')
        return 1
    # read-back: a 200 does not prove a jsonb column moved
    chk = get('jerry_cache', select='data', cache_key=f'eq.{key}')
    b2 = chk[0]['data']
    if isinstance(b2, str):
        b2 = json.loads(b2)
    ok_n = len(b2.get('top_8') or []) == len(top)
    ok_oc = isinstance(b2.get('_owner_curated'), dict) and \
        b2['_owner_curated'].get('n') == len(top)
    ok_potd = (not potd) or ((b2.get('potd') or {}).get('pick')
                             == potd['pick'])
    print(f'\n  read-back: top_8={len(b2.get("top_8") or [])} ({ok_n}) · '
          f'_owner_curated={ok_oc} · potd={ok_potd}')
    if not (ok_n and ok_oc and ok_potd):
        print('  !! WRITE DID NOT STICK')
        return 1
    print('  written and verified by read-back')
    return 0


if __name__ == '__main__':
    sys.exit(main())
