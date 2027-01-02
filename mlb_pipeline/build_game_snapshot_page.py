#!/usr/bin/env python3
"""Build the Game-By-Game Snapshot page for a date, from the DB only.

Andy, 2026-12-07: "I want this doc but for todays games."

== WHY THIS IS A SCRIPT AND NOT HAND-WRITTEN HTML =======================
The 12-05 page was 230KB of markup with a per-game stat table, a best-number
box and a market paragraph on each of 34 games. Every number on it is a bet
input, so CLAUDE.md rule 1 applies to all of them: nothing here may be typed
by hand. This file reads the DB and emits the page, so re-running it is the
verification.

== WHAT COMES FROM WHERE ================================================
  ncaab_game_context    tonight's slate: lines, totals, moneylines, the four
                        factors, ratings, tempo, SOS, rest, the engine's own
                        pick and tier. 14/14 filled on 2026-12-07.
  ncaab_game_results    EVERY record and venue split is rebuilt from final
                        scores of games ALREADY PLAYED. The stored
                        home_record / *_season_ats_* columns are written by
                        team_form_enriched_at, which lands +1 day past
                        game_date on 86.5% of rows, so they include the game
                        being described (B299). Rebuilding is the only way
                        the page can say "nothing here contains tonight".
  line_history          per-book spread and total prices for the best-number
                        box. It keys games as a COMPOSED SLUG while context
                        uses md5, so the join is (date + resolved names)
                        through ncaab_team_resolver, reusing
                        write_context_spread_juice's own helpers rather than
                        writing a second matcher
                        ([[feedback_a_second_name_matcher_was_aiming_wrong]]).
                        Its `side` is in ITS frame: at a neutral site the two
                        can be stored in opposite order, so a flipped match
                        swaps home/away prices and never over/under.
  public_receipts       the engine's own NCAAB record, at the prices we got.

== THE CONVENTIONS THAT BITE ============================================
  * game_time_et STORES UTC. ET display subtracts 5h; a pre-tip test
    compares it to `now` RAW ([[feedback_game_time_et_stores_utc]]).
  * NCAAB close_spread is a HOME HANDICAP: home covers when
    (home_score - away_score) + close_spread > 0.
  * "better" is only called when the gap clears a per-row threshold, so the
    page does not crown a team by a tenth of a point.

Usage:
    python build_game_snapshot_page.py --self-test
    python build_game_snapshot_page.py --date 2026-12-07 --out page.html
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import html
import json
import math
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_env = HERE / '.env'
if _env.exists():
    for _l in _env.read_text(encoding='utf-8', errors='ignore').split('\n'):
        if '=' in _l and not _l.startswith('#'):
            _k, _v = _l.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

OTHER_SPORTS = (('NBA', 'nba_game_context'), ('NHL', 'nhl_game_context'),
                ('NFL', 'nfl_game_context'))

#: The factor forward series as MEASURED on 2026-12-05 over 12-03/04/05.
#: It is frozen text, not a live read, and the page says so, because the 16
#: leak-prone factors are only gradeable against a PRE-TIP snapshot and
#: factor_forward_series holds just 3 BASELINE rows -- no snapshot was taken
#: on 12-06, so those 34 games could not be added. Recomputing these from the
#: context rows now would measure columns rewritten after tip.
# 2026-12-08: FACTOR_EVIDENCE (a frozen table of hit rates typed in a
# 12-05 session) was DELETED, not just unwired. It was the source of
# '92-62 / 59.7% / 62.1% on dogs', none of which was reproducible from
# the database, and leaving the literal in the file is how it gets
# rendered again by the next person who needs an evidence table.
# The live replacement is live_factor_evidence().

# Thresholds a gap must clear before the page calls a winner on that row.
# 2026-12-14: MOVED to ncaab_factors so the POTD write-up argues from the
# same bar this page prints. They used to live here as literals and the
# narrative builder cited no factor at all -- it leaned on the conviction
# score instead, because that was the only thing in its facts block that
# sounded like evidence. Re-typing them there would have been a second copy
# of a lookup this code owns; see ncaab_factors' header.
from ncaab_factors import (                                      # noqa: E402
    T_EFG, T_FTR, T_TOV, T_ORB, T_HT, T_RATING, T_TEMPO, T_PTS,
    T_SOS, T_SOR, T_PCT)


# ══════════════════════════════════════════════════════════════════════
import factor_doc_template as _tpl  # noqa: E402


def page(table: str, params: list, key: str = 'id') -> list:
    """Keyset paging on a unique key; never deep OFFSET.

    `key` because the results tables have no `id` column -- ncaab_game_results
    and ncaaf_game_results key on game_id alone, and asking for `id` answers
    PGRST 42703. A zero-row read on the wrong key looks exactly like an empty
    table ([[feedback_a_zero_row_read_on_a_trimmed_table_is_not_absence]]).
    """
    out, last = [], 0 if key == 'id' else ''
    while True:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H, timeout=180,
                         params=params + [(key, f'gt.{last}'),
                                          ('order', f'{key}.asc'),
                                          ('limit', '1000')])
        b = r.json()
        if not isinstance(b, list):
            raise SystemExit(f'{table}: {str(b)[:200]}')
        if not b:
            return out
        out += b
        last = b[-1][key]
        if len(b) < 1000:
            return out


def plain(table: str, params: dict) -> list:
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=params,
                     timeout=180)
    b = r.json()
    if not isinstance(b, list):
        raise SystemExit(f'{table}: {str(b)[:200]}')
    return b


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def et_clock(iso) -> str:
    """game_time_et STORES UTC -> ET wall clock for display."""
    try:
        t = dt.datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    except (ValueError, AttributeError):
        return ''
    t = t - dt.timedelta(hours=5)
    h = t.hour % 12 or 12
    return f'{h}:{t.minute:02d}{"am" if t.hour < 12 else "pm"}'


def ts(v):
    """Parse a stored timestamp, or None. Naive values are treated as UTC.

    Both `game_time_et` and a splits `pulled_at` are stored as UTC, so the
    two are comparable RAW and must never be offset before comparing -- a
    5-hour shift moves a pre-tip cutoff past half the captures
    ([[feedback_game_time_et_stores_utc]]).
    """
    try:
        t = dt.datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except (ValueError, AttributeError, TypeError):
        return None
    return t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t


def spread_cover(hs, aws, close_spread):
    """'H' | 'A' | 'P'. NCAAB close_spread is a HOME HANDICAP."""
    hs, aws, cs = f(hs), f(aws), f(close_spread)
    if None in (hs, aws, cs):
        return None
    m = (hs - aws) + cs
    if abs(m) < 1e-9:
        return 'P'
    return 'H' if m > 0 else 'A'


def pct(w, l):
    d = w + l
    return (w / d) if d else None


# ══════════════════════════════════════════════════════════════════════
class Form:
    """Per-team form rebuilt from FINAL SCORES of games already played."""

    __slots__ = ('h_for', 'h_ag', 'a_for', 'a_ag', 'w', 'l',
                 'ats_w', 'ats_l', 'ats_h_w', 'ats_h_l', 'ats_a_w', 'ats_a_l',
                 'ov', 'un')

    def __init__(self):
        self.h_for = []
        self.h_ag = []
        self.a_for = []
        self.a_ag = []
        self.w = self.l = 0
        self.ats_w = self.ats_l = 0
        self.ats_h_w = self.ats_h_l = 0
        self.ats_a_w = self.ats_a_l = 0
        self.ov = self.un = 0

    def all_for(self):
        return self.h_for + self.a_for

    def all_ag(self):
        return self.h_ag + self.a_ag



def live_factor_evidence():
    """Read the factor record from the DB, with its provenance. Never frozen.

    == 2026-12-08 - THE EVIDENCE BOX WAS HARDCODED TEXT ==================
    Andy sized bets off "free-throw rate 92-62, 59.7%, 62.1% on dogs" and
    "rebounding ... 65.8% on dog calls". Those strings were literals in this
    file, written from a 12-05 session, and they could not be reproduced
    from the database at all. What `factor_forward_series` actually held was
    FT-rate 11-3 and off-reb 7-7 -- n=14, from one night, not 154.

    Worse, every night behind the frozen figures was CONTAMINATED.
    factor_forward_slates records how many of a slate's rows carry a feature
    stamp written after tip:

        12-05   113 games   106 late-stamped   no snapshot at all
        12-06    34 games    34 late-stamped   no snapshot at all
        12-07    14 games    14 late-stamped   snapshot 23:40
        12-08    43 games     0 late-stamped   snapshot 06:18  <- clean

    So the published percentages were measured on columns rewritten after
    the games they predicted. A frozen number cannot be re-checked when its
    basis changes, which is the whole reason it must not be frozen
    ([[feedback_a_stored_projection_records_a_past_model]],
     [[feedback_check_computed_at_before_backtesting_a_column]]).

    Returns (rows, prov) where prov carries the clean/contaminated counts so
    the page can refuse to present a hit rate it has no clean basis for.
    """
    import math
    # `id` must be selected: page() keysets on it.
    ser = page('factor_forward_series',
               [('select', 'id,factor,market,pointed,right_n,wrong_n,'
                           'game_date,sport'), ('sport', 'eq.NCAAB')])
    sl = page('factor_forward_slates',
              [('select', 'id,game_date,sport,games_on_slate,late_stamped,'
                          'snapshot_at,games_settled,totals_graded,'
                          'went_over'), ('sport', 'eq.NCAAB')])
    clean_dates, dirty_dates = set(), set()
    clean_games = dirty_games = 0
    # == 2026-12-12 - THE CLEAN TEST WAS MEASURING THE WRONG COLUMN =====
    # This read `snapshot_at AND late_stamped == 0`, and late_stamped is a
    # POST-GAME recount off a column the team-form enricher rewrites every
    # night. It has nothing to do with whether a recorded vote is clean:
    #
    #   12-09   late 0    NO snapshot   contributed 0 leak-prone factors
    #   12-08   late 43   snapshot      contributed 13, on 43 games
    #
    # So the page threw away 12-07, 12-08 and 12-11 -- 71 of 86 genuinely
    # pre-tip games -- kept only 12-10 by luck of when the enricher last
    # ran, and told Andy "clean graded games so far: 15, nothing below is
    # usable yet" while the n column beside it already read 86.
    #
    # The guarantee the grader actually enforces is per game, in
    # audit_factor_forward_series.build: a LEAK_PRONE factor is counted
    # ONLY when its direction came from the pre-tip snapshot. So the honest
    # test is whether that snapshot exists, and snapshot_at is written in
    # the same row write as pretip_snapshot, which makes it an exact proxy.
    # ([[feedback_a_late_stamp_is_not_always_a_leaked_value]])
    for x in sl:
        d = str(x.get('game_date'))
        late = int(x.get('late_stamped') or 0)
        tot = int(x.get('games_on_slate') or 0)
        if x.get('snapshot_at'):
            clean_dates.add(d)
            clean_games += tot
        else:
            dirty_dates.add(d)
            dirty_games += late or tot
    agg = {}
    for x in ser:
        d = str(x.get('game_date'))
        if d not in clean_dates and d not in dirty_dates:
            continue
        k = (str(x.get('factor')), str(x.get('market')))
        a = agg.setdefault(k, {'w': 0, 'l': 0, 'cw': 0, 'cl': 0,
                               'nights': set()})
        w, l = int(x.get('right_n') or 0), int(x.get('wrong_n') or 0)
        a['w'] += w
        a['l'] += l
        a['nights'].add(d)
        if d in clean_dates:
            a['cw'] += w
            a['cl'] += l
    rows = []
    for (name, mkt), a in agg.items():
        n = a['w'] + a['l']
        cn = a['cw'] + a['cl']
        if n == 0:
            continue
        pr = a['w'] / n
        zz = (pr - 0.5) / math.sqrt(0.25 / n)
        two = 2.0 * math.sqrt(pr * (1 - pr) / n) * 100.0
        rows.append({'factor': name, 'market': mkt,
                     'w': a['w'], 'l': a['l'], 'n': n, 'hit': 100.0 * pr,
                     'z': zz, 'two': two, 'clean_n': cn,
                     'nights': len(a['nights'])})
    rows.sort(key=lambda r: (-r['n'], r['factor']))
    # == 2026-12-12 - THE PROSE AROUND THE TABLE WAS STILL HARDCODED ==
    # 12-08 made the NUMBERS live and left the sentences literal. By 12-12
    # the lead paragraph still read "12-03, 12-04 and 12-05 - 155 games"
    # and "the over rate went 74%, then 28%, then 41%", and the note under
    # the table still read "This table has not moved since 12-05" and "the
    # evidence base is still 155 games, not 189". Every one of those was
    # false: the series holds 12-05..12-11, 271 settled games, over rates
    # 42/53/71/35/45/47/71, and the table had moved five times. A frozen
    # SENTENCE is the same defect as a frozen number, and Andy sized bets
    # off the last one ([[feedback_a_stored_projection_records_a_past_model]]).
    # `nights` exists so the prose has no literal left to rot.
    nights = []
    for x in sl:
        d = str(x.get('game_date'))
        st = int(x.get('games_settled') or 0)
        tg = int(x.get('totals_graded') or 0)
        if st <= 0 or tg <= 0:
            continue    # snapshotted but unplayed: a slate, not evidence
        nights.append({'date': d, 'settled': st,
                       'over_pct': 100.0 * int(x.get('went_over') or 0) / tg,
                       'clean': d in clean_dates})
    nights.sort(key=lambda n: n['date'])
    snaps = {str(x.get('game_date')): str(x.get('snapshot_at') or '')
             for x in sl if x.get('snapshot_at')}
    prov = {'clean_dates': sorted(clean_dates),
            'dirty_dates': sorted(dirty_dates),
            'clean_games': clean_games, 'dirty_games': dirty_games,
            'any_clean': bool(clean_dates),
            'nights': nights,
            'snaps': snaps,
            'graded_games': sum(n['settled'] for n in nights)}
    return rows, prov

def di_teams(results: list, season: str) -> set:
    """Teams that appear in at least one game with a POSTED LINE.

    == WHY (2026-12-07) ===============================================
    ncaab_game_results carries non-D-I exhibitions, and some of their
    visitors resolved off ESPN's MASCOT field onto a random school -- the
    known fabricated-fixture defect whose row cleanup is still open
    ([[feedback_ncaab_game_results_holds_fabricated_fixtures]]). In 2026-27
    that is 105 rows across 85 names like "Cheyney (PA) Wolves" and
    "Averett Cougars", 82 of which appear at most twice all season.

    Counting them wrecked the page: Coppin St. read 1-8 when they are 0-8,
    because their only win was a D-II exhibition, and their "scored at home"
    read 90.0 off that one game when they have played no real home game.
    William & Mary read 6-3 instead of 5-3.

    The filter is NOT "drop every game with no line": 398 of 1,854 rows have
    no stored close_spread and most are real D-I fixtures (Coppin @ Virginia
    Tech, Ole Miss v Alcorn St.). Dropping those would be a second error in
    the other direction. A sportsbook posts a line only on a D-I game, so
    appearing in ONE lined game is proof of D-I membership, and that is what
    this returns -- derived from the data, never a hardcoded list.
    """
    out = set()
    for r in results:
        if season and str(r.get('season') or '') != season:
            continue
        if r.get('close_spread') is None:
            continue
        for k in ('home_team', 'away_team'):
            if r.get(k):
                out.add(r[k])
    return out


def build_forms(results: list, before: str, season: str,
                di: set | None = None) -> dict:
    """{team: Form} from this SEASON's games already played before `before`.

    The season filter is not optional. ncaab_game_results holds 13,350 rows
    across 2024-25, 2025-26 and 2026-27; without it Iowa read "45 home games"
    and 45-27 on the season, because a rolling window outlives the season
    ([[feedback_a_rolling_window_needs_a_season_floor]]).
    """
    forms: dict = collections.defaultdict(Form)
    for r in results:
        if season and str(r.get('season') or '') != season:
            continue
        d = str(r.get('game_date') or '')
        if not d or d >= before:
            continue
        hs, aws = f(r.get('home_score')), f(r.get('away_score'))
        if hs is None or aws is None:
            continue
        ht, at = r.get('home_team'), r.get('away_team')
        if not ht or not at:
            continue
        # An exhibition against a non-D-I school is not part of a record.
        if di is not None and (ht not in di or at not in di):
            continue
        fh, fa = forms[ht], forms[at]
        fh.h_for.append(hs)
        fh.h_ag.append(aws)
        fa.a_for.append(aws)
        fa.a_ag.append(hs)
        if hs > aws:
            fh.w += 1
            fa.l += 1
        elif aws > hs:
            fa.w += 1
            fh.l += 1
        cov = spread_cover(hs, aws, r.get('close_spread'))
        if cov == 'H':
            fh.ats_w += 1
            fh.ats_h_w += 1
            fa.ats_l += 1
            fa.ats_a_l += 1
        elif cov == 'A':
            fa.ats_w += 1
            fa.ats_a_w += 1
            fh.ats_l += 1
            fh.ats_h_l += 1
        tot, line = f(r.get('total_points')), f(r.get('close_total'))
        if tot is None:
            tot = (hs + aws)
        if line is not None and tot is not None and abs(tot - line) > 1e-9:
            if tot > line:
                fh.ov += 1
                fa.ov += 1
            else:
                fh.un += 1
                fa.un += 1
    return forms


def mean(xs):
    return (sum(xs) / len(xs)) if xs else None


# ══════════════════════════════════════════════════════════════════════
def best_board(rows: list, flipped: bool, now: dt.datetime) -> dict:
    """Best takeable number per side, the books on it, and its age.

    Latest capture per (market, side, book) first, so a book that has since
    moved cannot win on a stale number. `flipped` swaps spread home/away
    because line_history's `side` is in ITS OWN frame; over/under never swap.
    """
    latest: dict = {}
    for r in rows:
        mkt = str(r.get('market') or '').lower()
        side = str(r.get('side') or '').lower()
        if mkt not in ('spread', 'total', 'ml') or not side:
            continue
        k = (mkt, side, r.get('book'))
        ts = str(r.get('captured_at') or '')
        if k not in latest or ts > latest[k][0]:
            latest[k] = (ts, r)

    groups: dict = collections.defaultdict(list)
    for (mkt, side, book), (ts, r) in latest.items():
        groups[(mkt, side)].append((r, book, ts))

    def better(a, b, mkt, side):
        """Is `a` the friendlier number for a bettor on this side?"""
        la, lb = f(a.get('line')), f(b.get('line'))
        if mkt == 'spread' and la is not None and lb is not None:
            if abs(la - lb) > 1e-9:
                return la > lb          # +7.5 beats +6.5; -6.5 beats -7.5
        if mkt == 'total' and la is not None and lb is not None:
            if abs(la - lb) > 1e-9:
                return (la < lb) if side == 'over' else (la > lb)
        pa, pb = f(a.get('price')), f(b.get('price'))
        if pa is None:
            return False
        if pb is None:
            return True
        return pa > pb

    out: dict = {}
    for (mkt, side), items in groups.items():
        top = items[0]
        for it in items[1:]:
            if better(it[0], top[0], mkt, side):
                top = it
        tops = [b for (r, b, _t) in items
                if f(r.get('line')) == f(top[0].get('line'))
                and f(r.get('price')) == f(top[0].get('price'))]
        lines = [f(r.get('line')) for (r, _b, _t) in items
                 if f(r.get('line')) is not None]
        gain = None
        if mkt in ('spread', 'total') and len(lines) > 1:
            bl = f(top[0].get('line'))
            worst = min(lines) if (mkt == 'spread' or side == 'under') \
                else max(lines)
            if bl is not None:
                gain = abs(bl - worst)
        # ══ 2026-12-30 · THE PILL BELONGS TO THE QUOTE, NOT THE GROUP ══
        # This was `max(t for ... in items)` -- the newest capture across
        # EVERY book in the group -- so a lagging book's price was stamped
        # with a rival's freshness. The shown quote is disproportionately
        # the lagging one: a book that stopped updating keeps an off-market
        # number, and an off-market number is exactly what wins `better()`.
        # So the bug selected for the quotes most likely to be gone.
        # Measured on the 12-30 NCAAB slate: 28 of 208 spread groups
        # (13.5%) read "fresh" over a quote whose own book was 60+ min
        # stale, the worst 1,064 min. Two of them were on the owner card --
        # Little Rock -7.5 at +100 (615 min old against a 28-min group,
        # carried as "even money helps") and Detroit Mercy +4.5 at -125.
        # Age is the newest capture among the books TIED at the shown
        # quote, because the price is gettable if any of them still posts
        # it -- the same set `tops` is built from.
        try:
            own = max(t for (_r, _b, t) in items
                      if f(_r.get('line')) == f(top[0].get('line'))
                      and f(_r.get('price')) == f(top[0].get('price')))
            age = (now - dt.datetime.fromisoformat(
                own.replace('Z', '+00:00'))).total_seconds() / 60.0
        except (ValueError, AttributeError):
            age = None
        key = (mkt, side)
        if mkt == 'spread' and flipped:
            key = ('spread', 'away' if side == 'home' else 'home')
        out[key] = {'line': f(top[0].get('line')),
                    'price': f(top[0].get('price')),
                    'books': sorted(set(tops)),
                    'n_books': len({b for (_r, b, _t) in items}),
                    'gain': gain, 'age_min': age}
    return out


# ══════════════════════════════════════════════════════════════════════
def esc(s) -> str:
    return html.escape(str(s if s is not None else ''), quote=False)


def unit(text, suffix):
    """`suffix` with its trailing 's' dropped when the number reads exactly 1.

    2026-12-30, Andy: "fix the 1 days plural in both." Deliberately narrow.
    It keys off the ALREADY-FORMATTED text, not the stored value, so:
      - '0 days' keeps its 's' (0 is plural in English, '0 day' is wrong),
      - '1.0 days' keeps its 's' (a decimal is plural), only a bare '1' loses
        it, which is why the test pins the dp=1 form,
      - a suffix that does not end in 's' ('%', ' lb', the inch mark) is
        returned untouched, so this cannot reach any other row.
    The only pluralised suffix anywhere in the five docs is ' days'; the one
    other rest string, `generate_nba_game_reads._rest_edge`, is guarded by
    `abs(d) < 2` and so can never print a 1.
    """
    if suffix and suffix.endswith('s') and text == '1':
        return suffix[:-1]
    return suffix


def pick_conviction(pp):
    """The PICK's own conviction, or None when it was never scored.

    2026-12-31 - THE SCORE OF THE GAME IS NOT THE SCORE OF THE PICK, AND
    AN ABSENT CONVICTION IS A STATEMENT, NOT A HOLE.

    All four doc sites that printed conviction read `sweat_score`, the
    GAME's composite, while taking `tier` from `primary_play` -- the
    comment beside the tier line spells out why the game's value must not
    be printed beside a capped pick, and the next line printed it anyway.
    Measured over 12-29/12-30 the two disagree on 92 of 96 NCAAB picks,
    15 of 15 NBA and 2 of 2 NFL; the worst shape is a pick the engine
    tiered PASS at conviction 0 rendering as "conviction 73", a strong
    call on a game the engine declined.

    There is deliberately NO fallback to the game score. The resolver
    REMOVES `conviction` when a pick is unpriced
    (ncaab_resolve_primary_play:1772) because there is no honest
    probability without a price, and every consumer is built to fail
    closed on the missing key. Defaulting it here would re-commit the
    `|| 55` bug that shipped a LEAN at "55% confidence" onto 58 live
    cards ([[feedback_falsy_zero_invented_a_tier_and_a_confidence]]).
    The same absence also marks the context builder's PRELIMINARY blob,
    which carries a cap/floor shape and no conviction at all -- on the
    12-31 NCAAB board that is 12 of 41 picks, 6 unpriced moneylines and
    6 totals/spreads the resolver never stamped.

    Callers render the absence with `conviction_phrase`, which says "not
    scored" rather than omitting the clause, because a read with no
    conviction still has a TAKE and must not collapse into "declined"
    (test_unscored_read_is_not_a_pass.py).
    """
    if isinstance(pp, dict) and pp.get('conviction') is not None:
        return pp.get('conviction')
    return None


def conviction_phrase(pp):
    """`conviction 57`, or `conviction not scored` when it has none."""
    v = pick_conviction(pp)
    return 'conviction not scored' if v is None else f'conviction {esc(v)}'

def num(x, d=1, suffix=''):
    v = f(x)
    if v is None:
        return '&mdash;'
    t = f'{v:.{d}f}'
    return f'{t}{unit(t, suffix)}'


def row(label, a_val, h_val, winner, note=''):
    aw = ' class="win"' if winner == 'A' else ' class=""'
    hw = ' class="win"' if winner == 'H' else ' class=""'
    return (f'<tr class="r"><th>{label}</th><td{aw}>{a_val}</td>'
            f'<td{hw}>{h_val}</td><td class="who">{note}</td></tr>')


def pick_side(a, h, thresh, higher_better=True):
    """('A'|'H'|None) when the gap clears `thresh`."""
    a, h = f(a), f(h)
    if a is None or h is None or abs(a - h) < thresh:
        return None
    hi = h > a
    return ('H' if hi else 'A') if higher_better else ('A' if hi else 'H')


def gm(n):
    return f' <span class="gm">{n} gm</span>' if n else ''


def rk(v):
    """National rank as a quiet suffix: 1 is best, 365 is worst.

    == 2026-12-15 . SOR AND THE RANKS WERE STORED AND NEVER SHOWN ========
    ncaab_game_context carries home/away_sor, _sor_rank and _sos_rank,
    filled on 70 of 70 team-slots, and this page referenced none of them --
    it printed the raw SOS (-0.85) and nothing else. Andy asked for SOR by
    name twice. A raw rating point is unreadable without its field: -0.85
    is 222nd of 365, which is the part a human can act on.
    """
    v = f(v)
    return '' if v is None else f' <span class="gm">#{v:.0f}</span>'


# ══ 2026-12-27 · "ALL N GAMES" IS A CLAIM, AND IT INVITED THE QUESTION ══
# The slate heading read "NCAAB — all 11 games" with nothing to back it.
# On a holiday Monday that looks clipped: ESPN's D-I board showed 36 games
# for 2026-12-28 and Andy quite reasonably asked whether we had them all.
#
# We did. Measured 2026-12-27 against ESPN /scoreboard?groups=50:
#
#   night    board   both-D1   ESPN-priced   ours
#   12-28      36        11          11        11   <- complete
#   12-29      78        56           4         4   <- the clock
#   12-30      50        42           0         0
#
# The 25 absent from 12-28 were every one a buy game against a non-D-I
# opponent (Cairn, Manhattanville, Truett McConnell, Pacific Union ...),
# which carry no market at any book -- ESPN itself lists odds on none of
# them, and The Odds API returned the same 11 events we hold.
#
# The identity that proves completeness is **both-D1 == priced == ours**,
# not the raw board count. A non-D-I side is recognisable by a null
# `conferenceId`, which is also how resolve_ncaab_results.py keeps an
# exhibition from minting a phantom fixture (see its ESPN_BASE notes).
#
# This is reported, never asserted: if ESPN cannot be reached the page says
# nothing rather than claiming a completeness it did not measure.
ESPN_CBB = ('https://site.api.espn.com/apis/site/v2/sports/basketball/'
            'mens-college-basketball/scoreboard')


def slate_accounting(date: str):
    """(board, both_d1, priced) from ESPN's D-I board, or None if unreachable."""
    try:
        r = requests.get(ESPN_CBB, timeout=30, params={
            'dates': date.replace('-', ''), 'groups': '50', 'limit': '900'})
        if r.status_code != 200:
            return None
        ev = r.json().get('events') or []
        if not ev:
            return None
        both = priced = 0
        for e in ev:
            comps = (e.get('competitions') or [{}])[0]
            sides = comps.get('competitors') or []
            if sides and all((x.get('team') or {}).get('conferenceId')
                             for x in sides):
                both += 1
            if comps.get('odds'):
                priced += 1
        return len(ev), both, priced
    except Exception as exc:                      # network/shape — report nothing
        print(f'  slate accounting unavailable: {type(exc).__name__}: {exc}')
        return None


