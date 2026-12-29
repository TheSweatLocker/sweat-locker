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
import re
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


# ══ 2026-12-14 · A USER-FACING FIELD IS NOT A SCRATCHPAD ═══════════════
# `narrative_hint` renders verbatim on the home screen
# (app/index.tsx:14442) but is fed from the operator's own `why` notes,
# so on 12-14 the card told users "Andy called it at -8.5 (-120
# FanDuel) ... Verified in line_history". The 12-13 fix for the same
# field was a PREFIX STRIP, which only removes what someone enumerated
# and publishes the rest silently. This refuses instead, and names the
# token, so the sentence gets rewritten rather than trimmed.
import public_text_guard as _ptg


def _norm_tier(v):
    """Accept both owner_tier spellings. log_owner_card.py wrote TIER1/TIER2

    on 12-08 and switched to T1/T2/T3 from 12-09, while every map in this
    file keys on the long form. The short form therefore missed TIER_CONV
    and the sharp `units` map and silently fell through to their defaults:
    measured on 12-09, all 12 plays went out at conviction 50 and 1.0 units
    no matter which tier Andy declared, so his 3/4u and 1/2u tiers were
    published as full units. Normalising here rather than in the writer
    fixes the already-written 12-09 and 12-10 receipts too.
    """
    t = str(v or '').strip().upper()
    if len(t) == 2 and t[0] == 'T' and t[1].isdigit():
        t = 'TIER' + t[1]
    return t if t in TIER_CONV else 'TIER2'


def get(table, **params):
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=params,
                     timeout=60)
    r.raise_for_status()
    return r.json()


# ══ 2026-12-13 · DO NOT LABEL THE CARD "Owner pick" ═══════════════════
# Andy: "remove the 'owner pick' on sweat card for nfl games."
# The NFL plays were logged with a why that opened "Owner pick. ...", so
# every NFL row on the card led with it. On his own card every play IS his
# pick -- saying so spends the first words of the reason on nothing, and
# the card already carries `type: 'OWNER'`, `_declared_by: 'Andy'` and
# `tier_source: 'owner_declared'` as structured fields for anything that
# needs to know. `audit.why` on a published receipt is IMMUTABLE (a PATCH
# returns 200 and keeps the old value), so the receipt keeps its wording
# for the record and the strip happens here, where the card is built.
_OWNER_PREFIX = re.compile(r"^\s*owner\s+pick\b\s*[.:\u2014-]*\s*", re.I)


def _clean_why(why):
    """The reason without a leading 'Owner pick.' label. None stays None."""
    if not isinstance(why, str):
        return why
    out = _OWNER_PREFIX.sub('', why).strip()
    return out or None


#: pick_label -> the one-line reason users actually see. Loaded from
#: --hints. Keyed by label because that is what both the receipt and the
#: card carry, and it survives a reprice (the label holds the line).
_HINTS: dict[str, str] = {}


#: pick_label -> declared stake, from --units. Needed because `audit` on a
#: published receipt is IMMUTABLE: a play logged before units were
#: persisted can never gain an `audit.units`, so the stake has to be
#: supplied here or the card reports it wrong forever.
_UNITS: dict[str, float] = {}


def _load_units(path):
    """Read and range-check a {pick_label: units} map."""
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(raw, dict):
        raise SystemExit(f'REFUSED: {path} must be a JSON object mapping '
                         f'pick_label -> units')
    out = {}
    for label, v in raw.items():
        if v is None:
            continue
        try:
            u = float(v)
        except (TypeError, ValueError):
            raise SystemExit(f'REFUSED: units {v!r} for {label!r} is not a '
                             f'number')
        if not (0.1 <= u <= 3.0):
            raise SystemExit(f'REFUSED: units {u} for {label!r} is outside '
                             f'0.1-3.0 -- a typo here misreports the week')
        out[str(label).strip()] = u
    print(f'  units: {len(out)} declared stake(s) loaded '
          f'(total {sum(out.values()):g}u)')
    return out


def _units_for(label, receipt_units):
    """The stake to publish: the receipt's own if it has one (it is the
    record), else the --units override, else None so the caller can say so
    rather than invent a size."""
    if receipt_units is not None:
        return receipt_units
    return _UNITS.get(str(label).strip())


def _load_hints(path):
    """Read and VET the hints file. Every line is operator-written, so a
    violation here is fatal -- unlike the receipt's frozen wording, this
    text can simply be rewritten before the write is retried."""
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(raw, dict):
        raise SystemExit(f'REFUSED: {path} must be a JSON object mapping '
                         f'pick_label -> reason')
    out = {}
    for label, txt in raw.items():
        if txt is None or not str(txt).strip():
            continue
        _public(str(txt).strip(), f'hint for {label!r}')
        out[str(label).strip()] = str(txt).strip()
    print(f'  hints: {len(out)} user-facing reason(s) loaded and vetted')
    return out


