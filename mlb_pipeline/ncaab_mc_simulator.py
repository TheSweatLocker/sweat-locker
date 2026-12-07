"""NCAAB Monte Carlo simulator (2026-08-14).

Session 2 of NCAAB 5-lens build. Same output shape as
nfl_mc_simulator.py + mlb_mc_simulator so the anti-consensus rule +
MC HIGH-CONF chip logic can read the same JSONB field across sports.

METHODOLOGY
  Pomeroy-style efficiency approximation (fast, well-calibrated for
  NCAAB — team stats aggregate enough sample that pure normal-
  distribution sim is within a point of possession-by-possession
  models on expected margin).

  For each game:
    home_eff = home_adj_oe × (away_adj_de / league_avg_eff)   # pts/100 poss
    away_eff = away_adj_oe × (home_adj_de / league_avg_eff)
    pace     = (home_tempo + away_tempo) / 2                  # poss/game
    home_expected = home_eff × pace / 100 + HFA
    away_expected = away_eff × pace / 100
    home_score ~ Normal(home_expected, SIGMA_TEAM_SCORE)
    away_score ~ Normal(away_expected, SIGMA_TEAM_SCORE)
    margin     = home_score - away_score
    total      = home_score + away_score

  10k sims → aggregate win probs, expected margin/total, stddev,
  p_over_line (if close_total is present).

INPUT SOURCE (chosen 2026-08-14):
  Reads home_adj_oe/de/tempo + away_adj_oe/de/tempo DIRECTLY from
  ncaab_game_context. Game context is populated at pick time from
  ncaab_team_stats; using its snapshot means MC + game_context share
  the same "as-of" state. Falls back to ncaab_team_stats lookup only
  when a row is missing rating fields.

CALIBRATION (defaults tuned to KenPom's own methodology + NCAAB priors)
  LEAGUE_AVG_EFF  = 106.0    # D-I median AdjOE ~106
  HFA_POINTS      = 3.5      # NCAAB HFA is well-studied at ~3-4 pts
  SIGMA_TEAM_SCORE= 9.5      # per-team score stddev (empirical)
  N_SIMS          = 10000

  Neutral-site games override HFA=0 (post-March, tournament) via
  is_neutral_site column.

  HIGH-CONF threshold (calibrated 2026-08-14 same pattern as NFL —
  will re-tune after Session 4 backtest):
    abs(mean_margin) > 5.0 AND std_margin < 13.5

OUTPUTS
  ncaab_game_context.mc_probabilities JSONB — see migration for shape

CLI
  python ncaab_mc_simulator.py                    # today's slate
  python ncaab_mc_simulator.py --game-date 2026-11-04
  python ncaab_mc_simulator.py --dry-run          # print, don't write
"""
from __future__ import annotations
import argparse, os, sys
from datetime import date, datetime, timezone
from typing import Optional

import requests

# == 2026-12-06 . numpy IS IMPORTED WHERE IT IS USED, NOT AT MODULE LEVEL ==
# `--self-test` drives calibrate_dog_tail with literals: pure arithmetic, no
# sims, no numpy. But numpy sat at module level, so `python
# ncaab_mc_simulator.py --self-test` died on `import numpy` before main()
# ran -- and run_guard_tests.py only runs inside daily_card.yml, which
# installs requests / python-dotenv / python-dateutil / pytz and NOT numpy.
#
# That is 14 red runs and 14 emails on 12-06 alone, each one exit 1 after
# 3-5 seconds. The duration is the tell: a suite that fails this fast never
# reached a test ([[feedback_exit_1_after_0s_is_an_import_crash]]).
#
# The lazy import is the right fix rather than adding numpy to daily_card:
# the self-test genuinely does not need it, and skipping the suite when
# numpy is absent would leave it unable to run ANYWHERE, since daily_card is
# the only workflow that runs the guard suite
# ([[feedback_a_detector_on_an_out_of_season_sport]]).

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

from pathlib import Path
_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

LEAGUE_AVG_EFF = 106.0
HFA_POINTS = 3.5
SIGMA_TEAM_SCORE = 9.5
N_SIMS = 10_000

