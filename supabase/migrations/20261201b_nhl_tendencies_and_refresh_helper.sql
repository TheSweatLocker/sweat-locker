-- == 2026-12-01b - THE 11-07 TENDENCIES MIGRATION NEVER LANDED =============
--
-- Found while closing out 20261201a. Its apply doc tells Andy to run
--     select public.refresh_home_road_tendencies('NCAAB');
-- and that call RAISES:
--     P0001  refresh_home_road_tendencies: unknown sport NCAAB
--
-- MEASURED against the live database, not inferred:
--
--     refresh_home_road_tendencies('NFL')    -> 204 OK
--     refresh_home_road_tendencies('NCAAF')  -> 204 OK
--     refresh_home_road_tendencies('NBA')    -> 204 OK
--     refresh_home_road_tendencies('NCAAB')  -> 400 unknown sport
--     refresh_home_road_tendencies('NHL')    -> 400 unknown sport
--
--     nfl_team_home_road_tendencies     EXISTS
--     ncaaf_team_home_road_tendencies   EXISTS
--     nba_team_home_road_tendencies     EXISTS
--     ncaab_team_home_road_tendencies   EXISTS  (created by 20261201a TONIGHT)
--     nhl_team_home_road_tendencies     404 DOES NOT EXIST
--
-- So the live function is still 20260826b's three-sport CASE, and
-- 20261107a_ncaab_nhl_home_road_tendencies.sql was never applied -- not
-- partially, not at all. The NHL view it ships does not exist 24 days later.
--
-- WHAT THAT COST. 20261107a existed because Andy said, on a college card:
-- "Purdue game of collge has mismatch purdue +21 but purdue -19.5 in pre
-- game jerry read and no sitaional records." The panel maps a sport to a
-- view and bails on an unknown one, so NCAAB and NHL could not render it at
-- all. That was diagnosed correctly on 11-07 and the fix was written
-- correctly -- and then never ran. The complaint has been live the entire
-- time for NHL, and for NCAAB until tonight.
--
-- WHY A SILENT NON-APPLY IS THE EXPECTED OUTCOME HERE: 20261107a ends with
-- a NOTIFY pgrst reload-schema statement, which makes Andy's SQL client
-- report 42P01 whether the migration succeeded or failed -- the documented
-- trap that cost four rounds on 20261029a, and the reason every migration
-- since omits it. A file whose success and failure are indistinguishable is
-- a file nobody can confirm landed. This one therefore ends WITHOUT one,
-- like 20261201a, and the apply doc states the query that proves it worked.
--
-- THE NCAAB VIEW IS DELIBERATELY NOT RECREATED HERE. 20261201a already
-- shipped the venue-correct definition (three-state venue, neutral_games).
-- Re-pasting 20261107a's older copy would silently revert tonight's fix --
-- the FULL CREATE hazard that has already dropped sports twice in the
-- situational family. This file only adds NHL, extends the helper, and
-- refreshes.
--
-- ONE CORRECTION TO 20261107a's NHL DEFINITION, measured tonight:
-- it has NO season-type filter, although team_situational_records_full
-- gained one on 2026-10-22 -- 16 days BEFORE 20261107a was written -- after
-- the playoffs were found inflating every home/road record. Digits 5-6 of an
-- NHL game id are the phase: 01 preseason, 02 regular, 03 playoff.
-- On the 2,959 rows with close_puckline AND home_score:
--
--     type 01 preseason      4
--     type 02 regular    2,888
--     type 03 playoff       67
--
--     games per team, season 2025, NO filter       : min 77  max 97
--     games per team, season 2025, type 02 only    : min 77  max 80
--
-- An NHL regular season is exactly 82 games, so a team reading 97 is 15
-- playoff games folded into its home/road split. The filter is added here.
-- (min is below 82 because close_puckline is absent on ~12% of rows; this is
-- a priced-games view, which is what an ATS record means.)
--
-- VERIFIED BEFORE WRITING, against nhl_game_results:
--   * all 8 referenced columns exist
--   * spread_result is exactly away_covered 1,568 / home_covered 1,391 --
--     lowercase, so the view equality matches. It has ZERO pushes, which is
--     correct: a 1.5-goal puck line cannot push, so home_ats_pushes and
--     road_ats_pushes are structurally 0, not broken.
--   * total_result is exactly under 1,413 / over 1,408 / push 138
--   * close_puckline is -1.5 (1,877) / +1.5 (1,081) / 0.0 (1). The single
--     0.0 row satisfies neither the < 0 nor the > 0 test, so it lands as a
--     dog for both teams. One row in 2,959; left alone rather than
--     special-cased, and recorded here so it is not rediscovered as a bug.
--
-- AFTER APPLYING, the proof query is in
--     supabase/migrations/_apply_20261201b_nhl_tendencies.md


