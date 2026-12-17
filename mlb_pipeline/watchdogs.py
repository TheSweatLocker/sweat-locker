"""Silent-failure watchdogs (2026-08-20).

Runs a suite of health checks and writes tripped alerts to
`watchdog_alerts`. Every check here corresponds to a real leak the user
has personally caught this session or in prior weeks:

  * ladder_empty          → ladder sat parked for weeks (silent 400
                            in select clause). Alert if no rung fired
                            in last 3+ days.
  * primary_play_stale    → 8/20 audit found 3/9 games persisted stale
                            picks (fixed by 30-min recompute cron).
                            Alert if live re-score disagrees with DB.
  * prime_hit_crash       → PRIME hit rate dropping below 50% on
                            rolling 7d. Early warning on model drift.
  * grader_coverage_low   → props/games ungraded 24h+ after game time.
                            Silently blocks tier calibration.
  * sharp_source_dropped  → CZ/FR/OC counts drop >50% day-over-day.
                            Scraper died silently.
  * chalk_dedupe_broken   → daily_ledger chalk_parlay has duplicate
                            game_id in legs. Caught 8/19 (Rays twice).
  * ensemble_engine_share → recompute_primary_play falls back to
                            legacy for >30% of games. Was 47% on 8/18.
  * jerry_diagnostic_leak → user-visible short_read contains raw
                            audit tags like "[Auto-sim-repair..." —
                            all three writer paths fixed 8/20.
  * signal_source_dark    → enabled signal that hasn't fired in 14+
                            days across any game.

CLI:
  python watchdogs.py                    # run all checks, print + write
  python watchdogs.py --dry-run          # print only, no DB writes
  python watchdogs.py --check ladder_empty  # single check
"""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H_READ  = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}


def _et_today() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date().isoformat()


def _days_ago(n: int) -> str:
    return ((datetime.now(timezone.utc) - timedelta(hours=4)).date()
            - timedelta(days=n)).isoformat()


# ─────────────────────────────────────────────────────────────
# CHECKS
# ─────────────────────────────────────────────────────────────

def check_ladder_empty() -> Optional[dict]:
    """Alert if no ladder rung fired in the last 3 days."""
    since = _days_ago(3)
    r = requests.get(f'{SB}/rest/v1/ladder_rung',
        params={'game_date': f'gte.{since}', 'select': 'id,game_date'},
        headers=H_READ, timeout=10)
    rows = r.json() if r.status_code == 200 else []
    if isinstance(rows, list) and rows:
        return None
    return {
        'check_name': 'ladder_empty',
        'severity': 'WARNING',
        'message': f'No ladder rung fired in last 3 days (since {since}).',
        'detail': {'since': since, 'rows_found': len(rows) if isinstance(rows, list) else 0},
    }


def check_ensemble_engine_share() -> Optional[dict]:
    """Alert if today's picks fell back to legacy_compute_primary_play.
    Was 47% on 8/18 — the bug that spawned the recompute fix.

    2026-09-09: was mislabeling `lr_v1` (LR OVERRIDE — newer than
    ensemble_v2) as legacy fallback. Real check should catch ONLY the
    legacy fallback path. Modern engines (ensemble_v2, lr_v1) are all
    healthy. Legacy fallback is the leak we care about."""
    today = _et_today()
    r = requests.get(f'{SB}/rest/v1/mlb_game_context',
        params={'game_date': f'eq.{today}', 'select': 'primary_play'},
        headers=H_READ, timeout=10)
    ctx = r.json() if r.status_code == 200 else []
    if not isinstance(ctx, list) or not ctx:
        return None  # off day, not a problem
    MODERN = {'ensemble_v2', 'lr_v1', 'lr_v2'}  # add future overrides here
    modern = sum(1 for g in ctx if (g.get('primary_play') or {}).get('_engine') in MODERN)
    legacy = sum(1 for g in ctx
                 if (g.get('primary_play') or {}).get('_engine') == 'legacy_compute_primary_play')
    missing = sum(1 for g in ctx if not (g.get('primary_play') or {}).get('_engine'))
    total = len(ctx)
    modern_pct = 100.0 * modern / total if total else 0
    # Only alert if MORE than 20% fell to legacy or missing entirely
    unhealthy = legacy + missing
    if unhealthy == 0 or (100.0 * unhealthy / total) < 20:
        return None
    return {
        'check_name': 'ensemble_engine_share',
        'severity': 'CRITICAL' if modern_pct < 50 else 'WARNING',
        'message': (f'{unhealthy}/{total} today\'s picks on legacy/missing engine '
                    f'(expected ≥80% modern). Modern={modern} '
                    f'(ensemble_v2/lr_v1), legacy={legacy}, missing={missing}.'),
        'detail': {'today': today, 'modern_count': modern, 'legacy_count': legacy,
                   'missing_count': missing, 'total': total,
                   'modern_pct': round(modern_pct, 1)},
    }


def check_primary_play_stale() -> Optional[dict]:
    """Alert if any of today's persisted primary_play disagrees with the live
    ensemble output. Caught 3/9 stale on 8/20."""
    today = _et_today()
    r = requests.get(f'{SB}/rest/v1/mlb_game_context',
        params={'game_date': f'eq.{today}', 'select': '*'},
        headers=H_READ, timeout=15)
    if r.status_code != 200:
        return None
    ctx = r.json()
    if not isinstance(ctx, list) or not ctx:
        return None
    try:
        # Late import so watchdogs can run even if ensemble_scorer is broken
        from ensemble_scorer import score_game
    except Exception as e:
        return {
            'check_name': 'primary_play_stale',
            'severity': 'CRITICAL',
            'message': f'ensemble_scorer import failed: {type(e).__name__}: {e}',
            'detail': {'today': today},
        }
    # 2026-08-23: apply defensive_gates before comparing — the DB persists
    # POST-gate output (MC-dissent demotes, OC-flip flips), so raw score_game
    # produces PRE-gate live which will always disagree on games where a gate
    # fired. Prior version flagged 7/15 stale tonight, all with _mc_dissent
    # or _oc_flipped flags in DB — false alarms because the gates ran on the
    # persist side but not the live-score side.
    #
    # 2026-09-09: same false-alarm class for LR override. If persisted
    # _engine == 'lr_v1', the DB row is the OVERRIDE output; live-score
    # produces raw ensemble_v2 and doesn't match. Skip stale check on
    # lr_v1/lr_v2 games — they represent LR intentionally overriding, not
    # a stale ensemble result. project_pipeline_overhaul_909 followup.
    try:
        from defensive_gates import apply_all_defensive_gates
    except Exception:
        apply_all_defensive_gates = None
    LR_OVERRIDE_ENGINES = {'lr_v1', 'lr_v2'}
    stale = []
    for g in ctx:
        persisted = g.get('primary_play') or {}
        if persisted.get('_engine') in LR_OVERRIDE_ENGINES:
            continue  # LR override is authoritative — not stale ensemble_v2
        try:
            live = score_game('MLB', g)
        except Exception:
            continue
        if live is None: continue
        top = live.top()
        # Build a pp-shaped dict from `top` matching what game_context writes,
        # then run it through the same gates that ran on the persist side.
        # 2026-08-28: MUST include _ensemble_sources — apply_publish_gate
        # early-returns when sources is empty, so previously the live pp
        # skipped publish_gate demotion and any DB row demoted from
        # PRIME→STRONG via publish_gate (SEA/TOR total dissent tonight)
        # falsely tripped as stale.
        live_pp = {
            '_engine': 'ensemble_v2',
            'type': top.market,
            'label': top.display_label,
            'side': top.side,
            'tier': top.tier,
            'conviction': top.conviction,
            '_ensemble_sources': [
                {'signal_key': c.signal_key, 'class': c.signal_class,
                 'side': c.side, 'weight': round(c.weight, 2),
                 'n': c.n, 'contribution': round(c.contribution, 2)}
                for c in top.contributions[:8]
            ],
        }
        if apply_all_defensive_gates is not None:
            apply_all_defensive_gates(live_pp, g)
        per_key = f'{persisted.get("type")}/{persisted.get("label")}/{persisted.get("tier")}'
        live_key = f'{live_pp.get("type")}/{live_pp.get("label")}/{live_pp.get("tier")}'
        if per_key != live_key:
            stale.append({
                'matchup': f'{g.get("away_team","?")} @ {g.get("home_team","?")}',
                'persisted': per_key, 'live': live_key,
            })
    if not stale:
        return None
    pct = 100.0 * len(stale) / len(ctx)

    # 2026-09-21: THIRD false-alarm class on this check (after gates 8/23 and
    # LR override 9/09), and the worst kind — it told you to run a remediation
    # that cannot work.
    #
    # Past 12:00 ET the morning pick lock intentionally freezes published
    # picks. Live re-score keeps moving (lines move all afternoon), so
    # disagreement after the lock is the DESIGNED behaviour, not staleness.
    # recompute_primary_play.py honours the lock and changes nothing, so the
    # alert re-fires on the next run, forever, until midnight. An alert whose
    # only advertised fix is a no-op trains you to ignore the channel —
    # cf. the suppression-gate rule: an exit condition must be reachable.
    try:
        from game_context import pick_lock_active
        _locked = pick_lock_active()
    except Exception:
        _locked = False
    if _locked:
        return {
            'check_name': 'primary_play_stale',
            'severity': 'INFO',
            'message': f'{len(stale)}/{len(ctx)} games show live/published divergence, '
                       f'but the morning pick lock is ACTIVE — published picks are '
                       f'intentionally frozen. Expected, not stale. No action today.',
            'detail': {'today': today, 'pick_lock': True,
                       'diverged_count': len(stale), 'diverged_games': stale[:5]},
        }

    # Percentage alone escalates wrongly on a small slate: 1 stale of 3 games
    # is 33% (CRITICAL) while the same single game on a 15-game slate is 6.7%
    # (WARNING). Same unnormalised-denominator bug as the prop volume floor.
    # Require BOTH a meaningful share and an absolute count before CRITICAL.
    severity = 'CRITICAL' if (pct >= 30 and len(stale) >= 3) else 'WARNING'
    return {
        'check_name': 'primary_play_stale',
        'severity': severity,
        'message': f'{len(stale)}/{len(ctx)} today\'s games have stale primary_play '
                   f'(live re-score disagrees). Run recompute_primary_play.py.',
        'detail': {'today': today, 'stale_count': len(stale), 'stale_games': stale[:5]},
    }


def check_grader_coverage() -> Optional[dict]:
    """Alert if a settled slate is <90% graded. Looks 2 days back, not 1.

    ══ 2026-10-04 · THIS FIRED CRITICAL EVERY DAY AND WAS ALWAYS WRONG ══
    The docstring promised "24h after game time" and then checked YESTERDAY.
    The watchdog cron runs ~05:24 UTC; MLB props for the previous day are
    graded ~11:40 UTC. So it asked whether yesterday was graded six hours
    before the grader ran, and answered 0%.

    Measured: 10-01 "0% (0/403)", 10-02 "0% (0/109)", 10-04 "0% (0/407)" — all
    CRITICAL, all false. On 10-03, 404 of those 407 props did in fact grade.

    A CRITICAL that is wrong every day is worse than no check: it is exactly
    how a real grading failure gets scrolled past. Two days back is genuinely
    settled — a game finishing 04:00 UTC has had a full day and two grader
    passes — so a gap there is real.
    """
    yday = _days_ago(2)
    r = requests.get(f'{SB}/rest/v1/mlb_pipeline_props',
        params={'game_date': f'eq.{yday}', 'select': 'result'},
        headers=H_READ, timeout=15)
    props = r.json() if r.status_code == 200 else []
    if not isinstance(props, list) or len(props) < 10:
        return None
    graded = sum(1 for p in props if p.get('result'))
    pct = 100.0 * graded / len(props)
    if pct >= 90:
        return None
    return {
        'check_name': 'grader_coverage',
        'severity': 'WARNING' if pct >= 70 else 'CRITICAL',
        'message': f'Prop grader coverage yesterday only {pct:.0f}% '
                   f'({graded}/{len(props)}). Blocks tier calibration.',
        'detail': {'date': yday, 'graded': graded, 'total': len(props), 'pct': round(pct, 1)},
    }


