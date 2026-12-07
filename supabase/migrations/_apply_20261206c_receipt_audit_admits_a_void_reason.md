# Apply `20261206c_receipt_audit_admits_a_void_reason.sql` (B307)

## What it is for

A published receipt's line is immutable, so a **void is the only remedy a
receipt has**. That makes `audit.void` the record of every correction this
table has ever made.

Measured 2026-12-06 across all 81,000 rows of `public_receipts`:

| | |
|---|---|
| VOID receipts | **1,048** |
| carrying an `audit.void` reason | **0** |
| `void` key present anywhere in the table | **0** |
| `audit` set but no void key (refused) | 457 |
| `audit` NULL entirely (writer never tried) | 591 |

## Why it was zero

Two independent causes.

**1. Fourteen of the fifteen void writers never composed a reason.** They
PATCH `{'result': 'VOID'}` and nothing else. Only
`normalize_card_receipt_anchor` ever built one — and it hardcoded
`'at': '2026-10-31'`, a literal that had been frozen for five weeks.

**2. `audit` is set-once, so that one writer's reason was refused.**
`freeze_receipt_identity` (20260918b) does
`IF OLD.audit IS NOT NULL THEN NEW.audit := OLD.audit`, and **74.6%** of
rows carry an audit from insert (`call_verdict` 73,653,
`side_convention` 59,590). PostgREST answered **200**. Every writer
confirmed `result == 'VOID'` on read-back and printed success, because
nothing ever checked the half that failed.

Set-once is **correct and stays**: an audit blob a writer can rewrite lets
a receipt be re-narrated after the fact.

### The deployed body was verified, not assumed

Of 966 rows carrying `price_backfilled_at` — written by a *later* update,
not at insert — **zero** also carry an insert-time key. Every one had a
NULL audit first. The live function matches 20260918b.

## What changes

One narrow admission. On a row that **is** void, `audit` may gain a `void`
key, **once**, provided nothing else in the blob moves:

| condition | why |
|---|---|
| `lower(NEW.result) = 'void'` | only a voided row may gain a reason |
| `OLD.audit->'void' IS NULL` | the reason itself is set-once |
| `NEW.audit->'void'` is an object with non-empty `reason` | an empty reason is not a reason |
| `NEW.audit - 'void' = OLD.audit - 'void'` | nothing else moved |
| `jsonb_typeof` on both sides | `jsonb - text` **raises** on a scalar, and a throwing trigger blocks the grading UPDATE it rides on |

It **cannot restate a pick**: `sport`, `surface`, `market`, `game_date`,
`published_at`, `player_name`, `prop_type`, `pick_side`, `pick_line`,
`pick_label`, `source_table` and `source_id` are all assigned from `OLD`
above the audit block and are untouched by it.

## Apply

Paste the whole file into the SQL editor and run it. It is one
`CREATE OR REPLACE FUNCTION` plus a `COMMENT`. No DDL on tables, no
`NOTIFY`, no transaction wrapper.

## Verify, by artefact

### 1. The function carries the new rule

```sql
SELECT pg_get_functiondef('public.freeze_receipt_identity'::regproc)
       LIKE '%(NEW.audit - ''void'') = (OLD.audit - ''void'')%' AS applied;
```

Expect `applied = true`.

### 2. A reason lands on a row that already has an audit

This is the case that was refused. Pick any already-VOID receipt whose
audit is non-empty and has no void key:

```sql
SELECT id, audit
  FROM public.public_receipts
 WHERE lower(result) = 'void'
   AND audit IS NOT NULL
   AND audit->'void' IS NULL
 LIMIT 1;
```

Then, in a transaction you roll back:

```sql
BEGIN;
UPDATE public.public_receipts
   SET audit = audit || jsonb_build_object(
                 'void', jsonb_build_object(
                   'at', now(), 'by', 'manual verify',
                   'reason', '20261206c verification'))
 WHERE id = <that id>;
SELECT audit->'void'->>'reason' AS landed FROM public.public_receipts
 WHERE id = <that id>;
ROLLBACK;
```

`landed` must read `20261206c verification`. Before this migration it
reads NULL.

### 3. It still refuses to restate a pick

```sql
BEGIN;
UPDATE public.public_receipts SET pick_line = 99 WHERE id = <that id>;
SELECT pick_line FROM public.public_receipts WHERE id = <that id>;
ROLLBACK;
```

`pick_line` must be **unchanged**.

### 4. From the repo, after applying

```
cd mlb_pipeline
python test_void_records_a_reason.py --live
python record_void_reason.py --apply
```

The second records the reason for the one void written today, which was
refused at the time. Its text is in `docs/daily/2026-12-06.md`.

## What this does NOT do

It does **not** recover the 1,048 reasons already lost. Those were
composed in memory, refused, and never stored — there is nothing to
backfill, and inventing one would be worse than the gap. The code half of
B307 (all fifteen writers now route through `receipt_void`, which reports
the void and the reason separately) is already committed and does not
depend on this migration: before it is applied the writers simply say
`VOIDED BUT UNEXPLAINED` instead of printing success.

## Rollback

Re-run `20260918b_receipt_enrichment_allow.sql` — its body is reproduced
in 20261206c unchanged apart from the audit block, so the diff is exactly
this one rule. Any reason already written stays in the blob and simply
becomes immutable again.
