"""Compute external_source_track_record rollup (2026-08-15 pm).

Nightly job: reads all graded rows from external_picks, groups by
(source × sport × surface × window), computes hit rate + ROI, upserts
into external_source_track_record (existing table from
20260731_jerry_synthesis_tables.sql).

Play_of_day + Steam Room UI read this table to weight external picks by
their actual track record instead of treating them all as equal-weight
votes.

CLI
  python compute_external_source_records.py              # all sports
  python compute_external_source_records.py --sport MLB  # single sport
"""
from __future__ import annotations
import argparse, os, sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from collections import defaultdict

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ  = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

WINDOWS = [7, 30, 90, 9999]  # 9999 = lifetime


def american_to_decimal(am):
    try: am = int(am)
    except (TypeError, ValueError): return None
    if am >= 100:  return 1 + am / 100.0
    if am <= -100: return 1 + 100.0 / abs(am)
    return None


def _norm_result(r: str | None) -> str:
    """Normalize result to WIN/LOSS/PUSH/None. external_picks uses
    single-letter W/L/P; some sources may write full words."""
    if r is None: return ''
    r = str(r).strip().upper()
    if r in ('W', 'WIN'): return 'WIN'
    if r in ('L', 'LOSS'): return 'LOSS'
    if r in ('P', 'PUSH'): return 'PUSH'
    return ''


def pick_roi(result: str, odds_american):
    """1u flat stake ROI, or None when the price is unknown.

    2026-10-10 · B73c · THE -110 ASSUMPTION WAS INVENTING NUMBERS.
    This used to `return 0.91  # default -110 assumption` for any winning
    pick with no odds. Five sources carry NO price at all:

        scoresandodds 2,568 rows · 0% priced
        action        1,234 rows · 0%
        sbr             860 rows · 0%
        dimers          507 rows · 0%
        tonyspicks       53 rows · 0%
        (pickdawgz      692 rows · 1%)

    ~5,300 graded rows, and for all of them the stored ROI was a fabrication.
    It is worst precisely where it matters most: dimers is ml-ONLY and picks
    the highest win-probability side, hitting 77.1% on n=468. Valued at an
    assumed -110 that becomes roughly +47% ROI, and the table shows +53% on
    the 30d window. Priced honestly it is nowhere near that — at -250
    breakeven is 71.4%, at -300 it is 75.0%, at -400 it is 80.0%. So the
    single best-looking source in the whole table might be marginal or
    losing, and the -110 default is what hid it.

    Returning None instead means the caller must decide what to do with an
    unpriced pick, rather than silently crediting it with a price it never
    had. A missing number is recoverable; a confident wrong one is not.
    """
    r = _norm_result(result)
    if r == 'PUSH': return 0.0
    if r == 'LOSS': return -1.0
    if r == 'WIN':
        d = american_to_decimal(odds_american)
        return (d - 1.0) if d else None
    return 0.0