def check_sharp_source_dropped() -> Optional[dict]:
    """Alert if any sharp source (CZ/FR/OC) row count drops >50% today vs
    trailing 7d average. Silent scraper death."""
    today = _et_today()
    # 2026-08-28 bug fixes:
    #   1. `date` column doesn't exist on external_picks — the real
    #      column is `game_date`. Prior query matched everything (or
    #      nothing on strict Postgres) so the drop-detection baseline
    #      was silently garbage.
    #   2. No pagination + no limit → PostgREST 1k cap silently
    #      truncated an ~3600-row 8d slate, understating the baseline
    #      and firing false `sharp_source_dropped` alerts.
    picks = []
    for off in range(0, 20000, 1000):
        r = requests.get(f'{SB}/rest/v1/external_picks',
            params={'game_date': f'gte.{_days_ago(8)}',
                    'select': 'source,game_date',
                    'limit': 1000, 'offset': off},
            headers=H_READ, timeout=15)
        if r.status_code != 200: return None
        chunk = r.json() if isinstance(r.json(), list) else []
        picks.extend(chunk)
        if len(chunk) < 1000: break
    by_date_source: dict = defaultdict(lambda: defaultdict(int))
    for p in picks:
        by_date_source[p.get('game_date')][p.get('source')] += 1
    today_counts = by_date_source.get(today, {})
    # Baseline: avg count per source over last 7 days (excluding today).
    # Only look BACK — external_picks holds forward-dated picks (there are
    # rows out to 09-28), and those future dates carry 1-14 rows each. Letting
    # them into the baseline would drag every average toward zero.
    _win_start = _days_ago(7)
    baseline = defaultdict(list)
    day_totals = []
    for d, sources in by_date_source.items():
        if d == today or not (_win_start <= d < today): continue
        day_totals.append(sum(sources.values()))
        for src, cnt in sources.items():
            baseline[src].append(cnt)
    if not day_totals:
        return None

    # 2026-09-21: SECOND false-alarm fix on this check (after the 8/28 column
    # + pagination bugs). Raw counts were compared against a 7d average with
    # no adjustment for how big today's slate is. On a 3-game MLB slate every
    # source posts far fewer picks than it does on a 15-game slate, so all of
    # them "drop >50%" simultaneously and the alert names nine sources at once.
    #
    # That is not a scraper problem, and worse, it HID two real ones: on
    # 2026-09-21 the check named 9 sources, of which 7 were tracking the slate
    # perfectly (scoresandodds 11 vs 13.6 expected) while oddscrowd (13.3
    # expected) and dimers (3.6 expected) were both flat ZERO. The true
    # failures were indistinguishable from the noise.
    #
    # Scale the expectation by how much the whole board shrank. If every
    # source falls together the factor absorbs it and nothing fires; if one
    # scraper dies while the others track, it stands out — which is the
    # "silent scraper death" this check exists to catch.
    today_total = sum(today_counts.values())
    baseline_total = sum(day_totals) / len(day_totals)
    slate_factor = (today_total / baseline_total) if baseline_total else 1.0
    # Clamp: a genuinely dead board shouldn't drive expectations to ~0 and
    # silence the check entirely, and a busy day shouldn't inflate them.
    slate_factor = max(0.10, min(slate_factor, 1.5))

    # ══ 2026-10-04 · THIRD FALSE-ALARM FIX ON THIS CHECK ══
    # After the 08-28 column/pagination bugs and the 09-21 slate-size bug, the
    # average itself was still wrong: `sum(cnts)/len(cnts)` divides by the days
    # the source APPEARED, not the days in the window. That is fine for a daily
    # scraper and badly wrong for an EVENT-DRIVEN one.
    #
    # bfo is UFC-only — 37 rows in 14 days, all of them on the two fight nights
    # (09-26: 17, 10-03: 20). One active day at 20 produced an average of 20
    # and an expectation of 25.6 for a Sunday with no UFC card, so it reported
    # CRITICAL "bfo 0/25.6" on every non-fight day. There was nothing wrong
    # with bfo.
    #
    # Dividing by the window length is the honest denominator: a source that
    # only produces on event days genuinely has a low daily expectation, and
    # bfo falls to ~2.9 — under the avg >= 5 floor — so it stops firing without
    # needing a hardcoded list of which sources are episodic.
    n_days = len(day_totals)
    dropped = []
    for src, cnts in baseline.items():
        if not cnts: continue
        avg = sum(cnts) / n_days
        active_days = len(cnts)
        # A source seen on 2 or fewer of the window's days is episodic, not
        # daily; absence is its normal state and says nothing about health.
        if active_days <= 2:
            continue
        expected = avg * slate_factor
        today_cnt = today_counts.get(src, 0)
        # avg >= 5 keeps tiny sources out; expected >= 3 keeps the normalised
        # expectation above the noise floor on a small slate, where "50% of
        # 1.1 expected" is not a signal about anything.
        if avg >= 5 and expected >= 3 and today_cnt < expected * 0.5:
            dropped.append({'source': src, 'today': today_cnt,
                            'baseline_avg': round(avg, 1),
                            'expected': round(expected, 1)})
    if not dropped:
        return None
    # A source at exactly zero is qualitatively different from one running
    # light — that's a dead scraper, not thin coverage.
    n_zero = sum(1 for d in dropped if d['today'] == 0)
    return {
        'check_name': 'sharp_source_dropped',
        'severity': 'CRITICAL' if n_zero else 'WARNING',
        'message': f'{len(dropped)} sharp source(s) below slate-adjusted expectation'
                   + (f' ({n_zero} at ZERO)' if n_zero else '') + ': '
                   + ', '.join(f'{d["source"]} {d["today"]}/{d["expected"]}' for d in dropped),
        'detail': {'today': today, 'dropped': dropped,
                   'slate_factor': round(slate_factor, 2),
                   'today_total': today_total,
                   'baseline_total_avg': round(baseline_total, 1)},
    }


def check_chalk_dedupe_broken() -> Optional[dict]:
    """Alert if daily ledger chalk_parlay has duplicate game_id in legs.
    Caught the Rays-twice bug on 8/19."""
    today = _et_today()
    r = requests.get(f'{SB}/rest/v1/ledger_suggestions',
        params={'game_date': f'eq.{today}', 'kind': 'eq.chalk_parlay',
                'select': 'id,legs'},
        headers=H_READ, timeout=10)
    rows = r.json() if r.status_code == 200 else []
    if not isinstance(rows, list) or not rows:
        return None
    dupes = []
    for row in rows:
        legs = row.get('legs') or []
        gids = [l.get('game_id') for l in legs if l.get('game_id')]
        if len(gids) != len(set(gids)):
            dupes.append({'suggestion_id': row.get('id'), 'game_ids': gids})
    if not dupes:
        return None
    return {
        'check_name': 'chalk_dedupe_broken',
        'severity': 'CRITICAL',
        'message': f'{len(dupes)} chalk_parlay row(s) contain duplicate game_ids — '
                   f'dedupe logic bypassed. Run generate_ledger.py to regenerate.',
        'detail': {'today': today, 'dupes': dupes},
    }


def check_jerry_diagnostic_leak() -> Optional[dict]:
    """Alert if any user-visible short_read on today's slate contains
    raw diagnostic tags. Fixed all 3 writer paths 8/20 but keep a guard
    against regressions or new writers introducing the same pattern."""
    today = _et_today()
    leaks = []
    for tbl in ('jerry_reads', 'prop_jerry_reads'):
        r = requests.get(f'{SB}/rest/v1/{tbl}',
            params={'game_date': f'eq.{today}', 'short_read': 'ilike.*[Auto-*',
                    'select': 'id,short_read'},
            headers=H_READ, timeout=10)
        rows = r.json() if r.status_code == 200 else []
        if isinstance(rows, list) and rows:
            leaks.append({'table': tbl, 'count': len(rows),
                          'sample_id': rows[0].get('id')})
    if not leaks:
        return None
    total = sum(l['count'] for l in leaks)
    return {
        'check_name': 'jerry_diagnostic_leak',
        'severity': 'WARNING',
        'message': f'{total} Jerry read(s) with raw diagnostic in user copy — '
                   f'a writer is bypassing the long_read sanitizer.',
        'detail': {'today': today, 'leaks': leaks},
    }


def check_signal_source_dark() -> Optional[dict]:
    """Alert if any enabled signal_source hasn't been referenced in
    _ensemble_sources over last 14 days across ANY game. Signal is dead.

    2026-08-21 revision: only flag signals ENABLED for the full lookback
    window. Fresh signals created within the last 14 days haven't had
    time to accumulate fire history — treating them as dark generated
    40+ false positives on 8/21 (all 40 flagged signals were <14d old,
    from active signal-expansion work). The real dark check is: signal
    that's been live >14d and STILL never fired = truly broken.
    """
    since = _days_ago(14)
    # 2026-09-02: extend lookback to 30d for known rare-conditional
    # signal classes. weather/umpire/h2h/team_form_season fire only
    # when specific game conditions align (specific ump assignment,
    # extreme temp, season-long trend break, etc.). 14d is too narrow
    # for these — legit signals show as dark when they're simply
    # dormant-not-broken. Post-launch cleanup handled here so watchdogs
    # stop crying wolf on rare-conditional dormancy.
    since_rare = _days_ago(30)
    RARE_CONDITIONAL = {'weather', 'umpire', 'h2h', 'team_form_season'}
    # Get all enabled MLB signals + creation timestamp
    r = requests.get(f'{SB}/rest/v1/signal_sources',
        params={'sport': 'eq.MLB', 'enabled': 'eq.true',
                'select': 'signal_key,class,created_at'},
        headers=H_READ, timeout=10)
    all_sigs = r.json() if r.status_code == 200 else []
    if not isinstance(all_sigs, list): return None
    # Pull last 30d of ensemble source lists from primary_play (widest
    # window; per-signal cutoff applied below based on class).
    r = requests.get(f'{SB}/rest/v1/mlb_game_context',
        params={'game_date': f'gte.{since_rare}', 'select': 'primary_play,game_date'},
        headers=H_READ, timeout=20)
    ctx = r.json() if r.status_code == 200 else []
    fired_14 = set()
    fired_30 = set()
    for g in (ctx if isinstance(ctx, list) else []):
        pp = g.get('primary_play') or {}
        gd = g.get('game_date') or ''
        for src in (pp.get('_ensemble_sources') or []):
            sk = src.get('signal_key')
            if sk:
                # Strip __fade suffix so a fade-flipped signal counts
                sk_clean = sk.replace('__fade', '')
                fired_30.add(sk_clean)
                if gd >= since:
                    fired_14.add(sk_clean)
    # 2026-08-20: exclusions expanded after first live run flagged 89
    # "dark" signals with 25+ false positives.
    #   - external_pick / split / scenario are HANDLER classes — contribute
    #     via HANDLERS[cls] pipeline, not signal_sources.
    #   - prop_trend / prop_form / prop_environment / prop_matchup /
    #     prop_model score into prop_playbook_decisions (props surface),
    #     NOT into game_context.primary_play._ensemble_sources. Their
    #     absence from game ctx is expected, not dark.
    skip_classes = {'external_pick', 'split', 'scenario',
                    'prop_trend', 'prop_form', 'prop_environment',
                    'prop_matchup', 'prop_model'}
    # Age filter: only flag signals that predate the lookback window.
    # Fresh signals in ramp-up phase are 'not yet observed', not 'dark'.
    # Rare-conditional classes use 30d window + 30d creation cutoff.
    def _is_dark(s):
        cls = s.get('class')
        if cls in skip_classes: return False
        key = s['signal_key']
        ca = s.get('created_at') or ''
        if cls in RARE_CONDITIONAL:
            return key not in fired_30 and ca < since_rare
        return key not in fired_14 and ca < since
    dark = sorted([s['signal_key'] for s in all_sigs if _is_dark(s)])
    if not dark or len(dark) < 5:  # a few is normal; alert only on wave
        return None
    # 2026-09-02: severity threshold raised 20 -> 30. Chronic dark signals
    # are a known post-launch cleanup task (21 signals sitting dark since
    # roster-physicality season shift). Alert should INFO for the routine
    # 15-30 range + only WARNING on a real wave of new dark signals.
    return {
        'check_name': 'signal_source_dark',
        'severity': 'INFO' if len(dark) < 30 else 'WARNING',
        'message': f'{len(dark)} enabled signals older than 14d have not fired on ANY game in last 14 days.',
        'detail': {'since': since, 'dark_count': len(dark), 'examples': dark[:10]},
    }


def check_prime_hit_crash() -> Optional[dict]:
    """Alert if PRIME hit rate over last 7 days drops below 50%.
    Early drift warning on the top tier."""
    since = _days_ago(7)
    # Sample: primary_play PRIME picks graded last 7d
    r = requests.get(f'{SB}/rest/v1/mlb_game_context',
        params={'game_date': f'gte.{since}', 'select': 'game_id,home_team,away_team,primary_play'},
        headers=H_READ, timeout=15)
    ctx = r.json() if r.status_code == 200 else []
    if not isinstance(ctx, list): return None
    prime_gids = [(g, g.get('primary_play') or {}) for g in ctx
                  if (g.get('primary_play') or {}).get('tier') == 'PRIME']
    if len(prime_gids) < 5:  # too thin
        return None
    r = requests.get(f'{SB}/rest/v1/mlb_game_results',
        params={'game_date': f'gte.{since}',
                'select': 'game_id,home_win,run_line_result,total_result'},
        headers=H_READ, timeout=15)
    rmap = {x['game_id']: x for x in (r.json() if r.status_code == 200 else [])
            if isinstance(x, dict)}
    wins = losses = 0
    for g, pp in prime_gids:
        rs = rmap.get(g.get('game_id'))
        if not rs or rs.get('home_win') is None: continue
        m = (pp.get('type') or '').lower()
        label = (pp.get('label') or '').lower()
        home = (g.get('home_team') or '').lower()
        away = (g.get('away_team') or '').lower()
        picked_home = home in label; picked_away = away in label
        result = None
        if m == 'ml':
            if picked_home: result = 'W' if rs['home_win'] else 'L'
            elif picked_away: result = 'W' if not rs['home_win'] else 'L'
        elif m == 'rl':
            rl = (rs.get('run_line_result') or '').lower()
            if picked_home and '+1.5' in label: result = 'W' if rl != 'home' else 'L'
            elif picked_home: result = 'W' if rl == 'home' else 'L'
            elif picked_away and '+1.5' in label: result = 'W' if rl != 'away' else 'L'
            elif picked_away: result = 'W' if rl == 'away' else 'L'
        elif m in ('total', 'over', 'under'):
            tr = (rs.get('total_result') or '').lower()
            if 'over' in label: result = 'W' if tr == 'over' else 'L' if tr == 'under' else None
            elif 'under' in label: result = 'W' if tr == 'under' else 'L' if tr == 'over' else None
        if result == 'W': wins += 1
        elif result == 'L': losses += 1
    dec = wins + losses
    # 2026-08-20: minimum sample tightened after first live run flagged
    # 33% at n=6 as CRITICAL. That's well within normal variance for a
    # 55-60% edge tier — 4-loss streaks happen regularly at n<15. Now:
    #   n < 10: no alert (too thin to distinguish variance from drift)
    #   n 10-19: WARNING only (thin sample, worth noting)
    #   n 20+:   CRITICAL below 40%, WARNING below 50%
    if dec < 10:
        return None
    hr = 100.0 * wins / dec
    if hr >= 50:
        return None
    if dec < 20:
        severity = 'WARNING'  # thin sample — mention but don't page
    else:
        severity = 'CRITICAL' if hr < 40 else 'WARNING'
    return {
        'check_name': 'prime_hit_crash',
        'severity': severity,
        'message': f'PRIME hit rate last 7 days: {wins}-{losses} ({hr:.0f}%, n={dec}). '
                   f'Below the 50% floor — investigate signal drift or tier gate.',
        'detail': {'since': since, 'wins': wins, 'losses': losses, 'hit_rate': round(hr, 1), 'n': dec},
    }


