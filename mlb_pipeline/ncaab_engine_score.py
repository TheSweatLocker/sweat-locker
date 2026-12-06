# -*- coding: utf-8 -*-
"""Score tonight's NCAAB games with the composite engine, BEFORE tip.

== WHY THIS EXISTS ==================================================
ncaab_engine_v1.py is the backtest. It says the composite's most
confident fifth covered 56.8% on average across 24 configurations and
cleared break-even in 21 of them, while betting everything it says is
nothing (51.8%).

All of that is a backtest: one season, overlapping configurations, a
per-config top-band n of 74-127. It is not the same as the engine having
made money going forward, and no amount of re-running it will make it
so. The only thing that converts a backtest into a record is writing the
answer down before the game, every game, and grading it later.

So this fits on every graded game available and writes a score for every
UNPLAYED game onto ncaab_game_context.engine_score.

== WHAT IS ALLOWED TO BE CALLED A PLAY ==============================
  spread, band=top20   ->  shipped=true
  everything else      ->  shipped=false

Totals are scored and stored but NEVER shipped. 18 of 24 configurations
cleared break-even on totals, but the outcome spread was 5.9pp against
spread's 3.1pp and the earliest cutoff put the top band at 45.7%. A
result that moves with where the train/test line falls is not a result
yet ([[feedback_a_rolling_window_outlives_the_season]]).

== THE ONE RULE THAT MAKES THE RECORD REAL ==========================
A game that has already tipped is SKIPPED. A score written after the
ball is in the air is not a prediction, and this is the exact defect
that faked a 57.7% source earlier tonight -- 344 of 376 external rows
stored at or after tip
([[feedback_external_picks_are_21pct_recorded_after_tipoff]]).

  python ncaab_engine_score.py --dry-run
  python ncaab_engine_score.py
  python ncaab_engine_score.py --game-date 2026-12-01
"""
from __future__ import annotations
import argparse
import importlib.util
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import requests

_HERE = Path(__file__).parent
# == 2026-12-06 - THIS open() WAS UNGUARDED AND CI HAS NO .env ==
# `.env` is gitignored, so on a GitHub runner the file does not exist and the
# bare open() raised FileNotFoundError at import. The workflow step carries
# `continue-on-error: true`, so the run stayed green while the script never
# executed a single line.
#
# Measured from workflow_heartbeat: `ncaab_engine_score.py - exit 1 after 0s`
# on EVERY ncaab_pipeline full/card_only run from 2026-12-01 onward, which is
# every run since this file was added on 11-30 (d43a456a). It has never once
# written a row from CI. The dates where ncaab_game_context.engine_score is
# populated (12-01, 12-02, 12-05, 12-06) were all written by hand from this
# machine; 12-03 reads 0/24 and 12-04 reads 14/18, which is what the column
# looks like with no scheduled writer at all.
#
# `exit 1 after 0s` is the signature of an import crash, not a data problem
# ([[feedback_exit_1_after_0s_is_an_import_crash]]) - the duration is the
# tell, and it sat in the heartbeat table for five days.
#
# Every other NCAAB script in this chain already guards with
# `if _env.exists()` and takes credentials from the environment the workflow
# injects. This one now matches. The os.environ[...] reads below still raise
# when credentials are absent from BOTH sources, which is the correct
# failure: a missing key is fatal, a missing .env is not.
_env = _HERE / '.env'
if _env.exists():
    for _l in _env.read_text().split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
K = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_READ = {'apikey': K, 'Authorization': f'Bearer {K}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

VERSION = 'ncaab_engine_v1'
MIN_FILL = 0.80          # the feature set that was most stable in the sweep
TOP_BAND = 0.20          # the fifth the backtest measured


def _load_engine():
    spec = importlib.util.spec_from_file_location(
        'eng', str(_HERE / 'ncaab_engine_v1.py'))
    m = importlib.util.module_from_spec(spec)
    _argv = sys.argv
    sys.argv = ['ncaab_engine_v1.py']
    try:
        spec.loader.exec_module(m)
    finally:
        sys.argv = _argv
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--game-date', default=None)
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    gd = a.game_date
    if not gd:
        try:
            from sweat_dates import et_today
            gd = et_today()
        except Exception:                                      # noqa: BLE001
            gd = str(date.today())

    eng = _load_engine()
    print(f'=== ncaab_engine_score · {gd} · {VERSION} ===')

    ctx = eng.page('ncaab_game_context', '*')
    res = eng.page('ncaab_game_results',
                   'game_date,home_team,away_team,home_score,away_score')
    ext = eng.page('external_picks',
                   'game_id,source,surface,pick_side,pulled_at',
                   {'sport': 'eq.NCAAB'})
    ext_by = {}
    for e in ext:
        ext_by.setdefault(e.get('game_id'), []).append(e)

    def key(x):
        return (str(x.get('game_date'))[:10], str(x.get('home_team')),
                str(x.get('away_team')))

    rmap = {key(x): x for x in res if x.get('home_score') is not None}

    # ── training set: every graded game ──────────────────────────
    feats, y_sp, y_to, fit_dates = [], [], [], []
    for c in ctx:
        r = rmap.get(key(c))
        cs, ct = eng.f(c.get('close_spread')), eng.f(c.get('close_total'))
        if not r:
            continue
        hs, as_ = eng.f(r['home_score']), eng.f(r['away_score'])
        if None in (hs, as_):
            continue
        sv = ((hs - as_) + cs) if cs is not None else None
        tv = ((hs + as_) - ct) if ct is not None else None
        if sv is None or abs(sv) < 1e-9:
            continue
        feats.append(eng.build_features(c, ext_by))
        y_sp.append(1 if sv > 0 else 0)
        y_to.append(None if (tv is None or abs(tv) < 1e-9)
                    else (1 if tv > 0 else 0))
        fit_dates.append(str(c.get('game_date'))[:10])
    if len(feats) < 300:
        raise SystemExit(f'  only {len(feats)} graded games — refusing to '
                         f'fit; a thin fit written to every row is worse '
                         f'than no score')
    fit_through = max(fit_dates)
    print(f'  fit on {len(feats)} graded games through {fit_through}')

    names = sorted({k for f_ in feats for k in f_})
    fill = {n: sum(1 for f_ in feats if f_.get(n) is not None) / len(feats)
            for n in names}
    keep = [n for n in names if fill[n] >= MIN_FILL]
    med = {}
    for n in keep:
        vals = [f_[n] for f_ in feats if f_.get(n) is not None]
        med[n] = float(np.median(vals)) if vals else 0.0

    def matrix(rowset):
        X = np.zeros((len(rowset), len(keep)))
        for i, f_ in enumerate(rowset):
            for j, n in enumerate(keep):
                v = f_.get(n)
                X[i, j] = med[n] if v is None else v
        return X

    Xf = matrix(feats)
    mu, sd = Xf.mean(0), Xf.std(0)
    sd = np.where(sd < 1e-9, 1.0, sd)
    Zf = (Xf - mu) / sd
    print(f'  features: {len(keep)} (fill >= {MIN_FILL:.0%})')

    from sklearn.ensemble import GradientBoostingClassifier

    def train(target):
        idx = [i for i, v in enumerate(target) if v is not None]
        m = GradientBoostingClassifier(n_estimators=120, max_depth=2,
                                       learning_rate=0.05, random_state=7)
        m.fit(Zf[idx], np.array([target[i] for i in idx]))
        return m

    m_sp = train(y_sp)
    m_to = train(y_to)

    # ── score the slate ──────────────────────────────────────────
    now = datetime.now(timezone.utc)
    slate = [c for c in ctx if str(c.get('game_date'))[:10] == gd]
    live, tipped = [], 0
    for c in slate:
        tip = str(c.get('game_time_et') or '')
        started = False
        if tip:
            try:
                t = datetime.fromisoformat(tip.replace('Z', '+00:00'))
                started = now >= t
            except ValueError:
                started = False
        if started or key(c) in rmap:
            tipped += 1
            continue
        live.append(c)
    print(f'  slate {len(slate)} · already tipped or final {tipped} · '
          f'scoring {len(live)}')
    if not live:
        print('  nothing left to score before tip — this is correct, not '
              'a failure')
        return 0

    Xs = matrix([eng.build_features(c, ext_by) for c in live])
    Zs = (Xs - mu) / sd
    p_sp = m_sp.predict_proba(Zs)[:, 1]
    p_to = m_to.predict_proba(Zs)[:, 1]
    conf_sp = np.abs(p_sp - 0.5)
    k = max(1, int(round(len(live) * TOP_BAND)))
    top_idx = set(np.argsort(-conf_sp)[:k].tolist())

    print(f'\n  {"game":40s} {"p(home cov)":>12s} {"side":>6s} '
          f'{"band":>7s} {"ship":>5s} {"p(over)":>8s}')
    ok = fail = n_shipped = 0
    for i, c in enumerate(live):
        band = ('top20' if i in top_idx
                else ('mid' if conf_sp[i] >= 0.05 else 'low'))
        side = 'HOME' if p_sp[i] > 0.5 else 'AWAY'
        # ══ 2026-12-01 · THE BAND ALONE IS NOT THE EDGE ══════════════════
        # Andy: "there needs to be balance, balance as need to reflect the
        # actual data." Chasing that produced a sharper result than the
        # balance question itself.
        #
        # Shipping on band alone offered 10 of 52 games today. Decomposed
        # pooled over three holdout cutoffs, against the right null (backing
        # that same side blindly in the same bucket), the band's edge lives
        # in ONE line bucket:
        #
        #   bucket  tier   side   n    band    null    delta
        #   0-6     top20  FAV    72   62.5%   48.7%   +13.8pp
        #   0-6     top20  DOG   105   60.0%   51.6%    +8.4pp
        #   6-12    top20  DOG    53   56.6%   58.8%    -2.2pp   <- NEGATIVE
        #   6-12    top20  FAV    20   40.0%   41.1%    -1.1pp
        #   20+     top20  DOG    29   51.7%   54.6%    -2.8pp   <- NEGATIVE
        #   20+     top20  FAV    26   42.3%   45.1%    -2.8pp   <- NEGATIVE
        #
        # A 56.6% hit rate in the 6-12 bucket looks like a winner and is
        # WORSE than betting every dog in that bucket. That is the whole
        # reason the null has to be the same side in the same bucket rather
        # than 52.38% ([[feedback_a_fade_needs_a_negative_correlation]]).
        #
        # So the gate is band AND bucket. 10 shipped becomes 5, and the two
        # plays this would have put in front of Andy at 20+ -- including the
        # engine's single most confident pick of the day, Iowa St. -42.5 --
        # are refused by measurement instead of by my judgement.
        #
        # 12-20 is left out because every cell there is n<=41 and the two
        # top20 cells are n=14 and n=18. Not rejected, unmeasured; revisit
        # when the forward sample fills it ([[feedback_verdicts_issued_without_a_sample_size]]).
        cs_i = eng.f(c.get('close_spread'))
        absl = abs(cs_i) if cs_i is not None else None
        bucket = (None if absl is None else
                  ('0-6' if absl < 6 else '6-12' if absl < 12
                   else '12-20' if absl < 20 else '20+'))
        shipped = (band == 'top20' and bucket == '0-6')
        if shipped:
            n_shipped += 1
        why = None
        if band == 'top20' and not shipped:
            why = (f'top20 band but line bucket {bucket}: pooled over three '
                   f'cutoffs this bucket sits at or below the base rate of '
                   f'the side being picked, so the band has no measured edge '
                   f'here' if bucket in ('6-12', '20+') else
                   f'top20 band but line bucket {bucket} is unmeasured '
                   f'(n<=41 pooled, top20 cells n=14 and n=18)')
        blob = {
            'version': VERSION,
            'scored_at': now.isoformat(),
            'fit_through': fit_through,
            'fit_n': len(feats),
            'n_features': len(keep),
            'spread': {
                'p_home_cover': round(float(p_sp[i]), 4),
                'confidence': round(float(conf_sp[i]), 4),
                'side': side,
                'team': (c.get('home_team') if side == 'HOME'
                         else c.get('away_team')),
                'band': band,
                'line_bucket': bucket,
                'shipped': shipped,
                'why_not_shipped': why,
                'backtest': {'top20_mean_hit': 56.8, 'top20_configs': '21/24',
                             'all_games_hit': 51.8, 'break_even': 52.38,
                             'gate': 'band=top20 AND line_bucket=0-6',
                             'cell_vs_null_0_6_fav': '+13.8pp (n=72)',
                             'cell_vs_null_0_6_dog': '+8.4pp (n=105)',
                             'cell_vs_null_6_12_dog': '-2.2pp (n=53)',
                             'cell_vs_null_20plus_fav': '-2.8pp (n=26)'},
            },
            'total': {
                'p_over': round(float(p_to[i]), 4),
                'confidence': round(float(abs(p_to[i] - 0.5)), 4),
                'side': 'OVER' if p_to[i] > 0.5 else 'UNDER',
                'band': 'shadow',
                'shipped': False,
                'why_not_shipped': 'totals cleared break-even in 18 of 24 '
                                   'configurations but with a 5.9pp spread '
                                   'and a 45.7% worst case — shadow until '
                                   'a forward sample settles it',
            },
        }
        print(f"  {str(c.get('away_team'))[:18] + ' @ ' + str(c.get('home_team'))[:18]:40s} "
              f"{p_sp[i]:11.3f} {side:>6s} {band:>7s} "
              f"{'YES' if shipped else '-':>5s} {p_to[i]:7.3f}")
        if a.dry_run:
            ok += 1
            continue
        gid = requests.utils.quote(str(c.get('game_id')), safe='')
        r = requests.patch(
            f'{SB}/rest/v1/ncaab_game_context?game_id=eq.{gid}',
            headers=H_WRITE, json={'engine_score': blob}, timeout=20)
        if r.status_code in (200, 204):
            ok += 1
        else:
            fail += 1
            print(f'    x {c.get("game_id")}: {r.status_code} '
                  f'{r.text[:140]}')

    print(f"\n  {'would write' if a.dry_run else 'wrote'} {ok}  failed "
          f"{fail}  ·  shipped plays: {n_shipped} of {len(live)}")
    print(f"  top20 band held {k} game(s); {n_shipped} sit in the 0-6 "
          f"bucket the edge was measured in. The other {k - n_shipped} "
          f"are refused by the bucket gate, not by judgement.")
    if a.dry_run:
        print('  DRY RUN — nothing written.')
    return 1 if fail else 0


if __name__ == '__main__':
    raise SystemExit(main())
