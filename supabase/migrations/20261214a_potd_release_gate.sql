-- 2026-12-14a  The POTD RPC honours the release gate
-- ============================================================
-- ANDY 2026-12-14, 00:17 ET: "right now its midnight 17 eastern but i see a
-- sweat card in app that was produced through workflows why if i asked that i
-- want to buy off every morning on sweat card, POTd, and the sharp"
--
-- WHY HE SAW IT. The Python half worked: the engine built
-- sweat_card_2026-12-14 and sharp_card_2026-12-14 at 23:03-23:06 ET on 12-13
-- and BOTH carry `_release = {"state":"draft"}`. The server half never
-- shipped -- 20261210a_sweat_card_release_gate.sql was written on 12-10 for
-- this exact request and WAS NEVER APPLIED. Proof, taken live at 00:20 ET:
--
--     SELECT ... FROM get_todays_sweat_card()
--       -> _release {"state":"draft"} returned INTACT, 2 picks, potd present
--
-- The function still has its 20260503 body, which hands the row through
-- untouched. And `_release` has no other reader anywhere: the app has ZERO
-- references to it (grep across app/*.tsx), so a draft rendered exactly like
-- an approved card. A marker nobody reads is not a gate.
--
-- ══ WHY POTD NEEDS ITS OWN MIGRATION ══════════════════════════════════
-- 20261210a says the POTD is a direct `.from('jerry_cache')` select and so
-- would need a client change. That is no longer true: app/index.tsx:7421
-- reads `supabase.rpc('get_todays_potd')`. So this surface IS gateable
-- server-side, and every installed client is protected immediately without
-- an app build. (The Sharp is still a raw select -- app/index.tsx:11045,
-- `.eq('cache_key', 'sharp_card_' || today)` -- so it is NOT covered here
-- and needs either its own RPC plus a client change, or an RLS policy. See
-- B356.)
--
-- ══ IT RETURNS THE ROW AS A no-play, IT DOES NOT RETURN NOTHING ════════
-- Returning no row leaves `supabaseCache` null at app/index.tsx:7422 and
-- falls past every branch, which is untested ground. The app ALREADY has a
-- rendered held state: `data.noPlay` short-circuits at ~7435 and renders
-- REST DAY copy from `narrative || reason`. We know that path works and we
-- know it renders ahead of `game`, because a STALE noPlay marker is exactly
-- what put "REST DAY - no Play of the Day tonight" on screen over declared,
-- graded picks on 12-11 and 12-12 (see the comment at
-- apply_owner_card_to_blob.py:~392). So the gate speaks the app's own
-- existing vocabulary rather than inventing a state nothing renders.
--
-- Unlike the Sweat Card, NOTHING is preserved from the payload: every key of
-- best_bet_<date> (anchor, leanDisplay, game, score, sub...) IS the pick.
-- The RECORD is not in here -- the app reads it from
-- daily_best_bet_history separately (app/index.tsx:6969, 7062) -- so holding
-- this payload hides the forward pick and never the receipts.
--
-- ══ THE STAMP THIS DEPENDS ON ═════════════════════════════════════════
-- apply_owner_card_to_blob.py did NOT stamp `_release` on best_bet -- it got
-- neither the mark_live the Sweat Card gets (~line 318) nor the one the
-- Sharp gets (~569). Gating on `_release` without fixing that would have
-- held ANDY'S OWN POTD, which is worse than the bug being fixed. The same
-- commit as this migration adds `bb = mark_live(bb, 'Andy', 1)` before the
-- best_bet write. `anchor = 'manual_owner_pick'` was NOT reused as the gate
-- key: it records who WROTE the pick, which is a different claim from
-- approved for release, and it would have left the three surfaces gated on
-- three different things.
--
-- ══ DEFAULT-DENY, PROSPECTIVE ═════════════════════════════════════════
-- Same '2026-12-11' boundary as the Sweat Card gate and for the same
-- reason: an absent `_release` on a date before the gate armed is released,
-- so no past day is retroactively blanked. From the boundary on, absent
-- means held.
--
-- ══ SECURITY INVOKER ══════════════════════════════════════════════════
-- No SECURITY DEFINER, matching 20261021c_rls_close_anon_writes: all client
-- RPCs run with the CALLER's privileges. LANGUAGE becomes plpgsql because a
-- conditional rewrite is not a single SELECT.

CREATE OR REPLACE FUNCTION get_todays_potd()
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
   WHERE game_id = 'best_bet_' || slate_date_et()::TEXT
   LIMIT 1;

  IF NOT FOUND THEN
    RETURN;                      -- no POTD built yet; unchanged behaviour
  END IF;

  -- Fail closed: an unreadable release state is not an approval.
  IF r.data IS NULL OR jsonb_typeof(r.data) <> 'object' THEN
    r.data := jsonb_build_object(
      'noPlay', TRUE, '_release_held', TRUE,
      'reason', 'awaiting owner approval');
    RETURN NEXT r;
    RETURN;
  END IF;

  state_txt := NULLIF(BTRIM(COALESCE(r.data -> '_release' ->> 'state', '')), '');

  IF state_txt IS NOT NULL THEN
    released := (LOWER(state_txt) = 'live');
  ELSE
    released := (slate_date_et()::TEXT < '2026-12-11');
  END IF;

  IF NOT released THEN
    -- Speak the app's own held state. `narrative` is carried because the
    -- client renders `narrative || reason` and the row-level narrative
    -- column is the nicer copy when it exists.
    r.data := jsonb_build_object(
      'noPlay',        TRUE,
      '_release_held', TRUE,
      'reason',        'awaiting owner approval',
      'generatedAt',   COALESCE(r.data ->> 'generatedAt',
                                slate_date_et()::TEXT),
      '_release',      COALESCE(r.data -> '_release', 'null'::jsonb));
  END IF;

  RETURN NEXT r;
END;
$$;

GRANT EXECUTE ON FUNCTION get_todays_potd() TO anon, authenticated;

-- ══ VERIFY after applying ═════════════════════════════════════════════
-- 1. Today (12-14) the engine's card is stamped draft, so this must HOLD:
--
--      SELECT (data ? '_release_held')  AS held,
--             data ->> 'noPlay'         AS no_play,
--             (data ? 'leanDisplay')    AS pick_present,
--             data ->> 'anchor'         AS anchor
--        FROM get_todays_potd();
--
--    Expect: held = true, no_play = true, pick_present = false,
--            anchor = NULL.  Before this migration the same query returns
--            held = false and anchor = 'cross_sport_potd_v1'.
--
-- 2. Prove a live stamp releases, then put it back:
--
--      UPDATE jerry_cache
--         SET data = jsonb_set(data, '{_release}', '{"state":"live"}'::jsonb)
--       WHERE game_id = 'best_bet_' || slate_date_et()::TEXT;
--      SELECT (data ? '_release_held') AS held, data ->> 'leanDisplay' AS pick
--        FROM get_todays_potd();
--      -- Expect: held = false, pick = the real pick.
--      UPDATE jerry_cache SET data = data - '_release'
--       WHERE game_id = 'best_bet_' || slate_date_et()::TEXT;
--
-- 3. The record must be untouched either way -- it is not in this payload:
--
--      SELECT count(*) FROM daily_best_bet_history
--       WHERE bet_date = slate_date_et();
--      -- Expect: unchanged by this migration.
