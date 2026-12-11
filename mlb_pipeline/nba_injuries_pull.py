"""NBA injury puller — ESPN /nba/injuries page (2026-08-25).

Populates nba_injuries table from ESPN's server-rendered injury report.
Schema: (team_abbrev, player_name, status, reason, updated_at) — the
unique constraint includes updated_at so every scrape appends a fresh
row (history preserved). The NBAInjuriesCard queries `.order updated_at
desc .limit 20` per team so latest state is what users see.

Status normalization → matches app query filter:
    Day-To-Day       → GTD
    Out              → OUT
    Doubtful         → DOUBTFUL
    Questionable     → QUESTIONABLE
    Probable         → PROBABLE

Cadence (add to nba_pipeline.yml):
    Daily 4pm ET (post-morning injury reports)
    Additional 30min before tipoff on gameday (later, if needed)

Usage:
    python nba_injuries_pull.py          # scrape all teams
    python nba_injuries_pull.py --dry-run
"""
import argparse
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

import requests
from bs4 import BeautifulSoup


SB = os.environ['SUPABASE_URL']
SB_KEY = os.environ['SUPABASE_KEY']
H_WRITE = {'apikey': SB_KEY, 'Authorization': f'Bearer {SB_KEY}',
           'Content-Type': 'application/json', 'Prefer': 'return=minimal'}

#: ══ 2026-12-11 · www.espn.com IS NOT REACHABLE FROM CI ══════════════════
#: nba_injuries_pull failed rc=1 on EVERY nba_pipeline run from 12-01 to
#: 12-11 -- 12 of 12 -- always `ESPN returned HTTP 202`, and always on all
#: four attempts of the retry added on 11-21. That retry was the right fix
#: for the wrong cause: a 202 that never clears in 21s of backoff, every run
#: for eleven days, is not a cold edge cache.
#:
#: Measured 12-11: this exact URL with this exact User-Agent returns 200 and
#: 431KB from Andy's machine, while CI gets 202 forever. ESPN's edge answers
#: datacenter ranges (GitHub's runners are Azure) differently from consumer
#: ones. Nothing about the UA, the headers or the backoff can fix that, and
#: dressing the client up as a browser to get around it is not something we
#: do.
#:
#: The fix is the endpoint. Every other ESPN caller in this repo -- 40-odd of
#: them, all green in CI -- reads a JSON api.espn.com host, not the consumer
#: site. Injuries has one too. Verified against the HTML parser on the same
#: live slate: JSON 90 rows / 28 teams, HTML 86 / 27, overlap 86, HTML-only
#: ZERO -- a strict superset, and it catches four the table missed
#: (Kuzma MIL, McBride NYK, Larsson MIA, Morales ORL).
#:
#: HTML stays as a fallback rather than being deleted: it works from a
#: consumer IP, so it is still the better source when someone runs this by
#: hand, and keeping it means one dead endpoint cannot take the puller down
#: again.
ESPN_JSON_URL = ('https://site.web.api.espn.com/apis/site/v2'
                 '/sports/basketball/nba/injuries')
ESPN_URL = 'https://www.espn.com/nba/injuries'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Sweat Locker aggregator)'}


