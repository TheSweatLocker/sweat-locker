-- 20261129a · Store the SPREAD and TOTAL juice on every game_context table.
--
-- ══ WHY ════════════════════════════════════════════════════════════════
-- Every context table stores `close_spread` and `close_total` — the NUMBER —
-- and no price for either side. A moneyline read can be priced
-- (close_home_ml / close_away_ml exist); a side or a total cannot. Measured
-- consequence, 2026-11-29: a full NCAAB slate read was delivered where every
-- moneyline carried a verified price and every spread play had to be handed
-- over as "check your book", because the juice does not exist anywhere a
-- consumer can reach.
--
-- It is not missing from the pipeline — only from the table. line_history
-- already carries it with 100% coverage: on 2026-11-29 NCAAB held 2,599
-- spread rows and 2,645 total rows captured that day, every one with a
-- `price`, across 5 books (espnbet, betmgm, draftkings, fanduel, hardrockbet).
--
-- Without a price, a 52% model estimate cannot be compared to a break-even,
-- so a gate that is supposed to refuse an unbettable number silently passes
-- everything ([[feedback_the_bar_is_never_the_price_the_signal_fires_at]],
-- [[feedback_a_flat_price_assumption_inverts_a_record]] — a flat -110
-- assumption turned a -13.08% moneyline record into +23.52%).
--
-- ══ SHAPE ══════════════════════════════════════════════════════════════
-- American odds, stored as integers, one per SIDE because the two sides of a
-- spread are not symmetric (-109 / -111 above is the normal case and the
-- difference is the hold). `_book` and `_captured_at` travel with them so a
-- stale price is identifiable rather than indistinguishable from a live one
-- ([[feedback_a_stale_line_beside_a_current_price]]).
--
-- Nullable with no default: a NULL means "no price on file", and a default of
-- -110 would be exactly the flat-price assumption this migration exists to
-- remove. Consumers must treat NULL as unpriced and refuse, not assume.

alter table public.mlb_game_context
  add column if not exists close_spread_home_price   integer,
  add column if not exists close_spread_away_price   integer,
  add column if not exists close_total_over_price    integer,
  add column if not exists close_total_under_price   integer,
  add column if not exists close_price_book          text,
  add column if not exists close_price_captured_at   timestamptz;

alter table public.nfl_game_context
  add column if not exists close_spread_home_price   integer,
  add column if not exists close_spread_away_price   integer,
  add column if not exists close_total_over_price    integer,
  add column if not exists close_total_under_price   integer,
  add column if not exists close_price_book          text,
  add column if not exists close_price_captured_at   timestamptz;

alter table public.ncaaf_game_context
  add column if not exists close_spread_home_price   integer,
  add column if not exists close_spread_away_price   integer,
  add column if not exists close_total_over_price    integer,
  add column if not exists close_total_under_price   integer,
  add column if not exists close_price_book          text,
  add column if not exists close_price_captured_at   timestamptz;

alter table public.ncaab_game_context
  add column if not exists close_spread_home_price   integer,
  add column if not exists close_spread_away_price   integer,
  add column if not exists close_total_over_price    integer,
  add column if not exists close_total_under_price   integer,
  add column if not exists close_price_book          text,
  add column if not exists close_price_captured_at   timestamptz;

alter table public.nba_game_context
  add column if not exists close_spread_home_price   integer,
  add column if not exists close_spread_away_price   integer,
  add column if not exists close_total_over_price    integer,
  add column if not exists close_total_under_price   integer,
  add column if not exists close_price_book          text,
  add column if not exists close_price_captured_at   timestamptz;

alter table public.nhl_game_context
  add column if not exists close_spread_home_price   integer,
  add column if not exists close_spread_away_price   integer,
  add column if not exists close_total_over_price    integer,
  add column if not exists close_total_under_price   integer,
  add column if not exists close_price_book          text,
  add column if not exists close_price_captured_at   timestamptz;

-- The four *_pushes columns enrich_team_trends has been dropping on every
-- NCAAB and NBA run since 2026-09-22. It prints "wrote N fields after
-- stripping absent column(s)" each time, so a push currently vanishes from
-- the ATS chip instead of showing as a tie. NFL and NCAAF already have them.
alter table public.ncaab_game_context
  add column if not exists home_season_ats_pushes    integer,
  add column if not exists away_season_ats_pushes    integer,
  add column if not exists home_season_ou_pushes     integer,
  add column if not exists away_season_ou_pushes     integer;

alter table public.nba_game_context
  add column if not exists home_season_ats_pushes    integer,
  add column if not exists away_season_ats_pushes    integer,
  add column if not exists home_season_ou_pushes     integer,
  add column if not exists away_season_ou_pushes     integer;

alter table public.mlb_game_context
  add column if not exists home_season_ats_pushes    integer,
  add column if not exists away_season_ats_pushes    integer,
  add column if not exists home_season_ou_pushes     integer,
  add column if not exists away_season_ou_pushes     integer;

comment on column public.ncaab_game_context.close_spread_home_price is
  'American odds on the HOME side of close_spread. NULL = no price on file; '
  'never assume -110 (see migration 20261129a).';
comment on column public.ncaab_game_context.close_total_over_price is
  'American odds on OVER close_total. NULL = no price on file.';
