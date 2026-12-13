#!/usr/bin/env python3
"""Extend ufc_fighter_history from ESPN, for the 3,679 fighters with none.

WHY ESPN AND NOT ufcstats
-------------------------
Every existing row (7,401, 783 fighters, scraped 2026-05-06) came from
ufcstats.com, which since 2026-12 serves a JavaScript proof-of-work
interstitial on every content path. That is not being bypassed. ESPN's core
API carries UFC events back to 1994 and already proved itself in
ufc_backfill_fight_stats.py, which populated 95.4% of the per-fight strike
and takedown columns from it.

WHAT "THE REST OF THE FIGHTERS" ACTUALLY MEANS
----------------------------------------------
Measured 2026-12-12 before writing any of this:
  * 4,461 fighters in ufc_fighter_stats carry a ufcstats fighter_url
  * 783 of them have any ufc_fighter_history rows -> 3,679 have ZERO
  * all 331 fighters appearing in ufc_picks already have history (100%)

So the gap is NOT the carded fighters. It is everyone who has not been
carded yet, which is forward value: a debutant or returning fighter today
reads prior=0 and falls to DEFAULTS.

A SEPARATE NUMBER THAT IS NOT A GAP: carded fighters average 22.4 declared
wins+losses+draws against 10.2 history rows, a mean "deficit" of 12.1. Most
of that is NOT missing data -- ufcstats listed UFC-promotion bouts while the
record column counts all professional fights. Patricio Pitbull reads 47
declared against 3 history rows because ~30 of his fights were Bellator.
Do not chase that difference to zero; ESPN is also UFC-centric.

KEY SPACE -- THE THING THAT MAKES OR BREAKS THIS
------------------------------------------------
ufc_fighter_history.fighter_url is a ufcstats URL and that is what
ufc_picks.fighter_a_url holds, so rates_for_url joins on it. ESPN knows
nothing about ufcstats ids. Every row written here therefore resolves
ESPN displayName -> ufc_fighter_stats.fighter_name -> fighter_url, and a
fighter who does not resolve is SKIPPED rather than given a synthetic key:
a second key space in this table would silently split every timeline.

Ambiguous names are refused, not guessed -- the table holds two Kopylovs
and ufc_asof_rates.rates_for_name already refuses them for the same reason.

OPPONENT URLS ARE NOT OPTIONAL. ufc_asof_rates.build_timelines looks the
opponent up as (opponent_url, fight_date) and takes o_sl/o_sa/o_tl/o_ta
from it, which is what str_def, td_def and sapm are computed from. Both
competitors come from the same ESPN competition, so each row's
opponent_url is set from the other side's resolved url -- and left NULL
when the opponent does not resolve, which costs those three rates for that
fight and leaves str_acc/td_acc/slpm/td_avg intact (rates_before falls back
per field, not wholesale).

DUPLICATES ARE THE REAL DANGER
------------------------------
rates_before SUMS over prior fights. A duplicated fight double-counts
strikes and minutes, so a careless insert would corrupt the as-of rates of
exactly the veterans whose rates matter most. Two defences:
  * ESPN stamps competitions in UTC and ufcstats used the local event date,
    so the same fight can differ by one day (documented in
    ufc_backfill_fight_stats.lookup). Dedupe therefore matches a candidate
    against every existing date for that fighter within +/-1 DAY, not on
    equality.
  * BUT A DATE MATCH ALONE IS NOT THE SAME FIGHT. UFC 1-23 were
    SINGLE-NIGHT TOURNAMENTS, so a fighter really does hold two or three
    bouts on one date -- Miesha Tate has two rows on 2010-08-13 against
    Hitomi Akano and Maiju Kujala. Deduping on date alone would silently
    DROP the second and third bout of every tournament night. So a
    candidate is a duplicate only when the OPPONENT matches too, by
    opponent_url where available and normalised opponent_name otherwise.
  * The pull dedupes against itself, so a re-run cannot stack rows.

Usage:
    python ufc_build_history_espn.py --years 1994-2026 --dry-run
    python ufc_build_history_espn.py --years 1994-2026 --apply
"""
from __future__ import annotations
import argparse, datetime as dt, json, os, re, sys, time, unicodedata
from pathlib import Path
import requests

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

SB = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=minimal'}

ESPN = 'http://sports.core.api.espn.com/v2/sports/mma/leagues/ufc'
DELAY = 0.15
CKPT = Path(__file__).with_name('.ufc_history_espn_ckpt.json')
SESS = requests.Session()

STAT_MAP = {
    'sigStrikesLanded':    'sig_strikes_landed',
    'sigStrikesAttempted': 'sig_strikes_attempted',
    'takedownsLanded':     'takedowns_landed',
    'takedownsAttempted':  'takedowns_attempted',
}
NAME_CACHE: dict[str, str] = {}