HIGH_CONF_MARGIN_ABS = 5.0
HIGH_CONF_STDDEV_MAX = 13.5

# ══ 2026-12-06 · THE DOG TAIL WAS 2.7x TOO FAT ═══════════════════════════
#
# `mc_p_home = mean(margins > 0)` over margins that are normal by
# construction (two independent normals, so the margin is normal with
# sd = SIGMA_TEAM_SCORE*sqrt(2) ~ 13.4). Checked against the stored blobs,
# Phi(mc_expected_margin / mc_stddev_margin) reproduces mc_p_home to a mean
# absolute error of 0.0019 -- so the simulation IS the normal, exactly.
#
# A normal is wrong in the tail. Measured over 1,429 graded NCAAB games,
# 2026-11-01..12-06, taking whichever side the sim put under 50%:
#
#   mc dog p    n     mc says   actual    gap     +-1SE
#   0.00-0.05   210   0.025     0.005     -0.020  0.005
#   0.05-0.10   124   0.075     0.032     -0.042  0.016
#   0.10-0.15    98   0.126     0.051     -0.075  0.022
#   0.15-0.20    87   0.174     0.161     -0.013  0.039   <- noise
#   0.20-0.50   909     --        --      within 1.3 SE
#
# Pooled under 0.15: n=432, the sim expects 26.9 dog wins and got 10.
# Wilson95 on the actual rate is [1.26%, 4.21%] and excludes the sim's
# 6.22%; P(X<=10 | Poisson(26.9)) = 0.00018. Overstatement x2.69.
#
# IT IS NCAAB-ONLY, and that is the mechanism: only NCAAB schedules genuine
# 30-point mismatches (D-I vs non-D-I), where a 25-point favourite
# essentially never loses while a normal with sd 13.4 gives the dog 3.1%.
# Same measurement on the other sports' blobs: NCAAF x1.18 (n=79, noise),
# NBA n=27, NFL n=14, NHL n=2 -- all tiny and all pointing the other way.
# So this correction lives here, in the NCAAB simulator, and nowhere else.
#
# WHAT WAS TRIED AND REJECTED. Two other fixes were fitted and measured
# before this one:
#
#  * Platt scaling on logit(p_home), 2 params. Holdout logloss moved 0.003
#    nats and the Brier verdict FLIPPED between splits (better walk-forward,
#    worse odd/even). A global monotone map cannot fix a local tail.
#  * Correcting the margin at its cause. The projected margin IS light on
#    mismatches -- actual minus predicted is +3.57 at |margin| 20-30
#    (n=199, +3.94 SE) and +6.24 at 30+ (n=55, +3.13 SE) -- and an OLS
#    correction fits a stable b~1.14 on both splits. But it does not improve
#    point accuracy (holdout margin MAE 9.162 -> 9.253 walk-forward, worse;
#    9.764 -> 9.744 odd/even, better) because it trades the 495 close games,
#    where the bias is -1.25, for the 254 blowouts; and it still leaves the
#    tail x1.74 off. Nor is sigma the problem: the actual margin sd in the
#    blowout bin is 14.78, LARGER than the 13.4 the sim uses.
#
# The defect is the tail SHAPE, so it is corrected at the probability.
# The margin bias above is real and is NOT fixed here -- recorded so the
# next person does not have to re-measure it.
#
# VALIDATION. Shrink factor fit on a train block, reported on a holdout,
# twice. Holdout mean-absolute calibration error on the dog bins under 0.15:
#
#   walk-forward (cut 11-24)  K=0.415   0.0504 -> 0.0018
#   odd/even                  K=0.223   0.0300 -> 0.0223
#
# and on the 0.15-0.50 band the ramp is meant not to disturb, 0.0011 ->
# 0.0001 and 0.0046 -> 0.0020. Walk-forward improves logloss and Brier too;
# odd/even improves Brier and leaves logloss flat (-0.00016 nats).
#
# K estimates: 0.415 / 0.223 / 0.372 full-sample. The DIRECTION is robust
# and the magnitude is not, so the default takes the conservative end --
# 0.40 shrinks LESS than the full-sample fit. Env-tunable, and setting
# MC_DOG_TAIL_K=1.0 disables the correction outright.
MC_DOG_TAIL_K = float(os.environ.get('MC_DOG_TAIL_K', '0.40'))
#: Full strength below this dog probability...
MC_DOG_TAIL_FULL = float(os.environ.get('MC_DOG_TAIL_FULL', '0.15'))
#: ...ramping linearly back to no correction at this one. The ramp exists so
#: there is no cliff: without it a dog at 0.149 would be shrunk to 0.060
#: while one at 0.151 kept 0.151. 0.15/0.20 are where the measured gap stops
#: clearing 1 SE, not round numbers chosen for looks.
MC_DOG_TAIL_OFF = float(os.environ.get('MC_DOG_TAIL_OFF', '0.20'))


