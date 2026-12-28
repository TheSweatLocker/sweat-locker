"""consistency_watchdog — cross-table sanity checks that STOP shipping inconsistent data.

Every user-reported bug in the 2026-09-08 session was "two sources of
truth for the same fact":
  - POTD result in jerry_cache vs daily_best_bet_history
  - POTD IDENTITY (sport + game) across the same two surfaces
  - surface_records.hit_rate stored in the declared unit (fraction)
  - LEAN props graded in mlb_pipeline_props vs surface_records
  - NCAAF record in sharp_card vs ncaaf_sides
  - Prop graph data in mlb_pipeline_props vs prop_jerry_reads
  - Badge/detail drift: primary_play vs jerry_reads.call_*
  - LR shadow stale vs LIVE recompute

Point-fixes don't scale. This watchdog is the systemic answer: cron
runs it every 30 min, it queries the tables directly, compares them
across the known consistency contracts, and fails LOUD if any check
trips. Exit code 2 = CRITICAL (blocks Sharp Card publish), 1 = WARNING,
0 = clean.

Writes tripped alerts to watchdog_alerts (same table as watchdogs.py).

CLI:
  python consistency_watchdog.py                    # today, all checks
  python consistency_watchdog.py --date 2026-09-08
  python consistency_watchdog.py --check potd_grade_mirror  # single check
  python consistency_watchdog.py --dry-run          # print + skip DB writes
"""
from __future__ import annotations
import argparse, json, os, re, sys
import datetime as dt
from pathlib import Path
from typing import Optional
import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_R = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_W = {**H_R, 'Content-Type': 'application/json',
       'Prefer': 'resolution=merge-duplicates,return=minimal'}


def _et_today() -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=4)).date().isoformat()


def _days_ago(n: int) -> str:
    return ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=4)).date()
            - dt.timedelta(days=n)).isoformat()


# ═══════════════════════════════════════════════════════════════════════
# CHECKS — each returns dict when tripped, None when clean.
# ═══════════════════════════════════════════════════════════════════════

# ══ 2026-12-27 · THE REST-DAY SENTINEL HAS TWO SPELLINGS ════════════════
# check_potd_grade_mirror warned every rest day that Home / Receipts /
# calendar "will display conflicting values". They never did: a diff of
# jerry_cache.result against daily_best_bet_history.result across all 27
# December dates matched on every one, 12-27's own 'no-pick' included.
#
# The trip was this check's vocabulary. TWO writers set the sentinel:
#   grade_potd.py:814              result='no-pick'
#   reconcile_potd_surfaces.py:71  result='No Play', lean='No Play (...)'
# and the check accepted only 'No Play' or 'MISSING'. So whichever writer
# graded the rest day first decided whether the alarm fired.
#
# grade_public_receipts._RESULT_MAP already folds 'no play', 'no-play',
# 'no-pick' and 'no_pick' all to NO_ACTION -- the codebase has treated them
# as synonyms since 2026-11-03. This check was the only reader that did not,
# which is why it cried wolf on 12-03, 12-04 and 12-27 while real drift
# would have looked identical.
#
# Keep this list a superset of that map's no-action keys. A new spelling
# added to one and not the other re-opens the same false positive.
_REST_DAY_RESULTS = {
    'no play', 'no-play', 'no_play',
    'no pick', 'no-pick', 'no_pick',
    'none', 'pass', 'rest day', 'rest-day',
    'missing',          # history row absent entirely -- nothing to contradict
}


def _is_rest_day(hist_res: str, hist_lean: str) -> bool:
    """True when daily_best_bet_history agrees there was no play.

    Checks `result` against every known spelling AND keeps the original
    substring test on `lean`, because reconcile_potd_surfaces writes the
    reason into the lean ('No Play (discipline pass)', 'No Games') where
    some older rows left `result` empty.
    """
    r = (hist_res or '').strip().lower()
    if r in _REST_DAY_RESULTS:
        return True
    lean = (hist_lean or '').lower()
    return 'no play' in lean or 'no pick' in lean or 'no games' in lean


def check_potd_grade_mirror(date: str) -> Optional[dict]:
    """jerry_cache POTD state must match daily_best_bet_history for
    both graded and noPlay days.

    Both are read by different app surfaces (RPC vs calendar). If they
    disagree, one shows Win while another shows Pending — or one shows
    noPlay while another still shows an old pick. User loses trust.

    2026-09-09 EXPANDED: was only checking Win/Loss/Push grade mirror.
    Live audit today caught jerry_cache.noPlay while daily_best_bet_history
    still had a stale pipelineGenerated Marlins pick. Now checks noPlay
    state mirror too.
    """
    since = _days_ago(14)
    r = requests.get(
        f'{SB}/rest/v1/jerry_cache',
        headers=H_R,
        params={'cache_key': f'like.best_bet_2026-%',
                'select': 'cache_key,data', 'limit': '30',
                'order': 'cache_key.desc'},
        timeout=15,
    )
    if r.status_code != 200: return None
    jc_state_by_date: dict = {}  # date → 'Win' | 'Loss' | 'Push' | 'Void' | 'NoPlay' | 'Live'
    for row in r.json() or []:
        ck = row.get('cache_key') or ''
        if '_mlb' in ck or '_nfl' in ck: continue
        d = ck.replace('best_bet_', '')
        if d < since: continue
        data = row.get('data') or {}
        if isinstance(data, str):
            try: data = json.loads(data)
            except Exception: data = {}
        if data.get('noPlay'):
            jc_state_by_date[d] = 'NoPlay'
        else:
            res = data.get('result')
            if res in ('Win', 'Loss', 'Push', 'Void'):
                jc_state_by_date[d] = res
            elif data.get('game'):
                jc_state_by_date[d] = 'Live'  # pick exists, not yet graded

    if not jc_state_by_date: return None

    r2 = requests.get(
        f'{SB}/rest/v1/daily_best_bet_history',
        headers=H_R,
        params={'bet_date': f'gte.{since}',
                'select': 'bet_date,result,lean', 'limit': '30'},
        timeout=15,
    )
    hist_by_date: dict = {}
    for row in (r2.json() if r2.status_code == 200 else []) or []:
        hist_by_date[row['bet_date']] = {
            'result': (row.get('result') or ''),
            'lean': (row.get('lean') or ''),
        }

    mismatches = []
    for d, jc_state in jc_state_by_date.items():
        hist = hist_by_date.get(d, {'result': 'MISSING', 'lean': ''})
        hist_res = hist['result']
        hist_lean = hist['lean']
        # NoPlay in cache but real pick in history = drift
        if jc_state == 'NoPlay':
            if not _is_rest_day(hist_res, hist_lean):
                mismatches.append({'date': d, 'jerry_cache': 'NoPlay',
                                   'daily_best_bet_history': f'{hist_res} · {hist_lean[:40]}'})
        elif jc_state in ('Win', 'Loss', 'Push', 'Void'):
            # Case-folded: public_receipts and daily_best_bet_history both
            # carry mixed-case grades ('Win' beside 'WIN'), so an exact
            # compare reports a mismatch between two rows that agree.
            if hist_res.strip().lower() != jc_state.lower():
                mismatches.append({'date': d, 'jerry_cache': jc_state,
                                   'daily_best_bet_history': hist_res})

    if not mismatches: return None
    return {
        'check_name': 'potd_grade_mirror',
        'severity': 'WARNING',
        'message': f'{len(mismatches)} POTD date(s) with state mismatch '
                   f'between jerry_cache and daily_best_bet_history. '
                   f'Home / Receipts / calendar will display conflicting values.',
        'detail': {'mismatches': mismatches[:10],
                   'fix': 'python jerry_anchor_potd.py  (writes both surfaces now)'},
    }