-- =======================================================================
-- 1. NHL home/road tendencies. "ATS" is the PUCK LINE.
--    Column list is identical to the NBA/NCAAB views so GameDetailV2
--    renders all five sports through one component.
--    season is DERIVED: nhl_game_results has no season column, and the
--    rule (month >= 9 -> that year, else year-1) is copied from
--    20260901d_team_recent_games_all_sports.sql so the repo does not hold
--    two rules for one sport's season.
-- =======================================================================

DROP MATERIALIZED VIEW IF EXISTS public.nhl_team_home_road_tendencies;

CREATE MATERIALIZED VIEW public.nhl_team_home_road_tendencies AS
WITH team_games AS (
  SELECT
    home_team AS team,
    (CASE WHEN EXTRACT(MONTH FROM game_date) >= 9
          THEN EXTRACT(YEAR FROM game_date)
          ELSE EXTRACT(YEAR FROM game_date) - 1 END)::INT AS season,
    'home' AS venue,
    (close_puckline < 0) AS is_fav,
    home_win AS won,
    spread_result, total_result
  FROM public.nhl_game_results
  WHERE close_puckline IS NOT NULL AND home_score IS NOT NULL
    -- 2026-12-01: ADDED. Digits 5-6 of an NHL game id are the phase; only
    -- 02 is the regular season. Without this, season 2025 gave one team 97
    -- games. See the header for the measured counts.
    AND SUBSTRING(game_id::TEXT FROM 5 FOR 2) = '02'

  UNION ALL

  SELECT
    away_team AS team,
    (CASE WHEN EXTRACT(MONTH FROM game_date) >= 9
          THEN EXTRACT(YEAR FROM game_date)
          ELSE EXTRACT(YEAR FROM game_date) - 1 END)::INT AS season,
    'road' AS venue,
    (close_puckline > 0) AS is_fav,
    (NOT home_win) AS won,
    spread_result, total_result
  FROM public.nhl_game_results
  WHERE close_puckline IS NOT NULL AND home_score IS NOT NULL
    AND SUBSTRING(game_id::TEXT FROM 5 FOR 2) = '02'
)
SELECT
  team, season,
  COUNT(*) FILTER (WHERE venue='home' AND spread_result='home_covered') AS home_ats_wins,
  COUNT(*) FILTER (WHERE venue='home' AND spread_result='away_covered') AS home_ats_losses,
  COUNT(*) FILTER (WHERE venue='home' AND spread_result='push')         AS home_ats_pushes,
  COUNT(*) FILTER (WHERE venue='road' AND spread_result='away_covered') AS road_ats_wins,
  COUNT(*) FILTER (WHERE venue='road' AND spread_result='home_covered') AS road_ats_losses,
  COUNT(*) FILTER (WHERE venue='road' AND spread_result='push')         AS road_ats_pushes,
  COUNT(*) FILTER (WHERE venue='home' AND won IS TRUE)  AS home_su_wins,
  COUNT(*) FILTER (WHERE venue='home' AND won IS FALSE) AS home_su_losses,
  COUNT(*) FILTER (WHERE venue='road' AND won IS TRUE)  AS road_su_wins,
  COUNT(*) FILTER (WHERE venue='road' AND won IS FALSE) AS road_su_losses,
  COUNT(*) FILTER (WHERE venue='home' AND total_result='over')  AS home_ou_overs,
  COUNT(*) FILTER (WHERE venue='home' AND total_result='under') AS home_ou_unders,
  COUNT(*) FILTER (WHERE venue='home' AND total_result='push')  AS home_ou_pushes,
  COUNT(*) FILTER (WHERE venue='road' AND total_result='over')  AS road_ou_overs,
  COUNT(*) FILTER (WHERE venue='road' AND total_result='under') AS road_ou_unders,
  COUNT(*) FILTER (WHERE venue='road' AND total_result='push')  AS road_ou_pushes,
  COUNT(*) FILTER (WHERE is_fav IS TRUE  AND (
    (venue='home' AND spread_result='home_covered')
 OR (venue='road' AND spread_result='away_covered'))) AS as_fav_ats_wins,
  COUNT(*) FILTER (WHERE is_fav IS TRUE  AND (
    (venue='home' AND spread_result='away_covered')
 OR (venue='road' AND spread_result='home_covered'))) AS as_fav_ats_losses,
  COUNT(*) FILTER (WHERE is_fav IS FALSE AND (
    (venue='home' AND spread_result='home_covered')
 OR (venue='road' AND spread_result='away_covered'))) AS as_dog_ats_wins,
  COUNT(*) FILTER (WHERE is_fav IS FALSE AND (
    (venue='home' AND spread_result='away_covered')
 OR (venue='road' AND spread_result='home_covered'))) AS as_dog_ats_losses,
  COUNT(*) FILTER (WHERE venue='home') AS home_games,
  COUNT(*) FILTER (WHERE venue='road') AS road_games,
  NOW() AS refreshed_at
