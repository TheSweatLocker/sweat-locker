# Apply `20261206a_pick_lock_every_sport.sql`

**What it does:** extends `enforce_pick_lock()` — the one DB-level
enforcement point for `primary_play` — from 2 sports to all 6.

**Why it matters:** `primary_play` has 24 *scheduled* writers. They are one
composer per sport plus ~23 post-hoc mutators, each re-implementing whatever
invariant it cares about. A Python chokepoint cannot fix that, because a
writer that forgets to call the chokepoint is the bug. A `BEFORE UPDATE`
trigger cannot be forgotten.

It was live on 2 of 6. Measured 2026-12-06 over 11-25..12-06:

| sport | picks | `pick_locked_at` set | |
|---|---|---|---|
| NFL | 29 | 29 | 100.0% |
| NCAAF | 78 | 70 | 89.7% |
| NCAAB | — | — | **no column at all** |
| NBA | — | — | **no column at all** |
| NHL | — | — | **no column at all** |
| MLB | — | — | **no column at all** |

That is why re-running `ncaab_resolve_primary_play` mid-day rewrote
`primary_play` under 17 already-published NCAAB receipts — `Siena ML` @ −195
became `Quinnipiac ML`, and a published `sharp_card` play became no pick at
all. On NFL or NCAAF the trigger would have refused both and written the
attempt to `pick_lock_drift`.

## How to run it

Paste the whole file into the SQL editor and run it. It is idempotent —
`ADD COLUMN IF NOT EXISTS`, `CREATE OR REPLACE FUNCTION`,
`DROP TRIGGER IF EXISTS` before each `CREATE TRIGGER` — so a re-run is safe.

There is **no `BEGIN`/`COMMIT`**, deliberately: a trailing failure must not
roll back the statements that already succeeded.

There is **no `NOTIFY pgrst, 'reload schema'`**. That is what makes the SQL
client report `42P01 relation "a" does not exist` whether the migration
succeeded *or* failed. The trigger protects rows from the moment it runs
regardless; the four new columns reach the REST API on PostgREST's own
schema refresh, which is why the verification below may lag the run by a
few minutes.

## Verify

```
python mlb_pipeline/test_pick_lock_every_sport.py --live
```

Before the migration that reports 4 failures, all of the form
`<table> exposes pick_locked_at`. After it, **31/31**.

Then confirm the trigger is actually enforcing, not merely attached:

```
python mlb_pipeline/check_pick_lock_version.py
```

A refusal arriving in `pick_lock_drift` with a non-null `reason` is the
proof. An empty `pick_lock_drift` for a sport only means nothing has tried
to change a locked pick there yet — it is not evidence the trigger is
missing.

## What changes in behaviour

- A pick that is **stamped but whose game has not started** keeps its side,
  market and team; the **line may still move**. A stale number published as
  a pick is its own defect, and the 10-31 note counts 799 refusals that were
  pure line refreshes.
- A pick whose **game has started** is frozen completely, number included.
- Refusals are written to `pick_lock_drift` with a reason, so "who tried to
  change this and why was it refused" stays a query.
- `apply_pick_gates_post_pass.py` still clears the stamp deliberately to
  apply gate corrections, then re-stamps. That sanctioned bypass now applies
  to all six sports rather than two.

The matching Python change (`_same_bet` in `ncaab_resolve_primary_play.py`)
reaches the *same* verdict as the trigger, so the resolver never attempts a
write the database will refuse and never skips a legitimate line refresh.
Before it, the NCAAB freeze was stricter than the trigger — two rules on one
column, which is the pattern this whole migration exists to end.

## Rollback

```sql
DROP TRIGGER IF EXISTS trg_enforce_pick_lock_ncaab ON public.ncaab_game_context;
DROP TRIGGER IF EXISTS trg_enforce_pick_lock_nba   ON public.nba_game_context;
DROP TRIGGER IF EXISTS trg_enforce_pick_lock_nhl   ON public.nhl_game_context;
DROP TRIGGER IF EXISTS trg_enforce_pick_lock_mlb   ON public.mlb_game_context;
```

Leave the columns; they are harmless when nothing reads them, and dropping
them would discard the stamps NFL and NCAAF rely on if the function is ever
re-applied. The function body is backward compatible with the two original
tables, so reverting it is not required.
