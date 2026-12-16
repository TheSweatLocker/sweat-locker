# Apply 20261215a — ncaab_alt_spreads

**Why:** Andy asked to start capturing alternate ("cheating") spread prices.
B378 showed no favourite moneyline band beats its posted price, so the
bought-down spread is the only untested route to a high-probability ~-300
leg — and we store no alt prices at all today.

**What it creates:** `public.ncaab_alt_spreads`, one row per
(game, book, team, alt point, capture), RLS on, service-role write only.
Deliberately NOT `line_snapshot`: that table has 20+ readers and several do
not filter on `market`, so ~9,500 alt rows per slate would corrupt them.

## Steps

1. Supabase dashboard → SQL Editor → paste `20261215a_ncaab_alt_spreads.sql`
   → Run.
2. Verify:

   ```sql
   select count(*) from public.ncaab_alt_spreads;              -- 0
   select policyname from pg_policies
    where tablename = 'ncaab_alt_spreads';                      -- 1 row
   ```

3. Backfill whatever was captured to disk while the table did not exist:

   ```bash
   python mlb_pipeline/pull_alt_spreads_ncaab.py --flush-spool
   ```

## Until it is applied

`pull_alt_spreads_ncaab.py` detects the missing table and spools captures to
`mlb_pipeline/_alt_spreads/NCAAB_<date>.jsonl` instead, so **no data is
lost** — it is replayed by `--flush-spool` above.

## Cost

The Odds API bills 2 credits per event (1 market x 2 regions) on the
per-event endpoint; `alternate_spreads` is not available on the bulk
`/odds` endpoint. A 35-game slate is ~70 credits. Measured 2026-12-15:
45,718 used of 5,000,000, so this is immaterial.
