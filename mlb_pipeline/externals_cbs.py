"""CBS Sports expert picks — shared fetcher for every sport.

ANDY 2026-10-22: "CBS does this for every sport
https://www.cbssports.com/nba/expert-picks/"

He is right that it is every sport: the path is /{league}/expert-picks/ and
only the league slug changes.

╔══ WHY THIS ONE IS CHEAP ══════════════════════════════════════════════════╗
The page is SERVER-RENDERED. Verified live before writing a line of this:
498KB of HTML with no __NEXT_DATA__, no window.__INITIAL, no ld+json, and
"CLE +2.5" sitting in the raw markup. So it needs requests and
BeautifulSoup, not Playwright — which matters, because the four NBA sources
that silently produced nothing for a month were the browser-driven ones.

Structure, confirmed against the live page:

    div.picks-table
      div.picks-tbody
        div.picks-tr
          div.picks-td            <- game info
            div.game-info-team    <- AWAY first
              span.team > a[href=".../nba/teams/CLE/cleveland-cavaliers/"]
              span.score
            div.game-info-team    <- HOME second (may carry .winner)
            div.game-info-options > div.current-status   "FINAL" / time
          div.picks-td            <- current odds (o237.5, -2.5)
          div.picks-td            <- expert picks
            div.BetButton-text    "CLE +2.5"  /  "u 237.5"  /  "PHI -2.5"

The team ABBREVIATION comes out of the href path segment rather than the
link text. Both happen to read "CLE" today, but the href is structural and
the text is a label, and a label is the thing that gets restyled.
╚═══════════════════════════════════════════════════════════════════════════╝

╔══ WHAT IT REFUSES TO DO ══════════════════════════════════════════════════╗
FINISHED GAMES ARE SKIPPED. The page leads with completed games — the first
row when this was written was CLE 106 @ PHI 114 FINAL. Storing a "pick" on a
settled game would manufacture a record nobody made before the result was
known, which is the one thing an external-picks table must never do.

A ROW WITH NO MATCHING SLATE GAME IS DROPPED, not guessed. Matching goes
through the caller's find_game_id_fn on team hints, the same path every
other source uses, so a CBS abbreviation that does not resolve is reported
rather than attached to whichever game looked close.
╚═══════════════════════════════════════════════════════════════════════════╝

Used via externals_pro_core.SportPuller.fetch_cbs, so NHL/NBA get it on the
same terms as MLB/NFL rather than through a per-sport copy that drifts.
"""
from __future__ import annotations

import re
from typing import Optional

import requests

BASE = 'https://www.cbssports.com'
UA = {'User-Agent': ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                     'AppleWebKit/537.36 (KHTML, like Gecko) '
                     'Chrome/120.0 Safari/537.36')}

#: CBS league slug per sport. Mirrors the site's own URL space.
LEAGUE_SLUG = {
    'NFL': 'nfl', 'NBA': 'nba', 'MLB': 'mlb', 'NHL': 'nhl',
    'NCAAF': 'college-football', 'NCAAB': 'college-basketball',
}

#: CBS serves the picks page under TWO different path shapes, and neither
#: one is universal. Measured live 2026-12-13, after Andy supplied
#: https://www.cbssports.com/nfl/picks/experts/ :
#:
#:     /<slug>/expert-picks/      college-basketball 30 rows · nba 6 ·
#:                                nhl 4 · mlb 0 (offseason)
#:                                college-football **404**
#:     /<slug>/picks/experts/     nfl 18 rows · college-football **14**
#:                                every other slug **404**
#:
#: So the two football properties live at /picks/experts/ and the rest at
#: /expert-picks/. NFL worked under the old single pattern ONLY because
#: CBS 301s /nfl/expert-picks/ -> /nfl/picks/experts/; college-football
#: has no such redirect, which is the whole reason cbs produced ZERO NCAAF
#: picks all season while the module blamed a between-seasons 404.
#:
#: Both are tried, preferred shape first, because a 404 on one shape is
#: exactly how this hid: a single hardcoded path cannot tell "this sport
#: moved" from "no page this week"
#: ([[feedback_a_dead_source_in_a_hardcoded_subset]]).
PICKS_PATHS = {
    'NFL':   ('picks/experts', 'expert-picks'),
    'NCAAF': ('picks/experts', 'expert-picks'),
}
#: Everything not named above: the older shape first.
PICKS_PATHS_DEFAULT = ('expert-picks', 'picks/experts')