def build(date: str, out_path: Path) -> int:
    now = dt.datetime.now(dt.timezone.utc)
    from ncaab_team_resolver import resolve

    ctx = plain('ncaab_game_context',
                {'select': '*', 'game_date': f'eq.{date}',
                 'order': 'game_time_et.asc', 'limit': '200'})
    print(f'  ncaab_game_context {date}: {len(ctx)} game(s)')
    if not ctx:
        print('  nothing to build')
        return 1

    season = str((ctx[0].get('season') or '')).strip()
    results = page('ncaab_game_results',
                   [('select', 'game_id,game_date,season,home_team,'
                               'away_team,home_score,away_score,'
                               'close_spread,close_total,total_points')],
                   key='game_id')
    di = di_teams(results, season)
    forms = build_forms(results, date, season, di)
    _in_season = [r for r in results
                  if str(r.get('season') or '') == season
                  and str(r.get('game_date') or '') < date
                  and r.get('home_score') is not None]
    n_exh = sum(1 for r in _in_season
                if r.get('home_team') not in di
                or r.get('away_team') not in di)
    print(f'  D-I teams (appear in >=1 LINED game): {len(di)} · '
          f'non-D-I exhibitions excluded from every record and split: '
          f'{n_exh} of {len(_in_season)}')
    n_used = sum(1 for r in results
                 if str(r.get('season') or '') == season
                 and str(r.get('game_date') or '') < date
                 and r.get('home_score') is not None)
    print(f'  ncaab_game_results: {len(results)} row(s) across all '
          f'seasons -> {n_used} played in {season} before {date} -> '
          f'form for {len(forms)} team(s)')

    # ---- line_history, joined the way write_context_spread_juice joins ----
    from write_context_spread_juice import _parse_matchup
    idx, pairs = {}, []
    for c in ctx:
        aw, hm = resolve(c.get('away_team')), resolve(c.get('home_team'))
        if aw and hm:
            pairs.append((c, aw, hm))
            idx.setdefault((aw, hm), (c['game_id'], False))
    for c, aw, hm in pairs:
        idx.setdefault((hm, aw), (c['game_id'], True))

    # PostgREST caps a request at 1000 rows whatever `limit` says, so a plain
    # read of this returned exactly 1000 of today's captures, newest first,
    # and the best-number box was computed on a truncated slice without
    # saying so. Keyset to exhaustion instead.
    # ══ 2026-12-27 · THE BEST-NUMBER BOX WAS STARVED BY ITS OWN WINDOW ══
    # This asked for captures `gte.{date}T00:00:00` -- midnight UTC on the
    # game date, which is 7pm ET the EVENING BEFORE. Every capture made
    # during the previous ET day fell outside it.
    #
    # Measured on the 2026-12-28 slate, NCAAB line_history rows in
    # (spread, total, ml):
    #     captured_at >= 2026-12-28T00:00Z        5 rows
    #     captured_at >= 2026-12-27T12:00Z      457 rows
    #     captured_at >= 2026-12-27T00:00Z      587 rows
    # So the box was computed on 5 of 587 available rows and joined 2 of 11
    # games, while draftkings, betmgm, hardrockbet and espnbet had all
    # posted. On Campbell @ Mississippi St. alone the stored captures span
    # -16.5 to -18.5 -- a full TWO points, which is exactly the thing this
    # page calls the one factor on it measured to make money.
    #
    # WHY WIDENING IS SAFE HERE, given that widening a window has burned
    # this repo before by re-enabling a name collision: the risk is a
    # PREVIOUS meeting of the same two teams resolving onto tonight's
    # fixture, because the join below is by parsed matchup, not game_id,
    # and `board[ctx_gid] = ...` lets a later group overwrite an earlier
    # one. line_history's own game_id EMBEDS the date
    # ('ncaab_20261228_Campbell_Mississippi_St.'), so that collision is
    # detectable -- and it is now refused outright below rather than
    # silently overwritten.
    _prev = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
    lh = page('line_history',
              [('select', 'id,game_id,matchup,market,side,line,price,book,'
                          'captured_at'),
               ('sport', 'eq.NCAAB'),
               ('captured_at', f'gte.{_prev}T00:00:00'),
               ('market', 'in.(spread,total,ml)')])
    #: 'ncaab_20261228_Away_Home' -> '2026-12-28'. None when unparseable,
    #: which is treated as "cannot rule it out" and allowed through.
    def _gid_date(g):
        parts = str(g or '').split('_')
        for tok in parts[1:3]:
            if len(tok) == 8 and tok.isdigit():
                return f'{tok[:4]}-{tok[4:6]}-{tok[6:]}'
        return None

    by_lh = collections.defaultdict(list)
    _wrong_date = 0
    for r in lh:
        g = r.get('game_id')
        gd = _gid_date(g)
        if gd is not None and gd != date:
            # A capture for ANOTHER date's fixture. Its matchup would
            # resolve onto tonight's slate if the same two teams meet
            # twice, so drop it on the date rather than let it overwrite.
            _wrong_date += 1
            continue
        by_lh[g].append(r)
    board, miss = {}, collections.Counter()
    moves: dict = {}
    for gid, rows in by_lh.items():
        aw_raw, hm_raw = _parse_matchup(rows[0].get('matchup'))
        if not (aw_raw and hm_raw):
            miss['unparsable'] += 1
            continue
        aw, hm = resolve(aw_raw), resolve(hm_raw)
        if not (aw and hm):
            miss['unresolved'] += 1
            continue
        hit = idx.get((aw, hm))
        if not hit:
            miss['not_on_slate'] += 1
            continue
        ctx_gid, flipped = hit
        board[ctx_gid] = best_board(rows, flipped, now)
        # ══ 2026-12-21 · THE REAL MOVE, FROM THE CAPTURES ════════════════
        # `ncaab_game_context.close_spread` is written EQUAL to
        # `open_spread` -- measured 46/46 on this slate -- so the card's
        # `cs - os_` was always 0 and every game claimed "The line has not
        # moved off X". Measured against line_history on the same slate, 36
        # of 47 games HAD moved, median range 1.0pt and max 3.0. The board
        # was telling the reader the market was static on 36 games where it
        # was not.
        #
        # Same frame as best_board above: line_history carries each side's
        # own betting line, and NCAAB close_spread is a home handicap (a
        # home favourite is negative in both), so the ctx-home series is
        # lh's `home` side, or `away` when the matchup parsed flipped.
        _want = 'away' if flipped else 'home'
        _ser = sorted(
            ((str(r.get('captured_at') or ''), f(r.get('line')))
             for r in rows
             if str(r.get('market') or '').lower() == 'spread'
             and str(r.get('side') or '').lower() == _want
             and f(r.get('line')) is not None),
            key=lambda t: t[0])
        if _ser:
            _ls = [v for _t, v in _ser]
            moves[ctx_gid] = {'first': _ser[0][1], 'last': _ser[-1][1],
                              'lo': min(_ls), 'hi': max(_ls), 'n': len(_ser)}
    print(f'  line_history: {len(lh)} row(s) since {_prev}T00:00Z '
          f'({_wrong_date} dropped as another date\'s fixture) -> '
          f'{len(board)} of {len(ctx)} game(s) joined; '
          f'unmatched {dict(miss)}')

    # ---- the engine's own NCAAB record, at the prices we got --------------
    rec = page('public_receipts',
               [('select', 'id,result,pick_odds,surface'),
                ('sport', 'eq.NCAAB'), ('surface', 'eq.game_read')])
    rw = rl = 0
    rets = []
    for r in rec:
        res = str(r.get('result') or '').upper()
        o = ('W' if res in ('WIN', 'W') else 'L' if res in ('LOSS', 'L')
             else 'P' if res in ('PUSH', 'P') else None)
        if o is None:
            continue
        px = f(r.get('pick_odds'))
        if px in (None, 0):
            continue
        pay = px / 100.0 if px > 0 else 100.0 / abs(px)
        if o == 'W':
            rw += 1
            rets.append(pay)
        elif o == 'L':
            rl += 1
            rets.append(-1.0)
        else:
            rets.append(0.0)
    r_hit = 100.0 * rw / (rw + rl) if (rw + rl) else None
    r_roi = 100.0 * sum(rets) / len(rets) if rets else None
    print(f'  NCAAB game_read record: {rw}-{rl} '
          f'({r_hit:.1f}%) roi {r_roi:+.2f}% on n$={len(rets)}')

    # ---- the rest of the board -------------------------------------------
    others = []
    for sp, tbl in OTHER_SPORTS:
        try:
            rows = plain(tbl, {'select': '*', 'game_date': f'eq.{date}',
                               'limit': '100'})
        except SystemExit:
            rows = []
        for r in rows:
            others.append((sp, r))
    print(f'  other sports on {date}: ' + ', '.join(
        f'{sp} {sum(1 for s, _ in others if s == sp)}'
        for sp, _ in OTHER_SPORTS) or 'none')

    full_pt = sum(1 for c in ctx
                  for b in [board.get(c['game_id']) or {}]
                  if any((v.get('gain') or 0) >= 1.0 for v in b.values()))

    html_out = render(date, ctx, forms, board, others, now,
                      (rw, rl, r_hit, r_roi, len(rets)), full_pt,
                      n_exh, moves)
    out_path.write_text(html_out, encoding='utf-8')
    print(f'  wrote {out_path} ({len(html_out):,} bytes)')
    return 0


