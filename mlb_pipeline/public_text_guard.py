#!/usr/bin/env python3
"""Refuse to publish internal wording to a user-facing field.

== WHY THIS EXISTS =======================================================
Andy, 2026-12-14: *"saw somehting on sweat card where it says ANdy called
it that needs to go na dnot ahppen again"*.

`narrative_hint` on a Sweat Card pick is rendered verbatim to every user
(`app/index.tsx:14442`, a one-line italic under the pick). It is fed from
the `why` field of the hand-written owner card -- which is where the
operator writes notes meant for the operator. On 2026-12-14 that put this
on the live home screen:

    "POTD. Andy called it at -8.5 (-120 FanDuel) with the standing
     instruction to take -9.5 at standard juice if -8.5 was gone.
     Verified in line_history: -8.5 was last captured 04:47Z at
     betmgm/fanduel ..."

Three separate leaks in one sentence: the owner by name, five sportsbooks
by name, and an internal table. A user reading that learns nothing and is
shown the plumbing.

== WHY IT REFUSES RATHER THAN STRIPS =====================================
This is the SECOND time. On 2026-12-13 Andy killed "Owner pick" off the
same field and the fix was a prefix strip (`_OWNER_PREFIX` in
apply_owner_card_to_blob.py). A strip only removes what someone thought to
enumerate, and it fails silently -- the text still publishes, just shorter,
so nobody learns the wording was wrong. A refusal stops the write and names
the offending token, so the sentence gets REWRITTEN. The card write is a
deliberate step the operator runs and watches, so a refusal costs one
rewrite, never a missed publish.

== WHAT IT WILL NOT CATCH ================================================
It matches tokens, so it cannot tell that a sentence is boring, vague or
padded -- that judgement stays human. It is a floor, not an editor.
"""
from __future__ import annotations

import re
import sys


class PublicTextError(ValueError):
    """Raised when text bound for a user-facing field carries internals."""


#: The owner, by any name a note might use him by. A user-facing reason is
#: written in the brand's voice ("we"), never in the third person about the
#: person who made the call.
_OWNER = (
    (r'\bandy\b', "the owner's name"),
    (r"\bandy['’]s\b", "the owner's name"),
)

#: Sportsbooks. The union of every book seen in `line_history` (14 distinct,
#: enumerated 2026-12-14) and every book token in this codebase, plus the
#: display spellings a person would actually write. Naming a book in
#: user-facing copy is the same compliance problem as linking to one, which
#: CLAUDE.md already forbids outright. Bare 'circa' and 'caesar' are NOT
#: listed: they are ordinary English ('a circa-2019 comparison') and the
#: false positives would train the operator to ignore the refusal. The
#: book forms 'circasports', 'circa sports' and 'caesars' are listed.
_BOOKS = (
    'betmgm', 'bet mgm', 'betonlineag', 'betonline', 'betrivers',
    'bet rivers', 'betus', 'betfirm', 'bovada', 'circasports',
    'circa sports',
    'draftkings', 'draft kings', 'espnbet', 'espn bet', 'fanatics',
    'fanduel', 'fan duel', 'hardrockbet', 'hardrock', 'hard rock',
    'lowvig', 'low vig', 'mybookieag', 'mybookie', 'williamhill',
    'william hill', 'pointsbetus', 'pointsbet', 'points bet', 'caesars',
    'pinnacle', 'unibet', 'wynnbet', 'superbook', 'ballybet',
    'bally bet', 'barstool', 'foxbet', 'fox bet', 'twinspires',
    'betanysports',
)

#: Internal vocabulary. Table and script names, and the process words that
#: only mean anything to whoever runs the pipeline.
_INTERNALS = (
    'line_history', 'jerry_cache', 'public_receipts', 'game_context',
    'pipeline_props', 'jerry_reads', 'oddscrowd', 'scoresandodds',
    'align_status', 'factor_forward_series', 'public_splits_archive',
    'sweat_card_', 'sharp_card_', 'best_bet_', 'mlb_pipeline',
    'log_owner_card', 'apply_owner_card', 'generate_sharp_card',
    'build_game_snapshot', 'supabase', 'postgrest', 'jsonb', 'rpc',
    'dry-run', 'dry run', 'read-back', 'readback', 'backfill', 'cron',
    'payload', 'migration', 'self-test',
)

#: Process words. These describe what the operator did, not what the bet is.
_PROCESS = (
    'relog', 'relogged', 'was refused', 'refused by', 'capture',
    'captured', 'captures', 'stored price', 'per the receipts',
    'pre-tip', 'post-tip',
)

#: Never externally. Rebrand is "Sweat Stats" -- CLAUDE.md hard rule 5.
_BRAND = ('madden',)


