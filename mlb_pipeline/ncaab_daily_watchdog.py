# -*- coding: utf-8 -*-
"""Catch a sport's pipeline going SILENT, which is how it always fails.

== WHY A NEW WATCHDOG (2026-12-01) =================================
Andy: "how do we know things wont go silent or mess up daily?"

Fair question, because on 2026-11-30 every one of these was broken and
every one of them reported success:

  * the daily cron did not fire -> Sweat Card blank, lens panel dark
  * enrich_team_trends / enrich_team_form_universal had not run ->
    6 of 40 ATS columns filled on a 10-game slate (NFL had 39 of 43)
  * oddscrowd had returned 0 picks in every sport since 2026-11-10,
    status 200, logged "success", for three weeks
  * CBS was never wired for NCAAB at all
  * 21% of external picks were stored AFTER tip-off and counted as data
  * the closing lines were 22 hours old
  * all 11 lens-panel features sat at 0% fill and were silently dropped
    from the model

assert_slate_freshness.py passed through all of it, because it asks
"is the column populated?" and allows line_snapshot to be 40 hours old.
Populated is not fresh, and 200 is not working.

== WHAT THIS DOES DIFFERENTLY ======================================
Every check compares TODAY against THAT THING'S OWN RECENT HISTORY,
so "zero" is only an alarm when zero is abnormal for it. A source that
never produces on a Tuesday is not broken; a source that produces 8 a
day and produced 0 is.

  python ncaab_daily_watchdog.py                      # NCAAB, today
  python ncaab_daily_watchdog.py --sport NBA
  python ncaab_daily_watchdog.py --sport ALL
  python ncaab_daily_watchdog.py --game-date 2026-11-30 --quiet

== WHY IT IS SPORT-GENERIC (2026-12-01) ============================
The failures are not NCAAB's. oddscrowd was dark in EVERY sport for
three weeks; the ATS enrichers had not run for NBA either (2 of 40
columns against NCAAB's 6 of 40); NFL and NCAAF pipelines run weekly so
they cannot notice a Tuesday outage at all.

The COLUMN FAMILIES differ per sport -- football names its columns the
other way ([[feedback_football_and_the_rest_name_columns_differently]])
-- so nothing is hardcoded. Each column is judged against its OWN
14-day fill rate, which works whatever the sport calls it, and a column
that has never been filled is ignored rather than reported as broken.

Exit 1 on any FAIL so the workflow step goes red and the failure lands
in workflow_heartbeat ([[feedback_read_step_failures_from_the_db]]).
"""
from __future__ import annotations
import argparse
import collections
import os
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

# == 2026-12-02 . THIS WATCHDOG HAD NEVER RUN IN CI =====================
# The .env read was unconditional, and .env is gitignored, so on a runner
# this raised FileNotFoundError at import before a single check executed:
#
#   FileNotFoundError: [Errno 2] No such file or directory:
#     '/home/runner/work/sweat-locker/sweat-locker/mlb_pipeline/.env'
#
# It failed that way on EVERY ncaab_pipeline run from the day it shipped
# (2026-11-30) to 2026-12-02 -- five runs on 12-02 alone, each recorded in
# workflow_heartbeat as `step_failed ncaab_daily_watchdog.py rc=1 after 0s`.
# Exit 1 after 0s is an import crash, not a failing check
# (feedback_exit_1_after_0s_is_an_import_crash).
#
# WHAT THAT COST. This file exists to catch "the way this pipeline actually
# breaks" -- a missing slate. On 2026-12-02 NCAAB had 63 scheduled games in
# ncaab_game_results and ONE ncaab_game_context row, itself a stub fetched
# on 2026-11-01, so there were no reads, no picks and no college basketball
# on the card. The detector built for exactly that was dead on arrival, so
# nothing said a word. A detector that cannot run is the defect
# (feedback_a_detector_can_be_the_defect).
#
# CI supplies these as real environment variables from secrets, so the file
# is a local convenience and its absence is not an error.
_envfile = Path(__file__).parent / '.env'
if _envfile.exists():
    for _l in _envfile.read_text().split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())
if not os.environ.get('SUPABASE_URL'):
    print('ncaab_daily_watchdog: SUPABASE_URL is not set and no .env was '
          'found - cannot run the checks', file=sys.stderr)
    raise SystemExit(1)
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H = {'apikey': K, 'Authorization': 'Bearer ' + K}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

