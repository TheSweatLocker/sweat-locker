-- 2026-12-10a  The Sweat Card RPC honours the release gate
-- ============================================================
-- ANDY: "Probably need to tweak so nothing surfaces until i buy off on those
-- in the morning. I want ot control waht is getting put out to users os rigth
-- now there is a POTD but i probably intend on changing"
--
-- Server-side half of `_release` (mlb_pipeline/owner_curation_lock.py, shipped
-- 9176066a). The gate is DEFAULT-DENY from 2026-12-11: the card generators
-- stamp 'draft' through owner_curation_lock.preserve and can never release;
-- apply_owner_card_to_blob.py is the only writer of a live stamp.
--
-- WHY THIS SURFACE FIRST. The Sweat Card is the only one of the three curated
-- surfaces the app reads through an RPC (`get_todays_sweat_card`). The Sharp
-- and the POTD are direct `.from('jerry_cache')` selects, so gating those
-- needs a client change and would only protect users who UPDATE the app.
-- Changing the function protects every installed client immediately.
--
-- ══ IT STRIPS THE PICKS. IT DOES NOT DROP THE ROW. ════════════════════
-- This is the whole design, and the obvious implementation is wrong.
--
-- Returning no row would make the app fall to `setSweatCard({noCard: true})`
-- (app/index.tsx:7388), which looks like the clean "nothing approved yet"
-- state. But `yesterday_recap`, `tier_rates_30d` and `audit_roll_up` live
-- INSIDE this payload -- verified on sweat_card_2026-12-10, all three are
-- top-level keys -- and the dashboard renders yesterday's result from
-- `sweatCard.yesterday_recap.potd` (app/index.tsx:14696-14699). Dropping the
-- row would therefore hide THE RECORD, which is the one thing Andy said must
-- stay up, and would hide the receipts the brand is built on.
--
-- So the row is returned with the forward-looking plays removed and the
-- record left alone. No client change is needed for this to be safe:
-- `cardPicks` already guards both list fields with Array.isArray
-- (app/index.tsx:2168-2174), so empty arrays render an empty card rather
-- than crashing, and `sweatCard.potd` is not read by the client at all --
-- every `.potd` reference in app/index.tsx is `yesterday_recap.potd`.
--
-- ══ ALLOWLIST, NOT BLOCKLIST ══════════════════════════════════════════
-- The held payload is BUILT from the keys named below, not produced by
-- deleting a list of pick keys. A blocklist leaks the next pick field
-- somebody adds to generate_sweat_card.py, because nobody will remember to
-- come back here -- and a gate that leaks silently is the class of defect
-- this repo keeps paying for. Default-deny applies to the payload's SHAPE,
-- not just to the release state.
--
-- ══ THE STORED BLOB IS UNTOUCHED ══════════════════════════════════════
-- This filters what the FUNCTION RETURNS. jerry_cache still holds the whole
-- card, so every other reader sees everything it did before:
-- backfill_public_receipts (which sources jerry_cache.sharp_card),
-- log_owner_card, apply_owner_card_to_blob's read-back, and the consistency
-- watchdogs. That is why this was chosen over the draft-key alternative,
-- which would have made the live key ABSENT on an unreleased day and broken
-- four readers to fix one.
--
-- ══ SECURITY INVOKER IS LOAD-BEARING ══════════════════════════════════
-- No SECURITY DEFINER clause, deliberately. 20261021c_rls_close_anon_writes
-- states that all four client RPCs run as SECURITY INVOKER with the CALLER's
-- privileges, and that a table reached only through one of them still needs a
-- read policy "or the tab goes dark, and it would go dark on a build that
-- cannot be hot-fixed". LANGUAGE changes to plpgsql (a CASE over a jsonb path
-- plus a conditional rewrite is not a single SELECT), which does not alter
-- the privilege model. STABLE is kept.
--
-- ══ THE PREDICATE MIRRORS owner_curation_lock.is_released EXACTLY ══════
--     r = data.get('_release')
--     if isinstance(r, dict) and r.get('state'):
--         return str(r['state']).strip().lower() == 'live'
--     return not (card_date and str(card_date)[:10] >= '2026-12-11')
--
-- Three behaviours that each matter:
--   * a PRESENT state that is not 'live'  -> held (never falls through)
--   * an ABSENT, empty or non-object `_release` -> the DATE rule decides, so
--     cards built before the gate existed are NOT retroactively blanked
--   * `data` that is not a jsonb object -> held entirely (fail closed).
--     The Python writers json.loads a string payload; a row that somehow
--     stored one would make jsonb_each raise, so it is caught, not trusted.
--
-- Compared as TEXT (`slate_date_et()::TEXT < '2026-12-11'`) rather than cast
-- to DATE: ISO-8601 dates sort correctly as text, it matches the Python which
-- slices `str(card_date)[:10]`, and it is correct whether slate_date_et()
-- returns DATE or TEXT. The original definition wrote `slate_date_et()::TEXT`
-- for the key, so that cast is already known to work.
--
-- Apply via Supabase SQL editor. Reversible: re-run 20260503_sweat_card_rpc.
-- To change when the gate arms, move the one date literal below AND
-- RELEASE_GATE_ACTIVE_FROM in mlb_pipeline/owner_curation_lock.py together.

