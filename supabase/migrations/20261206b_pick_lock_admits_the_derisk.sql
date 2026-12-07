-- ════════════════════════════════════════════════════════════════════════
-- 2026-12-06 · THE BYPASS NEVER BYPASSED ANYTHING
--
-- ANDY: "now fix the post pass bypass".
--
-- WHAT THE BYPASS WAS. apply_pick_gates_post_pass.py wrote every corrected
-- pick in three statements: clear `pick_locked_at`, write `primary_play`,
-- re-stamp. apply_dog_floor.py does the same under --unlock. Both call it
-- "the sanctioned path (per 20260929d)".
--
-- IT HAS BEEN A NO-OP SINCE 2026-10-31. 20260929d made the stamp clearable
-- by deliberately NOT restoring it in the identical-label branch, and said
-- so in a comment: "deliberately does NOT restore OLD.pick_locked_at. That
-- line is what made the stamp unclearable." 20261007a reintroduced exactly
-- that line, 20261031a re-applied it, and 20261206a carried it forward. So
-- a PATCH of {"pick_locked_at": null} -- which changes no label -- lands in
-- the identical-label branch and has its stamp written straight back.
--
-- PROVEN ON LIVE ROWS, not inferred: the post-pass attempted the clear on
-- DET@ATL 57 times today. `pick_locked_at` still reads 2026-11-25T21:57:19,
-- the value it had before the first attempt. The ritual runs, logs nothing,
-- and changes nothing.
--
-- WHAT IT COST. Measured over the whole drift log (5,488 rows,
-- 09-29..12-06): 140 heavy-ML reroutes refused across 11 games, 67 of them
-- in December and 8 today. The reroute is the gate for the documented
-- heavy-favourite trap -- a -200-or-worse ML covers the -1.5 only 29% of
-- the time -- so the one correction the lock blocks is a safety correction.
-- Today it wanted DET off ML -319 at 11:51; it was refused; the publisher
-- shipped DET ML -319 at 20:35.
--
-- The realised cost is smaller than that sounds and is stated honestly: 9
-- of those 10 published MLs went out at COVERAGE on game_read, which is the
-- read lane, not a card. One did not -- Louisiana ML at STRONG on 10-10,
-- which lost. The defect is that a safety gate has been unable to act for
-- five weeks and the only witness was a counter nobody read.
--
-- WHY THE FIX IS NOT "MAKE THE UNLOCK WORK". Every one of the 11 games had
-- its ML already published as a receipt, and a published receipt's line is
-- immutable -- PATCHing it returns 200 and keeps the old value, so a pick
-- that has shipped can only be VOIDED, never restated
-- ([[feedback_a_published_receipts_line_is_immutable]]). Restoring a
-- general unlock would let a cron rewrite stored picks out from under
-- published receipts, which is precisely the defect that broke 17 NCAAB
-- rows this morning. The refusals are CORRECT. What is wrong is that they
-- are indiscriminate: they fire on a stamped pick whether or not anyone has
-- seen it.
--
-- ORDER CANNOT FIX IT EITHER, though apply_dog_floor's docstring says it
-- can ("the real fix is ORDER: this step must run BEFORE the lock stamps").
-- The post-pass already runs before the stamper in all five workflows. It
-- does not help, because the stamp is LONG-LIVED and the correction is
-- DAILY: DET was stamped on 11-25 for a 12-06 game, so every run for
-- eleven days met an eleven-day-old stamp.
--
-- ══ WHAT THIS MIGRATION DOES ══
--
-- 1. ADMITS ONE TRANSITION: ml -> rl/spread, same side, same team, game not
--    started, and NO side-market receipt yet published for that game. That
--    is the heavy-ML de-risk and nothing else. It cannot invent a play --
--    the team and the side are carried over unchanged -- and it only ever
--    moves off a moneyline onto the handicap.
--
--    BLAST RADIUS, measured against all 667 locked-pick refusals before
--    writing it:
--
--        class                      published -> refuse   unpublished -> ADMIT
--        de-risk ml->spread                          15                    125
--        side / team change                         171                    356
--
--    So it newly admits 125 refusals over 8 games and keeps refusing 542,
--    including all 356 side-or-team changes on unpublished picks. PHI@ARI
--    today is the rule working on both sides of its own boundary: admitted
--    at 07:59, refused from 11:51, because the receipt published at 08:08.
--
-- 2. LOGS A REFUSED STAMP CHANGE. 20260929d logged every stamp change
--    because "unlocking is exactly the act that most needs a record";
--    20261007a dropped the logging along with the unlock. That is why a
--    dead ritual survived five weeks in two writers. An attempt to clear a
--    live stamp is now refused AND recorded, so the next one is a query.
--
-- 3. GIVES THE UNLOCK A DOOR A CRON CANNOT OPEN. 20260929d's complaint was
--    real -- an un-unlockable lock has no escape hatch -- but a hatch
--    reachable from PostgREST is one a nightly job takes by accident. So
--    the hatch is a session setting, which the REST API cannot send:
--
--        BEGIN;
--        SET LOCAL sweat.allow_unlock = 'on';
--        UPDATE nfl_game_context SET pick_locked_at = NULL
--         WHERE game_id = '...';
--        COMMIT;
--
-- WHAT IS DELIBERATELY NOT CHANGED: the started branch (freezes the number
-- too -- a settled price must never be restated), the stamped-but-not-
-- started line refresh, and the refusal of every side/team change. No
-- BEGIN/COMMIT, so a trailing failure cannot roll back good work. No
-- `NOTIFY pgrst` -- it makes the SQL client report 42P01 whether the
-- migration succeeded or failed.
--
-- VERIFY BY ARTEFACT:
--     python mlb_pipeline/test_pick_lock_derisk.py --live
-- ════════════════════════════════════════════════════════════════════════