def check_prop_volume_thin() -> Optional[dict]:
    """Alert if today's legacy prop count is <50 (normal is 100-300).
    Caught during 8/20 audit: today produced 29 props while 8/19 had 290.
    Volume drops of that scale usually mean a scoring step broke silently
    or the raw prop-line feed is starved. Not always a bug — some days
    genuinely have thin signal — but worth a watchdog so it doesn't
    surprise the operator."""
    today = _et_today()
    r = requests.get(f'{SB}/rest/v1/mlb_pipeline_props',
        headers={**H_READ, 'Prefer': 'count=exact'},
        params={'game_date': f'eq.{today}', 'select': 'count'},
        timeout=8)
    ct = r.headers.get('content-range', '?/0')
    try: n = int(ct.split('/')[-1])
    except (ValueError, IndexError): return None
    # Also check ctx game count — if 0 games, no props expected (off-day)
    g = requests.get(f'{SB}/rest/v1/mlb_game_context',
        headers={**H_READ, 'Prefer': 'count=exact'},
        params={'game_date': f'eq.{today}', 'select': 'count'},
        timeout=8)
    gc = g.headers.get('content-range', '?/0')
    try: games = int(gc.split('/')[-1])
    except (ValueError, IndexError): games = 0
    if games == 0: return None  # off-day
    props_per_game = n / games if games else 0
    if n >= 50 and props_per_game >= 3:
        return None
    return {
        'check_name': 'prop_volume_thin',
        'severity': 'CRITICAL' if n < 15 else 'WARNING',
        'message': f'Legacy prop volume thin: {n} props on {games} games ({props_per_game:.1f}/game). '
                   f'Normal is 100-300/day. Check generate_props.py + apply_prop_refit.py ran cleanly.',
        'detail': {'today': today, 'prop_count': n, 'game_count': games,
                   'props_per_game': round(props_per_game, 2)},
    }


def check_coverage_audit() -> Optional[dict]:
    """Alert when today's PRIME/STRONG picks have thin factor coverage OR
    a single class dominates the score. Enforces SIGNAL_FRAMEWORK.md
    standard shipped 8/21.

    Uses today's prop_playbook_decisions. Threshold: 20% of PRIME/STRONG
    rows failing coverage = WARNING; 40% = CRITICAL.

    COVERAGE_MIN is intentionally lower than the framework aspiration
    (12/25). The playbook signal_sources table currently fires 4-5 signals
    per prop; setting the floor at 4 lets the audit catch outliers without
    flagging 100% of decisions. Raise this as signal_sources density grows.
    Framework aspiration remains 12+; this is the current-reality floor.
    """
    # 2026-08-21 revision: replaced string-match factor mapping with
    # unique signal_key count. The string-match heuristic (below) mostly
    # bucketed real signal names into 'other' so 4-5 firing signals
    # collapsed to 2-3 factors, flagging 100% of decisions.
    #
    # Reality-anchored check now:
    #   - MIN_UNIQUE_SIGNALS: distinct signal_keys contributing to score
    #   - MAX_CLASS_SHARE:    single class share of total contribution
    MIN_UNIQUE_SIGNALS = 3   # <3 = single-angle decision; raise as signal_sources grows
    MAX_CLASS_SHARE = 0.75   # loose ceiling; original 0.45 impossibly tight w/ 3-4 signals
    today = _et_today()
    try:
        r = requests.get(f'{SB}/rest/v1/prop_playbook_decisions',
                         headers=H_READ,
                         params={'game_date': f'eq.{today}',
                                 'playbook_tier': 'in.(PRIME,STRONG)',
                                 'select': 'player_name,prop_type,playbook_tier,playbook_sources'},
                         timeout=15)
        rows = r.json() if r.status_code == 200 else []
    except Exception:
        return None
    if not rows:
        return None

    # Factor categorization (mirrors coverage_audit.py FACTOR_SLOTS)
    def factor_of(key: str) -> str:
        k = key.lower()
        if 'projection_contradicts' in k: return 'projection_sanity'
        if 'recent_hot' in k or 'recent_cold' in k or 'l5_confirm' in k: return 'form_recent'
        if 'xera' in k or 'siera' in k: return 'form_season'
        if 'home_road_split' in k: return 'home_road_split'
        if 'first_inning' in k or 'slow_start' in k: return 'first_inning'
        if 'vs_team_career_baa' in k: return 'vs_team_baa'
        if 'vs_team_career_er' in k: return 'vs_team_er'
        if 'vs_team_career_k9' in k: return 'vs_team_k9'
        if 'vs_team_recent' in k or 'vs_team_dominant' in k or 'vs_team_hit_hard' in k: return 'vs_team_recent'
        if 'opp_lineup' in k: return 'opp_lineup'
        if 'opp_ats' in k: return 'opp_ats'
        if 'babip' in k: return 'opp_babip'
        if 'barrel' in k: return 'opp_barrel'
        if 'bullpen' in k: return 'own_bullpen'
        if 'park' in k: return 'park'
        if 'wind' in k or 'weather' in k: return 'weather'
        if 'platoon' in k: return 'platoon'
        if 'sharp_split' in k or 'oddscrowd' in k or 'sharp_scenario' in k: return 'sharp_split'
        if 'refit' in k: return 'refit'
        return 'other'

    from collections import defaultdict
    flagged = 0
    for row in rows:
        sources = row.get('playbook_sources') or []
        if isinstance(sources, str):
            try:
                import json as _j
                sources = _j.loads(sources)
            except Exception:
                sources = []
        if not isinstance(sources, list):
            continue
        unique_signals = set()
        class_share = defaultdict(float)
        total = 0.0
        for c in sources:
            if not isinstance(c, dict): continue
            contrib = c.get('contribution', 0) or 0
            total += contrib
            unique_signals.add(c.get('signal_key', ''))
            class_share[c.get('class', '?')] += contrib
        # Unique signal count check (thin support = flag)
        if len(unique_signals) < MIN_UNIQUE_SIGNALS:
            flagged += 1
            continue
        # Class dominance (one class monopolizes score = flag)
        if total > 0:
            max_share = max((v/total for v in class_share.values()), default=0)
            if max_share > MAX_CLASS_SHARE:
                flagged += 1
    flag_rate = flagged / max(1, len(rows))
    if flag_rate >= 0.40:
        return {
            'check_name': 'coverage_audit',
            'severity': 'CRITICAL',
            'message': f'{flagged}/{len(rows)} PRIME/STRONG picks fail framework coverage ({flag_rate:.0%})',
            'detail': {'flagged': flagged, 'total': len(rows),
                       'threshold': 'CRITICAL >= 40%'}
        }
    if flag_rate >= 0.20:
        return {
            'check_name': 'coverage_audit',
            'severity': 'WARNING',
            'message': f'{flagged}/{len(rows)} PRIME/STRONG picks fail framework coverage ({flag_rate:.0%})',
            'detail': {'flagged': flagged, 'total': len(rows),
                       'threshold': 'WARNING 20-40%'}
        }
    return None


def check_ufc_picks_ungraded() -> Optional[dict]:
    """Alert if UFC picks exist for events with completed results (winners
    logged in ufc_fight_results) but pick_result stays NULL on the picks
    24h+ after the event. Caught tonight (2026-08-23): Aug 22 Fight Night
    had 9 picks + 13 fight_results but 0 graded ufc_picks — silent grader
    miss. ufc_grader.py works but was never invoked by the Sat 10am ET
    cron (workflow issue). This check catches that class of gap
    proactively so the user doesn't have to notice manually."""
    # Look for events with graded fight_results but at least one ufc_picks
    # row for the same event whose pick_result is null AND event is >24h old
    try:
        # 2026-08-28 fix: was gating on generated_at (pick creation time),
        # which tripped for tomorrow's event with picks generated 2 days
        # ago. Now gates on event_date so future events don't false-alert.
        yesterday = (datetime.now(timezone.utc) - timedelta(hours=24)).date().isoformat()
        r = requests.get(f'{SB}/rest/v1/ufc_picks',
            params={'select': 'event_name,event_date,pick_result,winner_actual',
                    'order': 'event_date.desc', 'limit': 200},
            headers=H_READ, timeout=15)
        picks = r.json() if r.status_code == 200 else []
        if not isinstance(picks, list): return None
        # Group by event; count graded (pick_result present) vs total
        by_event = defaultdict(lambda: {'total': 0, 'graded': 0, 'event_date': None})
        for p in picks:
            if not isinstance(p, dict): continue
            key = p.get('event_name', '?')
            by_event[key]['total'] += 1
            if p.get('pick_result') or p.get('winner_actual'):
                by_event[key]['graded'] += 1
            by_event[key]['event_date'] = p.get('event_date')
        # Ungraded events where EVENT_DATE is >24h in the past
        ungraded = []
        for ev, stats in by_event.items():
            if stats['graded'] == 0 and stats['total'] > 0 and stats['event_date']:
                if stats['event_date'] < yesterday:
                    ungraded.append({'event': ev, 'picks': stats['total'],
                                     'event_date': stats['event_date']})
        if not ungraded: return None
        return {
            'check_name': 'ufc_picks_ungraded',
            'severity': 'WARNING',
            'message': f'{len(ungraded)} UFC event(s) have picks published '
                       f'but no grading 24h+ after publish. Run ufc_grader.py '
                       f'--event-date <date>.',
            'detail': {'ungraded_events': ungraded[:5]},
        }
    except Exception as e:
        return None


def check_supabase_capacity() -> Optional[dict]:
    """Alert as database size approaches Supabase Pro tier ceiling (8GB).
    Overage bills at $0.021/GB storage; next tier (Team) is $599/mo (24x
    jump from Pro's $25). Egress + MAU need Management API — this check
    covers just database size, which is usually the first ceiling hit
    as backfilled history + snapshot audit trails accumulate.

    Fires WARNING at 70% (5.6GB), CRITICAL at 90% (7.2GB). Also flags
    any single table > 25% of DB (fatness — usually snapshot bloat)."""
    try:
        # RPC call returns db size + top-tables JSONB (see
        # 20260824a_supabase_capacity_rpc.sql)
        r = requests.post(f'{SB}/rest/v1/rpc/get_supabase_capacity',
                          headers={**H_READ, 'Content-Type': 'application/json'},
                          json={}, timeout=15)
        if r.status_code != 200: return None
        cap = r.json()
        if not isinstance(cap, dict): return None

        pct = float(cap.get('pro_tier_pct_used') or 0)
        size_gb = float(cap.get('db_size_gb') or 0)
        db_bytes = int(cap.get('db_size_bytes') or 0)
        top = cap.get('top_tables') or []

        # Fat-table check — any single table > 25% of total DB
        fat_tables = []
        for t in top[:5]:
            if not isinstance(t, dict): continue
            tbytes = int(t.get('size_bytes') or 0)
            if db_bytes > 0 and tbytes / db_bytes > 0.25:
                fat_tables.append({
                    'table': t.get('table'),
                    'size_pretty': t.get('size_pretty'),
                    'pct_of_db': round(tbytes / db_bytes * 100, 1),
                })

        # Tier thresholds
        if pct >= 90:
            severity = 'CRITICAL'
            msg = (f'Supabase DB {size_gb}GB is {pct}% of Pro tier 8GB '
                   f'ceiling. Overage billing imminent OR Team-tier '
                   f'upgrade ($599/mo, 24x jump from Pro) approaching. '
                   f'Take action: prune old snapshots / archive '
                   f'historical rows / trim JSONB blobs.')
        elif pct >= 70:
            severity = 'WARNING'
            msg = (f'Supabase DB {size_gb}GB at {pct}% of Pro tier 8GB. '
                   f'~60 days from Team-tier cliff at current growth. '
                   f'Review top 3 tables: '
                   + ', '.join(f"{t.get('table')}={t.get('size_pretty')}"
                               for t in top[:3] if isinstance(t, dict)))
        elif fat_tables:
            # Below overall threshold but concentration risk
            severity = 'INFO'
            msg = (f'Supabase DB healthy ({size_gb}GB / {pct}%) but '
                   f'{len(fat_tables)} table(s) each > 25% of DB — '
                   f'concentration risk if user growth accelerates: '
                   + ', '.join(f"{t['table']} ({t['pct_of_db']}%)"
                               for t in fat_tables))
        else:
            return None

        return {
            'check_name': 'supabase_capacity',
            'severity': severity,
            'message': msg,
            'detail': {
                'db_size_gb':      size_gb,
                'pro_pct_used':    pct,
                'fat_tables':      fat_tables,
                'top_5':           top[:5],
            },
        }
    except Exception:
        return None