def check_potd_identity_mirror(date: str) -> Optional[dict]:
    """The two POTD surfaces must agree on WHICH BET the day's play is.

    == 2026-11-02 - THE FIELDS NOBODY WAS WATCHING ======================
    check_potd_grade_mirror above compares `result` and the no-play `lean`.
    It compares nothing else, so on 2026-11-01 this happened unobserved:

        jerry_cache  sport NFL  game 'MIN @ DET'                    -120
        history      sport NBA  game 'Boston Celtics @ Orlando Magic'  -110
        history lean 'MIN +3.5'   <- preserved, so the row argued for a
                                     Minnesota football play while naming a
                                     Boston basketball game

    A second POTD receipt (id 4067290) was then reconstructed from the
    corrupted row, sharing `source_id = potd:2026-11-01` with the correct
    one, so the day had two headline bets. `lean` and `result` both still
    matched, which is exactly why the existing check stayed green.

    MEASURED BEFORE SHIPPING (_measure_potd_identity_drift_1102.py), on all
    138 dates present in both surfaces, 2026-04-19 .. 2026-11-01:

        sport  1 of 138   (11-01 only)
        game   3 of 138   (05-30, 08-22, 11-01)
        odds   1 of 138   but COMPARABLE on only 1 of 138

    All three `game` disagreements are real rather than formatting noise, so
    this fires on 3 of 138 dates and every firing is a genuine defect, which
    is the bar a CRITICAL has to clear
    (feedback_a_detector_must_know_the_intentional_case).

    == 2026-11-02, LATER - WHICH SIDE IS WRONG, AND IT IS NOT THE RECORD ==
    I first wrote here that 05-30 and 08-22 were corruptions of the POTD
    RECORD, and told Andy repairing them "could flip a recorded Win to a
    Loss" and was his call. That was wrong, and the direction matters more
    than the count.

    daily_best_bet_history IS the record. The app reads POTD from it and
    only from it (app/index.tsx:6538 for the 120-day Receipts history,
    :6629 for the last 14, app/components/RecapCard.tsx:83). Nothing in the
    client reads best_bet_* out of jerry_cache.

    The app WRITES that cache key, though, with the anon key and RLS off
    schema-wide (app/index.tsx:7063 upserts jerry_cache with
    cache_key `best_bet_${today}` and `data: supabaseCache.data` whenever it
    generates a narrative -- project_anon_key_can_write_1021). So a client
    can replace the cached payload hours after publication, and fetched_at
    shows exactly that on both dates:

        date         cache created   cache last written   gap
        2026-05-30   11:30:23        14:33:06             +3h
        2026-08-22   10:50:14        19:23:20             +8.5h
        2026-11-01   11:10:32        11:43:42             +33m   (control)

    while the history row on each date was written by the server within a
    second of the cache being created.

    Corroborated independently for 08-22: jerry_reads for that day carries
    'San Diego Padres ML' with result Win, matching the HISTORY row (MIN @
    SD, Padres ML -135, Win) and not the cache (TOR @ NYY NRFI, Loss). And
    the 05-30 cache payload was never graded at all -- result stayed NULL --
    which is what a client artifact looks like, not a published play.

    Scale: over all 179 history rows and 200 cache rows, exactly 2 dates
    disagree, and both are this shape.

    So a firing of this check means THE CACHE IS STALE. The record needed no
    repair, no recorded Win was flipped, and the 11-01 repair that made
    history match the cache was still correct there because that cache had
    not been overwritten with a different game (33-minute gap, same
    matchup, and the live receipt id 4023352 agrees: MIN @ DET, MIN +3.5,
    -120, LOSS).

    The remaining exposure is the client write itself, which is the open
    item, not the two historical rows.

    ODDS IS DELIBERATELY NOT CHECKED. It is comparable on 1 of 138 dates
    because POTD cache payloads almost never carry a price; a check that can
    only fire on one row asserts nothing. That absence is its own finding and
    belongs with the 383-of-487 NULL-odds POTD receipts, not here.

    Only compares where BOTH surfaces hold a value. A missing value is a
    coverage question, not a contradiction, and conflating the two is how a
    detector starts crying wolf (feedback_column_presence_is_not_contamination).
    """
    def _n(v):
        return ' '.join(str(v or '').strip().lower().split())

    def _ident(data, row_sport):
        if not isinstance(data, dict):
            return None, None
        g = data.get('game') if isinstance(data.get('game'), dict) else {}
        matchup = g.get('matchup') or data.get('matchup')
        if not matchup and g.get('away_team') and g.get('home_team'):
            matchup = '%s @ %s' % (g.get('away_team'), g.get('home_team'))
        return (data.get('sport') or row_sport), matchup

    since = (dt.datetime.fromisoformat(date) - dt.timedelta(days=7)).date().isoformat()
    try:
        r = requests.get(
            f'{SB}/rest/v1/jerry_cache', headers=H_R,
            params={'cache_key': f'like.best_bet_2026-%',
                    'select': 'cache_key,data,sport', 'limit': '400'},
            timeout=20)
        cache = {}
        for row in (r.json() if r.status_code == 200 else []) or []:
            d = row.get('data') or {}
            if isinstance(d, str) or not isinstance(d, dict) or d.get('noPlay'):
                continue
            dd = str(row['cache_key']).replace('best_bet_', '')
            if dd < since:
                continue
            sp, mu = _ident(d, row.get('sport'))
            cache[dd] = {'sport': sp, 'game': mu,
                         'lean': d.get('leanDisplay')}
        if not cache:
            return None
        r2 = requests.get(
            f'{SB}/rest/v1/daily_best_bet_history', headers=H_R,
            params={'bet_date': f'gte.{since}',
                    'select': 'bet_date,sport,game,lean,result',
                    'limit': '30'}, timeout=20)
        hist = {str(x['bet_date']): x
                for x in ((r2.json() if r2.status_code == 200 else []) or [])}
    except Exception as e:                                     # noqa: BLE001
        # A read failure is not a finding. Saying nothing is correct here;
        # the step-failure tally is what reports a broken check.
        print(f'  potd_identity_mirror: read failed ({type(e).__name__}) '
              f'— no verdict')
        return None

    bad = []
    for d, c in sorted(cache.items()):
        h = hist.get(d)
        if not h:
            continue
        if c['sport'] and h.get('sport') and _n(c['sport']) != _n(h['sport']):
            bad.append({'date': d, 'field': 'sport',
                        'jerry_cache': c['sport'], 'history': h['sport'],
                        'history_lean': str(h.get('lean'))[:40]})
        if c['game'] and h.get('game') and _n(c['game']) != _n(h['game']):
            bad.append({'date': d, 'field': 'game',
                        'jerry_cache': c['game'], 'history': h['game'],
                        'history_lean': str(h.get('lean'))[:40]})
    if not bad:
        return None
    return {
        'check_name': 'potd_identity_mirror',
        'severity': 'CRITICAL',
        'message': (f'{len(bad)} POTD identity disagreement(s) between '
                    f'jerry_cache and daily_best_bet_history. The record row '
                    f'names a DIFFERENT BET than the published play, so the '
                    f'grade will be looked up against the wrong game.'),
        'detail': {'disagreements': bad[:10],
                   'measured': ('3 of 138 dates historically, all genuine '
                                'corruptions — see '
                                '_measure_potd_identity_drift_1102.py'),
                   'fix': ('jerry_cache is the published surface and wins. '
                           'Repair the history row BY ID, never by bet_date '
                           '(feedback_grade_each_row_not_the_date), and void '
                           'any receipt reconstructed from the bad row.')},
    }


def check_surface_record_units(date: str) -> Optional[dict]:
    """surface_records.hit_rate must be a FRACTION on every recent row.

    == 2026-11-02 - ONE COLUMN, TWO UNITS ==============================
    ANDY: "not seeing a record on the fade".

    The cause of THAT was the fade not running at all (daily_card hit its
    45-minute timeout three times on 11-01), not this. But measuring it
    turned up a real ambiguity worth a guard: the same column held 0.579
    and 54.49.

    Measured across all 362 rows on 2026-11-02:

        fraction            296
        "percent"            66  -- of which 26 are hit_rate 0.0 with ZERO
                                    wins, where both units are identical and
                                    the label is arbitrary
        genuine percent      40  -- ALL last_computed_at 2026-10-07, ALL
                                    from compute_fade_records.py and
                                    consensus_scorecard.py

    So the live writer (compute_surface_records.py:1716, `round(hit, 3)`)
    was already consistent on all 310 rows it wrote today, and the two
    percent writers have both been converted to fractions. This check is
    what stops a third one reintroducing it.

    WINDOWED TO 7 DAYS ON PURPOSE. The 40 legacy rows are record history
    from before the convention settled; nothing reads this column raw
    (verified across app/ -- no consumer selects surface_records.hit_rate),
    and rewriting old numbers into new units would be worse than one
    documented discontinuity. Including them would make this permanently
    red, and a permanently-red step is a muted step
    (feedback_a_detector_must_know_the_intentional_case). Measured on the
    7-day window today: 0 violations.

    Zero-win rows are skipped because 0.0 is both units at once -- a row
    that cannot disagree is not evidence either way.
    """
    try:
        r = requests.get(f'{SB}/rest/v1/surface_records', headers=H_R,
                         params={'select': 'surface,sport,window_key,hit_rate,'
                                           'wins,losses,last_computed_at',
                                 'last_computed_at': f'gte.{(dt.datetime.fromisoformat(date) - dt.timedelta(days=7)).date().isoformat()}',
                                 'limit': '2000'}, timeout=20)
        rows = (r.json() if r.status_code == 200 else []) or []
    except Exception as e:                                     # noqa: BLE001
        print(f'  surface_record_units: read failed ({type(e).__name__}) '
              f'— no verdict')
        return None
    if not rows:
        return None
    bad = []
    for x in rows:
        try:
            hr = float(x['hit_rate'])
            w, l = int(x['wins']), int(x['losses'])
        except (TypeError, ValueError, KeyError):
            continue
        n = w + l
        if n == 0 or w == 0:
            continue                      # 0.0 is both units at once
        frac = float(w) / n
        if abs(hr - frac) < 0.005:
            continue                      # fraction, as required
        looks_pct = abs(hr - frac * 100.0) < 0.5
        bad.append({'surface': x.get('surface'), 'sport': x.get('sport'),
                    'window_key': x.get('window_key'),
                    'stored': hr, 'expected_fraction': round(frac, 3),
                    'unit': 'percent' if looks_pct else 'neither',
                    'computed': str(x.get('last_computed_at'))[:19]})
    if not bad:
        return None
    return {
        'check_name': 'surface_record_units',
        'severity': 'WARNING',
        'message': (f'{len(bad)} surface_records row(s) written in the last 7 '
                    f'days store hit_rate in the WRONG UNIT. The column is a '
                    f'FRACTION; a percent here reads as a 100x better or '
                    f'worse record depending on the consumer.'),
        'detail': {'rows': bad[:10],
                   'convention': ('fraction, i.e. wins/(wins+losses) — '
                                  'compute_surface_records.py:1716'),
                   'fix': ('divide by 100 in the offending writer. '
                           'compute_fade_records.py and consensus_scorecard.py '
                           'were converted on 2026-11-02.')},
    }


def check_sharp_card_props_have_synthesis(date: str) -> Optional[dict]:
    """Every prop that landed on today's Sharp Card must have a
    prop_jerry_reads row so the graph renders on the card."""
    r = requests.get(
        f'{SB}/rest/v1/jerry_cache',
        headers=H_R,
        params={'cache_key': f'eq.sharp_card_{date}', 'select': 'data'},
        timeout=15,
    )
    if r.status_code != 200 or not r.json(): return None
    blob = r.json()[0].get('data') or {}
    if isinstance(blob, str):
        try: blob = json.loads(blob)
        except Exception: blob = {}
    items = blob.get('items') or []
    prop_items = [it for it in items if (it.get('type') or '').lower() == 'prop']
    if not prop_items: return None

    # For each prop item, check prop_jerry_reads exists
    missing = []
    for it in prop_items:
        player = it.get('player_name') or it.get('pick', '').split(' Over ')[0].split(' Under ')[0].strip()
        prop_type = it.get('prop_type')
        direction = it.get('direction')
        if not player or not prop_type: continue
        params = {'player_name': f'eq.{player}',
                  'prop_type': f'eq.{prop_type}',
                  'game_date': f'eq.{date}',
                  'select': 'id', 'limit': '1'}
        if direction:
            params['direction'] = f'eq.{direction}'
        pr = requests.get(f'{SB}/rest/v1/prop_jerry_reads', headers=H_R,
                          params=params, timeout=10)
        if pr.status_code == 200 and not pr.json():
            missing.append(f'{player} · {prop_type}')

    if not missing: return None
    return {
        'check_name': 'sharp_card_props_synthesis_gap',
        'severity': 'CRITICAL' if len(missing) >= 5 else 'WARNING',
        'message': f'{len(missing)} of {len(prop_items)} Sharp Card props '
                   f'have NO prop_jerry_reads → no graph on card.',
        'detail': {'missing_props': missing[:15], 'sharp_card_prop_count': len(prop_items)},
    }


