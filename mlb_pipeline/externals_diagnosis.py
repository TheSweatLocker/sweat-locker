"""A zero-pick run must say WHY, and only the fetcher knows.

══ 2026-12-01 · THE NOTE NAMED A CAUSE THE CALLER COULD NOT KNOW ═══════
`externals_pro_core` wrote this into `external_pull_log.notes` for every
source that fetched 200 and parsed nothing:

    ZERO-EXTRACTION: http 200 over 26 slate game(s) but 0 picks parsed
    - the page likely changed shape or dropped the data

It is the right ALARM and a fabricated DIAGNOSIS. 22 consecutive dimers
NBA runs carried that sentence while the page was fine -- it renders and
parses cleanly from this machine the same day -- so a week of evidence
said "layout change" about something that is not a layout change, and
the sentence was the only record anyone would read.

The fetcher, by contrast, knows precisely which stage died: whether the
headless browser launched at all, how many characters came back, how
many game blocks the regex matched, how many were discarded as straddles,
and how many parsed fine but resolved to no game_id. Those four numbers
separate causes that the alarm alone conflates:

    browser never launched      -> infra, nothing to do with the page
    0 chars                     -> blocked or redirected
    chars but 0 regex matches   -> THIS is a layout change
    matches but 0 game_ids      -> OUR resolver or OUR slate, not them

So a fetcher calls set_diagnosis() on its way out and the core appends
whatever is there to the note. Single-slot and consumed on read, because
the core completes one pull log per source in a loop: a diagnosis left
behind by source N would otherwise be reported against source N+1, which
is the same class of bug as reporting a cause nobody measured.

Deliberately dependency-free and failure-proof: a fetcher that never
reports leaves None and the note degrades to exactly the old sentence
minus the invented cause.
"""
from __future__ import annotations

_SLOT: dict[str, str | None] = {'d': None}


def set_diagnosis(text: str) -> None:
    """Record why this fetch produced what it produced."""
    _SLOT['d'] = str(text)[:300] if text else None


def take_diagnosis() -> str | None:
    """Return the pending diagnosis and clear it. Never raises."""
    d = _SLOT.get('d')
    _SLOT['d'] = None
    return d


def clear() -> None:
    _SLOT['d'] = None
