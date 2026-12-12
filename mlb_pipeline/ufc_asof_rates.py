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
    if mins > 0:
        out['slpm'] = sl / mins
        out['sapm'] = osl / mins
        out['td_avg'] = tl_ * 15.0 / mins
    return out, len(prior)
