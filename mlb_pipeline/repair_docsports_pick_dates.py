# -*- coding: utf-8 -*-
"""One-time repair: stamp docsports picks with the ARTICLE's date.

== WHY (2026-12-11) =================================================
`fetch_docsports_generic` passed the RUN date to `make_pick_fn`, not the
date of the article it had just parsed. The accepted window admits
tomorrow's article, so a pick for tomorrow's game was recorded as
today's. Measured by parsing the date back out of `source_url`:

    NBA     77 rows   31 MIS-DATED  40.3%
    NHL     94 rows   31 MIS-DATED  33.0%
    NCAAB   45 rows    0
    MLB    777 rows    0

NBA and NHL show it because `externals_pro_core` loads a multi-day
slate, so tomorrow's fixture resolves and then gets today's stamp.

The writer is fixed (the pick now takes `article_date(...)`). This
repairs the rows already stored.

== WHAT IT REFUSES TO DO ============================================
The corrected date comes from the article URL, never from a guess: a
row whose `source_url` carries no parseable M-D-YYYY is left alone and
counted.

`external_picks` is uniquely indexed on
(source, game_id, surface, game_date, pick_side) -- and `game_date` is
IN that key, so one pick stored under two dates never tripped the
guard. 39 of the mis-dated rows collide with a row that already holds
the correct date, and every one is an exact duplicate: same
`source_url`, same `pick_line`, same `result`. The next day's scrape
wrote the same article again, correctly dated, and the guard could not
see the pair ([[feedback_the_duplicate_guard_was_dead_on_the_rows]]).

So a collision is DELETED, not re-dated -- but only when the twin
carries the SAME `source_url`, proving it is the same article and not a
different pick that happens to share the key. A collision whose twin
differs is left alone and reported.

Every PATCH is sent with `Prefer: return=representation` and the
returned row is compared to what was asked for -- a 200 is not proof a
column moved ([[feedback_a_published_receipts_line_is_immutable]]).

Usage:
    python repair_docsports_pick_dates.py --dry-run
    python repair_docsports_pick_dates.py --apply
    python repair_docsports_pick_dates.py --self-test
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ.get('SUPABASE_URL')
KEY = os.environ.get('SUPABASE_KEY')
HDR = {'apikey': KEY, 'Authorization': f'Bearer {KEY}',
       'Content-Type': 'application/json'}

#: The same date shape externals_docsports._ART_RE captures.
_URL_DATE = re.compile(r'-(?:prediction|pick)-(\d{1,2})-(\d{1,2})-(\d{4})')


def article_date_from_url(url: str):
    """ISO date from a docsports article URL, or None.

    None for a URL with no date, so the caller can leave that row
    alone instead of inventing one.
    """
    m = _URL_DATE.search(url or '')
    if not m:
        return None
    mo, dy, yr = (int(x) for x in m.groups())
    if not (1 <= mo <= 12 and 1 <= dy <= 31):
        return None
    return '%04d-%02d-%02d' % (yr, mo, dy)


def _req(method, path, body=None, extra=None):
    url = f'{SB}/rest/v1/{urllib.parse.quote(path, safe="?&=,.:*()+/!~-")}'
    hdr = dict(HDR)
    if extra:
        hdr.update(extra)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=hdr, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')


def fetch_all():
    out, off = [], 0
    while True:
        st, d = _req('GET', 'external_picks?source=eq.docsports'
                            '&select=id,sport,game_id,surface,pick_side,'
                            'game_date,source_url'
                            f'&order=id.asc&limit=1000&offset={off}')
        if st != 200 or not isinstance(d, list):
            raise SystemExit(f'read failed: {st} {str(d)[:300]}')
        out.extend(d)
        if len(d) < 1000:
            return out
        off += 1000


def main(argv):
    if '--self-test' in argv:
        return _self_test()
    apply = '--apply' in argv
    if not apply and '--dry-run' not in argv:
        print(__doc__)
        return 2

    rows = fetch_all()
    # The uniqueness key, so a corrected date can be checked for a clash.
    key = lambda r, d: (r['source_url'] and r['game_id'], r['surface'],
                        r['pick_side'], d)
    existing = {(r['game_id'], r['surface'], r['pick_side'], r['game_date'])
                for r in rows}
    by_key = {}
    for r in rows:
        by_key.setdefault((r['game_id'], r['surface'], r['pick_side'],
                           r['game_date']), []).append(r)

    fix, nodate, clash, dupe = [], [], [], []
    for r in rows:
        want = article_date_from_url(r.get('source_url'))
        if want is None:
            nodate.append(r)
            continue
        if want == r['game_date']:
            continue
        k = (r['game_id'], r['surface'], r['pick_side'], want)
        if k not in existing:
            fix.append((r, want))
            continue
        twin = by_key.get(k, [])
        same = [t for t in twin
                if t['source_url'] == r['source_url'] and t['id'] != r['id']]
        if same:
            dupe.append((r, want, same[0]))
        else:
            clash.append((r, want))

    from collections import Counter
    print(f'docsports rows: {len(rows)}')
    print(f'  already correct: '
          f'{len(rows) - len(fix) - len(clash) - len(nodate)}')
    print(f'  NO parseable date in source_url (left alone): {len(nodate)}')
    print(f'  DUPLICATE of a correctly dated row (to DELETE): {len(dupe)}')
    print(f'  collides but twin differs (left alone): {len(clash)}')
    print(f'  to re-date: {len(fix)}')
    by = Counter(r['sport'] for r, _ in fix)
    for sp in sorted(by):
        print(f'    {sp:<6} {by[sp]}')
    for r, want in fix[:6]:
        print(f'      id={r["id"]} {r["sport"]:<6} '
              f'{r["game_date"]} -> {want}')
    if clash:
        for r, want in clash[:6]:
            print(f'      CLASH id={r["id"]} {r["sport"]} '
                  f'{r["game_date"]} -> {want}')
    dby = Counter(r['sport'] for r, _, _ in dupe)
    for sp in sorted(dby):
        print(f'    dupe {sp:<6} {dby[sp]}')
    if not fix and not dupe:
        print('nothing to repair')
        return 0
    if not apply:
        print('\nDRY RUN — nothing written. Re-run with --apply.')
        return 0

    # Delete the proven duplicates first, so a re-date cannot then
    # collide with one of them.
    killed = 0
    for r, want, twin in dupe:
        st, d = _req('DELETE', f'external_picks?id=eq.{r["id"]}',
                     extra={'Prefer': 'return=representation'})
        if st not in (200, 204):
            print(f'  ✗ delete id={r["id"]}: {st} {str(d)[:160]}')
            continue
        killed += 1
    print(f'deleted {killed} duplicate(s) of {len(dupe)}')

    done = 0
    for r, want in fix:
        st, d = _req('PATCH', f'external_picks?id=eq.{r["id"]}',
                     {'game_date': want},
                     extra={'Prefer': 'return=representation'})
        if st not in (200, 204):
            print(f'  ✗ id={r["id"]}: {st} {str(d)[:160]}')
            continue
        # READ-BACK from the representation: a 200 is not proof.
        if isinstance(d, list) and d and d[0].get('game_date') != want:
            print(f'  ✗ id={r["id"]}: PATCH returned 200 but game_date is '
                  f'{d[0].get("game_date")}, asked for {want}')
            continue
        done += 1
    print(f'repaired {done} of {len(fix)}')

    left = [r for r in fetch_all()
            if article_date_from_url(r.get('source_url'))
            not in (None, r['game_date'])]
    print(f'read-back: {len(left)} row(s) still mis-dated '
          f'(expected {len(clash)} collision(s))')
    return 0


def _self_test():
    fails = []

    def ck(name, got, want):
        if got != want:
            fails.append(f'{name}: got {got!r} want {want!r}')

    ck('nfl url', article_date_from_url(
        'https://www.docsports.com/free-picks/nfl/2026/minnesota-vikings-'
        'vs-new-england-patriots-prediction-12-10-2026-nfl-picks.html'),
       '2026-12-10')
    ck('no zero padding', article_date_from_url(
        '/free-picks/football/2026/a-vs-b-prediction-12-5-2026-x.html'),
       '2026-12-05')
    ck('ufc uses -pick-', article_date_from_url(
        '/free-picks/ufc/2026/a-vs-b-pick-11-21-2026-x.html'),
       '2026-11-21')
    # No date, nonsense date, empty, None -> None, never a guess.
    ck('no date', article_date_from_url('/free-picks/nba/2026/a-vs-b.html'),
       None)
    ck('month 13', article_date_from_url(
        '/x-prediction-13-5-2026-y.html'), None)
    ck('day 32', article_date_from_url(
        '/x-prediction-12-32-2026-y.html'), None)
    ck('empty', article_date_from_url(''), None)
    ck('none', article_date_from_url(None), None)
    for f in fails:
        print('FAIL', f)
    print(f"date-repair self-test: {'PASS' if not fails else 'FAIL'} "
          f"({len(fails)} failure(s))")
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
