"""A pick in market M needs a posted number in market M, or it is not a bet.

══ 2026-11-05 · "MICHIGAN ST. ATS" ═════════════════════════════════════════
Extending audit_published_lines.py to totals showed that **26 of 78 published
picks (33%) carried no line at all**:

    NHL    6 of 10   'Anaheim Ducks PL'      close_puckline -1.5 WAS on the row
    NCAAB 20 of 60   'Michigan St. ATS'      nothing was on the row

Those are two different defects and only the first is a repair. The NHL picks
were composed before the odds pull landed and then frozen by the pick lock
while ctx filled in behind them — repair_spread_labels.py exists for exactly
that and now runs nightly.

The NCAAB ten are not repairable, and measuring them is what settles it. For
all ten games, across every capture on 2026-11-05:

    spread quotes 0    total quotes 0    moneyline quotes 0

The books never posted those games in any market, all day. Toledo @ Michigan
St., Gardner Webb @ Texas, Chicago St @ Incarnate Word — low-profile games the
Odds API does not carry. So the engine formed an ATS opinion on a game with no
spread and published it as the call, and a user opening that game read saw
"Michigan St. ATS" with no number to act on.

A pick with no number is not a bet:
  * a subscriber cannot place it;
  * the grader cannot settle it — receipt_invariants refuses a line-bearing
    market with no pick_line, so it is published AND ungradeable; and
  * the POTD price path falls back to -110, which on a dog puck line that
    closes near -195 is not a rounding error.

══ WHY PER MARKET, AND NOT "DOES THIS GAME HAVE ANY MARKET" ════════════════
The first version of this check asked whether the row had ANY posted market.
That is the wrong question. A game can be quoted for a total and not a spread
— common on NCAAB — and in that game a total pick is perfectly actionable
while an ATS pick is not. Gating on the game would refuse a good total; gating
on the market refuses only what cannot be bet.

══ FAILS OPEN ON AN UNKNOWN SPORT OR MARKET ════════════════════════════════
An unmapped sport or market returns publishable, deliberately. A gate must
never be the reason a live sport goes dark
([[feedback_weather_pullers_silent_noop]]), and this one is additive to
existing discipline rather than the only thing standing between a bad pick and
a user.
"""
from __future__ import annotations

#: market code -> the ctx columns that, if any is populated, mean the books
#: posted that market. NHL quotes its spread as `close_puckline`; several
#: tables carry both spellings, so both are listed and either will do.
_MARKET_COLS = {
    'spread': ('close_spread', 'close_puckline'),
    'rl': ('close_spread', 'close_puckline'),
    'ats': ('close_spread', 'close_puckline'),
    'puckline': ('close_puckline', 'close_spread'),
    'runline': ('close_spread',),
    'total': ('close_total',),
    'ou': ('close_total',),
    'over_under': ('close_total',),
    'ml': ('close_home_ml', 'close_away_ml', 'home_ml_close', 'away_ml_close',
           'home_ml_odds', 'away_ml_odds'),
    'moneyline': ('close_home_ml', 'close_away_ml', 'home_ml_close',
                  'away_ml_close', 'home_ml_odds', 'away_ml_odds'),
}

#: markets whose pick must also carry its own number on the pick object. A
#: moneyline has no line — only a price — so it is deliberately absent.
_NEEDS_LINE = {'spread', 'rl', 'ats', 'puckline', 'runline',
               'total', 'ou', 'over_under'}


#: a column the caller never SELECTED is not a column that is null. This
#: distinction is the whole safety property of this module -- see
#: market_is_posted.
_ABSENT = object()


def _probe(row: dict, cols):
    """(any_populated, any_present_in_row).

    `any_present_in_row` is False when NONE of the columns appear as keys at
    all, which means the caller did not ask for them -- a different fact from
    the books not posting the market.
    """
    row = row or {}
    seen = False
    for c in cols:
        v = row.get(c, _ABSENT)
        if v is _ABSENT:
            continue
        seen = True
        if v is not None:
            return True, True
    return False, seen


