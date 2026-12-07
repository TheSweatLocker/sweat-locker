# Apply 20261206b — the pick lock admits one correction

**What it is.** `20261206b_pick_lock_admits_the_derisk.sql`. One
`CREATE OR REPLACE FUNCTION` on `enforce_pick_lock()`, plus one
`CREATE INDEX IF NOT EXISTS` on `public_receipts (game_id, market)`.
No table is altered, no trigger is dropped or re-attached, no data is
rewritten.

## Why

`apply_pick_gates_post_pass.py` and `apply_dog_floor.py` both wrote a
corrected pick in three statements — clear `pick_locked_at`, write
`primary_play`, re-stamp — and both called it "the sanctioned path (per
20260929d)".

It has been a **no-op since 2026-10-31**. 20260929d made the stamp clearable
by deliberately *not* restoring it in the identical-label branch, and said so
in a comment. 20261007a reintroduced exactly that line, 20261031a re-applied
it, and 20261206a carried it forward. A PATCH of `{"pick_locked_at": null}`
changes no label, so it lands in that branch and has its stamp written
straight back.

Proven on a live row rather than inferred: the post-pass attempted the clear
on DET@ATL **57 times on 12-06**, and `pick_locked_at` still reads
`2026-11-25T21:57:19` — the value it held before the first attempt.

**Cost, from the whole drift log (5,488 rows, 09-29 → 12-06):** 140 heavy-ML
reroutes refused across 11 games, 67 in December, 8 on 12-06. That reroute is
the gate for the documented heavy-favourite trap (a −200-or-worse ML covers
the −1.5 only 29% of the time), so the single correction the lock ate was a
safety correction. Realised harm is smaller than that sounds and is stated
plainly: 9 of the 10 published MLs went out at `COVERAGE` on `game_read`,
which is the read lane, not a card. One did not — Louisiana ML at `STRONG` on
10-10, which lost.

## What changes

| | before | after |
|---|---|---|
| tier demotion / cap | lands (label unchanged) | unchanged |
| pure line move | lands | unchanged |
| **ml → rl/spread, same side+team, nothing published** | refused | **ADMITTED, logged** |
| ml → rl/spread after a side pick shipped | refused | refused, reason names *void* |
| any side or team change | refused | unchanged |
| started game | frozen, number included | unchanged |
| clearing a live stamp over REST | silently reverted | reverted **and logged** |
| clearing a live stamp from SQL | impossible | possible with `sweat.allow_unlock` |

**Blast radius, measured against all 667 locked-pick refusals before the rule
was written:**

| class | published → refuse | unpublished → ADMIT |
|---|---|---|
| de-risk ml→spread | 15 | **125** |
| side / team change | 171 | 356 |

So it newly admits 125 refusals over 8 games and keeps refusing 542 —
including every side-or-team change on an unpublished pick. PHI@ARI on 12-06
is the rule working on both sides of its own boundary: admitted at 07:59,
refused from 11:51, because the receipt published at 08:08.

## Apply

Paste the whole file into the SQL editor and run it. It is idempotent.

There is **no `NOTIFY pgrst`** in it, deliberately — that statement makes the
SQL client report `42P01 relation "a" does not exist` whether the migration
succeeded *or* failed, which is how 20261007a was read as a total failure
when half of it had landed. There is **no `BEGIN`/`COMMIT`**, so a trailing
failure cannot roll back good work.

## Verify

```bash
python mlb_pipeline/test_pick_lock_derisk.py --live
```

Schema checks pass immediately. The function body is **not** readable over
PostgREST, so the applied-state is confirmed by **artefact**: this migration
writes two reason strings no earlier body can produce. Either one proves it
is live:

```sql
SELECT attempted_at, sport, kept_label, wanted_label, reason
  FROM pick_lock_drift
 WHERE reason LIKE 'ADMITTED:%'
    OR reason LIKE 'REFUSED stamp change%'
 ORDER BY id DESC LIMIT 20;
```

Until a de-risk or an unlock attempt happens there is nothing to see, and the
test says `UNDETERMINED` rather than passing silently — **0 rows is not proof
it is applied.** To force the first row, run the post-pass on a slate that
has an uncapped heavy ML:

```bash
cd mlb_pipeline && python apply_pick_gates_post_pass.py --sport NFL
```

A dry run prints what it would change and the picks a published receipt
blocks. With `--apply` it exits **1** if a write is discarded on an
*unpublished* pick, which under this migration cannot happen — so a non-zero
exit means the migration is not applied.

## To unlock a pick deliberately

The REST API cannot send a session setting, which is the point: the door is
open to a SQL session and shut to every cron.

```sql
BEGIN;
SET LOCAL sweat.allow_unlock = 'on';
UPDATE nfl_game_context SET pick_locked_at = NULL WHERE game_id = '...';
COMMIT;
```

## Rollback

Re-run `20261206a_pick_lock_every_sport.sql`; its
`CREATE OR REPLACE FUNCTION` restores the previous body. The index is
harmless and can stay, or:

```sql
DROP INDEX IF EXISTS public.public_receipts_game_id_market_idx;
```

Rolling back returns the pick lock to refusing the heavy-ML de-risk on every
stamped pick. Nothing else in the Python depends on the admitted branch: the
post-pass reports a refusal rather than retrying it either way.
