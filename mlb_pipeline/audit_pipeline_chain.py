#!/usr/bin/env python3
"""audit_pipeline_chain.py — walk the whole chain, per sport, and say where
each link breaks.

Andy, 2026-12-08: "We pull data from sources-> data goes into data base and
stored -> fed to engine so it can evaluate signals and evything juts like i
do for collegbasketball and make decion. Decion is stored and presented in
app-> Whatever is stored is graded against box score and player data. NOt
hard why is this is so fucked up across wveey sport."

He is right that the chain is simple. The reason it keeps breaking is that
every sport implemented the SAME six links with DIFFERENT column names, key
spaces and writers, and nothing ever asserted that the links join. Each
defect found on 2026-12-08 was a seam, not a stage:

  * `flow` vs `oddscrowd_snapshot`      -> money flow never measured
  * md5 vs ncaab_YYYYMMDD_Away_Home     -> 26 receipts with no grading path
  * a third 16-hex id on the POTD       -> a win sat 'Pending'
  * 'HOME' vs 'H' from spread_cover     -> an ATS record frozen at 0-0
  * ('RAW', x) never converted           -> NBA factor grading crashed always
  * game_time_et vs commence_time_utc   -> no shared pre-tip test

A stage that works is easy to verify. A SEAM is only visible if something
joins both sides and counts, which is what this does. It is a detector:
exit 1 on any finding, so run_step.sh turns the step amber.

CLI
    python audit_pipeline_chain.py
    python audit_pipeline_chain.py --date 2026-12-08
    python audit_pipeline_chain.py --sport NBA
    python audit_pipeline_chain.py --self-test
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:                                          # noqa: BLE001
        pass

_ENV = Path(__file__).resolve().parent / '.env'
if _ENV.exists():
    for _l in _ENV.read_text(encoding='utf-8').split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

import requests                                                # noqa: E402

SB = os.environ.get('SUPABASE_URL', '')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

#: sport -> (context table, results table, tip column, context key column)
#: The tip column alone is three different names across six sports, which is
#: why no shared "is this pre-tip" test ever existed.
SPORTS = {
    'NCAAB': ('ncaab_game_context', 'ncaab_game_results', 'game_time_et',
              'game_id'),
    'NBA':   ('nba_game_context',   'nba_game_results',   'commence_time_utc',
              'game_id'),
    'NHL':   ('nhl_game_context',   'nhl_game_results',   'commence_time',
              'game_id'),
    'NFL':   ('nfl_game_context',   'nfl_game_results',   'commence_time',
              'game_id'),
    'NCAAF': ('ncaaf_game_context', 'ncaaf_game_results',  'commence_time',
              'game_id'),
    'MLB':   ('mlb_game_context',   'mlb_game_results',   'commence_time',
              'game_id'),
}


def pg(table, select, key='id', **params):
    """Keyset-paged read. PostgREST caps a response at 1,000 rows whatever
    `limit` says, and OFFSET paging on a non-unique key fabricates rows."""
    out, last = [], (0 if key == 'id' else '')
    while True:
        q = dict(params)
        q.update({'select': select, key: f'gt.{last}',
                  'order': f'{key}.asc', 'limit': '1000'})
        try:
            r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=q,
                             timeout=180)
        except requests.RequestException as ex:
            return out, f'{type(ex).__name__}'
        if r.status_code != 200:
            try:
                msg = r.json().get('message', '')[:80]
            except Exception:                                  # noqa: BLE001
                msg = r.text[:80]
            return out, f'{r.status_code} {msg}'
        b = r.json()
        if not isinstance(b, list) or not b:
            return out, None
        out += b
        last = b[-1].get(key)
        if len(b) < 1000 or last in (None, ''):
            return out, None


def jd(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return None
    return v


def et_today():
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)) \
        .date().isoformat()


def nz(s):
    return ' '.join(str(s or '').lower().replace('.', '').replace("'", '')
                    .split())


def chain_for(sport, date, yday):
    """Return a list of (link, status, detail). status in OK/GAP/BROKEN/NA."""
    ctx_t, res_t, tip_col, ckey = SPORTS[sport]
    out = []

    def add(link, status, detail):
        out.append((link, status, detail))

    # ── 1. SOURCES -> DATABASE
    ctx, err = pg(ctx_t, '*', key=ckey, game_date=f'eq.{date}')
    if err:
        add('1 ingest', 'BROKEN', f'{ctx_t}: {err}')
        return out
    if not ctx:
        add('1 ingest', 'NA', f'no {sport} slate on {date}')
        return out
    add('1 ingest', 'OK', f'{len(ctx)} context row(s)')

    # ── 2. PRICES STORED
    def filled(col):
        return sum(1 for c in ctx if c.get(col) is not None)
    cs, ct = filled('close_spread'), filled('close_total')
    mls = [c for c in ctx
           if any(c.get(k) is not None for k in
                  ('close_home_ml', 'home_ml_close', 'home_ml_odds'))]
    n = len(ctx)
    add('2 prices',
        'OK' if (cs == n and ct == n) else 'GAP',
        f'spread {cs}/{n}, total {ct}/{n}, any ML {len(mls)}/{n}')

    # ── 3. ENGINE PRODUCED A DECISION
    pps = [jd(c.get('primary_play')) for c in ctx]
    have = [p for p in pps if isinstance(p, dict) and p]
    tiers = {}
    for p in have:
        tiers[str(p.get('tier'))] = tiers.get(str(p.get('tier')), 0) + 1
    publishable = sum(v for k, v in tiers.items()
                      if k.upper() in ('PRIME', 'STRONG'))
    add('3 engine',
        'OK' if len(have) == n else 'GAP',
        f'{len(have)}/{n} have a play; tiers {tiers}')
    add('3b publishable',
        'OK' if publishable else 'GAP',
        f'{publishable}/{n} at PRIME or STRONG — a card needing those shows '
        f'{"nothing" if not publishable else str(publishable)}')

    # ── 3c. THE COUNTERFACTUAL (can a cap ever lift?)
    alt = sum(1 for p in have if p.get('_ensemble_all_markets'))
    add('3c counterfactual',
        'OK' if alt else 'GAP',
        f'{alt}/{len(have)} record the markets NOT chosen')

    # ── 4. DECISION STORED AS A RECEIPT
    rec, rerr = pg('public_receipts',
                   'id,surface,market,result,pick_odds,game_id,matchup',
                   sport=f'eq.{sport}', game_date=f'eq.{date}')
    if rerr:
        add('4 receipts', 'BROKEN', f'public_receipts: {rerr}')
    else:
        surfaces = sorted({str(r.get('surface')) for r in rec})
        add('4 receipts',
            'OK' if rec else 'GAP',
            f'{len(rec)} receipt(s) on {len(surfaces)} surface(s): '
            f'{", ".join(surfaces) or "none"}')

    # ── 5. THE KEY SPACES JOIN (the seam that hid for a season)
    res, e2 = pg(res_t, f'{ckey},game_date,home_team,away_team,home_score,'
                        f'away_score', key=ckey, game_date=f'eq.{yday}')
    yctx, e3 = pg(ctx_t, f'{ckey},home_team,away_team', key=ckey,
                  game_date=f'eq.{yday}')
    if e2 or e3:
        add('5 key join', 'BROKEN', f'{e2 or ""} {e3 or ""}'.strip())
    elif not res or not yctx:
        add('5 key join', 'NA', f'no {sport} games on {yday} to join')
    else:
        rids = {str(r.get(ckey)) for r in res}
        cids = {str(c.get(ckey)) for c in yctx}
        shared = len(rids & cids)
        pairs = {frozenset((nz(r.get('home_team')), nz(r.get('away_team'))))
                 for r in res}
        byname = sum(1 for c in yctx
                     if frozenset((nz(c.get('home_team')),
                                   nz(c.get('away_team')))) in pairs)
        add('5 key join',
            'OK' if shared == len(cids) else 'BROKEN',
            f'{shared}/{len(cids)} context ids match a results id; '
            f'{byname}/{len(yctx)} match by TEAM PAIR instead')

    # ── 6. GRADED AGAINST THE BOX SCORE
    yrec, e4 = pg('public_receipts', 'id,result,surface,market',
                  sport=f'eq.{sport}', game_date=f'eq.{yday}')
    if e4:
        add('6 graded', 'BROKEN', f'public_receipts: {e4}')
    elif not yrec:
        add('6 graded', 'NA', f'no {sport} receipts on {yday}')
    else:
        # Count ungraded on `result`, NEVER on graded_at: 5,245 rows carry a
        # W/L with graded_at NULL.
        ung = [r for r in yrec if not str(r.get('result') or '').strip()]
        add('6 graded',
            'OK' if not ung else 'GAP',
            f'{len(yrec) - len(ung)}/{len(yrec)} graded, {len(ung)} still '
            f'ungraded on {yday}')

    # ── 7. BOX SCORE DEPTH (can a factor be rebuilt walk-forward?)
    if res:
        cols = set(res[0].keys())
        box = sorted(c for c in cols if any(
            t in c for t in ('fta', 'ftm', 'reb', 'orb', 'fg', 'ast', 'stl',
                             'blk', 'tov')))
        add('7 box depth',
            'OK' if box else 'GAP',
            f'{len(box)} per-team box column(s) in {res_t} — '
            f'{"factors can be rebuilt walk-forward" if box else "only final scores, so a factor history CANNOT be reconstructed"}')
    return out


def run(date, only=None) -> int:
    yday = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
    print(f'=== pipeline chain · slate {date} · grading {yday} ===')
    print('    sources -> database -> engine -> decision -> app -> graded')
    bad = 0
    want = [only.upper()] if only else list(SPORTS)
    for sport in want:
        if sport not in SPORTS:
            print(f'  {sport}: not a known sport')
            continue
        print(f'\n  ── {sport} ' + '─' * (54 - len(sport)))
        for link, status, detail in chain_for(sport, date, yday):
            mark = {'OK': ' ok ', 'GAP': 'GAP ', 'BROKEN': '!!!!',
                    'NA': ' -- '}[status]
            print(f'  [{mark}] {link:18} {detail}')
            if status in ('GAP', 'BROKEN'):
                bad += 1
    print(f'\n  {bad} finding(s) across {len(want)} sport(s)')
    return 1 if bad else 0


def self_test() -> int:
    ok = f_ = 0

    def chk(c, w):
        nonlocal ok, f_
        if c:
            ok += 1
            print(f'  ok   {w}')
        else:
            f_ += 1
            print(f'  FAIL {w}')

    chk(nz('St. Johns') == nz("St Johns"),
        'the name key folds punctuation so a join is not defeated by a dot')
    chk(nz(' Penn  St. ') == 'penn st',
        'it also folds case and repeated whitespace')
    chk(nz(None) == '', 'a missing name normalises to empty, not a crash')
    chk(jd('{"a":1}') == {'a': 1}, 'a JSON string column is parsed')
    chk(jd({'a': 1}) == {'a': 1}, 'an already-parsed column passes through')
    chk(jd('not json') is None, 'unparseable JSON is None, not a crash')
    chk(jd(None) is None, 'None stays None')
    chk(set(SPORTS) == {'NCAAB', 'NBA', 'NHL', 'NFL', 'NCAAF', 'MLB'},
        'all six sports are covered, so no sport can be silently skipped')
    chk(len({v[2] for v in SPORTS.values()}) >= 3,
        'the tip column really is several different names — the thing that '
        'stopped one shared pre-tip test existing')
    print(f'{ok}/{ok + f_} self-test checks pass')
    return 1 if f_ else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--sport')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not SB or not KEY:
        print('SUPABASE env missing')
        return 2
    return run(a.date or et_today(), a.sport)


if __name__ == '__main__':
    sys.exit(main())