#: A status that means the game is over. Anything here and the row is
#: skipped rather than stored.
_FINAL_MARKERS = ('final', 'postponed', 'canceled', 'cancelled')

#: "CLE +2.5" / "PHI -2.5" / "u 237.5" / "o 237.5" / "CLE ML"
_SPREAD_RE = re.compile(r'^([A-Z]{2,4})\s*([+-]\d+(?:\.\d+)?)$')
_TOTAL_RE = re.compile(r'^([ou])\s*(\d+(?:\.\d+)?)$', re.I)
_ML_RE = re.compile(r'^([A-Z]{2,4})\s*ML$', re.I)
_TEAM_HREF_RE = re.compile(r'/teams/([A-Za-z0-9]+)/')


#: The expert-picks GRID layout, used by NFL. Different template from
#: div.picks-tbody (NBA/NHL): one row per game, one column per expert.
_GRID_TABLE = 'TableExpertPicks'
_GRID_ROW = 'TableBase-bodyTr'
_GRID_CELL = 'TableBase-bodyTd'
_GRID_PICK = 'TableExpertPicks-pick'
_GRID_MATCHUP = 'GameMatchup'
_GRID_TEAM = 'GameMatchup-team'
_GRID_ABBR = 'GameMatchup-teamAbbr'
_GRID_STATUS = 'GameMatchup-gameStatus--status'

#: "CLE -4.5" possibly followed by UI chrome ("Remove").
_GRID_PICK_RE = re.compile(r'^([A-Z]{2,4})\s*([+-]\d+(?:\.\d+)?)')


def home_away(side: str, home: str, away: str) -> Optional[str]:
    """A team code -> HOME / AWAY, or None when it matches neither.

    ══ 2026-12-11 · cbs WAS THE ONLY SOURCE NOT USING HOME/AWAY ═══════
    `pick_side` held the team CODE ('MIN', 'BOS'), while all fourteen
    other sources store 'HOME' or 'AWAY'. `resolve_externals` grades a
    side with `if side == 'HOME' ... elif side == 'AWAY' ... else
    return invalid_pick_side_ml`, so EVERY cbs side pick fell through
    and was never graded: 0 of 409 ml+rl rows carry a result, against
    413 of 418 totals, which grade on OVER/UNDER and so never cared
    about the convention. The resolver note was not persisted either,
    so 409 rows sat ungraded with nothing saying why
    ([[feedback_one_column_two_side_conventions]]).

    Returns None rather than guessing, so a code that matches neither
    team drops the row instead of attributing it to a side.
    """
    s = (side or '').upper().strip()
    h = (home or '').upper().strip()
    a = (away or '').upper().strip()
    if not s:
        return None
    if s == h and s != a:
        return 'HOME'
    if s == a and s != h:
        return 'AWAY'
    return None


def _abbrev_from_team_div(div) -> Optional[str]:
    """Team code from the href path, falling back to the link text."""
    a = div.find('a', href=True)
    if a:
        m = _TEAM_HREF_RE.search(a['href'])
        if m:
            return m.group(1).upper()
        if a.get_text(strip=True):
            return a.get_text(strip=True).upper()
    span = div.find('span', class_='team')
    return span.get_text(strip=True).upper() if span else None


