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
            head = text[:12000]

            tot = _PICK_TOTAL.search(head)
            if tot:
                picks.append(make_pick_fn(
                    game_id=gid, sport=sport, game_date=game_date,
                    source='docsports', surface='total',
                    pick_side=tot.group(1).upper(),
                    pick_line=float(tot.group(2)),
                    raw_text=f"Doc's Sports: {tot.group(1).title()} "
                             f"{tot.group(2)}",
                    source_url=art_url))
                time.sleep(pace_secs)
                continue

            sp = _PICK_SPREAD.search(head)
            if sp:
                team, line, odds = (sp.group(1).strip(), float(sp.group(2)),
                                    int(sp.group(3)))
                side = _side_for(team, home_name, away_name)
                if side:
                    picks.append(make_pick_fn(
                        game_id=gid, sport=sport, game_date=game_date,
                        source='docsports', surface='rl', pick_side=side,
                        pick_line=line, odds_american=odds,
                        raw_text=f"Doc's Sports: {team} {line:+g} ({odds:+d})",
                        source_url=art_url))
                time.sleep(pace_secs)
                continue

            ml = _PICK_TEAM.search(head)
            if ml:
                team, odds = ml.group(1).strip(), int(ml.group(2))
                side = _side_for(team, home_name, away_name)
                if side:
                    picks.append(make_pick_fn(
                        game_id=gid, sport=sport, game_date=game_date,
                        source='docsports', surface='ml', pick_side=side,
                        odds_american=odds,
                        raw_text=f"Doc's Sports: {team} ML ({odds:+d})",
                        source_url=art_url))
                time.sleep(pace_secs)
                continue

            # Bare side, no price — the common free-tier shape.
            bare = _PICK_BARE.search(head)
            if bare:
                team = bare.group(1).strip()
                side = _side_for(team, home_name, away_name)
                if side:
                    picks.append(make_pick_fn(
                        game_id=gid, sport=sport, game_date=game_date,
                        source='docsports', surface='ml', pick_side=side,
                        raw_text=f"Doc's Sports: {team} (no price posted)",
                        source_url=art_url))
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