def check_roster_physicality_stale() -> Optional[dict]:
    """Alert when roster_physicality data is stale during college season.
    NCAAF weekly cron runs Tue 11am ET, NCAAB weekly Mon 11am ET. If
    updated_at > 14 days ago for any team during their active season, the
    weekly scrape silently failed (ESPN endpoint change, alias mismatch,
    workflow disabled). Signals silently degrade — this catches that.

    2026-09-02: threshold raised 9d -> 14d. 9d was too tight — weekly
    cron w/ retry drift means routine misses look like alerts. 14d
    catches real breakage without daily false positives.

    Active seasons (rough): NCAAF Aug-Jan, NCAAB Nov-Apr. Outside those
    windows the staleness is expected (returns None)."""
    try:
        now = datetime.now(timezone.utc)
        month = now.month
        stale_cutoff = (now - timedelta(days=14)).isoformat()
        # Season gate — return None outside active window so we don't cry
        # wolf during natural off-season silence
        sports_active = []
        if month in (8, 9, 10, 11, 12, 1):  sports_active.append('NCAAF')
        if month in (11, 12, 1, 2, 3, 4):   sports_active.append('NCAAB')
        if not sports_active: return None

        stale_by_sport = {}
        for sport in sports_active:
            r = requests.get(f'{SB}/rest/v1/roster_physicality',
                params={'select': 'team,updated_at',
                        'sport': f'eq.{sport}',
                        'updated_at': f'lt.{stale_cutoff}',
                        'limit': 500},
                headers=H_READ, timeout=15)
            rows = r.json() if r.status_code == 200 else []
            if isinstance(rows, list) and rows:
                stale_by_sport[sport] = len(rows)

        if not stale_by_sport: return None
        total = sum(stale_by_sport.values())
        return {
            'check_name': 'roster_physicality_stale',
            'severity': 'WARNING',
            'message': f'{total} team(s) have roster_physicality > 14 days '
                       f'stale during active season: {stale_by_sport}. '
                       f'Run pull_college_rosters.py --sport <X> manually.',
            'detail': stale_by_sport,
        }
    except Exception:
        return None


def check_oc_flip_not_persisted() -> Optional[dict]:
    """Alert when a read's NARRATIVE says one side and its PICK says another.

    ══ 2026-10-05 · A DEFENSIVE GATE FIRING INTO THE VOID ══
    Andy posted the CWS @ CLE total publicly, describing the engine flipping
    from Under to Over on an OC-dissent signal. The narrative did flip. The
    PICK never did. Three places record a side for that game:

        mlb_game_context.primary_play        UNDER 6.5  LEAN      no flip flag
        jerry_reads.input_snapshot...pp      OVER  6.5  COVERAGE  _oc_flipped
        jerry_reads.call_side                UNDER 6.5

    apply_oc_dissent_flip (defensive_gates.py) mutates the primary_play dict
    in memory while the read is being written, so the flip is baked into the
    narrative SNAPSHOT — but it is never persisted back to
    <sport>_game_context.primary_play. compute_primary_play then re-ran at
    14:33 and rewrote the canonical row WITHOUT the flip.

    Consequence: enforce_primary_play_alignment compares call_side against
    the CONTEXT copy, sees UNDER == UNDER, and correctly reports "unchanged".
    Nothing is misaligned by its own definition, and the contradiction is
    invisible. Meanwhile the prose, and any surface that reads the snapshot,
    says OVER — which is how one sweat_card receipt published "Over 6.5"
    against a game read of "Under 6.5".

    The flip carries a documented 14-day dissent-band record of 7-30 (81%
    fade edge). Whether it SHOULD change the published pick is Andy's call;
    what is not defensible is it changing the story and not the pick while
    nothing reports the gap. This check reports the gap.
    """
    ctx_tbl = {'MLB': 'mlb_game_context', 'NFL': 'nfl_game_context',
               'NCAAF': 'ncaaf_game_context', 'NHL': 'nhl_game_context',
               'NBA': 'nba_game_context'}
    today = _days_ago(0)
    bad = []
    try:
        reads = requests.get(f'{SB}/rest/v1/jerry_reads',
            params={'select': 'id,sport,game_id,call_side,call_text,'
                              'input_snapshot->confluence->primary_play',
                    'game_date': f'gte.{today}', 'limit': '300'},
            headers=H_READ, timeout=25)
        if reads.status_code != 200:
            return None
        rows = reads.json()
    except Exception:
        return None
    if not isinstance(rows, list):
        return None
    for r in rows:
        pp = r.get('primary_play')
        if isinstance(pp, str):
            try:
                pp = json.loads(pp)
            except Exception:
                pp = None
        if not isinstance(pp, dict) or not pp.get('_oc_flipped'):
            continue
        snap_side = str(pp.get('side') or '').upper()
        call_side = str(r.get('call_side') or '').upper()
        if snap_side and call_side and snap_side != call_side:
            bad.append({'sport': r.get('sport'), 'read_id': r.get('id'),
                        'narrative_side': snap_side, 'published_side': call_side,
                        'label': pp.get('label')})
    if not bad:
        return None
    return {
        'check_name': 'oc_flip_not_persisted',
        'severity': 'CRITICAL',
        'message': (f'{len(bad)} read(s) where the OC-dissent flip changed the '
                    f'NARRATIVE but not the published pick. The prose and the '
                    f'receipt disagree on the side. e.g. '
                    f'{bad[0]["sport"]} read {bad[0]["read_id"]}: prose says '
                    f'{bad[0]["narrative_side"]}, pick says '
                    f'{bad[0]["published_side"]}.'),
        'detail': {'mismatches': bad[:20], 'count': len(bad)},
    }


def check_line_poller_landing_rate() -> Optional[dict]:
    """Alert when the line poller is scheduled but not actually running.

    ══ 2026-10-05 · THE BIGGEST THING WE WERE NOT MEASURING ══
    mlb_line_poller is scheduled 72x/day (every 15 min across an 18h window).
    Counted by distinct capture minute in line_history:

        2026-10-01   4 landed runs of 72    5.6%
        2026-10-03   4                      5.6%
        2026-10-04   4                      5.6%
        2026-10-05   3                      4.2%

    The poller writes UNCONDITIONALLY on every pre-game event — no dedup —
    so landed runs are directly countable, and 95% of them never happen.
    GitHub is refusing the runners ("The job was not acquired by Runner of
    type hosted"). The workflow shows no failure because the job never
    starts.

    This is not cosmetic. line_poller is the sole writer of `line_history`,
    which is what prices every pick for ROI and CLV. It is why 484 of 528
    unpriced Jerry reads looked like they "predated line_history collection"
    — the history is sparse because the collector lands 5% of the time, not
    because the feature is new.

    Nothing was watching this, so it degraded silently for weeks.
    """
    # ══ 2026-10-12 · THIS CHECK WAS MEASURING ITS OWN TRUNCATION ══
    # The query ran with limit=2000. MLB wrote 5,636 line_history rows on
    # 2026-10-11, so the check saw the first 2,000 — which span far fewer
    # distinct minutes — and reported "5/72 landed, 7%, CRITICAL". Fully
    # paged, that day landed 51 distinct MLB capture minutes, plus NFL 44,
    # NBA 36, NCAAF 37, NHL 37. The poller was working the whole time.
    # [[feedback_never_measure_from_truncated_output]]
    #
    # SCHEDULED = 72 was stale as well. That schedule was demoted to an
    # hourly GitHub fallback on 2026-10-05 after GitHub stopped acquiring
    # runners, and the real poller moved to a local Windows task firing
    # every 15 minutes (\SweatLocker\line_poller — verified Ready,
    # LastTaskResult=0). Judging a local 96/day task against a retired
    # 72/day cron produced a percentage of nothing.
    #
    # A false CRITICAL is not harmless: the context_features_preseason
    # alert went unread for six days partly because this suite was already
    # crying wolf. So the test is now an ABSOLUTE floor on distinct capture
    # minutes — enough snapshots to price a slate — rather than a ratio
    # against a schedule that keeps changing.
    day = _days_ago(1)
    # A slate needs roughly hourly coverage to price picks and show movement.
    # Below 12 distinct minutes in a day the collector is effectively not
    # running; below 6 it is dead. Defined here because the walk below stops
    # AT the floor rather than counting past it.
    FLOOR = 12
    # ══ 2026-10-21 · DISK IO · DO NOT READ 60,000 ROWS TO COUNT TO TWELVE ══
    # This used to page line_history in 1,000-row chunks up to a 60,000 row
    # cap, pulling every captured_at for the day, purely to compute
    # len(distinct minute) and compare it to a floor of 12.
    #
    # Supabase flagged the project was about to exhaust its Disk IO budget and
    # pg_stat_statements put line_history at the top by orders of magnitude.
    # Up to sixty paged reads per watchdog run, discarding ~99.98% of what
    # they fetched, is a meaningful part of that — and deep OFFSET makes it
    # worse than linear, because the server scans and throws away every row
    # before the offset on each page.
    #
    # The question is a FLOOR, not a count: "did the poller land at least 12
    # distinct minutes". So walk the minutes with a keyset cursor and stop at
    # the floor. Each step asks for ONE row at or after the next minute
    # boundary, which the captured_at index answers directly:
    #
    #     old: up to 60 requests x 1000 rows   = up to 60,000 rows
    #     new: at most 13 requests x 1 row     = at most 13 rows
    #
    # Still EXACT for the decision. When the poller is healthy it stops at 12
    # and returns; when it is not, the walk exhausts and `landed` is the true
    # count, which the alert text below needs.
    # ══ 2026-11-10 · IT ASKED ONLY ABOUT MLB, AND MLB IS IN THE OFFSEASON ══
    # `'sport': 'eq.MLB'` was hardcoded, so from the end of the World Series
    # this check measured a sport with NO GAMES, found 0 distinct capture
    # minutes against a floor of 12, and returned CRITICAL every single day:
    # 11-06, 11-07, 11-08, 11-09 and 11-10 all carry it unresolved. The
    # collector was healthy the whole time -- it wrote over 12,000 NCAAB rows
    # on 11-10 alone and captured NCAAF at 13:26.
    #
    # This file already knows why that matters, two notes up: "A false
    # CRITICAL is not harmless: the context_features_preseason alert went
    # unread for six days partly because this suite was already crying wolf."
    # A permanently-red check is a muted check, and this one had been red for
    # five days running.
    #
    # The collector is cross-sport, so the question is too. A sport with no
    # slate is the INTENTIONAL case and is skipped by name
    # (feedback_a_detector_must_know_the_intentional_case); a sport WITH a
    # slate and no captures is the defect, and the alert now says which.
    SPORT_CTX = (('MLB', 'mlb_game_context'), ('NFL', 'nfl_game_context'),
                 ('NCAAF', 'ncaaf_game_context'), ('NBA', 'nba_game_context'),
                 ('NHL', 'nhl_game_context'), ('NCAAB', 'ncaab_game_context'))
    end = f'{day}T23:59:59.999Z'
    in_season, no_slate = [], []
    for _sport, _tbl in SPORT_CTX:
        try:
            _gr = requests.get(f'{SB}/rest/v1/{_tbl}',
                params={'select': 'game_date', 'game_date': f'eq.{day}',
                        'limit': '1'},
                headers=H_READ, timeout=20)
            if _gr.status_code not in (200, 206):
                # A non-200 is not an empty slate. Unknown means this sport
                # is not judged, rather than silently declared idle.
                continue
            (in_season if (_gr.json() or []) else no_slate).append(_sport)
        except Exception:
            continue
    if not in_season:
        # Nothing played anywhere on that date. Genuinely nothing to measure.
        return None

    def _landed(sport: str) -> int:
        """Distinct capture minutes for one sport, stopping AT the floor."""
        landed = 0
        cursor = f'{day}T00:00:00Z'
        try:
            while landed < FLOOR:
                r = requests.get(f'{SB}/rest/v1/line_history',
                    params={'select': 'captured_at', 'sport': f'eq.{sport}',
                            'captured_at': [f'gte.{cursor}', f'lte.{end}'],
                            'order': 'captured_at.asc', 'limit': '1'},
                    headers=H_READ, timeout=30)
                if r.status_code not in (200, 206):
                    return -1
                batch = r.json()
                if not isinstance(batch, list):
                    return -1
                if not batch:
                    break
                ts = str(batch[0].get('captured_at') or '')
                if len(ts) < 16:
                    break
                landed += 1
                # Jump to the start of the NEXT minute. Parsing rather than
                # string arithmetic because 23:59 must roll hour and day.
                try:
                    t = datetime.fromisoformat(ts.replace('Z', '+00:00'))
                except ValueError:
                    break
                nxt = (t.replace(second=0, microsecond=0)
                       + timedelta(minutes=1))
                cursor = nxt.astimezone(timezone.utc).isoformat().replace(
                    '+00:00', 'Z')
        except Exception:
            return -1
        return landed

    counts = {s: n for s, n in ((s, _landed(s)) for s in in_season) if n >= 0}
    short = {s: n for s, n in counts.items() if n < FLOOR}
    healthy = {s: n for s, n in counts.items() if n >= FLOOR}
    if not short:
        return None
    worst = min(short.values())
    return {
        'check_name': 'line_poller_landing_rate',
        'severity': 'CRITICAL' if worst < 6 else 'WARNING',
        'message': (
            'line poller landed under the floor on '
            + ', '.join(f'{s} {n}/{FLOOR}' for s, n
                        in sorted(short.items(), key=lambda kv: kv[1]))
            + f' distinct capture minutes on {day}. line_history is the only '
            f'source that prices picks for ROI/CLV — at this rate those '
            f'games get no pre-game line capture. Check the local task '
            f'\\SweatLocker\\line_poller first. [healthy: '
            + (', '.join(f'{s} {n}' for s, n in sorted(healthy.items()))
               or 'none')
            + '; no slate, not judged: '
            + (', '.join(no_slate) or 'none') + ']'),
        'detail': {'landed_minutes': counts, 'floor': FLOOR, 'date': day,
                   'no_slate_skipped': no_slate, 'in_season': in_season},
    }


