-- 20261205a — factor_forward_series
--
-- WHY. A single night's factor tally is worthless and we proved it twice in
-- three days. On 12-03, 17 of 23 NCAAB games went OVER, so every total
-- factor read 73-93% on its OVER calls and 14-40% on its UNDER calls; the
-- tally ranked `venue scoring vs close` top at 19-4. On 12-04, 5 of 18 went
-- over and the same factor went 4-13. Of 21 factors present on both of
-- those near-mirror nights, 15 flipped sign -- they were reading the night's
-- base rate, not the games.
--
-- The only way a factor can be judged is a FORWARD series: graded the same
-- way every night, accumulated, and compared to a walk-forward baseline.
-- That cannot live in a scratch file that a cleanup wipes, so it lives here.
--
-- WHY A FORWARD SERIES AND NOT A BACKTEST. For the factors that matter most
-- -- turnover rate, free-throw rate, eFG, h2h, money flow -- a backtest is
-- impossible: `team_form_enriched_at` lands AFTER tip on roughly three
-- quarters of ncaab_game_context rows, so their stored history contains the
-- games they are meant to predict. Forward recording is the only clean
-- evidence those columns will ever have, which is exactly why it has to be
-- started and kept.
--
-- IDEMPOTENCY IS THE POINT. One row per (game_date, sport, factor, market,
-- pointed) with a unique index, so re-running a night upserts instead of
-- double-counting. A doubled night would silently inflate every rate built
-- on this table, which is the same failure class as the 30,079 surplus
-- receipts.
--
-- `pointed` is which way the factor pointed (HOME/AWAY/OVER/UNDER). The
-- split is stored rather than derived because it is the thing that separates
-- a signal from a base-rate rider, and pooling it away is what made the
-- 12-03 read wrong.

CREATE TABLE IF NOT EXISTS public.factor_forward_series (
    id            bigserial PRIMARY KEY,
    game_date     date        NOT NULL,
    sport         text        NOT NULL,
    factor        text        NOT NULL,
    market        text        NOT NULL,          -- 'side' | 'total'
    pointed       text        NOT NULL,          -- HOME/AWAY/OVER/UNDER
    right_n       integer     NOT NULL DEFAULT 0,
    wrong_n       integer     NOT NULL DEFAULT 0,
    computed_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT factor_forward_series_counts_nonneg
        CHECK (right_n >= 0 AND wrong_n >= 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS factor_forward_series_key
    ON public.factor_forward_series (game_date, sport, factor, market, pointed);

CREATE INDEX IF NOT EXISTS factor_forward_series_factor
    ON public.factor_forward_series (sport, factor, market);

COMMENT ON TABLE public.factor_forward_series IS
    'One row per night per factor per direction it pointed. Built by '
    'audit_factor_forward_series.py after a slate grades. Unique on '
    '(game_date, sport, factor, market, pointed) so a re-run upserts '
    'rather than double-counting. The direction split is stored, not '
    'derived: pooling it is what made the 12-03 single-night read rank a '
    'base-rate rider first.';

COMMENT ON COLUMN public.factor_forward_series.pointed IS
    'The side/direction this factor favoured: HOME, AWAY, OVER or UNDER. '
    'A factor is only interesting if it beats break-even in BOTH of its '
    'directions -- one-sided accuracy is the night''s base rate.';


-- The night's own base rates, one row per slate, so the mirror-night
-- comparison above is reproducible from the table instead of remembered.
-- Without these a later reader cannot tell whether a factor's good night
-- was its own doing or the slate's.
CREATE TABLE IF NOT EXISTS public.factor_forward_slates (
    id              bigserial PRIMARY KEY,
    game_date       date        NOT NULL,
    sport           text        NOT NULL,
    games_settled   integer     NOT NULL,
    games_on_slate  integer     NOT NULL,
    home_covered    integer,
    dog_covered     integer,
    went_over       integer,
    sides_graded    integer,
    totals_graded   integer,
    -- how many context rows had their feature columns written AFTER tip.
    -- A night with late stamps is recorded but must be read as suspect:
    -- those factor values may contain the game they are grading.
    late_stamped    integer     NOT NULL DEFAULT 0,
    -- ══ THE PRE-TIP CAPTURE, AND WHY IT IS NOT OPTIONAL ══
    -- The context row is REWRITTEN after the games. Measured while building
    -- this: the 12-04 NCAAB slate was feature-stamped before tip on 18 of 18
    -- rows when the board was built at 15:00 ET, and the next morning the
    -- same 18 rows read 17 of 18 stamped AFTER tip. The enrichment re-ran
    -- once the results were known.
    --
    -- So grading those columns the morning after does not recover what the
    -- factor said before tip; it recovers a value computed with the result
    -- in hand. The series would be built out of the exact leakage it exists
    -- to avoid, and every number in it would look reasonable.
    --
    -- This column holds the factor DIRECTIONS captured before tip -- which
    -- way each factor pointed, per game -- written by
    -- `audit_factor_forward_series.py --snapshot` on the pre-game run. The
    -- post-game run grades against it. Directions are stored rather than raw
    -- values because the direction is all the grader needs and it cannot be
    -- silently re-derived from a rewritten column.
    pretip_snapshot jsonb,
    snapshot_at     timestamptz,
    computed_at     timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS factor_forward_slates_key
    ON public.factor_forward_slates (game_date, sport);

COMMENT ON TABLE public.factor_forward_slates IS
    'One row per graded slate: the night''s own base rates (home cover, dog '
    'cover, over rate) plus how many context rows were feature-stamped '
    'after tip. A factor must beat ITS OWN side''s base rate on the night, '
    'not 50%, and a night with late_stamped > 0 cannot be trusted for the '
    'leak-prone columns.';

COMMENT ON COLUMN public.factor_forward_slates.late_stamped IS
    'Count of context rows where team_form_enriched_at >= game_time_et, so '
    'the stored shooting/tempo/record/ATS values may include the game being '
    'graded. 0 means the night is clean AT THE TIME OF READING -- and it is '
    'read twice: before tip it was 0/18 on 12-04 and 17/18 the next morning, '
    'because the enrichment re-ran. Hence pretip_snapshot.';

COMMENT ON COLUMN public.factor_forward_slates.pretip_snapshot IS
    'Factor directions captured BEFORE tip, per game, by '
    'audit_factor_forward_series.py --snapshot. The post-game run grades '
    'against this rather than re-reading the context row, which by then has '
    'been rewritten with the result known. Without it the leak-prone factors '
    'are skipped instead of recorded dirty.';
