-- 2026-12-14b  The Sharp honours the release gate, via RLS
-- ============================================================
-- ANDY 2026-12-14: "i want to buy off every morning on sweat card, POTd, and
-- the sharp". 20261210a covered the Sweat Card and 20261214a the POTD, both
-- by rewriting their RPC. The Sharp has no RPC to rewrite.
--
-- Measured after those two applied, at 00:40 ET: the Sweat Card returns
-- _release_held with every pick key stripped and the record intact, the POTD
-- returns noPlay/awaiting owner approval -- and the Sharp still handed the
-- app three engine picks (Jaylen Warren UNDER 15.5, Pat Freiermuth OVER
-- 19.5, Wyoming -21.5) with `_release = {"state":"draft"}` sitting right
-- there in the payload. The stamp was correct. Nothing looked at it.
--
-- ══ WHY RLS AND NOT AN RPC ════════════════════════════════════════════
-- app/index.tsx:11042-11046 reads the Sharp as a raw table select:
--
--     supabase.from('jerry_cache').select('data,fetched_at')
--             .eq('cache_key', `sharp_card_${today}`)
--
-- Giving it a get_todays_sharp_card() RPC means a client change, and a
-- client change protects only users who UPDATE the app -- on a surface where
-- the whole point is that nothing unapproved reaches ANY user. RLS acts on
-- the select the installed clients already make.
--
-- ══ WHY THIS IS SAFE FOR THE PIPELINE ═════════════════════════════════
-- Checked, not assumed: mlb_pipeline/.env has no SUPABASE_SERVICE_ROLE_KEY
-- and every script falls back to SUPABASE_KEY -- whose JWT role claim is
-- `service_role`. Postgres exempts that role from RLS entirely, so every
-- pipeline reader of jerry_cache.sharp_card is untouched: backfill_public_
-- receipts, reconcile_card_recap_to_receipts.run_date_sharp, log_owner_card,
-- apply_owner_card_to_blob's read-back and the consistency watchdogs all
-- keep seeing the full row. The app holds SUPABASE_ANON_KEY (role `anon`),
-- which is what this policy governs.
--
-- ══ HIDING THE ROW IS SAFE HERE, UNLIKE THE SWEAT CARD ═════════════════
-- 20261210a deliberately strips keys instead of dropping the row, because
-- yesterday_recap / tier_rates_30d / audit_roll_up live INSIDE the Sweat
-- Card payload and dropping it would hide THE RECORD. The Sharp payload
-- holds no record: its keys are items, count, cold_state, config_version,
-- generated_at, _release. The Sharp's record is read from a different table
-- (app/index.tsx:11128, daily_surface_records surface='sharp_card'), so
-- hiding this row hides the forward picks and nothing else.
--
-- And the client already handles an absent row -- it was written to:
--     const cacheRow = (cacheRows && cacheRows[0]) || null;
--     const rawItems = (cacheRow?.data?.items || []) as any[];
-- so no row yields an empty Sharp, not a crash.
--
-- ══ ONE POLICY, NARROWED -- NOT A SECOND POLICY ═══════════════════════
-- 20261021c created exactly one read policy here:
--     CREATE POLICY anon_read ON jerry_cache
--       FOR SELECT TO anon, authenticated USING (true)
-- Postgres ORs multiple permissive policies together, so ADDING a
-- restrictive-looking second policy would not subtract anything -- the
-- existing USING (true) would still admit every row. The only correct move
-- is to replace that one policy with a narrower predicate. Getting this
-- wrong is silent: the migration would apply, report success, and gate
-- nothing.
--
-- ══ DEFAULT-DENY, PROSPECTIVE, AND SCOPED TO sharp_card ═══════════════
-- Same 2026-12-11 boundary as the other two gates, so no past day is
-- retroactively hidden from the app. Only keys matching 'sharp_card_%' are
-- considered; every other cache_key keeps USING (true).

ALTER TABLE public.jerry_cache ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS anon_read ON public.jerry_cache;

CREATE POLICY anon_read ON public.jerry_cache
  FOR SELECT TO anon, authenticated
  USING (
    -- Readable unless it is an unreleased Sharp card on/after the boundary.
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

-- ══ VERIFY after applying ═════════════════════════════════════════════
-- These must be run with the ANON key, not service_role -- service_role
-- bypasses RLS and would show the row either way, which is exactly the
-- false pass to avoid. From mlb_pipeline:
--
--   python - <<'PY'
--   import os, requests
--   from dotenv import load_dotenv; load_dotenv()
--   U = os.environ['SUPABASE_URL'].rstrip('/')
--   A = os.environ['SUPABASE_ANON_KEY']
--   H = {'apikey': A, 'Authorization': f'Bearer {A}'}
--   r = requests.get(f'{U}/rest/v1/jerry_cache', headers=H, params={
--       'select': 'cache_key', 'cache_key': 'eq.sharp_card_2026-12-14'})
--   print('anon sees held Sharp rows:', len(r.json()))   # expect 0
--   r = requests.get(f'{U}/rest/v1/jerry_cache', headers=H, params={
--       'select': 'cache_key', 'cache_key': 'eq.sweat_card_2026-12-14'})
--   print('anon still sees other keys:', len(r.json()))  # expect 1
--   PY
--
-- 1. Held today  -> anon sees 0 rows for sharp_card_2026-12-14.
-- 2. Not scoped too wide -> anon still sees sweat_card_2026-12-14 (1 row);
--    that surface is gated inside its RPC, not here.
-- 3. Past days untouched -> anon sees sharp_card_2026-12-10 (before the
--    boundary) even though it carries no live stamp.
-- 4. A live stamp releases:
--      UPDATE jerry_cache
--         SET data = jsonb_set(data, '{_release}', '{"state":"live"}'::jsonb)
--       WHERE cache_key = 'sharp_card_' || slate_date_et()::TEXT;
--    then re-run step 1 -> expect 1. Then put it back:
--      UPDATE jerry_cache SET data = jsonb_set(data, '{_release}',
--                                              '{"state":"draft"}'::jsonb)
--       WHERE cache_key = 'sharp_card_' || slate_date_et()::TEXT;
--    NOTE: step 4 briefly publishes the engine's Sharp to real users. Skip
--    it and let the first real owner card prove the open path instead.
-- 5. The pipeline is unaffected: with the service_role key, the same select
--    must still return the row.
