"""ufc_asof_rates — career striking/grappling rates computed AS OF a date.

This is the honest replacement for ufc_features.fetch_fighter_career_stats,
which reads one current row from ufc_fighter_stats (a snapshot, max 1 row
per fighter, no date bound) and therefore handed every v1/v2 training row
stats scraped AFTER the fight it was predicting. Measured 2026-12-12 on
str_acc, the #2 feature by gain: snapshot minus as-of is -0.245pp when the
fighter won their last recorded fight (n=232) and -1.180pp when they lost
(n=407) — gap +0.935pp at t=+4.76, where a clean feature gives 0.000.

Everything here aggregates ufc_fighter_history rows with a strict
`fight_date < target` bound, the same discipline compute_pre_fight_record
already used. Made possible by ufc_backfill_fight_stats.py, which filled
sig_strikes_landed/attempted and takedowns_landed/attempted (previously
0 of 7,401) from ESPN.

WHAT IS REBUILT (7 of the 8 leaked rate features):
  str_acc  landed / attempted                      (own rows)
  slpm     sig strikes landed per minute           (own rows + duration)
  sapm     sig strikes absorbed per minute         (OPPONENT's landed)
  str_def  1 - opponent landed / opponent attempted (opponent's rows)
  td_avg   takedowns landed per 15 min             (own rows + duration)
  td_acc   td landed / td attempted                (own rows)
  td_def   1 - opp td landed / opp td attempted    (opponent's rows)

NOT REBUILT: sub_avg (submission attempts per 15 min). ESPN exposes a
`submissions` stat but ufc_fighter_history has no column for it, so the
backfill did not store it. sub_avg is therefore DROPPED rather than
approximated — a guessed feature is worse than an absent one. Adding it
needs a column migration plus a re-pull.

DURATION comes from `round` and `time` ("3:29"), populated on 98.3% of
rows: minutes = (round - 1) * 5 + mm + ss/60. A fight missing either is
excluded from the per-minute rates but still counts for the ratio ones.
"""
from __future__ import annotations
from collections import defaultdict


def fight_minutes(row) -> float | None:
    rnd, t = row.get('round'), row.get('time')
    if rnd is None or not t:
        return None
    try:
        mm, ss = str(t).split(':')
        return (int(rnd) - 1) * 5 + int(mm) + int(ss) / 60.0
    except Exception:
        return None


def index_history(rows):
    """(fighter_url, fight_date) -> row, for opponent lookups."""
    return {(r.get('fighter_url'), (r.get('fight_date') or '')[:10]): r
            for r in rows if r.get('fighter_url') and r.get('fight_date')}


def build_timelines(rows, by_key):
    """fighter_url -> chronological list of per-fight stat dicts."""
    tl = defaultdict(list)
    for r in rows:
        u, d = r.get('fighter_url'), (r.get('fight_date') or '')[:10]
        if not (u and d):
            continue
        opp = by_key.get((r.get('opponent_url'), d)) or {}
        mins = fight_minutes(r) or fight_minutes(opp)
        tl[u].append({
            'date': d,
            'sl': r.get('sig_strikes_landed'), 'sa': r.get('sig_strikes_attempted'),
            'tl': r.get('takedowns_landed'), 'ta': r.get('takedowns_attempted'),
            'o_sl': opp.get('sig_strikes_landed'), 'o_sa': opp.get('sig_strikes_attempted'),
            'o_tl': opp.get('takedowns_landed'), 'o_ta': opp.get('takedowns_attempted'),
            'mins': mins,
        })
    for u in tl:
        tl[u].sort(key=lambda z: z['date'])
    return tl


# League-ish fallbacks, used only when a fighter has no usable prior data.
# Same spirit as ufc_features._f defaults, but recorded here so a missing
# value is never mistaken for a measured one.
DEFAULTS = {'str_acc': 0.45, 'slpm': 3.5, 'sapm': 3.5, 'str_def': 0.55,
            'td_avg': 1.0, 'td_acc': 0.35, 'td_def': 0.60}
RATE_KEYS = list(DEFAULTS)

