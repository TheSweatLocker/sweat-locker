# The Sweat Locker — Claude Working Rules

## HARD RULES (violate and Andy loses money / trust)

### 1. Never present a specific play to Andy without direct DB verification

If Andy asks for "picks", "favorites", "what should I post", "sharp card status", or anything that could result in him betting/posting a play, EVERY specific (player + prop_type + line + odds + tier + conviction) tuple you present MUST be verified by a direct DB query BEFORE presenting.

**Never trust subagent-composed pick lists.** Subagents have fabricated plays that don't exist (documented case: 2026-09-14 "Angel Martinez hits OVER 0.5 @ -150 conv 92" — real player, plausible shape, ZERO rows in mlb_pipeline_props on any date). This bug is invisible on read and undermines the "we show the receipts" brand.

**Enforcement pattern**:
1. Compose the pick list yourself via direct Bash query against `mlb_pipeline_props`, `nfl_pipeline_props`, `jerry_reads`, or `jerry_cache`.
2. If you must use a subagent for research, follow up with a direct query citing the exact `(player_name, prop_type, prop_line, direction, game_date)` for each recommended row.
3. If the DB doesn't contain the tuple you were about to recommend, DROP it. Never present unverified plays.
4. Preferred: cite the source (`mlb_pipeline_props.id` or the composite key) inline so Andy can verify.

Applies equally to: PRIME lists, socials picks, Sharp Card recaps, morning audit "favorites", POTD calls.

### 2. Trust the pipeline data over your training-data recall

Player-team assignments, roster changes, and prop shapes reflect current pipeline state. When your training data disagrees with what's in `mlb_pipeline_props` / `nfl_pipeline_props` / depth chart JSON, **default to trusting the DB**. Andy has corrected this multiple times (Alonso→BAL, Suarez→BOS, Semien→NYM, Walker→KC, Waddle→DEN). See `user_2026_roster_corrections` in memory.

### 3. Never skip git hooks, never bypass signing, never force-push

`--no-verify`, `--no-gpg-sign`, `git push --force` — only if Andy explicitly asks. If a hook fails, fix the underlying issue.

### 4. Never commit `.env` files, API keys, or secrets

Andy's `.env` is at repo root + `mlb_pipeline/.env`. Both are gitignored. If you're about to write a file that includes a key or a `.env`-like blob, STOP.

### 5. Never mention Madden externally

Rebrand to "Sweat Stats" for anything user-facing. Internal code can keep the `madden_*` field names.

### 6. No sportsbook links in the app

Compliance / ToS.

### 7. Sport terminology

- **Sweat Card** = the dashboard/home screen (yesterday recap + POTD + Dawg + composite; top-8 curated)
- **The Sharp** = the Steam Room tab (internal DB surface still named `sharp_card` for legacy reasons, but user-facing label is always "The Sharp" — never "Sharp Card" or "Sharp Plays")
  - **Slate size is 3–5, not 15.** Andy set the band on 2026-11-04: "The Sharp should be like 3-5 every day." It is enforced by `SHARP_CARD_TARGET_MIN = 3` / `SHARP_CARD_ITEM_CAP = 5` in `generate_sharp_card.py:137`. A 5-item Sharp on a 55-game Saturday is the spec working, **not** a thin card to investigate — this line used to say "15-pick slate" and that wording survived the directive by ten days. Change the two constants to re-tune; nothing else needs touching.
- Do not conflate the two — different denominators, different discipline. When Andy or docs use "the Sharp record" they mean the Steam Room slate; when they say "Sweat Card" they mean the dashboard top-8.

## Working conventions

### Data fills DURING the day — never report a column empty from a morning read

**Splits are a rolling poller, not one midday cron.** Measured 2026-12-12:
17 distinct captures, hourly-ish from 02z to 19z (that is 9 PM ET the night
before, through 2 PM ET). A board built in the ET morning reads `0/24` on
money flow and on all four close-price columns; by afternoon the same slate
reads `23/24` and `24/24`. On 2026-12-03 the first capture landed 12:24 PM
ET and a board built at 08:31 showed nothing. The practical rule is
unchanged — **never call a column empty from a morning read** — but the
cause is "more captures are still coming", so say WHICH capture you read.