def check_workflow_stale() -> Optional[dict]:
    """Alert when a scheduled workflow simply has not run.

    ══ 2026-10-05 · THE THING THAT WAS BREAKING EVERY MORNING ══
    Andy, repeatedly: "every fucking day its the same shit over and over."
    None of it was grading logic. The jobs were not running.

    Measured across 870 start-heartbeats, actual fire time minus scheduled
    time, by workflow (median):

        nightly_cross_sport  +334m      mlb_pipeline        +260m (worst +664m)
        daily_card           +331m      nfl_pipeline        +251m
        mlb_grade_overnight  +317m      ncaab_pipeline      +227m
        nhl_pipeline         +281m      ncaaf_pipeline      +212m
        nba_pipeline         +263m      ufc_pipeline        +203m

    Every single one is hours late, and on 10-05 three had not started in
    over 26 hours — nba_pipeline, nightly_cross_sport, ncaaf_pipeline — with
    nothing anywhere saying so. GitHub Actions treats scheduled workflows as
    best-effort and drops them under load.

    A pipeline that silently stops is indistinguishable from a pipeline with
    nothing to do, which is why this went unnoticed for weeks. This check is
    the thing that notices.

    Thresholds are per-workflow because cadences differ: a daily job silent
    for 26h is broken, a weekly one is not.
    """
    # workflow -> hours after which silence is a defect
    EXPECT_H = {
        'mlb_grade_overnight': 26, 'daily_card': 26, 'mlb_pipeline': 26,
        'nightly_cross_sport': 30, 'nhl_pipeline': 30, 'nba_pipeline': 30,
        'ncaab_pipeline': 30, 'nfl_pipeline': 36, 'resolve_chain': 8,
    }
    r = requests.get(f'{SB}/rest/v1/workflow_heartbeat',
        params={'select': 'workflow,fired_at', 'event': 'eq.start',
                'order': 'fired_at.desc', 'limit': '400'},
        headers=H_READ, timeout=20)
    if r.status_code != 200:
        return None
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        return None
    latest: dict = {}
    for x in rows:
        w = x.get('workflow')
        if w and w not in latest:
            latest[w] = x.get('fired_at')
    now = datetime.now(timezone.utc)
    stale = []
    for w, limit in EXPECT_H.items():
        t = latest.get(w)
        if not t:
            stale.append((w, None))
            continue
        try:
            age = (now - datetime.fromisoformat(str(t).replace('Z', '+00:00'))
                   ).total_seconds() / 3600.0
        except Exception:
            continue
        if age > limit:
            stale.append((w, round(age, 1)))
    if not stale:
        return None
    worst = max((a for _w, a in stale if a is not None), default=0)
    never = [w for w, a in stale if a is None]
    parts = [f'{w} {a}h' for w, a in stale if a is not None] +             [f'{w} NEVER' for w in never]
    # A workflow with NO history is almost always one just added — on 10-05
    # resolve_chain had existed for two hours and GitHub had not picked it up
    # yet. Calling that CRITICAL on day one is exactly the false-CRITICAL
    # trap that made grader_coverage worthless, so never-run is a WARNING and
    # CRITICAL is reserved for a job that HAS run and then stopped.
    return {
        'check_name': 'workflow_stale',
        'severity': 'CRITICAL' if worst > 36 else 'WARNING',
        'message': ('Scheduled workflow(s) have not run: ' + ', '.join(parts)
                    + '. Nothing downstream can be current.'),
        'detail': {'stale': dict(stale), 'expect_hours': EXPECT_H,
                   'never_run': never, 'worst_age_h': worst},
    }


def check_context_features_preseason() -> Optional[dict]:
    """Alert when an UPCOMING game's context row still holds preseason values.

    ══ 2026-10-06 · PICKS COULD BE BUILT ON JULY NUMBERS, SILENTLY ══
    Andy asked whether users were seeing a made-up NFL penalty number. They
    were not — Game Detail reads team_stats_rolling, which was fresh today
    (ARI 300 penalty yards / 4 games = 75.0, GB 86.0 ranked 32nd). But the
    question surfaced something else. nfl_game_context row timestamps:

        wk 3 (played)   updated 2026-10-01    ARI penalty_yds_pg 69.51
        wk 4 (played)   updated 2026-10-03    ARI                81.67
        wk 5 (10-11)    updated 2026-10-03    ARI                75.00  correct
        wk 6 (10-18)    updated 2026-07-28    ARI                49.53  STALE
        wk 7..16        updated 2026-07-29    ARI                49.53  STALE

    Weeks 7-16 were enriched once on 2026-07-29 — before a single 2026 game
    was played — and never touched again. 49.53 is last season's blend.

    updated_at is ROW level, so this is not a penalty-column problem: every
    one of the ~222 context columns on those rows is a preseason value. The
    enrichment refreshes roughly a two-week forward window and leaves the
    rest of the season at its July values.

    ══ 2026-10-12 · THE "INERT" CLAIM ABOVE WAS WRONG ══
    This used to say "nothing currently reads the penalty columns, so that
    specific number is inert", and that sentence is why a CRITICAL alert
    was read as cosmetic for six days. SIX ENABLED SIGNALS read them
    directly:

        nfl_penalty_away_undisciplined    ctx.away_penalties_pg >= 7.5 -> HOME_RL
        nfl_penalty_home_undisciplined    ctx.home_penalties_pg >= 7.5 -> AWAY_RL
        nfl_penalty_sloppy_both           avg >= 7.0                   -> OVER
        ...and the three NCAAF equivalents at >= 8.0

    They fire: 22 times on NFL and 26 on NCAAF in the audited window.

    Measured 2026-10-12 on 388 upcoming NFL team-slots: 364 of them (94%)
    hold LAST SEASON'S rate exactly — TB 5.59 (2025: 95/17) against a 2026
    rate of 8.00, GB 6.18 against 9.20, BAL 5.82 against 9.75. The blend
    itself is fine; called today it returns 8.00 for TB. The rows simply
    carry a prior-season fallback written when the current season had no
    games, and NOTHING HAS REWRITTEN THEM — including rows whose
    updated_at reads 2026-10-07 and 2026-10-08. Some updater bumps the
    timestamp without refreshing team stats, so updated_at cannot be used
    to judge whether these features are current.

    Consequence for picks, not just for data: 2025 penalty rates run ~2-3
    per game BELOW 2026's, and the signal thresholds sit at 7.5 / 8.0. On
    the upcoming slate that flips 19 team-slots — 17 where the signal
    should fire and stays silent, 2 where it fires on a number that is
    four months old.

    What is ALSO still true is that nothing anywhere asserts a game's
    features were computed after the season started before picks are
    generated from them. Weeks 3-5 were refreshed in time by luck of
    scheduling, not by design, and a missed enrichment run would be
    invisible — the row still has values, they are just four months old.
    Same shape as team_stats_rolling being current-only and the SP+
    backtests being leaky: a number that looks fine and means something
    other than what it says.

    Fires only for games inside FORWARD_DAYS, since a December row
    legitimately has not been enriched yet. The test is whether the row
    predates the season it describes.
    """
    # Games this close are about to be picked, so their features must be
    # current NOW. A week-6 row holding week-4 numbers today is correct and
    # expected — week 5 has not been played. Only imminent games are judged.
    IMMINENT_DAYS = 4
    TOL = 3.0          # yd/game; the stored value is a blend and rounds

    today = _et_today()
    horizon = (datetime.strptime(today, '%Y-%m-%d')
               + timedelta(days=IMMINENT_DAYS)).strftime('%Y-%m-%d')

    # Ground truth we can recompute ourselves, which is the whole point:
    # season penalty yards / games played, straight from nfl_team_stats.
    ts = requests.get(f'{SB}/rest/v1/nfl_team_stats', headers=H_READ,
                      timeout=45,
                      params={'select': 'team,games,penalty_yards,season',
                              'order': 'season.desc', 'limit': '200'})
    if ts.status_code not in (200, 206):
        return None
    truth = {}
    for z in (ts.json() if isinstance(ts.json(), list) else []):
        g, py = z.get('games'), z.get('penalty_yards')
        if z.get('team') and g and py is not None and z['team'] not in truth:
            truth[z['team']] = py / g
    if not truth:
        return None

    cx = requests.get(
        f'{SB}/rest/v1/nfl_game_context', headers=H_READ, timeout=45,
        params={'select': 'game_date,week,home_team,away_team,'
                          'home_penalty_yds_pg,away_penalty_yds_pg',
                'game_date': f'gte.{today}', 'order': 'game_date.asc',
                'limit': '200'})
    if cx.status_code not in (200, 206):
        return None
    rows = cx.json()
    if not isinstance(rows, list):
        return None

    drift, checked = [], 0
    for r in rows:
        gd = str(r.get('game_date') or '')[:10]
        if not gd or gd > horizon:
            continue
        for side in ('home', 'away'):
            team, val = r.get(f'{side}_team'), r.get(f'{side}_penalty_yds_pg')
            if team not in truth or val is None:
                continue
            checked += 1
            if abs(float(val) - truth[team]) > TOL:
                drift.append({
                    'game': f"{r.get('away_team')} @ {r.get('home_team')}",
                    'date': gd, 'team': team,
                    'context': round(float(val), 1),
                    'truth': round(truth[team], 1)})
    if not drift or checked < 10:
        return None
    worst = max(drift, key=lambda d: abs(d['context'] - d['truth']))
    return {
        'check_name': 'context_features_preseason',
        'severity': 'CRITICAL' if len(drift) >= 6 else 'WARNING',
        'message': (f'{len(drift)} of {checked} team-slots in games kicking '
                    f'off within {IMMINENT_DAYS} days carry a penalty figure '
                    f'that disagrees with nfl_team_stats by more than {TOL} '
                    f'yd/g — worst {worst["team"]} in {worst["game"]} '
                    f'({worst["date"]}): context says {worst["context"]}, '
                    f'season to date is {worst["truth"]}. The enrichment has '
                    f'not refreshed these rows for the upcoming slate.'),
        'detail': {'imminent_days': IMMINENT_DAYS, 'tolerance_ydpg': TOL,
                   'checked_slots': checked, 'drifted': drift[:20]},
    }


def check_signal_wiring() -> Optional[dict]:
    """Alert when a sport's signals cannot fire, or fire on every game.

    ══ 2026-10-12 · WHY THIS IS NOT check_signal_source_dark ══
    That check is MLB-ONLY — it queries sport='eq.MLB' against
    mlb_game_context. Football and hockey have therefore never been
    checked at all, and the cost of that showed up this week:

      * 10 football signals sat "enabled" against columns nobody wrote.
        Four NFL QB home/road splits, four NCAAF SP+ components, a
        ncaaf_high_wind_under reading `wind_speed` when the column is
        `wind`, and a letdown fade reading a column that never existed.
      * NHL had five more, plus four back-to-back signals testing
        rest_days == 0 when the minimum stored value is 1.
      * nhl_home_pp_vs_weak_pk and nhl_away_pp_vs_weak_pk fired on
        185/185 games because the condition treated percentages as
        fractions.

    Every one was invisible because nothing looked. A signal that cannot
    fire inflates the registry — "123 enabled NFL signals" reads as depth
    when the honest number is lower. A signal that fires on EVERY game is
    worse than useless: it is a constant that dilutes every other
    signal's share of the ensemble weight.

    Runs the same evaluator as audit_dead_signals rather than a second
    copy, because a drifting duplicate is how the original gap persisted.
    """
    try:
        from audit_dead_signals import triage
    except Exception:                                      # noqa: BLE001
        return None
    try:
        reg = requests.get(f'{SB}/rest/v1/sport_registry', headers=H_READ,
                           params={'select': 'sport,state'}, timeout=15)
        live = {str(r.get('sport')).upper()
                for r in (reg.json() or [])
                if str(r.get('state') or '').lower() == 'in_season'}
    except Exception:                                      # noqa: BLE001
        return None

    CTX_SPORTS = {'NFL', 'NCAAF', 'NHL', 'NBA', 'MLB'}
    broken, constant, checked = [], [], []
    for sport in sorted(live & CTX_SPORTS):
        try:
            buckets, n_rows, n_sigs = triage(sport, since=_days_ago(70),
                                             limit_rows=600)
        except Exception:                                  # noqa: BLE001
            continue
        if not buckets or n_rows < 25:
            continue        # too little history to judge a condition
        checked.append(sport)
        for b in ('COLUMN DOES NOT EXIST', 'NULL INPUT — cannot fire',
                  'EVAL ERROR'):
            for key, detail, _n in (buckets.get(b) or []):
                broken.append(f'{sport}:{key} ({b.split(" ")[0].lower()})')
        # A condition true on ~every row carries no information.
        for key, _d, fires in (buckets.get('FIRES') or []):
            if n_rows and fires / n_rows >= 0.97:
                constant.append(f'{sport}:{key} {fires}/{n_rows}')
    if not checked or (not broken and not constant):
        return None

    bits = []
    if broken:
        bits.append(f'{len(broken)} signal(s) CANNOT fire')
    if constant:
        bits.append(f'{len(constant)} fire on ~every game')
    return {
        'check_name': 'signal_wiring',
        'severity': 'WARNING' if len(broken) + len(constant) < 6 else 'CRITICAL',
        'message': (f'{" and ".join(bits)} across {", ".join(checked)}. '
                    f'A signal that cannot fire inflates the registry; one '
                    f'that fires every game dilutes every other signal\'s '
                    f'weight. Run audit_dead_signals.py --sport <X>.'),
        'detail': {'cannot_fire': broken[:12], 'constant': constant[:12],
                   'sports_checked': checked},
    }



