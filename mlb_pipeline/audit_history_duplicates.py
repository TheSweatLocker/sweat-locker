#!/usr/bin/env python3
"""Detector: no fighter may hold the SAME fight twice in ufc_fighter_history.

WHY THIS IS A DETECTOR AND NOT A ONE-OFF. ufc_asof_rates.rates_before SUMS
strikes, takedowns and minutes over a fighter's prior fights, so ONE
duplicated fight silently inflates every rate that fighter carries -- and
it inflates them most for the veterans whose rates matter most. Nothing
else in the pipeline would notice.

The window is +/-1 day, not an exact match, because ESPN stamps events in
UTC while the original ufcstats scrape used the local event date, so the
same fight can legitimately appear under two dates.

A DATE MATCH ALONE IS NOT A DUPLICATE, and the first version of this
detector got that wrong. "Nobody fights twice in two days" is false for
early MMA: UFC 1-23 were SINGLE-NIGHT TOURNAMENTS, so a fighter legitimately
holds two or three bouts on one date. The first run flagged Miesha Tate at
Strikeforce Challengers 10 (2010-08-13) -- two rows, same date, same event,
but opponents Hitomi Akano and Maiju Kujala and rounds 3 and 2. Two real
fights, not one fight twice.

So a duplicate requires the same fighter, within a day, AND the same
opponent -- compared on opponent_url where both rows have it, falling back
to a normalised opponent_name.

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


def main() -> int:
    rows = []
    for off in range(0, 80000, 1000):
        r = requests.get(f'{SB}/rest/v1/ufc_fighter_history', headers=H,
                         params={'select': 'id,fighter_url,fighter_name,'
                                           'fight_date,event_name,scraped_at,'
                                           'opponent_url,opponent_name',
                                 'limit': '1000', 'offset': str(off),
                                 # see the note below on why this matters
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

    by = collections.defaultdict(list)
    undated = 0
    for x in rows:
        u, d = x.get('fighter_url'), x.get('fight_date')
        if not u or not d:
            undated += 1
            continue
        try:
            by[u].append((dt.date.fromisoformat(str(d)[:10]), x))
        except ValueError:
            undated += 1

    print(f'rows {len(rows)}   fighters {len(by)}   undated/unkeyed {undated}')

    def opp_key(x):
        ou = x.get('opponent_url')
        if ou:
            return ('u', ou)
        nm = unicodedata.normalize('NFKD', x.get('opponent_name') or '')
        nm = ''.join(c for c in nm if not unicodedata.combining(c))
        nm = re.sub(r'[^a-z ]', '', nm.lower())
        return ('n', re.sub(r'\s+', ' ', nm).strip())

    findings = []
    same_night = 0
    for u, lst in by.items():
        lst.sort(key=lambda z: z[0])
        for i in range(1, len(lst)):
            if (lst[i][0] - lst[i - 1][0]).days > 1:
                continue
            a, b = lst[i - 1][1], lst[i][1]
            ka, kb = opp_key(a), opp_key(b)
            if ka[1] and ka == kb:
                findings.append((u, lst[i - 1], lst[i]))
            else:
                same_night += 1
    print(f'same-night/adjacent bouts vs DIFFERENT opponents (legitimate, '
          f'tournament format): {same_night}')

    if not findings:
        print('OK: no fighter holds the same fight twice')
        return 0

    print(f'FINDING: {len(findings)} duplicate pair(s)')
    for u, a, b in findings[:25]:
        print(f'  {a[1].get("fighter_name")}')
        print(f'     id={a[1]["id"]} {a[0]} {a[1].get("event_name")!r} '
              f'scraped={str(a[1].get("scraped_at"))[:10]}')
        print(f'     id={b[1]["id"]} {b[0]} {b[1].get("event_name")!r} '
              f'scraped={str(b[1].get("scraped_at"))[:10]}')
    return 1


if __name__ == '__main__':
    sys.exit(main())
