#!/usr/bin/env python3
"""Grade the factors the FACTOR DOCS render against actual results, all sports.

The question this answers: of the things a factor doc puts in front of Andy,
which ones actually forecast anything, and does the answer agree across
sports?  It grades the factor surfaces the doc builders really read --
enumerated from `build_game_snapshot_page.py` (NCAAB) and
`build_{nba,nhl,nfl,ncaaf}_snapshot_page.py` -- not every column in context.

Factor families graded (same recipe in every sport, so the numbers are
comparable):

  money      money-flow side per market, from `oddscrowd_snapshot`
             (the doc's flow lines + its FADE PUBLIC chips)
  move       open -> close line movement (the doc's "open/close" pair)
  proj       the model's own projection against the close
             (`projected_spread`/`projected_total`, `model_pred_*`,
              `projected_*_goals`)

Traps this file is built around -- all of them measured, none hypothetical:

* **Two key spaces.** `ncaab_game_context.game_id` is the ODDS API event id
  (32 hex chars -- it looks like an md5 and is not one: `ncaab_odds_pull.py`
  takes `event.get('id')` and patches context on it, 55 of 55 priced on
  2026-12-29) while `ncaab_game_results.game_id` is composed
  (`ncaab_YYYYMMDD_Away_Home`), so a game_id join returns ZERO -- not "no
  settled games". `line_history` uses the composed form too, giving NCAAB
  three id spaces in total; measured overlap between the context ids and the
  line_history ids for one slate is 0 of 55.  NFL and NCAAF
  carry a `results_game_id` bridge; NBA and NHL share the key directly.
  Every join asserts a non-zero match count, because an empty join beside a
  zero finding reads exactly like a real null result.
* **Start times are UTC under five different names**: `game_time_et` (NCAAB
  -- it stores UTC), `commence_time_utc` (NBA), `commence_time` (NHL),
  `kickoff_utc` (NFL, NCAAF).  Compared RAW; converting to ET first moves a
  pre-tip cutoff five hours late.
* **The spread sign flips in exactly one sport.** Agreement between the sign
  of `close_spread` and the moneyline favourite, measured 2026-12-28:
  NFL 0.6% (n=311) -- positive means home favoured; NCAAF 99.5% (n=926),
  NCAAB 99.2% (n=1949), NBA 99.4% (n=480), NHL 98.1% (n=619) -- negative
  means home favoured.  NCAAF names every column the NFL way and signs them
  the NCAAB way.
* **A flow capture is often POST-tip** (51.8% of NCAAB spread captures), and
  a factor read after the game started is not a factor.  `--pretip-only`
  (default) drops them.
* **Every rate is de-meaned** against that sport+market's own base rate, so
  "follow the money" cannot score just by riding a home or over bias.

Usage:
    python -B audit_factor_doc_vs_results.py                  # all sports
    python -B audit_factor_doc_vs_results.py --sport NCAAB
    python -B audit_factor_doc_vs_results.py --min-n 50 --json out.json
    python -B audit_factor_doc_vs_results.py --self-test
"""
import os, sys, json, argparse, urllib.request, urllib.parse, datetime
from collections import defaultdict

BREAK_EVEN = 52.38          # -110 both sides
MIN_N = 30                  # CLAUDE.md: gate every reported rate at n>=30

# ---------------------------------------------------------------- per sport
# `spread_sign`: 'home_handicap' -> home covers iff margin + close_spread > 0
#                'fav_positive'  -> home covers iff margin - close_spread > 0
SPORTS = {
    'NCAAB': dict(ctx='ncaab_game_context', res='ncaab_game_results',
                  bridge=None, start='game_time_et',
                  spread_sign='home_handicap', season_open='2026-11-03'),
    'NBA':   dict(ctx='nba_game_context', res='nba_game_results',
                  bridge='game_id', start='commence_time_utc',
                  spread_sign='home_handicap', season_open='2026-10-20'),
    'NHL':   dict(ctx='nhl_game_context', res='nhl_game_results',
                  bridge='game_id', start='commence_time',
                  spread_sign='home_handicap', season_open='2026-10-07'),
    'NFL':   dict(ctx='nfl_game_context', res='nfl_game_results',
                  bridge='results_game_id', start='kickoff_utc',
                  spread_sign='fav_positive', season_open='2026-09-04'),
    'NCAAF': dict(ctx='ncaaf_game_context', res='ncaaf_game_results',
                  bridge='results_game_id', start='kickoff_utc',
                  spread_sign='home_handicap', season_open='2026-08-23'),
}