CREATE OR REPLACE FUNCTION get_todays_sweat_card()
RETURNS SETOF jerry_cache
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
  r          jerry_cache;
  state_txt  TEXT;
  released   BOOLEAN;
BEGIN
  SELECT * INTO r
    FROM jerry_cache
   WHERE game_id = 'sweat_card_' || slate_date_et()::TEXT
   LIMIT 1;

  IF NOT FOUND THEN
    RETURN;                      -- no card built yet; unchanged behaviour
  END IF;

  -- Fail closed on a payload that is not an object: jsonb_each would raise
  -- on it, and an unreadable release state is not an approval.
  IF r.data IS NULL OR jsonb_typeof(r.data) <> 'object' THEN
    r.data := jsonb_build_object('_release_held', TRUE);
    RETURN NEXT r;
    RETURN;
  END IF;

  state_txt := NULLIF(BTRIM(COALESCE(r.data -> '_release' ->> 'state', '')), '');

  IF state_txt IS NOT NULL THEN
    released := (LOWER(state_txt) = 'live');
  ELSE
    -- absent / empty / non-object `_release`: prospective only
    released := (slate_date_et()::TEXT < '2026-12-11');
  END IF;

  IF NOT released THEN
    r.data := (
      SELECT COALESCE(jsonb_object_agg(e.key, e.value), '{}'::jsonb)
        FROM jsonb_each(r.data) AS e
       WHERE e.key IN (
         -- THE RECORD. Never gated: historical fact, needs no approval.
         'yesterday_recap', 'tier_rates_30d', 'audit_roll_up',
         -- SLATE CONTEXT. Counts and schedule, names no play.
         'sport_counts', 'total_games', 'slate_date', 'slate_density',
         'active_sports', 'upcoming_events',
         -- ORDERING KNOBS. A cap and a bool, not picks.
         'unified_top_picks_cap', 'unified_football_priority',
         -- PROVENANCE, so a held card can still show its freshness stamp.
         'generated_at', '_card_built_at', '_jerry_reads_latest_at',
         '_synced', '_release'
       )
    ) || jsonb_build_object('_release_held', TRUE);
  END IF;

  RETURN NEXT r;
END;
$$;

GRANT EXECUTE ON FUNCTION get_todays_sweat_card() TO anon, authenticated;

-- ══ VERIFY after applying ═════════════════════════════════════════════
-- 1. The gate is not armed until 2026-12-11, so TODAY this must still
--    return the full card. Expect _release_held to be absent and a
--    non-zero pick count:
--
--      SELECT (data ? '_release_held')            AS held,
--             jsonb_array_length(COALESCE(data->'unified_top_picks','[]'))
--                                                  AS picks,
--             (data ? 'yesterday_recap')           AS recap_present
--        FROM get_todays_sweat_card();
--
--    Expect: held = false, picks > 0, recap_present = true.
--
-- 2. Prove the gate FIRES, without waiting for tomorrow. Stamp today's card
--    a draft, re-read, then put it back:
--
--      UPDATE jerry_cache
--         SET data = jsonb_set(data, '{_release}', '{"state":"draft"}'::jsonb)
--       WHERE game_id = 'sweat_card_' || slate_date_et()::TEXT;
--
--      SELECT (data ? '_release_held')   AS held,
--             (data ? 'unified_top_picks') AS picks_present,
--             (data ? 'potd')              AS potd_present,
--             (data ? 'yesterday_recap')   AS recap_present,
--             (data ? 'tier_rates_30d')    AS rates_present
--        FROM get_todays_sweat_card();
--
--    Expect: held = true, picks_present = false, potd_present = false,
--            recap_present = TRUE, rates_present = TRUE.
--
--      UPDATE jerry_cache SET data = data - '_release'
--       WHERE game_id = 'sweat_card_' || slate_date_et()::TEXT;
--
-- 3. And that a live stamp releases:
--
--      UPDATE jerry_cache
--         SET data = jsonb_set(data, '{_release}', '{"state":"live"}'::jsonb)
--       WHERE game_id = 'sweat_card_' || slate_date_et()::TEXT;
--      SELECT (data ? '_release_held') AS held FROM get_todays_sweat_card();
--      -- Expect held = false. Then: UPDATE ... SET data = data - '_release';