def _hint_for(label, receipt_why):
    """The reason to publish for `label`: the supplied hint if there is one,
    else the receipt's own wording when that is publishable, else nothing."""
    h = _HINTS.get(str(label).strip())
    if h:
        return h
    return _public_or_drop(receipt_why, f'narrative_hint for {label}')


def _public(text, field):
    """`text` if a user may read it; otherwise stop the whole write.

    Deliberately fatal, and used for text the OPERATOR supplies in this run
    (the POTD write-up, a hints file). A card that publishes with the
    plumbing showing is worse than one that does not publish until the
    sentence is rewritten -- the operator is sitting here watching this run.
    """
    return _ptg.assert_public(text, field)


def _public_or_drop(text, field):
    """`text` if publishable, else None -- never the dirty text.

    Used for the reason carried on the RECEIPT. `audit.why` is immutable on
    a published receipt (a PATCH returns 200 and keeps the old value), so a
    fatal refusal here would deadlock on any receipt already written with
    operator wording -- the card could never publish again. Dropping the
    hint loses a nice-to-have line; publishing it leaks the owner's name and
    a book to every user. Pass --hints to supply replacement copy.
    """
    bad = _ptg.violations(text)
    if not bad:
        return text
    toks = ', '.join(sorted({repr(t) for t, _ in bad}))
    print(f'  !! DROPPED {field}: receipt wording is not publishable '
          f'({toks}). The receipt keeps it for the record; the card shows '
          f'no reason for this pick. Supply --hints to give users one.')
    return None


