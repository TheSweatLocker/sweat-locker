"""The NCAAB lens writers must be scheduled early enough and audibly.

══ WHAT WENT WRONG ══════════════════════════════════════════════════════
On 2026-12-05 and again on 12-06 a morning board read `mc 0/N, panel 0/N`
and that was reported as "the mc/panel cron is not firing". It was firing.
workflow_heartbeat shows every ncaab_pipeline slot firing on both days, and
mc_probabilities / panel_prediction are 100% filled on all nine NCAAB slate
dates from 11-28 to 12-06.

Two real defects sat underneath the wrong diagnosis.

1. NO SLOT LANDED IN THE ET MORNING. Measured over n=116 firings since
   11-01, every slot arrives 5-8h after its nominal time (all-slot median
   6.95h, p90 11.39h, max 22.16h), so the earliest lens write of the day
   landed 14:10 ET median. The `generated_at` stamps inside mc_probabilities
   confirm it: the 12-04 slate's lenses were written at 12-04 21:00 ET and
   the 12-05 slate's at 12-05 20:47 ET, both after the entire slate had
   tipped. The columns were not stale at 09:00 ET -- they did not exist yet.

   The delay is a per-day systemic offset, not per-slot noise (within-day
   spread 2.62h median; the day's minimum lateness ranges 0.22h to 19.89h;
   only 1 of 34 days had any slot land within 3h), so duplicating slots at
   the same hours buys nothing. But the offset shrinks with the nominal hour
   (+7.78h at 06:23 ET, +5.42h at 15:22 ET), so moving EARLIER does work.
   Hence the `23 5 * * *` slot.

2. THE TWO LENS STEPS COULD NOT REPORT THEIR OWN FAILURE. Both ran the
   script bare under `continue-on-error: true`, so a crash left no trace
   outside a collapsed log line. The step that WAS wrapped is how the real
   outage was found: `ncaab_engine_score.py — exit 1 after 0s` on every run
   since 11-30, an unguarded `open('.env')` at import.

══ WHAT THIS PINS ═══════════════════════════════════════════════════════
Pure text analysis of the workflow file. No network, no writes.

Usage:
    python test_ncaab_lens_schedule.py
    python test_ncaab_lens_schedule.py --self-test
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WF = HERE.parent / '.github' / 'workflows' / 'ncaab_pipeline.yml'

#: The scripts that write the lens columns the engine holdout depends on.
#: Each must be wrapped in run_step.sh so a crash reaches workflow_heartbeat.
LENS_SCRIPTS = ('ncaab_mc_simulator.py', 'ncaab_panel_predictor.py',
                'ncaab_engine_score.py', 'ncaab_resolve_primary_play.py')

#: UTC 00:00-04:59 is the PREVIOUS ET day. A cron below this hour that fired
#: close to on time would build yesterday's slate over today's, so 5 is the
#: floor for any slot whose mode builds a slate.
MIN_SAFE_UTC_HOUR = 5

#: Measured all-slot median lateness, 2026-12-06, n=116. The point of the
#: test is that SOME full-mode slot, plus this offset, still lands in the ET
#: morning. Deliberately conservative versus the 6.95h median.
ASSUMED_LATENESS_H = 7.8

#: "Morning" for a board build. 12:00 ET is when the earliest NCAAB games
#: tip on a Saturday, so a lens write after it is already too late for part
#: of the slate.
MORNING_ET_DEADLINE_H = 12.0


def crons(text: str) -> list[str]:
    return re.findall(r"^\s*-\s*cron:\s*'([^']+)'", text, re.M)


def mode_cases(text: str) -> dict:
    """{cron expression: mode} from the `case "$SCHED" in` block."""
    out = {}
    for m in re.finditer(
            r"""^\s*'([^']+)'\)\s*echo\s*"mode=(\w+)\"""", text, re.M):
        out[m.group(1)] = m.group(2)
    return out


