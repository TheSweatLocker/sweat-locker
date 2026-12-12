# -*- coding: utf-8 -*-
"""Doc's Sports free picks — EVERY sport, not just baseball.

== WHY (2026-11-30) =================================================
Andy: "Externals is also jacked up ... What other websites are we missing
the mark on, Docsports?" and then, plainly: "they should be wired for all
sports since they are available for all sports."

He is right, and this was never a missing-scraper problem. `fetch_docsports`
already existed inside pull_externals_mlb.py with the league hardcoded as
`/free-picks/baseball/` and the slug regex hardcoded as `/baseball/2026/`.
One sport out of seven, in a file no other sport imports.

Doc's Sports publishes all of them off one URL space, confirmed live:

    MLB    baseball                  27 articles
    NBA    nba                       26
    NCAAB  ncaa-college-basketball   40
    NFL    nfl                       26
    NHL    nhl-hockey                (redirect target of /nhl)
    NCAAF  football                  90
    UFC    ufc                       40

Article URLs share one shape across every sport:

    /free-picks/<slug>/<year>/<away>-vs-<home>-prediction-M-D-YYYY-....html

so a single module covers the lot. The MLB-only copy stays where it is
until its caller is moved deliberately -- nothing is retired.

== WHY (2026-12-11) — A FOOTBALL TOTAL WAS GRADING BASKETBALL =======
Audit b3cc52ea: every docsports `total` row in the database carried one
of only TWO lines, in every sport — 40.5 and 36.5, always OVER. NBA
totals graded 43-0 (100%), NCAAB 24-0 (100%) and NHL 0-47 (0%), and
those fabricated rates were live in `external_source_calibration` at
7d, 30d and lifetime.

The cause is in this file and is visible in one page of text. The
article's own pick sits around offset 6.7k:

    "... Tony Sink's Pick: Take Oklahoma City Get $60 worth of FREE ..."

and 500 characters later the page carries a promo block for OTHER
sports' picks:

    "DAILY FREE PICKS More Free Picks ATLANTA FALCONS @ CLEVELAND
     Pick: OVER 36.5 Start: December 13, 2026 ..."

`head = text[:12000]` swallowed both, and `_PICK_TOTAL` was tried
FIRST, so an NFL promo total pre-empted the real NBA side on every
single article. 132 rows, 0 of them this game's pick.

Two defences now, because fixing only the parse leaves the next
template change free to do it again:

1. `_article_body` cuts the text at the promo boundary, and the pick is
   read from a 240-char window anchored on a `Pick:` marker INSIDE that
   body — the promo is never in scope.
2. `TOTAL_LINE_BAND` rejects a total that is physically impossible for
   the sport. The bands are measured from our own settled scores, not
   invented: NCAAB n=13,226 p1=107 p99=197; NBA n=3,141 p1=181 p99=277;
   NHL n=3,437 p1=1 p99=12; NFL n=7,470 p1=16 p99=80.

Defence 2 alone would have dropped 128 of the 132 rows; defence 1 drops
all 132. A sport with no total market (UFC) has no band and refuses
totals outright ([[feedback_a_juice_band_cannot_catch_a_market_error]]).

== WHAT IT REFUSES TO DO ============================================
`find_game_id_fn` returns None when a matchup does not resolve onto our
slate, and that row is skipped. A near-match is never substituted: a pick
attached to the wrong fixture is worse than a missing pick
([[feedback_join_on_resolved_names_not_a_composed_key]]).

The date is taken from the ARTICLE URL, not from the landing page, and a
pick whose date is not in the accepted window is dropped. Doc's lists
several days at once, so without that check a Thursday pick lands on
tonight's card ([[feedback_a_rolling_window_outlives_the_season]]).
"""
from __future__ import annotations

import re
import time
from typing import Callable, Optional

import requests

#: Doc's Sports league slug per sport, verified live 2026-11-30.
LEAGUE_SLUG = {
    'MLB': 'baseball',
    'NBA': 'nba',
    'NCAAB': 'ncaa-college-basketball',
    'NFL': 'nfl',
    'NHL': 'nhl-hockey',
    'NCAAF': 'football',
    'UFC': 'ufc',
}

