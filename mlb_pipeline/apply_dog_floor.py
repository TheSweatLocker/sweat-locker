#!/usr/bin/env python3
"""Guarantee a minimum number of published DOG side picks per slate.

== WHY (2026-10-29) ========================================================
Andy: "I think we need it to make it where we have some dawg favoites
essentially forcing the engine to picks at least 4 dawg spreads a week in
nfl, top dawg picks spread or ml based on the data and probablility of
upset"

THIS CORRECTS A CLAIM IN apply_chalk_cap.py. That file says "the engine does
not have dog opinions to promote." That was measured on NCAAF signals and it
is WRONG FOR NFL. The NFL ensemble forms a dog spread opinion on most games
and then THROWS IT AWAY:

    PHI @ WAS   _ensemble_all_markets.rl = PHI +6   LEAN conv 54
                published primary_play   = WAS -6   COVERAGE  edge -2.4
    LAC @ LA    rl = LAC +6.5 LEAN conv 54   published LA -6.5 COVERAGE -3.0
    BAL @ BUF   rl = BAL +3   LEAN conv 50   published BUF ML  COVERAGE -2.8
    LV  @ NYJ   rl = LV +1.5  LEAN conv 56   published NYJ ML  LEAN     +1.0

Each game publishes exactly ONE market as primary_play and the chooser takes
the highest conviction. Favourite ML conviction runs 83-88; spread conviction
runs 50-56. The chalk ML therefore wins every tie-break STRUCTURALLY, which
is the whole favourite bias in one line. So dog balance on NFL needs no
invented opinion -- it needs us to stop discarding the one we already have.

== HOW CANDIDATES ARE RANKED ==============================================
NOT by projection gap. Measured 2026-10-29 on 102 graded NFL games with both
a projection and a result, dog ATS cover by model-value bucket:

    dog value >= 3 pts   n=41   51.2%  CI[36.5,65.7]
    dog value 1-2 pts    n=14   35.7%
    dog value < 0        n=19   78.9%  CI[56.7,91.5]   <- BEST bucket

The gap is flat-to-inverted, so ranking by it would be worse than random.
(Consistent with projection running ~15pts light on big favourites.) The
blanket control is the honest headline: always-take-the-dog ATS is 57-45,
55.9% n=102, against a 52.38% breakeven at the -110 both sides a spread
carries -- NFL stores no spread price, which is why -110 is the bar here and
was the bar in the fade measurement too.

Ranking is therefore a waterfall, strongest evidence first:

  1. PUBLIC FADE, validated source. line_snapshot/oddscrowd rl bets_pct on
     the FAVOURITE >= --fade-bets. This is the only validated football
     spread edge we own: 63-44, 58.9%, CI[49.4,67.7], ROI +12.4%, n=107,
     same sign in both halves, monotonic in the threshold.
     See memory project_the_fade_is_the_one_real_edge_1019.
  2. PUBLIC FADE, cz/fr fallback, from <sport>_game_context.splits_summary.
     SAME RULE, UNVALIDATED SOURCE -- the n=107 was measured on OddsCrowd
     only, and cz money-flow has its own documented breakage (10/07). Off
     unless --allow-cz. Scored below every validated candidate.
  3. The ensemble's own dog rl opinion, by its stored conviction.
  4. A dog ML with a positive stored _model_edge_pp.

A candidate is VETOED when the public is heavy on the dog itself (fade
pointing the other way) unless the ensemble's own conviction clears
--veto-override-conv. That veto is what makes this a signal and not a quota:
LV +1.5 is the engine's highest-conviction dog this week (56) and 79% of
tickets are already on it, so it does not get published.

NEVER invents a line: the spread comes from the stored close_spread and the
label from the ensemble's own rl opinion where it has one. The prior play is
preserved at _pre_dog_floor so every promotion is auditable and reversible.

== THE PICK LOCK REFUSES THESE WRITES SILENTLY =============================
enforce_pick_lock() freezes side+type+team once pick_locked_at is stamped,
and a refused PATCH returns **204 with zero rows affected** -- identical to a
success. The first run of this script reported "promoted 4" and wrote
NOTHING; all four sat in pick_lock_drift as refusals. So:

  * every write is confirmed by READING THE ROW BACK, never by status code.

== 2026-12-06 . --unlock WAS A NO-OP, AND ORDER IS NOT THE WHOLE FIX ======
--unlock used to clear `pick_locked_at`, write, then restore the stamp, and
called that "the sanctioned path (per 20260929d)". 20260929d did make the
stamp clearable, by deliberately NOT restoring it in the identical-label
branch. 20261007a reintroduced that line, 20261031a re-applied it, and
20261206a carried it forward -- so since 2026-10-31 a PATCH of
{"pick_locked_at": null} changes no label, lands in that branch, and has
its stamp written straight back. Proven on a live row: the post-pass
attempted the same clear on DET@ATL 57 times on 12-06 and the stamp still
read its pre-attempt value.

It also mis-diagnosed the result: on failure it reported "still refused
after unlock - not a lock problem", when it was a lock problem the whole
time and the unlock simply had no effect.

The stamp is now clearable ONLY from a SQL session that sets
`sweat.allow_unlock`, which PostgREST cannot send -- so this flag reports
what to do instead of performing a ritual (20261206b).

ORDER HELPS BUT CANNOT FINISH IT. This step does run before the stamper in
the workflow. That is not enough on its own, because the stamp is
LONG-LIVED and this pass is DAILY: an NFL game is stamped up to eleven days
out, so every later run meets an old stamp. A dog-floor promotion changes
the SIDE, which the lock refuses by design and should keep refusing.
"""
from __future__ import annotations
import argparse, collections, datetime as dt, json, os
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / '.env')
SB = os.environ['SUPABASE_URL'].rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY'])
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json'}

