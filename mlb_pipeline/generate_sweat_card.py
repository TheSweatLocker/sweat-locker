"""Tonight's Sweat Card — server-generated structured card for the app.

Pulls together the highest-conviction plays across all signal types (POTD
NRFI lock, top hits + K props with audited tier rates, Dawg of the Day,
bucket angle from inning splits, skip alerts for volatile NRFI 95+ tier)
and stores as a structured JSON row in jerry_cache. App reads via the
get_todays_sweat_card RPC and renders at the top of the MLB tab.

This replaces the user's manual content-card workflow — same picks they'd
write up by hand, generated automatically from pipeline output. Refreshes
on every cron run so lineup confirmations / ump landings / NRFI re-derives
flow through to the card.

Run after generate_props.py + play_of_day.py + generate_dawg_of_day.py
in the workflow so the card has fresh upstream data.

Usage: python generate_sweat_card.py
"""
import os
import re
import json
import sys
from datetime import datetime, timedelta, timezone
import requests
from dotenv import load_dotenv
from flip_markers import flip_record, was_flipped

load_dotenv()
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
}

#: --dry-run composes the whole card, prints what would ship, and writes
#: neither the jerry_cache row nor a receipt. Read from argv rather than
#: argparse because this module is also imported by other composers, which
#: must never inherit a parser that rejects their own flags.
DRY_RUN = "--dry-run" in sys.argv[1:]


# ══ 2026-10-20 · B104 · A MARKET MEASURED DEAD WAS STILL ON THE CARD ══
# ANDY: "Todays Sweat Card NHL spreads, how do we do woth those? why are those
# p[lays on sweat card".
#
# Fair question. Graded from public_receipts at the prices we actually took:
#
#     NHL ml      96-74   56.5%   ROI  -4.3%  (124 priced)
#     NHL rl       5-10   33.3%   ROI -29.7%  ( 14 priced)   <- on the card
#     NHL total     3-1   75.0%   ROI +33.6%  (  3 priced)
#
# The puckline is the worst NHL market we have, and this is not news:
# project_nhl_rl_market_not_viable_1003 concluded "NHL rl dead on merits" on
# 10-03, and this composer had no gate anywhere to act on it.
#
# ⚠ READ THIS BEFORE ASSUMING THE GATE IS FREE. Measured on rows from 10-10,
# of NHL primary_play rows that reach PRIME or STRONG - the only tiers the
# cross-sport builder accepts:
#
#     NHL card-eligible picks:  rl 20,  ml 0,  total 0
#
# EVERY card-eligible NHL pick is a puckline. Zero NHL moneylines reach
# PRIME/STRONG. So this gate does not swap NHL onto a better market - it
# removes NHL FROM THE SWEAT CARD ENTIRELY until the engine starts tiering the
# market that actually works. That is the deeper defect (the NHL engine tiers
# its worst market; see project_nhl_picks_no_market_1001 and
# project_nhl_engine_one_sided_1001) and it is not fixed here.
#
# Showing no NHL pick beats showing a -29.7% one, so the gate stands - but it
# is a product consequence, not a silent cleanup, and it is called out in the
# commit and to Andy rather than buried.
#
# SCOPED TO CARD COMPOSITION, NOT TO PUBLISHING. The Sweat Card is the curated
# top-8 and already carries rules stricter than the engine's (cap of 4, sides
# over totals, no NRFI/YRFI without an extreme edge). This is one more: NHL rl
# is not CARD-eligible. It still generates, still gets a read, still appears in
# the Steam Room and still accrues a record - which matters, because n=14
# priced is far too thin to retire a market outright.
#
# NBA rl is deliberately NOT gated: 3 of its 4 card-eligible picks are
# pucklines too, but NBA has no graded prop or side history at all yet, so
# there is no evidence to gate on. Do not add a sport here without the table.
#
# EXIT CONDITION: if the puckline record turns, delete the entry. One constant.
CARD_INELIGIBLE_MARKETS = {('NHL', 'rl')}

# ══ 2026-10-31 · R118 · THE ML JUICE CEILING, AT COMPOSITION ══════════
# 'Colorado Avalanche ML' reached the home card at -385 published, -425
# live: a breakeven of 81.0%. Three thresholds already existed and it was
# past all of them --
#     defensive_gates._ml_odds_too_juiced(..., max_juice=-300)
#     jerry_anchor_potd  POTD ML gate -250 (Andy 08-03, loosened 09-12)
#     generate_sharp_card.SOLE_PICK_ML_JUICE_MAX = -300
# -- so this is a rule we already wrote, not a new one.
#
# It got through because _ml_odds_too_juiced has exactly ONE call site,
# defensive_gates.py:1282, inside the LR ML override path: it guards a
# model override, not card composition. I checked the likelier explanation
# first and it was wrong -- the gate reads
# `close_home_ml or home_ml_odds or home_ml_close` and one of those names
# resolves on all six sports, so it is not a guessed-column failure. The
# gate works; nothing asked it.
#
# Enforced here, where every candidate passes, rather than in one of the
# contributing composers (feedback_guard_belongs_at_the_chokepoint). Reads
# the pick's OWN published price, which is the number the user would be
# betting, not a context column that can disagree with it.
CARD_ML_JUICE_MAX = -200


# == 2026-11-12 . A SPORT WITH NO MEASURED CARD EDGE MUST CLEAR A BAR =====
# ANDY: "sweat card continue to tod not so weela nd thAts a main surface to
# users so that needs to be better."
#
# He is right about the surface and the cause is not the picking. Measured
# over every graded, usably-priced Sweat Card leg ever published:
#
#     sport     n     W-L      hit     ROI      95% CI
#     MLB     604  362-242   59.9%   +5.5%  [ -1.5,+12.5]
#     NCAAF    74   37-37    50.0%  -13.4%  [-33.5, +6.8]
#     NBA      24   18-6     75.0%  +37.9%  [ +4.9,+70.9]
#     NFL      23    9-14    39.1%  -27.1%  [-65.2,+11.0]
#     NHL      14    5-9     35.7%  -33.8%  [-82.5,+14.9]
#     NCAAB    12    3-9     25.0%  -50.6%  [-101.8,+0.6]
#
# The card was built and tuned on MLB, where it works. MLB is in offseason,
# so it now fills its slots from NCAAB and NHL -- the two sports where the
# engine has never shown an edge, and where NCAAB's own BETTABLE count is 0.
# On 11-11 all four NCAAB legs were moneylines at conviction 50-51 and all
# four lost.
#
# ANDY'S CALL (11-12): keep every sport on the card, raise the bar. So a
# gated sport keeps its slots but a leg must clear BOTH a conviction floor
# strictly above the pinned 50-51 band and a price inside the documented
# -250..+150 discipline.
#
# HONESTY ABOUT WHAT THIS IS WORTH. Replayed over the 27 graded NCAAB+NHL
# legs, the gate does NOT demonstrably improve the surface:
#
#     as published                   n=27  8-19  29.6%  -43.7% [-77.4,-10.0]
#     conv>51 AND price -250..+150   n=18  6-12  33.3%  -37.8% [-80.1, +4.5]
#       NCAAB  12 -> 6 legs   -50.6% -> -31.2%  CI [-117.8,+55.4]
#       NHL    15 -> 12 legs  -38.2% -> -41.1%  (WORSE)
#
# The CIs overlap almost entirely and n=27 is below the n>=30 bar, so this
# is a discipline change, not a measured improvement. It is recorded that
# way deliberately: do not later quote the gate as having fixed the card
# (feedback_sample_size_with_pct, feedback_a_comment_asserting_a_measurement).
#
# Remove a sport from this map the moment it earns an edge at n>=30; leaving
# a sport out is what "no gate" means, so COVERAGE of this map is the thing
# to audit, not its thresholds (feedback_absent_key_makes_a_gate_dead).
CARD_UNPROVEN_SPORT_GATE = {
    'NCAAB': {'min_conviction': 51, 'odds_min': -250, 'odds_max': 150},
    'NHL':   {'min_conviction': 51, 'odds_min': -250, 'odds_max': 150},
}


def card_unproven_gate_ok(sport, conviction, odds):
    """(ok, reason). True when `sport` is ungated or the leg clears the bar.

    A missing price FAILS: the bar is expressed in price, so an unpriced
    leg cannot be shown to clear it, and receipt_invariants refuses a
    priceless play downstream anyway (feedback_204_is_not_a_write -- a
    silent drop later is worse than a stated refusal here).
    """
    bar = CARD_UNPROVEN_SPORT_GATE.get(str(sport).upper())
    if not bar:
        return True, ''
    try:
        cv = float(conviction)
    except (TypeError, ValueError):
        return False, f'conviction {conviction!r} is not a number'
    if cv <= bar['min_conviction']:
        return False, (f'conviction {cv:g} is not above the pinned '
                       f"{bar['min_conviction']} floor for {sport}")
    if odds is None:
        return False, f'no price on the row, so the {sport} price bar cannot be met'
    try:
        od = float(odds)
    except (TypeError, ValueError):
        return False, f'price {odds!r} is not a number'
    if not (bar['odds_min'] <= od <= bar['odds_max']):
        return False, (f'price {od:+g} is outside the {sport} card band '
                       f"{bar['odds_min']:+g}..{bar['odds_max']:+g}")
    return True, ''


def _prop_side_odds(prop):
    """The posted price for the SIDE this prop pick takes, or None.

    == 2026-11-02 - NO PROP ON THE SWEAT CARD HAS EVER CARRIED A PRICE ==
    _build_prop_pick never set an "odds" key. Every prop pick the card has
    published went out priceless, for every sport including MLB, and the
    receipt_invariants rule shipped on 11-01 refuses them outright:

        *** receipt_invariants (sweat_card): REFUSED 2 row(s) ***
            NFL prop "D'Andre Swift Under 17.5 Rush Attempts": prop receipt
            with no pick_odds - a graded play with no price is priced at a
            guess

    So today's two football props reached the card and could not be
    receipted at all. The guard is right: a prop graded at an assumed -110
    inflates every figure computed from it
    (feedback_flat_110_inflates_every_ml_figure), and The Sharp carried the
    same two picks at -117 and +135 -- neither of which is -110.

    All three prop tables carry book_over_odds / book_under_odds and a
    direction, so the side's price is always derivable from the row the pick
    was built from. Preference order:

      1. _resolved_odds  stamped by prop_cell_allowlist.eligible, already
                         side-aware, and the number The Sharp publishes, so
                         both surfaces quote one price for one pick
      2. book_*_odds     the live book price at scrape time
      3. close_*_odds    MLB/NFL only, usually NULL when the card is built

    Returns None rather than a default. Priceless is a visible refusal;
    -110 is an invisible lie.
    """
    def _num(v):
        try:
            x = float(v)
            return x if x == x else None
        except (TypeError, ValueError):
            return None

    got = _num(prop.get('_resolved_odds'))
    if got is not None:
        return int(round(got))
    d = str(prop.get('direction') or '').strip().lower()
    if d not in ('over', 'under'):
        return None
    for col in ('book_%s_odds' % d, 'close_%s_odds' % d):
        got = _num(prop.get(col))
        if got is not None:
            return int(round(got))
    return None


def _card_is_ml(pick) -> bool:
    """Is this pick a moneyline, however its surface spells it."""
    t = str(pick.get('type') or '').lower()
    if t in ('ml', 'potd', 'moneyline'):
        # a POTD is a labelled ML on this card; dotd/props are not
        lbl = str(pick.get('label') or pick.get('pick') or '').upper()
        return t != 'potd' or ' ML' in lbl
    return False


def drop_overjuiced_ml(picks, where=''):
    """Remove ML picks priced worse than CARD_ML_JUICE_MAX.

    A pick with NO price is left alone: that is a different defect, and
    receipt_invariants already refuses a priceless play at capture. Silence
    about a missing price here would hide it twice.
    """
    keep, dropped = [], []
    for p in picks or []:
        o = None
        try:
            o = float(p.get('odds'))
        except (TypeError, ValueError):
            o = None
        if _card_is_ml(p) and o is not None and o < CARD_ML_JUICE_MAX:
            dropped.append((p, o))
            continue
        keep.append(p)
    for p, o in dropped:
        be = 100.0 * abs(o) / (abs(o) + 100.0)
        print(f'  🚫 {where}ML juice cap: dropped '
              f'{str(p.get("label") or p.get("pick"))!r} at {o:+g} '
              f'(breakeven {be:.1f}%, cap {CARD_ML_JUICE_MAX:+g})')
    return keep


# ══ 2026-10-31 · R119 · ONE BET, ONE SLOT ════════════════════════════
# The Sweat Card is "recap + POTD + Dawg + composite, top-8 curated", and
# the POTD and the composite are separate components with no dedupe
# between them. On 10-31 both landed on Marshall:
#     1. Marshall ML (Jerry 81/100)   -145  PRIME   type=POTD
#     4. Marshall ML                  -142  STRONG  type=ml
# One bet took two of eight slots AND got two receipts, so a single
# Marshall result would move the card record by TWO.
#
# KEYED ON THE SIDE, NOT THE LABEL. Those are two different strings, which
# is why every label-based duplicate check in this repo walked past it. A
# label key is also wrong in the other direction: 10-03 carries two
# 'under 7.0' on DIFFERENT games with distinct source_id hashes, same text,
# different bets. So totals and props key on game_id, and only ml/rl with a
# team-shaped side key on the side (feedback_dedupe_key_shape_must_match).
_TIER_RANK_CARD = {'PRIME': 5, 'STRONG': 4, 'LEAN': 3, 'LIGHT': 2,
                   'COVERAGE': 1, 'PASS': 0, 'SKIP': 0}


def _card_side_of(pick) -> str:
    s = ' '.join(str(pick.get('label') or pick.get('pick') or '').split())
    s = re.sub(r'\s*\([^)]*\)\s*$', '', s)
    s = re.sub(r'\s+(ML|[+-]?\d+(?:\.\d+)?)$', '', s, flags=re.I)
    return s.strip().lower()


#: Card SLOT names. A slot is not a market ([[feedback_a_display_label_became_an_identity_key]]).
_CARD_SLOT_TYPES = ('potd', 'dotd', 'lock', 'dawg')


def _card_market_of(pick):
    """The market this pick actually bets.

    ══ 2026-11-25 · 'potd' IS A SLOT, NOT A MARKET ════════════════════
    The old map sent 'potd' -> 'ml' unconditionally, so a TOTALS potd was
    keyed as a moneyline. On 2026-11-24 that put `Under 213.5` in slot 1
    under ('ml','under') and the identical `Under 213.5` in slot 3 under
    ('total','under'): two key spaces, never compared, and the card's only
    winner published twice and counted twice (2W-5L on 7 slots where the
    five distinct bets went 1W-4L).

    The market is read off the LABEL'S SHAPE for slot items, because that
    is what the label commits the bettor to
    ([[feedback_parse_a_pick_by_shape_not_vocabulary]]).
    """
    t = str(pick.get('type') or '').strip().lower()
    base = {'potd': 'ml', 'moneyline': 'ml', 'spread': 'rl'}.get(t, t)
    if t not in _CARD_SLOT_TYPES:
        return base
    lbl = ' '.join(str(pick.get('label') or pick.get('pick') or '').split())
    lbl = re.sub(r'\s*\([^)]*\)\s*$', '', lbl).strip().lower()
    if re.match(r'^(over|under)\b', lbl):
        return 'total'
    if re.search(r'\bml$', lbl):
        return 'ml'
    if re.search(r'[+-]\d+(\.\d+)?$', lbl):
        return 'rl'
    return base              # unparseable: behave as before


def _card_bet_key(pick, gid_of_game=None):
    """The identity of the BET, or None when it cannot be judged safely.

    ══ 2026-11-25 · source_key FOR A POTD IS THE DATE ═════════════════
    The old fallback was `game_id or source_key`, and the POTD/DotD slots
    set source_key=today_et(). So every POTD keyed on the DATE -- which
    both fails to match the same bet elsewhere on the card AND would
    collide two unrelated anchor plays with each other. A key built from a
    value that does not identify the bet is not a key
    ([[feedback_a_display_label_became_an_identity_key]]).

    ONE KEY SPACE. The branch ORDER here is load-bearing and I got it
    wrong twice while writing this. Checking game_id first breaks the
    2026-10-31 Marshall case (the POTD copy has no game_id and keys on its
    side, the composite copy has one and keys on the id -- two spaces
    again). Checking the side first breaks the 2026-11-24 totals case,
    because a total's side is 'over'/'under', which two different games
    share.
    So the GAME is identified by its game_id, and a pick that lacks one
    has its matchup string resolved to a game_id through `gid_of_game`,
    built by the caller across the whole list. Only a pick with neither
    falls back to the side ([[feedback_join_on_resolved_names_not_a_composed_key]],
    [[feedback_dedupe_key_shape_must_match]]).
    """
    mkt = _card_market_of(pick)
    sd = _card_side_of(pick)
    gid = pick.get('game_id')
    if not gid and gid_of_game:
        gid = gid_of_game.get(
            ' '.join(str(pick.get('game') or '').split()).lower())
    if gid:
        return (str(gid), mkt, sd)
    if mkt in ('ml', 'rl') and sd and sd not in ('over', 'under'):
        return ('SIDE', str(pick.get('sport') or '').upper(), mkt, sd)
    return None


def dedupe_one_bet_per_slot(picks, where=''):
    """Keep the highest-tier copy of each bet, drop the rest."""
    # Resolve matchup string -> game_id across the WHOLE list first, so a
    # slot item that carries only `game` ("Detroit Pistons @ Orlando
    # Magic") keys on the same game_id as the composite copy of that bet.
    # Without this the two land in different key spaces and survive.
    gid_of_game = {}
    for p in picks or []:
        _g = ' '.join(str(p.get('game') or '').split()).lower()
        if _g and p.get('game_id'):
            gid_of_game.setdefault(_g, str(p['game_id']))

    groups, order = {}, []
    for p in picks or []:
        k = _card_bet_key(p, gid_of_game)
        if k is None:
            order.append(('keep', p))      # unjudgeable: never dropped
            continue
        if k not in groups:
            groups[k] = []
            order.append(('group', k))
        groups[k].append(p)
    out, dropped = [], []
    for kind, val in order:
        if kind == 'keep':
            out.append(val)
            continue
        grp = groups[val]
        if len(grp) == 1:
            out.append(grp[0])
            continue
        # DOUBLEHEADER GUARD. A team really can appear twice on one date on
        # the same market -- MLB plays two. If two copies both name a
        # game_id and the ids differ, they are two bets, not one.
        gids = {str(p.get('game_id')) for p in grp if p.get('game_id')}
        if len(gids) > 1:
            print(f'  ℹ {where}one-bet-one-slot: {len(grp)} copies of '
                  f'{val!r} across {sorted(gids)} — left alone, that is a '
                  f'doubleheader not a duplicate')
            out.extend(grp)
            continue
        # ══ 2026-11-25 · SORTING ON TIER ALONE DROPPED THE POTD ══════
        # Caught by the floor regression, in the OTHER writer of this same
        # pair: dedupe_card_same_bet_twice.py got this fix an hour earlier
        # and the generator did not
        # ([[feedback_fix_every_writer_to_the_table]]).
        #
        # The 2026-11-24 duplicate was `Under 213.5` as the POTD (tier
        # LEAN) and as a STRONG total. Ranking on tier keeps the STRONG
        # copy and drops the POTD -- so the card holds the BET but no
        # item typed `potd`, which is what the dashboard POTD slot and
        # reconcile_card_recap_to_receipts key on. That reconciler seeds
        # its `have` set from the LABEL, so a POTD missing from top_8 is
        # exactly the state that made it append the same play a second
        # time on 2026-11-10 ('LA Clippers ML ML').
        #
        # The flagship play is the copy that stays, whatever tier it
        # carries. A display tier is not a precedence
        # ([[feedback_a_display_label_became_a_gating_tier]]).
        grp = sorted(grp, key=lambda p: (
            str(p.get('type') or '').strip().lower() in _CARD_SLOT_TYPES,
            _TIER_RANK_CARD.get(str(p.get('tier') or '').upper(), 0),
            float(p.get('conviction') or 0)), reverse=True)
        out.append(grp[0])
        dropped.extend(grp[1:])
        print(f'  🚫 {where}one bet, one slot: kept '
              f'{str(grp[0].get("label") or grp[0].get("pick"))!r} '
              f'(tier={grp[0].get("tier")}), dropped '
              + ', '.join(repr(str(d.get('label') or d.get('pick')))
                          + f' (tier={d.get("tier")})' for d in grp[1:]))
    return out


def _card_player_of(pick):
    """The player a card prop is about, or '' for a game-side pick.

    Card props carry their identity in `source_key` as
    `player|prop_type|line` (the tuple the resolver grades on); some
    carry `player_name` as well. Read both, prefer the explicit field.
    """
    nm = str(pick.get('player_name') or '').strip()
    if nm:
        return nm.lower()
    sk = str(pick.get('source_key') or '')
    if '|' in sk:
        return sk.split('|')[0].strip().lower()
    return ''


def apply_card_floor(picks, floor, bench, validate=None, where='',
                     weak_floor=None):
    """Refill a card shortened by the caps, from the bench, best ROI first.

    ══ 2026-11-25 · A CAP THAT ONLY SUBTRACTS IS A DIFFERENT GUESS ══════
    See CARD_FLOOR. The DotD cut and the prop cap are both right on the
    evidence, but applied alone they put ten of the last thirty-one cards
    at 1-3 picks. This puts the slots back from the BENCH -- picks that
    already cleared every gate -- in the order the surfaces actually
    return, so the card refills with the best thing available rather than
    the thing that happened to be in the slot.

    Three refusals, each one a defect we have already shipped:

     * ONE PLAY PER GAME for anything game-side. The fade loop learned
       this the hard way -- it put Brooklyn +7.5 on the same game whose
       Pistons -8.5 the card already held, and a card that contradicts
       itself is worse than a card one play shorter. Props are exempt
       because two different players in one game are two different bets,
       which is the rule curate_top_8 already follows.
     * ONE PROP PER PLAYER, because that is the hole the cap was closing:
       Daniss Jenkins at 24.5 AND 27.5 on 2026-11-24.
     * NOTHING A DOWNSTREAM GATE WILL REMOVE. `validate` is handed each
       candidate and must return it for the fill to stand. The unified
       floor shipped exactly this bug -- it filled a slot with `Over
       43.5`, which the withdrawal gate then removed, so the card came
       back at 2 of a floor of 4 having "filled"
       ([[feedback_gate_the_stored_row_not_the_inflight_row]]).

    Returns the (possibly longer) list. Never exceeds `floor`, never
    loosens a gate, and stops when the bench is dry -- a short card is an
    honest outcome and the log says which rungs it tried.
    """
    picks = [p for p in (picks or [])]
    floor = floor or 0
    weak_floor = floor if weak_floor is None else min(weak_floor, floor)
    if not floor or len(picks) >= floor:
        return picks
    bench = bench or {}
    if not any(bench.get(k[0]) for k in CARD_FLOOR_LADDER):
        print(f'  🪑 {where}{len(picks)} picks, floor {floor}, and the bench '
              f'is EMPTY — a short card is the honest answer tonight, not a '
              f'padded one')
        return picks

    # Resolve matchup -> game_id across the card AND the bench before
    # keying anything, so "game_id when present, else the matchup string"
    # cannot open a second key space
    # ([[feedback_dedupe_key_shape_must_match]]).
    gid_of_game = {}
    for p in picks + [c for k, _r, _n, _s in CARD_FLOOR_LADDER
                      for c in (bench.get(k) or [])]:
        g = ' '.join(str(p.get('game') or '').split()).lower()
        if g and p.get('game_id'):
            gid_of_game.setdefault(g, str(p['game_id']))

    have_keys = {k for k in (_card_bet_key(p, gid_of_game) for p in picks)
                 if k}
    have_games = {str(p.get('game_id')) for p in picks if p.get('game_id')}
    have_players = {n for n in (_card_player_of(p) for p in picks) if n}
    added, _stage_held = [], set()
    for key, roi, n, stage in CARD_FLOOR_LADDER:
        # A rung measured below breakeven stops at CARD_FLOOR_WEAK. This is
        # the line between RESCUING a card and PADDING one.
        target = weak_floor if stage == 'weak' else floor
        if len(picks) >= target:
            if (bench.get(key) or []) and len(picks) < floor:
                _stage_held.add(key)
                print(f'    ↻ {where}floor: {len(bench[key])} '
                      f'{key.upper()} candidate(s) left on the bench — '
                      f'that surface measures {roi} on n={n} and the card '
                      f'is already at {len(picks)} (its limit is '
                      f'{target}); a shorter card beats a losing slot')
            continue
        for cand in (bench.get(key) or []):
            if len(picks) >= target:
                break
            lbl = str(cand.get('label') or cand.get('pick') or '')[:46]
            is_prop = str(cand.get('type') or '').lower() == 'prop'
            bk = _card_bet_key(cand, gid_of_game)
            if bk and bk in have_keys:
                print(f'    ↻ {where}floor SKIP {lbl!r} — the card already '
                      f'holds that bet')
                continue
            cg = str(cand.get('game_id') or '')
            if not is_prop and cg and cg in have_games:
                print(f'    ↻ {where}floor SKIP {lbl!r} — the card already '
                      f'plays game {cg}')
                continue
            pl = _card_player_of(cand)
            if is_prop and pl and pl in have_players:
                print(f'    ↻ {where}floor SKIP {lbl!r} — {pl} is already '
                      f'on the card')
                continue
            if _card_market_blocked(cand):
                print(f'    ↻ {where}floor SKIP {lbl!r} — '
                      f'CARD_INELIGIBLE_MARKETS')
                continue
            # ── the floor takes a STRICTER bar than an earned slot ──
            # drop_overjuiced_ml below allows down to CARD_ML_JUICE_MAX
            # (-300), which is the right bar for a pick that WON its slot
            # on merit. A floor fill is a weaker claim -- it is there
            # because a slot would otherwise be empty -- so it takes the
            # unified floor's bar instead, and that comment settles it:
            # "a -250 ML needs 71.4% to break even. Filling a slot with
            # one is worse than leaving the slot empty." Same argument,
            # same number, and nothing about it is surface-specific
            # ([[feedback_universal_vs_sport_specific]]).
            _px = cand.get('odds')
            try:
                _pxf = float(_px)
            except (TypeError, ValueError):
                _pxf = None
            # An UNPRICED fill cannot be graded for ROI at all, so it
            # cannot be assessed later -- which is the whole point of the
            # bench. The unified floor refuses these for the same reason.
            if _pxf is None or abs(_pxf) < 100:
                print(f'    ↻ {where}floor SKIP {lbl!r} — no usable price '
                      f'({_px!r}); an ungradeable fill cannot be assessed')
                continue
            if (str(cand.get('type') or '').lower() == 'ml'
                    and _pxf <= CARD_FLOOR_ML_MAX):
                print(f'    ↻ {where}floor SKIP {lbl!r} — {_pxf:+.0f} is '
                      f'past the floor ML bar ({CARD_FLOOR_ML_MAX:+.0f}); '
                      f'an empty slot beats a heavy favourite')
                continue
            kept = drop_overjuiced_ml([cand], f'{where}floor: ')
            if kept and validate is not None:
                kept = validate(kept)
            if not kept:
                print(f'    ↻ {where}floor SKIP {lbl!r} — a downstream gate '
                      f'would remove it, so filling with it is not a fill')
                continue
            cand = kept[0]
            picks.append(cand)
            added.append((key, lbl, roi, n))
            if bk:
                have_keys.add(bk)
            if cg:
                have_games.add(cg)
            if pl:
                have_players.add(pl)
            print(f'    🪑 {where}floor +{lbl!r} from the {key.upper()} rung '
                  f'(that surface measures {roi} on n={n})')
    if not added and _stage_held:
        print(f'  🪑 {where}{len(picks)} picks, floor {floor} — the bench '
              f'holds only {"/".join(sorted(_stage_held))} candidates and '
              f'the card is already at the weak-rung limit '
              f'({weak_floor}); held back ON PURPOSE, not refused')
    elif not added:
        print(f'  🪑 {where}{len(picks)} picks, floor {floor} — every bench '
              f'candidate was refused by a rule above; card stays short')
    elif len(picks) < floor:
        print(f'  🪑 {where}floor filled {len(added)} slot(s) and stopped at '
              f'{len(picks)} of {floor} (weak-rung limit {weak_floor}) — '
              f'short on purpose, not by accident')
    else:
        print(f'  🪑 {where}floor filled {len(added)} slot(s) to reach '
              f'{len(picks)}: '
              + ', '.join(f'{l!r}<-{k}' for k, l, _r, _n in added))
    return picks


def _card_market_blocked(pick):
    """True when this (sport, market) must not reach the curated card."""
    sp = str(pick.get('sport') or '').upper()
    pt = str(pick.get('type') or '').lower()
    mk = ('rl' if pt in ('rl', 'spread', 'runline', 'puckline')
          else 'total' if pt in ('total', 'over/under')
          else 'ml' if pt == 'ml' else pt)
    return (sp, mk) in CARD_INELIGIBLE_MARKETS


def today_et():
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime("%Y-%m-%d")


def sb_get(path, params=None):
    qs = "&".join(f"{k}={v}" for k, v in (params or {}).items())
    url = f"{SUPABASE_URL}/rest/v1/{path}{'?' if qs else ''}{qs}"
    r = requests.get(url, headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}, timeout=15)
    return r.json() if r.status_code == 200 else []


def sb_get_all(path, params=None, page=1000):
    """sb_get, but follows PostgREST's row cap instead of stopping at it.

    ══ 2026-11-05 · THE CAP TRUNCATED THE RECAP LOOKUP ══
    PostgREST returns at most 1,000 rows and says nothing about it, so
    sb_get silently hands back a PREFIX of the answer. On 2026-11-04 there
    were 1,987 graded NBA props; the recap's prop lookup got the first
    1,000, which happened to contain Paul George and not Meleek Thomas or
    Scottie Barnes. So one card leg resolved and two sat Pending, and the
    recap read 0-2 with 2 pending on a card that went 2-2.

    A truncated lookup is indistinguishable from an ungraded pick, which
    is what made this read as a grading failure for two days. Same cap
    that starved the NCAAB panel (project_ncaab_panel_live_1103).
    """
    out, offset = [], 0
    while True:
        p = dict(params or {})
        p['limit'] = str(page)
        p['offset'] = str(offset)
        batch = sb_get(path, p)
        if not isinstance(batch, list) or not batch:
            return out
        out.extend(batch)
        if len(batch) < page:
            return out
        offset += page


def fetch_tier_rates():
    """Pull live audited tier rates from mlb_tier_calibration.

    2026-08-12 REWRITE — HONEST SAMPLE-SIZE FIX:
    Prior version hardcoded window_label='30d'. That fetched TINY samples
    for low-volume cohorts (NRFI PRIME 30d = n=8, YRFI 30d = n=41), then
    surfaced them as PRIME hit rates on the sweat card — 62.5% on n=8 has
    a ±30pp confidence interval. Misleading users into thinking a coin
    flip is a PRIME lock.

    New logic: prefer 'std' (lifetime) window as source of truth. Fall
    back to 30d only if lifetime is missing. Skip 7d entirely (n<10 for
    NRFI/YRFI cohorts). Result: sweat card shows honest lifetime hit
    rates on the samples that are statistically meaningful.

    Also filters to TODAY's computed_date to avoid the 1k-row pagination
    limit that killed yrfi_lean_le40 lookup in the 5/22 incident.
    """
    today = today_et()
    # Pull ALL windows for today — prefer std, fall back to 30d
    rows = sb_get("mlb_tier_calibration", {
        "window_label": "in.(std,30d)",
        "sport": "eq.mlb",
        "computed_date": f"eq.{today}",
        "select": "tier,hits,total,hit_rate,window_label",
    })
    if not rows:
        rows = sb_get("mlb_tier_calibration", {
            "window_label": "in.(std,30d)",
            "sport": "eq.mlb",
            "select": "tier,hits,total,hit_rate,window_label,computed_date",
            "order": "computed_date.desc",
            "limit": "500",
        })
    # Split by window, then prefer std
    std_rows = {r["tier"]: r for r in rows if r.get("window_label") == "std"}
    d30_rows = {r["tier"]: r for r in rows if r.get("window_label") == "30d"}
    seen = {}
    for tier in set(list(std_rows.keys()) + list(d30_rows.keys())):
        # std wins if it exists AND has meaningful sample (n>=20)
        s = std_rows.get(tier)
        if s and (s.get("total") or 0) >= 20:
            seen[tier] = s
        else:
            # fallback: 30d, or std even if small
            seen[tier] = d30_rows.get(tier) or s
    return seen


def count_mlb_games_today():
    """Count MLB games on today's slate via mlb_game_context."""
    today = today_et()
    rows = sb_get("mlb_game_context", {"game_date": f"eq.{today}", "select": "game_id"})
    return len(rows)


def count_ctx_games_today(table):
    """Count today's games in any sport's *_game_context table.

    2026-09-28: added so the slate-density check can see NFL / NCAAF /
    NHL / NCAAB. Returns 0 rather than raising when a table does not
    exist yet (NCAAB has no context table until its pipeline ships), so a
    missing sport can never take the card down with it.
    """
    today = today_et()
    try:
        rows = sb_get(table, {"game_date": f"eq.{today}", "select": "game_id"})
        return len(rows) if isinstance(rows, list) else 0
    except Exception:
        return 0


def count_nba_games_today():
    """Count NBA games today via nba_game_results (unresolved = today's slate)."""
    today = today_et()
    rows = sb_get("nba_game_results", {
        "game_date": f"eq.{today}",
        "home_score": "is.null",
        "select": "game_id",
    })
    return len(rows)


def count_ufc_events_within(days=3):
    """Count UFC events with cards within the next `days` days."""
    today = today_et()
    horizon = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
    rows = sb_get("ufc_picks", {
        "event_date": f"gte.{today}",
        "select": "event_date",
        "order": "event_date.asc",
        "limit": "5",
    })
    # Filter horizon client-side since sb_get's dict-based query string
    # collapses duplicate keys.
    within = [r for r in rows if r.get("event_date") and r["event_date"] <= horizon]
    return 1 if within else 0


def compute_slate_density():
    """Determine which content branch the Sweat Card should render.

    Returns a dict with:
      mode: 'empty' | 'thin' | 'standard' | 'overload'
      active_sports: list[str]
      total_games: int
      counts: dict[sport, int]

    The mode drives content padding decisions in build_card():
      - empty: no slate at all → audit roll-up + next event preview
      - thin: 1 sport active, ≤8 games → existing content + audit padding
      - standard: 2-3 sports OR 9-24 games → current behavior, no padding needed
      - overload: 4+ sports OR 25+ games → cap N picks per sport, sport-filter UI hint

    ══ 2026-09-28 · THE OTHER FOUR SPORTS ARE NOW WIRED ══

    This counted MLB and NBA only, and its own docstring said "NCAAB, NFL,
    NCAAF, NHL not yet wired — added when those pipelines ship." They have
    all shipped, and the bill came due the morning after MLB's regular
    season ended:

        Slate density: empty | active=[] | games=0 | counts={'MLB': 0, 'NBA': 0}

    Andy, 9:26am 9/28: "dont see a sweat card in app or POTD." There WAS a
    slate — an NFL Monday-nighter carrying a live pick — but the card
    counted two sports, saw zero, declared the day empty and published
    nothing. Exactly the failure logged as project_sweat_card_multisport_921
    ("Card breaks when MLB ends").

    Counted off each sport's own context table, which is where its picks
    live, so a sport is "active" here on the same basis the card would
    actually draw from it. NBA keeps its results-table count because its
    context table is not populated this far out of season.
    """
    counts = {
        "MLB": count_mlb_games_today(),
        "NBA": count_nba_games_today(),
        "NFL": count_ctx_games_today("nfl_game_context"),
        "NCAAF": count_ctx_games_today("ncaaf_game_context"),
        "NHL": count_ctx_games_today("nhl_game_context"),
        "NCAAB": count_ctx_games_today("ncaab_game_context"),
    }
    ufc_pending = count_ufc_events_within(days=3)
    active = [s for s, n in counts.items() if n > 0]
    if ufc_pending:
        active.append("UFC")
    total = sum(counts.values())

    if total == 0 and not ufc_pending:
        mode = "empty"
    elif len(active) <= 1 and total <= 8:
        mode = "thin"
    elif len(active) >= 4 or total >= 25:
        mode = "overload"
    else:
        mode = "standard"

    return {
        "mode": mode,
        "active_sports": active,
        "total_games": total,
        "counts": counts,
    }


def fetch_audit_roll_up():
    """Pull a roll-up of the most-bettable audited cohorts across windows.

    Returns the cohort summaries the app can lead with on thin/empty days.
    Filters to cohorts with n >= 10 (enough sample to be meaningful)."""
    rows = sb_get("mlb_tier_calibration", {
        "window_label": "in.(7d,30d,std)",
        "sport": "eq.mlb",
        "tier": "in.(nrfi_prime_90_94,yrfi_lean_le40,confluence_prime_ge4,autofade_dog_high_conv,total_extreme_under_ge3)",
        "select": "tier,window_label,hits,total,hit_rate",
    })
    by_tier = {}
    for r in rows:
        if (r.get("total") or 0) < 10:
            continue
        by_tier.setdefault(r["tier"], {})[r["window_label"]] = {
            "hits": r["hits"],
            "total": r["total"],
            "hit_rate": r["hit_rate"],
        }
    return by_tier


def fetch_yesterday_recap():
    """Yesterday's POTD + Dawg + full top_8 results for the Receipts tab.

    2026-05-24 extended to include the full top_8 grade (was POTD+DotD
    only). Receipts tab now shows the actual W/L breakdown not just the
    two anchor picks. Pulls from yesterday's sweat_card cache which the
    resolver writes top_8 results into nightly."""
    today = today_et()
    yesterday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    recap = {"date": yesterday}

    # Dawg result — daily_dawg has `result` column (not result_status).
    # 2026-09-08 col-name fix (was 42703-ing every card build).
    dawg_rows = sb_get("daily_dawg", {
        "game_date": f"eq.{yesterday}",
        "select": "team,matchup,result,tier",
    })
    if dawg_rows:
        recap["dawg"] = dawg_rows[0]

    # POTD result via best_bet cache row
    # ══ 2026-11-03 · THE POTD LABEL WAS NULL ON EVERY CARD EVER BUILT ══
    # ANDY: "yesterday sweat card recap is missing the POTD grade as well".
    #
    # This read `d.get("pick") or d.get("recommended")`. Neither key exists.
    # Counted across all 201 best_bet_* rows in jerry_cache:
    #     pick            0 rows
    #     recommended     0 rows
    #     leanDisplay   148 rows   <- where the label actually lives
    # So recap.potd.pick has been None since the field was added, and the
    # home screen could not name yesterday's play even once it was graded.
    # feedback_dict_get_on_a_guessed_column — a .get() on a guessed key is
    # indistinguishable from an absent value.
    #
    # And the RESULT read here is a point-in-time copy. The card builds in
    # the afternoon; grade_potd runs in nightly_cross_sport BEFORE the NBA
    # and NHL resolvers write their finals (measured 2026-11-03: grade_potd
    # 17:58, nba_game_results resolved_at 19:08), so at build time
    # yesterday's non-MLB POTD is still 'Pending' and nothing re-reads it
    # here. daily_best_bet_history is the surface resolve/grade actually
    # settle and the surface the Receipts calendar renders, so prefer it and
    # keep the cache blob as the fallback for dates it predates.
    potd_rows = sb_get("jerry_cache", {
        "game_id": f"eq.best_bet_{yesterday}",
        "select": "data,narrative",
    })
    if potd_rows:
        d = potd_rows[0].get("data") or {}
        recap["potd"] = {
            "matchup": d.get("matchup") or d.get("game"),
            "pick": (d.get("pick") or d.get("recommended")
                     or d.get("leanDisplay") or d.get("lean")),
            "result": d.get("result_status") or d.get("result"),
        }
    _potd_hist = sb_get("daily_best_bet_history", {
        "bet_date": f"eq.{yesterday}",
        "select": "sport,game,lean,result,odds_american",
    }) or []
    if _potd_hist:
        _h = _potd_hist[0]
        _r = recap.setdefault("potd", {})
        # The graded surface wins on result and fills anything the blob left
        # blank; never blank out a value the blob already had.
        if _h.get("result"):
            _r["result"] = _h["result"]
        _r["pick"] = _r.get("pick") or _h.get("lean")
        _r["matchup"] = _r.get("matchup") or _h.get("game")
        _r["sport"] = _r.get("sport") or _h.get("sport")
        if _h.get("odds_american") is not None:
            _r.setdefault("odds", _h["odds_american"])

    # ══ 2026-11-09 · A NO PLAY MUST NOT CARRY A TEAM OR A PRICE ═════════
    # ANDY: "on yesterday sweat card recap i see celtics as potd pick but
    # then says no pick so which is it". Both were on the tile, and both came
    # from here. 2026-11-08 was a discipline pass -- the Celtics POTD was
    # VOIDed by the coherence gate and replaced -- but
    # daily_best_bet_history still holds game='Boston Celtics @ Milwaukee
    # Bucks' and odds_american=-110 on that no-play row, and the two blocks
    # above copy both into the recap beside pick='No Play'. So the home
    # screen named a team and quoted a price for a bet that never existed.
    #
    # Measured over the last 60 POTD history rows: 15 are no-plays, 5 carry a
    # matchup and 6 carry a price (-110 x5, -143 x1). Not a one-off. Worse,
    # 2026-10-10 has lean='Chicago White Sox @ Cleveland Guardians' -- the
    # PICK field holding a matchup -- so the tile printed a matchup AS the
    # pick at -143.
    #
    # The -110 is the same fabrication as feedback_flat_110_inflates_every_ml
    # _figure and feedback_consensus_line_must_be_posted: a default price is
    # not a price. It cannot reach the record (surface_records counts only
    # W/L/P, verified 86-71-4 = picks_count 161), but it is read by a human.
    _r = recap.get("potd")
    if isinstance(_r, dict) and _r:
        _res = str(_r.get("result") or '').strip().upper().replace('-', '_').replace(' ', '_')
        _pick_txt = str(_r.get("pick") or '')
        _is_noplay = (_res in ('NO_PICK', 'NO_ACTION', 'NO_PLAY')
                      or 'no play' in _pick_txt.lower()
                      or 'no games' in _pick_txt.lower())
        if _is_noplay:
            # A pick field holding a MATCHUP is not a pick.
            if (not _pick_txt) or ' @ ' in _pick_txt:
                _r["pick"] = 'No Play (discipline pass)'
            # Keep what we passed on for the audit trail, out of the slot the
            # tile renders as the play.
            if _r.get("matchup"):
                _r["passed_on"] = _r["matchup"]
            _r["matchup"] = None
            _r.pop("odds", None)
            _r["no_play"] = True

    # Full top_8 graded list — populated by resolve_game_results.py nightly.
    # Lets the app show the full receipts unit (W/L per pick) not just
    # the two anchor picks (POTD + DotD).
    y_card_rows = sb_get("jerry_cache", {
        "cache_key": f"eq.sweat_card_{yesterday}",
        "select": "data",
    })
    if y_card_rows:
        y_data = y_card_rows[0].get("data") or {}
        # 2026-10-09 · THE RECAP WAS MLB-ONLY. Andy: "yesterday sweat card
        # college football games and possibly others plays are not showing on
        # yesterday recap on sweat card why, also the sharp says 0-1 yesterday
        # but there were like 6 plays".
        #
        # Measured on sweat_card_2026-10-08, which stores three lists:
        #     top_8             1 entry   (MLB only)
        #     football_picks    4 entries (all NCAAF, correctly graded)
        #     unified_top_picks 5 entries (ALL sports, correctly graded)
        # This function read top_8, so the recap showed ONE play and summarised
        # it "0-1" while four graded NCAAF plays and a winning NHL play sat in
        # the sibling fields. Nothing was mis-graded — the receipts were right
        # (Liberty WIN, WKU WIN, ARST LOSS, UTSA LOSS, CHW LOSS = 2-3). The
        # recap was reading the wrong field.
        #
        # unified_top_picks is the all-sport list the card already composes and
        # already resolves, so this needs no new grading path. top_8 remains
        # the fallback for older cached cards that predate it, which is why the
        # selection is a fallback chain rather than a swap.
        # ══ 2026-10-25 · THE 10-09 FIX WAS CONDITIONAL ON A FIELD THAT
        #                 STOPPED BEING WRITTEN, SO THE BUG CAME BACK ══
        # Andy: "yesterday sweat card recap on home page now says 1-1 and has
        # no college football plays".
        #
        # The chain above prefers unified_top_picks and falls back to top_8.
        # sweat_card_2026-10-24 carries NO unified_top_picks at all — its keys
        # are top_8 (2 entries, both MLB) and football_picks (5 entries, all
        # NCAAF). So the fallback fired, the recap read 2 MLB legs, and
        # reported "1-1" while five graded NCAAF plays sat in the sibling
        # field. That is precisely the defect the comment above describes,
        # reintroduced by its own fallback.
        #
        # A preference chain is the wrong shape here. Whether a given card
        # vintage wrote unified_top_picks, top_8, football_picks or some
        # combination is not something the recap should have to know, and
        # picking ONE of them is how a sport goes missing. UNION all three and
        # dedupe by label, so the recap is sport-blind by construction and
        # cannot regress again when a writer changes which key it fills.
        _seen, y_picks = set(), []
        for _src in ('unified_top_picks', 'top_8', 'football_picks'):
            _lst = y_data.get(_src)
            if not isinstance(_lst, list):
                continue
            for _e in _lst:
                if not isinstance(_e, dict):
                    continue
                _k = str(_e.get('label') or '').strip().lower()
                if not _k or _k in _seen:
                    continue
                _seen.add(_k)
                y_picks.append(_e)
        print(f'     recap legs from yesterday: {len(y_picks)} '
              f'(unified={len(y_data.get("unified_top_picks") or [])} '
              f'top_8={len(y_data.get("top_8") or [])} '
              f'football={len(y_data.get("football_picks") or [])})')
        if isinstance(y_picks, list) and y_picks:
            # Overlay live prop results so the recap reflects current
            # grading state. Yesterday's card top_8 was written at
            # midnight while many late games were still pending; props
            # graded by the morning resolve cron never flowed back into
            # the stored card. Without this overlay, the Recap tab
            # shows "Pending" for picks that actually won/lost hours
            # ago (6/13 Misiorowski ER Under stuck as Pending on a CG
            # shutout was the trigger). Match by player_name + prop
            # parsed from the original label.
            # 2026-09-14: also pull NFL props. Prior code only queried
            # mlb_pipeline_props → NFL top_8 picks (Caleb Williams pass_attempts
            # on 9/13's Sweat Card was rank 1, stayed "Pending" all week even
            # after NFL prop grader ran) fell through to the stored "Pending"
            # cache value. NCAAF has no props surface. Union the two prop
            # tables into a single lookup keyed by (player_name, prop_type).
            live_props = sb_get_all("mlb_pipeline_props", {
                "game_date": f"eq.{yesterday}",
                "result": "not.is.null",
                "select": "player_name,prop_type,prop_line,direction,result",
            }) or []
            live_props_nfl = sb_get_all("nfl_pipeline_props", {
                "game_date": f"eq.{yesterday}",
                "result": "not.is.null",
                "select": "player_name,prop_type,prop_line,direction,result",
            }) or []
            # ══ 2026-11-05 · THE SAME BUG, TWO SPORTS LATER ══
            # The 2026-09-14 note above added NFL because "prior code only
            # queried mlb_pipeline_props" and a Caleb Williams prop stayed
            # Pending all week. NBA and NHL were never added, so every
            # basketball and hockey prop on the recap could ONLY stay
            # Pending, forever, no matter how well it graded.
            #
            # Measured on 2026-11-04: the card went 2-2 (Paul George PRA
            # UNDER 32.5 Loss on 33, Meleek Thomas PTS UNDER 12.5 Win on 9,
            # Scottie Barnes PRA UNDER 36.5 Win on 29) and the recap read
            # "0-1, 3 pending" because all three props were NBA. The
            # receipt_lookup above could not cover for it either: prop
            # receipts live on surface='prop_jerry', not 'sweat_card'.
            #
            # Union every sport that HAS a props table, by table name, so
            # the next sport to get one does not reintroduce this.
            # feedback_fix_every_writer_to_the_table,
            # feedback_universal_vs_sport_specific.
            live_props_other = []
            for _pt in ("nba_pipeline_props", "nhl_pipeline_props"):
                live_props_other += sb_get_all(_pt, {
                    "game_date": f"eq.{yesterday}",
                    "result": "not.is.null",
                    "select": "player_name,prop_type,prop_line,direction,result",
                }) or []
            # ══ 2026-10-07 · THE RECEIPT IS THE GRADED RECORD ══
            # Andy: "yesterday recap sweat card still not reflect correct
            # record?" It did not, for two reasons, and both are below.
            #
            # (1) _resolved_result RETURNS EARLY on any stored non-Pending
            #     result, so a wrong grade frozen into yesterday's cached card
            #     was permanent on the recap no matter how many times the card
            #     rebuilt. Yamamoto Over 17.5 Outs sat at "Loss" while the box
            #     score said 21 outs.
            # (2) The fallback resolves against mlb_pipeline_props, which is
            #     deleted and rebuilt during the day. Yastrzemski Under 0.5
            #     Hits has NO prop row at all any more, so it could only ever
            #     stay "Pending" — it actually went 0-for, a WIN.
            #
            # public_receipts is the immutable graded ledger: frozen identity,
            # DB-enforced, and `result` is one of the three columns grading is
            # allowed to write. It is the only source that is both correct and
            # cannot be churned out from under this. So it is consulted FIRST,
            # keyed on the exact label the card published, and the mutable
            # prop tables stay as the fallback for anything with no receipt.
            #
            # Yesterday's recap goes 2-1 (1 pending) -> 4-0 on this.
            receipt_lookup = {}
            for _rc in (sb_get("public_receipts", {
                    "game_date": f"eq.{yesterday}",
                    "surface": "eq.sweat_card",
                    "select": "pick_label,result",
            }) or []):
                _lbl = (_rc.get("pick_label") or "").strip().lower()
                _res = (_rc.get("result") or "").strip()
                if _lbl and _res:
                    receipt_lookup[_lbl] = _res.title()

            # Build lookup keyed by (player_name_lower, prop_type_lower)
            prop_lookup = {}
            # ══ 2026-10-04 · REGISTER THE COMPLEMENT ══
            # Andy: "Ohtani still not resolved on yesterday's sweat card, it
            # won." It did — hits UNDER 1.5, he finished on 1. But the card
            # published hits_under while mlb_pipeline_props only ever held the
            # hits_OVER row, and this lookup demands an exact prop_type. So
            # Ohtani and Kim both sat Pending while Hagen Smith and Robbie Ray
            # resolved, purely because their exact rows happened to exist.
            #
            # At one line the two directions are exact opposites: over 1.5 LOST
            # means under 1.5 WON. The table already carries the answer, so
            # register both keys and invert. Push stays Push.
            #
            # The 10-01 receipts fallback below could not cover this either —
            # it filters prop_type NOT NULL, and sweat_card receipts carry NULL
            # there because public_receipts refuses writes to claim columns.
            _FLIP = {'win': 'Loss', 'loss': 'Win', 'push': 'Push'}
            for p in (list(live_props) + list(live_props_nfl)
                      + list(live_props_other)):
                _pt = (p.get("player_name") or "").lower()
                _ty = (p.get("prop_type") or "").lower()
                _res = p.get("result")
                prop_lookup[(_pt, _ty)] = _res
                if '_' in _ty and _res:
                    _stem, _dir = _ty.rsplit('_', 1)
                    _opp = {'over': 'under', 'under': 'over'}.get(_dir)
                    _inv = _FLIP.get(str(_res).strip().lower())
                    # Never overwrite a real row with a derived one.
                    if _opp and _inv and (_pt, f'{_stem}_{_opp}') not in prop_lookup:
                        prop_lookup[(_pt, f'{_stem}_{_opp}')] = _inv

            # ══ 2026-10-01 · FALL BACK TO public_receipts ══
            # The overlay above can only resolve a pick that still has a row in
            # a prop table. A published pick whose SOURCE row was later
            # regenerated has no such row, so the stored "Pending" survives
            # forever and the home-page recap shows it indefinitely.
            #
            # Measured today: the 9/30 card published 'J.T. Realmuto Under 0.5
            # Hits' and 'Ha-Seong Kim Under 0.5 Hits' as PRIME. Their
            # prop_jerry_reads source rows (124044/124045) were regenerated as
            # 1243xx — which contain neither player — and mlb_pipeline_props has
            # no 9/30 hits_under row for either, so BOTH sat Pending while every
            # other pick on the card had graded. Andy reported it twice.
            #
            # public_receipts is the canonical ledger of what was actually
            # published (project_public_receipts_integrity_918), so it is the
            # right backstop. Added only where the prop tables have nothing, so
            # live prop grading still wins. Case differs between the two
            # surfaces — receipts store WIN/LOSS, prop tables Win/Loss — so
            # normalise, or the app renders two spellings of the same outcome
            # (feedback_result_column_is_title_case).
            receipts = sb_get_all("public_receipts", {
                "game_date": f"eq.{yesterday}",
                "result": "not.is.null",
                "prop_type": "not.is.null",
                "select": "player_name,prop_type,result",
            }) or []
            for p in receipts:
                k = ((p.get("player_name") or "").lower(),
                     (p.get("prop_type") or "").lower())
                if k in prop_lookup and prop_lookup[k]:
                    continue
                res = str(p.get("result") or "").strip()
                prop_lookup[k] = res.title() if res else None

            def _resolved_result(pick):
                """Return the live-graded result if we can match this top_8
                pick back to mlb_pipeline_props; else fall through to stored."""
                stored = pick.get("result")
                label = (pick.get("label") or "").strip()
                # The graded ledger outranks whatever was frozen into the
                # card. Checked BEFORE the early return, because the stale
                # value we most need to correct is a confident wrong one.
                _from_receipt = receipt_lookup.get(label.lower())
                # ══ 2026-10-18 · A NON-RESULT MUST NOT OUTRANK A RESULT ══
                # The ledger outranking the frozen card is right, but Void and
                # NO_ACTION are not grades - they are withdrawals, and they
                # were winning this comparison. Yesterday's POTD (Nick Martinez
                # Over 3.5 HA) LOST and the recap showed it as Void, because
                # the deduplicated copy of that pick had been voided on purpose
                # and its label still matched here. That reported 3-2 for a
                # 3-3 day: a loss hidden as a void, which flatters the record.
                # Every postponement and every deduped duplicate would do the
                # same, so the skip list has to name them.
                if _from_receipt and _from_receipt not in (
                        "Pending", "pending", "Void", "VOID", "void",
                        "NO_ACTION", "No Action", "no_action"):
                    return _from_receipt
                if stored and stored not in ("Pending", "pending", None, ""):
                    return stored
                if not label:
                    return stored
                # ══ A GAME PICK MUST NOT STAY PENDING FOREVER ══════════════
                # 2026-10-25. receipt_lookup is keyed on the LABEL, so when
                # the card displays one side and the receipt holds the other
                # the lookup misses and the leg stays Pending for good.
                # Yesterday's recap read 2-1 with THREE stuck pending --
                # UCF +7.5, Minnesota +7.5 and Michigan +7.5, all three
                # WINNERS -- because their receipts say BYU -7.5, Iowa -7.5
                # and Indiana -7.5. The true card was 5-1.
                #
                # A spread/total pick carries everything needed to grade
                # itself: the team and number are in the label, the matchup is
                # in `game`. So parse it by SHAPE and grade off the box score
                # rather than hoping a label matches
                # (feedback_parse_a_pick_by_shape_not_vocabulary). This is a
                # fallback only -- a real graded receipt still wins above.
                _bs = _grade_from_box(label, pick.get("game"))
                if _bs:
                    return _bs
                # Labels look like "Jacob Misiorowski Under 1.5 er under"
                # — try suffix prop_type match. Also handle NFL labels
                # like "Caleb Williams Over 32.5 Pass Attempts" whose
                # suffix is a space-separated stat name (not underscore).
                # 2026-09-14: strip trailing "(Jerry 95/100)" parenthetical
                # first — NFL prop labels routinely include it and the
                # endswith(pt_human) match otherwise never fires.
                import re as _re
                label_clean = _re.sub(r'\s*\([^)]*\)\s*$', '', label).strip()
                low = label_clean.lower()
                # 2026-09-14: added NFL prop_types + also try each stat's
                # display-name form (space-separated, not underscore). NFL
                # labels are "... Over 32.5 Pass Attempts" not "pass attempts_over".
                _pt_specs = [
                    # MLB (underscore convention matches label suffix)
                    ("er_over", "er over"), ("er_under", "er under"),
                    ("ks_over", "ks over"), ("ks_under", "ks under"),
                    ("ha_over", "ha over"), ("ha_under", "ha under"),
                    ("bb_over", "bb over"), ("bb_under", "bb under"),
                    ("outs_over", "outs over"), ("outs_under", "outs under"),
                    ("hits_over", "hits over"), ("hits_under", "hits under"),
                    # ══ 2026-10-01 · MLB LABELS ALSO COME IN HUMAN FORM ══
                    # Every MLB spec above assumes the label ENDS with the
                    # underscore-ish suffix ("... Under 1.5 er under"). The card
                    # also writes the NFL-style human form — "J.T. Realmuto
                    # Under 0.5 Hits" — which ends with "hits", matching none of
                    # them. So those picks never resolved: both 9/30 hits_under
                    # PRIMEs sat Pending on the home page while every other pick
                    # graded, and no amount of fixing the LOOKUP helped because
                    # the label never produced a prop_type to look up.
                    #
                    # ORDER IS LOAD-BEARING: the loop breaks on the first
                    # direction-valid endswith match, and "earned runs" itself
                    # ends with "runs". Specific suffixes MUST precede the bare
                    # ones or an ER prop resolves as a runs prop.
                    ("er_over", "earned runs"), ("er_under", "earned runs"),
                    ("ha_over", "hits allowed"), ("ha_under", "hits allowed"),
                    ("total_bases_over", "total bases"),
                    ("total_bases_under", "total bases"),
                    ("runs_over", "runs scored"), ("runs_under", "runs scored"),
                    ("hits_over", "hits"), ("hits_under", "hits"),
                    ("ks_over", "strikeouts"), ("ks_under", "strikeouts"),
                    ("outs_over", "outs"), ("outs_under", "outs"),
                    ("bb_over", "walks"), ("bb_under", "walks"),
                    ("rbis_over", "rbis"), ("rbis_under", "rbis"),
                    ("runs_over", "runs"), ("runs_under", "runs"),
                    # NFL — label ends with the human stat name only
                    # (direction "Over/Under" comes before). Match on the
                    # human suffix like "pass attempts".
                    ("pass_attempts_over", "pass attempts"),
                    ("pass_attempts_under", "pass attempts"),
                    ("pass_yds_over", "pass yds"), ("pass_yds_under", "pass yds"),
                    ("pass_yds_over", "passing yards"), ("pass_yds_under", "passing yards"),
                    ("pass_tds_over", "pass tds"), ("pass_tds_under", "pass tds"),
                    ("pass_tds_over", "pass touchdowns"), ("pass_tds_under", "pass touchdowns"),
                    ("pass_completions_over", "pass completions"),
                    ("pass_completions_under", "pass completions"),
                    ("pass_interceptions_over", "interceptions"),
                    ("pass_interceptions_under", "interceptions"),
                    ("rush_yds_over", "rush yds"), ("rush_yds_under", "rush yds"),
                    ("rush_yds_over", "rushing yards"), ("rush_yds_under", "rushing yards"),
                    ("rush_tds_over", "rush tds"), ("rush_tds_under", "rush tds"),
                    ("rush_attempts_over", "rush attempts"),
                    ("rush_attempts_under", "rush attempts"),
                    ("rush_attempts_over", "carries"), ("rush_attempts_under", "carries"),
                    ("rec_yds_over", "rec yds"), ("rec_yds_under", "rec yds"),
                    ("rec_yds_over", "receiving yards"), ("rec_yds_under", "receiving yards"),
                    ("rec_tds_over", "rec tds"), ("rec_tds_under", "rec tds"),
                    ("receptions_over", "receptions"),
                    ("receptions_under", "receptions"),
                ]
                for pt, pt_human in _pt_specs:
                    # direction check — NFL labels have Over/Under before the
                    # stat name; MLB labels have them at start (e.g.,
                    # "Player Under 1.5 er under" — the "under" IS the last
                    # token). Both approaches fall out from endswith(pt_human).
                    if low.endswith(pt_human):
                        # Direction sanity: pt says over/under, label must have
                        # matching Over or Under somewhere (stops "pass tds"
                        # under from matching a "pass tds" over prop).
                        if pt.endswith('_over') and 'over' not in low: continue
                        if pt.endswith('_under') and 'under' not in low: continue
                        # Player name is everything before the line + dir tokens.
                        # Strip trailing "Over/Under N.N <pt_human>" pattern.
                        # 2026-09-14: use label_clean (parenthetical stripped)
                        # so rfind indexes align with the low string.
                        name_part = label_clean[: low.rfind(pt_human)].strip()
                        # Remove trailing "Over 1.5" / "Under 0.5"
                        toks = name_part.rsplit(" ", 2)
                        if len(toks) >= 2 and toks[-2] in ("Over", "Under"):
                            name_part = " ".join(toks[:-2]).strip()
                        live = prop_lookup.get((name_part.lower(), pt))
                        if live:
                            return live
                        break
                # ══ 2026-11-05 · THE STAT IS NOT ALWAYS A SUFFIX ══
                # Every spec above is matched with low.endswith(pt_human),
                # which assumes the label reads "<player> <Over|Under> <line>
                # <stat>" -- the MLB and NFL shape. The NBA card writes
                # "Paul George PRA UNDER 32.5": stat BEFORE the direction,
                # line LAST. So those labels end in a NUMBER and can never
                # match any suffix, no matter how many stats are added to the
                # list -- and the list has no basketball or hockey stats
                # either. On 2026-11-04 the card went 2-2 and the recap read
                # "0-1, 3 pending" because all three props were NBA.
                #
                # That hand-kept vocabulary is also the shape
                # feedback_a_blocklist_duplicating_a_lookup_table warns
                # about: ~60 entries restating what the prop tables already
                # hold. prop_lookup is already keyed by the REAL prop_type,
                # so resolve against those keys instead of a literal list.
                #
                # Matched by SHAPE: take the direction from the label, then
                # accept a prop_type for this player only when its stem
                # appears in the label as a whole token. A unique hit is
                # required -- "pts" and "pra" are different bets and guessing
                # between them would put a fabricated grade on the recap
                # (feedback_grade_the_side_we_published).
                _dir = ('under' if 'under' in low
                        else 'over' if 'over' in low else None)
                if _dir:
                    _toks = set(_re.findall(r'[a-z0-9]+', low))
                    _hits = {
                        _v for (_pl, _ty), _v in prop_lookup.items()
                        if _v and _ty.endswith('_' + _dir)
                        and _pl and _pl in low
                        and _ty[: -(len(_dir) + 1)] in _toks
                    }
                    if len(_hits) == 1:
                        return _hits.pop()
                return stored

            recap["top_8"] = [
                {
                    "rank": p.get("rank"),
                    "tier": p.get("tier"),
                    "label": p.get("label"),
                    "result": _resolved_result(p),
                    "game": p.get("game"),
                }
                for p in y_picks
            ]
            # Backfill POTD + DotD results from the top_8 entries. The
            # best_bet cache row doesn't get its result field populated
            # by the resolver (the resolver writes per-pick into top_8),
            # so the standalone POTD/DotD lines on the recap previously
            # showed without a W/L. 2026-05-24: pull from top_8 by type.
            # 2026-09-14: use _resolved_result() so NFL-prop POTDs pick up
            # the live-graded result from nfl_pipeline_props instead of
            # the frozen "Pending" written at lock time.
            potd_pk = next((p for p in y_picks if p.get("type") == "POTD"), None)
            if potd_pk and recap.get("potd"):
                recap["potd"]["result"] = _resolved_result(potd_pk)
            dawg_pk = next((p for p in y_picks if p.get("type") == "DotD"), None)
            if dawg_pk and recap.get("dawg"):
                recap["dawg"]["result_status"] = _resolved_result(dawg_pk)
        # 2026-09-14: recompute top_8_summary from freshly-resolved
        # results instead of using the frozen y_data summary (which
        # stored NFL props as Pending at lock time).
        if recap.get("top_8"):
            _wins = sum(1 for p in recap["top_8"] if p.get("result") in ("Win", "W"))
            _losses = sum(1 for p in recap["top_8"] if p.get("result") in ("Loss", "L"))
            _pushes = sum(1 for p in recap["top_8"] if p.get("result") in ("Push", "P"))
            _pending = sum(1 for p in recap["top_8"] if p.get("result") in ("Pending", None, ""))
            _total = len(recap["top_8"])
            recap["top_8_summary"] = {
                "wins": _wins, "losses": _losses, "pushes": _pushes,
                "pending": _pending, "resolved": _total - _pending,
            }
        elif y_data.get("top_8_summary"):
            recap["top_8_summary"] = y_data["top_8_summary"]

    return recap


def fetch_upcoming_events():
    """Next ~5 days of high-signal events the app can preview on quiet days.

    Currently UFC card + tomorrow's MLB pitcher matchups. Extends naturally
    as NFL / NCAAB / NHL pipelines come online — each gets its own probe.

    2026-05-24: tightened UFC window 7d → 5d. Earlier filter just took the
    next 12 UFC fights with no upper date bound, so a fight 7 days out
    showed as "upcoming" right next to today's MLB card. 5d catches the
    typical UFC Sat card from Tuesday onward without surfacing fights
    that are not user-relevant for several days."""
    today = today_et()
    UFC_DAYS_AHEAD = 5
    ufc_horizon = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=UFC_DAYS_AHEAD)).strftime("%Y-%m-%d")
    events = []

    # Upcoming UFC card — bounded window so a fight 7+ days out doesn't
    # render on today's card.
    ufc_rows = sb_get("ufc_picks", {
        "event_date": f"gte.{today}",
        "select": "event_name,event_date,fight_order,fighter_a,fighter_b,tier_winner,recommended_side",
        "order": "event_date.asc,fight_order.asc",
        "limit": "12",
    })
    # Trim to within UFC_DAYS_AHEAD — Supabase only supports a single
    # filter per column without and/or chaining via .or; cleaner to slice
    # client-side post-fetch.
    if ufc_rows:
        ufc_rows = [r for r in ufc_rows if (r.get("event_date") or "") <= ufc_horizon]
    if ufc_rows:
        events.append({
            "type": "ufc_card",
            "event_name": ufc_rows[0]["event_name"],
            "event_date": ufc_rows[0]["event_date"],
            "fight_count": len(ufc_rows),
            "prime_picks": [r for r in ufc_rows if r.get("tier_winner") == "PRIME"],
        })

    # Tomorrow's MLB pitcher matchups (preview during slate gaps)
    tomorrow = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    mlb_tomorrow = sb_get("mlb_game_context", {
        "game_date": f"eq.{tomorrow}",
        "select": "home_team,away_team,home_pitcher,away_pitcher,home_sp_xera,away_sp_xera",
        "limit": "20",
    })
    if mlb_tomorrow:
        events.append({
            "type": "mlb_preview",
            "date": tomorrow,
            "game_count": len(mlb_tomorrow),
            "matchups": [
                {
                    "game": f"{g.get('away_team')} @ {g.get('home_team')}",
                    "home_sp": g.get("home_pitcher"),
                    "away_sp": g.get("away_pitcher"),
                    "home_xera": g.get("home_sp_xera"),
                    "away_xera": g.get("away_sp_xera"),
                }
                for g in mlb_tomorrow[:5]
            ],
        })

    return events


def fetch_potd():
    today = today_et()
    rows = sb_get("jerry_cache", {"game_id": f"eq.best_bet_{today}", "select": "data,narrative"})
    return rows[0] if rows else None


def fetch_dawg():
    today = today_et()
    rows = sb_get("daily_dawg", {"game_date": f"eq.{today}", "select": "*"})
    return rows[0] if rows else None


def _relabel_to_line(label, line, mkt) -> str:
    """Rewrite the number inside a pick label to `line`.

    == 2026-11-01 - THE LABEL SAID +10, THE LINE SAID 7.5 ==
    The slate-commitment guard below aligned `line` and `odds` to the
    number this slate already published and left `label` untouched, so
    today's card carried 'IND +10' with line=7.5: the text a subscriber
    reads and the number it grades at were 2.5 points apart. Same family
    as feedback_consensus_line_must_be_posted -- the displayed number has
    to be the one we settle.

    Totals are unsigned ('Under 54.5'); sides carry an explicit sign
    ('IND +10', 'WAS -6'). Returns the label unchanged when it has no
    number to rewrite, so an odd label shape can never be mangled.
    """
    if not label or line is None:
        return label
    try:
        ln = float(line)
    except (TypeError, ValueError):
        return label
    txt = '%g' % ln if str(mkt or '').lower() == 'total' else '%+g' % ln
    # the LAST number in the label is the handicap/total on every shape
    # we publish; anchor to the end so a team name with digits is safe.
    m = list(re.finditer(r'[-+]?\d+(?:\.\d+)?', str(label)))
    if not m:
        return label
    last = m[-1]
    return str(label)[:last.start()] + txt + str(label)[last.end():]


# ══ 2026-11-04 · THE ONE NBA PROP CELL THAT MEASURED POSITIVE ═══════════
# `fetch_top_props` below reads the literal string "mlb_pipeline_props", so
# the card's whole prop surface is MLB-only and therefore DARK all winter.
# That is why the floor fill had nothing left to reach for except NBA
# favourites from a cell measured at 45.76% (see the veto at the floor).
#
# Measured on 9,225 graded in-band NBA props, bet-side corrected, ROI at
# each row's own price:
#
#     all in-band props (control)        51.24%   ROI  -6.14%   n=9225
#     all UNDER props (direction ctrl)   55.05%   ROI  -0.38%   n=4743
#     UNDER + projection BELOW the line  59.70%   ROI  +2.82%   n=1933
#     UNDER + projection ABOVE the line  51.85%   ROI  -2.59%   n=2810
#     OVER  + projection above the line  50.30%   ROI  -8.97%   n=2803
#
# +4.65pp over the direction-only control, which is the number that
# matters because a raw UNDER hit rate borrows from the base rate. It is
# monotone in edge size (ROI +2.04% at |edge| 0-1 rising to +14.99% at
# 5-8) and both chronological halves are positive (+11.70% / +4.41%).
#
# HONEST LIMITS, enforced below rather than written in prose:
#   * The sample spans 2026-10-20..11-02 — TWO WEEKS, one regime. This is a
#     young edge, so it fills a floor; it does not claim a tier it has not
#     earned, and each row keeps the tier the scorer gave it.
#   * Void rate climbs 11.7% -> 16.1% with edge size, and
#     `minutes_played`/`lineup_state` are 0 of 5,539 populated, so there is
#     NO minutes filter. The per-family line floor is the proxy: a 5-minute
#     bench player with a low line is lineup risk wearing an edge.
#   * Juice capped at -150. The measurement was run inside -300..+150 and
#     house policy is the same band.
_NBA_PROP_MIN_LINE = {'pts_under': 12.0, 'pra_under': 20.0, 'reb_under': 5.5,
                      'ast_under': 4.5, 'threes_under': 2.5,
                      'blocks_under': 1.5, 'steals_under': 1.5}
_NBA_PROP_MIN_EDGE = 1.5


# == 2026-11-26 . A PROP TABLE'S game_date IS NOT PROOF A GAME IS PLAYED ==
# Both prop feeders below asked their table for `game_date eq today` and
# trusted the answer. On 2026-11-26 that put two plays on games that had
# ALREADY FINISHED, on a day the NBA does not play at all.
#
# What happened: nba_generate_props derived its slate date from
# (now_utc - 4h), which is EDT. The 22:41 UTC cron landed at 04:21 UTC --
# inside the one hour a day where that constant is a DAY AHEAD in EST --
# and wrote 210 prop rows under game_date 2026-11-26 for Kings @ Warriors
# and Spurs @ Blazers, both in progress at that moment and final by
# morning (110-129 and 111-116, on 11-25). The writer is fixed, but a
# reader that takes one column as proof of a playable game will be wrong
# again the next time a writer is: those rows carry an Odds-API event id
# that appears nowhere in nba_game_context, so the card's kickoff filter
# had no start time to judge and passed them, and the floor then pulled
# two onto a live four-item card. [[feedback_a_null_never_reaches_a_gate]]
#
# So the slate is resolved from the CONTEXT table, which is what the side
# plays have always been filtered against, and a prop has to name a game
# on it. Scope is deliberate: prop `matchup` holds full team names in
# every per-sport props table, matching the context columns, whereas a
# POTD label carries abbreviations ("KC @ BUF") that would not join -- so
# this guards the prop feeders and nothing else.
# [[feedback_guard_belongs_at_the_chokepoint]]
_SLATE_CACHE: dict = {}


def _norm_mu(s) -> str:
    """Normalize a matchup for comparison across two tables.

    Lowercase, collapse whitespace, and drop periods. The period is the
    ONLY difference measured between the two sides: nhl_pipeline_props
    writes "St Louis Blues" where nhl_game_context writes "St. Louis
    Blues", which refused one real NHL game of 14 on both 11-21 and
    11-25. Dropping it cannot merge two distinct teams -- "michigan st"
    stays distinct from "michigan" -- so the normalization stays this
    narrow on purpose ([[feedback_prefix_strip_can_name_another_school]]).
    """
    return ' '.join(str(s or '').replace('.', '').split()).lower()


def tonights_games(sport: str, game_date: str):
    """Games `sport` actually plays on `game_date`, from its context table.

    Returns (matchups, game_ids) as normalized sets, or (None, None) when
    the slate could not be read. An EMPTY set and None are different
    answers: empty means the sport does not play that day, None means we
    do not know -- and the callers must not treat the second as the first.

    Games whose start time has already passed are EXCLUDED, so a prop on a
    finished game is off-slate even when the rest of its night is live.
    """
    key = (str(sport).upper(), str(game_date))
    if key in _SLATE_CACHE:
        return _SLATE_CACHE[key]
    tbl = _CTX_TABLE.get(key[0])
    if not tbl:
        _SLATE_CACHE[key] = (None, None)
        return _SLATE_CACHE[key]
    # select='*' on purpose: an explicit list naming a column one context
    # table lacks answers 400, which sb_get turns into [], and an empty
    # read here would read as "this sport plays nothing tonight".
    # [[feedback_explicit_select_silent_blanks]]
    try:
        rows = sb_get(tbl, {'game_date': f'eq.{game_date}', 'select': '*',
                            'limit': '500'})
    except Exception as e:                                     # noqa: BLE001
        print(f'  !! {key[0]} slate read failed ({tbl}): {e} — '
              f'prop slate check cannot run')
        _SLATE_CACHE[key] = (None, None)
        return _SLATE_CACHE[key]
    if rows is None:
        _SLATE_CACHE[key] = (None, None)
        return _SLATE_CACHE[key]
    from datetime import datetime as _d, timezone as _z, timedelta as _t
    cutoff = _d.now(_z.utc) - _t(minutes=15)
    mus, gids = set(), set()
    for r in rows:
        ks = (r.get('commence_time') or r.get('commence_time_utc')
              or r.get('kickoff_utc'))
        if ks:
            try:
                ko = _d.fromisoformat(str(ks).replace('Z', '+00:00'))
                if ko.tzinfo is None:
                    ko = ko.replace(tzinfo=_z.utc)
                if ko < cutoff:
                    continue
            except (TypeError, ValueError):
                pass
        a = _norm_mu(r.get('away_team'))
        h = _norm_mu(r.get('home_team'))
        if a and h:
            mus.add(f'{a} @ {h}')
        if r.get('game_id'):
            gids.add(str(r['game_id']))
    _SLATE_CACHE[key] = (mus, gids)
    return _SLATE_CACHE[key]


def prop_rows_on_slate(rows, sport, game_date, where=''):
    """Keep only prop rows naming a game `sport` still has to play.

    A row is refused when the slate is KNOWN and its game is not on it.
    When the slate is unknown the rows pass untouched and the reason is
    printed -- refusing on an unreadable slate would empty the prop path
    on any context outage, which is a far bigger blast radius than the
    defect it guards. [[feedback_a_guards_blast_radius]]
    """
    mus, gids = tonights_games(sport, game_date)
    if mus is None:
        print(f'  ?? {where}{sport}: slate unknown — {len(rows or [])} prop '
              f'row(s) pass unchecked')
        return rows or []
    keep, off = [], []
    for r in rows or []:
        mu = _norm_mu(r.get('matchup'))
        gid = str(r.get('game_id') or '')
        if (mu and mu in mus) or (gid and gid in gids):
            keep.append(r)
        else:
            off.append(r)
    if off:
        _ex = sorted({' '.join(str(r.get('matchup') or '?').split())
                      for r in off})[:4]
        print(f'  🚫 {where}{sport}: {len(off)} prop row(s) dropped — their '
              f'game is not on the {sport} slate for {game_date} '
              f'({len(mus)} game(s) still to play): {", ".join(_ex)}')
    return keep


def fetch_nba_prop_floor(game_date, per_game=1):
    """Tonight's NBA under-props that satisfy the measured rule.

    Returned pre-sorted by edge descending. The floor's own sort is stable
    and these rows all share sport/source_table/conviction, so that order
    survives into the card without inventing a conviction to rank them by.
    """
    rows = sb_get('nba_pipeline_props', {
        'select': ('id,game_id,matchup,player_name,prop_type,direction,'
                   'prop_line,projection,proj_vs_line_edge,book_under_odds,'
                   'tier,conviction'),
        'game_date': f'eq.{game_date}',
        'direction': 'eq.under',
        'limit': '3000',
    })
    if not rows:
        return []
    rows = prop_rows_on_slate(rows, 'NBA', game_date, 'nba_prop_floor: ')
    if not rows:
        return []
    cands = []
    for r in rows:
        pt = str(r.get('prop_type') or '')
        px, edge, line = (r.get('book_under_odds'), r.get('proj_vs_line_edge'),
                          r.get('prop_line'))
        if px is None or edge is None or line is None:
            continue
        try:
            px, edge, line = int(px), float(edge), float(line)
        except (TypeError, ValueError):
            continue
        if edge >= 0:                      # projection must sit BELOW the line
            continue
        if not (-150 <= px <= 150):
            continue
        if line < _NBA_PROP_MIN_LINE.get(pt, 0):
            continue
        if abs(edge) < _NBA_PROP_MIN_EDGE:
            continue
        fam = pt.replace('_under', '').upper()
        cands.append({
            'sport': 'NBA',
            'type': 'prop',
            'source_table': 'nba_pipeline_props',
            'game_id': r.get('game_id'),
            'matchup': r.get('matchup'),
            'label': (f"{r.get('player_name')} {fam} UNDER "
                      f"{line:g}"),
            'odds': px,
            'line': line,
            'tier': r.get('tier'),
            'conviction': r.get('conviction'),
            # ══ 2026-11-18 · THIS DICT HAD NO source_key, SO ITS RECEIPT
            # ANCHORED ON THE GAME ═══════════════════════════════════════
            # public_receipt._card_anchor resolves a prop's identity as
            # `source_key or game_id or id`. This dict carried neither
            # source_key nor `id` (the props row id was under the private
            # `_prop_id`), so the chain fell through to game_id and wrote
            # source_id='prop:<32-hex game_id>' -- the exact shape that
            # function's own docstring warns about: "a game_id would
            # collapse every prop in a game into one row (the defect fixed
            # on 10-04)". Two NBA props in the same game would have become
            # ONE receipt.
            #
            # Live rows it produced: 5507438 'Meleek Thomas PTS UNDER 12.5'
            # and 5507439 'Cam Spencer PRA UNDER 24.5' on 11-16, both with
            # player_name NULL and prop_type NULL, because the parse at
            # public_receipt.py:1245 reads those two fields out of
            # source_key and there was none to read.
            #
            # Same family as the 11-15 NFL leg whose backfill audit says
            # "the measured-cell prop path emits market='prop' with no type
            # key, so this leg published with no receipt": a measured-cell
            # path emitting a different dict shape than the main path.
            'source_key': f"{r.get('player_name')}|{pt}|{line:g}",
            'prop_line': line,
            'id': r.get('id'),
            '_prop_id': r.get('id'),
            '_player': str(r.get('player_name') or ''),
            '_projection': r.get('projection'),
            '_proj_edge': round(abs(edge), 2),
            '_measured_rule': 'nba_under_proj_below_line',
            '_measured_cell': '59.70% / +2.82% ROI, n=1933, +4.65pp vs '
                              'direction control, 2-week sample',
        })
    # best edge per player, then cap per game, then global edge order
    best = {}
    for c in cands:
        # one entry per PLAYER per game: a player often has pts_under and
        # pra_under on the same projection, and both would be the same
        # opinion twice. Keyed on the player, not the label, so the family
        # name in the label can change without silently splitting the key.
        pk = (str(c['game_id']), c['_player'])
        if pk not in best or c['_proj_edge'] > best[pk]['_proj_edge']:
            best[pk] = c
    per = {}
    out = []
    for c in sorted(best.values(), key=lambda z: -z['_proj_edge']):
        g = str(c['game_id'])
        if per.get(g, 0) >= per_game:
            continue
        per[g] = per.get(g, 0) + 1
        out.append(c)
    if out:
        print(f'  = nba prop floor: {len(out)} candidate(s) from the measured '
              f'under-rule (of {len(cands)} qualifying rows)')
    return out


def fetch_top_props():
    today = today_et()
    rows = sb_get(
        "mlb_pipeline_props",
        {
            "game_date": f"eq.{today}",
            # 2026-09-18: pull `id` so the pick can carry a STABLE source_id.
            # See the source_key comment below — prop_line drifts, id doesn't.
            # 2026-11-02: book_over_odds / book_under_odds added. Without
            # them _prop_side_odds has nothing to read and every prop
            # pick stays priceless, which receipt_invariants now
            # refuses outright. All three prop tables carry both
            # columns; close_*_odds are NOT named here because
            # nba_pipeline_props lacks them and naming a missing
            # column returns 42703, which reads back as an EMPTY
            # slate rather than an error
            # (feedback_explicit_select_silent_blanks).
            "select": "id,player_name,player_team,prop_type,prop_line,direction,tier,conviction,signals,matchup,book_over_odds,book_under_odds",
            "order": "conviction.desc",
            # 2026-09-18: 50 → 300. On days when all top-50 by conviction
            # are banned batter unders (hr/rbis/total_bases/runs all at
            # -300+ juice with conv 88-91), the entire fetch pool got
            # dropped by the ban filter and top_props ended up empty even
            # though lower-conviction pitcher props (ks/outs/BB/ER/HA)
            # existed and were publishable. Andy 9/18: "only see 4 plays
            # no props" — root cause was this fetch cap. 300 buffers the
            # top-conviction-ban-cluster and preserves the pitcher tail.
            "limit": "300",
        },
    )
    # 2026-09-17 SHARED POLICY via prop_ban_policy.py — single source of
    # truth across all composers + POTD + view. Env-var toggle
    # MLB_ALLOW_STRONG_UNDER=true reactivates the selective un-ban when
    # v1.0.1 client is verified live.
    from prop_ban_policy import filter_mlb_props
    before = len(rows)
    rows, dropped = filter_mlb_props(rows)
    if dropped:
        print(f'  [sweat_card] ban filter dropped {dropped} banned prop-family rows')
    for _r in rows:
        _r.setdefault('_source_table', 'mlb_pipeline_props')
        _r.setdefault('_sport', 'MLB')

    rows += _fetch_non_mlb_props(today)
    return rows


def _fetch_non_mlb_props(today):
    """Allowlisted non-MLB props. THE REASON THIS DID NOT EXIST UNTIL NOW.

    == 2026-11-01 . EIGHT WEEKS OF NFL PROPS, NONE ELIGIBLE ==
    fetch_top_props above reads the literal string "mlb_pipeline_props", and
    the prop pick construction stamps that same literal as source_table. So
    on a day with no MLB games the prop section of the card was empty BY
    CONSTRUCTION and an NFL prop could never appear. ANDY: "If we cant
    surface nfl proops 8 weeks in we are failing majorly."

    It is NOT a table swap, because that fetch orders by conviction.desc and
    NFL prop conviction is measured INVERTED -- PRIME -8.4% n=239 against
    LEAN -0.2% n=1202, on a -4.0% baseline over 4,805 priced rows. Ordering
    by conviction selects the worst rows on the board.

    Eligibility and ranking come from prop_cell_allowlist, whose cells each
    clear n>=30, ROI>0 at their own price, and POSITIVE IN BOTH DATE HALVES.
    NHL is deliberately empty there: 45,361 graded rows, -13.3% baseline,
    zero qualifying cells.

    Capped hard (MAX_PER_SPORT / MAX_NON_MLB) so a path that has never
    carried anything cannot flood the card the night it opens.
    """
    try:
        import prop_cell_allowlist as PCA
    except ImportError:
        print('  !! prop_cell_allowlist unavailable - non-MLB props skipped')
        return []
    try:
        sports = [s for s in _in_season_sports() if str(s).upper() != 'MLB']
    except Exception as _e:                                    # noqa: BLE001
        print(f'  !! in-season lookup failed, non-MLB props skipped: {_e}')
        return []
    out = []
    for sport in sports:
        su = str(sport).upper()
        tbl = PCA.PROP_TABLE.get(su)
        if not tbl:
            continue
        if not PCA.ALLOWLIST.get(su):
            print(f'  [sweat_card] {su} props: no allowlisted cell '
                  f'(measured, not an oversight) - skipped')
            continue
        # == 2026-11-01 . THE SELECT MUST ONLY NAME SHARED COLUMNS ==
        # The first cut of this asked for player_team, opp_team and position
        # as well. nfl_pipeline_props has all three; nba_ and nhl_ have NONE
        # of them, so PostgREST answered 42703 and sb_get returned EMPTY --
        # NBA would have surfaced nothing, forever, with no error on screen.
        # Exactly feedback_explicit_select_silent_blanks. These are the
        # columns present in all three tables; anything sport-specific has
        # to be read per sport, not in a shared select.
        src = sb_get(tbl, {
            'game_date': f'eq.{today}',
            'select': 'id,player_name,prop_type,prop_line,direction,tier,'
                      'conviction,matchup,game_id,book_over_odds,'
                      'book_under_odds',
            'limit': '2000',
        }) or []
        if not src:
            # a 400 and an empty slate are indistinguishable in the return
            # value, so say which one this is rather than skip in silence
            _probe = sb_get(tbl, {'game_date': f'eq.{today}',
                                  'select': 'id', 'limit': '1'}) or []
            print(f'  !! {su} props: fetch returned 0 rows while a bare '
                  f'id-probe returned {len(_probe)} -- check the select'
                  if _probe else
                  f'  [sweat_card] {su} props: none on the slate today')
            continue
        # Same slate check the NBA floor feeder takes: an allowlisted cell
        # on a game that is finished or not scheduled is still not a bet.
        src = prop_rows_on_slate(src, su, today, 'non_mlb_props: ')
        if not src:
            continue
        keep = PCA.eligible(su, src)
        for r in keep:
            r['_sport'] = su
            print(f'  [sweat_card] {su} prop eligible: '
                  f'{r.get("player_name")} {r.get("prop_type")} '
                  f'{r.get("prop_line")} @ {r.get("_resolved_odds"):+g} '
                  f'[{r.get("tier")}] cell ROI {r.get("_cell_roi"):+.1f}% '
                  f'n={r.get("_cell_n")}')
        if src and not keep:
            print(f'  [sweat_card] {su} props: {len(src)} scored, 0 in an '
                  f'allowlisted + priced + in-band cell')
        out += keep
    if len(out) > PCA.MAX_NON_MLB:
        out.sort(key=lambda z: (-(z.get('_cell_roi') or 0), -(z.get('_cell_n') or 0)))
        print(f'  [sweat_card] non-MLB props capped {len(out)} -> {PCA.MAX_NON_MLB}')
        out = out[:PCA.MAX_NON_MLB]
    return out


def fetch_game_context():
    today = today_et()
    return sb_get("mlb_game_context", {"game_date": f"eq.{today}", "select": "*"})


# Sports deliberately kept OFF the Sweat Card, regardless of what
# sport_registry says about their season.
#   MLB   — has its own richer top_8 path, not this one
#   UFC   — Andy 2026-09-21: "leave UFC off since we are still working
#           that as a whole." Its own sport_registry note already says
#           coverage is newly launched and in active calibration, so it
#           should not be competing for a Sweat Card slot yet.
# UFC was already absent by accident (no entry in _CTX_TABLE). Naming it
# here makes that a decision rather than a side effect — otherwise the
# day someone adds a ufc context table, UFC silently appears on the card.
#
# ══ 2026-12-07 · NBA SUSPENDED FROM THE CARD, ON MEASUREMENT ══════════════
# Andy: "NBA has been terrible on sweat card lately." Measured on
# public_receipts, surface=sweat_card, at the prices we got:
#
#     sport   W-L         n$    hit     ROI       2SE      units
#     MLB     291-216     507   57.4%   +1.64%    7.91%    +8.32
#     NHL     16-12        28   57.1%   +4.36%   35.89%    +1.22
#     NFL     19-18-1      38   51.4%   -5.00%   30.12%    -1.90
#     NCAAF   50-47        97   51.5%   -9.52%   18.27%    -9.23
#     NBA     32-37        69   46.4%  -13.91%   22.55%    -9.60
#     NCAAB   13-23        36   36.1%  -30.82%   31.44%   -11.10
#
# All-time -13.91% does NOT clear its own 2SE, so that alone would be a
# losing cell and not a proven one. What decides it is the recent window:
# the last 14 dated slates (2026-11-22..12-06) ran 12-25, 32.4%, -39.35%
# on n$=37, and at that n the 2SE is ~±32% -- so the recent run DOES clear
# and is not variance. Inside NBA: dotd 0-5 (-100%), prop 6-10 (-30.3%),
# potd 8-9 (-12.3%), ml 8-8 (-11.1%); only rl (6-4) and total (4-1) are
# positive, on n=10 and n=5, which is nothing.
#
# This is a SUSPENSION, not a verdict. Restore it by removing 'NBA' here
# once the surface clears a measured bar -- and note NCAAB is worse still
# (-30.82%) and is NOT suspended, because Andy curates it by hand; leaving
# that asymmetry undocumented is how a gate becomes folklore.
_SWEAT_CARD_EXCLUDED = ('MLB', 'UFC', 'NBA')


def _in_season_sports(exclude=_SWEAT_CARD_EXCLUDED) -> list:
    """Sports whose sport_registry row says they are in season.

    2026-09-21. fetch_football_picks hardcoded ('NFL','NCAAF'), so NHL,
    NBA and NCAAB could never reach the Sweat Card no matter what their
    pipelines produced. With MLB's regular season ending ~09-28, NHL not
    starting until 10-08 and NBA 10-21, that hardcode would have left the
    card nearly empty for ten days and then still ignored two new sports.

    Driven by sport_registry so a season flip needs no code change and no
    app release — same principle as sport_registry.state_message.
    MLB and UFC are excluded by default — see _SWEAT_CARD_EXCLUDED.
    """
    try:
        rows = sb_get('sport_registry', {'select': 'sport,state'}) or []
    except Exception as e:
        print(f'  ⚠ sport_registry fetch failed ({e}) — falling back to NFL/NCAAF')
        return [s for s in ('NFL', 'NCAAF') if s not in exclude]
    live = [str(r.get('sport')).upper() for r in rows
            if str(r.get('state') or '').lower() == 'in_season']
    out = [s for s in live if s and s not in exclude]
    if not out:
        print('  ° no non-MLB sports in season')
    return out


# Context table per sport. Anything absent here simply cannot contribute.
_CTX_TABLE = {
    'NFL': 'nfl_game_context', 'NCAAF': 'ncaaf_game_context',
    'NHL': 'nhl_game_context', 'NBA': 'nba_game_context',
    'NCAAB': 'ncaab_game_context',
}


def fetch_football_picks(today: str,
                         below_tier_out: list | None = None) -> list:
    """Fetch NFL + NCAAF PRIME/STRONG primary_plays for today (2026-09-02).

    Blends football picks into the Sweat Card without a full multi-sport
    refactor. Sport-in-season priority (football Sept-Jan) means these
    should surface prominently on Sat/Sun during football season.

    Early-season tier discipline: NFL/NCAAF PRIMEs are capped at STRONG
    on Sweat Card through Sept 22 (mirrors nfl_prop_week1_ready_902
    discipline for props — no calibration yet, don't overpromise).

    Returns list of dicts with same shape as MLB sweat_card picks:
      {game, sport, tier, label, side, conviction, matchup}
    Empty list on off-days / offseason / no PRIMEs.
    """
    picks = []
    EARLY_SEASON_TIER_CAP_UNTIL = '2026-09-22'  # NFL Week 3 end

    # 2026-09-10 KICKOFF FILTER — skip games already played. NE @ SEA TNF
    # UTC kickoff 00:20 9/10 = ET 8:20 PM 9/9 — game_date=2026-09-10 but game
    # was done by morning. Sweat Card was still surfacing it.
    #
    # 2026-09-10 CROSS-DAY FIX (user feedback: SF @ LA missing from Sweat
    # Card 9/10). SF @ LA UTC kickoff 00:35 9/11 = ET 8:35 PM 9/10. Game
    # PLAYS today (ET) but game_date field = 2026-09-11 (UTC crossover).
    # Querying game_date=today missed it. Fix: query game_date IN (today,
    # tomorrow) then filter by kickoff_utc's ET calendar date — only keep
    # games whose ET play date == today.
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    now_utc = _dt.now(_tz.utc); ko_cutoff = now_utc - _td(minutes=15)
    _today_dt = _dt.strptime(today, '%Y-%m-%d').date()
    _tomorrow_str = (_today_dt + _td(days=1)).isoformat()

    # 2026-09-21: was hardcoded [('NFL', ...), ('NCAAF', ...)]. Now every
    # in-season sport with a context table, so NHL/NBA/NCAAB join the
    # moment sport_registry flips them without a code change.
    _sports = [(sp, _CTX_TABLE[sp]) for sp in _in_season_sports()
               if sp in _CTX_TABLE]

    # ══ 2026-12-01 · WHICH NCAAB GAMES THE ENGINE WILL BACK A SIDE ON ══
    # Needed inside the loop below so a primary_play SPREAD the engine did
    # not ship can be refused. Outside the 0-6/top20 cell the engine's own
    # measurement is flat or negative -- 6-12 dogs hit 56.6% against a
    # 58.8% null, which is a LOSING play that reads like a winner until
    # the null is the same side in the same bucket. An empty set here
    # vetoes nothing, which is the right failure: a dark scorer must not
    # silently block every NCAAB side ([[feedback_absent_key_makes_a_gate_dead]]).
    _ncaab_shipped: set = set()
    _ncaab_scored = 0
    if 'NCAAB' in _in_season_sports():
        try:
            for _r in sb_get('ncaab_game_context', {
                    'game_date': f'in.({today},{_tomorrow_str})',
                    'engine_score': 'not.is.null',
                    'select': 'game_id,engine_score'}) or []:
                _ncaab_scored += 1
                if _engine_spread(_r).get('shipped'):
                    _ncaab_shipped.add(str(_r.get('game_id')))
        except Exception as _e:                                # noqa: BLE001
            print(f'  ⚠ NCAAB engine veto unavailable: {_e} — NCAAB '
                  f'spreads are NOT vetoed this run')
        print(f'  🧮 NCAAB engine veto: {len(_ncaab_shipped)} shipped of '
              f'{_ncaab_scored} scored game(s)')
    for sport, tbl in _sports:
        try:
            rows = sb_get(tbl, {
                'game_date': f'in.({today},{_tomorrow_str})',
                'primary_play': 'not.is.null',
                # ══ 2026-10-20 · THIS SELECT SILENTLY DROPPED THREE SPORTS ══
                # ANDY, on NBA opening night: "we dont have POTD or anythign
                # on seeat card? Seems unsat".
                #
                # `kickoff_utc` exists on nfl_game_context and
                # ncaaf_game_context ONLY. Measured today:
                #
                #   nhl_game_context  400  column ... kickoff_utc does not exist
                #   nba_game_context  400  same
                #   mlb_game_context  400  same
                #
                # PostgREST answers an explicit SELECT naming a missing column
                # with a 400, sb_get turns that into [], and the loop below
                # reads zero rows - so NHL, NBA and MLB contributed NO side
                # plays to the Sweat Card at all, with no error anywhere. The
                # card was not empty because the slate was thin; it was empty
                # because three of its sports could not be read. Tonight that
                # hid 11 NHL games carrying two STRONG plays.
                #
                # `*` cannot go stale as the schemas drift apart, which is the
                # whole failure mode here.
                'select': '*',
            })
        except Exception as e:
            print(f'  {sport} fetch failed: {e}')
            continue
        _skipped_past = 0
        _skipped_wrong_et_date = 0
        _skipped_preseason = 0
        _skipped_unactionable = 0
        for row in rows or []:
            # Per-sport start-time column. NFL/NCAAF use kickoff_utc, NHL
            # commence_time, NBA commence_time_utc, and MLB carries none of
            # them - so this tries each and falls through to the game_date
            # check below when none is present, which is what MLB has always
            # relied on.
            ks = (row.get('kickoff_utc') or row.get('commence_time')
                  or row.get('commence_time_utc'))
            if ks:
                try:
                    ko = _dt.fromisoformat(str(ks).replace('Z','+00:00'))
                    if ko.tzinfo is None: ko = ko.replace(tzinfo=_tz.utc)
                    # Already played?
                    if ko < ko_cutoff:
                        _skipped_past += 1
                        continue
                    # ET play date must equal today. UTC-4 offset for ET
                    # (works year-round for game timing purposes — DST
                    # boundary edge cases are 1-hr off which never lands
                    # a game on wrong calendar day).
                    ko_et_date = (ko - _td(hours=4)).date()
                    if ko_et_date != _today_dt:
                        _skipped_wrong_et_date += 1
                        continue
                except Exception: pass
            elif row.get('game_date') != today:
                # No start time on this row at all + game_date isn't today
                # = not tonight's game
                _skipped_wrong_et_date += 1
                continue
            # 2026-09-22 NHL PRESEASON GATE (Andy directive: never bet
            # preseason hockey). NHL game_id encodes type in positions
            # 4-5: 01 = preseason, 02 = regular, 03 = playoffs.
            #
            # This surface reaches NHL through _in_season_sports(), so
            # the gate has to live here too — the moment sport_registry
            # flips NHL the card would otherwise pull whatever context
            # rows exist, preseason included. Split squads and rotating
            # goalies make those unmodelable, and our ratings are built
            # from regular-season play.
            if sport == 'NHL' and str(row.get('game_id') or '')[4:6] == '01':
                _skipped_preseason += 1
                continue
            pp = row.get('primary_play') or {}
            if isinstance(pp, str):
                try: pp = json.loads(pp)
                except Exception: pp = {}
            if not isinstance(pp, dict): continue
            # ══ 2026-12-17 · A WITHDRAWN PICK IS NOT ELIGIBLE ══════
            # `_unactionable` appears in this file exactly once -- in a
            # COMMENT at ~2681 -- and was never read, so the posted-market
            # gate's withdrawals have been relying on the COVERAGE demotion
            # alone since 11-05. _TIER_RANK_CARD scores COVERAGE at 1, not
            # 0, so that only ranks them last. 362 NCAAB context rows
            # carry the marker.
            try:
                from posted_market_gate import refuses_card_placement as _rcp
                _no, _why = _rcp(pp)
            except Exception:                                  # noqa: BLE001
                _no, _why = False, None
            # ══ 2026-12-17 · A COLLEGE TOTAL SIDING WITH THE MONEY ══════
            # NCAAB 47.17% (n=265) agreeing with pre-tip money vs 54.13%
            # (n=436) against it; NCAAF 43.66% vs 49.67%. The sign REVERSES
            # in NBA/NHL/NFL, so total_money_fade scopes itself to college
            # and this call is a no-op elsewhere. Here as well as the Sharp:
            # a gate on one surface is how a refused pick reaches the other.
            if not _no:
                try:
                    from total_money_fade import refuses_total as _rft
                    _no, _why = _rft(sport, pp, row)
                except Exception:                              # noqa: BLE001
                    _no, _why = False, None
            if _no:
                _skipped_unactionable += 1
                if _skipped_unactionable <= 5:
                    print(f'    sweat: refused {row.get("away_team")} @ '
                          f'{row.get("home_team")} — {_why}')
                continue
            tier = str(pp.get('tier') or '').upper()
            # ══ ADMIT A FLIP INSIDE THE BAND, EVEN AT LEAN ══════════════
            # 2026-10-25. The STRONG+ floor left the Sweat Card EMPTY on an
            # NFL Sunday: 0 of 12 NFL picks carry STRONG or PRIME (5 LEAN,
            # 6 COVERAGE), so football=0 and users saw nothing but
            # yesterday's recap. That is B162 arriving exactly as filed.
            #
            # This is NOT "lower the floor because the card is empty". The
            # floor is measured to be WRONG on this population, twice over:
            #   * tier ANTI-predicts on short spreads -- STRONG+ at
            #     |line|<=10.5 runs 34.4% n=61 (BELOW breakeven, 25.8% in the
            #     late half) while LEAN/COVERAGE/PASS runs 44.4% (B178)
            #   * a flipped spread inside 10.5 runs 62-71% on n=121, and
            #     yesterday went 6-3 in-band live
            # So the admitted set is narrow on purpose: a RECORDED FLIP
            # (_flipped_from) inside the measured band. A LEAN that is not a
            # flip stays out, because nothing measured supports it.
            try:
                _ln = float(pp.get('line'))
            except (TypeError, ValueError):
                _ln = None
            _is_banded_flip = (
                isinstance(pp.get('_flipped_from'), dict)
                and str(pp.get('type') or '').lower() in ('rl', 'spread')
                and _ln is not None and abs(_ln) <= 10.5)
            # ══ 2026-10-29 · A HAND-SET PICK CLEARS THE TIER FLOOR ══════
            # ANDY: "we agreed to add them manually that's why we discussed
            # it." set_manual_pick.py's docstring promises a manual write
            # "reaches game detail + Sweat Card + The Sharp", and the
            # football LOCK further down already unions manual picks in as
            # "ANDY-APPROVED PICKS ARE ADDITIVE TO THE LOCK". But this floor
            # sits UPSTREAM of both and dropped the pick before either could
            # act, so the contract was false for any manual pick below
            # STRONG — tonight's GB -3.5 is LEAN and never reached the card.
            # The floor is still right for AUTO picks; an owner decision is
            # not an auto pick.
            _manual_pick = bool(pp.get('_manual_correction')
                                or pp.get('_manual_override')
                                or pp.get('_manual_pick'))
            # ══ 2026-11-04 · FLOOR FILL ════════════════════════════════
            # ANDY: "at least 4 plays on sweat card". Measured over the last
            # 30 days the card hit 4+ on only 16 of them, and TONIGHT it
            # built with **0 picks across every list** on a 31-game slate
            # (NBA 14, NCAAB 10, NHL 4, NCAAF 3) — because nothing reaches
            # PRIME/STRONG: NBA is 86% COVERAGE, NHL 92%, and NCAAB is
            # capped at STRONG and produces LEAN.
            #
            # So a below-tier pick is no longer DROPPED here when the caller
            # passes a sink — it is carried through EVERY remaining gate
            # (kickoff window, barred markets, B209 NFL spreads, juice,
            # dedupe) and only then set aside as a floor candidate. Reusing
            # the gates is the point: the floor must never admit something
            # another gate refuses on measured grounds.
            _below_tier = (tier not in ('PRIME', 'STRONG')
                           and not _is_banded_flip and not _manual_pick)
            if _below_tier and below_tier_out is None:
                continue
            if _below_tier and tier in ('PASS', 'SKIP', ''):
                continue          # never fill with a non-pick
            # ══ 2026-10-26 · B209 · NFL SPREADS REFUSED ON THIS CARD ══
            # 5-13 (27.8%, ROI -47.40%) priced at what we published; the
            # cut takes the Sweat Card from +92.56u to +101.09u. Placed
            # AFTER the tier/flip gate so the refusal is unconditional --
            # a banded flip does not buy an NFL spread back in. NFL ML is
            # untouched (+10.7%).
            if (sport == 'NFL'
                    and str(pp.get('type') or '').lower() in ('rl',
                                                              'spread')):
                try:
                    from flip_football_spreads import (
                        CURATED_SPREAD_BANNED_SPORTS as _CSB)
                except ImportError:
                    print('  !! B209 gate unavailable (import failed) -- '
                          'refusing NFL spreads by fallback')
                    _CSB = {'NFL'}
                # ══ 2026-10-29 · THE BAN WAS MEASURED ON A BROKEN ENGINE ══
                # ANDY: "Banning nfl spread is a no go, that's why we just
                # changed engine right? ... we agreed to add them manually
                # that's why we discussed it."
                #
                # He is right, and the dates say why. The 5-13 / ROI -47.40%
                # that justified this ban was measured on picks the engine
                # produced BEFORE apply_stored_edge_cap existed — and
                # measured today, 17 of the 19 NFL picks carrying a model
                # edge were NEGATIVE (GB -4.5 at -8.0pp, KC -4.5 at -5.2pp,
                # PIT -4.5 at -4.6pp, several of them LEAN). A population of
                # picks whose own model says the price is better than the
                # model SHOULD run 27.8%. The ban was treating the symptom.
                #
                # So the refusal is now conditional on the thing that was
                # actually wrong, rather than on the sport:
                #   * a HAND-SET pick is always admitted. Andy asked for
                #     this directly, twice, and set_manual_pick's contract
                #     says a manual write reaches this card.
                #   * an auto pick is admitted only with a POSITIVE stored
                #     model edge. With the chokepoint cap in place a
                #     negative-edge spread can no longer hold a bettable
                #     tier anyway, so this is belt and braces.
                #   * anything else is still refused, and says which test
                #     it failed instead of just naming the sport.
                #
                # If NFL spreads with a positive edge go on to lose, that is
                # a measurable claim on a clean population and the ban comes
                # back on evidence rather than on a blanket.
                _manual = bool(pp.get('_manual_correction')
                               or pp.get('_manual_override')
                               or pp.get('_manual_pick'))
                _edge = pp.get('_model_edge_pp')
                _edge_ok = isinstance(_edge, (int, float)) and float(_edge) > 0
                if 'NFL' in _CSB and not _manual and not _edge_ok:
                    _why = ('no stored model edge' if not isinstance(
                        _edge, (int, float)) else f'edge {float(_edge):+.2f}pp')
                    print(f'  B209: refused NFL spread '
                          f'{pp.get("label")} ({_why}; curated 27.8% was '
                          f'measured pre-edge-gate)')
                    continue
                if 'NFL' in _CSB and (_manual or _edge_ok):
                    print(f'  B209 EXEMPT: NFL spread {pp.get("label")} '
                          + ('hand-set by Andy' if _manual
                             else f'carries a positive edge {float(_edge):+.2f}pp'))
            # ══ 2026-10-23 · FLIP OUR SHORT NCAAF SPREAD ON THIS CARD TOO ══
            # ANDY: "I do think those plays should be published on the sharp
            # and sweat card tomorow maybe not all bit the ones we really like
            # specificlaly for ncaaf".
            #
            # The Sharp got this at its composer this morning; without the
            # same step here the two curated surfaces would disagree about the
            # same game, which is worse than either choice on its own.
            #
            # Scope matches what was measured: NCAAF only, spread only,
            # |line| <= 7, and the PRIME/STRONG gate immediately above is what
            # makes "the ones we really like" -- that subset went 4-18-1
            # (18.2%) as published and 18-4-1 (81.8%, ROI +56.2%) flipped.
            # NCAAF long is 49.8% on n=227 and NFL short 53.6% on n=28, so
            # neither is here.
            #
            # The flipped side is priced from a POSTED line_history quote via
            # the same helper flip_football_spreads uses, so there is one
            # pricing rule in the codebase rather than two that can drift. No
            # posted quote means the pick is left alone, never priced off our
            # own stale number.
            _flip = None
            # ══ TWO GUARDS, BOTH LEARNED THE HARD WAY ══
            # 1. _flipped_from means flip_football_spreads.py already turned
            #    this pick at source, so the read and badge argue the flipped
            #    side. Flipping again would put the Sweat Card back on the
            #    original number -- the contradiction, re-created.
            # 2. The import below read MAX_MAGNITUDE, which was renamed to
            #    MAX_MAGNITUDE_BY_SPORT when the band went per-sport. The
            #    except clause catches ImportError, so this entire flip has
            #    been silently dead since that rename: no error, no log line,
            #    just no flips. A name in an import is a call site
            #    (feedback_validate_data_reaches_new_code).
            # _unflipped_from means we ALREADY decided this one is not
            # flippable (its line sits outside the measured band), so the
            # composer must not re-flip it. On 10-24 it did exactly that:
            # Arizona -10 -> Iowa State +11.5, recreating the pick that had
            # just been removed as unsupported. The band check runs on the
            # PRE-flip line, and the best posted quote can land past the band.
            # 2026-11-14: `_oc_flipped` is a flip too. The oddscrowd fade
            # inverts sides in defensive_gates and this guard could not see
            # it, so an already-inverted NCAAF spread was still eligible for
            # the composer's own flip -- a double flip back onto the side we
            # started from. Live exposure that morning: Alabama -14
            # (flipped from Vanderbilt +17.5). flip_markers.py reads all of
            # them.
            if (sport == 'NCAAF'
                    and str(pp.get('type') or '').lower() in ('rl', 'spread')
                    and not was_flipped(pp)
                    and not isinstance(pp.get('_unflipped_from'), dict)):
                try:
                    from flip_football_spreads import (
                        posted_quotes as _pq,
                        MAX_MAGNITUDE_BY_SPORT as _MAXMBS,
                        OPP as _OPP, best_flip_quote as _bfq)
                    _MAXM = _MAXMBS.get('NCAAF')
                    _ln = float(pp.get('line'))
                    _sd = str(pp.get('side') or '').upper()
                    if (_MAXM is None or abs(_ln) <= _MAXM) and _sd in _OPP:
                        global _SWEAT_FLIP_Q
                        try:
                            _q, _tm = _SWEAT_FLIP_Q
                        except NameError:
                            _q, _tm = _pq('NCAAF', today)
                            _SWEAT_FLIP_Q = (_q, _tm)
                        _opp = _OPP[_sd]
                        _nl = -_ln
                        _lh = _tm.get((str(row.get('away_team')),
                                       str(row.get('home_team'))))
                        # best POSTED line for the side we want, accepting
                        # a number equal to or BETTER than the flip number.
                        # The first cut demanded an exact match and so refused
                        # Boston College +6.5 against a flip number of +5.5 --
                        # a point more in our favour. See best_flip_quote.
                        _qt = _bfq(_q, _lh, _opp, _nl)
                        # Band the line we would END UP on, not just the
                        # one we started from: the best posted quote is
                        # allowed to be BETTER than the flip number, which
                        # can carry it past the band.
                        if _qt and (_MAXM is None or abs(_qt[0]) <= _MAXM):
                            _bl, _bp, _bk = _qt
                            _team = str(row.get('home_team') if _opp == 'HOME'
                                        else row.get('away_team'))
                            _flip = {'side': _opp, 'line': _bl,
                                     'label': f'{_team} {_bl:+g}',
                                     'odds': _bp, 'books': _bk,
                                     'from': pp.get('label')}
                            _delta = _bl - _nl
                            print(f'  NCAAF flip on Sweat Card: '
                                  f'{pp.get("label")} -> {_flip["label"]} '
                                  f'@ {_bp:+g} ({_bk}bk)'
                                  + (f'  [{_delta:+g} vs flip number]'
                                     if abs(_delta) > 1e-9 else ''))
                except (TypeError, ValueError, ImportError) as _e:
                    print(f'  ⚠ sweat-card flip skipped: {_e}')
                    _flip = None
            # Early-season tier cap
            if today < EARLY_SEASON_TIER_CAP_UNTIL and tier == 'PRIME':
                tier = 'STRONG'
            # B104: this is the path NHL game-side picks actually take - the
            # add() gate below never sees them, so the check has to be here
            # too. Found by counting add() call sites: only POTD, DotD and
            # props go through it.
            if _card_market_blocked({'sport': sport, 'type': pp.get('type')}):
                print(f"    [card] {sport} {pp.get('type')} not card-eligible "
                      f"- see CARD_INELIGIBLE_MARKETS")
                continue
            # ══ 2026-10-30 · THE CARD REFUSES AN INCOHERENT PICK ══════
            # Houston Rockets -6.5 reached this card at STRONG while our own
            # projection had Houston by 5.5 -- laying a number our number
            # does not cover. consistency_watchdog caught it as CRITICAL
            # only AFTER publication, and the demotion at source was
            # reverted by a lock trigger (R65), so the card kept rendering
            # it. A surface that cannot be corrected at source has to be
            # able to refuse at composition.
            #
            # Imported, never restated: retier_from_sport_bars.coherence_ok
            # takes its sign table from consistency_watchdog, so all three
            # read one proven convention. A sport whose convention is
            # unproven is skipped rather than guessed.
            # == 2026-11-08 . conviction 0 IS A WITHDRAWAL, NOT A LOW SCORE ==
            # `defensive_gates.apply_nhl_ml_confidence_gate` stamps
            # conviction = 0 to mean "this pick has NOT earned a stake", and
            # `ensemble_scorer` clamps to max(45, min(97, ..)) so it can
            # never emit 0 itself. This composer only ever RANKED a 0 last
            # (`_rank_conv` returns 0.0) and never REFUSED it, so on a thin
            # board it was selected anyway.
            #
            # Measured tonight, 11-08: `Winnipeg Jets ML` reached the Sweat
            # Card at conviction 0, and four conviction-0 NHL moneylines
            # (Winnipeg, Boston, Calgary, New Jersey) were written as LIVE
            # game_read receipts with real odds. Because the marker is a
            # FALSY ZERO, the client's `Number(conviction) || 55` renders a
            # withdrawn pick as "55% confidence" on a publishable LEAN badge
            # (feedback_falsy_zero_invented_a_tier_and_a_confidence).
            #
            # The Dawg got this exact guard this morning and the card did
            # not -- feedback_fix_every_writer_to_the_table. Treat 0 and
            # None alike: neither can be shown to have earned a stake.
            _cv_withdrawn = pp.get('conviction')
            try:
                _cv_bad = (_cv_withdrawn is None
                           or float(_cv_withdrawn) <= 0)
            except (TypeError, ValueError):
                _cv_bad = True
            if _cv_bad:
                print(f'  \u26d4 {sport} card: REFUSED {pp.get("label")!r} '
                      f'\u2014 conviction {_cv_withdrawn!r}: the engine '
                      f'withdrew this pick (0 means no stake earned)')
                continue

            try:
                from retier_from_sport_bars import coherence_ok as _coh
                _ok, _why = _coh(sport, row, pp)
                if not _ok:
                    print(f'  ⛔ {sport} card: REFUSED {pp.get("label")!r} '
                          f'({tier}) — {_why}')
                    continue
            except ImportError:
                print('  !! coherence gate unavailable — card composing '
                      'UNCHECKED')

            # ══ 2026-10-30 · THE PRICE WAS IN THE ROW ALL ALONG ══════
            # Houston Rockets -6.5 and Detroit Pistons -8.5 were captured
            # to public_receipts with pick_odds = NULL, so their ROI would
            # have been priced at a guess — and a spread assumed flat -110
            # is feedback_flat_110_inflates_every_ml_figure. The context
            # tables carry close_spread_home_price / close_spread_away_price
            # / close_total_*_price / *_ml_close; this composer simply never
            # read them. receipt_invariants now REFUSES a priceless play at
            # the chokepoint, so leaving this unfixed would silently drop
            # the pick instead of mispricing it. Neither is acceptable:
            # carry the real number.
            _mk = str(pp.get('type') or '').lower()
            _sd = str((_flip['side'] if _flip else pp.get('side')) or '').upper()
            _odds = None
            if _mk == 'ml':
                _odds = (row.get('home_ml_close') if _sd == 'HOME'
                         else row.get('away_ml_close'))
                if _odds is None:
                    _odds = (row.get('close_home_ml') if _sd == 'HOME'
                             else row.get('close_away_ml'))
                if _odds is None:
                    _odds = pp.get('_ml_price_at_pick')
            elif _mk in ('rl', 'spread', 'puckline', 'pl'):
                _odds = (row.get('close_spread_home_price') if _sd == 'HOME'
                         else row.get('close_spread_away_price'))
            elif _mk == 'total':
                _lab = str((_flip['label'] if _flip else pp.get('label')) or '').lower()
                _odds = (row.get('close_total_under_price') if 'under' in _lab
                         else row.get('close_total_over_price'))
            # A FLIP inverts the side, so the flipped side's own price is the
            # one that applies -- never the price of the side we left behind.
            if _flip and _mk in ('rl', 'spread', 'puckline', 'pl'):
                _odds = (row.get('close_spread_home_price') if _sd == 'HOME'
                         else row.get('close_spread_away_price'))

            # ══ 2026-12-01 · NCAAB SIDES ANSWER TO THE ENGINE ══════════
            # A primary_play spread on a game the engine did not ship is
            # outside the only cell it measured an edge in. Refused here,
            # before `_entry`, so it never enters the pool -- and only
            # when the scorer actually produced rows, so a dark scorer
            # does not read as "no NCAAB side qualifies".
            if (sport == 'NCAAB' and _ncaab_scored
                    and str(pp.get('type') or '').lower() in ('spread', 'rl')
                    and str(row.get('game_id')) not in _ncaab_shipped):
                print(f'  ⛔ NCAAB card: REFUSED {pp.get("label")!r} — the '
                      f'engine did not ship this game; outside the '
                      f'0-6/top20 cell its spread record is flat or '
                      f'negative against its own null')
                continue

            # Unproven-sport bar. Placed HERE because it is expressed in
            # price and `_odds` is only resolved above -- and before
            # `_entry` so a refused leg never enters the pool at all
            # (feedback_gate_the_stored_row_not_the_inflight_row).
            _gate_ok, _gate_why = card_unproven_gate_ok(
                sport, pp.get('conviction'), _odds)
            if not _gate_ok:
                print(f'  ⛔ {sport} card: REFUSED {pp.get("label")!r} '
                      f'({tier}) — {_gate_why}')
                continue

            _entry = {
                'sport': sport,
                'game_id': row.get('game_id'),
                'game': f"{row.get('away_team')} @ {row.get('home_team')}",
                'tier': tier,
                'odds': _odds,
                'label': (_flip['label'] if _flip
                          else (pp.get('label') or '')),
                'side': (_flip['side'] if _flip else pp.get('side')),
                # Carries BOTH flip origins. _flip is this composer's own
                # flip; _flipped_from is a flip already applied at source by
                # flip_football_spreads.py, in which case the composer skips
                # its own. The football lock downstream needs to know a pick
                # is a recorded flip either way, or it reuses the published
                # pick and the card contradicts its own badge.
                # 2026-11-14: read every flip marker, or the lock below
                # does not know an oddscrowd-flipped pick is a flip and the
                # card contradicts its own badge -- the exact failure this
                # field was added to prevent (flip_markers.py).
                'flipped_from': (
                    _flip['from'] if _flip
                    else ((flip_record(pp) or {}).get('label'))),
                'type': pp.get('type'),
                'conviction': pp.get('conviction') or 0,
                'sub': pp.get('sub'),
                # 2026-10-11: check_card_integrity warns "spread pick with
                # no line on the card" on every football side, because the
                # number only existed inside the label string ("TEN +7.5").
                # Anything consuming the card structurally — the grader,
                # the app, a receipt — had to re-parse prose to find the
                # line it was graded against. Carry it as a field.
                'line': (_flip['line'] if _flip else pp.get('line')),
                # 2026-10-11: Andy-approved overrides are carried through so
                # the publish-lock and the item cap below can treat them
                # differently from an auto-composed pick. set_manual_pick.py
                # stamps _manual_correction; see its docstring for why a
                # primary_play write is the single source both cards read.
                'manual': bool(pp.get('_manual_correction')),
            }
            # Below-tier picks are set aside, not published. The composer
            # uses them ONLY to reach the floor, and each keeps its real
            # tier so nothing is misrepresented as STRONG.
            if _below_tier:
                _entry['_floor_candidate'] = True
                below_tier_out.append(_entry)
            else:
                picks.append(_entry)
        # == 2026-10-30 . PUBLISH THE NUMBER THIS SLATE ALREADY COMMITTED ==
        # ANDY, on tonight's dog spreads. Lakers @ Golden State went out as
        # Warriors +1.5 (-108) on the Fade at 13:51 and Warriors +3.5 (-115)
        # here at 21:53 -- same side, two points apart. Orlando @ Toronto
        # agreed on +5.5 but priced it -105 there and -110 here.
        #
        # Neither composer mis-derived anything. Both read close_spread at
        # their own run time and that column moves with the money: 89% of it
        # came in on the Lakers and the spread walked 1.5 -> 3.5 across the
        # eight hours between the two publishes.
        #
        # So the first surface to publish a side COMMITS the number, and
        # every surface after it shows that number -- the same
        # first-publisher-wins rule publish_lock already applies to tier.
        # Overrides are printed, never silent, because a number changing
        # under a user is exactly what this is meant to stop.
        try:
            from public_receipt import frozen_quote as _fq
            _reconciled = 0
            for _pk in picks:
                _mkt = str(_pk.get('type') or '').lower()
                if _mkt not in ('rl', 'spread', 'total', 'puckline', 'pl'):
                    continue
                _q = _fq(sport.upper(), _pk.get('game_id'), _mkt,
                         _pk.get('side'))
                if not _q:
                    continue
                # == 2026-11-01 . PRICE BEFORE THE LINE COMPARISON ==
                # This block used to `continue` as soon as the line
                # AGREED, which skipped applying the committed PRICE. A
                # hand-set pick carries no odds (set_manual_pick has no
                # --odds), so 'WAS -6' -- whose line already matched --
                # shipped with odds=None and receipt_invariants refused
                # it: published on the card, no receipt, never graded.
                # The committed price is owed to the pick whether or not
                # the number moved.
                if _pk.get('odds') is None and _q.get('odds') is not None:
                    _pk['odds'] = _q['odds']
                    print(f'  = {sport} sweat: {_pk.get("label")!r} priced '
                          f'{_q["odds"]:+d} from the {_q["surface"]} row '
                          f'this slate already published')
                if _q.get('line') is None:
                    continue
                try:
                    _same = abs(float(_q['line'])
                                - float(_pk.get('line'))) < 0.01
                except (TypeError, ValueError):
                    _same = False
                if _same:
                    continue
                # == 2026-11-01 . DO NOT PIN TO A NUMBER THAT HAS LEFT THE
                # == MARKET
                # ANDY: "Stale lines being pinned needs a discussion as
                # well, that need sto be fix this is unsat."
                # First-publisher-wins is right while the committed number
                # is still bettable. Today it pinned the card to IND +7.5
                # with 0 captures at that number and 227 at +10 -- a pick
                # advertised at a line nobody was offering. So the
                # commitment holds only while the market still has it.
                # posted_today returns None when it cannot tell, and None
                # keeps the old behaviour: a line_history outage must not
                # start moving published numbers.
                try:
                    import posted_line_check as _PLC
                    _ctx_away = (str(_pk.get('game') or '').split(' @ ')[0]
                                 or None)
                    _ctx_home = (str(_pk.get('game') or '').split(' @ ')[-1]
                                 or None)
                    _old_ok = _PLC.posted_today(
                        sport, _pk.get('game_id'), _mkt,
                        str(_pk.get('side') or '').lower(), _q['line'],
                        today_et(), _ctx_away, _ctx_home)
                    _new_ok = _PLC.posted_today(
                        sport, _pk.get('game_id'), _mkt,
                        str(_pk.get('side') or '').lower(), _pk.get('line'),
                        today_et(), _ctx_away, _ctx_home)
                    if _old_ok is False and _new_ok is True:
                        print(f'  ! {sport} sweat: NOT pinning '
                              f'{_pk.get("label")!r} to {_q["line"]} -- that '
                              f'number has 0 captures today while '
                              f'{_pk.get("line")} is live. Keeping the '
                              f'bettable number (stale-commitment override).')
                        _pk['_commitment_declined'] = {
                            'committed_line': _q.get('line'),
                            'reason': 'committed line not posted today'}
                        continue
                except ImportError:
                    pass
                except Exception as _ple:                      # noqa: BLE001
                    print(f'  !! posted-line check failed, honouring the '
                          f'commitment: {_ple}')
                print(f'  = {sport} sweat: {_pk.get("label")!r} line '
                      f'{_pk.get("line")} -> {_q["line"]} to match the '
                      f'number {_q["surface"]} already published '
                      f'({str(_q.get("published_at"))[:19]})')
                _pk['line'] = _q['line']
                if _q.get('odds') is not None:
                    _pk['odds'] = _q['odds']
                # the label is what the subscriber reads; leaving it on the
                # pre-alignment number publishes a pick that grades at a
                # different handicap than it advertises
                _relabelled = _relabel_to_line(_pk.get('label'), _q['line'],
                                               _mkt)
                if _relabelled != _pk.get('label'):
                    print(f'    label {_pk.get("label")!r} -> '
                          f'{_relabelled!r} so the text matches the number')
                    _pk['_label_before_commit'] = _pk.get('label')
                    _pk['label'] = _relabelled
                _pk['_line_committed_by'] = _q.get('surface')
                _reconciled += 1
            if _reconciled:
                print(f'  {sport} sweat: {_reconciled} line(s) aligned to '
                      f'the slate commitment')
        except Exception as _fe:                            # noqa: BLE001
            print(f'  ! {sport} sweat: line-commitment check unavailable '
                  f'({type(_fe).__name__}: {_fe}) -- numbers may disagree '
                  f'with another surface')
        if _skipped_past:
            print(f'  ⏭  {sport} sweat: skipped {_skipped_past} already-played games')
        if _skipped_wrong_et_date:
            print(f'  ⏭  {sport} sweat: skipped {_skipped_wrong_et_date} not-tonight games (ET play date mismatch)')
        if _skipped_preseason:
            print(f'  🚫 {sport} sweat: dropped {_skipped_preseason} PRESEASON game(s) — not bettable')
        if _skipped_unactionable:
            print(f'  🚫 {sport} sweat: dropped {_skipped_unactionable} '
                  f'withdrawn/floor pick(s) — the read stays visible on the '
                  f'game card, it is just not a candidate here')
    # ══ 2026-12-01 · THE NCAAB ENGINE IS NOW THE SOURCE OF ITS SIDES ══
    # Until today `ncaab_game_context.engine_score` was written on every
    # unplayed game by a scheduled job and read by NOTHING but a watchdog.
    # The card's NCAAB pool came from `primary_play`, a different writer
    # with no measured gate behind it, and on 12-01 every one of the
    # engine's five shipped plays sat on a game whose primary_play was an
    # ml or total at COVERAGE carrying `_unactionable: "UNQUOTED: no
    # posted ml on this game"` -- i.e. the card was selecting a market
    # the books do not even quote, while the only side with a forward
    # gate behind it was invisible.
    #
    # Andy: "wire the engine into the sweat card".
    picks += _ncaab_engine_picks(today, _tomorrow_str, ko_cutoff,
                                 below_tier_out, picks)

    # Rank by conviction DESC — cap-at-5 applied at composition step
    picks.sort(key=lambda p: -p.get('conviction', 0))
    return picks


#: The engine ships a spread ONLY inside the one cell it measured an edge
#: in -- band=top20 AND line_bucket=0-6 -- where, pooled over three
#: holdout cutoffs against the right null (backing that same side blindly
#: in the same bucket), it ran +13.8pp on favourites (n=72) and +8.4pp on
#: dogs (n=105), 62.5% / 60.0% against a 52.38% break-even. Every other
#: cell is flat or NEGATIVE: 6-12 dogs hit 56.6% against a 58.8% null.
#: `shipped` already encodes that gate, so this reads the flag and does
#: not re-derive it ([[feedback_a_tier_cap_is_not_a_gate]]).
ENGINE_TIER = 'STRONG'


def _engine_spread(row):
    """The spread block of a context row's engine_score, or {}."""
    es = row.get('engine_score')
    if isinstance(es, str):
        try:
            es = json.loads(es)
        except Exception:                                      # noqa: BLE001
            return {}
    if not isinstance(es, dict):
        return {}
    sp = es.get('spread')
    return sp if isinstance(sp, dict) else {}


def _ncaab_engine_picks(today, tomorrow, ko_cutoff, below_tier_out,
                        already) -> list:
    """Card entries for the NCAAB spreads the engine shipped.

    Shape matches the primary_play path exactly so every downstream gate
    -- juice, dedupe, publish lock, receipts -- applies unchanged.

    Tier is STRONG, and that is a measurement and not a label. A shipped
    play is by construction inside the only cell where the engine beat
    the right null, by 8-14pp on n=72/105. It is deliberately NOT PRIME:
    the cell is one season and the engine has no forward record yet, and
    promoting on a backtest cell is how 4/4 lens agreement once promoted
    the WORST bucket to the top tier
    ([[feedback_lens_agreement_must_not_promote_a_tier]]).

    Conviction is the model's own probability for the side it picked,
    0.5 + |p - 0.5|, as a percentage -- a probability, not an edge score,
    which is the convention the card's bands already assume
    ([[feedback_conviction_is_a_probability_or_an_edge]]).
    """
    if 'NCAAB' not in _in_season_sports():
        return []
    try:
        rows = sb_get('ncaab_game_context', {
            'game_date': f'in.({today},{tomorrow})',
            'engine_score': 'not.is.null',
            'select': '*',
        })
    except Exception as e:                                     # noqa: BLE001
        print(f'  ⚠ NCAAB engine fetch failed: {e}')
        return []
    if not rows:
        print('  ⚠ NCAAB engine: engine_score is NULL on every row for '
              f'{today} — the scorer has not run, so the card has no '
              'measured NCAAB side')
        return []

    from datetime import datetime as _dt, timezone as _tz
    have_games = {str(p.get('game_id')) for p in (already or [])}
    out = []
    n_ship = n_started = n_gate = n_dupe = 0
    for row in rows:
        sp = _engine_spread(row)
        if not sp.get('shipped'):
            continue
        n_ship += 1
        # A score written after tip is not a prediction, and the card must
        # not publish a started game either.
        try:
            _t = _dt.fromisoformat(
                str(row.get('game_time_et')).replace('Z', '+00:00'))
            if _t.tzinfo is None:
                _t = _t.replace(tzinfo=_tz.utc)
            if _t <= ko_cutoff:
                n_started += 1
                continue
        except Exception:                                      # noqa: BLE001
            pass

        cs = row.get('close_spread')
        try:
            cs = float(cs)
        except (TypeError, ValueError):
            print(f'  ⛔ NCAAB engine: {row.get("game_id")} shipped with no '
                  f'close_spread — refused, a side with no line is '
                  f'unactionable')
            continue
        side = str(sp.get('side') or '').upper()
        if side not in ('HOME', 'AWAY'):
            print(f'  ⛔ NCAAB engine: {row.get("game_id")} side '
                  f'{side!r} is neither HOME nor AWAY — refused')
            continue
        # close_spread is a HOME HANDICAP (verified n=452, corr +0.7119
        # with the actual home margin when negated), so the away side's
        # number is its negation ([[feedback_the_spread_sign_map_is_per_sport]]).
        if side == 'HOME':
            line = cs
            odds = row.get('close_spread_home_price')
            team = str(row.get('home_team'))
        else:
            line = -cs
            odds = row.get('close_spread_away_price')
            team = str(row.get('away_team'))
        # The engine names the team it picked; if that disagrees with the
        # side it reported, the row is self-contradictory and is refused
        # rather than resolved in favour of one of them.
        if sp.get('team') and str(sp.get('team')) != team:
            print(f'  ⛔ NCAAB engine: {row.get("game_id")} says side '
                  f'{side} but names {sp.get("team")!r}, which is not '
                  f'{team!r} — refused')
            continue

        conv = sp.get('confidence')
        try:
            conv = round(100.0 * (0.5 + abs(float(conv))))
        except (TypeError, ValueError):
            print(f'  ⛔ NCAAB engine: {row.get("game_id")} has no '
                  f'confidence — refused')
            continue

        ok, why = card_unproven_gate_ok('NCAAB', conv, odds)
        if not ok:
            n_gate += 1
            print(f'  ⛔ NCAAB engine: REFUSED {team} {line:+g} — {why}')
            continue

        gid = str(row.get('game_id'))
        if gid in have_games:
            n_dupe += 1
            print(f'  ⛔ NCAAB engine: {team} {line:+g} dropped — the card '
                  f'already holds a play on game {gid}')
            continue

        out.append({
            'sport': 'NCAAB',
            'game_id': gid,
            'game': f"{row.get('away_team')} @ {row.get('home_team')}",
            'tier': ENGINE_TIER,
            'odds': odds,
            'label': f'{team} {line:+g}',
            'side': side,
            'flipped_from': None,
            'type': 'spread',
            'conviction': conv,
            'sub': (f'engine {sp.get("band")} band, line bucket '
                    f'{sp.get("line_bucket")}'),
            'line': line,
            'manual': False,
            'source_table': 'ncaab_game_context.engine_score',
            'engine_version': (row.get('engine_score') or {}).get('version')
            if isinstance(row.get('engine_score'), dict) else None,
        })
        have_games.add(gid)

    print(f'  🧮 NCAAB engine: {n_ship} shipped of {len(rows)} scored → '
          f'{len(out)} card pick(s)'
          + (f'; {n_started} already tipped' if n_started else '')
          + (f'; {n_gate} refused by the price/conviction bar' if n_gate else '')
          + (f'; {n_dupe} already on the card' if n_dupe else ''))
    for p in out:
        print(f'     ✓ {p["label"]} ({p["odds"]:+g}) conv {p["conviction"]} '
              f'{p["tier"]} — {p["sub"]}')
    return out


# ── 2026-09-21 CROSS-SPORT CONVICTION CALIBRATION ──────────────────────
# Merging every sport into ONE ranked list raises a question the old
# two-section card never had to answer: is an NFL 75 the same bet as an
# MLB 75? Measured on 14,407 graded public_receipts, it is not —
#
#   band     MLB                NFL                NCAAF
#   60-70    61.5% (n=1092)     59.3% (n=167)      42.9% (n=49)
#   70-80    68.1% (n=965)      58.3% (n=115)      50.0% (n=36)
#   80-101   58.2% (n=861)      50.7% (n=67)       61.3% (n=31)
#
# Football conviction runs ~10pp hotter than MLB for the same realised hit
# rate (NFL median conviction 60 vs MLB 50), so a raw-conviction sort
# quietly promotes football over better MLB plays.
#
# MLB's top band also looks INVERTED above — 80+ at 58.2% under 70-80 at
# 68.1%. That is Simpson's paradox, not a broken model. Split the same
# 80+ picks by the surface that produced them:
#
#   MLB 80+ by source_table        W-L      n     hit
#   mlb_game_results (ML/total)    66-27    93   71.0%  [61-79]
#   mlb_pipeline_props            154-113  267   57.7%
#   daily_best_bet_history (POTD)  56-54   110   50.9%
#   daily_dawg (DotD)              67-73   140   47.9%
#
# Inside the game-results lineage conviction is cleanly monotone
# (55.6 -> 57.9 -> 61.5 -> 71.0). The band only looked bad because DotD
# and POTD supply 250 of its 610 picks and both lose at high conviction.
# So the honest key is (sport, source_table, band) — a pick's lineage
# matters as much as its number, and a conviction-100 DotD is simply not
# the same bet as a conviction-100 total.
#
# Learned at run time from our own graded receipts rather than frozen
# into a constant that goes stale the moment a surface is recalibrated.
_CAL_BANDS = ((0, 50), (50, 60), (60, 70), (70, 80), (80, 101))
_CAL_PRIOR_WEIGHT = 25      # pseudo-observations pulling thin cells to prior
_CAL_MIN_TOTAL = 200        # below this the whole table is untrustworthy
_cross_sport_cal_cache = None


def _cal_band(cv) -> int:
    try:
        cv = float(cv or 0)
    except (TypeError, ValueError):
        cv = 0.0
    for lo, hi in _CAL_BANDS:
        if lo <= cv < hi:
            return lo
    return _CAL_BANDS[-1][0]


def _cross_sport_calibration():
    """Hit rates learned from graded public_receipts, at three grains.

    Returns a dict holding, for each grain, the shrunk hit rate:
        ('cell', sport, source_table, band)  most specific
        ('sb',   sport, band)                sport + band
        ('s',    sport)                      sport overall
        '_base'                              global
    plus raw (w, n) under ('n', ...) keys so callers can report support.

    Each level is shrunk toward the level above it (hierarchical / partial
    pooling) rather than toward a single global prior. That way a 25-pick
    cell leans on its sport's own band rate instead of on a number drawn
    mostly from MLB props, and a sport with no history at all (NHL/NBA
    before their openers) lands on the global base instead of at zero.

    Returns None when there isn't enough graded history, in which case the
    caller falls back to raw conviction ordering.
    """
    global _cross_sport_cal_cache
    if _cross_sport_cal_cache is not None:
        return _cross_sport_cal_cache or None
    try:
        rows = []
        for off in range(0, 40000, 1000):
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/public_receipts",
                headers=HEADERS,
                params={'select': 'sport,conviction,result,source_table',
                        'limit': 1000, 'offset': off},
                timeout=30)
            if r.status_code != 200:
                break
            chunk = r.json()
            if not isinstance(chunk, list):
                break
            rows += chunk
            if len(chunk) < 1000:
                break
        cell = {}; sb = {}; sp = {}
        g_w = g_n = 0
        for x in rows:
            sport = str(x.get('sport') or '').upper()
            cv = x.get('conviction')
            res = str(x.get('result') or '').lower()
            st = x.get('source_table') or '?'
            # Parlays ('MULTI') are a different animal — a 4-leg card at
            # conviction 84 hits 17% because it needs four things to land.
            # Leaving them in would poison the 80+ band for everyone.
            if not sport or sport == 'MULTI' or cv is None:
                continue
            if not (res.startswith('w') or res.startswith('l')):
                continue
            win = 1 if res.startswith('w') else 0
            b = _cal_band(cv)
            g_w += win; g_n += 1
            for tbl, key in ((cell, (sport, st, b)), (sb, (sport, b)), (sp, (sport,))):
                slot = tbl.setdefault(key, [0, 0])
                slot[0] += win; slot[1] += 1
        if g_n < _CAL_MIN_TOTAL:
            _cross_sport_cal_cache = {}
            return None
        base = g_w / g_n
        K = _CAL_PRIOR_WEIGHT
        out = {'_base': base}
        # sport level shrinks to global
        for (sport,), (w, n) in sp.items():
            out[('s', sport)] = (w + K * base) / (n + K)
            out[('n', 's', sport)] = (w, n)
        # sport+band shrinks to sport
        for (sport, b), (w, n) in sb.items():
            prior = out.get(('s', sport), base)
            out[('sb', sport, b)] = (w + K * prior) / (n + K)
            out[('n', 'sb', sport, b)] = (w, n)
        # cell shrinks to sport+band
        for (sport, st, b), (w, n) in cell.items():
            prior = out.get(('sb', sport, b), out.get(('s', sport), base))
            out[('cell', sport, st, b)] = (w + K * prior) / (n + K)
            out[('n', 'cell', sport, st, b)] = (w, n)
        _cross_sport_cal_cache = out
        return out
    except Exception as e:
        print(f'  ⚠️  cross-sport calibration unavailable ({e}) — '
              f'falling back to raw conviction')
        _cross_sport_cal_cache = {}
        return None


def _calibrated_score(sport: str, conviction, cal, source_table=None) -> float:
    """Expected hit rate for this pick — the cross-sport sort key.

    Backs off cell -> sport+band -> sport -> global, so a pick from a
    lineage we have never graded still ranks somewhere sensible instead
    of being excluded by a missing key.
    """
    if not cal:
        return 0.0
    # ══ 2026-11-05 · AN UNSCORED PICK MUST NOT INHERIT A MEASURED BAND ══
    # _cal_band does `float(cv or 0)`, so conviction 0/None lands in the
    # lowest band and walks away with that band's HISTORICAL hit rate as
    # its quality score. On 2026-11-05 that band scored 0.5819 while the
    # conviction-59 band scored 0.5534, so two picks the engine had never
    # scored at all sorted ABOVE every pick it had — and became ranks 1
    # and 2 of the Sweat Card, each subtitled with a NEGATIVE edge
    # ("Utah Mammoth ML · 0% vs 55% implied — -54.5pp edge").
    #
    # Conviction 0 means "no opinion was recorded", not "an opinion of
    # zero": every NCAAB read carries 0 and both NHL picks above did too.
    # 0.0 is already this function's no-information return one line up,
    # so an unscored pick now sorts below anything genuinely scored
    # instead of borrowing a stranger's track record.
    # feedback_unmeasured_signal_must_not_outweigh_measured,
    # feedback_falsy_zero_invented_a_tier_and_a_confidence.
    try:
        if conviction is None or float(conviction) <= 0:
            return 0.0
    except (TypeError, ValueError):
        return 0.0
    sport = (sport or 'MLB').upper()
    b = _cal_band(conviction)
    st = source_table or '?'
    hit = (cal.get(('cell', sport, st, b))
           or cal.get(('sb', sport, b))
           or cal.get(('s', sport))
           or cal.get('_base', 0.5))
    try:
        cv = float(conviction or 0)
    except (TypeError, ValueError):
        cv = 0.0
    # Conviction still breaks ties INSIDE a cell, scaled small enough
    # (max 0.001) that it can never jump a cell boundary.
    return float(hit) + (cv / 100.0) * 0.001


# Sport emoji fallback so every unified pick renders an icon without the
# client mapping anything. MLB picks carry a contextual icon already
# (🏆 Jerry / 🐕 dawg / 🎯 prop / 📊 total); football picks carry none.
_SPORT_ICON = {'MLB': '⚾', 'NFL': '🏈', 'NCAAF': '🏈',
               'NBA': '🏀', 'NHL': '🏒', 'NCAAB': '🏀', 'UFC': '🥊'}


def find_bucket_angle(games):
    """Identify the strongest bucket-bet angle across the slate.
    Looks for: starter with very bad innings 4-6 ERA + offense with strong
    4-6 R/G + opposing bullpen rested. Returns dict or None."""
    best = None
    best_score = 0
    for g in games:
        # Need pitcher names + recent splits
        for side in ("home", "away"):
            opp = "away" if side == "home" else "home"
            try:
                pitcher = g.get(f"{side}_pitcher")
                if not pitcher:
                    continue
                # Look for late-bucket starter weakness driving an over angle
                # Pull pitcher inning_4_6 ERA
                pr = sb_get("mlb_pitcher_stats", {
                    "player_name": f"eq.{pitcher}",
                    "select": "innings_4_6_era,innings_4_6_ip",
                    "limit": "1",
                })
                if not pr:
                    continue
                era_46 = pr[0].get("innings_4_6_era")
                ip_46 = pr[0].get("innings_4_6_ip") or 0
                if era_46 is None or ip_46 < 8:
                    continue
                if float(era_46) < 6.0:
                    continue
                # Opponent's bullpen workload
                opp_team = g.get(f"{opp}_team")
                opp_pen_relievers = g.get(f"{opp}_bp_relievers_3d") or 0
                # Score the angle
                score = float(era_46) * 5
                if opp_pen_relievers <= 7:
                    score += 10  # opposing pen rested = late innings carry
                if score > best_score:
                    best_score = score
                    best = {
                        "game": f"{g.get('away_team')} @ {g.get('home_team')}",
                        "type": "innings_4_6_over",
                        "headline": f"{opp_team} team total OVER innings 4-6",
                        "reason": f"{pitcher} 4-6 ERA {era_46} over {ip_46} IP — bucket disaster",
                        "extra": f"Opp pen rested ({opp_pen_relievers} relievers used last 3d)" if opp_pen_relievers <= 7 else None,
                    }
            except Exception:
                continue
    return best


def find_nrfi_lock(games, tier_rates):
    """Find PRIME tier (90-94) NRFI game. Returns dict or None.

    2026-08-12 sample-size + break-even discipline:
      * Require rate_row.total >= 30 (statistical significance)
      * Require lifetime hit_rate >= 55% (clears typical NRFI juice of
        -110 to -130 which needs 52.4-56.5% break-even)
      * If either fails, return None (don't publish as PRIME lock)
    Prevents surfacing n=8 62.5% coin-flip as a "PRIME" recommendation.
    """
    candidates = [g for g in games if 90 <= (g.get("nrfi_score") or 0) <= 94]
    if not candidates:
        return None
    candidates.sort(key=lambda g: -(g.get("nrfi_score") or 0))
    g = candidates[0]
    rate_row = tier_rates.get("nrfi_prime_90_94", {}) or {}
    n = rate_row.get("total") or 0
    hr = (rate_row.get("hit_rate") or 0) * 100
    # Discipline gates — suppress publication if signal is weak/small
    if n < 30 or hr < 55:
        print(f"  🚫 NRFI PRIME lock suppressed: n={n} hit={hr:.1f}% "
              f"(need n>=30 AND hit>=55% to publish)")
        return None
    _nrfi = g.get("nrfi_score")
    return {
        "game": f"{g.get('away_team')} @ {g.get('home_team')}",
        # Phase 1 of engine_clarity_refactor (2026-06-18): bare `score`
        # on LOCK was the NRFI 1st-inning signal score (0-100), NOT the
        # sweat score that appears elsewhere with the same key. Adding
        # explicit `nrfi_score` field while keeping `score` for back-
        # compat. Next refactor cycle removes `score` after app rolls
        # forward to the namespaced key.
        "score": _nrfi,           # deprecated — back-compat only
        "nrfi_score": _nrfi,       # canonical field, app should consume this
        "score_source": "nrfi_score",
        "tier": "PRIME",
        "tier_source": "nrfi_band",  # explicit attribution
        "audited_rate": round(hr, 1),
        "audited_n": n,
        "context": {
            "home_pitcher": g.get("home_pitcher"),
            "away_pitcher": g.get("away_pitcher"),
            "home_first_inn_era": g.get("home_first_inning_era"),
            "away_first_inn_era": g.get("away_first_inning_era"),
        },
    }


def find_yrfi_lock(games, tier_rates):
    """Find YRFI lean games.

    2026-08-12 sample-size + break-even discipline:
      * Require rate_row.total >= 50 (YRFI markets are common enough that
        the bar is higher than NRFI)
      * Require lifetime hit_rate >= 58% (typical YRFI juice is -130 to
        -150 which needs 56.5-60% break-even). Lifetime YRFI at 57% is
        essentially break-even at typical juice — don't publish as a lock.
    """
    candidates = [g for g in games if (g.get("nrfi_score") or 100) <= 40]
    if not candidates:
        return None
    candidates.sort(key=lambda g: g.get("nrfi_score") or 100)  # lowest = strongest YRFI
    g = candidates[0]
    rate_row = tier_rates.get("yrfi_lean_le40", {}) or {}
    n = rate_row.get("total") or 0
    hr = (rate_row.get("hit_rate") or 0) * 100
    if n < 50 or hr < 58:
        print(f"  🚫 YRFI lock suppressed: n={n} hit={hr:.1f}% "
              f"(need n>=50 AND hit>=58% to publish)")
        return None
    _yrfi = g.get("nrfi_score")
    return {
        "game": f"{g.get('away_team')} @ {g.get('home_team')}",
        # Phase 1 namespacing (2026-06-18): YRFI uses the same nrfi_score
        # column (low score = YRFI lean), so `yrfi_score` is added as
        # the canonical app-side key. `score` retained for back-compat.
        "score": _yrfi,           # deprecated — back-compat only
        "yrfi_score": _yrfi,       # canonical field
        "score_source": "yrfi_score",
        "tier": "YRFI",
        "tier_source": "yrfi_band",
        "audited_rate": round(hr, 1),
        "audited_n": n,
    }


_V4_OVER_SUPPRESSED_CARD_CACHE = None


def _is_v4_over_suppressed_card():
    """Reads model_health.over_suppressed (auto-flipped nightly by
    audit_v4_health.py). Cached per-run. Defaults to True (safe) if
    table unreadable."""
    global _V4_OVER_SUPPRESSED_CARD_CACHE
    if _V4_OVER_SUPPRESSED_CARD_CACHE is not None:
        return _V4_OVER_SUPPRESSED_CARD_CACHE
    try:
        rows = sb_get("model_health", {
            "model_version": "eq.v4",
            "order": "computed_date.desc",
            "limit": "1",
            "select": "over_suppressed",
        }) or []
        if rows and rows[0].get("over_suppressed") is not None:
            _V4_OVER_SUPPRESSED_CARD_CACHE = bool(rows[0]["over_suppressed"])
            return _V4_OVER_SUPPRESSED_CARD_CACHE
    except Exception:
        pass
    _V4_OVER_SUPPRESSED_CARD_CACHE = True
    return True


def find_total_edges(games, min_delta=1.5):
    """Find games where the model projects a total meaningfully different
    from the market line. |projected_total - close_total| >= min_delta.
    Returns top 2 by absolute delta. No calibrated cohort yet — these go
    in the Sweat Card with a neutral 60% prior.

    Direction follows model: model > market => OVER lean, < market => UNDER.

    2026-05-24: v4 OVER picks audit 43.2% (30d) / 40.9% (7d) / 25% (3d) per
    audit_v4_totals — model has calibration drift toward over-projecting
    runs in May. UNDER picks audit 55% (30d, healthy). Suppression now
    AUTO-THROTTLED via model_health.over_suppressed flag (flipped nightly
    by audit_v4_health.py with hysteresis).
    """
    OVER_SUPPRESSED = _is_v4_over_suppressed_card()
    candidates = []
    for g in games:
        pt = g.get("projected_total")
        ct = g.get("close_total")
        if pt is None or ct is None:
            continue
        try:
            delta = float(pt) - float(ct)
        except (TypeError, ValueError):
            continue
        if abs(delta) < min_delta:
            continue
        direction = "OVER" if delta > 0 else "UNDER"
        if direction == "OVER" and OVER_SUPPRESSED:
            continue  # suppressed per audit_v4_totals
        candidates.append({
            "game": f"{g.get('away_team')} @ {g.get('home_team')}",
            "projected_total": round(float(pt), 1),
            "close_total": round(float(ct), 1),
            "delta": round(delta, 2),
            "direction": direction,
        })
    candidates.sort(key=lambda c: -abs(c["delta"]))
    return candidates[:2]


def collect_skip_alerts(games):
    """Surface games in skip-tier (NRFI 95+) so card can warn against them."""
    volatile = [g for g in games if (g.get("nrfi_score") or 0) >= 95]
    return [
        {"game": f"{g.get('away_team')} @ {g.get('home_team')}", "nrfi_score": g.get("nrfi_score")}
        for g in volatile
    ]


def top_props_by_type(props, target_type, n=2):
    """Surface top N props of a given type WITH the juice/book gate applied.

    Previously this just returned filtered[:n] — bypassed the
    HITS_OVER_05_CARD_CONV_FLOOR juice floor defined above. As a result
    the card was publishing PRIME hits_over 0.5 picks at -300 juice
    where 72-77% lifetime hit rate is break-even or worse.

    Permanent fix (2026-06-06): apply the juice floor here. Specifically:
      - hits_over 0.5 line: require conviction >= 95 (lifetime says PRIME
        is barely +EV after -300 juice; only the top-of-PRIME survives)
      - all other types: require conviction >= 70 (minimum surface bar)
      - require non-null book_line (no internal-line-only props on card)
    """
    filtered = [p for p in props if p.get("prop_type") == target_type]
    out = []
    for p in filtered:
        conv = p.get("conviction") or 0
        # Bar 1: type-specific juice floor
        if _is_high_juice_hits_over(p):
            if conv < HITS_OVER_05_CARD_CONV_FLOOR:
                continue
        else:
            if conv < 70:
                continue
        # Bar 2: must have a book line attached (rule out internal-only props)
        # Hits_over 0.5 specifically must have a book line — sportsbooks
        # always publish that line, so a missing book line means our
        # Phase 2 attach failed and we don't actually know the price.
        if target_type == "hits_over":
            bl = p.get("book_line")
            if bl is None or (isinstance(bl, (int, float)) and bl == 0):
                continue
        out.append(p)
        if len(out) >= n:
            break
    return out


def _odds_within_range(prop, lo: int = -300, hi: int = 150) -> bool:
    """Per feedback_prop_jerry_odds: only ship props priced in [-300, +150]
    on the direction we're taking. Outside that band, the juice/payout
    profile doesn't support recommending regardless of conviction.

    2026-08-11: added after 4 batter hits_over slipped onto today's card at
    -300 to -475 juice — Aranda -375 with PRIME 77% hit rate is -1.9pt EV
    even at max conviction. Odds unknown → returns True (don't block on
    missing data; other gates handle it — _is_high_juice_hits_over defaults
    conservatively for hits_over 0.5 with null odds).

    Uses over/under odds based on direction. Returns True if:
      * relevant odds field is null (defer to other gates)
      * odds ∈ [lo, hi]
    Returns False if odds fall outside the band.
    """
    direction = (prop.get('direction') or '').lower()
    odds = (prop.get('book_over_odds') if direction == 'over'
            else prop.get('book_under_odds') if direction == 'under'
            else None)
    if odds is None:
        return True  # unknown → defer to other gates
    try:
        odds = int(odds)
    except (TypeError, ValueError):
        return True
    return lo <= odds <= hi


def _is_high_juice_hits_over(prop):
    """Heuristic: hits_over 0.5 lines are nearly always priced -250 to -400
    because 70-80% of MLB starters get a hit. Only returns True (= "apply
    strict floor") when we're actually in juice-trap territory.

    2026-08-11 (v2): now odds-aware. Prior version always returned True for
    hits_over 0.5 regardless of book_odds, which meant a solid pick at
    -180 juice (well within acceptable range) got treated the same as a
    -400 juice trap. Result: 4 batter picks today with 8-signal data stacks
    (Aranda hit 7/7 L7, opp SP 4.42 xERA, opp BP 5.45 ERA) got blocked
    because they were labeled "high juice" without checking the actual
    price.

    Rules:
      * Not hits_over 0.5 → False (no restriction)
      * book_over_odds ≥ -220 (fair juice) → False (data-quality gate handles it)
      * book_over_odds <= -220 (juice territory) → True (require conv ≥ 95)
      * book_over_odds unknown → True (can't verify price, be conservative)

    Also see feedback_prop_jerry_odds: ship props only when odds are in
    [-300, +150]. Outside that range gets skipped upstream, not here.
    """
    if prop.get('prop_type') != 'hits_over':
        return False
    try:
        if float(prop.get('prop_line') or 0) > 0.5:
            return False  # 1.5+ lines are typically +money, unaffected
    except (TypeError, ValueError):
        return False
    odds = prop.get('book_over_odds')
    if odds is None:
        return True  # unknown price → treat as juice trap defensively
    try:
        odds = int(odds)
    except (TypeError, ValueError):
        return True
    # -220 threshold: at 68.75% break-even, a PRIME hit rate of 77% (from
    # 30d audit) clears with ~8pt margin. Below -220 the margin evaporates.
    return odds <= -220


# 30d audit (2026-05-23): outs_OVER STRONG is 0-3 lifetime — three pieces of
# board ammo for anyone screenshotting the card. Hard skip from public
# surfacing. Internal scoring still surfaces it for personal-use review.
#
# Note: This is now a FALLBACK / override on top of the data-driven gate
# below — the calibration-driven path auto-suppresses any cohort that
# falls below break-even. This set stays for cases where we want
# editorial control regardless of recent hit rate (e.g. known broken
# cohorts that haven't accumulated enough sample to auto-skip yet).
PROP_TYPES_SUPPRESSED_FROM_CARD = {'outs_over'}

# Conviction floor for hits_over 0.5 when promoting to a public card slot.
# See _is_high_juice_hits_over docstring.
HITS_OVER_05_CARD_CONV_FLOOR = 95

# Per-prop-type break-even hit rates at typical juice. Used by the
# data-driven auto-suppression gate (2026-05-23). Values come from the
# typical-juice context cited in the 30d prop audit:
#   hits_over @ 0.5  -> -300 typical → 75%
#   hits_over @ 1.5+ -> +130 typical → ~43.5% (use 50% safety margin)
#   hits_under @ 0.5 -> -120 typical → 54.5%
#   ks_over/under    -> -110 typical → 52.4%
#   ha_under         -> -120 → 54.5%
#   ha_over          -> +110 → 47.6%
#   bb_under         -> -120 → 54.5%
#   bb_over          -> +110 → 47.6%
#   er_over          -> -130 typical → 56.5%
#   er_under         -> +110 → 47.6%
#   outs_under       -> -120 → 54.5%
#   outs_over        -> +100 typical (often +money) → 50%
#
# Cohorts hitting BELOW these thresholds on the 30d window are
# auto-suppressed from the card unless 60d also clears. See
# _cohort_eligibility below.
COHORT_BREAK_EVEN_PCT = {
    "hits_over":   {"high_juice": 75.0, "low_juice": 50.0},  # split by line in code
    # 2026-05-23 audit: hits_under typical juice is closer to -130 than -110
    # (sportsbook prices the under at less juice but it's still juiced when
    # the model agrees with the book). Raised from 54.5% → 56.5% to catch
    # the PRIME hits_under cohort at 55.7% — which barely clears -110 but
    # loses money at typical -130 prices. Drives auto-suppression to do
    # what the manual eye was already seeing in the integrity audit.
    "hits_under":  56.5,
    "ks_over":     52.4,
    "ks_under":    52.4,
    "ha_under":    54.5,
    "ha_over":     47.6,
    "bb_under":    54.5,
    "bb_over":     47.6,
    "er_over":     56.5,
    "er_under":    47.6,
    "outs_under":  54.5,
    "outs_over":   50.0,
}

# Minimum graded sample per cohort before we trust the rate enough to
# auto-suppress. Below this, default to "eligible" (insufficient data
# is not evidence of failure).
COHORT_MIN_N = 10

# Card must always fill to at least this many picks. If suppression
# drops the count below this, the gate auto-loosens to 60d-only
# eligibility, then 90d, then no-gate.
MIN_CARD_PICKS = 5


def _break_even_for(prop):
    """Return the break-even hit_rate (0..100) for a given prop.
    Splits hits_over by line since 0.5 is heavily juiced vs 1.5+ which
    is typically plus-money."""
    pt = prop.get("prop_type")
    if pt == "hits_over":
        try:
            line = float(prop.get("prop_line") or 0)
            return COHORT_BREAK_EVEN_PCT["hits_over"]["high_juice"] if line <= 0.5 \
                else COHORT_BREAK_EVEN_PCT["hits_over"]["low_juice"]
        except (TypeError, ValueError):
            return 75.0
    return COHORT_BREAK_EVEN_PCT.get(pt)


def _fetch_cohort_rates(days_back):
    """Pull (prop_type, direction, tier) hit rates over the last N days.
    Returns dict keyed by (prop_type, direction, tier) -> (rate_pct, n).

    Computes on the fly from mlb_pipeline_props (rather than reading
    mlb_tier_calibration) because the calibration table doesn't yet
    have this granular slice. Backfill writer queued separately.
    """
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%d")
    # 2026-09-13 PAGINATION FIX. Prior version passed limit=5000, which
    # PostgREST silently caps at 1000. MLB has ~6,900 graded prop rows in
    # a rolling 30d window — the tier-calibration table on today's Sweat
    # Card was being built from only the most recent ~2 days of data
    # (85% dropped). Range-header pagination pulls the full window, so
    # per-(prop_type, direction, tier) hit rates reflect real 30d sample
    # size instead of noise. Same landmine class as ncaaf ctx 39a12c28.
    rows = []
    for page in range(20):  # 20*1000 = 20k safety cap (30d MLB peak ~7k)
        lo = page * 1000
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/mlb_pipeline_props",
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",
                "Range": f"{lo}-{lo+999}",
                "Range-Unit": "items",
            },
            params={
                "game_date": f"gte.{cutoff}",
                "result": "not.is.null",
                "select": "prop_type,direction,tier,result",
            },
            timeout=20,
        )
        if r.status_code not in (200, 206): break
        chunk = r.json() if isinstance(r.json(), list) else []
        rows.extend(chunk)
        if len(chunk) < 1000: break
    from collections import defaultdict
    agg = defaultdict(lambda: {"W": 0, "L": 0, "P": 0})
    for r in rows:
        pt = r.get("prop_type") or "?"
        d = (r.get("direction") or "").lower() or "?"
        t = (r.get("tier") or "").upper() or "(none)"
        res = (r.get("result") or "").upper()
        if res == "WIN": agg[(pt, d, t)]["W"] += 1
        elif res == "LOSS": agg[(pt, d, t)]["L"] += 1
        elif res == "PUSH": agg[(pt, d, t)]["P"] += 1
    out = {}
    for key, s in agg.items():
        n = s["W"] + s["L"]  # pushes don't count
        out[key] = ((s["W"] / n * 100.0) if n > 0 else None, n)
    return out


# Module-level cache so we don't re-query for every prop. Reset per build.
_COHORT_RATES_30D = None
_COHORT_RATES_60D = None
_COHORT_RATES_90D = None


def _cohort_eligibility(prop, gate_window="30d"):
    """Return one of: 'eligible', 'demote', 'suppress'.

    Rules:
      - 30d hit_rate >= break_even + safety_margin (n>=10) -> 'eligible'
      - 30d below but 60d >= break_even (n>=10) -> 'demote' (drop tier one level)
      - 60d also below (n>=10) -> 'suppress'
      - Insufficient sample anywhere -> 'eligible' (no data is not failure)

    SAFETY_MARGIN (2026-06-06): added 1.5pt buffer above break-even so
    cohorts hovering within ±1pt of break-even (statistically zero-EV at
    typical juice) get suppressed instead of slipping through. Was a real
    issue: hits_under STRONG at 57.2% on n=187 cleared the 56.5% break-even
    by 0.7pt, but recent 7-day was 52% — variance was reverting it back to
    break-even. Now requires 58% to clear, forcing a meaningful edge.

    `gate_window` lets the caller loosen the gate when the card has
    been over-suppressed (graceful-degradation fallback).
    """
    global _COHORT_RATES_30D, _COHORT_RATES_60D, _COHORT_RATES_90D
    if _COHORT_RATES_30D is None:
        _COHORT_RATES_30D = _fetch_cohort_rates(30)

    pt = prop.get("prop_type")
    direction = (prop.get("direction") or "").lower()
    tier = (prop.get("tier") or "").upper()
    break_even = _break_even_for(prop)
    if break_even is None:
        return "eligible"  # unknown prop type — don't suppress

    SAFETY_MARGIN = 1.5  # pp above break-even to clear the gate
    threshold = break_even + SAFETY_MARGIN

    def _check(rates):
        r = rates.get((pt, direction, tier))
        if r is None: return None
        rate, n = r
        if rate is None or n < COHORT_MIN_N:
            return None  # insufficient sample
        return rate >= threshold

    pass_30 = _check(_COHORT_RATES_30D)

    if gate_window == "30d":
        if pass_30 is True: return "eligible"
        if pass_30 is None: return "eligible"  # sample too small to suppress
        # 30d says fail — check 60d
        if _COHORT_RATES_60D is None:
            _COHORT_RATES_60D = _fetch_cohort_rates(60)
        pass_60 = _check(_COHORT_RATES_60D)
        if pass_60 is True: return "demote"
        if pass_60 is None: return "eligible"  # 60d sample too small either
        return "suppress"

    # gate_window in {"60d", "90d", "off"} — used by degradation fallback
    if gate_window == "60d":
        if _COHORT_RATES_60D is None:
            _COHORT_RATES_60D = _fetch_cohort_rates(60)
        pass_60 = _check(_COHORT_RATES_60D)
        if pass_60 is False: return "suppress"
        return "eligible"
    if gate_window == "90d":
        if _COHORT_RATES_90D is None:
            _COHORT_RATES_90D = _fetch_cohort_rates(90)
        pass_90 = _check(_COHORT_RATES_90D)
        if pass_90 is False: return "suppress"
        return "eligible"
    return "eligible"  # "off"


_DEMOTE_MAP = {"PRIME": "STRONG", "STRONG": "LEAN", "LEAN": "LEAN"}


# A player-prop label: "<player> Over|Under <line> <stat>[ · proj X]".
# The leading group must be non-empty, which is what keeps a bare game total
# ("Over 6.5") from ever parsing as a prop. See _play_signature.
_PROP_LABEL_RE = re.compile(
    r"^(.+?)\s+(over|under)\s+([0-9]+(?:\.[0-9]+)?)\s*(.*)$")


# == 2026-10-30 . THE CARD NEVER LOOKED AT OUR BEST-MEASURED FAMILY =======
# ANDY: "lets fix the sweat card and get at least 4 plays up".
#
# curate_top_8 draws from games, props, potd, dawg and total_edges. The Fade
# is absent from that list -- and the fade is the ONE family in this repo
# that has cleared breakeven on a split-half-stable sample: fading heavy
# public money on SPREADS, +12.4% on n=107, re-measured 59.83% on n=117
# (project_the_fade_is_the_one_real_edge_1019). Tonight it published 6 NBA
# plays, 4 of them dogs, every one with a receipt -- and the dashboard
# showed none of them while carrying two favourites and a POTD.
#
# EVIDENCE IS CARRIED, NOT ASSUMED. generate_the_fade stamps each play with
# `evidence`: 'validated' where that sport+market cleared its own backtest,
# 'tracking' where it has not. NBA opened 10-21 and its fade rows are
# `tracking`, so they come onto the card as LEAN, not STRONG -- the play is
# surfaced, the confidence is not invented. A sport+market that was measured
# NEGATIVE is in FADE_BANNED and never reaches this function at all.
FADE_CARD_MAX = 2

#: ══ 2026-11-25 · THE DotD SLOT IS OFF THE CARD ════════════════════════
#: ANDY: "i need chnage something ahs to gove dont gove me anymore lame ass
#: lies ... its getting bad".
#:
#: Measured on published, priced, graded receipts since 2026-10-25:
#:     dawg / DotD   n= 20   7-13   35.0%   -5.21u   ROI -26.05%
#:     sweat_card    n=160  77-83   48.1%  -18.54u   ROI -11.58%
#: and every DotD gets a sweat_card receipt too, so the slot drags the card
#: directly. It is the worst surface we publish.
#:
#: It is not a price problem that can be tuned out -- EVERY DotD is
#: plus-money by construction -- and it is not carrying engine conviction
#: either. The convictions on the last 36 DotD/dawg picks run 37, 40, 44,
#: 47, 50, 50, 50, 50, 51, 51, 51, 52, 53: 50 is the ensemble's floor, i.e.
#: the engine has no opinion, and several sit BELOW it. The one genuinely
#: high-conviction dawg in the window (North Carolina ML, conv 85, 11-14)
#: lost as well. Dogs are separately measured at -37.60% ROI across four of
#: five live sports ([[feedback_signals_firing_on_dogs_went_2_for_60]]).
#:
#: THE SURFACE IS NOT RETIRED. `generate_dawg_multisport.py` still runs,
#: daily_dawg is still written, the Dawg tile still renders from the card's
#: own `dawg` block (which is populated separately at the payload level,
#: not from top_8), and the dawg receipts keep their own denominator. What
#: changes is that the DotD no longer occupies one of the eight CURATED
#: card slots, so it stops moving the Sweat Card record.
#: CARD_INCLUDE_DOTD=1 puts it back with no deploy.
CARD_INCLUDE_DOTD = os.environ.get(
    'CARD_INCLUDE_DOTD', '0').strip().lower() in ('1', 'on', 'true', 'yes')

#: ══ 2026-11-25 · AT MOST ONE PROP ON THE CURATED CARD ════════════════
#: 2026-11-24 spent THREE of seven slots on PRA unders over TWO players
#: (Daniss Jenkins at 24.5 AND 27.5, plus Neemias Queta), and all three
#: lost. prop_jerry is the second-worst surface we publish: n=897, 414-483,
#: 46.2%, -117.45u, ROI -13.09% since 10-25.
#:
#: curate_top_8 already diversifies props BY PLAYER, which is why two
#: Jenkins lines could both land -- a per-player rule cannot bound the
#: number of props, and the prop pool is deep enough to fill every
#: remaining slot once the game-side pool thins out. This bounds the
#: FAMILY, not the player. Props are not retired: prop_jerry keeps its own
#: surface, its own record and its own tab.
#: CARD_MAX_PROPS overrides it with no deploy.
try:
    CARD_MAX_PROPS = max(0, int(os.environ.get('CARD_MAX_PROPS', '1')))
except ValueError:
    CARD_MAX_PROPS = 1

#: ══ 2026-11-25 · THE CAPS YIELD TO A FLOOR, THEY DO NOT CUT ═══════════
#: Andy, on the DotD/prop caps shipped an hour earlier: "I dont wnat it to
#: be short forever we will asses how short but we cnat just cit it off
#: either."
#:
#: He is right, and the numbers back him. Measured over the 31 published
#: cards since 2026-10-26, dropping the DotD and capping props at 1 moves
#: the MEDIAN card from 5 picks to 4 -- but it puts TEN of 31 days at 1-3
#: picks. A cap that only ever subtracts is a different guess, not a fix.
#:
#: So nothing a gate removes is DISCARDED any more: it goes on the BENCH,
#: and a floor refills the card from the bench in MEASURED order, best
#: surface first. The rungs are ordered by the ROI each surface actually
#: returns on published, priced, graded receipts since 2026-10-25 -- the
#: same table that justified the caps:
#:
#:     fade       +6.26%  (n=139, 77-62)   <- the only positive surface
#:     overflow   -3.17%  (n=1231) game_read / +0.45% (n=95) sharp_card
#:     prop      -13.09%  (n=897, 414-483)
#:     DotD      -26.05%  (n=20, 7-13)     <- last resort
#:
#: Two things the floor must NOT do, both already learned the hard way:
#:
#:  * It must not loosen a GATE. Every bench candidate already passed the
#:    30d suppression gate, the odds band, the juice gates and the tier
#:    rules -- an overflow pick is slot 9, not a refused pick. This is the
#:    distinction that makes the floor safe where the MIN_CARD_PICKS window
#:    loop is not: that loop reaches for props the 30d gate REFUSED
#:    ([[feedback_a_guards_blast_radius]]).
#:  * It must not fill from a cell measured below breakeven just to hit a
#:    number. The unified floor's own comment settles this -- "a slot
#:    filled from a cell we have measured below breakeven is worse than a
#:    short card". So the floor fills from the bench and STOPS. If the
#:    bench runs dry the card is short, and it says so in the log. On
#:    2026-11-03 the card was 1 pick because there was 1 pick; no ladder
#:    can honestly make that 5.
#:
#: CARD_FLOOR=0 switches the floor off; CARD_FLOOR=8 fills every slot it
#: can. Neither needs a deploy.
try:
    CARD_FLOOR = max(0, int(os.environ.get('CARD_FLOOR', '5')))
except ValueError:
    CARD_FLOOR = 5

#: The heaviest MONEYLINE a FLOOR fill may carry. Deliberately stricter
#: than CARD_ML_JUICE_MAX (-300), which governs picks that earned their
#: slot: -200 is the bar the unified floor already applies, and the
#: heavy-favourite ML trap is named in CLAUDE.md.
CARD_FLOOR_ML_MAX = -200.0

#: The refill order, worst-to-best ROI reading UP. Each entry is
#: (bench key, measured ROI, the n it was measured on) and the string is
#: printed when the rung fires, so the log always states the evidence for
#: the slot it just filled rather than asserting one
#: ([[feedback_comment_asserting_a_measurement]]).
#: How short the card may get before a rung we have measured BELOW
#: BREAKEVEN is allowed to fill a slot. This is the number that keeps the
#: floor from undoing the caps: a FLAT floor of 5 would pad a 3-pick night
#: straight back up with the props and the DotD we just took off, which is
#: the 48.1% card we started from.
#:
#: So the ladder fills in two stages:
#:   * fade (+6.26%) and overflow (-3.17%/+0.45%) fill all the way to
#:     CARD_FLOOR -- they are the surfaces worth publishing.
#:   * prop (-13.09%) and DotD (-26.05%) only fill up to CARD_FLOOR_WEAK,
#:     i.e. they rescue a card that is genuinely tiny and never pad one
#:     that is merely short.
#:
#: At 5/3 over the last 31 cards that means: nothing drops below 3 unless
#: the bench is dry, the thin nights sit at 3-4 on their own merits
#: instead of 5 with two losing slots, and any night with a spare fade or
#: a slot-9 pick goes to 5. Raise CARD_FLOOR_WEAK when the bench record
#: says those surfaces have turned; that is what the card_bench key in the
#: payload is for.
try:
    CARD_FLOOR_WEAK = max(0, int(os.environ.get('CARD_FLOOR_WEAK', '3')))
except ValueError:
    CARD_FLOOR_WEAK = 3

#: (bench key, measured ROI, the n, which floor this rung may fill to).
#: 'full' = CARD_FLOOR, 'weak' = CARD_FLOOR_WEAK.
CARD_FLOOR_LADDER = (
    ('fade',     '+6.26%',  139, 'full'),
    ('overflow',  '-3.17%', 1231, 'full'),
    ('prop',     '-13.09%',  897, 'weak'),
    ('dotd',     '-26.05%',   20, 'weak'),
)

#: Populated by curate_top_8 and the post-pass caps; drained by the floor.
#: Reset at the top of every curate_top_8 call so it always describes the
#: window that actually produced the returned card -- the window loop calls
#: curate_top_8 up to four times and a bench left over from the strict 30d
#: pass would not match the card built by the loosened one.
_CARD_BENCH = {'fade': [], 'overflow': [], 'prop': [], 'dotd': []}

#: evidence -> the tier a fade play may claim on the card
FADE_EVIDENCE_TIER = {'validated': 'STRONG', 'tracking': 'LEAN'}


def fetch_fade_plays(game_date: str) -> list:
    """Today's published Fade plays, newest cache row wins.

    Reads the same jerry_cache row the Fade surface serves, so the card can
    never show a fade play the Fade tab does not have.
    """
    try:
        rows = sb_get('jerry_cache',
                      {'select': 'cache_key,data,created_at',
                       'cache_key': f'eq.fade_{game_date}',
                       'order': 'created_at.desc', 'limit': '1'}) or []
    except Exception as e:
        print(f'  ! fade fetch failed ({e}) -- card composes without it')
        return []
    if not rows:
        return []
    data = rows[0].get('data')
    plays = data.get('plays') if isinstance(data, dict) else None
    if not isinstance(plays, list):
        return []
    out = []
    for pl in plays:
        if not isinstance(pl, dict):
            continue
        if str(pl.get('game_date') or game_date) != game_date:
            continue
        if not pl.get('label') or not pl.get('sport'):
            continue
        # ══ 2026-11-05 · A FADE THE FADE RUN NO LONGER MAKES IS NOT A PICK ══
        # generate_the_fade MERGES rather than replaces, on purpose: the tab
        # is the receipt and "a record that quietly drops its losers is worth
        # nothing". So a play published at noon stays in the row all day with
        # `started` set once a later run stops producing it. That is right
        # for the RECEIPT and wrong for the CARD, which is forward-looking.
        #
        # 2026-11-05 is what it costs. The noon run built `Over 48.5` for
        # JAX @ BAL off a close_total that line_sanity had frozen at 48.5
        # through a real 9-point move; by evening the market was 40.0 (8 of
        # 11 books, and 39.5 at every sample from 12:00) and the public side
        # had fallen under the 65% gate, so the fade run dropped it and
        # stamped `started`. The card read the merged row anyway and made it
        # RANK 1 at -110 - on a line no book posted all day, 8.5 points off
        # the market, at conviction 0.
        #
        # `started` is the flag to test even though it is really "no longer
        # produced": in BOTH readings - kicked off, or no longer qualifying -
        # the answer for tonight's card is the same.
        if pl.get('started'):
            print(f'    [card] fade {pl.get("label")!r} SKIPPED — the fade '
                  f'run no longer produces it (started/retired); it stays on '
                  f'the Fade tab as a receipt, not on the card')
            continue
        out.append(pl)
    # ══ 2026-10-30 · A CARD PLAY MAY NOT CONTRADICT ITS OWN GAME READ ══
    # ANDY: "We have magic on sweat card but Raptors RL in primary play? WTF"
    # He is right and it was this wiring. The card carried Orlando Magic
    # +5.5 while the game's primary_play was Toronto Raptors -5.5 -- a user
    # tapping from the card into game detail saw the opposite side of the
    # same game. Same on Lakers/Golden State.
    #
    # The Fade is MEANT to oppose the public, and our game read frequently
    # AGREES with the public, so a fade reaching the card will contradict
    # the read by construction. That is fine on the Fade's own tab, where
    # the thesis is stated; it is not fine on the Sweat Card, which sits one
    # tap from the read. check_cross_surface_opposite_sides deliberately
    # exempts a game_read as COVERAGE, so this contradiction is invisible to
    # it -- the card is the surface that has to refuse.
    #
    # Each play is annotated with the read's side and the opposing ones are
    # dropped here rather than at composition, so the slot refills from the
    # next candidate instead of going empty.
    _keep = []
    for _p in out:
        _gid, _sp = str(_p.get('game_id') or ''), str(_p.get('sport') or '').upper()
        _tbl = _CTX_TABLE.get(_sp)
        if not _gid or not _tbl:
            _keep.append(_p)
            continue
        try:
            _cr = sb_get(_tbl, {'select': 'game_id,primary_play',
                                'game_id': f'eq.{_gid}', 'limit': '1'}) or []
        except Exception:
            _keep.append(_p)
            continue
        _rpp = (_cr[0].get('primary_play') if _cr else None) or {}
        _rside = str(_rpp.get('side') or '').upper()
        _fside = str(_p.get('side') or '').upper()
        _rmkt = str(_rpp.get('type') or '').lower()
        _fmkt = str(_p.get('market') or '').lower()
        # Only a SAME-MARKET opposite side is a contradiction. The read
        # taking a total while the fade takes a spread is two opinions about
        # two different bets, not a disagreement.
        if (_rside and _fside and _rside != _fside
                and _rmkt in ('rl', 'spread') and _fmkt in ('rl', 'spread')):
            print(f'    [card] fade {_p.get("label")!r} DROPPED — the game '
                  f'read takes {_rpp.get("label")!r} ({_rside}), the '
                  f'opposite side of the same spread')
            continue
        _p['_read_side'] = _rside or None
        _keep.append(_p)
    out = _keep

    # Strongest public lean first -- that IS the fade thesis, so it is the
    # right ranking key rather than a conviction the fade never computes.
    out.sort(key=lambda z: -(float(z.get('public_pct') or 0)))
    print(f'  fade candidates for the card: {len(out)} '
          f'({", ".join(str(z.get("label")) for z in out[:4])})')
    return out


# 2026-11-10: a Dawg label that already names its market must not get a
# second one appended. Matches a trailing ' ML'/' PK' or any embedded signed
# number ('Boston Celtics -9.5'), which is every market-bearing shape
# daily_dawg.team has held.
_DAWG_HAS_MARKET = re.compile(r'(\s(?:ML|PK)$)|([+-]\d)', re.I)


def _dawg_num(v):
    """Numeric or None. The card stores odds/line as numbers; a string or a
    null from daily_dawg must not reach the receipt as text."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f == int(f) else f


def curate_top_8(games, props, potd, dawg, total_edges, gate_window="30d",
                 fades=None, exclude_games=None):
    """Pick the 8 highest-conviction plays for tonight's social card.

    The 8 set IS the receipts unit. Each pick records source_table +
    source_key so the resolver can walk it later and mark Win/Loss.
    Returns ordered list of 8 dicts ready for the sweat_card payload.

    Curation order (priority high -> low, dedupe so same game doesn't
    appear twice unless props are different players):
      1. POTD (always include if present, unless noPlay)
      2. DotD (always include if present)
      3. PRIME confluence ML primary plays — selected on the PLAY's
         primary_play.tier (see the `tier not in ('PRIME','STRONG')` filter
         below), NOT on sweat_tier.
         ══ 2026-10-01 · THIS LINE USED TO SAY "(sweat_tier == PRIME)" ══
         It never did. `sweat_tier` appears nowhere in this module's
         executable code — only in that sentence. Corrected because the two
         are different measurements that happen to share a vocabulary, so the
         claim was not merely wrong, it was plausible:
           sweat_tier        derived from sweat_score = how far our PROJECTION
                             sits from the close (game-level disagreement).
                             PRIME >= 80, STRONG >= 65, LIGHT_LEAN >= 50.
           primary_play.tier the ENSEMBLE's confidence in a specific play,
                             after the defensive gates have capped it.
         They agree on 1% of NHL games, 6% of NFL and 8% of NCAAF — which is
         expected for different scales, not a bug. But selecting on sweat_tier
         WOULD be a bug: measured today, 11 of 12 NFL and 34 of 55 NCAAF
         sweat_tier=PRIME games carry a primary_play that cannot publish, so a
         card built on the documented rule would surface COVERAGE plays as
         PRIME. The code is right and the comment was wrong; keep it that way.
      4. v4 total edges >= 1.5 OR STRONG total leans from primary_play
      5. CATEGORY LOCKS (2026-05-23): if a ks_over PRIME or outs_under
         STRONG candidate exists, reserve a slot for it. Both cohorts
         crush their juice (ks_over PRIME 76.5%, outs_under STRONG 93.3%
         30d) but get crowded out by the higher-volume hits_over slot.
      6. PRIME mastery props (highest conviction, diversified by player)
      7. STRONG mastery props as fill

    Auto-suppression (2026-05-23): every prop's (prop_type, direction,
    tier) cohort is checked against its break-even hit rate on the
    `gate_window`. Failing-30d-but-passing-60d cohorts are demoted one
    tier (PRIME->STRONG, STRONG->LEAN). Failing both are suppressed.
    `build_card` orchestrates the fallback if suppression drops the
    card below MIN_CARD_PICKS (loosens to 60d, then 90d, then off).

    Editorial gates (kept as final-pass overrides):
      - outs_over hard-skipped (legacy ban; the calibration-driven
        gate would also catch it on current data)
      - hits_over @ 0.5 requires conviction >= 95 (price-aware floor)
    """
    # The bench describes THIS window's card, so it is cleared here: the
    # fallback loop calls curate_top_8 up to four times (30d/60d/90d/off)
    # and a bench surviving from a stricter pass would offer the floor
    # candidates that belong to a card we threw away.
    global _CARD_BENCH
    _CARD_BENCH = {'fade': [], 'overflow': [], 'prop': [], 'dotd': []}

    # Pre-filter: drop the always-skip cohorts before any logic touches them
    props = [
        p for p in (props or [])
        if p.get('prop_type') not in PROP_TYPES_SUPPRESSED_FROM_CARD
    ]

    # 2026-09-09 UNIFIED TIER LOCK. When today's Sharp Card cache row
    # exists, its items already reflect calibrated tiers. Re-running
    # apply_calibration here in Sweat Card causes tier drift:
    # same play (e.g., WAS/SD UN 8.0) shows PRIME on Sharp Card items
    # list but LEAN on Sweat Card top_8. Kills user trust ("6-2 vs 12-12
    # discrepancy" 9/8). Skip re-calibration when Sharp Card composer
    # has already run for today.
    _skip_recal = False
    try:
        import requests as _rq
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        _today = (_dt.now(_tz.utc) - _td(hours=4)).date().isoformat()
        _r = _rq.get(f"{SUPABASE_URL}/rest/v1/jerry_cache",
                     headers=HEADERS,
                     params={'cache_key': f'eq.sharp_card_{_today}', 'select': 'cache_key'},
                     timeout=8)
        if _r.status_code == 200 and _r.json():
            _skip_recal = True
            print('  🔒 tier-lock: Sharp Card cache present, skipping re-calibration')
    except Exception:
        pass

    # Tier calibration (2026-08-03 v2) — FADE historical losers (flip
    # direction), cap juice traps, promote goldmine SKIPs. Per user
    # directive 2026-08-03: don't suppress garbage — Jerry should FADE
    # the other side ("market has priced it in").
    try:
        if _skip_recal:
            raise ImportError('tier-lock active — no re-calibration')
        from prop_tier_calibration import apply_calibration
        pre = len(props)
        calibrated = []
        cal_faded = cal_capped = cal_promoted = 0
        for p in props:
            r = apply_calibration(p, jerry_verdict='BACK',
                                  sport=(p.get('sport') or 'MLB'))
            p = dict(p)
            if r.get('flip_direction'):
                old_dir = p['direction']
                new_dir = r['new_direction']
                p['direction'] = new_dir
                p['tier'] = r['new_tier']
                p['conviction'] = r['new_conviction']
                if p.get('prop_type', '').endswith(f'_{old_dir}'):
                    family = p['prop_type'].rsplit('_', 1)[0]
                    p['prop_type'] = f'{family}_{new_dir}'
                p['_tier_calibration'] = r['reason']
                cal_faded += 1
            elif 'promoted' in r.get('reason', ''):
                p['tier'] = r['new_tier']
                p['conviction'] = r['new_conviction']
                p['_tier_calibration'] = r['reason']
                cal_promoted += 1
            elif r['new_conviction'] < (p.get('conviction') or 0):
                p['conviction'] = r['new_conviction']
                p['_tier_calibration'] = r['reason']
                cal_capped += 1
            calibrated.append(p)
        props = calibrated
        if cal_faded or cal_capped or cal_promoted:
            print(f'  tier calibration: faded {cal_faded} '
                  f'· juice-capped {cal_capped} · goldmine-promoted {cal_promoted} '
                  f'(of {pre} pre-cal)')
    except ImportError:
        pass

    # Auto-suppression: annotate each prop with eligibility under the
    # current gate, drop the suppressed ones, demote the rest in place.
    annotated_props = []
    for p in props:
        eligibility = _cohort_eligibility(p, gate_window=gate_window)
        if eligibility == "suppress":
            continue
        if eligibility == "demote":
            # Modify a copy so we don't mutate caller's data
            p = dict(p)
            original_tier = (p.get("tier") or "").upper()
            new_tier = _DEMOTE_MAP.get(original_tier, original_tier)
            if new_tier != original_tier:
                p["tier"] = new_tier
                p["_demoted_from"] = original_tier  # audit trail
        annotated_props.append(p)
    props = annotated_props

    picks = []
    seen_keys = set()  # dedupe by (source_table, source_key)
    seen_play_signatures = set()  # 2026-06-21 dedup: same game-side play
    # surfacing twice. Yesterday Cubs ML appeared at rank 1 (POTD path,
    # source_table=daily_best_bet_history) AND rank 4 (ML primary-play path,
    # source_table=daily_picks_ml) — different source keys but identical
    # game + bet. seen_play_signatures catches "Cubs ML" no matter which
    # path surfaces it second.
    seen_ml_games = set()  # 2026-06-21 conflict — same-game opposite-side
    # ML picks. Today's run had Cubs ML (DotD PRIME, rank 2) AND Toronto
    # ML lean (rank 4) — both on TOR @ CHC. Auto-loss on one. When ANY
    # ML pick lands on a game, no other ML on the same game can be added.
    # Game-side ML "wins" the game lock; subsequent ML candidates fall
    # through and let prop/total picks on that game still surface.
    seen_total_games = set()  # 2026-09-05 same class — same-game opposite-
    # side TOTAL picks. Today's Cubs @ Marlins had POTD Over 8.5 AND
    # Over/Under Under 8.5 both in top_8. Guaranteed one loses. First
    # total on a game wins the total-lock.
    seen_rl_games = set()   # Same for RL (spread) picks.
    game_pick_count = {}  # 2026-05-24 — track per-game pick concentration

    # Max picks per single MLB game on the public card.
    # Yesterday's 5/23 card stacked 3 picks on WSH/ATL (POTD Over 8.5, ATL
    # ML PRIME, Irvin Outs Under STRONG). When ATL won 2-0, all three lost
    # in the same result — single-game variance wiped 3/8 of the card. Cap
    # at 2 picks per game. POTD + DotD are exempt (those are by-definition
    # the day's anchor selections regardless of game).
    MAX_PICKS_PER_GAME = 2

    def _game_key(pick):
        """Normalize a pick to its underlying game key for concentration
        counting. Returns the matchup string or None when we can't infer one."""
        g = pick.get("game")
        if g and isinstance(g, str):
            return g
        return None

    # PROP-TYPE DIVERSITY CAP (added 2026-06-06). Same prop_type can appear
    # at most MAX_PROP_TYPE_IN_TOP_8 times in the curated set. Before this,
    # nights with stale prop calibration would stack 5+ hits_under STRONG
    # in top_8 — user feedback "spreading love" architecture says the card
    # should mix hits/Ks/BB/HA/ER/totals/sides instead of doubling down on
    # one cohort. POTD + DotD bypass the cap (anchors). Game-side ML/RL
    # don't count toward prop caps.
    MAX_PROP_TYPE_IN_TOP_8 = 2
    prop_type_count = {}

    # ── Correlation cluster tracking (2026-07-21) ──
    # Tag picks with cluster metadata so the UI can render "correlated w/ #X"
    # warnings. Cluster signature = (game_id, directional_side). Two picks
    # in the same cluster mean the same outcome cashes them BOTH (or neither).
    #
    # Example clusters:
    #   • WSH ML + WSH/COL O + Freeland ER O = all cash if WSH scores big
    #   • LAD ML + Sánchez HA O = both cash if LAD bats hit Sánchez
    #   • Cease K OVER + TB ML = uncorrelated (different outcomes)
    #
    # 3+ legs on same cluster = 1 bet in 3 wrappers, not real diversification.
    # We assign cluster_id here; downstream card render surfaces the warning.
    cluster_by_signature = {}      # signature -> cluster_id
    next_cluster_id = [1]

    def _cluster_signature(pick):
        """Correlated bets share game + directional side. Returns None for
        picks that don't fit the pattern (e.g. neutral prop like K prop)."""
        game = pick.get('game')
        if not game:
            return None
        label = (pick.get('label') or '').lower()
        ptype = (pick.get('type') or '').lower()
        # Extract which team's side we're betting on
        # ML picks: side = team_name
        if _is_ml_pick(pick):
            for team_marker in ('braves','yankees','dodgers','phillies','giants',
                                'royals','athletics','diamondbacks','padres','cubs',
                                'tigers','angels','cardinals','mets','brewers',
                                'orioles','red sox','mariners','reds','white sox',
                                'rangers','rays','blue jays','pirates','guardians',
                                'twins','marlins','astros','nationals','rockies'):
                if team_marker in label:
                    return (game, f'ml_{team_marker}')
            return (game, 'ml_unknown')
        # Total OVER/UNDER — cluster with any offensive prop on the game
        if 'over' in label and 'total' in ptype:
            return (game, 'game_over')
        if 'under' in label and 'total' in ptype:
            return (game, 'game_under')
        # Pitcher props — cluster with the "opposing team wins" side
        # Pitcher HA_UNDER / ER_UNDER / K_OVER = pitcher dominating = his team ML side
        # Pitcher HA_OVER / ER_OVER / K_UNDER / BB_OVER = pitcher struggling = opposing side
        if ptype.startswith('prop_'):
            prop_type = ptype.replace('prop_', '')
            if prop_type in ('ha_under', 'er_under', 'ks_over', 'outs_over', 'bb_under'):
                # Pitcher dominates → his team side
                return (game, f'pitcher_dominant_{pick.get("player","?")}')
            if prop_type in ('ha_over', 'er_over', 'ks_under', 'outs_under', 'bb_over'):
                # Pitcher struggles → opposing team side
                return (game, f'pitcher_struggles_{pick.get("player","?")}')
            if prop_type == 'hits_over':
                # Batter hits — cluster with team offense
                return (game, 'batter_hits_stack')
        return None

    def _play_signature(pick):
        """Normalize a pick to its bet-level identity. Same game + same
        bet (ML/RL/total/prop) collapses to one signature, regardless
        of which pipeline path surfaced the pick. Returns None when we
        can't infer a stable signature (and dedup falls through to the
        legacy source_key check)."""
        g = pick.get("game") or ""
        # Game-side bets: label encodes both team + market type
        # ("Chicago Cubs ML", "Pittsburgh Pirates ML lean", "Over 9.5", etc.)
        label = (pick.get("label") or "").strip().lower()
        ptype = (pick.get("type") or "").lower()
        if not label:
            return None
        # Strip trailing " lean" so PRIMARY and "lean" variants collapse.
        # 2026-08-02: also strip " (jerry X/YY)" suffix so POTD label
        # ("Milwaukee Brewers ML (Jerry 76/100)") collapses with the plain
        # ML slot label ("Milwaukee Brewers ML") — otherwise Brewers ML
        # surfaced at rank 1 (POTD) AND rank 2 (Jerry-anchored ML slot).
        import re as _re
        norm_label = label.replace(" lean", "").strip()
        norm_label = _re.sub(r"\s*\(jerry\s+\d+/\d+\)\s*$", "", norm_label).strip()
        # 2026-08-22: also strip any trailing "(anything)" suffix — POTD path
        # was writing "Arizona Diamondbacks ML (resolver STRONG)" while the
        # ML slot writes "Arizona Diamondbacks ML" plain. Different signatures
        # → both surfaced → Arizona ML duplicated on today's card. Generic
        # parenthetical strip covers this + any future annotation pattern.
        norm_label = _re.sub(r"\s*\([^)]*\)\s*$", "", norm_label).strip()
        # ══ 2026-10-17 · THE SHAPE HAS TO MATCH, NOT JUST THE LABEL ══
        # ANDY: "martinez porp on swaetcard is on there twice".
        # top_8 on 10-17 held exactly TWO items and they were ONE play:
        #   type=POTD        label="Nick Martinez Over 3.5 Hits Allowed (Jerry 82/100)"
        #   type=prop_ha_over label="Nick Martinez Over 3.5 Hits Allowed"
        # The 08-02 and 08-22 fixes above made the two labels normalize to the
        # SAME string, and it still got through, because this function returned
        # two different TUPLE SHAPES for them:
        #   prop path -> ("prop", label)          [type startswith "prop_"]
        #   POTD path -> (game,  label)           [type is "POTD"]
        # Those can never be equal, so the set never collided. An ML POTD
        # lands on (game, label) from BOTH paths, which is why the June and
        # August ML duplicates stayed fixed and a PROP POTD did not.
        #
        # Returning a SET and deduping on any overlap removes the shape
        # problem. Two rules keep it from over-collapsing:
        #   * the prop signature is parsed to (player, side, line, stat), so
        #     the "· proj 8.6" annotation the June fix tripped on cannot
        #     break equality the way a whole-label compare does;
        #   * a prop signature is only emitted when text precedes the
        #     Over/Under — a game total reads "Over 6.5" with nothing before
        #     it, so two different games sharing a total line can never
        #     collapse into each other. That false positive is the dangerous
        #     direction: a MISS leaves today's behaviour, a false HIT silently
        #     drops a real pick off the card.
        sigs = {(g.lower(), norm_label)}
        m = _PROP_LABEL_RE.match(norm_label)
        if m:
            player = re.sub(r"[^a-z0-9]", "", m.group(1))
            side = m.group(2)
            try:
                line = float(m.group(3))
            except (TypeError, ValueError):
                line = m.group(3)
            stat = re.sub(r"[^a-z0-9]", "", (m.group(4) or "").split("·")[0])
            if player:
                sigs.add(("prop", player, side, line, stat))
        elif ptype.startswith("prop_"):
            # couldn't parse the label; keep the legacy behaviour
            sigs.add(("prop", norm_label))
        return sigs

    def _is_ml_pick(pick):
        """True when the pick is a moneyline bet (any path)."""
        ptype = (pick.get("type") or "").lower()
        if ptype in ("ml", "potd", "dotd"):
            label = (pick.get("label") or "").lower()
            return " ml" in label
        return False

    def add(pick):
        # Dedupe by a stable identifier
        key = f"{pick['source_table']}:{pick['source_key']}"
        if key in seen_keys:
            return False
        # B104: a market measured dead does not get the curated surface.
        if _card_market_blocked(pick):
            print(f'    [card] blocked {pick.get("sport")} '
                  f'{pick.get("type")} — market not card-eligible '
                  f'(see CARD_INELIGIBLE_MARKETS)')
            return False
        # Play-signature dedup — same bet should never appear twice even
        # when surfaced by different paths.
        sig = _play_signature(pick)
        if sig and (sig & seen_play_signatures):
            return False
        # Same-game ML conflict — once any ML pick is added on a game,
        # block opposite-side ML picks on the same game.
        gkey = _game_key(pick)
        if gkey is not None and _is_ml_pick(pick) and gkey in seen_ml_games:
            return False
        # 2026-09-05 Same-game TOTAL conflict — once any total pick is
        # added on a game (POTD Over 8.5 e.g.), block opposite-side
        # totals on the same game (Under 8.5 e.g.). Applies to both
        # 'total' and 'Over/Under' type labels. Same for RL.
        _ptype_l = (pick.get('type') or '').lower()
        _is_total = _ptype_l in ('total', 'over/under', 'potd') and (
            'over' in (pick.get('label') or '').lower() or 'under' in (pick.get('label') or '').lower()
        )
        _is_rl = _ptype_l in ('rl', 'spread', 'runline') or ('rl' in _ptype_l)
        if gkey is not None and _is_total and gkey in seen_total_games:
            return False
        if gkey is not None and _is_rl and gkey in seen_rl_games:
            return False
        # Concentration cap — block 3rd+ pick on a single game.
        # POTD + DotD are by-design daily anchors so they bypass the BLOCK,
        # but their game still increments the counter so subsequent picks
        # on the same game are gated. Effect: POTD on WSH/ATL → 1 more
        # WSH/ATL pick allowed (game-side OR prop). Yesterday's POTD +
        # ATL ML + Irvin Outs stack would have been capped at 2.
        gkey = _game_key(pick)
        ptype = pick.get("type", "")
        is_anchor = ptype in ("POTD", "DotD")
        if gkey is not None and not is_anchor:
            if game_pick_count.get(gkey, 0) >= MAX_PICKS_PER_GAME:
                return False
        # Prop-type diversity cap (skip for anchors and game-side picks)
        if not is_anchor and ptype.startswith("prop_"):
            prop_type = ptype.replace("prop_", "")
            if prop_type_count.get(prop_type, 0) >= MAX_PROP_TYPE_IN_TOP_8:
                return False
            prop_type_count[prop_type] = prop_type_count.get(prop_type, 0) + 1
        seen_keys.add(key)
        if sig is not None:
            # .update(), NOT |=. An augmented assignment inside this nested
            # function REBINDS the name and makes seen_play_signatures local
            # to add(), so the read in the dedupe check above raises
            # UnboundLocalError. That is what took the Sweat Card down for
            # 2026-10-18: the card crashed here on the very first add() and
            # no card was written at all. A method call mutates the enclosing
            # set without rebinding.
            seen_play_signatures.update(sig)
        if gkey is not None and _is_ml_pick(pick):
            seen_ml_games.add(gkey)
        if gkey is not None and _is_total:
            seen_total_games.add(gkey)
        if gkey is not None and _is_rl:
            seen_rl_games.add(gkey)
        if gkey is not None:
            game_pick_count[gkey] = game_pick_count.get(gkey, 0) + 1
        pick["rank"] = len(picks) + 1
        pick["result"] = "Pending"
        # ── Cluster correlation tag (2026-07-21) ──
        # Assign cluster_id so the UI can render "correlated w/ #X" warnings
        # when 2+ picks share directional exposure. Downstream card renderer
        # can prune, warn, or display alongside — up to the app.
        csig = _cluster_signature(pick)
        if csig is not None:
            if csig not in cluster_by_signature:
                cluster_by_signature[csig] = next_cluster_id[0]
                next_cluster_id[0] += 1
            pick["_correlation_cluster_id"] = cluster_by_signature[csig]
            # Count how many earlier picks share this cluster
            cluster_size = sum(1 for p in picks if p.get("_correlation_cluster_id") == cluster_by_signature[csig])
            if cluster_size >= 1:
                pick["_correlation_note"] = f"cluster #{cluster_by_signature[csig]} · {cluster_size + 1} correlated legs"
        picks.append(pick)
        return True

    # 1. POTD (highest priority — included only when we have a real play)
    # Skip when POTD wrote a noPlay marker (no audit-qualified cohort + no
    # value fallback) — placeholder slots in top_8 produce a permanent
    # "rank #1 Pending" row that never resolves.
    # ══ 2026-10-02 · TWO SENTINELS FOR "NO POTD", GATE KNEW ONE ══
    # This used to test only `noPlay`. The POTD writer also emits
    # {"noGames": true} when the sport has no slate, and on a 0-MLB-game day
    # that sentinel sailed straight through: `pick` came back {}, the label
    # fell through to the literal string "POTD", conviction was None, and an
    # empty placeholder was added as a STRONG candidate.
    #
    # Measured on today's card before the fix — the #1 unified top pick was
    #   {'sport':'MLB','label':'POTD','tier':'STRONG','conviction':0}
    # ranked ABOVE three real NCAAF STRONG picks at conviction 85/79/75, while
    # the card's own potd field read {"noGames": true}. A user opening the app
    # saw "POTD" in the top slot with no play behind it.
    #
    # Guarding both sentinels is necessary but not sufficient — a third one
    # would reproduce this exactly. So there is also a POSITIVE content check:
    # a POTD candidate must carry a real label, not the "POTD" placeholder the
    # fallback chain below invents. Sentinel vocabularies drift; "has an actual
    # pick in it" does not.
    _potd_data = potd.get("data") if isinstance(potd, dict) else None
    _potd_empty = (not isinstance(_potd_data, dict)
                   or _potd_data.get("noPlay")
                   or _potd_data.get("noGames"))
    _potd_label = ''
    if isinstance(_potd_data, dict):
        _potd_label = str((_potd_data.get("pick") or {}).get("label")
                          or _potd_data.get("leanDisplay") or '').strip()
    if _potd_empty or not _potd_label:
        if potd and not _potd_empty:
            print('  ⚠ POTD present but carries no pick label — not adding a '
                  'placeholder to the card')
    if potd and not _potd_empty and _potd_label:
        pd = potd["data"]
        pick = pd.get("pick") or {}
        confidence = pd.get("confidence")
        # POTD tier mapping (Phase 2 of engine_clarity_refactor — 2026-06-18):
        # The `confidence` field is set by play_of_day.py based on which
        # POTD selection path fired (audit pool vs value fallback). It's
        # NOT a generic data-availability flag, but it IS heterogeneous:
        #   'elite'       — audit pool path (STRONG/ELITE resolver)
        #   'secondary'   — value pool LEAN resolver
        #   'tertiary'    — value pool LIGHT resolver
        #   'value'       — value pool PASSTHROUGH (side picks)
        # Per the unified taxonomy (PRIME/STRONG/LEAN), map by
        # confidence:
        #   elite       -> PRIME (passes audit + projection gate)
        #   secondary   -> STRONG (value pool LEAN — still defensible)
        #   tertiary    -> LEAN  (LIGHT-tier — informational)
        #   value       -> STRONG (PASSTHROUGH side — typically STRONG resolver)
        # This kills the simplistic "elite → PRIME, anything else → VALUE"
        # split that was misleading users about confidence-level mapping.
        # 2026-09-22 — THIS MAP WAS DEAD. Audited the last 90 POTDs:
        #
        #   None      40   -> default STRONG
        #   prime     30   -> default STRONG   <-- 30 PRIME plays shown STRONG
        #   strong     7   -> default STRONG
        #   solid      6   -> default STRONG
        #   value      4   -> STRONG  (the ONLY value that hit the map)
        #   high       3   -> default STRONG
        #
        # 'elite' / 'secondary' / 'tertiary' appear ZERO times. The POTD
        # writer's vocabulary moved to the unified taxonomy and this
        # consumer was never updated, so for 90+ days EVERY POTD rendered
        # STRONG — which is what Andy spotted: a PRIME conv-90 prop
        # (JR Ritchie U14.5 Outs, mlb_pipeline_props id 895910) sitting on
        # the card labelled STRONG while 25 PRIME props were listed.
        #
        # Conviction cannot stand in for tier — today PRIME spans conv
        # 50-91 and STRONG spans 60-67, so they overlap and any threshold
        # would mislabel. So: resolve the POTD back to its own row and
        # quote that tier verbatim; fall back to the map only when the
        # row cannot be identified uniquely.
        _potd_tier_map = {
            'prime': 'PRIME', 'elite': 'PRIME',
            'strong': 'STRONG', 'solid': 'STRONG',
            'secondary': 'STRONG', 'value': 'STRONG', 'high': 'STRONG',
            'lean': 'LEAN', 'tertiary': 'LEAN', 'light': 'LEAN',
        }
        _conf_key = str(confidence or '').strip().lower()
        potd_tier = _potd_tier_map.get(_conf_key, 'STRONG')
        _tier_source = 'potd_confidence_map' if _conf_key in _potd_tier_map \
            else 'potd_confidence_default'
        if _conf_key and _conf_key not in _potd_tier_map:
            # Loud, because a silent default is exactly how this rotted.
            print(f'  ⚠ POTD confidence {_conf_key!r} not in tier map — '
                  f'defaulting to STRONG. Vocabulary may have changed again.')

        # Prefer the engine's own tier for the underlying play.
        _potd_conv = (pd.get('score') or {}).get('total')
        _g = pd.get('game') or {}
        _potd_match = pd.get('matchup') or _g.get('matchup') or (
            f"{_g.get('away_team')} @ {_g.get('home_team')}"
            if _g.get('away_team') and _g.get('home_team') else None)
        if _potd_conv is not None and _potd_match:
            _cands = [p for p in (props or [])
                      if p.get('matchup') == _potd_match
                      and p.get('conviction') == _potd_conv
                      and p.get('tier')]
            _lean = (pd.get('leanDisplay') or '')
            if len(_cands) > 1:
                _named = [p for p in _cands
                          if p.get('player_name') and p['player_name'] in _lean]
                if _named:
                    _cands = _named
            if len(_cands) == 1:
                # Refuse to guess when ambiguous; only a unique hit wins.
                potd_tier = _cands[0]['tier']
                _tier_source = 'mlb_pipeline_props'
        # 2026-08-22: POTD's data.game shape is {away_team, home_team,
        # commence_time} with NO matchup key. Prior fallback chain both
        # returned None so POTD's game field was null in top_8 → dedup
        # signature couldn't match the ML slot's game and Arizona ML
        # duplicated (POTD + ML slot). Build matchup from away/home when
        # explicit key missing.
        _game_obj = pd.get("game") or {}
        _game_str = (
            pd.get("matchup")
            or _game_obj.get("matchup")
            or (f"{_game_obj.get('away_team')} @ {_game_obj.get('home_team')}"
                if _game_obj.get('away_team') and _game_obj.get('home_team') else None)
        )
        # ══ 2026-10-30 · THE POTD ENTRY CARRIED NO PRICE ══════════════
        # sweat_card_rows reads it.get('odds') and this entry never set it,
        # which is most of why 108 of 141 POTD receipts (76.6%) carry NULL
        # pick_odds (R58). receipt_invariants now REFUSES a priceless play,
        # so without this the POTD would be dropped from the record rather
        # than mispriced. The price is right there on the POTD payload.
        # The POTD payload carries NO price: its keys are game/score/sport/
        # anchor/context/matchup/narrative/confidence/leanDisplay and that is
        # all. The number lives in daily_best_bet_history.odds_american --
        # the same row the POTD surface's own receipt is built from, which is
        # why that receipt reads 105 while this card entry read null.
        _potd_odds = None
        try:
            _bb = sb_get('daily_best_bet_history',
                         {'select': 'odds_american,sport,lean',
                          'bet_date': f'eq.{today_et()}', 'limit': '3'}) or []
            for _r in _bb:
                if _r.get('odds_american') is not None:
                    _potd_odds = _r['odds_american']
                    break
        except Exception as _e:
            print(f'  ⚠ POTD price lookup failed ({type(_e).__name__}) — '
                  f'entry will carry no odds and be refused at capture')
        if _potd_odds is None:
            print('  ⚠ POTD has no price in daily_best_bet_history — '
                  'receipt_invariants will refuse this row rather than '
                  'let it grade at a guess')
        add({
            "type": "POTD",
            "icon": "🏆",
            "odds": _potd_odds,
            # 2026-10-04: carry the POTD's own sport. Without it this entry hit
            # the blanket 'MLB' default below, so today's NFL POTD (BUF -7)
            # was written to public_receipts as sport=MLB while the `potd`
            # surface row correctly said NFL — the same play, two sports, on
            # one card. Both the jerry_cache row and its data payload carry it.
            "sport": (pd.get("sport") or potd.get("sport") or None),
            "label": (pick.get("label") or pd.get("leanDisplay") or "POTD"),
            "game": _game_str,
            "conviction": pd.get("score", {}).get("total"),
            "tier": potd_tier,
            "tier_source": _tier_source,  # explicit attribution
            "source_table": "daily_best_bet_history",
            "source_key": today_et(),  # bet_date is the lookup key
            "narrative_hint": (potd.get("narrative") or "")[:200],
        })

    # 2. DotD — OFF the curated card as of 2026-11-25 (CARD_INCLUDE_DOTD).
    # See the constant for the measurement: the slot runs 35.0% / -26.05%
    # ROI on n=20 and every DotD also mints a sweat_card receipt, so it
    # moved the card's record. The Dawg SURFACE is untouched.
    # The item is BUILT whether or not it goes on the card, because the
    # floor may still need it as its last rung. Building it only inside the
    # include branch is what made the first cut a hard cut: there was
    # nothing left to put back. It is assembled here and routed at the
    # bottom of the block -- card, or bench.
    if dawg:
        # == 2026-11-10 . THE LABEL READ "LA Clippers ML ML", AND THAT PUT
        # THE SAME PLAY ON THE CARD TWICE ==
        #
        # This appended a hardcoded " ML" to daily_dawg.team. That was right
        # while `team` held a bare name, which it did through 2026-10-13
        # ('Cleveland Guardians', 'Chicago White Sox'). From 10-28 the writer
        # began putting the market in the string itself -- 'Tampa Bay Rays
        # ML', 'Seattle Kraken ML', 'LA Clippers ML' -- so every recent Dawg
        # rendered the suffix twice, here and at both app render sites.
        #
        # The display was the smaller half. reconcile_card_recap_to_receipts
        # seeds its `have` set from `norm(it['pick'] or it['label'])`, and
        # this anchor carries no `pick`, so the doubled LABEL was the only
        # identity it had. The matching receipt reads 'LA Clippers ML', which
        # does not equal 'LA Clippers ML ML', so the guard missed and the
        # reconciler appended the same play as a second row: top_8 slot 1
        # (DotD) and slot 4 (ml), one game, one side, twice on the card.
        # Normalizing the label fixes the duplicate as well as the text.
        #
        # A Dawg may also be a spread -- "ML preferred over spread" is a
        # preference, not a rule -- so the market word is never appended to
        # a string that already names one.
        _dawg_team = str(dawg.get('team') or '').strip()
        _dawg_mkt = str(dawg.get('market') or '').lower()
        if not _dawg_team:
            _dawg_label = ''
        elif _DAWG_HAS_MARKET.search(_dawg_team):
            _dawg_label = _dawg_team
        elif _dawg_mkt and _dawg_mkt != 'ml':
            _dawg_label = _dawg_team
        else:
            _dawg_label = f'{_dawg_team} ML'
        # == SPORT COMES FROM THE ROW, NOT FROM THE MLB DEFAULT ==
        # This slot set no `sport`, so it fell through to the silent 'MLB'
        # default near the end of this file -- the one whose own comment says
        # "this defaulted to 'MLB' SILENTLY, which is how an NFL POTD shipped
        # as sport=MLB". Today's card carried the NBA Dawg (LA Clippers @
        # Phoenix Suns) as sport=MLB, in the MLB offseason. daily_dawg has a
        # sport column and it is correct there; this just never read it.
        # == 2026-11-11 . THE DAWG TILE WENT DARK FOR WANT OF A PRICE ==
        # receipt_invariants refused today's capture outright:
        #     NHL dotd 'Edmonton Oilers -1.5': dotd receipt with no
        #     pick_odds - a graded play with no price is priced at a guess
        # and with the receipt refused the card's `dawg` block stored as {},
        # so the tile rendered nothing on a night the Dawg existed.
        #
        # The price was never missing. daily_dawg.price_american is 120 on
        # that row, matching close_puckline_home_price in the NHL context,
        # and public_receipt's dotd builder already reads price_american off
        # the source row. This slot simply never carried it: the DotD entry
        # set label/sport/game/conviction/tier and no price at all, so the
        # receipt minted FROM THE CARD had nothing to copy. Same slot, same
        # omission as the `sport` field yesterday -- an anchor row assembled
        # by hand drifts from the row it represents, one field at a time.
        #
        # `line` comes along for the same reason: this Dawg is a PUCK LINE
        # (market 'rl', pick_line -1.5), not a moneyline, and a receipt that
        # grades a -1.5 needs the number it graded at
        # (feedback_consensus_line_must_be_posted: the displayed number has
        # to be the one we settle).
        _dawg_item = {
            "type": "DotD",
            "icon": "🐕",
            "label": _dawg_label,
            "sport": dawg.get("sport"),
            "game": dawg.get("matchup"),
            "odds": _dawg_num(dawg.get("price_american")),
            "line": _dawg_num(dawg.get("pick_line")),
            "conviction": dawg.get("conviction"),
            "tier": dawg.get("tier"),
            "source_table": "daily_dawg",
            "source_key": today_et(),  # game_date is the lookup key
            "narrative_hint": (dawg.get("narrative") or "")[:200],
        }
        if CARD_INCLUDE_DOTD:
            add(_dawg_item)
        else:
            _CARD_BENCH['dotd'].append(_dawg_item)
            print(f'  🚫 [card] DotD {_dawg_label[:40]!r} off the curated '
                  f'card (CARD_INCLUDE_DOTD=0, -26.05% on n=20) — BENCHED '
                  f'as the LAST rung of the floor; dawg surface and tile '
                  f'unchanged')

    # 2.5 FADE — see FADE_CARD_MAX. Placed after the POTD/DotD anchors and
    # before the game-side pool so a fade can never displace an anchor, and
    # capped so it cannot flood the card. add() already refuses a duplicate
    # play signature, so a fade on a game the engine also picked is dropped
    # here rather than shown twice.
    _fade_added = 0
    for _fp in (fades or []):
        # The cap is applied at the ADD, not here. Breaking out of the loop
        # at the cap threw away every remaining fade candidate -- and fade
        # is the ONE surface we publish that makes money (+6.26%, n=139).
        # Those candidates are now the floor's first rung, so a short card
        # refills from our best surface before it reaches for a prop or the
        # DotD. They still have to clear every conflict check below first:
        # a benched fade that contradicts the card is no more publishable
        # than an added one.
        _ev = str(_fp.get('evidence') or 'tracking').strip().lower()
        _tier = FADE_EVIDENCE_TIER.get(_ev)
        if not _tier:
            print(f'    [card] fade {_fp.get("label")!r} evidence={_ev!r} '
                  f'not in FADE_EVIDENCE_TIER — refusing rather than guessing')
            continue
        # ══ 2026-10-30 · A FADE MUST NOT CONTRADICT THE CARD ══════════
        # The fade source added here ranks by public %, and tonight its top
        # play was Brooklyn Nets +7.5 on the very game whose Detroit
        # Pistons -8.5 the card already carried. Publishing both sides of
        # one game as PLAYS is the defect
        # check_cross_surface_opposite_sides was written for, and a card
        # that contradicts itself is worse than a card one play shorter.
        # add() already blocks a same-game ML/total/RL conflict by
        # signature, but a fade arrives with its own label and line, so the
        # game has to be checked directly.
        _fg = str(_fp.get('game_id') or '')
        # exclude_games carries the games the GAME-SIDE section already holds.
        # Without it the conflict was only caught in a post-pass, which
        # dropped the fade and left its slot EMPTY -- so the card lost a play
        # instead of taking the next non-conflicting fade. Checked here, the
        # loop simply moves on to the next candidate and the slot refills.
        if _fg and _fg in {str(x) for x in (exclude_games or ())}:
            print(f'    [card] fade {_fp.get("label")!r} SKIPPED — game-side '
                  f'card already holds game {_fg}')
            continue
        if _fg and any(str(_p.get('game_id') or '') == _fg for _p in picks):
            print(f'    [card] fade {_fp.get("label")!r} SKIPPED — the card '
                  f'already holds a play on game {_fg}')
            continue
        _pub = _fp.get('public_pct')
        _why = str(_fp.get('reason') or '').strip()
        _fade_item = {
            "type": str(_fp.get('market') or 'rl').lower(),
            "icon": "🎯",
            "sport": str(_fp.get('sport') or '').upper(),
            "label": _fp.get('label'),
            "game": _fp.get('matchup'),
            "line": _fp.get('line'),
            "side": _fp.get('side'),
            "game_id": _fp.get('game_id'),
            # the fade's real price, so the receipt is not priced at a guess
            "odds": _fp.get('our_price'),
            "conviction": None,
            "tier": _tier,
            "tier_source": f'fade_evidence:{_ev}',
            "source_table": "jerry_cache.fade",
            "source_key": f"fade:{_fp.get('game_id')}:{_fp.get('market')}",
            "narrative_hint": _why[:200],
            "_fade": {"evidence": _ev, "public_pct": _pub,
                      "public_side": _fp.get('public_side'),
                      "books": _fp.get('our_price_books')},
        }
        if _fade_added >= FADE_CARD_MAX:
            _CARD_BENCH['fade'].append(_fade_item)
            print(f'    [card] fade {_fp.get("label")!r} over FADE_CARD_MAX'
                  f'={FADE_CARD_MAX} — BENCHED as the FIRST rung of the floor')
            continue
        if add(_fade_item):
            _fade_added += 1
            print(f'    [card] fade added ({_ev} -> {_tier}): '
                  f'{_fp.get("label")} @ {_fp.get("our_price")} '
                  f'(public {_pub}% on {_fp.get("public_side")})')

    # 3. Game-side candidates — Jerry-driven single source of truth (2026-08-06).
    #
    # Refactor rationale: 30d daily_grades showed primary_play at 55.6%,
    # v4_total_edges implicitly averaged in at ~55%, mc_high_conf at 40%.
    # Meanwhile Jerry-scored props hit 61-62%. Selection layer was mixing
    # quality bars from 8+ sources; simplifying to a single Jerry-ranked
    # source. primary_play + v4_total_edges become SIGNALS Jerry considers
    # in his synthesis, not direct card picks.
    #
    # NRFI/YRFI are folded in via sync_nrfi_to_jerry_reads.py which
    # bridges the rules-based nrfi_ensemble output into jerry_reads with
    # call_market='nrfi'/'yrfi'. From the card's perspective they're just
    # more jerry_reads entries.
    #
    # (The block that reads jerry_reads and builds game_side_candidates
    # lives below in section 4 — kept there for locality with its ML
    # juice gate + line-movement contradiction filter.)
    game_side_candidates = []

    # 4. Jerry-driven game-side selection — PRIMARY SOURCE (2026-08-06 refactor).
    #
    # jerry_reads is now the single source of truth for ML/total game picks.
    # Everything Jerry BACKs at conv >= 70 is a candidate; nothing else
    # surfaces at this layer. primary_play + v4 total edges are inputs
    # Jerry synthesizes over, not competing picks. This closed the
    # split-quality-bar problem where 8+ sources fought for card slots
    # (see 30d dip to 57.9% driven by primary_play 55.6% and mc_high_conf 40%).
    #
    # NRFI/YRFI live directly on mlb_game_context (nrfi_ensemble_tier/pick/conf).
    # No jerry_reads bridge — the unique constraint (sport, game_id, game_date)
    # blocks a second jerry_read per game. Instead, read nrfi_ensemble
    # directly and add as candidates in the block below.
    try:
        jr_url = f"{os.environ.get('SUPABASE_URL')}/rest/v1/jerry_reads"
        jr_h = {"apikey": os.environ.get('SUPABASE_KEY'),
                "Authorization": f"Bearer {os.environ.get('SUPABASE_KEY')}"}
        # Filter: exclude both 'pass' AND 'lean' from Sweat Card (2026-08-04).
        # 'lean' = Jerry's directional hedge at conv 40-64, not an active play.
        # Sweat Card only surfaces conv ≥70 (active PLAY tier) — the ceiling
        # for 'lean' is 64 so pulling call_market != pass AND != lean is
        # equivalent to conv ≥ 65 filter, but keeps it explicit + safe.
        # 2026-08-06 persona shift: pull ALL Jerry reads except structural
        # PASS (blank data). LEAN + READ get published as their own tiers.
        # Pass-through everything with a directional side; conviction band
        # decides the tier on the card. Historical filter was
        # call_market != pass AND != lean (conv >= 70 only) — that was
        # the pre-persona-shift discipline gate. New card shows the
        # analyst's take on every game.
        jr = requests.get(jr_url, headers=jr_h,
                          params={"sport": "eq.MLB", "game_date": f"eq.{today_et()}",
                                  "call_market": "not.eq.pass",
                                  "select": "game_id,call_market,call_side,call_line,"
                                            "conviction,call_text,short_read",
                                  "order": "conviction.desc"},
                          timeout=10).json()
        # Map game_id -> matchup for label building
        game_by_id = {g.get("game_id"): g for g in games if g.get("game_id")}
        for jread in (jr if isinstance(jr, list) else []):
            conv = jread.get("conviction") or 0
            # New tier map (2026-08-06 persona shift):
            #   80+  = PRIME
            #   65-79 = STRONG
            #   50-64 = LEAN
            #   30-49 = READ (analytical, thin edge — still directional)
            #   <30  = drop (data broken)
            if conv < 30:
                continue
            gid = jread.get("game_id")
            gctx = game_by_id.get(gid)
            if not gctx:
                continue
            mkt = (jread.get("call_market") or "").lower()
            side = (jread.get("call_side") or "").upper()
            call_text = jread.get("call_text") or ""
            if conv >= 80:   tier = "PRIME"
            elif conv >= 65: tier = "STRONG"
            elif conv >= 50: tier = "LEAN"
            else:            tier = "READ"

            # ══ 2026-10-06 · primary_play IS THE AUTHORITY, NOT jerry_reads ══
            # Andy: "Padres ML on sweat card as prime (sentence starts out with
            # Brewers ML at +113...) then in game detail it says Brewers ML low
            # conviction, this is unsat and inconsistent."
            #
            # Exactly what happened on 2026-10-06 MIL @ SD:
            #
            #   13:00:50  recompute_primary_play --force -> side AWAY, tier
            #             COVERAGE, sub "⚠ Engine passed: MC sim has our side
            #             at 18% win prob · -45.9pp edge"
            #   13:01:39  THIS LOOP read jerry_reads, still holding HOME /
            #             conviction 95, and published "San Diego Padres ML
            #             PRIME" carrying a short_read that argued the BREWERS
            #   later     reconcile_jerry_to_primary forced jerry_reads to
            #             AWAY / 0 to match primary_play, prose untouched
            #
            # Game Detail renders jerry_reads, the card renders its own frozen
            # payload, so the two screens disagreed on which TEAM we backed.
            #
            # The ordering is unfixable by moving steps: mlb_pipeline.yml runs
            # reconcile at line 1965 but recompute_primary_play --force at 2392
            # — the recompute invalidates the reconciliation — and daily_card.yml
            # builds the card without running reconcile at all. So the card must
            # not depend on jerry_reads having been reconciled.
            #
            # reconcile_jerry_to_primary's own docstring already states the
            # rule: "the ensemble is the DECISION authority. Jerry's job is to
            # narrate that pick." This applies it at the point of publication —
            # side and tier come from primary_play, prose stays Jerry's. No new
            # guard, one fewer thing that can desync.
            pp = gctx.get("primary_play") or {}
            pp_type = str(pp.get("type") or "").lower()
            pp_side = str(pp.get("side") or "").upper()
            pp_tier = str(pp.get("tier") or "").upper()
            if pp_type == mkt and pp_side:
                # The engine refusing the game outranks any Jerry conviction.
                # COVERAGE is the tier recompute_primary_play assigns when it
                # passes; publishing a PRIME over it is how a -45.9pp edge
                # reached the card.
                _sub = str(pp.get("sub") or "")
                if pp_tier in ("COVERAGE", "SKIP", "PASS") or "Engine passed" in _sub:
                    print(f"  🚫 sweat-card authority gate: primary_play passed "
                          f"on {gctx.get('away_team')} @ {gctx.get('home_team')} "
                          f"(tier={pp_tier or '?'}) — dropping Jerry's "
                          f"{mkt.upper()} {side} conv {conv}")
                    continue
                if pp_side != side:
                    print(f"  ↔ sweat-card side from primary_play: "
                          f"{gctx.get('away_team')} @ {gctx.get('home_team')} "
                          f"{mkt.upper()} {side} -> {pp_side}")
                    side = pp_side
                if pp_tier in ("PRIME", "STRONG", "LEAN", "READ") and pp_tier != tier:
                    print(f"  ↔ sweat-card tier from primary_play: "
                          f"{tier} -> {pp_tier} (Jerry conv {conv})")
                    tier = pp_tier
            if mkt == "ml":
                # HEAVY-FAV ML HARD FILTER (2026-08-04): Jerry's prompt says
                # never emit ML at -200+ but Jerry has violated it in practice
                # (PHI ML -298 conv 72 tonight). Defense-in-depth: reject at
                # curation layer too. Same principle as jerry_anchor_potd.
                pick_ml = gctx.get("home_ml_close") if side == "HOME" else gctx.get("away_ml_close")
                if pick_ml is not None and pick_ml <= -200:
                    print(f"  🚫 sweat-card juice gate: skipped {jread.get('call_text') or '?'} at ML {pick_ml}")
                    continue
                team = gctx["home_team"] if side == "HOME" else gctx["away_team"]
                label = f"{team} ML"
                icon = "📈"; ptype = "ml"; line = None
            elif mkt == "total":
                label = f"{side.title()} {jread.get('call_line') or gctx.get('close_total','')}".strip()
                icon = "📊"; ptype = "over" if side == "OVER" else "under"
                line = jread.get("call_line") or gctx.get("close_total")
                # LINE MOVEMENT CONTRADICTION FILTER (2026-08-05).
                # Suppress totals where the market has moved AGAINST Jerry's
                # thesis by ≥0.5 runs. LAA@BAL tonight was Jerry UNDER 8.0
                # while the total drifted 8.0 → 9.5 — edge (if any) evaporated
                # and the sharp side is now opposite ours.
                try:
                    from validate_jerry_read import validate_line_movement
                    lm = validate_line_movement(ptype, line, gctx.get("current_total"))
                    if lm['contradicts']:
                        print(f"  🚫 sweat-card line-move filter: skipped {label} — {lm['reason']}")
                        continue
                except ImportError:
                    pass
            else:
                continue  # spread + others + nrfi/yrfi: skip; NRFI/YRFI handled below
            game_side_candidates.append({
                "type": "ML" if mkt == "ml" else "Over/Under",
                "icon": icon,
                "label": label,
                "game": f"{gctx.get('away_team')} @ {gctx.get('home_team')}",
                "conviction": conv,
                "tier": tier,
                "tier_source": "jerry_synthesis",
                "source_table": "mlb_game_results",
                "source_key": gid,
                "eval": {"type": ptype, "side": label,
                         "line": line,
                         "home_team": gctx.get("home_team"),
                         "away_team": gctx.get("away_team")},
                "narrative_hint": (jread.get("short_read") or call_text)[:200],
            })
    except Exception as _e:
        print(f"  ⚠ jerry-driven game-side selection failed: {_e}")

    # 4b. NRFI/YRFI ensemble → game-side candidates (2026-08-06).
    # Bridged directly from mlb_game_context.nrfi_ensemble_* fields.
    # Ensemble tier converts to conviction: PRIME→80, STRONG→72, LEAN→55.
    # LEAN skipped for card (needs conv >= 70 gate). Not published if
    # POTD already surfaced the same NRFI/YRFI pick.
    _tier_to_conv = {"PRIME": 80, "STRONG": 72, "LEAN": 55}
    for g in games:
        pick = g.get("nrfi_ensemble_pick")
        tier = (g.get("nrfi_ensemble_tier") or "").upper()
        if not pick or tier not in ("PRIME", "STRONG"):
            continue
        # ══ 2026-09-29 · DO NOT PLAY WHAT THE SAME CARD WARNS AGAINST ══
        # Today's card carried, at once:
        #
        #   skip_alerts: Boston Red Sox @ New York Yankees, nrfi_score 98
        #   top_picks:   NRFI — Boston Red Sox @ New York Yankees (STRONG)
        #
        # collect_skip_alerts exists to warn the reader off volatile NRFI at
        # 95+, and this loop then published the same game as a pick. One
        # surface telling a subscriber both things is worse than either.
        #
        # 95+ is also the band the data argues against on its own terms: the
        # 7/18 review measured NRFI 90+ at 52.4% — the WEAKEST band — against
        # 80-89 at 54.9% (n=981 overall). The publishable rule from that
        # review is nrfi_score >= 85 with STRONG+ conviction, and it was
        # never meant to run past the volatility ceiling at the top end.
        # So the window is 85..94, which is exactly the band that review
        # found pays.
        _ns = g.get("nrfi_score") or 0
        if pick.upper() == "NRFI" and _ns >= 95:
            print(f"  🚫 NRFI skip-tier: {g.get('away_team')} @ "
                  f"{g.get('home_team')} nrfi_score={_ns} — on skip_alerts, "
                  f"not publishing as a pick")
            continue
        conv = _tier_to_conv[tier]
        pick_upper = pick.upper()
        if pick_upper not in ("NRFI", "YRFI"):
            continue
        # Dedup with POTD (which often picks the top NRFI)
        if any(p.get("type") == "POTD" and pick_upper in str(p.get("label","")).upper()
               for p in picks):
            continue
        matchup = f'{g.get("away_team")} @ {g.get("home_team")}'
        icon = "🔒" if pick_upper == "NRFI" else "🔥"
        label = f'{pick_upper} — {matchup}'
        game_side_candidates.append({
            "type": pick_upper,
            "icon": icon,
            "label": label,
            "game": matchup,
            "conviction": conv,
            "tier": tier,
            "tier_source": "nrfi_ensemble",
            "source_table": "mlb_game_results",
            "source_key": g.get("game_id"),
            "eval": {
                "type": pick_upper.lower(),
                "side": pick_upper,
                "line": None,
                "home_team": g.get("home_team"),
                "away_team": g.get("away_team"),
            },
            "narrative_hint": (g.get("nrfi_ensemble_reason") or "")[:200],
        })

    # Add game-side candidates in conviction order; cap at 3 game-side picks
    game_side_candidates.sort(key=lambda c: -(c.get("conviction") or 0))
    added_game_side = 0
    for cand in game_side_candidates:
        if len(picks) >= 8 or added_game_side >= 3:
            break
        if add(cand):
            added_game_side += 1

    seen_players = {p["source_key"].split("|")[0] if "|" in str(p.get("source_key", "")) else None for p in picks if p.get("type", "").startswith("prop")}

    def _build_prop_pick(prop, force_tier=None):
        """Shared shape for prop entries — used by category locks + fill."""
        player = prop.get("player_name")
        proj = (prop.get("signals") or {}).get("_projected_ks") if isinstance(prop.get("signals"), dict) else None
        narrative_hint = None
        if proj is not None:
            narrative_hint = f"proj {proj}"
        elif isinstance(prop.get("signals"), dict) and prop.get("signals"):
            try:
                narrative_hint = next(iter(prop["signals"].values()))
            except StopIteration:
                narrative_hint = None

        # Label: K-prop picks suggest a SAFE LINE under the model projection,
        # not the raw projected number. Reads as the actual bet to make.
        #
        # Backstory: Cease today projected 8.3 Ks. Earlier label said
        # "Expected 8.3 Ks (Over)" which a casual reader interprets as
        # "bet Over 8" — but the standard 8.5 line needs 9+ to win. Cease
        # finished with 8 Ks → would have LOST Over 8.5 / Over 8, but
        # WON Over 7.5 (which is what our projection actually supports).
        #
        # Formula (2026-05-24):
        #   ks_over   suggested = floor(proj) - 0.5   (needs floor(proj) to win)
        #   ks_under  suggested = ceil(proj)  + 0.5   (needs <=ceil(proj))
        # Always cushioned below/above the projection so the bet line
        # matches the model's actual confidence, not its precision-aware
        # raw number. Raw projection still shown as supporting context.
        ptype = prop.get("prop_type", "")
        direction = prop.get("direction", "").lower()
        # 2026-09-13 v2: single label composer used by BOTH branches (proj-
        # anchored ks label AND the generic fallback). Prior fix (515f16d0)
        # only patched the inner except of the ks branch — Skenes hit the
        # outer else (`proj=None`, direction=under) which still did
        # prop_type.replace('_',' ') → "ks under" → "Under 5.5 ks under"
        # on today's card. Move the fam-strip + PRETTY map into a helper so
        # every non-ks prop type (bb_over, er_over, ha_under, outs_under,
        # hits_over, rbis_over, etc.) renders as e.g. "Under 5.5 Strikeouts"
        # instead of doubling the direction suffix.
        _PRETTY_STAT = {
            'ks': 'Strikeouts', 'ha': 'Hits Allowed',
            'bb': 'Walks', 'er': 'Earned Runs',
            'outs': 'Outs Recorded', 'hits': 'Hits',
            'rbis': 'RBIs', 'total_bases': 'Total Bases',
            'hr': 'HR', 'runs': 'Runs',
        }
        def _pretty_prop_label(_prop):
            _pt = _prop.get('prop_type', '') or ''
            _fam = (_pt[:-len('_over')] if _pt.endswith('_over')
                    else _pt[:-len('_under')] if _pt.endswith('_under')
                    else _pt)
            _fam_display = _PRETTY_STAT.get(_fam, _fam.replace('_', ' ').title())
            _dir = (_prop.get('direction') or '').title()
            _line = _prop.get('prop_line')
            _pl = _prop.get('player_name')
            return f"{_pl} {_dir} {_line} {_fam_display}"

        label = None
        if ptype in ("ks_over", "ks_under") and proj is not None:
            try:
                pv = float(proj)
                # ══ 2026-10-03 · THE LABEL MUST BE THE LINE YOU CAN BET ══
                # This block used to DERIVE the line from the projection:
                #     suggested_line = max(0.5, floor(proj) - 0.5)
                # so Tarik Skubal, projected 8.8 Ks, rendered as
                #     "Tarik Skubal Over 7.5 Ks · proj 8.8"
                # while the prop we actually hold, price, and GRADE is
                # ks_over 6.5 at -139. The card's own source_key said
                # "Tarik Skubal|ks_over|6.5" the whole time.
                #
                # A full strikeout of difference, on the dashboard, against a
                # prop that does not exist at that number: a subscriber
                # betting Over 7.5 takes a different bet at a different price
                # from the one that lands in the record. That is the
                # never-present-an-unverified-play rule broken at the card
                # layer, and it has mislabelled every ks prop since the
                # feature shipped (the 06-27 dedup comment preserves an
                # example: "Dylan Cease Over 7.5 Ks · proj 8.6").
                #
                # The projection is the REASON the play is attractive, so it
                # stays — as context beside the real line, not in place of it.
                _line = prop.get('prop_line')
                _dir = 'Over' if direction == 'over' else 'Under'
                label = f"{player} {_dir} {_line} Ks  ·  proj {pv:.1f}"
            except (TypeError, ValueError):
                label = _pretty_prop_label(prop)
        if label is None:
            label = _pretty_prop_label(prop)

        return {
            "type": f"prop_{prop.get('prop_type')}",
            "icon": "🎯",
            "label": label,
            "game": prop.get("matchup"),
            "conviction": prop.get("conviction"),
            "tier": force_tier or prop.get("tier"),
            # Phase 1: prop tier comes from generate_props.tier_for() which
            # uses per-prop-type conviction thresholds. Note these are NOT
            # the same scale as side/total resolver tiers — see
            # engine_clarity_refactor.md Phase 2 for the unification plan.
            "tier_source": "prop_pipeline_conviction",
            # 2026-11-01: was the literal "mlb_pipeline_props". The grading
            # resolver AND the (sport, source_table, band) calibration key
            # both read this, so a non-MLB prop stamped as MLB would publish
            # and then grade against a table it is not in. Carried on the row
            # by prop_cell_allowlist.eligible().
            "source_table": (prop.get('_source_table')
                             or "mlb_pipeline_props"),
            "sport": prop.get('_sport') or "MLB",
            # 2026-09-18: source_id is the STABLE handle. source_key embeds
            # prop_line, which drifts after the card is built (re-scrape moves
            # the number, or a family ban removes the row). The resolver's
            # exact prop_line= lookup then matches nothing and returns
            # 'Pending' forever — indistinguishable from "game not finished".
            # Four picks were stuck this way across 14 cards, incl. Seth Lugo
            # Under 15.5 Outs on 9/17 (props had moved to 16.5; it WON, final
            # 15 outs) and Justin Wrobleski Under 14.5 Outs (row gone; he
            # recorded 9). Resolve by id first, keep source_key for old rows.
            "source_id": prop.get("id"),
            "source_key": f"{player}|{prop.get('prop_type')}|{prop.get('prop_line')}",
            "narrative_hint": narrative_hint,
            # 2026-11-02: this key did not exist, so every prop pick the
            # card published was priceless. See _prop_side_odds.
            "odds": _prop_side_odds(prop),
        }

    # 5. CATEGORY LOCKS — reserve a slot for the two highest-edge cohorts
    # in the 30d audit (2026-05-23): ks_over PRIME hits 76.5% (+24pt edge
    # over -110 break-even) and outs_under STRONG hits 93.3% (+38.8pt edge
    # over -120 break-even). Both get crowded out by the much higher-volume
    # hits_over slot in the normal PRIME fill — explicit reservation fixes
    # that. Picks the highest-conviction qualifier of each type, if any.
    def _reserve_category(pred):
        if len(picks) >= 8:
            return
        candidates = [p for p in props if pred(p) and p.get("player_name") not in seen_players]
        if not candidates:
            return
        candidates.sort(key=lambda p: -(p.get("conviction") or 0))
        chosen = candidates[0]
        seen_players.add(chosen.get("player_name"))
        add(_build_prop_pick(chosen))

    _reserve_category(lambda p: p.get("tier") == "PRIME" and p.get("prop_type") == "ks_over")
    _reserve_category(lambda p: p.get("tier") == "STRONG" and p.get("prop_type") == "outs_under")

    # 6. PRIME mastery props — highest conviction, diversify by player so the
    # 8-set doesn't end up 4-player-Hedges-related-bets-stacked.
    for prop in props:
        if len(picks) >= 8:
            break
        if prop.get("tier") != "PRIME":
            continue
        # Juice gate: hits_over @ 0.5 needs conv >= 95 to make a public card
        # slot (otherwise the 77% hit rate is -EV at typical -350 price).
        # 2026-08-11: odds-range gate — skip props priced outside [-300, +150]
        if not _odds_within_range(prop):
            continue
        if _is_high_juice_hits_over(prop) and (prop.get("conviction") or 0) < HITS_OVER_05_CARD_CONV_FLOOR:
            continue
        player = prop.get("player_name")
        if player in seen_players:
            continue
        seen_players.add(player)
        add(_build_prop_pick(prop))

    # 7. STRONG mastery props as fill if we still have room
    for prop in props:
        if len(picks) >= 8:
            break
        if prop.get("tier") != "STRONG":
            continue
        # Same juice gate on STRONG hits_over @ 0.5 (lower bar at -300 juice
        # ~75% break-even; STRONG hit rate is 71.3% which is -EV outright).
        # 2026-08-11: odds-range gate — skip props priced outside [-300, +150]
        if not _odds_within_range(prop):
            continue
        if _is_high_juice_hits_over(prop) and (prop.get("conviction") or 0) < HITS_OVER_05_CARD_CONV_FLOOR:
            continue
        player = prop.get("player_name")
        if player in seen_players:
            continue
        seen_players.add(player)
        add(_build_prop_pick(prop))

    # ══ 2026-11-25 · SLOT 9 IS NOT A REFUSED PICK ═══════════════════════
    # `picks[:8]` silently dropped the tail. Those are picks that cleared
    # the SAME 30d suppression gate, odds band, juice gates and tier rules
    # as slot 8 and simply did not fit -- so when a cap later shortens the
    # card, they are the honest first thing to put back, and they cost
    # nothing to keep. This is the whole reason the floor can refill
    # without loosening a gate.
    _CARD_BENCH['overflow'] = [p for p in picks[8:]
                               if str(p.get('type') or '').lower() != 'prop']
    # Overflow PROPS join the prop rung rather than the overflow rung: the
    # rung order is by measured surface ROI, and a prop is -13.09% whether
    # it was slot 3 or slot 11.
    _CARD_BENCH['prop'].extend(p for p in picks[8:]
                               if str(p.get('type') or '').lower() == 'prop')
    if len(picks) > 8:
        print(f'  🪑 [card] {len(picks) - 8} gated pick(s) past slot 8 '
              f'BENCHED for the floor (were silently discarded before)')
    return picks[:8]


def _fetch_all_game_reads(game_date: str) -> list:
    """Pull every non-PASS Jerry game read for the slate, sorted by conviction.

    Powers the sweat card's 'game_reads' section — per-game analyst content
    surfaced regardless of whether the read made the featured top_8. Persona
    shift 2026-08-06 means every game gets a directional take; this exposes
    those takes to the app for game-list rendering.

    Tier is derived from conviction (30+ = READ, 50+ = LEAN, 65+ = STRONG,
    80+ = PRIME) so the app can style each entry appropriately.
    """
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/jerry_reads",
            headers=HEADERS,
            params={
                "sport": "eq.MLB",
                "game_date": f"eq.{game_date}",
                "call_market": "not.eq.pass",
                "select": "game_id,call_market,call_side,call_line,call_text,"
                          "conviction,short_read",
                "order": "conviction.desc",
            },
            timeout=15,
        )
        rows = r.json() if r.status_code == 200 else []
    except Exception as e:
        print(f"  ⚠ game_reads fetch failed: {e}")
        return []

    out = []
    for row in rows:
        conv = row.get("conviction") or 0
        if conv < 30:
            continue
        if conv >= 80:   tier = "PRIME"
        elif conv >= 65: tier = "STRONG"
        elif conv >= 50: tier = "LEAN"
        else:            tier = "READ"
        row["tier"] = tier
        out.append(row)
    return out



#: results table per sport, for grading a card leg off the final score.
_BOX_TABLES = (('NCAAF', 'ncaaf_game_results'), ('NFL', 'nfl_game_results'),
               ('NBA', 'nba_game_results'), ('NHL', 'nhl_game_results'),
               ('MLB', 'mlb_game_results'), ('NCAAB', 'ncaab_game_results'))
_BOX_CACHE: dict = {}


def _box_rows(date_str: str):
    """All finals for a date, keyed (away, home) -> (home_score, away_score)."""
    if date_str in _BOX_CACHE:
        return _BOX_CACHE[date_str]
    out = {}
    for _sp, _tbl in _BOX_TABLES:
        try:
            r = requests.get(f'{SUPABASE_URL}/rest/v1/{_tbl}', headers=HEADERS,
                             timeout=20,
                             params={'select': 'home_team,away_team,'
                                               'home_score,away_score',
                                     'game_date': f'eq.{date_str}',
                                     'limit': '400'})
            if r.status_code != 200:
                continue
            for x in (r.json() or []):
                hs, as_ = x.get('home_score'), x.get('away_score')
                if hs is None or as_ is None:
                    continue
                out[(str(x.get('away_team')), str(x.get('home_team')))] = (
                    float(hs), float(as_))
        except Exception:                                  # noqa: BLE001
            continue
    _BOX_CACHE[date_str] = out
    return out


def _grade_from_box(label: str, game: str, date_str: str = None):
    """Grade 'Team +7.5' / 'Over 48.5' against the final. None if it cannot.

    Parsed by SHAPE: a trailing signed number is the line, the text before it
    is the team (or Over/Under). Needs `game` as 'AWAY @ HOME' to decide which
    side the team is.
    """
    import re as _re2
    if not label or not game or '@' not in str(game):
        return None
    m = _re2.search(r'^(.*?)\s*([+-]\d+(?:\.\d+)?)\s*$', str(label).strip())
    if not m:
        return None
    who, line = m.group(1).strip(), float(m.group(2))
    try:
        away, home = [t.strip() for t in str(game).split('@', 1)]
    except ValueError:
        return None
    if not date_str:
        import datetime as _dt2
        date_str = (_dt2.datetime.strptime(today_et(), '%Y-%m-%d')
                    - _dt2.timedelta(days=1)).strftime('%Y-%m-%d')
    box = _box_rows(date_str)
    sc = box.get((away, home))
    if sc is None:
        return None
    hs, as_ = sc
    wl = who.lower()
    if wl in ('over', 'under'):
        tot = hs + as_
        v = (tot - line) if wl == 'over' else (line - tot)
    else:
        if who == home:
            margin = hs - as_
        elif who == away:
            margin = as_ - hs
        else:
            return None
        v = margin + line
    if abs(v) < 1e-9:
        return 'Push'
    return 'Win' if v > 0 else 'Loss'


def build_card():
    today = today_et()
    print(f"Building Sweat Card for {today}...")

    # 2026-09-13 HARD LOCK — parity with sharp_card (commit 1af1e835).
    # Andy screenshots today: 12:30 PM ET FOOTBALL section showed JAX/DET/BUF/
    # DAL/Over 38.5. 1:53 PM ET FOOTBALL section showed DAL/LAC/MIA/PHI/GB.
    # Sweat Card was regenerated at 14:28 UTC (10:28 AM ET) then AGAIN at
    # 18:44 UTC (2:44 PM ET) — well past the 11 AM ET hard lock the Sharp
    # Card already enforces. Users saw picks vanish and get replaced as
    # earlier games kicked off + composer re-ran on live data. Trust killer:
    # a user who bet BUF ML at noon then sees BUF removed at 2 PM assumes
    # cherry-picking. Fix: refuse republish past SWEAT_CARD_HARD_LOCK_ET_HOUR
    # (default 11 = 11 AM ET), same door as Sharp Card. Emergency override:
    # SWEAT_CARD_EMERGENCY_UNLOCK=1 (distinct env so a stray flag can't sneak
    # through). Once locked, backend re-scoring flows to tomorrow's cron, not
    # today's published card.
    import os as _os
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    # == 2026-11-02 - THE LOCK HOUR WAS AN HOUR FAST IN EST ==========
    # Was `(utcnow() - 4h).hour`, carrying the comment
    # `# EDT - TODO: DST switch`. EST began 2026-11-01, so the constant
    # reads one hour fast and this lock sealed the card from 11:00 ET
    # instead of 12:00 ET, every day, through the winter.
    #
    # Caught live: at 12:05 ET it refused a republish saying
    # "13:00 ET past 12:00 lock". The republish it refused was today's
    # first-ever NBA prop content, after nba_pipeline had not run and
    # generate_prop_jerry_synthesis had NBA commented out of its
    # PROPS_TABLE. The hour it stole is an hour of correctable card.
    #
    # Fourth file today with a private copy of the ET conversion and the
    # same defect: sweat_dates.et_date_of, potd_publish_lock._et_hour,
    # jerry_anchor_potd, and here. 252 files still hold
    # `timedelta(hours=4)` (feedback_universal_vs_sport_specific).
    try:
        from sweat_dates import et_now as _et_now_shared
        _et_hour = _et_now_shared().hour
    except Exception:                                          # noqa: BLE001
        _et_hour = (_dt.now(_tz.utc) - _td(hours=4)).hour
    # 2026-09-18 Andy approved: bump lock 11 → 15 ET. Matches sharp card
    # lock bump — gives late-morning window for view fixes / migration
    # reloads to land before card freezes.
    # 2026-09-19 Andy: "whatever comes out in the morning stays. No more
    # refreshing the sweat card, sharp, or jerry game analysis picks."
    # 15 → 12. The 15:00 door was wide enough to drive through: today's
    # card first published 11:02 ET and was REPUBLISHED at 13:05, and the
    # Sharp Card went 10:52 → 12:09. Both legal under a 15:00 lock, both
    # exactly the churn the lock exists to stop. Morning pipeline runs
    # 6:00 / 7:15 / 8:30 am ET, so noon still leaves a wide margin.
    # Same hour as MLB_PICK_LOCK_ET_HOUR in recompute_primary_play.py —
    # keep the two in step or the card and the pick it renders disagree.
    _HARD_LOCK_HOUR = int(_os.environ.get('SWEAT_CARD_HARD_LOCK_ET_HOUR', '12'))
    _emergency = _os.environ.get('SWEAT_CARD_EMERGENCY_UNLOCK') == '1'
    # `not DRY_RUN`: a dry run writes nothing, so a WRITE lock has no business
    # stopping it. It did -- diagnosing the empty 12-03 card after noon ET
    # was impossible because --dry-run returned at this lock before composing
    # anything, so the floor-fill log that names the cause never printed.
    if _et_hour >= _HARD_LOCK_HOUR and not _emergency and not DRY_RUN:
        try:
            r_ex = requests.get(
                f"{SUPABASE_URL}/rest/v1/jerry_cache",
                headers=HEADERS,
                params={"cache_key": f"eq.sweat_card_{today}", "select": "data"},
                timeout=10,
            )
            if r_ex.status_code == 200 and r_ex.json():
                _ex_data = (r_ex.json()[0].get('data') or {})
                # Guard: only lock if card actually has content (not an empty stub).
                # ══ 2026-12-04 · THIS GUARD WAS BLIND IN THE OFFSEASON ════
                # It asked five keys and none of them is a key that holds the
                # card's plays. `top_8` and `unified_top_picks` -- the two
                # lists the app actually renders -- were not checked at all.
                # `potd_picks` does not exist on the stored card (the key is
                # `potd`, and it is a dict, not a list), so that arm could
                # never fire. `top_props` and `total_edges` are MLB props and
                # MLB totals: populated all summer, empty every day of the
                # offseason.
                #
                # So from the moment MLB ended, the test reduced to "does
                # football_picks or skip_alerts have anything" -- and on a
                # night with no football that is False, the lock does not
                # fire, and a post-noon rebuild is free to overwrite a card
                # carrying a full top_8. On 12-03 it did let a 20:49 rebuild
                # through; nothing was lost only because that card was
                # already empty.
                _has_content = any(
                    isinstance(_ex_data.get(k), list) and len(_ex_data.get(k)) > 0
                    for k in ('top_8', 'unified_top_picks', 'football_picks',
                              'top_props', 'total_edges', 'skip_alerts')
                )
                if _has_content:
                    print(f"  🔒🔒 sweat_card_{today} HARD-LOCK — {_et_hour:02d}:00 ET "
                          f"past {_HARD_LOCK_HOUR:02d}:00 lock. Republish REFUSED. "
                          f"Emergency override: SWEAT_CARD_EMERGENCY_UNLOCK=1")
                    return
        except Exception as _e:
            print(f"  ⚠ sweat card hard-lock check failed: {_e} — proceeding")

    # Slate density check — drives content padding decisions below.
    # Standard MLB-season days (most days) hit `standard` mode and render
    # exactly as before. Thin / empty days pull in audit roll-up + recap +
    # upcoming events so the card never feels empty when slate is light.
    density = compute_slate_density()
    print(f"  Slate density: {density['mode']} | active={density['active_sports']} | "
          f"games={density['total_games']} | counts={density['counts']}")

    games = fetch_game_context()
    print(f"  {len(games)} MLB games on slate")

    tier_rates = fetch_tier_rates()
    potd = fetch_potd()
    dawg = fetch_dawg()
    props = fetch_top_props()

    nrfi_lock = find_nrfi_lock(games, tier_rates)
    yrfi_lock = find_yrfi_lock(games, tier_rates)
    bucket = find_bucket_angle(games)
    total_edges = find_total_edges(games, min_delta=1.5)
    skip_alerts = collect_skip_alerts(games)

    top_hits = top_props_by_type(props, "hits_over", 2)
    top_ks = top_props_by_type(props, "ks_over", 2)
    top_under_hits = top_props_by_type(props, "hits_under", 1)
    top_under_ks = top_props_by_type(props, "ks_under", 1)

    # Unified TOP PROPS with DIVERSITY CAP (2026-06-06 permanent fix).
    #
    # Before: top 8 by conviction, no type cap. Result was hits_under or
    # hits_over heavy slates (6+ of the same prop type in top_8) which
    # users called out as "not spreading the love." Same single edge bet
    # 6 times = juice multiplies + concentration risk.
    #
    # Now: max 3 picks per prop_type within top_props, ranked by conviction.
    # If a type runs out, fall through to next type. Guarantees the surface
    # mixes hits / Ks / BB / HA / ER / outs / total bases.
    #
    # Hits_over 0.5 also runs through _is_high_juice_hits_over gate (conv
    # ≥ HITS_OVER_05_CARD_CONV_FLOOR) — same juice protection as the
    # top_props_by_type helper above.
    MAX_PER_TYPE_IN_TOP_PROPS = 3
    # Re-rank by (tier × prop_type) live hit rate — added 2026-06-15 after
    # the prop_tier_x_type analysis (n=1,213 over 30d) found huge variance:
    # outs_under 96% vs PRIME bb_under 53% vs outs_over 36%. Conviction
    # score alone didn't capture this. Now: boost EDGE types, demote
    # CALIBRATED, fade COINFLIP/FADE — independent of conviction.
    # See [[project_prop_tier_x_type_615]].
    try:
        from read_live_tier_record import prop_score_multiplier, prop_edge_class
    except Exception:
        prop_score_multiplier = lambda *a, **k: 1.0
        prop_edge_class = lambda *a, **k: "INSUFFICIENT"

    def _adjusted_conviction(p):
        """Return conviction × tier×type multiplier. Drives the re-sort."""
        base = p.get("conviction") or 0
        mult = prop_score_multiplier(p.get("prop_type"), tier=p.get("tier"))
        return base * mult

    # Sort props by adjusted conviction so high-edge tier×type combos
    # surface first, fade combos drop.
    props_sorted = sorted(props, key=lambda p: -_adjusted_conviction(p))

    top_props_all = []
    type_counts = {}
    for p in props_sorted:
        if p.get("tier") not in ("PRIME", "STRONG"):
            continue
        ptype = p.get("prop_type", "?")
        # 2026-08-11: hard odds-range gate per feedback_prop_jerry_odds.
        # Props outside [-300, +150] on the direction we're taking are
        # filtered — juice too heavy at extreme -odds, payout too thin at
        # extreme +odds. Caught 4 batter hits at -300 to -475 today.
        if not _odds_within_range(p):
            continue
        # Juice gate for high-juice hits_over 0.5
        if _is_high_juice_hits_over(p):
            if (p.get("conviction") or 0) < HITS_OVER_05_CARD_CONV_FLOOR:
                continue
        # 30/60d hit-rate gate — same auto-suppression curate_top_8 uses.
        # Hits_under STRONG is at 53% lifetime (52% 8-day) and was leaking
        # onto the card via this surface because top_props_all bypassed
        # eligibility. Routed through _cohort_eligibility to fix.
        elig = _cohort_eligibility(p, gate_window="30d")
        if elig == "suppress":
            continue
        if elig == "demote" and (p.get("tier") or "").upper() == "STRONG":
            # demote STRONG to LEAN here would drop them out of the surface anyway
            continue
        # Hard filter: tier×type combos with FADE class (<45% hit rate)
        # never make the card regardless of conviction. e.g. outs_over
        # at 36% hit rate over n=14 — engine has been wrong on this combo.
        edge_class = prop_edge_class(ptype, tier=p.get("tier"))
        if edge_class == "FADE":
            continue
        if type_counts.get(ptype, 0) >= MAX_PER_TYPE_IN_TOP_PROPS:
            continue
        # Stamp the live hit-rate band so downstream consumers (Jerry
        # reads, app card) can surface "this prop type hits 96% live".
        p["_tier_type_edge_class"] = edge_class
        p["_tier_type_multiplier"] = round(prop_score_multiplier(ptype, tier=p.get("tier")), 2)
        top_props_all.append(p)
        type_counts[ptype] = type_counts.get(ptype, 0) + 1
        if len(top_props_all) >= 8:
            break

    # ─── CURATED TOP 8 (Jerry's Best / Sweat Card lead picks) ────────────
    # The single source of truth for "what would we publish to social
    # tonight." Combines POTD + DotD + top game-side primary plays + top
    # mastery props, capped at 8. Every pick records source_table +
    # source_key so the nightly resolver can walk this list, look up each
    # pick's outcome from its source, and mark Win/Loss/Push — making the
    # 8-pick set a SINGLE auditable unit (e.g., "Sweat Card went 7-1 last
    # night" is now a real, queryable number, not a manual count).
    # Built 2026-05-22 to close the gap between social card receipts and
    # in-app receipts.
    # Graceful-degradation fallback: try 30d gate first; if auto-suppression
    # drops the card below MIN_CARD_PICKS (5), loosen to 60d, then 90d,
    # then off. Prevents empty cards on cold weeks while still respecting
    # the calibration data when it has signal. Returns the picks list +
    # which gate ended up being used (logged for transparency).
    _fade_plays = fetch_fade_plays(today_et())
    # Pre-fetch the game-side picks purely to learn which GAMES they hold.
    # football_picks proper is assembled later (locks, caps, manual merges);
    # this is the same pure read, used only to keep a fade off a game the
    # card already plays. Cheap, and it is what lets the fade slot refill.
    try:
        _fb_pre = fetch_football_picks(today) or []
        _fb_pre_games = {str(p.get('game_id')) for p in _fb_pre
                         if p.get('game_id')}
    except Exception as _e:
        print(f'  ⚠ game-side pre-fetch failed ({type(_e).__name__}) — fade '
              f'conflicts will only be caught in the post-pass')
        _fb_pre_games = set()
    top_8_curated = []
    gate_used = "30d"
    for window in ("30d", "60d", "90d", "off"):
        # Reset module-level cache so each window query is independent
        # (otherwise cached 30d rates would short-circuit the looser checks)
        global _COHORT_RATES_30D, _COHORT_RATES_60D, _COHORT_RATES_90D
        _COHORT_RATES_30D = _COHORT_RATES_60D = _COHORT_RATES_90D = None
        top_8_curated = curate_top_8(games, props, potd, dawg, total_edges,
                                     gate_window=window, fades=_fade_plays,
                                     exclude_games=_fb_pre_games)
        gate_used = window
        if len(top_8_curated) >= MIN_CARD_PICKS:
            break
    if gate_used != "30d":
        print(f"  ⚠️  Card auto-loosened to gate_window={gate_used} "
              f"(strict 30d gate left only {len(top_8_curated)} picks)")

    # ─── DEDUP: top_props excludes anything already in top_8 ──────────────
    # (added 2026-06-18, fixed 2026-06-27)
    # Same principle as ladder-separate-from-public-5: surfaces shouldn't show
    # the same pick twice. If a prop is in top_8 (the curated card lead), it
    # shouldn't also appear in top_props (the "other props worth a look" list).
    #
    # 2026-06-27 fix: the prior label-string matching silently failed —
    # top_8 stores label="Dylan Cease Over 7.5 Ks  ·  proj 8.6" but the
    # dedup was building "Dylan Cease Over 7.5 ks over". Neither the tuple
    # match nor the "ks over" substring contains check hit, so Cease was
    # published in BOTH surfaces. Now uses canonical source_key tuple
    # (player_name, prop_type, prop_line as float) which the resolver
    # already uses for grading — single source of truth.
    top_8_prop_keys = set()  # set of (player_name, prop_type, float(prop_line))
    for pick_8 in top_8_curated:
        if not pick_8.get("type", "").startswith("prop_"):
            continue
        sk = pick_8.get("source_key") or ""
        parts = sk.split("|")
        if len(parts) < 3:
            continue
        try:
            top_8_prop_keys.add((parts[0], parts[1], float(parts[2])))
        except (ValueError, TypeError):
            continue

    def _prop_key(p):
        """Canonical (player, prop_type, line) tuple — matches top_8 source_key shape."""
        try:
            line = float(p.get("prop_line")) if p.get("prop_line") is not None else None
        except (TypeError, ValueError):
            line = p.get("prop_line")
        return (p.get("player_name"), p.get("prop_type"), line)

    if top_8_prop_keys:
        before_count = len(top_props_all)
        top_props_all = [p for p in top_props_all if _prop_key(p) not in top_8_prop_keys]
        # Backfill from props_sorted to maintain ~5-7 picks if dedup shrunk us
        # 2026-08-11: MUST re-apply the same juice gate + eligibility gate as
        # the initial pass. Prior implementation bypassed both, letting the
        # 4 batter hits_over 0.5 conv 72-87 picks (below the 95 floor) leak
        # onto the card today. User feedback: batter hits at -180+ juice is
        # fine WHEN data quality is really solid — conviction >= 95 encodes
        # that (base scorer only awards top conv on l7_hot + l14_heat +
        # lineup_spot + opp_bullpen signal stack).
        if len(top_props_all) < 5 and len(top_props_all) < before_count:
            existing_keys = {_prop_key(p) for p in top_props_all}
            for p in props_sorted:
                if (p.get("tier") not in ("PRIME", "STRONG")
                        and (p.get("tier") or "").upper() != "LEAN"):
                    continue
                k = _prop_key(p)
                if k in existing_keys or k in top_8_prop_keys:
                    continue
                # Odds-range gate — same as initial pass
                if not _odds_within_range(p):
                    continue
                # Juice gate — same as initial pass line 1613
                if _is_high_juice_hits_over(p):
                    if (p.get("conviction") or 0) < HITS_OVER_05_CARD_CONV_FLOOR:
                        continue
                # Eligibility gate — same as initial pass line 1620
                elig = _cohort_eligibility(p, gate_window="30d")
                if elig == "suppress":
                    continue
                if elig == "demote" and (p.get("tier") or "").upper() == "STRONG":
                    continue
                ptype = p.get("prop_type", "?")
                edge_class = prop_edge_class(ptype, tier=p.get("tier"))
                if edge_class == "FADE":
                    continue
                p["_tier_type_edge_class"] = edge_class
                p["_tier_type_multiplier"] = round(prop_score_multiplier(ptype, tier=p.get("tier")), 2)
                top_props_all.append(p)
                existing_keys.add(k)
                if len(top_props_all) >= 7:
                    break
        print(f"  ✓ top_props dedup vs top_8: {before_count} → {len(top_props_all)} (excluded {before_count - len(top_props_all)} overlap{'s' if before_count - len(top_props_all) != 1 else ''})")

    # 2026-06-21 dedup extended to the per-prop-type top lists
    # (top_hits_over / top_hits_under / top_ks_over / top_ks_under).
    # Without this the same Gallen Ks UNDER PRIME pick could appear on
    # the sweat card top_8 AND in the "Top Ks Under" section below it
    # — user feedback "redundant, listed twice." Each list is filtered
    # against the same canonical source_key set.
    def _filter_against_top_8(plist):
        if not top_8_prop_keys:
            return plist
        return [p for p in plist if _prop_key(p) not in top_8_prop_keys]
    top_hits = _filter_against_top_8(top_hits)
    top_ks = _filter_against_top_8(top_ks)
    top_under_hits = _filter_against_top_8(top_under_hits)
    top_under_ks = _filter_against_top_8(top_under_ks)

    # Stack alert detection — find games where 4+ hits picks are PRIME
    stack_games = {}
    for p in props:
        if p.get("prop_type") in ("hits_over", "hits_under") and p.get("conviction", 0) >= 82:
            mu = p.get("matchup", "")
            stack_games[mu] = stack_games.get(mu, 0) + 1
    stack_alerts = [{"matchup": mu, "prime_count": n} for mu, n in stack_games.items() if n >= 4]

    # Team-stack caution tag (added 2026-05-29). When 3+ same-team players have
    # the SAME high-conviction hits prop in the same matchup (e.g. SF@COL Coors
    # game — Adames + Arraez + Schmitt + Devers + Gilbert + Eldridge ALL hits
    # over 0.5 PRIME 100), users were burning juice 6 times on what is really
    # ONE underlying thesis (Coors + bad opposing pitcher + hot team offense).
    # We tag each prop with team_stack_caution so the app can render a warning
    # badge — pick the strongest 2-3 individual edges rather than stacking 6.
    team_groups = {}  # (matchup, prop_type, team) → list of prop refs
    for p in props:
        if p.get("prop_type") not in ("hits_over", "hits_under"):
            continue
        if p.get("conviction", 0) < 82:
            continue
        key = (p.get("matchup", ""), p.get("prop_type"), p.get("player_team", ""))
        team_groups.setdefault(key, []).append(p)
    for (mu, ptype, team), plist in team_groups.items():
        if len(plist) >= 3:
            for p in plist:
                sigs = p.get("signals") or {}
                sigs["team_stack_caution"] = (
                    f"⚠️ TEAM STACK: {len(plist)} {team} hitters share this signal set "
                    f"— consider top 2 individually rather than the full stack (juice multiplies)."
                )
                p["signals"] = sigs

    # Padding for thin / empty days — keeps the card useful when slate is
    # MLB-only-July-Tuesday or post-season-only-MLB. Standard days still
    # fetch yesterday_recap (it powers the Receipts tab regardless of
    # density). Skipping it 2026-05-24 caused the Receipts tab to show
    # only POTD/DotD on standard slate days, missing the full top_8.
    # 2026-09-10 KILLED audit_roll_up permanently. Section was removed from
    # the app render (killed 9/10 above the yesterday_recap block), but old
    # TestFlight bundles still had the render code and would show "🔍 Live
    # Audit (rolling 30D)" with MLB-only cohort jargon (yrfi_lean_le40 etc)
    # if the field was populated. Null it at the source so old clients also
    # see the cleaner surface. Redundant with RECAP STRIP + yesterday_recap.
    audit_roll_up = None
    yesterday_recap = fetch_yesterday_recap()
    upcoming_events = None
    if density["mode"] in ("thin", "empty"):
        upcoming_events = fetch_upcoming_events()

    # 2026-08-09: run correlation_check across the finalized card picks so
    # the app can render "correlation warning" badges on picks that share
    # a same-game or same-pitcher risk (R1-R7 rules — see correlation_check).
    # Doesn't remove picks, just annotates. Sport-universal.
    try:
        from correlation_check import check_correlations
        # Build one flat pick list for correlation scan (top_8 + top_props)
        corr_input = []
        for entry in (top_8_curated or []) + (top_props_all or []):
            corr_input.append({
                'game_id':   entry.get('game_id'),
                'market':    entry.get('market') or ('prop' if entry.get('prop_type') else None),
                'side':      entry.get('side') or entry.get('direction'),
                'line':      entry.get('line') or entry.get('prop_line'),
                'prop_type': entry.get('prop_type'),
                'prop_line': entry.get('prop_line'),
                'player_name': entry.get('player_name'),
                'conviction': entry.get('conviction') or entry.get('refit_conviction') or 0,
            })
        # Build pitcher_map (game_id → home/away pitcher) from games ctx
        pitcher_map = {}
        for g in games:
            gid = g.get('game_id')
            if gid:
                pitcher_map[gid] = {'home_pitcher': g.get('home_pitcher'),
                                    'away_pitcher': g.get('away_pitcher')}
        corr_warnings = check_correlations(corr_input, pitcher_map=pitcher_map)
        # Annotate each affected pick with correlation warning
        for w in corr_warnings:
            for idx in w.get('picks', []):
                if idx >= len(corr_input): continue
                src = corr_input[idx]
                # Find corresponding entry in top_8_curated or top_props_all
                targets = [top_8_curated, top_props_all]
                for tgt_list in targets:
                    if not tgt_list: continue
                    if idx < len(tgt_list):
                        item = tgt_list[idx if idx < len(tgt_list) else 0]
                        item.setdefault('correlation_warnings', []).append({
                            'rule': w.get('rule'),
                            'severity': w.get('severity'),
                            'note': w.get('note'),
                        })
        if corr_warnings:
            print(f'  ⚠ correlation_check: {len(corr_warnings)} warning(s) tagged onto card picks')
    except Exception as e:
        print(f'  ⚠ correlation_check skipped: {e}')

    # 2026-09-02: multi-sport blend MVP — appendix section with NFL +
    # NCAAF PRIME/STRONG picks alongside MLB. Sport-in-season priority
    # (football priority Sept-Jan) means these should surface prominently
    # on Sat CFB / Sun NFL days. Full unified ranking is post-launch
    # refactor (see project_sweat_card_multi_sport_902 spec). This MVP
    # attaches football picks as a separate list the app renders as an
    # additional card group when non-empty. Auto-hide on off-days.
    # 2026-11-04: collect the picks that pass every gate EXCEPT the
    # PRIME/STRONG floor, so the composer can reach Andy's 4-pick
    # minimum without lowering the bar for picks that do earn it.
    _floor_pool: list = []
    football_picks = fetch_football_picks(today, below_tier_out=_floor_pool)

    # 2026-09-19 FOOTBALL LOCK ENFORCEMENT. publish_lock was write-only for
    # composition — the GRADER reads it (compute_surface_records
    # ._fetch_publish_locks) so the recorded tier is right, but nothing
    # stopped a re-run from composing entirely DIFFERENT football games.
    # On a Saturday that is the whole slate and CFB kicks at noon ET, hours
    # before the 15:00 clock lock engages. Andy: "want to make sure Sweat
    # card is locked no matter what workflow happens, no changing the
    # college football picks."
    #
    # If today's card already published football picks, those ARE the picks.
    # Users have seen them and games may be underway; swapping them mid-slate
    # is the exact failure the lock exists to prevent. Reuse the published
    # set and only fall through to a fresh compose when none exists yet.
    try:
        _prev = requests.get(
            f"{SUPABASE_URL}/rest/v1/jerry_cache",
            headers=HEADERS,
            params={"cache_key": f"eq.sweat_card_{today}", "select": "data"},
            timeout=10,
        )
        if _prev.status_code == 200 and _prev.json():
            _pdata = _prev.json()[0].get('data') or {}
            if isinstance(_pdata, str):
                import json as _json
                try: _pdata = _json.loads(_pdata)
                except Exception: _pdata = {}
            _locked_fb = [p for p in (_pdata.get('football_picks') or [])
                          if isinstance(p, dict) and p.get('game_id')]
            if _locked_fb:
                _new_ids = {p.get('game_id') for p in football_picks if isinstance(p, dict)}
                _old_ids = {p.get('game_id') for p in _locked_fb}
                # 2026-10-11 ANDY-APPROVED PICKS ARE ADDITIVE TO THE LOCK.
                # The lock exists to stop a WORKFLOW RE-RUN from silently
                # swapping picks users have already seen (2026-09-19 note
                # below). An override Andy set by hand is the opposite case:
                # a deliberate owner decision, made before the 12:00 ET
                # publish lock, and set_manual_pick.py's whole contract is
                # that such a write reaches BOTH cards.
                #
                # So manual picks are UNIONED IN rather than either side
                # being discarded: every already-published pick is kept
                # (nothing a user has seen disappears) AND the approved ones
                # appear. An auto-composed pick that is neither still cannot
                # displace a published one.
                _manual_new = [p for p in football_picks
                               if isinstance(p, dict) and p.get('manual')
                               and p.get('game_id') not in _old_ids]
                if _manual_new:
                    # Stamp the published set so the item cap below cannot
                    # evict it either — a pick a user has already seen must
                    # survive both the lock AND the cap.
                    for _p in _locked_fb:
                        _p['_published'] = True
                    football_picks = _locked_fb + _manual_new
                    print(f"  🔓 football lock: kept {len(_locked_fb)} published "
                          f"pick(s) + added {len(_manual_new)} Andy-approved "
                          f"override(s) → {len(football_picks)}")
                else:
                    # ══ A RECORDED SOURCE FLIP IS AN OWNER DECISION ══
                    # The lock exists to stop a WORKFLOW RE-RUN swapping picks
                    # users have seen. A pick carrying _flipped_from is the
                    # other case the block above already carves out for manual
                    # picks: deliberate, recorded, made before the 12:00 ET
                    # lock. On 10-24 the lock reused BYU -7.5 / Iowa -7.5 /
                    # Indiana -7.5 while the badge and Jerry's read on those
                    # same games argued UCF +7.5 / Minnesota +7.5 / Michigan
                    # +7.5 -- the card contradicting its own game detail.
                    #
                    # It cannot be UNIONED like a manual pick on a new game:
                    # a flip is the SAME game_id on the opposite side, so
                    # keeping both would put two opposing picks for one game
                    # on one card. It REPLACES, per game_id.
                    #
                    # The already-published receipt stays frozen on the
                    # original side and grades there, so the record scores our
                    # worse side -- the same accepted direction as the source
                    # flip. Never the reverse.
                    _flip_by_gid = {
                        p.get('game_id'): p for p in football_picks
                        if isinstance(p, dict)
                        and isinstance(p.get('flipped_from'), (dict, str))
                        and p.get('flipped_from')}
                    _merged, _replaced = [], []
                    for _p in _locked_fb:
                        _f = _flip_by_gid.get(_p.get('game_id'))
                        if _f is not None and (str(_f.get('side') or '').upper()
                                               != str(_p.get('side') or '').upper()):
                            _f = dict(_f)
                            _f['_published'] = True
                            _merged.append(_f)
                            _replaced.append(f"{_p.get('label')} -> "
                                             f"{_f.get('label')}")
                        else:
                            _merged.append(_p)
                    if _replaced:
                        print(f"  🔓 football lock: {len(_replaced)} published "
                              f"pick(s) REPLACED by a recorded source flip "
                              f"(receipt stays on the original side):")
                        for _r in _replaced:
                            print(f"       {_r}")
                    elif _new_ids != _old_ids:
                        print(f"  🔒 football LOCKED — reusing {len(_locked_fb)} published "
                              f"pick(s); fresh compose wanted {len(_new_ids)} "
                              f"({len(_new_ids ^ _old_ids)} would have changed)")
                    # ══ 2026-10-30 · THE LOCK PROTECTS THE BET, NOT A GAP ══
                    # A reused pick comes back as the WHOLE published
                    # payload, and today's published payload predates the
                    # price fix -- so Detroit Pistons -8.5 came back with
                    # odds=null and receipt_invariants refused it, meaning
                    # the lock's protection deleted the pick from the
                    # record instead of preserving it.
                    #
                    # The lock exists so a published SIDE/LINE/TIER cannot
                    # change under a user. A missing PRICE is not part of
                    # that promise: filling it does not alter the bet, and
                    # leaving it empty makes the play ungradeable. So
                    # metadata-only fields are backfilled from the fresh
                    # compose while every field the lock actually guards is
                    # left exactly as published.
                    _FILLABLE = ('odds', 'line', 'game', 'player_team',
                                 'sub', 'conviction')
                    # Keyed on EVERY fresh pick, not just flipped ones.
                    # _flip_by_gid holds only picks carrying a flipped_from
                    # value, and Detroit Pistons -8.5 has none -- so the
                    # first version of this backfill looked up an empty dict
                    # and the stale locked copy won silently, with its price
                    # still missing. The lookup has to cover the whole fresh
                    # compose.
                    _fresh_by_gid = {str(_x.get('game_id')): _x
                                     for _x in football_picks
                                     if isinstance(_x, dict) and _x.get('game_id')}
                    _filled = 0
                    for _p in _merged:
                        _f2 = _fresh_by_gid.get(str(_p.get('game_id')))
                        if not _f2:
                            continue
                        for _k in _FILLABLE:
                            if _p.get(_k) is None and _f2.get(_k) is not None:
                                _p[_k] = _f2[_k]
                                _filled += 1
                    if _filled:
                        print(f"  ↻ football lock: backfilled {_filled} "
                              f"missing metadata field(s) from the fresh "
                              f"compose (side/line/tier untouched)")
                    football_picks = _merged
    except Exception as _e:
        print(f"  ⚠ football lock check failed ({_e}) — composing fresh")
    # Cap at 5 (multi-sport peak day maximum). Rank by conviction already
    # applied in fetch_football_picks.
    #
    # 2026-10-11: the cap is AUTO-COMPOSITION discipline — it stops the
    # engine filling a card with its own marginal picks. It is not a limit
    # on what Andy may choose. A hand-approved pick silently falling off the
    # bottom of a [:5] slice is the worst outcome: he is told it is on the
    # card and it is not. So manual overrides are kept first and the engine's
    # own picks fill whatever room is left, 5 minimum.
    # Protected = Andy-approved OR already published today. Neither may be
    # trimmed; only genuinely-new engine picks compete for what is left.
    _fb_keep = [p for p in football_picks
                if p.get('manual') or p.get('_published')]
    _fb_auto = [p for p in football_picks
                if not (p.get('manual') or p.get('_published'))]
    _fb_cap = max(5, len(_fb_keep))
    football_picks = (_fb_keep + _fb_auto)[:_fb_cap]
    # ══ 2026-11-07 · RANK ACROSS SPORTS ON THE SCALED AXIS ═════════════
    # ANDY: "having a shit ton of 55 just smells like something is broken
    # somewhere" — and "wire conviction scale".
    #
    # This pool is cross-sport (every in-season sport with a ctx table since
    # 2026-09-21), and it was ranked on RAW conviction. Raw conviction is not
    # comparable between sports: the ensemble formula is sport-blind
    # (50 + min(score*10,30) + min(margin*20,15)) while the score it reads
    # is not. Measured over the last 14 days, median score by sport:
    #
    #     NCAAF 0.630   NFL 0.150   NHL 0.130   NBA 0.080   NCAAB 0.070
    #
    # so NCAAF clears 60 routinely and NBA/NHL/NCAAB pile up at 51-55. A raw
    # sort therefore hands every slot to whichever sport happens to use the
    # biggest numbers, which is exactly what conviction_scale was written for
    # and what jerry_anchor_potd already uses (_cs.rank_key).
    #
    # HONEST A/B, run before shipping this. Tonight's 101 candidates, top 8
    # by raw vs top 8 by scaled: IDENTICAL, 8 NCAAF either way, because
    # NCAAF's best scales to 82.9 and the next sport's best is NBA at 74.3.
    # So this is a NO-OP on tonight's card and it does not, by itself,
    # diversify anything. It is shipped because it is the correct comparison
    # and it matters on a night NCAAF is thin — not because it fixed the
    # mix.
    #
    # What the scale DOES reveal, per sport best raw -> scaled tonight:
    #     NCAAF 79.0 -> 82.9     NBA 55.0 -> 74.3
    #     NCAAB 55.0 -> 50.0     NHL 55.0 -> 46.6
    # NBA's 55 is genuinely exceptional FOR NBA; NHL's 55 is mediocre for
    # NHL. The raw sort could not tell those apart.
    #
    # The real lever on an all-one-sport card is a per-sport slot cap, which
    # is a product decision (is concentrating correct when one sport holds
    # the 8 best plays?) and is deliberately NOT taken here.
    #
    # Falls back to raw conviction when a sport has no calibrated span, so a
    # sport we have not measured is no worse off than before.
    # ══ AND AN UNMEASURED SPORT MUST NOT WIN ON THE SCALED AXIS ════════
    # Correcting NCAAB's span (it was invented on n=0 and every anchor sat
    # above its real maximum) makes its best pick scale from 50.0 to ~87,
    # which would put NCAAB at the TOP of this card. On an engine with:
    #
    #     0  VALIDATED signals
    #     40 of 42 weighted signals under n=30  (95.2%)
    #     51 of 66 enabled signals have never fired  (77%)
    #     102 graded receipts
    #     137 of 278 reads sitting at conviction 0
    #
    # that is laundering a thin pick into a top slot, which is exactly
    # feedback_unmeasured_signal_must_not_outweigh_measured. A correct
    # RANKING of a sport that has measured nothing is still a ranking of
    # nothing.
    #
    # So the scaled axis is used only where the sport has at least one
    # VALIDATED signal behind it; everything else ranks on raw conviction,
    # which is where it was yesterday. Counted today from signal_registry:
    #     MLB 27 · NFL 19 · NCAAF 12 · NHL 9 · NBA 6 · NCAAB 0 · UFC 0
    # so NCAAB and UFC fall back, and this promotes nothing that cannot be
    # measured. Re-check it as those counts move - it is a floor, not a
    # verdict on either sport.
    _SCALED_RANK_MIN_VALIDATED = 1
    _VALIDATED_BY_SPORT = {'MLB': 27, 'NFL': 19, 'NCAAF': 12,
                           'NHL': 9, 'NBA': 6, 'NCAAB': 0, 'UFC': 0}

    try:
        import conviction_scale as _cs_rank

        def _rank_conv(p):
            _c = p.get('conviction')
            if _c is None:
                return 0.0
            _sp = str(p.get('sport') or '').upper()
            if (_VALIDATED_BY_SPORT.get(_sp, 0)
                    < _SCALED_RANK_MIN_VALIDATED):
                return float(_c)          # unmeasured: rank where it was
            _sc = _cs_rank.scaled(_sp, _c)
            return float(_sc) if _sc is not None else float(_c)
    except Exception as _e:                                    # noqa: BLE001
        print(f'  conviction_scale unavailable ({_e}) - ranking on raw')

        def _rank_conv(p):
            return float(p.get('conviction') or 0)

    football_picks.sort(key=lambda p: -_rank_conv(p))
    # Stamped so the card payload records WHICH axis ordered it, and a later
    # audit can tell a scaled ranking from a raw one without guessing.
    for _p in football_picks:
        if isinstance(_p, dict):
            _sp = str(_p.get('sport') or '').upper()
            _p['_rank_axis'] = (
                'conviction_scale.scaled'
                if _VALIDATED_BY_SPORT.get(_sp, 0) >= _SCALED_RANK_MIN_VALIDATED
                else 'raw (sport has no validated signal)')
            _p['_rank_value'] = round(_rank_conv(_p), 1)

    # ══ 2026-10-30 · THE TWO SECTIONS COULD CONTRADICT EACH OTHER ══════
    # curate_top_8 runs BEFORE football_picks exists, so the fade guard
    # inside it cannot see the game-side picks. Tonight that let Brooklyn
    # Nets +7.5 (fade, top_8) sit beside Detroit Pistons -8.5 (game side,
    # football_picks) -- both sides of one game, both published as PLAYS,
    # on one card. This is R57's two-section split doing real damage rather
    # than just understating a denominator, and it is the same defect
    # check_cross_surface_opposite_sides flags across surfaces.
    # Resolved here, where both lists finally exist, and the GAME-SIDE pick
    # wins: it carries the engine's tier and conviction, while the fade is
    # `tracking` evidence on NBA.
    # ══ 2026-10-30 · THE LOCK REINSTATED A REFUSED PICK ════════════════
    # The coherence gate in fetch_football_picks refused Houston Rockets
    # -6.5, and the card published it anyway at STRONG with odds=null,
    # because the football LOCK reuses the previously published picks:
    #     "football LOCKED — reusing 2 published pick(s); fresh compose
    #      wanted 1"
    # The lock exists to stop picks CHURNING mid-day, which is right. It
    # must not protect a pick that contradicts our own number, and a
    # reused pick also carries the OLD payload, which is where the null
    # price came from. So the gate runs again HERE, after every merge
    # (fresh, locked, manual) has settled -- the chokepoint all provenances
    # pass. Third place this check was needed, which is the lesson in
    # feedback_fix_every_writer_to_the_table.
    #
    # Needs projected_spread, which a card entry does not carry, so the
    # involved rows are re-fetched by game_id. One small query.
    if football_picks:
        try:
            from retier_from_sport_bars import coherence_ok as _coh2
            _by_sport: dict = {}
            for _p in football_picks:
                if _p.get('game_id'):
                    _by_sport.setdefault(str(_p.get('sport') or '').upper(),
                                         set()).add(str(_p['game_id']))
            _proj: dict = {}
            for _sp, _gids in _by_sport.items():
                _tbl = _CTX_TABLE.get(_sp)
                if not _tbl or not _gids:
                    continue
                _rows = sb_get(_tbl, {
                    'select': 'game_id,projected_spread',
                    'game_id': f'in.({",".join(sorted(_gids))})'}) or []
                for _r in _rows:
                    _proj[(_sp, str(_r.get('game_id')))] = _r
            _kept = []
            for _p in football_picks:
                _row = _proj.get((str(_p.get('sport') or '').upper(),
                                  str(_p.get('game_id'))))
                if _row is None:
                    _kept.append(_p)
                    continue
                _pp_like = {'type': _p.get('type'), 'side': _p.get('side'),
                            'line': _p.get('line')}
                _ok2, _why2 = _coh2(_p.get('sport'), _row, _pp_like)
                if _ok2:
                    _kept.append(_p)
                else:
                    print(f'  ⛔ card (post-lock): REFUSED '
                          f'{_p.get("label")!r} ({_p.get("tier")}) — {_why2}')
            if len(_kept) != len(football_picks):
                print(f'  ✓ post-lock coherence: {len(football_picks)} → '
                      f'{len(_kept)} football picks')
                football_picks = _kept
        except ImportError:
            print('  !! post-lock coherence gate unavailable')

    # == 2026-11-01 . THE POTD AND A FOOTBALL PICK ARE ONE BET ==
    # MIN +3.5 went out as the POTD (odds -120, no line) AND as an rl
    # football pick on the same game (line 3.0, odds -104): two live
    # receipts, two prices, one wager, and the name shown twice on one
    # card. public_receipt._bet_key cannot catch it -- the potd row
    # carries no game_id, and 'potd' vs 'rl' are different markets, so
    # both dedupe arms miss. Measured when found: 3 of 108 live POTDs
    # had a same-label sibling (1 WIN, 1 LOSS, plus today), so this is
    # rare rather than systemic -- and it is still one bet counted twice
    # on the surface the record is built from.
    #
    # The POTD already occupies rank 1 of top_8, so the game is on the
    # card either way; the duplicate adds nothing but a second count.
    # Keyed on (sport, game) because those are the only two fields both
    # shapes share -- the potd item has no game_id and its LABEL carries
    # the POTD's own line (+3.5) rather than the card's (+3).
    try:
        _potd_games = set()
        for _t in (top_8_curated or []):
            if str(_t.get('type') or '').upper() != 'POTD':
                continue
            if _t.get('game'):
                _potd_games.add((str(_t.get('sport') or '').upper(),
                                 str(_t.get('game'))))
        if _potd_games and football_picks:
            _keep_fb, _dropped_fb = [], []
            for _p in football_picks:
                _k = (str(_p.get('sport') or '').upper(), str(_p.get('game')))
                (_dropped_fb if _k in _potd_games else _keep_fb).append(_p)
            for _d in _dropped_fb:
                print(f'  = card: dropped football pick {_d.get("label")!r} '
                      f'- the POTD already holds {_d.get("game")} '
                      f'(one bet, one count)')
            if _dropped_fb:
                football_picks = _keep_fb
    except Exception as _e:                                    # noqa: BLE001
        print(f'  !! POTD/football dedupe skipped: {_e}')

    _fb_games = {str(p.get('game_id')) for p in football_picks
                 if p.get('game_id')}
    if _fb_games and top_8_curated:
        _before = len(top_8_curated)
        _dropped = [p for p in top_8_curated
                    if str(p.get('source_table') or '').startswith('jerry_cache.fade')
                    and str(p.get('game_id')) in _fb_games]
        if _dropped:
            top_8_curated = [p for p in top_8_curated if p not in _dropped]
            for _d in _dropped:
                print(f'  ⛔ card: dropped fade {_d.get("label")!r} — the '
                      f'game-side card already holds a play on game '
                      f'{_d.get("game_id")}')
            print(f'  ✓ cross-section contradiction check: {_before} → '
                  f'{len(top_8_curated)} top_8')
    if _fb_keep:
        print(f'  ✋ football cap {_fb_cap}: {len(_fb_keep)} protected '
              f'(approved/published) + {len(football_picks) - len(_fb_keep)} '
              f'engine pick(s)')
    if football_picks:
        print(f'  🏈 football picks appended: {len(football_picks)} '
              f'({sum(1 for p in football_picks if p["sport"]=="NFL")} NFL + '
              f'{sum(1 for p in football_picks if p["sport"]=="NCAAF")} NCAAF)')

    # 2026-09-02 UNIFIED TOP_PICKS (methodical refactor per user directive).
    # Merges MLB top_8 + football_picks into ONE ranked list. App can
    # render either the legacy top_8+football sections OR this unified
    # list (backwards compatible during rollout). Ranking rules:
    #   1. Conviction DESC (highest first)
    #   2. Sport-in-season priority tiebreak (football Sept-Jan, MLB Apr-Sep)
    #   3. Cap: 5 on multi-sport peak days (Sat/Sun), else 4
    # ══ 2026-10-31 · THE TWO GATES, BEFORE THE CAP IS EVEN SIZED ═════
    # R118 (ML juice ceiling) and R119 (one bet, one slot). Placed here,
    # ahead of _sports_present, for two reasons:
    #
    #   * the cap is sized from how many sports CONTRIBUTE. If the juice
    #     cap drops a sport's only card pick -- which is exactly what
    #     happened to NHL on 10-31, where 'Colorado Avalanche ML' at -385
    #     was the single NHL entry -- then sizing the cap first counts a
    #     sport that ends up contributing nothing.
    #   * a duplicate or an over-juiced ML removed AFTER the
    #     [:_unified_cap] slice has already consumed one of the eight
    #     slots, so the card ships short while a legitimate pick sits just
    #     outside the cap.
    #
    # top_8_curated is gated too, not only the unified list: it is emitted
    # as card['top_8'], it is what public_receipt.sweat_card_rows turns
    # into receipts, and RecapStrip builds the yesterday headline from its
    # summary. A gate on one of the two lists is not a gate
    # (feedback_fix_every_writer_to_the_table).
    # ── 2026-11-09 · conviction 0 / absent is a WITHDRAWAL, not a score ──
    # ensemble_scorer clamps max(45, min(97, ..)) so it CANNOT emit 0;
    # defensive_gates stamps 0 to mean "has not earned a stake". The client
    # renders it through `Number(conviction) || 55`, so a withdrawn pick is
    # subtitled "55% confidence"
    # (feedback_falsy_zero_invented_a_tier_and_a_confidence).
    def _withdrawn(_p):
        for _k in ('conviction', '_conviction'):
            _v = _p.get(_k)
            if _v is None:
                continue
            try:
                return float(_v) <= 0
            except (TypeError, ValueError):
                return True
        return True          # no conviction at all is not a stake either

    def _drop_withdrawn(_picks, _tag):
        _out = []
        for _p in _picks or []:
            if _withdrawn(_p):
                print(f'  ⛔ {_tag}REFUSED '
                      f'{_p.get("label") or _p.get("pick")!r} '
                      f'({_p.get("sport")} {_p.get("tier")}) — conviction '
                      f'{_p.get("conviction")!r}: the engine withdrew this '
                      f'pick (0 means no stake earned)')
                continue
            _out.append(_p)
        return _out

    top_8_curated = drop_overjuiced_ml(top_8_curated or [], 'top_8: ')
    top_8_curated = dedupe_one_bet_per_slot(top_8_curated, 'top_8: ')
    # top_8 is the DASHBOARD surface and the one public_receipt.
    # sweat_card_rows turns into receipts, so gating only the unified list
    # left `Over 43.5` (tier LEAN, conviction None) on the card after the
    # unified gate had already removed it.
    top_8_curated = _drop_withdrawn(top_8_curated, 'top_8: ')

    # ══ 2026-11-25 · AT MOST CARD_MAX_PROPS PROPS ON THE CURATED CARD ══
    # Applied HERE, after the 30d/60d/90d/off window loop has already
    # settled, and deliberately NOT inside curate_top_8. Capping during
    # curation drops the card under MIN_CARD_PICKS, which makes that loop
    # LOOSEN the prop suppression gates to backfill -- so a cap meant to
    # reduce prop exposure would pull in props the 30d gate had just
    # refused. A guard must not make the thing it guards against worse
    # ([[feedback_a_guards_blast_radius]]).
    #
    # Consequence, stated rather than hidden: on a thin slate the card gets
    # SHORTER rather than padded with props. 2026-11-24 goes to 5 slots
    # from 7, and the two it loses are prop slots that lost.
    #
    # It does NOT get cut off, though -- the cut props go on the bench and
    # CARD_FLOOR/CARD_FLOOR_WEAK decide whether any come back. See
    # apply_card_floor: a card that would otherwise fall under
    # CARD_FLOOR_WEAK takes the best benched prop rather than publish two
    # picks, and a card merely short of CARD_FLOOR refills from fade and
    # slot-9 overflow instead.
    if CARD_MAX_PROPS >= 0:
        _props_on = [p for p in (top_8_curated or [])
                     if str(p.get('type') or '').lower() == 'prop']
        if len(_props_on) > CARD_MAX_PROPS:
            _ranked = sorted(
                _props_on,
                key=lambda p: (_TIER_RANK_CARD.get(
                    str(p.get('tier') or '').upper(), 0),
                    float(p.get('conviction') or 0)), reverse=True)
            _keep = {id(p) for p in _ranked[:CARD_MAX_PROPS]}
            _cut = [p for p in _ranked[CARD_MAX_PROPS:]]
            top_8_curated = [p for p in top_8_curated
                             if str(p.get('type') or '').lower() != 'prop'
                             or id(p) in _keep]
            print(f'  🚫 top_8: prop cap {CARD_MAX_PROPS} — kept '
                  + ', '.join(repr(str(p.get('label'))) + f' (tier={p.get("tier")})'
                              for p in _ranked[:CARD_MAX_PROPS])
                  + ', dropped '
                  + ', '.join(repr(str(p.get('label'))) + f' (tier={p.get("tier")})'
                              for p in _cut))
            # The cut props go on the BENCH, not in the bin. They cleared
            # every gate; they lost a ranking contest to a better prop.
            # If the card is then under CARD_FLOOR the best of them comes
            # back, because -13.09% in a slot that would otherwise be
            # EMPTY is a different question from -13.09% taking a slot a
            # fade or a game-side pick wanted.
            _CARD_BENCH['prop'] = (
                [c for c in _cut]
                + [c for c in (_CARD_BENCH.get('prop') or [])
                   if id(c) not in {id(x) for x in _cut}])
            print(f'  ℹ top_8: {len(top_8_curated)} picks after the prop cap '
                  f'({len(_cut)} prop(s) benched for the floor)')

    # ══ 2026-11-25 · THE FLOOR: REFILL, DO NOT JUST CUT ══════════════════
    # Runs AFTER every cap and gate, so it can see the card the reader
    # would actually have got, and fills from the bench in measured-ROI
    # order. `validate` is the withdrawal gate, passed in rather than
    # re-implemented, so the floor cannot fill a slot that gate removes.
    top_8_curated = apply_card_floor(
        top_8_curated, CARD_FLOOR, _CARD_BENCH,
        validate=lambda _c: _drop_withdrawn(_c, 'top_8 floor: '),
        where='top_8: ', weak_floor=CARD_FLOOR_WEAK)
    # One more dedupe pass: the floor checks each candidate against the
    # card as it fills, but the belt costs nothing and this is the writer
    # that put one bet in two slots for 25 days.
    top_8_curated = dedupe_one_bet_per_slot(top_8_curated, 'top_8 post-floor: ')

    football_picks = drop_overjuiced_ml(football_picks, 'football: ')

    # Sport tag on each pick lets app render sport emoji + drive tap-to-detail.
    _weekday = datetime.now(timezone.utc).weekday()  # Mon=0..Sun=6
    _multi_sport_peak = _weekday in (5, 6) and bool(football_picks)  # Sat/Sun w/ football
    # 2026-09-21: cap was 4-5 because the card was MLB's top_8 PLUS a
    # small football appendix. As one merged list it is the whole card,
    # and a 4-pick card on a night with three sports in season is too
    # thin. Scale with how many sports actually contributed.
    _sports_present = len({str(p.get('sport') or 'MLB').upper()
                           for p in (top_8_curated or [])} |
                          {str(p.get('sport') or '').upper()
                           for p in football_picks})
    _unified_cap = 5 if _multi_sport_peak else 4
    if _sports_present >= 3:
        _unified_cap = 8
    elif _sports_present == 2:
        _unified_cap = max(_unified_cap, 6)
    # 2026-10-11: the unified list is what the app renders, so a protected
    # pick (Andy-approved, or already published today) being trimmed HERE
    # hides it just as effectively as dropping it from football_picks. Floor
    # the cap at every protected pick plus one slot, so the other sports'
    # best play still appears alongside them.
    _n_protected = sum(1 for p in football_picks
                       if p.get('manual') or p.get('_published'))
    if _n_protected:
        _unified_cap = max(_unified_cap, _n_protected + 1)
    _now_month = datetime.now(timezone.utc).month
    _football_priority = _now_month in (9, 10, 11, 12, 1)  # Sept-Jan (reported only)

    # 2026-09-21, second pass. The original ranking applied a month-based
    # football-vs-MLB priority weight as the PRIMARY sort key, ahead of
    # conviction. Because the weight segregated rather than tie-broke, one
    # sport swept every slot: on Saturday 09-20 the card's unified list was
    # 5 NFL picks and ZERO of the 8 MLB picks, including a conviction-100
    # Tigers ML. Inverting the weights would only have mirrored the bug.
    #
    # A single merged list has to rank on merit, and raw conviction is not
    # merit — see _cross_sport_calibration: the same number means different
    # things in different sports, and in MLB the 80+ band converts WORSE
    # than 70-80. Rank on measured hit rate per (sport, band) instead, so
    # picks compete on what they actually do. No sport is privileged and
    # none is excluded; a sport with no graded history yet (NHL/NBA before
    # their openers) ranks at the global base rate rather than at zero.
    _cal = _cross_sport_calibration()

    def _norm(p, default_sport='MLB'):
        """One shape for every pick, whatever surface it came from.

        The client should render a single list without knowing which
        pipeline produced a row. MLB picks arrive with icon/rank/result
        but no sport; football picks arrive with sport/game_id but no
        icon. Fill both sides here rather than in the app — the app was
        inferring sport by reverse-mapping the emoji, which breaks the
        moment two sports share an icon (NFL and NCAAF are both 🏈).
        """
        sport = str(p.get('sport') or default_sport).upper()
        conv = p.get('conviction')
        if conv is None:
            conv = p.get('sweat_score') or 0
        # Football picks come straight off {sport}_game_context.primary_play
        # and carry no source_table, so stamp their lineage here. It is the
        # calibration key AND the audit trail for a receipt, so leaving it
        # blank would silently pool them with everything else.
        st = p.get('source_table') or f'{sport.lower()}_game_context'
        out = {
            **p,
            'sport': sport,
            'source_table': st,
            'icon': p.get('icon') or _SPORT_ICON.get(sport, '•'),
            'conviction': conv,
            '_conviction': conv,
            '_calibrated': round(_calibrated_score(sport, conv, _cal, st), 4),
        }
        return out

    _unified_candidates = [_norm(p, 'MLB') for p in (top_8_curated or [])]
    _unified_candidates += [_norm(p) for p in football_picks]

    _unified_candidates.sort(
        key=lambda p: (-p.get('_calibrated', 0.0), -p.get('_conviction', 0))
    )
    # dedupe AFTER the sort so the survivor is the better-ranked copy where
    # tier ties, and before the cap so a duplicate never eats a slot
    _unified_candidates = dedupe_one_bet_per_slot(_unified_candidates,
                                                  'unified: ')
    unified_top_picks = _unified_candidates[:_unified_cap]

    # ══ 2026-11-04 · FLOOR FILL TO 4 ════════════════════════════════════
    # ANDY: "at least 4 plays on sweat card". Measured: the card hit 4+ on
    # 16 of the last 30 days, and tonight it composed ZERO on a 31-game
    # slate because nothing clears PRIME/STRONG — NBA 86% COVERAGE, NHL
    # 92%, NCAAB capped at STRONG and producing LEAN.
    #
    # Fill from _floor_pool, which already survived every other gate, in
    # calibrated order. Each filled pick KEEPS its real tier and is stamped
    # `_floor_fill`, so the card never calls a LEAN a STRONG and the record
    # can separate earned picks from filled ones when we grade this.
    #
    # Deliberately NOT a tier downgrade of the gate itself: a pick that
    # earns STRONG should still outrank a filled one, and when the slate
    # does produce 4 qualifiers the pool is never touched.
    # ══ 2026-11-04 · THE FLOOR MUST NOT FILL FROM A MEASURED-LOSING CELL ══
    # ANDY, seeing all four NBA favourites on the card drift against us:
    # "if we dont like the card we need to fucking fix it".
    #
    # He was right, and the floor fill added this morning is what put them
    # there. It pulls "below-tier picks that survived every other gate" in
    # calibrated order — but no gate it passes through has ever asked
    # whether that KIND of pick wins. Graded, our own published NBA spread
    # picks:
    #
    #     all NBA spread picks        45.76%  n=59
    #       picked the favourite      49.02%  n=51
    #       tier COVERAGE             45.83%  n=48
    #       tier STRONG               45.45%  n=11
    #     COVERAGE + favourite        50.00%  n=40   <- tonight's exact shape
    #
    # Nothing clears the 52.38% breakeven, and an independent read of the
    # same question (the model-favoured ATS side) agrees at 48.11% n=106,
    # degrading to 41.94% n=31 at 5+ points of edge. Two different routes to
    # the same answer.
    #
    # So the floor is a FLOOR, not a licence: a slot filled from a cell we
    # have measured below breakeven is worse than a short card, exactly as
    # the -200 ML and unpriced rules already say. Scoped to what is actually
    # measured — NBA sides. NHL is NOT vetoed here because I have not graded
    # it the same way, and an unmeasured cell must not inherit a measured
    # one's verdict.
    # ══ 2026-11-19 · NCAAB ML ADDED, ON THE MEASUREMENT THIS ASKED FOR ════
    # The note above says the veto is "scoped to what is actually measured"
    # and that an unmeasured cell must not inherit a measured one's verdict.
    # That names its own extension condition, and NCAAB ML now meets it.
    #
    # On 11-19 the floor put Oregon ML -130 and New Mexico St. ML -128 at
    # ranks 3 and 4 of a 4-pick card. Measured on 399 graded NCAAB favourite
    # MLs carrying OUR OWN post-fix projection (projected_spread holds two
    # models -- /3 before 11-06, *0.97 after -- so pre-11-06 rows are
    # excluded; feedback_a_derived_column_can_hold_two_models), each at its
    # own close:
    #
    #     band          n    hit     breakeven    ROI
    #     -300..-200   42   81.0%      71.6%    +13.11%
    #     -200..-150   51   58.8%      63.5%     -7.71%
    #     -150..-100   58   50.0%      56.8%    -12.23%   <- both of today's
    #
    # -300..-200 reads positive but the 4,981-row baseline behind
    # NCAAB_ML_TIER_CAP puts that span at +0.01% on n=891, so +13% on n=42 is
    # noise around a measured zero, not a licence. Splitting on our own
    # disagreement with the market gives no monotone separation, and the
    # direction-only control is -5.62% even on the favourites we actively
    # like -- so there is no sub-cell to carve out as live.
    #
    # ANDY approved the veto on 11-19, having pushed back the same day on
    # anything resembling abandoning the market. This is not that: the market
    # keeps its reads, its cap and its record. What it loses is the right to
    # fill a CARD SLOT from a cell we have measured below breakeven, which is
    # the rule this dict already enforces for NBA sides.
    #
    # NCAAB ml is capped at COVERAGE by MAX_TIER_BY_SPORT_MARKET, so the
    # floor is its only route onto the card; vetoing it here takes NCAAB ML
    # off the Sweat Card until the cell measures differently. Today that
    # leaves a 2-pick card, which is what the note above prefers outright:
    # "a slot filled from a cell we have measured below breakeven is worse
    # than a short card."
    _MEASURED_LOSING_FILL = {
        # (sport, market): (hit_pct, n, note)
        ('NBA', 'rl'):     (45.76, 59, 'our graded NBA spread picks'),
        ('NBA', 'spread'): (45.76, 59, 'our graded NBA spread picks'),
        ('NCAAB', 'ml'):   (50.00, 58, 'our graded NCAAB favourite ML '
                                       '-150..-100, -12.23% ROI'),
    }

    def _measured_loser(c):
        k = (str(c.get('sport') or '').upper(),
             str(c.get('type') or c.get('market') or '').lower())
        return _MEASURED_LOSING_FILL.get(k)

    _FLOOR = 4
    if len(unified_top_picks) < _FLOOR:
        # Replace what the veto removes rather than just shrinking the card.
        # The NBA prop rule below is the one NBA cell measured POSITIVE, so
        # the floor can still be met without reaching into a losing one.
        _floor_pool = list(_floor_pool or []) + fetch_nba_prop_floor(today)
    if len(unified_top_picks) < _FLOOR and _floor_pool:
        _have = {(str(p.get('sport') or '').upper(), str(p.get('game_id')))
                 for p in unified_top_picks}
        _cands = [_norm(p) for p in _floor_pool
                  if (str(p.get('sport') or '').upper(),
                      str(p.get('game_id'))) not in _have]
        # 2026-11-09: filter the POOL, not just the result. The withdrawal
        # gate runs after this fill, so an unfiltered pool spends a slot on
        # a conviction-0 pick that is then removed -- the card came back at
        # 2 of a floor of 4 having "filled" with `Over 43.5`, which the gate
        # immediately refused. A fill that can be undone downstream is not
        # a fill (feedback_gate_the_stored_row_not_the_inflight_row).
        _cands = _drop_withdrawn(_cands, 'floor pool: ')
        # ── two documented disciplines the floor must still respect ──
        # The first fill produced 'Florida Panthers ML @ -250' and
        # 'New Orleans Pelicans ATS' with odds=None. Neither is acceptable
        # just because the card is short:
        #
        #  * -200+ MONEYLINE is a named trap in CLAUDE.md, and a -250 ML
        #    needs 71.4% to break even. Filling a slot with one is worse
        #    than leaving the slot empty.
        #  * A pick with NO PRICE cannot be graded for ROI at all. Tonight's
        #    other work was cleaning up 113 priceless POTD receipts; the
        #    floor must not manufacture more. Priced candidates are
        #    preferred outright, and an unpriced one is used only if nothing
        #    priced is left.
        def _ml_trap(c):
            if str(c.get('type') or '').lower() != 'ml':
                return False
            try:
                return float(c.get('odds')) <= -200
            except (TypeError, ValueError):
                return False      # unknown price on an ML: not the trap test

        def _priced(c):
            try:
                return abs(float(c.get('odds'))) >= 100
            except (TypeError, ValueError):
                return False

        # ══ 2026-11-05 · THE FLOOR PUBLISHED ITS OWN NEGATIVE EDGE ══
        # Tonight's card led with 'Utah Mammoth ML @ -125' subtitled
        # "0% vs 55% implied — -54.5pp edge", and ranked 'Boston Bruins
        # ML' second at -51.9pp. Three of four published picks stated a
        # NEGATIVE edge in the very string shown under them.
        #
        # The floor already refuses a -200 ML, an unpriced pick and a
        # measured-losing NBA spread — but nothing read the SIGN of the
        # number it was about to print. A pick whose own rationale says
        # it is -EV is worse than an empty slot, which is the same
        # argument the -200 ML comment above makes.
        #
        # Parsed from `sub` on purpose: that is the string the user
        # reads, so refusing on it can never disagree with what is
        # displayed. The positive-edge test already existed in this file
        # (_edge_ok, `float(_edge) > 0`) scoped `if 'NFL' in _CSB`;
        # nothing about an edge sign is NFL-specific
        # (feedback_universal_vs_sport_specific). An ABSENT edge does
        # not block — no number is not evidence of a bad one
        # (feedback_column_presence_is_not_contamination).
        _EDGE_RE = re.compile(r'([+-]?\d+(?:\.\d+)?)\s*pp\s+edge', re.I)

        def _stated_edge(c):
            m = _EDGE_RE.search(str(c.get('sub') or ''))
            if not m:
                return None
            try:
                return float(m.group(1))
            except ValueError:
                return None

        _neg = [c for c in _cands
                if (_stated_edge(c) is not None and _stated_edge(c) < 0)]
        _cands = [c for c in _cands
                  if not (_stated_edge(c) is not None and _stated_edge(c) < 0)]
        for _n in _neg:
            print(f'  = floor: refused {str(_n.get("label"))[:34]!r} — its own '
                  f'subtitle states a {_stated_edge(_n):+.1f}pp edge; an empty '
                  f'slot beats publishing a negative one')

        _trapped = [c for c in _cands if _ml_trap(c)]
        _cands = [c for c in _cands if not _ml_trap(c)]
        for _t in _trapped:
            print(f'  = floor: refused {str(_t.get("label"))[:34]!r} '
                  f'@ {_t.get("odds")} — -200+ ML is a documented trap')
        _vetoed = [c for c in _cands if _measured_loser(c)]
        _cands = [c for c in _cands if not _measured_loser(c)]
        for _v in _vetoed:
            _hit, _n, _why = _measured_loser(_v)
            # 2026-11-19: this said "under the 52.38% breakeven" for every
            # cell. 52.38% is the -110 SPREAD breakeven; a moneyline's is its
            # own price (the NCAAB cell added today needs 56.8%), so on an ML
            # the line stated a true hit rate against the wrong bar -- two
            # numbers printed as a pair that are not the same measure
            # (feedback_a_pair_needs_same_measure_and_scale). The note now
            # carries its own comparison and the breakeven is only named
            # where it is the right one.
            _bar = (' under the 52.38% breakeven'
                    if str(_v.get('type') or
                           _v.get('market') or '').lower() != 'ml' else '')
            # 2026-11-20: the suffix is built BEFORE the f-string, not inside
            # it. The previous version put `_bar or " measured below "
            # "breakeven at its own price"` directly in the replacement
            # field, spanning two lines with same-type nested quotes. PEP 701
            # allows that from Python 3.12; this repo's CI pins 3.11, where it
            # is a hard SyntaxError at import. My local interpreter is 3.14, so
            # the file compiled clean on my machine and could not be parsed on
            # the runner -- generate_sweat_card AND refresh_yesterday_recap
            # (which imports it) died in 0s on every daily_card run from
            # b5417ad5 until this fix. Keep f-string replacement fields on one
            # line and free of nested same-type quotes.
            _why_tail = _bar or (' measured below breakeven at its own price')
            print(f'  = floor: refused {str(_v.get("label"))[:34]!r} — '
                  f'{_why} run {_hit}% on n={_n},{_why_tail}')
        # priced first, then unpriced, each block in calibrated order
        _cands.sort(key=lambda p: (not _priced(p),
                                   -p.get('_calibrated', 0.0),
                                   -p.get('_conviction', 0)))
        _cands = dedupe_one_bet_per_slot(_cands, 'floor: ')
        # ══ 2026-11-06 · A FLOOR EXTENDS A CARD; IT MUST NOT INVENT ONE ══
        # Graded tonight, every floor-filled slot since the fill shipped on
        # 11-04: **7 slots, 0 graded**. There is no record defending it, and
        # on 11-05 it published FOUR picks on a night when ZERO qualified --
        # three of them NCAAB, the one sport whose results do not resolve at
        # all (R166), so those three can never be graded either. A card that
        # is 100% fill is not a short card dressed up; it is a card with no
        # opinion in it, and the subtitle still says "top plays".
        #
        # The qualifying slots are not carrying it either: matched back to
        # receipts over 10-01..11-05 they run 75-61 for -6.36% ROI on
        # n=136. So the fill is not topping up a winner.
        #
        # The rule: the floor may add AT MOST as many picks as actually
        # qualified. 2 earned -> up to 4 total, which still meets Andy's
        # 4-pick target on a normal night; 1 earned -> 2; **0 earned -> 0**.
        # That keeps the floor doing the job it was asked to do (reach 4
        # when the slate nearly gets there) and stops it doing the job
        # nobody asked for (manufacture a slate out of nothing).
        #
        # Deliberately NOT a tier change and NOT a new gate on the
        # candidates -- every existing veto above still runs first. This
        # only bounds HOW MANY may come through
        # ([[feedback_tier_demotion_needs_stake_boundary]]: a discipline
        # needs a boundary, not just a preference).
        _earned = len(unified_top_picks)
        # ══ 2026-12-04 · THE CAP WAS DEGENERATE AT ZERO ═════════════════
        # `min(_FLOOR - _earned, _earned)` says the floor may add at most as
        # many picks as the card already earned. That is the right rule for
        # 1, 2 or 3 earned picks -- it stops a card of pure fill. At _earned
        # == 0 it evaluates to min(4, 0) = 0 and disables the floor
        # ENTIRELY, so a card that qualifies nothing ships with NOTHING.
        #
        # That happened on 12-03: MLB is out of season so top_8_curated was
        # empty, no football pick qualified, the Dawg was None, _earned was
        # 0, and a FORTY-GAME slate published a card with zero picks.
        # publish_lock recorded no sweat_card publish all day and the next
        # morning's recap correctly reported 0 wins / 0 losses / 0 resolved
        # -- the record simply lost the night. An empty card is not the
        # honest outcome the comment below describes; it is no outcome.
        #
        # So the cap now falls back to the weak-rung limit when nothing was
        # earned. CARD_FLOOR_WEAK is already the documented line between
        # RESCUING a card and PADDING one, and every veto above this point
        # still runs first -- including _MEASURED_LOSING_FILL, which keeps
        # the rescue out of the cells measured negative. Behaviour at
        # _earned >= 1 is unchanged: 1 -> 2, 2 -> 4, 3 -> 4 exactly as
        # before.
        _cap = _earned if _earned else CARD_FLOOR_WEAK
        _need = max(0, min(_FLOOR - _earned, _cap))
        if _need <= 0:
            print(f'  = floor: {_earned} qualifying pick(s), so the floor '
                  f'may add at most {max(0, _earned)} — publishing the '
                  f'{_earned} we earned rather than filling to {_FLOOR}. '
                  f'A card of pure fill has no opinion in it.')
        elif not _earned:
            print(f'  🪑 floor: NOTHING qualified tonight, so the floor may '
                  f'rescue up to {_need} slot(s) (the weak-rung limit) '
                  f'rather than ship an empty card. Every veto above still '
                  f'applies, so a measured-losing cell cannot fill one.')
        # == 2026-11-11 . THE FLOOR FILL RE-ADDED THE POTD ==
        # `_have` is keyed on (sport, game_id) and the POTD slot carries
        # game_id = NULL -- its source is daily_best_bet_history, which
        # records the matchup and not the id. So the POTD's key is
        # ('NBA', 'None'), the candidate's is ('NBA', '401909970'), they
        # never collide, and the fill put the Play of the Day on the card a
        # second time as a plain ml row:
        #
        #     POTD  Denver Nuggets ML (Jerry 54/100)  conv=54  -170
        #     ml    Denver Nuggets ML                 conv=54  -170
        #
        # One play, two slots, on the list the app renders -- and two
        # entries in the record when it grades. Exactly yesterday's doubled
        # Dawg label in a different place: an anchor row's identity is thin,
        # so anything matching on it has to match on more than one field
        # (feedback_a_display_label_became_an_identity_key).
        #
        # add()'s own _play_signature would have caught this -- it strips
        # " lean", "(jerry 54/100)" and any trailing "(...)" so the two
        # labels normalise to the same string -- but the floor fill appends
        # straight to unified_top_picks and never passes through add().
        # So the label test is applied here too, on top of the id key
        # rather than instead of it: an id match is still the stronger
        # signal where an id exists.
        import re as _re_floor

        def _floor_norm(lbl):
            t = str(lbl or '').strip().lower().replace(' lean', '').strip()
            t = _re_floor.sub(r'\s*\(jerry\s+\d+/\d+\)\s*$', '', t).strip()
            t = _re_floor.sub(r'\s*\([^)]*\)\s*$', '', t).strip()
            return t

        _have_labels = {_floor_norm(_p.get('label') or _p.get('pick'))
                        for _p in unified_top_picks}
        _have_labels.discard('')
        _added = []
        for _c in _cands:
            if len(_added) >= _need:
                break
            _k = (str(_c.get('sport') or '').upper(), str(_c.get('game_id')))
            if _k in _have:
                continue
            _lbl = _floor_norm(_c.get('label') or _c.get('pick'))
            if _lbl and _lbl in _have_labels:
                print(f'  = floor: skipped {str(_c.get("label"))[:34]!r} — '
                      f'already on the card (matched on label; the anchor '
                      f'slot carries no game_id)')
                continue
            _have.add(_k)
            _have_labels.add(_lbl)
            _c['_floor_fill'] = True
            if not _priced(_c):
                _c['_floor_fill_unpriced'] = True
                print(f'  ⚠ floor: filling with an UNPRICED pick '
                      f'{str(_c.get("label"))[:34]!r} — it cannot be graded '
                      f'for ROI until a price lands')
            _added.append(_c)
        if _added:
            unified_top_picks = unified_top_picks + _added
            print(f'  ⬆ floor fill: card had {len(unified_top_picks) - len(_added)} '
                  f'qualifying pick(s), added {len(_added)} below-tier to reach '
                  f'{_FLOOR} (pool had {len(_floor_pool)})')
            for _c in _added:
                print(f'      + {_c.get("sport")} {_c.get("tier")} '
                      f'{str(_c.get("label"))[:40]} conv={_c.get("conviction")}')
        else:
            print(f'  ⚠ floor fill found no eligible candidate; card stays at '
                  f'{len(unified_top_picks)} (pool {len(_floor_pool)})')
    elif len(unified_top_picks) < _FLOOR:
        print(f'  ⚠ card below the {_FLOOR} floor at {len(unified_top_picks)} '
              f'and the below-tier pool is EMPTY — nothing on the slate passed '
              f'the other gates either')
    # ══ 2026-11-09 · THE WITHDRAWAL GATE BELONGED AT THIS CHOKEPOINT ════
    # The conviction-0 refusal added 11-08 sits in the per-sport
    # primary_play loop. It refused 7 NCAAB picks this morning and still
    # let `Over 43.5` onto the card at tier=LEAN, conviction 0 -- because
    # that one arrived through the FADE path, which never passes that loop.
    # publish_lock caught it ("tier=LEAN but conviction=None") and left it
    # published anyway.
    #
    # conviction 0 is a WITHDRAWAL, not a low score: ensemble_scorer clamps
    # max(45, min(97, ..)) so it CANNOT emit 0, and defensive_gates stamps 0
    # to mean "has not earned a stake". The client then renders it through
    # `Number(conviction) || 55` and a withdrawn pick is subtitled
    # "55% confidence" (feedback_falsy_zero_invented_a_tier_and_a_confidence).
    #
    # Filtering HERE, after floor fill, is the one point every entry path
    # passes -- per-sport composition, football, fade and the below-tier
    # floor pool alike (feedback_guard_belongs_at_the_chokepoint).
    unified_top_picks = _drop_withdrawn(unified_top_picks,
                                        'card (final chokepoint): ')

    # Re-rank 1..N. Both source lists carry their own `rank` (MLB's is its
    # position in top_8; football has none at all), so without this the
    # merged card showed duplicate and missing numbers.
    for _i, _p in enumerate(unified_top_picks, 1):
        _p['rank'] = _i
    # ══ 2026-11-04 · SAY SO WHEN THE BOOK NO LONGER OFFERS OUR NUMBER ════
    # The Sharp has carried a line_moved stamp since 10-03 ("showing a
    # number the book no longer offers is equally wrong"); the Sweat Card
    # never got one, so a stale line reached the dashboard silently.
    #
    # Measured today: 3 of 8 NBA rl reads hold open_spread rather than
    # close_spread, and one of them is the POTD - published 'Houston
    # Rockets ATS -9.5' while 11 books post -7.5. The read was GENERATED
    # 2026-11-03T23:09 and PRICED 2026-11-04T12:27, so price_picks
    # refreshed the price against a line it never re-checked: the pair is
    # two different moments.
    #
    # The line is NOT rewritten. The edge was computed at pick_line and
    # moving it would publish a bet we never evaluated - same rule The
    # Sharp follows. This reports the drift and stamps it for the render.
    # Compared against line_history, NOT ctx.close_spread. ctx is a single
    # snapshot that goes stale between refreshes - today it was written
    # 2026-11-03T23:08 and reported OKC's drift in the WRONG DIRECTION
    # (ctx -1.5 vs 11 books at -3.5). line_history carries per-book quotes
    # captured minutes ago, so the median across books is the number a
    # bettor can actually get.
    def _mkt_now_map(_sports):
        _out = {}
        for _sp in _sports:
            _rows = sb_get('line_history', {
                'select': 'matchup,market,book,side,line,captured_at,'
                          'commence_time',
                'sport': f'eq.{_sp}', 'market': 'eq.spread',
                'order': 'captured_at.desc', 'limit': '1000'}) or []
            _best = {}
            for _x in _rows:
                _ct = str(_x.get('commence_time') or '')
                if not _ct.startswith((today, _tomorrow_et)):
                    continue
                _mu = str(_x.get('matchup') or '')
                if ' @ ' not in _mu:
                    continue
                _a, _h = [t.strip().lower() for t in _mu.split(' @ ', 1)]
                _k = (_sp, _a, _h, str(_x.get('side') or '').lower(),
                      str(_x.get('book') or ''))
                if (_k not in _best
                        or str(_x.get('captured_at')) > str(_best[_k][0])):
                    _best[_k] = (_x.get('captured_at'), _x.get('line'))
            _agg = {}
            for (_s2, _a, _h, _sd, _bk), (_ts, _ln) in _best.items():
                if _ln is None:
                    continue
                _agg.setdefault((_s2, _a, _h, _sd), []).append(float(_ln))
            for _k, _v in _agg.items():
                if len(_v) < 2:        # a lone book is not a market
                    continue
                _v = sorted(_v)
                _n = len(_v)
                _out[_k] = (_v[_n // 2] if _n % 2
                            else (_v[_n // 2 - 1] + _v[_n // 2]) / 2.0,
                            _n)
        return _out

    _tomorrow_et = (datetime.fromisoformat(today).date()
                    + timedelta(days=1)).isoformat()
    _sports_on_card = {str(_p.get('sport')) for _p in unified_top_picks
                       if _p.get('line') is not None}
    _mkt = _mkt_now_map([_s for _s in _sports_on_card if _s])         if _sports_on_card else {}
    _drift = []
    for _p in unified_top_picks:
        try:
            _pl = _p.get('line')
            _game = str(_p.get('game') or _p.get('matchup') or '')
            if _pl is None or ' @ ' not in _game:
                continue
            _sd = str(_p.get('side') or '').upper()
            _sd = ('home' if _sd.startswith('HOME')
                   else 'away' if _sd.startswith('AWAY') else None)
            if not _sd:
                continue
            _a, _h = [t.strip().lower() for t in _game.split(' @ ', 1)]
            _q = _mkt.get((str(_p.get('sport')), _a, _h, _sd))
            if not _q:
                continue
            _mkt_line, _books = _q
            if abs(abs(float(_mkt_line)) - abs(float(_pl))) >= 0.5:
                _p['line_moved'] = {'pick_line': float(_pl),
                                    'market_now': float(_mkt_line),
                                    'books': _books}
                _drift.append((_p.get('label') or _p.get('pick'),
                               float(_pl), float(_mkt_line), _books))
        except (TypeError, ValueError):
            continue
    if _drift:
        print(f'  ⚠ line drift on {len(_drift)} card pick(s) — the '
              f'number we published is not the one the book posts now:')
        for _lbl, _ours, _now, _bk in _drift:
            print(f'      {str(_lbl)[:40]:40s} ours {_ours:+g}  market now '
                  f'{_now:+g}  ({_bk} books)')
    if unified_top_picks:
        _mix = {}
        for _p in unified_top_picks:
            _mix[_p['sport']] = _mix.get(_p['sport'], 0) + 1
        print(f'  🎯 unified top_picks: {len(unified_top_picks)} '
              f'(cap={_unified_cap} · '
              f'{"calibrated" if _cal else "raw-conviction fallback"} · '
              f'mix={_mix})')

    # Emit sport on the legacy top_8 too. The app fell back to an emoji
    # lookup when it was missing, which cannot distinguish NFL from NCAAF.
    # 2026-10-04: this defaulted to 'MLB' SILENTLY, which is how an NFL POTD
    # shipped as sport=MLB. A default that cannot be seen firing is a default
    # that hides the bug it is covering for — say so when it fires, and name
    # the pick, so the next one is found from the log rather than a screenshot.
    for _p in (top_8_curated or []):
        if not _p.get('sport'):
            print(f"  ⚠ no sport on {_p.get('type')} pick "
                  f"'{str(_p.get('label'))[:40]}' — defaulting to MLB")
            _p['sport'] = 'MLB'

    card = {
        "slate_date": today,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # Density metadata — app reads this to pick render mode
        "slate_density": density["mode"],
        "active_sports": density["active_sports"],
        "total_games": density["total_games"],
        "sport_counts": density["counts"],
        "lock": nrfi_lock,                    # 🔒 the highest-audited play
        "secondary_lock": yrfi_lock,          # 🔒 second-tier audited play
        "potd": potd.get("data") if potd else None,
        "potd_narrative": (potd or {}).get("narrative"),
        # 2026-09-02: football blend appendix — NFL/NCAAF PRIME+STRONG
        # picks alongside MLB. Empty on off-days. Early-season tier cap
        # applied through 2026-09-22 (Week 3 end).
        "football_picks": football_picks,
        # 2026-09-02 unified cross-sport ranked top picks (methodical
        # refactor). App may render this instead of top_8+football_picks
        # for a single-scroll experience. Backwards compat: legacy fields
        # remain populated so app can defer render swap.
        "unified_top_picks": unified_top_picks,
        "unified_top_picks_cap": _unified_cap,
        "unified_football_priority": _football_priority,
        "dawg": (
            {
                "team": dawg.get("team"),
                "matchup": dawg.get("matchup"),
                "conviction": dawg.get("conviction"),
                "tier": dawg.get("tier"),
                # Phase 1 namespacing (2026-06-18): explicit attribution so
                # downstream readers don't confuse DAWG-specific conviction
                # with sweat_dim or prop_pipeline conviction.
                "tier_source": "dawg_cohort",
                "score_source": "dawg_conviction",
                "narrative": dawg.get("narrative"),
                "signals": dawg.get("signals"),
            }
            if dawg else None
        ),
        "top_8": top_8_curated,               # 🎯 Jerry's Best — the curated 8-pick set
        # ══ 2026-11-25 · WHAT THE CAPS HELD BACK, SO IT CAN BE ASSESSED ══
        # Andy: "we will asses how short". This is what makes that a
        # measurement rather than a feeling, and it needs NO new table.
        #
        # Every benched surface already mints its OWN graded receipt
        # independent of card membership -- verified today: `dawg` has one
        # receipt a day for ten straight days while the same label also
        # sat in `sweat_card`; prop_jerry carries n=897 and fade n=139 over
        # the window. So the only thing missing to compute "the card we
        # published vs the card we would have published" is WHICH picks the
        # caps held back on which night. That is this key.
        #
        # Join it to public_receipts on (game_date, pick_label) per rung,
        # and the counterfactual grades itself.
        "card_bench": {
            "floor": CARD_FLOOR,
            "weak_floor": CARD_FLOOR_WEAK,
            "max_props": CARD_MAX_PROPS,
            "include_dotd": CARD_INCLUDE_DOTD,
            "held_back": {
                _k: [{"label": _c.get("label") or _c.get("pick"),
                      "sport": _c.get("sport"),
                      "type": _c.get("type"),
                      "game": _c.get("game"),
                      "game_id": _c.get("game_id"),
                      "odds": _c.get("odds"),
                      "line": _c.get("line"),
                      "tier": _c.get("tier"),
                      "conviction": _c.get("conviction"),
                      "source_table": _c.get("source_table"),
                      "source_key": _c.get("source_key")}
                     for _c in (_CARD_BENCH.get(_k) or [])
                     # anything the floor promoted is ON the card now, so
                     # it is not "held back" and must not be counted twice
                     if not any(_c is _p for _p in (top_8_curated or []))]
                for _k, _roi, _n, _stage in CARD_FLOOR_LADDER
            },
        },
        "top_hits_over": top_hits,
        "top_ks_over": top_ks,
        "top_hits_under": top_under_hits,
        "top_ks_under": top_under_ks,
        "top_props": top_props_all,  # unified surface — see comment above
        # Bucket angle pulled from user-facing payload 2026-05-07 pending audit.
        # The signal (starter weak in innings 4-6 + opposing pen rested) hasn't
        # been cohort-tracked, so we don't know its actual hit rate. Same
        # discipline that just caught K-Under PRIME at 55.6% and OVER-lean at
        # 0-10 — don't surface unaudited PRIME-style flags. Keep computing
        # internally (find_bucket_angle still runs for logging) but null in
        # the public field until cohort matures.
        "bucket_angle": None,
        "total_edges": total_edges,           # 📈 model vs market total deltas >= 1.5
        "stack_alerts": stack_alerts,
        "skip_alerts": skip_alerts,
        # 2026-08-06 persona shift: every Jerry take on every game.
        # top_8 is FEATURED picks (PRIME/STRONG heavy); game_reads is the
        # per-game analyst content (READ tier and up) that the app renders
        # in the game list so users see Jerry's read even on games he'd
        # PASS as a bet. Independent pull direct from jerry_reads so the
        # data isn't gated by curate_top_8's featured-picks selection.
        "game_reads": _fetch_all_game_reads(today),
        "tier_rates_30d": {
            "nrfi_prime_90_94": tier_rates.get("nrfi_prime_90_94"),
            "yrfi_lean_le40": tier_rates.get("yrfi_lean_le40"),
            "nrfi_volatile_95plus": tier_rates.get("nrfi_volatile_95plus"),
            "spread_delta_ge2": tier_rates.get("spread_delta_ge2"),
        },
        # Thin / empty day padding — null on standard / overload days
        "audit_roll_up": audit_roll_up,
        "yesterday_recap": yesterday_recap,
        "upcoming_events": upcoming_events,
    }

    # 2026-08-08 freshness metadata: stamp the card with WHEN it was built
    # + the most recent jerry_reads generation timestamp for the slate. App
    # can display "Card as of X" so users know when the picks last refreshed.
    # Prevents the 8/7 CLE-flip-mid-day silent staleness issue.
    jr_latest = None
    try:
        r_j = requests.get(
            f"{SUPABASE_URL}/rest/v1/jerry_reads",
            headers=HEADERS,
            params={"game_date": f"eq.{today}", "sport": "eq.MLB",
                    "order": "generated_at.desc", "limit": "1",
                    "select": "generated_at"},
            timeout=10,
        )
        rows = r_j.json() if r_j.status_code == 200 else []
        if rows: jr_latest = rows[0].get("generated_at")
    except Exception:
        pass
    now_utc = datetime.now(timezone.utc).isoformat()
    card["_card_built_at"] = now_utc
    card["_jerry_reads_latest_at"] = jr_latest
    card["_synced"] = (jr_latest is not None)

    # 2026-09-17: PUBLISH-LOCK. Snapshot tier + conviction for every
    # top_8 pick at the moment it lands on the Sweat Card. First-
    # publisher-wins semantics via the shared publish_lock table
    # (migration 20260917e). Grader honors these locks so mid-day
    # tier mutations to the live row (generate_props --force wipes,
    # LR override yo-yo) can never change what the record counts.
    # Fail-soft: any lock error stays silent so a Supabase hiccup
    # doesn't block the cache write.
    try:
        from prop_publish_lock import lock_publish as _lock
        # 2026-09-19: football_picks were NEVER locked. This loop only walked
        # top_8, so the NCAAF/NFL picks rendered on the Sweat Card had zero
        # first-publisher-wins protection — any workflow re-run before the
        # 15:00 ET hard lock could silently swap them. On a Saturday that is
        # the whole slate, and CFB kicks off at noon ET, hours before the
        # clock lock engages. Andy: "want to make sure Sweat card is locked
        # no matter what workflow happens, no changing the college football
        # picks." A clock-based lock is the wrong instrument for football;
        # lock-on-first-publish is.
        top_8_local = list(card.get("top_8") or [])
        _football = list(card.get("football_picks") or [])
        for _fp in _football:
            if isinstance(_fp, dict) and _fp.get("game_id"):
                top_8_local.append(_fp)
        for _p in top_8_local:
            if not isinstance(_p, dict): continue
            _pt = (_p.get("prop_type") or "").strip()
            _t  = (_p.get("type") or "").lower()
            _market = 'prop' if _pt else (_t if _t in ('ml','rl','total') else None)
            if not _market: continue
            _sport = (_p.get("sport") or "MLB").upper()
            if _market == 'prop':
                # source_id = mlb_pipeline_props.id if we have it,
                # else derive from source_key ("mlb_pipeline_props:<id>").
                _sid = _p.get("id") or _p.get("source_id")
                _sk = _p.get("source_key") or ""
                if not _sid and _sk and ":" in _sk:
                    _sid = _sk.split(":", 1)[1]
                if not _sid: continue
            else:
                _sid = _p.get("game_id")
                if not _sid: continue
            _lock(_sport, _market, _sid,
                  (_p.get("tier") or "").upper(),
                  _p.get("conviction"),
                  "sweat_card")
    except Exception as _e:
        print(f"  ⚠ publish_lock (sweat_card) failed silently: {_e}")

    # Upsert to jerry_cache
    cache_key = f"sweat_card_{today}"

    # ══ 2026-12-08 · AN OWNER-CURATED CARD IS NOT REPLACED ═════════════
    # Andy hand-declared 16 plays on 12-08 and nothing stopped the next
    # cron from rebuilding over them. The lock preserves only the fields
    # he set; every computed field below still refreshes.
    try:
        from owner_curation_lock import preserve, SWEAT_OWNED
        _prev = requests.get(f"{SUPABASE_URL}/rest/v1/jerry_cache",
                             headers=HEADERS, timeout=60,
                             params={'select': 'data',
                                     'cache_key': f'eq.{cache_key}',
                                     'limit': '1'}).json()
        _pd = (_prev[0].get('data') if isinstance(_prev, list) and _prev
               else None)
        if isinstance(_pd, str):
            _pd = json.loads(_pd)
        card, _lock_note = preserve(_pd, card, SWEAT_OWNED)
        if _lock_note:
            print(f"  🔒 {_lock_note}")
    except Exception as _e:
        # A lock that cannot be read must not take the card down with it,
        # but it MUST say so -- a silent failure here is how the pick
        # disappears without a trace.
        print(f"  ⚠ owner curation lock could not be applied: {_e}")

    payload = {
        "cache_key": cache_key,
        "game_id": cache_key,
        "sport": "MLB",
        "narrative": f"Sweat Card for {today}",
        "data": card,
        "fetched_at": now_utc,
    }
    # ══ 2026-12-01 · --dry-run ═════════════════════════════════════════
    # This builder had no way to be exercised without publishing, so any
    # change to composition could only be tested by overwriting the live
    # card and the receipts frozen against it
    # ([[feedback_frozen_artifact_vs_live_reference]]). --dry-run composes
    # everything, prints what WOULD ship, and writes neither the cache row
    # nor a receipt.
    if DRY_RUN:
        print('')
        print('  [DRY RUN] nothing written. Card would ship:')
        _t8 = card.get('top_8') or []
        _fb = card.get('football_picks') or []
        _un = card.get('unified_top_picks') or []
        print(f'    top_8 {len(_t8)}  football/side picks {len(_fb)}  '
              f'unified {len(_un)}')
        for _lab, _lst in (('unified', _un), ('top_8', _t8),
                           ('sides', _fb)):
            for _p in _lst:
                print(f'      {_lab:8s} {str(_p.get("sport")):6s} '
                      f'{str(_p.get("tier")):9s} '
                      f'{str(_p.get("label"))[:46]:46s} '
                      f'{_p.get("odds")}  conv {_p.get("conviction")}  '
                      f'{str(_p.get("source_table") or "")}')
        _potd = (card.get('potd') or {})
        print(f'    POTD: {_potd.get("leanDisplay") or _potd.get("matchup")}')
        return
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/jerry_cache",
        headers={**HEADERS, "Prefer": "resolution=merge-duplicates,return=minimal"},
        params={"on_conflict": "cache_key"},
        json=payload,
        timeout=15,
    )
    if r.status_code in (200, 201, 204):
        print(f"✅ Sweat Card stored: lock={nrfi_lock['game'] if nrfi_lock else '—'}, "
              f"yrfi={yrfi_lock['game'] if yrfi_lock else '—'}, "
              f"bucket={'yes' if bucket else 'none'}, "
              f"total_edges={len(total_edges)}, stacks={len(stack_alerts)}, skips={len(skip_alerts)}")
        # 2026-09-20 LIVE RECEIPTS — only after the cache write actually
        # succeeded, so we never record evidence of a card users never saw.
        # Captures BOTH top_8 and football_picks: publish_lock counted only
        # top_8 until 2026-09-19, which meant the football picks on this
        # card had no protection at all. A receipt layer that repeated that
        # omission would under-count the record by an entire sport.
        # Fail-soft (never lose the card over an audit row) but never
        # silent.
        try:
            from public_receipt import capture as _capture
            from public_receipt import sweat_card_rows as _sc_rows
            # ══ 2026-12-13 · HAND-CURATION MODE ══════════════════════════
            # While the owner publishes the card himself, this cron must not
            # put ANY pick on the surface. On 12-13 it published 7 engine
            # plays at 04:32-07:41, ten hours before he declared his 9 at
            # 14:45 -- log_owner_card only appends, so both sets stood, with
            # McNeese on the card twice at two different numbers. Neither
            # existing lock could help: _owner_curated and _release both
            # need the owner's card to already exist.
            # The card itself is still built and still written to
            # jerry_cache as a draft; only RECEIPT publication stops.
            # jerry_reads is a different writer entirely and is untouched.
            from owner_curation_lock import owner_publishes_cards
            if owner_publishes_cards(today, 'sweat_card'):
                print(f"  ⏸ hand-curation mode: NOT publishing sweat_card "
                      f"receipts for {today} — log_owner_card.py is the only "
                      f"writer while this is on (owner_curation_lock."
                      f"HAND_CURATED_FROM)")
            else:
                _capture(_sc_rows(card, today), surface='sweat_card')
        except Exception as _e:
            print(f"  ⚠ live receipt capture (sweat_card) failed: {_e}")
    else:
        print(f"❌ Sweat Card upsert failed {r.status_code}: {r.text[:200]}")


if __name__ == "__main__":
    build_card()