def norm(n: str) -> str:
    n = unicodedata.normalize('NFKD', n or '')
    n = ''.join(c for c in n if not unicodedata.combining(c))
    n = re.sub(r'[^a-z ]', '', n.lower())
    return re.sub(r'\s+', ' ', n).strip()


def get(url: str):
    if not url:
        return None
    for attempt in range(3):
        try:
            r = SESS.get(url, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (404, 400):
                return None
        except Exception:
            pass
        time.sleep(0.4 * (attempt + 1))
    return None


def load_url_index() -> dict:
    """normalised name -> ufcstats fighter_url. Ambiguous names dropped."""
    by: dict[str, set] = {}
    for off in range(0, 8000, 1000):
        r = requests.get(f'{SB}/rest/v1/ufc_fighter_stats', headers=H_READ,
                         params={'select': 'fighter_name,fighter_url',
                                 'fighter_url': 'not.is.null',
                                 'limit': '1000', 'offset': str(off),
                                 'order': 'id.asc'},
                         timeout=60)
        if r.status_code not in (200, 206):
            break
        chunk = r.json()
        if not chunk:
            break
        for f in chunk:
            nm = norm(f.get('fighter_name') or '')
            if nm:
                by.setdefault(nm, set()).add(f['fighter_url'])
        if len(chunk) < 1000:
            break
    amb = sum(1 for v in by.values() if len(v) > 1)
    out = {k: next(iter(v)) for k, v in by.items() if len(v) == 1}
    print(f'  url index: {len(out)} unique names ({amb} ambiguous, refused)')
    return out


def load_existing() -> dict:
    """fighter_url -> list of (date, opponent_url, normalised opp name)."""
    by: dict[str, list] = {}
    for off in range(0, 40000, 1000):
        r = requests.get(f'{SB}/rest/v1/ufc_fighter_history', headers=H_READ,
                         params={'select': 'fighter_url,fight_date,'
                                           'opponent_url,opponent_name',
                                 'limit': '1000', 'offset': str(off),
                                 'order': 'id.asc'},
                         timeout=60)
        if r.status_code not in (200, 206):
            break
        chunk = r.json()
        if not chunk:
            break
        for x in chunk:
            u, d = x.get('fighter_url'), x.get('fight_date')
            if not (u and d):
                continue
            try:
                day = dt.date.fromisoformat(str(d)[:10])
            except ValueError:
                continue
            by.setdefault(u, []).append(
                (day, x.get('opponent_url'), norm(x.get('opponent_name') or '')))
        if len(chunk) < 1000:
            break
    print(f'  existing history: {sum(len(v) for v in by.values())} dated rows '
          f'over {len(by)} fighters')
    return by


def is_dup(seen: dict, url: str, d: dt.date,
           opp_url: str | None, opp_name: str) -> bool:
    """Same fighter, within a day, AND the same opponent.

    Opponent equality is what separates a duplicate from a legitimate
    second bout on a tournament night -- see the module note.
    """
    on = norm(opp_name or '')
    for e, e_opp_url, e_opp_name in seen.get(url, ()):
        if abs((e - d).days) > 1:
            continue
        if opp_url and e_opp_url:
            if opp_url == e_opp_url:
                return True
            continue
        if on and e_opp_name and on == e_opp_name:
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--years', default='1994-2026')
    ap.add_argument('--limit-events', type=int)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--fresh', action='store_true')
    a = ap.parse_args()
    if not (a.apply or a.dry_run):
        print('refusing: pass --dry-run or --apply')
        return 2
    y0, y1 = (int(x) for x in a.years.split('-'))

    print('loading indexes')
    url_of = load_url_index()
    seen = load_existing()

    done = set()
    if CKPT.exists() and not a.fresh:
        done = set(json.loads(CKPT.read_text(encoding='utf-8')).get('competitions', []))
        print(f'  checkpoint: {len(done)} competitions already done')

    ev_refs = []
    for y in range(y0, y1 + 1):
        d = get(f'{ESPN}/events?dates={y}&limit=200')
        items = (d or {}).get('items') or []
        ev_refs += [i['$ref'] for i in items if '$ref' in i]
        time.sleep(DELAY)
    if a.limit_events:
        ev_refs = ev_refs[:a.limit_events]
    print(f'events to walk: {len(ev_refs)}')

    st_ = dict(fights=0, unresolved=0, dup=0, new=0, nostats=0,
               inserted=0, no_opp=0, notfinal=0)
    unresolved_ex, pending = [], []

    def flush():
        if not pending:
            return
        if a.apply:
            r = SESS.post(f'{SB}/rest/v1/ufc_fighter_history',
                          headers=H_WRITE, json=pending, timeout=90)
            if r.status_code in (200, 201, 204):
                st_['inserted'] += len(pending)
            else:
                print(f'    !! insert failed {r.status_code}: {r.text[:200]}')
        else:
            st_['inserted'] += len(pending)
        pending.clear()

    for n, ref in enumerate(ev_refs, 1):
        ev = get(ref)
        time.sleep(DELAY)
        if not ev:
            continue
        ev_name = ev.get('name') or ''
        for comp in (ev.get('competitions') or []):
            cid = str(comp.get('id') or '')
            if not cid or cid in done:
                continue
            cdate_s = (comp.get('date') or ev.get('date') or '')[:10]
            try:
                cdate = dt.date.fromisoformat(cdate_s)
            except ValueError:
                continue
            crs = comp.get('competitors') or []
            if len(crs) != 2:
                done.add(cid)
                continue

            status = get((comp.get('status') or {}).get('$ref', ''))
            time.sleep(DELAY)
            stype = ((status or {}).get('type') or {})
            if not stype.get('completed'):
                st_['notfinal'] += 1
                done.add(cid)
                continue
            rnd = (status or {}).get('period')
            clock = (status or {}).get('displayClock')
            method = (((status or {}).get('result') or {}).get('displayName'))

            side = []
            for cr in crs:
                aid = str(cr.get('id') or '')
                if aid in NAME_CACHE:
                    nm = NAME_CACHE[aid]
                else:
                    ath = get((cr.get('athlete') or {}).get('$ref', ''))
                    time.sleep(DELAY)
                    nm = (ath or {}).get('displayName') or ''
                    NAME_CACHE[aid] = nm
                vals = {}
                stt = get(f'{ESPN}/events/{ev.get("id")}/competitions/{cid}'
                          f'/competitors/{aid}/statistics?lang=en&region=us')
                time.sleep(DELAY)
                for cat in ((stt or {}).get('splits', {}) or {}).get('categories', []) or []:
                    for s in cat.get('stats') or []:
                        if s.get('name') in STAT_MAP and s.get('value') is not None:
                            try:
                                vals[STAT_MAP[s['name']]] = int(float(s['value']))
                            except (TypeError, ValueError):
                                pass
                side.append({'name': nm, 'url': url_of.get(norm(nm)),
                             'winner': bool(cr.get('winner')), 'vals': vals})

            st_['fights'] += 1
            if not any(s['vals'] for s in side):
                st_['nostats'] += 1
            for i, s in enumerate(side):
                o = side[1 - i]
                if not s['url']:
                    st_['unresolved'] += 1
                    if len(unresolved_ex) < 12:
                        unresolved_ex.append(f"{s['name']} @ {cdate_s}")
                    continue
                if is_dup(seen, s['url'], cdate, o['url'], o['name']):
                    st_['dup'] += 1
                    continue
                if not o['url']:
                    st_['no_opp'] += 1
                result = ('win' if s['winner']
                          else 'loss' if o['winner'] else 'draw')
                row = {'fighter_url': s['url'], 'fighter_name': s['name'],
                       'opponent_url': o['url'], 'opponent_name': o['name'],
                       'fight_date': cdate_s, 'event_name': ev_name,
                       'result': result, 'method': method,
                       'round': rnd, 'time': clock,
                       'scraped_at': dt.datetime.now(dt.timezone.utc).isoformat()}
                row.update(s['vals'])
                pending.append(row)
                seen.setdefault(s['url'], []).append(
                    (cdate, o['url'], norm(o['name'])))
                st_['new'] += 1
            done.add(cid)
            if len(pending) >= 200:
                flush()
        if a.apply and n % 10 == 0:
            flush()
            CKPT.write_text(json.dumps({'competitions': sorted(done)}),
                            encoding='utf-8')
        if n % 25 == 0 or n == len(ev_refs):
            print(f'  [{n}/{len(ev_refs)}] fights={st_["fights"]} new={st_["new"]} '
                  f'dup={st_["dup"]} unresolved={st_["unresolved"]} '
                  f'nostats={st_["nostats"]} inserted={st_["inserted"]}')
    flush()
    if a.apply:
        CKPT.write_text(json.dumps({'competitions': sorted(done)}), encoding='utf-8')

    print()
    print('=== summary ===')
    for k, v in st_.items():
        print(f'  {k:12s} {v}')
    if unresolved_ex:
        print('  unresolved examples:', '; '.join(unresolved_ex))
    print('  mode:', 'APPLIED' if a.apply else 'DRY RUN (nothing written)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
