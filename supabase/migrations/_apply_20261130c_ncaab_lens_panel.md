# Apply 20261130c — `ncaab_game_context.lens_panel`

Adds one nullable JSONB column plus two column comments. No data is moved,
nothing is dropped, and it is safe to re-run (`ADD COLUMN IF NOT EXISTS`).

## Run it

Supabase dashboard → SQL Editor → paste the contents of
`supabase/migrations/20261130c_ncaab_lens_panel.sql` → Run.

## Then, from `mlb_pipeline/`

```bash
# 1. prove it reads before it writes
python ncaab_lens_panel.py --game-date 2026-11-30 --dry-run

# 2. write tonight's slate
python ncaab_lens_panel.py --game-date 2026-11-30

# 3. backfill every row that has a market (≈1,150 games)
python ncaab_lens_panel.py --all-dates
```

Step 2 should print `wrote 10   skipped (no market) 0   failed 0`.
If it prints `PGRST204 ... could not find the 'lens_panel' column`, the
migration has not landed — the writer is not broken.

## Verify

```bash
python test_ncaab_lenses_are_independent.py     # expect 73 passed, 0 failed
```

## What it does NOT do

It does not change any tier, gate or published pick. `lens_panel` is written
and read by nothing yet; the pipeline step added in `ncaab_pipeline.yml`
fills it after the MC simulator and before the resolver.

The resolver's `4/4 lens agreement -> PRIME` promotion is still live and is
**measured backwards** (4/4 covered 45.9% on n=157 vs 49.8% at 3/4 on
n=249). That is a tier gate, so it is a separate, deliberate decision —
see PART SEVEN of `docs/daily/2026-11-30.md`.