# ══ 2026-10-23 · B164 · A GAME KICKS OFF AND HAS NO READ ══
# Andy found this, not us: "Umass Uconn game in ncaaf is missing all data in
# card." All FIVE NCAAF games kicking off that night had no row in
# jerry_reads, while 14 of the next day's 44 did, and nothing alerted. The
# generator orders by sweat_score, so an unfinished run writes the most
# INTERESTING games in the window rather than the SOONEST -- tonight's sat at
# #8, #24, #33, #42 and #43 of 49, behind the whole Saturday slate.
#
# That ordering is fixed, but the reason it stayed invisible for a day is that
# nothing measures read coverage against the slate. This is the B148 shape:
# quiet and broken are indistinguishable, so the only detector was a paying
# user opening the screen.
#
# MEASURED ON jerry_reads, NOT jerry_cache. app/index.tsx renders
# _jerryFor(jerryReads, selectedGame)?.long_read and only falls back to the
# cache, so jerry_reads IS the consumer. jerry_cache is the wrong table to
# judge coverage by twice over: it stores the whole cache key in its game_id
# column for NFL while storing the bare id for NCAAF, and its write
# timestamps are not coverage. Counting it led me to claim NFL reads had been
# dark for two weeks when jerry_reads had 14/14, 13/13, 11/12 and 12/12 --
# feedback_check_the_join_the_ui_actually_uses, for the third time in a night.
#
# Per-sport kickoff column, because every sport spells it differently and one
# of them is not even UTC:
#     NFL / NCAAF   kickoff_utc
#     NBA           commence_time_utc
#     NHL           commence_time
#     NCAAB         game_time_et     <- MISNAMED: it is UTC. See below.
#
# == 2026-11-11 . game_time_et IS UTC, SO NCAAB COULD NEVER GO CRITICAL ===
# This map used to carry ('game_time_et', False) because the column name
# says ET and guessing a timezone to sharpen a severity is how
# feedback_window_from_runner_clock_is_a_day_ahead happened. Conservative
# was the right instinct and the wrong answer: with is_utc False, an unread
# NCAAB game can only ever reach WARNING, never CRITICAL, on the sport that
# plays the most games -- 47 on 2026-11-11 alone. A severity that cannot
# fire is a muted detector.
#
# Measured on all 506 rows carrying the column rather than reasoned from
# the name:
#   * 506 of 506 end in '+00:00'. It is an explicit offset-aware stamp, not
#     a naive local one, so fromisoformat already returns the right instant.
#   * Read as UTC and converted to ET, tip hours are 19:00 x197, 20:00 x96,
#     21:00 x58, 18:00 x37, 22:00 x35 -- a textbook basketball slate.
#   * Read as if already ET, 197 games tip at 00:00 and 96 at 01:00, which
#     no college basketball schedule has ever looked like.
# The name is wrong; the data is UTC. ncaab_odds_pull writes it from the
# Odds API commence_time, which is UTC, and app/index.tsx has always
# consumed it as a commence_time (index.tsx ~3447). This was the only
# reader treating it as local.
#     MLB           no usable column on the context table
# Where there is no trustworthy UTC kickoff the check still fires, at WARNING
# rather than CRITICAL, because "today and unread" is worth saying even when
# hours-to-kickoff is unknown. Guessing a timezone to sharpen a severity is
# how feedback_window_from_runner_clock_is_a_day_ahead happened.
_READ_KICKOFF_COL = {
    'NFL': ('kickoff_utc', True), 'NCAAF': ('kickoff_utc', True),
    'NBA': ('commence_time_utc', True), 'NHL': ('commence_time', True),
    # True: offset-aware UTC, proven on 506/506 rows -- see the block above.
    'NCAAB': ('game_time_et', True), 'MLB': (None, False),
}
_READ_CTX = {'NFL': 'nfl_game_context', 'NCAAF': 'ncaaf_game_context',
             'NBA': 'nba_game_context', 'NHL': 'nhl_game_context',
             'NCAAB': 'ncaab_game_context', 'MLB': 'mlb_game_context'}
#: Inside this many hours to kickoff, an unread game is CRITICAL.
READ_CRITICAL_HOURS = 6.0
#: Outside this many hours, an unread game is not reported at all. The check
#: already looks only at TODAY's ET slate, but "today" begins at 00:00 ET and
#: some sports generate their reads the same morning, so a watchdog running
#: every two hours from midnight would alert for hours every single day and
#: get muted. A detector nobody trusts is worse than no detector. Games with
#: no parseable kickoff are still reported, at WARNING -- see the column map.
READ_WARN_HOURS = 12.0


def _read_parse_ts(v):
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).strip().replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def check_reads_missing_near_kickoff() -> Optional[dict]:
    """Any game on today's ET slate with no jerry_reads long_read."""
    today = _et_today()
    now = datetime.now(timezone.utc)
    crit, warn, per_sport, examples = 0, 0, {}, []
    for sport, tbl in _READ_CTX.items():
        col, is_utc = _READ_KICKOFF_COL.get(sport, (None, False))
        sel = 'game_id,home_team,away_team' + (f',{col}' if col else '')
        g = requests.get(f'{SB}/rest/v1/{tbl}',
                         params={'select': sel, 'game_date': f'eq.{today}',
                                 'limit': '300'},
                         headers=H_READ, timeout=15)
        if g.status_code != 200:
            # Loud, not swallowed: a 400 here would read as "no games today"
            # and the check would pass while blind.
            per_sport[sport] = f'ctx HTTP {g.status_code}'
            continue
        games = g.json() or []
        if not games:
            continue
        r = requests.get(f'{SB}/rest/v1/jerry_reads',
                         params={'select': 'game_id,long_read',
                                 'sport': f'eq.{sport}',
                                 'game_date': f'eq.{today}', 'limit': '400'},
                         headers=H_READ, timeout=15)
        if r.status_code != 200:
            per_sport[sport] = f'jerry_reads HTTP {r.status_code}'
            continue
        read_ok = {str(x.get('game_id')) for x in (r.json() or [])
                   if str(x.get('long_read') or '').strip()}
        missing = [x for x in games if str(x.get('game_id')) not in read_ok]
        if not missing:
            continue
        near, soon, deferred = 0, 0, 0
        for m in missing:
            ts = _read_parse_ts(m.get(col)) if (col and is_utc) else None
            hrs = ((ts - now).total_seconds() / 3600.0) if ts else None
            if hrs is not None and hrs > READ_WARN_HOURS:
                deferred += 1          # still time for the day's cron to run
                continue
            if hrs is not None and hrs <= READ_CRITICAL_HOURS:
                near += 1
            else:
                soon += 1
            if len(examples) < 8:
                examples.append(
                    f"{sport} {m.get('away_team')} @ {m.get('home_team')}"
                    + (f' (kickoff in {hrs:.1f}h)' if hrs is not None
                       else ' (kickoff unknown)'))
        crit += near
        warn += soon
        if near or soon:
            per_sport[sport] = {
                'games': len(games), 'missing': len(missing),
                f'within_{int(READ_CRITICAL_HOURS)}h': near,
                'not_yet_due': deferred}
    if not crit and not warn:
        return None
    return {
        'check_name': 'reads_missing_near_kickoff',
        'severity': 'CRITICAL' if crit else 'WARNING',
        'message': (
            f'{crit + warn} game(s) on today\'s slate have no Jerry read'
            + (f' — {crit} kick off within {int(READ_CRITICAL_HOURS)}h'
               if crit else '')
            + '. Game detail renders jerry_reads.long_read, so these cards '
              'are blank for paying users.'),
        'detail': {'date': today, 'critical': crit, 'warning': warn,
                   'per_sport': per_sport, 'examples': examples,
                   'fix_hint': 'python generate_<sport>_game_reads.py — then '
                               'confirm coverage on jerry_reads, NOT '
                               'jerry_cache'},
    }


# ══ 2026-10-23 · B171 · A LOCKED PICK WHOSE LINE THE MARKET LEFT BEHIND ══
# ANDY: "there is a huge issue in integrity of the opening line / our pick ...
# I am getting so tired of chasing down data integrity issues everyday."
#
# Root cause was LOCK_SLATE_DAYS=7 against an NFL lock window of Thu 8am ET ->
# Mon: next Sunday is exactly 7 days from this Sunday, so the window that
# protects THIS slate also stamped NEXT week's, and a pick froze ~7 days out.
# Measured on the 10-25 slate: NFL lock lead MEDIAN 6.9 days, 10 of 13 spread
# picks locked more than 5 days out, 10 of 13 lines off-market, worst NYG +7
# against a +10.5 close. Fixed by LOCK_SLATE_DAYS=5.
#
# Changing the constant fixes THIS cause. This check is what stops the next
# one, whatever its cause, from reaching Andy before it reaches us: it does
# not care WHY a published line no longer matches the market, only that it
# does not. A pick nobody can bet at the number we printed is the harm, and
# it is measurable directly.
#
# TWO FINDINGS, deliberately in one check, because they are the same incident
# seen from either end:
#   lead  - locked further ahead than the slate window should allow, which is
#           the cause and is actionable before any drift appears
#   drift - the published line versus the market now, which is the effect the
#           user actually sees
#
# The close is expressed FOR THE SIDE WE TOOK, from the sign of our own line
# (positive = we are taking points) and the magnitude of close_spread. That
# needs no per-sport sign convention and is the same arithmetic the server
# CLV path uses. Doing it by magnitude alone is what made the card announce
# "we beat the close by 3.5" about a number 3.5 points worse than the market
# (feedback_magnitude_cannot_express_a_side).
# ══ 2026-10-23 · EXTENDED BEYOND FOOTBALL ══
# ANDY: "Look into Idniana Pacer game same issue as other published 5.5 now
# 10.5 ... i think its wrong on all sports". He was right — it is not a
# football problem.
#
# Dallas @ Indiana: open_spread -5.5, close_spread +10.5. NBA close_spread is
# the HOME handicap (verified 25/25 against the cheaper moneyline, and
# corr -0.393 with home margin), so Indiana OPENED a 5.5-point favourite and
# CLOSED a 10.5-point dog — a 16-point move with the favourite flipping, which
# is a star scratch. Our primary_play still read 'Indiana Pacers -5.5', the
# OPENING number, and the published game_read receipt still held 'Indiana
# Pacers ML' at -216, a price that no longer exists.
#
# So the drift check runs on every sport that stores a spread, not just the
# two it was written for.
_DRIFT_SPORTS = {'NFL': 'nfl_game_context', 'NCAAF': 'ncaaf_game_context',
                 'NBA': 'nba_game_context', 'NCAAB': 'ncaab_game_context'}
#: Lock lead beyond this many days means the lock window overshot its slate.
DRIFT_MAX_LOCK_LEAD_DAYS = 5.5
#: Points of line drift worth reporting at all.
DRIFT_REPORT_PTS = 1.0
#: Drift this large on a game inside DRIFT_IMMINENT_HOURS is CRITICAL -- it is
#: on screen now and cannot be bet at the number shown.
DRIFT_CRITICAL_PTS = 2.0
DRIFT_IMMINENT_HOURS = 72.0


#: Trailing signed number on a published label: "Texas -20.5", "Iowa +8.5".
#: Anchored at the end so a team name carrying digits (76ers) is not read as
#: the line (feedback_parse_a_pick_by_shape_not_vocabulary).
_LABEL_NUM_RE = re.compile(r'([+-]\s?\d+(?:\.\d+)?)\s*$')


def _label_line_number(label) -> Optional[float]:
    """The number a published label prints, or None if it prints none."""
    m = _LABEL_NUM_RE.search(str(label or ''))
    if not m:
        return None
    try:
        return float(m.group(1).replace(' ', ''))
    except ValueError:
        return None


