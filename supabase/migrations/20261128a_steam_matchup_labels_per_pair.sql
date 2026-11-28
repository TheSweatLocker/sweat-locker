-- ════════════════════════════════════════════════════════════════════════
-- get_steam_matchup_labels: 670,000 rows scanned to return 12 labels
-- ════════════════════════════════════════════════════════════════════════
-- 2026-11-28. Supabase's own pg_stat_statements review named this query
-- shape the LARGEST read workload in the database:
--
--     84.3M shared blocks over 5,565 calls  = ~15,157 blocks/call (~118 MB)
--     ~6,970 seconds of cumulative execution time
--
-- Measured from the client: 12 pairs in, 12 rows out, 0.56-0.71s per call.
-- That is roughly 1,263 blocks touched per row RETURNED.
--
-- WHY. The 20261021u definition was:
--
--     SELECT DISTINCT ON (h.game_id, h.market) ...
--       FROM line_history h
--       JOIN LATERAL (jsonb_array_elements(p_pairs)) q
--            ON q.gid = h.game_id AND q.mkt = h.market
--      WHERE h.captured_at >= now() - make_interval(hours => p_hours)
--      ORDER BY h.game_id, h.market, h.captured_at DESC;
--
-- The only sargable predicate is the 48-hour window on captured_at. The
-- planner takes that window FIRST -- at the measured ~334,000 line_history
-- rows/day that is ~670,000 rows -- then joins the handful of requested
-- pairs against it and sorts the survivors to pick one row per pair. The
-- pairs never drive the scan, so the cost is set by how much history the
-- window holds and NOT by how many labels were asked for.
--
-- THE FIX is to let the pairs drive it: one index lookup per pair, newest
-- first, LIMIT 1. Equality on (game_id, market) is served by the existing
-- line_history_captured_at_idx family -- in particular the
-- (game_id, market, book, side, captured_at) index from 20260813 -- so each
-- pair touches only its own rows inside the window (books x sides x captures,
-- order hundreds) instead of the whole window.
--
-- DELIBERATELY NOT ADDING AN INDEX. line_history already carries indexes of
-- 534 MB and 717 MB, and Supabase's review flagged that another one raises
-- storage and per-insert write cost on the most-written table in the
-- database. The small per-pair sort is cheaper than a new index; revisit
-- only with an EXPLAIN (ANALYZE, BUFFERS) that shows it is not.
--
-- IDENTICAL RESULTS, and why:
--   * DISTINCT ON (game_id, market) ... ORDER BY game_id, market,
--     captured_at DESC keeps exactly the newest row per pair. So does
--     ORDER BY captured_at DESC LIMIT 1 evaluated per pair.
--   * The original returned h.game_id/h.market; these are joined on equality
--     with q.gid/q.mkt, so returning the q side is the same value.
--   * A pair with no rows in the window produced no output row before (the
--     lateral JOIN ... ON is an inner join) and produces none now (a
--     CROSS JOIN LATERAL over an empty subquery yields nothing).
--   * SELECT DISTINCT on the pair list preserves the old behaviour when
--     p_pairs contains the same (game_id, market) twice: DISTINCT ON emitted
--     one row, and without the DISTINCT here a duplicate pair would emit two.
--   * GREATEST(p_hours, 1) is retained, so p_hours <= 0 still means 1 hour.
--
-- NO `NOTIFY pgrst, 'reload schema'` in this file: CREATE OR REPLACE on an
-- existing function with an unchanged signature needs no schema reload, and
-- that statement is banned in this repo's migrations.
-- ════════════════════════════════════════════════════════════════════════

CREATE OR REPLACE FUNCTION public.get_steam_matchup_labels(
  p_pairs JSONB,
  p_hours INT DEFAULT 48
)
RETURNS TABLE (
  game_id       TEXT,
  market        TEXT,
  matchup       TEXT,
  commence_time TIMESTAMPTZ,
  captured_at   TIMESTAMPTZ
)
LANGUAGE sql
STABLE
AS $$
  SELECT q.gid, q.mkt, h.matchup, h.commence_time, h.captured_at
    FROM (
      SELECT DISTINCT
             p->>'game_id' AS gid,
             p->>'market'  AS mkt
        FROM jsonb_array_elements(p_pairs) AS p
    ) q
    CROSS JOIN LATERAL (
      SELECT lh.matchup, lh.commence_time, lh.captured_at
        FROM public.line_history lh
       WHERE lh.game_id = q.gid
         AND lh.market  = q.mkt
         AND lh.captured_at >= now()
                               - make_interval(hours => GREATEST(p_hours, 1))
       ORDER BY lh.captured_at DESC
       LIMIT 1
    ) h;
$$;

COMMENT ON FUNCTION public.get_steam_matchup_labels(JSONB, INT) IS
  'One line_history row per (game_id, market) pair, newest first, for the '
  'Steam Room''s matchup label. 2026-11-28: rewritten so the REQUESTED PAIRS '
  'drive the scan (one index lookup each, LIMIT 1) instead of the 48-hour '
  'captured_at window driving it. The prior DISTINCT ON form scanned and '
  'sorted ~670,000 rows to return ~12 labels and was the largest read '
  'workload in the database (84.3M shared blocks over 5,565 calls). Results '
  'are identical. No sparkline was ever built - sample is read only at [0].';

GRANT EXECUTE ON FUNCTION public.get_steam_matchup_labels(JSONB, INT)
  TO anon, authenticated;