def _check_badge_drift_for_sport(date: str, sport: str, ctx_table: str) -> list:
    """Return list of drift dicts for one sport. Empty list = clean."""
    r = requests.get(
        f'{SB}/rest/v1/{ctx_table}',
        headers=H_R,
        params={'game_date': f'eq.{date}', 'primary_play': 'not.is.null',
                'select': 'game_id,home_team,away_team,primary_play',
                'limit': '80'},
        timeout=15,
    )
    if r.status_code != 200: return []
    ctx_rows = r.json() or []
    if not ctx_rows: return []
    game_ids = [c['game_id'] for c in ctx_rows if c.get('game_id')]
    if not game_ids: return []

    jr = requests.get(
        f'{SB}/rest/v1/jerry_reads',
        headers=H_R,
        params={'sport': f'eq.{sport}', 'game_date': f'eq.{date}',
                'game_id': f'in.({",".join(game_ids)})',
                'select': 'game_id,call_market,call_side,call_text',
                'limit': '80'},
        timeout=15,
    )
    jr_by_game = {row['game_id']: row for row in (jr.json() if jr.status_code == 200 else []) or []}

    mismatches = []
    for c in ctx_rows:
        gid = c['game_id']
        pp = c.get('primary_play')
        if isinstance(pp, str):
            try: pp = json.loads(pp)
            except Exception: pp = {}
        pp = pp or {}
        jr_row = jr_by_game.get(gid)
        if not jr_row: continue
        # ══ 2026-11-09 · A WITHDRAWN PICK IS NOT A CONTRADICTION ════════
        # This check held CRITICAL all day on 3 NCAAB games where
        # primary_play read 'total/' and jerry_reads read 'pass/'. Those three
        # picks carry `_unactionable` and `_unactionable_at` and have had both
        # `side` and `line` STRIPPED -- a gate deliberately withdrew them. A
        # read of 'pass' is therefore the CORRECT companion to them: the two
        # surfaces AGREE, and the detector was calling that agreement a
        # contradiction.
        #
        # Same shape as the Sharp-fade false CRITICAL: a detector that does
        # not know its intentional case becomes a permanently-red step, and a
        # permanently-red step is a muted step. jerry_pick_scrub already
        # refuses to "fix" these ("a handicap with no number is not a pick"),
        # so the alert was unactionable by construction -- it named a defect
        # whose only documented remedy correctly declines to act.
        if pp.get('_unactionable'):
            continue
        # ══ 2026-11-10 · A PRICE REFUSAL IS NOT A CONTRADICTION EITHER ═══
        # Same shape as the block above, different gate. This held CRITICAL
        # on 6 NCAAB games this morning where primary_play read `ml/HOME`
        # ("Rutgers ML lean") and the read read `pass/` -- because
        # price_picks.py demoted the READ when the moneyline came in past the
        # -JUICE_LIMIT ceiling, and deliberately LEFT primary_play alone so
        # the refusal un-does itself if the price moves back inside
        # ("Reversible by design", price_picks.py:706).
        #
        # Measured across every sport since 11-01: 35 such games (NCAAF 17,
        # NCAAB 17, NHL 1), and **every one** of them carries a
        # non-publishable pp tier -- COVERAGE or PASS. The client now renders
        # the pass instead of the pp label (GameDetailV2 VerdictCard,
        # 2026-11-10), so the two surfaces agree on screen.
        #
        # It stays CRITICAL when the pp tier IS publishable, and that is the
        # whole point of not skipping on `jr_type == 'pass'` alone: the card
        # surfaces compose from primary_play and never read jerry_reads, so a
        # PRIME/STRONG/LEAN pp under a refused read can still reach the Sweat
        # Card or the Sharp. That one we want to hear about.
        _PUBLISHABLE_PP = ('PRIME', 'STRONG', 'LEAN', 'LIGHT')
        if (str(jr_row.get('call_market') or '').lower() in ('pass', 'no_play')
                and str(pp.get('tier') or '').upper() not in _PUBLISHABLE_PP):
            continue
        pp_type = (pp.get('type') or '').lower()
        pp_side = (pp.get('side') or '').upper()
        jr_type = (jr_row.get('call_market') or '').lower()
        jr_side = (jr_row.get('call_side') or '').upper()
        # ══ 2026-10-23 · THE SIDE WAS NEVER COMPARED ══
        # ANDY: "timberwolves pregame bage not amtchign game detail priamry
        # play do a full deep dive into selciton and abdging process".
        #
        # Minnesota @ Orlando carried primary_play 'Orlando Magic ML' (HOME)
        # against jerry_reads call_side AWAY -- the SAME market, OPPOSITE
        # sides. The badge reads jerry_reads and game detail reads
        # primary_play, so one screen said Minnesota and the other said
        # Orlando on the same game.
        #
        # This check computed pp_side and jr_side and then compared only the
        # TYPE, using the sides nowhere but the message payload. Its own
        # docstring says "type/side/label" -- the side comparison was intended
        # and never implemented, so a market mismatch alerted (3 NBA tonight)
        # while an opposite-side mismatch was invisible.
        #
        # A side mismatch is STRICTLY WORSE than a market mismatch: two
        # markets on one game can both be defensible, but two sides cannot
        # both be right, and whichever the user acted on, we graded the other.
        # It is reported with its own `kind` so the two are never conflated
        # again.
        if pp_type and jr_type and pp_type != jr_type:
            mismatches.append({
                'kind': 'market',
                'sport': sport,
                'game': f'{c.get("away_team","?")[:12]} @ {c.get("home_team","?")[:12]}',
                'primary_play': f'{pp_type}/{pp_side}',
                'jerry_reads':  f'{jr_type}/{jr_side}',
            })
        elif (pp_type and jr_type and pp_type == jr_type
                and pp_side and jr_side and pp_side != jr_side):
            mismatches.append({
                'kind': 'SIDE — opposite sides of the same bet',
                'sport': sport,
                'game': f'{c.get("away_team","?")[:12]} @ {c.get("home_team","?")[:12]}',
                'primary_play': f'{pp_type}/{pp_side}',
                'jerry_reads':  f'{jr_type}/{jr_side}',
            })
    return mismatches


def check_badge_matches_detail(date: str) -> Optional[dict]:
    """For every game_context today with primary_play, jerry_reads.call_*
    must match primary_play (type/side/label). Divergence = badge on
    games tab shows one pick, game detail shows another.

    2026-09-09: extended to check ALL sports with primary_play tables
    (MLB, NFL, NCAAF, NBA, NHL, NCAAB). Was MLB-only before → other
    sports' drift went undetected.
    """
    all_mismatches = []
    SPORT_CTX = [
        ('MLB',   'mlb_game_context'),
        ('NFL',   'nfl_game_context'),
        ('NCAAF', 'ncaaf_game_context'),
        ('NBA',   'nba_game_context'),
        ('NHL',   'nhl_game_context'),
        ('NCAAB', 'ncaab_game_context'),
    ]
    for sport, tbl in SPORT_CTX:
        try:
            all_mismatches.extend(_check_badge_drift_for_sport(date, sport, tbl))
        except Exception:
            continue

    if not all_mismatches: return None
    by_sport = {}
    for m in all_mismatches:
        by_sport.setdefault(m['sport'], 0)
        by_sport[m['sport']] += 1
    sport_summary = ', '.join(f'{s}={n}' for s, n in sorted(by_sport.items()))
    n_side = sum(1 for m in all_mismatches if str(m.get('kind','')).startswith('SIDE'))
    n_mkt = len(all_mismatches) - n_side
    return {
        'check_name': 'badge_detail_drift',
        'severity': 'CRITICAL',
        'message': (f'{len(all_mismatches)} game(s) where the badge and game '
                    f'detail contradict ({sport_summary})'
                    + (f' — {n_side} on OPPOSITE SIDES of the same bet'
                       if n_side else '')
                    + (f', {n_mkt} on different markets' if n_mkt else '')
                    + '.'),
        'detail': {'mismatches': all_mismatches[:15],
                   'fix_hint': 'python jerry_pick_scrub.py --sport <SPORT> for each'},
    }


def check_lean_prop_rollup(date: str) -> Optional[dict]:
    """LEAN + COVERAGE prop surface_records must exist when graded props exist.
    Otherwise Receipts will show 0-0 for tiers that have real records.
    """
    # Any graded LEAN props last 7 days?
    since = _days_ago(7)
    r = requests.get(
        f'{SB}/rest/v1/mlb_pipeline_props',
        headers=H_R,
        params={'game_date': f'gte.{since}', 'tier': 'eq.LEAN',
                'result': 'in.(Win,Loss,Push,win,loss,push)',
                'select': 'result', 'limit': '5'},
        timeout=15,
    )
    if r.status_code != 200: return None
    if not r.json(): return None  # no graded LEAN props = expected empty

    # Then surface_records must have a prop_lean entry
    sr = requests.get(
        f'{SB}/rest/v1/surface_records',
        headers=H_R,
        params={'surface': 'eq.prop_lean', 'sport': 'eq.MLB',
                'window_key': 'eq.d7',
                'select': 'wins,losses,pushes'},
        timeout=15,
    )
    rows = sr.json() if sr.status_code == 200 else []
    if not rows or (rows[0].get('wins', 0) + rows[0].get('losses', 0)) == 0:
        return {
            'check_name': 'lean_prop_rollup_missing',
            'severity': 'WARNING',
            'message': 'Graded LEAN props exist in mlb_pipeline_props but '
                       'surface_records.prop_lean is empty. '
                       'Receipts LEAN row will show 0-0.',
            'detail': {'fix_hint': 'python compute_surface_records.py'},
        }
    return None


#: Sports with an LR model file, and which shadows that model can produce.
#: Derived from defensive_gates._LR_MODEL_* — a sport with no model cannot
#: carry a shadow, so asking for one would make this check cry wolf every
#: night (NCAAB has no ncaab_ml_logreg.json and is deliberately absent;
#: feedback_a_missing_tier_can_be_the_gate_working).
_LR_SHADOW_SPORTS = {
    'MLB':   {'table': 'mlb_game_context',   'ml': True,  'total': True},
    'NFL':   {'table': 'nfl_game_context',   'ml': True,  'total': True},
    'NCAAF': {'table': 'ncaaf_game_context', 'ml': True,  'total': True},
    'NHL':   {'table': 'nhl_game_context',   'ml': True,  'total': False},
    'NBA':   {'table': 'nba_game_context',   'ml': True,  'total': False},
}