def check_locked_pick_line_drift() -> Optional[dict]:
    """Published spread lines that the market has left behind."""
    now = datetime.now(timezone.utc)
    worst, early, drifted = [], 0, 0
    crit = 0
    crit_started = 0
    sign_bad: list = []
    no_play_drift: list = []
    for sport, tbl in _DRIFT_SPORTS.items():
        # nba_game_context and ncaab_game_context have NO pick_locked_at
        # column, and naming a missing column makes PostgREST 400 the WHOLE
        # select — which would read as "no games" and pass the check while
        # blind. Per-sport column list, as feedback_explicit_select_silent_blanks
        # keeps teaching.
        _cols = ['game_id', 'game_date', 'home_team', 'away_team',
                 'close_spread', 'primary_play']
        if sport in ('NFL', 'NCAAF'):
            _cols += ['pick_locked_at', 'kickoff_utc']
        elif sport == 'NBA':
            _cols += ['commence_time_utc']
        r = requests.get(f'{SB}/rest/v1/{tbl}',
                         params={'select': ','.join(_cols),
                                 'game_date': f'gte.{_et_today()}',
                                 'limit': '400'},
                         headers=H_READ, timeout=20)
        if r.status_code != 200:
            # Reported, never swallowed: a 400 would otherwise read as a clean
            # slate (feedback_green_step_that_writes_nothing).
            worst.append(f'{sport}: ctx HTTP {r.status_code}')
            continue
        for g in (r.json() or []):
            pp = g.get('primary_play') or {}
            if not isinstance(pp, dict):
                continue
            if str(pp.get('type') or '').lower() not in ('rl', 'spread'):
                continue
            if sport in ('NFL', 'NCAAF') and not g.get('pick_locked_at'):
                continue
            # ══ 2026-11-21 · IT SAID "WE PUBLISH" ABOUT UNPUBLISHED PICKS ══
            # This check had no tier filter, so it counted no-plays. After the
            # sign fix, 9 of the 11 drifted picks were PASS or COVERAGE, and
            # ALL THREE remaining CRITICALs were no-plays: Utah State +7 is
            # tier PASS, conviction 40 — an engine pass, not an offer. The
            # message "We publish a number nobody can bet" was describing
            # numbers we never published, and the two genuinely published
            # drifted picks were both under the 2.0 CRITICAL threshold.
            #
            # A no-play that drifts is still worth SEEING (it is the same
            # stale-quote symptom), so it is counted and reported separately
            # rather than dropped — but it cannot raise a CRITICAL about
            # publishing. feedback_a_missing_tier_can_be_the_gate_working
            #
            # The no-play words are defensive_gates' own list MINUS the empty
            # string, deliberately: that gate treats a missing tier as
            # already-unpublished so it fails CLOSED by capping. For a
            # DETECTOR, failing closed is the opposite — an unknown or absent
            # tier must be REPORTED, not silently exempted.
            # feedback_a_gate_reading_an_unselected_column_always_passes
            _tier = str(pp.get('tier') or '').upper()
            _no_play = _tier in ('COVERAGE', 'PASS', 'SKIP', 'LIGHT')
            try:
                ours = float(pp.get('line'))
                mag = abs(float(g.get('close_spread')))
            except (TypeError, ValueError):
                continue
            # ══ 2026-11-21 · MEASURE AGAINST THE NUMBER WE PUBLISHED ══════
            # `primary_play.line` is the number this check compares to the
            # market, but the LABEL is what the user was shown and what the
            # grader settles (verified: 16 of 16 graded receipts whose line
            # and label disagreed in sign were graded at the label). When
            # the two disagree, trusting `line` measures a bet nobody made:
            # defensive_gates' OC-dissent flip rewrote side/label/tier and
            # left `line` on the pre-flip side, so Arkansas @ Texas reported
            # as a 41-point market move -- exactly 2x 20.5 -- when the
            # published pick matched the market to the half-point. Two of
            # five CRITICALs that morning were this, and the message said
            # "we publish a number nobody can bet" about a number we did
            # not publish.
            #
            # The source is fixed and the 48 affected rows repaired, so this
            # is a standing guard, not a workaround: a same-magnitude sign
            # disagreement is reported AS a sign defect and the drift maths
            # uses the published number, so no future writer can turn this
            # class of bug into a phantom market move again.
            # feedback_grade_at_the_published_line
            # feedback_a_detector_can_be_the_defect
            _labn = _label_line_number(pp.get('label'))
            if (_labn is not None and abs(_labn) == abs(ours)
                    and (_labn < 0) != (ours < 0)):
                sign_bad.append(
                    f"{sport} {g.get('away_team')} @ {g.get('home_team')} "
                    f"{str(g.get('game_date'))[:10]}: published "
                    f"{pp.get('label')!r} but primary_play.line is "
                    f"{ours:+g} — same number, wrong side")
                ours = _labn
            lk = _read_parse_ts(g.get('pick_locked_at'))
            ko = _read_parse_ts(g.get('kickoff_utc')
                                or g.get('commence_time_utc'))
            if lk and ko and (ko - lk).total_seconds() / 86400.0 \
                    > DRIFT_MAX_LOCK_LEAD_DAYS:
                early += 1
            # ══ 2026-10-23 · INFERRING THE SIDE UNDERSTATED A 16-POINT MOVE ══
            # This used to guess favourite-vs-dog from the sign of OUR OWN
            # line. That cannot see the market flipping which team is favoured,
            # and Dallas @ Indiana did exactly that: open_spread -5.5,
            # close_spread +10.5, so Indiana went from a 5.5-point favourite to
            # a 10.5-point dog. Guessing from our -5.5 produced "market -10.5"
            # and a 5-point gap, when the true swing is 16 and the market has
            # Indiana +10.5. An understated gap can fall under the CRITICAL
            # threshold and hide the worst cases.
            #
            # The side we took is not a guess -- primary_play.side holds it. So
            # the close for OUR side is derived from the home handicap, using a
            # per-sport convention that was measured rather than assumed:
            #   NFL   close_spread positive = home FAVOURED  -> home hcap = -cs
            #   NCAAF positive = home handicap                -> +cs
            #   NBA   positive = home handicap                -> +cs
            #         (verified 25 of 25 against the cheaper moneyline, and
            #          corr(close_spread, home margin) = -0.393)
            # An unverified sport falls back to the old inference and says so,
            # because guessing a convention is indistinguishable from knowing
            # one (feedback_edge_formula_sign_audit).
            _HOME_HCAP_SIGN = {'NFL': -1.0, 'NCAAF': 1.0, 'NBA': 1.0}
            _sd = str(pp.get('side') or '').upper()
            _sgn = _HOME_HCAP_SIGN.get(sport)
            if _sgn is not None and _sd in ('HOME', 'AWAY'):
                _hh = _sgn * float(g.get('close_spread'))
                close_for_us = _hh if _sd == 'HOME' else -_hh
            else:
                close_for_us = mag if ours > 0 else -mag
            gap = ours - close_for_us          # >0 = our number beats market
            if abs(gap) < DRIFT_REPORT_PTS:
                continue
            hrs = ((ko - now).total_seconds() / 3600.0) if ko else None
            if _no_play:
                no_play_drift.append(
                    f"{sport} {g.get('away_team')} @ {g.get('home_team')} "
                    f"{str(g.get('game_date'))[:10]}: {pp.get('label')!r} "
                    f"tier {_tier}, market {close_for_us:+g} ({gap:+.1f})"
                    + (f', kickoff {hrs:.0f}h' if hrs is not None else ''))
                continue
            drifted += 1
            is_crit = (abs(gap) >= DRIFT_CRITICAL_PTS
                       and hrs is not None and hrs <= DRIFT_IMMINENT_HOURS)
            # ══ 2026-11-21 · "INSIDE 72h" HAD NO LOWER BOUND ═══════════════
            # `hrs <= 72` is true at -3h as well as +3h, so a game that
            # already kicked off counted as imminent: 2 of today's 3
            # CRITICALs were games 1 and 3 hours PAST kickoff. That is still
            # worth a CRITICAL -- a number nobody can bet is on screen
            # either way -- but a started game cannot be re-priced, so the
            # two are counted and labelled separately. The pre-kickoff ones
            # are the only ones anybody can act on, and burying them in a
            # single total is how an actionable one gets read as noise.
            started = is_crit and hrs < 0
            if is_crit:
                crit += 1
                if started:
                    crit_started += 1
            worst.append(
                f"{sport} {g.get('away_team')} @ {g.get('home_team')} "
                f"{str(g.get('game_date'))[:10]}: published {ours:+g}, "
                f"market {close_for_us:+g} ({gap:+.1f})"
                + (f', kickoff {hrs:.0f}h' if hrs is not None else '')
                + ('  <-- unbettable, ALREADY KICKED OFF' if started
                   else '  <-- unbettable and on screen' if is_crit else ''))
    if not drifted and not early and not sign_bad and not no_play_drift:
        return None
    worst.sort(key=lambda s: '<--' not in s)
    return {
        'check_name': 'locked_pick_line_drift',
        'severity': 'CRITICAL' if (crit or sign_bad) else 'WARNING',
        'message': (
            (f'{len(sign_bad)} pick(s) store a line on the side we did NOT '
             f'publish (same number, wrong sign) — a writer is flipping the '
             f'label and leaving the line. ' if sign_bad else '')
            + f'{drifted} locked spread pick(s) carry a line the market has '
            f'moved off'
            + (f', {crit} of them unbettable on a game inside '
               f'{int(DRIFT_IMMINENT_HOURS)}h'
               + (f' ({crit - crit_started} still ahead of kickoff, '
                  f'{crit_started} already started)' if crit_started else '')
               if crit else '')
            + (f'; {early} pick(s) locked more than '
               f'{DRIFT_MAX_LOCK_LEAD_DAYS:g}d before kickoff' if early else '')
            + (f'. {len(no_play_drift)} more drifted at a NO-PLAY tier '
               f'(not published, not counted above)' if no_play_drift else '')
            # Only a CRITICAL earns the "nobody can bet" line. A 1-point gap
            # is worth seeing and is not that claim.
            + ('. We publish a number nobody can bet.' if crit
               else '. No published pick is in critical drift.' if drifted
               else '. No published pick is drifted.')),
        'detail': {'drifted': drifted, 'critical': crit,
                   'critical_pre_kickoff': crit - crit_started,
                   'critical_already_started': crit_started,
                   'line_sign_mismatch': len(sign_bad),
                   'line_sign_mismatch_rows': sign_bad[:10],
                   'no_play_drift': len(no_play_drift),
                   'no_play_drift_rows': no_play_drift[:10],
                   'locked_too_early': early, 'worst': worst[:10],
                   'fix_hint': 'lock_football_slate.py --unlock-beyond-slate '
                               'frees picks outside the slate window; a pick '
                               'already inside it has a published receipt '
                               'whose pick_line is immutable, so refreshing '
                               'it is a RECORDS decision, not a rerun'},
    }

def check_record_discontinuity() -> Optional[dict]:
    """A PUBLISHED RECORD moved by more than the day's results can explain.

    ══ WHY (B172) ══════════════════════════════════════════════════════
    On 2026-10-23 the all-time Sharp went +81.21u -> +36.77u overnight. The
    W-L barely moved; only the pricing basis did. Nothing alerted, nothing was
    logged, and the only detector was Andy reading the card the next morning.

    The test is NOT "units changed" -- units change every day that games
    grade, and an alert on that is noise nobody reads. The test is whether
    units moved further than the NEWLY GRADED picks could account for. A
    record that moves without new results is a methodology change or a bug,
    and both have to be said out loud before a subscriber finds them.

    Budget: a newly graded pick can move units by at most ~1 unit (a loss is
    -1.0; a win at a long price can exceed that, so the allowance is
    deliberately generous at 2.0 per pick) plus a small floor for rounding and
    re-pricing. Anything past that is unexplained.

    Needs two snapshots from snapshot_surface_records.py, so it stays quiet
    until a second ET day lands rather than firing on a cold table.
    """
    r = requests.get(
        f'{SB}/rest/v1/surface_records_history', headers=H_READ, timeout=20,
        params={'select': 'snapshot_date,surface,sport,window_key,wins,'
                          'losses,pushes,units_net',
                'order': 'snapshot_date.desc', 'limit': '2000'})
    if r.status_code == 404:
        return None                      # migration not applied yet
    if r.status_code not in (200, 206):
        # a non-200 is a bug in our call, not a quiet day (B153)
        return {
            'check_name': 'record_discontinuity',
            'severity': 'WARNING',
            'message': (f'cannot read surface_records_history: HTTP '
                        f'{r.status_code} — record movement is UNMONITORED.'),
            'detail': {'status': r.status_code, 'body': r.text[:200]},
        }
    rows = r.json() if isinstance(r.json(), list) else []
    if not rows:
        return None                      # table empty: nothing to compare yet
    days = sorted({str(r.get('snapshot_date')) for r in rows}, reverse=True)
    if len(days) < 2:
        return None                      # one snapshot is not a comparison
    today, prev = days[0], days[1]

    def key(r):
        return (str(r.get('surface')), str(r.get('sport')),
                str(r.get('window_key')))

    now_m = {key(r): r for r in rows if str(r.get('snapshot_date')) == today}
    was_m = {key(r): r for r in rows if str(r.get('snapshot_date')) == prev}
    offenders = []
    for k, now in now_m.items():
        was = was_m.get(k)
        if not was:
            continue
        try:
            u_now = float(now.get('units_net') or 0)
            u_was = float(was.get('units_net') or 0)
            n_now = int(now.get('wins') or 0) + int(now.get('losses') or 0)
            n_was = int(was.get('wins') or 0) + int(was.get('losses') or 0)
        except (TypeError, ValueError):
            continue
        # ══ ROLLING WINDOWS MOVE FROM BOTH ENDS ════════════════════════
        # First live run flagged 12 records; 8 were d7/d30 and all false.
        # d7 is a SLIDING window, so yesterday's oldest day ages out and the
        # record SHRINKS: prop_coverage/ALL/d7 went 1215-1102 -> 1075-977,
        # 265 picks leaving. `max(0, n_now - n_was)` reads that as ZERO new
        # picks and then flags the unit move as unexplained. The budget only
        # ever counted ARRIVALS.
        #
        # So the churn is |n_now - n_was| plus arrivals, and an append-only
        # window (lifetime/epoch) is the only place a DROP is itself a
        # defect -- a lifetime record must never lose a win.
        rolling = k[2] not in ('lifetime', 'epoch')
        churn = abs(n_now - n_was)
        d_units = u_now - u_was
        lost_wins = int(was.get('wins') or 0) - int(now.get('wins') or 0)
        if rolling:
            budget = 2.0 * churn + 1.0
        else:
            # append-only: new picks are the only legitimate source of
            # movement, and losing wins is never legitimate
            budget = 2.0 * max(0, n_now - n_was) + 1.0
            if lost_wins > 0:
                offenders.append({
                    'surface': k[0], 'sport': k[1], 'window': k[2],
                    'units_was': round(u_was, 2), 'units_now': round(u_now, 2),
                    'units_moved': round(d_units, 2),
                    'newly_graded': max(0, n_now - n_was),
                    'explainable_by': 0.0,
                    'WINS_LOST': lost_wins,
                    'record_was': f"{was.get('wins')}-{was.get('losses')}",
                    'record_now': f"{now.get('wins')}-{now.get('losses')}",
                })
                continue
        if abs(d_units) > budget:
            offenders.append({
                'surface': k[0], 'sport': k[1], 'window': k[2],
                'units_was': round(u_was, 2), 'units_now': round(u_now, 2),
                'units_moved': round(d_units, 2),
                'newly_graded': max(0, n_now - n_was),
                'window_churn': churn,
                'explainable_by': round(budget, 2),
                'record_was': f"{was.get('wins')}-{was.get('losses')}",
                'record_now': f"{now.get('wins')}-{now.get('losses')}",
            })
    if not offenders:
        return None
    offenders.sort(key=lambda z: -abs(z['units_moved']))
    worst = offenders[0]
    # A lifetime/epoch window moving is the user-facing headline; a d7 window
    # moving is far less serious, so the severity follows the window.
    # an append-only window losing wins is the serious case
    hard = any(o['window'] in ('lifetime', 'epoch') or o.get('WINS_LOST')
               for o in offenders)
    return {
        'check_name': 'record_discontinuity',
        'severity': 'CRITICAL' if hard else 'WARNING',
        'message': (f'{len(offenders)} published record(s) moved further than '
                    f'new results explain between {prev} and {today}. Worst: '
                    f'{worst["surface"]}/{worst["sport"]}/{worst["window"]} '
                    f'{worst["units_was"]:+} -> {worst["units_now"]:+} '
                    f'({worst["units_moved"]:+}u) on {worst["newly_graded"]} '
                    f'newly graded pick(s).'),
        'detail': {'from': prev, 'to': today, 'offenders': offenders[:12]},
    }


