#!/usr/bin/env python3
"""Give already-played NCAAB picks the conviction the freeze denied them.

== 2026-12-17 · WHY A BACKFILL IS SAFE HERE, AND HOW IT IS KEPT SAFE ====
`ncaab_resolve_primary_play` refuses a played game (`_has_started`) because
a REGENERATED READ ON A PLAYED GAME RESTATES HISTORY. That guard is right
and this script does not touch it: it never runs the resolver, never asks
for a pick, and refuses to write if the pick's identity would move by so
much as a line.

What it writes is a conviction onto a pick that already exists and has
none, caused by the publication freeze at ncaab_resolve_primary_play.py
~1671 returning before the write (see commit 49b9d96a). 72 rows over
12-13..12-16.

**The number cannot see the result.** That is structural, not a promise:

  * `W_MODEL` is 0.0 on every NCAAB market, so `p_win` returns the
    de-vigged PRICE and the ratings half is multiplied by zero.
  * spread/total are scored at the same two-way -110 the resolver assumes,
    which is a CONSTANT -- no game input at all, so the answer is 50.
  * ml is scored from `close_home_ml`/`close_away_ml`, a PRE-GAME price.
  * SELECT_FIELDS below contains no score, result, margin or cover column,
    so a leak is not available to the code even by accident.

**Every backfilled blob is stamped** `_conviction_backfilled: true` and
`_conviction_on: 'backfill_<run date>'`. A conviction we computed today is
NOT a number we displayed before tip, and any backtest that treats it as a
pre-game signal would be measuring itself
([[feedback_check_computed_at_before_backtesting_a_column]],
 [[feedback_a_stored_projection_records_a_past_model]]). The stamp is how
that stays visible after everyone has forgotten this run.

Scoring reuses `ncaab_resolve_primary_play._conviction_for_pp` rather than
restating it, so there is ONE definition of what a pick's conviction is.

    python backfill_ncaab_conviction.py --from 2026-12-13 --to 2026-12-16
    python backfill_ncaab_conviction.py --from ... --to ... --apply
"""
import argparse
import json
import os
import sys
from datetime import date, timedelta

import requests
from dotenv import load_dotenv

load_dotenv()
SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}

#: No score/result/margin column appears here, on purpose -- see the
#: module docstring. `close_*_ml` is a pre-game price.
SELECT_FIELDS = ('game_id,home_team,away_team,primary_play,'
                 'close_home_ml,close_away_ml,close_spread,close_total,'
                 'projected_spread,projected_total,open_spread,open_total,'
                 'adj_em_gap,home_adj_em,away_adj_em,is_neutral_site,'
                 'signal_confluence_net')

_BANNED = ('home_score', 'away_score', 'total_points', 'spread_result',
           'total_result', 'run_line_result', 'home_win', 'margin')

#: Imported from the writer that owns it, never restated as a literal --
#: a second copy of a threshold is a second rule.
from ncaab_game_context import NCAAB_ML_JUICE_MAX as ML_JUICE_CAP


def _ml_juice_refused(g: dict, pp: dict) -> float | None:
    """The price, when this pick is an ML the engine's own gate refuses.

    == 2026-12-17 · DO NOT DIGNIFY A PICK THE GATE WOULD REFUSE ===========
    The first run of this backfill scored 6 MLs and FOUR were past the cap:
    Cincinnati -50000 (conviction 97), Wyoming -10000 (95), Stanford -7500
    (95), East Tennessee St. -465 (79). A conviction is a calibrated
    probability, so a de-vigged -50000 honestly IS 97 -- and printing 97
    next to a pick `ncaab_game_context` now suppresses outright turns a
    stale row into a confident-looking play. `_conviction_tier` reads >= 80
    as prime.

    The measured table at ncaab_game_context.py:696 is why this is a refusal
    and not a cap to tune: across 4,981 NCAAB favourite MLs **not one price
    band clears breakeven**, -250..-200 included (+0.01%, n=501). There is
    no price at which to let an ML lean through, so there is no price at
    which to score one.

    Returns the offending price (truthy enough to log) or None.
    """
    if str((pp or {}).get('type') or '').strip().lower() != 'ml':
        return None
    side = str((pp or {}).get('side') or '').upper()
    for c in (('close_home_ml', 'home_ml_close') if side == 'HOME'
              else ('close_away_ml', 'away_ml_close')):
        v = g.get(c)
        if v is None:
            continue
        try:
            p = float(v)
        except (TypeError, ValueError):
            continue
        return p if p < ML_JUICE_CAP else None
    return None


