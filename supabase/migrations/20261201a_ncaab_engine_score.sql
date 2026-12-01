-- 20261201a · ncaab_game_context.engine_score — the composite engine's
-- own number, stored so a FORWARD record can accumulate.
--
-- ══ WHY ════════════════════════════════════════════════════════════════
-- Measured 2026-11-30/12-01 by mlb_pipeline/ncaab_engine_v1.py, across 24
-- configurations (4 train/test cutoffs x 2 feature sets x 3 seeds) on
-- holdouts of 370-634 games the fit never saw:
--
--   SPREAD               mean   median    min    max     sd   clear 52.38%
--     all holdout games 51.8%    51.5%  50.2%  53.6%  1.2pp     9 / 24
--     top 20% by conf   56.8%    57.5%  51.1%  61.3%  3.1pp    21 / 24
--
--   TOTAL
--     all holdout games 51.0%    51.5%  47.1%  54.4%  2.1pp     3 / 24
--     top 20% by conf   56.1%    59.5%  45.7%  62.8%  5.9pp    18 / 24
--
-- Betting everything the engine says is nothing (-0.6pp on spread). Its
-- most confident fifth is +4.4pp over break-even on spread and clears it
-- in 21 of 24 independent configurations -- not one seed, not one cutoff,
-- not one feature set.
--
-- The signal is NONLINEAR and only exists in combination: logistic
-- regression on the same 57 features returns 51.9%, and every one of those
-- features measured as noise when tested alone. That is why this is a
-- composite and not a signal registry entry.
--
-- TOTALS ARE NOT SHIPPED. 18 of 24 clear break-even but the spread of
-- outcomes is 5.9pp against spread's 3.1pp, and the earliest cutoff puts
-- the top band at 45.7%. A result that depends on where the train/test
-- line falls is not yet a result ([[feedback_a_rolling_window_outlives_the_season]]).
-- The column stores the total score anyway, flagged shadow, so its forward
-- record accrues without it being allowed to drive anything.
--
-- ══ WHAT THIS COLUMN IS FOR ════════════════════════════════════════════
-- Everything above is a BACKTEST. It is one season, the 24 configurations
-- share games, and the per-config top-band n is 74-127. None of that is
-- the same as the engine having made money going forward.
--
-- Storing the score on every game, before tip, is what converts a backtest
-- into a record. Nothing can grade an engine that never wrote its answer
-- down ([[feedback_a_record_is_a_count_verify_the_denominator]]).
--
-- ══ SHAPE ══════════════════════════════════════════════════════════════
-- {
--   "version": "ncaab_engine_v1",
--   "scored_at": "...",            -- MUST be before tip to count
--   "fit_through": "2026-11-29",   -- last graded game in the fit
--   "fit_n": 1112,
--   "spread": {
--     "p_home_cover": 0.631,
--     "confidence": 0.131,          -- |p - 0.5|
--     "side": "HOME",
--     "band": "top20",              -- top20 | mid | low
--     "shipped": true
--   },
--   "total":  { "p_over": 0.44, "confidence": 0.06, "side": "UNDER",
--               "band": "mid", "shipped": false },
--   "top_features": [{"name": "cover_pct_gap", "value": 12.5}, ...]
-- }
--
-- `shipped` is false for every total and for any spread outside the top
-- band, so a reader cannot mistake a stored score for a recommended bet.
--
-- JSONB, nullable. NULL means the scorer has not run for that game, which
-- must stay distinguishable from a game it scored and declined.
--
-- No index: ~1,300 rows and every reader fetches by game_id or game_date.

ALTER TABLE ncaab_game_context
  ADD COLUMN IF NOT EXISTS engine_score jsonb;

COMMENT ON COLUMN ncaab_game_context.engine_score IS
  'Composite NCAAB engine v1 score (2026-12-01). 57 features, gradient '
  'boosted, fit on graded games and written BEFORE tip so a forward '
  'record accrues. Backtest across 24 configurations: spread top-20% band '
  '56.8% mean, clearing 52.38% in 21 of 24; all-games 51.8% (no edge). '
  'Totals stored but shipped=false — 18 of 24 clear break-even but the '
  'spread of outcomes is 5.9pp and the earliest cutoff gives 45.7%. '
  'Only spread rows with band=top20 carry shipped=true. Written by '
  'mlb_pipeline/ncaab_engine_score.py.';
