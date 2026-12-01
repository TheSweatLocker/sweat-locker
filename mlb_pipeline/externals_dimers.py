"""Dimers win-probability picks — sport-parameterised.

2026-10-10 · B72. NHL had 3 external sources and NBA had 0 against MLB's 13,
and the cause was not a failing scraper: externals_pro_core offered only
three fetchers, so the two sports that are taking over from MLB could never
have more than three no matter how often they ran.

WHY THIS IS AN EXTRACTION AND NOT A NEW SCRAPER. pull_externals_ncaaf.py and
pull_externals_mlb.py each carry their own fetch_dimers, and the two differ
ONLY in the URL slug ('cfb' vs 'mlb') and the sport label. The chunk regex,
the win-probability sanity check and the game matching are already generic.
Copying it a third time for NHL and a fourth for NBA is how five sources
ended up MLB-only in the first place, so the shared logic lives here once and
takes the slug as an argument.

VERIFIED AGAINST THE LIVE SITE before being wired, because a regex written
for one sport's team names is exactly the kind of thing that silently returns
zero rows:

    nhl  17,226 chars · 10 regex matches · 10 valid wp pairs
         Blue Jackets 47.3% / Blues 52.7%
         Hurricanes 67.6% / Blackhawks 32.3%
         Predators 40.7% / Senators 59.3%
    cfb  20,664 chars ·  5 matches ·  5 valid
    nba  13,546 chars ·  0 matches ·  0 valid

NBA's zero is the SEASON, not the parser — the league opens 2026-10-21 and
the schedule page carries no game blocks yet. It must be re-verified once
games appear rather than assumed.

RETURNS ([], 200) rather than an error when the page renders but nothing
matches, because an empty slate and a broken parser look identical from here
and only the caller knows whether games were expected. The row count is
printed so a silent zero is at least visible in the log.
"""
from __future__ import annotations

import re
from typing import Callable

#: ══ 2026-12-01 · A NAME CLASS WITHOUT DIGITS LOST TWO WHOLE TEAMS ══════
#: The name group was `[A-Z][A-Za-z. ]{2,20}?` — no digit, no hyphen, no
#: apostrophe, no ampersand — so it silently dropped every team carrying
#: one, in EVERY sport, for as long as this fetcher has run. Measured
#: against the live pages today, old regex vs new:
#:
#:     nba    7 -> 8   gained Grizzlies / 76ers
#:     nfl   13 -> 14  gained 49ers / Giants
#:     cbb   49 -> 52  gained Alabama A&M, St. John's, Saint Mary's
#:     nhl    0 -> 0   unchanged — no NHL name needs it
#:
#: WORSE THAN THE DROPS, and why this is not a cosmetic widening: a
#: hyphenated name did not fail to match, it matched TRUNCATED at the
#: hyphen, and each truncation is a DIFFERENT REAL SCHOOL.
#:
#:     'Southeastern Louisiana'   was read as 'Louisiana'
#:     'Mississippi Valley State' was read as 'Valley State'
#:     'Texas-Arlington'          was read as 'Arlington'
#:     'Arkansas-Little Rock'     was read as 'Little Rock'
#:
#: 'Louisiana' resolves to Louisiana-Lafayette, a team that was not in
#: that game — a pick attributed to the WRONG FIXTURE, which this
#: module's own docstring calls worse than emitting none
#: ([[feedback_a_display_label_became_an_identity_key]]).
#:
#: Anchored at `[A-Za-z0-9]` so '76ers' and '49ers' can start, and
#: REQUIRED to end at `[A-Za-z.')]` so the group can never finish on a
#: digit and run backwards into a score or a spread. The inner class
#: omits the newline, so no match can straddle two lines of the page.
NAME = r"[A-Za-z0-9][A-Za-z0-9.&' \-]*[A-Za-z.')]"

#: Per-game block Dimers renders:
#:     AWAY_NAME \n WP% \n [±]SPREAD \n HOME_NAME \n WP%
#: 2026-09-16: the older regex expected an optional rank column between the
#: name and the WP%, which never matched after Dimers moved the spread AFTER
#: the percentage. Every NCAAF pull returned 0 picks while the page rendered
#: fine — the failure mode this module's verification block exists to catch.
#: ══ 2026-12-01 · THE SPREAD LINE IS OPTIONAL ═══════════════════════════
#: Dimers has served BOTH layouts: pre-09-16 it was
#:     NAME \n WP% \n NAME \n WP%
#: and since 09-16 a line sits between the two blocks. Four private
#: copies of this regex existed, two frozen on each side of that change,
#: and each was silently wrong on the layout it did not expect --
#: pull_externals_mlb is still on the OLD shape today and would read 0
#: games the moment baseball returns.
#:
#: Accepting the line as OPTIONAL ends that whole class of break. It is
#: free, not a guess: measured against the live pages today, strict vs
#: optional gave IDENTICAL counts with zero extra straddles discarded --
#:     nba  8 / 8     cbb 52 / 52     nfl 14 / 14     mlb 0 / 0
#: so nothing is traded for the tolerance. The WP-sum check below is
#: still the backstop against a pair straddling two games.
CHUNK_RE = re.compile(
    rf"({NAME})\s*\n\s*(\d{{1,2}}\.\d)%\s*\n"
    rf"(?:\s*[+\-]?\d+\.?\d*\s*\n)?"
    rf"\s*({NAME})\s*\n\s*(\d{{1,2}}\.\d)%",
)

