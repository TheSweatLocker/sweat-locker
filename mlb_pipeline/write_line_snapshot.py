"""Line snapshot writer (2026-08-10).

Reads the current oddscrowd_snapshot values from mlb_game_context and
appends a time-series row to line_snapshot for each active game/market.

Runs AFTER any oddscrowd (or other line-source) puller updates
mlb_game_context. Each run creates one new snapshot per (game_id,
market, source, snapshot_ts). Over time this builds a full trajectory
of sharp/public/line-movement per game.

Enables downstream analytics:
  * Reverse-line-move detection — compare consecutive snapshots
  * Sharp-entry timing — when did sharp $ show up?
  * Public-drift patterns — how does retail sentiment shift near tip-off?

Sport-universal: takes --sport arg (defaults MLB). Extends to NFL/NCAAF
once their game_context tables have oddscrowd_snapshot columns.

## Idempotency

Unique constraint on (sport, game_id, market, snapshot_ts, source)
so re-running the same second is a no-op. But we truncate snapshot_ts
to the minute — two runs within the same minute would collide;
easy to reason about + saves storage.

CLI:
    python write_line_snapshot.py [--sport MLB] [--dry-run]
"""
from __future__ import annotations
import argparse, os, sys, json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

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

CTX_TABLE = {
    'MLB':   'mlb_game_context',
    # 2026-08-22: NFL + NCAAF added once compute_align_status_{nfl,ncaaf}.py
    # was wired into their pipelines. Both ctx tables already carry the
    # oddscrowd_snapshot column (schema shipped earlier); pipeline just
    # wasn't populating it because compute_align_status was orphaned.
    'NFL':   'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    # ══ 2026-10-19 · NBA + NHL, same reason as NFL/NCAAF in August ══
    # compute_align_status_{nba,nhl}.py did not exist until today, so these
    # two ctx tables never had oddscrowd_snapshot populated and there was
    # nothing here to append. Both carry the column already. The effect was
    # that line_snapshot held ZERO NBA and ZERO NHL rows (MLB 16,807 ·
    # NCAAF 743 · NFL 549), and The Fade - which needs a public
    # ticket/money split to fade - could only ever fire on football.
    'NBA':   'nba_game_context',
    'NHL':   'nhl_game_context',
    # == 2026-11-11 . NCAAB, AND IT WAS HALF-ADDED ALREADY ================
    # _ML_COLS below has carried 'NCAAB' for months, so somebody wired the
    # hard half -- the per-sport column spelling -- and never added the
    # table here. With the key missing, run() prints "no ctx table
    # registered - skip" and returns 0, which is indistinguishable from a
    # night with no games. Net effect: line_snapshot held
    #   MLB 16,882 . NCAAF 2,179 . NFL 1,191 . NBA 847 . NHL 732 . NCAAB 0
    # on the sport that plays the MOST games, 47 on 2026-11-11 alone.
    #
    # It is not that the data was missing. ncaab_pipeline.yml already
    # scrapes NCAAB splits (pull_scoresandodds --sport NCAAB) and already
    # aggregates them (splits_v2_pipeline --sport NCAAB), and 26-30 of 47
    # context rows carry oddscrowd_snapshot/splits_summary right now. The
    # time series was simply never appended, so every NCAAB fade signal is
    # unweightable for want of history, and align_status_common's own
    # load_public_splits_snapshot -- which READS line_snapshot at
    # source='so' -- comes back empty for NCAAB, so NCAAB alignment is
    # computed with no public-splits vote at all.
    'NCAAB': 'ncaab_game_context',
}


# ══ 2026-12-11 · THIS WRITER STAMPED ONE SOURCE'S NAME ON EVERY FEED ══
# Line 193 used to hardcode `'source': 'oddscrowd'` for every segment it
# exploded out of <sport>_game_context.oddscrowd_snapshot. That column
# stopped being OddsCrowd-only long ago — it is the generic money-flow
# snapshot, and each market segment already carries its real producer in
# `seg['source']`. The hardcode threw that away.
#
# Measured today over the whole table: 33,469 rows carry source='oddscrowd',
# 13,560 of them declare raw.source='so' (ScoresAndOdds) and ZERO declare
# 'oc'. Every live segment in all four in-season sports is 'so'. So the five
# readers that filter source=eq.oddscrowd — archive_public_splits.latest_oc,
# align_status_common, audit_sharp_source_calibration, classify_line_moves,
# measure_nhl_external_remedy — have been reading ScoresAndOdds under
# OddsCrowd's name. It put "OC NBA ml 7d n=22 68.18% edge +15.78pp" in
# sharp_source_calibration for a feed that returns 403.
#
# EVIDENCE-BASED, NOT A BLANKET RENAME. A segment is relabelled only where
# it DECLARES its producer. The 19,909 rows with no source key keep
# 'oddscrowd': NFL's 1,228 are 1,228-of-1,228 keyless and date from when
# OddsCrowd genuinely answered, and a blanket oc->so would have discarded a
# real source (feedback_a_guards_blast_radius).
_SEG_SOURCE = {
    'so': 'scoresandodds', 'oc': 'oddscrowd', 'fr': 'fadereport',
    'ftp': 'fadethepublic', 'cz': 'cleatz',
}


def seg_source(seg: dict) -> str:
    """The segment's real producer. 'oddscrowd' only when it declares nothing."""
    if not isinstance(seg, dict):
        return 'oddscrowd'
    raw = str(seg.get('source') or '').strip().lower()
    if not raw:
        return 'oddscrowd'
    return _SEG_SOURCE.get(raw, raw)


def _parse_snap(s):
    if not s: return {}
    if isinstance(s, str):
        try: return json.loads(s)
        except: return {}
    return s