# Full ESPN team name → abbrev used in nba_game_context.home_abbrev.
TEAM_ABBREV: dict[str, str] = {
    'Atlanta Hawks': 'ATL',
    'Boston Celtics': 'BOS',
    'Brooklyn Nets': 'BKN',
    'Charlotte Hornets': 'CHA',
    'Chicago Bulls': 'CHI',
    'Cleveland Cavaliers': 'CLE',
    'Dallas Mavericks': 'DAL',
    'Denver Nuggets': 'DEN',
    'Detroit Pistons': 'DET',
    'Golden State Warriors': 'GSW',
    'Houston Rockets': 'HOU',
    'Indiana Pacers': 'IND',
    'LA Clippers': 'LAC',
    'Los Angeles Clippers': 'LAC',
    'Los Angeles Lakers': 'LAL',
    'Memphis Grizzlies': 'MEM',
    'Miami Heat': 'MIA',
    'Milwaukee Bucks': 'MIL',
    'Minnesota Timberwolves': 'MIN',
    'New Orleans Pelicans': 'NOP',
    'New York Knicks': 'NYK',
    'Oklahoma City Thunder': 'OKC',
    'Orlando Magic': 'ORL',
    'Philadelphia 76ers': 'PHI',
    'Phoenix Suns': 'PHX',
    'Portland Trail Blazers': 'POR',
    'Sacramento Kings': 'SAC',
    'San Antonio Spurs': 'SAS',
    'Toronto Raptors': 'TOR',
    'Utah Jazz': 'UTA',
    'Washington Wizards': 'WAS',
}

# ESPN status → nba_injuries.status
STATUS_MAP = {
    'day-to-day':   'GTD',
    'day to day':   'GTD',
    'gtd':          'GTD',
    'out':          'OUT',
    'doubtful':     'DOUBTFUL',
    'questionable': 'QUESTIONABLE',
    'probable':     'PROBABLE',
}


def _norm_status(s: str) -> Optional[str]:
    if not s:
        return None
    key = s.strip().lower()
    return STATUS_MAP.get(key)


def _clean_reason(comment: str) -> Optional[str]:
    """ESPN comments are long ('Jul 18: Gueye underwent surgery Tuesday to
    repair a fractured left foot...'). Extract the body part / injury type
    for a compact stored value.

    == 2026-10-22 - NO MATCH MUST RETURN NOTHING, NOT A HEADLINE ==
    This used to fall back to `c[:60]`, storing the first 60 characters of
    an ESPN news item as if it were an injury. On Andy's CLE @ PHI card that
    rendered, under INJURIES:

        [G] Cam Whitmore - Aug 19: Whitmore was traded to Cleveland on
                           Wednesday, Shams
        [O] Dominick Barlow - Oct 19: Barlow will miss at least the next
                              two weeks of acti

    A trade is not an injury, and the second is cut mid-word because 60
    characters lands there. Measured: 91 of 434 rows (21%) held a blurb
    rather than a reason.

    An unparseable reason is now NULL. The card renders nothing, which is
    honest, rather than a truncated headline, which is wrong AND looks
    broken. `status` already carries the part that matters (OUT vs GTD).
    """
    if not comment:
        return None
    c = comment.strip()
    #: ESPN prefixes most comments with a short date ("Oct 19: ...").
    #: It is never part of the reason and it crowds out the match.
    c = re.sub(r'^[A-Z][a-z]{2}\s+\d{1,2}:\s*', '', c)
    # Common body parts / conditions ESPN mentions — keep it terse.
    body = re.search(r'\b(knee|ankle|hamstring|calf|shoulder|foot|hand|wrist|'
                     r'back|hip|elbow|thumb|finger|toe|neck|groin|'
                     r'concussion|illness|personal|rest|surgery|achilles|'
                     r'quad|thigh|abdominal|oblique|forearm)\b',
                     c, re.IGNORECASE)
    if body:
        return body.group(1).lower()
    #: A short clean phrase is a usable reason; a sentence is a news item.
    #: The cut is by WORD COUNT, never characters, so nothing can be
    #: truncated mid-word again.
    if c and len(c.split()) <= 3 and len(c) <= 24:
        return c.lower()
    return None


