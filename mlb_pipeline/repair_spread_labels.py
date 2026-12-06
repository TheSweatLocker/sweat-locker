"""Give a frozen spread pick back the number it was published without.

══ 2026-10-30 · "WE HAVE MAGIC ON SWEAT CARD BUT RAPTORS RL IN PRIMARY PLAY" ══
Andy, looking at tonight's NBA board. Two defects in that one sentence; this
script fixes the second.

On 4 of 6 NBA spread picks tonight, `primary_play.line` is None while the
context row HAS a close_spread:

    away @ home                  close_spread   pp.line   pp.label
    Los Angeles Lakers @ GSW          3.5        None     Los Angeles Lakers ATS
    Chicago Bulls @ Boston          -14.5        None     Boston Celtics ATS
    Indiana Pacers @ Miami           -8.5        None     Miami Heat ATS
    Orlando Magic @ Toronto          -5.5        None     Toronto Raptors RL
    Detroit Pistons @ Brooklyn        7.5        -8.5     Detroit Pistons -8.5
    Houston Rockets @ Dallas          6.5        -6.5     Houston Rockets -6.5

The two with a number are the two whose line existed when the label was
built. The other four were composed BEFORE the odds pull landed, fell
through `_label_from_candidate`'s no-line branch, and have been frozen by
the pick lock ever since while ctx.close_spread filled in behind them. Two
different fallbacks are visible in that column, which is how you can tell:
"ATS" comes from `_market_label`, while "RL" is the older hardcoded string
that the 2026-10-22 NHL note already documented ("that is why an NHL card
reads 'Anaheim Ducks RL'").

WHY THIS IS A REPAIR AND NOT A REPICK
A pick with no line is not a bet. A user cannot act on "Toronto Raptors RL",
and the grader cannot settle it -- public_receipt.unactionable refuses a
line-bearing market with no pick_line for exactly that reason, so these
either never captured or captured ungradeable. Filling the number does NOT
change the side, the market or the tier, which are what the lock protects;
it completes a record that was published incomplete. Same reasoning as the
2026-10-30 metadata backfill on locked card picks.

The number comes from the SAME place the label builder would have taken it
(ctx.close_spread, per-sport sign convention), and the side is read off the
stored pick -- never re-derived, because re-deriving a side is how
feedback_grade_the_leg_from_the_row_it_came_from happened.

USAGE
  python repair_spread_labels.py --dry-run
  python repair_spread_labels.py --apply --days 2
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=representation'}

#: sport -> (ctx table, spread column, HOME-perspective sign flip needed)
#:
#: NFL stores close_spread as a home MARGIN (positive = home favoured) and
#: every other sport stores a HANDICAP (negative home = home favoured), so
#: NFL alone needs negating to reach the handicap the label prints. This is
#: the same table _label_from_candidate uses and the same one proven at
#: 44/0 and 287/10 against results; a sport absent here is skipped rather
#: than guessed (feedback_edge_formula_sign_audit).
CFG = {
    'NBA':   ('nba_game_context', 'close_spread', False),
    'NCAAB': ('ncaab_game_context', 'close_spread', False),
    'NCAAF': ('ncaaf_game_context', 'close_spread', False),
    'NFL':   ('nfl_game_context', 'close_spread', True),
    'NHL':   ('nhl_game_context', 'close_puckline', False),
}

#: Market code per sport, for a label that still cannot get a number.
MARKET_CODE = {'NBA': 'ATS', 'NCAAB': 'ATS', 'NCAAF': 'ATS', 'NFL': 'ATS',
               'NHL': 'PL'}

#: sport -> the total column on that sport's context table. A sport absent
#: here has its totals skipped rather than guessed, exactly as CFG does for
#: spreads.
TOTAL_COL = {
    'NBA': 'close_total', 'NCAAB': 'close_total', 'NCAAF': 'close_total',
    'NFL': 'close_total', 'NHL': 'close_total',
}

#: == 2026-12-06 - NCAAB WAS THE ONLY SPORT LEFT OUT, AND TOTALS THE ONLY
#: SHAPE LEFT OUT ==
#:
#: This tool was scheduled for NBA, NCAAF, NFL and NHL and never for NCAAB,
#: and it skipped every pick whose type was not rl/spread. Measured
#: 2026-12-06 over 11-01..12-06: NCAAB held 147 picks with line=None against
#: 0 in each of the other four sports, and 100 of the 147 were TOTALS whose
#: label already printed the number and whose close_total was present. So
#: registering NCAAB without teaching this tool totals would have repaired
#: none of them.
#:
#: THE NUMBER COMES FROM THE LABEL, NOT THE CLOSE. The spread path below
#: rebuilds both line and label from the current close, which is right for a
#: label built before any line had landed. A total is the opposite case: the
#: label already carries the number that was PUBLISHED, and the close moves
#: afterwards -- Wyoming @ Denver on 11-14 reads label 'Under 149.5' against
#: a close_total now 150.5. Taking the close would restate a published pick
#: at a number nobody was offered, which is the one thing a repair must
#: never do ([[feedback_grade_at_the_published_line]]). So: parse the label,
#: and fall back to the close only when the label carries no number at all.
_NUM = re.compile(r'[-+]?\d+(?:\.\d+)?')


def _line_from_label(label) -> float | None:
    """The number a total label printed, or None if it printed none."""
    m = _NUM.search(str(label or ''))
    return _f(m.group(0)) if m else None


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x != x else x


def page(table, params):
    out, off = [], 0
    while True:
        p = dict(params)
        p['limit'] = 1000
        p['offset'] = off
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H_READ, params=p,
                         timeout=120)
        if r.status_code != 200:
            print(f'  ! {table} HTTP {r.status_code} {r.text[:180]}')
            return out
        d = r.json()
        out += d
        if len(d) < 1000:
            return out
        off += 1000


def run(date_from: str, days: int, apply: bool, sports: list):
    hi = (datetime.fromisoformat(date_from).date()
          + timedelta(days=max(1, days) - 1)).isoformat()
    print(f'=== repair_spread_labels {date_from}..{hi} '
          f'{"APPLY" if apply else "DRY RUN"} ===')
    tot_fix = tot_fail = tot_stuck = 0
    for sport in sports:
        tbl, spcol, flip = CFG[sport]
        rows = page(tbl, {'select': f'game_id,game_date,home_team,away_team,'
                                    f'{spcol},primary_play',
                          'game_date': [f'gte.{date_from}', f'lte.{hi}']})
        fixed = ok = stuck = failed = 0
        print(f'\n  {sport}  {len(rows)} games')
        for row in rows:
            pp = row.get('primary_play')
            if not isinstance(pp, dict) or not pp:
                continue
            _ptype = str(pp.get('type') or '').lower()
            if _ptype not in ('rl', 'spread', 'total'):
                continue
            if pp.get('line') is not None:
                ok += 1
                continue

            # ---- totals: the label is the source of truth, see TOTAL_COL --
            if _ptype == 'total':
                _lab_line = _line_from_label(pp.get('label'))
                _close_tot = _f(row.get(TOTAL_COL.get(sport, '')))
                _src = ('label' if _lab_line is not None
                        else 'close' if _close_tot is not None else None)
                if _src is None:
                    stuck += 1
                    print(f'    - still no number: {pp.get("label")!r} '
                          f'(label carries none and '
                          f'{TOTAL_COL.get(sport)}={row.get(TOTAL_COL.get(sport, ""))})')
                    continue
                _line = _lab_line if _src == 'label' else _close_tot
                new_pp = dict(pp)
                new_pp['line'] = _line
                # Label deliberately UNCHANGED when it already printed the
                # number: restating a published pick is not a repair.
                new_pp['_label_repair'] = {
                    'from': pp.get('label'), 'to': pp.get('label'),
                    'line': _line,
                    'source': (f'label text (published number; '
                               f'{TOTAL_COL.get(sport)}='
                               f'{row.get(TOTAL_COL.get(sport, ""))})'
                               if _src == 'label'
                               else f'{tbl}.{TOTAL_COL.get(sport)}={_line}'),
                    'at': datetime.now(timezone.utc).isoformat(),
                    'note': ('total pick carried line=None while its label '
                             'already printed the number; line set from the '
                             'label so the published number is preserved'
                             if _src == 'label' else
                             'total pick carried line=None and a bare label; '
                             'line taken from the context row'),
                }
                print(f'    {str(pp.get("label"))[:26]:26s} -> line={_line:g} '
                      f'(from {_src}, label unchanged)')
                if not apply:
                    fixed += 1
                    continue
                pr = requests.patch(f'{SB}/rest/v1/{tbl}', headers=H_WRITE,
                                    timeout=60,
                                    params={'game_id': f'eq.{row["game_id"]}',
                                            'game_date':
                                                f'eq.{row["game_date"]}'},
                                    json={'primary_play': new_pp})
                good = False
                if pr.status_code in (200, 201):
                    back = pr.json() or []
                    good = bool(back) and (
                        (back[0].get('primary_play') or {}).get('line')
                        == _line)
                if good:
                    fixed += 1
                else:
                    failed += 1
                    print(f'      ! NOT CONFIRMED (HTTP {pr.status_code}) — '
                          f'a lock trigger may be reverting it')
                continue
            sp = _f(row.get(spcol))
            side = str(pp.get('side') or '').upper()
            if sp is None or side not in ('HOME', 'AWAY'):
                stuck += 1
                print(f'    - still no number: {pp.get("label")!r} '
                      f'({spcol}={row.get(spcol)}, side={side or "?"})')
                continue
            home_line = (-sp if flip else sp)
            line = home_line if side == 'HOME' else -home_line
            team = row.get('home_team') if side == 'HOME' else row.get('away_team')
            new_label = f'{team} {line:+g}'
            new_pp = dict(pp)
            new_pp['line'] = line
            new_pp['label'] = new_label
            new_pp['_label_repair'] = {
                'from': pp.get('label'), 'to': new_label, 'line': line,
                'source': f'{tbl}.{spcol}={sp}',
                'at': datetime.now(timezone.utc).isoformat(),
                'note': 'line existed on the context row but the label was '
                        'built before it landed; side/market/tier unchanged',
            }
            print(f'    {str(pp.get("label"))[:26]:26s} -> {new_label:26s} '
                  f'({spcol}={sp:+g}, side={side})')
            if not apply:
                fixed += 1
                continue
            pr = requests.patch(f'{SB}/rest/v1/{tbl}', headers=H_WRITE,
                                timeout=60,
                                params={'game_id': f'eq.{row["game_id"]}',
                                        'game_date': f'eq.{row["game_date"]}'},
                                json={'primary_play': new_pp})
            good = False
            if pr.status_code in (200, 201):
                back = pr.json() or []
                good = bool(back) and (
                    (back[0].get('primary_play') or {}).get('line') == line)
            if good:
                fixed += 1
            else:
                failed += 1
                print(f'      ! NOT CONFIRMED (HTTP {pr.status_code}) — a lock '
                      f'trigger may be reverting it')
        print(f'    {sport}: {fixed} repaired, {ok} already had a number, '
              f'{stuck} still unresolvable, {failed} failed')
        tot_fix += fixed; tot_fail += failed; tot_stuck += stuck
    print(f'\n=== {"applied" if apply else "DRY RUN"}: {tot_fix} repaired, '
          f'{tot_stuck} unresolvable, {tot_fail} failed ===')
    if not apply:
        print('Re-run with --apply to write.')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--days', type=int, default=1)
    ap.add_argument('--sport', action='append', choices=sorted(CFG))
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    d = a.date or (datetime.now(timezone.utc) - timedelta(hours=4)).date().isoformat()
    run(d, a.days, a.apply and not a.dry_run, a.sport or sorted(CFG))


if __name__ == '__main__':
    main()