ACTIONABLE = ('LEAN', 'STRONG', 'PRIME')
# The validated fade's measured hit rate minus the -110 breakeven a spread
# carries: 58.9 - 52.38. Used as the bar a priced edge must clear to block a
# fade, so the two claims are compared in the same unit.
FADE_MARGIN_PP = 58.9 - 52.38
# NFL close_spread is a home MARGIN (nflverse); the others are betting lines.
CTX = {'NFL': ('nfl_game_context', True), 'NCAAF': ('ncaaf_game_context', False)}


def _pp(row):
    pp = row.get('primary_play') or {}
    if isinstance(pp, str):
        try:
            pp = json.loads(pp)
        except Exception:
            return None
    return pp if isinstance(pp, dict) else None


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _dog_side(close_spread, margin_convention):
    """Which side is the underdog. None when the game is a pick'em."""
    sp = _f(close_spread)
    if sp is None or abs(sp) < 1e-9:
        return None
    home_fav = (sp > 0) if margin_convention else (sp < 0)
    return 'AWAY' if home_fav else 'HOME'


def _dog_line(close_spread):
    """The dog's line as a positive number of points, from the STORED close."""
    sp = _f(close_spread)
    return None if sp is None else abs(sp)


def fetch_oddscrowd_rl(sport, game_ids, since_days=3):
    """Latest oddscrowd rl split per game. Paged -- an unpaged read silently
    caps at 1000 and would read as 'no coverage'."""
    if not game_ids:
        return {}
    since = (dt.date.today() - dt.timedelta(days=since_days)).isoformat()
    out, off = {}, 0
    while True:
        b = requests.get(f'{SB}/rest/v1/line_snapshot', headers=H_READ, params={
            'select': 'game_id,pick_side,bets_pct,money_pct,snapshot_ts,source',
            'sport': f'eq.{sport}', 'market': 'eq.rl',
            'snapshot_ts': f'gte.{since}',
            'order': 'snapshot_ts.desc', 'limit': 1000, 'offset': off},
            timeout=60).json()
        if not isinstance(b, list):
            return out
        for s in b:
            g = s.get('game_id')
            if g in game_ids and g not in out and s.get('bets_pct') is not None:
                out[g] = s
        if len(b) < 1000:
            break
        off += 1000
    return out


