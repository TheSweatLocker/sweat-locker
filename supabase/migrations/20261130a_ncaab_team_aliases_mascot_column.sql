-- 20261130a · Give ncaab_team_aliases somewhere to put a MASCOT.
--
-- ══ WHY ════════════════════════════════════════════════════════════════
-- The other two football-shaped alias tables already separate the two kinds
-- of string. ncaab_team_aliases does not:
--
--     nfl_team_aliases    has `mascot`
--     ncaaf_team_aliases  has `nickname`
--     ncaab_team_aliases  has NEITHER
--
-- So NCAAB's 1,989 `alt_names` entries are one undifferentiated bag holding
-- both names that IDENTIFY a school ('Georgia St.', 'UMKC') and bare mascots
-- ('Bulldogs', 'Badgers') that identify nothing. There is no schema-level
-- distinction between the two, so every index built from that array is one
-- `_add` away from resolving a mascot onto whichever school it happened to
-- see first.
--
-- That is not hypothetical. Measured 2026-11-29: `resolve_ncaab_results`
-- did exactly this and wrote 180 fabricated fixtures into
-- ncaab_game_results, every one a D-I vs non-D-I exhibition whose VISITOR
-- was relabelled onto a random school
-- ([[feedback_ncaab_game_results_holds_fabricated_fixtures]]):
--
--     Lawrence Vikings           @ Green Bay      -> stored Portland St.
--     Spring Hill Badgers        @ South Alabama   -> stored Wisconsin
--     SUNY Old Westbury Panthers @ Stony Brook     -> stored FIU
--
-- Every one of the 58 ambiguous keys in that table came from `alt_names`.
-- 100%. No other column contributed one.
--
-- ══ WHY A COLUMN AND NOT A BETTER LOADER ═══════════════════════════════
-- Commit 09301c2e fixed the loaders by dropping keys claimed by 2+ schools.
-- That closes 58 of 197. Measured against a known-mascot dictionary built
-- from data we already hold (ncaaf_team_aliases.nickname + nfl_team_aliases
-- .mascot, 418 strings), 139 bare mascots in `alt_names` are claimed by
-- EXACTLY ONE school and still resolve:
--
--     badgers -> Wisconsin     buckeyes     -> Ohio St.
--     beavers -> Oregon St.    boilermakers -> Purdue
--
-- Ambiguity-dropping is structurally blind to those: there is nothing
-- ambiguous about them. They are wrong for a different reason — a mascot is
-- not an identifier, however many schools share it. NCAAB is protected today
-- only by the READER half of the fix (the four ESPN readers stopped offering
-- `team['name']`). The index still answers. The next reader that passes a
-- nickname brings all 139 back.
--
-- Once the strings live in their own column, `alt_names` means exactly one
-- thing and no index built from it CAN key on a mascot — ambiguous or not.
-- The guard stops being a rule a loader has to remember and becomes a
-- property of the data ([[feedback_source_gate_pattern]]).
--
-- ══ SHAPE ══════════════════════════════════════════════════════════════
-- One nullable text column, matching nfl_team_aliases.mascot. Nullable with
-- no default: a NULL means "we do not hold this school's mascot", which is
-- true for most of the 366 rows and must stay distinguishable from an empty
-- string. Nothing reads it as a resolution key — it exists so the mascot has
-- a home OUTSIDE the identity array, and so a future mascot-strip path can
-- consult a declared list rather than infer one.
--
-- No index. 366 rows, and no query filters on it.
--
-- ══ THE DATA MOVE IS A SEPARATE, REVERSIBLE STEP ═══════════════════════
-- This migration only adds the column; it moves nothing. `mlb_pipeline/
-- migrate_ncaab_mascot_column.py` does the move, dry by default, snapshots
-- every pre-change row to JSON first ([[feedback_snapshot_before_the_
-- mutation]]), and refuses any row it cannot classify unambiguously.
--
-- It also runs the regression that actually matters BEFORE touching
-- anything: every distinct team name stored in ncaab_game_results,
-- ncaab_game_context and line_history is resolved against both the current
-- lookup and a simulated post-move lookup, and the move is refused unless
-- the count that resolve now and would not afterwards is ZERO. That check is
-- the lesson from the NCAAF pass, where a name that stopped resolving would
-- have composed a NEW game_id and created duplicate rows rather than failing
-- ([[feedback_a_mutable_name_inside_the_primary_key]]).

ALTER TABLE ncaab_team_aliases
  ADD COLUMN IF NOT EXISTS mascot text;

COMMENT ON COLUMN ncaab_team_aliases.mascot IS
  'The school''s mascot/nickname (''Badgers''), kept OUT of alt_names so no '
  'resolver can use it as an identity key. Not a resolution key itself. '
  'Added 20261130a after a mascot in alt_names wrote 180 fabricated '
  'fixtures into ncaab_game_results.';

COMMENT ON COLUMN ncaab_team_aliases.alt_names IS
  'Alternate strings that IDENTIFY this school, and nothing else. A bare '
  'mascot does not belong here: it identifies no school, and indexes built '
  'from this array key on whatever they see first. Mascots go in `mascot`.';