# Columns the docs render.  Probed against the live table, never assumed --
# `home_ml_close` exists only in NBA/NHL/NCAAB and `close_home_ml` only in
# NCAAF/NFL/NHL/NCAAB, and asking for an absent one 400s the WHOLE select.
WANT_CTX = [
    'game_id', 'game_date', 'home_team', 'away_team',
    'open_spread', 'close_spread', 'open_total', 'close_total',
    'projected_spread', 'projected_total',
    'projected_home_goals', 'projected_away_goals',
    'model_pred_home_points', 'model_pred_away_points',
    'oddscrowd_snapshot', 'home_ml_close', 'away_ml_close',
    'close_home_ml', 'close_away_ml', 'primary_play', 'sweat_tier',
]


def _env():
    from dotenv import load_dotenv
    load_dotenv('.env')
    url = os.environ['SUPABASE_URL']
    key = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
    return url, key


def _req(url, key, path):
    r = urllib.request.Request(
        url + '/rest/v1/' + path,
        headers={'apikey': key, 'Authorization': 'Bearer ' + key})
    with urllib.request.urlopen(r) as f:
        return json.loads(f.read().decode())


def _page(url, key, tbl, sel, flt):
    """PostgREST clamps every request to 1000 rows -- page or lose the tail."""
    out, off = [], 0
    while True:
        p = (f'{tbl}?select={sel}&{flt}'
             f'&order=game_date.asc,game_id.asc&limit=1000&offset={off}')
        b = _req(url, key, p)
        out += b
        if len(b) < 1000:
            return out
        off += 1000


# ------------------------------------------------------------------ helpers
def f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def as_utc(v):
    """Parse a stamp to an aware UTC datetime, or None."""
    if not v:
        return None
    s = str(v).replace('Z', '+00:00')
    try:
        d = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.astimezone(datetime.timezone.utc)


def home_covers(margin, close_spread, sign):
    """True/False/None(push).  `sign` picks the sport's convention."""
    cs = f(close_spread)
    if cs is None or margin is None:
        return None
    adj = margin + cs if sign == 'home_handicap' else margin - cs
    if abs(adj) < 1e-9:
        return None
    return adj > 0


def went_over(total_points, close_total):
    ct = f(close_total)
    if ct is None or total_points is None:
        return None
    if abs(total_points - ct) < 1e-9:
        return None
    return total_points > ct


class Tally:
    """One graded signal.

    De-meaning is the subtle part.  The first version of this class took a
    `base_hit` argument that every caller derived from the same outcome as
    `hit`, so the base equalled the signal and every de-meaned figure came
    out +0.00 -- a column that looked measured and said nothing.

    What the base must actually be: what you would have won betting this
    signal's OWN MIX OF SIDES blindly.  A signal that picks the home side
    80% of the time in a sport where home covers 52% is already carrying a
    home tilt, and only the part above that mix is the signal.  So the
    tally counts how often the pick sat on the base side (home / over) and
    the base rate is reconstructed from the market's own rate at report
    time.
    """

    def __init__(self):
        self.w = self.l = 0
        self.n_base_side = self.n_opp_side = 0
        self.stake = 0.0
        self.ret = 0.0
        self.priced = 0

    def add(self, hit, picked_base_side=None, price=None):
        if hit is None:
            return
        if hit:
            self.w += 1
        else:
            self.l += 1
        if picked_base_side is True:
            self.n_base_side += 1
        elif picked_base_side is False:
            self.n_opp_side += 1
        if price is not None:
            self.stake += 1.0
            self.priced += 1
            self.ret += (payout(price) if hit else -1.0)

    @property
    def n(self):
        return self.w + self.l

    @property
    def pct(self):
        return 100.0 * self.w / self.n if self.n else None

    @property
    def roi(self):
        """Units per unit staked, at the real price. None if unpriced."""
        return 100.0 * self.ret / self.stake if self.stake else None

    def base_pct(self, market_base_pct):
        """Blind return on this signal's own side mix."""
        m = self.n_base_side + self.n_opp_side
        if not m or market_base_pct is None:
            return None
        return (self.n_base_side * market_base_pct
                + self.n_opp_side * (100.0 - market_base_pct)) / m

    def demeaned(self, market_base_pct):
        b = self.base_pct(market_base_pct)
        if self.pct is None or b is None:
            return None
        return self.pct - b