# ══════════════════════════════════════════════════════════════════════
def render(date, ctx, forms, board, others, now, rec, full_pt,
           n_exh, moves=None) -> str:
    moves = moves or {}
    rw, rl, r_hit, r_roi, r_n = rec
    d = dt.date.fromisoformat(date)
    pretty = f'{d.day} {d.strftime("%B %Y")}'
    P = []
    A = P.append

    A(CSS_HEAD)
    A('<div class="wrap">\n')
    A('<header class="top">\n'
      f'  <p class="eyebrow">{pretty} &middot; {len(ctx)} NCAAB + '
      f'{len(others)} other games &middot; built '
      f'{now.strftime("%H:%M")} UTC</p>\n'
      '  <h1>Game-By-Game Snapshot</h1>\n'
      '  <p class="dek">One screen per game. Who shoots it and who stops it, '
      'what each team scores and allows at home and on the road, who covers '
      'in tonight&rsquo;s role, what the line and the money are doing, and '
      'the best number on the board.</p>\n')
    A('  <p class="note"><b>Green means that team wins that row.</b> A row is '
      'only called when the gap is big enough to mean something &mdash; '
      'otherwise &ldquo;better&rdquo; stays blank rather than crowning '
      'somebody by a tenth of a point. Every record and venue split here is '
      'rebuilt from final scores of games already played, so nothing '
      'contains tonight. '
      f'<b>{n_exh} non-D-I exhibition games are excluded</b> &mdash; '
      'counting them had Coppin St. at 1-8 when they are 0-8, their '
      'only win being a Division II game, and showed a home scoring '
      'average built entirely from it. '
      f'<b>A full point is available in {full_pt} of {len(ctx)} NCAAB '
      'games</b> &mdash; the one thing on this page measured to make money, '
      'so check the best-number box before you bet.</p>\n')
    A('</header>\n')

    A('<h2>What the graded nights have actually taught us</h2>\n')
    # ══ 2026-12-08 · THIS TABLE WAS HARDCODED TEXT ════════════════════
    # It rendered FACTOR_EVIDENCE, a list of literal strings written in a
    # 12-05 session. Andy sized bets off "free-throw rate 92-62, 59.7%,
    # 62.1% on dogs". That was not reproducible from the database: the
    # series held FT-rate 11-3 and off-reb 7-7, n=14 from ONE night. It is
    # a live read now, and it carries its own provenance.
    _ev, _prov = live_factor_evidence()
    _ng = _prov['nights']
    if _ng:
        _dts = ', '.join(n['date'][5:] for n in _ng)
        _ovs = ', then '.join(f'{n["over_pct"]:.0f}%' for n in _ng)
        A(f'<p>{len(_ng)} graded night'
          + ('' if len(_ng) == 1 else 's') + ' &mdash; ' + esc(_dts)
          + f' &mdash; <b>{_prov["graded_games"]} settled games</b>, scored '
          'from the snapshot taken BEFORE tip, because the context row is '
          'rewritten afterwards. The nights had very different slates '
          f'&mdash; the over rate went <b>{_ovs}</b> &mdash; which is '
          'exactly what exposes a factor that is only reading the '
          'night.</p>\n')
    else:
        A('<p class="warn"><b>No slate has been graded into '
          '<code>factor_forward_series</code> yet</b>, so the table below '
          'is empty of evidence rather than negative.</p>\n')
    if not _prov['any_clean']:
        A('<p class="warn"><b>No clean forward evidence exists yet.</b> A '
          'factor can only be graded against a snapshot taken BEFORE tip, '
          'and every graded night so far carries feature columns written '
          'AFTER the games it predicted: '
          + esc(', '.join(_prov['dirty_dates']))
          + f' ({_prov["dirty_games"]} contaminated game-rows). '
          '<b>Do not size a bet on the rates below.</b> They are shown so '
          'the sample can be watched as it builds, not because they are '
          'usable.</p>\n')
    else:
        # A captured snapshot is not graded evidence: tonight's slate is
        # clean AND unplayed. Leading with the slate size would read as 43
        # games of proof, so the GRADED clean count leads instead.
        _cg = max([r['clean_n'] for r in _ev] or [0])
        if _cg < 30:
            A('<p class="warn"><b>Clean graded games so far: '
              f'{_cg}.</b> A rate needs about 30 before it means anything, '
              'so <b>nothing in the table below is usable yet.</b> Snapshot '
              'captured pre-tip for '
              + esc(', '.join(_prov['clean_dates']))
              + f' ({_prov["clean_games"]} games, graded once they finish). '
              'Nights whose feature columns were written after tip, kept '
              'out of the clean column: '
              + esc(', '.join(_prov['dirty_dates']) or 'none') + '.</p>\n')
        else:
            A(f'<p><b>Clean graded games: {_cg}</b>, from pre-tip snapshots '
              'on ' + esc(', '.join(_prov['clean_dates']))
              + '. Contaminated and excluded: '
              + esc(', '.join(_prov['dirty_dates']) or 'none') + '.</p>\n')
    if not _ev:
        A('<p class="warn">factor_forward_series holds no NCAAB factor rows, '
          'so there is nothing to report. That is a data gap, not a verdict '
          'on any factor.</p>\n')
    else:
        A('<div class="scroll">\n<table class="lx">\n'
          '  <thead><tr><th>factor</th><th class="n">market</th>'
          '<th class="n">W-L</th><th class="n">hit</th>'
          '<th class="n">z</th><th class="n">&plusmn;2SE</th>'
          '<th class="n">n</th><th class="n">clean n</th>'
          '<th class="n">nights</th></tr></thead>\n  <tbody>\n')
        for _r in _ev:
            # A verdict is a MEASUREMENT, not a row count: nothing is called
            # surviving unless its LOWER bound clears break-even on a real
            # clean sample ([[feedback_a_count_is_not_a_measurement]]).
            _cls = ('keep' if (_r['hit'] - _r['two'] > 52.38
                               and _r['clean_n'] >= 30)
                    else ('dead' if _r['hit'] + _r['two'] < 52.38 else ''))
            A(f'    <tr class="{_cls}"><td>{esc(_r["factor"])}</td>'
              f'<td class="n">{esc(_r["market"])}</td>'
              f'<td class="n">{_r["w"]}-{_r["l"]}</td>'
              f'<td class="n">{_r["hit"]:.1f}%</td>'
              f'<td class="n">{_r["z"]:+.2f}</td>'
              f'<td class="n">&plusmn;{_r["two"]:.1f}</td>'
              f'<td class="n">{_r["n"]}</td>'
              f'<td class="n">{_r["clean_n"]}</td>'
              f'<td class="n">{_r["nights"]}</td></tr>\n')
        A('  </tbody>\n</table>\n</div>\n'
          '<p class="warn">A factor is highlighted as surviving only when '
          'its <b>lower</b> 2SE bound clears the 52.38% break-even on at '
          'least 30 <b>clean</b> games. On this sample nothing can.</p>\n')
    _cl = [n for n in _ng if n['clean']]
    _dy = [n for n in _ng if not n['clean']]
    A('<p class="note"><b>Why the clean column is so much smaller than the '
      f'sample.</b> All {len(_ng)} graded night'
      + ('' if len(_ng) == 1 else 's') + ' sit in the table, but only '
      + f'{len(_cl)} carr' + ('ies' if len(_cl) == 1 else 'y')
      + ' a pre-tip snapshot, so the clean column holds '
      f'{sum(n["settled"] for n in _cl)} of the '
      f'{_prov["graded_games"]} graded games. The other '
      f'{sum(n["settled"] for n in _dy)} sit behind nights with no capture '
      'at all ('
      + esc(', '.join(n['date'] for n in _dy) or 'none')
      + '), and on those nights a leak-prone factor is not recorded '
      'wrongly &mdash; it is not recorded at all. '
      f'<b>Tonight&rsquo;s {len(ctx)} games were snapshotted pre-tip at '
      + esc(_prov['snaps'].get(date, '')[:16].replace('T', ' ') or 'NO '
            'SNAPSHOT YET -- tonight cannot grade clean')
      + '</b>, so they grade clean tomorrow.</p>\n'
      '<p class="note"><b>What &ldquo;clean&rdquo; means here, because it '
      'is not the obvious thing.</b> Grading is never the problem: every '
      'settled game is graded off its final score. The question is whether '
      'the FACTOR DIRECTION was read before tip, because the team-form '
      'columns are rewritten nightly. A leak-prone factor is counted only '
      'from the pre-tip capture, so its whole n is clean evidence by '
      'construction. The <code>late_stamped</code> figure on '
      '<code>factor_forward_slates</code> is a post-game recount of that '
      'rewrite and is NOT a cleanliness test &mdash; it read 0 on 12-09, a '
      'night that contributed nothing, and 43 on 12-08, which contributed '
      '13 factors on 43 games.</p>\n')
    # 2026-12-08: the multiple-testing point is the honest part of this
    # paragraph and it stays. The "45-24 (65.2%, z=+2.13, n=69)" cell it
    # ended on did not exist in the database and is removed.
    A('<p class="note"><b>And the honest size of the claim.</b> Thirty-one '
      'factors were tested. At 31 tests you expect roughly 1.5 to clear '
      '|z|&gt;2 by chance, so a single factor at |z| near 2 is what noise '
      'looks like on a board this wide. These columns also have no '
      'long-run baseline to check against, because they are rewritten '
      'after tip on any night without a pre-tip snapshot. <b>Every rate in '
      'the table above is a sample to watch, not a result to bet.</b></p>\n')

    A(f'<h2>NCAAB &mdash; all {len(ctx)} games</h2>\n')

    _acct = slate_accounting(date)
    if _acct:
        _board, _both, _priced = _acct
        _absent = _board - _both
        if _absent > 0 and _both == len(ctx):
            A(f'<p class="note"><b>That is the whole bettable board.</b> '
              f'ESPN lists {_board} games involving a Division I team '
              f'tonight, but only <b>{_both}</b> are D-I against D-I &mdash; '
              f'and those {_both} are exactly the {len(ctx)} here. The other '
              f'{_absent} are buy games against non-Division-I opponents, '
              f'which carry no line at any book: ESPN posts odds on '
              f'{_priced} of the {_board}, the same {_priced}. A short slate '
              f'in the holiday window is the calendar, not a gap in the '
              f'pull.</p>\n')
        else:
            A(f'<p class="note"><b>Slate accounting.</b> ESPN lists '
              f'{_board} games involving a Division I team tonight, of which '
              f'<b>{_both}</b> are D-I against D-I and {_priced} carry odds. '
              f'This page holds {len(ctx)}. Where that is short of {_both}, '
              f'the missing games are not yet priced &mdash; rebuild once '
              f'the books post.</p>\n')
    for c in ctx:
        A(game_card(c, forms, board.get(c['game_id']) or {},
                    r_hit, rw, rl, r_n, r_roi, moves.get(c['game_id'])))

    if others:
        A(f'<h2>The rest of the board &mdash; {len(others)} games</h2>\n')
        A('<p>No four-factor table for these: the stat block above is NCAAB '
          'shape. What is here is the market, our number and what the engine '
          'said.</p>\n')
        A('<div class="ogrid">\n')
        for sp, r in others:
            A(other_card(sp, r))
        A('</div>\n')

    A('<footer>\n<p>Built from ncaab_game_context (lines, factors, ratings, '
      'the engine pick), ncaab_game_results (every record and venue split, '
      'final scores only, strictly before '
      f'{date}), line_history (per-book prices, newest capture per book) and '
      'public_receipts (our record, at the prices we got). game_time_et '
      'stores UTC; tips shown ET. NCAAB close_spread is a home handicap. '
      'Nothing on this page is a recommendation.</p>\n</footer>\n')
    A('</div>\n</body>\n</html>\n')
    return ''.join(P)