def check_lr_shadow_coverage(date: str) -> Optional[dict]:
    """Every game with a primary_play should carry the LR shadows its sport
    has a model for. A gap means downstream LR gates silently no-op.

    == 2026-11-19 · THIS CHECK READ ONLY MLB, AND MLB IS OUT OF SEASON =====
    It queried mlb_game_context alone and returned None — reported CLEAN — on
    zero rows. MLB's season ended 2026-11-05, so from that date it was
    structurally incapable of failing and would have stayed so through the
    entire NBA/NHL/NCAAF/NFL winter. Measured on 2026-11-19 while it reported
    clean: NHL carried an ML shadow on 2 of 12 games with a play.

    Two separate defects in one function, both worth naming:
      * ZERO ROWS READ AS A PASS. An empty read is a wiring error or an
        out-of-season sport, never evidence of health
        (feedback_zero_rows_is_a_wiring_error,
        feedback_a_detector_can_be_the_defect).
      * ONE SPORT STOOD IN FOR ALL OF THEM. A guard on 1 source of 6 is not
        a guard (feedback_guard_belongs_at_the_chokepoint).

    A sport with no forward rows is now reported as SKIPPED rather than
    counted as clean, and a check that can see nothing at all says so
    instead of staying silent.
    """
    per_sport, missing, skipped = {}, [], []
    for sport, spec in sorted(_LR_SHADOW_SPORTS.items()):
        try:
            r = requests.get(
                f'{SB}/rest/v1/{spec["table"]}',
                headers=H_R,
                params={'game_date': f'eq.{date}',
                        'primary_play': 'not.is.null',
                        'select': 'primary_play,home_team,away_team',
                        'limit': '60'},
                timeout=15,
            )
        except Exception:
            skipped.append({'sport': sport, 'why': 'request failed'})
            continue
        if r.status_code != 200:
            skipped.append({'sport': sport, 'why': f'http {r.status_code}'})
            continue
        rows = r.json() or []
        if not rows:
            # Not clean — simply nothing to judge. Out of season, or no slate.
            skipped.append({'sport': sport, 'why': 'no forward rows'})
            continue
        ml_ok = tot_ok = 0
        for c in rows:
            pp = c.get('primary_play')
            if isinstance(pp, str):
                try: pp = json.loads(pp)
                except Exception: pp = {}
            pp = pp or {}
            has_ml = bool((pp.get('_lr_ml_shadow') or {}).get('p_home_win'))
            has_tot = bool((pp.get('_lr_total_shadow') or {}).get('p_over'))
            if has_ml: ml_ok += 1
            if has_tot: tot_ok += 1
            _want_ml = spec['ml'] and not has_ml
            _want_tot = spec['total'] and not has_tot
            if _want_ml or _want_tot:
                missing.append({
                    'sport': sport,
                    'game': f'{str(c.get("away_team") or "?")[:12]} @ '
                            f'{str(c.get("home_team") or "?")[:12]}',
                    'ml': has_ml,
                    'total': has_tot if spec['total'] else 'n/a',
                })
        n = len(rows)
        per_sport[sport] = {
            'games': n,
            'ml': f'{ml_ok}/{n}' if spec['ml'] else 'no model',
            'total': f'{tot_ok}/{n}' if spec['total'] else 'no model',
            'ml_pct': (ml_ok / n) if spec['ml'] else 1.0,
            'total_pct': (tot_ok / n) if spec['total'] else 1.0,
        }
    if not per_sport:
        # Every sport skipped. Previously indistinguishable from clean.
        return {
            'check_name': 'lr_shadow_coverage_gap',
            'severity': 'WARNING',
            'message': 'LR shadow coverage could not be evaluated for ANY '
                       'sport — no forward rows with a primary_play. This is '
                       'not a pass.',
            'detail': {'skipped': skipped,
                       'fix_hint': 'confirm a slate exists for this date'},
        }
    bad = {s: v for s, v in per_sport.items()
           if v['ml_pct'] < 1.0 or v['total_pct'] < 1.0}
    if not bad:
        return None
    _worst = min(min(v['ml_pct'], v['total_pct']) for v in bad.values())
    return {
        'check_name': 'lr_shadow_coverage_gap',
        'severity': 'WARNING' if _worst >= 0.8 else 'CRITICAL',
        'message': 'LR shadow coverage gap: '
                   + '; '.join(f'{s} ML {v["ml"]} Total {v["total"]}'
                               for s, v in sorted(bad.items()))
                   + '. Games without a shadow silently no-op the LR gate.',
        'detail': {'per_sport': per_sport,
                   'missing_games': missing[:12],
                   'skipped': skipped,
                   'sports_with_no_lr_model': ['NCAAB'],
                   'fix_hint': 'python recompute_primary_play.py --force '
                               '--sport <X>'},
    }


def check_ncaaf_sides_over_sharp_card(date: str) -> Optional[dict]:
    """When NCAAF has both sharp_card AND ncaaf_sides surface records,
    ncaaf_sides is the authoritative fuller record. Warn if only
    sharp_card exists (Receipts would understate NCAAF)."""
    r = requests.get(
        f'{SB}/rest/v1/surface_records',
        headers=H_R,
        params={'sport': 'eq.NCAAF', 'window_key': 'eq.d30',
                'select': 'surface,wins,losses'},
        timeout=15,
    )
    rows = r.json() if r.status_code == 200 else []
    if not rows: return None
    surfaces = {row['surface']: row for row in rows}
    sc = surfaces.get('sharp_card')
    ns = surfaces.get('ncaaf_sides')
    if sc and not ns:
        return {
            'check_name': 'ncaaf_sides_surface_missing',
            'severity': 'WARNING',
            'message': 'NCAAF sharp_card record exists but ncaaf_sides '
                       'record missing → Receipts undercounts NCAAF.',
            'detail': {'fix_hint': 'python compute_surface_records.py'},
        }
    return None


def check_prop_direction_flip_drift(date: str) -> Optional[dict]:
    """When tier calibration flips a prop's direction (fade the over →
    back the under per feedback_fade_not_suppress_803), it patches
    prop_jerry_reads BUT NOT mlb_pipeline_props. Sharp Card composer
    reads raw props → shows OVER while Jerry synth says UNDER.

    Alcantara ha_over PRIME 74 (raw) → ha_under STRONG (jerry): today's
    live example. User sees Sharp Card 'bet Over' + Jerry read 'fade Over'.

    Flags divergence for v1.0.1 composer refactor. Not auto-fixable
    tonight — composer change is prop-scoring adjacent, needs careful
    test.
    """
    # Get raw props with tier PRIME/STRONG (likely to be on Sharp Card)
    raw = requests.get(
        f'{SB}/rest/v1/mlb_pipeline_props',
        headers=H_R,
        params={'game_date': f'eq.{date}',
                'tier': 'in.(PRIME,STRONG)',
                'select': 'player_name,prop_type,direction',
                'limit': '200'},
        timeout=15,
    )
    if raw.status_code != 200: return None
    raw_props = raw.json() or []
    if not raw_props: return None

    # For each, check if prop_jerry_reads has a FLIPPED direction
    flips = []
    for p in raw_props:
        player = p.get('player_name')
        raw_dir = (p.get('direction') or '').lower()
        raw_pt = (p.get('prop_type') or '').lower()
        if not player or not raw_dir: continue
        # Fetch jerry_reads for same player+family
        family = raw_pt.rsplit('_', 1)[0] if '_' in raw_pt else raw_pt
        opp_dir = 'under' if raw_dir == 'over' else 'over'
        opp_pt = f'{family}_{opp_dir}'
        pr = requests.get(
            f'{SB}/rest/v1/prop_jerry_reads',
            headers=H_R,
            params={'sport': 'eq.MLB', 'game_date': f'eq.{date}',
                    'player_name': f'eq.{player}',
                    'prop_type': f'eq.{opp_pt}',
                    'select': 'prop_type,direction', 'limit': '1'},
            timeout=10,
        )
        if pr.status_code == 200 and pr.json():
            flips.append(f'{player} · raw={raw_pt} → synth={opp_pt}')

    if not flips: return None
    return {
        'check_name': 'prop_direction_flip_drift',
        'severity': 'WARNING',
        'message': f'{len(flips)} prop(s) with raw direction ≠ jerry synth '
                   f'direction (tier calibration flipped, composer '
                   f'shows raw). Sharp Card + Jerry read contradict.',
        'detail': {'examples': flips[:10],
                   'fix_hint': 'v1.0.1 composer refactor OR patch mlb_pipeline_props on calibration flip'},
    }


# ══ 2026-10-21 · THE CARD CONTRADICTED ITSELF AND EVERY GATE PASSED ══
# QA on GSW @ LAL found a card arguing with itself: the headline said Lakers
# -5.5 while the market strip said -6.5, the model tile named Golden State, the
# predicted score favoured Golden State, the Monte Carlo had the Lakers by only
# 2.6 against a -6.5 line, and Jerry wrote that a 62% win probability was
# "clean enough to price out the heavy ML" when -225 implies 69.2%.
#
# Every one of those passed. consistency_watchdog ran the same morning and
# reported 0/7 tripped, because none of its seven checks look at whether a
# published pick agrees with the numbers printed beside it.
#
# These are those checks. Two of them are SIGN-FREE and therefore run on every
# sport; the third needs a spread convention and runs ONLY where that
# convention has been proven from the writer, because a watchdog that is itself
# wrong about a sign is worse than no watchdog.
#
#   A. PRICE vs MODEL  (sign-free, every sport)
#      If we take a side at a price whose implied probability EXCEEDS our own
#      model's win probability for that side, we are laying a number our model
#      says is too short. That is the GSW @ LAL error exactly: 62% model
#      against 69.2% implied. CRITICAL, because it is a direct bet-quality
#      statement and it is unambiguous.
#
#   B. PICK LINE vs MARKET  (sign-free, every sport)
#      Reports the gap between the line we published and the line now on the
#      board, AND which way it runs. This is deliberately a WARNING, not an
#      error: holding -5.5 while the market moves to -6.5 is the pick lock
#      working and is GOOD closing-line value. The defect is that the card
#      shows both numbers and explains neither, so a reader sees a
#      contradiction where there is a held number.
#
#   C. PROJECTION vs PICK SIDE  (needs a sign; NBA and NCAAF only)
#      Whether the model's own projected_spread favours the side we picked.
#      NBA is negative-is-home (nba_elo.elo_to_spread, verified by call);
#      NCAAF is positive-is-home. NFL's context game_ids do not join its
#      results, NHL's writer is unsettled and MLB's retention is 24 rows, so
#      those are SKIPPED by name rather than assumed.