def payout(american):
    """Profit on a 1-unit win at an American price."""
    a = f(american)
    if a is None:
        return None
    return a / 100.0 if a > 0 else 100.0 / abs(a)


def snap_of(row):
    s = row.get('oddscrowd_snapshot')
    if isinstance(s, str):
        try:
            s = json.loads(s)
        except ValueError:
            return None
    return s if isinstance(s, dict) else None


# ------------------------------------------------------------------ the run
def grade_sport(url, key, sport, cfg, args):
    cols = set(_req(url, key, f"{cfg['ctx']}?select=*&limit=1")[0].keys())
    sel_list = [c for c in WANT_CTX if c in cols]
    if cfg['start'] in cols:
        sel_list.append(cfg['start'])
    if cfg['bridge'] and cfg['bridge'] in cols:
        sel_list.append(cfg['bridge'])
    missing = [c for c in WANT_CTX if c not in cols]
    # The ML column is spelled differently per sport and asking for an
    # absent name 400s the whole select, so resolve it against `cols`.
    ml_home = next((n for n in ('close_home_ml', 'home_ml_close')
                    if n in cols), None)
    ml_away = next((n for n in ('close_away_ml', 'away_ml_close')
                    if n in cols), None)

    span = (f"game_date=gte.{cfg['season_open']}"
            f"&game_date=lte.{args.through}")
    ctx = _page(url, key, cfg['ctx'], ','.join(sorted(set(sel_list))), span)
    res = _page(url, key, cfg['res'],
                'game_id,game_date,home_team,away_team,home_score,away_score',
                span + '&home_score=not.is.null&away_score=not.is.null')

    # ---- join.  Assert non-zero: an empty join looks just like no signal.
    by_id = {r['game_id']: r for r in res}
    by_name = {(r['game_date'], str(r['away_team']).strip(),
                str(r['home_team']).strip()): r for r in res}
    joined, how = [], defaultdict(int)
    for c in ctx:
        r = None
        if cfg['bridge'] and c.get(cfg['bridge']):
            r = by_id.get(c[cfg['bridge']])
            if r is not None:
                how['bridge'] += 1
        if r is None and c.get('game_id') in by_id:
            r = by_id[c['game_id']]
            how['game_id'] += 1
        if r is None:
            r = by_name.get((c.get('game_date'),
                             str(c.get('away_team')).strip(),
                             str(c.get('home_team')).strip()))
            if r is not None:
                how['name'] += 1
        if r is not None:
            joined.append((c, r))

    out = {'sport': sport, 'ml_price_cols': [ml_home, ml_away],
           'ctx_rows': len(ctx), 'settled_results': len(res),
           'joined': len(joined), 'join_how': dict(how),
           'cols_absent': missing, 'signals': {}}
    if not joined:
        out['error'] = ('ZERO JOIN -- key spaces did not meet. This is a '
                        'join bug, never a null result.')
        return out

    T = defaultdict(Tally)
    pretip_dropped = 0

    for c, r in joined:
        hs, as_ = f(r.get('home_score')), f(r.get('away_score'))
        if hs is None or as_ is None:
            continue
        margin, tp = hs - as_, hs + as_
        hc = home_covers(margin, c.get('close_spread'), cfg['spread_sign'])
        ov = went_over(tp, c.get('close_total'))
        hw = None if margin == 0 else margin > 0

        # base rates, for de-meaning
        if hc is not None:
            T['_base_spread'].add(hc)
        if ov is not None:
            T['_base_total'].add(ov)
        if hw is not None:
            T['_base_ml'].add(hw)

        # ---------------------------------------------------- money flow
        snap = snap_of(c)
        if snap:
            start = as_utc(c.get(cfg['start']))
            pulled = as_utc(snap.get('pulled_at'))
            post_tip = (start is not None and pulled is not None
                        and pulled >= start)
            if post_tip:
                pretip_dropped += 1
            if not (args.pretip_only and post_tip):
                for mkt, outcome in (('ml', hw), ('rl', hc), ('total', ov)):
                    seg = snap.get(mkt)
                    if not isinstance(seg, dict) or outcome is None:
                        continue
                    pick = str(seg.get('pick') or '').upper()
                    money = f(seg.get('money'))
                    if money is None or pick not in (
                            'HOME', 'AWAY', 'OVER', 'UNDER'):
                        continue
                    # `outcome` is True when the BASE side (home / over) won.
                    on_base_side = pick in ('HOME', 'OVER')
                    money_hit = outcome if on_base_side else (not outcome)
                    # A moneyline win% is not a result -- the price pays for
                    # the favourite.  Grade ML at the stored closing price.
                    price = None
                    if mkt == 'ml':
                        price = (c.get(ml_home) if pick == 'HOME'
                                 else c.get(ml_away))
                    band = ('50-59' if money < 60 else '60-69' if money < 70
                            else '70-79' if money < 80
                            else '80-89' if money < 90 else '90+')
                    T[f'money/{mkt}/all'].add(money_hit, on_base_side, price)
                    T[f'money/{mkt}/{band}'].add(money_hit, on_base_side, price)
                    bets = f(seg.get('bets'))
                    if money >= 90 and bets is not None and bets >= 90:
                        # the doc's own FADE PUBLIC chip: grade the FADE
                        fade_price = None
                        if mkt == 'ml':
                            fade_price = (c.get(ml_away) if pick == 'HOME'
                                          else c.get(ml_home))
                        T[f'fadepublic/{mkt}'].add(
                            not money_hit, not on_base_side, fade_price)

        # ------------------------------------------------------ line move
        o_s, c_s = f(c.get('open_spread')), f(c.get('close_spread'))
        if o_s is not None and c_s is not None and hc is not None:
            d = c_s - o_s
            toward_home = (d < 0) if cfg['spread_sign'] == 'home_handicap' \
                else (d > 0)
            if abs(d) >= 0.5:
                T['move/spread/follow'].add(
                    hc if toward_home else (not hc), toward_home)
        o_t, c_t = f(c.get('open_total')), f(c.get('close_total'))
        if o_t is not None and c_t is not None and ov is not None:
            d = c_t - o_t
            if abs(d) >= 0.5:
                T['move/total/follow'].add(ov if d > 0 else (not ov), d > 0)

        # ----------------------------------------------- projection edge
        ps = f(c.get('projected_spread'))
        if ps is None and c.get('model_pred_home_points') is not None:
            mh, ma = f(c.get('model_pred_home_points')), f(c.get('model_pred_away_points'))
            if mh is not None and ma is not None:
                ps = -(mh - ma) if cfg['spread_sign'] == 'home_handicap' else (mh - ma)
        if ps is None and c.get('projected_home_goals') is not None:
            gh, ga = f(c.get('projected_home_goals')), f(c.get('projected_away_goals'))
            if gh is not None and ga is not None:
                ps = -(gh - ga)
        if ps is not None and c_s is not None and hc is not None:
            # model likes HOME when it projects a bigger home margin
            edge = (c_s - ps) if cfg['spread_sign'] == 'home_handicap' \
                else (ps - c_s)
            for thr, lab in ((1.0, 'proj/spread/edge>=1'),
                             (3.0, 'proj/spread/edge>=3')):
                if abs(edge) >= thr:
                    likes_home = edge > 0
                    T[lab].add(hc if likes_home else (not hc), likes_home)
        pt = f(c.get('projected_total'))
        if pt is None and c.get('projected_home_goals') is not None:
            gh, ga = f(c.get('projected_home_goals')), f(c.get('projected_away_goals'))
            if gh is not None and ga is not None:
                pt = gh + ga
        if pt is None and c.get('model_pred_home_points') is not None:
            mh, ma = f(c.get('model_pred_home_points')), f(c.get('model_pred_away_points'))
            if mh is not None and ma is not None:
                pt = mh + ma
        if pt is not None and c_t is not None and ov is not None:
            edge = pt - c_t
            for thr, lab in ((1.0, 'proj/total/edge>=1'), (3.0, 'proj/total/edge>=3')):
                if abs(edge) >= thr:
                    T[lab].add(ov if edge > 0 else (not ov), edge > 0)

    out['pretip_dropped'] = pretip_dropped
    base_rate = {}
    for mk, key_ in (('spread', '_base_spread'), ('total', '_base_total'),
                     ('ml', '_base_ml')):
        t = T[key_]
        base_rate[mk] = t.pct
        out.setdefault('base_rates', {})[mk] = {
            'n': t.n, 'pct': round(t.pct, 2) if t.pct is not None else None}

    def market_of(name):
        if '/ml' in name:
            return 'ml'
        if '/total' in name:
            return 'total'
        return 'spread'

    for k, t in sorted(T.items()):
        if k.startswith('_base_'):
            continue
        mb = base_rate.get(market_of(k))
        bp = t.base_pct(mb)
        dm = t.demeaned(mb)
        out['signals'][k] = {
            'n': t.n, 'w': t.w, 'l': t.l,
            'pct': round(t.pct, 2) if t.pct is not None else None,
            'base_pct': round(bp, 2) if bp is not None else None,
            'demeaned_pp': round(dm, 2) if dm is not None else None,
            'vs_break_even_pp': (round(t.pct - BREAK_EVEN, 2)
                                 if t.pct is not None else None),
            'roi_pct': round(t.roi, 2) if t.roi is not None else None,
            'priced_n': t.priced,
            'side_mix_base_pct': (round(100.0 * t.n_base_side
                                        / (t.n_base_side + t.n_opp_side), 1)
                                  if (t.n_base_side + t.n_opp_side) else None),
            'reportable': t.n >= args.min_n,
        }
    return out


