# -*- coding: utf-8 -*-
"""NCAAB lens panel v1 -- four genuinely independent reads, each explained.

== WHAT THIS REPLACES (2026-11-30) ==================================
The old panel claimed three independent rating systems. Its margin was,
by algebra, the KenPom lens's margin divided by two:

    home_pts - away_pts
      = [(h_oe + a_de) - (a_oe + h_de)] / 2 / 100 * pace
      = [(h_oe - h_de) - (a_oe - a_de)] / 2 / 100 * pace
      = adj_em_gap / 2 / 100 * pace            (adj_em IS adj_oe - adj_de)

Measured: corr 1.0, ratio exactly 0.5. The numbers only differed because
torvik's snapshot was 26 days stale, haslam covered 6 teams, and MC added
simulation noise. Residual-vs-market correlation panel-vs-MC: +0.8093.
Lag and noise are not a perspective.

This writer ships the roster that `ncaab_lens_fit.py` selected and proved
on a holdout, using the coefficients that file emits. Nothing here is
hand-chosen; the lens definitions are IMPORTED from that file so there is
exactly one copy of each formula
([[feedback_the_client_reimplements_the_pipeline_math]]).

== THE ROSTER (holdout 2026-11-21 onward) ===========================
SPREAD, residual-vs-market correlations 0.02 to 0.21 between the four:
  ratings   MAE  9.72  n=421   net efficiency gap at this game's pace
  style     MAE 10.77  n=421   four factors -- how they win
  market    MAE  9.57  n=418   line movement + money-vs-tickets
  physical  MAE 11.88  n=408   height, frontcourt size, experience
  (form REJECTED: residual r=+0.864 with style -- the same lens twice)

TOTAL:
  market    MAE 13.47  n=419   total movement + over/under money
  effsum    MAE 13.71  n=422   sum of all four ratings at pace
  form      MAE 14.84  n=269   how this pairing's games have scored
  (style REJECTED: residual r=+0.806 with effsum. physical REJECTED:
   r=+0.905 with form.)

  NOTE on the totals roster: style-total was accepted on the first pass
  and rejected on the second. The first effsum carried a standalone `pace`
  feature that is already inside its main term, and the fit answered that
  collinearity with +10.49 against -27.25 -- large opposing weights that
  also made the on-screen explanation nonsense. Dropping the duplicate
  feature improved effsum (MAE 13.87 -> 13.71, bias +2.01 -> -0.87) and
  revealed that style-total had been separate only from effsum's overfit,
  not from effsum. The earlier acceptance was an artifact
  ([[feedback_measure_the_inputs_before_reweighting]]).

== WHAT THE ENGINE MAY AND MAY NOT DO WITH THIS =====================
Measured on a 558-game holdout the blend never saw, graded at the close:

    4/4 lens agreement   45.9%   n=157   z=-1.64
    3/4 lens agreement   49.8%   n=249   z=-0.81

Agreement runs the WRONG WAY. When four independent lenses all disagree
with the line, the line is usually right and they are missing news. The
live resolver promotes 4/4 agreement to PRIME; on this evidence that rule
has it backwards. So `engine_guidance.agreement_promotes` is False and
this blob carries the measurement with it, rather than leaving a surface
to infer a promotion from ([[feedback_a_tier_cap_is_not_a_gate]]).

Nor does the consensus beat the close: anchored and shrunk, it improved
holdout MAE by +0.002 points on n=302, and the shrink coefficient flips
sign between splits (+0.159 / -0.097), which is noise around zero.

So this panel is for SHOWING the reader four real, differing perspectives
and for capping confidence -- not for manufacturing an edge.

CLI
  python ncaab_lens_panel.py                       # today
  python ncaab_lens_panel.py --game-date 2026-11-30
  python ncaab_lens_panel.py --dry-run             # print, write nothing
  python ncaab_lens_panel.py --all-dates           # backfill every row
"""
from __future__ import annotations
import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import requests

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:                                              # noqa: BLE001
    pass

from ncaab_lens_fit import (SPREAD_LENSES, TOTAL_LENSES, _f,   # noqa: E402
                            NCAAB_LEAGUE_AVG_TEMPO)

SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}

COEFFS_PATH = Path(__file__).parent / 'ncaab_lens_coeffs.json'
PANEL_VERSION = 'lens_panel_v1_2026-11-30'

# Reader-facing names. The engine keys stay short; these are what a casual
# bettor sees on the card, and they say what the lens LOOKS AT, not how it
# is built.
LABELS = {
    'ratings': 'Efficiency',
    'style': 'Style & Four Factors',
    'market': 'Money & Line Move',
    'physical': 'Size & Experience',
    'effsum': 'Scoring Environment',
    'form': 'Recent Form',
}

# Measured agreement behaviour, carried with every row so no downstream
# surface has to guess. See the module docstring for the holdout.
ENGINE_GUIDANCE = {
    'agreement_promotes': False,
    'measured_4of4_cover_pct': 45.9,
    'measured_4of4_n': 157,
    'measured_3of4_cover_pct': 49.8,
    'measured_3of4_n': 249,
    'holdout_n': 558,
    'note': 'Lens agreement is NOT confirmation: 4/4 agreement covered '
            '45.9% (n=157) against 49.8% at 3/4 (n=249) on a 558-game '
            'holdout. Agreement may cap confidence; it must not promote a '
            'tier. The consensus also does not beat the close (+0.002 MAE, '
            'n=302), so this panel is a perspective surface, not an edge.',
}


