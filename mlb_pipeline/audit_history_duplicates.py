#!/usr/bin/env python3
"""Detector: no fighter may hold the SAME fight twice in ufc_fighter_history.

WHY THIS IS A DETECTOR AND NOT A ONE-OFF. ufc_asof_rates.rates_before SUMS
strikes, takedowns and minutes over a fighter's prior fights, so ONE
duplicated fight silently inflates every rate that fighter carries -- and
it inflates them most for the veterans whose rates matter most. Nothing
else in the pipeline would notice.

TWO PASSES, BECAUSE A DUPLICATE NEED NOT SHARE A fighter_url.

Pass 1 keys on fighter_url. Pass 2 keys on the normalised fighter_name,
and it exists because pass 1 alone reported "OK: no fighter holds the same
fight twice" while SIXTEEN duplicates sat in the table. 'Bruno Silva' is
two different fighters (flyweight 294aa73dbf37d281, middleweight
12ebd7d157e91701); ufc_fighter_stats carries only the middleweight, so the
builder's name->url index resolved every ESPN 'Bruno Silva' to him and
wrote 12 of the flyweight's bouts under the middleweight's url. Keyed on
url those rows are not duplicates of anything -- keyed on name they are.
Two fighters of the same name facing the same-named opponent inside the
window does not otherwise happen, so pass 2 costs nothing in false alarms.

THE WINDOW IS 2 DAYS, not 1. ESPN stamps events in UTC while the original
ufcstats scrape used the local event date, and the drift is not always
under a day: 'UFC Fight Night: Smith vs. Clark' is 2020-11-28 on ufcstats
and 2020-11-30 on ESPN, so a 1-day window let Sumudaerji/Malcolm Gordon
and Nate Maness/Luke Sanders in twice. Keep this equal to
ufc_build_history_espn.DUP_DAYS.

A DATE MATCH ALONE IS NOT A DUPLICATE, and the first version of this
detector got that wrong. "Nobody fights twice in two days" is false for
early MMA: UFC 1-23 were SINGLE-NIGHT TOURNAMENTS, so a fighter legitimately
holds two or three bouts on one date. The first run flagged Miesha Tate at
Strikeforce Challengers 10 (2010-08-13) -- two rows, same date, same event,
but opponents Hitomi Akano and Maiju Kujala and rounds 3 and 2. Two real
fights, not one fight twice.

So a duplicate requires the same fighter, within the window, AND the same
opponent -- compared on the opponent's ufcstats ID where both rows have a
url, falling back to a normalised opponent_name. The ID and not the url:
ufcstats serves the same fighter at www.ufcstats.com and at the bare host,
and comparing full urls reads those two spellings as two fighters.

Pairs are compared ALL-TO-ALL inside the window, not just consecutively.
With a tournament night putting three rows on one date, a duplicate can sit
two positions apart in the sorted list and an adjacent-only scan walks past
it.

DO NOT RUN THIS WHILE A WRITER IS RUNNING, and the order=id.asc below is
not cosmetic. offset paging over an unordered result is unstable as soon as
rows are being inserted: the first run of this detector overlapped
ufc_build_history_espn.py, the table moved 7,401 -> 7,585 rows mid-read,
and it reported id=2156 as its own duplicate. A finding whose two sides
share an id is this artifact, not a data defect.

Exit 1 on any finding.
"""
import datetime as dt, os, sys, collections, re, unicodedata
import requests

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

SB = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

WINDOW = 2          # == ufc_build_history_espn.DUP_DAYS; see module note


def norm(n: str) -> str:
    n = unicodedata.normalize('NFKD', n or '')
    n = ''.join(c for c in n if not unicodedata.combining(c))
    n = re.sub(r'[^a-z ]', '', n.lower())
    return re.sub(r'\s+', ' ', n).strip()


def fid(u: str) -> str:
    """The fighter id out of a ufcstats url -- see the module note on hosts."""
    return (u or '').rsplit('fighter-details/', 1)[-1].strip().lower()


def opp_key(x):
    ou = x.get('opponent_url')
    if ou:
        return ('u', fid(ou))
    return ('n', norm(x.get('opponent_name') or ''))