def write_play(tbl, game_id, new_pp, unlock=False):
    """Write primary_play and CONFIRM it by reading the row back.

    A PATCH refused by enforce_pick_lock returns 204 with zero rows affected,
    which is byte-identical to a success, so the status code cannot be
    trusted. Returns (ok, detail).
    """
    url = f'{SB}/rest/v1/{tbl}?game_id=eq.{game_id}'

    def _put(payload):
        return requests.patch(url, headers=H_WRITE, json=payload, timeout=20)

    def _read():
        r = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_READ, params={
            'select': 'primary_play,pick_locked_at',
            'game_id': f'eq.{game_id}'}, timeout=20).json()
        return r[0] if isinstance(r, list) and r else {}

    want = (str(new_pp.get('side')), str(new_pp.get('type')),
            str(new_pp.get('tier')))

    def _landed():
        pp = _read().get('primary_play') or {}
        return (str(pp.get('side')), str(pp.get('type')),
                str(pp.get('tier'))) == want

    resp = _put({'primary_play': new_pp})
    if resp.status_code not in (200, 204):
        return False, f'patch {resp.status_code}: {resp.text[:120]}'
    if _landed():
        return True, 'written'

    # Refused. The lock is the only thing that does this silently.
    stamp = _read().get('pick_locked_at')
    hint = ('run this step BEFORE lock_football_slate.py, or clear the '
            'stamp from a SQL session: BEGIN; '
            "SET LOCAL sweat.allow_unlock = 'on'; "
            'UPDATE ... SET pick_locked_at = NULL; COMMIT;')
    if not unlock:
        return False, (f'REFUSED by the pick lock (locked {str(stamp)[:19]}) '
                       f'- 204 but zero rows changed. {hint}')
    # == 2026-12-06 . THE UNLOCK IS NOT REACHABLE FROM HERE ==============
    # This used to PATCH pick_locked_at = NULL and retry. That has been a
    # no-op since 2026-10-31 (see the header), so the retry only produced a
    # second refusal and a wrong diagnosis. Say the true thing instead.
    return False, (f'REFUSED by the pick lock (locked {str(stamp)[:19]}). '
                   f'--unlock cannot clear a stamp over the REST API; the '
                   f'clear is refused and logged to pick_lock_drift. {hint}')


def fetch_qb_outs(sport, season, week):
    """{team: [(player, status, body_part)]} for QBs OUT or DOUBTFUL.

    == WHY THIS IS A VETO (2026-10-29) ==================================
    The first run promoted PHI +6 off ensemble conviction 54. Jalen Hurts
    was OUT (calf) and Jerry's own prose on that game said so in as many
    words -- "every model projection on this game was built with him in the
    lineup" -- and concluded the card demands a PASS. The ensemble number
    the floor ranked on was computed with a quarterback who is not playing.

    A QB listed OUT or DOUBTFUL on the side we are backing therefore vetoes
    the candidate. A backup QB being out is a harmless false positive: it
    removes one name from a pool of candidates. Backing a dog whose starter
    is out, on a projection that assumed otherwise, is not harmless. That
    asymmetry is the whole argument for erring toward the veto.
    """
    if sport != 'NFL':
        return {}
    out = {}
    try:
        rows, off = [], 0
        while True:
            b = requests.get(f'{SB}/rest/v1/nfl_injuries', headers=H_READ, params={
                'select': 'team,player_name,position,injury_status,body_part',
                'season': f'eq.{season}', 'week': f'eq.{week}',
                'position': 'eq.QB', 'limit': 1000, 'offset': off},
                timeout=40).json()
            if not isinstance(b, list):
                return {}
            rows += b
            if len(b) < 1000:
                break
            off += 1000
        for x in rows:
            if str(x.get('injury_status', '')).upper() in ('OUT', 'DOUBTFUL', 'IR'):
                out.setdefault(str(x.get('team')), []).append(
                    (x.get('player_name'), x.get('injury_status'), x.get('body_part')))
    except Exception as e:
        print(f'  ! injury read failed ({e}) - proceeding WITHOUT the QB veto')
    return out


def _cz_rl_bets(splits):
    """(away_bets_pct, home_bets_pct) from splits_summary.rl, or (None, None)."""
    if not isinstance(splits, dict):
        return (None, None)
    rl = splits.get('rl')
    if not isinstance(rl, dict):
        return (None, None)

    def g(k):
        d = rl.get(k)
        return _f(d.get('bets_pct_avg')) if isinstance(d, dict) else None
    return (g('AWAY'), g('HOME'))