def fetch_cbs_generic(sport: str, slate: list, game_date: str,
                      find_game_id_fn, make_pick_fn) -> tuple:
    """Return (picks, http_status).

    find_game_id_fn(slate, home_hint=..., away_hint=...) -> game_id | None
    make_pick_fn(**kwargs) -> the caller's ExternalPick
    """
    from bs4 import BeautifulSoup

    slug = LEAGUE_SLUG.get(str(sport).upper())
    if not slug:
        # A sport we have not mapped returns an empty success, matching
        # covers' behaviour, so an unmapped sport is not an error.
        return [], 200
    paths = PICKS_PATHS.get(str(sport).upper(), PICKS_PATHS_DEFAULT)
    r = None
    url = ''
    tried = []
    for _pat in paths:
        url = f'{BASE}/{slug}/{_pat}/'
        try:
            r = requests.get(url, headers=UA, timeout=20)
        except requests.RequestException as e:
            print(f'  cbs {sport}: fetch failed {type(e).__name__}: {e}')
            return [], 0
        tried.append(f'{_pat}={r.status_code}')
        if r.status_code == 200:
            break
    if r is None or r.status_code != 200:
        # Say it, and say WHICH shapes were tried. A bare `return` made a
        # moved page indistinguishable from a quiet day
        # ([[feedback_a_row_is_not_a_read]]), and naming only one path made
        # it look like the sport had no page when it had simply moved.
        print(f'  cbs {sport}: no picks page — tried {", ".join(tried)}')
        return [], (r.status_code if r is not None else 0)
    if len(tried) > 1:
        # The preferred shape 404'd and the alternate served. Worth a line:
        # it means CBS moved this sport's page and the map is now stale.
        print(f'  cbs {sport}: served from the ALTERNATE path shape '
              f'({url}) — tried {", ".join(tried)}; update PICKS_PATHS')

    soup = BeautifulSoup(r.text, 'html.parser')
    body = soup.find('div', class_='picks-tbody')
    if not body:
        # CBS serves TWO templates. NBA and NHL use div.picks-tbody, one
        # consensus row per game. NFL uses an expert GRID -- one row per
        # game, seven expert columns -- and this function used to give up
        # on it, which is why cbs had 0 NFL rows while the page carried
        # 15 games (WHY 2026-12-11 in _parse_expert_grid).
        grid = soup.find(class_=_GRID_TABLE)
        if grid is not None:
            return _parse_expert_grid(grid, sport, slate, game_date,
                                      find_game_id_fn, make_pick_fn, url)
        # Loud, not silent: a layout change here must not look like a
        # quiet day with no picks.
        print(f'  cbs {sport}: neither div.picks-tbody nor .{_GRID_TABLE} '
              f'— layout changed?')
        return [], 200

    picks, skipped_final, unmatched, unattributable = [], 0, 0, 0
    for tr in body.find_all('div', class_='picks-tr'):
        teams = tr.find_all('div', class_='game-info-team')
        if len(teams) < 2:
            continue
        away = _abbrev_from_team_div(teams[0])
        home = _abbrev_from_team_div(teams[1])
        if not away or not home:
            continue

        status_div = tr.find('div', class_='current-status')
        status = (status_div.get_text(' ', strip=True).lower()
                  if status_div else '')
        if any(m in status for m in _FINAL_MARKERS):
            skipped_final += 1
            continue

        gid = find_game_id_fn(slate, home_hint=home, away_hint=away)
        if not gid:
            unmatched += 1
            continue

        for btn in tr.find_all('div', class_='BetButton-text'):
            txt = ' '.join(btn.get_text(' ', strip=True).split())
            if not txt:
                continue
            side = line = None
            surface = None
            m = _SPREAD_RE.match(txt)
            if m:
                # == 2026-11-10 . TWO BUGS MADE cbs WRITE NOTHING, EVER ==
                #
                # `cbs` had 0 rows in external_picks across every sport for
                # its whole life, while reporting "8 picks" and then
                # "0 picks" with a tick. Both halves are here.
                #
                # (1) THE SURFACE NAME. This emitted 'spread', and
                # external_picks has a CHECK constraint, ext_picks_surface_ck,
                # that admits ml / total / rl / prop. Every one of the other
                # 14 sources writes a handicap as 'rl' -- oddscrowd 738,
                # scoresandodds 175, pickswise 105 -- and cbs was the only
                # one using a word the table rejects. One bad row 400s the
                # WHOLE batch, so the valid picks beside it died too: the NBA
                # row named in the error was `NY -15.5`, a perfectly good
                # spread.
                #
                # (2) A MONEYLINE PRICE WAS BECOMING A HANDICAP. CBS renders
                # a moneyline button as "MIN -124" -- the team and the PRICE,
                # with no "ML" anywhere -- and _ML_RE requires a literal
                # 'ML' suffix, so the spread pattern matched first and
                # produced `surface=rl, line=-124.0`. A puck line is only
                # ever +/-1.5. Fixing (1) alone would have turned a rejected
                # row into a PUBLISHED fake number, which is worse than the
                # rejection (feedback_consensus_line_must_be_posted: a fake
                # line makes a fake price).
                #
                # The two are separable by shape, not vocabulary
                # (feedback_parse_a_pick_by_shape_not_vocabulary). American
                # odds never fall between -100 and +100, and no sport we
                # cover has a handicap at 100 points, so |n| >= 100 is
                # exactly the moneyline domain and the boundary is exact.
                # A fractional number is always a handicap: there is no
                # American price of -15.5.
                _n = float(m.group(2))
                if abs(_n) >= 100 and '.' not in m.group(2):
                    side, line, surface = m.group(1).upper(), None, 'ml'
                else:
                    side, line, surface = m.group(1).upper(), _n, 'rl'
            if side is None:
                m = _TOTAL_RE.match(txt)
                if m:
                    side = 'OVER' if m.group(1).lower() == 'o' else 'UNDER'
                    line, surface = float(m.group(2)), 'total'
            if side is None:
                m = _ML_RE.match(txt)
                if m:
                    side, surface = m.group(1).upper(), 'ml'
            if side is None:
                continue        # a button we do not understand is not a pick
            # A side must be HOME/AWAY or the grader cannot read it
            # (see home_away). OVER/UNDER passes through untouched.
            if surface in ('ml', 'rl'):
                resolved = home_away(side, home, away)
                if not resolved:
                    unattributable += 1
                    continue
                side = resolved
            picks.append(make_pick_fn(
                game_id=gid, sport=str(sport).upper(), game_date=game_date,
                source='cbs', surface=surface, pick_side=side,
                pick_line=line, raw_text=txt, source_url=url))

    print(f'  cbs {sport}: {len(picks)} picks · skipped {skipped_final} '
          f'finished · {unmatched} row(s) matched no slate game'
          + (f' · {unattributable} side(s) matched neither team'
             if unattributable else ''))
    return picks, 200


