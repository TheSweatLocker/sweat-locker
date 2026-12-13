# -*- coding: utf-8 -*-
"""Backfill CBS expert-grid picks for every week its toggle still serves.

== WHY ===================================================================
Andy 2026-12-13: "Theress a toggle for each week as well." then "yes do the
week toggle backfill".

The live fetcher reads ONE page per sport -- the current week -- so every
prior week CBS still publishes was left on the floor. That is a whole
season of a free, already-graded source. It matters most for NCAAF, which
stored ZERO cbs picks all season because the page had MOVED (B341:
/college-football/expert-picks/ 404s, /college-football/picks/experts/
serves), and CBS's own nine college-football experts carry season records
of 131-129-5, 118-142-5 and similar -- about 265 graded picks each.

== WHAT THE TOGGLE IS ====================================================
Not a query param. A <select name="category-select"> whose option values
are literal paths, two dimensions deep:

    /<slug>/picks/experts/<market>/<week>/

Weeks are DISCOVERED from that select on every run, never hardcoded, so a
new week appears without a code change and a vanished one is not fetched
blindly. Measured 2026-12-13: NFL 1-14, NCAAF 1-16, both markets each.

== THE TRAP THAT MAKES THIS NOT A ONE-LINER ==============================
The two market segments put a DIFFERENT KIND OF NUMBER in the same cell:

    against-the-spread/13/   KC -2.5    <- a handicap  -> pick_line
    straight-up/13/          KC -117    <- a PRICE     -> odds_american

`_GRID_PICK_RE` matches both, so reusing the spread path for straight-up
would store -372 as a 372-point spread
([[feedback_a_label_is_not_a_market]]). externals_cbs maps the segment to
a surface and routes the number accordingly. Straight-up is also where the
odds coverage comes from: external_picks carries a price on only 28% of
graded rows, and ROI is withheld unless a window is 100% priced.

== WHY WEEK, NOT DATE ====================================================
A CBS grid row shows "SAT 7:30 pm" or just "FINAL" -- no date -- and a
team pair is NOT unique across an NFL season because divisional opponents
play twice. Both football tables carry a `week` column that aligns with
CBS's numbering exactly (NFL 14 = 2026-12-10..12-14, NCAAF 16 =
12-15..12-21, which is what CBS had selected), so the slate is loaded per
week and every date comes from OUR fixture row, never from the page.

Slate comes from <sport>_game_context because that is the id space
external_picks already uses -- verified: all 227 NFL external_picks ids
and 793 of 820 NCAAF ids are context ids. ncaaf_game_results uses a
different key space entirely.

== SAFETY ================================================================
Writes through each puller's own write_picks, which upserts on
(source, game_id, surface, game_date, pick_side) with merge-duplicates --
so a re-run updates in place instead of inflating a track record. Picks
whose game_id does not resolve to a slate date are DROPPED, never written
with an empty date. Dry-run is the default.

USAGE:
    python backfill_cbs_expert_weeks.py                      # dry, both sports
    python backfill_cbs_expert_weeks.py --sport NCAAF
    python backfill_cbs_expert_weeks.py --weeks 7-14 --apply
    python backfill_cbs_expert_weeks.py --self-test
"""
from __future__ import annotations
import argparse
import collections
import os
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _l in open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            '.env'), encoding='utf-8'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

SB = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

#: Only the two football properties have a week toggle. The rest are a
#: daily board with no week dimension.
SPORTS = ('NFL', 'NCAAF')

#: Be a good citizen: 60 page fetches in a burst is rude and invites a
#: block on a source we depend on daily.
SLEEP_S = 1.2


def discover_weeks(sport: str) -> list:
    """Weeks the category-select currently offers, ascending.

    Read from the page rather than hardcoded so a new week needs no code
    change, and so a week CBS has withdrawn is never fetched blindly.
    """
    from bs4 import BeautifulSoup
    import externals_cbs as C
    slug = C.LEAGUE_SLUG[sport]
    url = f'{C.BASE}/{slug}/picks/experts/'
    r = requests.get(url, headers=C.UA, timeout=25)
    if r.status_code != 200:
        print(f'  ! {sport}: {url} -> {r.status_code}; cannot discover weeks')
        return []
    soup = BeautifulSoup(r.text, 'html.parser')
    weeks, current = set(), None
    for sel in soup.find_all('select'):
        if sel.get('name') != 'category-select':
            continue
        for o in sel.find_all('option'):
            v = (o.get('value') or '').rstrip('/')
            tail = v.rsplit('/', 1)[-1] if v else ''
            if tail.isdigit():
                weeks.add(int(tail))
                if o.get('selected') is not None:
                    current = int(tail)
    out = sorted(weeks)
    print(f'  {sport}: toggle offers weeks {out[0] if out else "-"}'
          f'..{out[-1] if out else "-"} ({len(out)}), current={current}')
    return out


def load_week_slate(sport: str, week: int) -> list:
    """Fixtures for one week from <sport>_game_context, the id space
    external_picks uses."""
    tbl = f'{sport.lower()}_game_context'
    out, off = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_READ, timeout=60,
                         params={'select': 'game_id,home_team,away_team,'
                                           'game_date,week',
                                 'week': f'eq.{week}',
                                 'order': 'game_date.asc',
                                 'limit': '1000', 'offset': str(off)})
        if r.status_code != 200:
            print(f'    ! {tbl} week={week} HTTP {r.status_code}: '
                  f'{r.text[:120]}')
            return out
        chunk = r.json() or []
        out += chunk
        if len(chunk) < 1000:
            return out
        off += 1000


