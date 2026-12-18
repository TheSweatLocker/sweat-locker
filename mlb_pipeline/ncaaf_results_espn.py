#!/usr/bin/env python3
"""NCAAF final scores from ESPN — the CFBD-free fallback.

WHY (2026-10-06)
----------------
Andy: "mlb grade overnight failed ... ncaaf team stats pull py failed exit 1."
CFBD is returning `429 {"message":"Monthly call quota exceeded."}` on every
request, on the 6th of the month.

The stale stats are annoying. This is the part that actually breaks the
product: `resolve_ncaaf_results` gets its scores from CFBD, so with the quota
gone it reports "CFBD games w/ scores: 0" and **NCAAF cannot be graded at
all**. Next Saturday has 48 games already scheduled and 0 scored. Without a
second source, three weekends of NCAAF results would sit ungraded until the
quota resets.

ESPN's college-football scoreboard needs no key and has no quota. Validated
against the one weekend that DID land before the quota died (2026-10-03):

    ESPN events                         54   (our table: 54 games)
    ESPN team names resolved to ours  108/108  (100%)
    scores agreeing with CFBD's        53 match, 0 mismatch, 1 not in table

Zero disagreements on 53 games is why this is a safe substitute rather than a
guess.

FALLBACK, NOT REPLACEMENT. Only fills rows where `home_score IS NULL`, so a
CFBD-sourced score is never overwritten and running this is always safe. Run
it AFTER resolve_ncaaf_results so CFBD stays the primary when it has quota.

Name resolution goes through team_resolver.resolve_ncaaf_team, which returns
None rather than guessing — a game whose teams cannot both be resolved is
skipped and reported, never written against a guessed team. A substring match
once graded a -38.5 favourite as a loss on a 55-0 win ("Iowa" inside
"Northern Iowa"), which is why nothing here matches loosely.

    python ncaaf_results_espn.py                    # dry, last 10 days
    python ncaaf_results_espn.py --apply
    python ncaaf_results_espn.py --date 2026-10-10 --apply
"""
from __future__ import annotations
import argparse, collections, datetime as dt, json, os, sys
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
_HERE = Path(__file__).parent
_env = _HERE / '.env'
if _env.exists():
    for _l in _env.read_text(encoding='utf-8').split('\n'):
        if '=' in _l and not _l.startswith('#'):
            k, v = _l.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_W = {**H, 'Content-Type': 'application/json', 'Prefer': 'return=representation'}

from team_resolver import resolve_ncaaf_team


def _et_shift_dst():
    """UTC->ET offset, DST-correct: 4h in EDT, 5h in EST.

    2026-11-03. This file derived its own day as
    `(now_utc - _et_shift_dst()).date()`. Sweeping every UTC hour of 2026
    shows that disagrees with the true ET date in exactly one hour --
    04:00-04:59 UTC, on 127 days a year (the EST half) -- where it is a DAY
    AHEAD. Outside that hour this change is byte-identical.

    That hour is not idle: mlb_grade_overnight fires at 04:10 UTC and
    mlb_prop_calibration at 04:30 UTC, and the nightly chain the first runs
    includes the graders and the void sweep. A day-ahead date on a grader is
    feedback_window_from_runner_clock_is_a_day_ahead.

    Falls back to the old constant if sweat_dates or tzdata is unavailable,
    so this can never be the reason a job fails.
    """
    try:
        from sweat_dates import et_shift
        return et_shift()
    except Exception:                                        # noqa: BLE001
        import datetime as _d
        return _d.timedelta(hours=4)

ESPN = ('https://site.api.espn.com/apis/site/v2/sports/football/'
        'college-football/scoreboard')
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'}


def _resolve(team: dict):
    """ESPN team object -> our canonical name, or None. Never guesses."""
    # NOT team['name']: that is ESPN's MASCOT field, and matching on it
    # resolved non-FBS visitors onto random FBS schools (2026-11-29).
    for cand in (team.get('location'), team.get('displayName'),
                 team.get('shortDisplayName')):
        if cand:
            r = resolve_ncaaf_team(cand)
            if r:
                return r
    return None