- **Money flow is near-total on spread and total, and genuinely SPARSE on
  NCAAB moneyline.** An empty read is almost always the reader or the
  clock — but NCAAB ML is a real exception, so do not hunt a bug there.
  Final ScoresAndOdds coverage on completed slates, measured 2026-12-12:

  | slate | games | any market | ML | spread | total |
  |-------|-------|-----------|-----|--------|-------|
  | 12-11 | 14 | 100% | **14.3%** | 92.9% | 100% |
  | 12-10 | 15 | 100% | **46.7%** | 100% | 100% |
  | 12-09 | 38 | 92.1% | **18.4%** | 57.9% | 68.4% |
  | 12-06 | 34 | 100% | **11.8%** | 97.1% | 61.8% |
  | 12-05 | 113 | 98.2% | **29.2%** | 83.2% | 89.4% |

  So: **any-market 92-100% and spread 58-100% — an empty read on those IS
  the clock.** NCAAB ML sits at a ~20% median and ScoresAndOdds simply
  does not publish it for most college games; on 12-12 the 22% ML read at
  10:40 ET was ALREADY its final value. NBA and NCAAF do carry all three
  (24/24 and 3/3 market-games on 12-12), so this is NCAAB-specific.
  This line used to read "There is ALWAYS money flow data, on all three
  markets" — true enough for the sport it was written about, and it would
  send you chasing a source gap that nothing can fix.
- **`align_status` only sees the captures that existed when it ran.**
  Captures land 02z through at least 19z. If the compute ran before the
  last capture, stored money is stale and NOT missing — on 12-12 it ran
  14:13 UTC and stored 17/17/51 while 20/22/66 was already available.
  Re-run `compute_align_status_<sport>.py` alone — **but first check that
  the scraper has actually covered TODAY'S game_ids** (next bullet).
- **"It's the clock, wait" and "the poller is a day behind" look IDENTICAL
  from a row count, and the fix is opposite. Run the overlap test.**
  2026-12-13 08:25 ET the NCAAB doc read 0/29 on money flow. Both stores
  were empty for today, so by the rule above that was "the clock" and the
  remedy was to re-run the compute. **Both were wrong.** The poller HAD run
  five times that morning and written 1,720 NCAAB rows — all of them for
  YESTERDAY. The test that separates the two cases:

      archive game_ids captured today  ∩  today's context game_ids   -> 0
      archive game_ids captured today  ∩  YESTERDAY's context ids    -> 85/90

  Zero overlap with today and near-total overlap with yesterday means the
  scrape has not reached today's slate, and no amount of recomputing will
  conjure it. **Re-running `compute_align_status` alone would have changed
  nothing**, and waiting would have left the card with no flow.
  It is not a bug: `pull_scoresandodds.py --date` defaults to `today_et()`,
  and `court_ice_splits_refresh` fires at 24 15,17,19,21,23,1,3 UTC — so
  the 01z/03z runs correctly capture the previous ET day, and the first
  capture of the CURRENT slate is the **15:24 UTC (10:24 ET)** one.
  **Consequence for the owner-card routine: a doc built in the ET morning
  will never have flow unless you pull it.** Do this, in order:

      python pull_scoresandodds.py --sport NCAAB --date <today>
      python splits_v2_pipeline.py  --sport NCAAB --date <today>
      python compute_align_status_ncaab.py

  Measured result on 12-13: 124 rows correlated to 31 games, then
  **totals 21/29, spread 7/29, ML 3/29**, 23 of 24 rendered flow lines
  pre-tip. "Never re-scrape" applies to a stale compute, NOT to a slate
  the scraper has never seen. Andy had to push back twice to get this
  pulled — do not make him ask.
- **`no_data` in `align_status` no longer means "no money".** Since
  2026-12-12 the verdict distinguishes `no_data` (nothing),
  `no_money_data` (touts only), `no_ext_data` (money only — read the
  `money_pct`/`div` here, it is often the strongest signal on the board)
  and `split` (money vs touts, under 3 touts). If you see `no_data` on a
  game whose `oddscrowd_snapshot` holds money, that is a REGRESSION.
