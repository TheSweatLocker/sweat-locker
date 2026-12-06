-- ════════════════════════════════════════════════════════════════════════
-- 2026-12-06 · ONE ENFORCEMENT POINT PER COLUMN, FOR ALL SIX SPORTS
--
-- ANDY: "do the one composer per column fix".
--
-- WHAT THE MEASUREMENT SAID. `primary_play` has 24 SCHEDULED writers plus a
-- composer per sport. They are not 24 composers -- they are one composer and
-- ~23 post-hoc mutators, each doing read-modify-write and each
-- re-implementing whatever invariant it happens to care about. Miss one and
-- it fails silently. That single pattern is behind most of what broke on
-- 12-06:
--
--     the .env guard        present in 407 files, missing from 3
--     the NCAAB totals cap  in one of two composers
--     `line` on a total     set by one writer, not the other
--     repair_spread_labels  scheduled for 4 sports, not the 5th
--     run_step.sh           on some workflow steps, not others
--     the publication freeze in 1 of 5 resolvers (B305)
--
-- A Python chokepoint cannot fix that class, because a writer that forgets
-- to call the chokepoint is exactly the bug. The fix has to be somewhere a
-- writer CANNOT forget, and that already exists: `enforce_pick_lock()`, a
-- BEFORE UPDATE trigger that freezes a locked pick's SIDE, MARKET and TEAM
-- while letting the LINE track the market, and logs every refusal to
-- pick_lock_drift.
--
-- IT WAS LIVE ON TWO SPORTS OF SIX. Measured 2026-12-06 over 11-25..12-06:
--
--     NFL     29 picks, pick_locked_at set on  29  (100.0%)
--     NCAAF   78 picks, pick_locked_at set on  70  ( 89.7%)
--     NCAAB   no pick_locked_at column at all
--     NBA     no pick_locked_at column at all
--     NHL     no pick_locked_at column at all
--     MLB     no pick_locked_at column at all
--
-- That is why 12-06 went wrong the way it did. Re-running
-- ncaab_resolve_primary_play mid-day rewrote `primary_play` under 17 already
-- published NCAAB receipts -- 'Siena ML' @ -195 became 'Quinnipiac ML', and a
-- published sharp_card play became no pick at all. On NFL or NCAAF the
-- trigger would have refused both and written the attempt to
-- pick_lock_drift. On NCAAB there was nothing to refuse it.
--
-- WHAT THIS MIGRATION DOES
--   1. Adds `pick_locked_at` to the four context tables that lack it.
--   2. Generalises enforce_pick_lock() so it resolves each table's OWN
--      start-time column instead of hard-coding the football one.
--   3. Attaches the trigger to those four tables.
--   4. Stamps rows that already carry a pick, so today's slates are
--      protected immediately rather than from the next first-publish.
--
-- THE START-TIME COLUMN IS NAMED DIFFERENTLY IN EVERY SPORT, which is why
-- the old body could only ever serve football
-- ([[feedback_football_and_the_rest_name_columns_differently]]):
--
--     nfl_game_context    kickoff_utc         timestamptz
--     ncaaf_game_context  kickoff_utc         timestamptz
--     ncaab_game_context  game_time_et        timestamptz  (stores UTC)
--     nba_game_context    commence_time_utc   timestamptz
--     nhl_game_context    commence_time       timestamptz
--     mlb_game_context    (none -- game_date only)
--
-- `OLD.kickoff_utc` cannot be written in a function shared by tables that
-- lack the column, so the start time is read through `to_jsonb(OLD)`, which
-- is shape-agnostic. All five timestamps are timestamptz, so one comparison
-- to now() is correct for all of them -- and ncaab's `game_time_et` really
-- does store UTC despite its name, verified on 1,369 of 1,369 rows, so it is
-- compared RAW and NOT shifted ([[feedback_game_time_et_stores_utc]]).
--
-- MLB HAS NO START TIMESTAMP, so it gets the coarse fallback: a game whose
-- DATE is already past in ET has certainly started. That is weaker than the
-- other five by one day, and it is recorded here rather than left as a
-- silent hole. MLB is out of season; when a first-pitch column lands, add it
-- to the CASE and the fallback stops being used.
--
-- WHAT IS DELIBERATELY NOT CHANGED: the rule itself. Stamped-but-not-started
-- still allows the NUMBER to move, because a stale line published as a pick
-- is its own defect and the 10-31 note counts 799 refusals that were pure
-- line refreshes. The NCAAB Python freeze shipped earlier today was
-- STRICTER than this -- it froze the whole pick on publication -- and is
-- relaxed in the same commit to match, so there is one rule rather than two
-- ([[feedback_a_convention_with_correct_readers]]).
--
-- NO BEGIN/COMMIT, deliberately: a trailing failure must not roll back good
-- work. NO `NOTIFY pgrst` -- it makes the SQL client report 42P01 whether
-- the migration succeeded or failed, and it is not needed for the trigger to
-- take effect. The new column reaches the REST API on PostgREST's own schema
-- refresh; the trigger protects rows from the moment this runs, regardless.
--
-- VERIFY BY ARTEFACT:
--     python mlb_pipeline/check_pick_lock_version.py
--     python mlb_pipeline/test_pick_lock_every_sport.py
-- ════════════════════════════════════════════════════════════════════════

