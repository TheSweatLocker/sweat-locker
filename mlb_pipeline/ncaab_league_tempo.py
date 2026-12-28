# -*- coding: utf-8 -*-
"""The league's CURRENT tempo, walk-forward -- one copy, two readers.

== 2026-12-28 . A FROZEN DIVISOR WAS THE WHOLE TOTALS SHRINKAGE =========
ANDY: "fix the totals shrinkage".

KenPom's possession model is `home_tempo * away_tempo / league_avg_tempo`.
The league average in that denominator was FITTED ONCE, on games through
2026-11-22, and frozen at 70.501. College basketball slowed down after
that. Measured on 2,088 settled NCAAB games with ratings, tempo and a
final score:

    period    games  league tempo  actual total  projected  error
    2026-11a    513         70.94        149.27     150.77  +1.50
    2026-11b    649         69.37        150.20     146.84  -3.36
    2026-12a    590         68.37        147.33     142.95  -4.38
    2026-12b    336         68.31        148.55     142.45  -6.10

The error IS the drift. When the league played at 70.94 -- the constant --
the projection was right to +1.50. As tempo fell to 68.31 the projection
fell with it while real totals did not, because the numerator (the four
ratings) stayed flat (211.2 -> 215.1) and only the divisor was wrong.

That is NOT a bad model of scoring. It is a correct model divided by last
month's league. The shrinkage everyone has been treating as a calibration
bias to be subtracted was a stale constant the whole time
([[feedback_a_stored_projection_records_a_past_model]]).

== WHAT A TRAILING DIVISOR BUYS, graded on FINAL SCORES =================
Walk-forward: the divisor for a date is the mean of every stored tempo on
games STRICTLY BEFORE it, so no slate is ever in its own denominator
([[feedback_check_computed_at_before_backtesting_a_column]]).

    divisor                        n     bias    MAE   OVER%
    frozen 70.501 (shipped)     2088    -2.89  13.78   24.4%
    trailing  7d                2088    -0.83  13.49   42.0%
    trailing 14d                2088    -1.26  13.50   37.4%
    trailing 21d                2088    -1.63  13.53   33.0%
    trailing 30d                2088    -2.03  13.56   28.9%
    [the closing line]          2048       --  13.13   <- the bar

Monotone in window length -- shorter is better on bias, MAE and side mix
together -- so 7d is the end of a gradient, not a cell picked off a sweep.
It is also the window `NCAAB_TOTAL_CENTRE_DAYS` already declares, so this
reuses a number the repo had rather than inventing one.

THIS DOES NOT MAKE THE TOTAL BETTABLE. 13.49 against the closing line's
13.13 is still worse than reading the line, at every threshold. What it
fixes is that the read now says something about the GAME: the projection
went from UNDER on 75.6% of games to a 42/58 split, so `abs(total_edge)`
stops being a measurement of the model's own offset
([[feedback_a_threshold_on_the_read_path_is_not_a_gate]]).

== AND IT LEAVES THE SPREAD ALONE ======================================
Measured the same way, same 2,088 games, because the spread uses the same
pace term and the 12-17 note is explicit that the spread must NOT be
centred:

    divisor          bias    MAE   HOME%   ATS n   ATS hit
    frozen 70.501   +0.19   9.59   53.2%    2047    50.32%
    trailing  7d    +0.26   9.58   54.0%    2047    49.93%

MAE 9.59 -> 9.58, ATS -0.39pp on n=2047. The correction moves two points
of total bias and essentially nothing on the spread, which is what a
per-signal fix is supposed to look like.

== FAIL OPEN ===========================================================
Under MIN_READINGS prior tempo values this returns None and callers use
the frozen constant. A thin league mean is a worse divisor than a stale
one, and an early-season slate has nothing to average
([[feedback_a_null_never_reaches_a_gate]]).
"""
from __future__ import annotations

import datetime as _dt
import os
import statistics as _st

import requests