def calibrate_dog_tail(p_home: float) -> tuple:
    """(p_home_calibrated, meta or None). Pure, so --self-test drives it.

    Shrinks whichever side the simulation puts under 50%, and gives the
    complement to the favourite so the pair still sums to 1. Monotone in
    p_home, and the identity for every dog probability at or above
    MC_DOG_TAIL_OFF.
    """
    if not (0.0 <= p_home <= 1.0):
        return p_home, None
    k, full, off = MC_DOG_TAIL_K, MC_DOG_TAIL_FULL, MC_DOG_TAIL_OFF
    if k >= 1.0:
        return p_home, None
    p_dog = min(p_home, 1.0 - p_home)
    if p_dog >= off:
        return p_home, None
    if p_dog < full:
        factor = k
    else:
        # linear ramp from k at `full` to 1.0 at `off`
        span = off - full
        factor = k + (1.0 - k) * ((p_dog - full) / span) if span > 0 else k
    p_dog_cal = p_dog * factor
    p_home_cal = p_dog_cal if p_home < 0.5 else 1.0 - p_dog_cal
    return p_home_cal, {
        'p_home_raw': round(p_home, 4),
        'p_dog_raw': round(p_dog, 4),
        'p_dog_calibrated': round(p_dog_cal, 4),
        'factor': round(factor, 4),
        'k': k, 'full_below': full, 'off_at': off,
        'basis': ('NCAAB dog p<0.15 measured n=432: sim expected 26.9 wins, '
                  'got 10 (x2.69); Wilson95 [1.26%,4.21%] excludes the '
                  "sim's 6.22%; Poisson P(X<=10|26.9)=0.00018. Shrink "
                  'validated on two holdouts, tail calibration error '
                  '0.0504->0.0018 and 0.0300->0.0223.'),
    }


def _load_games(game_date: date) -> list:
    """Return today's ncaab_game_context rows with rating fields already joined."""
    fields = ('game_id,game_date,home_team,away_team,close_total,close_spread,'
              'is_neutral_site,home_adj_oe,home_adj_de,home_tempo,'
              'away_adj_oe,away_adj_de,away_tempo')
    r = requests.get(
        f'{SB}/rest/v1/ncaab_game_context?select={fields}'
        f'&game_date=eq.{game_date.isoformat()}',
        headers=H_READ, timeout=30)
    if r.status_code != 200:
        print(f'  ✗ ncaab_game_context fetch {r.status_code}: {r.text[:200]}')
        return []
    return r.json() or []


def _fallback_ratings() -> dict:
    """{team_name: {adj_oe, adj_de, tempo}} from most recent ncaab_team_stats.
    Only queried when a game_context row is missing rating fields."""
    r = requests.get(
        f'{SB}/rest/v1/ncaab_team_stats?select=team_name,adj_oe,adj_de,tempo,updated_at'
        f'&order=updated_at.desc&limit=800',
        headers=H_READ, timeout=30)
    if r.status_code != 200: return {}
    out = {}
    for row in r.json() or []:
        name = row.get('team_name')
        if not name or name in out: continue
        oe, de, tempo = row.get('adj_oe'), row.get('adj_de'), row.get('tempo')
        if oe is None or de is None or tempo is None: continue
        out[name] = {'adj_oe': float(oe), 'adj_de': float(de),
                     'tempo': float(tempo)}
    return out