def run(sport: str, weeks: list, markets: list, apply: bool) -> dict:
    import externals_cbs as C
    mod = __import__(f'pull_externals_{sport.lower()}')

    # NFL resolves hints through a primed alias cache; NCAAF's
    # find_game_id is self-contained (team_resolver). Priming a cache the
    # matcher needs is NOT optional -- unprimed, every hint falls through
    # to the raw abbreviation and nothing matches.
    if sport == 'NFL':
        aliases = mod.load_nfl_alias_map()
        mod._ALIAS_CACHE.clear()
        mod._ALIAS_CACHE.update(aliases)
        print(f'  aliases primed: {len(aliases)}')

    stats = collections.Counter()
    per_week = []
    for wk in weeks:
        slate = load_week_slate(sport, wk)
        if not slate:
            print(f'  wk{wk:>2}: no fixtures in context — skipped')
            stats['weeks_no_slate'] += 1
            continue
        dates = {g['game_id']: g['game_date'] for g in slate
                 if g.get('game_date')}
        # The NFL puller re-dates picks in write_picks from this module
        # global; the NCAAF one has no such hook. We stamp every date
        # ourselves below from the same slate, so this is a courtesy for
        # the puller's own logging, not the mechanism -- hence getattr
        # rather than a hard attribute access, which crashed on NCAAF.
        _sd = getattr(mod, '_SLATE_DATES', None)
        if _sd is not None:
            _sd.clear()
            _sd.update(dates)
        wrote_wk = 0
        for mk in markets:
            picks, code = C.fetch_cbs_expert_week(
                sport=sport, week=wk, market=mk, slate=slate,
                find_game_id_fn=mod.find_game_id,
                make_pick_fn=mod.ExternalPick, keep_final=True)
            time.sleep(SLEEP_S)
            if code != 200:
                stats['pages_failed'] += 1
                continue
            stats['pages_ok'] += 1
            # Stamp each pick with ITS game's date from OUR fixture row and
            # drop anything that cannot be dated, rather than writing a row
            # with an empty game_date that no reader can ever find.
            dated, undated = [], 0
            for p in picks:
                d = dates.get(p.game_id)
                if not d:
                    undated += 1
                    continue
                p.game_date = d
                dated.append(p)
            if undated:
                print(f'    wk{wk} {mk}: dropped {undated} pick(s) with no '
                      f'slate date')
                stats['dropped_undated'] += undated
            stats[f'picks_{C.WEEK_MARKETS[mk]}'] += len(dated)
            if apply and dated:
                n = mod.write_picks(dated, None)
                wrote_wk += n
                stats['written'] += n
            elif dated:
                stats['would_write'] += len(dated)
        per_week.append((wk, len(slate), wrote_wk))
    return {'stats': stats, 'per_week': per_week}


def _self_test() -> int:
    import externals_cbs as C
    fails = []

    def ck(label, got, want):
        if got != want:
            fails.append(f'{label}: got {got!r} want {want!r}')
        print(f'  [{"PASS" if got == want else "FAIL"}] {label}')

    ck('market map covers both segments', sorted(C.WEEK_MARKETS),
       ['against-the-spread', 'straight-up'])
    ck('spread segment -> rl', C.WEEK_MARKETS['against-the-spread'], 'rl')
    ck('straight-up segment -> ml', C.WEEK_MARKETS['straight-up'], 'ml')
    # The bug this guards: a price must never land in pick_line.
    try:
        C.fetch_cbs_expert_week('NFL', 1, 'totals', [], None, None)
        ck('unknown segment raises', 'no raise', 'ValueError')
    except ValueError:
        ck('unknown segment raises', 'ValueError', 'ValueError')
    except Exception as e:
        ck('unknown segment raises', type(e).__name__, 'ValueError')
    ck('only football has a toggle', SPORTS, ('NFL', 'NCAAF'))
    for f in fails:
        print('FAIL', f)
    print(f"self-test: {'PASS' if not fails else 'FAIL'} ({len(fails)})")
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default='both',
                    help='NFL | NCAAF | both')
    ap.add_argument('--weeks', default=None,
                    help='e.g. 7 or 7-14; default = every week offered')
    ap.add_argument('--market', default='both',
                    help='against-the-spread | straight-up | both')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    import externals_cbs as C
    markets = (sorted(C.WEEK_MARKETS) if a.market == 'both'
               else [a.market])
    for mk in markets:
        if mk not in C.WEEK_MARKETS:
            print(f'unknown market {mk!r}; expected '
                  f'{sorted(C.WEEK_MARKETS)} or both')
            return 2
    sports = SPORTS if a.sport == 'both' else (a.sport.upper(),)

    print(f'=== CBS expert-week backfill · {"APPLY" if a.apply else "DRY"} '
          f'· sports={",".join(sports)} · markets={",".join(markets)} ===')
    grand = collections.Counter()
    for sp in sports:
        if sp not in SPORTS:
            print(f'  {sp}: no week toggle on this sport — skipped')
            continue
        print(f'\n--- {sp} ---')
        offered = discover_weeks(sp)
        if not offered:
            continue
        if a.weeks:
            if '-' in a.weeks:
                lo, hi = (int(x) for x in a.weeks.split('-', 1))
                want = [w for w in offered if lo <= w <= hi]
            else:
                want = [w for w in offered if w == int(a.weeks)]
        else:
            want = offered
        res = run(sp, want, markets, a.apply)
        for k, v in res['stats'].items():
            grand[k] += v
        print(f'  {sp} totals: ' + ' · '.join(
            f'{k}={v}' for k, v in sorted(res['stats'].items())))
    print('\n=== grand total ===')
    for k, v in sorted(grand.items()):
        print(f'  {k:20s} {v}')
    if not a.apply:
        print('\n  pass --apply to write')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