-- The de-risk branch asks "has any side pick on this game shipped?" on each
-- would-be refusal. Keep that a lookup, not a scan.
CREATE INDEX IF NOT EXISTS public_receipts_game_id_market_idx
    ON public.public_receipts (game_id, market);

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
    old_type   TEXT;
    new_type   TEXT;
    started    BOOLEAN;
    shipped    BOOLEAN;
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

    -- ── a stamp change is refused unless the session asked for it ───────
    -- Logged BEFORE any early return, because clearing a lock is the act
    -- that most needs a record (20260929d). `sweat.allow_unlock` cannot be
    -- set over PostgREST, so this door is open to a SQL session and shut to
    -- every cron. The stamp is forced back rather than returned on, because
    -- the same statement may also be changing the pick.
    IF  NEW.pick_locked_at IS DISTINCT FROM OLD.pick_locked_at
    AND OLD.pick_locked_at IS NOT NULL
    AND COALESCE(current_setting('sweat.allow_unlock', true), '') <> 'on'
    THEN
        INSERT INTO public.pick_lock_drift
            (sport, game_id, kept_label, wanted_label, kept, wanted, reason)
        VALUES (sport_val, OLD.game_id,
                'stamped ' || OLD.pick_locked_at::text,
                CASE WHEN NEW.pick_locked_at IS NULL THEN 'UNLOCK'
                     ELSE 'RESTAMP ' || NEW.pick_locked_at::text END,
                OLD.primary_play, NEW.primary_play,
                'REFUSED stamp change - set sweat.allow_unlock in a SQL '
                'session to clear a lock deliberately');
        NEW.pick_locked_at := OLD.pick_locked_at;
    END IF;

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
    -- notes churn on every rebuild and are not the pick. A TIER DEMOTION
    -- rides this branch, which is why the post-pass's caps have always
    -- landed while its reroutes have not.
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

    -- ── THE ONE ADMITTED CORRECTION: the heavy-ML de-risk ───────────────
    -- Same team, same side, moneyline -> handicap, nothing published yet.
    -- This is apply_heavy_ml_spread_reroute's verdict and the only change
    -- the lock used to eat. It cannot invent a play: the team and the side
    -- are carried over untouched, and the market can only move off the ML.
    -- Once ANY side pick on the game has shipped, the stored row must keep
    -- agreeing with that immutable receipt, so the window closes.
    old_type := lower(COALESCE(OLD.primary_play->>'type', ''));
    new_type := lower(COALESCE(NEW.primary_play->>'type', ''));

    IF  (NEW.primary_play->>'side') IS NOT DISTINCT FROM (OLD.primary_play->>'side')
    AND new_team IS NOT DISTINCT FROM old_team
    AND old_team IS NOT NULL
    AND old_type = 'ml'
    AND new_type IN ('rl', 'spread')
    THEN
        SELECT EXISTS (
            SELECT 1 FROM public.public_receipts pr
             WHERE pr.game_id = OLD.game_id
               AND pr.market IN ('ml', 'rl', 'spread', 'puckline', 'pl')
               AND pr.published_at IS NOT NULL
        ) INTO shipped;

        IF NOT shipped THEN
            INSERT INTO public.pick_lock_drift
                (sport, game_id, kept_label, wanted_label, kept, wanted, reason)
            VALUES (sport_val, OLD.game_id, old_lbl, new_lbl,
                    OLD.primary_play, NEW.primary_play,
                    format('ADMITTED: heavy-ML de-risk %s->%s, same side, '
                           'same team, nothing published yet',
                           old_type, new_type));
            NEW.pick_locked_at := OLD.pick_locked_at;
            RETURN NEW;
        END IF;
    END IF;

    -- Side, market or team changed -> a different pick. Refuse, and say so.
    INSERT INTO public.pick_lock_drift
        (sport, game_id, kept_label, wanted_label, kept, wanted, reason)
    VALUES (sport_val, OLD.game_id, old_lbl, new_lbl,
            OLD.primary_play, NEW.primary_play,
            format('locked pick changed: side %s->%s type %s->%s team %s->%s%s',
                   OLD.primary_play->>'side', NEW.primary_play->>'side',
                   OLD.primary_play->>'type', NEW.primary_play->>'type',
                   old_team, new_team,
                   CASE WHEN old_type = 'ml' AND new_type IN ('rl', 'spread')
                        THEN ' (de-risk refused: a side pick has already '
                             'shipped - void the receipt, do not restate it)'
                        ELSE '' END));

    NEW.primary_play   := OLD.primary_play;
    NEW.pick_locked_at := OLD.pick_locked_at;
    RETURN NEW;
END;
$$;

COMMENT ON FUNCTION public.enforce_pick_lock() IS
  'Freezes a locked pick''s SIDE, MARKET and TEAM while allowing the LINE to '
  'track the market, so a stale number is never published as a pick. Freezes '
  'everything including the number once the game has started. Admits ONE '
  'correction: a heavy-ML de-risk (ml->rl/spread, same side, same team) while '
  'no side pick on the game has been published. Refuses a stamp change unless '
  'the session sets sweat.allow_unlock, which PostgREST cannot do. Resolves '
  'each table''s own start-time column through to_jsonb(OLD), so one body '
  'serves all six sports. Every decision is logged to pick_lock_drift. '
  'See 20261206b.';
