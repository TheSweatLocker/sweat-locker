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

#: Fields an owner curation owns outright on the Sweat Card payload.
SWEAT_OWNED = ('top_8', 'unified_top_picks', 'unified_top_picks_cap',
               'potd', 'potd_narrative', '_owner_curated')

#: Same, for the Sharp payload.
SHARP_OWNED = ('items', 'count', '_owner_curated')

MARKER = '_owner_curated'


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
    if not is_owner_curated(existing):
        return fresh, None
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

    out2, note2 = preserve({'top_8': ['X']}, fresh, SWEAT_OWNED)
    chk(out2 is fresh and note2 is None,
        'an uncurated row is returned untouched, with no note')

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
