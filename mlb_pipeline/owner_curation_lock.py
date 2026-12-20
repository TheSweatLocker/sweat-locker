"""An owner-curated card is not a draft a cron may replace.

== 2026-12-08 · WHY THIS EXISTS ===========================================
Andy: "the overwirthing has to stop ensue that hand selcted picks stay".

Three times now a hand-set pick has been silently replaced by a later
scheduled run:

  * 2026-11-01  a manual POTD overwritten; fixed by `potd_publish_lock`,
                which only ever protected the POTD.
  * 2026-12-07  a hand-curated POTD overwritten at 19:28 ET, because it was
                written with a bespoke anchor instead of the manual one the
                lock recognises.
  * 2026-12-08  the Sweat Card and the Sharp were hand-filled with Andy's
                declared Tier 1-3 plays. NOTHING protected either payload,
                so the next `daily_card` cron would have rebuilt both from
                the engine and dropped all 16.

`potd_publish_lock` answers "may this POTD be replaced". It has no opinion
on the CARD, and the card is where 15 of those 16 plays live. This module is
the card-level equivalent, and it is deliberately ONE function that both
generate_sweat_card and generate_sharp_card call, rather than a copy in
each: two writers with two copies of a rule is the defect this codebase has
paid for repeatedly ([[feedback_fix_every_writer_to_the_table]]).

WHAT MAKES A PAYLOAD OWNER-CURATED
`data._owner_curated` -- a dict written by the hand-curation path, carrying
at least {'by', 'n'}. Its mere presence is the lock. We do NOT infer
curation from item shape or tier names: an inferred lock is one the engine
can trip by accident, and a lock that fires when it should not is as bad as
one that does not fire.

WHAT IS PRESERVED
Only the fields the owner actually set. Everything else the builder computes
-- records, recaps, slate counts, alerts, freshness stamps -- is allowed
through, so a locked card still gets today's numbers refreshed. Preserving
the whole row would freeze the card's own context and make it go stale,
which is a different bug with the same shape.

THE RULE IS NOT "NEVER WRITE"
A rebuild still happens and still persists. It just cannot *replace* the
owner's chosen plays. That keeps one property true: a pick a user has
already seen does not disappear.
"""
from __future__ import annotations

import datetime as _dt

#: Fields an owner curation owns outright on the Sweat Card payload.
#:
#: 2026-12-20: `football_picks` ADDED, after Andy found "Gonzaga +1.5" on the
#: 12-19 card -- the OPPOSITE SIDE of his own declared "Michigan St. -1.5", on
#: the same game, shown to every user.
#:
#: apply_owner_card_to_blob.py already narrows this key to owner football
#: plays only (so an all-NCAAB card gets `[]`), and it did that correctly at
#: 13:26:52. But a card generator re-ran at 16:24:15, nearly three hours
#: later, and `football_picks` was not in this tuple -- so preserve() carried
#: top_8 and unified_top_picks over the rebuild, kept all six hand-declared
#: picks intact, and let the engine rewrite the one key nobody was guarding.
#: index.tsx line 2168 concatenates `football_picks` into the rendered list,
#: so the engine's fade of his own pick went straight onto the home screen.
#:
#: The tell that this is a HOLE and not a near-miss: the 12-20 card rebuilt
#: 4 minutes after its owner card and came out clean, purely because the
#: engine happened to place no football pick that run. Protection you only
#: have when the engine declines is not protection.
#:
#: Identical in shape to the `potd` gap closed here on 12-10, and safe for
#: the same reason: preserve() copies only keys PRESENT in the stored
#: payload, so a card the owner never touched is unaffected.
SWEAT_OWNED = ('top_8', 'unified_top_picks', 'unified_top_picks_cap',
               'potd', 'potd_narrative', 'football_picks',
               '_owner_curated', '_release')