def check_ncaab_name_resolution() -> Optional[dict]:
    """Alert when a live NCAAB team name does not resolve to a canonical school.

    == WHY THIS IS THE THING THAT MAKES IT PERMANENT ======================
    ANDY, 2026-11-03: "Are we going to be able to fix the name issue so it is
    never a problem again?"

    The alias table and ncaab_team_resolver are durable for every school we
    know about, and 2026-11-03 pointed the app at them too, so the server and
    the client now give the same answer on all 467 live names. What was still
    missing is the part that makes it STAY fixed: nothing told us when a feed
    started sending a spelling we have never seen.

    Both failure shapes are SILENT by design, which is correct behaviour and
    exactly why a detector is needed:
      * the server resolver returns None, and the caller skips the row -- so a
        line simply never joins its game
      * the app falls back to stripMascot, so one game card quietly loses its
        Four Factors panel

    Measured when this was written: 0 unresolved of 288 distinct
    ncaab_game_context names and 0 of 186 in line_history. Any number above
    zero is a new spelling, and the fix is one row in ncaab_team_aliases --
    never a constant in the resolver, which is what its docstring says and
    what the 2026-11-03 wrong-school bug came from
    (feedback_prefix_strip_can_name_another_school).

    WARNING, not CRITICAL: a handful of unresolved names costs coverage on
    those games, not correctness, and a permanently-red step is a muted step
    (feedback_a_detector_must_know_the_intentional_case).
    """
    try:
        import ncaab_team_resolver as R
        R.load_aliases()
    except Exception as e:                                   # noqa: BLE001
        return {
            'check_name': 'ncaab_name_resolution',
            'severity': 'WARNING',
            'message': f'ncaab_team_resolver could not load: {e}',
            'detail': {'error': f'{type(e).__name__}: {e}'},
        }

    names = {}
    ctx = requests.get(f'{SB}/rest/v1/ncaab_game_context',
                       params={'select': 'home_team,away_team', 'limit': 1000},
                       headers=H_READ, timeout=30)
    for row in (ctx.json() if ctx.status_code == 200 else []):
        for k in ('home_team', 'away_team'):
            if row.get(k):
                names[row[k]] = names.get(row[k], 0) + 1
    lh = requests.get(f'{SB}/rest/v1/line_history',
                      params={'select': 'matchup', 'sport': 'eq.NCAAB',
                              'limit': 1000},
                      headers=H_READ, timeout=30)
    for row in (lh.json() if lh.status_code == 200 else []):
        m = str(row.get('matchup') or '')
        if ' @ ' in m:
            a, h = m.split(' @ ', 1)
            for n in (a.strip(), h.strip()):
                if n:
                    names[n] = names.get(n, 0) + 1

    if not names:
        return None          # nothing to check -- not a finding
    bad = {}
    for n, cnt in names.items():
        try:
            if R.resolve(n) is None:
                bad[n] = cnt
        except Exception:                                    # noqa: BLE001
            bad[n] = cnt
    if not bad:
        return None
    worst = sorted(bad.items(), key=lambda x: -x[1])[:12]
    return {
        'check_name': 'ncaab_name_resolution',
        'severity': 'WARNING',
        'message': (f'{len(bad)} of {len(names)} live NCAAB team names do not '
                    f'resolve to a canonical school. Each one costs that '
                    f'game its ratings panel and its line join. Fix by '
                    f'adding alt_names to ncaab_team_aliases, never a '
                    f'constant in the resolver.'),
        'detail': {
            'unresolved_count': len(bad),
            'names_checked': len(names),
            'worst': [{'name': n, 'appearances': c} for n, c in worst],
        },
    }


CHECKS = [
    check_ncaab_name_resolution,
    check_record_discontinuity,
    check_ladder_empty,
    check_ensemble_engine_share,
    check_primary_play_stale,
    check_grader_coverage,
    check_sharp_source_dropped,
    check_chalk_dedupe_broken,
    check_jerry_diagnostic_leak,
    check_signal_source_dark,
    check_prime_hit_crash,
    check_prop_volume_thin,
    check_coverage_audit,
    check_ufc_picks_ungraded,
    check_roster_physicality_stale,
    check_supabase_capacity,
    check_workflow_stale,
    check_line_poller_landing_rate,
    check_oc_flip_not_persisted,
    check_context_features_preseason,
    check_signal_wiring,
    check_reads_missing_near_kickoff,
    check_locked_pick_line_drift,
]


def write_alert(alert: dict, run_date: str, dry_run: bool = False) -> None:
    if dry_run:
        return
    payload = {
        'run_date': run_date,
        'check_name': alert['check_name'],
        'severity': alert['severity'],
        'message': alert['message'],
        'detail': alert.get('detail'),
        'last_seen_at': datetime.now(timezone.utc).isoformat(),
    }
    # 2026-08-20 bug fix: on_conflict target must be explicit for
    # PostgREST upsert. Without it, POST with resolution=merge-duplicates
    # 409s on the UNIQUE (run_date, check_name) constraint when re-running
    # the same day (which the workflow does every 2 hrs).
    r = requests.post(f'{SB}/rest/v1/watchdog_alerts?on_conflict=run_date,check_name',
                      headers=H_WRITE, json=payload, timeout=10)
    if r.status_code not in (200, 201, 204):
        print(f'    ✗ write failed {r.status_code}: {r.text[:150]}')


def resolve_stale_alerts(passed_check_names: set, run_date: str,
                         dry_run: bool = False) -> None:
    """Resolve an alert only when ITS OWN check ran this pass and returned
    clean.

    ══ 2026-12-16 · RESOLVED BY ABSENCE, WHICH IS NOT THE SAME THING ══
    The predicate was `check_name not in active_check_names` under the
    docstring "resolved if their check passed this run". Absence from the
    active set is not a pass. Two populations are also absent:

      * a check that CRASHED (see run_all's except branch), and
      * every check this script does not own.

    watchdog_alerts is SHARED with consistency_watchdog.py, which writes to
    it and never resolves anything. So this sweep silently cleared all of
    its alerts on every run. Measured over 30 days:

        watchdogs.py's own 23 checks :  102/289 = 35% resolved, median 19.9h
        consistency_watchdog's checks:   61/61  = 100% resolved, median 1.2h

    61 of 61, inside roughly one 2-hourly cycle, whether or not the problem
    was still there. `--check X` had the same shape at larger scale: it
    resolved the other 22.

    Resolving only what actually ran and passed fixes all three at once.
    """
    if dry_run: return
    # Get all unresolved alerts
    r = requests.get(f'{SB}/rest/v1/watchdog_alerts',
        params={'resolved_at': 'is.null', 'select': 'id,check_name'},
        headers=H_READ, timeout=10)
    unresolved = r.json() if r.status_code == 200 else []
    for a in (unresolved if isinstance(unresolved, list) else []):
        if a.get('check_name') in passed_check_names:
            # Ran this pass and came back clean — resolve
            requests.patch(f'{SB}/rest/v1/watchdog_alerts?id=eq.{a["id"]}',
                headers=H_WRITE,
                json={'resolved_at': datetime.now(timezone.utc).isoformat()},
                timeout=10)


def run_all(dry_run: bool = False, only: Optional[str] = None):
    """Returns (max_severity_rank, crashed_check_names).

    rank: 3 CRITICAL, 2 WARNING, 1 INFO, 0 clean.
    crashed: checks that RAISED and therefore reported nothing. A crash is
    not a pass -- see the note in the except branch below.
    """
    run_date = _et_today()
    print(f'=== watchdogs · {run_date} · dry={dry_run} ===\n')
    active: set = set()
    passed: set = set()
    crashed: list = []
    max_severity_rank = 0
    severity_rank = {'INFO': 1, 'WARNING': 2, 'CRITICAL': 3}
    checks = [c for c in CHECKS if only is None or c.__name__ == f'check_{only}']
    if only and not checks:
        print(f'  no check named "{only}". Available: '
              f'{", ".join(c.__name__.replace("check_","") for c in CHECKS)}')
        return 0
    for check in checks:
        name = check.__name__.replace('check_', '')
        try:
            result = check()
        except Exception as e:
            # ══ 2026-12-16 · A CRASHED CHECK IS NOT A PASS ═══════════════
            # This branch printed one line and `continue`d, which did three
            # things the docstring and the 08-20 exit policy both promised
            # it would not. All three measured, not reasoned:
            #
            #   1. rank was never raised, so the process exited 0 AND the
            #      summary printed "✅ all N checks passed" with N crashed.
            #   2. no alert row was written, so NOTHING anywhere recorded
            #      that the check had not run.
            #   3. the name never entered the set handed to the resolve
            #      sweep, so the check's OUTSTANDING alert was marked
            #      RESOLVED -- a crash erased the very finding it existed
            #      to re-confirm.
            #
            # The 08-20 policy note already reads "Exit 0 unless a CRITICAL
            # trips OR A CHECK ITSELF COULDN'T RUN". The second clause was
            # never implemented. It is now.
            print(f'  ⚠️  {name}: check raised {type(e).__name__}: {e}')
            print(f'  !! {name}: DID NOT RUN — its state is UNKNOWN, not '
                  f'clean ({type(e).__name__}: {e})', file=sys.stderr)
            crashed.append(name)
            write_alert({'check_name': name, 'severity': 'CRITICAL',
                         'message': (f'check did not run — '
                                     f'{type(e).__name__}: {e}'),
                         'detail': {'crashed': True,
                                    'exception': type(e).__name__}},
                        run_date, dry_run=dry_run)
            continue
        if result is None:
            passed.add(name)
            print(f'  ✓  {name}: clean')
            continue
        active.add(result['check_name'])
        sev = result['severity']
        icon = '🚨' if sev == 'CRITICAL' else '⚠️' if sev == 'WARNING' else 'ℹ️'
        print(f'  {icon}  {sev:8s} {name}: {result["message"]}')
        write_alert(result, run_date, dry_run=dry_run)
        max_severity_rank = max(max_severity_rank, severity_rank.get(sev, 0))
    # Only the checks that RAN AND CAME BACK CLEAN may resolve anything.
    resolve_stale_alerts(passed, run_date, dry_run=dry_run)
    if crashed:
        print(f'\n🚨 {len(crashed)}/{len(checks)} checks DID NOT RUN: '
              f'{", ".join(crashed)}')
    if not active and not crashed:
        print(f'\n✅ all {len(checks)} checks passed')
    elif active:
        print(f'\n⚠️  {len(active)}/{len(checks)} checks tripped')
    return max_severity_rank, crashed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--check', help='Run a single check by name')
    ap.add_argument('--fail-on-warning', action='store_true',
                    help='Exit non-zero on WARNING too (for on-demand runs only)')
    args = ap.parse_args()
    rank, crashed = run_all(dry_run=args.dry_run, only=args.check)
    # 2026-08-20: exit-code policy revised. Prior design exited 1 for any
    # WARNING → GitHub Actions marked the workflow "failed" on every run
    # because signal_source_dark is a persistent WARNING waiting on the
    # season-long enrichment work. User rightly said "watchdogs failed
    # again." Alerts live in watchdog_alerts DB rows — the workflow's
    # only job is to CHECK. Exit 0 unless a CRITICAL trips or a check
    # itself couldn't run. --fail-on-warning flag preserved for
    # manual/dev runs where you want the exit code to bubble severity.
    #
    # 2026-12-16: "or a check itself couldn't run" is now actually wired.
    # It was in this note for four months and in no line of code.
    if crashed:
        print(f'\n!! {len(crashed)} check(s) did not run: '
              f'{", ".join(crashed)} — exiting non-zero because their state '
              f'is unknown, not clean', file=sys.stderr)
    if args.fail_on_warning:
        sys.exit(2 if (rank == 3 or crashed) else 1 if rank >= 1 else 0)
    sys.exit(2 if (rank == 3 or crashed) else 0)


if __name__ == '__main__':
    main()