def build_candidates(rows, margin, fade_bets, allow_cz, oc, veto_override,
                    qb_outs=None):
    """One best dog candidate per game, with full provenance."""
    cands = []
    for r in rows:
        pp = _pp(r)
        if pp is None:
            continue
        dog = _dog_side(r.get('close_spread'), margin)
        line = _dog_line(r.get('close_spread'))
        if dog is None or line is None:
            continue

        # Already publishing this dog at an actionable tier? Nothing to do.
        if (str(pp.get('side') or '') == dog
                and str(pp.get('tier')) in ACTIONABLE
                and str(pp.get('type')) in ('rl', 'spread')):
            cands.append({'row': r, 'pp': pp, 'dog': dog, 'line': line,
                          'already': True, 'score': 0.0,
                          'why': ['already published'],
                          'conv': _f(pp.get('conviction')) or 0,
                          'label': pp.get('label'), 'src': 'existing'})
            continue

        am = pp.get('_ensemble_all_markets') or {}
        rl_op = am.get('rl') if isinstance(am, dict) else None
        rl_op = rl_op if isinstance(rl_op, dict) else {}
        ml_op = am.get('ml') if isinstance(am, dict) else None
        ml_op = ml_op if isinstance(ml_op, dict) else {}

        ens_dog = str(rl_op.get('pick') or '').startswith(dog)
        ens_conv = _f(rl_op.get('conviction')) or 0.0
        ens_label = rl_op.get('label') if ens_dog else None

        # ---- public money, on the FAVOURITE (what the fade needs) --------
        fav = 'HOME' if dog == 'AWAY' else 'AWAY'
        # A snapshot row carries ONE side's percentage, keyed by pick_side.
        # The other side is its complement -- a two-way market -- and not
        # deriving it threw away half the feed: on LV @ NYJ the row is
        # pick_side HOME with bets 31, so the dog sits at 69 and should be
        # vetoed, but oc_dog_bets stayed None and the veto silently fell
        # through to the cz value even with --allow-cz off. It also printed
        # "67% favourite / 45% dog", two numbers from two sources that do
        # not sum to 100.
        oc_row = oc.get(r['game_id'])
        oc_fav_bets = oc_dog_bets = None
        if oc_row:
            b = _f(oc_row.get('bets_pct'))
            side = str(oc_row.get('pick_side'))
            if b is not None and side in ('HOME', 'AWAY'):
                if side == fav:
                    oc_fav_bets, oc_dog_bets = b, 100.0 - b
                else:
                    oc_dog_bets, oc_fav_bets = b, 100.0 - b
        a_b, h_b = _cz_rl_bets(r.get('splits_summary'))
        cz_fav_bets = h_b if fav == 'HOME' else a_b
        cz_dog_bets = h_b if dog == 'HOME' else a_b

        why, score, src = [], 0.0, None
        # 1 - validated fade
        if oc_fav_bets is not None and oc_fav_bets >= fade_bets:
            score += 100 + (oc_fav_bets - fade_bets)
            why.append(f'fade public {oc_fav_bets:.0f}% on the favourite '
                       f'(oddscrowd, VALIDATED 58.9% n=107 +12.4%)')
            src = 'fade_oddscrowd'
        # 2 - cz/fr fade, same rule, unvalidated source
        elif allow_cz and cz_fav_bets is not None and cz_fav_bets >= fade_bets:
            score += 50 + (cz_fav_bets - fade_bets)
            why.append(f'fade public {cz_fav_bets:.0f}% on the favourite '
                       f'(cz/fr - SAME RULE, UNVALIDATED SOURCE)')
            src = 'fade_czfr'
        # 3 - the ensemble's own dog opinion
        if ens_dog:
            score += ens_conv
            why.append(f"ensemble rl wants this dog: {rl_op.get('label')} "
                       f"{rl_op.get('tier')} conv {ens_conv:.0f}")
            src = src or 'ensemble_rl'
        # 4 - a dog ML with a positive measured edge
        edge = _f(pp.get('_model_edge_pp'))
        if (str(ml_op.get('pick') or '').startswith(dog)
                and edge is not None and edge > 0):
            score += edge
            why.append(f'dog ML carries a positive measured edge +{edge:.1f}pp')
            src = src or 'dog_ml_edge'

        if src is None:
            continue

        # ══ NEVER OVERWRITE A PICK WITH A POSITIVE MEASURED EDGE ════════
        # This is the mirror of apply_chalk_cap's exemption. DEN +1.5 is a
        # validated fade (65% of tickets on KC), but the pick it would
        # replace is KC ML carrying _model_edge_pp +9.9 -- our win
        # probability genuinely beating the price, which is the only kind
        # of disagreement that pays. Trading a measured edge for a
        # signal-based one to satisfy a dog floor is the same mistake the
        # chalk cap was taught not to make, and it would publish the two
        # sides of one game as our opinion within a week.
        # A VALIDATED fade outranks a SMALL measured edge, because the two
        # are the same unit. The fade's own measured margin over breakeven
        # is 58.9 - 52.38 = 6.52pp, so a pick whose edge is below that is
        # the weaker of the two claims. The first version of this guard
        # blocked USC +6.5 -- a 68% fade -- to protect Ohio State ML at
        # +1.0pp, which is noise. Anything at or above the bar still wins:
        # KC ML +9.9pp, Kansas State ML +8.5pp, Marshall ML +20.7pp. An
        # ensemble-only or cz/fr candidate never overrides a priced edge,
        # however small, since neither has a measured margin to compare.
        _cur_edge = _f(pp.get('_model_edge_pp'))
        _override = (src == 'fade_oddscrowd'
                     and _cur_edge is not None and _cur_edge < FADE_MARGIN_PP)
        if (_cur_edge is not None and _cur_edge > 0 and not _override
                and str(pp.get('tier')) in ACTIONABLE):
            cands.append({'row': r, 'pp': pp, 'dog': dog, 'line': line,
                          'already': False, 'score': 0.0, 'why': [],
                          'veto': (f'the published pick {pp.get("label")} carries a '
                                   f'positive measured edge +{_cur_edge:.1f}pp; a '
                                   f'floor does not outrank a priced edge'),
                          'conv': ens_conv, 'label': ens_label, 'src': src,
                          'fav_bets': oc_fav_bets, 'dog_bets': oc_dog_bets})
            continue

        dog_bets = oc_dog_bets if oc_dog_bets is not None else cz_dog_bets
        # ---- QB veto: never back a dog whose starter is out ------------
        dog_team = r['home_team'] if dog == 'HOME' else r['away_team']
        qb_veto = None
        for nm, st, bp in (qb_outs or {}).get(str(dog_team), []):
            qb_veto = (f'{nm} (QB) is {st}'
                       + (f' - {bp}' if bp else '')
                       + f' for {dog_team}; the ensemble number was computed '
                         f'with him in the lineup')
            break
        # ---- sub-threshold public tilt, as a TIE-BREAK ONLY -------------
        # The fade above is a threshold rule because that is how it was
        # measured. But between two ensemble dogs of equal conviction the
        # fade direction still carries information, so lean is worth a few
        # points -- scaled so it can separate a conv-51 from a conv-50 and
        # can never outrank a validated fade (which scores 100+).
        _fb = oc_fav_bets if oc_fav_bets is not None else cz_fav_bets
        if _fb is not None and dog_bets is not None:
            tilt = (_fb - dog_bets) / 10.0
            if abs(tilt) >= 0.5:
                score += tilt
                why.append(f'public lean tie-break: {_fb:.0f}% favourite / '
                           f'{dog_bets:.0f}% dog ({tilt:+.1f})')

        # ---- the veto that keeps this a signal, not a quota --------------
        veto = qb_veto
        if (veto is None and dog_bets is not None and dog_bets >= fade_bets
                and ens_conv < veto_override):
            veto = (f'public is {dog_bets:.0f}% ON THE DOG - the fade points the '
                    f'other way and ensemble conv {ens_conv:.0f} < {veto_override:.0f}')

        cands.append({'row': r, 'pp': pp, 'dog': dog, 'line': line,
                      'already': False, 'score': score, 'why': why, 'veto': veto,
                      'conv': ens_conv, 'label': ens_label, 'src': src,
                      'fav_bets': oc_fav_bets if oc_fav_bets is not None else cz_fav_bets,
                      'dog_bets': dog_bets})
    return cands