def _load_coeffs() -> dict:
    if not COEFFS_PATH.exists():
        raise SystemExit(
            f'missing {COEFFS_PATH.name} -- run:\n'
            f'  python ncaab_lens_fit.py --emit-json {COEFFS_PATH.name}')
    return json.loads(COEFFS_PATH.read_text())


def _page(table: str, cols: str, extra=None, cap: int = 60000) -> list:
    out, off = [], 0
    while off < cap:
        p = {'select': cols, 'limit': 1000, 'offset': off}
        if extra:
            p.update(extra)
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ,
                         timeout=180, params=p)
        if r.status_code != 200:
            raise RuntimeError(f'{table} {r.status_code} {r.text[:200]}')
        b = r.json() or []
        out += b
        off += len(b)
        if len(b) < 1000:
            break
    return out


def _baseline_label(baseline: str, target: str) -> str:
    """Name the intercept honestly.

    The features are standardized, so the intercept is the average OUTCOME
    on the fitting sample -- and in November college basketball that average
    is large and positive, because the slate is full of home guarantee
    games. Without this line on screen the arithmetic does not add up: a
    lens can show `net efficiency gap -7.07` and still project the home
    team +3.46, which reads as a bug rather than as a baseline
    ([[feedback_a_constant_offset_reads_like_an_edge]]).
    """
    if baseline != 'model':
        return ('baseline: how far the closing line has missed on average '
                'this season')
    if target == 'spread':
        return 'baseline: average home margin on this season’s slate'
    return 'baseline: average total on this season’s slate'


def _venue_label(is_neutral: bool) -> str:
    return ('venue: neutral site' if is_neutral
            else 'venue: true home court')


def project_one(spec_json: dict, feats, ctx_row: dict, market: float | None,
                target: str = 'spread'):
    """One lens's read on one game, WITH its per-feature contributions.

    Returns None when an input the lens needs is missing. A lens that
    cannot see the game says nothing; it never substitutes zero
    ([[feedback_a_null_never_reaches_a_gate]]).
    """
    v = feats(ctx_row)
    if v is None:
        return None
    w = np.array(spec_json['w'], float)
    mu = np.array(spec_json['mu'], float)
    sd = np.array(spec_json['sd'], float)
    x = np.array(v, float)
    if not (len(x) == len(mu) == len(sd) == len(w) - 1):
        return None
    z = (x - mu) / sd
    contrib = w[:-1] * z                      # points per feature
    raw = float(contrib.sum() + w[-1])
    if spec_json['baseline'] == 'model':
        proj = raw
    else:
        if market is None:
            return None
        proj = float(market) + raw
    fnames = spec_json.get('fnames') or []
    drivers = []
    for i, cpt in enumerate(contrib):
        nm = fnames[i] if i < len(fnames) else f'feature {i}'
        if nm == 'neutral site':
            nm = _venue_label(bool(ctx_row.get('is_neutral_site')))
        drivers.append({'feature': nm, 'points': round(float(cpt), 2),
                        'input': round(float(x[i]), 3)})
    drivers.sort(key=lambda d: -abs(d['points']))
    # the intercept goes FIRST and is marked, so the column adds up to the
    # projection on screen instead of looking like a missing term
    drivers.insert(0, {
        'feature': _baseline_label(spec_json['baseline'], target),
        'points': round(float(w[-1]), 2),
        'is_baseline': True,
        'relative_to': ('the closing line' if spec_json['baseline'] != 'model'
                        else 'zero')})
    return {'projection': round(proj, 2),
            'baseline_points': round(float(w[-1]), 2),
            'drivers': drivers}


