"""Shared OddsCrowd fetcher — sport-agnostic.

OddsCrowd.com exposes per-market money% + bets% + opener lines per game.
Money%/bets% divergence is a strong sharp-money signal — captured for every
sport as data-collection-only for now (NOT wired into any scorer). Future
work backtests "our model X + oddscrowd sharp side ≥N pp = win rate".

Callers (pull_externals_{mlb,nfl,ncaaf,ncaab,nba,nhl,ufc}.py) invoke
fetch_oddscrowd_generic() and wrap the returned dicts into their local
ExternalPick dataclass before writing.

URL structure (verified 7/28):
  List:   /games/upcoming/{sport_url_slug}?hide_leagues=1
  Detail: /games/{away-slug}-vs-{home-slug}-{league_slug}-{month}-{d}-{yyyy}/{id}/best-odds
  Title:  "Best Odds - {Away} at {Home} - {Month} {D} {YYYY} | OddsCrowd"

ID space is cross-sport monotonic — probing beyond the list-page range
picks up late-starting games the list truncates.
"""
import re
import time
from datetime import datetime as _dt
from urllib.parse import urljoin
from typing import Callable, Optional

import requests
from bs4 import BeautifulSoup


HEADERS = {'User-Agent': 'Mozilla/5.0 (Sweat Locker aggregator)'}


def _parse_american(tok: str):
    if not tok: return None
    t = tok.strip().replace('EVEN', '+100').replace('even', '+100')
    m = re.match(r'([+-]?\d{2,4})', t)
    if not m: return None
    v = int(m.group(1))
    return v if -900 <= v <= 900 else None


def _parse_line(tok: str):
    if not tok: return None
    m = re.match(r'([+-]?\d+(?:\.\d+)?)', tok.strip())
    if not m: return None
    try: return float(m.group(1))
    except ValueError: return None