def espn_finals(date: str) -> dict:
    """{(away, home): (away_score, home_score, overtime)} for one date."""
    out = {}
    # groups=80 is FBS. Division I-A only, matching what we publish.
    r = requests.get(ESPN, headers=UA, timeout=30,
                     params={'dates': date.replace('-', ''), 'groups': '80',
                             'limit': '400'})
    if r.status_code != 200:
        print(f'  ⚠ ESPN {r.status_code} for {date}')
        return out
    for e in r.json().get('events', []):
        c = e['competitions'][0]
        # 2026-11-14: ESPN uses state='post' for a POSTPONED game too
        # (name=STATUS_POSTPONED, completed=False, scores 0-0), so this
        # filter alone admits an unplayed game as a 0-0 final. No NCAAF row
        # has been written that way yet — this closes it before one is
        # ([[feedback_fix_every_writer_to_the_table]]). Fixed with
        # resolve_ncaab_results.py, where it HAD fired.
        _st = c.get('status', {}).get('type', {}) or {}
        if _st.get('state') != 'post' or not _st.get('completed'):
            continue
        try:
            a = [x for x in c['competitors'] if x['homeAway'] == 'away'][0]
            h = [x for x in c['competitors'] if x['homeAway'] == 'home'][0]
        except IndexError:
            continue
        ka, kh = _resolve(a['team']), _resolve(h['team'])
        if not (ka and kh):
            print(f'     skip (unresolved): {a["team"].get("displayName")} @ '
                  f'{h["team"].get("displayName")}')
            continue
        try:
            asc, hsc = int(a.get('score')), int(h.get('score'))
        except (TypeError, ValueError):
            continue
        ot = (c['status'].get('period') or 4) > 4
        out[(ka, kh)] = (asc, hsc, ot)
    return out


def match_final(away: str, home: str, finals: dict):
    """(away_score, home_score, overtime, flipped) for our orientation, or None.

    ══ 2026-12-18 · A NEUTRAL-SITE GAME HAS NO AGREED HOME TEAM ══
    Four NCAAF games sat unscored for up to 16 days with ESPN reporting
    three of them final. The names resolved perfectly; the ORIENTATION did
    not. All three were neutral-site (ESPN neutralSite=true) with ESPN's
    designated home team the opposite of ours:

        ours Army @ Navy            <-> ESPN Navy @ Army        27-24
        ours North Texas @ Buffalo  <-> ESPN Buffalo @ N.Texas  44-35
        ours Fresno St @ S.Alabama  <-> ESPN S.Alabama @ Fresno  38-7

    An exact (away, home) tuple cannot match those, so every score was
    skipped as "no ESPN match" -- and two COVERAGE receipts on Army-Navy
    were voided with no reason and never graded, because the game their
    receipt pointed at had no final score. Bowl season is almost entirely
    neutral-site, so this would have repeated for ~40 more games.

    THE SCORE FOLLOWS THE TEAM, NOT THE SLOT. On a flipped match the pair
    is swapped back into OUR orientation before anything is written:
    grade() reads close_spread as the HOME handicap in our frame, so
    storing ESPN's slots unswapped would attach each score to the wrong
    team and grade the spread BACKWARDS -- far worse than a missing score.
    """
    hit = finals.get((away, home))
    if hit is not None:
        asc, hsc, ot = hit
        return asc, hsc, ot, False
    hit = finals.get((home, away))
    if hit is not None:
        asc, hsc, ot = hit
        return hsc, asc, ot, True      # swap into our orientation
    return None


