"""ufc_backfill_fight_stats — fill the four empty per-fight stat columns.

WHY. ufc_fighter_history.sig_strikes_landed / sig_strikes_attempted /
takedowns_landed / takedowns_attempted are 0 of 7,401 populated. The
columns exist and were never filled. That is what blocks an honest rebuild
of the striking/grappling features: ufc_features.fetch_fighter_career_stats
reads ufc_fighter_stats, which is a single CURRENT snapshot per fighter
(max 1 row, updated_at 2026-04 for 924/1000 sampled) with no as-of-date,
so every v1/v2 training row carried stats scraped after its own fight.
24 of 50 features leaked; 82.4% of top-15 gain leaked. See
ufc_train_clean.py and ufc_compute_ev.PUBLISH_ENABLED for the measurements.

Once these columns are filled, career str_acc / td_avg and friends can be
aggregated with a strict `fight_date < target` bound, the same discipline
compute_pre_fight_record already uses, and the rate features become honest.

WHY NOT UFCSTATS. ufcstats.com is the origin of fighter_url and was the
original scraper's source, but as of 2026-12-12 every content path returns
a 2,974-byte JavaScript proof-of-work interstitial ("Checking your
browser…", meta robots noindex, inline SHA-256 round constants). Only
/robots.txt is served, which itself says `User-agent: * / Allow: /`.
Solving that challenge would be circumventing a bot protection, so this
does not attempt it — the same call already made for OddsCrowd (see
pull_status.RETIRED_SOURCES). ufc_espn_enrich.py already records that the
ufcstats scraper "has been failing silently" since 2026-08-08, so that
route was dead before this.

SOURCE USED: ESPN's public core API, already used by ufc_espn_enrich.py.
  events       /v2/sports/mma/leagues/ufc/events?dates=YYYY
  event        -> competitions[] -> competitors[] ($ref each)
  statistics   .../competitors/{athlete_id}/statistics
It carries sigStrikesLanded/Attempted and takedownsLanded/Attempted
directly, plus knockDowns, submissions, reversals and position breakdowns
that these four columns have nowhere to put.

JOIN. ESPN gives athlete names; ufc_fighter_history keys on fighter_url.
Matching is (normalised name, fight_date). Name matching is the known weak
link in this pipeline — the UFC grader has 7 real ESPN name-match failures
— so every unmatched row is COUNTED AND REPORTED, never guessed at.

    python ufc_backfill_fight_stats.py --years 2026 --limit-events 2 --dry-run
    python ufc_backfill_fight_stats.py --years 2010-2026 --apply
"""
from __future__ import annotations
import os, sys, re, json, time, argparse, unicodedata
from pathlib import Path
from collections import defaultdict

import requests

for _l in Path(__file__).with_name('.env').read_text(encoding='utf-8').split('\n'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())
SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}

ESPN = 'http://sports.core.api.espn.com/v2/sports/mma/leagues/ufc'
DELAY = 0.15                      # ~6-7 req/s, polite
CKPT = Path(__file__).with_name('.ufc_backfill_ckpt.json')
SESS = requests.Session()
NAME_CACHE: dict[str, str] = {}

STAT_MAP = {
    'sigStrikesLanded':    'sig_strikes_landed',
    'sigStrikesAttempted': 'sig_strikes_attempted',
    'takedownsLanded':     'takedowns_landed',
    'takedownsAttempted':  'takedowns_attempted',
}


def norm(n: str) -> str:
    n = unicodedata.normalize('NFKD', n or '')
    n = ''.join(c for c in n if not unicodedata.combining(c))
    n = re.sub(r"[^a-z ]", '', n.lower())
    return re.sub(r'\s+', ' ', n).strip()


def lookup(idx, name, date):
    """Match on (name, date) with a +/-1 day window.

    ESPN stamps a competition in UTC; ufcstats (and so ufc_fighter_history)
    uses the local event date. An evening-ET card therefore lands a day
    later on ESPN — UFC 324 is 2026-01-24 here and 2026-01-25 there, which
    left 36 of 48 competitors unmatched on the first dry run. The window is
    safe because no fighter competes on consecutive days.
    """
    from datetime import date as _d, timedelta as _td
    n = norm(name)
    try:
        y, m, dd = [int(x) for x in date.split('-')]
        base = _d(y, m, dd)
    except Exception:
        return idx.get((n, date), [])
    for off in (0, -1, 1):
        rows = idx.get((n, (base + _td(days=off)).isoformat()))
        if rows:
            return rows
    return []


def get(url, tries=4):
    for i in range(tries):
        try:
            r = SESS.get(url, timeout=25)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (404, 400):
                return None
        except Exception:
            pass
        time.sleep(0.5 * (i + 1))
    return None