#: The 2026-11-22 fit. Kept as the FALLBACK, not the live divisor -- it is
#: still what `app/index.tsx` declares and what
#: `ncaab_game_context.py --self-test` pins, so it must not move silently.
FROZEN_LEAGUE_AVG_TEMPO = 70.501

#: Measured above: 7 beats 14/21/30 on bias, MAE and side mix together.
TEMPO_WINDOW_DAYS = 7

#: Below this many prior tempo readings the mean is noise; fail open.
MIN_READINGS = 200

_CACHE: dict = {}


def _creds():
    sb = os.environ['SUPABASE_URL'].rstrip('/')
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
           or os.environ['SUPABASE_KEY'])
    return sb, {'apikey': key, 'Authorization': f'Bearer {key}'}


def league_avg_tempo(game_date, fetch=None, quiet: bool = False):
    """Mean stored tempo over games STRICTLY BEFORE `game_date`, or None.

    Returns None -- never the frozen constant -- so a caller can tell
    "no estimate" from "an estimate that happens to equal the old one".
    """
    if not game_date:
        return None
    key = str(game_date)[:10]
    if key in _CACHE:
        return _CACHE[key]
    val = None
    try:
        d0 = _dt.date.fromisoformat(key)
        lo = (d0 - _dt.timedelta(days=TEMPO_WINDOW_DAYS)).isoformat()
        if fetch is None:
            sb, h = _creds()

            def fetch(**params):
                r = requests.get(f'{sb}/rest/v1/ncaab_game_context',
                                 headers=h, params=params, timeout=30)
                return r.json() if r.status_code == 200 else []
        rows = fetch(select='home_tempo,away_tempo',
                     game_date=f'gte.{lo}',
                     **{'and': f'(game_date.lt.{key})'}, limit='4000')
        vals = []
        for x in (rows or []):
            for col in ('home_tempo', 'away_tempo'):
                try:
                    v = x.get(col)
                    if v is not None:
                        vals.append(float(v))
                except (TypeError, ValueError):
                    continue
        if len(vals) >= MIN_READINGS:
            val = round(_st.mean(vals), 3)
            if not quiet:
                print(f'    league tempo for {key}: {val} '
                      f'({len(vals)} readings, {TEMPO_WINDOW_DAYS}d) '
                      f'-- frozen constant is {FROZEN_LEAGUE_AVG_TEMPO}')
        elif not quiet:
            print(f'    league tempo for {key}: NOT APPLIED -- only '
                  f'{len(vals)} prior readings (< {MIN_READINGS}); '
                  f'falling back to {FROZEN_LEAGUE_AVG_TEMPO}')
    except Exception as e:                                     # noqa: BLE001
        if not quiet:
            print(f'    league tempo raised {type(e).__name__}: {e} -- '
                  f'falling back to {FROZEN_LEAGUE_AVG_TEMPO}')
    _CACHE[key] = val
    return val


def pace(home_tempo, away_tempo, game_date=None, fetch=None,
         quiet: bool = True):
    """KenPom possessions for one game, at the league's CURRENT tempo.

    Falls back to the plain average when a tempo is missing -- never to
    the old `avg(tempo) - 2.5`, which was itself worth -4.76 points of
    bias on every total.
    """
    try:
        h = float(home_tempo) if home_tempo is not None else None
        a = float(away_tempo) if away_tempo is not None else None
    except (TypeError, ValueError):
        return None
    if h is None or a is None:
        got = [x for x in (h, a) if x is not None]
        return (sum(got) / len(got)) if got else None
    div = league_avg_tempo(game_date, fetch=fetch, quiet=quiet)
    return h * a / (div or FROZEN_LEAGUE_AVG_TEMPO)


def divisor_for(game_date, fetch=None, quiet: bool = True) -> float:
    """The divisor actually used, frozen constant included. Never None."""
    return (league_avg_tempo(game_date, fetch=fetch, quiet=quiet)
            or FROZEN_LEAGUE_AVG_TEMPO)