def market_is_posted(ctx_row: dict, market) -> tuple[bool, str]:
    """Did the books post `market` on this game? (ok, reason).

    Reads the context row's own close_* columns, which is where the odds pull
    writes what the books had. True for an unmapped market.

    ══ 2026-11-05 · AN ABSENT COLUMN IS NOT AN ABSENT MARKET ══════════
    The first version used `row.get(c) is not None`, which cannot tell a
    column that is NULL from one the caller never selected. Dry-running the
    gate inside ncaab_resolve_primary_play refused 19 of 43 games, including
    `Towson @ Utah` -- whose row in fact carries close_home_ml, close_away_ml,
    close_spread AND close_total, all populated. The resolver's own
    `_load_games` selects `close_spread,close_total` and no moneyline columns,
    so every ML pick arrived with the keys simply missing and the gate read
    that as "the books do not carry it".

    Three of those games were on tonight's Sweat Card, priced from
    line_history (`East Texas A&M ML +145`, `McNeese ML -140`,
    `Vermont ML -125`). Shipping that version would have darkened nineteen
    games on the strength of a `.get()` against a column nobody asked for
    ([[feedback_dict_get_on_a_guessed_column]],
    [[feedback_explicit_select_silent_blanks]]).

    So: refuse ONLY when the columns are present on the row and all null.
    When they are absent, say so and pass -- a gate must never be the reason
    a live sport goes dark, and "I was not told" is not evidence.
    """
    m = str(market or '').lower()
    cols = _MARKET_COLS.get(m)
    if cols is None:
        return True, 'market %r not mapped — not gated' % m
    populated, present = _probe(ctx_row, cols)
    if populated:
        return True, 'ok'
    if not present:
        return True, ('cannot tell: none of %s were selected on this row — '
                      'passing rather than guessing' % '/'.join(cols))
    return False, ('no posted %s on this game (%s present and all null) — '
                   'the books do not carry it' % (m, '/'.join(cols)))


def refuses_card_placement(pick: dict):
    """(True, why) when this pick must never reach a betting surface.

    == 2026-12-17 · `_unactionable` WAS WRITTEN AND NEVER READ ==========
    `pick_is_actionable` below has withdrawn picks since 2026-11-05 by
    stamping `_unactionable` and demoting the tier to COVERAGE. Measured
    today: **neither card builder reads that key.** It appears in
    generate_sweat_card.py exactly once, inside a COMMENT, and not at all
    in generate_sharp_card.py. The demotion was doing all the work alone --
    and it cannot, because `_TIER_RANK_CARD` scores COVERAGE at 1, not 0,
    so a withdrawn pick is merely ranked last rather than excluded. Every
    NCAAB pick is COVERAGE by cap, and NCAAB picks do reach the cards.

    So the marker gets a reader. Two keys, one meaning:
      `_unactionable`  the posted-market gate withdrew it (no quote), or
                       ncaab_floor_read built it as a thin direction.
      `_floor_read`    specifically the floor read -- a take the engine
                       publishes so the app is never blank, explicitly not
                       an edge (ncaab_game_context.ncaab_floor_read).

    Read at the candidate intake of BOTH builders, because a gate on one
    surface is how `Boston Celtics -12.5` reached the Sharp on 11-08 after
    the Sweat Card had refused it by name in the same run
    ([[feedback_gate_at_source_not_just_scorer]]).
    """
    if not isinstance(pick, dict):
        return False, None
    if pick.get('_floor_read'):
        return True, (f'floor read — {pick.get("_unactionable") or "thin"}; '
                      f'a direction for the app, never a bet')
    _u = pick.get('_unactionable')
    if _u:
        return True, f'withdrawn: {_u}'
    return False, None


def pick_is_actionable(pick: dict, ctx_row: dict,
                       sport: str = None) -> tuple[bool, str]:
    """Can a subscriber actually place this pick? (ok, reason).

    Two independent ways to fail, and the distinction is what tells a repair
    apart from a gate:

      * the MARKET is not posted  -> nothing to repair from, refuse the pick
      * the market IS posted but the PICK carries no number -> repairable
        from the row, and repair_spread_labels.py does exactly that

    The reason names which, so a caller can log the difference instead of
    treating a late odds pull like an unquoted game.
    """
    if not isinstance(pick, dict) or not pick:
        return True, 'no pick to check'
    m = str(pick.get('type') or pick.get('market') or '').lower()
    ok, why = market_is_posted(ctx_row, m)
    if not ok:
        return False, 'UNQUOTED: %s' % why
    if m in _NEEDS_LINE and pick.get('line') is None:
        return False, ('NO_LINE: %s is posted on this game but the pick '
                       'carries line=None — repairable from the row, see '
                       'repair_spread_labels.py' % m)
    ok, why = _priced_market_is_playable(pick, ctx_row, m, sport)
    if not ok:
        return False, why
    return True, 'ok'