def build(date: str, potd_label: str | None):
    """(top_8, potd, stats) from the receipts already written for `date`."""
    # ══ 2026-12-29 · A DEDUPED SWEAT_CARD RECEIPT HID A PLAY ENTIRELY ═══
    # This asked for surface='eq.sweat_card' only. log_owner_card writes each
    # declared play to BOTH sweat_card and sharp_card, so one surface was
    # enough -- until the engine happened to publish the same (game, market,
    # side) first. On 12-29 generate_sweat_card ran at 13:56 and published
    # 'Florida St. +2.5' on sweat_card; the owner card at 14:30 then declared
    # the SAME side, log_owner_card correctly refused to duplicate it
    # ("already in the record"), and the only owner-declared receipt for that
    # play was the sharp_card one. This query could not see it, so the POTD
    # step refused Andy's own POTD as "NOT AMONG THE OWNER PLAYS" -- while
    # the other two plays, which the engine had not touched, went through.
    #
    # The deduping is right and so is the refusal; the bug is reading one
    # surface and calling it the set of declared plays. Read both owner
    # surfaces and dedupe on the PLAY, preferring the sweat_card row so the
    # ordinary two-receipt case behaves exactly as before.
    rec = get('public_receipts',
              select='id,sport,surface,market,pick_label,pick_side,pick_line,'
                     'pick_odds,matchup,audit,game_id',
              game_date=f'eq.{date}', surface='in.(sweat_card,sharp_card)',
              order='id.asc', limit='400')
    own_all = [x for x in rec
               if isinstance(x.get('audit'), dict)
               and x['audit'].get('declared_by') == 'Andy']
    _by_play: dict[tuple, dict] = {}
    for x in own_all:
        k = (x.get('sport'), x.get('game_id'), x.get('market'),
             x.get('pick_side'), x.get('pick_line'))
        cur = _by_play.get(k)
        if cur is None or (cur.get('surface') != 'sweat_card'
                           and x.get('surface') == 'sweat_card'):
            _by_play[k] = x
    own = sorted(_by_play.values(), key=lambda x: x['id'])
    _recovered = [x['pick_label'] for x in own
                  if x.get('surface') != 'sweat_card']
    if _recovered:
        print(f'  note: {len(_recovered)} play(s) carried only a sharp_card '
              f'receipt (the engine published the same side first, so the '
              f'sweat_card copy was deduped): {", ".join(_recovered)}')
    if not own:
        return None, None, {'reason': 'no owner receipts for that date'}
    # context rows, per sport, for matchup/venue/commence_time
    # ══ 2026-12-13 · ONE MISSING COLUMN DROPPED A WHOLE SPORT ═════════
    # This asked every <sport>_game_context for 'game_time_et,venue'.
    # nfl_game_context HAS NEITHER (confirmed 12-13), so the read 400'd,
    # the except swallowed it as a one-line warning, and ALL FOUR of
    # Andy's NFL plays went onto the card with NO context: no matchup, no
    # start time, no venue. The card still published and still verified
    # by read-back, so nothing downstream complained -- Andy caught it on
    # screen as game reads that did not match.
    #
    # Ask for the narrow set that exists everywhere, then add the extras
    # per sport only where they exist, and take NFL kickoff from
    # nfl_game_results.gametime (the table that actually has it).
    # [[feedback_a_present_but_empty_column_fails_silently]]
    BASE_SEL = 'game_id,home_team,away_team'
    #
    # 2026-12-23: the NCAAF entry here ALSO named game_time_et, which
    # ncaaf_game_context does not have either -- so this read 400'd, the
    # except swallowed it as a one-line warning, and the fallback dropped
    # the start time for every NCAAF play. Exactly the failure the note
    # above describes, in the same dict, surviving the fix by ten days.
    # ncaaf_game_context carries kickoff_utc; it is aliased onto
    # game_time_et below, because that is the name the card builder reads.
    EXTRA = {'NCAAB': ',game_time_et,venue', 'NCAAF': ',kickoff_utc',
             'NBA': ',commence_time_utc', 'NHL': ',commence_time'}
    ctx = {}
    for sp in {str(x['sport']) for x in own}:
        sp_u = sp.upper()
        tbl = f'{sp.lower()}_game_context'
        rows = []
        for sel in (BASE_SEL + EXTRA.get(sp_u, ''), BASE_SEL):
            try:
                rows = get(tbl, select=sel, game_date=f'eq.{date}',
                           limit='400')
                break
            except Exception as e:                          # noqa: BLE001
                print(f'  ! {tbl} select "{sel}" failed: {str(e)[:60]}')
        if not rows:
            print(f'  ! {tbl}: NO context rows -- {sp_u} plays will carry '
                  f'no matchup/start time')
            continue
        if sp_u == 'NCAAF':
            n = 0
            for g in rows:
                if g.get('kickoff_utc') and not g.get('game_time_et'):
                    g['game_time_et'] = g['kickoff_utc']
                    n += 1
            print(f'  NCAAF kickoffs aliased from kickoff_utc: '
                  f'{n}/{len(rows)}')
        if sp_u == 'NFL':
            try:
                kick = {(str(r.get('away_team')), str(r.get('home_team'))):
                        r.get('gametime')
                        for r in get('nfl_game_results',
                                     select='gametime,home_team,away_team',
                                     game_date=f'eq.{date}', limit='400')}
                n = 0
                for g in rows:
                    k = kick.get((str(g.get('away_team')),
                                  str(g.get('home_team'))))
                    if k:
                        g['game_time_et'] = k
                        n += 1
                print(f'  NFL kickoffs joined from nfl_game_results: '
                      f'{n}/{len(rows)}')
            except Exception as e:                          # noqa: BLE001
                print(f'  ! NFL kickoff join failed: {str(e)[:60]}')
        for g in rows:
            ctx[str(g['game_id'])] = g
        print(f'  {tbl}: {len(rows)} context row(s)')
    order = {'TIER1': 0, 'TIER2': 1, 'TIER3': 2}
    own.sort(key=lambda x: (order.get(_norm_tier((x['audit'] or {}).get('owner_tier')), 9),
                            x['id']))
    top, potd = [], None
    for i, x in enumerate(own, start=1):
        a = x.get('audit') or {}
        tier = _norm_tier(a.get('owner_tier'))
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
            'narrative_hint': _hint_for(x.get('pick_label'),
                                        _clean_why(a.get('why'))),
            # The declared stake, straight off the receipt. See the
            # units note below -- deriving it from the tier is what
            # published three half-unit tests as quarter-unit plays.
            'units': _units_for(x.get('pick_label'),
                                 a.get('units')),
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
    ap.add_argument('--units', default=None,
                    help='JSON {pick_label: units} -- the declared stake, '
                         'for plays whose receipt predates units being '
                         'persisted (audit is immutable, so it cannot be '
                         'added to the receipt after the fact)')
    ap.add_argument('--hints', default=None,
                    help='JSON {pick_label: one-line user-facing reason} -- '
                         'replaces the receipt\'s internal wording on the '
                         'card, which is immutable and often not publishable')
    ap.add_argument('--narrative', default=None,
                    help='path to the POTD write-up (markdown)')
    ap.add_argument('--sharp', action='store_true',
                    help='also write sharp_card_<date> (The Sharp)')
    # The Sharp is a 3-5 play slate, not the Sweat Card's 8 -- different
    # denominator, different discipline (CLAUDE.md; generate_sharp_card.py
    # enforces SHARP_CARD_TARGET_MIN=3 / SHARP_CARD_ITEM_CAP=5). This script
    # handed The Sharp every play in `top`, so an 8-play owner card published
    # an 8-play Sharp. Default stays unlimited so no existing caller changes.
    ap.add_argument('--sharp-max', type=int, default=None,
                    help='cap The Sharp at N highest-tier plays (3-5 is spec)')
    a = ap.parse_args()
    key = f'sweat_card_{a.date}'
    # Hints must be loaded and vetted BEFORE build(), which is where each
    # pick's published reason is chosen.
    if a.hints:
        global _HINTS
        _HINTS = _load_hints(a.hints)
    if a.units:
        global _UNITS
        _UNITS = _load_units(a.units)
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
    # ══ 2026-12-13 · THE LEGACY FALLBACK KEPT A WRONG LINE ════════════
    # `football_picks` is the pre-2026-09-21 appendix. index.tsx now
    # renders `unified_top_picks` and only concatenates
    # top_8 + football_picks when unified is EMPTY (see the "ONE CARD,
    # ONE LIST" block) -- so it is a fallback, not the live list.
    # But it was still engine-written and never reconciled: on 12-13 it
    # held "McNeese -2.5" while Andy's declared pick and his receipt both
    # say -3.5, plus two NCAAB plays sitting under a key named
    # `football_picks`. A fallback that renders a line he is not on is a
    # wrong number waiting for the day unified comes back empty.
    # Owner football plays only, so the key means what it says.
    _FOOTBALL = {'NFL', 'NCAAF'}
    blob['football_picks'] = [p for p in top
                              if str(p.get('sport') or '').upper() in _FOOTBALL]
    if potd:
        blob['potd'] = potd
    if a.narrative:
        txt = Path(a.narrative).read_text(encoding='utf-8').strip()
        _public(txt, f'potd_narrative ({a.narrative})')
        if not txt:
            print('REFUSED: narrative file is empty')
            return 1
        blob['potd_narrative'] = txt
        print(f'  potd_narrative: {len(txt)} chars')
    blob['_owner_curated'] = {
        'n': len(top), 'at': a.date, 'by': 'Andy',
        'note': 'hand-declared; every tuple DB-verified pre-tip by '
                'log_owner_card, then mirrored into the payload the app '
                'renders by apply_owner_card_to_blob.py',
        'applied_at': dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    # == 2026-12-10 . SIGN-OFF IS WHAT RELEASES ==========================
    # Andy: "nothing surfaces until i buy off on those in the morning."
    # `_owner_curated` says a cron may not REPLACE this; `_release` says a
    # user may SEE it. This script is the only sign-off path, so it is the
    # only writer of a live stamp -- the card generators stamp 'draft'
    # through owner_curation_lock.preserve and can never release.
    from owner_curation_lock import mark_live, is_released

    # ══ 2026-12-14 · ONE LOCK TIME, COMPUTED ONCE ══════════════════════
    # Both the `_release` stamp and the user-facing home_banners row must
    # name the SAME instant, or the receipt says one thing and the screen
    # says another. Computed here, before the first write, so the stamp
    # can carry it; the banner at the end of this function reuses it
    # rather than recomputing and risking a different answer from a
    # second query.
    #
    # None is a legitimate result -- see card_lock_banner.lock_time. It
    # means no game on the card could be timed, so nothing promises a
    # lock, and mark_live simply omits the key.
    #
    # ══ 2026-12-17 · PASS THE SPORT, AND ACCEPT NO PARTIAL ANSWER ══════
    # This read `lock_time(commence_times(get, ids))`, which takes the min
    # of whatever line_history happened to resolve. On 12-17 the Murray
    # St. md5 id had no row there, so it was dropped and the card locked
    # 6:40 PM ET while that very pick -- the POTD -- tipped at 6:00.
    # lock_time_for_card falls back to each sport's own tip column and
    # returns None if ANY pick is still untimed, so the sport has to come
    # with the id. Untimed ids are PRINTED: a missing banner must be
    # explainable at a glance, not just absent.
    _locks, _untimed = None, []
    try:
        import card_lock_banner as _CLB
        _lids = [(x.get('game_id'), x.get('sport')) for x in (top or [])
                 if x.get('game_id')]
        if _lids:
            _locks, _timed, _untimed = _CLB.lock_time_for_card(get, _lids)
            if _untimed:
                print(f'  lock-time: {len(_timed)}/{len(_lids)} picks timed; '
                      f'NO lock promised because these could not be timed '
                      f'in line_history or their own context table: '
                      f'{_untimed}')
    except Exception as _e:                           # noqa: BLE001
        print(f'  lock-time lookup raised {type(_e).__name__}: {_e} '
              f'-- publishing without a lock time')

    blob = mark_live(blob, 'Andy', len(top), locks_at=_locks)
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
    # The release is the whole point of the write now, so it is read back
    # like every other field: a PostgREST 200 does not prove a jsonb column
    # moved, and an unreleased card is invisible to users.
    ok_rel = is_released(b2, a.date)
    print(f'\n  read-back: top_8={len(b2.get("top_8") or [])} ({ok_n}) · '
          f'_owner_curated={ok_oc} · potd={ok_potd} · released={ok_rel}')
    if not (ok_n and ok_oc and ok_potd and ok_rel):
        print('  !! WRITE DID NOT STICK')
        return 1
    print('  written and verified by read-back')

    # ══ THE POTD THE APP SHOWS LIVES IN best_bet_<date> ════════════════
    # NOT in sweat_card_<date>.potd. Setting that field and verifying it by
    # read-back proved nothing: on 12-09 the app still showed
    # "Dallas Stars ML (Jerry 62)" because best_bet_2026-12-09 carried
    # anchor 'jerry_synthesis_v1' from the engine. jerry_anchor_potd writes
    # jerry_cache cache_key=best_bet_<gd> plus daily_best_bet_history, and
    # the 12-08 owner POTD lived there with anchor 'manual_owner_pick'.
    # Two stores for one pick, and only one of them is on screen.
    if potd:
        bkey = f'best_bet_{a.date}'
        brows = get('jerry_cache', select='data,narrative',
                    cache_key=f'eq.{bkey}')
        bb = {}
        if brows:
            bb = brows[0]['data']
            if isinstance(bb, str):
                bb = json.loads(bb)
        g = potd['game']
        bb.update({
            'game': g,
            'sport': potd['sport'],
            'score': {'total': potd['score']['total'], 'source': 'manual'},
            'anchor': 'manual_owner_pick',
            '_source': 'manual',
            '_manual': {'at': dt.datetime.now(dt.timezone.utc).isoformat(),
                        'by': 'andy',
                        'why': (potd.get('_manual') or {}).get('why')},
            'matchup': g.get('matchup'),
            'confidence': 'lean',
            'generatedAt': a.date,
            'leanDisplay': potd['pick'],
            'pipelineGenerated': False,
            'result': bb.get('result') or 'Pending',
        })
        # == 2026-12-13 . A DECLARED PICK IS NOT A NO-PLAY ===============
        # `bb` starts as the EXISTING blob and .update() only touches the
        # keys listed above, so the engine's no-play markers survived
        # underneath a hand-set pick. app/index.tsx tests `noPlay` BEFORE
        # `game` and returns early (the branch at ~7422 and the render at
        # ~14139), so on 12-11 and 12-12 the app rendered "REST DAY - no
        # Play of the Day tonight" while best_bet carried Wichita St. -5.5
        # and Boston University -4.5 -- both declared, both graded, one a
        # WIN. The record was right in all five stores; only the screen
        # was wrong, which is the hardest version to notice.
        for _stale in ('noPlay', 'noGames', 'noPrime', 'reason'):
            if _stale in bb:
                print(f'  cleared engine no-play marker: '
                      f'{_stale}={bb[_stale]!r}')
                bb.pop(_stale, None)
        if a.narrative:
            bb['narrative'] = Path(a.narrative).read_text(
                encoding='utf-8').strip()
        else:
            # The engine's REST DAY copy contradicts a declared pick just
            # as loudly as the flag does, and it is what the card renders.
            # Drop it rather than publish a pick under "no play tonight";
            # the app has its own fallback text.
            _n = str(bb.get('narrative') or '')
            if ('REST DAY' in _n or 'no Play of the Day' in _n
                    or 'discipline gate' in _n):
                print('  cleared the engine REST DAY narrative under a '
                      'declared pick (pass --narrative to set your own)')
                bb.pop('narrative', None)
        # ══ 2026-12-14 · best_bet WAS THE ONE STORE WITH NO LIVE STAMP ════
        # The Sweat Card gets mark_live at line ~318 and the Sharp at ~558,
        # and best_bet -- the POTD the app actually SHOWS -- got neither. It
        # did not matter while nothing read `_release`, and it became the
        # blocker the moment we went to gate this surface: a gate keyed on
        # `_release.state = 'live'` would have held ANDY'S OWN POTD, because
        # no writer anywhere stamped it. `anchor = 'manual_owner_pick'`
        # records who WROTE it, which is not the same claim as approved for
        # release, and reusing it as the gate key would have left the three
        # surfaces gated on three different things.
        bb = mark_live(bb, 'Andy', 1)
        # ══ 2026-12-19 · best_bet WAS ALSO THE ONE STORE WITH NO MARKER ══
        # `_owner_curated` is what protects the Sweat Card and The Sharp
        # (owner_curation_lock.MARKER); best_bet carried `anchor` and
        # `_manual` instead. Those two are written by THIS block, from the
        # same decision, so they are one fact wearing two names -- and that
        # is how the POTD hole opened twice (10-25, 11-02), each time with
        # protection resting on one key matching one literal.
        # potd_publish_lock.is_manual_potd now reads this key as a third,
        # independent test, so the pick survives any one of the three being
        # dropped or renamed by a future writer. Copied from the Sweat Card
        # payload so all four stores carry the SAME provenance record, with
        # n=1 because best_bet holds exactly one play.
        bb['_owner_curated'] = dict(blob['_owner_curated'], n=1)
        body = {'data': bb,
                'narrative': f'Play of the Day: {g.get("matchup")} | '
                             f'{potd["pick"]}'}
        if brows:
            rb = requests.patch(
                f'{SB}/rest/v1/jerry_cache?cache_key=eq.{bkey}', headers=HW,
                data=json.dumps(body), timeout=120)
        else:
            body.update({'cache_key': bkey, 'game_id': bkey,
                         'sport': potd['sport']})
            rb = requests.post(f'{SB}/rest/v1/jerry_cache', headers=HW,
                               data=json.dumps(body), timeout=120)
        if rb.status_code not in (200, 201, 204):
            print(f'  BEST_BET WRITE FAILED {rb.status_code}: '
                  f'{rb.text[:200]}')
            return 1
        bc = get('jerry_cache', select='data', cache_key=f'eq.{bkey}')
        b3 = bc[0]['data']
        if isinstance(b3, str):
            b3 = json.loads(b3)
        # A 200 does not prove the jsonb moved, and it does not prove the
        # stale flag LEFT either -- so the read-back checks its absence.
        _still = [k for k in ('noPlay', 'noGames', 'noPrime')
                  if b3.get(k)]
        _oc = b3.get('_owner_curated')
        _oc_ok = isinstance(_oc, dict) and bool(_oc)
        okb = (b3.get('leanDisplay') == potd['pick']
               and b3.get('anchor') == 'manual_owner_pick'
               and _oc_ok
               and not _still)
        print(f'  {bkey}: leanDisplay={b3.get("leanDisplay")!r} '
              f'anchor={b3.get("anchor")!r} _owner_curated={_oc_ok} '
              f'no_play_markers={_still or "none"} '
              f'verified={okb}')
        if _still:
            print(f'  !! {_still} survived the write -- the app would render '
                  f'REST DAY over this pick')
        if not okb:
            print('  !! BEST_BET WRITE DID NOT STICK')
            return 1

        # ══ AND THE FIFTH STORE: daily_best_bet_history ════════════════
        # The comment above already noted that jerry_anchor_potd writes
        # best_bet_<date> PLUS daily_best_bet_history, and this script wrote
        # only the first. Measured consequence on 12-09 and 12-10: history
        # kept the ENGINE's NHL pick (Dallas Stars ML -185, Florida Panthers
        # ML -174) while Andy's declared POTD sat in jerry_cache. Three
        # things broke off that one gap:
        #   * generate_sweat_card.fetch_yesterday_recap OVERLAYS this table
        #     onto recap.potd ('the graded surface wins on result'), so the
        #     Sweat Card recap showed sport NHL and odds -185 against the
        #     label 'Kennesaw St. -1.5'.
        #   * grade_potd REFUSED to mirror the grade, correctly, because the
        #     identity did not match -- so the POTD never graded at all.
        #   * 12-07 and 12-08 look fine precisely because the older writer
        #     did update this table (Indiana +1.5 Win, Penn St. +8.5 Loss).
        # Never clobber a terminal result: a graded row for a DIFFERENT pick
        # is real evidence, so it takes --force rather than a silent
        # overwrite.
        hrows = get('daily_best_bet_history', select='id,game,lean,result',
                    bet_date=f'eq.{a.date}')
        h_old = hrows[0] if hrows else None
        h_res = (h_old or {}).get('result')
        same_pick = bool(h_old) and (h_old.get('lean') == potd['pick'])
        TERMINAL = ('Win', 'Loss', 'Push', 'Void')
        if h_old and not same_pick and h_res in TERMINAL:
            print(f'  daily_best_bet_history {a.date}: holds a GRADED row for '
                  f'a different pick ({h_old.get("lean")!r} -> {h_res}); '
                  f'refusing to overwrite a settled record')
            if not a.force:
                print('  !! re-run with --force to replace it')
                return 1
        hbody = {
            'bet_date': a.date,
            'sport': potd['sport'],
            'game': g.get('matchup'),
            'lean': potd['pick'],
            'odds_american': potd.get('odds'),
            'sweat_score': potd['score']['total'],
            'narrative': bb.get('narrative'),
            # Preserve a grade only when it belongs to THIS pick.
            'result': h_res if (same_pick and h_res in TERMINAL) else 'Pending',
        }
        if h_old:
            rh = requests.patch(
                f'{SB}/rest/v1/daily_best_bet_history?bet_date=eq.{a.date}',
                headers=HW, data=json.dumps(hbody), timeout=120)
        else:
            rh = requests.post(f'{SB}/rest/v1/daily_best_bet_history',
                               headers=HW, data=json.dumps(hbody), timeout=120)
        if rh.status_code not in (200, 201, 204):
            print(f'  HISTORY WRITE FAILED {rh.status_code}: {rh.text[:200]}')
            return 1
        h2 = get('daily_best_bet_history', select='sport,game,lean,result,'
                 'odds_american', bet_date=f'eq.{a.date}')
        okh = bool(h2) and h2[0].get('lean') == potd['pick']
        print(f'  daily_best_bet_history {a.date}: lean='
              f'{(h2[0] if h2 else {}).get("lean")!r} '
              f'sport={(h2[0] if h2 else {}).get("sport")!r} '
              f'odds={(h2[0] if h2 else {}).get("odds_american")!r} '
              f'verified={okh}')
        if not okh:
            print('  !! HISTORY WRITE DID NOT STICK')
            return 1

    # ══ THE SHARP IS A SEPARATE CACHE KEY WITH A SEPARATE SHAPE ═════════
    # SHARP_OWNED is ('_owner_curated', 'count', 'items') -- `items`, not
    # `top_8`. On 12-09 sharp_card_2026-12-09 did not exist AT ALL while
    # 12 sharp_card receipts did, so the Steam Room had no payload to
    # render. Writing only the sweat key leaves The Sharp empty.
    if a.sharp:
        skey = f'sharp_card_{a.date}'
        stop = top if a.sharp_max is None else top[:max(0, a.sharp_max)]
        if a.sharp_max is not None and len(top) > len(stop):
            print(f'  Sharp capped at {len(stop)} of {len(top)} '
                  f'(highest tiers first)')
        items = []
        for it in stop:
            items.append({
                'id': int(it['source_key']),
                'why': _public_or_drop(
                    _clean_why(it.get('narrative_hint')),
                    f'sharp why for {it.get("label")}'),
                'game': it.get('game'),
                'line': it.get('line'),
                'odds': float(it['odds']) if it.get('odds') is not None else None,
                'pick': it.get('label'),
                'tier': it.get('tier'),
                'sport': it.get('sport'),
                # ══ 2026-12-14 · THE TIER IS NOT THE STAKE ══════════
                # This read {'TIER1':1.0,'TIER2':0.75,'TIER3':0.5}[tier]
                # with a 1.0 default. Today's card declared tier 'OWNER'
                # on every play, which _norm_tier maps to TIER2, so all
                # six went out at 0.75 -- including the three HALF-unit
                # tests Andy explicitly sized at 0.5. Same shape as the
                # 12-09 bug noted at _norm_tier: a label was doing the
                # job of a declared number. The declared stake now wins,
                # and the tier map is only the fallback for a play that
                # never carried one.
                'units': (it.get('units')
                          if it.get('units') is not None
                          else {'TIER1': 1.0, 'TIER2': 0.75,
                                'TIER3': 0.5}.get(it.get('tier'), 1.0)),
                'manual': True,
                'market': it.get('market'),
                'game_id': it.get('game_id'),
                '_declared_by': 'Andy',
                'source_table': 'public_receipts',
                'cell_measured': False,
            })
        srows = get('jerry_cache', select='data', cache_key=f'eq.{skey}')
        sblob = {}
        if srows:
            sblob = srows[0]['data']
            if isinstance(sblob, str):
                sblob = json.loads(sblob)
        sblob['items'] = items
        sblob['count'] = len(items)
        sblob['_owner_curated'] = dict(blob['_owner_curated'])
        # The Sharp is a separate store with its own cron. Without this it
        # would stay a draft after sign-off and render nothing.
        # ══ 2026-12-17 · THE SHARP LOCKS ON ITS OWN SLATE ══════════
        # This reused the Sweat Card's `_locks`. The two surfaces are
        # curated separately and need not share a game, so a Sharp play
        # that tips before anything on the Sweat Card would have been
        # promised a lock it had already passed -- the same defect as the
        # partial resolution above, one level up. Same refusal applies.
        _slocks = _locks
        try:
            import card_lock_banner as _CLB2   # local: CLB is imported later
            _sids = [(x.get('game_id'), x.get('sport')) for x in items
                     if x.get('game_id')]
            if _sids:
                _slocks, _st, _su = _CLB2.lock_time_for_card(get, _sids)
                if _su:
                    print(f'  Sharp lock-time: {len(_st)}/{len(_sids)} timed'
                          f' -- no lock promised, untimed {_su}')
        except Exception as _e:                       # noqa: BLE001
            print(f'  Sharp lock-time raised {type(_e).__name__}: {_e}')
        sblob = mark_live(sblob, 'Andy', len(items), locks_at=_slocks)
        sblob.setdefault('generated_at',
                         dt.datetime.now(dt.timezone.utc).isoformat())
        if srows:
            rs = requests.patch(
                f'{SB}/rest/v1/jerry_cache?cache_key=eq.{skey}', headers=HW,
                data=json.dumps({'data': sblob}), timeout=120)
        else:
            # jerry_cache has NOT NULL game_id/sport/narrative -- an
            # insert of {cache_key, data} alone returns 23502. Shape taken
            # from the 12-08 row: game_id mirrors cache_key, sport 'ALL'.
            rs = requests.post(
                f'{SB}/rest/v1/jerry_cache', headers=HW,
                data=json.dumps({
                    'cache_key': skey,
                    'game_id': skey,
                    'sport': 'ALL',
                    'narrative': f'Sharp Card · {a.date} · '
                                 f'{len(items)} plays (owner-declared)',
                    'data': sblob}),
                timeout=120)
        if rs.status_code not in (200, 201, 204):
            print(f'  SHARP WRITE FAILED {rs.status_code}: {rs.text[:200]}')
            return 1
        sc = get('jerry_cache', select='data', cache_key=f'eq.{skey}')
        s2 = sc[0]['data']
        if isinstance(s2, str):
            s2 = json.loads(s2)
        okc = len(s2.get('items') or []) == len(items)
        print(f'  {skey}: items={len(s2.get("items") or [])} '
              f'count={s2.get("count")} verified={okc} '
              f'({"created" if not srows else "patched"})')
        if not okc:
            print('  !! SHARP WRITE DID NOT STICK')
            return 1

    # ══ 2026-12-14 · THE PROVISIONAL NOTICE, LAST AND NON-FATAL ════════
    # Andy: "provisional then locked, build the banner". The card is
    # already published at this point; this only tells users it can still
    # move. So it runs AFTER every write has verified, and a failure here
    # prints and returns 0 -- a banner that did not post must never read
    # as a card that did not publish, which is the confusion that would
    # make someone re-run the publish and overwrite a hand-edited card.
    #
    # The lock time is the card's own earliest game minus 30 minutes, not
    # a fixed hour: a 12:00 ET tip has to lock earlier than a 19:30 one.
    # If no game can be timed, NO banner is posted -- an invented lock
    # time would expire the notice while the card was still moving, which
    # is worse than no notice at all.
    try:
        import card_lock_banner as CLB
        if not a.apply:
            print(f'  [dry-run] banner: locks_at='
                  f'{_locks.isoformat() if _locks else None}')
        elif _locks is None:
            print('  banner SKIPPED: '
                  + (f'these picks could not be timed: {_untimed}'
                     if _untimed else 'no pick on the card could be timed')
                  + ' -- a lock derived from only SOME of the card is '
                    'always too late, so none is promised')
        else:
            _row = CLB.banner_row(_locks, len(top), 'The Sweat Card')
            _ok, _d = CLB.upsert_banner(SB, H, _row)
            _word = 'posted' if _ok else 'FAILED (card IS still published)'
            print(f'  banner {_word}: locks {CLB.et_label(_locks)} '
                  f'({_locks.isoformat()})')
            if not _ok:
                print(f'    {_d}')
            else:
                _bk = get('home_banners', select='message,expires_at',
                          kind=f'eq.{CLB.BANNER_KIND}',
                          origin=f'eq.{CLB.BANNER_ORIGIN}')
                print(f'    read-back: {(_bk or [{}])[0].get("message")}')
    except Exception as e:                            # noqa: BLE001
        print(f'  banner step raised {type(e).__name__}: {e} '
              f'-- the card IS published; only the notice is missing')
    return 0


if __name__ == '__main__':
    sys.exit(main())