def _identity(pp: dict) -> tuple:
    """The part of a pick that must NEVER move in a backfill."""
    return (str((pp or {}).get('type') or ''),
            str((pp or {}).get('side') or ''),
            str((pp or {}).get('line')),
            str((pp or {}).get('label') or ''),
            str((pp or {}).get('tier') or ''))


def _backfill_reads(d0: date, d1: date, score, apply: bool = False) -> None:
    """Patch jerry_reads.conviction ALONE, scored on the read's own call.

    == 2026-12-17 · WHY NOT sync_jerry_reads_from_ctx ======================
    The obvious move is to re-run the ctx->reads sync for these dates. It
    is WRONG on a played slate, and measurably so: across 12-13..12-16 it
    would have moved the MARKET on 16 reads, the SIDE on 5 and the LINE on
    11 -- on 12-15 alone, 10 market moves. Those games are finished. That
    is the restating-history defect `_has_started` exists to prevent, and
    the sync has no such guard because it is built for a live slate.

    So this writes ONE column. call_market, call_side, call_line, call_text
    and the prose are never in the payload, so a published call cannot move
    through here at all.

    It also does NOT copy the conviction off the ctx pick. Where a read and
    the ctx row disagree about the market -- the 16 above -- the ctx number
    describes a bet the read never made. The read is what was published and
    what the app renders, so the read's own (market, side, line) is what
    gets scored. Same principle as the server fix: score the pick that is
    actually there ([[feedback_a_label_is_not_a_market]]).
    """
    n_need = n_wrote = n_skip = n_unscorable = 0
    d = d0
    while d <= d1:
        ctx = {}
        r = requests.get(
            f'{SB}/rest/v1/ncaab_game_context?select={SELECT_FIELDS}'
            f'&game_date=eq.{d.isoformat()}', headers=H_READ, timeout=30)
        if r.status_code == 200:
            for x in (r.json() or []):
                ctx[str(x.get('game_id'))] = x
        rr = requests.get(
            f'{SB}/rest/v1/jerry_reads'
            f'?select=id,game_id,call_market,call_side,call_line,conviction'
            f'&sport=eq.NCAAB&game_date=eq.{d.isoformat()}',
            headers=H_READ, timeout=30)
        if rr.status_code != 200:
            print(f'  ! reads {d} HTTP {rr.status_code}')
            d += timedelta(days=1)
            continue
        day = 0
        for jr in (rr.json() or []):
            if jr.get('conviction') is not None:
                n_skip += 1
                continue
            mk = str(jr.get('call_market') or '').strip().lower()
            if not jr.get('call_side') or mk in ('', 'pass', 'no_play'):
                n_skip += 1
                continue
            n_need += 1
            g = ctx.get(str(jr.get('game_id')))
            if g is None:
                n_unscorable += 1
                continue
            _pp2 = {'type': mk, 'side': jr.get('call_side'),
                    'line': jr.get('call_line')}
            if _ml_juice_refused(g, _pp2) is not None:
                n_unscorable += 1
                continue
            conv = score(g, _pp2)
            if conv is None:
                n_unscorable += 1
                continue
            day += 1
            if not apply:
                continue
            w = requests.patch(
                f'{SB}/rest/v1/jerry_reads?id=eq.{jr["id"]}',
                headers=H_WRITE, json={'conviction': conv}, timeout=15)
            if w.status_code in (200, 204):
                n_wrote += 1
            else:
                print(f'    ! read {jr["id"]} HTTP {w.status_code} '
                      f'{w.text[:140]}')
        print(f'  reads {d}: {day} to score')
        d += timedelta(days=1)
    print(f'\n  reads needing a conviction : {n_need}')
    print(f'  reads already scored/pass  : {n_skip}')
    print(f'  reads not scorable         : {n_unscorable}')
    print(f'  reads WRITTEN              : {n_wrote}'
          if apply else '  reads: dry run, nothing written')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--from', dest='d_from', required=True)
    ap.add_argument('--to', dest='d_to', required=True)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--reads', action='store_true',
                    help='also backfill jerry_reads.conviction, scored '
                         'against each read\'s OWN published call')
    args = ap.parse_args()

    # The leak guard is asserted, not trusted to review.
    bad = [c for c in _BANNED if c in SELECT_FIELDS]
    if bad:
        print(f'REFUSING: outcome column(s) in SELECT_FIELDS: {bad}')
        return 2

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from ncaab_resolve_primary_play import _conviction_for_pp

    d0 = date.fromisoformat(args.d_from)
    d1 = date.fromisoformat(args.d_to)
    if d1 < d0:
        print('REFUSING: --to is before --from')
        return 2

    n_seen = n_skip_scored = n_skip_noside = n_skip_unscorable = 0
    n_skip_juiced = 0
    n_would = n_wrote = n_refused = 0
    per_day = {}

    d = d0
    while d <= d1:
        r = requests.get(
            f'{SB}/rest/v1/ncaab_game_context?select={SELECT_FIELDS}'
            f'&game_date=eq.{d.isoformat()}',
            headers=H_READ, timeout=30)
        if r.status_code != 200:
            print(f'  ! {d} HTTP {r.status_code} {r.text[:160]}')
            d += timedelta(days=1)
            continue
        rows = r.json() or []
        day_hit = 0
        for g in rows:
            pp = g.get('primary_play')
            if isinstance(pp, str):
                try:
                    pp = json.loads(pp)
                except ValueError:
                    pp = None
            if not isinstance(pp, dict):
                continue
            n_seen += 1
            if pp.get('conviction') is not None:
                n_skip_scored += 1
                continue
            if not pp.get('side'):
                n_skip_noside += 1
                continue
            _jp = _ml_juice_refused(g, pp)
            if _jp is not None:
                n_skip_juiced += 1
                print(f'    · {d} {g.get("away_team")} @ {g.get("home_team")}: '
                      f'{pp.get("label")!r} at {_jp:g} is past the '
                      f'{ML_JUICE_CAP:g} cap — NOT scored')
                continue
            conv = _conviction_for_pp(g, pp)
            if conv is None:
                n_skip_unscorable += 1
                print(f'    · {d} {g.get("away_team")} @ {g.get("home_team")}: '
                      f'{pp.get("type")} not scorable (no price) — left NULL, '
                      f'not defaulted')
                continue
            if not (isinstance(conv, int) and 0 <= conv <= 100):
                n_refused += 1
                print(f'    ! {d} refusing non-numeric conviction {conv!r}')
                continue

            upd = dict(pp)
            upd['conviction'] = conv
            upd['_conviction_basis'] = 'calibrated_probability'
            upd['_conviction_model'] = 'ncaab_conviction/2026-11-13'
            upd['_conviction_on'] = f'backfill_{date.today().isoformat()}'
            upd['_conviction_backfilled'] = True

            # The whole point of the script is that the PICK does not move.
            if _identity(upd) != _identity(pp):
                n_refused += 1
                print(f'    ! {d} {g.get("game_id")}: identity would change '
                      f'{_identity(pp)} -> {_identity(upd)} — REFUSED')
                continue

            day_hit += 1
            if not args.apply:
                n_would += 1
                continue
            w = requests.patch(
                f'{SB}/rest/v1/ncaab_game_context'
                f'?game_id=eq.{requests.utils.quote(str(g["game_id"]), safe="")}',
                headers=H_WRITE, json={'primary_play': upd}, timeout=15)
            if w.status_code in (200, 204):
                n_wrote += 1
            else:
                n_refused += 1
                print(f'    ! {d} {g.get("game_id")} HTTP {w.status_code} '
                      f'{w.text[:160]}')
        per_day[d.isoformat()] = day_hit
        d += timedelta(days=1)

    if args.reads:
        _backfill_reads(d0, d1, _conviction_for_pp, apply=args.apply)

    print()
    for k, v in per_day.items():
        print(f'  {k}: {v} pick(s) to score')
    print(f'\n  seen with a primary_play : {n_seen}')
    print(f'  already scored, untouched: {n_skip_scored}')
    print(f'  no side, untouched       : {n_skip_noside}')
    print(f'  unscorable, left NULL    : {n_skip_unscorable}')
    print(f'  juiced ML, NOT scored    : {n_skip_juiced}')
    print(f'  refused                  : {n_refused}')
    if args.apply:
        print(f'  WROTE                    : {n_wrote}')
    else:
        print(f'  would write              : {n_would}   (--apply to do it)')
    return 1 if n_refused else 0


if __name__ == '__main__':
    sys.exit(main())