#: Two win probabilities for one game must sum to ~100. Anything else means
#: the regex straddled two games, which is the mis-attribution risk here:
#: emitting a pick on the wrong game is worse than emitting none.
WP_SUM_LO, WP_SUM_HI = 95.0, 105.0

#: Above this, Dimers' model is confident enough to call it a boost rather
#: than a coin flip. Mirrors the NCAAF/MLB copies so the fade_flag means the
#: same thing across sports.
BOOST_WP = 60.0


def fetch_dimers_generic(sport: str, slug: str, slate: list, game_date: str,
                         find_game_id_fn: Callable,
                         make_pick_fn: Callable) -> tuple[list, int]:
    """Dimers model picks for one league. (picks, http_status).

    ══ 2026-12-01 · EVERY EXIT NOW SAYS WHICH STAGE DIED ═══════════════
    dimers NBA logged 22 consecutive runs reading "the page likely
    changed shape or dropped the data" — a cause the CALLER invents for
    any 0-pick run, and in this case false: the page renders and parses
    cleanly. A week of evidence pointed at the wrong thing because the
    only stage that can tell them apart never spoke.

    So each exit reports through `externals_diagnosis`, and the stages
    are distinguishable in the stored note:

        browser never launched      -> infra; the page is not implicated
        0 chars returned            -> blocked or redirected
        chars but 0 regex matches   -> THIS is a layout change
        matches but 0 game_ids      -> OUR resolver or OUR slate
    """
    from externals_diagnosis import set_diagnosis
    try:
        from _playwright_helper import render_page
    except ImportError:
        print('  ⚠ dimers: _playwright_helper not importable — skip')
        set_diagnosis('dimers: _playwright_helper not importable — the '
                      'headless browser never ran; page not implicated')
        return [], 500
    url = f'https://www.dimers.com/bet-hub/{slug}/schedule'
    text, err = render_page(url)
    if err == 'unavailable':
        # Returned 200 before today, which the caller then recorded as
        # ZERO-EXTRACTION / "the page changed shape". A browser that never
        # launched is an infra fact and must not be written down as a
        # verdict about the site ([[feedback_exit_1_after_0s_is_an_import_crash]]).
        print('  ⚠ dimers: Playwright/Chromium unavailable — skip')
        set_diagnosis(f'dimers {slug}: Chromium unavailable, page never '
                      f'rendered — INFRA, not a layout change')
        return [], 503
    if err:
        print(f'  ⚠ dimers render error: {err}')
        set_diagnosis(f'dimers {slug}: render error {err}')
        return [], 500
    if not text:
        print('  dimers: empty page')
        set_diagnosis(f'dimers {slug}: rendered 0 chars — blocked or '
                      f'redirected, not a parse failure')
        return [], 200

    picks, seen, straddled = [], set(), 0
    unresolved = []
    for m in CHUNK_RE.finditer(text):
        away_name, away_wp_s, home_name, home_wp_s = m.groups()
        away_wp, home_wp = float(away_wp_s), float(home_wp_s)
        if not (WP_SUM_LO <= away_wp + home_wp <= WP_SUM_HI):
            straddled += 1
            continue
        # All-or-nothing exact matching via the caller's resolver. No loose
        # fallback: a near-match across two similarly named schools is how
        # a pick gets attributed to the wrong game.
        gid = find_game_id_fn(slate, home_name, away_name)
        if not gid:
            unresolved.append(f'{away_name}@{home_name}')
            continue
        if gid in seen:
            continue
        seen.add(gid)
        pick_side, pick_wp = (('HOME', home_wp) if home_wp >= away_wp
                              else ('AWAY', away_wp))
        picks.append(make_pick_fn(
            game_id=gid, sport=sport, game_date=game_date, source='dimers',
            surface='ml', pick_side=pick_side, odds_american=None,
            confidence=f'{pick_wp:.1f}% wp',
            raw_text=(f'Dimers wp: {away_name} {away_wp:.1f}% / '
                      f'{home_name} {home_wp:.1f}%'),
            fade_flag='boost' if pick_wp >= BOOST_WP else 'neutral',
            source_url=url,
        ))
    matched = CHUNK_RE.findall(text)
    print(f'  dimers {slug}: {len(picks)} picks '
          f'({len(seen)} games matched'
          + (f', {straddled} regex straddles discarded' if straddled else '')
          + (f', {len(unresolved)} unresolved' if unresolved else '')
          + ')')
    if not picks:
        # Name the stage. These four numbers are the whole diagnosis, and
        # they are all the caller needs to stop guessing.
        set_diagnosis(
            f'dimers {slug}: page OK ({len(text)} chars), '
            f'{len(matched)} game block(s) matched, {straddled} straddle(s) '
            f'discarded, {len(unresolved)} parsed but resolved to no '
            f'game_id'
            + (f' [{", ".join(unresolved[:6])}]' if unresolved else '')
            + (' — LAYOUT CHANGE: the page rendered and no game block '
               'matched' if text and not matched else '')
            + (' — OUR SIDE: blocks parsed fine, the slate or the resolver '
               'did not match them' if matched and not seen else ''))
    return picks, 200