def grid_consensus(expert_picks: list, home: str, away: str):
    """Majority side across the expert columns, or None.

    `expert_picks` is the raw cell text per expert, e.g.
    ["CLE -4.5 Remove", "ATL +4.5 Remove", ...].

    Returns (pick_side, pick_line, n_for, n_against) with pick_side in
    HOME/AWAY and pick_line signed from THAT side's perspective, which
    is how the existing cbs rl rows read ("UTA +8.5").

    None when nothing parses, when no code matches either team, or on a
    dead tie -- a tie is not a consensus, and inventing one would make a
    pick the page does not carry
    ([[feedback_market_agreement_is_not_accuracy]]).
    """
    tally: dict = {}
    for raw in expert_picks:
        txt = ' '.join((raw or '').split())
        m = _GRID_PICK_RE.match(txt)
        if not m:
            continue
        ha = home_away(m.group(1), home, away)
        if not ha:
            continue
        tally.setdefault(ha, []).append(float(m.group(2)))
    if not tally:
        return None
    ranked = sorted(tally.items(), key=lambda kv: -len(kv[1]))
    if len(ranked) > 1 and len(ranked[0][1]) == len(ranked[1][1]):
        return None                                   # tie, not consensus
    side, lines = ranked[0]
    n_for = len(lines)
    n_against = sum(len(v) for k, v in tally.items() if k != side)
    # Every expert on a side quotes the same number; take the mode-ish
    # first rather than averaging, so the stored line is one the page
    # actually printed.
    return side, lines[0], n_for, n_against