ALTER TABLE public.ncaab_game_context
    ADD COLUMN IF NOT EXISTS pick_locked_at TIMESTAMPTZ;
ALTER TABLE public.nba_game_context
    ADD COLUMN IF NOT EXISTS pick_locked_at TIMESTAMPTZ;
ALTER TABLE public.nhl_game_context
    ADD COLUMN IF NOT EXISTS pick_locked_at TIMESTAMPTZ;
ALTER TABLE public.mlb_game_context
    ADD COLUMN IF NOT EXISTS pick_locked_at TIMESTAMPTZ;

-- `reason` already exists (20261007a). Re-stated with IF NOT EXISTS so this
-- file is self-sufficient on a fresh database.
ALTER TABLE public.pick_lock_drift
    ADD COLUMN IF NOT EXISTS reason TEXT;

-- ── the one enforcement point, now sport-agnostic ───────────────────────
CREATE OR REPLACE FUNCTION public.enforce_pick_lock() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    sport_val  TEXT;
    start_col  TEXT;
    start_ts   TIMESTAMPTZ;
    old_lbl    TEXT;
    new_lbl    TEXT;
    old_team   TEXT;
    new_team   TEXT;
    started    BOOLEAN;
BEGIN
    sport_val := CASE TG_TABLE_NAME
                     WHEN 'ncaaf_game_context' THEN 'NCAAF'
                     WHEN 'nfl_game_context'   THEN 'NFL'
                     WHEN 'ncaab_game_context' THEN 'NCAAB'
                     WHEN 'nba_game_context'   THEN 'NBA'
                     WHEN 'nhl_game_context'   THEN 'NHL'
                     WHEN 'mlb_game_context'   THEN 'MLB'
                     ELSE upper(replace(TG_TABLE_NAME, '_game_context', ''))
                 END;

    -- Each sport names its start time differently. Read it through jsonb so
    -- one function body can serve tables of different shapes; naming the
    -- column directly raises on every table that does not have it.
    start_col := CASE TG_TABLE_NAME
                     WHEN 'ncaaf_game_context' THEN 'kickoff_utc'
                     WHEN 'nfl_game_context'   THEN 'kickoff_utc'
                     WHEN 'ncaab_game_context' THEN 'game_time_et'
                     WHEN 'nba_game_context'   THEN 'commence_time_utc'
                     WHEN 'nhl_game_context'   THEN 'commence_time'
                     ELSE NULL
                 END;

    -- No pick yet -> nothing to protect.
    IF OLD.primary_play IS NULL THEN
        RETURN NEW;
    END IF;

    IF start_col IS NOT NULL THEN
        BEGIN
            start_ts := (to_jsonb(OLD) ->> start_col)::timestamptz;
        EXCEPTION WHEN others THEN
            -- An unparseable or absent value must not make the trigger
            -- throw and take the whole UPDATE with it. Unknown start time
            -- counts as NOT started, matching _has_started in Python.
            start_ts := NULL;
        END;
        started := (start_ts IS NOT NULL AND start_ts <= now());
    ELSE
        -- MLB: no start timestamp exists. A game whose ET date is already
        -- past has certainly started. One day coarser than the rest.
        started := COALESCE(
            (to_jsonb(OLD) ->> 'game_date')::date
                < (now() AT TIME ZONE 'America/New_York')::date,
            false);
    END IF;

    -- Not stamped and not started -> provisional, freely writable.
    IF OLD.pick_locked_at IS NULL AND NOT started THEN
        RETURN NEW;
    END IF;

    old_lbl := OLD.primary_play->>'label';
    new_lbl := NEW.primary_play->>'label';

    -- Identical label: nothing to decide. Sub-text, conviction and audit
    -- notes churn on every rebuild and are not the pick.
    IF new_lbl IS NOT DISTINCT FROM old_lbl THEN
        NEW.pick_locked_at := OLD.pick_locked_at;
        RETURN NEW;
    END IF;

    -- ── STARTED: freeze everything, number included ─────────────────────
    -- A settled price must never be restated. This is the receipt-integrity
    -- half of the trigger and it is deliberately stricter than the rest.
    IF started THEN
        INSERT INTO public.pick_lock_drift
            (sport, game_id, kept_label, wanted_label, kept, wanted, reason)
        VALUES (sport_val, OLD.game_id, old_lbl, new_lbl,
                OLD.primary_play, NEW.primary_play,
                'game already started - price is frozen');
        NEW.primary_play   := OLD.primary_play;
        NEW.pick_locked_at := OLD.pick_locked_at;
        RETURN NEW;
    END IF;

    -- ── STAMPED BUT NOT STARTED: the pick is frozen, the PRICE is not ───
    -- A pick is identified by its side, its market, and the team named at
    -- the head of the label. The number after the team is the market's, and
    -- the market is allowed to move.
    --
    -- Compare everything up to the LAST space rather than the first token:
    -- college team names contain spaces ("Penn State -7"), and taking the
    -- first token would read "Penn State" and "Penn Quakers" as the same
    -- team.
    old_team := NULLIF(regexp_replace(old_lbl, '\s+\S+$', ''), '');
    new_team := NULLIF(regexp_replace(new_lbl, '\s+\S+$', ''), '');

    IF  (NEW.primary_play->>'side') IS NOT DISTINCT FROM (OLD.primary_play->>'side')
    AND (NEW.primary_play->>'type') IS NOT DISTINCT FROM (OLD.primary_play->>'type')
    AND new_team IS NOT DISTINCT FROM old_team
    THEN
        -- Same bet, new number. Let it through and keep the stamp.
        NEW.pick_locked_at := OLD.pick_locked_at;
        RETURN NEW;
    END IF;

    -- Side, market or team changed -> a different pick. Refuse, and say so.
    INSERT INTO public.pick_lock_drift
        (sport, game_id, kept_label, wanted_label, kept, wanted, reason)
    VALUES (sport_val, OLD.game_id, old_lbl, new_lbl,
            OLD.primary_play, NEW.primary_play,
            format('locked pick changed: side %s->%s type %s->%s team %s->%s',
                   OLD.primary_play->>'side', NEW.primary_play->>'side',
                   OLD.primary_play->>'type', NEW.primary_play->>'type',
                   old_team, new_team));

    NEW.primary_play   := OLD.primary_play;
    NEW.pick_locked_at := OLD.pick_locked_at;
    RETURN NEW;