# ---------------------------------------------------------------- self-test
def self_test():
    ok = fail = 0

    def chk(name, got, want):
        nonlocal ok, fail
        if got == want:
            ok += 1
        else:
            fail += 1
            print(f'  FAIL {name}: got {got!r} want {want!r}')

    # home_handicap: home -3.5, wins by 4 -> covers
    chk('hh cover', home_covers(4, -3.5, 'home_handicap'), True)
    chk('hh no cover', home_covers(3, -3.5, 'home_handicap'), False)
    chk('hh dog cover', home_covers(-2, 3.5, 'home_handicap'), True)
    chk('hh push', home_covers(3, -3.0, 'home_handicap'), None)
    # fav_positive (NFL): close_spread +6 means home favoured by 6
    chk('fp cover', home_covers(7, 6.0, 'fav_positive'), True)
    chk('fp no cover', home_covers(5, 6.0, 'fav_positive'), False)
    chk('fp push', home_covers(6, 6.0, 'fav_positive'), None)
    # the sign really does flip: the SAME game grades opposite per convention
    chk('sign flips', home_covers(5, 6.0, 'home_handicap'), True)
    # totals
    chk('over', went_over(150, 144.5), True)
    chk('under', went_over(140, 144.5), False)
    chk('total push', went_over(144, 144.0), None)
    chk('null close', went_over(150, None), None)
    # time parsing: naive stamp is UTC, not local
    chk('naive utc', as_utc('2026-12-29T23:30:00').hour, 23)
    chk('z utc', as_utc('2026-12-29T23:30:00Z').hour, 23)
    chk('offset utc', as_utc('2026-12-29T18:30:00-05:00').hour, 23)
    chk('bad stamp', as_utc('not a time'), None)
    chk('empty stamp', as_utc(None), None)
    # ---- payout / ROI
    chk('payout -110', round(payout(-110), 4), 0.9091)
    chk('payout +150', payout(150), 1.5)
    chk('payout none', payout(None), None)

    # ---- de-meaning.  The first version of Tally derived the base from the
    # same outcome as the hit, so every de-meaned figure was +0.00.  These
    # cases exist to make that failure impossible to reintroduce silently.
    t = Tally()                       # always on the base side, wins 60%
    for _ in range(60):
        t.add(True, True)
    for _ in range(40):
        t.add(False, True)
    chk('tally pct', round(t.pct, 2), 60.0)
    chk('base side mix', t.n_base_side, 100)
    chk('demean vs matching base', round(t.demeaned(60.0), 2), 0.0)
    chk('demean vs 50 base', round(t.demeaned(50.0), 2), 10.0)

    t2 = Tally()                      # always on the OPPOSITE side, wins 60%
    for _ in range(60):
        t2.add(True, False)
    for _ in range(40):
        t2.add(False, False)
    # a 60% base market means the opposite side wins 40% blind -> +20pp
    chk('demean opp side', round(t2.demeaned(60.0), 2), 20.0)

    t3 = Tally()                      # half and half -> base is 50 either way
    for i in range(100):
        t3.add(i < 60, i % 2 == 0)
    chk('demean even mix', round(t3.demeaned(70.0), 2), 10.0)
    chk('demean no base rate', t3.demeaned(None), None)

    # a tally that recorded no side mix cannot be de-meaned at all
    t4 = Tally()
    t4.add(True)
    chk('no mix -> no base', t4.base_pct(60.0), None)

    # pushes never enter the count
    t5 = Tally()
    t5.add(None, True)
    chk('push ignored', t5.n, 0)

    # ROI at a real price: one win at -110, one loss
    t6 = Tally()
    t6.add(True, True, -110)
    t6.add(False, True, -110)
    chk('roi -110 1-1', round(t6.roi, 2), -4.55)
    chk('roi priced n', t6.priced, 2)
    # a big favourite can win 80% and still lose money
    t7 = Tally()
    for i in range(100):
        t7.add(i < 80, True, -500)
    chk('roi 80pct at -500', round(t7.roi, 2), -4.0)
    chk('unpriced roi is None', t.roi, None)

    print(f'self-test: {ok} ok, {fail} failed')
    return 0 if fail == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', action='append',
                    help='limit to one or more sports')
    ap.add_argument('--through', default='2026-12-28',
                    help='last game_date to grade (default: yesterday-ish)')
    ap.add_argument('--min-n', type=int, default=MIN_N)
    ap.add_argument('--pretip-only', dest='pretip_only',
                    action='store_true', default=True)
    ap.add_argument('--include-post-tip', dest='pretip_only',
                    action='store_false')
    ap.add_argument('--json')
    ap.add_argument('--self-test', action='store_true')
    args = ap.parse_args()
    if args.self_test:
        return self_test()

    url, key = _env()
    want = [s.upper() for s in (args.sport or SPORTS.keys())]
    allout = {}
    for sport in want:
        cfg = SPORTS[sport]
        r = grade_sport(url, key, sport, cfg, args)
        allout[sport] = r
        print(f"\n===== {sport}  joined {r['joined']} of {r['ctx_rows']} ctx "
              f"({r['settled_results']} settled)  join={r['join_how']}"
              f"  post-tip dropped={r.get('pretip_dropped')}")
        if r.get('error'):
            print('  ', r['error'])
            continue
        print('   base rates:', r['base_rates'])
        if r['cols_absent']:
            print('   absent in this table:', ', '.join(r['cols_absent']))
        print(f"   {'signal':26s} {'n':>5s} {'win%':>7s} {'base%':>7s} "
              f"{'de-mean':>8s} {'vs -110':>8s} {'ROI%':>7s} {'home/ov%':>8s}")
        for k, v in r['signals'].items():
            if not v['reportable']:
                continue
            nan = float('nan')
            print(f"   {k:26s} {v['n']:5d} {v['pct']:7.2f} "
                  f"{(v['base_pct'] if v['base_pct'] is not None else nan):7.2f} "
                  f"{(v['demeaned_pp'] if v['demeaned_pp'] is not None else nan):+8.2f} "
                  f"{v['vs_break_even_pp']:+8.2f} "
                  f"{(v['roi_pct'] if v['roi_pct'] is not None else nan):+7.2f} "
                  f"{(v['side_mix_base_pct'] if v['side_mix_base_pct'] is not None else nan):8.1f}")
        thin = [f"{k}(n={v['n']})" for k, v in r['signals'].items()
                if not v['reportable'] and v['n'] > 0]
        if thin:
            print(f"   under n={args.min_n}, not reported: {', '.join(thin)}")
    if args.json:
        with open(args.json, 'w') as fh:
            json.dump(allout, fh, indent=2)
        print('\nwrote', args.json)
    return 0


if __name__ == '__main__':
    sys.exit(main())