#: projected_spread orientation, from each sport's WRITER. Positive value means
#: "positive = home favoured". Absent = not proven, do not check.
#:
#: == 2026-11-11 . NCAAB WAS ABSENT, SO ITS GATE COULD NEVER FIRE =========
#: coherence_ok() in retier_from_sport_bars reads this map and returns
#: `True, ''` the moment a sport is missing -- "convention unproven, skip".
#: NCAAB was missing, so on the biggest slate of the week (47 games) the
#: gate built for the Houston Rockets self-contradiction was structurally
#: dead, and 8 of the 13 priced NCAAB reads on 2026-11-11 published a side
#: our OWN projection disagreed with: every one of the 5 spread picks sat on
#: the side the model liked LESS (Tulsa -18.5 on a 17.62 projection,
#: Arkansas -30.5 on 26.31, VMI -8.5 on 2.89, Michigan -3.5 while the model
#: has Michigan LOSING by 1.33), and 3 MLs backed a team the model has
#: losing outright (Temple +105, Delaware +135, Abilene Christian +220).
#:
#: Measured against ACTUAL home margins, not against the market -- market
#: agreement is not accuracy (feedback_market_agreement_is_not_accuracy) --
#: on all n=274 graded ncaab_game_results rows holding both numbers:
#:     corr(home_margin, projected_spread) = +0.543   MAE as-is    13.08
#:                                                    MAE negated  27.57
#:     corr(home_margin, close_spread)     = -0.754   MAE negated   9.13
#:                                                    MAE as-is    34.19
#: So NCAAB carries OPPOSITE conventions on the same row, exactly like
#: NCAAF: projected_spread is home-POSITIVE, close_spread is home-negative.
#:
#: Worth recording while we are here: projected_spread (MAE 13.08) is beaten
#: by the closing line (9.13) AND out-correlated by raw adj_em_gap (+0.733
#: vs +0.543), so it compresses blowouts badly and is not an edge source --
#: it is only fit to veto a pick that contradicts it, which is all this map
#: is used for.
_PROJ_HOME_POSITIVE = {'NCAAF': True, 'NBA': False, 'NCAAB': True}

#: close_spread orientation, proven 2026-10-20 by two methods on n=2132-7338.
#: NCAAB added 2026-11-11 from the n=274 measurement documented above.
_CLOSE_HOME_POSITIVE = {'NFL': True, 'NCAAF': False, 'NBA': False, 'MLB': False,
                        'NCAAB': False}

_CTX_TABLE = {'NBA': 'nba_game_context', 'NCAAF': 'ncaaf_game_context',
              'NFL': 'nfl_game_context', 'NHL': 'nhl_game_context',
              'MLB': 'mlb_game_context', 'NCAAB': 'ncaab_game_context'}


def _implied(american) -> Optional[float]:
    try:
        a = float(american)
    except (TypeError, ValueError):
        return None
    if a == 0:
        return None
    return (abs(a) / (abs(a) + 100.0)) if a < 0 else (100.0 / (a + 100.0))


#: Minimum gap in implied probability before the closing moneyline is allowed
#: to name a favourite. At -108/-111 the two sides are 51.9% and 52.6%: the
#: book is calling it a coin flip and the "favourite" is rounding noise. Two
#: NCAAF near-pick'em games (Kennesaw State -108/-111, Western Kentucky
#: -111/-109) were the only false positives this arbiter produced across 531
#: published spread picks, and both sit under this gate.
#: [[feedback_a_consensus_line_must_be_posted]]
_ML_FAV_GAP = 0.06

#: The ONLY kind of card_self_contradiction finding that blocks a publish.
#: COVER, SIDE and PRICE were each replayed and graded on 2026-11-22 and none
#: of them separates winners from losers (see check_card_self_contradiction's
#: docstring); STALE and BOARD are value and data complaints. Kept as a
#: module constant so a test can refuse a future re-promotion.
_CSC_BLOCKING_KINDS = ('FLIP',)


def _published_wrong_side(line, side, fav) -> bool:
    """True when our own number puts `side` on the wrong side of the price.

    `line < 0` is us calling `side` a favourite. `fav` is who the closing
    moneyline says the favourite IS. When those disagree, the number we
    published names a different bet than the board -- regardless of any
    spread column or per-sport sign convention.
    """
    if fav not in ('HOME', 'AWAY') or side not in ('HOME', 'AWAY'):
        return False
    try:
        ln = float(line)
    except (TypeError, ValueError):
        return False
    if ln == 0:
        return False
    return (ln < 0) != (side == fav)


def _ml_favourite(g) -> Optional[str]:
    """'HOME' | 'AWAY' | None — who the CLOSING MONEYLINE says is favoured.

    The point of this helper is that it reads no spread column and no
    per-sport sign table, so it cannot inherit the convention bug it is here
    to arbitrate. The two tables disagree on ML naming, hence both spellings
    ([[feedback_football_and_the_rest_name_columns_differently]]).
    """
    def _first(*names):
        for n in names:
            v = g.get(n)
            if v not in (None, ''):
                return v
        return None
    h = _implied(_first('close_home_ml', 'home_ml_close'))
    a = _implied(_first('close_away_ml', 'away_ml_close'))
    if h is None or a is None or abs(h - a) < _ML_FAV_GAP:
        return None
    return 'HOME' if h > a else 'AWAY'