END;
$$;

COMMENT ON FUNCTION public.enforce_pick_lock() IS
  'Freezes a locked pick''s SIDE, MARKET and TEAM while allowing the LINE to '
  'track the market, so a stale number is never published as a pick. Freezes '
  'everything including the number once the game has started. Resolves each '
  'table''s own start-time column through to_jsonb(OLD), so one body serves '
  'all six sports. Refusals are logged to pick_lock_drift. See 20261206a.';

-- ── attach it to the four tables that had no trigger ────────────────────
DROP TRIGGER IF EXISTS trg_enforce_pick_lock_ncaab ON public.ncaab_game_context;
CREATE TRIGGER trg_enforce_pick_lock_ncaab
BEFORE UPDATE ON public.ncaab_game_context
FOR EACH ROW EXECUTE FUNCTION public.enforce_pick_lock();

DROP TRIGGER IF EXISTS trg_enforce_pick_lock_nba ON public.nba_game_context;
CREATE TRIGGER trg_enforce_pick_lock_nba
BEFORE UPDATE ON public.nba_game_context
FOR EACH ROW EXECUTE FUNCTION public.enforce_pick_lock();

DROP TRIGGER IF EXISTS trg_enforce_pick_lock_nhl ON public.nhl_game_context;
CREATE TRIGGER trg_enforce_pick_lock_nhl
BEFORE UPDATE ON public.nhl_game_context
FOR EACH ROW EXECUTE FUNCTION public.enforce_pick_lock();

DROP TRIGGER IF EXISTS trg_enforce_pick_lock_mlb ON public.mlb_game_context;
CREATE TRIGGER trg_enforce_pick_lock_mlb
BEFORE UPDATE ON public.mlb_game_context
FOR EACH ROW EXECUTE FUNCTION public.enforce_pick_lock();

-- ── stamp what is already published ─────────────────────────────────────
-- Without this, today's slates stay unprotected until each pick happens to
-- be rewritten once. Only rows that ALREADY carry a pick are stamped, and
-- only forward-dated or today's games: stamping a finished game would freeze
-- history for no benefit and the started-branch already covers it.
UPDATE public.ncaab_game_context
   SET pick_locked_at = now()
 WHERE primary_play IS NOT NULL
   AND pick_locked_at IS NULL
   AND game_date >= (now() AT TIME ZONE 'America/New_York')::date;

UPDATE public.nba_game_context
   SET pick_locked_at = now()
 WHERE primary_play IS NOT NULL
   AND pick_locked_at IS NULL
   AND game_date >= (now() AT TIME ZONE 'America/New_York')::date;

UPDATE public.nhl_game_context
   SET pick_locked_at = now()
 WHERE primary_play IS NOT NULL
   AND pick_locked_at IS NULL
   AND game_date >= (now() AT TIME ZONE 'America/New_York')::date;

UPDATE public.mlb_game_context
   SET pick_locked_at = now()
 WHERE primary_play IS NOT NULL
   AND pick_locked_at IS NULL
   AND game_date >= (now() AT TIME ZONE 'America/New_York')::date;