def landing_et_hour(cron: str, lateness_h: float = ASSUMED_LATENESS_H) -> float:
    """Expected landing hour in ET (0-24, may wrap) for a UTC cron."""
    mi, hh = cron.split()[0], cron.split()[1]
    nominal_utc = int(hh) + int(mi) / 60.0
    return (nominal_utc + lateness_h - 5.0) % 24.0


def wrapped_scripts(text: str) -> set:
    """Scripts invoked through run_step.sh (label or trailing argv)."""
    out = set()
    # run_step.sh invocations may span continuation lines, so flatten them.
    flat = text.replace('\\\r\n', ' ').replace('\\\n', ' ')
    for line in flat.split('\n'):
        if 'run_step.sh' not in line:
            continue
        for m in re.finditer(r'([A-Za-z0-9_]+\.py)', line):
            out.add(m.group(1))
    return out


def bare_scripts(text: str) -> set:
    """Scripts invoked as a bare `python x.py` with no run_step.sh on the line."""
    out = set()
    flat = text.replace('\\\r\n', ' ').replace('\\\n', ' ')
    for line in flat.split('\n'):
        if 'run_step.sh' in line:
            continue
        m = re.search(r'(?<!\S)python3?\s+([A-Za-z0-9_]+\.py)', line)
        if m:
            out.add(m.group(1))
    return out


def check(text: str) -> list:
    """Return a list of (name, ok, detail). Pure, so --self-test drives it."""
    res = []
    cs = crons(text)
    cases = mode_cases(text)

    # 1. Every cron slot has an explicit mode case. The default is `full`, so
    #    a missing case is not fatal -- but it is silent, and this file's own
    #    header warns that a stale literal makes the mode fall through
    #    unnoticed, which is exactly how kenpom_only was dead since August.
    missing = [c for c in cs if c not in cases]
    res.append(('every cron slot has an explicit mode case',
                not missing, f'no case for {missing}' if missing else ''))

    # 2. No slot fires before 05:00 UTC, which would be the previous ET day.
    early = [c for c in cs if int(c.split()[1]) < MIN_SAFE_UTC_HOUR]
    res.append((f'no cron before {MIN_SAFE_UTC_HOUR:02d}:00 UTC '
                f'(would be the previous ET day)',
                not early, f'{early} fires on the prior ET date' if early
                else ''))

    # 3. At least one FULL-mode slot is early enough that, with the measured
    #    lateness, the lenses land before the first tips. This is the actual
    #    fix; without it a 09:00 ET board is blind by construction.
    full_slots = [c for c in cs if cases.get(c, 'full') == 'full']
    landings = {c: landing_et_hour(c) for c in full_slots}
    good = [c for c, h in landings.items() if h <= MORNING_ET_DEADLINE_H]
    res.append((f'a full-mode slot lands by {MORNING_ET_DEADLINE_H:.0f}:00 ET '
                f'at the measured +{ASSUMED_LATENESS_H}h',
                bool(good),
                'earliest full-mode landing is '
                + (f'{min(landings.values()):.2f} ET'
                   if landings else 'n/a (no full-mode slot)')))

    # 4. Every lens writer is wrapped, so a crash reaches the heartbeat.
    wrapped, bare = wrapped_scripts(text), bare_scripts(text)
    unwrapped = [s for s in LENS_SCRIPTS if s in bare and s not in wrapped]
    res.append(('every lens writer runs through run_step.sh',
                not unwrapped,
                f'{unwrapped} invoked bare under continue-on-error'
                if unwrapped else ''))

    # 5. The lens writers are actually in the workflow at all. A test that
    #    passes because the step was deleted is worse than no test.
    absent = [s for s in LENS_SCRIPTS if s not in (wrapped | bare)]
    res.append(('every lens writer is still scheduled',
                not absent, f'{absent} not invoked anywhere' if absent else ''))

    return res


