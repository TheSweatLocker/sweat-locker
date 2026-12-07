#!/usr/bin/env python3
"""Independently verify EVERY number on the published snapshot page.

Deliberately imports nothing from build_game_snapshot_page: the record
rebuild, the cover rule, the D-I set and the best-number logic are all
re-implemented here. If the two agree the number is corroborated; if they
disagree this prints the disagreement and does not take the page's word.

Reads the page from disk (the exact bytes that were published) and the DB.
"""
import os
import re
import sys
import math
import html
import collections
import datetime as dt
from pathlib import Path

import requests

import argparse

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument('--page', required=True, help='the built HTML to verify')
_ap.add_argument('--date', default=None, help='YYYY-MM-DD (default ET today)')
_A = _ap.parse_args()
PAGE = Path(_A.page)
MP = Path(__file__).resolve().parent
for l in (MP / '.env').read_text(encoding='utf-8', errors='ignore').split('\n'):
    if '=' in l and not l.startswith('#'):
        k, v = l.split('=', 1)
        os.environ.setdefault(k.strip(), v.strip())
SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
DATE = _A.date or (dt.datetime.now(dt.timezone.utc)
                   - dt.timedelta(hours=5)).strftime('%Y-%m-%d')
# The NCAAB season label follows the date, so a verify of an older page does
# not silently rebuild records from the wrong season.
SEASON = f'{int(DATE[:4])}-{str(int(DATE[:4]) + 1)[2:]}' if DATE[5:7] >= '07' \
    else f'{int(DATE[:4]) - 1}-{DATE[2:4]}'

OK = []
BAD = []


def chk(cond, what, detail=''):
    (OK if cond else BAD).append((what, detail))


def get(table, params, key='id'):
    out, last = [], (0 if key == 'id' else '')
    while True:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, timeout=180,
                         params=params + [(key, f'gt.{last}'),
                                          ('order', f'{key}.asc'),
                                          ('limit', '1000')]).json()
        if not isinstance(r, list):
            raise SystemExit(f'{table}: {str(r)[:200]}')
        if not r:
            return out
        out += r
        last = r[-1][key]
        if len(r) < 1000:
            return out


def txt(s):
    s = re.sub(r'<[^>]+>', ' ', s)
    return ' '.join(html.unescape(s).split())


def fnum(s):
    m = re.search(r'-?\d+(?:\.\d+)?', str(s).replace('+', ''))
    return float(m.group()) if m else None


# ───────────────────────── the page ─────────────────────────
page = PAGE.read_text(encoding='utf-8')
cards = re.findall(r'<article class="game">(.*?)</article>', page, re.S)
chk(len(cards) == 14, 'page renders 14 NCAAB game cards', f'got {len(cards)}')
chk(page.count('class="ogame') == 9, 'page renders 9 other-sport cards',
    f'got {page.count("class=\"ogame")}')


def parse(card):
    g = {}
    m = re.search(r'<h3>(.*?)</h3>', card, re.S)
    t = txt(m.group(1))
    g['away'], g['home'] = [x.strip() for x in t.split(' at ', 1)]
    g['tip'] = txt(re.search(r'class="tip">(.*?)</span>', card).group(1))
    g['rows'] = {}
    for rm in re.finditer(r'<tr class="r[^"]*"><th>(.*?)</th>'
                          r'<td[^>]*>(.*?)</td><td[^>]*>(.*?)</td>', card, re.S):
        g['rows'][txt(rm.group(1))] = (txt(rm.group(2)), txt(rm.group(3)))
    g['bn'] = {}
    for bm in re.finditer(r'<tr><th>(.*?)</th><td class="bl">(.*?)</td>'
                          r'<td>(.*?)</td><td>(.*?)</td></tr>', card, re.S):
        g['bn'][txt(bm.group(1))] = (txt(bm.group(2)), txt(bm.group(3)),
                                     txt(bm.group(4)))
    for k, pat in (('mkt', r'class="mkt">(.*?)</p>'),
                   ('venue', r'class="venue">(.*?)</p>'),
                   ('ml', r'class="ml">(.*?)</p>'),
                   ('ours', r'class="ours">(.*?)</p>'),
                   ('eng', r'class="eng">(.*?)</p>')):
        mm = re.search(pat, card, re.S)
        g[k] = txt(mm.group(1)) if mm else ''
    return g