def game_card(c, forms, bd, r_hit, rw, rl, r_n, r_roi, mv_obs=None) -> str:
    ht, at = c.get('home_team'), c.get('away_team')
    fh, fa = forms.get(ht, Form()), forms.get(at, Form())
    # ══ 2026-12-21 · FALL BACK TO THE OPEN, AND SAY THAT IS WHAT IT IS ════
    # `close_spread` fills DURING the day: measured today it was 0/46 at
    # 07:17 ET and 35/46 twenty minutes later. The 11 games still without
    # one all had `open_spread` (46/46 all morning), and this block gated
    # the whole market paragraph on the close alone -- so those games
    # rendered NO line and NO total at all, on a board whose entire job is
    # to show the number.
    #
    # Worse than the blank: `fav_home` below is derived from `cs`, so a
    # NULL close silently made EVERY such game read as away-favoured, and
    # `fav_name`/`dog_name` feed the "underdog"/"favourite" role labels
    # further down. A missing number was becoming a wrong claim.
    #
    # So prefer the close, fall back to the open, and label which one is
    # on screen -- the same rule as the engine-read block on 12-19: say it,
    # do not just omit it.
    _cs_close, _ct_close = f(c.get('close_spread')), f(c.get('close_total'))
    os_, ot = f(c.get('open_spread')), f(c.get('open_total'))
    cs = _cs_close if _cs_close is not None else os_
    ct = _ct_close if _ct_close is not None else ot
    _spread_is_open = _cs_close is None and os_ is not None
    _total_is_open = _ct_close is None and ot is not None
    fav_home = cs is not None and cs < 0
    fav_name, dog_name = (ht, at) if fav_home else (at, ht)
    L = []
    A = L.append

    A('  <article class="game">\n    <header>\n'
      f'      <span class="tip">{et_clock(c.get("game_time_et"))}</span>\n'
      f'      <h3>{esc(at)} <span class="at">at</span> {esc(ht)}</h3>\n')
    if c.get('is_neutral_site'):
        A('      <span class="neu">neutral site</span>\n')
    A('    </header>\n\n')

    # ---- the signal, from the two factors that survived three nights -----
    ftr_h, ftr_a = f(c.get('home_ftr_o')), f(c.get('away_ftr_o'))
    or_h, or_a = f(c.get('home_or_o')), f(c.get('away_or_o'))
    ft_pick = pick_side(ftr_a, ftr_h, 0.001)
    or_pick = pick_side(or_a, or_h, 0.001)
    ft_gap = None if None in (ftr_h, ftr_a) else abs(ftr_h - ftr_a)
    or_gap = None if None in (or_h, or_a) else abs(or_h - or_a)
    # == 2026-12-07 . A DIRECTION IS NOT A MARGIN ========================
    # The signal box agrees on DIRECTION at any gap, because that is how the
    # forward series measured these factors: gap(or_home, or_away), grade
    # the sign. But the stat table only crowns a team at a 3.0 rebounding
    # gap, so this page said "both surviving factors point at William &
    # Mary" on a rebounding gap of 0.3 while its own table left that row
    # blank -- and a hand card read off it filed that game as a two-factor
    # play. Both gaps now print, and an immaterial one is called out:
    # betting a 0.3 gap as though it were a 7.2 assumes no magnitude
    # gradient, and the one factor where we checked (turnover) had none --
    # 8-1 at a 0.03 gap and 8-1 at a 10.30 gap -- and was noise.
    if ft_pick and or_pick and ft_pick == or_pick:
        who = ht if ft_pick == 'H' else at
        is_dog = (who == dog_name)
        cls = 'hot' if is_dog else 'warm'
        if is_dog:
            lead = (f'<b>Both surviving factors point at {esc(who)}, and it '
                    f'is the underdog.</b>')
            # 2026-12-08: this quoted "45-24 (65.2%, z=+2.13, n=69)" and
            # "62.1% and 65.8%". None of it was reproducible from the DB,
            # and every night it rested on was contaminated. What the data
            # supports is a DIRECTION and no rate at all.
            tail = ('These are the two factors this page tracks because '
                    'they are the least priced into the closing line '
                    '&mdash; not because they have a proven hit rate. '
                    '<b>They do not have one yet.</b> The evidence table '
                    'below carries the live record and how much of it is '
                    'graded against a pre-tip snapshot.')
        else:
            lead = (f'Both surviving factors point at <b>{esc(who)}</b>, the '
                    f'favourite.')
            tail = ('Both point at the favourite. There is no clean forward '
                    'record separating the favourite and dog halves yet, so '
                    'read this as agreement and not as a rate.')
        thin = [n for n, g, t in (('free-throw rate', ft_gap, T_FTR),
                                  ('rebounding', or_gap, T_ORB))
                if g is not None and g < t]
        caveat = ''
        if thin:
            caveat = (' <b>Read this as one factor, not two:</b> '
                      + ' and '.join(thin)
                      + (' agrees' if len(thin) == 1 else ' agree')
                      + ' by a gap too small for the table below to call '
                        'that row, so that half is a direction, not a '
                        'margin.')
        A(f'    <div class="sig {cls}">{lead}{caveat} '
          f'<span class="gm">{tail} Free-throw gap {num(ft_gap)}, '
          f'rebounding gap {num(or_gap)}.</span></div>\n')
    elif ft_pick:
        who = ht if ft_pick == 'H' else at
        role = 'underdog' if who == dog_name else 'favourite'
        A(f'    <div class="sig cool">Free-throw rate alone points at '
          f'<b>{esc(who)}</b> ({role}). <span class="gm">Offensive '
          f'rebounding disagrees, so this is the weaker version of the '
          f'signal, and neither factor has a clean forward record yet. '
          f'Free-throw gap {num(ft_gap)}, rebounding gap {num(or_gap)} the '
          f'other way.</span></div>\n')
    else:
        A('    <div class="sig cool">Neither surviving factor separates '
          'these two. <span class="gm">No lean from the only part of this '
          'page with forward evidence behind it.</span></div>\n')

    # ---- what each team does better --------------------------------------
    claims = {'H': [], 'A': []}
    for lbl, a_v, h_v, th, hi in (
            ('is the better shooting team', c.get('away_efg_o'),
             c.get('home_efg_o'), T_EFG, True),
            ('defends the shot better', c.get('away_efg_d'),
             c.get('home_efg_d'), T_EFG, False),
            ('gets to the free-throw line more', c.get('away_ftr_o'),
             c.get('home_ftr_o'), T_FTR, True),
            ('takes better care of the ball', c.get('away_to_o'),
             c.get('home_to_o'), T_TOV, False),
            ('rebounds its own misses better', c.get('away_or_o'),
             c.get('home_or_o'), T_ORB, True),
            ('has the better offence', c.get('away_adj_oe'),
             c.get('home_adj_oe'), T_RATING, True),
            ('has played the tougher schedule', c.get('away_sos'),
             c.get('home_sos'), T_SOS, True)):
        s = pick_side(a_v, h_v, th, hi)
        if s:
            claims[s].append(lbl)
    def say(side, name):
        cl = claims[side][:3]
        if not cl:
            return ''
        return f'<b>{esc(name)}</b> ' + (
            ', '.join(cl[:-1]) + (' and ' if len(cl) > 1 else '') + cl[-1])
    parts = [p for p in (say('H', ht), say('A', at)) if p]
    if parts:
        A(f'    <p class="snap">{"; ".join(parts)}.</p>\n')

    # ---- the market -------------------------------------------------------
    mk = []
    if cs is not None:
        mk.append(f'<b>{esc(fav_name)} is favoured by {abs(cs):.1f}</b>'
                  + ('' if c.get('is_neutral_site') else
                     (' at home' if fav_home else ' on the road')))
        if mv_obs and mv_obs.get('n', 0) > 1:
            # The stored columns cannot answer this -- close_spread is a
            # copy of open_spread -- so the move comes from the per-book
            # captures, which is the only place it is actually recorded.
            _d = mv_obs['last'] - mv_obs['first']
            _rng = mv_obs['hi'] - mv_obs['lo']
            if abs(_d) < 1e-9 and _rng < 1e-9:
                mk.append(f'The number has held at {abs(mv_obs["last"]):.1f} '
                          f'across all {mv_obs["n"]} captures today')
            else:
                # A home handicap falling means the home side is laying
                # more, i.e. the money came in on the home team.
                _toward = ht if _d < 0 else at
                if abs(_d) < 1e-9:
                    mk.append(f'It has traded between '
                              f'{abs(mv_obs["lo"]):.1f} and '
                              f'{abs(mv_obs["hi"]):.1f} today and sits back '
                              f'at {abs(mv_obs["last"]):.1f}')
                else:
                    mk.append(f'It has moved {abs(_d):.1f} toward '
                              f'<b>{esc(_toward)}</b> today, from '
                              f'{abs(mv_obs["first"]):.1f} to '
                              f'{abs(mv_obs["last"]):.1f}'
                              + (f' (range {abs(mv_obs["lo"]):.1f}'
                                 f'&ndash;{abs(mv_obs["hi"]):.1f})'
                                 if _rng - abs(_d) > 0.4 else ''))
        elif _spread_is_open:
            # Do NOT say "the line has not moved" here. cs IS os_ only
            # because the close has not been captured for this game yet --
            # the line may well have moved and we cannot see it. Claiming
            # it is static would be inventing a fact out of a missing one.
            mk.append('<span class="gm">That is the OPENING number &mdash; '
                      'no closing price has been captured for this game '
                      'yet, so the move is unknown</span>')
        elif os_ is not None:
            mv = cs - os_
            if abs(mv) < 1e-9:
                mk.append(f'The line has not moved off {abs(cs):.1f}')
            else:
                toward = ht if mv < 0 else at
                mk.append(f'It opened at {abs(os_):.1f} and has moved '
                          f'{abs(mv):.1f} toward <b>{esc(toward)}</b>')
    if ct is not None:
        if _total_is_open:
            mk.append(f'Total opened {ct:.1f} <span class="gm">(open; no '
                      f'close captured yet)</span>')
        elif ot is not None and abs(ct - ot) > 1e-9:
            mk.append(f'Total is {ct:.1f}, '
                      f'{"up" if ct > ot else "down"} from {ot:.1f}')
        else:
            mk.append(f'Total is {ct:.1f}')
    if mk:
        # == 2026-12-07 . THESE NUMBERS GO STALE IN MINUTES ==============
        # An independent verifier run 29 minutes after a build found six
        # mismatches against the live DB -- Indiana ML 102 -> 105, Iowa
        # -122 -> -125, Penn -210 -> -205, Incarnate Word +1100 -> +1160,
        # VCU total 142.5 -> 141.5, Ole Miss total 156.5 -> 157.5. Nothing
        # was wrong with the build; the market moved. The best-number box
        # already carried a per-row age, but the line, total and moneyline
        # did not, so the page read as though they were current
        # ([[feedback_a_stale_line_beside_a_current_price]]).
        _cap = c.get('close_price_captured_at')
        _stamp = ''
        if _cap:
            try:
                _t = dt.datetime.fromisoformat(str(_cap).replace('Z', '+00:00'))
                _age = (dt.datetime.now(dt.timezone.utc)
                        - _t).total_seconds() / 60.0
                _et = _t - dt.timedelta(hours=5)
                _stamp = (f' <span class="gm">Line, total and moneyline as '
                          f'captured {_et.strftime("%H:%M")} ET, '
                          f'{_age:.0f} min ago'
                          + ('  &mdash; RECHECK BEFORE BETTING'
                             if _age >= 60 else '') + '.</span>')
            except (ValueError, AttributeError):
                _stamp = ''
        A(f'    <p class="mkt">{". ".join(mk)}.{_stamp}</p>\n')

    # ---- venue scoring ----------------------------------------------------
    a_rf, a_ra = mean(fa.a_for), mean(fa.a_ag)
    h_rf, h_ra = mean(fh.h_for), mean(fh.h_ag)
    if None not in (a_rf, a_ra, h_rf, h_ra):
        proj = (a_rf + h_ra) / 2.0 + (h_rf + a_ra) / 2.0
        v = (f'<b>{esc(at)} on the road</b> scores {a_rf:.1f} and allows '
             f'{a_ra:.1f}{gm(len(fa.a_for))}. <b>{esc(ht)} at home</b> '
             f'scores {h_rf:.1f} and allows {h_ra:.1f}{gm(len(fh.h_for))}.')
        if ct is not None:
            # ══ 2026-12-13 · THIS IS ARITHMETIC, NOT A SIGNAL ═══════════
            # Backtested walk-forward over the whole 2026-27 season (1,310
            # graded games; build_forms bounds on `d < before`, so replaying
            # it leaks nothing). It does not predict totals:
            #
            #   bias        +1.98 pts high, t=+4.00  (it over-projects)
            #   MAE          14.5  vs the CLOSING LINE's 12.9 on the same
            #                games -- it is 1.6 points WORSE than the number
            #                printed next to it
            #   engine proj  13.9 MAE (and -4.5 biased low)
            #
            # And the disagreement is not bettable. Betting the side it
            # points at went 50.6% at |gap|>=4 (n=814) against a 52.38%
            # break-even, and 43.9% (n=164) on the subset with a real venue
            # sample -- more games made it WORSE, which kills the "it only
            # needs more sample" defence. The OVER tilt is not the cause:
            # overs ran 49.54% (n=1,310), and the lift over blindly backing
            # the same side is +0.39pp when it says OVER and +0.57pp when it
            # says UNDER. Removing the +1.98 bias does not rescue it
            # (|gap|>=4 -> 51.76%). ~40 buckets tested; the only |z|>2
            # results were NEGATIVE (December 46.53%, n=505, z=-2.63).
            #
            # 2026-12-13 FOLLOW-UP, after Andy asked the better question --
            # is it INDICATIVE of actual results, not does it beat the line:
            # it IS. r=+0.350 against the actual total, R2=0.123, monotonic
            # across proj quintiles (Q1 136->140 actual, Q5 165->159), and
            # putting both teams together more than doubles the best single
            # split (home scoring alone r=+0.235, R2=0.055). So the earlier
            # "no game-level information" here was wrong: that was a claim
            # about beating the market, not about predicting scoring.
            #
            # The two real defects are scale and redundancy. Calibration
            # slope is 0.643 (se 0.046, t=-7.68 vs 1.0), so a 1-point gap is
            # worth 0.64 actual points and the stated gap is ~36% too wide --
            # which is why the number is now shrunk on the page. And the
            # partial correlation given the closing line is +0.041 (t=+1.46):
            # the market has it already. For reference the line itself is
            # r=+0.498 slope 0.974 (calibrated), and the engine's own
            # projected_total is r=+0.446 slope 1.337 (under-extended).
            #
            # The splits above are still worth showing -- they are what the
            # teams did. What had to go is the bare "N over", which read as
            # an edge. Pace is the missing term: combined
            # tempo correlates +0.394 with the actual total while this
            # formula ignores matchup pace entirely, and tempo correlates
            # -0.145 with its error. See B331.
            #
            # ══ 2027-01-01 · AND IT DOES NOT POINT AT A SIDE EITHER ═══════
            # Andy asked the obvious next question: when the blend is
            # GROSSLY off the line (>=10), does the favourite cover, does
            # the dog, or is there an over/under bias? Graded walk-forward
            # over THREE seasons -- 11,746 projections, 10,896 ATS-gradable
            # (pushes and pick'ems dropped). Validation: the replay
            # reproduces this page's printed sentence exactly (Fairfield/
            # Rider 12-31 -> 132 vs 138.5, "6 below"), and the favourite
            # cover base rate lands on 48.54%, matching the independently
            # measured season figure.
            #
            #   |gap|>=10  favourite covers  48.30%  n=1,555  z=-0.20
            #   |gap|>=10  OVER              51.05%  n=1,575  z=+0.81
            #   gap>=+10   dog covers        52.18%  n=1,125  z=+0.49
            #              -- that is break-even (52.38%) MINUS the juice
            #
            # Those are the v2 figures. v1 of the replay folded each game
            # into the running splits immediately, so a game late in a
            # date's ordering saw games played EARLIER THE SAME DAY, while
            # build_forms bounds on `d < before` with before = the slate
            # date and excludes the whole day. Fixing it moved 1.6% of
            # projections, 0.6% by >=1 point, and 0.1% across the >=10
            # boundary -- a real defect that changed no conclusion.
            # Two further things were checked rather than assumed: the doc
            # reads its line from ncaab_game_context (open_* fallback),
            # which exists only for 2026-27, and on the 2,223 games where
            # both stores carry a total it differs from
            # ncaab_game_results.close_total on 0.2% (mean -0.000, sd
            # 0.122), so results is a faithful proxy worth two extra
            # seasons; and close_spread really is a home handicap in all
            # three seasons (cs<=-10 -> home wins outright 93.3% n=3,056,
            # cs>=+10 -> 8.4% n=332), so the favourite/dog grade is not
            # inverted.
            #
            # 36 side cells at n>=30: ZERO reached |z|>=2, against 1.8
            # expected by chance. Continuous, which needs no bucketing:
            # gap -> favourite cover margin slope -0.028 pts/pt (t=-1.81),
            # and gap -> (actual total - line) r=+0.016 (t=+1.67). That
            # second one is NOT a contradiction of the r=+0.350 above: that
            # figure is proj vs the actual total in LEVELS, this is the gap
            # vs the line's RESIDUAL, and them differing is precisely the
            # "partial r=+0.04, the market has it already" result restated.
            #
            # The one cell that tempts you is THIS season alone: gap>=+10
            # -> dog 57.03% (n=263, z=+1.81). The prior two seasons were
            # 52.08% and 49.34%. It does not replicate; do not bet it.
            #
            # Why a big gap is mostly noise rather than a read: |gap|>=10
            # fires on 32.7% of games where a side has ONE venue game, and
            # on 8.5% where it has 11+. The magnitude of the miss is mostly
            # the thinness of the split, which is why the >=10 bucket is
            # 52.6% thin against 31.3% of the board. Everything above
            # weakens, not strengthens, under the sample gate.
            # Reproduce: _venue_side_backtest.py + _venue_side_an{,2,3}.py
            _gap = abs(proj - ct)
            v += (f' Put together, those splits average <b>{proj:.0f}</b> '
                  f'against a line of {ct:.1f}'
                  + (f' &mdash; {_gap:.0f} '
                     f'{"above" if proj > ct else "below"} it' if _gap >= 1
                     else '')
                  + '. <span class="gm">Indicative but mis-scaled: it does '
                    'track real scoring (r=+0.35 vs the actual total, and '
                    'monotonic across quintiles \u2014 combining both teams '
                    'more than doubles the information in either side alone), '
                    'but its calibration slope is 0.64, so its gaps are '
                    'about a third too wide \u2014 read this one as '
                    f'<b>{_gap * 0.64:.0f}</b>, not {_gap:.0f}. The closing '
                    'line already contains nearly all of it (partial r=+0.04), '
                    'so the gap is context, not an edge.</span>')
        if min(len(fa.a_for), len(fh.h_for)) <= 3:
            v += (' <span class="gm">Thin sample &mdash; one of these splits '
                  'is three games or fewer, so treat it lightly.</span>')
        A(f'    <p class="venue">{v}</p>\n')

    # ---- the stat table ---------------------------------------------------
    A('\n    <div class="cols">\n      <div class="statwrap">\n'
      '        <table class="st">\n'
      '          <thead><tr><th></th>\n'
      f'            <th>{esc(at)}<span class="q2">away</span></th>\n'
      f'            <th>{esc(ht)}<span class="q2">home</span></th>\n'
      '            <th>better</th></tr></thead>\n          <tbody>')

    def sec(t):
        return f'<tr class="sec"><td colspan="4">{t}</td></tr>'

    A(sec('SHOOTING'))
    for lbl, ak, hk, th, hi in (
            ('Its own shooting, eFG%', 'away_efg_o', 'home_efg_o', T_EFG, 1),
            ('What its defence allows, eFG%', 'away_efg_d', 'home_efg_d',
             T_EFG, 0)):
        s = pick_side(c.get(ak), c.get(hk), th, bool(hi))
        A(row(lbl, num(c.get(ak), 1, '%'), num(c.get(hk), 1, '%'), s,
              esc(ht if s == 'H' else at) if s else ''))

    A(sec('THE REST OF HOW THEY PLAY'))
    for lbl, ak, hk, th, hi in (
            ('Free throws drawn, per shot', 'away_ftr_o', 'home_ftr_o',
             T_FTR, 1),
            ('Turnovers given away', 'away_to_o', 'home_to_o', T_TOV, 0),
            ('Offensive rebounding', 'away_or_o', 'home_or_o', T_ORB, 1),
            ('Offence rating, points per 100', 'away_adj_oe', 'home_adj_oe',
             T_RATING, 1),
            ('Defence rating, lower is better', 'away_adj_de', 'home_adj_de',
             T_RATING, 0)):
        s = pick_side(c.get(ak), c.get(hk), th, bool(hi))
        A(row(lbl, num(c.get(ak)), num(c.get(hk)), s,
              esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(c.get('away_avg_ht_in'), c.get('home_avg_ht_in'), T_HT)
    A(row('Size, average height', num(c.get('away_avg_ht_in'), 1, '&quot;'),
          num(c.get('home_avg_ht_in'), 1, '&quot;'), s,
          esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(c.get('away_tempo'), c.get('home_tempo'), T_TEMPO)
    A(row('Pace, possessions per game', num(c.get('away_tempo')),
          num(c.get('home_tempo')), None,
          (esc(ht if s == 'H' else at) + ' wants it faster') if s else ''))

    A(sec('POINTS SCORED AND ALLOWED'))
    for lbl, av, ac, hv, hc in (
            ('Scored at home', mean(fa.h_for), len(fa.h_for),
             mean(fh.h_for), len(fh.h_for)),
            ('Allowed at home', mean(fa.h_ag), len(fa.h_ag),
             mean(fh.h_ag), len(fh.h_ag)),
            ('Scored on the road', mean(fa.a_for), len(fa.a_for),
             mean(fh.a_for), len(fh.a_for)),
            ('Allowed on the road', mean(fa.a_ag), len(fa.a_ag),
             mean(fh.a_ag), len(fh.a_ag))):
        A(f'<tr class="r tonight"><th>{lbl}</th>'
          f'<td class="">{num(av)}{gm(ac)}</td>'
          f'<td class="">{num(hv)}{gm(hc)}</td><td class="who"></td></tr>')
    for lbl, av, hv, hi in (('Scored, all games', mean(fa.all_for()),
                             mean(fh.all_for()), 1),
                            ('Allowed, all games', mean(fa.all_ag()),
                             mean(fh.all_ag()), 0)):
        s = pick_side(av, hv, T_PTS, bool(hi))
        A(row(lbl, num(av), num(hv), s, esc(ht if s == 'H' else at) if s
              else ''))

    A(sec('RECORDS AND SITUATIONS'))
    s = pick_side(pct(fa.w, fa.l), pct(fh.w, fh.l), T_PCT)
    A(row('Won-lost', f'{fa.w}-{fa.l}', f'{fh.w}-{fh.l}', s,
          esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(pct(fa.ats_w, fa.ats_l), pct(fh.ats_w, fh.ats_l), T_PCT)
    A(row('Against the spread, all games', f'{fa.ats_w}-{fa.ats_l}',
          f'{fh.ats_w}-{fh.ats_l}', s,
          esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(pct(fa.ats_a_w, fa.ats_a_l), pct(fh.ats_h_w, fh.ats_h_l),
                  T_PCT)
    A(row('Against the spread, in tonight&rsquo;s role',
          f'{fa.ats_a_w}-{fa.ats_a_l} <span class="gm">on the road</span>',
          f'{fh.ats_h_w}-{fh.ats_h_l} <span class="gm">at home</span>', s,
          esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(pct(fa.ov, fa.un), pct(fh.ov, fh.un), T_PCT)
    A(row('Overs and unders', f'{fa.ov}-{fa.un}', f'{fh.ov}-{fh.un}', s,
          esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(c.get('away_days_rest'), c.get('home_days_rest'), 1.0)
    A(row('Days rest', num(c.get('away_days_rest'), 0, ' days'),
          num(c.get('home_days_rest'), 0, ' days'), s,
          esc(ht if s == 'H' else at) if s else ''))
    s = pick_side(c.get('away_sos'), c.get('home_sos'), T_SOS)
    A(row('Schedule faced so far<span class="q2">rating &middot; rank of '
          '365</span>',
          num(c.get('away_sos'), 2) + rk(c.get('away_sos_rank')),
          num(c.get('home_sos'), 2) + rk(c.get('home_sos_rank')), s,
          esc(ht if s == 'H' else at) if s else ''))
    # SOR is REPORTED, never a side claim -- ncaab_factors.NOT_A_SIDE_CLAIM
    # lists it beside sos and tempo. A good resume is already in the closing
    # line, and no NCAAB input family scanned forward against ATS covers.
    s = pick_side(c.get('away_sor'), c.get('home_sor'), T_SOR)
    A(row('Resume quality, SoR<span class="q2">rating &middot; rank of '
          '365</span>',
          num(c.get('away_sor'), 2) + rk(c.get('away_sor_rank')),
          num(c.get('home_sor'), 2) + rk(c.get('home_sor_rank')), s,
          esc(ht if s == 'H' else at) if s else ''))
    A('</tbody>\n        </table>\n      </div>\n\n')

    # ---- the side column --------------------------------------------------
    A('      <div class="side">\n        <p class="cap">Best number, and '
      'where</p>\n')
    if bd:
        A('        <table class="bn"><tbody>')
        for lbl, key, signed in ((ht, ('spread', 'home'), True),
                                 (at, ('spread', 'away'), True),
                                 ('Over', ('total', 'over'), False),
                                 ('Under', ('total', 'under'), False)):
            e = bd.get(key)
            if not e or e.get('line') is None:
                continue
            ln = e['line']
            shown = (f'{ln:+.1f}' if signed else f'{ln:.1f}')
            px = e.get('price')
            pxs = f' at {px:+.0f}' if px is not None else ''
            note = ('<span class="gm">all '
                    f'{e["n_books"]} agree</span>' if not e.get('gain')
                    else f'<b class="gain">{e["gain"]:.1f} pt better than the '
                         f'worst book</b>')
            age = e.get('age_min')
            pill = ('<span class="ok-pill">fresh</span>'
                    if age is not None and age < 60 else
                    f'<span class="warn-pill">recheck &mdash; '
                    f'{age:.0f} min old</span>' if age is not None else '')
            A(f'<tr><th>{esc(lbl)}</th><td class="bl"><b>{shown}</b>{pxs}'
              f'</td><td>{esc(", ".join(e["books"]))}</td>'
              f'<td>{note}<br>{pill}</td></tr>')
        A('</tbody></table>\n')
    else:
        A('        <p class="onote">No per-book prices joined for this game '
          '&mdash; line_history had no row that resolved onto this fixture, '
          'so there is no best number to quote. The line above is the stored '
          'close.</p>\n')

    hml, aml = f(c.get('close_home_ml')), f(c.get('close_away_ml'))
    if hml is not None or aml is not None:
        A('\n        <p class="cap">Moneyline</p>\n'
          f'        <p class="ml">{esc(at)} {aml:+.0f} &nbsp;&middot;&nbsp; '
          f'{esc(ht)} {hml:+.0f}</p>\n' if None not in (hml, aml) else '')

    proj = f(c.get('projected_spread'))
    if proj is not None and cs is not None:
        ours_home = proj
        mkt_home = -cs
        diff = ours_home - mkt_home
        toward = ht if diff > 0 else at
        A('\n        <p class="cap">Our own number</p>\n'
          f'        <p class="ours">Our rating has <b>{esc(ht)} by '
          f'{ours_home:+.1f}</b>; the market says {mkt_home:+.1f}. That is '
          f'{abs(diff):.1f} points toward <b>{esc(toward)}</b>. '
          '<span class="gm">Worth knowing: that disagreement has gone 49.6% '
          'across 8,866 past games, so read it as colour, not a '
          'reason.</span></p>\n')

    pp = c.get('primary_play') or {}
    # 2026-12-19 · GATE ON A USABLE READ, NOT ON ONE OPTIONAL KEY.
    # This used to require pp['side']. ncaab_resolve_primary_play's two
    # TOTAL branches built their side for the label and never wrote the
    # key, so 17 of 34 total picks on the 12-19 board stored side=None
    # and this block dropped them -- the doc showed "no engine pick" on
    # 17 games whose read was sitting right there with a label, a line,
    # a tier and a conviction. The writer is fixed, but a reader that
    # blanks a whole section on one missing optional field is the part
    # that made it invisible, so it now renders whenever there is
    # something to render. label already falls back to side+type below.
    if isinstance(pp, dict) and (pp.get('side') or pp.get('label')):
        # The PICK's own tier, not the game's. Indiana @ Iowa carries
        # sweat_tier LIGHT_LEAN while primary_play was capped to COVERAGE
        # by _total_cap -- printing the game tier beside a capped pick
        # advertises a tier the gate already took away
        # ([[feedback_a_display_label_became_a_gating_tier]]).
        tier = esc(pp.get('tier') or c.get('sweat_tier') or '?')
        # ...and the PICK's own conviction, for the very same reason.
        conv = conviction_phrase(pp)
        label = pp.get('label') or f'{pp.get("side")} {pp.get("type") or ""}'
        A(f'        <p class="eng">Engine says <b>{esc(label)}</b> &mdash; '
          f'{tier}, {conv}. <span class="gm">Our NCAAB read '
          f'is {rw}-{rl} ({r_hit:.1f}%) on real prices at n={r_n}, '
          f'{r_roi:+.2f}% ROI &mdash; under the 52.4% you need, so it is not '
          f'a recommendation.</span></p>\n')
    else:
        # 2026-12-19 - SAY IT, DON'T JUST OMIT IT. A game the engine
        # declined used to render nothing here, so the doc read as 83
        # games of which some mysteriously lacked a read -- the reader
        # cannot tell "engine passed" from "the section broke", which is
        # exactly the confusion that hid the side=None bug above. The
        # other-sports block below has always said this out loud; this
        # is parity with it.
        A('        <p class="eng"><span class="gm">No engine read on this '
          'game &mdash; the engine declined to publish one. That is a '
          'pass, not a missing value.</span></p>\n')

    # ══ 2026-12-08 · MONEY FLOW. Andy: "why isnt money flwo on the doc?" ══
    # It was never rendered here at all, though the data has been stored all
    # along in ncaab_game_context.oddscrowd_snapshot (35 of 43 games
    # tonight), and the factor series had never measured it either because
    # its reader looked for a `flow` column that does not exist.
    #
    # Shown as INFORMATION, not as an edge, and deliberately without a hit
    # rate. The one time money flow was reported as +7.55% on NCAAB sides,
    # that number came from captures taken AFTER tip; pooled over 2,296
    # games it is a coin flip ([[feedback_the_collapse_is_not_the_table]]).
    # So the capture time is printed next to it, because roughly half of all
    # stored NCAAB splits captures land after the game has started and a
    # post-tip split is a result, not a signal
    # ([[feedback_game_time_et_stores_utc]]).
    _oc = c.get('oddscrowd_snapshot')
    if isinstance(_oc, str):
        try:
            _oc = json.loads(_oc)
        except (ValueError, TypeError):
            _oc = None
    if isinstance(_oc, dict):
        _mkt_names = (('rl', 'spread'), ('total', 'total'), ('ml', 'ML'))
        _bits = []
        for _k, _lbl in _mkt_names:
            _s = _oc.get(_k)
            if not isinstance(_s, dict):
                continue
            _mn, _bt = f(_s.get('money')), f(_s.get('bets'))
            _pk = str(_s.get('pick') or '').upper()
            if _mn is None and _bt is None:
                continue
            _who = _pk
            if _pk == 'HOME':
                _who = ht
            elif _pk == 'AWAY':
                _who = at
            elif _pk in ('OVER', 'UNDER'):
                _who = _pk.title()
            _p = [f'<b>{esc(_lbl)}</b>']
            if _who:
                _p.append(f'money on {esc(_who)}')
            if _mn is not None:
                _p.append(f'{_mn:.0f}% of handle')
            if _bt is not None:
                _p.append(f'{_bt:.0f}% of tickets')
            _dv = f(_s.get('div'))
            if _dv is not None:
                # handle minus tickets: positive = money is heavier than the
                # ticket count, which is the only part anyone calls "sharp".
                _p.append(f'divergence {_dv:+.0f}')
            _bits.append(' &middot; '.join(_p))
        if _bits:
            _pa = ts(_oc.get('pulled_at'))
            _tip = ts(c.get('game_time_et'))
            # game_time_et STORES UTC -- compare raw, never after an offset.
            _late = (_pa and _tip and _pa >= _tip)
            _when = ''
            if _pa:
                _when = (f' <span class="gm">Captured '
                         f'{_pa.strftime("%H:%M")} UTC')
                if _late:
                    _when += (' &mdash; <b>AFTER tip, so this is a result '
                              'and not a signal</b>')
                _when += '.</span>'
            A('        <p class="flow">Money flow: '
              + '. '.join(_bits) + '.' + _when
              + ' <span class="gm">Shown because it is the least '
                'line-correlated thing on this page, not because it has a '
                'measured edge &mdash; it has never been graded here. The '
                'factor series starts recording it tonight.</span></p>\n')
    A('      </div>\n    </div>\n  </article>\n')
    return ''.join(L)


def other_card(sp, r) -> str:
    ht, at = r.get('home_team'), r.get('away_team')
    cs = f(r.get('close_spread'))
    ct = f(r.get('close_total'))
    hml, aml = f(r.get('close_home_ml')), f(r.get('home_ml_close'))
    if hml is None:
        hml = aml
    aml = f(r.get('close_away_ml')) or f(r.get('away_ml_close'))
    pp = r.get('primary_play') or {}
    # the PICK's tier, as in game_card -- never the game's
    tier = (pp.get('tier') if isinstance(pp, dict) else None) \
        or r.get('sweat_tier')
    good = ' good' if isinstance(pp, dict) and pp.get('side') and \
        str(tier or '').upper() in ('PRIME', 'STRONG') else ''
    L = [f'  <div class="ogame{good}">\n    <header>\n'
         f'      <span class="sp">{esc(sp)}</span>\n'
         f'      <h4>{esc(at)} <span class="at">at</span> {esc(ht)}</h4>\n'
         '    </header>\n']
    bits = []
    if cs is not None:
        fav = ht if cs < 0 else at
        bits.append(f'<b>{esc(fav)} {-abs(cs):+.1f}</b>')
    if ct is not None:
        bits.append(f'total <b>{ct:.1f}</b>')
    if None not in (hml, aml):
        bits.append(f'ML {aml:+.0f} / {hml:+.0f}')
    if bits:
        L.append(f'    <p class="oline">{" &middot; ".join(bits)}</p>\n')
    # Same widened gate as the main block above, same reason.
    if isinstance(pp, dict) and (pp.get('side') or pp.get('label')):
        label = pp.get('label') or f'{pp.get("side")} {pp.get("type") or ""}'
        L.append(f'    <p class="opick">Engine: <b>{esc(label)}</b> '
                 f'&mdash; {esc(tier or "?")}, '
                 f'{conviction_phrase(pp)}</p>\n')
    else:
        L.append('    <p class="onote">No engine pick on this game.</p>\n')
    L.append('  </div>\n')
    return ''.join(L)


# ══ 2026-12-14 · THE TEMPLATE MOVED OUT, SO EVERY SPORT CAN USE IT ══
# This was a 200-line CSS_HEAD string living only in the NCAAB
# builder, which is why the NBA, NFL and NHL boards shipped looking
# like a different product. It is now factor_doc_template, imported
# by all four. The CSS moved VERBATIM: the check that the extraction
# was faithful is that this page's <head> is byte-identical to what
# it emitted before, which was verified on the 12-14 doc.
CSS_HEAD = _tpl.css_head('Game-By-Game Snapshot', _tpl.NCAAB_SEARCH)


# ══════════════════════════════════════════════════════════════════════
def self_test() -> int:
    c = []

    # game_time_et stores UTC; ET display subtracts 5h
    c.append((et_clock('2026-12-08T00:00:00+00:00') == '7:00pm',
              f'a midnight-UTC tip shows as 7:00pm ET '
              f'({et_clock("2026-12-08T00:00:00+00:00")})'))
    c.append((et_clock('2026-12-08T02:00:00+00:00') == '9:00pm',
              'a 02:00 UTC tip shows as 9:00pm ET'))
    c.append((et_clock(None) == '', 'a missing tip renders empty, not a crash'))

    # NCAAB close_spread is a HOME HANDICAP
    c.append((spread_cover(80, 70, -5.5) == 'H',
              'home -5.5 winning by 10 covers'))
    c.append((spread_cover(80, 78, -5.5) == 'A',
              'home -5.5 winning by 2 does NOT cover'))
    c.append((spread_cover(75, 80, 7.5) == 'H',
              'home +7.5 losing by 5 covers'))
    c.append((spread_cover(80, 70, -10.0) == 'P', 'an exact margin is a push'))
    c.append((spread_cover(80, None, -5.5) is None,
              'a missing score is None, not a loss'))

    # the "better" call must stay blank inside the threshold
    c.append((pick_side(50.0, 51.0, T_EFG) is None,
              'a 1.0pp eFG gap crowns nobody (threshold 2.0)'))
    c.append((pick_side(50.0, 53.0, T_EFG) == 'H',
              'a 3.0pp eFG gap goes to the home team'))
    c.append((pick_side(100.0, 104.0, T_RATING, False) == 'A',
              'on a lower-is-better row the SMALLER number wins'))
    c.append((pick_side(None, 53.0, T_EFG) is None,
              'a missing value crowns nobody'))

    # form is rebuilt only from games strictly before the date
    res = [
        {'game_date': '2026-12-01', 'home_team': 'A', 'away_team': 'B',
         'home_score': 80, 'away_score': 70, 'close_spread': -5.5,
         'close_total': 140, 'total_points': 150},
        {'game_date': '2026-12-07', 'home_team': 'A', 'away_team': 'C',
         'home_score': 99, 'away_score': 60, 'close_spread': -20,
         'close_total': 140, 'total_points': 159},
    ]
    res.append({'game_date': '2025-12-01', 'season': '2025-26',
                'home_team': 'A', 'away_team': 'D', 'home_score': 1,
                'away_score': 99, 'close_spread': -5.5,
                'close_total': 140, 'total_points': 100})
    for _r in res[:2]:
        _r['season'] = '2026-27'
    # a non-D-I exhibition must not count toward anything
    res.append({'game_date': '2026-11-09', 'season': '2026-27',
                'home_team': 'A', 'away_team': 'Cheyney (PA) Wolves',
                'home_score': 90, 'away_score': 53, 'close_spread': None,
                'close_total': None, 'total_points': 143})
    # a REAL D-I game with no stored line must still count
    res.append({'game_date': '2026-11-10', 'season': '2026-27',
                'home_team': 'E', 'away_team': 'A', 'home_score': 88,
                'away_score': 54, 'close_spread': None,
                'close_total': None, 'total_points': 142})
    res.append({'game_date': '2026-11-11', 'season': '2026-27',
                'home_team': 'E', 'away_team': 'B', 'home_score': 70,
                'away_score': 60, 'close_spread': -3.5,
                'close_total': 130, 'total_points': 130})
    _di = di_teams(res, '2026-27')
    c.append(('Cheyney (PA) Wolves' not in _di,
              'a team with no lined game anywhere is not D-I'))
    c.append(({'A', 'B', 'E'} <= _di,
              'a team with at least one lined game IS D-I'))
    fmx = build_forms(res, '2026-12-07', '2026-27', _di)
    c.append((fmx['A'].w == 1 and fmx['A'].l == 1,
              f'the D-II exhibition win is dropped and the real no-line '
              f'loss is kept ({fmx["A"].w}-{fmx["A"].l})'))
    c.append((90.0 not in fmx['A'].h_for,
              'and the exhibition does not enter the home scoring split '
              '-- this is what read Coppin St. 90.0 on 1 gm'))
    fm = build_forms(res, '2026-12-07', '2026-27')
    c.append((fm['A'].w == 2,
              'WITHOUT the filter the exhibition still counts, which is '
              'the bug this pins'))
    fm = build_forms(res, '2026-12-07', '2026-27', _di)
    fa_ = fm['A']
    c.append((fa_.w == 1 and fa_.l == 1,
              f'only games before the date count: the 12-07 game is out, '
              f'the 12-01 win and the 11-10 real no-line loss are in '
              f'({fa_.w}-{fa_.l})'))
    c.append((mean(fa_.h_for) == 80.0,
              f'and toward the home scoring split ({mean(fa_.h_for)})'))
    c.append((fa_.ats_w == 1 and fa_.ats_h_w == 1,
              'the cover lands in both the all and the venue ATS line'))
    c.append((fa_.ov == 1 and fa_.un == 0, 'and 150 over 140 is an over'))
    c.append(('C' not in fm or fm['C'].w + fm['C'].l == 0,
              "tonight's opponent gets no record from tonight"))
    c.append(('D' not in fm or fm['D'].w + fm['D'].l == 0,
              'LAST season is excluded -- without the season filter '
              'Iowa read 45 home games and 45-27'))
    c.append((99.0 not in fa_.h_ag,
              "and last season's 1-99 home loss is nowhere in the splits"))

    # best_board: latest per book, best per side, the gain, the flip
    rows = [
        {'market': 'spread', 'side': 'home', 'book': 'bm', 'line': -7.5,
         'price': -110, 'captured_at': '2026-12-07T10:00:00Z'},
        {'market': 'spread', 'side': 'home', 'book': 'bm', 'line': -6.5,
         'price': -110, 'captured_at': '2026-12-07T12:00:00Z'},
        {'market': 'spread', 'side': 'home', 'book': 'dk', 'line': -7.5,
         'price': -105, 'captured_at': '2026-12-07T12:00:00Z'},
        {'market': 'total', 'side': 'over', 'book': 'bm', 'line': 140.5,
         'price': -110, 'captured_at': '2026-12-07T12:00:00Z'},
        {'market': 'total', 'side': 'over', 'book': 'dk', 'line': 139.5,
         'price': -115, 'captured_at': '2026-12-07T12:00:00Z'},
    ]
    now = dt.datetime(2026, 12, 7, 12, 30, tzinfo=dt.timezone.utc)
    b = best_board(rows, False, now)
    sp = b[('spread', 'home')]
    c.append((sp['line'] == -6.5 and sp['books'] == ['bm'],
              f'the newest capture per book wins, so -6.5 beats the stale '
              f'-7.5 ({sp["line"]} {sp["books"]})'))
    c.append((abs(sp['gain'] - 1.0) < 1e-9,
              f'and the gain over the worst book is 1.0 pt ({sp["gain"]})'))
    ov = b[('total', 'over')]
    c.append((ov['line'] == 139.5,
              f'the LOWER total is the better over ({ov["line"]})'))
    c.append((abs(ov['age_min'] - 30.0) < 1e-6,
              f'freshness is measured in minutes ({ov["age_min"]})'))
    # 2026-12-30: the pill must age the SHOWN quote, not the group. Here the
    # best number is the stale book's, and a rival refreshed a minute ago.
    lag = [
        {'market': 'spread', 'side': 'home', 'book': 'hr', 'line': -6.5,
         'price': -110, 'captured_at': '2026-12-07T02:00:00Z'},
        {'market': 'spread', 'side': 'home', 'book': 'dk', 'line': -7.5,
         'price': -110, 'captured_at': '2026-12-07T12:29:00Z'},
    ]
    lb = best_board(lag, False, now)[('spread', 'home')]
    c.append((lb['books'] == ['hr'],
              f'the stale book still owns the best number ({lb["books"]})'))
    c.append((abs(lb['age_min'] - 630.0) < 1e-6,
              f'and it is aged at ITS OWN capture, not the group\'s 1 min '
              f'({lb["age_min"]})'))
    bf = best_board(rows, True, now)
    c.append((bf[('spread', 'away')]['line'] == -6.5
              and ('spread', 'home') not in bf,
              'a FLIPPED match swaps the spread sides'))
    c.append((bf[('total', 'over')]['line'] == 139.5,
              'and never swaps over/under'))

    # 2026-12-31: conviction belongs to the PICK, not to the game. The
    # PASS/0 shape is the real 12-30 Toronto row that rendered as 73.
    c.append((pick_conviction({'label': 'Toronto Raptors -7.5',
                               'tier': 'PASS', 'conviction': 0}) == 0,
              'a PASS pick at conviction 0 keeps its 0'))
    c.append((conviction_phrase({'label': 'x', 'conviction': 50})
              == 'conviction 50',
              'a capped pick prints its own conviction'))
    # The resolver POPS conviction on an unpriced pick on purpose. Falling
    # back to the game score here is the `|| 55` bug; saying "not scored"
    # is the contract test_unscored_read_is_not_a_pass.py pins.
    c.append((pick_conviction({'label': 'x', 'tier': 'COVERAGE'}) is None,
              'an unpriced pick has NO conviction, not the game score'))
    c.append((conviction_phrase({'label': 'x', 'tier': 'COVERAGE'})
              == 'conviction not scored',
              'and it renders as "not scored", not as a number'))
    c.append((conviction_phrase({'label': 'x', 'conviction': 0})
              == 'conviction 0',
              'a real 0 is still printed -- falsy is not missing'))
    c.append((pick_conviction(None) is None,
              'a missing pick dict does not raise'))

    bad = [m for ok, m in c if not ok]
    for ok, m in c:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(c) - len(bad)}/{len(c)} self-test checks pass')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='YYYY-MM-DD (default ET today)')
    ap.add_argument('--out', default='game_snapshot.html')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    date = a.date or (dt.datetime.now(dt.timezone.utc)
                      - dt.timedelta(hours=5)).strftime('%Y-%m-%d')
    print(f'=== game-by-game snapshot · NCAAB · {date} ===')
    return build(date, Path(a.out))


if __name__ == '__main__':
    raise SystemExit(main())