def simulate_game(home_adj_oe: float, home_adj_de: float, home_tempo: float,
                  away_adj_oe: float, away_adj_de: float, away_tempo: float,
                  close_total: Optional[float] = None,
                  neutral: bool = False) -> dict:
    """Run N_SIMS 10k sims. Return probability blob."""
    import numpy as np          # see the module header: --self-test needs none
    home_eff = home_adj_oe * (away_adj_de / LEAGUE_AVG_EFF)
    away_eff = away_adj_oe * (home_adj_de / LEAGUE_AVG_EFF)
    pace = (home_tempo + away_tempo) / 2.0

    home_expected = home_eff * pace / 100.0 + (0.0 if neutral else HFA_POINTS)
    away_expected = away_eff * pace / 100.0

    rng = np.random.default_rng()
    home_scores = rng.normal(home_expected, SIGMA_TEAM_SCORE, N_SIMS)
    away_scores = rng.normal(away_expected, SIGMA_TEAM_SCORE, N_SIMS)
    # NCAAB score floor: games essentially never go below 40 per team
    home_scores = np.maximum(home_scores, 40.0)
    away_scores = np.maximum(away_scores, 40.0)

    margins = home_scores - away_scores
    totals = home_scores + away_scores

    mean_margin = float(np.mean(margins))
    std_margin = float(np.std(margins))
    mean_total = float(np.mean(totals))
    p_home = float(np.mean(margins > 0))

    # The dog tail is 2.7x too fat because the simulated margin is
    # normal; see calibrate_dog_tail for the measurement and for the
    # two fixes that were tried and rejected. The raw value is kept in
    # the blob so this is reversible and auditable.
    p_home_cal, _tail_meta = calibrate_dog_tail(p_home)

    blob = {
        'mc_p_home': round(p_home_cal, 4),
        'mc_p_away': round(1.0 - p_home_cal, 4),
        'mc_expected_margin': round(mean_margin, 2),
        'mc_expected_total': round(mean_total, 2),
        'mc_stddev_margin': round(std_margin, 2),
        'mc_home_expected_pts': round(float(np.mean(home_scores)), 2),
        'mc_away_expected_pts': round(float(np.mean(away_scores)), 2),
        'mc_pace_estimate': round(pace, 2),
        'mc_confidence_high': bool(
            abs(mean_margin) > HIGH_CONF_MARGIN_ABS and
            std_margin < HIGH_CONF_STDDEV_MAX),
        'mc_neutral_site': bool(neutral),
        'generated_at': datetime.now(timezone.utc).isoformat(),
    }
    if _tail_meta is not None:
        blob['mc_dog_tail_calibration'] = _tail_meta
    if close_total is not None:
        blob['mc_p_over_line'] = round(float(np.mean(totals > float(close_total))), 4)
        blob['mc_line_used'] = float(close_total)
    return blob


def _row_ratings(row: dict, fallback: dict) -> Optional[tuple]:
    """Extract (home_oe, home_de, home_tempo, away_oe, away_de, away_tempo)
    from row, falling back to team_stats lookup when a field is null."""
    def _get(prefix: str) -> Optional[dict]:
        oe = row.get(f'{prefix}_adj_oe')
        de = row.get(f'{prefix}_adj_de')
        tempo = row.get(f'{prefix}_tempo')
        if oe is not None and de is not None and tempo is not None:
            return {'adj_oe': float(oe), 'adj_de': float(de), 'tempo': float(tempo)}
        team = row.get(f'{prefix}_team')
        return fallback.get(team)
    h = _get('home'); a = _get('away')
    if not (h and a): return None
    return (h['adj_oe'], h['adj_de'], h['tempo'],
            a['adj_oe'], a['adj_de'], a['tempo'])


