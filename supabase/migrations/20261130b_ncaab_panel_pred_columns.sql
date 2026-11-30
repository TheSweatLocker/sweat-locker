-- 20261130b · The two top-level panel columns the writer has been 400ing on.
--
-- ══ WHY ════════════════════════════════════════════════════════════════
-- `ncaab_panel_predictor._write_panel` PATCHes three fields:
--
--     panel_prediction   JSONB   (exists)
--     panel_pred_total           (DOES NOT EXIST)
--     panel_pred_spread          (DOES NOT EXIST)
--
-- Measured 2026-11-30, running it by hand on the 10-game slate: all 10
-- PATCHes returned
--
--     PGRST204: Could not find the 'panel_pred_spread' column of
--               'ncaab_game_context' in the schema cache
--
-- 10 non-2xx of 44 requests (22.7%). The writer has a fallback that retries
-- with only `panel_prediction`, so the JSONB blob does land and nothing is
-- lost — but it costs a 400 round trip on every game, every run, and the
-- run still prints `✓ 10 panel predictions written`.
--
-- The two flat columns were added to the WRITER on 2026-08-22 (silent-bug
-- audit finding #15) for a specific reason, quoted from that commit:
--
--     "also surface panel_pred_total + panel_pred_spread at top-level so
--      ncaab_panel_total signal can read ctx.panel_pred_total (previously
--      read the field but nothing wrote it — signal was dead)"
--
-- The writer was changed and the migration never followed, so the signal
-- that fix was for has been dead ever since: it reads `ctx.panel_pred_total`
-- and nothing has ever written it
-- ([[feedback_absent_key_makes_a_gate_dead]]).
--
-- ══ SHAPE ══════════════════════════════════════════════════════════════
-- Plain nullable numerics mirroring the blob's own fields:
--   panel_pred_spread  <- panel_prediction->>'panel_projected_margin'
--   panel_pred_total   <- panel_prediction->>'panel_projected_total'
--
-- Sign convention matches projected_spread: POSITIVE means the HOME team is
-- favoured ([[feedback_the_spread_sign_map_is_per_sport]]). A NULL means the
-- panel had no read for that game, which must stay distinguishable from 0.
--
-- No index: 1,300 rows and nothing filters on them.
--
-- Backfill is in the same statement rather than a follow-up script, because
-- the blob is already stored for 88.9% of rows and re-deriving it from a
-- column we already hold cannot be wrong.

ALTER TABLE ncaab_game_context
  ADD COLUMN IF NOT EXISTS panel_pred_spread double precision,
  ADD COLUMN IF NOT EXISTS panel_pred_total  double precision;

COMMENT ON COLUMN ncaab_game_context.panel_pred_spread IS
  'Panel model projected margin, POSITIVE = home favoured. Flat copy of '
  'panel_prediction->>panel_projected_margin so signals can read it without '
  'JSONB traversal. Written by ncaab_panel_predictor.';

COMMENT ON COLUMN ncaab_game_context.panel_pred_total IS
  'Panel model projected total. Flat copy of '
  'panel_prediction->>panel_projected_total. The ncaab_panel_total signal '
  'reads this column; it was dead from 2026-08-22 to 2026-11-30 because the '
  'writer was updated and this column was never added.';

-- Backfill from the blob already on the row.
UPDATE ncaab_game_context
   SET panel_pred_spread = (panel_prediction->>'panel_projected_margin')::double precision
 WHERE panel_prediction ? 'panel_projected_margin'
   AND panel_pred_spread IS NULL;

UPDATE ncaab_game_context
   SET panel_pred_total = (panel_prediction->>'panel_projected_total')::double precision
 WHERE panel_prediction ? 'panel_projected_total'
   AND panel_pred_total IS NULL;