# ══ 2026-11-05 · A FAILURE REASON ON STDOUT IS INVISIBLE TO THE PIPELINE ══
# This script failed rc=1 on all three NBA Pipeline Daily runs on 2026-11-05
# (19:54, 20:40, 23:37) and every workflow_heartbeat row recorded
# `stderr_tail: ""`, so the database knew it had failed and nothing about why.
#
# run_step.sh captures STDERR only, deliberately: the note in that file
# explains that piping stdout flips Python to block buffering and merges the
# streams across ~100 steps. That reasoning is sound for a traceback, which
# goes to stderr by itself. It is wrong for a script like this one, which
# catches its own errors and reports them in prose with print() -- so the one
# line that says WHICH of the four failure modes happened was the one line
# never collected.
#
# Four modes, indistinguishable in the DB until now: fetch raised, ESPN
# returned non-200, 0 rows parsed (layout change), rows parsed but none
# persisted. The 0-second duration points at one of the first two, but
# pointing is not knowing. [[feedback_green_step_that_writes_nothing]] is the
# sibling: a step that fails silently and one that succeeds silently are the
# same bug seen from opposite sides.
def _fail(msg: str) -> None:
    """Report a failure on BOTH streams: stdout for the human reading the
    workflow log, stderr so run_step.sh puts it in workflow_heartbeat."""
    print(f'  *** FAILED: {msg} ***')
    print(f'nba_injuries_pull: {msg}', file=sys.stderr)


# ══ 2026-11-21 · A 202 MEANS "COME BACK", AND ONE SHOT NEVER DID ══
# nba_injuries_pull failed 9 times since 11-14, twice today, always the same
# way:
#
#   nba_injuries_pull: ESPN returned HTTP 202
#   nba_injuries_pull: no HTML from ESPN — nothing written
#
# 202 Accepted is not a refusal. ESPN's edge answers it while the page is
# still being produced, and the body carries no table — so the single GET
# below treated a "not ready yet" as a hard failure and wrote nothing. Cost,
# measured: nba_injuries' newest updated_at was 2026-11-20T00:38Z when this
# was written, 44 hours stale, with NBA games on the card that night. The
# same table went SEVEN DAYS stale on 10-14 for a different reason, which is
# how it earned the loud failure path above.
#
# So: retry the codes that mean "not now" (202, 429, 5xx) with backoff, and
# only then fail. A 403/404 is a refusal or a moved page and is NOT retried —
# hammering it would not help and would look like abuse.
#
# RETRY_CODES deliberately excludes 200: a 200 with an unparseable body is a
# different defect, and parse_injuries + the write-count guard already own it
# ([[feedback_green_step_that_writes_nothing]]).
RETRY_CODES = (202, 429, 500, 502, 503, 504)
FETCH_TRIES = 4
FETCH_BACKOFF = 3.0            # 3s, 6s, 12s — ~21s of waiting at worst


def fetch_html(tries: int = FETCH_TRIES) -> Optional[str]:
    import time
    last = None
    for attempt in range(1, tries + 1):
        try:
            r = requests.get(ESPN_URL, headers=HEADERS, timeout=20)
        except Exception as e:
            last = f'fetch failed: {e}'
            print(f'  · attempt {attempt}/{tries}: {last}')
        else:
            if r.status_code == 200:
                if attempt > 1:
                    print(f'  · recovered on attempt {attempt}/{tries}')
                return r.text
            last = f'ESPN returned HTTP {r.status_code}'
            print(f'  · attempt {attempt}/{tries}: {last}')
            if r.status_code not in RETRY_CODES:
                break          # a refusal, not a "not ready" — stop early
        if attempt < tries:
            time.sleep(FETCH_BACKOFF * (2 ** (attempt - 1)))
    _fail(last or 'no response from ESPN')
    return None


def fetch_json(tries: int = FETCH_TRIES) -> Optional[dict]:
    """The primary source. Same retry policy as fetch_html."""
    import time
    last = None
    for attempt in range(1, tries + 1):
        try:
            r = requests.get(ESPN_JSON_URL, headers=HEADERS, timeout=20)
        except Exception as e:
            last = f'fetch failed: {e}'
            print(f'  · json attempt {attempt}/{tries}: {last}')
        else:
            if r.status_code == 200:
                if attempt > 1:
                    print(f'  · json recovered on attempt {attempt}/{tries}')
                try:
                    return r.json()
                except Exception as e:
                    last = f'json parse failed: {e}'
                    print(f'  · json attempt {attempt}/{tries}: {last}')
                    break
            last = f'ESPN json returned HTTP {r.status_code}'
            print(f'  · json attempt {attempt}/{tries}: {last}')
            if r.status_code not in RETRY_CODES:
                break
        if attempt < tries:
            time.sleep(FETCH_BACKOFF * (2 ** (attempt - 1)))
    print(f'  · json source unavailable ({last}) — trying the HTML page')
    return None


