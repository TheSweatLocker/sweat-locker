#!/usr/bin/env python3
"""Shadow-record the NCAAB spread signal. Publishes nothing. Grades itself.

== WHY THIS EXISTS (2026-11-29) ==========================================
Measured on 703 graded NCAAB games with a stored jerry_reads snapshot,
FOLLOWING our own projected_spread loses monotonically and FADING it wins:

    FOLLOW |corrected edge| >= 4    40.7%  n=177  ROI -22.34%
    FADE   |corrected edge| >= 4    59.3%  n=177  ROI +13.25%

That is a real negative correlation, which is the bar
[[feedback_a_fade_needs_a_negative_correlation]] sets, and it survived four
controls: it is not a favourite/dog proxy (it lands on the dog 43.9% of the
time against an always-favourite baseline of 48.2%), not a home bias (always
HOME 48.2% / always AWAY 51.8% on the same pool), and it holds on both sides
of each split.

== WHY IT IS STILL NOT A BET =============================================
Three disqualifiers, all of them binding:

 1. THERE IS NO OUT-OF-SAMPLE. Every one of those games is 2026-11-01..11-28
    — one month of one season, because jerry_reads only holds the current
    season. The season and month splits are degenerate. Same calendar trap as
    [[feedback_eligibility_piles_into_the_unpriced_season]].
 2. IT DOES NOT CLEAR 3 SE. t +2.0 to +2.6 against a bar of 3, and the
    threshold/window grid was 36 cells, so the honest bar is higher still.
 3. IT IS NON-MONOTONE IN LINE SIZE. |line| 6-10 goes 47.8% (n=67) while
    |line| >= 10 goes 59.8% (n=179). A real effect usually is not.

A leak-free historical backfill is not available: reconstructing
projected_spread for prior seasons needs ratings, and the only stored ratings
are season-final. So the clean way to settle this costs nothing but time —
log the pick nightly at zero exposure and let it earn a real forward record.

== WHAT CHANGED TODAY, AND WHY THIS SHADOWS THE *CORRECTED* EDGE ==========
The fade measured on 11-28 got ALL of its power from a CONSTANT OFFSET, not
from a relationship between our edge and the market residual
([[feedback_a_constant_offset_reads_like_an_edge]]). Demeaning the edge with
no slope term reproduced the orthogonalised result almost exactly — 57.2% vs
57.7% — and the offset turned out to be a missing home-court term:

    true HOME games     mean edge -2.834  t=-13.4   model leans home 25%
    NEUTRAL-SITE games  mean edge +0.179  t= +0.7   model leans home 50%

compute_projections had no venue term at all. That is fixed in the same
change as this file (ncaab_game_context.NCAAB_HFA_POINTS), so the ORIGINAL
fade no longer exists to shadow: its signal was the bias.

What this file shadows is therefore the real open question — whether the
CORRECTED projection is still anti-predictive once the bias is gone. Both
directions are recorded on every game, so the answer comes from one forward
sample instead of two experiments:

    `side`   = what the FADE would take (the engine_shadow_picks decision)
    `net`    = the signed corrected home edge, so FOLLOW is just -side and
               any threshold can be re-measured later without a rewrite

== WHY STAMP RATHER THAN DERIVE LATER ====================================
Same reason as ncaaf_model_edge_shadow: the model side is recomputable from
stored columns, but the LINE WE HAD AT DECISION TIME is not. close_spread
drifts to the closing number, so a retroactive calculation grades the signal
against a line it never saw. The write is therefore idempotent-by-ignore —
a re-run never overwrites a frozen row.

Publishes nothing. engine_shadow_picks exists for exactly this
([[feedback_refusing_an_action_must_not_discard_the_evidence]]).

CLI
  python ncaab_fade_shadow.py                  # stamp today's slate
  python ncaab_fade_shadow.py --days 2
  python ncaab_fade_shadow.py --dry-run
  python ncaab_fade_shadow.py --report         # grade what has been stamped
  python ncaab_fade_shadow.py --self-test
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

for _p in (os.path.join(os.path.dirname(__file__), '.env'),
           os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env')):
    if os.path.exists(_p):
        try:
            from dotenv import load_dotenv
            load_dotenv(_p)
        except ImportError:
            with open(_p, encoding='utf-8', errors='replace') as fh:
                for _l in fh:
                    _l = _l.strip()
                    if _l and not _l.startswith('#') and '=' in _l:
                        _k, _v = _l.split('=', 1)
                        os.environ.setdefault(
                            _k.strip(), _v.strip().strip('"').strip("'"))
        break

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

SB = (os.environ.get('SUPABASE_URL') or '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY'))
H_R = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'} if KEY else {}
# resolution=ignore-duplicates: the stored row's line is the one the signal
# was measured against. A second run on the same game must not refresh it
# ([[feedback_market_refreshes_the_pick_does_not]]).
H_W = {**H_R, 'Content-Type': 'application/json',
       'Prefer': 'resolution=ignore-duplicates,return=representation'}

#: The projection constants, imported so there is exactly one copy in the
#: repo. A local literal here would be the fourth.
try:
    from ncaab_game_context import ADJ_EM_SLOPE, NCAAB_HFA_POINTS
except Exception as _e:                                        # noqa: BLE001
    print(f'  ✖ cannot import the projection constants from '
          f'ncaab_game_context ({type(_e).__name__}: {_e}). Refusing to '
          f'shadow a signal with a guessed slope.')
    raise

ENGINE_VERSION = 'ncaab_fade_v1'

#: Below this the signal has no opinion and the row is stored as PASS. PASS is
#: stored deliberately — the table's own comment says discipline must be
#: measurable, not just hit rate. 2.0 points, which is the lowest threshold
#: that was positive on every split measured; `net` carries the raw edge so a
#: later re-tune needs no rewrite and no backfill.
MIN_EDGE = 2.0

#: Stamp only games tipping inside this many days. NCAAB is a daily-cadence
#: sport and ncaab_game_context refreshes a 5-day horizon, so a stamp written
#: 4 days early would freeze a line against a pick that is still being
#: rebuilt — and write-once means that premature stamp is the one that sticks.
HORIZON_DAYS = 1


def _today_et() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime('%Y-%m-%d')


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def corrected_projection(adj_em_gap, neutral: bool):
    """Our home-margin projection WITH the venue term. None when unknown.

    Deliberately recomputed from adj_em_gap rather than read from the stored
    `projected_spread`, for the reason ncaab_conviction.py gives about the
    same column: it holds more than one model. Every row through 2026-11-06
    carries the old /3.0 divisor, every row from 11-07 carries 0.97, and from
    today's change the live formula is the third. Mixing them reads as a
    model bias that does not exist
    ([[feedback_a_derived_column_can_hold_two_models]]).
    """
    g = _f(adj_em_gap)
    if g is None:
        return None
    return g * ADJ_EM_SLOPE + (0.0 if neutral else NCAAB_HFA_POINTS)


def fade_side(edge_home: float) -> str:
    """The side the FADE takes. edge_home > 0 = the model likes HOME more
    than the market does, so the fade takes AWAY."""
    if abs(edge_home) < MIN_EDGE:
        return 'PASS'
    return 'AWAY' if edge_home > 0 else 'HOME'


def _sb_get(path: str, params: dict):
    r = requests.get(f'{SB}/rest/v1/{path}', headers=H_R, params=params,
                     timeout=90)
    if r.status_code not in (200, 206):
        raise RuntimeError(f'{path} HTTP {r.status_code}: {(r.text or "")[:240]}')
    return r.json() or []


def build_rows(dates: list[str]) -> list[dict]:
    """One engine_shadow_picks row per NCAAB game on `dates` that has both
    our number and a market number."""
    ctx = _sb_get('ncaab_game_context', {
        'select': 'game_id,game_date,home_team,away_team,adj_em_gap,'
                  'close_spread,open_spread,is_neutral_site,venue,'
                  'projected_spread,signal_confluence_net,game_time_et',
        'game_date': f"in.({','.join(dates)})",
        'limit': '500',
    })
    print(f'  {len(ctx)} ncaab_game_context rows on {", ".join(dates)}')
    rows, skipped = [], {'no_gap': 0, 'no_market': 0}
    now = datetime.now(timezone.utc)
    for c in ctx:
        neutral = bool(c.get('is_neutral_site'))
        proj = corrected_projection(c.get('adj_em_gap'), neutral)
        if proj is None:
            skipped['no_gap'] += 1
            continue
        # close_spread first, open_spread as the fallback, and WHICH one was
        # used is recorded — a stale line beside a current price is its own
        # defect ([[feedback_a_stale_line_beside_a_current_price]]).
        line, line_src = _f(c.get('close_spread')), 'close_spread'
        if line is None:
            line, line_src = _f(c.get('open_spread')), 'open_spread'
        if line is None:
            skipped['no_market'] += 1
            continue
        # close_spread is a home HANDICAP (negative = home favoured); our
        # projection is a home MARGIN. The market's home margin is -line.
        mkt_home_margin = -line
        edge_home = proj - mkt_home_margin
        side = fade_side(edge_home)
        tip = c.get('game_time_et')
        pregame = True
        if tip:
            try:
                t = datetime.fromisoformat(str(tip).replace('Z', '+00:00'))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=timezone.utc)
                pregame = now < t
            except Exception:
                pregame = True
        rows.append({
            'sport': 'NCAAB',
            'game_id': str(c.get('game_id')),
            'game_date': str(c.get('game_date'))[:10],
            'market': 'margin',
            'side': side,
            'net': round(edge_home, 3),
            'total_weight': 1.0,
            'voters': 1,
            'market_line': round(line, 2),
            'confluence_net': c.get('signal_confluence_net'),
            'pregame': pregame,
            'engine_version': ENGINE_VERSION,
            'detail': {
                # Enough to re-grade and re-explain without re-reading ctx.
                # engine_shadow_picks.game_id is the md5 context id, and
                # ncaab_game_results keys by a composed slug, so the grader
                # joins on (date, team pair) and needs the names
                # ([[feedback_two_tables_two_key_spaces]]).
                'home_team': c.get('home_team'),
                'away_team': c.get('away_team'),
                'is_neutral_site': neutral,
                'venue': c.get('venue'),
                'adj_em_gap': _f(c.get('adj_em_gap')),
                'adj_em_slope': ADJ_EM_SLOPE,
                'hfa_applied': 0.0 if neutral else NCAAB_HFA_POINTS,
                'projected_home_margin_corrected': round(proj, 3),
                # The stored column, for the record, NOT used in the math.
                'stored_projected_spread': _f(c.get('projected_spread')),
                'market_home_margin': mkt_home_margin,
                'market_line_source': line_src,
                'edge_home': round(edge_home, 3),
                'min_edge': MIN_EDGE,
                'follow_side': ('HOME' if edge_home > 0 else 'AWAY')
                               if abs(edge_home) >= MIN_EDGE else 'PASS',
                'rule': 'FADE our own corrected projection: take the side '
                        'the model likes LESS than the market does',
                'stamped_at': now.isoformat(),
            },
        })
    if any(skipped.values()):
        print(f"  skipped: {skipped['no_gap']} with no adj_em_gap, "
              f"{skipped['no_market']} with no market spread")
    return rows


def write_rows(rows: list[dict], dry_run: bool) -> int:
    if not rows:
        print('  nothing to write')
        return 0
    if dry_run:
        for r in rows[:200]:
            d = r['detail']
            print(f"    [dry] {str(d['away_team'])[:20]:20s} @ "
                  f"{str(d['home_team'])[:20]:20s}"
                  f"{'  [neutral]' if d['is_neutral_site'] else '           '}"
                  f"  proj {d['projected_home_margin_corrected']:>+6.2f}"
                  f"  mkt {d['market_home_margin']:>+6.1f}"
                  f"  edge {r['net']:>+6.2f}  ->  {r['side']}")
        n_pass = sum(1 for r in rows if r['side'] == 'PASS')
        print(f'\n  [dry] {len(rows)} rows · {len(rows) - n_pass} sides, '
              f'{n_pass} PASS')
        return len(rows)
    # `on_conflict` is REQUIRED for resolution=ignore-duplicates to apply.
    # Without it PostgREST does a plain INSERT and the second run of the day
    # dies on the unique constraint with a 409 — verified, not assumed. The
    # conflict target must be the constraint's exact column list.
    r = requests.post(f'{SB}/rest/v1/engine_shadow_picks', headers=H_W,
                      params={'on_conflict':
                              'sport,game_id,market,engine_version'},
                      json=rows, timeout=120)
    if r.status_code not in (200, 201, 204):
        print(f'  ✖ write failed HTTP {r.status_code}: {(r.text or "")[:400]}')
        return 0
    # A 200 is not a write ([[feedback_a_refused_upsert_freezes_a_lie]]):
    # ignore-duplicates returns ONLY the rows it actually inserted, so the
    # body length is the real insert count and the difference is how many
    # were already frozen.
    body = r.json() if r.content else []
    inserted = len(body) if isinstance(body, list) else 0
    print(f'  wrote {inserted} new · {len(rows) - inserted} already stamped '
          f'(their line stays frozen)')
    return inserted


def _rate(label: str, flags: list, payout: float = 100.0 / 110.0):
    v = [x for x in flags if x is not None]
    if not v:
        print(f'    {label:<44} n=0')
        return
    w = sum(1 for x in v if x)
    n = len(v)
    pc = 100.0 * w / n
    se = 100.0 * math.sqrt(0.25 / n)
    roi = 100.0 * (w * payout - (n - w)) / n
    print(f'    {label:<44}{w:>4}-{n - w:<4}{pc:>6.1f}%  n={n:<5}'
          f'  t{(pc - 50) / se:>+5.1f}  ROI@-110 {roi:>+7.2f}%'
          f'{"   << n<30" if n < 30 else ""}')


def report(days: int) -> int:
    """Grade every stamped row that has a final score. Reports FOLLOW and
    FADE side by side, because the point is which direction is right."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%Y-%m-%d')
    shadow = _sb_get('engine_shadow_picks', {
        'select': 'game_id,game_date,side,net,market_line,confluence_net,'
                  'pregame,detail,computed_at',
        'sport': 'eq.NCAAB', 'engine_version': f'eq.{ENGINE_VERSION}',
        'game_date': f'gte.{since}', 'order': 'game_date.asc',
        'limit': '5000',
    })
    print(f'  {len(shadow)} stamped rows since {since}')
    if not shadow:
        print('\n  Nothing stamped yet. Run without --report first; the '
              'forward record starts empty by design.')
        return 0
    res = _sb_get('ncaab_game_results', {
        'select': 'game_date,home_team,away_team,home_score,away_score,'
                  'close_spread,spread_result',
        'game_date': f'gte.{since}', 'order': 'game_date.asc',
        'limit': '5000',
    })
    idx = {}
    for r in res:
        idx[(str(r['game_date'])[:10],
             frozenset([str(r['home_team']), str(r['away_team'])]))] = r

    graded, ungraded = [], 0
    for s in shadow:
        d = s.get('detail') or {}
        key = (str(s['game_date'])[:10],
               frozenset([str(d.get('home_team')), str(d.get('away_team'))]))
        r = idx.get(key)
        if not r:
            ungraded += 1
            continue
        hs, as_ = _f(r.get('home_score')), _f(r.get('away_score'))
        line = _f(s.get('market_line'))
        if None in (hs, as_, line):
            ungraded += 1
            continue
        # Grade at the line WE STAMPED, not at the result row's close
        # ([[feedback_grade_at_the_published_line]]).
        margin = hs - as_
        cover = margin + line          # >0 = home covered the stamped line
        if abs(cover) < 1e-9:
            continue                   # push
        home_cov = cover > 0
        edge = _f(s.get('net')) or 0.0
        graded.append({
            'date': str(s['game_date'])[:10], 'edge': edge,
            'side': s.get('side'), 'home_cov': home_cov,
            'abs_line': abs(line), 'pregame': bool(s.get('pregame')),
            'fade_won': (home_cov if edge < 0 else not home_cov),
        })
    print(f'  graded {len(graded)} · awaiting a final score {ungraded}')
    if not graded:
        return 0
    print(f'\n  {ENGINE_VERSION} — FORWARD RECORD '
          f'({min(g["date"] for g in graded)} .. '
          f'{max(g["date"] for g in graded)})')
    print('  (this is the out-of-sample the 11-28 measurement did not have)')
    print()
    for thr in (MIN_EDGE, 3.0, 4.0, 5.0):
        sub = [g for g in graded if abs(g['edge']) >= thr]
        if not sub:
            continue
        _rate(f'   FADE   |edge| >= {thr}', [g['fade_won'] for g in sub])
        _rate(f'   FOLLOW |edge| >= {thr}', [not g['fade_won'] for g in sub])
    print()
    _rate('   baseline: ALWAYS HOME, same games',
          [g['home_cov'] for g in graded])
    _rate('   baseline: ALWAYS AWAY, same games',
          [not g['home_cov'] for g in graded])
    pre = [g for g in graded if g['pregame'] and abs(g['edge']) >= MIN_EDGE]
    if pre:
        print()
        _rate('   FADE, pregame stamps only', [g['fade_won'] for g in pre])
    print('\n  3 SE bar on this sample: '
          f'|t| >= 3.0, i.e. {50 + 3 * 100 * math.sqrt(0.25 / len(graded)):.1f}% '
          f'at n={len(graded)}. Nothing promotes below it.')
    return 0


