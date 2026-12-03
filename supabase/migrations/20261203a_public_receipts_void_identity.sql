-- 20261203a — stop an identical VOIDed receipt being minted again (B303)
--
-- 20261025a made the unique index PARTIAL:
--     WHERE result IS NULL OR lower(result) <> 'void'
-- so a voided receipt could be replaced by the correct side. That rule is
-- right and 297 real void+replacement pairs depend on it.
--
-- But it leaves voided rows with NO uniqueness at all, and every re-run of
-- a capture or the nightly backfill re-inserted them. Measured 2026-12-03
-- before the cleanup: 30,079 surplus rows across 1,111 picks, 29,750 of
-- them VOID, one wager (prop_jerry_reads/79464) stored 335 times.
--
-- The code-side guard in public_receipt._live_keys now refuses a re-mint
-- on the strict identity below. This index is the same rule at the table,
-- so a writer that bypasses the screen cannot reopen the hole -- that has
-- now happened twice (2026-11-25 and again on 2026-12-03).
--
-- It CANNOT block the replacement the void exemption exists for: a
-- replacement carries a different pick_side or pick_line by definition,
-- and both are in the key.
--
-- Coalesced because a UNIQUE index treats NULLs as distinct, which would
-- let every moneyline row (pick_line IS NULL) duplicate freely.

CREATE UNIQUE INDEX IF NOT EXISTS public_receipts_void_identity_uidx
    ON public.public_receipts (
        sport,
        surface,
        game_date,
        source_id,
        coalesce(market, ''),
        coalesce(pick_side, ''),
        coalesce(pick_line, -999999::numeric),
        coalesce(player_name, ''),
        coalesce(prop_type, '')
    )
    WHERE lower(result) = 'void';

COMMENT ON INDEX public.public_receipts_void_identity_uidx IS
    'B303: a voided receipt sits outside the 20261025a partial index, so it '
    'could be re-inserted without limit. This pins the strict identity of a '
    'void while still allowing a replacement on a different side or line.';