#: Only sports with a <sport>_game_context table. UFC has no slate shape
#: this check understands, so it is excluded rather than always failing.
SPORTS = ['NCAAB', 'NBA', 'NHL', 'NFL', 'NCAAF', 'MLB']

LOOKBACK_DAYS = 14          # the window each thing is judged against
STALE_LINE_HOURS = 6.0      # a price older than this at tip is stale

#: Reads-per-game bars. Measured 11-10..12-11 over 89 good sport-days in
#: NCAAB/NBA/NHL: min 0.920, p5 0.968, median 1.000. Both bars fire on 0 of
#: those 89 and FAIL fires on all 3 of the broken days. Stated as constants
#: and asserted in --self-test AGAINST the constants, so a re-measurement
#: moves the tests with the rule instead of going stale -- which is the
#: exact failure that caused the outage this check exists to catch.
READS_COV_FAIL = 0.50
READS_COV_WARN = 0.85
#: A 0-priced day is only meaningful above a floor: NBA 12-04 priced 0 of 2
#: legitimately, and it is the only 0-priced day in the window.
READS_PRICED_FLOOR = 5


def reads_verdict(n_reads, n_games, n_priced):
    """Pure decision for the reads checks → list of (level, check, detail).

    Split out of run_sport so the bars can be tested without a slate, a
    network call or a particular day's data.
    """
    out = []
    cov = (n_reads / n_games) if n_games else 0.0
    if n_games == 0:
        return out
    if n_reads == 0:
        out.append(('FAIL', 'reads coverage',
                    f'0 reads for {n_games} games — the read generator did '
                    f'not run. This is the 12-09..12-11 outage: three days, '
                    f'no reads, and nothing said so'))
    elif cov < READS_COV_FAIL:
        out.append(('FAIL', 'reads coverage',
                    f'{n_reads} reads for {n_games} games ({cov:.0%}) — the '
                    f'generator stopped part way; normal is 92-100%'))
    elif cov < READS_COV_WARN:
        out.append(('WARN', 'reads coverage',
                    f'{n_reads} reads for {n_games} games ({cov:.0%}) — '
                    f'below the 92% floor measured over 14 days'))
    else:
        out.append(('OK', 'reads coverage',
                    f'{n_reads} reads for {n_games} games ({cov:.0%})'))
    # A read with no price cannot be graded at a number anyone could have
    # taken ([[feedback_an_unpriced_moneyline_rate_is_not_a_record]]).
    if n_reads >= READS_PRICED_FLOOR and n_priced == 0:
        out.append(('FAIL', 'reads priced',
                    f'{n_reads} reads and NOT ONE carries a price — the '
                    f'pricing step did not run; these cannot be graded'))
    return out
RESULTS = []


def page(t, c, extra=None):
    out, off = [], 0
    while True:
        p = {'select': c, 'limit': 1000, 'offset': off}
        if extra:
            p.update(extra)
        r = requests.get(f'{SB}/rest/v1/{t}', headers=H, timeout=180,
                         params=p)
        if r.status_code != 200:
            raise SystemExit(f'{t} {r.status_code} {r.text[:200]}')
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def say(level, check, detail):
    RESULTS.append((level, check, detail))


