-- 2026-12-14c  The Sharp gate did not gate: a SECOND read policy outranked it
-- ============================================================
-- 20261214b applied cleanly and changed nothing. Measured with the ANON key
-- immediately after Andy applied it:
--
--   sharp_card_2026-12-14  _release=draft  anon_rows=1   <- should be 0
--   probe sharp_card_2999-01-01 draft      anon_rows=1   <- should be 0
--   probe sharp_card_2999-01-02 live       anon_rows=1   <- correct
--
-- 20261214b's own header says: "Postgres ORs multiple permissive policies
-- together, so ADDING a restrictive-looking second policy would not subtract
-- anything... Getting this wrong is silent: the migration would apply, report
-- success, and gate nothing." It then fell into exactly that trap, because it
-- checked for ONE policy NAME it already knew about instead of enumerating
-- what was actually on the table.
--
-- ══ WHAT IS ACTUALLY ON jerry_cache ═══════════════════════════════════
-- TWO permissive SELECT policies, from two different migrations:
--
--   public_read  -- 20260716_enable_rls_public_content.sql:27 (and
--                   re-created by 20260817_rls_tighten_service_role_only
--                   .sql:38)  FOR SELECT TO anon, authenticated USING (true)
--   anon_read    -- 20261021c_rls_close_anon_writes.sql:63, narrowed by
--                   20261214b
--
-- 20261021c drops and creates only `anon_read`, so `public_read` survived
-- every later tightening. USING (true) OR <narrow predicate> = true.
--
-- ══ THE CHECK THAT PROVED IT, NOT ASSUMED IT ══════════════════════════
-- RLS is demonstrably enforced for this anon key, so "RLS is off" was ruled
-- out before blaming a policy. Same key, same moment:
--
--   prompt_templates is_active=false   anon 0   service 9
--   prompt_templates is_active=true    anon 16  service 16
--   user_note_dispatch_log             anon 0   service 10
--   user_consent                       anon 0   service 116
--
-- prompt_templates carries the SAME kind of narrowed policy (20261021c:
-- `USING (is_active)`) and it works. The falsifiable prediction that
-- separated the two cases: if the second policy is the cause, then
-- prompt_templates must NOT be in 20260716/20260817's table list, while
-- jerry_cache must be in both. Checked: prompt_templates appears 0 times in
-- either file, jerry_cache appears in both. That is the whole difference.
--
-- ══ DROP BY ENUMERATION, NOT BY NAME ══════════════════════════════════
-- Dropping `public_read` by name would fix today and repeat the same bug the
-- next time a migration leaves a differently-named policy behind. This block
-- reads pg_policies and drops EVERY permissive SELECT policy on jerry_cache,
-- then creates exactly one. It RAISEs what it dropped, so the apply log says
-- what was really there rather than what was expected.
--
-- Scope: SELECT policies only. 20260817's `service_role_write` (FOR ALL TO
-- service_role) is untouched, and service_role bypasses RLS regardless, so
-- every pipeline reader and writer of jerry_cache is unaffected.

ALTER TABLE public.jerry_cache ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
  p RECORD;
  dropped text[] := ARRAY[]::text[];
BEGIN
  FOR p IN
    SELECT policyname
      FROM pg_policies
     WHERE schemaname = 'public'
       AND tablename  = 'jerry_cache'
       AND cmd IN ('SELECT', 'ALL')
       AND permissive = 'PERMISSIVE'
       AND NOT ('service_role' = ANY(roles))
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS %I ON public.jerry_cache',
                   p.policyname);
    dropped := dropped || p.policyname;
  END LOOP;

  RAISE NOTICE 'jerry_cache: dropped % read polic(ies): %',
    cardinality(dropped), dropped;

  IF cardinality(dropped) < 2 THEN
    RAISE NOTICE 'Expected at least 2 (public_read + anon_read). Fewer means '
                 'the table was already partly cleaned -- not an error, but '
                 'read the list above before trusting the verify.';
  END IF;
END $$;

-- Exactly one permissive SELECT policy from here on. Same predicate as
-- 20261214b: default-deny for unreleased Sharp cards, prospective from the
-- 2026-12-11 boundary, every other cache_key readable.
CREATE POLICY anon_read ON public.jerry_cache
  FOR SELECT TO anon, authenticated
  USING (
    NOT (
          cache_key LIKE 'sharp_card\_%'
      AND substring(cache_key FROM 12) >= '2026-12-11'
      AND COALESCE(
            LOWER(NULLIF(BTRIM(
              CASE WHEN jsonb_typeof(data) = 'object'
                   THEN data -> '_release' ->> 'state'
                   ELSE NULL END), '')),
            '') <> 'live'
    )
  );

-- ══ VERIFY ════════════════════════════════════════════════════════════
-- 1. In the SQL editor -- there must now be exactly ONE non-service_role
--    SELECT policy, and it must not be USING (true):
--
--      SELECT policyname, cmd, roles, qual
--        FROM pg_policies
--       WHERE schemaname = 'public' AND tablename = 'jerry_cache'
--       ORDER BY policyname;
--
-- 2. With the ANON key (service_role bypasses RLS and is a false pass):
--      sharp_card_<today> with _release.state='draft'  -> 0 rows
--      sweat_card_<today>                              -> 1 row (gated in
--                                                         its RPC, not here)
--      sharp_card_2026-12-10 (before the boundary)     -> 1 row
--
-- 3. The open path IS testable here at zero exposure, which 20261214b's
--    step 4 could not manage. Two probe rows were written with service_role
--    (game_id 'rls-probe-0'/'rls-probe-1', narrative 'rls probe row, not a
--    pick') under cache_keys no reader queries -- the app matches
--    `.eq('cache_key', 'sharp_card_<today>')` exactly, so a year-2999 key is
--    unreachable from the client. With the ANON key, after applying:
--
--      sharp_card_2999-01-01   _release draft  -> expect 0 rows
--      sharp_card_2999-01-02   _release live   -> expect 1 row
--
--    That proves BOTH branches of the predicate without a real pick ever
--    being visible. Delete both rows once it passes:
--
--      DELETE FROM public.jerry_cache WHERE game_id LIKE 'rls-probe-%';
--
--    A third probe (sweat_card_2999-01-01) was written and deleted
--    immediately: app/components/RecapStrip.tsx:111 scans
--    `ilike 'sweat_card_%'` ordered desc limit 30, so a year-2999 key would
--    have silently consumed one day of NFL's 30-key record window.
--
-- ══ A SEPARATE LEAK THIS DOES NOT CLOSE, NAMED SO IT IS NOT FORGOTTEN ══
-- 20261210a and 20261214a gate the Sweat Card and POTD INSIDE their RPCs, so
-- the app cannot DISPLAY unapproved picks -- which is what Andy asked for.
-- They do not stop retrieval: anon can still select sweat_card_<today> from
-- the table and read top_8 and potd out of `data`. Hiding that row is NOT
-- the fix, because app/components/RecapStrip.tsx:111 reads
-- `ilike 'sweat_card_%'` over the last 30 keys for THE RECORD, and
-- 20261210a deliberately strips keys rather than dropping the row for the
-- same reason. Closing it properly means splitting the record out of the
-- card payload. Filed, not fixed here.
