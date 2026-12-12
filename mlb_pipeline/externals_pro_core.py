"""Shared external-pick puller core for the pro leagues (NBA, NHL).

Andy 2026-09-21: "I want to work on getting nhl and nba models good to
go — externals, money flow, all things populated in game card."

There were no NBA or NHL external pullers at all. The shared fetcher
modules were already parameterised for both and their docstrings even
name `pull_externals_{nba,nhl}.py` as expected callers — the pullers
themselves were simply never written.

Rather than fork the 729-line NCAAB puller twice, the scaffolding lives
here once and each sport supplies a small config. NBA and NHL are a good
pair for this: both are 30-32 team leagues on a daily cadence, so they
share slate shape, matching rules and cron pattern.

Three sources work out of the box because their generic modules take a
league slug:
    oddscrowd      -> money flow (money% / bets% / divergence)
    scoresandodds  -> consensus
    pickdawgz      -> free handicapper picks

oddscrowd is the one that matters most for the ask: it is where the
money-flow numbers come from, and NBA context has no oddscrowd_snapshot
column populated today.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ.get('SUPABASE_URL')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ.get('SUPABASE_KEY'))
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json'}

#: Dimers' per-league URL slug. A sport absent here is SKIPPED with a printed
#: reason rather than guessed at — a wrong slug renders someone else's league
#: and the regex would happily emit picks for the wrong games.
DIMERS_SLUG = {
    'NHL': 'nhl', 'NBA': 'nba', 'MLB': 'mlb',
    'NCAAF': 'cfb', 'NFL': 'nfl', 'NCAAB': 'cbb',
}

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass


@dataclass
class ExternalPick:
    game_id: str
    sport: str
    game_date: str
    source: str
    surface: str
    pick_side: Optional[str] = None
    pick_line: Optional[float] = None
    odds_american: Optional[int] = None
    confidence: Optional[str] = None
    raw_text: Optional[str] = None
    source_url: Optional[str] = None
    fade_flag: Optional[str] = None


def _et_now() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=4)


def today_et() -> str:
    return _et_now().strftime('%Y-%m-%d')


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ['git', 'rev-parse', '--short', 'HEAD'],
            cwd=os.path.dirname(__file__) or '.',
            stderr=subprocess.DEVNULL).decode().strip()
    except Exception:
        return 'unknown'


# ══ 2026-09-25 · COLUMN NAMES WERE WRONG, AND THE ERRORS WERE SWALLOWED ══
# Three of the fields written below did not exist on external_pull_log:
#     git_sha       -> agent_version
#     picks_written -> picks_pulled
#     error_text    -> error_message
# PostgREST rejects the whole insert on one unknown column (42703), the bare
# `except: pass` turned that into a None pull_id, and complete_pull_log then
# returns immediately on a None id. Net effect: SportPuller — which is the
# ONLY puller for NHL and NBA — has never written a single external_pull_log
# row. NFL/NCAAF/MLB were unaffected because their pullers log inline.
#
# That is why watchdog_external_sources reports "0 pull attempts" for NHL: it
# reads external_pull_log, so it was structurally blind to both sports. A
# broken source on the Oct 8 opener would have looked exactly like a healthy
# offseason one.
#
# The excepts now report instead of passing silently. A logging failure still
# must not abort a pull — but it must not be invisible either.
def start_pull_log(source: str, sport: str, triggered_by: str) -> Optional[str]:
    """Insert a 'running' row and return its pull_id UUID.

    ══ 2026-10-07 · THIS RETURNED THE WRONG ID COLUMN ══
    `external_pull_log` carries TWO identifiers — `id`, an integer primary
    key, and `pull_id`, a uuid. This returned `.get('id')`, the integer, and
    write_picks then stamped it into `external_picks.pull_id`, which is a
    UUID column:

        picks write 400: invalid input syntax for type uuid: "11830"

    It stayed invisible because the only caller is the shared SportPuller
    (NHL / NBA), whose oddscrowd fetch was returning ZERO picks — so
    write_picks short-circuited on the empty list and the bad id was never
    sent. Fixing the oddscrowd slug today made NHL return 20 picks and the
    latent bug fired on the first real write. A pull that writes nothing
    cannot reveal a broken write.

    pull_externals_mlb.py had it right all along: generate the uuid, insert
    it, return it. Matching that so the two agree.
    """
    pull_id = str(uuid.uuid4())
    try:
        r = requests.post(
            f'{SB}/rest/v1/external_pull_log',
            headers={**H_WRITE, 'Prefer': 'return=representation'},
            json={'pull_id': pull_id,
                  'source': source, 'sport': sport,
                  'scheduled_at': _et_now().isoformat(),
                  'started_at': _et_now().isoformat(),
                  'status': 'running', 'triggered_by': triggered_by,
                  'agent_version': _git_sha()}, timeout=15)
        if r.status_code in (200, 201) and r.json():
            return pull_id
        print(f'  ⚠ pull_log insert -> {r.status_code}: {(r.text or "")[:160]}')
    except Exception as e:
        print(f'  ⚠ pull_log insert failed: {e}')
    return None


def complete_pull_log(pull_id, status, picks=0, games=0, err=None, ms=None,
                      notes=None):
    if not pull_id:
        return
    # 2026-11-17 - A 0-PICK RUN FROM A SOURCE THAT WAS ALIVE IS DARK.
    # Every row in this table said 'success' (586 of 586 since 11-10)
    # while oddscrowd pulled 0 picks on 61 of 66 runs. One decision,
    # five callers - see pull_status.py.
    try:
        import pull_status as _ps
        status, notes = _ps.effective_status(
            pull_id, status, picks, notes)
    except Exception:
        pass
    body = {'status': status, 'completed_at': _et_now().isoformat(),
            'picks_pulled': picks, 'games_covered': games}
    if err:
        body['error_message'] = str(err)[:500]
    # 2026-11-16: `status` can only be success/failed/running (CHECK
    # constraint), so a source that fetched fine and EXTRACTED NOTHING has
    # no status to wear -- it is logged 'success' like a good run. `notes`
    # is where that distinction goes, because it is queryable:
    #   external_pull_log?notes=ilike.*ZERO-EXTRACTION*
    if notes:
        body['notes'] = str(notes)[:500]
    if ms is not None:
        body['duration_ms'] = ms
    try:
        # filters on pull_id (uuid) now that start_pull_log returns that
        r = requests.patch(f'{SB}/rest/v1/external_pull_log?pull_id=eq.{pull_id}',
                           headers={**H_WRITE, 'Prefer': 'return=minimal'},
                           json=body, timeout=15)
        if r.status_code not in (200, 204):
            print(f'  ⚠ pull_log update -> {r.status_code}: {(r.text or "")[:160]}')
    except Exception as e:
        print(f'  ⚠ pull_log update failed: {e}')


def write_picks(picks: list, pull_id) -> int:
    if not picks:
        return 0
    payload = []
    for p in picks:
        d = asdict(p) if not isinstance(p, dict) else dict(p)
        d['pull_id'] = pull_id
        payload.append(d)
    try:
        r = requests.post(
            f'{SB}/rest/v1/external_picks'
            f'?on_conflict=source,game_id,surface,game_date,pick_side',
            headers={**H_WRITE,
                     'Prefer': 'resolution=merge-duplicates,return=minimal'},
            json=payload, timeout=25)
        if r.status_code not in (200, 201, 204):
            # 2026-11-10: was [:160], which cut the message off exactly
            # before the CONSTRAINT NAME -- the only part that says what the
            # row violated. `cbs` has written 0 rows ever on every sport and
            # this print is the entire diagnostic
            # (feedback_read_step_failures_from_the_db: print it in full).
            print(f'  ⚠ picks write {r.status_code}: {r.text[:1200]}')
            return 0
        return len(payload)
    except Exception as e:
        print(f'  ⚠ picks write exception: {e}')
        return 0


def _norm(s: str) -> str:
    return re.sub(r'[^a-z0-9 ]', '', str(s or '').lower()).strip()


def team_side(hint: str, home: str, away: str) -> Optional[str]:
    """Which side `hint` names, or None when ambiguous.

    Exactness first. NBA and NHL both carry same-city pairs that a naive
    substring match gets wrong — Rangers/Islanders, Lakers/Clippers,
    Kings (LA NHL) vs Kings (Sacramento NBA within their own league) —
    so a hint that fits BOTH sides is refused rather than guessed. Same
    rule as externals_pickdawgz._side_for, which exists because 'Iowa'
    once matched 'Northern Iowa' and cost a real grade.
    """
    t, h, a = _norm(hint), _norm(home), _norm(away)
    if not t:
        return None
    if t == h and t != a:
        return 'HOME'
    if t == a and t != h:
        return 'AWAY'
    ch, ca = bool(h) and h in t, bool(a) and a in t
    if ch and not ca:
        return 'HOME'
    if ca and not ch:
        return 'AWAY'
    sh, sa = bool(h) and t in h, bool(a) and t in a
    if sh and not sa:
        return 'HOME'
    if sa and not sh:
        return 'AWAY'
    hw = h.split()[-1] if h else ''
    aw = a.split()[-1] if a else ''
    nh = bool(hw) and re.search(rf'\b{re.escape(hw)}\b', t) is not None
    na = bool(aw) and re.search(rf'\b{re.escape(aw)}\b', t) is not None
    if nh and not na:
        return 'HOME'
    if na and not nh:
        return 'AWAY'
    return None


class SportPuller:
    """One pro league's external pull."""

    def __init__(self, sport: str, ctx_table: str, results_table: str,
                 oddscrowd_sport_slug: str, league_slug: str,
                 horizon_days: int = 2):
        self.sport = sport.upper()
        self.ctx_table = ctx_table
        self.results_table = results_table
        self.oddscrowd_sport_slug = oddscrowd_sport_slug
        self.league_slug = league_slug
        self.horizon_days = horizon_days

    # ── slate ────────────────────────────────────────────────────────
    def load_slate(self, game_date: str) -> list:
        """Upcoming games in a forward window. Context first (carries the
        model row), results table as fallback before context is built."""
        hi = (datetime.fromisoformat(game_date)
              + timedelta(days=self.horizon_days)).date().isoformat()
        for tbl in (self.ctx_table, self.results_table):
            # A dict cannot carry two `game_date` keys — the second
            # silently overwrites the first, leaving only the upper bound
            # and returning the oldest 1000 rows in the table. Use a list
            # of tuples so BOTH bounds reach PostgREST.
            # 2026-10-22: was an explicit four-column list. Widened to *
            # so the slate carries whatever ABBREVIATION columns the sport
            # has (nba_game_context home_abbrev, nhl_game_context
            # home_team_abbrev, ...). find_game_id prefers those over name
            # matching - see the note there. Naming the abbrev columns
            # explicitly would 400 on any sport that lacks them and take the
            # WHOLE slate down with it, which is the failure mode this
            # codebase keeps rediscovering; * cannot miss a column.
            params = [('select', '*'),
                      ('game_date', f'gte.{game_date}'),
                      ('game_date', f'lte.{hi}'),
                      ('order', 'game_date.asc'),
                      ('limit', '500')]
            try:
                r = requests.get(f'{SB}/rest/v1/{tbl}', params=params,
                                 headers=H_READ, timeout=20)
            except requests.RequestException:
                continue
            if r.status_code == 200 and r.json():
                return r.json()
        return []

    def find_game_id(self, slate: list, home_hint: str, away_hint: str):
        """Both sides must resolve to the SAME game and to EXACTLY ONE game.

        Returning the first match is not good enough here. A hint like
        "New York" is unambiguous *within* Rangers-vs-Boston — the other
        side is Boston — but the slate can hold Rangers AND Islanders on
        the same night, so first-match silently attaches the pick to
        whichever game happens to be ordered first. Same for a Lakers /
        Clippers night. Collect every candidate and refuse unless exactly
        one survives; a wrong attribution is worse than no pick.
        """
        # ══ 2026-10-22 · AN ABBREVIATION IS NOT A SUBSTRING ══
        # team_side resolves a hint against the full team NAME, which works
        # for "CLE" in "Cleveland Cavaliers" and fails silently for a great
        # many codes:
        #
        #     OKC  not in  oklahoma city thunder
        #     GSW  not in  golden state warriors
        #     NYK  not in  new york knicks
        #     SAS  not in  san antonio spurs
        #     LAL  not in  los angeles lakers
        #
        # Caught when CBS — which publishes abbreviations only — matched
        # CLE @ PHI and missed DEN @ OKC on the very same two-game slate.
        # Every abbreviation-publishing source has been losing these rows,
        # and losing them as "no match" rather than as an error.
        #
        # So abbreviations are matched FIRST and EXACTLY, from the sport's
        # own column, rather than through a lookup table we would have to
        # maintain. Name matching stays as the fallback for sources that
        # publish names, so nothing that resolved before stops resolving.
        def _abb(g, side):
            for k in (f'{side}_abbrev', f'{side}_team_abbrev',
                      f'{side}_team_abbreviation'):
                v = g.get(k)
                if v:
                    return str(v).strip().upper()
            return None

        hh = str(home_hint or '').strip().upper()
        ah = str(away_hint or '').strip().upper()
        exact = [g['game_id'] for g in slate
                 if _abb(g, 'home') == hh and _abb(g, 'away') == ah
                 and _abb(g, 'home') is not None]
        if len(exact) == 1:
            return exact[0]

        hits = []
        for g in slate:
            h, a = g.get('home_team'), g.get('away_team')
            if team_side(home_hint, h, a) == 'HOME' and \
               team_side(away_hint, h, a) == 'AWAY':
                hits.append(g['game_id'])
        return hits[0] if len(hits) == 1 else None

    # ── fetchers (all three are shared generics) ─────────────────────
    def fetch_oddscrowd(self, slate, game_date):
        from externals_oddscrowd import fetch_oddscrowd_generic
        dicts, status = fetch_oddscrowd_generic(
            sport_url_slug=self.oddscrowd_sport_slug,
            league_slug=self.league_slug, sport_code=self.sport,
            game_date=game_date, slate=slate,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint))
        return [ExternalPick(**{k: d.get(k) for k in
                                ('game_id', 'sport', 'game_date', 'source',
                                 'surface', 'pick_side', 'pick_line',
                                 'odds_american', 'confidence', 'raw_text',
                                 'source_url', 'fade_flag')})
                for d in dicts], status

    def fetch_scoresandodds(self, slate, game_date):
        from externals_scoresandodds import fetch_scoresandodds_generic
        dicts, status = fetch_scoresandodds_generic(
            league_slug=self.league_slug, sport_code=self.sport,
            game_date=game_date, slate=slate,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint))
        return [ExternalPick(**{k: d.get(k) for k in
                                ('game_id', 'sport', 'game_date', 'source',
                                 'surface', 'pick_side', 'pick_line',
                                 'odds_american', 'confidence', 'raw_text',
                                 'source_url', 'fade_flag')})
                for d in dicts], status

    def fetch_pickdawgz(self, slate, game_date):
        from externals_pickdawgz import fetch_pickdawgz_generic
        return fetch_pickdawgz_generic(
            sport=self.sport, game_date=game_date, slate=slate,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint),
            make_pick_fn=ExternalPick)

    def fetch_covers(self, slate, game_date):
        """Covers.com public consensus — a FADE signal, not a follow.

        ══ 2026-10-09 · NHL/NBA HAD THREE SOURCES, MLB HAD THIRTEEN ══
        Measured across 12,528 external_picks rows:
            MLB    13 sources   9,293 rows
            NCAAF   8 sources   1,939
            NFL     8 sources   1,101
            NHL     3 sources     132
            NBA     0 sources       0   <- season opens 2026-10-21
        pull_externals_nhl.py and pull_externals_nba.py are thin wrappers
        around this class, and this class offered exactly three fetchers —
        so NHL/NBA could never have more than three sources no matter how
        often they ran. Nothing was failing; the coverage was never built.

        That matters NOW rather than eventually: MLB carries 13 of our 14
        sources and 74% of all external rows, and MLB is down to ONE upcoming
        game row with a 2026-11-05 season end. The externals stack is built
        for the sport that is finishing.

        covers is wired first because externals_covers.fetch_covers_generic
        was ALREADY sport-parameterised — the only thing stopping NHL/NBA was
        a three-entry LEAGUE_SLUG map, and a sport missing from it returns
        ([], 200): a silent empty rather than an error. Verified against the
        live site before wiring (nhl 10 rows, nba 2, mlb 4, nfl 56).
        """
        from externals_covers import fetch_covers_generic
        year = int(str(game_date)[:4]) if str(game_date)[:4].isdigit() \
            else _et_now().year
        return fetch_covers_generic(
            sport=self.sport, slate=slate, year=year,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint),
            make_pick_fn=ExternalPick)

    def fetch_sbr(self, slate, game_date):
        """SportsBookReview consensus — the cheapest win available here.

        ══ 2026-10-10 · B72, continuing the covers wiring above ══
        externals_consensus.fetch_sbr was ALREADY sport-parameterised and
        SBR_URLS ALREADY carried NHL and NBA entries:

            'NBA': .../betting-odds/nba-basketball/consensus/
            'NHL': .../betting-odds/nhl-hockey/consensus/

        So this needed ZERO scraping work — only a line in this registry.
        It had simply never been called for NHL/NBA because this class did
        not offer it.

        Worth doing first of the remaining four because sbr is the BEST
        PERFORMER of the sources NHL/NBA were missing: 56.8% on n=750 graded
        picks when it was wired into NCAAF for B44. No Playwright needed
        either — it reads the Next.js SSR JSON, so it cannot be taken out by
        a headless-browser failure the way dimers/action/pickswise can.

        Note the market differs by sport: SBR publishes the consensus on the
        SPREAD for football and on the MONEYLINE for baseball. The shared
        emit gates handle that without a branch, so whichever market carries
        the lean is what gets emitted.
        """
        from externals_consensus import fetch_sbr as _sbr
        dicts, status = _sbr(
            slate, game_date,
            lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint),
            sport=self.sport)
        picks = []
        for d in (dicts or []):
            picks.append(ExternalPick(
                game_id=d['game_id'], sport=self.sport, game_date=game_date,
                source=d['source'], surface=d['surface'],
                pick_side=d['pick_side'], confidence=d.get('confidence'),
                raw_text=d.get('raw_text'), source_url=d.get('source_url'),
                fade_flag=d.get('fade_flag')))
        return picks, status

    def fetch_dimers(self, slate, game_date):
        """Dimers win-probability model picks.

        2026-10-10 · B72. The NCAAF and MLB copies of this fetcher differ
        ONLY in the URL slug and the sport label — the chunk regex and the
        game matching are already generic — so it is extracted here rather
        than copied a third time.

        VERIFIED AGAINST THE LIVE SITE before wiring, because a regex written
        for one sport's team names is exactly the kind of thing that silently
        returns zero:
            nhl  17,226 chars · 10 regex matches · 10 valid wp pairs
                 (Blue Jackets 47.3 / Blues 52.7, Hurricanes 67.6 /
                  Blackhawks 32.3, Predators 40.7 / Senators 59.3)
            cfb  20,664 chars ·  5 matches ·  5 valid
            nba  13,546 chars ·  0 matches ·  0 valid

        NBA's zero is the SEASON, not the parser: the league opens
        2026-10-21 and the schedule page carries no game blocks yet. That
        must be re-verified once games appear rather than assumed — which is
        why DIMERS_SLUG has an nba entry ready and the no-match path returns
        ([], 200) as a silent empty instead of an error.
        """
        slug = DIMERS_SLUG.get(self.sport)
        if not slug:
            print(f'  dimers: no slug for {self.sport} — skip')
            return [], 200
        from externals_dimers import fetch_dimers_generic
        return fetch_dimers_generic(
            sport=self.sport, slug=slug, slate=slate, game_date=game_date,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint),
            make_pick_fn=ExternalPick)

    def fetchers(self) -> dict:
        return {'oddscrowd': self.fetch_oddscrowd,
                'scoresandodds': self.fetch_scoresandodds,
                'pickdawgz': self.fetch_pickdawgz,
                'covers': self.fetch_covers,
                'sbr': self.fetch_sbr,
                'dimers': self.fetch_dimers,
                'cbs': self.fetch_cbs,
                'docsports': self.fetch_docsports}

    def fetch_docsports(self, slate, game_date):
        """Doc's Sports free picks.

        ══ 2026-11-30 · BASEBALL-ONLY FOR NO REASON ════════════════════
        Andy: "they should be wired for all sports since they are
        available for all sports."

        A working fetcher lived inside pull_externals_mlb.py with the
        league hardcoded to /free-picks/baseball/. Doc's publishes every
        sport we cover off one URL space, verified live:

            MLB baseball · NBA nba · NCAAB ncaa-college-basketball
            NFL nfl · NHL nhl-hockey · NCAAF football · UFC ufc

        Registered for every sport the same way cbs is: a sport missing
        from LEAGUE_SLUG returns ([], 0) and is skipped, so adding it here
        cannot break one it does not cover.

        Like cbs this is requests + BeautifulSoup, not browser-driven, so
        it cannot fail the way the four NBA sources did when playwright
        was absent ([[feedback_a_writer_in_no_workflow]]).
        """
        from externals_docsports import fetch_docsports_generic
        return fetch_docsports_generic(
            sport=self.sport, slate=slate, game_date=game_date,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint),
            make_pick_fn=ExternalPick)

    def fetch_cbs(self, slate, game_date):
        """CBS Sports expert picks.

        ══ 2026-10-22 · ANDY ASKED FOR IT AND IT IS THE CHEAP KIND ══
        "CBS does this for every sport
        https://www.cbssports.com/nba/expert-picks/"

        True for every sport — the path is /{league}/expert-picks/ and only
        the slug changes — and the page is SERVER-RENDERED. Verified before
        writing the scraper: 498KB of HTML, no __NEXT_DATA__, no
        window.__INITIAL, and "CLE +2.5" sitting in the raw markup.

        That matters more than it sounds. The four NBA sources that produced
        nothing for a month were the browser-driven ones, failing because
        nba_pipeline never installed playwright. A requests + BeautifulSoup
        source cannot fail that way, so this is the first NBA source added
        since the opener that does not depend on a browser being present.

        Registered for EVERY sport rather than NBA alone: the page exists
        for all six and a sport missing from LEAGUE_SLUG returns ([], 200),
        so adding it here cannot break a sport it does not cover.
        """
        from externals_cbs import fetch_cbs_generic
        return fetch_cbs_generic(
            sport=self.sport, slate=slate, game_date=game_date,
            find_game_id_fn=lambda s, home_hint, away_hint:
                self.find_game_id(s, home_hint, away_hint),
            make_pick_fn=ExternalPick)

    # ── run ──────────────────────────────────────────────────────────
    def run(self, game_date: Optional[str] = None, sources=None,
            triggered_by: str = 'manual', dry_run: bool = False) -> int:
        gd = game_date or today_et()
        slate = self.load_slate(gd)
        print(f'=== {self.sport} external pull · {gd} · {triggered_by} ===')
        print(f'  slate: {len(slate)} games in a {self.horizon_days}d window')
        if not slate:
            print(f'  no {self.sport} games — nothing to pull '
                  f'(preseason or off-day, not an error)')
            return 0
        chosen = sources or list(self.fetchers().keys())
        total = 0
        ok = fail = zero = 0
        for name in chosen:
            fn = self.fetchers().get(name)
            if not fn:
                print(f'  ⚠ unknown source {name}')
                continue
            pull_id = None if dry_run else start_pull_log(name, self.sport, triggered_by)
            t0 = _et_now()
            try:
                # Clear first: a diagnosis left behind by source N would
                # otherwise be reported against source N+1, which is the
                # same class of error as the invented cause below.
                try:
                    from externals_diagnosis import clear as _cleardiag
                    _cleardiag()
                except Exception:
                    pass
                picks, status = fn(slate, gd)
            except Exception as e:
                fail += 1
                print(f'  ✗ {name}: {type(e).__name__}: {e}')
                complete_pull_log(pull_id, 'failed', err=e)
                continue
            ms = int((_et_now() - t0).total_seconds() * 1000)
            games = len({p.game_id for p in picks})
            if dry_run:
                print(f'  [DRY] {name}: {len(picks)} picks / {games} games ({ms}ms)')
                total += len(picks)
                ok += 1
                continue
            n = write_picks(picks, pull_id)
            # 2026-09-25: was 'ok' / 'partial'. external_pull_log has a CHECK
            # constraint permitting only success / failed / running, so every
            # completion PATCH was rejected with 23514 and each row stayed
            # 'running' forever. Paired with the wrong column names above,
            # this is why SportPuller sports never appeared in the watchdog.
            # A non-200 fetch is 'failed', not a softer word the table would
            # reject — the constraint is the contract.
            # == 2026-11-16 - AN HTTP 200 IS A TRANSPORT FACT, NOT AN
            # EXTRACTION FACT ==========================================
            # oddscrowd fetched 200 OK on every run for six days and
            # returned ZERO picks each time, because the site removed the
            # Bets/Money split block the parser anchors on. Status came
            # only from the HTTP code, so all six days logged 'success'
            # and the biggest external source in the book went dark in
            # silence. A parse that yields nothing from a slate that HAS
            # games is the signature of a layout change -- recorded now.
            # == 2026-12-01 - THE ALARM WAS RIGHT, THE CAUSE WAS INVENTED ==
            # This note used to end "the page likely changed shape or
            # dropped the data" on EVERY 0-pick run. dimers NBA wore that
            # sentence for 22 consecutive runs while the page rendered and
            # parsed cleanly the same day, so the only record anyone would
            # read named the wrong thing for a week. The caller cannot know
            # which stage died; the fetcher can, and now says so through
            # externals_diagnosis. Absent a diagnosis the note states the
            # measured fact and stops there, rather than guessing
            # ([[feedback_state_the_cause_only_after_measuring]]).
            try:
                from externals_diagnosis import take_diagnosis as _takediag
                _diag = _takediag()
            except Exception:
                _diag = None
            zero_note = None
            # 2026-12-11: a DELIBERATELY RETIRED source is dormant, not
            # dark. The four module pullers each carry their own
            # _DELIBERATE_STUBS set; this path had no equivalent, so the
            # oddscrowd retirement still printed "Treat as DARK" on every
            # NBA and NHL run. One decision, read from the one place that
            # holds it, rather than a sixth copy of the list
            # ([[feedback_fix_every_writer_to_the_table]]).
            try:
                from pull_status import RETIRED_SOURCES as _retired
            except Exception:
                _retired = ()
            if name in _retired:
                complete_pull_log(pull_id, 'success', picks=n, games=games,
                                  ms=ms,
                                  notes='RETIRED: deliberately not pulled')
                print(f'  - {name}: retired, not pulled ({ms}ms)')
                ok += 1
                continue
            if status == 200 and n == 0 and slate:
                zero_note = (f'ZERO-EXTRACTION: http 200 over {len(slate)} '
                             f'slate game(s) but 0 picks parsed'
                             + (f' :: {_diag}' if _diag
                                else ' - cause NOT measured; this source '
                                     'reports no per-stage diagnosis'))
                print(f'  !! {name}: ZERO-EXTRACTION - 200 OK across '
                      f'{len(slate)} slate game(s), 0 picks parsed. '
                      f'Treat as DARK, not as an empty slate.'
                      + (f'\n     cause: {_diag}' if _diag else ''))
                zero += 1
            elif _diag and status != 200:
                # A non-200 exit carries its reason too — the Chromium
                # unavailable path used to return 200 and be mislabelled.
                zero_note = _diag
            complete_pull_log(pull_id, 'success' if status == 200 else 'failed',
                              picks=n, games=games, ms=ms, notes=zero_note)
            print(f'  ✓ {name}: {n} picks / {games} games ({ms}ms)')
            total += n
            ok += 1
        print(f'\n=== Summary === sources ok/fail: {ok}/{fail} · picks: {total}'
              + (f' . ZERO-EXTRACTION sources: {zero}' if zero else ''))
        if zero:
            print(f'  !! {zero} source(s) returned 200 and parsed nothing. '
                  f'A dark source is not an off-day - run '
                  f'audit_external_source_coverage.py')
        return total