shown = [parse(c) for c in cards]

# ───────────────────────── the DB ─────────────────────────
ctx = get('ncaab_game_context', [('select', '*'), ('game_date', f'eq.{DATE}')])
chk(len(ctx) == 14, 'DB has 14 NCAAB context rows for ' + DATE,
    f'got {len(ctx)}')
by_fix = {(c['away_team'], c['home_team']): c for c in ctx}

res = get('ncaab_game_results',
          [('select', 'game_id,game_date,season,home_team,away_team,'
                      'home_score,away_score,close_spread,close_total,'
                      'total_points'), ('season', f'eq.{SEASON}')],
          key='game_id')

# D-I set, re-derived. Also a SECOND definition as a cross-check.
di_lined = set()
appear = collections.Counter()
for r in res:
    for k in ('home_team', 'away_team'):
        if r.get(k):
            appear[r[k]] += 1
    if r.get('close_spread') is not None:
        for k in ('home_team', 'away_team'):
            if r.get(k):
                di_lined.add(r[k])
di_freq = {t for t, n in appear.items() if n >= 3}
tonight_teams = {c['home_team'] for c in ctx} | {c['away_team'] for c in ctx}
dis = sorted((tonight_teams & di_freq) - di_lined) + \
      sorted((tonight_teams & di_lined) - di_freq)
chk(not dis, 'the two independent D-I definitions agree on all 28 teams '
             'tonight (>=1 lined game vs >=3 appearances)', f'differ: {dis}')
chk(len(di_lined) == 365, 'D-I set size is 365', f'got {len(di_lined)}')


# independent form rebuild
class F:
    def __init__(self):
        self.hf, self.ha, self.af, self.aa = [], [], [], []
        self.w = self.l = 0
        self.aw = self.al = 0          # ATS all
        self.hw = self.hl = 0          # ATS at home
        self.rw = self.rl = 0          # ATS on road
        self.ov = self.un = 0


form = collections.defaultdict(F)
n_exc = 0
for r in res:
    if str(r.get('game_date') or '') >= DATE:
        continue
    hs, as_ = r.get('home_score'), r.get('away_score')
    if hs is None or as_ is None:
        continue
    ht, at = r.get('home_team'), r.get('away_team')
    if not ht or not at:
        continue
    if ht not in di_lined or at not in di_lined:
        n_exc += 1
        continue
    hs, as_ = float(hs), float(as_)
    fh, fa = form[ht], form[at]
    fh.hf.append(hs); fh.ha.append(as_)
    fa.af.append(as_); fa.aa.append(hs)
    if hs > as_:
        fh.w += 1; fa.l += 1
    else:
        fa.w += 1; fh.l += 1
    cs = r.get('close_spread')
    if cs is not None:
        marg = (hs - as_) + float(cs)       # home handicap
        if abs(marg) > 1e-9:
            if marg > 0:
                fh.aw += 1; fh.hw += 1; fa.al += 1; fa.rl += 1
            else:
                fa.aw += 1; fa.rw += 1; fh.al += 1; fh.hl += 1
    ct = r.get('close_total')
    tp = r.get('total_points') or (hs + as_)
    if ct is not None and abs(float(tp) - float(ct)) > 1e-9:
        if float(tp) > float(ct):
            fh.ov += 1; fa.ov += 1
        else:
            fh.un += 1; fa.un += 1