def pull_history():
    out = []
    for off in range(0, 40000, 1000):
        r = SESS.get(f'{SB}/rest/v1/ufc_fighter_history',
                     params={'select': 'id,fighter_name,fighter_url,fight_date,'
                                       'sig_strikes_landed',
                             'limit': 1000, 'offset': off},
                     headers=H_READ, timeout=90)
        c = r.json()
        if isinstance(c, dict):
            raise RuntimeError(c)
        out.extend(c)
        if len(c) < 1000:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--years', default='2010-2026',
                    help='YYYY or YYYY-YYYY')
    ap.add_argument('--limit-events', type=int)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--fresh', action='store_true', help='ignore checkpoint')
    a = ap.parse_args()
    if not (a.dry_run or a.apply):
        print('pass --dry-run or --apply'); return 2

    if '-' in a.years:
        y0, y1 = [int(x) for x in a.years.split('-')]
    else:
        y0 = y1 = int(a.years)

    print('indexing ufc_fighter_history…')
    hist = pull_history()
    idx = defaultdict(list)
    for h in hist:
        if h.get('fight_date') and h.get('fighter_name'):
            idx[(norm(h['fighter_name']), h['fight_date'][:10])].append(h)
    print(f'  {len(hist)} rows, {len(idx)} (name,date) keys, '
          f'{sum(1 for h in hist if h.get("sig_strikes_landed") is not None)} already filled')

    done = set()
    if CKPT.exists() and not a.fresh:
        done = set(json.loads(CKPT.read_text(encoding='utf-8')).get('competitions', []))
        print(f'  checkpoint: {len(done)} competitions already processed')

    ev_refs = []
    for y in range(y0, y1 + 1):
        d = get(f'{ESPN}/events?dates={y}&limit=200')
        items = (d or {}).get('items') or []
        ev_refs += [i['$ref'] for i in items if '$ref' in i]
        print(f'  {y}: {len(items)} events')
        time.sleep(DELAY)
    if a.limit_events:
        ev_refs = ev_refs[:a.limit_events]
    print(f'total events to walk: {len(ev_refs)}')

    stats_done = matched = unmatched = patched = no_stats = 0
    unmatched_ex = []
    for n, ref in enumerate(ev_refs, 1):
        ev = get(ref)
        time.sleep(DELAY)
        if not ev:
            continue
        for comp in (ev.get('competitions') or []):
            cid = str(comp.get('id') or '')
            if cid in done:
                continue
            cdate = (comp.get('date') or ev.get('date') or '')[:10]
            for cr in (comp.get('competitors') or []):
                aid = str(cr.get('id') or '')
                if not aid:
                    continue
                # Athlete names are cached: ~11,000 competitor slots cover
                # only ~2,500 distinct fighters, so this removes most of the
                # per-competitor round trips.
                if aid in NAME_CACHE:
                    nm = NAME_CACHE[aid]
                else:
                    ath = get((cr.get('athlete') or {}).get('$ref', ''))
                    time.sleep(DELAY)
                    nm = (ath or {}).get('displayName') or ''
                    NAME_CACHE[aid] = nm
                st = get(f'{ESPN}/events/{ev.get("id")}/competitions/{cid}'
                         f'/competitors/{aid}/statistics?lang=en&region=us')
                time.sleep(DELAY)
                stats_done += 1
                vals = {}
                for cat in ((st or {}).get('splits', {}) or {}).get('categories', []) or []:
                    for s in cat.get('stats') or []:
                        if s.get('name') in STAT_MAP and s.get('value') is not None:
                            vals[STAT_MAP[s['name']]] = int(float(s['value']))
                if not vals:
                    no_stats += 1
                    continue
                rows = lookup(idx, nm, cdate)
                if not rows:
                    unmatched += 1
                    if len(unmatched_ex) < 12:
                        unmatched_ex.append(f'{nm} @ {cdate}')
                    continue
                matched += 1
                for row in rows:
                    if a.apply:
                        r = SESS.patch(f'{SB}/rest/v1/ufc_fighter_history',
                                       params={'id': f'eq.{row["id"]}'},
                                       headers=H_WRITE, json=vals, timeout=30)
                        if r.status_code in (200, 204):
                            patched += 1
                    else:
                        patched += 1
            done.add(cid)
        if a.apply and n % 10 == 0:
            CKPT.write_text(json.dumps({'competitions': sorted(done)}), encoding='utf-8')
        if n % 10 == 0 or n == len(ev_refs):
            print(f'  [{n}/{len(ev_refs)}] stats={stats_done} matched={matched} '
                  f'unmatched={unmatched} no_stats={no_stats} '
                  f'{"patched" if a.apply else "would patch"}={patched}', flush=True)

    if a.apply:
        CKPT.write_text(json.dumps({'competitions': sorted(done)}), encoding='utf-8')
    print(f'\n=== {"APPLIED" if a.apply else "DRY RUN"} ===')
    print(f'  competitor-stat fetches : {stats_done}')
    print(f'  matched to history      : {matched}')
    print(f'  ESPN had no stats       : {no_stats}')
    print(f'  unmatched (name/date)   : {unmatched}')
    print(f'  rows {"patched" if a.apply else "that would be patched"}: {patched}')
    if unmatched_ex:
        print('  unmatched examples:')
        for e in unmatched_ex:
            print(f'    {e}')
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