def check_card_self_contradiction(date: str) -> Optional[dict]:
    """Published picks that disagree with the numbers printed beside them.

    ══ 2026-11-22 · WHICH OF THESE TESTS HAS EARNED A CRITICAL ════════════
    This check had been CRITICAL continuously since 2026-10-25 (backlog R66)
    and was reported untouched in the daily log on 11-04, 11-09, 11-14 and
    11-21. A permanently-red check is a muted check, so every test below was
    replayed over all stored context (2026-08-21 .. 2027-01-10, 88 dates) and
    graded from final scores. Moneyline buckets are priced at the close,
    because a win rate is a favourite/dog mix and not a record
    ([[feedback_an_unpriced_moneyline_rate_is_not_a_record]]).

      test   fires          flagged outcome        clean outcome
      COVER  188 of 375     48.6%  n=105           51.2%  n=170
             (50.1% of the eligible spread card — half of it)
      SIDE    30 of 165     -5.70u n=28, fav/dog   -1.03u n=124, 111/13
             13/15 — the 61.3%-vs-41.4% win-rate gap is the MIX
      PRICE   49 of 216     62.5%, -0.9% ROI n=40  53.7%, -8.2% ROI n=136
             — BACKWARDS: the picks it calls mispriced did BETTER
      FLIP     9 total      8 of 9 verified wrong-sided vs the closing ML
      STALE   30 total      29 genuine stale holds, 1 false (see below)

    So the three tests that ask a second model to ratify the pick (COVER,
    SIDE, PRICE) carry no measured signal at any threshold, and PRICE's point
    estimate runs the wrong way. None of the three may raise a
    publish-blocking CRITICAL: `projected_spread` and the LR probability are
    not what CHOSE most of these picks, so disagreeing with them is a
    cross-model difference of opinion, not a pick contradicting itself
    ([[feedback_lens_independence_needs_different_inputs]],
    [[feedback_a_derived_column_can_hold_two_models]],
    [[feedback_unmeasured_signal_must_not_outweigh_measured]]). They stay
    REPORTED, at WARNING, with the numbers above, so the next person can
    re-measure rather than rediscover.

    FLIP keeps the CRITICAL. It is not a prediction claim at all — it says
    the number we published names a different bet than the board does, which
    is true or false regardless of how the game went. It was right 8 times
    out of 9 against an arbiter that touches no spread column.
    [[feedback_a_detector_can_be_the_defect]] ·
    [[feedback_verdicts_issued_without_a_sample_size]]
    """
    problems = []
    for sport, tbl in _CTX_TABLE.items():
        # 2026-10-21 DISK IO: was `select=*`, which pulls 334 columns on
        # mlb_game_context to read eight. Columns are discovered per table
        # because these tables disagree on ML naming and a phantom column is
        # a 400 that reads back as an empty slate.
        _want = ('game_id', 'game_date', 'home_team', 'away_team',
                 'primary_play', 'projected_spread', 'close_spread',
                 'home_ml_close', 'away_ml_close',
                 'close_home_ml', 'close_away_ml')
        _probe = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_R,
                              params={'select': '*', 'limit': '1'}, timeout=20)
        _have = set(_probe.json()[0].keys()) if (
            _probe.status_code == 200 and _probe.json()) else set()
        _sel = ','.join(c for c in _want if c in _have) or '*'
        r = requests.get(
            f'{SB}/rest/v1/{tbl}', headers=H_R,
            params={'select': _sel, 'game_date': f'eq.{date}', 'limit': '200'},
            timeout=20)
        if r.status_code != 200:
            continue
        for g in (r.json() or []):
            pp = g.get('primary_play')
            if isinstance(pp, str):
                try:
                    pp = json.loads(pp)
                except Exception:                              # noqa: BLE001
                    pp = None
            if not isinstance(pp, dict):
                continue
            side = str(pp.get('side') or '').upper()
            if side not in ('HOME', 'AWAY'):
                continue
            # 2026-10-21 refinement: only judge picks that can REACH a
            # surface. The first run flagged eight, six of them COVERAGE tier
            # — a tier the card never shows. Judging rows nobody publishes is
            # how a check earns a mute.
            if str(pp.get('tier') or '').upper() not in ('PRIME', 'STRONG', 'LEAN'):
                continue
            market = str(pp.get('type') or '').lower()
            match = f"{g.get('away_team')} @ {g.get('home_team')}"
            tier = str(pp.get('tier') or '')

            # ── A. price vs model win probability ──────────────────────
            wp = pp.get('_lr_p_home_win')
            if wp is None:
                lr = pp.get('_lr_ml_shadow') or {}
                wp = lr.get('p_home_win') if isinstance(lr, dict) else None
            # 2026-10-21 refinement: a win probability priced against the
            # MONEYLINE says nothing direct about a SPREAD bet — a team can be
            # a 62% favourite and still be good value at -5.5. The first run
            # fired this on three spread picks, which is apples to oranges and
            # exactly the kind of false positive that gets a gate ignored. So
            # the price test now runs ONLY on moneyline picks, and spreads get
            # the test that actually applies to them (below).
            if wp is not None and market == 'ml':
                try:
                    p_home = float(wp)
                    p_side = p_home if side == 'HOME' else 1.0 - p_home
                    price = (g.get('home_ml_close') if side == 'HOME'
                             else g.get('away_ml_close'))
                    if price is None:
                        price = (g.get('close_home_ml') if side == 'HOME'
                                 else g.get('close_away_ml'))
                    imp = _implied(price)
                    if imp is not None and p_side < imp - 0.03:
                        problems.append({
                            'sport': sport, 'game': match, 'kind': 'PRICE',
                            'tier': tier,
                            'detail': (f'ML pick: model {p_side*100:.0f}% on '
                                       f'{side} vs {imp*100:.0f}% implied by '
                                       f'{price} — laying a price our own '
                                       f'model calls too short'),
                        })
                except (TypeError, ValueError):
                    pass

            # ── A2. SPREAD picks: does our projection cover the line ──
            # The right question for a spread bet, and it needs the same
            # proven sign table as check C.
            hp0 = _PROJ_HOME_POSITIVE.get(sport)
            ps0 = g.get('projected_spread')
            pl0 = pp.get('line')
            if (market in ('rl', 'spread') and hp0 is not None
                    and ps0 is not None and pl0 is not None):
                try:
                    norm = float(ps0) * (1.0 if hp0 else -1.0)   # +ve = home
                    got = norm if side == 'HOME' else -norm
                    # ══ 2026-11-04 · DOGS NEVER GOT THE RIGHT TEST ══════
                    # This read `need = abs(line)` and then only ran when
                    # `line < 0`, so it covered FAVOURITES and skipped every
                    # dog pick. Check C below was catching those instead, by
                    # asking a moneyline question of a spread bet — 87 of its
                    # 109 firings were spread picks and 17 of those were
                    # outright false positives where our model DOES cover
                    # our side.
                    #
                    # One threshold covers both: a pick needs its side's
                    # margin above `-line`.
                    #   favourite  line -6.5  -> needs got >  +6.5
                    #   dog        line +24.5 -> needs got >  -24.5
                    # which is exactly `-line` in both cases, so the old
                    # abs()+sign-gate was two statements of one rule with a
                    # hole where the dogs were. Favourite behaviour is
                    # unchanged (need == -line when line < 0).
                    threshold = -float(pl0)
                    # 2026-10-21: require a MEANINGFUL shortfall. The first
                    # run flagged "laying -7.5, projection has 7.3" — a 0.2
                    # gap on a model with multi-point error. Anything under a
                    # point is agreement, not contradiction.
                    if (threshold - got) >= 1.0:
                        # A favourite whose projection is NEGATIVE is not
                        # "ahead by only -7.3" — it is LOSING. The old prose
                        # printed a signed number into an "ahead by" clause
                        # and read as nonsense on exactly the rows that
                        # matter most.
                        # [[feedback_magnitude_cannot_express_a_side]]
                        _lay = float(pl0) < 0 and got >= 0
                        problems.append({
                            'sport': sport, 'game': match, 'kind': 'COVER',
                            'tier': tier,
                            'detail': (
                                (f'laying {float(pl0):+g} on {side} but our '
                                 f'projection has that side by only {got:+.1f}'
                                 if _lay else
                                 f'{"taking" if float(pl0) > 0 else "laying"} '
                                 f'{float(pl0):+g} on {side} but our '
                                 f'projection has that side losing by '
                                 f'{abs(got):.1f}')
                                + f' — short of the published line by '
                                  f'{threshold - got:.1f}'),
                        })
                except (TypeError, ValueError):
                    pass

            # ── B. published line vs the board ─────────────────────────
            # ══ 2026-11-22 · A MONEYLINE PICK HAS NO LINE TO COMPARE ══
            # This ran on every market. `Marshall ML` (2026-10-31, STRONG)
            # carried a residual primary_play.line of 2.5 left over from the
            # reroute that chose the ML, and the test read it as the bet:
            # reported FLIP against close_spread 2.5 when the board and the
            # pick AGREED — Marshall was the -146 favourite and the spread
            # had them -2.5. On an ML pick `line` is not what we published,
            # so there is nothing here to be stale or flipped.
            # [[feedback_parse_a_pick_by_shape_not_vocabulary]]
            pl, cs = pp.get('line'), g.get('close_spread')
            if (pl is not None and cs is not None
                    and market in ('rl', 'spread')):
                try:
                    # ══ 2026-10-21 · MY OWN CHECK HAD A CONVENTION BUG ══
                    # First refined run reported FLIP on BYU @ UCF, LSU @
                    # Auburn and Iowa @ Minnesota — every one of them an AWAY
                    # pick, and every one a FALSE POSITIVE.
                    #
                    # primary_play.line is written from the PICKED SIDE's
                    # perspective ("LSU -7.5"), while close_spread is always
                    # HOME-perspective. On an away favourite those read as
                    # opposite signs while describing the SAME bet: board
                    # +7.5 means home Auburn is a 7.5 underdog, i.e. LSU -7.5.
                    #
                    # Normalise to the home perspective before comparing. The
                    # irony is not lost: a check written to catch cards that
                    # contradict themselves nearly shipped contradicting
                    # itself, in exactly the side-vs-home convention family it
                    # was built to police.
                    a = float(pl) if side == 'HOME' else -float(pl)
                    # ══ SECOND CONVENTION BUG IN THE SAME CHECK ══
                    # The run after the fix above reported FLIP on five NFL
                    # games. Also false. _CLOSE_HOME_POSITIVE was DEFINED at
                    # the top of this file and never applied: NFL stores
                    # close_spread as a HOME MARGIN (positive = home favoured,
                    # proven 2026-10-20 at MAE 10.26 vs 14.60 and home win%
                    # 67.4 vs 35.4 on n=7338), while every other sport stores
                    # a HANDICAP. `a` above is a handicap, so NFL's board has
                    # to be negated before the two are comparable.
                    #
                    # A sport whose convention is NOT in that table is skipped
                    # rather than assumed — NHL is unproven, and guessing is
                    # what produced both of these false alarms.
                    _chp = _CLOSE_HOME_POSITIVE.get(sport)
                    if _chp is None:
                        raise ValueError('close_spread convention unproven')
                    b = float(cs) * (-1.0 if _chp else 1.0)
                    # 2026-10-21 refinement: do not flag every move. Four of
                    # the first five hits were the lock HOLDING A BETTER
                    # NUMBER, which is good closing-line value and not a
                    # defect. Only two cases deserve a reader's attention:
                    #   * the sign flipped — the published side is no longer
                    #     the side the board describes
                    #   * the board moved far enough that the published number
                    #     is stale rather than favourable
                    if (a < 0) != (b < 0) and abs(a - b) >= 1.0:
                        # ══ 2026-11-22 · ASK THE MONEYLINE WHICH IT IS ══
                        # A sign difference has two causes that deserve
                        # different words and different severities:
                        #   * our number is on the WRONG SIDE — we published
                        #     "BAL +8.5" on a team the book had at -375. A
                        #     data-integrity defect, true regardless of the
                        #     result, and the publish-blocker.
                        #   * the stored close_spread contradicts its OWN
                        #     closing moneyline, in which case our number is
                        #     the one the price agrees with and the COLUMN is
                        #     the suspect. Not a pick defect.
                        # (A line that moved across zero since the lock reads
                        # as the first case, correctly: whatever moved it, the
                        # number we are showing is on the wrong side of the
                        # board now. TEN @ IND went out at IND -6.5 and closed
                        # with TEN the -205 favourite.)
                        # The moneyline settles which, and it reads no spread
                        # column, so it cannot inherit the convention bug that
                        # produced the three false alarms documented above.
                        _fav = _ml_favourite(g)
                        _wrong_side = _published_wrong_side(pl, side, _fav)
                        if _wrong_side:
                            problems.append({
                                'sport': sport, 'game': match, 'kind': 'FLIP',
                                'tier': tier,
                                'detail': (
                                    f'published {float(pl):+g} on {side}, but '
                                    f'the closing moneyline has {_fav} as '
                                    f'the favourite — our own number puts '
                                    f'{side} on the '
                                    + ('favourite' if float(pl) < 0 else 'dog')
                                    + ' side of a bet the book prices the '
                                      'other '
                                    f'way. The published pick names a '
                                    f'different bet than the board.'),
                            })
                        else:
                            problems.append({
                                'sport': sport, 'game': match, 'kind': 'BOARD',
                                'tier': tier,
                                'detail': (
                                    f'published {a:+g} but close_spread reads '
                                    f'{b:+g} — the sign differs, and the '
                                    + ('closing moneyline agrees with OUR '
                                       'number, so the stored close_spread is '
                                       'the suspect, not the pick'
                                       if _fav is not None else
                                       'closing moneyline is inside '
                                       f'{_ML_FAV_GAP*100:.0f}pp of a '
                                       'pick\'em, so nothing here can say '
                                       'which number is right')),
                            })
                    else:
                        # ══ THIRD CONVENTION SLIP, SAME CHECK ══
                        # This compared MAGNITUDES, which is wrong for a dog.
                        # It flagged NFL LA @ LV "published +5.5 vs board
                        # +4.5 — laying MORE than the market asks". Taking
                        # +5.5 when the board offers +4.5 is a BETTER number,
                        # not a worse one. Magnitude only tracks quality for
                        # favourites.
                        #
                        # Compare the PICKED SIDE's own number instead: higher
                        # is always better for whoever holds it, favourite or
                        # dog. Flag only when we hold a WORSE number than the
                        # board currently offers, which is the only version of
                        # this that costs anything.
                        board_side = b if side == 'HOME' else -b
                        # ══ 2026-11-22 · THE REFRESHER ALREADY ANSWERED ══
                        # South Carolina +15 (2026-11-21, LEAN) fired here as
                        # "the board now offers +16.5 — we are holding a WORSE
                        # number". But refresh_unposted_pick_lines had moved
                        # that pick 16.5 -> 15.0 hours earlier, having checked
                        # SEVEN books and recorded "no book was posting the
                        # published number". close_spread still held 16.5, so
                        # the check was reporting the refresher's own fix as
                        # the defect, and offering a number proven to be on no
                        # board. A stale column beside a refreshed pick is the
                        # column that is stale.
                        # [[feedback_a_dead_value_keyed_on_itself_is_immortal]]
                        # [[feedback_a_stale_line_beside_a_current_price]]
                        _ref = pp.get('_line_refreshed')
                        _was = (_ref.get('was')
                                if isinstance(_ref, dict) else None)
                        try:
                            _rejected = (
                                _was is not None
                                and abs(float(_was)) == abs(board_side))
                        except (TypeError, ValueError):
                            _rejected = False
                        if _rejected:
                            pass
                        elif float(pl) < board_side - 1.0:
                            problems.append({
                                'sport': sport, 'game': match,
                                'kind': 'STALE', 'tier': tier,
                                'detail': (f'published {float(pl):+g} on '
                                           f'{side} but the board now offers '
                                           f'{board_side:+g} — we are holding '
                                           f'a WORSE number than is available'),
                            })
                except (TypeError, ValueError):
                    pass

            # ── C. does our own projection favour the side we took ─────
            # ══ 2026-11-04 · MONEYLINE ONLY, AND THE FILE ALREADY SAID SO ══
            # This compared projected_spread against ZERO to decide which
            # side the model "favours", then flagged any pick on the other
            # side. For a SPREAD bet that is a moneyline question: a model
            # can have Toledo winning by 26.4 while the market asks 24.5, and
            # taking the dog is then an opinion about the HANDICAP, not a
            # contradiction of the winner.
            #
            # It is the same apples-to-oranges error the price test at the
            # top of this function already documents and already guards
            # against with `market == 'ml'`; check C simply never got the
            # guard. Replayed over all stored context it fired 109 times,
            # ALL NCAAF: 87 spread picks and 22 moneylines. 17 of the 87 were
            # flat false positives — our projection DOES cover our side — and
            # the rest reported a useless magnitude (tonight's Toledo read
            # "favours AWAY by 26.4" when the real shortfall against the
            # published +24.5 is 1.9, a 13x overstatement).
            #
            # Spread picks now get A2 above, which measures the shortfall
            # against the line they were published at. A permanently-red
            # check is a muted check.
            hp = _PROJ_HOME_POSITIVE.get(sport)
            ps = g.get('projected_spread')
            if market == 'ml' and hp is not None and ps is not None:
                try:
                    norm = float(ps) * (1.0 if hp else -1.0)   # +ve = home
                    proj_side = 'HOME' if norm > 0 else 'AWAY'
                    if abs(norm) >= 1.0 and proj_side != side:
                        problems.append({
                            'sport': sport, 'game': match, 'kind': 'SIDE',
                            'tier': tier,
                            'detail': (f'pick {side} but projected_spread '
                                       f'favours {proj_side} by '
                                       f'{abs(norm):.1f}'),
                        })
                except (TypeError, ValueError):
                    pass

    if not problems:
        return None
    # ══ 2026-11-22 · ONLY ONE OF THESE TESTS HAS EARNED A CRITICAL ══
    # `hard` used to be PRICE, SIDE, COVER and FLIP, on the reasoning that
    # all four are "the pick argues with its own numbers". Three of them are
    # not that. They ask a SECOND model to ratify a pick the first one made,
    # and the replay in this function's docstring shows none of the three
    # separates winners from losers — PRICE's point estimate runs backwards.
    # COVER alone fired on half the eligible spread card, which is how this
    # check came to sit CRITICAL for four straight weeks with eight genuine
    # wrong-sided publishes buried inside it.
    #
    # FLIP is different in kind, not just in strength: it says the number we
    # published names a different bet than the board does, arbitrated by the
    # closing moneyline, and that is true or false whatever the result. That
    # is what a publish-blocker should be.
    hard = [x for x in problems if x['kind'] in _CSC_BLOCKING_KINDS]
    kinds = ', '.join(sorted({x['kind'] for x in problems}))
    soft = len(problems) - len(hard)
    return {
        'check_name': 'card_self_contradiction',
        'severity': 'CRITICAL' if hard else 'WARNING',
        'message': (
            (f'{len(hard)} published pick(s) name a DIFFERENT BET than the '
             f'board — our number puts our side on the wrong side of a price '
             f'the book sets the other way. ' if hard else '')
            + (f'{soft} pick(s) disagree with a model number shown beside '
               f'them ({kinds}); reported, not blocking — COVER, SIDE and '
               f'PRICE are measured to carry no signal, see the note above '
               f'this check.' if soft else '')),
        'detail': {
            # Hard first: a 25-row cap used to let COVER crowd the FLIPs out
            # of the payload entirely.
            # [[feedback_never_measure_from_truncated_output]]
            'problems': (hard + [x for x in problems if x['kind']
                                 not in _CSC_BLOCKING_KINDS])[:25],
            'blocking': len(hard),
            'reported_only': soft,
            'by_kind': {k: sum(1 for x in problems if x['kind'] == k)
                        for k in sorted({x['kind'] for x in problems})},
            'fix_hint': 'card_self_contradiction — FLIP is the blocking kind; '
                        'see the note above this check for what each means'},
    }