def build_panel(coeffs: dict, c: dict) -> dict | None:
    """The whole blob for one game, or None if neither market side exists."""
    cs, ct = _f(c.get('close_spread')), _f(c.get('close_total'))
    mkt_margin = (-cs) if cs is not None else None
    out = {'version': PANEL_VERSION,
           'computed_at': datetime.now(timezone.utc).isoformat(),
           'coeffs_holdout_cutoff': coeffs.get('holdout_cutoff'),
           'engine_guidance': ENGINE_GUIDANCE}

    for target, book, market, line_name in (
            ('spread', SPREAD_LENSES, mkt_margin, 'close_spread'),
            ('total', TOTAL_LENSES, ct, 'close_total')):
        blk = coeffs.get(target) or {}
        lenses_j = blk.get('lenses') or {}
        hold = blk.get('holdout') or {}
        reads = []
        for name in blk.get('accepted') or []:
            sj = lenses_j.get(name)
            spec = book.get(name)
            if not sj or not spec:
                continue
            got = project_one(sj, spec['feats'], c, market, target)
            if got is None:
                reads.append({'name': name, 'label': LABELS.get(name, name),
                              'reporting': False,
                              'why_silent': 'inputs this lens needs are '
                                            'missing for this game',
                              'what': sj.get('what')})
                continue
            h = hold.get(name) or {}
            edge = (round(got['projection'] - market, 2)
                    if market is not None else None)
            if target == 'spread':
                side = (None if edge is None
                        else ('HOME' if edge > 0 else 'AWAY'))
            else:
                side = (None if edge is None
                        else ('OVER' if edge > 0 else 'UNDER'))
            reads.append({
                'name': name, 'label': LABELS.get(name, name),
                'reporting': True,
                'projection': got['projection'],
                'edge_vs_market': edge,
                'side': side,
                'what': sj.get('what'),
                'drivers': got['drivers'],
                'track_record': {'holdout_mae': h.get('holdout_mae'),
                                 'holdout_n': h.get('holdout_n'),
                                 'fit_n': sj.get('fit_n')},
            })
        live = [r for r in reads if r.get('reporting')]
        vals = [r['projection'] for r in live]
        sides = [r['side'] for r in live if r['side']]
        d = {
            'market_line': (round(market, 2) if market is not None else None),
            'market_line_column': line_name,
            'lens_count': len(live),
            'lenses_silent': len(reads) - len(live),
            'reads': reads,
        }
        if vals:
            d['consensus'] = round(sum(vals) / len(vals), 2)
            d['read_low'] = round(min(vals), 2)
            d['read_high'] = round(max(vals), 2)
            d['read_range'] = round(max(vals) - min(vals), 2)
        if sides:
            from collections import Counter
            cnt = Counter(sides)
            top, n_top = cnt.most_common(1)[0]
            d['majority_side'] = top
            d['agree_count'] = n_top
            d['agree_of'] = len(sides)
            d['split'] = dict(cnt)
            d['unanimous'] = (n_top == len(sides) and len(sides) > 1)
        out[target] = d

    if 'spread' not in out and 'total' not in out:
        return None
    return out


def _write(game_id, blob: dict) -> bool:
    gid = requests.utils.quote(str(game_id), safe='')
    r = requests.patch(f'{SB}/rest/v1/ncaab_game_context?game_id=eq.{gid}',
                       headers=H_WRITE, json={'lens_panel': blob},
                       timeout=20)
    if r.status_code not in (200, 204):
        print(f'  x write {game_id}: {r.status_code} {r.text[:180]}')
        return False
    return True


def describe(c: dict, blob: dict) -> None:
    print(f"\n  {c.get('away_team')} @ {c.get('home_team')}  "
          f"({str(c.get('game_date'))[:10]})")
    for target in ('spread', 'total'):
        d = blob.get(target)
        if not d:
            continue
        hdr = (f"  {target.upper():7s} market "
               f"{d.get('market_line')}")
        if 'consensus' in d:
            hdr += (f"  consensus {d['consensus']}  "
                    f"range {d.get('read_low')}..{d.get('read_high')}")
        if 'agree_count' in d:
            hdr += (f"  {d['agree_count']}/{d['agree_of']} "
                    f"{d.get('majority_side')}")
        print(hdr)
        for r in d['reads']:
            if not r.get('reporting'):
                print(f"      {r['label']:22s} -- not reporting "
                      f"({r['why_silent']})")
                continue
            mae = r['track_record'].get('holdout_mae')
            tail = f"  (holdout MAE {mae:.2f})" if mae is not None else ''
            edge = r['edge_vs_market']
            edge_s = f"{edge:+6.2f}" if edge is not None else '    --'
            print(f"      {r['label']:22s} {r['projection']:8.2f}  "
                  f"edge {edge_s} -> {r['side'] or '--':5s}{tail}")
            for dv in r['drivers'][:3]:
                print(f"          {dv['points']:+7.2f}  {dv['feature']}")


def run(game_date=None, dry_run=False, all_dates=False, limit=None) -> int:
    coeffs = _load_coeffs()
    for t in ('spread', 'total'):
        acc = (coeffs.get(t) or {}).get('accepted') or []
        print(f'  {t:7s} lenses: {", ".join(acc) if acc else "NONE"}')
    extra = None if all_dates else {'game_date': f'eq.{game_date}'}
    ctx = _page('ncaab_game_context', '*', extra)
    print(f'  context rows: {len(ctx)}'
          f'{"" if all_dates else f" for {game_date}"}')
    if limit:
        ctx = ctx[:limit]
    ok = skipped = failed = 0
    for c in ctx:
        blob = build_panel(coeffs, c)
        if blob is None:
            skipped += 1
            continue
        if dry_run:
            describe(c, blob)
            ok += 1
            continue
        if _write(c.get('game_id'), blob):
            ok += 1
        else:
            failed += 1
    print(f'\n  {"would write" if dry_run else "wrote"} {ok}   '
          f'skipped (no market) {skipped}   failed {failed}')
    return 0 if failed == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--game-date', default=str(date.today()))
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--all-dates', action='store_true')
    ap.add_argument('--limit', type=int)
    a = ap.parse_args()
    raise SystemExit(run(a.game_date, a.dry_run, a.all_dates, a.limit))


if __name__ == '__main__':
    main()