BASE = 'https://www.docsports.com/free-picks'
UA = {'User-Agent': 'Mozilla/5.0 (compatible; sports-data-client/1.0)'}

#: "...-vs-...-prediction-11-30-2026-..." / UFC uses "-pick-11-21-2026-"
#:
#: Captures the WHOLE href, not just the slug up to the date. An earlier
#: version stopped at the year and the caller appended '.html', producing
#: a truncated URL that 404'd on every article -- the fetch looked like a
#: dead site rather than a bad string.
_ART_RE = re.compile(
    r'(?:https?://www\.docsports\.com)?'
    r'(/free-picks/[a-z0-9-]+/\d{4}/([a-z0-9-]+?)-vs-([a-z0-9-]+?)'
    r'-(?:prediction|pick)-(\d{1,2})-(\d{1,2})-(\d{4})[a-z0-9-]*\.html)')

#: Where the article body ENDS and the cross-sport promo block begins.
#: Verified on three articles across NBA and NHL 2026-12-11: the real
#: pick is always BEFORE the earliest of these, and every fabricated
#: total was after. Checked as a set because the markup is inconsistent
#: — "DAILY FREE PICKS" is absent from the NBA article that still has
#: "More Free Picks".
_PROMO_MARKS = ('Additional Resources', 'More Free Picks',
                'DAILY FREE PICKS', 'Today\'s Free Picks')

#: Plausible posted-total band per sport, (low, high), from the measured
#: distribution of FINAL SCORES in our own results tables (see the
#: 2026-12-11 WHY block). Deliberately wider than any line we would ever
#: see so it can only ever reject a cross-sport value, never a real one.
#: A sport absent from this map refuses totals entirely.
TOTAL_LINE_BAND = {
    'NCAAB': (95.0, 205.0),
    'NBA': (175.0, 285.0),
    'NHL': (3.5, 9.5),
    'NFL': (25.0, 70.0),
    'NCAAF': (22.0, 95.0),
    'MLB': (4.5, 15.5),
}

#: How far past a `Pick:` marker the pick itself can run. The longest
#: real one observed is "Pick: Take New York (+114)" at 26 chars; 240
#: leaves room for a long school name without reaching the next block.
_PICK_WINDOW = 240

_PICK_TEAM = re.compile(
    r"Pick:\s+(?:Take\s+)?([A-Z][A-Za-z.'&\s]+?)\s*\(([+-]\d+)\)")
_PICK_SPREAD = re.compile(
    r"Pick:\s+(?:Take\s+)?([A-Z][A-Za-z.'&\s]+?)\s*([+-]\d+(?:\.\d+)?)"
    r"\s*\(([+-]\d+)\)")
_PICK_TOTAL = re.compile(
    r"Pick:\s+(?:Take\s+)?(Under|Over)\s+([\d.]+)", re.I)

#: "Pick: Take Florida State" — no price, no number. This is the common
#: free-tier shape and the MLB original could not read it: every one of
#: its patterns required a trailing "(+150)", so a bare side was dropped.
#: Stops at the marketing copy that follows ("Get $60 worth of FREE...").
_PICK_BARE = re.compile(
    r"Pick:\s+Take\s+([A-Z][A-Za-z.'&\- ]{2,40}?)"
    r"(?=\s+(?:Get|Sign|Join|Claim|Our|Doc|\d|$)|\s*[.!]|\s*$)")


def _slug_to_name(s: str) -> str:
    return s.replace('-', ' ').strip().title()


def _article_body(text: str) -> str:
    """The page text up to the cross-sport promo block.

    Returns the text unchanged when no marker is present — a template
    change must not silently empty the body and read as "no picks
    today" ([[feedback_a_synthesized_failure_carries_no_tail]]). The
    total band is the backstop for that case.
    """
    cut = len(text)
    for mark in _PROMO_MARKS:
        i = text.find(mark)
        if i != -1:
            cut = min(cut, i)
    return text[:cut]


