# Apply 20261130a — give ncaab_team_aliases somewhere to put a mascot

One `ADD COLUMN IF NOT EXISTS` plus two `COMMENT ON COLUMN`. Idempotent, no
data written, no `NOTIFY`, pure ASCII. Safe to run twice.

Paste the whole file. It has **no BEGIN/COMMIT** on purpose, so a trailing
failure cannot roll back good work.

## Why

`nfl_team_aliases` has `mascot`. `ncaaf_team_aliases` has `nickname`.
`ncaab_team_aliases` has **neither** — so its 1,989 `alt_names` entries are one
bag holding both names that identify a school and bare mascots that identify
nothing. Every one of that table's 58 ambiguous keys came from `alt_names`.
100%, no other column contributed one.

On 2026-11-29 that wrote **180 fabricated fixtures** into `ncaab_game_results`
(`feedback_ncaab_game_results_holds_fabricated_fixtures`). Commit `09301c2e`
fixed the loaders by dropping keys claimed by 2+ schools — that closes **58 of
197**. The other **139 are claimed by exactly one school and still resolve**
(`badgers`→Wisconsin, `buckeyes`→Ohio St., `boilermakers`→Purdue). Ambiguity
dropping is structurally blind to them.

The column is what makes the guard a property of the data instead of a rule
every one of 27 separate resolver copies has to remember.

## Run

```sql
-- supabase/migrations/20261130a_ncaab_team_aliases_mascot_column.sql
```

Nothing reads `mascot` as a resolution key. Adding it changes no behaviour on
its own — it only gives the data move somewhere to land.

## Then the data move, which is a separate step

```bash
cd mlb_pipeline
python migrate_ncaab_mascot_column.py --self-test   # 14/14
python migrate_ncaab_mascot_column.py               # dry run
python migrate_ncaab_mascot_column.py --apply
```

Dry run measured 2026-11-30, **before** this migration (the script detects the
missing column and degrades, so the dry run does not depend on the migration):

```
known-mascot dictionary: 418 strings (ncaaf.nickname + nfl.mascot)
NCAAB real names protected from removal: 730

rows with no mascot in alt_names (left alone):  22
rows to change:                                344
rows REFUSED (2+ distinct mascot candidates):    0

lookup keys now: 1487 (ambiguous 58)  ->  after: 1289 (ambiguous 0)
keys the move removes: 198 · stored names (results+context, COMPLETE): 428
  removed keys that are a stored name verbatim: 0
line_history sample complete: True
distinct live names checked: 496
  resolve now, would NOT after (or repoint): 0
  newly resolving after the move:             0
```

**58 ambiguous keys → 0.** That is the whole point: afterwards there is nothing
for the loader guard to drop, because a mascot is no longer in the identity
array at all.

## What gates it

A name that stops resolving is worse than one that resolves wrongly, because
`_canonical_gid`-style fallbacks compose a **new** `game_id` from the raw name
and insert a duplicate row rather than failing
(`feedback_a_mutable_name_inside_the_primary_key` — that is the NCAAF defect,
21 surplus graded rows). So the script refuses to write unless:

- **0** removed keys appear verbatim as a stored team name (exhaustive over all
  428 names in `ncaab_game_results` + `ncaab_game_context`), and
- **0** live names resolve today and would not afterwards, and **0** repoint.

Both are 0. It also refuses any row with 2+ distinct mascot candidates rather
than picking one (0 such rows), never removes a string that is any school's
real name (730 protected), and snapshots every pre-change row to JSON before
the first PATCH.

## After

```bash
python ncaab_team_resolver.py --audit
python test_ncaab_mascot_is_not_a_team.py
```

The resolver's mascot-strip path looks up the **remainder** after dropping
trailing tokens, never the mascot itself — `Wisconsin Badgers` resolves through
`wisconsin`. Two self-test cases pin that, and the live check above confirms it
on all 496 real names.

## Not in this change

- **27 files define their own alias index or resolve function.** That is the
  recurrence mechanism, and a column does not fix it. The cheap next step is
  one test that fails when any file other than `ncaab_team_resolver` /
  `team_resolver` builds an index from `*_team_aliases`.
- **A miss is still silent.** It either resolves wrongly or falls back to the
  raw name and composes a new key. An `unresolved_names` table the DQ audit
  reads would make the next one a row to fix instead of a phantom fixture.
- **NCAAF's mutable primary key** still needs a re-key onto the Odds API event
  id. That orphans every existing row, so it is its own migration.