def parse_injuries_json(payload: dict) -> list[dict]:
    """Rows from the JSON feed, identical in shape to parse_injuries().

    Team abbrev is NOT in this payload (`abbreviation` is null on every
    team), so it resolves through the same TEAM_ABBREV map the HTML parser
    uses -- one name space, not two. An unmapped team is reported and
    skipped rather than guessed at: a wrong abbrev would file a player
    under another club.

    `shortComment` is preferred over `longComment` because _clean_reason is
    looking for a body part and the long form is a news paragraph. Statuses
    outside STATUS_MAP are dropped by _norm_status, which is why a
    'Suspension' row does not become an injury.
    """
    rows: list[dict] = []
    unmapped: set[str] = set()
    for team in (payload.get('injuries') or []):
        name = (team.get('displayName') or '').strip()
        abbr = TEAM_ABBREV.get(name)
        if not abbr:
            if name:
                unmapped.add(name)
            continue
        for item in (team.get('injuries') or []):
            status = _norm_status(item.get('status') or '')
            player = ((item.get('athlete') or {}).get('displayName') or '').strip()
            if not status or not player:
                continue
            rows.append({
                'team_abbrev': abbr,
                'player_name': player,
                'status': status,
                'reason': _clean_reason(item.get('shortComment')
                                        or item.get('longComment') or ''),
            })
    if unmapped:
        print(f'  ! unmapped team names (skipped): {sorted(unmapped)}')
    return rows


def parse_injuries(html: str) -> list[dict]:
    """Extract per-player rows tagged by team_abbrev.
    ESPN groups by team header (full name) → table of players."""
    soup = BeautifulSoup(html, 'html.parser')
    rows: list[dict] = []

    # ESPN structures each team section with a header + a Table__title
    # element containing the team name, followed by a Table with player rows.
    # Selector matches multiple possible ESPN layouts we've seen.
    for section in soup.select('.Table__Title, .injuries__teamHeader, section.injuries'):
        # Team name is text inside the section header; walk parent to find
        # the associated Table.
        team_name = None
        # Try the section text itself first
        text_candidates = [section.get_text(strip=True)] if section else []
        # Try nested title spans as fallback
        for t in text_candidates:
            for name in TEAM_ABBREV:
                if name in t:
                    team_name = name
                    break
            if team_name:
                break
        if not team_name:
            continue
        abbr = TEAM_ABBREV[team_name]
        # Find the associated Table — walk up to the section container, then
        # find the next Table__TR rows.
        container = section.find_parent() or section
        table = container.find('table') or container.find_next('table')
        if not table:
            continue
        for tr in table.select('tr'):
            cells = [td.get_text(' ', strip=True) for td in tr.find_all(['td', 'th'])]
            if len(cells) < 4:
                continue
            # Skip header rows (contain 'NAME' / 'POS' / 'STATUS' etc.)
            if cells[0].strip().lower() in ('name', ''):
                continue
            player_name = cells[0].strip()
            # cells[1] = POS, cells[2] = EST RETURN, cells[3] = STATUS, cells[4] = COMMENT
            status_raw = cells[3] if len(cells) > 3 else ''
            comment    = cells[4] if len(cells) > 4 else ''
            status = _norm_status(status_raw)
            if not status or not player_name:
                continue
            rows.append({
                'team_abbrev': abbr,
                'player_name': player_name,
                'status': status,
                'reason': _clean_reason(comment),
            })

    # ESPN sometimes renders each team as its own top-level container
    # (no shared section wrapper). Fallback: walk every table with
    # injury-like cells and try to associate via nearest preceding header.
    if not rows:
        for team_name, abbr in TEAM_ABBREV.items():
            # Find any node that's just the team name
            for node in soup.find_all(string=team_name):
                container = node.find_parent()
                if not container:
                    continue
                table = container.find_next('table')
                if not table:
                    continue
                for tr in table.select('tr'):
                    cells = [td.get_text(' ', strip=True) for td in tr.find_all(['td', 'th'])]
                    if len(cells) < 4:
                        continue
                    if cells[0].strip().lower() in ('name', ''):
                        continue
                    status = _norm_status(cells[3] if len(cells) > 3 else '')
                    if not status:
                        continue
                    rows.append({
                        'team_abbrev': abbr,
                        'player_name': cells[0].strip(),
                        'status': status,
                        'reason': _clean_reason(cells[4] if len(cells) > 4 else ''),
                    })
                break  # first matching header is enough per team

    # De-dupe by (team_abbrev, player_name) — same player might appear in
    # multiple table selectors above; keep first occurrence.
    seen = set()
    dedup = []
    for r in rows:
        k = (r['team_abbrev'], r['player_name'])
        if k in seen:
            continue
        seen.add(k)
        dedup.append(r)
    return dedup


