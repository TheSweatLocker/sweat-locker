-- 20261206c - a void may record WHY, once, and change nothing else (B307)
--
-- == THE DEFECT ===========================================================
-- Measured 2026-12-06 over every row of public_receipts (81,000):
--
--     VOID receipts                                  1,048
--     carrying an audit.void reason                       0
--     `void` key present anywhere in the table            0
--
-- A published receipt's line is IMMUTABLE, so a void is the ONLY remedy
-- available for a receipt that should not stand. That makes audit.void the
-- record of every correction this table has ever made - and it is empty.
--
-- `freeze_receipt_identity` (20260918b) makes `audit` SET-ONCE:
--
--     IF OLD.audit IS NOT NULL THEN NEW.audit := OLD.audit; END IF;
--
-- which is correct and must stay: an audit blob a writer can rewrite lets
-- a receipt be re-narrated after the fact. But it also means a reason can
-- only ever be attached to a receipt whose audit was NULL, and 74.6% of
-- rows carry one from insert (call_verdict 73,653, side_convention
-- 59,590). On 2026-12-06 the reason for voiding receipt 5545826 was
-- refused this way, and PostgREST returned **200**.
--
-- VERIFIED SET-ONCE IS LIVE, not just in this file: of 966 rows carrying
-- `price_backfilled_at` - written by a LATER update, not at insert - ZERO
-- also carry an insert-time key. Every one had a NULL audit first. The
-- deployed body matches 20260918b.
--
-- == WHAT CHANGES =========================================================
-- One narrow admission: on a row that IS void, `audit` may gain a `void`
-- key, once, provided nothing else in the blob moves.
--
--     lower(NEW.result) = 'void'            the row is voided
--     OLD.audit->'void' IS NULL             not yet explained (set-once
--                                           applies to the reason too)
--     NEW.audit->'void' is an object with a non-empty `reason`
--     NEW.audit - 'void' = OLD.audit - 'void'    nothing else moved
--
-- It cannot restate a pick: sport, surface, market, game_date,
-- published_at, player_name, prop_type, pick_side, pick_line, pick_label,
-- source_table and source_id are assigned from OLD above this block and
-- are not touched by it. It cannot erase an existing reason, because the
-- third condition requires the old one to be absent. It cannot blank the
-- blob, because a NULL or non-object NEW.audit fails the guard and falls
-- through to the set-once assignment.
--
-- jsonb_typeof is checked on BOTH sides before the `-` operator runs:
-- `jsonb - text` raises "cannot delete from scalar" on a scalar, and a
-- trigger that throws blocks the grading UPDATE it is riding on. All
-- 78,193 non-null audits are objects today; the guard is for the writer
-- that sends something else tomorrow.
--
-- == WHAT THIS DOES NOT DO ================================================
-- It does not recover the 1,048 reasons already lost. Those were composed
-- in memory, refused, and never stored - there is nothing to backfill, and
-- inventing one would be worse than the gap. Six of the seven committed
-- void writers never attempted a reason at all; that is a code fix
-- (receipt_void.py), not a migration.
--
-- ROLLBACK: re-run 20260918b. Its body is reproduced below unchanged apart
-- from the audit block, so the diff is exactly this one rule. Any reason
-- already written stays in the blob and simply becomes immutable again.
-- ==========================================================================

CREATE OR REPLACE FUNCTION public.freeze_receipt_identity() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- FULLY frozen (required on insert, cannot change):
    NEW.sport         := OLD.sport;
    NEW.surface       := OLD.surface;
    NEW.market        := OLD.market;
    NEW.game_date     := OLD.game_date;
    NEW.published_at  := OLD.published_at;
    NEW.player_name   := OLD.player_name;
    NEW.prop_type     := OLD.prop_type;
    NEW.pick_side     := OLD.pick_side;
    NEW.pick_line     := OLD.pick_line;
    NEW.pick_label    := OLD.pick_label;
    NEW.source_table  := OLD.source_table;
    NEW.source_id     := OLD.source_id;
    -- Set-once (NULL -> value allowed; value -> any other value blocked):
    IF OLD.tier IS NOT NULL THEN
        NEW.tier := OLD.tier;
    END IF;
    IF OLD.conviction IS NOT NULL THEN
        NEW.conviction := OLD.conviction;
    END IF;
    IF OLD.pick_odds IS NOT NULL THEN
        NEW.pick_odds := OLD.pick_odds;
    END IF;
    IF OLD.matchup IS NOT NULL THEN
        NEW.matchup := OLD.matchup;
    END IF;
    -- audit: set-once, EXCEPT that a VOID may record its reason once.
    -- See the header. The reason itself is set-once; everything else in
    -- the blob must be byte-identical.
    IF OLD.audit IS NOT NULL THEN
        IF  lower(COALESCE(NEW.result, '')) = 'void'
        AND jsonb_typeof(OLD.audit) = 'object'
        AND NEW.audit IS NOT NULL
        AND jsonb_typeof(NEW.audit) = 'object'
        AND (OLD.audit -> 'void') IS NULL
        AND jsonb_typeof(NEW.audit -> 'void') = 'object'
        AND COALESCE(NEW.audit -> 'void' ->> 'reason', '') <> ''
        AND (NEW.audit - 'void') = (OLD.audit - 'void')
        THEN
            NULL;   -- admitted: keep NEW.audit as sent
        ELSE
            NEW.audit := OLD.audit;
        END IF;
    END IF;
    -- Fully mutable (grading fills these in post-game):
    -- result, actual_value, graded_at
    RETURN NEW;
END;
$$;

COMMENT ON FUNCTION public.freeze_receipt_identity() IS
    'Freezes a published receipt''s identity. 20261206c (B307): `audit` is '
    'still set-once, but a row whose result is VOID may gain an '
    'audit.void object carrying a non-empty `reason`, once, provided '
    'audit - ''void'' is unchanged. A published line is immutable, so a '
    'void is the only remedy a receipt has; without this the reason for '
    'every correction was silently discarded (0 of 1,048 voids carried '
    'one). Cannot restate a pick: the identity columns are assigned from '
    'OLD above the audit block.';