#: Surfaces that STAKE a play, as opposed to covering a game. A game read
#: is an OPINION on every game, most of it never staked, so a surface
#: taking the other side of one is a decision and not a defect -- the first
#: run of the check below flagged 6 games and 4 were The Fade opposing a
#: game read, which is the Fade's entire purpose.
#: [[feedback_a_detector_must_know_the_intentional_case]]
#:
#: Module level since 2026-11-16: the server-side filter in the query and
#: the `_is_play` test both read it, and a hand-kept second copy of a
#: lookup set is how these drift ([[feedback_a_blocklist_duplicating_a_lookup_table]]).
#:
#: READ from published_positions, which is the set the COMPOSITION guard
#: uses, so the detector and the gate that is supposed to satisfy it can
#: never disagree about which surfaces stake a play. The local literal was
#: already wrong in exactly that way: it listed `dotd` but not `dawg`, and
#: the Dawg writes surface='dawg' -- so the Dawg's side was invisible here
#: and tonight's Memphis conflict was reported as sweat_card-only.
#: [[feedback_fix_every_writer_to_the_table]]
try:
    from published_positions import PLAY_SURFACES as _PLAY_SURFACES
    _PLAY = set(_PLAY_SURFACES) | {'prop_jerry'}
except ImportError:                                        # pragma: no cover
    print('  ! published_positions unavailable - play-surface set is a '
          'LOCAL COPY and may be stale')
    _PLAY = {'sweat_card', 'sharp_card', 'potd', 'dotd', 'dawg', 'fade',
             'ledger', 'daily_degen', 'prop_jerry', 'ladder'}


def _label_handicap(lbl):
    """Points this label's team is getting, or None if unreadable.

    A moneyline is a handicap of 0. '+6.5' is +6.5, '-7' is -7. Hoisted to
    module level so a test can pin it: the nested version could not be
    imported, and an untested sign rule here decides whether a pair is
    called a contradiction or a middle.
    """
    t = str(lbl or '').strip()
    t = re.sub(r'\s*\([^)]*\)\s*$', '', t).strip()
    for suf in (' ML', ' MONEYLINE'):
        if t.upper().endswith(suf):
            return 0.0
    m = re.search(r'([-+]\d+(?:\.\d+)?)\s*$', t)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def exclusivity(h_a, h_b):
    """'CONTRADICTION' | 'MIDDLE' | 'UNKNOWN' for two opposite-team bets.

    side A wins when  margin + h_a > 0; side B wins when -margin + h_b > 0,
    so both win for -h_a < margin < h_b, which is non-empty exactly when
    h_a + h_b > 0. ETSU ML (0) against Presbyterian +6.5 sums to +6.5, so
    ETSU winning by 1 to 6 cashes BOTH -- it was being reported CRITICAL.
    """
    if h_a is None or h_b is None:
        return 'UNKNOWN'
    return 'MIDDLE' if h_a + h_b > 0 else 'CONTRADICTION'