def total_in_band(sport: str, line: float) -> bool:
    """Is `line` a possible total for `sport`?

    False for a sport with no total market, so an unknown sport cannot
    inherit another one's band ([[feedback_a_null_never_reaches_a_gate]]).
    """
    band = TOTAL_LINE_BAND.get(str(sport).upper())
    if not band:
        return False
    try:
        v = float(line)
    except (TypeError, ValueError):
        return False
    return band[0] <= v <= band[1]


def fetch_docsports_generic(
    sport: str,
    slate: list,
    game_date: str,
    find_game_id_fn: Callable,
    make_pick_fn: Callable,
    *,
    lookahead_days: int = 1,
    max_articles: int = 25,
    pace_secs: float = 0.4,
    timeout: int = 15,
) -> tuple[list, int]:
    """Return (picks, http_status) for one sport.

    `make_pick_fn` is the caller's ExternalPick constructor, so each
    puller keeps its own row shape and this module stays sport-neutral.
    """
    slug = LEAGUE_SLUG.get(str(sport).upper())
    if not slug:
        return [], 0

    url = f'{BASE}/{slug}/'
    try:
        landing = requests.get(url, headers=UA, timeout=timeout,
                               allow_redirects=True)
    except requests.RequestException:
        return [], 599
    if landing.status_code != 200:
        return [], landing.status_code

    # Accepted dates, as (month, day, year) ints — the article URL carries
    # M-D-YYYY with no zero padding.
    from datetime import datetime as _dt, timedelta as _td
    base = _dt.strptime(game_date, '%Y-%m-%d')
    accepted = {((base + _td(days=i)).month, (base + _td(days=i)).day,
                 (base + _td(days=i)).year)
                for i in range(0, max(1, int(lookahead_days)) + 1)}

    seen, candidates = set(), []
    for m in _ART_RE.finditer(landing.text):
        path, away_s, home_s, mo, dy, yr = m.groups()
        if (int(mo), int(dy), int(yr)) not in accepted:
            continue
        if path in seen:
            continue
        seen.add(path)
        candidates.append((path, away_s, home_s))

    if not candidates:
        return [], 200

    picks, errors = [], 0
    for path, away_s, home_s in candidates[:max_articles]:
        art_url = ('https://www.docsports.com' + path
                   if path.startswith('/') else path)
        try:
            r = requests.get(art_url, headers=UA, timeout=timeout)
            if r.status_code != 200:
                continue
            from bs4 import BeautifulSoup
            text = BeautifulSoup(r.text, 'html.parser').get_text(' ',
                                                                 strip=True)
            away_name, home_name = _slug_to_name(away_s), _slug_to_name(home_s)
            gid = find_game_id_fn(slate, home_hint=home_name,
                                  away_hint=away_name)
            if not gid:
                continue
            kw = parse_pick(text, sport, home_name, away_name)
            if kw:
                picks.append(make_pick_fn(
                    game_id=gid, sport=sport, game_date=game_date,
                    source='docsports', source_url=art_url, **kw))
            time.sleep(pace_secs)
        except Exception:                                      # noqa: BLE001
            # Counted, never swallowed silently: a site that starts
            # refusing every request must not read as "no picks today"
            # ([[feedback_a_synthesized_failure_carries_no_tail]]).
            errors += 1
            continue

    if not picks and errors and errors >= len(candidates[:max_articles]):
        return [], 599
    return picks, 200


def _side_for(team: str, home_name: str, away_name: str) -> Optional[str]:
    """HOME / AWAY, or None when the named team matches neither.

    The MLB original defaulted to AWAY whenever the home test failed, so a
    mis-parsed team name silently became an away pick. Returning None
    instead drops the row.
    """
    t = team.lower().strip()
    h, a = home_name.lower(), away_name.lower()
    if not t:
        return None
    h_hit = t in h or any(w in t.split() for w in h.split() if len(w) > 3)
    a_hit = t in a or any(w in t.split() for w in a.split() if len(w) > 3)
    if h_hit and not a_hit:
        return 'HOME'
    if a_hit and not h_hit:
        return 'AWAY'
    return None


