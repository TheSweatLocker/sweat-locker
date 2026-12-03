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

**The splits cron runs around midday ET.** A board or audit built in the
morning reads `0/24` on money flow and on all four close-price columns; by
afternoon the same slate reads `23/24` and `24/24`. On 2026-12-03 the first
capture landed 12:24 PM ET and a board built at 08:31 showed nothing.

- **There is ALWAYS money flow data.** OddsCrowd carries public% and money%
  for every NCAAB game, on **all three markets — ML, spread and total**.
  An empty read means the reader or the clock is wrong, never the data.
- It lives in **two** stores: `ncaab_game_context.oddscrowd_snapshot` (JSON,
  written by the cron) and `public_splits_archive` (one row per game **per
  market**: `market`, `pick_side`, `oc_money_pct`, `oc_bets_pct`,
  `oc_divergence`, `current_line`, `captured_at`; `game_id` is the md5 key).
  Read both — snapshot covered 23/24 games and archive rl only 20/24.
- **Money% is in a different column depending on the day.** Season-wide on
  pre-tip captures `oc_money_pct` is 18.0% filled and `fr_handle_pct` 82.2%;
  on 12-03 it was the reverse. Always fall back oc -> fr. They correlate only
  +0.527, so they are two sources, not two copies.
- `game_time_et` **stores UTC** — compare `captured_at` to it RAW. 51.8% of
  NCAAB spread captures land after tip, so filter pre-tip before measuring.
- **Re-pull before saying a column is empty, and never invent a cause for the
  gap** ("books haven't posted yet" was fabricated and wrong). Say what the
  query returned and at what time.

### A stored feature column may have been written AFTER the game

`team_form_enriched_at` is **+1 day past `game_date` on 86.5%** of NCAAB
context rows. So `home_efg_o/d`, `*_tempo`, `home_record`,
`*_season_ats_wins` and `*_ats_l10_*` include the game being predicted, and
fitting or backtesting on them is invalid. Run
`python audit_column_write_lag.py --days 35` (detector, exit 1 = finding)
before trusting any of them. Derive what you can walk-forward from final
scores instead. See B299.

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
