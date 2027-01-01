"""Sport-agnostic alignment computation.

Given a sport code + game_context table name + optional lens-field map,
compute align_status + oddscrowd_snapshot per game and write back.

The core alignment logic (ext consensus × oc money side → aligned verdict)
is sport-invariant. Only the lens/model fields differ per sport, and
those are optional inputs (used to fill lens_side/lens_count blocks).

Callers:
  compute_align_status.py           (MLB)
  compute_align_status_nfl.py       (NFL — TODO)
  compute_align_status_ncaaf.py     (NCAAF — TODO)
  compute_align_status_ncaab.py     (NCAAB — TODO)

Each caller supplies:
  sport_code    'MLB' | 'NFL' | 'NCAAF' | 'NCAAB'
  context_table 'mlb_game_context' | 'nfl_game_context' | ...
  lens_fields   {'panel': col, 'jerry': col, ...} — model margin columns
"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests


def _f(v):
    try: return float(v) if v is not None else None
    except (TypeError, ValueError): return None


def _side_from_margin(m):
    if m is None: return None
    return 'H' if m > 0 else ('A' if m < 0 else None)


# ══ 2026-12-12 · THE MONEY FEED WAS VOTING IN ITS OWN ALIGNMENT CHECK ══
# `build_alignment` gated the money parse on `source == 'oddscrowd'`. That
# literal matches ZERO rows: OddsCrowd went behind Cloudflare on 12-08 and
# is a declared stub in pull_status.RETIRED_SOURCES, and the rows that
# carry its old payload were re-stamped `scoresandodds` on 12-11.
#
# Measured on the 2026-12-12 NCAAB slate (91 games, 371 external_picks):
#   source='oddscrowd'                       0 rows
#   source='scoresandodds'                  90 rows
#   of those 90, matching _parse_oc's regex  90   <- 100%
#
# So every one of the 90 money rows was discarded as money AND then
# counted as an ordinary tout vote in ext_by_surface. That is the worse
# half: a splits feed has no opinion, it reports where the money is, so
# counting it as a handicapper both double-counts the money and
# manufactures 1-1 ties. Colgate@Iona ml and Kansas City@SE Missouri ml
# both read ext_total=2 / ext_lead=None for exactly that reason, which
# drove `aligned=None` and a no_data verdict over money at div +28 and
# +66 respectively.
#
# Recognise the feed by its PAYLOAD (does _parse_oc match?) and not only
# by its label, so the next re-stamp does not silence it again.
# [[feedback_a_hardcoded_label_discards_provenance]]
MONEY_SOURCES = {'oddscrowd', 'scoresandodds', 'so', 'oc'}


def _parse_oc(ext_row: dict) -> Optional[dict]:
    conf = ext_row.get('confidence') or ''
    m = re.search(r'money (\d+)%.*?bets (\d+)%.*?div ([+-]?\d+)', conf)
    if not m:
        return None
    return {
        'pick': ext_row.get('pick_side'),
        'money': int(m.group(1)),
        'bets': int(m.group(2)),
        'div': int(m.group(3)),
        'fade': ext_row.get('fade_flag'),
    }


def _verdict(aligned, ext_count, oc_div, money_side=None, ext_lead=None):
    """Market verdict. 'no_data' means NOTHING WAS FOUND -- never use it
    for a state we have data about.

    ══ 2026-12-12 · 'no_data' WAS THREE DIFFERENT ANSWERS ══
    This returned 'no_data' for all of:
      1. nothing at all              (truly no data)
      2. money present, no tout consensus   -> aligned is None
      3. money + touts that DISAGREE, with ext_count < 3
         (fell off the end of the function to the final `return`)
    On the 12-12 NCAAB slate that was 21 market-games (8 ml, 4 rl, 9
    total) reporting "no data" while holding the strongest money on the
    board -- Kansas City ml at 88% money / 22% bets, div +66, and
    Colgate@Iona ml at 76/48, div +28. Andy reads that column to size a
    play; absence and conflict are opposite instructions.

    The four names below are NOT new vocabulary. app/components/
    StatusChip.tsx has styled `no_ext_data` ("No externals"),
    `no_money_data` ("No money data") and `split` ("Market split") since
    2026-09-12 and NOTHING HAS EVER EMITTED THEM -- three dead chips
    waiting on this function.
    [[feedback_a_present_but_empty_column_fails_silently]]
    """
    if aligned is None:
        if money_side and not ext_lead:
            return 'no_ext_data'    # money is here; no tout consensus
        if ext_lead and not money_side:
            return 'no_money_data'  # touts are here; no money yet
        return 'no_data'            # genuinely nothing
    if not aligned:
        # A disagreement is a disagreement at any depth. Below 3 touts it
        # is a weak one -- 'split' -- not an absence of data.
        return 'disagreement' if ext_count >= 3 else 'split'
    if ext_count >= 4 and oc_div is not None and oc_div >= 5:
        return 'aligned_strong'
    if ext_count >= 3:
        return 'aligned'
    return 'aligned_soft'


def load_contexts(sb_url: str, sb_key: str, context_table: str,
                  game_date: str, extra_select: str = '') -> list:
    # 2026-08-06: added open_total/current_total/home_ml_open/close for RLM
    # detector in market_status (_compute_rlm needs these to detect reverse
    # line movement — line moved opposite to public money).
    # 2026-08-26: some sports don't have all RLM columns (NCAAF missing
    # current_total + home_ml_* fields). Try the full SELECT first, then
    # progressively drop optional columns on 42703.
    core_sel = 'game_id,away_team,home_team,close_total,close_spread'
    # 2026-11-16: open_home_ml/close_home_ml added — the football tables use
    # the PREFIX spelling and carry it at 199/200 while the suffix columns sit
    # empty or absent, which had ML RLM dead for NFL and NCAAF. Both
    # spellings are requested and the reader takes whichever is populated.
    rlm_sel  = ('open_total,current_total,home_ml_open,home_ml_close,'
                'home_ml_odds,open_home_ml,close_home_ml')
    optional_cols = ['current_total', 'home_ml_open', 'home_ml_close',
                     'home_ml_odds', 'open_home_ml', 'close_home_ml',
                     'open_total']
    sel = (core_sel + ',' + rlm_sel + (',' + extra_select if extra_select else ''))
    h = {'apikey': sb_key, 'Authorization': f'Bearer {sb_key}'}

    for attempt in range(len(optional_cols) + 1):
        r = requests.get(
            f'{sb_url}/rest/v1/{context_table}',
            params={'game_date': f'eq.{game_date}', 'select': sel},
            headers=h, timeout=30,
        )
        if r.status_code == 200:
            return r.json()
        # 42703 = column does not exist — drop it and retry
        if r.status_code == 400 and 'does not exist' in (r.text or ''):
            dropped = None
            for col in optional_cols:
                if col in sel and col in (r.text or ''):
                    dropped = col
                    break
            if not dropped: break
            # rebuild sel without that column
            sel = ','.join(x for x in sel.split(',') if x.strip() != dropped)
            continue
        break
    return []


def load_externals(sb_url: str, sb_key: str, sport_code: str, game_date: str) -> dict:
    h = {'apikey': sb_key, 'Authorization': f'Bearer {sb_key}'}
    r = requests.get(
        f'{sb_url}/rest/v1/external_picks',
        params={'sport': f'eq.{sport_code}', 'game_date': f'eq.{game_date}',
                'select': 'game_id,source,surface,pick_side,confidence,fade_flag,pulled_at'},
        headers=h, timeout=30,
    )
    j = r.json() if r.status_code == 200 else []
    out = defaultdict(list)
    for e in j if isinstance(j, list) else []:
        if isinstance(e, dict):
            out[e.get('game_id')].append(e)
    return out


def load_public_splits_snapshot(sb_url: str, sb_key: str, sport_code: str,
                                 game_date: str) -> dict:
    """Load ScoresAndOdds public splits and transform into the same
    {ml/rl/total: {pick, money, bets, fade}} snapshot format that
    OddsCrowd uses. Used as an OC fallback for sports OC doesn't cover
    (NCAAF — user flagged 8/26).

    public_splits_v2 rows are long-form: one per (game, market, side,
    metric). Aggregate into per-game per-market {pick: majority-money side,
    money: majority-money %, bets: majority-money %}.
    Returns dict game_id → {ml, rl, total} snapshot.
    """
    h = {'apikey': sb_key, 'Authorization': f'Bearer {sb_key}'}
    # ══ 2026-12-27 · THIS ASKED FOR ONE SOURCE AND CALLED THE OTHER NONE ══
    # This filtered source='eq.so' and nothing else, so on any night the
    # ScoresAndOdds scrape had not landed, every game came back no_data --
    # even when FadeReport had already captured the whole board.
    #
    # Measured on the 2026-12-28 slate: public_splits_v2 held 135 rows
    # across 8 of 11 games, ALL of them source='fr' and ZERO source='so'.
    # splits_summary (built by splits_v2_pipeline, which reads every
    # source) was populated on 8/8. This function returned {} and
    # align_status wrote no_data to all 11, which is the exact state
    # CLAUDE.md calls a REGRESSION: "no_data on a game whose snapshot
    # holds money". The factor doc reads oddscrowd_snapshot, so the board
    # rendered with no money flow on a night that had money on 8 games.
    #
    # The standing rule is "always fall back oc -> fr". It was implemented
    # in the summary path and not here. Now both sources are fetched and
    # the fallback is applied PER GAME: ScoresAndOdds wins where it exists,
    # FadeReport fills the rest. Not merged -- they correlate only +0.527,
    # so averaging them would invent a consensus that neither source has.
    from datetime import datetime, timedelta, timezone
    ts_cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    PAGE_CEILING = 120000
    # 2026-08-28: paginate — client `limit=10000` is capped server-side
    # at 1000. Prior version silently dropped later snapshots for late-
    # slate games, then combined with unsorted iteration (also fixed)
    # to serve stale morning splits downstream.
    #
    # 2027-01-01: that pagination read `snapshot_ts.asc` and stopped at
    # offset 50,000, so once the 14-day window outgrew the ceiling the
    # rows it discarded were the NEWEST ones — the whole of today. The
    # window held 53,351 NCAAB rows; offset 50,000 landed on 12-31T22:45
    # and every game on the 01-01 slate read `no_data` while
    # public_splits_v2 held 626 rows for those 12 game_ids. Nothing
    # downstream could see it: the loader returned 427 games, so the
    # count looked healthy and only the current slate was missing.
    # Now ordered DESC, so the first page is the newest and the ceiling
    # can only drop stale rows. The de-dup below is inverted to match:
    # newest-first means FIRST write wins, not last.
    rows = []
    for off in range(0, PAGE_CEILING, 1000):
        r = requests.get(
            f'{sb_url}/rest/v1/public_splits_v2',
            params={'sport': f'eq.{sport_code}', 'source': 'in.(so,fr)',
                    'snapshot_ts': f'gte.{ts_cutoff}',
                    'select': 'game_id,source,market,side,metric,value,'
                              'snapshot_ts',
                    'order': 'snapshot_ts.desc',
                    'limit': 1000, 'offset': off},
            headers=h, timeout=30,
        )
        chunk = r.json() if r.status_code == 200 else []
        if not isinstance(chunk, list): return {}
        rows.extend(chunk)
        if len(chunk) < 1000: break
    else:
        # Ordered desc, so hitting the ceiling drops only the oldest rows
        # — but say so rather than letting it pass unremarked.
        print(f'  !! public_splits_v2 {sport_code}: hit the '
              f'{PAGE_CEILING}-row page ceiling; oldest snapshots in the '
              f'14-day window were not read (newest are, order is desc)')

    # (game_id, source) → market → side → {bets_pct, money_pct}. Keyed by
    # source as well, because a newer `fr` row must NOT overwrite an `so`
    # reading of the same side -- these are two independent feeds, and the
    # snapshot_ts.asc ordering means last-write-wins within a key.
    # Rows arrive newest-first, so the FIRST value seen for a
    # (game, source, market, side, metric) key is the current one and
    # later rows are history. Do not overwrite.
    per_src = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    latest_ts = defaultdict(str)
    for row in rows:
        gid = row.get('game_id')
        src = str(row.get('source') or '').lower()
        mkt = str(row.get('market') or '').lower()
        side = str(row.get('side') or '').upper()
        metric = row.get('metric')
        val = row.get('value')
        ts = row.get('snapshot_ts') or ''
        if not (gid and src and mkt and side and metric and val is not None):
            continue
        _cell = per_src[(gid, src)][mkt][side]
        if metric not in _cell:           # newest-first: first write wins
            _cell[metric] = float(val)
        if ts > latest_ts[(gid, src)]: latest_ts[(gid, src)] = ts

    # Per-game fallback: ScoresAndOdds where it exists, FadeReport otherwise.
    per_game, src_of = {}, {}
    for gid in {g for g, _s in per_src}:
        for cand in ('so', 'fr'):
            mk = per_src.get((gid, cand))
            if mk:
                per_game[gid], src_of[gid] = mk, cand
                break

    out = {}
    for gid, markets in per_game.items():
        snapshot = {}
        for mkt, sides in markets.items():
            if mkt not in ('ml', 'rl', 'total'): continue
            # Two sides per market. Pick = side with more money_pct.
            picks = []
            for side, metrics in sides.items():
                money = metrics.get('money_pct')
                bets = metrics.get('bets_pct')
                if money is not None:
                    picks.append((side, money, bets))
            if not picks: continue
            picks.sort(key=lambda x: -x[1])
            top_side, top_money, top_bets = picks[0]
            # Fade classification: if bets% > money% by 10+, public loves it
            # but money isn't following → fade the public → boost sharp side.
            fade_note = 'neutral'
            if top_bets is not None and top_money is not None:
                if top_bets - top_money >= 10:
                    fade_note = 'fade'  # public heavy but money quiet
                elif top_money - top_bets >= 10:
                    fade_note = 'boost'  # money heavier than bets = sharp
            div_val = None
            if top_bets is not None:
                div_val = int(round(top_money - top_bets))
            # 2026-09-13 EXTREME PUBLIC BIAS flag. Andy audit: UCLA vs SDSU
            # had money 100% + bets 99% on HOME — textbook fade setup that
            # the normal 10pp-gap `fade_note` completely missed (money and
            # bets both super-heavy same side = no gap). Add an explicit
            # extreme_public field when either side crosses 90% — app can
            # render a contrarian FADE badge; ensemble scorer can weight it
            # as a public-loss cohort signal.
            extreme_public = None
            if top_money >= 90 or (top_bets is not None and top_bets >= 90):
                extreme_public = {
                    'flag': True, 'side': top_side,
                    'money': int(round(top_money)),
                    'bets': int(round(top_bets or 0)),
                    'note': (f'{top_side} at {int(round(top_money))}% money / '
                             f'{int(round(top_bets or 0))}% bets — extreme public bias, contrarian setup'),
                }
            snapshot[mkt] = {
                'pick': top_side,
                'money': int(round(top_money)),
                'bets': int(round(top_bets or 0)),
                'div': div_val if div_val is not None else 0,
                'fade': fade_note,
                # The feed this reading actually came from. Was hardcoded
                # 'so', which is how one feed got measured twice as two
                # agreeing sources (see the 33,469-row line_snapshot audit).
                'source': src_of.get(gid, 'so'),
                'extreme_public': extreme_public,
            }
        if snapshot:
            snapshot['pulled_at'] = latest_ts.get((gid, src_of.get(gid)))
            out[gid] = snapshot
    return out


def compute_lens_ml_from_context(c: dict, lens_fields: dict) -> tuple:
    """Compute lens majority for ML from context row.

    lens_fields shape: {'panel': 'panel_implied_margin',
                        'jerry': 'jerry_pred_spread',
                        'v3': 'projected_spread',
                        'v4': 'model_pred_spread',
                        'mc_json_col': 'mc_probabilities',
                        'mc_margin_key': 'mc_expected_margin',
                        'conf_col': 'signal_confluence_net'}
    All keys optional — missing ones skipped.
    """
    sides = {}
    for lens_name in ('panel', 'jerry', 'v3', 'v4'):
        col = lens_fields.get(lens_name)
        if col and col in c:
            sides[lens_name] = _side_from_margin(_f(c.get(col)))

    mc_col = lens_fields.get('mc_json_col')
    mc_key = lens_fields.get('mc_margin_key')
    if mc_col and mc_key:
        mc = c.get(mc_col) or {}
        if isinstance(mc, str):
            try: mc = json.loads(mc)
            except: mc = {}
        sides['mc'] = _side_from_margin(_f(mc.get(mc_key)))

    conf_col = lens_fields.get('conf_col')
    if conf_col and c.get(conf_col) is not None:
        n = c[conf_col] or 0
        if n > 0: sides['conf'] = 'H'
        elif n < 0: sides['conf'] = 'A'

    valid = [v for v in sides.values() if v]
    if not valid:
        return None, 0, 0
    votes = Counter(valid)
    lead, n = votes.most_common(1)[0]
    return lead, n, len(valid)


def compute_lens_total_from_context(c: dict, lens_fields: dict) -> tuple:
    close_tot = _f(c.get('close_total'))
    if close_tot is None:
        return None, 0, 0
    preds = []
    for tot_col in ('panel_total_col', 'jerry_total_col', 'v3_total_col', 'v4_total_col'):
        col = lens_fields.get(tot_col)
        if col and c.get(col) is not None:
            preds.append(_f(c.get(col)))
    mc_col = lens_fields.get('mc_json_col')
    mc_key = lens_fields.get('mc_total_key')
    if mc_col and mc_key:
        mc = c.get(mc_col) or {}
        if isinstance(mc, str):
            try: mc = json.loads(mc)
            except: mc = {}
        preds.append(_f(mc.get(mc_key)))
    dirs = ['O' if p > close_tot else ('U' if p < close_tot else None)
            for p in preds if p is not None]
    dirs = [d for d in dirs if d]
    if not dirs:
        return None, 0, 0
    votes = Counter(dirs)
    lead, n = votes.most_common(1)[0]
    return lead, n, len(dirs)


def build_alignment(c: dict, ext_rows: list, lens_fields: dict,
                     so_snapshot: dict | None = None) -> tuple[dict, dict]:
    oc_by_surface = {}
    ext_by_surface = defaultdict(list)
    latest_oc_pulled = None
    for e in ext_rows:
        surf = e.get('surface')
        # 2026-12-12: recognise the money feed by label OR payload shape.
        # See MONEY_SOURCES above -- the old `== 'oddscrowd'` test matched
        # 0 of 371 rows and sent 90 money rows into ext_by_surface.
        parsed = _parse_oc(e)   # matches only a money payload, any label
        if parsed is not None:
            if surf in ('ml', 'rl', 'total'):
                oc_by_surface[surf] = parsed
                if e.get('pulled_at') and (not latest_oc_pulled or e['pulled_at'] > latest_oc_pulled):
                    latest_oc_pulled = e['pulled_at']
            # NOT appended to ext_by_surface: a splits feed reports where
            # the money is, it does not hold an opinion to count as a vote.
            continue
        if e.get('source') in MONEY_SOURCES:
            continue                # money feed whose payload did not parse
        if surf in ('ml', 'rl', 'total'):
            ext_by_surface[surf].append(e)

    # 2026-08-26: fall back to ScoresAndOdds public splits for sports
    # OddsCrowd doesn't cover (NCAAF). Preserves same snapshot shape so
    # every downstream consumer (ensemble OC-flip gate, GameDetailV2
    # money-flow bars, etc.) sees the same data structure.
    if so_snapshot:
        for surf, snap in so_snapshot.items():
            if surf in ('ml', 'rl', 'total') and surf not in oc_by_surface:
                oc_by_surface[surf] = snap
                pulled = so_snapshot.get('pulled_at')
                if pulled and (not latest_oc_pulled or pulled > latest_oc_pulled):
                    latest_oc_pulled = pulled

    def _compute_rlm(surface: str, oc_side: str | None) -> dict:
        """Reverse line movement detector (2026-08-06).

        RLM = line moved OPPOSITE to public/money side. Historically one
        of the strongest sharp-money signals: sharps bet the unpopular
        side heavily enough to move the number against the public.

        Returns {rlm: bool, sharp_side: str | None, direction_note: str}.
        """
        if oc_side is None:
            return {'rlm': False, 'sharp_side': None, 'direction_note': 'no_money_data'}
        if surface == 'total':
            opn = c.get('open_total'); cur = c.get('current_total')
            if opn is None or cur is None:
                return {'rlm': False, 'sharp_side': None, 'direction_note': 'no_line_data'}
            try:
                opn, cur = float(opn), float(cur)
            except (TypeError, ValueError):
                return {'rlm': False, 'sharp_side': None, 'direction_note': 'bad_line_data'}
            if abs(cur - opn) < 0.25:
                return {'rlm': False, 'sharp_side': None, 'direction_note': 'no_movement'}
            line_side = 'O' if cur > opn else 'U'
            note = f'total {opn}→{cur}'
        elif surface == 'ml':
            # ══ 2026-11-16 · FOOTBALL NAMES THESE THE OTHER WAY ROUND ══
            # The two football context tables use the close_*/open_* PREFIX
            # convention and the other three use the *_close/*_open SUFFIX
            # convention. This read only ever knew the suffix form, so
            # measured over the last 200 rows per sport:
            #
            #   sport  home_ml_close   twin close_home_ml
            #   NBA       179/200          ABSENT
            #   NHL       166/200          154/200
            #   NCAAB     157/200          147/200
            #   NFL         0/200          199/200   <- 4 EMPTY ml columns
            #   NCAAF      ABSENT          199/200
            #
            # So MONEYLINE REVERSE-LINE-MOVEMENT HAS BEEN DEAD FOR NFL AND
            # NCAAF, returning 'no_line_data' on every game. The select
            # above even documents "NCAAF missing home_ml_* fields" and the
            # response was to DROP the columns rather than find the twins
            # that were sitting there at 199/200.
            #
            # Same family as close_spread being home-MARGIN in NFL and
            # home-LINE everywhere else. Fix is a fallback chain, not a
            # per-sport branch, so a table that renames again degrades to
            # the other spelling instead of going quiet.
            # [[feedback_football_and_the_rest_name_columns_differently]]
            # [[feedback_a_zero_fill_column_can_have_a_populated_twin]]
            # [[feedback_fallback_select_must_degrade_per_column]]
            #
            # NOTE this ACTIVATES an ML RLM lens for two sports where it has
            # never fired. Logged in docs/daily/2026-11-16.md.
            opn = (c.get('home_ml_open')
                   if c.get('home_ml_open') is not None
                   else c.get('open_home_ml'))
            cur = (c.get('home_ml_close') or c.get('home_ml_odds')
                   or c.get('close_home_ml'))
            if opn is None or cur is None:
                return {'rlm': False, 'sharp_side': None, 'direction_note': 'no_line_data'}
            try:
                opn, cur = int(opn), int(cur)
            except (TypeError, ValueError):
                return {'rlm': False, 'sharp_side': None, 'direction_note': 'bad_line_data'}
            if abs(cur - opn) < 10:  # thin ML drift is noise
                return {'rlm': False, 'sharp_side': None, 'direction_note': 'no_movement'}
            # more-negative home_ml = HOME more heavily favored → line moved toward HOME
            line_side = 'H' if cur < opn else 'A'
            note = f'home_ml {opn:+d}→{cur:+d}'
        else:
            return {'rlm': False, 'sharp_side': None, 'direction_note': 'unsupported_surface'}

        # RLM fires when line moves opposite to public money
        rlm = (line_side != oc_side)
        return {
            'rlm': rlm,
            'sharp_side': line_side if rlm else None,
            'direction_note': f'{note} · line→{line_side}, money→{oc_side}',
        }

    def market_status(surface: str) -> dict:
        oc = oc_by_surface.get(surface)
        ext = ext_by_surface.get(surface, [])
        if surface == 'total':
            over_ct = sum(1 for e in ext if e.get('pick_side') == 'OVER')
            under_ct = sum(1 for e in ext if e.get('pick_side') == 'UNDER')
            ext_lead = 'O' if over_ct > under_ct else ('U' if under_ct > over_ct else None)
            ext_count = max(over_ct, under_ct)
            ext_total = over_ct + under_ct
        else:
            home_ct = sum(1 for e in ext if e.get('pick_side') == 'HOME')
            away_ct = sum(1 for e in ext if e.get('pick_side') == 'AWAY')
            ext_lead = 'H' if home_ct > away_ct else ('A' if away_ct > home_ct else None)
            ext_count = max(home_ct, away_ct)
            ext_total = home_ct + away_ct
        oc_side = None
        if oc:
            if surface == 'total':
                oc_side = 'O' if oc['pick'] == 'OVER' else 'U'
            else:
                oc_side = 'H' if oc['pick'] == 'HOME' else 'A'
        aligned = None
        if ext_lead and oc_side:
            aligned = (ext_lead == oc_side)
        lens_lead, lens_ct, lens_total = (None, 0, 0)
        if surface == 'ml':
            lens_lead, lens_ct, lens_total = compute_lens_ml_from_context(c, lens_fields)
        elif surface == 'total':
            lens_lead, lens_ct, lens_total = compute_lens_total_from_context(c, lens_fields)
        rlm_info = _compute_rlm(surface, oc_side)
        return {
            'ext_lead': ext_lead, 'ext_count': ext_count, 'ext_total': ext_total,
            'money_side': oc_side,
            'money_pct': oc['money'] if oc else None,
            'bets_pct': oc['bets'] if oc else None,
            'div': oc['div'] if oc else None,
            'lens_side': lens_lead, 'lens_count': lens_ct, 'lens_total': lens_total,
            'aligned': aligned,
            'verdict': _verdict(aligned, ext_count,
                                oc.get('div') if oc else None,
                                money_side=oc_side, ext_lead=ext_lead),
            # 2026-08-06: reverse line movement (line moved opposite to public $)
            'rlm': rlm_info['rlm'],
            'sharp_side': rlm_info['sharp_side'],
            'rlm_note': rlm_info['direction_note'],
            # 2026-09-13: extreme public bias flag (money OR bets >=90% one side)
            'extreme_public': oc.get('extreme_public') if oc else None,
        }

    ml_s = market_status('ml')
    rl_s = market_status('rl')
    tot_s = market_status('total')

    aligned_markets = sum(1 for m in (ml_s, rl_s, tot_s) if m['aligned'] is True)
    disagree_markets = sum(1 for m in (ml_s, rl_s, tot_s) if m['aligned'] is False)

    if aligned_markets >= 2:
        overall_verdict = 'aligned_strong' if aligned_markets == 3 else 'aligned'
        overall_aligned = True
    elif disagree_markets >= 2:
        overall_verdict = 'disagreement'
        overall_aligned = False
    elif aligned_markets == 1 and disagree_markets == 0:
        overall_verdict = 'aligned_soft'
        overall_aligned = True
    else:
        # ══ 2026-12-16 · THE 12-12 THREE-WAY FIX NEVER REACHED THE ROLL-UP ══
        # `_verdict` learned on 12-12 that 'no_data' was three different
        # answers and now returns 'no_ext_data' / 'no_money_data' / 'split'
        # per market. This branch did not: it is reached whenever nothing is
        # `aligned is True`, and it flattened every one of those states back
        # to 'no_data'.
        #
        # `aligned` is True only when money AND a tout consensus agree, so
        # on any slate with no touts yet -- i.e. every ET-morning board --
        # all three markets are None and the overall verdict read "no data"
        # over whatever money was sitting in the snapshot. Measured on the
        # 2026-12-16 NCAAB slate before this fix: **44 of 44 games
        # overall='no_data' while 33 of 44 held money** (total 28, ml 7,
        # rl 6), with the per-market layer already correctly reporting
        # 'no_ext_data' on exactly those 28/7/6. The two layers of the same
        # column disagreed with each other.
        #
        # A single disagreeing market also landed here: one market saying
        # the money and the touts conflict is INFORMATION, and 'split' is
        # the name `_verdict` already gives it.
        #
        # Absence and conflict are opposite instructions to someone sizing
        # a play, which is the whole point of the 12-12 entry.
        # [[feedback_a_present_but_empty_column_fails_silently]]
        _vs = [m.get('verdict') for m in (ml_s, rl_s, tot_s)
               if isinstance(m, dict)]
        if disagree_markets == 1:
            overall_verdict = 'split'
            overall_aligned = False
        elif 'split' in _vs:
            overall_verdict = 'split'
            overall_aligned = False
        elif 'no_ext_data' in _vs:
            # money is here on at least one market; no tout consensus
            overall_verdict = 'no_ext_data'
            overall_aligned = None
        elif 'no_money_data' in _vs:
            # touts are here; no money yet
            overall_verdict = 'no_money_data'
            overall_aligned = None
        else:
            overall_verdict = 'no_data'   # genuinely nothing
            overall_aligned = None

    # 2026-09-08 chips_extra: backend-driven chip register. Client renders
    # each entry through a generic <InfoChip> component (label + value +
    # tooltip + kind). Enables adding chips WITHOUT app rebuild — future
    # models drop into this array server-side and the app surfaces them.
    #
    # First registered chip: GOAT (nfl_goat_composite.py writes to
    # primary_play._goat_shadow.chip). Additional models append here.
    chips_extra = []
    pp_shadow = (c.get('primary_play') or {})
    if isinstance(pp_shadow, dict):
        goat = pp_shadow.get('_goat_shadow') or {}
        if isinstance(goat, dict):
            g_chip = goat.get('chip')
            if isinstance(g_chip, dict) and g_chip.get('label'):
                chips_extra.append(g_chip)

    # 2026-09-13 EXTREME_PUBLIC chip. Andy audit UCLA/SDSU showed money 100%
    # + bets 99% on HOME with no visible fade cue on the card. Emit one chip
    # per market that trips the extreme-public gate — contrarian setup that
    # the app can surface as a red/gold FADE badge via the generic
    # <InfoChip> renderer (label + value + tooltip + kind).
    for _mkt_key, _mkt_state in (('ml', ml_s), ('rl', rl_s), ('total', tot_s)):
        _xp = _mkt_state.get('extreme_public') if isinstance(_mkt_state, dict) else None
        if not (isinstance(_xp, dict) and _xp.get('flag')):
            continue
        _side_label = _xp.get('side') or '?'
        _mkt_pretty = {'ml': 'ML', 'rl': 'Spread', 'total': 'Total'}.get(_mkt_key, _mkt_key.upper())
        chips_extra.append({
            'key': f'extreme_public_{_mkt_key}',
            'label': f'FADE PUBLIC · {_mkt_pretty}',
            'value': f"{_xp.get('money', 0)}% $ · {_xp.get('bets', 0)}% bets on {_side_label}",
            # 2026-12-29 THE EDGE CLAIM IS GONE, THE READING STAYS.
            # This tooltip asserted "Historical fade edge fires when one side
            # crosses 90/90 with no sharp counter-signal" as a statement of
            # fact, and it renders verbatim to users. Graded against results
            # by audit_factor_doc_vs_results.py, the one chip instance that
            # clears n>=30 -- NCAAF moneyline -- went 6-24 FADING, i.e. 20.00%
            # (n=30), with the extreme-public side winning 80% of the time.
            # Every other sport has n<30 for the chip, so that is the only
            # testable case and it runs the other way.
            #
            # The chip still earns its place: it was added 2026-09-13 because
            # a 100%-money/99%-bets game showed no cue at all on the card, and
            # knowing where the crowd is remains worth seeing. So keep the
            # position reading and the cross-reference, and stop telling the
            # reader an edge fires.
            'tooltip': (
                f"{_side_label} sits at {_xp.get('money', 0)}% money and "
                f"{_xp.get('bets', 0)}% of bets — extreme public bias. "
                'This shows where the crowd is, not which way to bet: graded '
                'on settled games the fade has not paid. Cross-reference the '
                'sharp side + RLM.'
            ),
            'kind': 'warn',
            'priority': 82,
        })

    align_status = {
        'ml': ml_s, 'rl': rl_s, 'total': tot_s,
        'overall': {
            'aligned': overall_aligned,
            'verdict': overall_verdict,
            'aligned_markets': aligned_markets,
        },
        'chips_extra': chips_extra,
        'computed_at': datetime.now(timezone.utc).isoformat(),
    }
    oc_snapshot = {**oc_by_surface}
    if latest_oc_pulled:
        oc_snapshot['pulled_at'] = latest_oc_pulled

    return align_status, oc_snapshot


def update_context(sb_url: str, sb_key: str, context_table: str,
                   game_id: str, align_status: dict, oc_snapshot: dict) -> bool:
    payload = {
        'align_status': align_status,
        'oddscrowd_snapshot': oc_snapshot if oc_snapshot else None,
    }
    h = {'apikey': sb_key, 'Authorization': f'Bearer {sb_key}',
         'Content-Type': 'application/json', 'Prefer': 'return=minimal'}
    r = requests.patch(
        f'{sb_url}/rest/v1/{context_table}?game_id=eq.{game_id}',
        headers=h, json=payload, timeout=15,
    )
    if r.status_code not in (200, 204):
        print(f'    ⚠ patch {r.status_code}: {r.text[:200]}')
        return False
    return True


def compute_and_write(sb_url: str, sb_key: str, sport_code: str,
                      context_table: str, game_date: str,
                      lens_fields: dict, extra_select: str = '',
                      dry_run: bool = False) -> int:
    """One-shot entry point. Returns count updated."""
    ctxs = load_contexts(sb_url, sb_key, context_table, game_date, extra_select=extra_select)
    exts = load_externals(sb_url, sb_key, sport_code, game_date)
    # 2026-08-26: also try ScoresAndOdds public splits (fallback for
    # sports OC doesn't cover — NCAAF). No-op for sports where S&O has
    # no rows.
    so_snaps = load_public_splits_snapshot(sb_url, sb_key, sport_code, game_date)
    ext_total = sum(len(v) for v in exts.values())
    print(f'  {len(ctxs)} games · {ext_total} external rows · '
          f'{len(so_snaps)} games with S&O snapshots')
    updated = 0
    for c in ctxs:
        gid = c['game_id']
        ext_rows = exts.get(gid, [])
        align, oc_snap = build_alignment(c, ext_rows, lens_fields,
                                          so_snapshot=so_snaps.get(gid))
        ov = align['overall']
        print(f"  {c['away_team'][:14]:14s} @ {c['home_team'][:14]:14s}  "
              f"overall={ov['verdict']:16s} markets={ov['aligned_markets']}  "
              f"ml={align['ml']['verdict']} tot={align['total']['verdict']}")
        if not dry_run:
            if update_context(sb_url, sb_key, context_table, gid, align, oc_snap):
                updated += 1
    return updated