def parse_pick(text: str, sport: str, home_name: str,
               away_name: str) -> Optional[dict]:
    """The article's OWN pick, as make_pick_fn kwargs, or None.

    Reads only inside `_article_body`, and only a `_PICK_WINDOW` slice
    anchored on each `Pick:` marker in turn, taking the first that
    parses. Every marker is tried rather than just the first, so a
    heading like "Free Pick:" costs yield nothing — the promo block that
    used to supply a foreign total is already outside the body.
    """
    body = _article_body(text)
    for m in re.finditer(r'Pick:', body):
        win = body[m.start():m.start() + _PICK_WINDOW]

        tot = _PICK_TOTAL.search(win)
        if tot:
            line = float(tot.group(2))
            if not total_in_band(sport, line):
                # A total this sport cannot produce is a parse escape,
                # not a pick. Drop it and keep looking.
                continue
            return dict(surface='total', pick_side=tot.group(1).upper(),
                        pick_line=line,
                        raw_text=f"Doc's Sports: {tot.group(1).title()} "
                                 f"{tot.group(2)}")

        sp = _PICK_SPREAD.search(win)
        if sp:
            team, line, odds = (sp.group(1).strip(), float(sp.group(2)),
                                int(sp.group(3)))
            side = _side_for(team, home_name, away_name)
            if side:
                return dict(surface='rl', pick_side=side, pick_line=line,
                            odds_american=odds,
                            raw_text=f"Doc's Sports: {team} {line:+g} "
                                     f"({odds:+d})")
            continue

        ml = _PICK_TEAM.search(win)
        if ml:
            team, odds = ml.group(1).strip(), int(ml.group(2))
            side = _side_for(team, home_name, away_name)
            if side:
                return dict(surface='ml', pick_side=side,
                            odds_american=odds,
                            raw_text=f"Doc's Sports: {team} ML ({odds:+d})")
            continue

        bare = _PICK_BARE.search(win)
        if bare:
            team = bare.group(1).strip()
            side = _side_for(team, home_name, away_name)
            if side:
                return dict(surface='ml', pick_side=side,
                            raw_text=f"Doc's Sports: {team} "
                                     f"(no price posted)")
    return None

# ══ OFFLINE SELF-TEST ═══════════════════════════════════════════════
# Every case is built from text actually observed on docsports.com on
# 2026-12-11, including the promo block that produced 132 fabricated
# total rows. Stated against the constants, so re-tuning a band moves
# the test with it ([[feedback_the_bar_is_never_the_price_the_signal_fires_at]]).

#: The promo block, verbatim in shape, that pre-empted every real pick.
_PROMO = (" Today's NBA Best Bets Additional Resources: Brooklyn Nets - "
          "Twitter DAILY FREE PICKS More Free Picks ATLANTA FALCONS @ "
          "CLEVELAND Pick: OVER 36.5 Start: December 13, 2026 @ 1:05 PM "
          "Expert: Doc's Sports Analysis: Free Play from Doc's Sports. "
          "Take #113 Over 36.5 in Atlanta at Cleveland.")