#: ══ 2026-12-09 · A PICK AT A LINE NOBODY POSTED ═════════════════════════
#: Measured on every SHIPPED, priced, graded NCAAB side pick since 11-01,
#: each graded at the POSTED close -- the only number a subscriber could
#: actually have taken:
#:
#:   type      stored line vs close     count   record at the market number
#:   rl        matches (<=1.0)            201   103-97   -1.68%
#:   rl        >1.0 off                    10   4-6     -23.64%
#:   spread    matches (<=1.0)             17   (mostly ungraded)
#:   spread    1-3 off                      5   1-3     -52.27%
#:   spread    3-8 off                      7   1-6     -72.73%
#:   spread    >8 off                       6   0-6    -100.00%
#:
#: Monotone in the mismatch: the further the stored line sits from the market,
#: the worse it does, to 0-6 at >8 off. 51% of type=spread picks (18 of 35)
#: carry a line more than a point off the close, against 5% of rl -- which is
#: why spread read 2-16 overall and rl read -1.19%. The market is not the
#: problem; the stored number is. "Purdue +23.5" sat beside a close_spread of
#: -8.5, so the away dog was +8.5 and the pick claimed fifteen points that
#: were never on the board.
#:
#: So this gate is on LINE INTEGRITY, not on market. It is the same rule and
#: the same 1.0 tolerance that log_owner_card.verify and
#: backfill_owner_nights apply to a receipt, which is how Fairleigh Dickinson
#: +18.5 was refused today: a pick at a line nobody could take is not a pick.
#:
#: NOT gated here, deliberately:
#:   * ml dogs. Already suppressed upstream by ncaab_resolve_primary_play
#:     (commit 6b0ffb45, 2026-12-07) -- 0 have shipped since, against 26 in
#:     the three weeks before. A second guard on the same bucket would only
#:     split the reason string across two files.
#:   * ml favourites at -7.44% (n=442, 2SE +/-9.1%). Negative but does not
#:     clear, and retiring the whole ml side product is Andy's call, not a
#:     gate's.
#: Sports whose side-pick line integrity has actually been measured.
#: Add one only with its own numbers -- NOT because the rule sounds
#: general. NFL/NBA/NHL/NCAAF/MLB are unmeasured as of 2026-12-09.
_LINE_INTEGRITY_SPORTS = ('NCAAB',)
_LINE_TOL = 1.0
_LINED_SIDE_MARKETS = ('spread', 'rl', 'puckline', 'pl', 'runline')


def _posted_side_line(ctx_row: dict, side: str):
    """The posted close handicap FOR THE NAMED SIDE, or None.

    close_spread is stored as the HOME handicap, so the away number is its
    negation. Getting this backwards is how a board once printed a team
    laying 24.5 as '+24.5' -- see feedback_the_moneyline_is_the_check_on_a
    _spread_sign.
    """
    cs = (ctx_row or {}).get('close_spread')
    if cs in (None, ''):
        return None
    try:
        cs = float(cs)
    except (TypeError, ValueError):
        return None
    return cs if str(side).upper() == 'HOME' else -cs


def _priced_market_is_playable(pick: dict, ctx_row: dict, m: str,
                               sport: str = None) -> tuple[bool, str]:
    # Refuse a side pick whose stored line is not the posted one.
    #
    # Fails OPEN on anything it cannot read: an absent price is already the
    # UNQUOTED case above, and a gate that refuses on a missing column is a
    # gate that empties the board on a late odds pull.
    sp = str(sport or ctx_row.get('sport') or '').upper()
    if sp not in _LINE_INTEGRITY_SPORTS:
        # Measured on NCAAB only. An NCAAB threshold applied to a sport
        # nobody measured is a guard with a blast radius bigger than its
        # evidence, and this module's own rule is that "I was not told" is
        # not evidence -- so an unknown sport passes rather than goes dark.
        return True, 'ok'
    side = str(pick.get('side') or '').upper()
    if side not in ('HOME', 'AWAY') or m not in _LINED_SIDE_MARKETS:
        return True, 'ok'
    ln = pick.get('line')
    if ln in (None, ''):
        return True, 'ok'          # the NO_LINE branch above owns this case
    posted = _posted_side_line(ctx_row, side)
    if posted is None:
        return True, 'ok'
    try:
        off = abs(float(ln) - posted)
    except (TypeError, ValueError):
        return True, 'ok'
    if off > _LINE_TOL:
        return False, ('STALE_LINE: %s pick carries %+g but the posted close '
                       'for that side is %+g (%.1f pts off). Picks >1pt off '
                       'the close go 2-15 at the takeable number, 0-6 when '
                       'more than 8 off.' % (m, float(ln), posted, off))
    return True, 'ok'
