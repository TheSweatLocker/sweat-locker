# Apply 20261201b — the 11-07 tendencies migration never landed

Paste the whole file. Pure ASCII, no `NOTIFY`, idempotent (DROP + CREATE).

**Apply this one even though you already ran 20261201a.** 20261201a's own
apply doc told you to run `refresh_home_road_tendencies('NCAAB')`, and that
call cannot succeed — the live function does not know NCAAB. So the NCAAB
tendencies view is currently serving `neutral_games = 0` for every team even
though the column underneath it is now correctly populated.

## What I found closing out 20261201a

| call | result |
|---|---|
| `refresh_home_road_tendencies('NFL')` | 204 OK |
| `refresh_home_road_tendencies('NCAAF')` | 204 OK |
| `refresh_home_road_tendencies('NBA')` | 204 OK |
| `refresh_home_road_tendencies('NCAAB')` | **400 unknown sport** |
| `refresh_home_road_tendencies('NHL')` | **400 unknown sport** |

and

    nhl_team_home_road_tendencies    404 — DOES NOT EXIST

So `20261107a_ncaab_nhl_home_road_tendencies.sql` was **never applied** — not
partially, not at all. The NCAAB view exists only because 20261201a
recreated it last night.

That migration existed because of your note on a college card: *"Purdue game
of collge has mismatch purdue +21 but purdue -19.5 in pre game jerry read and
no sitaional records."* The panel maps a sport to a view and bails on an
unknown one, so NCAAB and NHL could never render it. The diagnosis was right
and the SQL was right. It just never ran. **NHL has been dark for 24 days.**

Why it went unnoticed: 20261107a ends with a `NOTIFY pgrst` reload-schema
statement, which makes your SQL client report `42P01` whether the migration
succeeded or failed. A file whose success and failure look identical is a
file nobody can confirm landed. Both 20261201a and this one omit it, and the
proof query below replaces it.

## One change I made to the 11-07 SQL

It had no season-type filter, though `team_situational_records_full` got one
on **2026-10-22**, sixteen days *earlier*, after the playoffs were found
inflating every home/road record. Digits 5-6 of an NHL game id are the phase.
Measured on the 2,959 rows with `close_puckline` and `home_score`:

    type 01 preseason      4
    type 02 regular    2,888
    type 03 playoff       67

    games per team, season 2025, no filter    : min 77  max 97
    games per team, season 2025, type 02 only : min 77  max 80

An NHL regular season is exactly 82 games, so a team reading **97** had 15
playoff games inside its home/road split. The filter is in. (The min sits
below 82 because `close_puckline` is absent on ~12% of rows — this is a
priced-games view, which is what an ATS record means.)

## Run

```sql
-- supabase/migrations/20261201b_nhl_tendencies_and_refresh_helper.sql
```

## Proof it worked

```sql
-- 1. all five sports must now return without raising
select public.refresh_home_road_tendencies('NCAAB');
select public.refresh_home_road_tendencies('NHL');

-- 2. NCAAB neutral games must now be non-zero (this is the 20261201a
--    venue fix finally reaching the tendencies card)
select team, season, home_games, road_games, neutral_games
from public.ncaab_team_home_road_tendencies
where season = '2026-27'
order by neutral_games desc
limit 5;
--   expect the top rows at neutral_games 4-5, NOT 0

-- 3. NHL view must exist and no team may exceed 82 games
select max(home_games + road_games) as most_games
from public.nhl_team_home_road_tendencies
where season = 2025;
--   expect <= 82. Before the filter this was 97.
```

Then `python mlb_pipeline/run_guard_tests.py` — the new
`test_tendencies_refresh_covers_every_sport` suite pins the function against
the sports the workflows actually call, so a sixth sport cannot be wired to a
refresh that raises.

## Rollback

```sql
drop materialized view if exists public.nhl_team_home_road_tendencies;
-- and re-apply 20260826b's three-sport function body.
```

Nothing else reads the NHL view yet, so dropping it is safe.
