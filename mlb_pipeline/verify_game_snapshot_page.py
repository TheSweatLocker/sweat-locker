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


#: Checks the DB cannot answer tonight. A check whose INPUT is absent is not a
#: pass -- counting it as one is how a verifier reports 678/678 on a page it
#: never actually checked. 2026-12-08: close_away_ml is NULL on part of a
#: 43-game NCAAB slate (books post the ML later than the spread on small
#: conferences), and the unguarded float() crashed the whole run.
SKIP = []


def skip(what, why):
    SKIP.append((what, why))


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
# Both of these were pinned literals (14 and 9) from the 12-07 slate.
# The card count is cross-checked against the DB further down
# ('one card per context row'); here we only assert the page is not empty.
chk(len(cards) > 0, f'page renders NCAAB game cards ({len(cards)})',
    f'got {len(cards)}')
_oth = page.count('class="ogame')
chk(_oth > 0, f'page renders other-sport cards ({_oth})', f'got {_oth}')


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
# 2026-12-08: this was `len(ctx) == 14`, pinned to the 12-07 slate. On a
# 43-game night it fails for the one reason that is NOT a defect. The real
# invariant is that the page renders exactly one card per context row.
chk(len(ctx) > 0, f'DB has NCAAB context rows for {DATE}', f'got {len(ctx)}')
chk(len(shown) == len(ctx),
    f'the page renders one card per context row ({len(ctx)})',
    f'page {len(shown)} cards vs db {len(ctx)} rows')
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
chk(not dis, f'the two independent D-I definitions agree on all '
             f'{len(tonight_teams)} teams tonight '
             f'(>=1 lined game vs >=3 appearances)', f'differ: {dis}')
# A pinned 365 breaks every time a new team gets its first lined game. The
# invariant that matters is that the set is a plausible D-I population AND
# covers everyone playing tonight; the size is reported, not asserted.
chk(300 <= len(di_lined) <= 420,
    f'D-I set size is a plausible D-I population ({len(di_lined)})',
    f'got {len(di_lined)}')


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

    # moneyline -- only when BOTH prices are stored. See SKIP.
    if c.get('close_away_ml') is None or c.get('close_home_ml') is None:
        skip(f'{tag}: moneyline',
             f'close_away_ml={c.get("close_away_ml")} '
             f'close_home_ml={c.get("close_home_ml")}')
    else:
        _ok = (f'{c["away_team"]} {float(c["close_away_ml"]):+.0f}' in g['ml']
               and f'{c["home_team"]} '
                   f'{float(c["close_home_ml"]):+.0f}' in g['ml'])
        if _ok:
            chk(True, f'{tag}: moneyline')
        else:
            # ══ 2026-12-08 · A MOVING MARKET IS NOT A WRONG PAGE ══════
            # The page reads the slate over ~2 minutes; the odds poller
            # writes every 30 min. Verifying a page built minutes ago
            # against the CURRENT table reported 12 FAILs that were all
            # real line movement (ETSU -260 -> -265, Belmont +260 -> +250).
            # A verifier that cries wolf on a live market is one everybody
            # learns to ignore, which costs more than the check is worth
            # ([[feedback_measure_a_detectors_tests_before_trusting_severity]]).
            #
            # So the price is re-read. If the DB disagrees with ITSELF
            # between two reads seconds apart, the market is moving and
            # that is reported as MOVED. If it is stable and still differs
            # from the page, the page really is wrong and it FAILs.
            _now = requests.get(
                f'{SB}/rest/v1/ncaab_game_context', headers=H, timeout=60,
                params={'select': 'close_away_ml,close_home_ml',
                        'game_id': f'eq.{c["game_id"]}',
                        'limit': '1'}).json()
            _n = _now[0] if isinstance(_now, list) and _now else {}
            if (_n.get('close_away_ml') != c.get('close_away_ml')
                    or _n.get('close_home_ml') != c.get('close_home_ml')):
                skip(f'{tag}: moneyline (MOVED mid-verify)',
                     f'page {g["ml"]} | db at read '
                     f'{c["close_away_ml"]}/{c["close_home_ml"]} | db now '
                     f'{_n.get("close_away_ml")}/{_n.get("close_home_ml")}')
            else:
                chk(False, f'{tag}: moneyline',
                    f'page {g["ml"]} | db stable at '
                    f'{c["close_away_ml"]}/{c["close_home_ml"]}')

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

    # engine: the PICK's tier, not the game's.
    # 2026-12-08: primary_play is NULL on some games that carry a full market
    # (Green Bay @ Bradley: spread -1.5, total 133.5, both MLs stored, no
    # play). A blank engine line is then CORRECT, so there is nothing to
    # verify -- but it is not a pass either, so it is recorded as a skip and
    # the absence is reported rather than absorbed.
    pp = c.get('primary_play')
    if not pp:
        skip(f'{tag}: engine pick (primary_play is NULL)',
             'game has a stored market but no engine play')
        chk(not (g['eng'] or '').strip(),
            f'{tag}: engine line is blank when there is no play',
            f'page {g["eng"][:70]!r}')
    else:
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

# 2026-12-08: this said "on 14 games" as a LITERAL, carried over from the
# 14-game slate it was written against. A verifier that misreports its own
# denominator is the exact class of defect it exists to catch.
print(f'checked {len(OK) + len(BAD)} assertions on {len(ctx)} games')
print(f'  PASS {len(OK)}')
print(f'  FAIL {len(BAD)}')
print(f'  SKIP {len(SKIP)}  (input absent in the DB -- NOT counted as a pass)')
if BAD:
    print()
    for what, detail in BAD:
        print(f'  FAIL  {what}')
        if detail:
            print(f'        {detail}')
if SKIP:
    print()
    from collections import Counter as _C
    _byk = _C(w.split(': ', 1)[-1] for w, _ in SKIP)
    for _k, _n in _byk.most_common():
        print(f'  SKIP  {_k} x{_n}')