def _parse_expert_grid(grid, sport, slate, game_date, find_game_id_fn,
                       make_pick_fn, url, surface: str = 'rl',
                       keep_final: bool = False):
    """CBS's expert-GRID template -> one consensus pick per game.

    ══ 2026-12-11 · cbs HAD 0 NFL ROWS ON A 15-GAME PAGE ══════════════
    Andy: "Pick dawgz, doc sports, cbs, and other picks should be
    flowing for all sports thats the standard."

    `fetch_cbs_generic` looked for div.picks-tbody and gave up when it
    was absent, printing "layout changed?". It had not changed: CBS
    simply serves a DIFFERENT template per sport, verified live --

        NBA    picks-tbody present,  8 rows
        NHL    picks-tbody present, 13 rows
        NFL    picks-tbody ABSENT,  TableExpertPicks with 15 games
        NCAAB  page shell only, no rows today (works when populated)
        NCAAF  404 on every expert-picks path (no page this week)

    so NFL needed a parser, not a retry. The grid gives seven experts
    per game; this stores their CONSENSUS as one row, which fits the
    (source, game_id, surface, game_date, pick_side) unique key. Seven
    rows per game could not be stored under it anyway -- the two sides
    would collapse to two rows and the split would be lost.

    A game whose status is FINAL is skipped, as in the other template --
    UNLESS keep_final, which the week backfill sets because every game in
    a past week is final.

    == 2026-12-13 . THE SAME CELL IS A SPREAD OR A PRICE ==============
    `surface` is not cosmetic. CBS serves the grid under two market
    segments and the number in the cell means a DIFFERENT THING in each:

        against-the-spread/13/   KC -2.5    <- a handicap
        straight-up/13/          KC -117    <- a MONEYLINE PRICE

    `_GRID_PICK_RE` matches both happily, so reusing the spread path for
    straight-up would store -372 as `pick_line` and the row would read as
    a 372-point spread ([[feedback_a_label_is_not_a_market]]). On 'ml' the
    number goes to `odds_american` and `pick_line` is left None.
    """
    picks, skipped_final, unmatched, no_consensus = [], 0, 0, 0
    for tr in grid.find_all(class_=_GRID_ROW):
        matchup = tr.find(class_=_GRID_MATCHUP)
        if matchup is None:
            continue                       # the in-table ad row
        abbrs = []
        for t in matchup.find_all(class_=_GRID_TEAM):
            a = t.find(class_=_GRID_ABBR)
            abbrs.append(a.get_text(strip=True).upper() if a else None)
        if len(abbrs) < 2 or not all(abbrs[:2]):
            continue
        away, home = abbrs[0], abbrs[1]

        st = matchup.find(class_=_GRID_STATUS)
        status = (st.get_text(' ', strip=True).lower() if st else '')
        if (not keep_final) and any(m in status for m in _FINAL_MARKERS):
            skipped_final += 1
            continue

        gid = find_game_id_fn(slate, home_hint=home, away_hint=away)
        if not gid:
            unmatched += 1
            continue

        cells = []
        for td in tr.find_all(class_=_GRID_CELL):
            if td.find(class_=_GRID_MATCHUP):
                continue                   # the matchup column itself
            p = td.find(class_=_GRID_PICK)
            cells.append((p or td).get_text(' ', strip=True))
        con = grid_consensus(cells, home, away)
        if not con:
            no_consensus += 1
            continue
        side, num, n_for, n_against = con
        shown = home if side == 'HOME' else away
        if surface == 'ml':
            # The number is the PRICE, not a line. See the docstring.
            picks.append(make_pick_fn(
                game_id=gid, sport=str(sport).upper(), game_date=game_date,
                source='cbs', surface='ml', pick_side=side, pick_line=None,
                odds_american=int(round(num)),
                raw_text=f'CBS experts {n_for}-{n_against} {shown} '
                         f'ML {num:+g}', source_url=url))
        else:
            picks.append(make_pick_fn(
                game_id=gid, sport=str(sport).upper(), game_date=game_date,
                source='cbs', surface=surface, pick_side=side,
                pick_line=num,
                raw_text=f'CBS experts {n_for}-{n_against} {shown} '
                         f'{num:+g}', source_url=url))

    print(f'  cbs {sport}: {len(picks)} consensus {surface} picks from the '
          f'expert grid · skipped {skipped_final} finished · {unmatched} '
          f'matched no slate game · {no_consensus} without a majority')
    return picks, 200