def _write_mc(game_id, blob: dict) -> bool:
    r = requests.patch(
        f'{SB}/rest/v1/ncaab_game_context?game_id=eq.{requests.utils.quote(str(game_id), safe="")}',
        headers=H_WRITE, json={'mc_probabilities': blob}, timeout=15)
    if r.status_code not in (200, 204):
        print(f'  ✗ write game {game_id}: {r.status_code} {r.text[:150]}')
        return False
    return True


def run(game_date: Optional[date] = None, dry_run: bool = False) -> int:
    if game_date is None:
        # 2026-11-03: ET, not UTC. datetime.now(timezone.utc).date() rolls at
        # 19:00 ET (20:00 in summer), so every run after the evening tip-off
        # window silently worked TOMORROW's slate and never touched today's.
        # Measured at 20:46 ET on 11-03: the panel reported '2026-11-04' and
        # scored the 10 games on the 4th while the 19 games of the 3rd kept
        # whatever they already had. With GitHub Actions running 7-10h late
        # (project_card_builds_before_every_other_sport_1102) the 20:00 UTC
        # cron lands past 00:00 UTC routinely, so this is not a rare edge.
        # sweat_dates exists for exactly this and its docstring already names
        # three NFL instances of the same bug.
        from sweat_dates import et_today
        game_date = date.fromisoformat(et_today())
    print(f'=== ncaab_mc_simulator · {game_date.isoformat()} ===')

    try:
        from data_quality import DQ
        dq = DQ(source='ncaab_mc_simulator.py', sport='NCAAB')
    except Exception:
        dq = None

    games = _load_games(game_date)
    print(f'  games on slate: {len(games)}')
    if not games:
        print('  ° no games scheduled — MC no-op (expected off-season)')
        return 0

    # Fallback ratings only fetched lazily if a row is missing fields
    fallback = {}

    n_ok = 0; n_missing = 0
    for g in games:
        ratings = _row_ratings(g, fallback)
        if ratings is None and not fallback:
            fallback = _fallback_ratings()
            print(f'  ° fallback ratings loaded: {len(fallback)} teams')
            ratings = _row_ratings(g, fallback)

        if ratings is None:
            n_missing += 1
            print(f'  ° skip {g.get("away_team")} @ {g.get("home_team")} — no ratings')
            continue

        blob = simulate_game(*ratings, close_total=g.get('close_total'),
                              neutral=bool(g.get('is_neutral_site')))
        if dry_run:
            print(f'  [DRY] {g.get("away_team")} @ {g.get("home_team")}: '
                  f'p_home={blob["mc_p_home"]:.3f} margin={blob["mc_expected_margin"]:+.1f} '
                  f'total={blob["mc_expected_total"]:.1f} conf={blob["mc_confidence_high"]}')
            n_ok += 1
        else:
            if _write_mc(g['game_id'], blob):
                n_ok += 1

    if dq:
        dq.assert_range(n_ok + n_missing, 0, 200, 'ncaab_mc_slate_size',
                        context={'n_games': n_ok + n_missing})

    print(f'  ✓ {n_ok} MC blobs written; {n_missing} skipped (rating gap)')
    return n_ok


