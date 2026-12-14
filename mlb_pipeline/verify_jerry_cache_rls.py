"""Run AFTER applying 20261214c. Anon key only -- service_role bypasses RLS."""
import os, json, base64, requests
from dotenv import load_dotenv
load_dotenv()
U = os.environ['SUPABASE_URL'].rstrip('/')
A = os.environ['SUPABASE_ANON_KEY']; S = os.environ['SUPABASE_KEY']

def role(t):
    p = t.split('.')[1]; p += '=' * (-len(p) % 4)
    return json.loads(base64.urlsafe_b64decode(p)).get('role')
assert role(A) == 'anon', f'anon key role is {role(A)!r} -- would be a false pass'
HA = {'apikey': A, 'Authorization': f'Bearer {A}'}
HS = {'apikey': S, 'Authorization': f'Bearer {S}'}

def n(h, key):
    q = requests.get(f'{U}/rest/v1/jerry_cache', headers=h,
                     params={'select': 'cache_key', 'cache_key': f'eq.{key}'}, timeout=60)
    return len(q.json()) if q.status_code == 200 else f'HTTP {q.status_code}'

import datetime as dt
today = dt.date.today().isoformat()
cases = [(f'sharp_card_{today}',  0, 'today, draft -> HELD'),
         ('sharp_card_2999-01-01', 0, 'probe draft -> HELD'),
         ('sharp_card_2999-01-02', 1, 'probe live  -> RELEASED (open path)'),
         ('sharp_card_2026-12-10', 1, 'before the 12-11 boundary -> readable'),
         (f'sweat_card_{today}',   1, 'other key, gated in its RPC not here')]

def tot(h, prm):
    q = requests.get(f'{U}/rest/v1/jerry_cache', headers={**h, 'Prefer': 'count=exact'},
                     params={**prm, 'select': 'cache_key', 'limit': '1'}, timeout=60)
    return int(q.headers.get('content-range', '?/0').split('/')[-1])

bad = 0
for key, want, why in cases:
    # The 2999 probe rows are deleted once they have served their purpose.
    # An absent row must SKIP, not report a false FAIL on a missing fixture.
    if '2999' in key and n(HS, key) == 0:
        print(f'  SKIP  anon {key:24s} -- probe row deleted; re-create it to '
              f'retest the open path')
        continue
    got = n(HA, key)
    ok = got == want
    bad += not ok
    print(f'  {"PASS" if ok else "FAIL"}  anon {key:24s} = {got} (want {want})  {why}')
print()
for lbl, prm, want in [('all rows (NULL-safe: 1 held only)', {}, tot(HS, {}) - 1),
                       ('cache_key IS NULL (must not be hidden)', {'cache_key': 'is.null'},
                        tot(HS, {'cache_key': 'is.null'})),
                       ('sharp_card_% (exactly 1 held)', {'cache_key': 'like.sharp_card_*'},
                        tot(HS, {'cache_key': 'like.sharp_card_*'}) - 1)]:
    got = tot(HA, prm)
    ok = got == want
    bad += not ok
    print(f'  {"PASS" if ok else "FAIL"}  anon {lbl:38s} = {got} (want {want})')
print(f'\n  service_role still sees today: {n(HS, f"sharp_card_{today}")} (must be 1)')
print('ALL PASS' if not bad else f'{bad} FAILED')
raise SystemExit(1 if bad else 0)
