-- 20261130c · ncaab_game_context.lens_panel — four independent reads, each
-- with its own track record and its own reasoning.
--
-- ══ WHY ════════════════════════════════════════════════════════════════
-- The existing `panel_prediction` is not a second opinion. Both it and the
-- MC simulator project a game with the crossed off/def form, and that
-- form's MARGIN is algebraically the KenPom lens's margin halved:
--
--     home_pts - away_pts
--       = [(h_oe + a_de) - (a_oe + h_de)] / 2 / 100 * pace
--       = [(h_oe - h_de) - (a_oe - a_de)] / 2 / 100 * pace
--       = adj_em_gap / 2 / 100 * pace
--
-- and `adj_em` IS `adj_oe - adj_de` in ncaab_rating_snapshots (checked:
-- 0 of 400 rows deviate by more than 0.05). Measured corr 1.0, ratio
-- exactly 0.5. Residual-vs-market correlation panel-vs-MC: +0.8093.
--
-- The three "independent rating systems" it averages are, as of 2026-11-30:
--     kenpom  2026-11-29  352 teams
--     torvik  2026-11-03  730 teams   <- 26 days stale
--     haslam  2026-11-29    6 teams   <- effectively absent
-- so with MIN_SYSTEMS_REQUIRED = 2 the panel's "second system" is mostly
-- a 26-day-old copy of a similar rating. Lag is not a perspective.
--
-- `lens_panel` holds the replacement roster, selected and fitted by
-- mlb_pipeline/ncaab_lens_fit.py and written by ncaab_lens_panel.py. Each
-- lens is built on a DISJOINT family of input columns and had to clear a
-- duplicate test on residuals-vs-the-market before it could ship.
--
-- ══ SHAPE ══════════════════════════════════════════════════════════════
-- {
--   "version": "lens_panel_v1_2026-11-30",
--   "computed_at": "...", "coeffs_holdout_cutoff": "2026-11-21",
--   "engine_guidance": { "agreement_promotes": false, ... },
--   "spread": {
--     "market_line": 20.5, "consensus": 16.75,
--     "read_low": 8.03, "read_high": 25.85, "read_range": 17.82,
--     "lens_count": 4, "lenses_silent": 0,
--     "majority_side": "AWAY", "agree_count": 3, "agree_of": 4,
--     "split": {"AWAY": 3, "HOME": 1}, "unanimous": false,
--     "reads": [ { "name": "ratings", "label": "Efficiency",
--                  "reporting": true, "projection": 25.85,
--                  "edge_vs_market": 5.35, "side": "HOME",
--                  "drivers": [ {"feature": "...", "points": 15.32} ],
--                  "track_record": {"holdout_mae": 9.72, "holdout_n": 421}
--                } ]
--   },
--   "total": { ...same shape... }
-- }
--
-- A lens that cannot see a game appears with "reporting": false and a
-- "why_silent", never as a zero. An absent read and a read of zero are
-- different statements ([[feedback_a_null_never_reaches_a_gate]]).
--
-- ══ WHAT THE ENGINE MAY DO WITH IT ═════════════════════════════════════
-- Measured on a 558-game holdout neither fit ever saw, graded at the close:
--
--     4/4 lens agreement   45.9%   n=157   z=-1.64
--     3/4 lens agreement   49.8%   n=249   z=-0.81
--
-- Agreement runs the WRONG WAY — when four independent lenses all disagree
-- with the line, the line is usually holding news they do not have. The
-- live resolver promotes 4/4 agreement to PRIME; on this evidence that is
-- backwards, so every row carries `engine_guidance.agreement_promotes =
-- false` together with the numbers behind it, rather than leaving a
-- surface to infer a promotion from
-- ([[feedback_a_tier_cap_is_not_a_gate]]).
--
-- The consensus does not beat the close either: anchored and shrunk toward
-- the market it improved holdout MAE by +0.002 points on n=302, and the
-- shrink coefficient flips sign between splits (+0.159 / -0.097). That is
-- noise around zero. This column is a perspective surface and a confidence
-- cap — not an edge ([[feedback_no_stat_differential_beats_the_close]]).
--
-- ══ SHAPE NOTES ════════════════════════════════════════════════════════
-- JSONB, nullable. NULL means the writer has not run for that game, which
-- must stay distinguishable from a panel that ran and had nothing to say
-- (that is `lens_count: 0`).
--
-- No index: ~1,300 rows and every reader fetches by game_id or game_date,
-- both already indexed. Adding a GIN index here would cost writes on every
-- run to serve no query we make
-- ([[reference_io_audit_rpc_and_top_consumers]]).
--
-- `panel_prediction`, `panel_pred_spread` and `panel_pred_total` are left
-- in place and still written. Nothing is retired: the old panel keeps its
-- readers until each one has been moved deliberately, and its column
-- comment now records that its margin is not independent of
-- `projected_spread`.

ALTER TABLE ncaab_game_context
  ADD COLUMN IF NOT EXISTS lens_panel jsonb;

COMMENT ON COLUMN ncaab_game_context.lens_panel IS
  'Independent lens panel v1 (2026-11-30). Four spread lenses (ratings, '
  'style, market, physical) and three total lenses (market, effsum, form), '
  'each on a disjoint family of input columns, each fitted on a train '
  'block and reported on a holdout, each carrying its own per-feature '
  'reasoning and its own holdout MAE. Written by '
  'mlb_pipeline/ncaab_lens_panel.py; coefficients from ncaab_lens_fit.py. '
  'Lens AGREEMENT MUST NOT PROMOTE A TIER: 4/4 agreement covered 45.9% '
  '(n=157) vs 49.8% at 3/4 (n=249) on a 558-game holdout. See '
  'engine_guidance inside each blob.';

COMMENT ON COLUMN ncaab_game_context.panel_prediction IS
  'LEGACY panel (2026-08-14), still written and still read. Its MARGIN is '
  'NOT independent of projected_spread: the crossed off/def form it uses '
  'reduces to adj_em_gap * pace / 200, i.e. the KenPom lens halved '
  '(measured corr 1.0, ratio exactly 0.5 on 2026-11-30), and adj_em is '
  'adj_oe - adj_de in ncaab_rating_snapshots. Its panel_em_stddev across '
  'systems is also not a disagreement measure while torvik is 26 days '
  'stale and haslam covers 6 teams. Use lens_panel for independent reads.';