def upsert_batch(rows: list, dry_run: bool = False) -> int:
    if not rows:
        return 0
    if dry_run:
        for r in rows[:8]:
            print(f'  [DRY] {r["team_abbrev"]} · {r["player_name"]:24s} · '
                  f'{r["status"]:12s} · {r.get("reason") or ""}')
        print(f'  [DRY] ({len(rows)} total)')
        return len(rows)
    # nba_injuries unique constraint is (team_abbrev, player_name, updated_at)
    # with updated_at defaulting to NOW(). Every scrape appends fresh rows;
    # dedupe is downstream via .order updated_at desc.
    written = 0
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        r = requests.post(
            f'{SB}/rest/v1/nba_injuries',
            headers=H_WRITE, json=chunk, timeout=45,
        )
        if r.status_code in (200, 201, 204):
            written += len(chunk)
        else:
            print(f'  ⚠ batch {i}-{i+len(chunk)}: {r.status_code} — {r.text[:200]}')
    return written


def run(dry_run: bool = False) -> int:
    """Returns a process exit code: 0 wrote rows, 1 wrote nothing.

    ══ 2026-10-21 · THIS EXITED 0 HAVING WRITTEN NOTHING ══
    nba_injuries went SEVEN DAYS stale — newest updated_at 2026-10-14 while
    nba_pipeline ran every day in between — and nothing anywhere said so. The
    card kept rendering the 10-13/10-14 rows, which is why a user on 10-21 was
    reading "won't play in Thursday's PRESEASON game" under a regular-season
    matchup.

    Two reasons it was invisible, both fixed here:
      * every early return above was a bare `return`, so a failed fetch or a
        changed ESPN layout exited 0 and looked identical to success
      * the workflow step runs this with `continue-on-error: true` and NOT
        through run_step.sh, so a failure writes no step_failed heartbeat
        either — it is invisible in telemetry as well as in the log

    Same shape as B107 (NCAAF weather, five weeks dark). A scraper that cannot
    fail loudly will eventually go quiet and nobody will know.
    """
    print('== NBA injuries pull (ESPN) ==')
    # 2026-12-11: JSON first, HTML second. CI can only reach the JSON host;
    # a consumer IP can reach both. Either one producing rows is a success,
    # and we only fail when BOTH are empty -- so the failure message has to
    # say which source was tried, or this is back to four indistinguishable
    # modes (see the _fail note above).
    rows: list[dict] = []
    source = None
    payload = fetch_json()
    if payload:
        rows = parse_injuries_json(payload)
        source = 'json'
        print(f'  {len(rows)} injury rows parsed from the JSON feed')
        if not rows:
            print('  ! JSON feed carried no usable rows — trying the HTML page')
    if not rows:
        html = fetch_html()
        if html:
            rows = parse_injuries(html)
            source = 'html'
            print(f'  {len(rows)} injury rows parsed from the HTML page')
    if not rows:
        _fail('no rows from EITHER source (json + html) — endpoint or layout '
              'change, nothing written')
        return 1
    print(f'  source: {source}')
    written = upsert_batch(rows, dry_run=dry_run)
    print(f'\nSummary: {written}/{len(rows)} rows persisted')
    if not written:
        _fail('parsed rows but persisted none')
        return 1
    return 0