def revert_all(tbl, rows, unlock, apply_it):
    """Undo every dog-floor promotion in `rows`, restoring _pre_dog_floor.

    Needed because a promotion stores its own justification. When the
    evidence behind it changes -- the oddscrowd feed coming back on
    2026-10-29 contradicted the cz/fr fallback on most games -- the stored
    reason, the card subtitle and the read all keep quoting the old number.
    LAC +6.5 was promoted on "70% of tickets on the favourite" from cz/fr
    while the validated feed said 41%. Re-deriving beats patching, so this
    reverts and the normal pass rebuilds from whatever the data now says.
    """
    n = 0
    for r in rows:
        pp = _pp(r)
        if not pp or not isinstance(pp.get('_dog_floor'), dict):
            continue
        pre = pp.get('_pre_dog_floor') or {}
        new = {k: v for k, v in pp.items()
               if k not in ('_dog_floor', '_pre_dog_floor')}
        for k, v in pre.items():
            if k == 'model_edge_pp':
                if v is not None:
                    new['_model_edge_pp'] = v
            else:
                new[k] = v
        print(f"  revert {r['away_team']}@{r['home_team']}: "
              f"{pp.get('label')} -> {pre.get('label')} {pre.get('tier')}")
        if not apply_it:
            continue
        ok, detail = write_play(tbl, r['game_id'], new, unlock=unlock)
        if ok:
            n += 1
        else:
            print(f'      ! NOT reverted: {detail}')
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', required=True, choices=sorted(CTX))
    ap.add_argument('--revert', action='store_true',
                    help='undo every dog-floor promotion in range, then exit; '
                         'use before re-deriving on changed evidence')
    ap.add_argument('--date', help='single game_date; default = all from today on')
    ap.add_argument('--until', help='end game_date (inclusive) when --date is not set')
    ap.add_argument('--min-dogs', type=int, default=4,
                    help='minimum published dog side picks per slate')
    ap.add_argument('--fade-bets', type=float, default=65.0,
                    help='public bets%% on the favourite that triggers the fade')
    ap.add_argument('--veto-override-conv', type=float, default=70.0,
                    help='ensemble conviction that survives a public-on-the-dog veto')
    ap.add_argument('--promote-tier', default='LEAN', choices=['LEAN', 'STRONG'])
    ap.add_argument('--allow-cz', action='store_true',
                    help='permit the cz/fr split fallback (unvalidated source)')
    ap.add_argument('--ignore-injuries', action='store_true',
                    help='skip the QB-out veto (diagnostic only)')
    ap.add_argument('--unlock', action='store_true',
                    help='DEPRECATED: a stamp cannot be cleared over the REST API. Reports the SQL-session remedy instead of retrying.')
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()

    tbl, margin = CTX[a.sport]
    sel = ('game_id,game_date,home_team,away_team,close_spread,'
           'primary_play,splits_summary,season_week')
    parts = [f'select={sel}', 'order=game_date.asc', 'limit=1000']
    if a.date:
        parts.append(f'game_date=eq.{a.date}')
    else:
        parts.append('game_date=gte.' + dt.date.today().isoformat())
        if a.until:
            parts.append(f'game_date=lte.{a.until}')
    rows = requests.get(f'{SB}/rest/v1/{tbl}?' + '&'.join(parts),
                        headers=H_READ, timeout=60).json()
    if not isinstance(rows, list):
        print(f'  ! read failed: {str(rows)[:200]}')
        return 2

    if a.revert:
        print(f'=== apply_dog_floor --revert · {a.sport}'
              f'{"" if a.apply else " [DRY RUN]"} ===')
        n = revert_all(tbl, rows, a.unlock, a.apply)
        print(f'  reverted {n} pick(s)' if a.apply else '  DRY RUN - nothing written')
        return 0

    oc = fetch_oddscrowd_rl(a.sport, {r['game_id'] for r in rows})
    qb_outs = {}
    if not a.ignore_injuries:
        wk = next((x.get('season_week') or x.get('week') for x in rows
                   if x.get('season_week') or x.get('week')), None)
        if wk is not None:
            qb_outs = fetch_qb_outs(a.sport, 2026, int(wk))
    print(f'=== apply_dog_floor · {a.sport} · floor {a.min_dogs} dogs/slate · '
          f'fade>={a.fade_bets:.0f}%{"" if a.apply else " [DRY RUN]"} ===')
    if qb_outs:
        print('  QB veto active: '
              + ', '.join(f'{t} ({v[0][0]} {v[0][1]})' for t, v in sorted(qb_outs.items())))
    print(f'  {len(rows)} games read · oddscrowd rl coverage {len(oc)}/{len(rows)}'
          + ('' if oc else '  <- VALIDATED SOURCE IS DARK on this slate'))

    bydate = collections.defaultdict(list)
    for c in build_candidates(rows, margin, a.fade_bets, a.allow_cz, oc,
                              a.veto_override_conv, qb_outs):
        bydate[c['row']['game_date']].append(c)

    promoted = failed = locked_out = 0
    for d in sorted(bydate):
        cs = bydate[d]
        have = [c for c in cs if c['already']]
        pool = sorted([c for c in cs if not c['already'] and not c.get('veto')],
                      key=lambda c: (-c['score'], str(c['row']['game_id'])))
        vetoed = [c for c in cs if not c['already'] and c.get('veto')]
        need = max(0, a.min_dogs - len(have))
        print(f'\n  --- {d} · {len(have)} dog pick(s) already published · '
              f'need {need} more · {len(pool)} candidate(s), {len(vetoed)} vetoed ---')
        for c in vetoed:
            r = c['row']
            print(f"      VETO  {r['away_team']}@{r['home_team']} "
                  f"{c['dog']} +{c['line']:g}: {c['veto']}")
        if not need:
            continue
        if len(pool) < need:
            print(f'      ! only {len(pool)} candidate(s) for a floor of {a.min_dogs}'
                  f' - publishing {len(pool)}, NOT inventing the rest')
        for c in pool[:need]:
            r, pp = c['row'], c['pp']
            team = r['home_team'] if c['dog'] == 'HOME' else r['away_team']
            label = c['label'] or f"{team} +{c['line']:g}"
            print(f"      PROMOTE {label:24s} score {c['score']:6.1f}  [{c['src']}]")
            for w in c['why']:
                print(f'                 · {w}')
            if not a.apply:
                continue
            new = dict(pp)
            new['_pre_dog_floor'] = {'type': pp.get('type'), 'side': pp.get('side'),
                                     'tier': pp.get('tier'), 'label': pp.get('label'),
                                     'conviction': pp.get('conviction'),
                                     'model_edge_pp': pp.get('_model_edge_pp')}
            # _model_edge_pp belongs to the market we just REPLACED. Left in
            # place it reads as this bet's edge and it is a moneyline number:
            # BAL +3 carried -2.8pp and LAC +6.5 carried -3.0pp, our own copy
            # arguing against our own spread. We have no spread edge to put
            # there, so the honest value is absent, and the original is kept
            # above for audit.
            new.pop('_model_edge_pp', None)
            new['_dog_floor'] = {'reason': c['why'], 'source': c['src'],
                                 'score': round(c['score'], 2),
                                 'fav_bets_pct': c.get('fav_bets'),
                                 'floor': a.min_dogs,
                                 'applied_at': dt.datetime.now(dt.timezone.utc).isoformat()}
            new['type'] = 'rl'
            new['side'] = c['dog']
            new['line'] = c['line']
            new['label'] = label
            new['tier'] = a.promote_tier
            if c['conv']:
                new['conviction'] = int(c['conv'])
            ok, detail = write_play(tbl, r['game_id'], new, unlock=a.unlock)
            if ok:
                promoted += 1
                print(f'                 -> {detail}')
            elif str(detail).startswith('REFUSED by the pick lock'):
                # ══ 2026-10-30 · A LOCK REFUSAL IS NOT A STEP FAILURE ══
                # NFL's lock runs Thu 8am -> Mon, so between those days
                # EVERY write here is refused by design and the old
                # `if failed: return 1` exited 1 on every run. "NFL Pipeline
                # Weekly" has therefore been red five days a week, and a
                # permanently-red step is a muted step
                # (feedback_a_detector_must_know_the_intentional_case) --
                # it hid the two REAL NFL failures sitting next to it.
                # Counted and reported loudly, but it does not fail the run:
                # the lock doing its job is the system working.
                locked_out += 1
                print(f'                 . LOCKED, not written: {detail}')
            else:
                failed += 1
                print(f'                 ! NOT WRITTEN: {detail}')
    print()
    if a.apply:
        print(f'  promoted {promoted} dog pick(s)'
              + (f' · {locked_out} held by the pick lock' if locked_out else '')
              + (f' · {failed} REFUSED' if failed else ''))
        if locked_out and not promoted:
            print(f'  i the pick lock is active for this sport - {locked_out} '
                  f'write(s) held. Expected inside the lock window; re-run '
                  f'with --unlock only if the slate genuinely must move.')
        # Only a genuine write error fails the step. See the lock note above.
        if failed:
            return 1
    else:
        print('  DRY RUN - nothing written')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
