-- 20261215a · ncaab_alt_spreads
--
-- WHY: Andy, 2026-12-15 — "start capturing alt spread prices".
--
-- B378 measured that NO favourite moneyline band beats its posted price
-- (all favourites -6.06% ROI, n=1,601), while favourites laying 9+ points
-- win outright 83-94%. The only untested route to a high-probability
-- ~-300 leg is therefore the BOUGHT-DOWN ("cheating") spread, and the
-- pipeline stores no alternate-spread prices anywhere, so whether books
-- misprice them against the empirical margin distribution could not be
-- answered. This table is that capture.
--
-- NOT line_snapshot. That table has 20+ readers and several
-- (assert_slate_freshness, compute_align_status_*, audit_sport_coverage)
-- do not filter on `market`, so adding ~9,500 alt rows per slate would
-- corrupt their counts. Separate table by design.
--
-- Grain: one row per (game, book, team, alt point, capture). Kept as a
-- time series — do NOT upsert over a prior capture; price movement on the
-- alt ladder is the point.

create table if not exists public.ncaab_alt_spreads (
    id              bigserial primary key,
    game_id         text        not null,   -- Odds API event id == ncaab_game_context.game_id
    sport           text        not null default 'NCAAB',
    game_date       date,
    commence_time   timestamptz,
    captured_at     timestamptz not null default now(),
    book            text        not null,   -- bookmaker key, e.g. draftkings
    team            text        not null,
    side            text,                   -- HOME | AWAY
    point           numeric     not null,   -- alt handicap from this team's view
    price           integer     not null,   -- American odds
    main_spread     numeric,                -- the standard line at capture, for bucketing
    is_favorite     boolean,
    raw             jsonb
);

create index if not exists ncaab_alt_spreads_game_idx
    on public.ncaab_alt_spreads (game_id, captured_at desc);
create index if not exists ncaab_alt_spreads_date_idx
    on public.ncaab_alt_spreads (game_date, book);
create index if not exists ncaab_alt_spreads_shop_idx
    on public.ncaab_alt_spreads (game_date, team, point);

-- Same posture as the other price tables: service role writes, no anon read.
alter table public.ncaab_alt_spreads enable row level security;

do $$
begin
    if not exists (
        select 1 from pg_policies
        where schemaname = 'public'
          and tablename  = 'ncaab_alt_spreads'
          and policyname = 'ncaab_alt_spreads_service_all'
    ) then
        create policy ncaab_alt_spreads_service_all
            on public.ncaab_alt_spreads
            for all
            to service_role
            using (true)
            with check (true);
    end if;
end $$;