# One full round. Below this, per-minute rates are not measurable -- see
# the note in rates_before.
MIN_MINUTES_FOR_RATE = 5.0


def rates_before(tl_u, date):
    """Career rates from this fighter's fights strictly before `date`.

    Returns (rates_dict, n_prior_fights_used). Falls back per-field, so a
    fighter with strike data but no takedown data keeps the real strike
    numbers instead of losing both.
    """
    prior = [f for f in tl_u if f['date'] < date]
    if not prior:
        return dict(DEFAULTS), 0

    def s(k):
        return sum(f[k] for f in prior if f.get(k) is not None)

    sl, sa = s('sl'), s('sa')
    tl_, ta = s('tl'), s('ta')
    osl, osa = s('o_sl'), s('o_sa')
    otl, ota = s('o_tl'), s('o_ta')
    mins = sum(f['mins'] for f in prior if f.get('mins'))

    out = dict(DEFAULTS)
    if sa > 0:
        out['str_acc'] = sl / sa
    if ta > 0:
        out['td_acc'] = tl_ / ta
    if osa > 0:
        out['str_def'] = 1.0 - (osl / osa)
    if ota > 0:
        out['td_def'] = 1.0 - (otl / ota)
    # ══ 2026-12-12 · A PER-MINUTE RATE NEEDS A MINUTE ══════════════════
    # `mins > 0` is not enough of a denominator. Measured over 1,262
    # fighters once the ESPN history landed: 8 (0.6%) carry a physically
    # absurd rate (>15 per minute) and EVERY ONE has under 5 total prior
    # minutes; 7 have exactly one prior fight.
    #
    # They are not bad data. Andy Ogle's only fight is Amirkhani's
    # 8-second flying-knee KO, so he really did land 0 strikes and really
    # did absorb his share in 0.13 minutes -> sapm 45.0. Bethe Correia's
    # only fight is the 34-second Rousey KO -> sapm 33.5. Arithmetically
    # right, useless as a career rate, and worse than the declared default
    # because it is extreme rather than merely wrong.
    #
    # Rates by prior minutes, before this guard:
    #   < 5 min   n=82   med slpm 2.57  med sapm 4.20  MAX sapm 45.00
    #   5-15 min  n=114  med slpm 3.16  med sapm 3.26  max sapm 12.82
    #   15-45 min n=491  med slpm 2.93  med sapm 3.07  max sapm 15.00
    #   45+ min   n=575  med slpm 3.92  med sapm 2.71  max sapm 10.56
    # The pathology lives entirely in the first bucket, so the floor is one
    # full round. Only 7 of 331 carded fighters sit under it.
    #
    # The ACCURACY ratios are deliberately left alone: str_acc, td_acc,
    # str_def and td_def are per-attempt and bounded to [0, 1], so a thin
    # sample makes them noisy but never absurd, and the per-field fallback
    # above already handles a zero denominator.
    if mins >= MIN_MINUTES_FOR_RATE:
        out['slpm'] = sl / mins
        out['sapm'] = osl / mins
        out['td_avg'] = tl_ * 15.0 / mins
    return out, len(prior)


# ───────────────────────────────────────────────────────────────────────
# SHARED LOOKUP, for the readers that used to hit ufc_fighter_stats.
#
# Three places read the snapshot's rate columns and all three were wrong
# in the same way:
#   ufc_features.build_features        model features (the original leak)
#   ensemble_scorer._enrich_ctx_for_sport   UFC striking/grappling signals
#   backfill_signal_tiers              HISTORICAL signal tiering — this one
#                                      scored past fights with today's
#                                      stats, so it leaked too
#
# They now share this. History is pulled once and cached per process; the
# readers are per-slate or per-backfill jobs, so one pull is the right
# granularity and a long-running process should call reset_cache().
#
# NAME LOOKUP REFUSES TO GUESS. ufc_fighter_stats holds two Kopylovs, and
# ensemble_scorer was matching on `ilike.%lastname%` with limit 1 — a coin
# flip between them. rates_for_name returns None on an ambiguous or unknown
# name rather than picking one, because a wrong fighter's numbers are worse
# than no numbers. Callers fall back to DEFAULTS, which are declared.
# ───────────────────────────────────────────────────────────────────────
import os as _os
import unicodedata as _ud
import re as _re

