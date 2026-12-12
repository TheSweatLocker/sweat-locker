# -*- coding: utf-8 -*-
"""One-time repair: cbs `pick_side` held a team CODE, so nothing graded.

== WHY (2026-12-11) =================================================
Andy: "Pick dawgz, doc sports, cbs, and other picks should be flowing
for all sports thats the standard" -- "to include records".

cbs had no record on sides at all. `pick_side` stored the team code
('MIN', 'BOS', 'UGA') while all fourteen other sources store 'HOME' or
'AWAY':

    betfirm  HOME/AWAY      oddscrowd  HOME/AWAY
    covers   HOME/AWAY      pickdawgz  HOME/AWAY   ... and cbs: 'BOS'

`resolve_externals.grade()` reads a side as
`if side == 'HOME' ... elif side == 'AWAY' ... else
return invalid_pick_side_ml`, so EVERY cbs side pick fell straight
through:

    cbs ml     153 rows     0 graded
    cbs rl     256 rows     0 graded
    cbs total  418 rows   413 graded (99%)

Totals graded because OVER/UNDER never depended on the convention. And
the `invalid_pick_side_*` note was not persisted, so 409 rows sat
ungraded with nothing recording why
([[feedback_one_column_two_side_conventions]]).

The writer is fixed (`externals_cbs.home_away`). This converts the rows
already stored so they can grade.

== HOW THE CODE IS MAPPED, WITHOUT INVENTING ONE ====================
NBA results carry `home_abbrev`/`away_abbrev`, so NBA is an exact
lookup. NHL has NO alias table at all (nhl_team_aliases and nhl_teams
both 404) and NCAAB game_ids live in `ncaab_game_context`, not
`ncaab_game_results` ([[feedback_two_tables_two_key_spaces]]).

Rather than hardcode 32 hockey codes from memory, the mapping is
DERIVED and self-verifying: for each code, take the two team names of
every game in which a row with that code appears, and intersect. A
code that is one team's code appears only in that team's games, so the
intersection is exactly that team. A code whose intersection is not
exactly one name stays UNMAPPED and its rows are left alone -- that is
what happens to a code seen in only one game, where the intersection is
necessarily both teams.

== WHAT IT REFUSES TO DO ============================================
It never guesses a side. A row is converted only when its code maps to
exactly one team AND that team is exactly one of the game's two sides.
Anything else is counted and left. A wrong HOME/AWAY would mint a FALSE
graded result, which is worse than an ungraded one
([[feedback_a_lookup_miss_became_a_settled_void]]).

Usage:
    python repair_cbs_pick_side.py --dry-run
    python repair_cbs_pick_side.py --apply
    python repair_cbs_pick_side.py --self-test
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ.get('SUPABASE_URL')
KEY = os.environ.get('SUPABASE_KEY')
HDR = {'apikey': KEY, 'Authorization': f'Bearer {KEY}',
       'Content-Type': 'application/json'}

#: Where each sport's fixtures live, and which columns name the sides.
#: NCAAB is on the CONTEXT table: its game_ids are md5 keys that do not
#: appear in ncaab_game_results at all.
FIXTURES = {
    'NBA': ('nba_game_results', 'home_abbrev', 'away_abbrev'),
    'NHL': ('nhl_game_results', 'home_team', 'away_team'),
    'NCAAB': ('ncaab_game_context', 'home_team', 'away_team'),
}


def _req(method, path, body=None, extra=None):
    url = f'{SB}/rest/v1/{urllib.parse.quote(path, safe="?&=,.:*()+/!~-")}'
    hdr = dict(HDR)
    if extra:
        hdr.update(extra)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=hdr, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')


def _page(path):
    out, off = [], 0
    while True:
        sep = '&' if '?' in path else '?'
        st, d = _req('GET', f'{path}{sep}limit=1000&offset={off}')
        if st != 200 or not isinstance(d, list):
            raise SystemExit(f'read failed on {path[:70]}: {st} '
                             f'{str(d)[:200]}')
        out.extend(d)
        if len(d) < 1000:
            return out
        off += 1000


def derive_code_map(rows: list, sides: dict) -> dict:
    """code -> the single team name it can mean, or absent when unsure.

    `rows` are the cbs picks; `sides` maps game_id -> (home, away).
    Pure, so the self-test can state the ambiguity rule directly.
    """
    seen = defaultdict(list)
    for r in rows:
        pair = sides.get(r['game_id'])
        if not pair or not all(pair):
            continue
        seen[(r.get('pick_side') or '').upper()].append(set(pair))
    out = {}
    for code, setlist in seen.items():
        common = set.intersection(*setlist) if setlist else set()
        if len(common) == 1:
            out[code] = next(iter(common))
    return out


def side_for(code: str, team: str, home: str, away: str):
    """HOME/AWAY for a mapped team, or None when it is not exactly one."""
    if not team:
        return None
    if team == home and team != away:
        return 'HOME'
    if team == away and team != home:
        return 'AWAY'
    return None


def main(argv):
    if '--self-test' in argv:
        return _self_test()
    apply = '--apply' in argv
    if not apply and '--dry-run' not in argv:
        print(__doc__)
        return 2

    rows = _page('external_picks?source=eq.cbs&surface=in.(ml,rl)'
                 '&select=id,sport,game_id,surface,pick_side,result'
                 '&order=id.asc')
    print(f'cbs ml+rl rows: {len(rows)} · graded: '
          f'{sum(1 for r in rows if r["result"])}')
    already = [r for r in rows if (r.get('pick_side') or '').upper()
               in ('HOME', 'AWAY')]
    todo = [r for r in rows if r not in already]
    print(f'  already HOME/AWAY: {len(already)} · to convert: {len(todo)}')

    fixed, unmapped, ambiguous = [], [], []
    for sport in sorted({r['sport'] for r in todo}):
        tbl, hcol, acol = FIXTURES.get(sport, (None, None, None))
        srows = [r for r in todo if r['sport'] == sport]
        if not tbl:
            unmapped.extend(srows)
            print(f'  {sport:<6} {len(srows)} rows — NO fixture table '
                  f'configured, left alone')
            continue
        gids = sorted({r['game_id'] for r in srows})
        sides = {}
        for i in range(0, len(gids), 100):
            chunk = ','.join(f'"{g}"' for g in gids[i:i + 100])
            got = _page(f'{tbl}?select=game_id,{hcol},{acol}'
                        f'&game_id=in.({chunk})')
            for g in got:
                sides[g['game_id']] = (g.get(hcol), g.get(acol))
        cmap = derive_code_map(srows, sides)
        n_ok = n_un = n_amb = 0
        for r in srows:
            pair = sides.get(r['game_id'])
            code = (r.get('pick_side') or '').upper()
            if not pair:
                unmapped.append(r); n_un += 1; continue
            team = cmap.get(code)
            s = side_for(code, team, pair[0], pair[1])
            if s:
                fixed.append((r, s)); n_ok += 1
            elif team is None:
                ambiguous.append(r); n_amb += 1
            else:
                unmapped.append(r); n_un += 1
        print(f'  {sport:<6} {len(srows):4d} rows · {len(sides)}/{len(gids)} '
              f'fixtures found · {len(cmap)} codes mapped · '
              f'convert {n_ok} · ambiguous code {n_amb} · no fixture {n_un}')

    print(f'\n  TOTAL convert {len(fixed)} · ambiguous {len(ambiguous)} · '
          f'unmapped {len(unmapped)}')
    print(f'  sides: {dict(Counter(s for _, s in fixed))}')
    if not fixed:
        print('nothing to convert')
        return 0
    if not apply:
        print('\nDRY RUN — nothing written. Re-run with --apply.')
        return 0

    done = 0
    for r, s in fixed:
        st, d = _req('PATCH', f'external_picks?id=eq.{r["id"]}',
                     {'pick_side': s},
                     extra={'Prefer': 'return=representation'})
        if st not in (200, 204):
            print(f'  ✗ id={r["id"]}: {st} {str(d)[:140]}')
            continue
        if isinstance(d, list) and d and d[0].get('pick_side') != s:
            print(f'  ✗ id={r["id"]}: 200 but pick_side is '
                  f'{d[0].get("pick_side")}, asked {s}')
            continue
        done += 1
    print(f'converted {done} of {len(fixed)}')

    after = _page('external_picks?source=eq.cbs&surface=in.(ml,rl)'
                  '&select=pick_side&order=id.asc')
    print('  read-back pick_side values: '
          f'{dict(Counter((x["pick_side"] or "").upper() for x in after))}')
    return 0


def _self_test():
    fails = []

    def ck(name, got, want):
        if got != want:
            fails.append(f'{name}: got {got!r} want {want!r}')

    # derive_code_map: a code seen across two games with DIFFERENT
    # opponents intersects to one team.
    rows = [{'game_id': 'g1', 'pick_side': 'BOS'},
            {'game_id': 'g2', 'pick_side': 'BOS'}]
    sides = {'g1': ('Boston Bruins', 'Montreal Canadiens'),
             'g2': ('Ottawa Senators', 'Boston Bruins')}
    ck('two games disambiguate', derive_code_map(rows, sides),
       {'BOS': 'Boston Bruins'})
    # One game cannot: BOTH names are common, so the code is NOT mapped.
    ck('one game is ambiguous',
       derive_code_map([{'game_id': 'g1', 'pick_side': 'BOS'}],
                       {'g1': ('Boston Bruins', 'Montreal Canadiens')}),
       {})
    # A game with no fixture contributes nothing and cannot map a code.
    ck('missing fixture ignored',
       derive_code_map([{'game_id': 'zz', 'pick_side': 'BOS'}], {}), {})
    # A NULL side column cannot map a code either.
    ck('null side ignored',
       derive_code_map([{'game_id': 'g1', 'pick_side': 'BOS'}],
                       {'g1': (None, 'Montreal Canadiens')}), {})
    # Three games, still one team.
    rows3 = [{'game_id': f'g{i}', 'pick_side': 'NJ'} for i in (1, 2, 3)]
    sides3 = {'g1': ('New Jersey Devils', 'A'), 'g2': ('B', 'New Jersey Devils'),
              'g3': ('New Jersey Devils', 'C')}
    ck('three games', derive_code_map(rows3, sides3),
       {'NJ': 'New Jersey Devils'})

    # side_for: exactly one side, or None.
    ck('home side', side_for('BOS', 'Boston Bruins', 'Boston Bruins', 'X'),
       'HOME')
    ck('away side', side_for('BOS', 'Boston Bruins', 'X', 'Boston Bruins'),
       'AWAY')
    ck('neither side', side_for('BOS', 'Boston Bruins', 'X', 'Y'), None)
    ck('unmapped team', side_for('BOS', None, 'X', 'Y'), None)
    # Degenerate fixture: same name both sides cannot be attributed.
    ck('same both sides', side_for('BOS', 'B', 'B', 'B'), None)

    # The fixture map must name a table for every sport cbs stores.
    for sp in ('NBA', 'NHL', 'NCAAB'):
        ck(f'{sp} has a fixture table', bool(FIXTURES.get(sp)), True)
    ck('NCAAB reads the CONTEXT table', FIXTURES['NCAAB'][0],
       'ncaab_game_context')

    for f in fails:
        print('FAIL', f)
    print(f"cbs pick_side repair self-test: {'PASS' if not fails else 'FAIL'} "
          f"({len(fails)} failure(s))")
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