def scan(by, label):
    """All-to-all inside the window. Returns (findings, legit_same_night)."""
    findings, same_night = [], 0
    for key, lst in by.items():
        lst.sort(key=lambda z: z[0])
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                if (lst[j][0] - lst[i][0]).days > WINDOW:
                    break
                a, b = lst[i][1], lst[j][1]
                if a['id'] == b['id']:
                    continue
                ka, kb = opp_key(a), opp_key(b)
                if ka[1] and ka == kb:
                    findings.append((label, key, lst[i], lst[j]))
                else:
                    same_night += 1
    return findings, same_night


def main() -> int:
    rows = []
    for off in range(0, 80000, 1000):
        r = requests.get(f'{SB}/rest/v1/ufc_fighter_history', headers=H,
                         params={'select': 'id,fighter_url,fighter_name,'
                                           'fight_date,event_name,scraped_at,'
                                           'opponent_url,opponent_name',
                                 'limit': '1000', 'offset': str(off),
                                 # see the note above on why this matters
                                 'order': 'id.asc'},
                         timeout=90)
        if r.status_code not in (200, 206):
            print(f'read failed {r.status_code}')
            return 2
        chunk = r.json()
        if not chunk:
            break
        rows += chunk
        if len(chunk) < 1000:
            break

    by_url = collections.defaultdict(list)
    by_name = collections.defaultdict(list)
    undated = 0
    for x in rows:
        u, d = x.get('fighter_url'), x.get('fight_date')
        if not u or not d:
            undated += 1
            continue
        try:
            day = dt.date.fromisoformat(str(d)[:10])
        except ValueError:
            undated += 1
            continue
        by_url[fid(u)].append((day, x))
        nm = norm(x.get('fighter_name') or '')
        if nm:
            by_name[nm].append((day, x))

    print(f'rows {len(rows)}   fighters {len(by_url)}   '
          f'undated/unkeyed {undated}')

    # Informational: a name shared by two fighter ids is the CONDITION under
    # which the builder can mis-attribute. Not itself a defect -- two real
    # fighters can share a name -- but the builder must refuse the name, so
    # print it and check against what it refuses.
    shared = {nm: sorted({fid(x[1]['fighter_url']) for x in lst})
              for nm, lst in by_name.items()
              if len({fid(x[1]['fighter_url']) for x in lst}) > 1}
    if shared:
        print(f'names shared by 2+ fighter ids ({len(shared)}) -- '
              f'ufc_build_history_espn must REFUSE these:')
        for nm, ids in sorted(shared.items()):
            print(f'    {nm}: {", ".join(i[:12] for i in ids)}')

    f_url, sn_url = scan(by_url, 'url')
    f_name, sn_name = scan(by_name, 'name')
    seen, findings = set(), []
    for f in f_url + f_name:
        k = tuple(sorted((f[2][1]['id'], f[3][1]['id'])))
        if k not in seen:
            seen.add(k)
            findings.append(f)

    print(f'same-night/adjacent bouts vs DIFFERENT opponents (legitimate, '
          f'tournament format): {sn_url}')

    if not findings:
        print(f'OK: no fighter holds the same fight twice '
              f'(both passes, +/-{WINDOW}d)')
        return 0

    print(f'FINDING: {len(findings)} duplicate pair(s)')
    for label, key, a, b in findings[:25]:
        print(f'  [{label}] {a[1].get("fighter_name")} '
              f'vs {a[1].get("opponent_name")}')
        print(f'     id={a[1]["id"]} {a[0]} {a[1].get("event_name")!r} '
              f'url={fid(a[1].get("fighter_url"))[:12]} '
              f'scraped={str(a[1].get("scraped_at"))[:10]}')
        print(f'     id={b[1]["id"]} {b[0]} {b[1].get("event_name")!r} '
              f'url={fid(b[1].get("fighter_url"))[:12]} '
              f'scraped={str(b[1].get("scraped_at"))[:10]}')
    return 1


if __name__ == '__main__':
    sys.exit(main())