_CACHE: dict = {}


def reset_cache() -> None:
    _CACHE.clear()


def _norm_name(n: str) -> str:
    n = _ud.normalize('NFKD', n or '')
    n = ''.join(c for c in n if not _ud.combining(c))
    return _re.sub(r'\s+', ' ', _re.sub(r'[^a-z ]', '', n.lower())).strip()


def _load():
    """Pull fight history once; build timelines + a name index."""
    # Check for THIS loader's own key, not just a non-empty _CACHE:
    # _load_snapshot() shares the dict, so `if _CACHE` meant whichever
    # loader ran first starved the other -- _load() would return a cache
    # with no 'tl'/'by_name' and every fighter would silently fall to
    # DEFAULTS. Caught in testing on 2026-12-12.
    if 'tl' in _CACHE:
        return _CACHE
    import requests
    sb = _os.environ.get('SUPABASE_URL')
    key = _os.environ.get('SUPABASE_KEY')
    if not (sb and key):
        _CACHE.update({'tl': {}, 'by_name': {}, 'ok': False})
        return _CACHE
    h = {'apikey': key, 'Authorization': f'Bearer {key}'}
    rows, page = [], 1000
    for off in range(0, 40000, page):
        r = requests.get(
            f'{sb}/rest/v1/ufc_fighter_history', headers=h,
            params={'select': 'fighter_url,fighter_name,opponent_url,fight_date,'
                              'round,time,sig_strikes_landed,sig_strikes_attempted,'
                              'takedowns_landed,takedowns_attempted',
                    'limit': str(page), 'offset': str(off),
                    # ORDER IS LOAD-BEARING, not cosmetic. offset paging
                    # over an UNORDERED result is unstable the moment
                    # anything writes to the table: rows shift between
                    # pages, so one can be read twice and another missed.
                    # Caught 2026-12-12 reading this table while
                    # ufc_build_history_espn.py was inserting -- the row
                    # count moved 7,401 -> 7,585 mid-read and an audit
                    # reported a row as its own duplicate.
                    'order': 'id.asc'}, timeout=90)
        if r.status_code not in (200, 206):
            break
        chunk = r.json()
        if not isinstance(chunk, list):
            break
        rows.extend(chunk)
        if len(chunk) < page:
            break
    tl = build_timelines(rows, index_history(rows))
    by_name: dict = {}
    for x in rows:
        nm = _norm_name(x.get('fighter_name') or '')
        u = x.get('fighter_url')
        if nm and u:
            by_name.setdefault(nm, set()).add(u)
    _CACHE.update({'tl': tl, 'by_name': by_name, 'ok': bool(rows)})
    return _CACHE


def rates_for_url(url: str, date: str) -> tuple[dict, int]:
    """As-of rates for a fighter_url. (rates, n_prior_fights)."""
    c = _load()
    return rates_before(c['tl'].get(url, []), str(date)[:10])


def rates_for_name(name: str, date: str) -> tuple[dict, int] | tuple[None, int]:
    """As-of rates by display name. (None, 0) if unknown OR ambiguous.

    Ambiguity is a refusal, not a coin flip — see the module note.
    """
    c = _load()
    urls = c['by_name'].get(_norm_name(name))
    if not urls or len(urls) > 1:
        return None, 0
    return rates_for_url(next(iter(urls)), date)