def _self_test() -> int:
    """The sign convention is the whole signal. Pin it."""
    checks = []
    # A model that likes HOME more than the market -> the fade takes AWAY.
    checks.append((fade_side(+5.0) == 'AWAY',
                   'model likes HOME more than market -> fade takes AWAY',
                   fade_side(+5.0)))
    checks.append((fade_side(-5.0) == 'HOME',
                   'model likes AWAY more than market -> fade takes HOME',
                   fade_side(-5.0)))
    checks.append((fade_side(0.5) == 'PASS' and fade_side(-0.5) == 'PASS',
                   f'|edge| below MIN_EDGE ({MIN_EDGE}) is PASS',
                   f'{fade_side(0.5)}/{fade_side(-0.5)}'))
    checks.append((fade_side(MIN_EDGE) != 'PASS',
                   'exactly MIN_EDGE is a side, not a PASS',
                   fade_side(MIN_EDGE)))
    # The venue term must reach the projection, or this shadows the old bias.
    h = corrected_projection(10.0, neutral=False)
    n = corrected_projection(10.0, neutral=True)
    checks.append((abs((h - n) - NCAAB_HFA_POINTS) < 1e-9,
                   f'home court adds NCAAB_HFA_POINTS ({NCAAB_HFA_POINTS})',
                   f'{h} - {n}'))
    checks.append((corrected_projection(None, False) is None,
                   'no adj_em_gap -> no projection (never a 0.0 edge)',
                   str(corrected_projection(None, False))))
    # Two equal teams on a pick-em line: the model projects home by the HFA,
    # so the fade must take AWAY once that clears MIN_EDGE.
    edge = corrected_projection(0.0, neutral=False) - 0.0
    checks.append((fade_side(edge) == ('AWAY' if NCAAB_HFA_POINTS >= MIN_EDGE
                                       else 'PASS'),
                   'equal teams on a pick-em line: fade takes the road side',
                   f'edge {edge} -> {fade_side(edge)}'))
    bad = 0
    for ok, name, detail in checks:
        if not ok:
            bad += 1
        print(f'  {"ok  " if ok else "FAIL"} {name}'
              f'{"" if ok else "  <- " + str(detail)}')
    print(f'\n{"PASS" if not bad else "FAIL"}: '
          f'{len(checks) - bad}/{len(checks)} cases')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=HORIZON_DAYS,
                    help='how many days forward to stamp (default 1 = today)')
    ap.add_argument('--date', help='stamp this ET date instead of today')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--report', action='store_true',
                    help='grade what has been stamped instead of stamping')
    ap.add_argument('--report-days', type=int, default=60)
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()

    if a.self_test:
        return _self_test()
    if not (SB and KEY):
        print('  ✖ SUPABASE_URL / SUPABASE_KEY not set')
        return 1
    print(f'== ncaab_fade_shadow · {ENGINE_VERSION} · '
          f'slope {ADJ_EM_SLOPE} · HFA {NCAAB_HFA_POINTS} · '
          f'MIN_EDGE {MIN_EDGE} ==')
    if a.report:
        return report(a.report_days)
    base = datetime.fromisoformat(a.date or _today_et()).date()
    dates = [(base + timedelta(days=i)).isoformat()
             for i in range(max(1, a.days))]
    rows = build_rows(dates)
    write_rows(rows, a.dry_run)
    print('\n  Publishes nothing. `--report` grades it. Promotion needs 3 SE '
          'on a forward sample, per the three disqualifiers in the header.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