#: CBS market segment -> our `surface`. The segment is a PATH component on
#: /<slug>/picks/experts/<segment>/<week>/ and it changes what the number
#: in each cell means (see _parse_expert_grid).
WEEK_MARKETS = {'against-the-spread': 'rl', 'straight-up': 'ml'}


def fetch_cbs_expert_week(sport: str, week: int, market: str, slate: list,
                          find_game_id_fn, make_pick_fn,
                          keep_final: bool = True) -> tuple:
    """One (sport, week, market) page of the CBS expert grid.

    == 2026-12-13 . THE WEEK TOGGLE IS A PATH SEGMENT ==================
    Andy: "Theress a toggle for each week as well."

    The live fetcher only ever reads the CURRENT week, so every prior week
    CBS still serves was left on the floor. The toggle is not a query
    param -- it is a <select name="category-select"> whose option values
    are literal paths:

        /nfl/picks/experts/against-the-spread/13/
        /college-football/picks/experts/straight-up/7/

    Weeks offered 2026-12-13: NFL 1-14 (current 14), NCAAF 1-16 (current
    16), each under both market segments. Week numbering matches our own
    `week` column exactly -- NFL 14 = 2026-12-10..12-14 and NCAAF 16 =
    12-15..12-21, which are the two CBS had selected.

    Only the two FOOTBALL properties carry a week toggle; the others are a
    daily board with no week dimension, so this is NFL/NCAAF only.
    """
    from bs4 import BeautifulSoup
    surface = WEEK_MARKETS.get(market)
    if not surface:
        raise ValueError(f'unknown CBS market segment {market!r}; '
                         f'expected one of {sorted(WEEK_MARKETS)}')
    slug = LEAGUE_SLUG.get(str(sport).upper())
    if not slug:
        return [], 200
    url = f'{BASE}/{slug}/picks/experts/{market}/{int(week)}/'
    try:
        r = requests.get(url, headers=UA, timeout=25)
    except requests.RequestException as e:
        print(f'  cbs {sport} wk{week} {market}: fetch failed '
              f'{type(e).__name__}: {e}')
        return [], 0
    if r.status_code != 200:
        print(f'  cbs {sport} wk{week} {market}: {url} -> {r.status_code}')
        return [], r.status_code
    soup = BeautifulSoup(r.text, 'html.parser')
    grid = soup.find(class_=_GRID_TABLE)
    if grid is None:
        print(f'  cbs {sport} wk{week} {market}: no .{_GRID_TABLE} on a 200')
        return [], 200
    return _parse_expert_grid(grid, sport, slate, '', find_game_id_fn,
                              make_pick_fn, url, surface=surface,
                              keep_final=keep_final)


