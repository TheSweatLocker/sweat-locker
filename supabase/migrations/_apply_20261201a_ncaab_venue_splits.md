# Apply 20261201a — stop the NCAAB venue splits counting games on a floor neither team owns

One `ADD COLUMN IF NOT EXISTS`, then a full re-create of
`team_situational_records_full` and `ncaab_team_home_road_tendencies`. Pure
ASCII, no `NOTIFY`. Paste the whole file.

**Applying it alone changes nothing on screen.** The new column is NULL for
every row, and both views resolve NULL with `COALESCE(neutral_site, FALSE)`,
so they come out byte-identical to today. The fix only lands when the writer
runs, which is the step after. That is deliberate: there is no window where
the card shows something half-built.

## Why

Andy, on Iowa reading 1-0 away: *"no way that is accurate?"* It was accurate —
Iowa has played exactly one true road game — but the question surfaced the
defect under it. Then, after it was fixed only in a scratch board: *"fix the
pipeline readers too not just the board."*

Two surfaces show a home/road record, and both tagged a team-game by the side
it happened to be **stored** on:

| surface | reader | tag |
|---|---|---|
| `team_situational_records_full` | GameDetailV2 situational rows | `home_team → is_home TRUE` |
| `ncaab_team_home_road_tendencies` | GameDetailV2 TeamTendenciesCard | `home_team → venue 'home'` |

At a neutral site there is no home team — the designation is whatever the feed
picked — and **266 of 1,692** stored 2026-27 fixtures (15.7%) are neutral.

Measured on the 1,550 scored 2026-27 rows, stored orientation vs true venue:

| | |
|---|---|
| teams whose home/road **O/U** record changes | **225 of 365** |
| teams whose home/road **ATS** record changes | **225 of 365** |
| teams whose venue split **empties completely** | **62** |

    Creighton    road O/U 3-1  ->  0-0    (all three were neutral)
    Boise St.    home O/U 5-2  ->  2-2
    Duquesne     home O/U 2-3  ->  0-3

A 3-1 road record that is really 0-0 is not a rounding error. It is a number on
the game card describing games that never happened.

**NCAAF already had this guard** — its legs read
`AND COALESCE(neutral_site, FALSE) = FALSE`, because `ncaaf_game_results`
carries the column. `ncaab_game_results` never got one, so the NCAAB legs were
a bare `WHERE home_score IS NOT NULL`. One sport carrying a predicate the next
sport is missing is the shape `audit_sport_coverage.py` now gates on, one level
down: there a script missing from a workflow, here a predicate missing from a
UNION leg.

## Why a column and not a join

`ncaab_game_context.is_neutral_site` already holds the answer. The matview must
**not** join to it:

    game_id overlap, ncaab_game_results vs ncaab_game_context:  0 of 1,692

Disjoint key spaces — results a composed name key, context an md5-style hash. A
matview joined on `game_id` would mark **every** game non-neutral and look
exactly like a clean run. The real bridge is `(date + teams)` through the
365-row `ncaab_team_aliases` layer, and re-implementing that in SQL would be a
28th independent NCAAB name matcher. So it is resolved once, in Python, through
`ncaab_team_resolver`, and stored.

## Run

```sql
-- supabase/migrations/20261201a_ncaab_venue_splits_exclude_neutral.sql
```

Then the data move, which is a separate step:

```bash
cd mlb_pipeline
python enrich_ncaab_result_venue.py --self-test    # 8/8
python enrich_ncaab_result_venue.py --dry-run      # reports, writes nothing
python enrich_ncaab_result_venue.py --apply
```

Then refresh both readers, or they keep serving the old split:

```sql
select public.refresh_team_situational_records();
select public.refresh_home_road_tendencies('NCAAB');
```

The daily `ncaab_pipeline.yml` now does all three for you — the writer runs
after `enrich_ncaab_venue.py` and before both refreshes. This is only for
backfilling tonight.

## What to expect

- `--dry-run` should report roughly **266 NEUTRAL · ~1,100 true venue ·
  ~320 UNKNOWN** for 2026-27.
- 320 UNKNOWN is expected and is not a failure. 247 are the non-D-I
  exhibitions restored by `restore_ncaab_nondi_fixtures.py` — a non-D-I team
  travelling to a D-I host, a **true home game** with no betting line, so no
  context row was ever built. Treating unknown as neutral would delete 247 real
  home games.
- The remaining **73** unknowns *do* carry a spread. Their venue is not stored
  anywhere, so their split still uses the stored orientation and may be wrong.
  `enrich_ncaab_result_venue.py --audit` lists them and exits 1. Fix by
  widening `enrich_ncaab_venue.py`'s backfill window — not by guessing here.

## Backfill earlier seasons too

`--season` defaults to the current one. The two completed seasons feed the
engine's training set, so they are worth doing once:

```bash
python enrich_ncaab_result_venue.py --apply --season 2025-26
python enrich_ncaab_result_venue.py --apply --season 2024-25
```

## Rollback

```sql
-- the views revert by re-applying the prior definitions:
--   20261119a_situational_ncaab_is_fav_twin.sql
--   20261107a_ncaab_nhl_home_road_tendencies.sql
-- the column can stay; nothing else reads it.
```

Keeping the column is harmless — `COALESCE(neutral_site, FALSE)` in the old
definitions does not exist, so they simply ignore it.
