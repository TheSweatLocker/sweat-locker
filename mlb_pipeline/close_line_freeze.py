"""A started game has no closing line — freeze close_* once it begins.

══ 2026-12-17 · THE GUARD WAS ON ONE OF TWO DOORS ════════════════════════

`is_pregame()` was written 2026-09-21 and says the hazard outright: "a live
line would be written straight into close_spread / close_total, which is
the number grading compares against — so we would silently corrupt the
closing line". Four PULLERS call it (nfl_odds_pull, ncaaf_odds_pull,
ncaab_odds_pull, odds_pull_core). The three CONTEXT BUILDERS that write the
very same columns — nfl_game_context, nba_game_context, nhl_game_context —
never did.

It bit on 2026-12-17. A build at 04:09Z picked up SF @ LAC (kickoff 01:16Z,
kept by a slate filter that deliberately spans `now - 6h`) and wrote its
IN-GAME line over the close: spread -9.5 -> -23.5 at +324/-478, total
50.5 -> 38.5 at +168/-226. The last pre-kickoff capture, 20 minutes out on
4-6 books, was -9.5 at -110 and 50.5 at -109.

WHY RESTORE RATHER THAN SKIP THE WRITE. Both NBA and NFL assemble the
upsert payload from the union of all row keys
(`{k: r.get(k) for k in all_keys}`), so a row that merely OMITS close_spread
is sent as an explicit NULL — skipping the write BLANKS the stored close
instead of preserving it. The value already on file is, by construction,
the last pre-kickoff pull, so that is what a started game is set back to.

WHY THE KEY IS SET AND NEVER POPPED. PostgREST builds one INSERT per batch,
so a row missing a key its siblings carry is a schema mismatch for the whole
slate — a 400 that loses every game, not just the started one.

WHICH COLUMNS. Taken from the row itself, not a per-sport list: anything
named `close_*` or `*_ml_close`. NHL alone carries close_puckline,
close_puckline_home, close_spread, close_home_ml AND home_ml_close, and a
hand-kept list per sport is exactly the kind of thing that silently goes
stale when a column is added (see the "Away spread price not in schema"
comment that outlived migration 20261021a by two months).
"""
from __future__ import annotations

import requests


def close_columns(row: dict) -> list:
    """The market-close columns present on this row.

    `close_price_book` / `close_price_captured_at` are included on purpose:
    they describe WHICH quote the close came from, so leaving them live
    while freezing the numbers would attribute a pre-kickoff price to an
    in-game capture.
    """
    return sorted(k for k in row
                  if k.startswith('close_') or k.endswith('_ml_close'))


def freeze_started_close(table: str, rows: list, sb: str, headers: dict,
                         kickoff_key: str, verbose: bool = True) -> int:
    """Revert close_* to the stored value on any game that has started.

    Returns the number of games frozen. Never raises: a guard that takes
    the slate down with it is worse than the bug it prevents.

    ══ THE KICKOFF IS READ FROM THE ROW *OR* THE STORED ROW ══
    2026-12-17: the first cut of this keyed solely on `row[kickoff_key]`
    and would have been dead on arrival for two of the three sports it was
    written for. nba_game_context.commence_time_utc and
    nhl_game_context.commence_time are 200/200 populated in the TABLE but
    NEITHER builder assembles them onto the row -- a different writer fills
    them. `row.get(kickoff_key)` is therefore None on every NBA and NHL
    game, every started game would have been judged pregame, and the guard
    would have reported a clean zero forever (a gate on a column nobody
    selected always passes). So the lookup happens FIRST, for every game,
    and supplies the kickoff the row does not carry.
    """
    if not rows:
        return 0
    try:
        from odds_pull_core import is_pregame
    except ImportError:
        if verbose:
            print('  ⚠ is_pregame unavailable — close_* NOT guarded this run')
        return 0

    cols = sorted({c for r in rows for c in close_columns(r)})
    if not cols:
        return 0

    want = ['game_id', kickoff_key] + [c for c in cols if c != kickoff_key]
    stored, looked_up = {}, False
    gids = [r['game_id'] for r in rows if r.get('game_id')]
    if gids:
        try:
            ids_csv = ','.join(f'"{g}"' for g in gids)
            resp = requests.get(
                f'{sb}/rest/v1/{table}',
                params={'game_id': f'in.({ids_csv})',
                        'select': ','.join(want)},
                headers=headers, timeout=20)
            if resp.status_code == 200:
                stored = {x['game_id']: x for x in resp.json()}
                looked_up = True
            elif verbose:
                print(f'  ⚠ close-freeze lookup {resp.status_code} — '
                      f'cannot tell started from pregame, leaving close_* '
                      f'as pulled')
        except Exception as e:                               # noqa: BLE001
            if verbose:
                print(f'  ⚠ close-freeze lookup failed ({e}) — leaving '
                      f'close_* as pulled')
    if not looked_up:
        # Without the stored row there is nothing to restore TO, and no
        # reliable kickoff to judge by. Nulling every close on a guess
        # would be worse than the bug, so leave the pull alone and say so.
        return 0

    frozen = 0
    for r in rows:
        prev = stored.get(r.get('game_id')) or {}
        ko = r.get(kickoff_key) or prev.get(kickoff_key)
        if not ko or is_pregame({'commence_time': ko}):
            continue
        # ══ THE UNION, NOT THIS ROW'S OWN KEYS ══
        # 2026-12-17, caught on a real NBA dry run. Once a game is over the
        # Odds API stops returning it, so enrich_market matches no event
        # and the row carries NO close_* keys at all. Restoring only
        # `close_columns(r)` would then restore nothing -- and because the
        # payload is assembled from the UNION of all row keys, a pregame
        # sibling in the same slate puts close_spread into that union and
        # the started row goes out as an explicit NULL, blanking the very
        # close this guard exists to protect. Writing the union back makes
        # the restore explicit on exactly those rows.
        for c in cols:
            r[c] = prev.get(c)
        frozen += 1
        if verbose:
            print(f"  🔒 {r.get('away_team')}@{r.get('home_team')} has started "
                  f"— close_* frozen at the last pre-kickoff pull")
    if frozen and verbose:
        print(f'  🔒 froze market columns on {frozen} started game(s)')
    return frozen