FROM team_games
GROUP BY team, season;

CREATE UNIQUE INDEX IF NOT EXISTS idx_nhl_team_home_road_tendencies_uq
  ON public.nhl_team_home_road_tendencies (team, season);

GRANT SELECT ON public.nhl_team_home_road_tendencies TO anon, authenticated;

COMMENT ON MATERIALIZED VIEW public.nhl_team_home_road_tendencies IS
  'NHL home/road tendencies; ATS is the PUCK LINE. Shipped 2026-12-01 '
  'from the never-applied 20261107a, with one correction: digits 5-6 of '
  'the game id are the phase and only 02 (regular season) is admitted. '
  'Without that filter one team read 97 games in season 2025 -- 15 playoff '
  'games inside its home/road split, the same defect fixed for '
  'team_situational_records_full on 2026-10-22. season is DERIVED from '
  'game_date (month >= 9 -> that year) because nhl_game_results has no '
  'season column. home_ats_pushes and road_ats_pushes are structurally 0: '
  'a 1.5-goal puck line cannot push.';


-- =======================================================================
-- 2. The refresh helper, extended to all five live sports.
--    The live copy is still 20260826b's three-sport CASE, which RAISES on
--    NCAAB and NHL -- so both pipelines have been calling a function that
--    could only fail. Both call sites now check the HTTP status
--    (ncaab_pipeline.yml / nhl_pipeline.yml, hardened 2026-12-01), so this
--    stops being a silent 400 and starts being a loud one.
-- =======================================================================

CREATE OR REPLACE FUNCTION public.refresh_home_road_tendencies(p_sport TEXT)
RETURNS VOID
LANGUAGE plpgsql
AS $fn$
BEGIN
  CASE UPPER(p_sport)
    WHEN 'NFL'   THEN REFRESH MATERIALIZED VIEW CONCURRENTLY public.nfl_team_home_road_tendencies;
    WHEN 'NCAAF' THEN REFRESH MATERIALIZED VIEW CONCURRENTLY public.ncaaf_team_home_road_tendencies;
    WHEN 'NBA'   THEN REFRESH MATERIALIZED VIEW CONCURRENTLY public.nba_team_home_road_tendencies;
    WHEN 'NCAAB' THEN REFRESH MATERIALIZED VIEW CONCURRENTLY public.ncaab_team_home_road_tendencies;
    WHEN 'NHL'   THEN REFRESH MATERIALIZED VIEW CONCURRENTLY public.nhl_team_home_road_tendencies;
    ELSE RAISE EXCEPTION 'refresh_home_road_tendencies: unknown sport %', p_sport;
  END CASE;
END $fn$;

GRANT EXECUTE ON FUNCTION public.refresh_home_road_tendencies(TEXT)
  TO authenticated, anon;


-- =======================================================================
-- 3. Refresh NCAAB now. 20261201a created the venue-correct view and
--    refreshed it, but that refresh ran BEFORE
--    enrich_ncaab_result_venue.py wrote neutral_site on 1,372 rows, and the
--    RPC that would have refreshed it afterwards is the one that raises.
--    So the view is currently serving neutral_games = 0 for every team even
--    though the column is now populated.
-- =======================================================================

REFRESH MATERIALIZED VIEW public.ncaab_team_home_road_tendencies;

-- NO reload-schema NOTIFY HERE, DELIBERATELY -- and this file is the direct
-- evidence for that convention: 20261107a ended with one, its outcome was
-- unreadable, and it sat unapplied for 24 days.
