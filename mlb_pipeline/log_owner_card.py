#!/usr/bin/env python3
"""Publish Andy's own factor card to the record, with his tiers, pre-tip only.

Andy, 2026-12-07, after I kept three of his plays off the Sweat Card and
talked him out of a fourth -- all of which won:
"I want to ensure we are maintaining all data and evidence from these factor
cards and my interpretations so we can continue to monitor and improve."

== WHY THIS EXISTS ======================================================
His card went 14-6 on 12-06 and 7-0 on 12-07 (one game pending), pooled
21-6 / +47.37% ROI / 2SE 30.93% -- the first thing measured in this repo
that clears its own noise band on plays selected and priced in advance.
Most of those plays have NO receipt, because I filtered them out on a
threshold of my own invention and by the time it was settled the games were
final. A play without a receipt cannot be graded, so that record exists only
in chat.

That cannot happen again, so this tool exists and has exactly one job:
take the owner's declared plays, VERIFY each one against the DB, and write
it to public_receipts under his tier.

== WHAT IT REFUSES =====================================================
  * A game that has already started. A receipt created after tip is a
    backdated pick, and no amount of being right makes it evidence. This is
    the only hard refusal and --force does not override it.
  * A fixture that does not resolve to exactly one game on that date.
  * A line that is not the one on offer: the stated line must match the
    stored close, or a real per-book line in line_history, within 0.5.
  * A price outside -300..+150 (the standing band), unless --allow-price.
  * A duplicate (same game, market, side) already on the surface.

It does NOT second-guess the pick. My job is to prove the tuple is real and
takeable and to say what the risk is; it is not to veto his play on a
threshold I have not measured. The one I did use -- both factor gaps >= 3.0
-- turned out to select the WORSE half: thin-gap dogs ran 20-12 (62.5%)
against 12-17 (41.4%) for wide-gap dogs on 309 clean rows.

Usage:
    python log_owner_card.py --self-test
    python log_owner_card.py --card card.json --dry-run
    python log_owner_card.py --card card.json --apply

card.json:
    {"date": "2026-12-08",
     "plays": [{"tier": "T1", "team": "Indiana", "opp": "Iowa",
                "market": "spread", "line": 1.5, "price": -105,
                "books": ["betmgm", "hardrockbet"],
                "why": "FT gap 8.9, OREB 43.2 vs 35.9, dog"}]}
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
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
HW = {**H, 'Content-Type': 'application/json',
      'Prefer': 'return=representation'}

CTX = {'NCAAB': 'ncaab_game_context', 'NBA': 'nba_game_context',
       'NHL': 'nhl_game_context', 'NFL': 'nfl_game_context',
       'NCAAF': 'ncaaf_game_context'}
# 2026-12-23: NCAAF pointed at 'game_time_et', which does NOT exist on
# ncaaf_game_context (selecting it 400s with 42703). Every NCAAF play was
# refused "no start time on the context row -- cannot prove pre-tip", so the
# gate was not protecting anything, it was just blocking the sport -- the same
# shape as the NFL entry below it. ncaaf_game_context carries kickoff_utc
# directly, and fetch_day already selects '*', so naming it is the whole fix.
START_COL = {'NCAAB': 'game_time_et', 'NFL': 'game_time_et',
             'NCAAF': 'kickoff_utc', 'NBA': 'commence_time_utc',
             'NHL': 'commence_time'}
PRICE_MIN, PRICE_MAX = -300.0, 150.0
LINE_TOL = 0.5


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def iso(s):
    try:
        t = dt.datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (ValueError, AttributeError, TypeError):
        return None
    return t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t


def side_of(ctx, team):
    """'HOME' | 'AWAY' | None for the team as this context row names it."""
    if str(ctx.get('home_team') or '') == team:
        return 'HOME'
    if str(ctx.get('away_team') or '') == team:
        return 'AWAY'
    return None


# ══ 2026-12-13 · FOOTBALL SIGNS close_spread THE OTHER WAY ════════════
# NCAAB/NBA/NHL store close_spread as a HOME HANDICAP: negative means the
# home team is favoured, so the home side's line IS close_spread.
# NFL/NCAAF store the OPPOSITE: POSITIVE means the home team is favoured.
# Measured 12-13 on all four of Andy's NFL plays -- every one was refused
# with the stored close inverted by exactly this flip:
#     ATL @ CLE  close +3.0   -> CLE -3     (refused as "neither +3.0")
#     KC  @ CIN  close -2.5   -> KC  -2.5   (refused as "neither +2.5")
#     TEN @ DET  close +9.5   -> TEN +9.5   (refused as "neither -9.5")
# So the logger could never verify an NFL or NCAAF spread: the sign test
# rejected the correct line 100% of the time and would have ACCEPTED the
# wrong side at the same number. [[feedback_football_and_the_rest_name_columns_differently]]
#
# ══ 2026-12-28 · NCAAF WAS IN THE WRONG SET ═══════════════════════════
# The block above is right about NFL and was WRONG about NCAAF. Its
# evidence was four NFL plays; NCAAF was added alongside because it "names
# every column the NFL way". Measured on the agreement between
# close_spread's sign and which side the moneyline makes favourite:
#
#     NFL     n=  311    0.6% home-handicap  -> POSITIVE = home favoured
#     NCAAF   n=  926   99.5% home-handicap  -> NEGATIVE = home favoured
#     NCAAB   n= 1949   99.2% home-handicap
#     NBA     n=  480   99.4% home-handicap
#     NHL     n=  619   98.1% home-handicap
#
# NFL is the lone exception ([[feedback_ncaaf_signs_the_spread_like_ncaab]]).
# With NCAAF in FAV_POSITIVE_SPORTS, expected_line returned the NEGATION of
# the real line for every NCAAF spread, which is worse than it sounds in
# both directions: a correct play could only ever pass on `near_book`, and
# a play on the WRONG SIDE at the same number would pass `near_close` --
# precisely the failure the NFL fix above was written to stop. On 12-28
# Andy's Army -6.5 verified only because a book was posting -6.5; the
# stored close said +5.5 for that side.
HOME_HANDICAP_SPORTS = frozenset({'NCAAB', 'NBA', 'NHL', 'NCAAF'})
FAV_POSITIVE_SPORTS = frozenset({'NFL'})


def expected_line(ctx, side, market, sport='NCAAB'):
    """The stored close for that side, in the side's own sign.

    NCAAB/NBA/NHL close_spread is a HOME HANDICAP; NFL/NCAAF close_spread
    is POSITIVE when the home team is favoured. See the block above.
    """
    sport = str(sport or 'NCAAB').upper()
    if market == 'spread':
        cs = f(ctx.get('close_spread'))
        if cs is None:
            return None
        if sport in FAV_POSITIVE_SPORTS:
            cs = -cs            # into a home handicap
        elif sport not in HOME_HANDICAP_SPORTS:
            return None         # unknown convention -> refuse, never guess
        return cs if side == 'HOME' else -cs
    if market == 'total':
        return f(ctx.get('close_total'))
    return None


def _odds_int(v):
    """American odds as an int, or None. public_receipts.pick_odds is int."""
    x = f(v)
    return None if x is None else int(round(x))


def verify(play, ctx_rows, book_lines, now):
    """-> (ok, side, reasons). Never writes. Never raises."""
    bad = []
    team = str(play.get('team') or '').strip()
    opp = str(play.get('opp') or '').strip()
    market = str(play.get('market') or 'spread').lower()
    line = f(play.get('line'))
    price = f(play.get('price'))

    hits = [c for c in ctx_rows
            if {str(c.get('home_team')), str(c.get('away_team'))} == {team, opp}]
    if len(hits) != 1:
        return False, None, [f'fixture matched {len(hits)} games on that date '
                             f'({team} vs {opp}) -- never guessed at']
    c = hits[0]
    side = side_of(c, team)
    if side is None:
        return False, None, [f'{team} is not a participant in the matched row']

    # the ONE hard refusal
    st = iso(c.get(START_COL.get(str(play.get('sport') or 'NCAAB').upper(),
                                 'game_time_et')))
    if st is None:
        bad.append('no start time on the context row -- cannot prove pre-tip')
    elif now >= st:
        bad.append(f'GAME HAS STARTED ({st.isoformat()[:16]}Z) -- a receipt '
                   f'now would be a backdated pick')

    if price is None:
        bad.append('no price given')
    elif not (PRICE_MIN <= price <= PRICE_MAX):
        bad.append(f'price {price:+.0f} is outside the {PRICE_MIN:+.0f}..'
                   f'{PRICE_MAX:+.0f} band')

    if market == 'total' and str(play.get('direction') or '').upper() \
            not in ('OVER', 'UNDER'):
        bad.append("a total play must declare direction OVER or UNDER -- "
                   "the market is not the side")
    if line is None and market in ('spread', 'total'):
        bad.append('no line given')
    elif market in ('spread', 'total'):
        exp = expected_line(c, side, market, play.get('sport') or 'NCAAB')
        # ══ 2026-12-28 · A TOTAL'S BOOK LINES ARE KEYED over/under ═══════
        # `side` here is HOME/AWAY, which is the right frame for a spread
        # and the WRONG one for a total: line_history stores a total's
        # sides as 'over'/'under', so this lookup returned [] on every
        # total and the play could only pass on `near_close`. With the
        # stored close a point stale that is an automatic refusal of a
        # real, takeable number -- and the same bug would ACCEPT a total
        # whose price moved as long as the close had not
        # ([[feedback_a_label_is_not_a_market]]).
        want = (str(play.get('direction') or '').lower()
                if market == 'total' else side.lower())
        offered = [bl for bl in book_lines.get(str(c.get('game_id')), [])
                   if bl[0] == market and bl[1] == want]
        near_close = exp is not None and abs(line - exp) <= LINE_TOL
        near_book = any(abs(line - bl[2]) <= 1e-9 for bl in offered)
        if not (near_close or near_book):
            bad.append(f'line {line:+.1f} matches neither the stored close '
                       f'({exp if exp is None else format(exp, "+.1f")}) nor '
                       f'any per-book line '
                       f'({sorted({bl[2] for bl in offered}) or "none found"})')
    return (not bad), side, bad


def fetch_day(sport, date):
    ctx = requests.get(f'{SB}/rest/v1/{CTX[sport]}', headers=H, timeout=180,
                       params={'select': '*', 'game_date': f'eq.{date}',
                               'limit': '400'}).json()
    if not isinstance(ctx, list):
        raise SystemExit(f'context read failed: {str(ctx)[:160]}')

    # ══ 2026-12-13 · NFL KICKOFF LIVES IN A DIFFERENT TABLE ═══════════
    # START_COL maps NFL -> 'game_time_et', but nfl_game_context HAS NO
    # SUCH COLUMN (confirmed 12-13: selecting it 400s). So every NFL play
    # was refused "no start time on the context row -- cannot prove
    # pre-tip" -- the pre-tip gate could never pass, which means it was
    # not protecting anything, it was just blocking the sport.
    #
    # nfl_game_results.gametime IS the kickoff, present pre-game while
    # scores are still NULL (12-13: 13 rows, all four of Andy's games at
    # 2026-12-13T18:00:00Z). Attach it under the name START_COL expects
    # so the gate does REAL work instead of failing open or shut.
    if sport == 'NFL':
        try:
            res = requests.get(
                f'{SB}/rest/v1/nfl_game_results', headers=H, timeout=120,
                params={'select': 'game_date,gametime,home_team,away_team',
                        'game_date': f'eq.{date}', 'limit': '400'}).json()
            kick = {(str(r.get('away_team')), str(r.get('home_team'))):
                    r.get('gametime')
                    for r in (res if isinstance(res, list) else [])}
            hit = 0
            for c in ctx:
                k = kick.get((str(c.get('away_team')), str(c.get('home_team'))))
                if k and not c.get('game_time_et'):
                    c['game_time_et'] = k
                    hit += 1
            print(f'  NFL kickoffs joined from nfl_game_results: '
                  f'{hit}/{len(ctx)}')
        except Exception as e:                             # noqa: BLE001
            # Leave the gate to refuse rather than inventing a time.
            print(f'  WARN: NFL kickoff join failed ({e}) -- '
                  f'plays will refuse on "no start time"')
    return ctx


def fetch_books(sport, date, ctx_rows):
    """{context game_id: [(market, side, line, price, book)]}.

    == 2026-12-23 . THIS RETURNED {} FOR EVERY SPORT BUT NCAAB ============
    The body opened with `if sport != 'NCAAB': return out`, because the only
    way it knew to match a line_history row to a game was to parse the
    `matchup` string and run it through ncaab_team_resolver. So on NBA,
    NCAAF, NFL and NHL it reported "per-book lines on 0 game(s)" and the
    line check could only ever pass against the stored close -- any play
    taken at a real book number that differed from the close by more than
    LINE_TOL was REFUSED as if the price did not exist.

    Measured today: Sacramento +8 (live at williamhill_us, 24 spread
    captures on the game) and New Mexico +4 (live at lowvig) were both
    refused against closes of +6.5 and +3.5, while `line_history.game_id`
    held '401910185' and 'ncaaf_20261223_Liberty_New Mexico' -- byte-equal
    to the context game_id. The bridge was already on the row.

    Why the text parse fails where the id does not: `matchup` carries
    mascots and long city names -- 'Golden State Warriors @ Los Angeles
    Clippers' against a context 'LA Clippers' (the documented LA-vs-Los
    Angeles collision), and 'Liberty Flames @ New Mexico Lobos' against
    'Liberty' / 'New Mexico'.

    So the join is on game_id for every sport, with the NCAAB resolver kept
    only as a fallback for rows whose game_id does not match a context row.
    Orientation still has to be decided per row, because line_history's
    `side` is relative to ITS OWN matchup: it is read by testing which half
    of the matchup string contains the context's away team.
    """
    out: dict = {}
    ctx_by_gid = {str(c.get('game_id')): (str(c.get('away_team') or ''),
                                          str(c.get('home_team') or ''))
                  for c in ctx_rows if c.get('game_id')}

    _parse_matchup = None
    resolve = None
    try:
        from write_context_spread_juice import _parse_matchup as _pm
        _parse_matchup = _pm
    except Exception:                                      # noqa: BLE001
        pass
    try:
        from ncaab_team_resolver import resolve as _r
        resolve = _r
    except Exception:                                      # noqa: BLE001
        pass

    # name index: NCAAB only, and only as a fallback for unmatched ids
    idx = {}
    if resolve is not None and sport == 'NCAAB':
        for c in ctx_rows:
            a, h = resolve(c.get('away_team')), resolve(c.get('home_team'))
            if a and h:
                idx.setdefault((a, h), (c['game_id'], False))
        for c in ctx_rows:
            a, h = resolve(c.get('away_team')), resolve(c.get('home_team'))
            if a and h:
                idx.setdefault((h, a), (c['game_id'], True))

    rows, last = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/line_history', headers=H, timeout=180,
                         params={'select': 'id,game_id,matchup,market,side,'
                                           'line,price,book,captured_at',
                                 'sport': f'eq.{sport}',
                                 'captured_at': f'gte.{date}T00:00:00',
                                 'id': f'gt.{last}', 'order': 'id.asc',
                                 'limit': '1000'}).json()
        if not isinstance(r, list) or not r:
            break
        rows += r
        last = r[-1]['id']
        if len(r) < 1000:
            break

    for r in rows:
        raw_a = raw_h = None
        if _parse_matchup is not None:
            try:
                raw_a, raw_h = _parse_matchup(r.get('matchup'))
            except Exception:                              # noqa: BLE001
                raw_a = raw_h = None

        gid, flipped = None, False
        rid = str(r.get('game_id') or '')
        if rid and rid in ctx_by_gid:
            gid = rid
            ctx_away, _ctx_home = ctx_by_gid[rid]
            ca = ctx_away.lower().strip()
            la = (raw_a or '').lower()
            lh = (raw_h or '').lower()
            # `side` is in the matchup's frame; flip only when the context's
            # away team is on the matchup's HOME half.
            if ca and la and ca in la:
                flipped = False
            elif ca and lh and ca in lh:
                flipped = True
            else:
                # Unparseable matchup. Both feeds write "away @ home", and
                # the id proves it is the same event, so keep the frame
                # rather than guessing a flip.
                flipped = False
        elif idx:
            if not (raw_a and raw_h and resolve is not None):
                continue
            hit = idx.get((resolve(raw_a), resolve(raw_h)))
            if not hit:
                continue
            gid, flipped = hit
        else:
            continue

        mkt = str(r.get('market') or '').lower()
        sd = str(r.get('side') or '').lower()
        if mkt == 'spread' and flipped:
            sd = 'away' if sd == 'home' else 'home'
        ln, px = f(r.get('line')), f(r.get('price'))
        if ln is None:
            continue
        out.setdefault(gid, []).append((mkt, sd, ln, px, r.get('book')))
    return out


# ───────────────────────── the structured signal ─────────────────────────
#: Named side factors this card's reasoning is written in. Each entry is
#: (short key, context column for HOME, context column for AWAY, higher is
#: better for that side).
_SIGNAL_GAPS = (
    ('ft', 'home_ftr_o', 'away_ftr_o', True),
    ('or', 'home_or_o', 'away_or_o', True),
    ('efg', 'home_efg_o', 'away_efg_o', True),
    ('efg_d', 'home_efg_d', 'away_efg_d', False),
    ('to', 'home_to_o', 'away_to_o', False),
    ('oe', 'home_adj_oe', 'away_adj_oe', True),
    ('de', 'home_adj_de', 'away_adj_de', False),
)


def _side_word(sgn):
    return 'HOME' if sgn > 0 else ('AWAY' if sgn < 0 else None)


def signal_snapshot(play, ctx_row, slate_rows, side):
    """Machine-derived record of WHY this play was takeable, at pick time.

    == 2026-12-13 · A PROSE REASON CANNOT BE REGRESSED =====================
    ANDY: "i need the engine to be thinking like the other agent and myself
    are" -> "yes do the structured why field".

    `audit.why` was already captured on 99 of 126 owner receipts and reads
    "Both factors agree; rebounding 18.8, biggest on the board. Extra point.
    Line moving toward BU." Every term in that sentence is a measurable
    quantity, and not one of them was stored as a number -- so the one asset
    that could teach the engine this process was a string.

    What the prose names, and this function records:
      * "both factors agree"  -> ft/or directions and whether they match
      * "rebounding 18.8"     -> the GAP MAGNITUDE
      * "biggest on the board"-> the gap's RANK ON TONIGHT'S SLATE. This is
                                 the term that made the stated rule untestable
                                 from stored data: it is a per-night rank, not
                                 an absolute threshold, and nothing persisted
                                 the slate it was ranked against.
      * "extra point"         -> pick_line minus the close, in the pick's frame
      * "line moving toward"  -> close vs open
      * "money mixed"         -> the flow snapshot for this market

    WHY IT GOES IN `audit` AND IS NEVER BACKFILLED. `freeze_receipt_identity`
    makes `audit` SET-ONCE (`IF OLD.audit IS NOT NULL THEN NEW.audit :=
    OLD.audit`), the lone exception being a void reason (20261206c). All 126
    existing owner receipts carry an audit from insert, so the seven days
    already logged CANNOT gain this block -- a PATCH would return 200 and
    move nothing ([[feedback_a_published_receipts_line_is_immutable]]).
    Capture starts with the next card and is forward-only by construction.

    WHY NOT A NEW TABLE. `factor_forward_slates.pretip_snapshot` already
    stores the pre-tip factor state per game, and a parallel store would
    drift from it. What that snapshot lacks is MAGNITUDE -- it holds
    directions (+1/-1) only -- which is precisely the half the reasoning
    above is written in. This block is the owner-card-side record; widening
    the snapshot to carry gaps is the slate-wide counterpart.

    Directions come from `side_factors`, the canonical definition the
    forward series is graded with, so this can never drift from the table it
    will be measured against.

    Pure (no network) so the self-test can drive it with literals.
    """
    try:
        import audit_factor_forward_series as _A
    except Exception:                                       # noqa: BLE001
        _A = None
    sgn = 1 if side == 'HOME' else (-1 if side == 'AWAY' else 0)
    sig = {'v': 1, 'side': side}

    # ---- the named gaps, with magnitude AND rank on tonight's board ------
    gaps = {}
    for key, hk, ak, higher_better in _SIGNAL_GAPS:
        hv, av = f(ctx_row.get(hk)), f(ctx_row.get(ak))
        if None in (hv, av) or hv == av:
            continue
        favours = 1 if (hv > av) == higher_better else -1
        gap = abs(hv - av)
        # "biggest on the board": rank this gap among every slate game that
        # has one. 1 = biggest. `of` is the denominator, because a rank
        # without its field size says nothing on a 3-game night.
        peers = []
        for s in (slate_rows or []):
            sh, sa = f(s.get(hk)), f(s.get(ak))
            if None not in (sh, sa):
                peers.append(abs(sh - sa))
        peers.sort(reverse=True)
        rank = (peers.index(gap) + 1) if gap in peers else None
        gaps[key] = {'home': hv, 'away': av, 'gap': round(gap, 4),
                     'favours': _side_word(favours),
                     'agrees': (favours == sgn) if sgn else None,
                     'rank': rank, 'of': len(peers) or None}
    sig['gaps'] = gaps

    # ---- the two-factor headline, named as the card names it ------------
    ft, orb = gaps.get('ft'), gaps.get('or')
    if ft and orb:
        both = ft['favours'] == orb['favours']
        sig['two_factor'] = {
            'both_agree': both,
            'points_at': ft['favours'] if both else None,
            'agrees_with_pick': bool(both and ft['agrees']),
        }
    else:
        sig['two_factor'] = {'both_agree': None, 'points_at': None,
                             'agrees_with_pick': None}

    # ---- every canonical direction, so agreement is countable later -----
    if _A is not None:
        try:
            allf = {k: v for k, v in _A.side_factors(ctx_row).items()
                    if not isinstance(v, tuple)}
            sig['factors'] = {k: _side_word(v) for k, v in allf.items()}
            votes = [v for k, v in allf.items() if not k.startswith('BASELINE')]
            if sgn and votes:
                sig['agree_n'] = sum(1 for v in votes if v == sgn)
                sig['oppose_n'] = sum(1 for v in votes if v != sgn)
        except Exception:                                   # noqa: BLE001
            pass

    # ---- the market, and the "extra point" ------------------------------
    cs, op = f(ctx_row.get('close_spread')), f(ctx_row.get('open_spread'))
    mkt = {'close_spread': cs, 'open_spread': op,
           'is_neutral_site': bool(ctx_row.get('is_neutral_site'))}
    if cs is not None and sgn:
        mkt['is_dog'] = (cs > 0) if side == 'HOME' else (cs < 0)
    if None not in (cs, op):
        move = cs - op
        mkt['move'] = round(move, 3)
        # close_spread is a HOME handicap: more negative = home shortened.
        mkt['moved_toward_pick'] = (move < 0) == (side == 'HOME') \
            if abs(move) > 1e-9 else None
    pl = f(play.get('line'))
    if None not in (pl, cs) and sgn:
        close_for_side = cs if side == 'HOME' else -cs
        mkt['extra_points'] = round(pl - close_for_side, 3)
    sig['market'] = mkt

    # ---- money flow, per market, for the side we took --------------------
    snap = ctx_row.get('oddscrowd_snapshot')
    if isinstance(snap, dict):
        flow = {}
        for mk in ('rl', 'ml', 'total'):
            s = snap.get(mk)
            if isinstance(s, dict) and s.get('money') is not None:
                pk = str(s.get('pick') or '').upper() or None
                # `agrees` compares SIDES. The total market's pick is
                # OVER/UNDER, which cannot agree or disagree with HOME --
                # comparing them returned a spurious False that would read
                # as "money was against us" in any later regression.
                flow[mk] = {'money': f(s.get('money')), 'div': f(s.get('div')),
                            'pick': pk,
                            'agrees': (pk == side)
                            if (pk in ('HOME', 'AWAY') and sgn) else None}
        if flow:
            sig['flow'] = flow

    # ---- what the engine thought, so the disagreement is on the record ---
    ps = f(ctx_row.get('projected_spread'))
    eng = {'sweat_score': ctx_row.get('sweat_score'),
           'sweat_tier': ctx_row.get('sweat_tier'),
           'projected_spread': ps}
    if None not in (ps, cs) and sgn:
        # projected_spread: positive = home wins by x. close_spread: negative
        # = home favoured. The engine likes HOME when it projects a bigger
        # home margin than the market prices.
        d = ps - (-cs)
        if abs(d) > 1e-9:
            eng['favours'] = _side_word(1 if d > 0 else -1)
            eng['agrees_with_pick'] = (eng['favours'] == side)
    sig['engine'] = eng

    sig['provenance'] = {
        'ctx_updated_at': ctx_row.get('updated_at'),
        'game_time_et': ctx_row.get('game_time_et'),
        'slate_n': len(slate_rows or []),
    }
    return sig


def run(card_path, apply, allow_price):
    card = json.loads(Path(card_path).read_text(encoding='utf-8'))
    date = str(card.get('date') or '')
    plays = card.get('plays') or []
    now = dt.datetime.now(dt.timezone.utc)
    print(f"=== owner card · {date} · {len(plays)} play(s) · "
          f"{'APPLY' if apply else 'DRY RUN'} ===")
    by_sport = {}
    for p in plays:
        by_sport.setdefault(str(p.get('sport') or 'NCAAB').upper(), []).append(p)
    ok_rows, refused = [], []
    slate_by_sport = {}
    for sport, ps in by_sport.items():
        ctx_rows = fetch_day(sport, date)
        slate_by_sport[sport] = ctx_rows
        books = fetch_books(sport, date, ctx_rows)
        print(f'  {sport}: {len(ctx_rows)} context row(s), per-book lines on '
              f'{len(books)} game(s)')
        for p in ps:
            ok, side, bad = verify(dict(p, sport=sport), ctx_rows, books, now)
            if allow_price:
                bad = [b for b in bad if 'outside the' not in b]
                ok = not bad
            nm = f"{p.get('team')} {f(p.get('line')):+g}" if f(p.get('line')) \
                is not None else str(p.get('team'))
            if ok:
                c = [x for x in ctx_rows
                     if {str(x.get('home_team')), str(x.get('away_team'))}
                     == {str(p.get('team')), str(p.get('opp'))}][0]
                ok_rows.append((p, sport, side, c))
                print(f'    OK      [{p.get("tier","?"):3}] {nm:30} '
                      f'{f(p.get("price")):+.0f}')
            else:
                refused.append((p, bad))
                print(f'    REFUSED [{p.get("tier","?"):3}] {nm:30}')
                for b in bad:
                    print(f'              - {b}')
    print(f'{chr(10)}  verified {len(ok_rows)} · refused {len(refused)}')
    if not apply:
        print('  [DRY RUN] nothing written')
        return 1 if refused else 0
    wrote = 0
    pending = []
    for p, sport, side, c in ok_rows:
        tier = str(p.get('tier') or 'OWNER')
        for surface in (p.get('surfaces') or ['sweat_card', 'sharp_card']):
            row = {
                'sport': sport, 'surface': surface,
                'market': str(p.get('market') or 'spread').lower(),
                'game_date': str(c.get('game_date')),
                # A total's SIDE is OVER/UNDER, which is the convention
                # every other writer on this surface already uses (40 of 40
                # newest total receipts). Writing HOME here would file an
                # over/under under a team's name and grade it as a side.
                'pick_side': (str(p.get('direction')).upper()
                              if str(p.get('market') or '').lower() == 'total'
                              else side),
                'pick_line': f(p.get('line')),
                # 2026-12-08: public_receipts.pick_odds is an INTEGER column.
                # f() returns a float, so every POST came back 400
                # (22P02: invalid input syntax for type integer "-102.0")
                # and the card wrote 0 of 16 receipts -- while --dry-run
                # reported 16/16 OK, because a dry run never POSTs. A
                # verifier that cannot fail the way the writer fails is
                # not a rehearsal. American odds are whole numbers.
                'pick_odds': _odds_int(p.get('price')),
                'matchup': f"{c.get('away_team')} @ {c.get('home_team')}",
                # 2026-12-08: this formatted line unconditionally and
                # raised TypeError on a MONEYLINE play, where verify()
                # deliberately requires no line. An ml pick's label is the
                # team and the market, not a phantom handicap.
                'pick_label': (
                    f"{str(p.get('direction')).title()} "
                    f"{f(p.get('line')):g}"
                    if str(p.get('market') or '').lower() == 'total'
                    else (f"{p.get('team')} ML" if f(p.get('line')) is None
                          else f"{p.get('team')} {f(p.get('line')):+g}")),
                'tier': 'COVERAGE', 'conviction': c.get('sweat_score'),
                'source_table': CTX[sport],
                'source_id': f"owner:{p.get('market','spread')}:"
                             f"{c.get('game_id')}:{surface}",
                'game_id': c.get('game_id'), 'capture_mode': 'live',
                'audit': {'captured_by': 'log_owner_card',
                          'owner_tier': tier,
                          'declared_by': 'Andy',
                          # ══ 2026-12-14 · THE STAKE WAS BEING DISCARDED ══
                          # Andy: "should eb keepoing count of unit count".
                          # The card declares `units` per play (3/4u core,
                          # 1/2u tests) and NOTHING carried it into the
                          # record: public_receipts has no units column and
                          # audit did not hold one, so the only record that
                          # could ever be reported was W-L -- which treats
                          # a 1/2u test and a 3/4u core play as the same
                          # bet. `audit` is SET-ONCE and written here at
                          # insert, so this is the one place it can land.
                          'units': _units_of(p),
                          'why': p.get('why'),
                          # The same reason, as numbers. `audit` is SET-ONCE,
                          # so this can only ever be written here, at insert.
                          'signal': signal_snapshot(
                              p, c, slate_by_sport.get(sport), side),
                          'books': p.get('books'),
                          'verified_pre_tip': True},
            }
            pending.append((surface, row))

    # ══ 2026-12-27 · THE FIFTH INSERTER NOBODY SCREENED ═════════════════
    # screen_for_write's own docstring says `public_receipts` has FOUR
    # inserters and names them: capture(), backfill_public_receipts.py,
    # receipt_divergence and replace_bare_spread_receipts. This file is
    # the fifth. It was written for the owner-card routine after that
    # comment and POSTed straight to the table, so the one screen every
    # writer is supposed to pass was simply not in its path.
    #
    # What that cost, measured on 2026-12-14: the engine published
    # `McNeese +4.5 -110` to sweat_card at 06:52 (id 5552700,
    # source_id 'spread:8967de45...') and this writer published the SAME
    # wager at 14:28 (id 5552718, source_id 'owner:spread:8967de45...').
    # Same game_id, market, side, line, price, surface and result -- one
    # bet recorded twice, counted twice in the record.
    #
    # The `owner:` prefix is exactly why no uniqueness caught it: both the
    # DB index and the screen's `already` test key on source_id, and the
    # prefix makes an identical wager look like a new source. The screen's
    # _bet_key test is the one that DOES see through it -- it keys on the
    # wager itself, not its provenance -- and that test only runs for
    # callers who actually call the screen.
    #
    # Screening here does NOT weaken the owner's authority: a refusal means
    # the bet is already in the record, so the record already says what
    # Andy wants it to say. Dropping the duplicate changes the count, never
    # the call.
    if pending:
        from public_receipt import screen_for_write
        fresh, st = screen_for_write([r for _s, r in pending],
                                     label='owner_card')
        if fresh is None:
            # Contract: a failed live read returns None, and an empty
            # "already recorded" set would read as "nothing exists yet"
            # and duplicate the whole card. Refuse rather than guess.
            print('  !! could not read existing receipts — REFUSING to '
                  'write. Nothing recorded; re-run when the DB answers.')
            return 1
        keep = {id(r) for r in fresh}
        skipped = [(s_, r) for s_, r in pending if id(r) not in keep]
        for s_, r in skipped:
            print(f'    skip  {s_:11} {r["pick_label"]:28} '
                  f'already in the record')
        pending = [(s_, r) for s_, r in pending if id(r) in keep]

    for surface, row in pending:
        r = requests.post(f'{SB}/rest/v1/public_receipts', headers=HW,
                          timeout=180, data=json.dumps(row))
        if r.status_code in (200, 201):
            wrote += 1
            print(f'    wrote {surface:11} {row["pick_label"]:28} '
                  f'id {r.json()[0]["id"]}')
        else:
            print(f'    !! {surface} {row["pick_label"]}: '
                  f'HTTP {r.status_code} {r.text[:120]}')
    print(f'{chr(10)}  receipts written: {wrote}')
    return 1 if refused else 0


#: Unit sizes Andy actually uses. A stake outside this set is far more
#: likely to be a typo in the hand-written card than a real new size, and a
#: silent 7.5u would misreport the whole week, so it is refused rather than
#: logged.
_UNIT_MIN, _UNIT_MAX = 0.1, 3.0


def _units_of(p):
    """The declared stake for one play, or None if the card omitted it.

    Deliberately does NOT fall back to a tier map. Deriving the stake from
    the tier is what published today's three half-unit tests as three
    quarter-unit plays: `tier` was 'OWNER', which normalised to TIER2 and
    picked up 0.75 from {TIER1:1.0, TIER2:0.75, TIER3:0.5}. The declared
    number is the fact; the tier is a label about conviction, not size.
    """
    v = p.get('units')
    if v is None:
        return None
    try:
        u = float(v)
    except (TypeError, ValueError):
        raise SystemExit(f'REFUSED: units {v!r} on '
                         f'{p.get("team")} is not a number')
    if not (_UNIT_MIN <= u <= _UNIT_MAX):
        raise SystemExit(
            f'REFUSED: units {u} on {p.get("team")} is outside '
            f'{_UNIT_MIN}-{_UNIT_MAX}. If that stake is real, widen the band '
            f'deliberately -- a typo here misreports the whole week.')
    return u


def self_test() -> int:
    c = []
    now = dt.datetime(2026, 12, 8, 18, 0, tzinfo=dt.timezone.utc)
    ctx = [{'game_id': 'g1', 'game_date': '2026-12-08', 'home_team': 'Iowa',
            'away_team': 'Indiana', 'close_spread': -1.5, 'close_total': 140.5,
            'game_time_et': '2026-12-09T00:00:00+00:00', 'sweat_score': 62},
           {'game_id': 'g2', 'game_date': '2026-12-08', 'home_team': 'Duke',
            'away_team': 'Georgia', 'close_spread': -12.5,
            'game_time_et': '2026-12-08T17:00:00+00:00'}]
    books = {'g1': [('spread', 'away', 2.0, -110, 'hardrockbet')]}

    ok, side, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                            'line': 1.5, 'price': -105}, ctx, books, now)
    c.append((ok and side == 'AWAY', f'a valid pre-tip play passes ({bad})'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                         'line': 2.0, 'price': -110}, ctx, books, now)
    c.append((ok, 'a per-book line that beats the close is accepted'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                         'line': 6.5, 'price': -110}, ctx, books, now)
    c.append((not ok and any('matches neither' in b for b in bad),
              'a line nobody offers is refused'))
    ok, _, bad = verify({'team': 'Georgia', 'opp': 'Duke', 'market': 'spread',
                         'line': 12.5, 'price': -110}, ctx, books, now)
    c.append((not ok and any('HAS STARTED' in b for b in bad),
              'a started game is refused -- the one hard rule'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Iowa', 'market': 'spread',
                         'line': 1.5, 'price': -400}, ctx, books, now)
    c.append((not ok and any('outside the' in b for b in bad),
              'a price past -300 is refused'))
    ok, _, bad = verify({'team': 'Indiana', 'opp': 'Nebraska',
                         'market': 'spread', 'line': 1.5, 'price': -105},
                        ctx, books, now)
    c.append((not ok and any('matched 0 games' in b for b in bad),
              'an unmatched fixture is refused, never guessed'))
    # the home handicap, both directions
    c.append((expected_line(ctx[0], 'HOME', 'spread') == -1.5
              and expected_line(ctx[0], 'AWAY', 'spread') == 1.5,
              'close_spread is a HOME handicap and the away line is its '
              'negation'))
    # ══ 2026-12-28 · PIN THE PER-SPORT SIGN, BOTH WAYS ══════════════
    # NCAAF sat in FAV_POSITIVE_SPORTS for 15 days and returned the
    # NEGATION of every NCAAF spread, so a wrong-side play at the same
    # number would have passed the close check. Measured 99.5% home
    # handicap on n=926 for NCAAF against 0.6% for NFL, so both halves are
    # asserted -- a one-sided check would pass with the sets swapped.
    _ncaaf = {'close_spread': 5.5}          # home VT +5.5, so Army -5.5
    c.append((expected_line(_ncaaf, 'AWAY', 'spread', 'NCAAF') == -5.5
              and expected_line(_ncaaf, 'HOME', 'spread', 'NCAAF') == 5.5,
              'NCAAF close_spread is a HOME handicap (99.5%, n=926)'))
    _nfl = {'close_spread': 6.0}            # positive = home favoured
    c.append((expected_line(_nfl, 'HOME', 'spread', 'NFL') == -6.0
              and expected_line(_nfl, 'AWAY', 'spread', 'NFL') == 6.0,
              'NFL is the lone FAV-POSITIVE sport (0.6%, n=311)'))
    c.append((expected_line({'close_spread': 3.0}, 'HOME', 'spread',
                            'CRICKET') is None,
              'an unknown sport refuses rather than guessing a convention'))
    c.append((side_of(ctx[0], 'Iowa') == 'HOME'
              and side_of(ctx[0], 'Indiana') == 'AWAY'
              and side_of(ctx[0], 'Ohio St.') is None,
              'side_of resolves both teams and refuses a third'))
    # a thin factor gap must NOT be a reason to refuse: measured 20-12
    # (62.5%) for thin-gap dogs vs 12-17 (41.4%) for wide-gap dogs
    src = Path(__file__).read_text(encoding='utf-8')
    import ast
    tree = ast.parse(src)
    fn = [n for n in ast.walk(tree)
          if isinstance(n, ast.FunctionDef) and n.name == 'verify'][0]
    names = {x.id for x in ast.walk(fn) if isinstance(x, ast.Name)} | \
            {x.attr for x in ast.walk(fn) if isinstance(x, ast.Attribute)}
    c.append((not ({'ftr_o', 'or_o', 'gap', 'threshold'} & names),
              'verify() does NOT look at factor gaps -- it proves the tuple, '
              'it does not grade the opinion'))
    c.append((iso(None) is None and iso('nope') is None,
              'a bad timestamp is None, not a crash'))

    bad_n = [m for ok_, m in c if not ok_]
    for ok_, m in c:
        print(('  ok   ' if ok_ else '  FAIL ') + m)
    print(f'{len(c) - len(bad_n)}/{len(c)} self-test checks pass')
    return 1 if bad_n else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--card')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--allow-price', action='store_true',
                    help='permit a price outside -300..+150')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.card:
        ap.error('--card is required')
    return run(a.card, a.apply and not a.dry_run, a.allow_price)


if __name__ == '__main__':
    raise SystemExit(main())