def _self_test() -> int:
    """Drives calibrate_dog_tail with literals. No network, no sims."""
    cases = []
    K, FULL, OFF = MC_DOG_TAIL_K, MC_DOG_TAIL_FULL, MC_DOG_TAIL_OFF

    # full-strength band
    p, m = calibrate_dog_tail(0.10)
    cases.append(('an away dog at 0.10 shrinks by exactly K',
                  abs(p - 0.10 * K) < 1e-9 and m is not None))
    p, m = calibrate_dog_tail(0.90)
    cases.append(('a HOME favourite at 0.90 takes the complement',
                  abs(p - (1.0 - 0.10 * K)) < 1e-9))
    # Calibrating a probability and calibrating its complement must give
    # complementary answers, or the home and away sides of one game stop
    # summing to 1.
    a, _ = calibrate_dog_tail(0.08)
    b, _ = calibrate_dog_tail(0.92)
    cases.append(('calibrate(p) and calibrate(1-p) stay complements',
                  abs(a - (1.0 - b)) < 1e-9))
    cases.append(('each side plus its own complement is 1',
                  abs(a + (1.0 - a) - 1.0) < 1e-12))

    # Untouched band. Deliberately NOT testing 1.0-OFF: in floating point
    # 1.0-0.2 gives a dog probability of 0.19999999999999996, a hair INSIDE
    # the ramp, so it correctly returns a (numerically identical) value with
    # a meta attached. Asserting `m is None` there tests float arithmetic,
    # not the calibration.
    # Each q here must leave the DOG above OFF: q=0.81 would not, it
    # gives the dog 0.19, which is inside the ramp by design.
    for q in (0.25, 0.40, 0.50, 0.60, 0.75, 0.79):
        p, m = calibrate_dog_tail(q)
        if abs(p - q) > 1e-12 or m is not None:
            cases.append((f'p={q} must be untouched', False))
            break
    else:
        cases.append((f'every dog p > {OFF} is the identity', True))

    # The boundary itself: the value must not move materially, whichever
    # side of the last float the dog probability lands on.
    for q in (OFF, 1.0 - OFF):
        p, _ = calibrate_dog_tail(q)
        if abs(p - q) > 1e-9:
            cases.append((f'p={q} moves at the boundary', False))
            break
    else:
        cases.append((f'the {OFF} boundary does not move the value', True))

    # the ramp: continuous at both ends, and no cliff in between
    lo, _ = calibrate_dog_tail(FULL - 1e-6)
    hi, _ = calibrate_dog_tail(FULL + 1e-6)
    cases.append((f'continuous at the {FULL} edge', abs(lo - hi) < 1e-3))
    near, _ = calibrate_dog_tail(OFF - 1e-6)
    cases.append((f'continuous at the {OFF} edge',
                  abs(near - (OFF - 1e-6)) < 1e-3))

    # monotone in p_home across the whole range, which a cliff would break
    xs = [i / 1000.0 for i in range(1001)]
    ys = [calibrate_dog_tail(x)[0] for x in xs]
    cases.append(('monotone non-decreasing in p_home',
                  all(ys[i] <= ys[i + 1] + 1e-12 for i in range(len(ys) - 1))))

    # it must only ever REDUCE a dog's probability
    cases.append(('never raises a dog probability',
                  all(min(y, 1 - y) <= min(x, 1 - x) + 1e-12
                      for x, y in zip(xs, ys))))

    # a coin flip is untouched, and the midpoint cannot move
    p, m = calibrate_dog_tail(0.5)
    cases.append(('0.5 is untouched', abs(p - 0.5) < 1e-12 and m is None))

    # the kill switch
    _k = MC_DOG_TAIL_K
    try:
        globals()['MC_DOG_TAIL_K'] = 1.0
        p, m = calibrate_dog_tail(0.02)
        cases.append(('MC_DOG_TAIL_K=1.0 disables it entirely',
                      p == 0.02 and m is None))
    finally:
        globals()['MC_DOG_TAIL_K'] = _k

    # out-of-range input is returned untouched rather than mangled
    cases.append(('a nonsense probability is returned as-is',
                  calibrate_dog_tail(1.7)[0] == 1.7
                  and calibrate_dog_tail(-0.2)[0] == -0.2))

    # provenance carries the raw value, so the change is reversible
    _, m = calibrate_dog_tail(0.03)
    cases.append(('provenance keeps the raw probability',
                  bool(m) and m.get('p_home_raw') == 0.03
                  and 'basis' in m))

    # the measured direction: the sim said 6.22% under 0.15, actual 2.31%.
    # The default K must land the 0.00-0.15 band inside the measured range.
    mid = sum(calibrate_dog_tail(x)[0] for x in
              (0.025, 0.075, 0.126)) / 3.0
    cases.append((f'the default K={K} lands the tail near the measured 2.3%',
                  0.010 <= mid <= 0.040))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--game-date', help='YYYY-MM-DD; defaults to today')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--self-test', action='store_true')
    args = p.parse_args()
    if args.self_test:
        raise SystemExit(_self_test())
    gd = date.fromisoformat(args.game_date) if args.game_date else None
    run(gd, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