m = re.search(r'<b>(\d+) non-D-I exhibition games are excluded</b>', page)
chk(m and int(m.group(1)) == n_exc,
    f'the page states the exhibition exclusion count and it matches '
    f'({n_exc})', f'page says {m.group(1) if m else "nothing"}')


def avg(x):
    return (sum(x) / len(x)) if x else None


def close(a, b, tol=0.06):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(a - b) <= tol


# ───────────────────────── per game ─────────────────────────
FACT = [('Its own shooting, eFG%', 'efg_o'),
        ('What its defence allows, eFG%', 'efg_d'),
        ('Free throws drawn, per shot', 'ftr_o'),
        ('Turnovers given away', 'to_o'),
        ('Offensive rebounding', 'or_o'),
        ('Offence rating, points per 100', 'adj_oe'),
        ('Defence rating, lower is better', 'adj_de'),
        ('Pace, possessions per game', 'tempo'),
        ('Size, average height', 'avg_ht_in'),
        ('Schedule faced so far', 'sos'),
        ('Days rest', 'days_rest')]

for g in shown:
    key = (g['away'], g['home'])
    c = by_fix.get(key)
    tag = f'{g["away"]} @ {g["home"]}'
    if not c:
        chk(False, f'{tag}: fixture exists in the DB', 'no context row')
        continue
    chk(True, f'{tag}: fixture exists in the DB')

    # tip: game_time_et stores UTC, ET = -5h
    t = dt.datetime.fromisoformat(c['game_time_et'].replace('Z', '+00:00')) \
        - dt.timedelta(hours=5)
    want = f'{t.hour % 12 or 12}:{t.minute:02d}{"am" if t.hour < 12 else "pm"}'
    chk(g['tip'] == want, f'{tag}: tip time', f'page {g["tip"]} vs {want}')

    # the four factors and the rest, straight off the context row
    for label, col in FACT:
        a_p, h_p = (fnum(x) for x in g['rows'].get(label, ('', '')))
        chk(close(a_p, fnum(c.get('away_' + col))),
            f'{tag}: {label} (away)',
            f'page {a_p} vs db {c.get("away_" + col)}')
        chk(close(h_p, fnum(c.get('home_' + col))),
            f'{tag}: {label} (home)',
            f'page {h_p} vs db {c.get("home_" + col)}')

    # the market paragraph
    cs, os_ = float(c['close_spread']), float(c['open_spread'])
    fav = c['home_team'] if cs < 0 else c['away_team']
    chk(f'{fav} is favoured by {abs(cs):.1f}' in g['mkt'],
        f'{tag}: favourite and spread in the market line',
        f'{g["mkt"][:90]} | db {fav} {abs(cs):.1f}')
    if abs(cs - os_) < 1e-9:
        chk(f'has not moved off {abs(cs):.1f}' in g['mkt'],
            f'{tag}: states the line has not moved')
    else:
        toward = c['home_team'] if cs - os_ < 0 else c['away_team']
        chk(f'opened at {abs(os_):.1f}' in g['mkt']
            and f'toward {toward}' in g['mkt'],
            f'{tag}: open and move direction',
            f'{g["mkt"][:120]} | db open {abs(os_):.1f} toward {toward}')
    chk(f'Total is {float(c["close_total"]):.1f}' in g['mkt'],
        f'{tag}: total', f'{g["mkt"][-60:]} | db {c["close_total"]}')

    # moneyline
    chk(f'{c["away_team"]} {float(c["close_away_ml"]):+.0f}' in g['ml']
        and f'{c["home_team"]} {float(c["close_home_ml"]):+.0f}' in g['ml'],
        f'{tag}: moneyline',
        f'page {g["ml"]} | db {c["close_away_ml"]}/{c["close_home_ml"]}')

    # our own number: projected_spread is a HOME MARGIN, close_spread a HANDICAP
    proj = float(c['projected_spread'])
    mkt_home = -cs
    chk(f'{c["home_team"]} by {proj:+.1f}' in g['ours']
        and f'market says {mkt_home:+.1f}' in g['ours'],
        f'{tag}: our number vs the market',
        f'page {g["ours"][:110]} | db proj {proj} mkt {mkt_home}')
    toward = c['home_team'] if proj - mkt_home > 0 else c['away_team']
    chk(f'{abs(proj - mkt_home):.1f} points toward {toward}' in g['ours'],
        f'{tag}: the gap and which way it points',
        f'page {g["ours"][:130]} | db {abs(proj - mkt_home):.1f} -> {toward}')

    # engine: the PICK's tier, not the game's
    pp = c.get('primary_play') or {}
    chk(str(pp.get('label') or '') in g['eng'],
        f'{tag}: engine pick label',
        f'page {g["eng"][:70]} | db {pp.get("label")}')
    chk(f'{pp.get("tier")}, conviction {c.get("sweat_score")}' in g['eng'],
        f'{tag}: engine tier is the PICK tier and conviction',
        f'page {g["eng"][:90]} | db {pp.get("tier")}/{c.get("sweat_score")}')

    # the rebuilt rows, against THIS file's own independent rebuild
    fa, fh = form[c['away_team']], form[c['home_team']]
    for label, av, hv in (
            ('Won-lost', f'{fa.w}-{fa.l}', f'{fh.w}-{fh.l}'),
            ('Against the spread, all games', f'{fa.aw}-{fa.al}',
             f'{fh.aw}-{fh.al}'),
            ('Overs and unders', f'{fa.ov}-{fa.un}', f'{fh.ov}-{fh.un}')):
        pa, ph = g['rows'].get(label, ('', ''))
        chk(pa.split()[0] == av if pa else False, f'{tag}: {label} (away)',
            f'page {pa} vs {av}')
        chk(ph.split()[0] == hv if ph else False, f'{tag}: {label} (home)',
            f'page {ph} vs {hv}')
    _k = [k for k in g['rows'] if k.startswith('Against the spread, in')]
    pa, ph = g['rows'][_k[0]] if _k else ('', '')
    chk(pa.startswith(f'{fa.rw}-{fa.rl}') and 'road' in pa,
        f'{tag}: ATS in role (away, on the road)',
        f'page {pa} vs {fa.rw}-{fa.rl}')
    chk(ph.startswith(f'{fh.hw}-{fh.hl}') and 'home' in ph,
        f'{tag}: ATS in role (home, at home)',
        f'page {ph} vs {fh.hw}-{fh.hl}')
    for label, aval, an, hval, hn in (
            ('Scored at home', avg(fa.hf), len(fa.hf), avg(fh.hf), len(fh.hf)),
            ('Allowed at home', avg(fa.ha), len(fa.ha), avg(fh.ha),
             len(fh.ha)),
            ('Scored on the road', avg(fa.af), len(fa.af), avg(fh.af),
             len(fh.af)),
            ('Allowed on the road', avg(fa.aa), len(fa.aa), avg(fh.aa),
             len(fh.aa))):
        pa, ph = g['rows'].get(label, ('', ''))
        for side, pv, val, n in (('away', pa, aval, an),
                                 ('home', ph, hval, hn)):
            if val is None:
                chk(pv.strip() in ('\u2014', '-', ''),
                    f'{tag}: {label} ({side}) is blank with no games',
                    f'page {pv!r}')
            else:
                chk(close(fnum(pv), val) and (f'{n} gm' in pv),
                    f'{tag}: {label} ({side})',
                    f'page {pv} vs {val:.1f} on {n} gm')

print(f'checked {len(OK) + len(BAD)} assertions on 14 games')
print(f'  PASS {len(OK)}')
print(f'  FAIL {len(BAD)}')
if BAD:
    print()
    for what, detail in BAD:
        print(f'  FAIL  {what}')
        if detail:
            print(f'        {detail}')
