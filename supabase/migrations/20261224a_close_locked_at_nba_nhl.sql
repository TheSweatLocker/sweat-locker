-- 20261224a · add close_locked_at to nba_game_context and nhl_game_context
--
-- WHY: freeze_closing_lines.py stamps close_locked_at to mark a close as the
-- TRUE pregame number rather than whatever the odds poller last wrote. The
-- column exists on mlb/nfl/ncaaf/ncaab_game_context but was never added to
-- NBA or NHL, so the freeze query 400s with 42703 and those two sports can
-- never have a verified close. Found 2026-12-24 via sb_observer's schema sink.
--
-- AFTER APPLYING: empty PENDING_COLUMN in freeze_closing_lines.py (it is
-- {'NHL','NBA'} today) or the freeze stays disabled for them, and re-run
--   python freeze_closing_lines.py --verify-schema
-- which must print 0 sports with a missing column.
--
-- Nullable on purpose: NULL means "not frozen", which is what every existing
-- row is and what the freeze query filters on (close_locked_at=is.null).
-- No backfill -- a stamp on a past game would assert a guarantee nothing
-- verified. Those closes are unverifiable and must stay NULL.

ALTER TABLE nba_game_context ADD COLUMN IF NOT EXISTS close_locked_at timestamptz;
ALTER TABLE nhl_game_context ADD COLUMN IF NOT EXISTS close_locked_at timestamptz;

-- The freeze filters on close_locked_at IS NULL joined with a start-time
-- bound, on every run of a 10-minute cron.
CREATE INDEX IF NOT EXISTS nba_game_context_close_unlocked_idx
    ON nba_game_context (commence_time_utc)
    WHERE close_locked_at IS NULL;

CREATE INDEX IF NOT EXISTS nhl_game_context_close_unlocked_idx
    ON nhl_game_context (commence_time)
    WHERE close_locked_at IS NULL;