def _self_test() -> int:
    """Offline cases built from the live pages on 2026-12-11."""
    fails = []

    def ck(name, got, want):
        if got != want:
            fails.append(f'{name}: got {got!r} want {want!r}')

    # ── home_away: the convention that stopped 409 rows grading ──
    ck('home code', home_away('CLE', 'CLE', 'ATL'), 'HOME')
    ck('away code', home_away('ATL', 'CLE', 'ATL'), 'AWAY')
    ck('lowercase in', home_away('cle', 'CLE', 'ATL'), 'HOME')
    # Neither team -> None, never a guess.
    ck('third team', home_away('MIN', 'CLE', 'ATL'), None)
    ck('empty', home_away('', 'CLE', 'ATL'), None)
    ck('none', home_away(None, 'CLE', 'ATL'), None)
    # Degenerate: the same code on both sides cannot be attributed.
    ck('both sides same', home_away('CLE', 'CLE', 'CLE'), None)

    # ── grid_consensus, verbatim cell text from the NFL page ──
    # ATL @ CLE: six experts CLE -4.5, one ATL +4.5.
    cle = ['CLE -4.5 Remove'] * 6 + ['ATL +4.5 Remove']
    ck('cle consensus', grid_consensus(cle, 'CLE', 'ATL'),
       ('HOME', -4.5, 6, 1))
    # DEN @ NYJ: four DEN -3, three NYJ +3 -> the AWAY side wins.
    nyj = ['DEN -3 Remove'] * 4 + ['NYJ +3 Remove'] * 3
    ck('den consensus', grid_consensus(nyj, 'NYJ', 'DEN'),
       ('AWAY', -3.0, 4, 3))
    # Unanimous.
    ck('unanimous', grid_consensus(['CHI -17 Remove'] * 7, 'MIA', 'CHI'),
       ('AWAY', -17.0, 7, 0))
    # A DEAD TIE is not a consensus.
    ck('tie refused',
       grid_consensus(['CLE -4.5'] * 3 + ['ATL +4.5'] * 3, 'CLE', 'ATL'),
       None)
    # Cells that parse to nothing.
    ck('empty cells', grid_consensus(['', '  ', None], 'CLE', 'ATL'), None)
    ck('no numbers', grid_consensus(['CLE ML', 'ATL'], 'CLE', 'ATL'), None)
    # A code for neither team is dropped, and the rest still counts.
    ck('foreign code ignored',
       grid_consensus(['CLE -4.5', 'XXX -4.5'], 'CLE', 'ATL'),
       ('HOME', -4.5, 1, 0))
    # The line keeps the sign the page printed, from the picked side.
    got = grid_consensus(['ATL +4.5'] * 5 + ['CLE -4.5'] * 2, 'CLE', 'ATL')
    ck('dog line stays positive', got, ('AWAY', 4.5, 5, 2))

    # ── the regex that reads a cell ──
    ck('trailing chrome stripped',
       _GRID_PICK_RE.match('CLE -4.5 Remove').groups(), ('CLE', '-4.5'))
    ck('integer line', _GRID_PICK_RE.match('CHI -17 Remove').groups(),
       ('CHI', '-17'))
    ck('no match on bare team', _GRID_PICK_RE.match('CLE Remove'), None)

    # ── the slug map must cover every sport we pull ──
    for sp in ('NFL', 'NBA', 'NHL', 'NCAAB', 'NCAAF', 'MLB'):
        ck(f'{sp} has a slug', bool(LEAGUE_SLUG.get(sp)), True)

    for f in fails:
        print('FAIL', f)
    print(f"cbs self-test: {'PASS' if not fails else 'FAIL'} "
          f"({len(fails)} failure(s))")
    return 1 if fails else 0


if __name__ == '__main__':
    import sys
    if '--self-test' in sys.argv:
        raise SystemExit(_self_test())
    print(__doc__)