#: Same, for the Sharp payload.
#:
#: 2026-12-10: `potd` and `_release` ADDED. `potd` closes a gap CLAUDE.md has
#: carried as known for days -- "SHARP_OWNED excludes potd, so a Sharp rebuild
#: carries the engine's POTD there". It is safe to add because preserve()
#: copies only keys PRESENT in the stored payload, so a Sharp row with no potd
#: of its own is unaffected; it only bites when the owner actually set one.
SHARP_OWNED = ('items', 'count', 'potd', '_owner_curated', '_release')

MARKER = '_owner_curated'

#: == 2026-12-10 . THE GATE IS DEFAULT-DENY, AND IT GATES PICKS ONLY ======
#:
#: Andy: "Probably need to tweak so nothing surfaces until i buy off on those
#: in the morning. I want ot control waht is getting put out to users."
#:
#: `_owner_curated` answers "may a cron REPLACE this?" -- publish-then-protect.
#: It cannot answer "may a user SEE this yet?", so the engine's card is live
#: from the moment it builds. This key answers the second question.
#:
#: WHAT IS GATED: forward-looking PICKS only -- best_bet_<date>, the Sweat
#: Card's top_8/unified_top_picks, the Sharp's items. WHAT IS NEVER GATED:
#: yesterday's recap, the ledger, the track record, graded receipts, the props
#: board. Those are historical FACT and need no approval; gating them would
#: make the app look broken and would hide the receipts the brand runs on.
RELEASE = '_release'

#: Absence of RELEASE means "written before this gate existed", so it reads as
#: released for a card dated BEFORE this and as NOT released on/after it. An
#: explicit date is used instead of plain fallback-open because a gate that
#: fails open is not a gate (feedback_fallback_select_must_degrade_per_column),
#: and instead of plain fallback-closed because that would retroactively blank
#: every card already built. Prospective, auditable, one line to move.
RELEASE_GATE_ACTIVE_FROM = '2026-12-11'


#: == 2026-12-13 · HAND-CURATION MODE: THE OWNER PUBLISHES THE CARD =======
#:
#: ANDY: "as of rigth now i want ot add the sweat card personanlly with no
#: overwirtes" -> "yes void those engine rows and stop the generators from
#: publishing" -> "I want to hand curate until we cna get it right but jerry
#: reads need to keep happening".
#:
#: WHY A THIRD KEY WAS NEEDED. `_owner_curated` is publish-then-protect and
#: `_release` is approve-before-showing; BOTH require the owner's card to
#: already exist. On 12-13 the crons published the engine's picks at
#: 04:32-07:41 and he declared at 14:45, so for ten hours there was nothing
#: to protect and nothing to withhold -- the engine's receipts were simply
#: on the surface first, and `log_owner_card` only ever APPENDS. Seven
#: engine plays ended up on the Sweat Card and four on the Sharp, McNeese
#: among them at a different number than the one he took.
#:
#: WHAT THIS GATES: card RECEIPT publication by the two card generators, for
#: dates on or after HAND_CURATED_FROM.
#:
#: WHAT IT MUST NEVER GATE -- he was explicit: "jerry reads need to keep
#: happening". Per-game reads come from generate_<sport>_game_reads.py and
#: write jerry_reads; this flag is not read there and must not be. Nor does
#: it touch the props board, the ledger, yesterday's recap, graded receipts,
#: or any other surface's receipts (dawg, fade, prop_jerry). It is scoped to
#: sweat_card and sharp_card receipts and nothing else.
#:
#: A DATE, NOT A BOOLEAN, for the same reason RELEASE_GATE_ACTIVE_FROM is:
#: prospective and auditable, and it cannot retroactively rewrite what was
#: already published. Set to None to hand card publication back to the
#: engine.
HAND_CURATED_FROM = '2026-12-13'

#: The surfaces hand-curation owns. A surface absent here is unaffected.
HAND_CURATED_SURFACES = ('sweat_card', 'sharp_card')


