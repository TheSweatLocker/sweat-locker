# Apply 20261205a — factor_forward_series

Paste the whole file into the Supabase SQL editor. Pure ASCII, no `NOTIFY`,
idempotent (`CREATE TABLE IF NOT EXISTS` / `CREATE UNIQUE INDEX IF NOT
EXISTS`), safe to re-run.

Creates two tables and nothing else. No existing table is touched.

## Why

A single night's factor tally is worthless, and we proved it twice in three
days on your own slates.

| factor | 12-03 | 12-04 |
|---|---|---|
| `venue scoring vs close` | **19-4** | **4-13** |
| `all-games scoring vs close` | 16-7 | 3-15 |
| `rest edge` | 12-8 | 2-14 |
| `our total edge` | 7-16 | 11-7 |

12-03 went 74% OVER, 12-04 went 28% — near-mirror nights. Of the 21 factors
present on both, **15 flipped sign**. They were reading the slate's base
rate, not the games. `venue scoring vs close` is the one I ranked first off
12-03 at 19-4.

The only way to tell a factor from a base-rate rider is an accumulated
forward series, graded identically every night. That cannot live in a scratch
file, so it lives here.

## The part that is easy to get wrong

**The context row is rewritten after the games.** Measured while building
this:

- 12-04 NCAAB, board built 15:00 ET: `team_form_enriched_at` before tip on
  **18 of 18** rows.
- The same 18 rows, next morning: **17 of 18** stamped *after* tip.

The enrichment re-ran once the results were known. So grading those columns
the morning after does not recover what the factor said pre-game — it
recovers a value computed with the result in hand, and every number would
look perfectly reasonable.

Hence `factor_forward_slates.pretip_snapshot`: a pre-game step freezes which
way each factor *pointed*, and the post-game step grades against that. With
no snapshot the grader **skips** the 16 leak-prone factors and says so,
rather than recording them dirty.

## After applying

```
cd mlb_pipeline

# pre-game, on today's slate (113 NCAAB games today, 0 of 113 late-stamped
# right now, so this capture is clean)
python audit_factor_forward_series.py --snapshot --sport NCAAB

# post-game, once the finals are in
python audit_factor_forward_series.py --sport NCAAB

# read it back
python audit_factor_forward_series.py --sport NCAAB --report
```

Both are already wired: the snapshot into `ncaab_pipeline` (full mode) and
the grading into `resolve_chain`, after the resolver, both
`continue-on-error` so a missed night costs factor evidence and never the
slate.

## What it will refuse to do

- **Run at all without these tables.** It prints which migration to apply
  and exits 1 rather than writing the series somewhere else and creating a
  second source of truth.
- **Record a half-graded night.** If any game on the slate has no final it
  exits 1. A slate recorded half-graded never gets completed and skews the
  series silently. `--partial` overrides and stores `games_settled` so the
  gap is visible.
- **Grade with an inverted spread sign.** It asserts `close_spread` is a
  home handicap against lopsided settled games first, and raises if the
  favourite is not carrying the negative number. NFL stores a home *margin*
  instead, which is why this is asserted and not assumed.
- **Double-count.** Unique on
  `(game_date, sport, factor, market, pointed)`; a re-run upserts.

## Verified before commit

- `--self-test` passes and is registered in `run_guard_tests` (19 suites).
- Grading 12-04 through the committed script reproduces the scratchpad
  analysis exactly: home 11/18, dog 9/18, over 5/18, `turnover edge` 16-2.
- Context-only path records 3 market-derived baselines and skips 16
  leak-prone factors with a named list.
- `check_ci_python_compat` clean against the pinned 3.11.

## One honest caveat

The forward series currently holds two nights, 41 games. The walk-forward
baselines it compares against are 8,866 games. Nothing in it is evidence
yet; the point is that in a month it will be. The one lead so far —
`turnover edge` at 31-10 across both mirror nights — has **no magnitude
gradient** (8-1 at a 0.03 gap, 8-1 at a 10.30 gap), which is what luck looks
like, and `ncaab_game_results` stores no turnover columns so it can never be
backtested. Track it; don't bet it.
