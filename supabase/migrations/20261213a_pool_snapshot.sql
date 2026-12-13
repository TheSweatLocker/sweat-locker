-- ============================================================
-- 20261213a — pool_snapshot(): see the connection pool (B330)
-- ============================================================
-- Apply in the Supabase SQL editor. Safe to re-run (CREATE OR REPLACE).
--
-- WHY
-- ---
-- 2026-12-13 ~05:05-05:25 UTC PostgREST stopped answering new clients for
-- 15-20 minutes while the gateway on the same host stayed healthy. We
-- diagnosed it by ELIMINATION — auth/v1/health answering in 110ms in the same
-- second that /rest/v1/... timed out at 30s, 45s and 150s, with TCP connect at
-- 60ms throughout — and concluded pool exhaustion without ever seeing the pool.
-- That inference was sound but it was still an inference, and the fix
-- (admission control capping heavy pipelines at 2) was sized from workflow
-- overlap rather than from connection counts.
--
-- This function closes that gap, so the NEXT event is measured rather than
-- reconstructed: run it during an overlap and read the actual numbers.
--
-- SECURITY
-- --------
-- pg_stat_activity exposes `query` text, which can carry row values, so this
-- deliberately returns AGGREGATES ONLY — counts by state and the age of the
-- oldest query. No query text, no usernames, no client addresses.
--
-- It is SECURITY DEFINER because pg_stat_activity shows other sessions' rows
-- only to pg_monitor/superuser. EXECUTE is revoked from anon and authenticated
-- and granted to service_role alone: the app's anon key must never be able to
-- enumerate backend state.

CREATE OR REPLACE FUNCTION public.pool_snapshot()
RETURNS TABLE (
    captured_at      timestamptz,
    total_conns      int,
    active_conns     int,
    idle_conns       int,
    idle_in_txn      int,
    waiting_on_lock  int,
    max_conns        int,
    pct_of_max       numeric,
    oldest_query_s   numeric,
    oldest_idle_txn_s numeric
)
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT
        now(),
        count(*)::int,
        count(*) FILTER (WHERE state = 'active')::int,
        count(*) FILTER (WHERE state = 'idle')::int,
        -- idle_in_txn is the shape that actually starves a pool: the backend
        -- holds its slot while doing nothing. Worth watching separately.
        count(*) FILTER (WHERE state = 'idle in transaction')::int,
        count(*) FILTER (WHERE wait_event_type = 'Lock')::int,
        current_setting('max_connections')::int,
        round(100.0 * count(*) / current_setting('max_connections')::numeric, 1),
        round(max(EXTRACT(EPOCH FROM (now() - query_start)))
              FILTER (WHERE state = 'active')::numeric, 1),
        round(max(EXTRACT(EPOCH FROM (now() - xact_start)))
              FILTER (WHERE state = 'idle in transaction')::numeric, 1)
    FROM pg_stat_activity
    WHERE datname = current_database()
      AND backend_type = 'client backend';
$$;

REVOKE ALL ON FUNCTION public.pool_snapshot() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.pool_snapshot() FROM anon;
REVOKE ALL ON FUNCTION public.pool_snapshot() FROM authenticated;
GRANT EXECUTE ON FUNCTION public.pool_snapshot() TO service_role;

COMMENT ON FUNCTION public.pool_snapshot() IS
    'B330: aggregate connection-pool state. Aggregates only - no query text. '
    'service_role only. Call during a heavy-pipeline overlap to measure what '
    'the 2026-12-13 outage could only infer.';

-- Verify:
--   SELECT * FROM public.pool_snapshot();
-- Expect one row. If it errors with "permission denied for table
-- pg_stat_activity", the definer role lacks pg_monitor — grant it:
--   GRANT pg_monitor TO postgres;