def _self_test() -> int:
    fails = []

    def ck(name, got, want):
        if got != want:
            fails.append(f'{name}: got {got!r} want {want!r}')

    # 1. THE REGRESSION. Real NBA article: a bare side, with the promo
    #    block's NFL total sitting 500 chars later. Used to return
    #    total/OVER/36.5; must return the side.
    nba = ("Who will win tonight's NBA game against the spread? Tony "
           "Sink's Pick: Take Oklahoma City Get $60 worth of FREE premium "
           "member picks. No Obligation." + _PROMO)
    got = parse_pick(nba, 'NBA', 'Brooklyn Nets', 'Oklahoma City Thunder')
    ck('nba promo not read', (got or {}).get('surface'), 'ml')
    ck('nba side', (got or {}).get('pick_side'), 'AWAY')
    ck('nba no fabricated line', (got or {}).get('pick_line'), None)

    # 2. Real NHL article: priced moneyline, same promo after it.
    nhl = ("Pick: Take New York (+114) Get $60 worth of FREE premium "
           "member picks." + _PROMO)
    got = parse_pick(nhl, 'NHL', 'New York Islanders', 'Florida Panthers')
    ck('nhl surface', (got or {}).get('surface'), 'ml')
    ck('nhl side', (got or {}).get('pick_side'), 'HOME')
    ck('nhl odds', (got or {}).get('odds_american'), 114)

    # 3. The promo total INSIDE the body — i.e. the boundary markers are
    #    gone (template change). The band must still refuse it.
    ck('36.5 refused on NCAAB',
       parse_pick('Pick: OVER 36.5 and nothing else here.', 'NCAAB',
                  'Duke', 'Kansas'), None)
    ck('40.5 refused on NBA',
       parse_pick('Pick: OVER 40.5 and nothing else here.', 'NBA',
                  'Nets', 'Thunder'), None)
    ck('40.5 refused on NHL',
       parse_pick('Pick: OVER 40.5 and nothing else here.', 'NHL',
                  'Isles', 'Panthers'), None)

    # 4. A REAL total for each sport still parses.
    for sport, line in (('NCAAB', 142.5), ('NBA', 228.5), ('NHL', 6.5),
                        ('NFL', 40.5), ('NCAAF', 52.5), ('MLB', 8.5)):
        got = parse_pick(f'Pick: Under {line} tonight.', sport, 'H', 'A')
        ck(f'real {sport} total', (got or {}).get('pick_line'), line)
        ck(f'real {sport} side', (got or {}).get('pick_side'), 'UNDER')

    # 5. Cross-sport in the other direction: a basketball number on ice.
    ck('basketball total refused on NHL',
       parse_pick('Pick: Over 142.5 tonight.', 'NHL', 'H', 'A'), None)

    # 6. A sport with no total market refuses totals outright, and an
    #    unknown sport cannot inherit a band.
    ck('UFC has no band', total_in_band('UFC', 2.5), False)
    ck('unknown sport has no band', total_in_band('CRICKET', 142.5), False)
    ck('UFC total refused',
       parse_pick('Pick: Over 2.5 rounds.', 'UFC', 'H', 'A'), None)

    # 7. Band edges, stated against the constants themselves.
    for sport, (lo, hi) in TOTAL_LINE_BAND.items():
        ck(f'{sport} lo in', total_in_band(sport, lo), True)
        ck(f'{sport} hi in', total_in_band(sport, hi), True)
        ck(f'{sport} below out', total_in_band(sport, lo - 0.5), False)
        ck(f'{sport} above out', total_in_band(sport, hi + 0.5), False)
    ck('None is not a band hit', total_in_band('NCAAB', None), False)

    # 8. A priced spread still parses, and keeps its sign.
    got = parse_pick('Pick: Take Kansas -3.5 (-110) Get $60 worth.',
                     'NCAAB', 'Kansas', 'Duke')
    ck('spread surface', (got or {}).get('surface'), 'rl')
    ck('spread side', (got or {}).get('pick_side'), 'HOME')
    ck('spread line', (got or {}).get('pick_line'), -3.5)

    # 9. A team matching NEITHER side is dropped, never defaulted to
    #    AWAY the way the MLB original did.
    ck('unmatched team dropped',
       parse_pick('Pick: Take Gonzaga Get $60 worth.', 'NCAAB',
                  'Kansas', 'Duke'), None)

    # 10. _article_body cuts at the EARLIEST marker and leaves a page
    #     with no marker whole.
    ck('cut at earliest marker',
       _article_body('body More Free Picks x Additional Resources y'),
       'body ')
    ck('no marker keeps all', _article_body('body only'), 'body only')

    # 11. No Pick: marker at all → None, not a crash.
    ck('no pick marker', parse_pick('Preview with no pick.', 'NBA',
                                    'H', 'A'), None)

    for f in fails:
        print('FAIL', f)
    print(f"docsports self-test: {'PASS' if not fails else 'FAIL'} "
          f"({len(fails)} failure(s))")
    return 1 if fails else 0


if __name__ == '__main__':
    import sys
    if '--self-test' in sys.argv:
        raise SystemExit(_self_test())
    print(__doc__)