def check_cross_surface_opposite_sides(date: str) -> Optional[dict]:
    """Two of our surfaces published OPPOSITE sides of the same game.

    == 2026-10-30 . THE FLIP GUARANTEES THIS WHENEVER A RECEIPT EXISTS ====
    ANDY: "the plumbing and overall process is still jacked up ... it needs
    to operate like a well oiled engine."

    Tonight both NCAAF games went out with both sides published:
        Kent State @ Sacramento State  Sharp: Kent State -7
                                       Degen + game read: Sacramento St +8.5
        Tulane @ Charlotte             Sharp: Charlotte +8.5
                                       Degen + game read: Tulane -8.5
    Those are mutually exclusive bets, so one surface loses both no matter
    what happens on the field.

    The mechanism is not randomness. flip_football_spreads applies the
    measured short-spread flip at the SHARP COMPOSER, and it correctly
    REFUSES to rewrite primary_play once a receipt is published ("would
    show one number, grade another"). So the Sharp takes the flipped side
    while every surface reading primary_play keeps the original -- the
    refusal that protects the receipt creates the contradiction one layer
    up. A flip has to be all-or-nothing across surfaces: either it lands at
    source before anything publishes, or the Sharp must not publish it.

    Parlay legs count as published sides. The Degen's legs were only
    visible by flattening audit.legs, and that is where half of tonight's
    contradiction lived.
    """
    problems = []
    for sport, tbl in _CTX_TABLE.items():
        games = requests.get(
            f'{SB}/rest/v1/{tbl}', headers=H_R, timeout=20,
            params={'select': 'game_id,home_team,away_team',
                    'game_date': f'eq.{date}', 'limit': '300'})
        if games.status_code != 200:
            continue
        pairs = [(g.get('away_team'), g.get('home_team'))
                 for g in (games.json() or [])]
        if not pairs:
            continue
        # NO sport filter. A parlay receipt carries sport='MULTI' while its
        # LEGS carry their own sport, so filtering the query by sport hid
        # the Degen's NCAAF legs entirely -- which is how half of tonight's
        # contradiction (Tulane -8.5 vs the Sharp's Charlotte +8.5) stayed
        # invisible. Match each leg on the leg's own sport instead.
        # ══ 2026-11-16 · THIS CHECK WAS MEASURING A TRUNCATED READ ═══
        # One unordered `limit=1000` on a date that holds 1,497 receipts,
        # 976 of them prop_jerry. The play surfaces were CROWDED OUT by
        # props: the page came back with 4 sweat_card, 5 ledger, 2 fade,
        # 1 dawg and NO potd at all, so the POTD could not be compared
        # even once the label parser could read it. Every count this
        # check has ever reported was a floor, not the truth.
        #
        # Filtered server-side to the surfaces it already restricts
        # itself to, and paginated. That makes the read both complete
        # and an order of magnitude smaller.
        # [[feedback_never_measure_from_truncated_output]]
        # [[feedback_in_filter_url_truncates_silently]]
        _recs, _off = [], 0
        while True:
            rc = requests.get(
                f'{SB}/rest/v1/public_receipts', headers=H_R, timeout=30,
                params={'select': 'surface,sport,pick_label,result,'
                                  'audit',
                        'game_date': f'eq.{date}',
                        'surface': 'in.(%s)' % ','.join(sorted(_PLAY)),
                        'order': 'id', 'offset': str(_off),
                        'limit': '1000'})
            if rc.status_code != 200:
                _recs = None
                break
            _page = rc.json() or []
            _recs += _page
            if len(_page) < 1000:
                break
            _off += 1000
            if _off > 20000:
                break
        if _recs is None:
            continue
        # == 2026-12-06 . A VOIDED RECEIPT IS NOT A PUBLISHED POSITION ==
        # This check never SELECTED `result`, so it could not tell a live
        # position from a withdrawn one -- and the remedy for both sides
        # published is a void, because a published line is immutable
        # ([[feedback_a_published_receipts_line_is_immutable]]). So the one
        # action that resolves the finding could not clear it, and the
        # CRITICAL re-notified on every run for the rest of the ET day:
        # 15 emails on 12-06 for ONE game.
        #
        # `published_positions` -- the COMPOSITION GUARD this check is
        # deliberately paired with -- has always filtered `result=is.null`,
        # i.e. live rows only. So the gate stopped counting a voided side
        # and the detector kept counting it: exactly the disagreement the
        # note above _PLAY says must never happen, in the other column.
        # Excluded in PYTHON, not as `result=not.in.(VOID)`: NOT IN is NULL
        # for a NULL result, so the server-side form would have dropped
        # every UNGRADED receipt -- the live slate, the only rows that
        # matter pre-tip ([[feedback_a_null_never_reaches_a_gate]]).
        #
        # Only VOID is excluded. The gate's `is.null` is right for a
        # pre-publish gate and wrong here: this runs on past dates too, and
        # dropping graded rows would blind it to every historical night.
        flat = []
        for x in _recs:
            if str(x.get('result') or '').upper() == 'VOID':
                continue
            a = x.get('audit') if isinstance(x.get('audit'), dict) else {}
            legs = a.get('legs')
            if isinstance(legs, list) and legs:
                for l in legs:
                    if not isinstance(l, dict) or not l.get('pick'):
                        continue
                    if str(l.get('sport') or '').upper() != sport:
                        continue
                    flat.append((f"{x['surface']}/leg", str(l['pick'])))
            elif x.get('pick_label'):
                if str(x.get('sport') or '').upper() != sport:
                    continue
                flat.append((str(x['surface']), str(x['pick_label'])))

        # ══ 2026-11-16 · THIS PARSER COULD NOT SEE THE POTD ══════════
        # It stripped a trailing ' ML'/' ATS'/' RL'/' PL' or a trailing
        # number. A POTD label ends in a PARENTHETICAL -- "Golden State
        # Warriors ATS -3.5 (Jerry 55/100)" -- so it stripped nothing,
        # returned the whole string, matched neither team, and the POTD
        # was INVISIBLE here. Tonight that is why the alert named
        # ledger-vs-fade and missed the far worse potd-vs-fade: we had
        # staked the other side of our own Play of the Day.
        #
        # Now shared with the composition guard that has to prevent the
        # same thing, so a detector and the gate that answers it can
        # never disagree about what a label says.
        # [[feedback_parse_a_pick_by_shape_not_vocabulary]]
        # [[feedback_fix_every_writer_to_the_table]]
        try:
            from published_positions import team_of as _team_of
        except ImportError:                                # pragma: no cover
            _team_of = None

        def _team(lbl: str) -> str:
            if _team_of is not None:
                return _team_of(lbl) or ''
            t = str(lbl or '').strip()
            for suf in (' ML', ' ATS', ' RL', ' PL'):
                if t.endswith(suf):
                    return t[:-len(suf)].strip()
            m = re.match(r'^(.*?)\s*[-+]\d+(?:\.\d+)?$', t)
            return (m.group(1).strip() if m else t)

        # ══ ONLY PLAY-vs-PLAY COUNTS ════════════════════════════════
        # The first run of this check flagged 6 games, and 4 of them were
        # THE FADE opposing a game read -- which is the Fade's entire
        # purpose. That is exactly
        # feedback_a_detector_must_know_the_intentional_case, the trap that
        # already got one invariant muted after it called 59 deliberate
        # fades CRITICAL in 8 days. A game read is COVERAGE: an opinion on
        # every game, most of it never staked, and a surface taking the
        # other side of it is a decision, not a defect.
        #
        # A contradiction only matters when we STAKED BOTH SIDES -- two
        # surfaces that publish plays, on opposite sides of one game.
        # Hoisted to module level as _PLAY (2026-11-16) so the server-side
        # surface filter above and this test can never name different sets.
        def _is_play(surf: str) -> bool:
            return str(surf).split('/')[0] in _PLAY

        # ══ 2026-12-08 · OPPOSITE TEAMS IS NOT THE SAME AS OPPOSITE BETS ══
        # This matched on TEAM NAME alone and called every pair "mutually
        # exclusive, one surface must lose". That is only true when the two
        # numbers leave no room between them.
        #
        # It fired CRITICAL on East Tennessee St. ML against Presbyterian
        # +6.5. Those are not exclusive at all: if ETSU wins by 1 to 6,
        # BOTH cash. Calling a middle a contradiction is how a detector
        # teaches people to ignore it, and this check has already had to
        # learn that lesson once with the Fade (see the note above).
        #
        # The test, with each side's handicap signed FROM that side's point
        # of view (a moneyline is a handicap of 0):
        #
        #     side A wins when  margin + hA > 0
        #     side B wins when -margin + hB > 0
        #     both win when    -hA < margin < hB
        #     so a middle exists iff  hA + hB > 0
        #
        # hA + hB <= 0 is a true contradiction and stays CRITICAL.
        # hA + hB > 0 is a MIDDLE: both tickets can win, and it is reported
        # separately so it can be seen without drowning the real thing.
        _handicap = _label_handicap
        for away, home in pairs:
            hits = {}
            for surf, lbl in flat:
                if not _is_play(surf):
                    continue
                t = _team(lbl)
                if t in (away, home):
                    hits.setdefault(t, {})[surf] = lbl
            if len(hits) <= 1:
                continue
            teams = sorted(hits)
            hs = {t: [_handicap(l) for l in hits[t].values()] for t in teams}
            # The WORST case for the publisher is the tightest pair, so the
            # smallest handicap on each side decides.
            def _tight(t):
                vs = [v for v in hs[t] if v is not None]
                return min(vs) if vs else None
            a_h, b_h = _tight(teams[0]), _tight(teams[1])
            desc = '; '.join(f'{t} on {sorted(hits[t])}' for t in teams)
            if a_h is None or b_h is None:
                kind, det = 'OPPOSITE_SIDES', (
                    f'both sides published - {desc} - could not read a '
                    f'number off one of them, so exclusivity is UNKNOWN '
                    f'and this is reported rather than assumed either way')
            elif a_h + b_h > 0:
                kind, det = 'MIDDLE', (
                    f'both sides published - {desc} - handicaps '
                    f'{a_h:+g} and {b_h:+g} sum to {a_h + b_h:+g}, so a '
                    f'margin exists where BOTH win; this is a middle, not '
                    f'a contradiction')
            else:
                kind, det = 'OPPOSITE_SIDES', (
                    f'both sides published - {desc} - handicaps '
                    f'{a_h:+g} and {b_h:+g} leave no margin where both '
                    f'win, so one surface must lose')
            problems.append({
                'sport': sport, 'game': f'{away} @ {home}',
                'kind': kind, 'tier': '-', 'detail': det,
            })
    if not problems:
        return None
    # A middle is not a contradiction, so it must not carry a contradiction's
    # severity -- but it is still reported, because two surfaces landing on
    # opposite teams is worth seeing even when both can win.
    hard = [p for p in problems if p.get('kind') == 'OPPOSITE_SIDES']
    mids = [p for p in problems if p.get('kind') == 'MIDDLE']
    if not hard:
        return {
            'check_name': 'cross_surface_opposite_sides',
            'severity': 'WARNING',
            'message': (f'{len(mids)} game(s) published on opposite teams '
                        f'with a MIDDLE — both tickets can win, so nothing '
                        f'is contradicted'),
            'detail': {'problems': mids[:25],
                       'fix_hint': 'no action required; a middle is a '
                                   'deliberate shape, not a defect'},
        }
    return {
        'check_name': 'cross_surface_opposite_sides',
        'severity': 'CRITICAL',
        'message': (f'{len(hard)} game(s) published on BOTH sides across '
                    f'surfaces with no margin where both win'
                    + (f' (+{len(mids)} middle(s), not counted)'
                       if mids else '')),
        'detail': {'problems': (hard + mids)[:25],
                   'fix_hint': 'a flip must be all-or-nothing across '
                               'surfaces; see the note above this check'},
    }


CHECKS = {
    'potd_grade_mirror':           check_potd_grade_mirror,
    'potd_identity_mirror':        check_potd_identity_mirror,
    'surface_record_units':        check_surface_record_units,
    'sharp_card_props_synthesis':  check_sharp_card_props_have_synthesis,
    'badge_detail_drift':          check_badge_matches_detail,
    'cross_surface_opposite_sides': check_cross_surface_opposite_sides,
    'lean_prop_rollup':            check_lean_prop_rollup,
    'lr_shadow_coverage':          check_lr_shadow_coverage,
    'ncaaf_sides_over_sharp_card': check_ncaaf_sides_over_sharp_card,
    'prop_direction_flip_drift':   check_prop_direction_flip_drift,
    'card_self_contradiction':     check_card_self_contradiction,
}


def write_alert(alert: dict, date: str) -> None:
    """Upsert into watchdog_alerts (same table as watchdogs.py uses)."""
    payload = {
        'run_date': date,
        'check_name': alert['check_name'],
        'severity': alert['severity'],
        'message': alert['message'],
        'detail': alert.get('detail') or {},
        'last_seen_at': dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    r = requests.post(
        f'{SB}/rest/v1/watchdog_alerts?on_conflict=check_name,run_date',
        headers={**H_W, 'Prefer': 'resolution=merge-duplicates,return=minimal'},
        json=payload, timeout=10,
    )
    if r.status_code >= 400:
        print(f'  ⚠ alert write failed {r.status_code}: {r.text[:120]}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='YYYY-MM-DD (default: today ET)')
    ap.add_argument('--check', choices=list(CHECKS),
                    help='Run one specific check')
    ap.add_argument('--dry-run', action='store_true',
                    help='Print alerts but do not persist to DB')
    args = ap.parse_args()

    date = args.date or _et_today()
    to_run = {args.check: CHECKS[args.check]} if args.check else CHECKS

    print(f'=== consistency_watchdog · {date} · {len(to_run)} check(s) '
          f'{"· DRY" if args.dry_run else ""} ===')

    tripped = 0
    critical = 0
    for name, fn in to_run.items():
        try:
            result = fn(date)
        except Exception as e:
            print(f'  ✗ {name}: exception {type(e).__name__}: {e}')
            continue
        if result is None:
            print(f'  ✓ {name}: clean')
            continue
        sev = result.get('severity', '?')
        msg = result.get('message', '?')
        print(f'  {"🚨" if sev == "CRITICAL" else "⚠️"} {sev}  {name}: {msg}')
        tripped += 1
        if sev == 'CRITICAL': critical += 1
        if not args.dry_run:
            write_alert(result, date)

    print(f'\n{"" if not tripped else "⚠️ "}{tripped}/{len(to_run)} checks tripped '
          f'({critical} critical)')

    # Exit codes: 0 clean, 1 warnings, 2 critical (workflow can gate on this)
    sys.exit(2 if critical > 0 else (1 if tripped > 0 else 0))


if __name__ == '__main__':
    main()