def _self_test() -> int:
    """Offline checks on the JSON mapping.

    A changed feed shape is exactly how this broke, so the shape is asserted
    rather than trusted. No network: a self-test that needs ESPN up cannot
    run in the one situation it is for.
    """
    fixture = {'injuries': [
        {'displayName': 'Atlanta Hawks', 'injuries': [
            {'status': 'Out', 'athlete': {'displayName': 'Mouhamed Gueye'},
             'shortComment': 'Gueye (foot) is continuing to progress.'},
            {'status': 'Day-To-Day', 'athlete': {'displayName': 'CJ McCollum'},
             'shortComment': 'Dec 11: McCollum is dealing with a calf strain.'},
            {'status': 'Suspension', 'athlete': {'displayName': 'Banned Guy'},
             'shortComment': 'suspended two games'},
            {'status': 'Out', 'athlete': {'displayName': ''},
             'shortComment': 'nameless row'},
        ]},
        {'displayName': 'Not A Real Team', 'injuries': [
            {'status': 'Out', 'athlete': {'displayName': 'Nobody'},
             'shortComment': 'knee'}]},
    ]}
    rows = parse_injuries_json(fixture)
    cases = []
    cases.append(('3 mapped statuses minus suspension minus nameless = 2',
                  len(rows) == 2))
    cases.append(('team name resolves to abbrev',
                  all(r['team_abbrev'] == 'ATL' for r in rows)))
    cases.append(('Out -> OUT', rows[0]['status'] == 'OUT'))
    cases.append(('Day-To-Day -> GTD', rows[1]['status'] == 'GTD'))
    cases.append(('body part extracted from shortComment',
                  rows[0]['reason'] == 'foot'))
    cases.append(('leading date stripped before matching',
                  rows[1]['reason'] == 'calf'))
    cases.append(('a Suspension is not an injury',
                  'Banned Guy' not in [r['player_name'] for r in rows]))
    cases.append(('an unmapped team is skipped, never guessed',
                  'Nobody' not in [r['player_name'] for r in rows]))
    cases.append(('empty payload yields no rows',
                  parse_injuries_json({}) == []))
    cases.append(('row shape matches the HTML parser exactly',
                  all(set(r) == {'team_abbrev', 'player_name', 'status',
                                 'reason'} for r in rows)))
    cases.append(('a news paragraph with no body part is NULL, not a blurb',
                  _clean_reason('Gueye was traded to Cleveland on Wednesday, '
                                'sources tell ESPN.') is None))
    bad = 0
    for name, ok in cases:
        print(f'  {"ok  " if ok else "FAIL"} {name}')
        bad += (not ok)
    print(f'\n{"PASS" if not bad else "FAIL"}: {len(cases)-bad}/{len(cases)} '
          'json mapping cases')
    return 1 if bad else 0


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--self-test', action='store_true',
                   help='offline checks on the JSON mapping; no network')
    args = p.parse_args()
    if args.self_test:
        sys.exit(_self_test())
    # 2026-10-21: propagate the code. Changing run() to return one and
    # leaving this as a bare call would have made the whole 'fail loudly'
    # change inert - the script would still have exited 0 on a no-op.
    sys.exit(run(dry_run=args.dry_run))
