"""Is today's NCAAB slate actually BUILT? Prints a verdict for the workflow.

══ WHY THIS EXISTS ═══════════════════════════════════════════════════════
`ncaab_pipeline.yml` assigns each cron slot its own exclusive mode, derived
from `github.event.schedule` (correct — the run-time clock is 7-10h late and
matching on it put every slot in the wrong bucket until 2026-11-03):

    '23 11 * * *'  ->  resolver_only     7am ET
    '23 14 * * *'  ->  full              10am ET, the slate build
    '23 20 * * *'  ->  card_only         4pm ET
    '23 15 * * 1'  ->  kenpom_only

**If a slot does not fire, its work is never done by any other run.** There
is no catch-up path, and that is what broke 2026-11-29. From
workflow_heartbeat, the only run that day was the 7am slot, arriving 8.5h
late at 19:27Z — as `resolver_only`, so it graded last night and skipped the
slate build entirely. The 10am and 4pm slots never fired at all.

One missed cron emptied FOUR separate datasets, because they are all steps in
that one workflow:

    mc_probabilities    0/45   (every prior day 100%)
    panel_prediction    0/45
    splits_summary      0/45
    season ATS / L10    0/45

and the engine's holdout rule is `<2 lens agreement -> primary_play = None`,
so with mc and panel empty the play rate fell from 79-87% to 47%.

══ THE FIX THIS SUPPORTS ═════════════════════════════════════════════════
Rather than trusting a specific cron to fire, ANY run asks this first and
escalates itself to `full` when today's slate is not ready. Every build step
is an upsert, so escalating is idempotent; the enrichers refuse past dates and
already-tipped games on their own, and the resolver leaves a tipped pick
frozen. So a late escalation repairs what it can and cannot corrupt what has
started.

Prints `escalate=true|false` on stdout for $GITHUB_OUTPUT, and a human
readable table either way. Exit code is always 0: this is a decision input,
not a test, and a non-zero here would fail a run that is about to do the very
repair being asked for.

Usage:
    python ncaab_slate_readiness.py                  # ET today
    python ncaab_slate_readiness.py --date 2026-11-29
    python ncaab_slate_readiness.py --self-test
"""
from __future__ import annotations
import argparse
import datetime as dt
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
load_dotenv()
SB = os.environ.get('SUPABASE_URL')
K = os.environ.get('SUPABASE_KEY')
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

#: A lens is "present enough" above this share of the slate. Not 100%: a few
#: games legitimately lack a rating or a panel-eligible opponent, and
#: demanding perfection would escalate every single run.
MIN_LENS_FILL = 0.60

#: The two lenses the holdout rule actually depends on. kenpom comes from
#: projected_spread/projected_total, which the context build writes, so a row
#: existing at all implies kenpom; jerry is text. mc and panel are the two
#: that were empty on 2026-11-29.
LENS_COLUMNS = ('mc_probabilities', 'panel_prediction')


def decide(games: int, fill: dict, tipped: int = 0) -> tuple[bool, list]:
    """(escalate, reasons). Pure, so --self-test drives it with literals."""
    reasons = []
    if games == 0:
        # Cannot distinguish "no slate today" from "slate never built", and
        # escalating costs nothing on a genuine off day: the Odds API returns
        # no events and every build step is a no-op. Refusing to escalate
        # here is what would be expensive -- it is exactly the 11-29 failure.
        return True, ['no context rows for this date — slate not built, or a '
                      'genuine off day; escalating is a no-op if off']
    for col in LENS_COLUMNS:
        got = fill.get(col, 0)
        share = got / games if games else 0.0
        if share < MIN_LENS_FILL:
            reasons.append(f'{col} {got}/{games} ({share:.0%}) below '
                           f'{MIN_LENS_FILL:.0%} — the engine holdout needs '
                           f'2 of 4 lenses to agree, so an empty lens is an '
                           f'automatic PASS on every split game')
    return (len(reasons) > 0), reasons


def _self_test() -> int:
    cases = []
    esc, why = decide(0, {})
    cases.append(('no games -> escalate', esc and len(why) == 1))
    esc, why = decide(45, {'mc_probabilities': 45, 'panel_prediction': 45})
    cases.append(('fully built -> no escalation', not esc and not why))
    esc, why = decide(45, {'mc_probabilities': 0, 'panel_prediction': 0})
    cases.append(('both lenses empty -> escalate, both named',
                  esc and len(why) == 2))
    esc, why = decide(45, {'mc_probabilities': 45, 'panel_prediction': 0})
    cases.append(('one lens empty -> escalate',
                  esc and len(why) == 1
                  and 'panel_prediction' in why[0]))
    esc, why = decide(45, {'mc_probabilities': 28, 'panel_prediction': 45})
    cases.append(('62% fill passes the 60% bar', not esc))
    esc, why = decide(45, {'mc_probabilities': 26, 'panel_prediction': 45})
    cases.append(('58% fill fails the 60% bar', esc))
    esc, why = decide(1, {'mc_probabilities': 1, 'panel_prediction': 1})
    cases.append(('single-game slate does not divide by zero', not esc))
    esc, why = decide(45, {})
    cases.append(('missing key reads as zero, not as pass', esc))
    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()

    # Real zone, never a hardcoded offset: a -5 is wrong the 238 days a year
    # ET is EDT ([[feedback_hardcoded_et_offset_breaks_in_est]]).
    try:
        from zoneinfo import ZoneInfo
        today = (a.date or dt.datetime.now(dt.timezone.utc)
                 .astimezone(ZoneInfo('America/New_York')).date().isoformat())
    except Exception:
        today = a.date or (dt.datetime.now(dt.timezone.utc)
                           - dt.timedelta(hours=5)).date().isoformat()

    cols = 'game_id,game_time_et,primary_play,splits_summary,' \
           + ','.join(LENS_COLUMNS)
    r = requests.get(f'{SB}/rest/v1/ncaab_game_context', headers=H_READ,
                     params={'game_date': f'eq.{today}', 'select': cols,
                             'limit': '400'}, timeout=30)
    if r.status_code != 200:
        # An unreadable table is indistinguishable from an empty one, and
        # guessing "ready" here would reproduce the bug. Escalate and say so.
        print(f'  ! ncaab_game_context HTTP {r.status_code}: {r.text[:160]}')
        print('escalate=true')
        print('reason=could not read the context table; escalating rather '
              'than assuming the slate is ready')
        return 0
    rows = r.json() or []
    games = len(rows)
    fill = {c: sum(1 for x in rows if x.get(c) is not None)
            for c in LENS_COLUMNS}
    extra = {c: sum(1 for x in rows if x.get(c) is not None)
             for c in ('primary_play', 'splits_summary')}

    print(f'=== NCAAB slate readiness · {today} ===')
    print(f'  context rows      {games}')
    for c in LENS_COLUMNS:
        share = f'{fill[c] / games:.0%}' if games else 'n/a'
        print(f'  {c:18s} {fill[c]}/{games} ({share})')
    for c, v in extra.items():
        share = f'{v / games:.0%}' if games else 'n/a'
        print(f'  {c:18s} {v}/{games} ({share})')

    escalate, reasons = decide(games, fill)
    for why in reasons:
        print(f'  ⚠ {why}')
    print(f'escalate={"true" if escalate else "false"}')
    if escalate:
        print('reason=' + ('; '.join(reasons) if reasons else 'unknown'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