def run(sport_filter: str | None = None, dry_run: bool = False) -> None:
    print(f'=== external_source_records rollup ===')
    # Pull all graded external picks
    # ══ 2026-12-13 · PAGE TO EXHAUSTION, IN A DEFINED ORDER ════════════
    #
    # ANDY: "the external records on nfl game reads are displaying
    # incorrectly, the record should be pretty vast and i see some that
    # are small samples."
    #
    # He was right, and the cause was here, not in the display. This read
    # `range(0, 20000, 1000)` with NO `order=`:
    #
    #   * 27,135 graded rows exist; the cap read 20,000 -> 7,135 (26%)
    #     were never read AT ALL.
    #   * PostgREST paging without ORDER BY is undefined, and in practice
    #     came back in physical/insert order, which tracks game_date. So
    #     the 7,135 rows dropped were the NEWEST ones: measured 12-13 the
    #     scan saw game_date 2026-07-21..2026-12-12 overall but NFL only
    #     2026-09-04..2026-11-29 — the last two NFL weeks were invisible.
    #   * The truncation boundary (~2026-11-11) landed just before the
    #     30-day window (>= 2026-11-13), which is the window the game-read
    #     chips use (GameDetailV2 .eq('window_days', 30)). So the 30d
    #     window sat almost entirely inside the dropped region:
    #
    #         NFL 30d deduped   TRUE 410   |   as computed 29-85
    #         scoresandodds     134        |   3
    #         covers             57        |   9
    #         dimers             54        |   2
    #
    #     Lifetime looked roughly sane (scoresandodds 454 true vs 443
    #     stored) because it is dominated by older rows that DID get read,
    #     which is exactly why this hid: the bug only empties the recent
    #     windows, and those are the ones on screen.
    #   * Because the order was undefined, the dropped slice also varied
    #     between runs — two runs on the same data gave NFL 30d totals of
    #     29 and ~85. A record that moves without the data moving is not
    #     a record.
    #
    # `order=id.asc` makes the page boundaries stable, and the loop now
    # ends only when a short page proves exhaustion. The sport filter goes
    # INTO the query as well: filtering after the fetch meant a
    # `--sport NFL` run still spent its budget on 20,000 mixed rows and
    # then threw most of them away.
    rows = []
    off = 0
    PAGE = 1000
    _sport_q = f'&sport=eq.{sport_filter}' if sport_filter else ''
    while True:
        r = requests.get(
            f'{SB}/rest/v1/external_picks?result=not.is.null'
            f'&select=source,sport,surface,odds_american,result,resolved_at,game_date,game_id,pick_side'
            f'{_sport_q}'
            f'&order=id.asc&limit={PAGE}&offset={off}',
            headers=H_READ, timeout=30)
        if r.status_code != 200:
            # Fail LOUD rather than silently rolling up a partial read --
            # a truncated scan is what produced the bug above, and a
            # half-read window publishes a wrong n with no error anywhere.
            raise RuntimeError(
                f'external_picks page at offset {off} failed '
                f'({r.status_code}): {r.text[:200]}')
        chunk = r.json() or []
        rows += chunk
        if len(chunk) < PAGE: break
        off += PAGE
    print(f'  graded external picks: {len(rows)}'
          + (f' (sport={sport_filter})' if sport_filter else ''))

    # 2026-09-25: collapse repeats of the SAME logical pick before counting.
    # NFL pullers stamped picks with the pull date rather than the game date,
    # so a Sunday game pulled Tue/Wed/Thu/Fri wrote four rows that the unique
    # constraint (source, game_id, surface, game_date, pick_side) could not
    # merge. Every one was then counted as a separate graded pick, inflating
    # sample sizes up to 3.81x — scoresandodds NFL reported 202 graded picks
    # against 53 real ones, and dimers cleared the n>=30 publish gate on 15.
    # Hit rates were roughly preserved (checked: zero duplicates disagreed on
    # result) but n was not, and n is what gates whether a rate is shown.
    #
    # The puller is fixed, but the mis-dated rows already in the table would
    # keep inflating this for as long as their window lasts, so the dedup is
    # applied here too rather than trusting upstream. NCAAF (fixed 08-29) and
    # MLB (daily, pull date == game date) measure 1.00-1.08x, so this is
    # effectively a no-op for them.
    before = len(rows)
    best: dict = {}
    for r in rows:
        key = (r.get('source'), r.get('sport'), r.get('surface'),
               r.get('game_id'), r.get('pick_side'))
        prev = best.get(key)
        # Prefer a row that carries a price, so ROI keeps whatever odds
        # coverage exists; otherwise first-seen wins.
        if prev is None or (prev.get('odds_american') is None
                            and r.get('odds_american') is not None):
            best[key] = r
    rows = list(best.values())
    if before != len(rows):
        print(f'  deduped {before} -> {len(rows)} '
              f'({before - len(rows)} repeat row(s) of the same pick)')

    today = _et_today_date()

    # For each (source, sport, market, window) — compute
    groups = defaultdict(list)
    for r in rows:
        source = (r.get('source') or 'unknown').lower()
        sport = r.get('sport') or 'ALL'
        market = (r.get('surface') or 'ALL').lower()
        # Age of pick in days.
        #
        # == 2026-11-16 - AGED FROM WHEN *WE* GRADED IT, NOT WHEN IT PLAYED =
        # This read `resolved_at or game_date`, so the window measured how
        # long ago OUR RESOLVER RAN. Tonight's NCAAB backfill graded 2,060
        # picks at once, every one stamped resolved_at=today, so games from
        # 11-02 landed in the 7-DAY window and all four windows came back
        # identical:
        #
        #   scoresandodds ALL   7d n=666 hit=48.8
        #   scoresandodds ALL  30d n=666 hit=48.8
        #   scoresandodds ALL  90d n=666 hit=48.8
        #   scoresandodds ALL  all n=666 hit=48.8
        #
        # It is not an NCAAB quirk: ANY backfill or --force-regrade does
        # this to every sport, and it always makes the short windows look
        # like the lifetime record. "How has this source done lately" is a
        # question about WHEN THE GAMES WERE PLAYED, so game_date is the
        # basis and resolved_at is only the fallback for a row that somehow
        # has no game_date. [[feedback_verify_freshness_by_recency_not_date]]
        # [[feedback_a_lag_is_not_a_disagreement]]
        #
        # This moves real numbers: external_source_track_record feeds
        # ensemble_scorer._handler_external, so a source's recent-form
        # weight changes to what the window actually says. That is the
        # point -- the previous value was wrong by construction.
        try:
            resolved_str = r.get('game_date') or r.get('resolved_at')
            if isinstance(resolved_str, str):
                if 'T' in resolved_str:
                    d = datetime.fromisoformat(resolved_str.replace('Z','+00:00')).date()
                else:
                    d = date.fromisoformat(resolved_str[:10])
            else:
                continue
            age_days = (today - d).days
        except (ValueError, TypeError):
            continue

        for win_days in WINDOWS:
            if win_days == 9999 or age_days <= win_days:
                # Also group by market='ALL' aggregate
                groups[(source, sport, market, win_days)].append(r)
                groups[(source, sport, 'ALL', win_days)].append(r)

    payloads = []
    _withheld_unpriced_ml = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for (source, sport, surface, win_days), items in groups.items():
        w = sum(1 for x in items if _norm_result(x.get('result')) == 'WIN')
        l = sum(1 for x in items if _norm_result(x.get('result')) == 'LOSS')
        p = sum(1 for x in items if _norm_result(x.get('result')) == 'PUSH')
        n = w + l + p
        n_graded = w + l  # exclude pushes from hit-rate math
        # ══ 2026-10-28 · A RATE ON n=2 IS NOT A RECORD ══
        # Andy, looking at MLB externals: "external ahndicapper record to be
        # pretty low given an entire year of reagular seaosn picks, did the
        # external handicapper record reste for pist season".
        #
        # Nothing reset. Two separate things were happening and neither is a
        # bug in the arithmetic:
        #
        # 1. THERE WAS NEVER A YEAR OF PICKS. external_picks begins 2026-07
        #    (July 831, Aug 4,228, Sep 4,055, Oct 378), which is why the 90d
        #    and 9999d "lifetime" windows hold IDENTICAL numbers -- oddscrowd
        #    3,017 in both. Lifetime is ~90 days because that is all the
        #    history the scrapers ever stored.
        #
        # 2. MLB VOLUME COLLAPSED WITH THE REGULAR SEASON: 4,055 picks in
        #    September to 378 in October. So the short windows now rest on a
        #    handful of postseason picks, and were being published as records:
        #        pickswise  window=7  n=4  hit_rate 0.0
        #        sbr        window=7  n=2  hit_rate 0.0
        #        tonyspicks window=30 n=2  hit_rate 0.0
        #    69 of 105 seven-day rows had n_graded < 30. A handicapper shown
        #    at 0.0% because two of its picks lost in a thin week reads as a
        #    collapse, and it is the sample size talking.
        #
        # MIN_GRADED_FOR_RATE is Andy's own standing rule (every % shows its n,
        # gate at n>=30). The row is still written -- the source exists and
        # its n is real information -- but the RATE is withheld rather than
        # fabricated. A NULL is visibly absent; 0.0% on n=2 is a false claim.
        MIN_GRADED_FOR_RATE = 30
        # Share of a MONEYLINE group that must carry a price before its
        # hit rate is quotable. Half is low on purpose: the question is
        # whether we can SEE the prices at all, not whether coverage is
        # good. oddscrowd (69-88%) clears it; every 0%-priced source does
        # not.
        MIN_PRICED_SHARE_FOR_ML_RATE = 0.50
        hit_rate = (round(100 * w / n_graded, 2)
                    if n_graded >= MIN_GRADED_FOR_RATE else None)
        # 2026-10-10 · B73c · ROI only over PRICED picks, and NULL when the
        # price is unknown for any of them.
        #
        # pick_roi now returns None for a win with no odds. A LOSS is -1.0
        # regardless of price, so a set of unpriced picks would otherwise
        # aggregate to "every loss counted, every win worth nothing" — an ROI
        # that is not merely imprecise but systematically and severely
        # negative. So the whole ROI is withheld unless every graded pick in
        # the group has a price, rather than mixing priced and unpriced.
        #
        # hit_rate is unaffected and still computed on everything: a hit rate
        # needs no price. The surfaces that lose their ROI are exactly the
        # ones whose ROI was fabricated (scoresandodds, action, sbr, dimers,
        # tonyspicks — ~5,300 rows at 0-1% price coverage).
        units = [pick_roi(x.get('result'), x.get('odds_american'))
                 for x in items]
        decided = [u for u in units if u is not None]
        unpriced = sum(1 for u in units if u is None)
        # ══ 2026-11-17 · AN UNPRICED MONEYLINE HIT RATE IS NOT A RECORD ══
        # The note above is right that "a hit rate needs no price" — for a
        # SPREAD or a TOTAL. Those sit at roughly -110 everywhere, so a hit
        # rate is comparable across sources and against a ~52.4% breakeven.
        # A MONEYLINE has no such anchor: picking -2000 mismatches produces
        # a spectacular hit rate and no edge whatsoever.
        #
        # Measured 2026-11-17 over external_picks since 10-01 — only
        # oddscrowd (69-88%) and pickswise (100%) carry prices at all, and
        # every other source is at ZERO. The sources that look best are
        # exactly the unpriced moneyline ones:
        #     dimers NCAAB 170W-33L  83.7%  n=203  0% priced
        #     dimers MLB            79.5%  n=215  0% priced
        #     dimers NBA            67.4%  n=141  0% priced
        #     dimers NCAAF          68.9%  n=209  0% priced
        # and ensemble_scorer weights opinions BY hit_rate, so the one
        # number that is guaranteed to mean nothing was carrying the most
        # weight. This was open as "dimers NCAAB 83.4% needs the
        # per-market, per-price split" — the split cannot be done, because
        # the price is not there to split on.
        #
        # Withheld at the CHOKEPOINT rather than in each consumer, the way
        # the n_graded floor already is, so every reader inherits it
        # ([[feedback_guard_belongs_at_the_chokepoint]],
        # [[feedback_flat_110_inflates_every_ml_figure]],
        # [[feedback_the_engine_scores_winners_not_prices]]).
        #
        # ALL-surface rows are withheld too when the group is moneyline-
        # dominated, because 'ALL' is what a consumer falls back to.
        #
        # The floor is a SHARE, not "any unpriced pick". `unpriced` above
        # is deliberately strict because ROI needs every price; a hit rate
        # does not, and oddscrowd sits at 69-88% priced. My first cut used
        # `unpriced > 0` and withheld oddscrowd as well, under a message
        # that said "no price on any graded pick" — which for oddscrowd
        # would have been a false statement in our own logs. Count the
        # prices directly, too: a LOSS scores -1.0 with or without a
        # price, so `unpriced` undercounts unpriced losses and is the
        # wrong thing to measure coverage with.
        _priced = sum(1 for x in items
                      if x.get('odds_american') is not None)
        _priced_share = (_priced / n) if n else 0.0
        _ml_share = (sum(1 for x in items
                         if str(x.get('surface') or '').lower() == 'ml')
                     / n) if n else 0.0
        _is_ml_group = (str(surface).lower() == 'ml'
                        or (str(surface).upper() == 'ALL'
                            and _ml_share >= 0.80))
        if (_is_ml_group and hit_rate is not None
                and _priced_share < MIN_PRICED_SHARE_FOR_ML_RATE):
            _withheld_unpriced_ml.append(
                (source, sport, surface, win_days, hit_rate, n_graded,
                 _priced_share))
            hit_rate = None
        # Same floor on ROI, for the same reason: an ROI built from two
        # graded picks is noise wearing a percent sign.
        roi = (round(100 * sum(decided) / n, 2)
               if (n and unpriced == 0 and n_graded >= MIN_GRADED_FOR_RATE)
               else None)
        payloads.append({
            'source': source, 'sport': sport, 'surface': surface,
            'window_days': win_days,
            'n_picks': n, 'n_wins': w, 'n_losses': l, 'n_pushes': p,
            'hit_rate': hit_rate, 'roi': roi,
            'computed_at': now_iso,
        })

    print(f'  rollup rows to write: {len(payloads)}')
    if _withheld_unpriced_ml:
        print('    rows whose rate is WITHHELD as an UNPRICED MONEYLINE: %d'
              % len(_withheld_unpriced_ml))
        _seen = set()
        for _src, _sp, _sf, _wd, _hr, _ng, _ps in sorted(
                _withheld_unpriced_ml):
            if (_src, _sp) in _seen:
                continue
            _seen.add((_src, _sp))
            print('      %-14s %-6s %-5s was %.1f%% on n=%d with only '
                  '%.0f%% of picks priced - a winner count, not an edge'
                  % (_src, _sp, _sf, _hr, _ng, 100 * _ps))
    # == 2026-10-28 . R17 . IT HAD NO --dry-run AND WROTE ANYWAY ==
    # Same gap as generate_daily_degen, which cost an accidental overwrite
    # of a live card earlier today. This writes external_source_track_record,
    # which is user-facing, so previewing it has to be possible.
    if dry_run:
        import collections as _c
        _w = _c.Counter()
        for _p in payloads:
            _w[(str(_p.get('sport')), _p.get('window_days'))] += 1
        _nr = sum(1 for _p in payloads if _p.get('hit_rate') is None)
        print('  [DRY RUN] nothing written.')
        print('    rows by (sport, window): %s'
              % dict(sorted(_w.items(), key=lambda z: str(z[0]))))
        print('    rows whose rate is WITHHELD for n_graded < %d: %d'
              % (MIN_GRADED_FOR_RATE, _nr))
        return
    written = 0
    for i in range(0, len(payloads), 500):
        chunk = payloads[i:i+500]
        pr = requests.post(
            f'{SB}/rest/v1/external_source_track_record'
            f'?on_conflict=source,sport,surface,window_days',
            headers=H_WRITE, json=chunk, timeout=30)
        if pr.status_code in (200, 201, 204):
            written += len(chunk)
        else:
            print(f'  ✗ chunk {i}: {pr.status_code} {pr.text[:150]}')
    print(f'  ✓ wrote {written} rollup rows')

    # 2026-08-26 stale-key sweep. Upsert doesn't delete keys that no
    # longer have any graded picks. Triggered by SBR MLB total 0-85:
    # after we nulled 85 bad rows in external_picks (SBR "totals" were
    # market %% not real picks), the aggregator wrote no new payload
    # for that (source, sport, surface, window) key, so the stale 0-85
    # persisted in track_record and drove ensemble fade-flips off phantom
    # losing records. Delete rows in track_record whose composite key
    # doesn't appear in the current payload set.
    if not sport_filter:  # only sweep on full runs
        try:
            fresh_keys = {(p['source'], p['sport'], p['surface'], p['window_days'])
                          for p in payloads}
            r = requests.get(f'{SB}/rest/v1/external_source_track_record'
                             '?select=id,source,sport,surface,window_days',
                             headers=H_READ, timeout=30)
            existing = r.json() if r.status_code == 200 else []
            stale = [row['id'] for row in existing
                     if (row['source'], row['sport'], row['surface'],
                         row['window_days']) not in fresh_keys]
            if stale:
                # delete in batches of 200
                deleted = 0
                for i in range(0, len(stale), 200):
                    batch = stale[i:i+200]
                    ids_csv = ','.join(str(x) for x in batch)
                    dr = requests.delete(
                        f'{SB}/rest/v1/external_source_track_record'
                        f'?id=in.({ids_csv})',
                        headers=H_WRITE, timeout=30)
                    if dr.status_code in (200, 204):
                        deleted += len(batch)
                print(f'  🧹 swept {deleted} stale track-record keys '
                      f'(source/surface combos with no current graded picks)')
        except Exception as e:
            print(f'  ⚠ stale-key sweep failed: {type(e).__name__}: {e}')


def _et_today_date() -> date:
    """Today in ET, not on the runner's clock.

    2026-10-21: backward windows across this project were built from the
    runner's local date, which is TOMORROW in ET for the four-to-five hours
    a night UTC and ET disagree. Measured on compute_surface_records the
    same day, that silently dropped the oldest day of every d7 and d30 the
    Receipts tab showed. zoneinfo so 2026-11-01's DST change does not
    reintroduce it.
    """
    now_utc = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now_utc.astimezone(ZoneInfo('America/New_York')).date()
    except Exception:
        return (now_utc - timedelta(hours=5)).date()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport')
    p.add_argument('--dry-run', action='store_true',
                   help='compute and summarise, write nothing')
    args = p.parse_args()
    run(sport_filter=args.sport, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