def _self_test() -> int:
    cases = []

    def names(rows):
        return {n: ok for n, ok, _ in rows}

    good = """
on:
  schedule:
    - cron: '23 5 * * *'
    - cron: '23 14 * * *'
            case "$SCHED" in
              '23 5 * * *')   echo "mode=full"          >> $GITHUB_OUTPUT ;;
              '23 14 * * *')  echo "mode=full"          >> $GITHUB_OUTPUT ;;
            esac
          bash "$GITHUB_WORKSPACE/.github/scripts/run_step.sh" \\
            --label "ncaab_mc_simulator.py" \\
            python ncaab_mc_simulator.py
          bash "$GITHUB_WORKSPACE/.github/scripts/run_step.sh" --label "x" python ncaab_panel_predictor.py
          bash "$GITHUB_WORKSPACE/.github/scripts/run_step.sh" python ncaab_engine_score.py
          bash "$GITHUB_WORKSPACE/.github/scripts/run_step.sh" python ncaab_resolve_primary_play.py
"""
    r = names(check(good))
    cases.append(('a correct file passes every check', all(r.values())))

    bare = good.replace(
        'bash "$GITHUB_WORKSPACE/.github/scripts/run_step.sh" --label "x" '
        'python ncaab_panel_predictor.py',
        'python ncaab_panel_predictor.py')
    r = names(check(bare))
    cases.append(('a bare lens writer fails the wrapping check',
                  not r['every lens writer runs through run_step.sh']))

    late = good.replace("'23 5 * * *'", "'23 14 * * *'")
    r = names(check(late))
    cases.append(('no early slot fails the morning check',
                  not [k for k in r if k.startswith('a full-mode slot lands')
                       and r[k]]))

    tooearly = good.replace("'23 5 * * *'", "'23 2 * * *'")
    r = names(check(tooearly))
    cases.append(('a pre-05:00 UTC slot is rejected',
                  not [k for k in r if k.startswith('no cron before')
                       and r[k]]))

    nocase = good.replace(
        '''              '23 5 * * *')   echo "mode=full"          '''
        '>> $GITHUB_OUTPUT ;;\n', '')
    r = names(check(nocase))
    cases.append(('a cron with no mode case is reported',
                  not r['every cron slot has an explicit mode case']))

    # Replace EVERY mention, including the --label: the label is itself
    # evidence the step exists, so a fixture that only swaps the argv still
    # looks scheduled and the assertion would pass for the wrong reason.
    gone = good.replace('ncaab_mc_simulator.py', 'other.py')
    r = names(check(gone))
    cases.append(('a deleted lens step is reported, not silently passed',
                  not r['every lens writer is still scheduled']))

    # The landing arithmetic itself, against the measured table.
    cases.append(('23 11 UTC + 7.8h lands ~14:10 ET',
                  abs(landing_et_hour('23 11 * * *') - 14.18) < 0.05))
    cases.append(('23 5 UTC + 7.8h lands in the ET morning',
                  landing_et_hour('23 5 * * *') <= MORNING_ET_DEADLINE_H))
    cases.append(('23 20 UTC + 7.8h does NOT land in the ET morning',
                  landing_et_hour('23 20 * * *') > MORNING_ET_DEADLINE_H))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:                                          # noqa: BLE001
        pass
    if a.self_test:
        return _self_test()

    if not WF.exists():
        print(f'  ! {WF} not found')
        return 1
    text = WF.read_text(encoding='utf-8', errors='replace')
    print(f'=== NCAAB lens schedule · {WF.name} ===')
    cs = crons(text)
    cases = mode_cases(text)
    print(f'  {len(cs)} cron slot(s):')
    for c in cs:
        print(f'    {c:16} mode={cases.get(c, "full (default)"):14} '
              f'expected landing {landing_et_hour(c):5.2f} ET')

    rows = check(text)
    print()
    for n, ok, detail in rows:
        print(f'  {"PASS" if ok else "FAIL"}  {n}'
              + (f'  — {detail}' if detail else ''))
    bad = [n for n, ok, _ in rows if not ok]
    print(f'\n  {len(rows) - len(bad)}/{len(rows)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