# ══ 2026-12-12 · TWO SCALES, AND THE ctx ONE IS 0-100 ══════════════════
# ufc_fighter_stats stores str_acc / str_def / td_acc / td_def as PERCENTS
# (Adesanya: str_acc 48.0, str_def 55.0, td_acc 9.0, td_def 76.0), while
# slpm / sapm / td_avg are raw rates. The functions above return every key
# as a FRACTION, which is what the model features want.
#
# The live signal_sources conditions are written on the percent scale:
#
#     ufc_str_def_a      float(ctx.str_def_a) >= 60
#     ufc_td_edge_a      float(ctx.td_acc_a) - float(ctx.td_def_b) >= 20
#
# So handing ctx a fraction does not make those signals wrong, it makes
# them UNREACHABLE — 0.556 is never >= 60, and four of the seven live UFC
# signals would simply stop firing with nothing in the log to say so. Same
# unreachable-guard shape as the ufc_fighter_stats coverage check that was
# rescoped in d347064a, and as cleatz_signals in _FEEDS.
#
# Rule: model features (ufc_features) take the fractions; anything writing
# into a ctx dict that signal_sources reads (ensemble_scorer,
# backfill_signal_tiers) takes rates_pct().
PCT_KEYS = ('str_acc', 'str_def', 'td_acc', 'td_def')


def rates_pct(r: dict) -> dict:
    """Rates on the ctx/signal_sources 0-100 scale for the four percent
    columns, raw for the per-minute ones. Mirrors ufc_fighter_stats."""
    return {k: (v * 100.0 if k in PCT_KEYS and v is not None else v)
            for k, v in r.items()}


# ══ 2026-12-12 · THIN-HISTORY SNAPSHOT FALLBACK (SERVE TIME ONLY) ══════
# Measured on 179 graded fights: v2's STORED predictions (snapshot features,
# made pre-fight) score AUC 0.5703, and the same model recomputed on as-of
# features scores 0.5521. The as-of switch is strictly more correct and it
# cost 1.8pp, because ufc_fighter_history covers 783 of 4,462 fighters and
# everyone outside it falls back to DEFAULTS -- mean per-fight prediction
# shift 0.111, max 0.612.
#
# The resolution is that A SNAPSHOT READ BEFORE THE FIGHT IS NOT A LEAK.
# ufc_fighter_stats has no date bound, so reading it for a PAST fight gives
# post-fight stats. Reading it for a fight that has not happened gives
# pre-fight stats, which is exactly what the stored 0.5703 predictions were.
#
# So the fallback is legal at serve time and illegal everywhere else, and
# that is enforced STRUCTURALLY here rather than left to the caller:
# `date < today` returns pure as-of, no snapshot, no exceptions. A backtest
# or a historical re-score therefore cannot reach the snapshot through this
# function even if it asks for it.
#
# Two details that are easy to get backwards:
#  * SCALE. The snapshot stores the four percent columns as 0-100 and this
#    module's contract is FRACTIONS, so snapshot values are divided by 100
#    on the way in. This is the inverse of the rates_pct() trap above; get
#    it wrong and str_def arrives as 55.0 where 0.55 is meant.
#  * ZEROS. 94% of fighter rows have 0 across the finish-method columns
#    (documented in generate_ufc_fight_synthesis ~line 74) and some rows are
#    0.0 across every rate (e.g. Farida Abdueva). A 0.0 is MISSING, not a
#    real rate, and is worse than the declared default -- so zeros are
#    rejected and DEFAULTS stand.
#
# Fallback is all-or-nothing per fighter: a profile half from one source and
# half from another is not a fighter anybody fought.
import datetime as _dtm