def _hits(text: str) -> list[tuple[str, str]]:
    """[(token, why)] for every forbidden token in `text`, lowercased."""
    low = str(text).lower()
    out: list[tuple[str, str]] = []
    for pat, why in _OWNER:
        m = re.search(pat, low)
        if m:
            out.append((m.group(0), why))
    for group, why in ((_BOOKS, 'a sportsbook by name (ToS)'),
                       (_INTERNALS, 'an internal table, script or process'),
                       (_PROCESS, 'internal process wording'),
                       (_BRAND, 'the pre-rebrand name (use "Sweat Stats")')):
        for tok in group:
            # Word-ish boundary: a book or table name should not fire on a
            # longer word that merely contains it.
            if re.search(r'(?<![a-z0-9_])' + re.escape(tok)
                         + r'(?![a-z0-9])', low):
                out.append((tok, why))
    return out


def violations(text) -> list[tuple[str, str]]:
    """Every forbidden token in `text`. Empty list means it is publishable."""
    if not isinstance(text, str) or not text.strip():
        return []
    return _hits(text)


def is_clean(text) -> bool:
    return not violations(text)


def assert_public(text, field: str = 'a user-facing field'):
    """Return `text` unchanged, or raise naming every violation.

    Raises rather than scrubbing on purpose: a silently shortened sentence
    publishes anyway and teaches nobody that the wording was wrong.
    """
    bad = violations(text)
    if not bad:
        return text
    lines = [f'{field} carries wording that users must not see:']
    seen = set()
    for tok, why in bad:
        if tok in seen:
            continue
        seen.add(tok)
        lines.append(f'  - {tok!r}: {why}')
    lines.append('Rewrite it in the brand voice ("we"), naming no book, no '
                 'person and no table. This is a refusal, not a strip: the '
                 'sentence is what needs fixing.')
    raise PublicTextError('\n'.join(lines))


def self_test() -> int:
    ok = bad = 0

    def chk(cond, label):
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f'  ok   {label}')
        else:
            bad += 1
            print(f'  FAIL {label}')

    # the real sentence that shipped on 2026-12-14
    live = ('POTD. Andy called it at -8.5 (-120 FanDuel) with the standing '
            'instruction to take -9.5 at standard juice if -8.5 was gone. '
            'Verified in line_history: -8.5 was last captured 04:47Z at '
            'betmgm/fanduel and every capture since reads -9.5.')
    v = violations(live)
    toks = {t for t, _ in v}
    chk('andy' in toks, 'the live sentence is caught on the owner name')
    chk('fanduel' in toks, 'and on a book spelled as a user would write it')
    chk('betmgm' in toks, 'and on a book spelled as the feed stores it')
    chk('line_history' in toks, 'and on the internal table')
    chk('captured' in toks, 'and on the process word')

    # each category independently
    chk(not is_clean('Andy likes this one'), 'owner name refused')
    chk(not is_clean('best price at DraftKings'), 'book display name refused')
    chk(not is_clean('relogged at the new number'), 'process word refused')
    chk(not is_clean('his madden rating is 92'), 'pre-rebrand name refused')
    chk(not is_clean('pulled from jerry_cache'), 'internal table refused')

    # a genuine user-facing reason must pass
    good = ('Tennessee Martin is the better side on both factors that have '
            'held up, and the gap on each is wide enough to call. The total '
            'sits at 130.5, a pace that favours the cleaner half-court team.')
    chk(is_clean(good), 'a real user-facing reason passes')
    chk(is_clean('We moved to -9.5 rather than reach past the hook.'),
        'brand-voice wording about the number passes')
    chk(is_clean('On the board at five books, best price +107.'),
        'a book COUNT with no book NAMED passes')

    # no false positives on ordinary words that contain a token
    chk(is_clean('The Bulls carried the second half.'),
        'no false positive on an ordinary sentence')
    chk(is_clean('a circa-2019 comparison'),
        "no false positive where a token is part of a hyphenated word")
    chk(is_clean('Sandyston Rangers took the lead'),
        'no false positive on a name merely containing the owner name')
    chk(is_clean('Their recapture of the lead came late'),
        'no false positive on "recapture", which merely contains "capture"')
    chk(not is_clean('Circa Sports has it at -9.5'),
        'the book is still caught when spelled as two words')

    # empty / non-string
    chk(is_clean(None), 'None is clean (nothing publishes)')
    chk(is_clean(''), 'empty string is clean')
    chk(is_clean('   '), 'whitespace is clean')

    # assert_public behaviour
    try:
        assert_public(live, 'narrative_hint')
        chk(False, 'assert_public raises on the live sentence')
    except PublicTextError as e:
        chk('andy' in str(e).lower() and 'fanduel' in str(e).lower(),
            'assert_public names every violation it found')
    chk(assert_public(good, 'narrative_hint') == good,
        'assert_public returns clean text unchanged')

    print(f'\n{ok}/{ok + bad} self-test checks pass')
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        raise SystemExit(self_test())
    # read text on stdin and report
    txt = sys.stdin.read()
    v = violations(txt)
    if not v:
        print('clean')
        raise SystemExit(0)
    for tok, why in v:
        print(f'{tok!r}: {why}')
    raise SystemExit(1)
