-- 2026-12-14d  The gate worked, and hid 335 rows it was never aimed at
-- ============================================================
-- 20261214c closed The Sharp correctly -- verified with the ANON key: today's
-- draft reads 0, a probe stamped live reads 1, 12-10 (before the boundary)
-- reads 1, service_role still reads everything. Then the row counts:
--
--   jerry_cache, all rows      anon 9022   service 9358    -> 336 hidden
--   cache_key LIKE sharp_card% anon  102   service  103    ->   1 hidden
--
-- One Sharp card held, as designed. And 335 other rows gone.
--
-- ══ WHY ═══════════════════════════════════════════════════════════════
-- All 335 have cache_key IS NULL -- per-game narrative rows from an older
-- keying scheme (game_id = '<md5>_<date>'), newest 2026-06-06. For them the
-- predicate is not FALSE, it is NULL:
--
--   NULL LIKE 'sharp_card\_%'              -> NULL
--   substring(NULL FROM 12) >= '2026-12-11'-> NULL
--   NULL AND NULL AND true                 -> NULL
--   NOT NULL                               -> NULL
--
-- and RLS admits a row only when its policy evaluates to TRUE. NULL denies.
-- **A default-deny predicate over a nullable column has to be TOTAL.** A
-- three-term AND on a nullable column is not a boolean, it is three-valued,
-- and `NOT` does not rescue it -- so a predicate written to hide one kind of
-- row hid 335 of a kind it never mentioned.
--
-- ══ MEASURED IMPACT TODAY: NONE -- SAID PLAINLY, NOT ASSUMED ══════════
-- The only client path that reads those rows is app/index.tsx:8179,
-- `.eq('game_id', gameKey).eq('sport', sport).single()` -- the per-game Jerry
-- narrative cache. It is wrapped in try/catch and gated on `ageMin < 480`
-- (8 hours), so every one of these six-month-old rows was ALREADY being
-- discarded by that gate; a miss regenerates the narrative. Nothing has
-- written a NULL cache_key row since 2026-06-06. So this was dormant, not a
-- live outage -- and it is fixed here rather than filed, because the next
-- game_id-keyed write would have been invisible to the app with no error.
--
-- ══ THE FIX ═══════════════════════════════════════════════════════════
-- COALESCE the whole hidden-test to FALSE. Unknown now means "readable",
-- which is the correct default for every key this gate is not about. The
-- Sharp branch is unchanged: a sharp_card_ row on/after the boundary has a
-- non-NULL cache_key by construction, so its three terms are all known.

ALTER TABLE public.jerry_cache ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS anon_read ON public.jerry_cache;

CREATE POLICY anon_read ON public.jerry_cache
  FOR SELECT TO anon, authenticated
  USING (
    NOT COALESCE(
      (
            cache_key LIKE 'sharp_card\_%'
        AND substring(cache_key FROM 12) >= '2026-12-11'
        AND COALESCE(
              LOWER(NULLIF(BTRIM(
                CASE WHEN jsonb_typeof(data) = 'object'
                     THEN data -> '_release' ->> 'state'
                     ELSE NULL END), '')),
              '') <> 'live'
      ),
      false
    )
  );

-- ══ VERIFY (ANON key -- service_role bypasses RLS and is a false pass) ══
-- The whole point is that ONE number moves and the other four do not:
--
--   all rows                     anon 9357  (was 9022, service 9358)
--   cache_key IS NULL            anon  335  (was 0)
--   cache_key LIKE sharp_card%   anon  102  (unchanged -- still 1 held)
--   sharp_card_<today> draft     anon    0  (unchanged)
--   sharp_card_2026-12-10        anon    1  (unchanged)
--
-- Run mlb_pipeline/_rls_14c_verify.py again: all five cases must still pass.
-- If the sharp_card count moves, the COALESCE was put in the wrong place and
-- the gate is open again.