# ══ 2026-12-12 (same day) · DISABLED: THE PREMISE DID NOT SURVIVE ══════
# 0 means the fallback NEVER fires (`n >= 0` is always true, so every
# lookup returns as-of). The machinery and its date guard are kept because
# they are correct and cheap to re-enable, but the reasoning that motivated
# it was wrong and must not be re-adopted without new evidence.
#
# The claim was that the -1.8pp live AUC gap came from thin as-of history
# falling back to DEFAULTS. Tested by stratifying the same 179 graded
# fights on min(prior_a, prior_b) -- leak-free, because "snapshot" here is
# the prediction STORED pre-fight, not a value re-read today:
#
#   stratum         n   AUC stored  AUC as-of     delta   95% CI (2k boot)
#   min_prior 0-2  33      0.4652     0.4478   -0.0174   [-0.204, +0.165]
#   min_prior 3-4  39      0.7097     0.6611   -0.0486   [-0.178, +0.079]
#   min_prior 5-7  55      0.5367     0.5667   +0.0300   [-0.073, +0.132]
#   min_prior 8+   52      0.5756     0.4830   -0.0926   [-0.235, +0.051]
#   ALL           179      0.5703     0.5521   -0.0182   [-0.081, +0.048]
#
# Three reasons that kills the idea:
#  1. The loss is NOT in thin history. The largest point estimate is the
#     DEEPEST stratum (8+, -0.0926), where a thin-history fallback cannot
#     fire at all, and at 5-7 as-of is BETTER (+0.0300).
#  2. EVERY delta's 95% CI crosses zero, the overall one included. The
#     -1.8pp headline is itself not significant at n=179.
#  3. In the thinnest stratum both paths are BELOW coin-flip (0.448 and
#     0.465), so there is no good source to fall back TO.
#
# For min_prior < 5 (n=72, the region this targeted) the snapshot path is
# +0.0285 ahead -- a point estimate inside a CI of roughly +/-0.15, on 40%
# of fights. That is not a reason to change what the engine serves.
#
# Re-enable ONLY with an out-of-sample test whose CI excludes zero. See
# feedback_a_snapshot_table_leaks_into_every_training_row.
SERVE_FALLBACK_MIN_PRIOR = 0


def _load_snapshot() -> dict:
    """ufc_fighter_stats rates as FRACTIONS, keyed by normalised name."""
    if 'snap' in _CACHE:
        return _CACHE['snap']
    import requests
    sb = _os.environ.get('SUPABASE_URL')
    key = _os.environ.get('SUPABASE_KEY')
    snap: dict = {}
    if not (sb and key):
        _CACHE['snap'] = snap
        return snap
    h = {'apikey': key, 'Authorization': f'Bearer {key}'}
    for off in range(0, 6000, 1000):
        try:
            r = requests.get(
                f'{sb}/rest/v1/ufc_fighter_stats', headers=h,
                params={'select': 'fighter_name,' + ','.join(RATE_KEYS),
                        'limit': '1000', 'offset': str(off),
                        'order': 'id.asc'}, timeout=60)
            if r.status_code not in (200, 206):
                break
            chunk = r.json()
        except Exception:
            break
        if not isinstance(chunk, list) or not chunk:
            break
        for f in chunk:
            nm = _norm_name(f.get('fighter_name') or '')
            if not nm:
                continue
            vals = {}
            for k in RATE_KEYS:
                v = f.get(k)
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if v == 0.0:          # 0 is MISSING, not a rate
                    continue
                vals[k] = v / 100.0 if k in PCT_KEYS else v
            if vals:
                snap[nm] = vals
        if len(chunk) < 1000:
            break
    _CACHE['snap'] = snap
    return snap


def _name_for_url(url: str) -> str | None:
    c = _load()
    if 'by_url' not in c:
        by_url = {}
        for nm, urls in c['by_name'].items():
            for u in urls:
                by_url.setdefault(u, nm)
        c['by_url'] = by_url
    return c.get('by_url', {}).get(url)


def rates_for_serving(date: str, name: str | None = None,
                      url: str | None = None,
                      today: str | None = None) -> tuple[dict, int, str]:
    """As-of rates, filled from the snapshot ONLY for an unfought bout.

    Returns (rates_as_fractions, n_prior_fights, source) where source is
    'asof', 'snapshot' or 'defaults'. For date < today the snapshot is
    unreachable by construction -- see the module note.
    """
    d = str(date)[:10]
    tod = str(today or _dtm.date.today().isoformat())[:10]

    if url:
        r, n = rates_for_url(url, d)
        nm = _name_for_url(url)
    else:
        got = rates_for_name(name or '', d)
        r, n = (got if got[0] is not None else (dict(DEFAULTS), 0))
        nm = _norm_name(name or '')

    if n >= SERVE_FALLBACK_MIN_PRIOR:
        return r, n, 'asof'
    if d < tod:
        # historical: the snapshot would contain the outcome. Refuse.
        return r, n, 'asof'
    snap = _load_snapshot().get(nm or '')
    if not snap:
        return r, n, ('asof' if n else 'defaults')
    out = dict(DEFAULTS)
    out.update(snap)
    return out, n, 'snapshot'