- **The source is ScoresAndOdds, NOT OddsCrowd — every `oc`/`oddscrowd`
  name in this pipeline is a misnomer.** Measured 2026-12-11: of 33,469
  `line_snapshot` rows stamped `source='oddscrowd'`, 13,560 declared
  ScoresAndOdds in their own payload and **zero** declared OddsCrowd, and
  every live segment in all four in-season sports was ScoresAndOdds. Those
  13,560 are now correctly stamped `scoresandodds`.
- **OddsCrowd itself is RETIRED.** It went behind a Cloudflare managed
  challenge on 2026-12-08 (403 on every path, `/robots.txt` included) and
  is a declared stub in `pull_status.RETIRED_SOURCES`, so no request is
  made. Do not try to revive it by getting past the challenge.
- Two names stay misleading on purpose, because renaming them needs a
  migration plus eight readers: `<sport>_game_context.oddscrowd_snapshot`
  (it is the generic money-flow snapshot — the real producer is in each
  market segment's own `source` key) and `public_splits_archive.oc_*`.
- It lives in **two** stores: `ncaab_game_context.oddscrowd_snapshot` (JSON,
  written by the cron) and `public_splits_archive` (one row per game **per
  market**: `market`, `pick_side`, `oc_money_pct`, `oc_bets_pct`,
  `oc_divergence`, `current_line`, `captured_at`; `game_id` is the md5 key).
  Read both — snapshot covered 23/24 games and archive rl only 20/24.
- **Money% is in a different column depending on the day.** Season-wide on
  pre-tip captures `oc_money_pct` is 18.0% filled and `fr_handle_pct` 82.2%;
  on 12-03 it was the reverse. Always fall back oc -> fr. They correlate only
  +0.527, so they really are two sources (ScoresAndOdds and FadeReport),
  not two copies — only the `oc` label is wrong, not the independence.
- `game_time_et` **stores UTC** — compare `captured_at` to it RAW. 51.8% of
  NCAAB spread captures land after tip, so filter pre-tip before measuring.
- **Re-pull before saying a column is empty, and never invent a cause for the
  gap** ("books haven't posted yet" was fabricated and wrong). Say what the
  query returned and at what time.

### A LATE STAMP IS NOT ALWAYS A LEAKED VALUE — check per column

Run `python audit_column_write_lag.py --days 35` (detector, exit 1 =
finding) before trusting any stored feature. But read its output per
column: the stamp tells you WHEN a row was touched, not whether the value
saw the game. Measured 2026-12-09 on 1,524 settled NCAAB rows:

| stamp | late | governs | verdict |
|-------|------|---------|---------|
| `team_form_enriched_at` | **86.0%** (1310/1524) | `*_ats_l10_*`, `*_ml_l10_*`, `*_ou_l10_*`, `h2h_last5_*`, wins/losses/covers | **values SAFE** |
| `team_trends_updated_at` | 67.4% (1018/1511) | `team_season_trends` reads | treat as suspect |
| `updated_at` / `fetched_at` | **1.5%** (23/1524) | `home_efg_o/d`, `*_tempo`, `*_adj_oe/de`, `*_sos` | **backtestable** |

Why the 86% stamp does not contaminate what it governs:
`enrich_team_form_universal.py` computes every column it writes from
`game_date lt.{game_date}` — a strict prior-games bound (see the
`and=(game_date.lt.X,game_date.gte.Y)` note at its line ~204). Re-running
it the next day recomputes the SAME window, so the row gets re-stamped
without the value ever including the game. It writes ONLY record/h2h
columns — it does not write efg, tempo or adj_oe at all.

Those ratings columns come from `ncaab_game_context.py` at slate build and
are governed by `updated_at`, late on 1.5%. So a season-wide backtest on
the ratings is valid; the thing to avoid is `team_trends_updated_at`.

This entry replaced a blanket "fitting or backtesting on them is invalid"
that named efg/tempo under the wrong stamp and blocked work for no reason.
Derive walk-forward from final scores where a column is genuinely suspect.
See B299.

- **Morning audit canonical order**: Sweat Card → POTD → Jerry → Prop → Steam Room. Show ungraded plays.
- **LR daily verify**: shadow must be distinct per game today. If all games have the same p_home_win, that's the stale-shadow bug — investigate before publishing.
- **Prop odds band**: -300 to +150. Anything outside → SKIP.
- **Batter Hits O 0.5 juice trap**: worse than -200 → don't publish even if PRIME.
- **Heavy fav ML trap**: -200+ moneylines have a documented 29% cover rate on -1.5.
- **POTD juice gate**: max **-250** juice (loosened from -200 on 9/12 with LR ≥ 0.60 guardrail — see jerry_anchor_potd.py:590).
- **Sides > totals discipline**: card composition prefers sides over totals in tight races.
- **No NRFI/YRFI on cards** unless PRIME+ AND extreme edge.

## Session hygiene

- Session start: open `docs/daily/YYYY-MM-DD.md`. If it doesn't exist, create it with a stub.
- Commit → push same turn. Verify SHA. Never leave uncommitted intent.
- `mlb_pipeline/_*.py` files are gitignored (scratch convention).

## When in doubt

Ask Andy. Silent assumptions on player teams, tier gates, or pick composition have cost real money and real credibility. A 30-second question beats a fabricated play in a public post.

## THE DAILY OWNER-CARD ROUTINE (run it, don't rediscover it)

Andy hand-curates the POTD, Sweat Card and The Sharp **every day**. He has
twice called out the rediscovery itself as the defect: *"we do this every
day and your turning this into a 30 minute exercise"*, *"you forget to do
basic shit we do every day"*.

**One declared pick must land in FOUR stores — FIVE when Andy names it the
ladder play. Writing one and verifying it proves nothing about the others.**
On 2026-12-09 the receipts were right, the Sweat Card blob was right, and the
app still showed the engine's NHL pick as POTD because `best_bet_<date>` was
never touched.

| store | holds | shape |
|-------|-------|-------|
| `public_receipts` | the RECORD | written by `log_owner_card.py` |
| `jerry_cache.sweat_card_<date>` | the card | `top_8`, `unified_top_picks`, `potd`, `potd_narrative` |
| `jerry_cache.best_bet_<date>` | **the POTD the app SHOWS** | `anchor:'manual_owner_pick'`, `leanDisplay` |
| `jerry_cache.sharp_card_<date>` | The Sharp | **`items` + `count`**, NOT `top_8`; row may not exist (the blob writer CREATES it); NOT NULL game_id/sport/narrative |
| `ladder_rung` + `ladder_state` | the ladder — **only when Andy says "POTD as the ladder"** | `tier='OWNER'`, `gates_passed=0`, qualifier columns NULL; patch `ladder_state.active_rung_id` |

Also note `daily_best_bet_history`, which the blob writer updates on its own
— it needs no separate step, but it is a sixth place the POTD lands, so
read it back rather than assuming.

Order:

1. `ncaab_odds_pull.py` (prices) → `ncaab_game_context.py` → `build_game_snapshot_page.py --date <d> --out <p>`
   **Then PUBLISH it as an artifact and give Andy the LINK.** The "factor doc" is the published claude.ai artifact, titled `NCAAB Factor Doc — <Day> <date>` — one new artifact per day (12-11, 12-12 and 12-13 each have their own slug), published with `publish_files` from the generated HTML so the bytes never pass through the model. **A local `*_board_*.html` path is NOT the deliverable.** On 2026-12-14 the boards were built correctly and handed over as file paths; Andy: *"what is this boar you even speak of?"* — he opens a link, not a file. **All five builders now emit the doc format, and all five render the stat table from the SAME spec the app renders.** The styling was shared on 2026-12-14 (`factor_doc_template` holds the CSS and the `<head>`); the editorial port landed 2026-12-29 (`factor_doc_table.stat_table` renders `factor_view`'s sections). So `build_nba_/nhl_/nfl_/ncaaf_snapshot_page.py` are no longer a stopgap — publish them the same way, with the same title shape. This line used to read that those four "emit the plainer board styling — same data, different look", which was **already false by a fortnight** when it was last read: the extraction had fixed it on 12-14 and the note survived. Two checks keep the chain honest and must stay paired: `test_ncaab_factor_view_matches_doc.py` pins the SPEC to the built NCAAB doc (1,210 rows), and `factor_doc_table.py --parity --date <d>` pins the RENDERER to it (55/55 byte-identical). **NCAAB keeps its own hand-written table on purpose** — delete it and `--parity` compares the renderer against itself and passes regardless, leaving the four ported sports with nothing checking them. Rewiring it needs a new oracle in the same commit.
2. Money flow is `pull_externals_ncaab.py`; its LAST step is
   `compute_align_status_ncaab.py`. **If flow reads 0/N, re-run that step
   alone** — don't repeat the 3-minute scrape.
3. **Wait for Andy to call the card FINAL.** Never log a draft: on 12-08 the
   record ended up with 4 plays he cut and missing 2 he added.
4. `log_owner_card.py --card card.json --dry-run` then `--apply`. It refuses
   unmatched fixtures rather than guessing — expect to fix opponent names.
5. **`generate_sweat_card.py` FIRST, then the blob writer.** Step 6 REFUSES
   with `no jerry_cache row for sweat_card_<date>` when that row does not
   exist, and on a hand-curated morning it never does — the engine generator
   has not run yet, so there is nothing to overlay. Measured 2026-12-21: the
   blob writer refused after the receipts were already written, which leaves
   the record correct and the app showing nothing. Running the generator is
   not "letting the engine pick": `owner_curation_lock.HAND_CURATED_FROM`
   makes it log `hand-curation mode: NOT publishing sweat_card receipts`, so
   `log_owner_card.py` stays the only receipt writer, and `preserve` then
   carries the owner's fields over the engine's. Expect the generator to
   build a thin card (1 pick on 12-21) and to decline to pad it — that is
   the spec, not a failure. **`sharp_card_<date>` is different: the blob
   writer CREATES that row when absent.** Only the Sweat Card needs seeding.
6. `apply_owner_card_to_blob.py --date <d> --potd "<exact pick_label>"
   --narrative <file> --sharp --sharp-max <n plays> --apply [--force]`
   — covers the three cache stores. `--force` on any re-run, because the
   first run sets `_owner_curated` and it then refuses to overwrite itself.
7. **Verify every write by READ-BACK.** A PostgREST 200 does not prove a
   jsonb column moved, and `audit` / `pick_line` on a published receipt are
   immutable: they return 200 and silently keep the old value.
8. **If Andy says "POTD as the ladder", that is a FIFTH store.** Insert a
   `ladder_rung` row (`tier='OWNER'`, `gates_passed=0`, engine qualifier
   columns left NULL — never fabricated to fill the row) and patch
   `ladder_state.active_rung_id`. Read `ladder_state` first: its
   `current_streak` tells you which rung of the run this is, and the note
   should say so. The four stores above do not cover it.

Overwrite protection is `_owner_curated` on each payload; both card
generators import `preserve` from `owner_curation_lock`, but only
`apply_owner_card_to_blob.py` writes the key. **Both known gaps in that
tuple are now CLOSED** — `potd` was added to `SHARP_OWNED` on 12-10 and
`football_picks` to `SWEAT_OWNED` on 12-20, so neither needs chasing. This
line used to read "Known gap: `SHARP_OWNED` excludes `potd`" and survived
the fix by eleven days.

The rule the two fixes share: **the tuple must name every key the APP
RENDERS, not the keys the last incident touched.** `football_picks` fell
through exactly that way — `app/index.tsx:2168` concatenates it into the
displayed list, and on 12-19 a rebuild three hours after the owner card put
`Gonzaga +1.5` there, the opposite side of Andy's own `Michigan St. -1.5`.
Still unprotected and still rendered: `dawg`, `lock`, `secondary_lock`,
`top_props`, `bucket_angle`, `stack_alerts` — but the engine's Dawg and Lock
are intended Sweat Card features, so do not "fix" those without asking.

**Not defects, don't chase them:** money flow and all four close-price
columns read 0/N in the ET morning (cron lands midday+), and the NCAAB
clean-evidence gate can never pass, so the factor doc correctly says "No
clean forward evidence exists yet".