def f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_ts(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def run_sport(sport, gd, quiet):
    global RESULTS
    RESULTS = []
    CTX = f'{sport.lower()}_game_context'
    since = (date.fromisoformat(gd)
             - timedelta(days=LOOKBACK_DAYS)).isoformat()
    now = datetime.now(timezone.utc)

    print(f'=== {sport} daily watchdog · {gd} · '
          f'judged against the last {LOOKBACK_DAYS} days ===\n')

    try:
        ctx = page(CTX, '*', {'game_date': f'gte.{since}'})
    except SystemExit as ex:
        print(f'  {sport}: cannot read {CTX} ({ex}) — skipped')
        return 0

    today = [c for c in ctx if str(c.get('game_date'))[:10] == gd]
    prior = [c for c in ctx if str(c.get('game_date'))[:10] < gd]

    if not today:
        say('INFO', 'slate', f'no {sport} games on {gd} — '
            f'nothing to check')
        return report(quiet)
    print(f'  slate: {len(today)} games today, {len(prior)} in the '
          f'comparison window\n')

    # ── 1. did the slate itself get built? ───────────────────────
    # Judged against the SAME WEEKDAY, because the college basketball
    # week is wildly uneven: measured over this table, Monday's median is
    # 27 with a range of 1 to 119 while Friday's is 52.5 with a range of
    # 47 to 59. A flat "40% of the 14-day median" bar fails a normal
    # Monday, and a detector that cries wolf gets muted
    # ([[feedback_measure_a_detectors_tests_before_trusting_severity]]).
    by_day = collections.Counter(str(c.get('game_date'))[:10] for c in prior)
    dow = date.fromisoformat(gd).weekday()
    same_dow = [v for d, v in by_day.items()
                if date.fromisoformat(d).weekday() == dow]
    med_all = statistics.median(by_day.values()) if by_day else 0
    med_dow = statistics.median(same_dow) if same_dow else med_all
    names = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday',
             'Saturday', 'Sunday']
    if med_dow >= 8 and len(today) < med_dow * 0.25:
        say('FAIL', 'slate size',
            f'{len(today)} games on a {names[dow]} against a '
            f'{names[dow]} median of {med_dow:.0f} '
            f'({len(same_dow)} comparable days) — the context builder '
            f'probably did not finish')
    elif med_dow >= 8 and len(today) < med_dow * 0.5:
        say('WARN', 'slate size',
            f'{len(today)} games on a {names[dow]} against a '
            f'{names[dow]} median of {med_dow:.0f} — light, but this '
            f'weekday ranges {min(same_dow) if same_dow else 0}'
            f'–{max(same_dow) if same_dow else 0}')
    else:
        say('OK', 'slate size',
            f'{len(today)} games ({names[dow]} median {med_dow:.0f}, '
            f'overall {med_all:.0f})')

    # ── 2. are the LINES fresh, measured against tip ─────────────
    stale, unpriced, checked = [], 0, 0
    for c in today:
        tip = parse_ts(c.get('game_time_et'))
        cap = (parse_ts(c.get('close_price_captured_at'))
               or parse_ts(c.get('updated_at')))
        if f(c.get('close_spread')) is None:
            unpriced += 1
            continue
        if not tip or not cap:
            continue
        checked += 1
        age_h = (tip - cap).total_seconds() / 3600.0
        if age_h > STALE_LINE_HOURS:
            stale.append((c.get('away_team'), c.get('home_team'), age_h))
    if unpriced:
        say('FAIL', 'lines present',
            f'{unpriced} of {len(today)} games have no closing spread')
    if stale:
        worst = max(s[2] for s in stale)
        say('FAIL', 'line freshness',
            f'{len(stale)} of {checked} games carry a price older than '
            f'{STALE_LINE_HOURS:g}h at tip (worst {worst:.0f}h). '
            f'This is what hid the Montana St. move on 11-30 — the old '
            f'check allowed 40h.')
    elif checked:
        say('OK', 'line freshness',
            f'{checked} games priced within {STALE_LINE_HOURS:g}h of tip')

    # ── 3. every column, judged against its OWN recent fill ─────
    # Nothing is hardcoded, because football names its columns the other
    # way and a per-sport list would rot
    # ([[feedback_football_and_the_rest_name_columns_differently]]).
    # A column that has never been filled is not broken, it is unused.
    cols = sorted({k for c in (today + prior) for k in c})

    def _filled(rows, col):
        return sum(1 for c in rows if c.get(col) not in (None, '', [], {}))

    # ══ 2026-12-01 · A NULL IS NOT ALWAYS A FAILED WRITER ═══════════════
    # First run of this check flagged 12 NFL columns as "writer did not
    # run". It had. CAR @ TB's home QB is Jalon Daniels, a rookie with two
    # career home starts who has never faced Carolina, so every
    # home_qb_vs_team_* field is CORRECTLY null — and all of the
    # away_qb_vs_team_* equivalents were populated, which is the proof the
    # writer ran.
    #
    # So a home_/away_ column is only reported when BOTH SIDES are empty.
    # One side empty while its mirror is full is data about that team, not
    # a broken pipeline. A detector that cries wolf gets muted, which
    # costs more than the check is worth
    # ([[feedback_measure_a_detectors_tests_before_trusting_severity]]).
    def _mirror(col):
        if col.startswith('home_'):
            return 'away_' + col[5:]
        if col.startswith('away_'):
            return 'home_' + col[5:]
        return None

    broken, degraded, one_sided, checked_cols = [], [], [], 0
    for col in cols:
        if col in ('game_id', 'game_date', 'home_team', 'away_team'):
            continue
        p_fill = (_filled(prior, col) / len(prior)) if prior else 0.0
        if p_fill < 0.50:
            continue                      # never reliably written: not ours
        checked_cols += 1
        t_fill = _filled(today, col) / len(today)
        if t_fill == 0.0:
            mir = _mirror(col)
            if mir and mir in cols and _filled(today, mir) > 0:
                one_sided.append(col)     # writer ran; this side has no data
                continue
            broken.append((col, p_fill))
        elif t_fill < p_fill * 0.5:
            degraded.append((col, t_fill, p_fill))
    if broken:
        shown = ', '.join(f'{c} ({p:.0%} recently)' for c, p in broken[:6])
        say('FAIL', 'column fill',
            f"{len(broken)} of {checked_cols} normally-written columns EMPTY "
            f"across all {len(today)} game(s) today, both sides - its "
            f"writer did not run: {shown}"
            + (' …' if len(broken) > 6 else ''))
    if degraded:
        shown = ', '.join(f'{c} {t:.0%} vs {p:.0%}'
                          for c, t, p in degraded[:5])
        say('WARN', 'column fill',
            f'{len(degraded)} columns well below their norm: {shown}')
    if one_sided:
        say('INFO', 'column fill',
            f'{len(one_sided)} column(s) empty on one side only while the '
            f'mirror is populated — the writer ran and that team has no '
            f'such history (e.g. a QB who has never faced this opponent)')
    if not broken and not degraded:
        say('OK', 'column fill',
            f'{checked_cols} normally-written columns present across '
            f'{len(today)} game(s)')

    # ── 4. external sources, each against its OWN norm ───────────
    ep = page('external_picks',
              'game_id,game_date,source,surface,pick_side,pulled_at',
              {'sport': f'eq.{sport}', 'game_date': f'gte.{since}'})
    per_day = collections.defaultdict(lambda: collections.Counter())
    for p_ in ep:
        per_day[p_.get('source')][str(p_.get('game_date'))[:10]] += 1
    for src, days in sorted(per_day.items()):
        hist = [v for d, v in days.items() if d < gd]
        t = days.get(gd, 0)
        if not hist:
            continue
        med = statistics.median(hist)
        active_days = sum(1 for v in hist if v > 0)
        _live = [d for d, v in days.items() if v > 0 and d < gd]
        last_day = max(_live) if _live else None
        # ══ 2026-12-01 · SAY WHICH WAY ROUND IT IS ════════════════════
        # This read "0 picks today against a median of 20 on 13 of the
        # last 13 days", which scans as "dark for 13 days". It means the
        # opposite: ACTIVE on 13 of 13 and dark only today. CBS/NBA was
        # healthy through 11-29 (21 picks) and produced 0 on 11-30, and
        # the alert made it look like a fortnight-long outage.
        #
        # med >= 3 for a FAIL, not 2: a source averaging two picks a day
        # legitimately posts none on a one-game slate.
        if med >= 3 and t == 0 and active_days >= LOOKBACK_DAYS * 0.4:
            say('FAIL', f'source · {src}',
                f'produced on {active_days} of the last {len(hist)} days '
                f'(median {med:.0f}/day) and ZERO today — stopped '
                f'between {last_day or "?"} and now. This is the '
                f'oddscrowd failure mode: status 200, zero yield')
        elif med >= 2 and t == 0 and active_days >= LOOKBACK_DAYS * 0.4:
            say('WARN', f'source · {src}',
                f'0 today; it averages only {med:.0f}/day so a quiet day '
                f'is plausible (active {active_days} of {len(hist)})')
        elif med >= 4 and t < med * 0.35:
            say('WARN', f'source · {src}',
                f'{t} picks today against a median of {med:.0f}')
        else:
            say('OK', f'source · {src}',
                f'{t} today (median {med:.0f})')

    # ── 5. leakage: picks stored at/after tip, TODAY ─────────────
    tip_by = {c.get('game_id'): parse_ts(c.get('game_time_et'))
              for c in today}
    late = 0
    tot_today = 0
    for p_ in ep:
        if str(p_.get('game_date'))[:10] != gd:
            continue
        tot_today += 1
        tip, pa = tip_by.get(p_.get('game_id')), parse_ts(p_.get('pulled_at'))
        if tip and pa and pa >= tip:
            late += 1
    if tot_today:
        pct = 100.0 * late / tot_today
        if pct > 15:
            say('FAIL', 'external leakage',
                f'{late} of {tot_today} picks today ({pct:.0f}%) were '
                f'stored at or after tip — unusable, and they inflate any '
                f'source record computed without a pre-tip filter')
        elif late:
            say('WARN', 'external leakage',
                f'{late} of {tot_today} picks stored after tip')
        else:
            say('OK', 'external leakage', f'0 of {tot_today} after tip')

    # ── 6. did the READ GENERATOR run?  (every sport) ────────────
    # == 2026-12-11 . THE WATCHDOG NEVER LOOKED AT THE READS ==========
    # NCAAB produced ZERO game reads on 12-09, 12-10 and 12-11 -- three
    # consecutive days, 38/15/14-game slates -- and this watchdog reported
    # nothing, because `jerry_reads` appeared nowhere in it. It checked the
    # slate, the lines, the column fill, the external sources and the
    # engine score. The reads are the thing the whole pipeline exists to
    # produce and they were the one surface with no check at all.
    #
    # Cause of the outage was upstream (a stale self-test in the context
    # builder skipped 53 steps), but a silence watchdog that cannot see
    # silence on its primary output is the defect this file was written
    # to prevent ([[feedback_a_detector_can_be_the_defect]]).
    #
    # MEASURED BEFORE CHOOSING THE BARS, because a detector that cries
    # wolf gets muted. Over 11-10..12-11, 89 good sport-days across
    # NCAAB/NBA/NHL, reads-per-game ran min 0.920, p5 0.968, median 1.000
    # -- the generator writes one read per game, so COVERAGE is the right
    # statistic and it is independent of slate size, which swings 10 to
    # 113. At these bars both FAIL and WARN fire on 0 of those 89 days and
    # FAIL fires on all 3 broken ones (0/38, 0/15, 0/14). A median-of-
    # counts test would have been far weaker: the count alone cannot tell
    # a 14-game Friday from an outage.
    try:
        rd = page('jerry_reads', 'game_date,price_american',
                  {'sport': f'eq.{sport}', 'game_date': f'gte.{since}'})
    except SystemExit as ex:
        say('WARN', 'reads', f'cannot read jerry_reads ({ex})')
        rd = None
    if rd is not None:
        n_today = sum(1 for x in rd if str(x.get('game_date'))[:10] == gd)
        n_priced = sum(1 for x in rd
                       if str(x.get('game_date'))[:10] == gd
                       and x.get('price_american') is not None)
        for lvl, chk, det in reads_verdict(n_today, len(today), n_priced):
            say(lvl, chk, det)

    # ── 7. did the ENGINE score before tip?  NCAAB only ──
    if sport != 'NCAAB':
        return report(quiet)
    # ── (NCAAB) ──────────────────────
    scored = before_tip = unplayed = 0
    for c in today:
        tip = parse_ts(c.get('game_time_et'))
        if tip and now >= tip:
            continue
        unplayed += 1
        es = c.get('engine_score') or {}
        if not es:
            continue
        scored += 1
        sa = parse_ts(es.get('scored_at'))
        if sa and tip and sa < tip:
            before_tip += 1
    if unplayed == 0:
        say('INFO', 'engine score', 'every game has tipped')
    elif scored < unplayed:
        say('FAIL', 'engine score',
            f'{scored} of {unplayed} un-tipped games scored — a game with '
            f'no score cannot enter the forward record')
    elif before_tip < scored:
        say('FAIL', 'engine score timing',
            f'{scored - before_tip} scores written at or after tip; those '
            f'are not predictions')
    else:
        say('OK', 'engine score',
            f'{scored} of {unplayed} un-tipped games scored before tip')

    return report(quiet)