def grade(hs: int, as_: int, spread, total):
    """close_spread is the HOME handicap in NCAAF (verified n=7,325)."""
    res = {}
    margin = hs - as_
    if spread is not None:
        try:
            adj = margin + float(spread)
            res['spread_result'] = ('home_covered' if adj > 0.001 else
                                    'away_covered' if adj < -0.001 else 'push')
        except (TypeError, ValueError):
            pass
    if total is not None:
        try:
            t = hs + as_
            res['total_result'] = ('over' if t > float(total) else
                                   'under' if t < float(total) else 'push')
        except (TypeError, ValueError):
            pass
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--days', type=int, default=10)
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args()

    today = (dt.datetime.now(dt.timezone.utc) - _et_shift_dst()).date()
    dates = ([args.date] if args.date else
             [(today - dt.timedelta(days=i)).isoformat() for i in range(args.days)])

    print(f'=== ncaaf_results_espn · {len(dates)} date(s) · '
          f'{"APPLY" if args.apply else "DRY"} ===')

    fixes, stats = [], collections.Counter()
    for d in dates:
        rows = requests.get(f'{SB}/rest/v1/ncaaf_game_results', headers=H,
                            timeout=60,
                            params={'select': 'game_id,game_date,away_team,'
                                              'home_team,home_score,close_spread,'
                                              'close_total',
                                    'game_date': f'eq.{d}',
                                    'home_score': 'is.null', 'limit': '400'})
        need = rows.json() if rows.status_code in (200, 206) else []
        if not need:
            continue
        finals = espn_finals(d)
        if not finals:
            stats['dates with no ESPN finals'] += 1
            continue

        # ══ 2026-12-18 · NEVER SCORE BOTH ORIENTATIONS OF ONE GAME ══
        # This step selects every row with a NULL score, and a neutral-site
        # game exists in this table TWICE -- once per orientation (the
        # documented NCAAF composed-game_id hazard). Filling the empty twin
        # of an already-scored game does not recover a missing result, it
        # DOUBLE-COUNTS a played game in every record computed off this
        # table. That happened on 2026-12-16: the canonical row
        # (`South Alabama_Fresno State`, the one
        # ncaaf_game_context.results_game_id points at) already held 7-38,
        # and the mirror got filled with the same game.
        #
        # So: a row whose reversed (away, home) pair is already scored on
        # the same date is skipped. Cheap, self-contained, and it does not
        # need the context join -- the mirror's presence IS the evidence.
        scored_pairs = set()
        _all = requests.get(f'{SB}/rest/v1/ncaaf_game_results', headers=H,
                            timeout=60,
                            params={'select': 'away_team,home_team,home_score',
                                    'game_date': f'eq.{d}', 'limit': '400'})
        if _all.status_code in (200, 206):
            for _r in _all.json():
                if _r.get('home_score') is not None:
                    scored_pairs.add((_r['away_team'], _r['home_team']))
        for g in need:
            # ══ 2026-12-18 · A NEUTRAL-SITE GAME HAS NO AGREED HOME TEAM ══
            # Four NCAAF games sat unscored and ungraded for up to 16 days
            # with ESPN reporting all but one of them as final. The names
            # resolved perfectly; the ORIENTATION did not. Every one was a
            # neutral-site game (ESPN neutralSite=true) where ESPN's
            # designated home team is the opposite of ours:
            #
            #   ours Army @ Navy          <-> ESPN Navy @ Army      27-24
            #   ours North Texas @ Buffalo<-> ESPN Buffalo @ N.Texas 44-35
            #   ours Fresno St @ S.Alabama<-> ESPN S.Alabama @ Fresno 38-7
            #
            # An exact (away, home) tuple can never match those, so the
            # scores were silently skipped as "no ESPN match" -- and a
            # COVERAGE receipt (Army +3) was voided with no reason and
            # never graded because its game had no final score. Bowl season
            # is almost entirely neutral-site, so this would have kept
            # happening for another ~40 games.
            #
            # THE SCORE MUST FOLLOW THE TEAM, NOT THE SLOT. On a flipped
            # match the pair is swapped back into OUR orientation before
            # anything is written: grade() reads close_spread as the HOME
            # handicap in our frame, so storing ESPN's slots unswapped
            # would attach each score to the wrong team and grade the
            # spread backwards -- far worse than the missing score.
            asc, hsc, ot, flipped = (None, None, None, False)
            _m = match_final(g['away_team'], g['home_team'], finals)
            if _m is None:
                stats['no ESPN match'] += 1
                continue
            asc, hsc, ot, flipped = _m
            if (g['home_team'], g['away_team']) in scored_pairs:
                stats['skipped: mirror row already scored'] += 1
                continue
            if flipped:
                stats['matched with home/away flipped'] += 1
            patch = {'away_score': asc, 'home_score': hsc,
                     'total_points': asc + hsc, 'home_win': hsc > asc,
                     'overtime': ot}
            patch.update(grade(hsc, asc, g.get('close_spread'), g.get('close_total')))
            fixes.append((g, patch))

    print(f'\n  fillable from ESPN: {len(fixes)}')
    if stats:
        print(f'  {dict(stats)}')
    for g, p in fixes[:12]:
        print(f'     {g["game_date"]} {g["away_team"][:22]:22s} '
              f'{p["away_score"]:>3}-{p["home_score"]:<3} {g["home_team"][:22]:22s} '
              f'sp={p.get("spread_result","-"):<13} tot={p.get("total_result","-")}')
    if not args.apply:
        print('\n  re-run with --apply')
        return 0

    ok = bad = 0
    for g, p in fixes:
        r = requests.patch(f'{SB}/rest/v1/ncaaf_game_results', headers=H_W,
                           timeout=60,
                           params={'game_id': f'eq.{g["game_id"]}',
                                   'home_score': 'is.null'},
                           data=json.dumps(p))
        body = r.json() if r.content else []
        # Verify the VALUE, not just that a row came back.
        if (r.status_code in (200, 204) and body
                and str(body[0].get('home_score')) == str(p['home_score'])):
            ok += 1
        else:
            bad += 1
            if bad <= 3:
                print(f'   x {g["game_id"]} {r.status_code} {r.text[:110]}')
    print(f'\n  filled {ok}/{len(fixes)} (verified by read-back), {bad} failed')
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