def owner_publishes_cards(card_date=None, surface=None) -> bool:
    """True when the OWNER, not a cron, publishes this card's receipts.

    Callers are the two card generators, immediately before they capture
    receipts. Returning True means: build the card, write the jerry_cache
    payload as a draft exactly as before, but do NOT publish receipts --
    `log_owner_card.py` is the only writer of those while this is on.
    """
    if not HAND_CURATED_FROM:
        return False
    if surface is not None and str(surface) not in HAND_CURATED_SURFACES:
        return False
    if not card_date:
        return True
    return str(card_date)[:10] >= HAND_CURATED_FROM


def is_released(data, card_date=None) -> bool:
    """True when this payload's forward-looking picks may reach a user."""
    if not isinstance(data, dict):
        return False
    r = data.get(RELEASE)
    if isinstance(r, dict) and r.get('state'):
        return str(r.get('state')).strip().lower() == 'live'
    return not (card_date and str(card_date)[:10] >= RELEASE_GATE_ACTIVE_FROM)


def mark_live(payload, by: str, n=None, locks_at=None) -> dict:
    """Stamp a payload APPROVED. Only the hand sign-off path calls this.

    == 2026-12-14 · `locks_at` AND WHY THE STATE STAYS BINARY ===========
    Andy chose provisional-then-locked over hidden-until-final: the card
    goes live early with a visible notice that it can still change, and the
    notice expires when it locks.

    The obvious implementation is a third state, 'provisional'. It was NOT
    taken. Three pieces of SQL now gate on `state = 'live'`
    (20261210a sweat card RPC, 20261214a POTD RPC, 20261214b sharp RLS) and
    two of them are already applied to production -- adding a state means
    editing all three, and any one missed either leaks a draft or hides an
    approved card. A card is either approved or it is not; "still moving"
    is a fact about the clock, not about approval. So the WHEN rides
    alongside the state and every existing gate keeps working untouched.

    `locks_at` is advisory here. What users actually see comes from the
    home_banners row card_lock_banner.py writes, because the app has no
    reader for `_release` at all -- which is exactly how an engine draft
    rendered as an approved card on the morning of 12-14.
    """
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    out[RELEASE] = {'state': 'live', 'by': by, 'n': n,
                    'at': _dt.datetime.now(_dt.timezone.utc).isoformat()}
    if locks_at:
        out[RELEASE]['locks_at'] = (
            locks_at.isoformat() if hasattr(locks_at, 'isoformat')
            else str(locks_at))
    return out


def mark_draft(payload) -> dict:
    """Stamp a payload NOT YET APPROVED. Never downgrades a live stamp."""
    if not isinstance(payload, dict):
        return payload
    r = payload.get(RELEASE)
    if isinstance(r, dict) and str(r.get('state')).strip().lower() == 'live':
        return payload
    out = dict(payload)
    out[RELEASE] = {'state': 'draft',
                    'built_at': _dt.datetime.now(_dt.timezone.utc).isoformat()}
    return out


def is_owner_curated(data) -> bool:
    """True when this payload was hand-filled and must not be replaced."""
    if not isinstance(data, dict):
        return False
    m = data.get(MARKER)
    return isinstance(m, dict) and bool(m)


def preserve(existing, fresh, owned) -> tuple:
    """-> (payload, note). Carry the owner's fields over a fresh rebuild.

    `existing` is what is already stored, `fresh` what the builder just
    composed. Returns `fresh` untouched when the stored row is not
    owner-curated, so the normal path costs nothing.
    """
    # 2026-12-10: an ENGINE rebuild is a draft. Stamped here rather than in
    # each generator because this is the one function both of them call, and
    # two copies of a rule is the defect this module exists to prevent. A
    # payload already stamped live is not downgraded (mark_draft guards it).
    if not is_owner_curated(existing):
        return mark_draft(fresh), None
    if not isinstance(fresh, dict):
        return existing, 'fresh payload was not a dict -- kept the owner card'
    out = dict(fresh)
    kept = []
    for k in owned:
        if k in existing:
            out[k] = existing[k]
            kept.append(k)
    who = (existing.get(MARKER) or {}).get('by') or '?'
    n = (existing.get(MARKER) or {}).get('n')
    return out, (f'owner curation lock: kept {who}\'s {n} hand-declared '
                 f'pick(s) over the rebuild ({", ".join(kept)})')