def _et_today() -> str:
    # 2026-11-11: a hardcoded -4 is wrong the 127 days a year ET is EST, and
    # it is EST now -- the two disagree in 04:00-04:59 UTC, exactly when a
    # workflow_run cascade lands this script
    # (feedback_hardcoded_et_offset_breaks_in_est). Real zone, no offset.
    return datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d')


def run(sport: str = 'MLB', game_date: str | None = None,
        dry_run: bool = False) -> int:
    ctx_table = CTX_TABLE.get(sport)
    if not ctx_table:
        print(f'  [{sport}] no ctx table registered — skip'); return 0
    gd = game_date or _et_today()
    print(f'=== write_line_snapshot · {sport} · {gd} ===')

    # 2026-09-17: MLB uses home_ml_close / away_ml_close; NFL + NCAAF use
    # close_home_ml / close_away_ml. Script was hard-coded to MLB naming
    # → NFL/NCAAF fetch returned 42703 column-not-exist errors, silently
    # left line_snapshot table empty for those sports → detect_line_movement
    # found 0 flags → line_movement_flags stayed empty. Sport-aware select.
    # ══ 2026-10-19 · AN EXPLICIT MAP, NOT if sport == 'MLB' ══
    # The branch below used to be MLB-vs-everything-else, which is only true
    # by accident: NBA uses MLB's spelling (home_ml_close), so adding NBA to
    # CTX_TABLE sent it down the NFL path and the fetch came back
    # 42703 column nba_game_context.close_home_ml does not exist - the exact
    # failure this comment block was written about in September, recurring
    # the moment a fifth sport arrived. Verified per table rather than
    # inferred:
    #     mlb_game_context  home_ml_close
    #     nba_game_context  home_ml_close   (close_home_ml ABSENT)
    #     nhl_game_context  both spellings present
    #     nfl/ncaaf         close_home_ml
    # A sport that is not listed raises instead of guessing, because a wrong
    # guess here empties line_snapshot silently.
    _ML_COLS = {
        'MLB':   ('home_ml_close', 'away_ml_close'),
        'NBA':   ('home_ml_close', 'away_ml_close'),
        'NHL':   ('close_home_ml', 'close_away_ml'),
        'NFL':   ('close_home_ml', 'close_away_ml'),
        'NCAAF': ('close_home_ml', 'close_away_ml'),
        'NCAAB': ('close_home_ml', 'close_away_ml'),
    }
    if sport not in _ML_COLS:
        print(f'  [{sport}] no moneyline column mapping — refusing to guess')
        return 0
    home_ml_col, away_ml_col = _ML_COLS[sport]
    r = requests.get(f'{SB}/rest/v1/{ctx_table}', headers=H_READ,
        params={'game_date': f'eq.{gd}',
                'select': f'game_id,close_spread,close_total,{home_ml_col},'
                          f'{away_ml_col},oddscrowd_snapshot'},
        timeout=15).json()
    if not isinstance(r, list):
        print(f'  fetch failed: {r}'); return 0

    # Truncate snapshot_ts to minute — dedupe collisions on same-minute reruns
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    now_iso = now.isoformat()

    rows_to_write = []
    for ctx in r:
        gid = ctx.get('game_id')
        if not gid: continue
        snap = _parse_snap(ctx.get('oddscrowd_snapshot'))
        if not snap: continue
        for market in ('ml', 'spread', 'rl', 'total'):
            seg = snap.get(market) or snap.get('runline' if market == 'rl' else market)
            if not seg or not isinstance(seg, dict): continue
            pick = (seg.get('pick') or '').upper()
            if not pick: continue
            # Line value for spread/total
            line = None
            if market == 'total': line = ctx.get('close_total')
            elif market in ('spread', 'rl'): line = ctx.get('close_spread')
            # Odds
            odds = None
            if market == 'ml':
                odds = ctx.get(home_ml_col) if pick == 'HOME' else ctx.get(away_ml_col)
                # American to decimal
                if odds is not None:
                    try:
                        o = int(odds)
                        odds = round(1 + (100 / -o), 3) if o < 0 else round(1 + (o / 100), 3)
                    except Exception:
                        odds = None
            rows_to_write.append({
                'sport': sport, 'game_id': gid,
                'snapshot_ts': now_iso, 'market': market,
                'pick_side': pick,
                'money_pct': seg.get('money'),
                'bets_pct': seg.get('bets'),
                'divergence': seg.get('div'),
                'line': line,
                'odds_pick': odds,
                'source': seg_source(seg),
                'raw': seg,
            })

    if not rows_to_write:
        print('  no snapshot data to write'); return 0

    if dry_run:
        print(f'  [DRY] would write {len(rows_to_write)} rows (sample):')
        for row in rows_to_write[:3]:
            print(f'    {row["game_id"][:8]} {row["market"]:6} pick={row["pick_side"]} '
                  f'money={row["money_pct"]}%')
        return len(rows_to_write)

    written = 0
    # Batch upsert
    for i in range(0, len(rows_to_write), 100):
        chunk = rows_to_write[i:i+100]
        rr = requests.post(
            f'{SB}/rest/v1/line_snapshot?on_conflict=sport,game_id,market,snapshot_ts,source',
            headers=H_WRITE, json=chunk, timeout=20)
        if rr.status_code in (200, 201, 204):
            written += len(chunk)
        else:
            print(f'  chunk {i}: {rr.status_code} {rr.text[:200]}')
    print(f'  wrote {written} line_snapshot rows @ {now_iso}')
    return written


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport', default='MLB')
    p.add_argument('--date')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    run(sport=args.sport, game_date=args.date, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