def fetch_oddscrowd_generic(
    sport_url_slug: str,        # e.g. 'baseball', 'football', 'basketball', 'hockey', 'mma'
    league_slug: str,           # e.g. 'mlb', 'nfl', 'ncaaf', 'nba', 'ncaab', 'nhl', 'ufc'
    sport_code: str,            # e.g. 'MLB', 'NFL', 'NCAAF', ...
    game_date: str,             # YYYY-MM-DD
    slate: list,                # list of {game_id, home_team, away_team, ...}
    find_game_id_fn: Callable,  # takes (slate, home_hint, away_hint) -> game_id | None
    probe_forward: int = 20,    # how many IDs past the HIGHEST list-page ID to probe
    probe_back: int = 3,        # how many IDs before the LOWEST list-page ID to probe
    pace_secs: float = 0.3,
    budget_secs: float = 150.0, # hard wall-clock cap for the whole detail sweep
    lookahead_days: int = 1,    # how many days past game_date to accept.
                                # 1 = MLB's original today+tomorrow window;
                                # football passes 8 for a week-out slate.
) -> tuple[list, int]:
    """Return (list_of_pick_dicts, http_status).

    Each dict has keys:
      game_id, surface ('ml'|'rl'|'total'), pick_side ('HOME'|'AWAY'|'OVER'|'UNDER'),
      pick_line, odds_american, confidence, raw_text, source_url, fade_flag,
      money_pct, bets_pct, divergence_pp   (extras for downstream analytics)
    """
    # ══ 2026-12-08 · RETIRED — CLOUDFLARE MANAGED CHALLENGE ════════════
    # oddscrowd.com now serves a Cloudflare MANAGED challenge ("Just a
    # moment...", cType:'managed', interactive JS + cookie) on every path.
    # Measured 2026-12-11 with our own aggregator UA:
    #
    #     GET /robots.txt               403, challenge HTML
    #     GET /games/upcoming/ncaab     403, 5,263 bytes of challenge
    #
    # Even robots.txt is gated, so there is no stated crawl policy left to
    # honour — the site is refusing automated clients outright. Clearing
    # that gate would mean defeating an anti-bot control the operator put up
    # deliberately, which we do not do. So we stop asking rather than retry
    # 403s twenty times a day.
    #
    # external_pull_log shows the break cleanly: NCAAF 12-09T01:31 was the
    # first 403, and every run since across all six sports fails in 60-600ms
    # on the first request where a healthy run took 20-30s.
    #
    # NOT A BIG LOSS, measured rather than assumed. In its last healthy week
    # it returned 2-4 picks per run against 15-24 game slates, and it has
    # NEVER been the money-flow source the docs credited it as: of 33,469
    # line_snapshot rows stamped 'oddscrowd', 13,560 declare ScoresAndOdds
    # and ZERO declare OddsCrowd (see write_line_snapshot.seg_source).
    #
    # TO REVIVE: drop 'oddscrowd' from pull_status.RETIRED_SOURCES and from
    # each puller's _DELIBERATE_STUBS, and delete this guard. Everything
    # below is untouched and still correct for the pre-challenge markup.
    import pull_status as _ps
    if 'oddscrowd' in getattr(_ps, 'RETIRED_SOURCES', ()):
        print('  oddscrowd %s: RETIRED 2026-12-08 '
              '(Cloudflare managed challenge) - no request made'
              % sport_code)
        return [], 200

    # ══ 2026-10-07 · ?hide_leagues=1 SUPPRESSES THE WHOLE GAME LIST ══
    # Andy: "https://oddscrowd.com/games/upcoming/ncaaf this has all data and
    # there is an nfl tab too" — and he is right. I had concluded oddscrowd
    # football was dead on their side. It is not. Measured:
    #
    #     /games/upcoming/ncaaf                  10 best-odds links, all -ncaaf-
    #     /games/upcoming/ncaaf?hide_leagues=1    0 links
    #     /games/upcoming/nfl                    10 best-odds links, all -nfl-
    #     /games/upcoming/football               mixed NHL + NCAAF generic feed
    #
    # So the parameter we were appending is what emptied the page, and the
    # `football` slug was never the American-football listing — it is a
    # catch-all. NFL stopped producing 2026-09-20 and NCAAF 2026-09-26 while
    # MLB stayed healthy, which fits: baseball still returned one link with
    # the param, football returned none.
    #
    # Dropped the param and the callers now pass the LEAGUE slug.
    LIST_URL = f'https://oddscrowd.com/games/upcoming/{sport_url_slug}'
    landing = requests.get(LIST_URL, headers=HEADERS, timeout=15)
    if landing.status_code != 200:
        return [], landing.status_code

    # Date scoping — URL slug carries "-<league>-<month>-<d>-<yyyy>".
    # Late West Coast games (starts >= ~8pm ET / 00:00 UTC) get dated on
    # the NEXT day by OddsCrowd's slug — otherwise our scraper misses
    # SEA@LAD / SF@SD / BOS@ATH etc. Build slugs for today AND today+1
    # and accept either in the date-verification step below.
    from datetime import timedelta as _td
    parts = game_date.split('-')  # ['2026','07','28']
    year = parts[0]
    day = str(int(parts[2]))
    month_full = _dt.strptime(parts[1], '%m').strftime('%B').lower()  # 'july'
    date_slug = f'-{league_slug}-{month_full}-{day}-{year}'

    d1 = _dt.strptime(game_date, '%Y-%m-%d') + _td(days=1)
    year_next = str(d1.year)
    day_next = str(d1.day)
    month_next_full = d1.strftime('%B').lower()
    date_slug_next = f'-{league_slug}-{month_next_full}-{day_next}-{year_next}'

    # ══ 2026-10-07 · A WEEKLY SPORT AGAINST A DAILY-SPORT ASSUMPTION ══
    # accepted_dates was {today, tomorrow} — correct for MLB, which plays
    # every day, and the reason football produced nothing even once the
    # listing was fixed. Verified on CHI @ GB: the title regex matched, the
    # "Odds Comparison" anchor was present, and all three market regexes
    # matched with usable splits (ml Bears 76%/23% bets, 82%/17% money) — the
    # page was then DISCARDED because it is dated October 11 and the filter
    # only accepted the 7th and 8th.
    #
    # NFL and NCAAF slates sit up to a week out, and these pullers already ask
    # for a +/-7d slate, so the date window has to match the slate rather than
    # the calendar. `lookahead_days` defaults to 1 to keep MLB behaviour
    # byte-identical; the football callers pass 8.
    from datetime import timedelta as _td2
    _base = _dt.strptime(game_date, '%Y-%m-%d')
    accepted_dates = set()
    extra_slugs = []
    for _i in range(0, max(1, int(lookahead_days)) + 1):
        _d = _base + _td2(days=_i)
        _k = (_d.strftime('%B').lower(), str(_d.day), str(_d.year))
        accepted_dates.add(_k)
        # 2026-11-30: the redesigned <title> abbreviates the month
        # ("Nov 30, 2026" where it used to say "November 30 2026"), so the
        # date gate has to accept both spellings or every page is dropped
        # before it is parsed.
        accepted_dates.add((_d.strftime('%b').lower(), str(_d.day),
                            str(_d.year)))
        extra_slugs.append(f'-{league_slug}-{_k[0]}-{_k[1]}-{_k[2]}')

    # Discover known game URLs from list page for THIS sport + today OR
    # tomorrow's slug (covers late-night games slugged as tomorrow).
    _found = []
    for _sl in extra_slugs:
        _found += re.findall(
            rf'/games/[a-z0-9\-]+{re.escape(_sl)}/\d+/best-odds', landing.text)
    detail_paths = sorted(set(_found))

    # Broader per-sport URL discovery (catches leagues sharing a page, e.g. NFL+NCAAF on /football)
    broader = sorted(set(re.findall(
        r'/games/[a-z0-9\-]+/(\d+)/best-odds',
        landing.text,
    )))
    known_ids = set()
    if broader:
        try:
            known_ids = {int(x) for x in broader}
        except ValueError:
            pass

    # Probe a small band on EITHER SIDE of the known IDs — detail pages accept
    # any slug once the ID is known, so this catches games added after the list
    # page was rendered. Skip IDs already covered by canonical URLs (otherwise
    # the same game is scraped twice → duplicate rows in the batch upsert).
    #
    # 2026-09-21 HANG FIX. This used to walk `range(min-probe_back,
    # max+probe_forward)`, i.e. every integer BETWEEN the lowest and highest ID
    # on the page. probe_back=3/probe_forward=20 reads like "a few either
    # side", but the interior span is unbounded: measured on 09-21 the baseball
    # page carried 10 IDs spread over 5506843..5507216, so the loop issued 387
    # probe requests at 20s timeout + 0.3s pace. The pull ran 13.7 MINUTES and
    # returned 0 picks — on an NFL Sunday, from our largest external source,
    # which feeds the sharp-money FADE signal.
    #
    # The interior gaps are not missing games. Sports share a page (football =
    # NFL + NCAAF) and IDs are global across every sport and date, so the space
    # between two listed baseball games is other leagues' fixtures. 387 probes
    # yielded nothing, which is the expected result, not bad luck. Probe only
    # the two edge bands the parameters actually describe: 23 requests, not 387.
    probe_paths = []
    if known_ids:
        lo_id, hi_id = min(known_ids), max(known_ids)
        band = ([g for g in range(lo_id - probe_back, lo_id)]
                + [g for g in range(hi_id + 1, hi_id + probe_forward + 1)])
        for gid_int in band:
            if gid_int in known_ids:
                continue
            probe_paths.append(f'/games/probe-vs-probe-{league_slug}-{month_full}-{day}-{year}/{gid_int}/best-odds')

    all_paths = list(dict.fromkeys(detail_paths + probe_paths))
    if not all_paths:
        return [], 200

    # De-dupe safety: dict keyed by (game_id, surface) — last write wins per game×market.
    # Multiple URL paths mapping to the same game_id (e.g. slate has two rows for
    # a doubleheader) will otherwise emit duplicate picks that violate the
    # (source, game_id, surface, pick_side, game_date) unique constraint.
    picks_by_key = {}
    picks = []
    # 2026-09-21: hard wall-clock budget. Even with the probe range bounded,
    # a slow or hanging site must not be able to hold a pipeline step for
    # minutes — the 13.7-minute run is the reason this source went missing
    # for a whole day without anything reporting an error.
    _deadline = time.time() + budget_secs
    _want_gids = {g.get('game_id') for g in (slate or []) if g.get('game_id')}
    _errors = 0
    _fetched = 0
    _stopped_early = None
    for path in all_paths:
        if time.time() > _deadline:
            _stopped_early = 'budget'
            break
        # Every slate game already has a pick — nothing further to find.
        # Canonical list-page URLs are ordered first, so this normally
        # short-circuits the probe band entirely on a healthy day.
        if _want_gids and {k[0] for k in picks_by_key} >= _want_gids:
            _stopped_early = 'complete'
            break
        url = urljoin('https://oddscrowd.com', path)
        try:
            r = requests.get(url, headers=HEADERS, timeout=10)
            _fetched += 1
            if r.status_code != 200:
                continue

            # Verify sport + date via <title> tag.
            #
            # ══ 2026-11-30 · THE TITLE FORMAT CHANGED TOO ══════════════
            #   was:  <title>Best Odds - Montana at Arizona State -
            #                November 30 2026
            #   now:  <title>Montana vs Arizona State Best Odds -
            #                Nov 30, 2026
            # The old pattern matched ZERO of 33 live pages, so every one
            # was dropped here, before any parsing. That is why oddscrowd
            # reported "0 picks from 33 fetches" even after the listing
            # slug and the detail layout were both fixed -- three separate
            # breaks stacked on one feed, and each hid the next
            # ([[feedback_a_lens_can_be_dark_behind_a_404]]).
            #
            # Both forms are accepted; the new one is tried first because
            # it is what the site serves today.
            tm = re.search(
                r'<title>\s*(.+?)\s+vs\.?\s+(.+?)\s+Best Odds\s*[-–]\s*'
                r'([A-Za-z]+)\.?\s+(\d+),?\s+(\d{4})', r.text)
            if not tm:
                tm = re.search(
                    r'<title>\s*Best Odds - (.+?) at (.+?) - '
                    r'([A-Za-z]+)\s+(\d+)\s+(\d{4})', r.text)
            if not tm:
                continue
            away_name, home_name = tm.group(1).strip(), tm.group(2).strip()
            page_month = tm.group(3).lower()
            page_day = str(int(tm.group(4)))
            page_year = tm.group(5)
            # Accept either today's OR tomorrow's slug — late West Coast
            # games (>= 10pm ET) get dated on the next UTC day by
            # OddsCrowd. We still bucket the pick under our requested
            # game_date because that's how our slate is keyed.
            if (page_month, page_day, page_year) not in accepted_dates:
                continue
            gid = find_game_id_fn(slate, home_hint=home_name, away_hint=away_name)
            if not gid:
                continue

            soup = BeautifulSoup(r.text, 'html.parser')
            text = soup.get_text('\n', strip=True)

            # ══ 2026-11-30 · THE DETAIL PAGE WAS REDESIGNED ═════════════
            # The legacy block below needs
            #   Moneyline / Moneyline / <a> / <b> / Bets / N% / N% / Money
            # and that no longer exists: "Bets %", "Money %", "consensus"
            # and "handle" each appear ZERO times on a live page.
            #
            # This surfaced only after the listing bug was fixed. NCAAB
            # was passing sport_url_slug='basketball' (a catch-all that
            # mixes in NHL) instead of 'ncaab'; with the right slug the
            # crawler found 33 NCAAB games and STILL produced 0 picks.
            # One bug was hiding the other, which is why oddscrowd read as
            # "site is dead" in every sport since 2026-11-10.
            #
            # oddscrowd_detail_v2 handles the new per-team layout and
            # returns None when it does not apply, so an old-layout page
            # still falls through to the parser below rather than being
            # dropped ([[feedback_fallback_select_must_degrade_per_column]]).
            try:
                from oddscrowd_detail_v2 import parse_detail, to_picks
                _v2 = parse_detail(text)
            except ImportError:
                _v2 = None
            if _v2:
                for _p in to_picks(_v2):
                    if _p.get('pick_side') is None:
                        continue          # total carries no split; not a pick
                    _sf = _p['surface']
                    _aw, _hm = _v2['away'], _v2['home']
                    _dv = _p['divergence_pp']
                    if _dv is None:
                        _fade = 'neutral'
                    elif _dv >= 10:
                        _fade = 'boost'
                    elif _dv >= -5:
                        _fade = 'neutral'
                    else:
                        _fade = 'fade'
                    picks_by_key[(gid, _sf)] = {
                        'game_id': gid,
                        'sport': sport_code,
                        'game_date': game_date,
                        'source': 'oddscrowd',
                        'surface': _sf,
                        'pick_side': _p['pick_side'],
                        'pick_line': _p['pick_line'],
                        'odds_american': _p['odds_american'],
                        'confidence': (f"money {_p['money_pct']}% / bets "
                                       f"{_p['bets_pct']}% "
                                       f"(div {_dv:+d}pp)"),
                        'raw_text': (
                            f'OddsCrowd {_sf}: AWAY money '
                            f"{_aw['money_pct']}%/public {_aw['public_pct']}% · "
                            f"HOME money {_hm['money_pct']}%/public "
                            f"{_hm['public_pct']}%"),
                        'source_url': url,
                        'fade_flag': _fade,
                        'money_pct': _p['money_pct'],
                        'bets_pct': _p['bets_pct'],
                        'divergence_pp': _dv,
                    }
                time.sleep(pace_secs)
                continue

            anchor = text.find('Odds Comparison')
            if anchor == -1:
                continue
            block = text[anchor: anchor + 4000]

            for surface, header, side_a_lbl, side_b_lbl in [
                ('ml',    'Moneyline', 'AWAY',  'HOME'),
                ('rl',    'Spread',    'AWAY',  'HOME'),
                ('total', 'Total',     'OVER',  'UNDER'),
            ]:
                pat = re.compile(
                    rf'\b{header}\b\s*\n\s*\b{header}\b\s*\n'
                    r'([^\n]+)\n([^\n]+)\n'
                    r'\s*Bets\s*\n\s*(\d+)%\s*\n\s*(\d+)%\s*\n'
                    r'\s*Money\s*\n\s*(\d+)%\s*\n\s*(\d+)%',
                )
                sm = pat.search(block)
                if not sm:
                    continue
                a_bets, b_bets = int(sm.group(3)), int(sm.group(4))
                a_money, b_money = int(sm.group(5)), int(sm.group(6))
                if not (85 <= a_bets + b_bets <= 115): continue
                if not (85 <= a_money + b_money <= 115): continue

                opener_raw = ''
                op = re.search(r'Opener\s*\n([^\n]+(?:\n[^\n]+){0,5})',
                               block[sm.end(): sm.end() + 400])
                if op:
                    opener_raw = op.group(1)
                a_line, a_odds, b_line, b_odds = None, None, None, None
                tokens = [t.strip() for t in opener_raw.split('\n') if t.strip()]
                if surface == 'ml' and len(tokens) >= 2:
                    a_odds, b_odds = _parse_american(tokens[0]), _parse_american(tokens[1])
                elif surface in ('rl', 'total') and len(tokens) >= 4:
                    a_line = _parse_line(tokens[0]); a_odds = _parse_american(tokens[1])
                    b_line = _parse_line(tokens[2]); b_odds = _parse_american(tokens[3])

                if a_money >= b_money:
                    pick_side, money_pct, bets_pct = side_a_lbl, a_money, a_bets
                    other_money, other_bets = b_money, b_bets
                    pick_line, pick_odds = a_line, a_odds
                else:
                    pick_side, money_pct, bets_pct = side_b_lbl, b_money, b_bets
                    other_money, other_bets = a_money, a_bets
                    pick_line, pick_odds = b_line, b_odds

                divergence = money_pct - bets_pct
                if divergence >= 10:
                    fade = 'boost'
                elif divergence >= -5:
                    fade = 'neutral'
                elif other_bets - other_money >= 15:
                    fade = 'boost'
                else:
                    fade = 'neutral'

                a_odds_s = f'{a_odds:+d}' if a_odds is not None else ''
                b_odds_s = f'{b_odds:+d}' if b_odds is not None else ''
                a_ext = f' @ {a_line}({a_odds_s})' if a_line is not None and a_odds is not None else (f' @ {a_odds_s}' if a_odds is not None else '')
                b_ext = f' @ {b_line}({b_odds_s})' if b_line is not None and b_odds is not None else (f' @ {b_odds_s}' if b_odds is not None else '')

                picks_by_key[(gid, surface)] = {
                    'game_id': gid,
                    'sport': sport_code,
                    'game_date': game_date,
                    'source': 'oddscrowd',
                    'surface': surface,
                    'pick_side': pick_side,
                    'pick_line': pick_line,
                    'odds_american': pick_odds,
                    'confidence': f'money {money_pct}% / bets {bets_pct}% (div {divergence:+d}pp)',
                    'raw_text': (f'OddsCrowd {header}: '
                                 f'{side_a_lbl} money {a_money}%/bets {a_bets}%{a_ext} · '
                                 f'{side_b_lbl} money {b_money}%/bets {b_bets}%{b_ext}'),
                    'source_url': url,
                    'fade_flag': fade,
                    'money_pct': money_pct,
                    'bets_pct': bets_pct,
                    'divergence_pp': divergence,
                }
            time.sleep(pace_secs)
        except Exception:
            # 2026-09-21: was a bare silent `continue`. If the site started
            # refusing every request this loop reported a clean empty result,
            # indistinguishable from a day with no picks — the exact silent
            # failure that let oddscrowd disappear unnoticed. Still resilient
            # per-URL, but now counted so the caller can tell the difference.
            _errors += 1
            continue

    out = list(picks_by_key.values())
    note = (f'oddscrowd {league_slug}: {len(out)} picks from {_fetched} fetches '
            f'({len(all_paths)} candidates'
            + (f', stopped early: {_stopped_early}' if _stopped_early else '')
            + (f', {_errors} request errors' if _errors else '') + ')')
    print(f'    {note}')

    # Distinguish "nothing published" from "we could not reach the site".
    # If every attempt errored, this is a FAILURE and must not be reported as
    # a successful empty pull.
    if _fetched == 0 and _errors > 0:
        return [], 599
    return out, 200