def _self_test() -> int:
    ok = fail = 0

    def chk(cond, what):
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f'  ok   {what}')
        else:
            fail += 1
            print(f'  FAIL {what}')

    chk(is_owner_curated({'_owner_curated': {'by': 'Andy', 'n': 16}}),
        'a payload carrying the marker is curated')
    chk(not is_owner_curated({}), 'an empty payload is not curated')
    chk(not is_owner_curated({'_owner_curated': {}}),
        'an EMPTY marker dict does not lock -- it is not evidence of a choice')
    chk(not is_owner_curated({'_owner_curated': True}),
        'a truthy non-dict marker does not lock')
    chk(not is_owner_curated(None), 'None is not curated, and does not raise')
    chk(not is_owner_curated('a string payload'),
        'a string payload is not curated, and does not raise')
    # tier names and item shape must NOT imply curation
    chk(not is_owner_curated({'top_8': [{'tier': 'TIER1'}]}),
        'owner-looking TIERS alone do not lock -- the marker is the lock')

    existing = {'top_8': ['A', 'B'], 'unified_top_picks': ['A', 'B'],
                'potd': {'leanDisplay': 'Penn St. +8.5'},
                'total_games': 43,
                '_owner_curated': {'by': 'Andy', 'n': 2}}
    fresh = {'top_8': ['ENGINE'], 'unified_top_picks': ['ENGINE'],
             'potd': {'leanDisplay': 'Ottawa ML'}, 'total_games': 55,
             'yesterday_recap': {'date': '2026-12-07'}}
    out, note = preserve(existing, fresh, SWEAT_OWNED)
    chk(out['top_8'] == ['A', 'B'], 'the owner top_8 survives a rebuild')
    chk(out['potd']['leanDisplay'] == 'Penn St. +8.5',
        'the owner POTD survives a rebuild')
    chk(out['total_games'] == 55,
        'a computed field the owner did NOT set still refreshes')
    chk(out.get('yesterday_recap') == {'date': '2026-12-07'},
        'a NEW computed field the rebuild added is kept')
    chk(is_owner_curated(out), 'the marker itself carries over, so the lock '
                               'holds on the NEXT rebuild too')
    chk(note and 'Andy' in note and '2' in note,
        'the note names who and how many')

    # ══ 2026-12-20 · THE 12-19 GONZAGA SEQUENCE, REPLAYED ═════════════════
    # The owner applier sets football_picks to the owner's football plays
    # only -- [] on an all-NCAAB card -- and a later rebuild then offered
    # the engine's own appendix. index.tsx concatenates that key into the
    # rendered list, so the engine's fade of Andy's own pick reached users.
    # An EMPTY owner value must beat a non-empty engine one, which is the
    # case a truthiness test would silently get wrong.
    _ex = {'top_8': ['Michigan St. -1.5'], 'football_picks': [],
           '_owner_curated': {'by': 'Andy', 'n': 6}}
    _fr = {'top_8': ['engine pick'],
           'football_picks': [{'label': 'Gonzaga +1.5', 'sport': 'NCAAB'}]}
    _out, _ = preserve(_ex, _fr, SWEAT_OWNED)
    chk(_out['football_picks'] == [],
        'an owner card that declared NO football play keeps football_picks '
        'empty over a rebuild -- the 12-19 Gonzaga bug')
    chk(all('Gonzaga' not in str(p) for p in _out['football_picks']),
        'the engine cannot fade the owner through the legacy appendix')
    chk('football_picks' in SWEAT_OWNED,
        'football_picks is owner-owned, since index.tsx renders it')

    # a card the owner never curated must still get the engine's appendix
    _out_n, _ = preserve({'top_8': ['X']}, _fr, SWEAT_OWNED)
    chk(_out_n['football_picks'] == _fr['football_picks'],
        'a non-curated card still takes the engine appendix, so the normal '
        'path is unchanged')

    out2, note2 = preserve({'top_8': ['X']}, fresh, SWEAT_OWNED)
    # 2026-12-10: this asserted `out2 is fresh` -- preserve now also stamps
    # the release state, so identity no longer holds. The INTENT of the check
    # is that an uncurated row keeps every engine field and gets no lock note,
    # and that is asserted directly instead.
    chk(note2 is None, 'an uncurated row gets no lock note')
    chk(out2['top_8'] == ['ENGINE'] and out2['total_games'] == 55,
        'an uncurated row keeps every engine field')
    chk(not is_released(out2, '2026-12-11'),
        'an ENGINE rebuild is a draft -- it does not reach a user unapproved')

    # ---- the release gate ----
    chk(is_released({'_release': {'state': 'live'}}, '2026-12-11'),
        'a live stamp releases')
    chk(not is_released({'_release': {'state': 'draft'}}, '2026-12-11'),
        'a draft stamp does NOT release')
    chk(not is_released({}, '2026-12-11'),
        'NO key on a card dated on/after the activation date does not release')
    chk(is_released({}, '2026-12-09'),
        'NO key on an older card still releases -- no retroactive blanking')
    chk(not is_released(None, '2026-12-11'), 'None does not release')
    chk(not is_released('a string', '2026-12-11'),
        'a string payload does not release, and does not raise')
    live = mark_live({'top_8': ['A']}, 'Andy', 1)
    chk(is_released(live, '2026-12-11') and live['_release']['by'] == 'Andy',
        'mark_live releases and records who')
    chk(mark_draft(live) is live,
        'mark_draft NEVER downgrades an approved card')
    chk(not is_released(mark_draft({'top_8': ['E']}), '2026-12-11'),
        'mark_draft on a fresh engine card does not release')
    # sign-off must SURVIVE the next cron rebuild
    out5, note5 = preserve(dict(live, _owner_curated={'by': 'Andy', 'n': 1}),
                           {'top_8': ['ENGINE'], 'total_games': 9},
                           SWEAT_OWNED)
    chk(is_released(out5, '2026-12-11'),
        'an APPROVED card stays approved through a rebuild')
    chk(out5['top_8'] == ['A'], 'and keeps the owner picks')
    chk(out5['total_games'] == 9, 'while still refreshing computed fields')
    chk('potd' in SHARP_OWNED,
        'the Sharp now owns potd -- a rebuild cannot restore the engine POTD')
    chk(preserve({'items': [1], '_owner_curated': {'by': 'A', 'n': 1}},
                 {'items': [], 'count': 0}, SHARP_OWNED)[0].get('potd') is None,
        'and a Sharp row with no potd of its own is unaffected')

    sh_ex = {'items': [1, 2, 3], 'count': 3, 'cold_state': 'warm',
             '_owner_curated': {'by': 'Andy', 'n': 3}}
    sh_fr = {'items': [], 'count': 0, 'cold_state': 'cold'}
    out3, note3 = preserve(sh_ex, sh_fr, SHARP_OWNED)
    chk(out3['items'] == [1, 2, 3] and out3['count'] == 3,
        'the Sharp items and count survive an EMPTY rebuild')
    chk(out3['cold_state'] == 'cold', 'the Sharp cold_state still refreshes')

    out4, _ = preserve(sh_ex, None, SHARP_OWNED)
    chk(out4 is sh_ex, 'a non-dict rebuild keeps the owner card entirely')

    print(f'{ok}/{ok + fail} self-test checks pass')
    return 1 if fail else 0


if __name__ == '__main__':
    import sys
    sys.exit(_self_test())