def report(quiet):
    order = {'FAIL': 0, 'WARN': 1, 'INFO': 2, 'OK': 3}
    rows = sorted(RESULTS, key=lambda r: order.get(r[0], 9))
    n_fail = sum(1 for r in rows if r[0] == 'FAIL')
    n_warn = sum(1 for r in rows if r[0] == 'WARN')
    for lvl, check, detail in rows:
        if quiet and lvl in ('OK', 'INFO'):
            continue
        mark = {'FAIL': 'FAIL', 'WARN': 'WARN', 'OK': ' ok ',
                'INFO': 'info'}[lvl]
        print(f'  [{mark}] {check:26s} {detail}')
    print(f'\n  {n_fail} FAIL · {n_warn} WARN · '
          f'{len(rows) - n_fail - n_warn} ok')
    if n_fail:
        print('\n  A FAIL here means something ran, reported success, and '
              'produced nothing usable.\n  That is the only way this '
              'pipeline has ever broken.')
    return 1 if n_fail else 0


def _self_test():
    """Offline checks on the reads bars. No network, no slate.

    Every case is stated AGAINST the constants rather than against 0.50 and
    0.85 written out again, so a re-measurement of the bars moves these
    with the rule. A case that hardcodes the threshold it is testing is how
    ncaab_game_context.py --self-test went stale on 12-08 and took the
    NCAAB slate down for three days.
    """
    def lv(*a):
        return [x[0] for x in reads_verdict(*a)]

    cases = [
        # the outage this check exists for
        ('0 reads on a real slate is a FAIL', lv(0, 14, 0)[0] == 'FAIL'),
        ('0 reads on a 38-game slate is a FAIL', lv(0, 38, 0)[0] == 'FAIL'),
        # the measured good range must stay silent
        ('the measured floor 0.920 is not a WARN', lv(92, 100, 50)[0] == 'OK'),
        ('full coverage is OK', lv(43, 43, 11)[0] == 'OK'),
        # bars, expressed against the constants
        ('just under the WARN bar warns',
         lv(int(100 * READS_COV_WARN) - 1, 100, 10)[0] == 'WARN'),
        ('exactly at the WARN bar is OK',
         lv(int(100 * READS_COV_WARN), 100, 10)[0] == 'OK'),
        ('just under the FAIL bar fails',
         lv(int(100 * READS_COV_FAIL) - 1, 100, 10)[0] == 'FAIL'),
        ('exactly at the FAIL bar warns, not fails',
         lv(int(100 * READS_COV_FAIL), 100, 10)[0] == 'WARN'),
        ('the bars are ordered', READS_COV_FAIL < READS_COV_WARN),
        # no slate is not an outage
        ('no games yields no findings', reads_verdict(0, 0, 0) == []),
        # pricing
        ('0 priced above the floor is a FAIL',
         'reads priced' in [x[1] for x in
                            reads_verdict(READS_PRICED_FLOOR, 10, 0)]),
        ('0 priced BELOW the floor is not (NBA 12-04 priced 0 of 2)',
         'reads priced' not in [x[1] for x in
                                reads_verdict(READS_PRICED_FLOOR - 1,
                                              READS_PRICED_FLOOR - 1, 0)]),
        ('some priced is not a pricing failure',
         'reads priced' not in [x[1] for x in reads_verdict(43, 43, 11)]),
    ]
    bad = 0
    for name, ok in cases:
        print(f'  {"ok  " if ok else "FAIL"} {name}')
        bad += (not ok)
    print(f'\n{"PASS" if not bad else "FAIL"}: {len(cases) - bad}/{len(cases)}'
          ' reads-bar cases')
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', default='NCAAB',
                    help="one sport, or ALL")
    ap.add_argument('--game-date', default=None)
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--self-test', action='store_true',
                    help='offline checks on the reads bars; no network')
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    gd = a.game_date
    if not gd:
        try:
            from sweat_dates import et_today
            gd = et_today()
        except Exception:                                      # noqa: BLE001
            gd = str(date.today())
    sports = (SPORTS if str(a.sport).upper() == 'ALL'
              else [str(a.sport).upper()])
    worst = 0
    for sp in sports:
        rc = run_sport(sp, gd, a.quiet)
        worst = max(worst, rc or 0)
        print()
    if len(sports) > 1:
        print('=' * 60)
        print(f'  {len(sports)} sports checked · '
              f'{"SOMETHING IS DARK" if worst else "all clear"}')
    return worst


if __name__ == '__main__':
    raise SystemExit(main())
