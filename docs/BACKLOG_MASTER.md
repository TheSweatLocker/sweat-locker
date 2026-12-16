# MASTER BACKLOG

**This is the list. Add to the bottom of a tier. We work down from the top.**

`docs/BACKLOG.md` stays as the deep archive — 5,600 lines of reasoning, root
causes and measurements for every item ever opened. It is the *why*. This
file is the *what next*, and it fits on a screen.

---

## How to use it

- **Add** a line to the bottom of the tier you want it in. ID, one sentence,
  that is enough. The investigation belongs in BACKLOG.md once it starts.
- **Status**: `OPEN` · `WIP` · `BLOCKED` (say on what) · `DONE` (date) ·
  `WONTFIX` (say why).
- **Tiers** are about order, not importance. T1 is what we do next.
- An item that is **wrong data in front of users** jumps to T1 regardless of
  effort. An item that is **a claim we cannot support** is the same thing.
- Next free ID: **B372**. (**B269 is deliberately unused**: the script that inserted B270-B279 on 12-01 derived the max ID with `grep -oE "B[0-9]+"`, which matched the number in THIS line, so it treated B269 as taken. That is the same self-reference that made two items both become B197 on 11-17. Derive the max from the TABLE ROWS only -- `grep -oE "^\| \*\*B[0-9]+" docs/BACKLOG_MASTER.md`.) (R-series: next free **R201**.) **Derive this from the table, do not trust this number:** it read B198 while B198 and B213 were both already taken, which is how two different items both became B197 on 11-17 (the 9/22 L5 leak, and the engine rework now renumbered **B214**). Verify before claiming an ID: `grep -oE "B[0-9]+" docs/BACKLOG_MASTER.md | sort -t B -k2 -n | tail -1`

---

## THE STANDING GOAL

> "Our business is to continuously find a way to predict games in all live
> sports based on data synthesis and pattern recognition across various
> factors — and not just say it's all noise." — Andy, 2026-10-22

Read that before adding anything. A null result is a finding about **one
market**, not permission to stop. The fade (+12.4% on spreads, n=107, holds
in both halves) is proof the search works when it is run properly.

Three rules that come from losing money, and they do not contradict the
above — they are how the search stays honest enough to find something:

1. **Measure against the LINE, not the outcome.** Predicting a game and
   beating the market are different problems; only the second pays.
2. **Hold out before shipping a weight.** The QB `environment` factor looked
   reasonable, shipped, and cost 3 yards of MAE until it was ablated.
3. **Walk forward.** Fitting on the weeks you are projecting is the same bug
   as being unable to backtest at all. It produced every fake 65-79% ATS
   number we have ever had to retract.

---

## T1 — NEXT

| ID | Status | Item |
|----|--------|------|
| **B309** | OPEN | **Nothing we ship in any in-season sport beats the price, and two of my own "survivors" do not reproduce.** Andy: "Were not doing enough with what we have." Measured 2026-12-06 with `audit_cross_sport_performance.py` over EVERY graded receipt in NHL/UFC/NBA/NCAAB/NFL (6,054 graded, 5,729 priced; 325 unpriced reported and excluded, never assumed -110), split by sport x market and sport x surface x market, priced at the stored odds: **not one cell with n>=30 clears +2SE.** Four are reliably negative — NCAAB ml -13.90% (n=443, z=-3.57), NHL total -20.11% (n=134, z=-2.49), NFL prop -4.24% (n=3,191, z=-2.52), price band -120..-101 -5.26% (n=3,706, z=-3.38). The best positive is NFL ml +16.35% (n=79, z=+1.89), inside 2SE. **NCAAB ml hits 62.3% and still loses 13.90%** — the heavy-favourite trap, priced. **Two corrections to my own earlier notes, both measured on the receipt record:** `feedback_nfl_prop_tier_is_inverted` recorded `receptions_under` at +4.75% (n=746) and `pass_interceptions_over` at +3.95% (n=175) as the only split-half survivors; on published receipts they are **+2.94% (n=349, z=+0.58)** and **+1.85% (n=101, z=+0.19)** — inside 2SE, i.e. nothing. The same note said the real edge was a PRICE BAND, +100..+130 at +12.85%; NFL props in that band now read **+0.20% (n=312, z=+0.03)**. The denominators differ (that note graded the props tables at own price, this grades published receipts), so this is not a contradiction so much as a warning that the edge does not survive the move to what we actually shipped. **What this does NOT say:** it measures our own published picks, so it is the engine selection and not a market edge — only ~7% of the registry is control-testable (`feedback_the_registry_measures_our_picks`) — and it cannot see a pick the caps stopped us publishing. The honest reading is that the gap is not un-exploited edge sitting idle; it is that we have no demonstrated edge in season right now. **Next step is a control test, not more surfaces:** pick the one or two cells with real volume (NFL prop n=3,191, NCAAB ml n=443) and measure them against a held-out rule we did NOT select on, so the answer is about the market rather than about us. |
| **B310** | **FIXED 2026-12-07** | **The ladder's park reason was a guess, and it named the one gate that is not decisive on its own.** Andy: "I have no interest in parking the ladder ... i have interest in putting forth the effort to fix it." The scan printed `refused by {price_floor: 1, tier<LEAN/PRIME/STRONG: 19}`. That tally was computed by `_relaxed_scan` ITSELF from `pp['tier']`, with a comment admitting it ('check_qualifier has many bare return None exits, so tally what we can see from here'). But the tier gate is `_by_tier OR _by_rank` -- a COVERAGE pick is admitted on its sport's own rank (`LADDER_RANK_MIN`, added 11-08 precisely so NHL/NBA/NCAAB could reach the ladder), so "tier<..." was printed for 19 picks the tier gate may never have refused, and the real cause (one of fifteen later exits) was invisible. **Worse, the STANDARD scan -- the one that runs on every day that is not a 2+ dry streak -- refused every pick with a bare `continue` and logged no reason at all**; the 11-04 'a parked ladder must say why' work only instrumented the relaxed path. FIXED: `_refuse()` records the reason the gate actually gave; all 15 game-path and 6 prop-path exits route through it; both scans read `last_refusal()`; the prop path's zero-supply `continue` now prints instead of skipping silently. **Nothing loosened -- `test_ladder_reports_its_refusal.py` pins LADDER_TIER_MIN/RANK_MIN/ABS_JUICE_CAP/MIN_GATES/PRICE_FLOOR unchanged, and is AST-based so it cannot read its own comments as the defect.** On the complete 12-06 slate (59 picks) the real split is: **26 rank UNAVAILABLE, 13 measured rank below 65, 2 juice cap (-258/-275), 2 price floor, 1 no price, 1 coherence, 1 gates(1 of 5)**. 40 guard suites pass. |
| **B311** | OPEN | **A second writer produces NCAAB primary_play with no `score` and no `_engine`, so the ladder's rank path has no input on 44% of a slate.** Found while fixing B310: `rank_from_signals` swallows a missing `score` into 0.0 and returns `RANK_FLOOR` (40.0), so the log read `rank=40.0 < 65` -- which looks like a separation we measured and found poor. Measured on 12-06: **32 of 59 refusals sat at exactly 40.0**, and on NCAAB **20 of 29 primary_play blobs carry NO `score` and `_engine` is None** (markets ml 5 / total 10 / rl 1 / spread 4); the 9 ensemble-written rows all carry `score`. The no-engine blobs carry a different key set entirely (`_ml_cap`, `_spread_cap`, `_total_cap`, `_label_repair`, `_restored_from_receipt`, `signal_floor`, `lenses_agreeing`). So for 26 of 59 picks the rank admission cannot evaluate anything -- it is not a low reading, it is no reading. The ladder now SAYS so (`rank UNAVAILABLE ... floor 40.0 is a default, not a reading`) and the refusal is unchanged, since None and 40.0 both fail `>= 65`. **Next step: identify the second writer and decide whether it should emit `score`, or whether the rank path should admit on a different signal for rows it does not write.** This is the single largest lever on ladder supply. |
| **B312** | OPEN — NO VERDICT, DO NOT SHIP | **The heavy-favourite ML reroute is blocked on NCAAB with no NCAAB measurement behind it, and is never called on NCAAB anyway -- but the counterfactual does not clear 2SE either.** NCAAB ml is our worst high-volume cell (B309: -13.90% on n=443 while HITTING 62.3%), the engine nominates moneylines at -350..-100000 that our own -250 cap refuses, and `defensive_gates.apply_heavy_ml_reroute` exists to express exactly those on the spread. Measured 11-01..12-07 on primary_play ML picks: **NCAAF 206/206 stamped `_heavy_ml_reroute_refused`, NHL 132/133 stamped, NCAAB 712 of 713 NO MARK AT ALL** -- the function is not reached on the NCAAB path. And NCAAB sits in `LR_REROUTE_BLOCKED_SPORTS` whose own basis string cites NCAAF (n=49) and NHL (n=33) only. Also: the 11-08 ladder comment 'NCAAB carries no side/total price column' is now stale -- `close_spread_home_price`/`_away_price` are filled **301/327** since 12-01 (migration 20261129a, 11-29). **New `audit_ncaab_heavy_ml_reroute.py` (14 self-tests) grades both legs on the same game at stored prices: at -200 or worse, ML-at-close -0.12% (n$=134) vs SPREAD +18.21% (n$=43) -- but the spread price is MISSING on 91 of 134, and on the PAIRED subset where both legs are priced the reroute moves ROI +5.80pp with 2SE 22.80, i.e. INSIDE 2SE, no verdict.** The unpaired +18pp gap is selection: those same 43 games' ML reads +12.41% against -0.12% across all 134, so the games with a stored spread price are a favourable subset, not a random one. **Do not unblock on this.** Re-run once spread-price coverage carries a few more weeks; the join is receipts -> context by md5 id -> results by resolved name + date (a direct receipts->results join misses 568 of 568). |
| **B313** | **FIXED 2026-12-07** | **The NCAAB losing cell is the DOG moneyline, not the chalk — and B309's own framing of it was wrong.** B309 recorded NCAAB ml -13.90% and called it "the heavy-favourite trap, priced", citing 62.3% hit. **That hit rate counted UNPRICED legs in its denominator while the ROI used only priced ones.** At matched denominators NCAAB ml hits **53.7%** (n$=443, -13.90%, 2SE 7.78, clears) and the favourites are FINE: `<=-300` +0.54% (n$=17), `-300..-251` -7.64% (n$=46), **`-250..-201` +2.67% (n$=72)**, `-200..-151` -7.68% (n$=99), `-150..-101` -12.51% (n$=147) — every one inside 2SE. The loss is **`dog/even +`: 13-49, -54.97%, n$=62, 2SE 22.44, CLEARS**. Robustness, all of it: first half -49.94% and second half -60.00%, **both clearing**; Nov -51.29% clearing and Dec -68.85%, so not the cold early season ([[feedback_the_cold_league_not_the_cold_team]]); `+101..+200` n$=47 at -44.85% clearing; **`+201` or longer 0-12 at -100.00%**. 58 of 62 shipped on `game_read` — the ungated surface a user opens — and 51 carried tier COVERAGE. **This also means B312's reroute targets the wrong end:** it moves heavy favourites, which are the band that is already fine. FIXED: `ML_DOG_MIN = -100.0` in `ncaab_resolve_primary_play.py`, enforced in **both** writers (the bespoke selection via `ml_blocked`, and the ensemble override merge via `_top = None` — the favourite cap had to be added to the second writer separately once already, and that file's own comment says "a gate written for one writer is not enforced"). It **refuses and falls through to totals; it never flips a side** — a negative cell is not an invitation to take the other side ([[feedback_a_fade_needs_a_negative_correlation]]). Verified behaviourally on the live 12-07 slate: `+120` and `+142` both refused in both writers, one correct reason each. `test_ncaab_dog_ml_bar.py` is AST-based and pins that the ensemble branch ACTS rather than only logging. Ruled out as the source: `apply_dog_floor.py` covers NFL/NCAAF only (`CTX` has two keys) and never touches NCAAB. 41 guard suites pass. |
| **B314** | **FIXED 2026-12-07 (process + first cut)** | **Anchor cells now have a detector, a declared list and ONE standard — and the standard disqualified almost everything I was about to cut.** Andy: "We need to get rid of the anchors then if that whats wieghing us down and like i fucking said improve our processes." New `audit_anchor_cells.py` (21 self-tests) walks all **86,386** receipts by keyset paging (the first cut used `offset` with a 60,000 cap and silently lost ~1,300 GRADED rows), grades **15,979** at stored odds, and scores every sport x market x price-band cell with hit% and ROI **on the same denominator**. **THE STANDARD, all five:** n$>=30 at posted odds; \|ROI\| > 2SE; **BOTH date-halves negative**; the **narrowest** form of itself (decompose by band AND family first); and it still holds **after the last data repair (> 2026-10-25)**. Declared in `anchor_cells.py` (CUTS / PENDING / MUST_SURVIVE, 16 self-tests), enforced by `defensive_gates.apply_measured_anchor_gate` in **both passes** of `apply_all_defensive_gates` — both, because `apply_ml_lr_override` rebuilds the pick after the first pass, which is how the heavy-ML cap came to be enforced in one writer and not the other. It sets tier -> COVERAGE and **never rewrites side/label/line/odds**. **CUT (1): NHL total OVER** — n$=69, **-27.93%**, 2SE 22.14, halves -21.2%/-34.5%. The **UNDER is left alone**: n$=40, -15.58%, halves -6.1%/-25.1%, noise. **REJECTED BY THE STANDARD, with reasons recorded in PENDING:** `NFL prop rush_yds_over` (n$=25 post-repair, fails rule 1, strongest candidate — revisit at n>=30); `NFL prop -199..-150` (**zero** post-repair receipts, fails rule 5); `MLB prop -149..-120` (fails rules 4 and 5 — the loss localises to `outs_over` n$=83 at -20.63% while `total_bases_under` **+36.00%** and `runs_under` **+19.57%** sit inside the same band, the exact Simpson trap `apply_odds_band_gate.py` already documents); `MLB prop bb_under` (ANCHOR only on leak-era rows, 414 of 415). 44 guard suites pass. |
| **B315** | **MEASURED 2026-12-07 — THE MLB PROP RECORD IS UNUSABLE, AND THE FAMILY BAN STAYS OFF** | **99.8% of MLB prop graded receipts predate the L5 repair, so nothing can be measured on them in either direction — including the only two cells in the product that looked like a real edge.** 6,510 of 6,524 graded MLB prop receipts fall on/before 2026-10-25 (range 05-22..10-28; **14** rows after). So: **`MLB runs_under` +17.21% (n$=203, both halves +17%) and `MLB total_bases_under` +16.26% (n$=204, h1 +9.0% h2 +23.5%) live ENTIRELY in the leak era, with ZERO rows in the clean window.** They are the leak, not an edge — `project_prop_edge_was_the_l5_leak_1026` confirmed a third time. This is also the honest answer to "why did only MLB ever go on a hot streak": the record that showed it is contaminated end to end. **AND THE 19-FAMILY BAN IN `prop_family_ban.py` STAYS UNENFORCED, now with evidence rather than deferral.** `ENFORCED` has been empty since 2026-10-27 noted as "Andy did not ask for a ban and does not trust the backtest behind it". Re-measured on SHIPPED RECEIPTS: **2 of 19 reproduce** as anchors (`MLB bb_under`, `NFL rush_yds_over`), **7 do not** (all noise, incl. `MLB hits_over`), and **20 have ZERO priced receipts** — every NBA and NHL family, plus the four most extreme entries in the list (`MLB hr_over` -41.63%, `runs_over` -26.29%, `total_bases_over` -26.07%, `rbis_over` -21.27%). Those four were **never shipped at a price at all**. The distrust was correct: a family ban cannot be justified by a backtest of rows that never reached a user. `MUST_SURVIVE` was checked and holds — none of its twelve families is an anchor on receipts. **Next step is not more backtesting; it is forward volume.** NBA/NHL props need priced, graded receipts before any ban is defensible. |
| **B316** | **RUNNING — SCHEDULE DECIDED 2026-12-07 (options a+b), first read 2027-11-01, hard stop 2028-02-13** | **Pre-registered forward test of the football public fade.** Andy: "set up the forward test on the football fade." `forward_test_fade.py`, spec hash **8698ea7321d5cc6c**, 22 self-tests. **No new table:** `public_receipts` is already an immutable priced ledger (`pick_line` is set-once) and the Fade already writes to it at entry prices — 223 rows since 10-19. What was missing was a spec that cannot be rewritten either; that is now frozen in git with a hash. **THE PRIOR, frozen with the spec** (shipped fade receipts 10-19..12-06, stored odds): NCAAF rl **n$=73, 60.3%, +15.14%, 2SE 22.04, halves +26.9%/+3.7%**; NBA all n$=103 -3.47%; NHL all n$=33 +4.42%; NFL all n$=8 -76.14%. So the claimed +12.4% football-spread edge **reproduces in direction and magnitude on what actually shipped, with both halves positive, and does not clear 2SE at n=73.** **DESIGN:** window `game_date >= 2026-12-08` (strictly after registration, so today's built slate cannot be swept in); 4 hypothesis cells (NCAAF/NFL × rl/spread) scored **per cell, never pooled**; 3 pre-declared **CONTROLS** (NBA/rl, NBA/spread, NHL/spread) so a market-wide effect or grading artifact is distinguishable from a football edge; graded at stored `pick_odds`, push returns stake, unpriced counted and excluded. **POWER — the first draft was a test designed to fail:** `verdict_min_n` was 150, but a true 60%/-110 fade returns +14.54% against a 2SE of ~14.8 at n=150, i.e. "positive but inside 2SE". Raised to **200** (ROI clears 2SE only from n>165), caught by the file's own self-test rather than by reasoning. A self-test now also pins that the criterion PROSE quotes the real threshold — the first draft said 150 in words while the value was 200, and in a pre-registration the stale number IS the defect because the prose is what gets quoted later. **DRIFT GUARD:** `--report` REFUSES to print a record if `generate_the_fade`'s live constants (FADE_MIN_PUBLIC 65, FADE_MAX_LAG_H 6, FADE_MIN_LEAD_MIN 0, FADE_MARKETS) no longer match the registered ones — a forward test measures whatever the generator does, so a moved threshold would silently turn the series into a test of something else while n kept climbing. Wired into `the_fade.yml` as a `--detector` step. **PROJECTION, measured not assumed: 11.5 graded legs/week, so 200 needs ~17 weeks (~2027-04-09), and only ~10 weeks of football remain → ~111 of 200 by the Super Bowl. THIS SEASON CANNOT FINISH IT.** Three honest options stated in the register output: (a) run across two seasons, read Sept 2027; (b) treat checkpoints as progress only and keep the surface labelled `tracking`; (c) widen to a sport with volume — a DIFFERENT question needing its own spec and hash, not an edit to this one. **ANDY CHOSE (a)+(b), 2026-12-07.** Recorded as an **AMENDMENT**, not an edit: `SPEC` is untouched and a self-test now pins its hash to the literal `8698ea7321d5cc6c`, while `AMENDMENTS` + `effective()` carry the schedule and `TEST_HASH` **1de35e1bc9bbab27** identifies spec+schedule. `effective()` RAISES if an amendment sets any key `SPEC` already defines or any key outside `AMENDMENT_ALLOWED` — five tamper cases are self-tested (verdict_min_n, rule, window_start, cells, an unlisted key), because the hash exists to stop the rule and the criterion being tuned after the evidence, and choosing among options the spec printed in advance is not tuning. **THE SEPT 2027 DATE I QUOTED WAS WRONG:** two football seasons does not put 200 legs up by September. At the measured 11.5 legs/wk, season 1 (12-08..2027-02-14, 9.7 football weeks) gives ~111; the remaining ~89 need ~8 more football weeks and CFB 2027 opens late Aug, so n=200 lands **late Oct 2027**. Reading in September would be reading at ~n=130, below the power threshold this spec exists to respect. `read_on` **2027-11-01** (19.3 football weeks → ~221 of 200), `hard_stop` **2028-02-13** — at which point a cell under n=200 reports **INCOMPLETE and ends**; no third extension, because an open-ended test is one that can never be wrong. `football_weeks()` counts only weeks football plays, so the offseason cannot promise a verdict in July. A **SEASON SPLIT** (s1 12-08..2027-07-31, s2 2027-08-01..2028-02-13) is declared **now and with NO verdict power** — two seasons hand the test a split-half for free, and a consistency reading invented in Oct 2027 after the pooled number is visible is a second degree of freedom. `--report` prints RUNNING / READABLE / PAST HARD STOP from the clock, and a per-cell PROGRESS block as a fraction of 200 so no checkpoint can read as a result. **One claim in this row was false when written:** option (b) was described as something `TRACKING_MIN_N` already did — it did the opposite, see **B317**. 46 guard suites pass. |
| **B317** | **FIXED 2026-12-07** | **The fade surface was already calling itself `established`, on a pooled count of plays rather than any measurement.** Found while implementing B316 option (b), which I had written down as a no-op — `generate_the_fade.TRACKING_MIN_N = 150` was described in B316 as already keeping the label at `tracking`. It was doing the opposite. `graded_record()` computed `n` as **every graded fade receipt in every sport and market pooled** — 218 on 12-07 — so the label had crossed 150 long ago and the app's `· tracking` suffix (`app/index.tsx:19111`, rendered only when `confidence === 'tracking'`) had silently stopped appearing. **What the one number contained:** NCAAF rl 44-29 n$=73 **+15.14%** (the actual hypothesis) · NBA rl 40-35 n$=75 +1.97% · NHL total 16-14-3 n$=33 +4.42% · NBA total 12-16 n$=28 **-18.05%** · NFL total 1-4 -61.82% · NFL rl 0-3 -100%. One weight cannot carry two markets, and **a count is not a result at all** — n=218 of anything says nothing about whether the football fade works. **FIXED:** `FADE_FORWARD_TEST` declares the registered spec hash, schedule hash, status, read dates and verdict n; `confidence` is now `'established' if status == 'passed' else 'tracking'` and reads `TRACKING_MIN_N` nowhere (the constant is still published because the app's type reads it, but it gates nothing). The gate is proven to act in **both** directions on a fixture, so it is not a hardcoded label. **Two smaller defects in the same function:** (1) it computed `units = w*(100/110) - l` — a flat -110 — while `pick_odds` sat selected and unused in its own query; measured, flat reads **+1.58%** and stored odds **+1.68%**, so the flat assumption was not inverting this record (the fade publishes near -110), but an assumption that is harmless only while prices stay still is not a method. Now priced at stored odds with `hit_rate` and `roi_pct` on **one** denominator and the 1 unpriced leg counted in `unpriced`, never defaulted. (2) its `page()` call used OFFSET paging with **no `order`** on a table that now grows for two seasons — `order=id.asc` added. **The payload gains `by_cell`** and the app renders a BY MARKET block under the pooled figure plus a WHY THIS SAYS TRACKING block naming the registered test, its 200-play threshold and the 2027-11-01 first read. **REVERSE DRIFT GUARD:** `forward_test_fade --self-test` now also asserts the generator cites THIS spec hash, THIS schedule hash, the registered verdict n and the amended dates, and cannot claim `passed` with an empty `passed_cells` — `check_drift()` catches the generator moving under the test, this catches the generator claiming a label under a test that is not this one. New suite `test_fade_label_is_gated_on_the_test.py` (AST, 10 self-test + 27 live). 0 new TypeScript errors (1,838 before and after). |
| **B318** | **FIXED 2026-12-07 (promotion + weight); PRE-TIP FILTER OPEN** | **The POTD doubled a pattern's vote on a tier granted at n>=50 over a COINFLIP, and 76% of the sample that granted it was captured AFTER kickoff.** Andy, after **B317**: "now fix the other surfaces that label themselves off a count." Found by the new detector (**B319**), not by hand. **THE CHAIN:** `mine_line_patterns` promotes `DISCOVERY -> VALIDATED` at `n >= 50 and hit_rate >= BASELINE + 5` with `BASELINE = 50.0  # coinflip`; `play_of_day:1476` then did `weight = 4 if pat['tier'] == 'VALIDATED' else 2`, doubling that pattern's driver vote in the Play of the Day. `pattern_registry` has exactly ONE reader, that POTD block. **THREE MEASURED DEFECTS, live registry (169 rows: 90 DISCOVERY, 48 VALIDATED, 31 DECAYED):** (1) **the bar could not clear its own noise** — 2SE of a proportion at n=50 is **+/-14.1pp**, so +5pp was unreachable; 55% needs **n > 396**. Same defect as forward_test_fade's first draft (verdict_min_n 150). (2) **the baseline was a coinflip while the bet costs -110**, break-even **52.38%**: against a coinflip 27 of 48 VALIDATED clear 2SE, against the PRICE only **13 of 48** — so **35 of the 48 patterns POTD doubled do not beat the cost of the bet**. (3) **76.2% of the graded sample is POST-KICKOFF.** `_dedupe_latest_per_game` keeps the **LATEST** capture per game — systematically the most contaminated — and nothing filters on start time. Measured on NCAAF, the only results table with `kickoff_utc`: of 4,181 latest-per-game rows, **979 pre-kickoff vs 3,142 POST**. On the clean subsample the three surviving NCAAF patterns read `gte_65` 294->78 legs, **CLEARS -> inside 2SE**; `gte_70` 220->55, clears by a hair; `gte_75` 165->44, **CLEARS -> inside 2SE**. The point estimates do NOT collapse (62.8/65.5/65.9% pre vs 56.7/61.6/66.7% post), so unlike the +7.55% money-flow case this is **not a pure leak** — what collapses is the n, 294->78. The effect may be real; the sample that certified it is three-quarters unusable. **FIXED:** new `pattern_tier_standard.py` (20 self-tests) is the ONE standard — `breakeven_pct` prices the bet, `clears_price` demands the margin exceed 2SE, and `tier_for` requires **both** a powered margin **and** a pre-tip verified sample. `PRETIP_VERIFIED` is an EMPTY frozenset until the pre-tip filter lands, so **nothing is VALIDATED today and all 48 drop from weight 4 to 2**; a refresh re-tiers all 48 VALIDATED -> DISCOVERY. `DISCOVERY` already passes POTD's query filter (`tier=in.(VALIDATED,DISCOVERY)&hit_rate=gte.55&n=gte.15`), so **no pattern leaves POTD** — only the doubling goes. The promoting branch stays LIVE and is self-tested in both directions, so landing the pre-tip filter restores weight 4 by one frozenset. `weight_for` reads the MEASUREMENT, not the stored tier word, so rows written by the old build do not inherit the claim. POTD's import is defensive and degrades to the **conservative** weight 2, never 4. The DECAYED -> VALIDATED revival path (`n_30d >= 15`, where 2SE is **+/-25.8pp**) now goes through the same standard. **BLAST RADIUS:** the POTD pattern block is `sport=eq.MLB`, so with MLB out of season nothing shipped changes today; `mine_line_patterns --sport ALL` re-tiers on its next run. **STILL OPEN:** the pre-tip filter itself. Only `ncaaf_game_results` carries a kickoff column; other sports need `*_game_context.game_time_et`, which **STORES UTC** and must be compared to `captured_at` RAW. Also open and deliberately NOT changed: POTD's admission filter is itself unpowered (`hit_rate>=55 & n>=15`, 2SE +/-25.8pp) — tightening it to the standard would remove the living pattern engine from POTD entirely, which is a product decision, not a bug fix. New suite `test_pattern_tier_is_measured.py` (6 self-test + 24 live). |
| **B319** | **FIXED 2026-12-07 (detector + CI)** | **The detector for "a label granted on a count", because B317 was found by accident and the class needed a sweep.** `audit_labels_gated_on_counts.py` (24 self-tests) AST-walks every pipeline file, finds each branch that asserts an evidence label, and buckets it by what its condition actually READS: `COUNT_ONLY` (a count and nothing that measures), `NO_DISPERSION` (a rate or ROI but no SE, z, CI or split-half), `OK` (count + measure + dispersion). A string scan cannot do this — it would match the detector's own docstring, and it cannot tell `n >= 50` from `n >= 50 and roi > 2*se`. **THE DIRECTION DECIDES WHETHER A COUNT IS WRONG.** The first run reported 8 COUNT_ONLY sites and **7 of them assigned `unvalidated`** — that is the gate WORKING, since refusing to claim on a small n is exactly what a sample floor is for. So the buckets now split PROMOTING from WITHHOLDING, and a count-only condition is a finding only when it GRANTS a settled label. **After B317 and B318: `COUNT_ONLY = 0`** — nothing in the pipeline grants a settled label on a count alone. Remaining exposure is **`NO_DISPERSION = 21`**, promotions on a rate with no uncertainty term, led by `hit_rate >= 55 & n >= 50 -> VALIDATED` in 6 signal-registry writers. **Measured on `signal_registry` (1,638 rows, 79 VALIDATED): 60 of 79 have no `baseline_pct` stored at all, 76 of 79 have no `price_breakeven_pct`, and the ONE that can be compared to its price is inside 2SE — ZERO of 79 VALIDATED signals beat the price.** NOT changed, deliberately: two readers (`ensemble_scorer:1516/1640`, `:3570`) treat `VALIDATED` and `DISCOVERY` identically, so re-tiering would be cosmetic there, while `recommended_weight` is the column with 12 writers and no live reader. **Three classifier repairs, each self-tested with the real case that forced it:** `fade_hr`/`hr_rel`/`disc_pp` now read as measures (they were being called count-only); only a SUBSCRIPT KEY is a term, so a signal NAME containing "total" no longer reads as a row count; and `confirmed` was dropped from the label words because in this repo it names a factual roster state (`lineup_state`, a confirmed goalie), and a detector that cries wolf on the intentional case stops being read. Wired into `daily_card.yml` as a `--detector` step beside `run_guard_tests.py`. **ALSO FOUND, NOT FIXED:** `ensemble_scorer:3570` grants a chip "credible" on `chip.n >= 15` ALONE, which prevents a pick being demoted to COVERAGE — a count promoting a shipped pick. The 11-06 comment there already measured the tightening at **16 of 43 NCAAB picks demoted** and filed it as **R182** rather than ship a 37% slate cut. That remains the right call; it is a product decision. |
| **B320** | **FIXED 2026-12-07 — 170 rows deleted, snapshotted first** | **ncaab_game_results counted non-D-I EXHIBITIONS as real games, and a page built off it told Andy Coppin St. were 1-8 when they are 0-8.** Andy, on the snapshot page: "Why are you giving me fucked up data... I am making decisions based on this information." He was right. The known mascot-resolution defect ([[feedback_ncaab_game_results_holds_fabricated_fixtures]], cleanup open since 09-30) left D-II/D-III/NAIA opponents in the results table with names resolved off ESPN's MASCOT field — "Cheyney (PA) Wolves", "Averett Cougars", seven Penn State branch campuses. **WHAT IT PUBLISHED:** Coppin St. 1-8 (their only win a Division II game) and a home scoring average of 90.0 built *entirely* from that one exhibition, on a team that had played no real home game; William & Mary 6-3 not 5-3; NC Central 2-7 not 0-7; Incarnate Word 1-8 not 0-8; plus Mercyhurst, Fairleigh Dickinson, Lafayette, New Orleans, Penn, Texas A&M Corpus Christi. Andy's own card then repeated "Coppin is 1-8" back from the page. **THE FILTER IS NOT "DROP EVERY LINE-LESS GAME":** 398 of 1,854 rows have no stored close_spread and most are real D-I fixtures (Coppin @ Virginia Tech, Ole Miss v Alcorn St.) — dropping those is a second error in the other direction. **AND THE FIRST SAFE-SET TEST WAS WRONG TOO:** "appears in >=1 LINED game" flagged 743 rows including **461 in 2024-25**, where SIUE, Little Rock, Loyola Chicago, FIU and Boston University look non-D-I only because that season has almost no stored lines. Deleting on it would have destroyed real history. **WHAT ACTUALLY DISCRIMINATES:** zero teams that have ever had a posted line end in a mascot word, so mascot-suffix AND never-lined is decisive regardless of appearance count. The first pass used "unlined AND appears <=2x" and missed **Cheyney (PA) Wolves at 4x**; the mascot test caught the remainder (Virginia Lynchburg Dragons 7x, Cheyney 4x, Dallas Christian, Ecclesia, Fisk, Bethesda Flames). **DELETED 146 + 24 = 170 rows**, all 2026-27; 2024-25 and 2025-26 returned **0** mascot rows, so the cleanup is complete. Full-row snapshots written to `mlb_pipeline/_exh_deleted_snapshot_*.json` BEFORE each delete, and an assert that the snapshot captured all 146 **stopped the first attempt** when a server-side `or=()` filter on game_ids containing `&`, spaces and apostrophes returned only 12 rows. In the table now: Coppin St. 0-8, William & Mary 5-3, Mercyhurst 3-6, zero 2026-27 teams never-lined. `build_game_snapshot_page.di_teams` keeps the read-time guard with a self-test that fails if an exhibition ever counts again. |
| **B321** | **SHIPPED 2026-12-07** | **The game-by-game snapshot page, generated and independently verified.** Andy asked for the 12-05 page rebuilt for a new slate, so it is a committed generator rather than hand-written HTML: every number on it is a bet input, so rule 1 applies to all of them and re-running it IS the verification. `build_game_snapshot_page.py` (30 self-tests) reads ncaab_game_context for the slate, **rebuilds every record and venue split from final scores** (the stored `home_record`/`*_season_ats_*` columns are written by team_form_enriched_at, +1 day past game_date on 86.5% of rows, so they contain the game being described — B299), joins line_history per book through write_context_spread_juice's own resolver including the neutral-site flip, and prices the engine's own record from receipts. **FOUR DEFECTS CAUGHT IN BUILD:** multi-season records (Iowa read 45 home games before a season filter); line_history silently truncated at PostgREST's 1,000-row cap so best numbers came off a slice (now 3,003 rows, 14 of 14 games joined); the GAME tier displayed instead of the PICK tier, advertising LIGHT_LEAN on a pick `_total_cap` had capped to COVERAGE; and the signal box agreeing on DIRECTION at any gap while the stat table needed 3.0, which printed "both surviving factors point at William & Mary" on a rebounding gap of **0.3** — a hand card read off the page then filed that game as a two-factor play. Both gaps now print and 6 of 14 games carry "Read this as one factor, not two". **`verify_game_snapshot_page.py` is an INDEPENDENT checker** — it parses the published HTML and re-derives every number with its own code, importing nothing from the generator: **678/678 assertions pass**, the cover formula agrees with the stored `spread_result` column on **1,452 of 1,452** games, the two D-I definitions agree on all 28 teams, and zero duplicate fixtures exist. It also found that market numbers go stale in **minutes** (six mismatches 29 min after a build: Indiana ML 102→105, Oklahoma spread 25.5→24.5), so every market line now carries its capture age and says RECHECK BEFORE BETTING past 60 minutes. |
| **B322** | **SUSPENDED 2026-12-07** | **NBA removed from the Sweat Card on measurement.** Andy: "NBA has been terrible on sweat card lately." Measured at the prices we got, surface=sweat_card: MLB +1.64% (n$=507) · NHL +4.36% (28) · NFL -5.00% (38) · NCAAF -9.52% (97) · **NBA -13.91% (69), -9.60u** · NCAAB -30.82% (36). All-time NBA does NOT clear its own 2SE (±22.55%), so that alone is a losing cell and not a proven one — **what decides it is the recent window: the last 14 dated slates (11-22..12-06) ran 12-25, 32.4%, -39.35% on n$=37, where 2SE is ~±32%, so the run clears.** Inside NBA: dotd 0-5 (-100%), prop 6-10 (-30.3%), potd 8-9 (-12.3%), ml 8-8 (-11.1%); only rl (6-4) and total (4-1) positive on n=10 and n=5. `_SWEAT_CARD_EXCLUDED` is now `('MLB','UFC','NBA')` with the full table and the restore condition in the comment. Tonight's NBA Under 208.5 receipt was VOIDED. **One asymmetry documented on purpose:** NCAAB is worse (-30.82%) and is NOT suspended, because Andy curates it by hand — leaving that undocumented is how a gate becomes folklore. **Also this slate:** POTD moved from NHL Tampa Bay ML -155 to **Indiana +1.5 @ -105** (the one genuine both-factors-on-the-dog play of 14 games), in `daily_best_bet_history` AND in `jerry_cache.best_bet_2026-12-07` — the cache is what the app reads and the first patch answered **409** because `game_id` mirrors the cache key, so the change was invisible until retried without it. Indiana added to the Sweat Card and to The Sharp (3 items, inside the 3-5 band). |
| **B324** | **SHIPPED 2026-12-12** | **`ufc_fighter_history` extended from 783 to 2,748 fighters off ESPN, and the sweep's own name-collision defect found and repaired.** ufcstats.com is behind a JavaScript proof-of-work challenge on every content path (2,974-byte interstitial, inline SHA-256 round constants; only /robots.txt is served), so the source is ESPN's core API — same call as OddsCrowd, the challenge is not to be solved. `ufc_build_history_espn.py` walked 860 events over 2005-2026 (plus 55 events over 1994-2004, +859 rows, 440 fights): 8,625 fights, **9,660 rows inserted**, 6,853 correctly deduped, table 7,401 → 17,813 rows. Every fighter now has >=1 prior fight (median 4, mean 6.4, 1,295 at 5+, 619 at 10+). **THE DEFECT IT SHIPPED WITH:** `load_url_index` refused ambiguous names but built its name→url map from `ufc_fighter_stats` alone, which holds at most one row per `fighter_name` — so the guard printed `0 ambiguous, refused` over 4,466 rows and **could never have fired**. `bruno silva` is two fighters (flyweight 294aa73dbf37d281, middleweight 12ebd7d157e91701), stats carries only the middleweight, and 12 of the flyweight's bouts were written under the middleweight's url, corrupting BOTH as-of timelines because `rates_before` SUMS over prior fights. The index now unions stats with history (which does hold both) and prints each refusal by name. **TWO THINGS HID IT:** my verification used `FLY in row['fighter_url']`, and a substring check reads ufcstats' `www.` and bare-host spellings as one fighter — which is how a repair that wrote the bare form looked correct while splitting the timeline into two keys (comparison is now on the extracted ID); and `audit_history_duplicates.py` reported `OK: no fighter holds the same fight twice` with SIXTEEN duplicates present, because keyed on url a mis-attributed row duplicates nothing. The detector now runs a second pass keyed on `fighter_name`, compares ALL pairs inside the window rather than consecutive ones, and lists names shared by two fighter ids. **DUP WINDOW 1 → 2 DAYS:** ESPN stamps UTC against ufcstats' local card date and the drift is not always under a day — UFC Fight Night Smith vs. Clark is 2020-11-28 on ufcstats and 2020-11-30 on ESPN, which let Sumudaerji/Gordon and Maness/Sanders in twice. **REPAIRED:** 16 mis-attributed + 2 drift rows deleted (full-row backups written first), 8 rows repointed, both Silva timelines verified disjoint and correct, detector clean on both passes at +/-2d. Also added `MIN_MINUTES_FOR_RATE = 5.0` to `rates_before` after measuring absurd per-minute rates concentrated entirely below one round of denominator (max sapm 45.00 at <5 min vs 12.82 at 5-15 min): absurd 8 → 0, veterans bit-identical. Commits `142c1f83`, `1cd42054`, `f3694683`. **NOT AN ACCURACY WIN, AND DO NOT EXPECT ONE:** all 331 carded fighters already had history, so no live pick changes — this is forward coverage for debutants and returnees. The serve-path AUC loss measured on 12-12 sat in the DEEPEST-history stratum (-0.093), not the thin one, so extending coverage is not predicted to close it. |
| **B325** | OPEN | **Four known gaps left by the ESPN history sweep, measured and bounded — none of them silent.** (1) **359 fights unattributable** because the fighter is absent from `ufc_fighter_stats` entirely (Douglas Evans, Tiequan Zhang, John-Olav Einemo, Phil de Fries, Bradley Scott …). The name→url index can only resolve fighters that table already knows, and ufcstats is behind the PoW challenge, so there is no source for a new fighter URL. This is the coverage ceiling, not a bug. (2) **273 new rows carry a NULL `opponent_url`** (2.6%), which drops dedupe to a normalised-name comparison for those rows. No duplicates currently result — detector is clean — but a future sweep has a weaker key on them. (3) **4 fighters still carry an absurd `td_avg`** (kurtis campbell 12.8, justin gonzales 14.0, mario piazzon 17.5, davi bittencourt 14.2) against a UFC-leader scale of ~5-6 per 15 min. All have 1-3 prior fights: the 5-minute floor bounds `slpm`/`sapm` (max now 11.67/15.67) but `td_avg` is per-15-minutes, so a 5-minute denominator still extrapolates 3x. **Do not tune the floor on this list** — pick a threshold from a forward test, not from the tail it produces. (4) **ESPN `fight_date` can sit 1-2 days after the local card date** on rows with no ufcstats counterpart to reconcile against. It cannot reorder a career, but it moves the `rates_before(date)` boundary, so a fight can fall outside 'prior' for a bout scored the following day. **Also: `bruno silva` can no longer be auto-extended** — the name is refused by design, so both Silvas need an ID-keyed source or manual handling on any future run. VERIFY: `python mlb_pipeline/audit_history_duplicates.py` (exit 1 = finding; lists shared names) and the unresolved tail of `mlb_pipeline/_hist_main.out`. |
| **B326** | **FIXED 2026-12-12** | **Two defects in the per-minute as-of rates, found while verifying the history extension — both in `rates_before`, not in the data.** (1) **AN ABSENT STAT WAS READ AS A ZERO.** `mins` summed every prior fight's length while the strike sums skipped fights with no record, so a fight with no strike data diluted `slpm`/`sapm` by its full length. 412 fights of 2+ minutes carry no usable strike record across **267 fighters**; median affected fighter had 15.5% of career minutes contributing denominator and nothing else, 110 fighters over 25% — Arlovski 157 of 451 min (35%), Guida 187/488 (38%), Ariane da Silva 158/160 (98%, reading `slpm` ~0.06). Each rate now has its own denominator. **Absence has two forms and `is None` catches one:** ESPN serves a statistics object of all `0.0` rather than omitting it — Alexa Grasso vs Felice Herrig went the full 15 minutes with `sigStrikesLanded 0.0` AND `sigStrikesAttempted 0.0`. Zero landed is real; zero ATTEMPTED over 2+ min is impossible. **This killed the backfill I was about to recommend** on the strength of '274 of 412 are genuine UFC events ESPN covers' — re-reading them writes zeros over zeros. Strikes and takedowns get different rules (0 takedown attempts over a long fight is ordinary); the 94 long fights with 0 landed against POSITIVE attempted are real and kept. Gated at the writer too (`zeroed_strikes` counter) so other readers of the table do not inherit the zero. (2) **THE OPPONENT JOIN WAS KEYED ON AN EXACT DATE.** The mirror row supplies `o_sl`/`o_sa`, i.e. `sapm` and `str_def`. Exact-date matching found it on **84.7%** of 18,544 rows; ±2 days finds **96.7%**, recovering 2,213 joins of which **2,209 are off by exactly one day** (ESPN UTC vs local card date — the same drift that caused the duplicates). Jones had an opponent record for 50.3% of his minutes, Guida 35.9%, which is why `sapm` read implausibly low on fighters whose own data was complete. Candidates ranked by **mutuality before date distance**, because UFC 1-23 were single-night tournaments and the nearest row need not be the right fight. Keyed on fighter ID so www/bare hosts stop missing each other. **EFFECT:** opponent coverage p10 45.3% → 86.6%, fighters under 50% coverage 327 → 89. **Median `slpm` change across 2,974 fighters is 0.00%** — this corrects a tail, not the population; 113 fighters moved >5%, and fighters whose minutes were entirely unrecorded now fall back to the declared default instead of a fabricated 0.06. Cross-checks against known profiles: Holloway `slpm` 6.92, Khabib `sapm` 1.76 / `td_avg` 5.45, Jones `sapm` 2.24, Pereira 5.01. Verified by unit test (6 writer + 5 reader cases) because the checkpoint holds 9,548 competitions and `--dry-run` walks 48 events processing 0 fights. Commits `08512522`, `bb4f31e7`. |
| **B327** | OPEN | **A price that ENDS a pick label is read as a line.** `_TRAILING_LINE_RE` in `public_receipt.py` matches any signed number at the end of `pick_label`, and `_LINE_SANITY_MAX` is 400, so `'Houston Astros ML -150'` recovers `pick_line = -150`. Pre-existing and NOT introduced by the 12-13 signed-anchor fix, which caps magnitude at two digits and rejects both `-150` and `+130` (asserted on the regex directly in `test_receipt_line_guard.py`). Only reachable on a self-contradictory row whose label says ML while its `bet_market` says a line-bearing market, so no row is known to carry it today — recorded rather than silently "fixed", because narrowing the trailing anchor is the kind of change that drops a case nobody pinned. VERIFY: `python mlb_pipeline/test_receipt_line_guard.py`, then grep `public_receipts` for `market in ('spread','rl','total') AND abs(pick_line) >= 100`. |
| **B328** | OPEN | **19 graded POTD rows carry no price, so the POTD ROI is partly an assumption.** Measured 2026-12-13 on `daily_best_bet_history` inside the 120-day window: 19 rows with `result` in (Win, Loss) have `odds_american` NULL (2026-08-31, 09-01, 09-04, 09-14, 09-15, 09-18, 09-22, 09-25 …). `compute_surface_records.pick_potd` falls back to -110 for those, which its own docstring declares — so the W/L record (103-86-4) is exact and only `units_net`/`roi_pct` are affected. Most POTDs are spreads and totals priced near -110, so the fallback is reasonable, but it is an assumption on ~20% of the window and should not be reported as a measured ROI. **Do not backfill these from a current book price** — a post-hoc price is a fabricated one; recover from `line_history` at the pick's own timestamp or leave the fallback and say so. |
| **B329** | OPEN | **10 POTD rows carry a NULL sport.** 2026-08-15/17/18/19, 09-28, 10-02, 10-09, 10-19 and two more. Harmless to the Receipts calendar since 11-03 made it sport-blind (and the 12-13 fix widened it to all history), but the tapped-day detail panel names each day's sport and renders nothing for these, and any per-sport POTD split silently drops them — `pick_potd` defaults them to **MLB**, which is a guess that lands in `surface_records` as if measured. Recoverable from `game`/`lean` text or the matching `jerry_cache.best_bet_<date>` blob. |
| **B330** | FIXED | **Concurrent pipelines exhausted the DB connection pool and took the APP down with them.** 2026-12-13 ~05:05-05:25 UTC: PostgREST stopped answering new clients for 15+ minutes while the gateway stayed healthy — same host, same second, `auth/v1/health` 110ms vs `/rest/v1/...` timing out at 30s, 45s and 150s, TCP connect 60ms throughout. **Reproduced with the app's own anon key, not just the service key**, so a user opening the app got nothing. Five workflows were in flight; Nightly Cross-Sport, NFL Pipeline Weekly and MLB Pipeline Daily had each been running 25-30 minutes. Not caused by that day's commits — all three were at head `0800cd1c`, which predates them. Recovered on its own (323ms). **No concurrency limit exists across the 31 workflows**: nothing staggers the crons or caps simultaneous jobs, so this recurs whenever three heavy pipelines overlap. Options: a `concurrency:` group shared across the heavy pipelines, stagger the cron minutes, or pool-size/pgbouncer work on the Supabase side. Measure first — capture `pg_stat_activity` during an overlap before picking. **FIXED 2026-12-13 (app layer live; SQL probe needs applying).** Measured first, as this entry demanded, from 523 paired `workflow_heartbeat` start/end events over 12.4 days — true in-job time, so concurrency-queue time is excluded: **3+ heavy jobs active 245 min (1.37% of minutes), 4+ for 27 min, max 5**, and the top sets were `daily_card+mlb_pipeline+nightly_cross_sport` (80 min), `nba+nfl+nhl` (32 min) and `mlb_pipeline+nfl_pipeline+nightly_cross_sport` (27 min) — the outage trio, confirmed. An earlier pass off the Actions API read 3.09% and was DISCARDED: `run_started_at == created_at` on all 500 runs, so those intervals counted concurrency-queue time as activity (it also made `daily_card` look like it overlapped itself). Fix is three layers: (1) `.github/scripts/db_slot.sh` + `db_slot_probe.py` cap the 10 heavy workflows at **2 concurrent**, gate inserted as step 1 after checkout in each, 12 unit cases in `_test_db_slot.py` incl. "exactly 2 of 3 proceed", **fail-open on every path** (verified live: proceeds, waits-with-jitter, honours the deadline, never exits nonzero); (2) `app/lib/sbClient.ts` — ONE resilient client replacing nine `createClient` calls, with a 12s timeout, 2 retries on GET/HEAD only (never on writes — a retried write is a duplicate receipt) and last-known-good capped at **30 min**, proven type-neutral (identical 1865-error set, per-file counts and message multisets); (3) `supabase/migrations/20261213a_pool_snapshot.sql`, aggregates-only and service_role-only, so the next event is measured not inferred. **NOT a shared GitHub `concurrency:` group** — GitHub keeps one pending run per group and cancels the previously-pending one, so a third queued run would silently drop a slate build. **Cron staggering was rejected too**: the minutes are already staggered and this repo's own comments record a `7 5` cron landing 08:30-11:00 UTC, so lateness decouples the cron minute from the execution minute. Remaining: apply the migration, then capture `pool_snapshot()` during an overlap to confirm the cap of 2 is low enough. |
| **B331** | OPEN | **The factor doc's venue-split total "projection" carries no game-level information, and PACE is the missing term.** The sentence at `build_game_snapshot_page.py:1036` reads "Put together that points at 152 against a line of 147.5 - 4 over". Backtested walk-forward over all of 2026-27 (1,376 projections, 1,310 graded; `build_forms` bounds on `d < before`, so replaying leaks nothing): **bias +1.98 pts high (t=+4.00), MAE 14.5 against the CLOSING LINE's 12.9 on the same games** - it is 1.6 points worse than the number printed beside it. The engine's own `projected_total` is MAE 13.9 and biased -4.5 LOW, so the two disagree in opposite directions. Betting its disagreement: **50.61% at |gap|>=4 (n=814)** vs 52.38% break-even, and **43.90% (n=164, z=-2.17) on the subset with a venue sample >3** - more games made it WORSE, which kills the "needs more sample" defence. **Not an OVER-tilt artifact:** overs ran 49.54% (n=1,310) and the lift over blindly backing the same side is **+0.39pp** when it says OVER, **+0.57pp** when UNDER; removing the +1.98 bias leaves |gap|>=4 at 51.76%. ~40 buckets tested, Bonferroni needs |z|>~3.0, and the only |z|>2 results are NEGATIVE (December 46.53%, n=505, z=-2.63; true home/away 49.17%, n=1,080, z=-2.11). **The constructive lead: combined tempo correlates +0.394 with the ACTUAL total and -0.145 with this formula's error** - it averages raw points-for/against and never sees matchup pace. Fastest tempo quartile 54.49% (n=323) vs slowest 47.06% (n=323). Next: build a pace-adjusted total (possessions x efficiency) and test it the same way before it goes anywhere near a card. Narrative already reworded to state its own record; the number is kept because the splits describe the teams honestly. |
| **B332** | OPEN | **A corrupt NCAAF/NFL line can be internally consistent, so no sanity check catches it - and it inflates `sweat_score` to the top of the board.** 2026-12-13 CHI @ MIA: `open_spread -5.5` -> `close_spread -16.5` (an 11-pt move), `close_away_ml -1760` / `close_home_ml +950` (~94.6% implied), `price_books_n = 0` (no book priced it), while `projected_spread` says CHI -3.82 and `v4_spread` says +3.29 - a 13-to-20 point disagreement. Because the ML and the spread came from the same bad source they AGREE with each other, so a cross-field consistency check passes. **`sweat_score` came out 80, the highest on the slate**, driven by the fake edge, and it reached the record on two surfaces: `public_receipts` id 5552478 `game_read` "CHI -16.5" and a `fade` row "MIA +16.5". A 16.5-pt NFL ROAD favourite is near-record and should be impossible. Wanted: a plausibility gate on |spread| by sport (NFL ~ >14 needs >=1 book agreeing), and `price_books_n == 0` should suppress a row from scoring at all rather than let it top the board. Do NOT just clamp the value - find which source wrote it. |
| **B333** | FIXED 2026-12-13 | **An unordered, row-capped scan emptied the RECENT windows of every external-source record and left the lifetime ones looking fine.** Andy: *"the external recrods on nfl game reads are dipalying incorretcly the record should be pretty vast and i see some that are small samples."* He was right and it was not the display. `compute_external_source_records.py` fetched with `for off in range(0, 20000, 1000)` and **no `order=`**: 27,135 graded rows exist, so **7,135 (26%) were never read**, and PostgREST paging without ORDER BY came back in insert order, which tracks `game_date` — so the rows dropped were the NEWEST. Measured 12-13: the scan saw `game_date` 2026-07-21..2026-12-12 overall but NFL only **2026-09-04..2026-11-29**, so the last two NFL weeks were invisible. The truncation boundary (~11-11) landed just before the **30-day** window (>= 11-13) — and 30d is exactly what the game-read chips read (`GameDetailV2.tsx:427` `.eq('window_days', 30)`). NFL 30d deduped: **true 410, stored 29-85** (scoresandodds 134 vs 3, covers 57 vs 9, dimers 54 vs 2). Lifetime looked sane (scoresandodds 454 true vs 443 stored) because it is dominated by older rows that DID get read — which is why this hid for so long: it only empties the windows that are on screen. Undefined order also meant the dropped slice **varied between runs** — two runs on identical data gave NFL 30d totals of 29 and ~85. Fix: page to exhaustion with `order=id.asc`, raise on a failed page instead of silently rolling up a partial read, and push `sport_filter` into the query (it was applied after the fetch, so `--sport NFL` spent its whole budget on 20,000 mixed rows). Verified: NFL 30d now 473 graded across sources (scoresandodds 161, covers 74, action 67, dimers 55, sbr 51, pickdawgz 45); all-sport rollup went **395 -> 527 rows**, i.e. 132 source×sport×surface×window combos had NO row at all before. 30d now NCAAB 2,996 / NBA 1,415 / NHL 1,399 / NCAAF 877 / NFL 473. |
| **B334** | MEASURED 2026-12-13, low priority | **The track-record dedup counts a handicapper who CHANGED sides twice — but the sides are SNAPSHOTS of a moving number, and the hit-rate impact is under 1pp.** `compute_external_source_records.py` dedups on `(source, sport, surface, game_id, pick_side)` — `pick_side` is in the key, so a source that posted HOME then flipped to AWAY contributes BOTH rows as separate graded picks. Measured on NFL 30d after the B333 fix: **473 stored vs 410** when deduped to one latest pull per `(game_id, source, surface)` — 63 surplus rows, ~15%. The display layer already settled this question the other way: `GameDetailV2.tsx` HandicappersRow keeps only the newest pull per `(source, surface)` (comment dated 2026-09-27, Andy: *"'The Book' is listed on both BAL and DAL for the moneyline"*), because *"a handicapper has one live opinion per market, and it is their latest one."* The rollup should use that same rule or the chip and its record disagree about what one pick is. Note this inflates n, the opposite of what B333 did — so it was invisible underneath it. Decide deliberately: grading a flip as two picks is defensible if you want to score every published opinion, but then the panel is wrong, not this. **MEASURED 2026-12-13, full table.** Dedup WITH `pick_side` = 26,391 rows, WITHOUT = 24,465 — **1,926 surplus**, i.e. 7.3% not 15%. Every one is a single `(source, sport, surface, game_id)` group holding 2+ distinct `pick_side` values, and **1,917 of 1,926 carry exactly one W and one L** — a guaranteed 50% contribution. By sport: MLB 661, NCAAF 508, NFL 325, NBA 145, NCAAB 145, NHL 142. By source: oddscrowd 877, scoresandodds 608, covers 177, action 138, cbs 49, betfirm 39, pickswise 17, dimers 16, sbr 5. **1,905 of 1,926 have a distinct `pulled_at` on every row**, so these are not two opinions — they are repeated samples of one moving quantity (see B339). **The fix is `pulled_at`-latest, not dropping `pick_side`:** the current rule is first-seen-wins, which keeps an arbitrary EARLY capture. Impact on what is displayed is small — recomputing every 30d record as one-latest-capture-per-game moves hit rates by **under 1pp almost everywhere** (NBA: cbs 49.4->49.3, scoresandodds 46.8->46.5, dimers 58.3->57.6; NCAAB: dimers 78.1->78.2, scoresandodds 53.2->53.2). The visible exceptions are all small-n NFL (covers 53.4->58.9 on 73 picks, oddscrowd 50.0->66.7 on 8). So this corrects **n**, which gates display at n>=30, rather than fixing a wrong number on screen — do it, but it is not what Andy was seeing. |
| **B335** | OPEN | **A stale comment says a column does not exist when it does, and the code still works around it.** `app/index.tsx:~10883` carries a 2026-09-19 note — *"dropped `n_graded` too — it does not exist either"* — and derives `n_graded` as `n_wins + n_losses + n_pushes`. `external_source_track_record` **does** have an `n_graded` column today (confirmed 2026-12-13: columns are `computed_at, hit_rate, id, n_graded, n_losses, n_picks, n_pushes, n_wins, roi, source, sport, surface, window_days`), and `compute_external_source_records.py` writes it. Low severity — the derived value equals the stored one — but check whether the stored column is populated, then either read it or delete the comment, because the next reader will trust it. |
| **B336** | FIXED 2026-12-13 | **Nothing stopped an engine `game_read` receipt landing on a game the owner had declared himself.** Andy: *"make sure game reads match"*, then *"fix b336 so i dont have to void these every day."* On 12-13 his 9 declared plays had 11 engine `game_read` receipts on the same games: **opposite side** — TEN +9.5 vs "DET -9.5" (5552479), McNeese -3.5 vs "Loyola Marymount +2.5" (5552492); **stale line** — USC +6.5 vs +4.5/+5.5, Abilene Christian +11.5 vs +12.5, CAR -6 vs -5.5; **different market** — Texas St. ML, Under 131.5, Under 145.5, CLE ML, KC ML. All 11 voided by hand (all ungraded, no history rewritten). Writer is `backfill_public_receipts.backfill_jerry_reads` (`source_table='jerry_reads'`, `capture_mode='reconstructed'`). Fix: `_owner_claimed_games(sport)` collects every `game_id` with a `surface='sweat_card'` receipt whose `audit->>declared_by = 'Andy'`, and the loop skips those games, reporting `skipped_owner=N`. Pages to exhaustion in id order (a capped scan is what hid B333) and FAILS OPEN — a failed read logs a warning and gates nothing, because a missing gate costs a manual void whereas a throwing gate would stop the whole receipt backfill for every sport. **Gated per GAME, not per (game, market).** The first cut keyed on market so a total read would survive a side bet — Andy's own voids ruled that out: 4 of the 11 were MONEYLINE reads on games he bet the SPREAD and 2 were TOTALS. Per-market was also broken on arrival, because football names the spread market `rl` in `jerry_reads` and `spread` in `public_receipts`, so the pair never matched — NFL skipped 0 of 4 while NCAAB skipped 9. Per-game needs no market vocabulary at all. Verified: all 9 of his 12-13 games are in the claimed set, and the 9 `jerry_reads` rows on them (incl. "DET -9.5", "CLE ML", "Under 145.5") are the ones now skipped. Dry run NFL `skipped_owner=4`, NCAAB `skipped_owner=34` (his games across prior days too). |
| **B337** | FIXED 2026-12-13 | **`yesterday_recap` is a THIRD frozen copy of the night's grades, and nothing ever re-resolved it.** Andy: *"grade murray state play yesterday recap in sweat card."* Murray St. -3.5 (12-12) was graded WIN in `public_receipts` (5552407/5552408, Murray St. 83 Santa Clara 65) **and** in `sweat_card_2026-12-12` itself (9-3, resolved 12) — but `sweat_card_2026-12-13.yesterday_recap`, a snapshot copied at build time, still read `Murray St. -3.5 -> "Pending"` with `top_8_summary` 8-3 / pending 1 / resolved 11. So the home screen showed 8-3 for a 9-3 night and the play he won read as ungraded. `refresh_card_grades.py` already existed for exactly this class but only ever touched `_GRADED_LISTS` (`top_8`, `football_picks`, `unified_top_picks`) on each row — never the next day's recap — so **any play that settles after the following card is built lands here, which recurs daily.** Fix: `refresh_recap()` resolves the recap against **date-1's** lookup (not the row's own), recomputes `top_8_summary`, and runs BEFORE every early `continue` — today's card is all-Pending pre-tip, which would otherwise skip it. Two shape traps had to be handled: recap entries carry **no `sport`** and `potd`/`dawg` name the play `pick` instead of `label`, while `resolve_pick` keys on `(sport, label)` — so Murray St. could never resolve despite its key `('NCAAB', 'murray st. -3.5')` sitting in `side_look`. The sport is now derived from `side_look` itself and **ambiguous labels are skipped, never guessed** (one label under two sports means we cannot know which game settled it). Recap-only writes verify by an independent GET on the recap labels, since a 204 has no body and a trigger can echo the pre-write row. Verified: recap reads 9-3 resolved 12 with Murray St. = Win, matching the receipts' 9W-3L. |
| **B338** | FIXED 2026-12-13 | **One played game was stored as THREE rows, because the guard against a duplicate refuses rather than resolves — and refusing falls through to the insert.** Andy: *"yes dig into that duplicate result rows."* Murray St. 83 / Santa Clara 65 (neutral site, 12-12) held three rows in `ncaab_game_results`: ours 12-12 `Murray St. @ Santa Clara` cs 3.5, a stray 12-13 twin of the same orientation, and ESPN's 12-12 `Santa Clara @ Murray St.` carrying `close_spread` NULL. The two orientations disagree on `home_win` for the same game (True vs False), which is the part that could grade a side backwards. `remap_onto_swapped_fixture` in `resolve_ncaab_results.py` exists to prevent exactly the third row — at a neutral site there is no home team, so ESPN and the odds feed pick opposite ones, neither composed `game_id` matches, and the game takes the INSERT path. It refuses when >1 stored row claims the fixture, which is right in principle, **but refusing here is not neutral: the game then gets inserted, which is the duplicate it was built to stop.** The tie was manufactured by the stray twin: **the odds pull filed the same fixture on two consecutive slate dates**, each with its own self-consistent `game_id` (`ncaab_20261212_...` and `ncaab_20261213_...`), and the +-1 day match window then hits both. (Correction to the first write-up of this entry: the twin is NOT the `game_id` date-drift class. That drift is real and separately measured — **+1 day on 244 of 1,963 rows**, a UTC rollover on a late tip, never -1 — but all 7 rows in these 3 fixtures have `game_id` date == `game_date`. Same ambiguity, different cause, and the fix covers both.) Fix: when >1 candidate, narrow by an **exact `game_date` match** — ESPN's date is the ET one, the date `grade_public_receipts` shares with context (the R166 note in the same file) — and break the tie only if that leaves exactly one. Two candidates on the exact date, or none on it, **still refuse**. Scope, measured since 2026-10-01: **11 pairs** of same-team-pair rows within +-1 day; **4 double-counted in straight-up records**, 6 had exactly one row scored, 2 put a score on a row with no line. Memphis/Iowa St. is counted twice off one 76-80 final **at two different closing spreads (-13.5 and -15.5)**. Only 1 of the 11 is orientation-flipped, so this is a small-volume integrity defect, not a widespread mis-grading — and the grader Andy reads (`refresh_card_grades.py`) settles sides from `public_receipts`, never from `ncaab_game_results`, so no card grade was wrong. Pinned by `test_ncaab_orientation_tie_break.py` (5 cases incl. both refusal guards and score-by-name). **Cleaned up 2026-12-13, with Andy's approval:** 3 fixtures held >1 scored row (not 4 — the first count double-counted the Murray triple as two overlapping pairs, and Incarnate Word/Hawaii has only ONE scored row so it was never double-counting). The keeper is the row on the date `ncaab_game_context` holds, because that date is what `grade_public_receipts` bridges a receipt to its result on; `ncaab_game_context.game_id` is an **md5**, not the composed id, so nothing holds a reference to the composed ids (verified: 0 rows in `public_receipts`, `external_picks`, `jerry_reads`). **4 rows deleted**, verified gone by independent GET, keepers intact, remaining double-counted fixtures **0**, 1,963 -> 1,959 rows. Backup: `%TEMP%\ncaab_dup_rows_deleted_2026-12-13.json`. The resolver then re-ran clean — Murray St. now REMAPS onto the single lined row (`existing rows matched 107/107, inserted 0`) instead of inserting a third, so the loop is closed. **Still open:** the stray-twin writer (`ncaab_odds_pull.py` filing one fixture on two slate dates) is upstream of this guard, and the surviving Memphis/Iowa St. row disagrees with context on the line — see B340. |
| **B339** | FIXED 2026-12-13 | **Two of the biggest "handicappers" in the externals panel are not handicappers — they are public money-flow snapshots, and each capture is counted as a separate graded pick.** Found while auditing B334. `external_picks` rows from `scoresandodds` and `oddscrowd` carry `raw_text` like *"ScoresAndOdds ML: AWAY money 62%/bets 67% · HOME money 38%/bets 33%"* and a `confidence` of *"money 62% / bets 67% (div -5pp)"* — the "pick" is **whichever side holds the money majority at the moment of the pull**. That majority moves, so the pick flips: Cavaliers/Magic 10-13 was pulled 07:02Z with AWAY at 62% money (graded L) and again 12:04Z with HOME at 56% (graded W). Same game, same source, one W and one L. This is the mechanism behind B334's 1,926 both-sides groups, and these two sources are **1,485 of them (oddscrowd 877, scoresandodds 608)**. Consequences, in order of severity: (1) **it is mislabelled** — `scoresandodds` is the single largest "source" in every sport (NBA 30d 215-244, NCAAB 573-505) and renders in `HandicappersRow` with a win-loss record, but it is the same ScoresAndOdds money feed CLAUDE.md already documents as the money-flow source, so the panel presents public money as an expert opinion. **`oddscrowd` does NOT display here** — `GameDetailV2.tsx:3732` filters it out of the handicappers row entirely — so of the 1,485 snapshot groups only scoresandodds' **608** reach the screen; that filter is also the precedent for what to do with scoresandodds. Note the row ALREADY keeps only the newest pull per `(source, surface)` (`:3756`), so the **chip shows the latest capture while the record beside it counts every capture** — the two disagree about what one pick is, which is B334; (2) **repeated sampling inflates n**, and n gates whether a rate is published at all (n>=30); (3) a flipping majority contributes **forced W/L pairs that pull every such record toward 50%** — consistent with scoresandodds sitting at 46.8% (NBA) and 49.4% (NFL). Note the *rate* is roughly right even so (B334 measured <1pp), so this is a labelling and sample-size defect, not a wrong percentage. Decide: either collapse to the **last pre-tip capture** per `(source, sport, surface, game_id)` and keep it as a public-money line, or move these two out of the handicapper surface entirely and render them as flow. They should not be ranked against cbs/dimers/covers as if they were picks. **FIXED 2026-12-13** — Andy: *"move scoresandodds out of handicappers."* `app/lib/sourcePersona.ts` already grouped `oddscrowd / fadereport / cleatz / scoresandodds` under a "Public-money split sources" comment describing itself as *"a safety net if a raw source string slips into a handicapper surface by accident"* — the classification existed, the filter just never used it. Added `isFlowSource()` exporting that set, and replaced the by-name `p.source !== 'oddscrowd'` checks with it, so the NEXT flow source is excluded by default instead of inheriting an exemption. Three call sites: `GameDetailV2.tsx:799` (the section gate), `:3740` (HandicappersRow), and **`ExternalPicksPanel.tsx`, which never filtered anything at all** and was therefore showing BOTH scoresandodds and oddscrowd as experts with a persona label and a 30d hit rate — it is mounted at `index.tsx:21161`. `LineMovementTab`'s `sourceRecordIdx` is deliberately NOT filtered: there these records sit beside a money-flow signal, which is the honest place for them. The track-record rollup still computes them, so nothing is lost — read there they are a public-money line. Verified `tsc --noEmit`: the only two errors in `GameDetailV2.tsx` are pre-existing on HEAD (421 and 9008, the latter shifted to 9014 by this change). |
| **B340** | FIXED 2026-12-13 | **A surviving duplicate keeps the stale line, and for Memphis/Iowa St. that flips the O/U grade.** Surfaced by the B338 cleanup. The two stored rows for Memphis 80 @ Iowa St. 76 (2026-11-02, neutral) carried the SAME orientation but DIFFERENT prices: `close_spread` -13.5 / `close_total` **155.9** on the 11-02 row, and -15.5 / **157.5** on the 11-03 twin. `ncaab_game_context` for that fixture holds **-15.5 / 157.5** — i.e. the twin had context's numbers and the keeper has the stale ones. The game totaled **156**, which lands BETWEEN them, so the surviving row grades `total_result = over` (156 > 155.9) while context's closing total grades **under** (156 < 157.5). One of the two O/U records for this game is wrong and the deletion locked in the one that disagrees with context. **Deliberately not patched during the cleanup** — a closing line is not fixed by choosing which duplicate survives, and rewriting a graded result needs a decision about which store is authoritative for the close. Note Stanford/Saint Louis looked like the same problem and is NOT: context holds `Saint Louis @ Stanford` cs 3.5 while results holds `Stanford @ Saint Louis` cs -3.5 — opposite orientation, identical market, no disagreement. **Andy decided: "context is the close."** The reason it is the right call is mechanical — `ncaab_game_context` is PATCHed by the odds poller on every run, while the `ncaab_game_results` row is written once when the fixture is first seen, so where they differ the results row is holding a stale price. **Measured across season 2026-27 (1,744 joined rows):** close_spread disagrees on **6** rows and close_total on **7**; 1,655 agree. Only **2** stored grades were actually wrong, both O/U — Memphis/Iowa St. and Kentucky/Kansas (155.5 vs 158.5 on a 158 total). **Zero ATS grades changed.** Fix: `backfill_ncaab_result_spreads.py` already owned the correct join (ET date + resolved names, orientation checked and the handicap negated on a reversed match) but **filled NULLs only**, so it could never correct a diverging value — and it had never been in ANY workflow, which is why the drift accumulated all season ([[feedback_a_writer_in_no_workflow]]). Added `--reconcile`, which also corrects a stored value that disagrees with context and **writes the derived grade alongside any line it moves** (a line and its grade must move together; the resolver's `_owed_*` clauses only ever FILL a missing grade, so a grade that is now wrong had no other writer). Guards: a context NULL never erases a stored value, a reversed row at the same number is not a disagreement, and a row with no scores gets its line without an invented grade. Counters keep a **fill** apart from a **FLIP** — of the 4 grade writes, 2 were fills where the grade was the same under either line, and one counter for both would have read as "4 records changed". 11 new self-test cases, 34/34 pass. Applied: **10 rows written** (9 corrections + 1 NULL fill), verified by independent read-back, and a rerun reports `patchable: 0`. **Published receipts are untouched and that is correct** — a receipt grades against its own immutable `pick_line`, the number we actually posted, not against the close; both totals receipts on the two flipped games were VOID anyway. Wired into `ncaab_pipeline.yml` after `repair_ncaab_fixture_integrity.py` and before `ncaab_fade_shadow.py`, so the shadow grades off corrected lines. **One trap left:** `--season` defaults to `2026-27` inside the script, so next season that default must move or the step silently no-ops. |
| **B341** | OPEN | **Source coverage across sports: pickdawgz is on everything, CBS can never do NCAAF, and NFL took 12 days to start after wiring.** Andy: *"I want to ensure pick dawgz, cbs sports, doc sports are firing on all sports because i know they give free picks."* Measured 2026-12-13 (picks in last 7d / last 30d / all-time, by source×sport). **pickdawgz — healthy on all six**, and the veteran: first pull MLB 07-22, NCAAF 09-21, NFL 09-21, NHL 10-08, NBA 10-23, NCAAB 11-02; last 7d NCAAB 75, NHL 39, NFL 21, NBA 7. *The one oddity is NBA volume* — 69 picks all-time since 10-23 against NHL's 310 since 10-08, so ~1.5/day vs ~5/day on a comparable slate size. Unverified whether PickDawgz publishes fewer free NBA picks or our parse is partial. **cbs — firing on NBA (474), NHL (352), NCAAB (73), NFL (14); NCAAF is ZERO and always will be.** Probed live today: `/nfl/expert-picks/` 200 with 18 grid rows, `/nba/` 200 with 6, `/nhl/` 200 with 4, `/college-basketball/` 200 with 30, `/mlb/` 200 but 0 rows (offseason) — and `/college-football/expert-picks/` **404**, as do `/college-football/picks/`, `/predictions/`, `/expert-picks/straight-up/`, `/expert-picks/against-the-spread/` and `/bowl-games/picks/`. The module already documented this (`externals_cbs.py:158`) but as a BETWEEN-SEASONS 404. **ROOT CAUSE FOUND 2026-12-13 — Andy supplied `/nfl/picks/experts/` and the page had simply MOVED.** CBS serves the picks page under TWO path shapes and neither is universal: `/<slug>/expert-picks/` serves college-basketball, nba, nhl and mlb, while **`/<slug>/picks/experts/` serves the two FOOTBALL properties and 404s for every other slug**. NFL kept working under the single hardcoded path only because CBS 301s `/nfl/expert-picks/` to `/nfl/picks/experts/`; **college-football has no such redirect**, so it 404d. Proof it cost a real season: CBS's nine college-football experts publish an `Overall` record on that page and they read **131-129-5, 118-142-5** etc — roughly 265 graded picks each this season, of which we stored **zero**. Fix: `PICKS_PATHS` maps NFL/NCAAF to the `picks/experts` shape with the old one as a fallback, `PICKS_PATHS_DEFAULT` keeps the rest on `expert-picks` with the new one as fallback, **both shapes are tried** (a single hardcoded path cannot tell "this sport moved" from "no page this week"), and serving from the alternate shape now prints a loud line saying the map is stale. Verified live: all six sports resolve, and dry-run pulls show NCAAB 6 picks/3 games and NFL 5 consensus picks UNCHANGED, with NCAAF now reaching and parsing the grid — `7 matched no slate game · 4 without a majority` where it previously printed a 404. **NCAAF will still yield 0 until two things land:** CBS's experts have not published bowl picks yet (every one of the nine reads `Week: 0-0-0`), and 7 of the 11 bowl fixtures on that page are not in `ncaaf_game_context` yet. Re-check once bowls start ~12-20. **docsports — live on NBA (63), NCAAB (62), NHL (96), NFL (14), NCAAF (1).** All the non-MLB wiring landed in `c3078a52` / `9db1aa1c` on **2026-11-30**, so the small counts are youth, not breakage: NBA/NCAAB/NHL all began producing 12-01 as expected. Doc's pages are all 200 with current articles (NCAAF `/free-picks/football/` carries a 12-13 article). NCAAF's single pick is fine — the regular season ended 11-28, so there was no slate between wiring and Army/Navy; **the bowls from ~12-20 are the real test**. **The genuine anomaly: NFL cbs AND docsports both first pulled 2026-12-12, twelve days after wiring**, so both missed the 12-07 Sunday slate entirely. Not a workflow source-subset bug — `nfl_pipeline.yml:1207` runs the full puller with no `--source` filter. Cause NOT established; do not guess one. Re-measure after 12-14 and 12-21 to confirm NFL now fires weekly. |
| **B342** | FIXED 2026-12-13 | **The CBS fetcher only ever read the CURRENT week, so a whole season of a free graded source sat on the floor.** Andy: *"Theress a toggle for each week as well"* -> *"yes do the week toggle backfill."* The toggle is not a query param: it is a `<select name="category-select">` whose option values are literal paths two dimensions deep — `/<slug>/picks/experts/<market>/<week>/`. Offered 2026-12-13: **NFL weeks 1-14, NCAAF 1-16**, each under both market segments. Weeks are DISCOVERED from that select on every run, never hardcoded. **The trap that made this more than a loop:** the two market segments put a different KIND of number in the same cell — `against-the-spread/13/` gives `KC -2.5`, a handicap, while `straight-up/13/` gives `KC -117`, a **moneyline PRICE**. `_GRID_PICK_RE` matches both happily, so reusing the spread path would have stored -372 as `pick_line` and the row would read as a 372-point spread ([[feedback_a_label_is_not_a_market]]). `WEEK_MARKETS` maps segment -> surface and `_parse_expert_grid` now routes the number to `odds_american` on ml and `pick_line` on rl; verified 0 misrouted across all 733 rows. **Why week and not date:** a grid row shows "SAT 7:30 pm" or just "FINAL" with no date, and a team pair is NOT unique across an NFL season because divisional opponents play twice — so the slate is loaded per `week` (a column both football tables carry, aligning with CBS exactly: NFL 14 = 12-10..12-14, NCAAF 16 = 12-15..12-21) and every date comes from OUR fixture row. Slate comes from `<sport>_game_context` because that is the id space `external_picks` already uses (verified: all 227 NFL ids and 793/820 NCAAF ids are context ids; `ncaaf_game_results` is a different key space). `keep_final=True` because every game in a past week is final and the live parser skips finals. **Result: 733 picks written** — NFL 411 (208 rl + 203 ml, game_date 09-09..12-14), NCAAF 322 (163 rl + 159 ml, 09-03..12-05). cbs rows went 913 -> 1,632. Every ml row carries a price (362/362), which matters because `external_picks` carried a price on only 28% of graded rows and ROI is withheld unless a window is 100% priced. **Pre-flight against the B334 pathology:** week 14 overlaps rows the live pull already wrote, and a flipped consensus on the same key would manufacture a forced W/L pair — compared all 14 stored rows first, **agree=14, side flips=0**, then after the write confirmed **0 both-sides keys in NFL or NCAAF**. The 38 that exist are all pre-existing NBA/NHL rows from November where CBS moved its consensus between an afternoon and an evening pull. Writes go through each puller's own `write_picks`, upserting on `(source, game_id, surface, game_date, pick_side)` with merge-duplicates, so re-running updates in place. Picks whose game_id has no slate date are DROPPED rather than written undated. ~5-8 CBS games per NCAAF week match no slate game (non-FBS or fixtures we do not carry) and are counted, not silently lost. `backfill_cbs_expert_weeks.py`, dry-run by default, 5 self-tests. **Wired weekly 2026-12-13** on Andy's call: a Tuesday-only step in `nfl_pipeline.yml` (`33 15 * * 2`, plus `workflow_dispatch`), gated on the cron expression because 60 page fetches at the pipeline's seven-crons-a-week cadence is rude to a source we depend on daily. Tuesday 11am ET is the first slot after Monday Night Football closes the week, so the week it sweeps is complete and graded. It covers NCAAF in the same invocation deliberately. This is also the standing recovery path for the B341 class — cbs and docsports went live 11-30 but produced no NFL picks until 12-12, missing 12-07 entirely; a weekly sweep fills that silently. |
| **B343** | FIXED 2026-12-13 | **The ensemble weighted a moneyline source we had MEASURED as losing money, and could not even see the column that said so.** Found as a direct side effect of B342: supplying 100% price coverage to `cbs ml` made ROI computable for the first time, and the answer was ugly — **cbs NCAAF ml 30d 79.2% at ROI +1.7% but 90d -4.8%; cbs NFL ml 30d 68.2% at ROI -2.7%, lifetime -0.6%.** Against `_SURFACE_BASELINE['ml'] = 0.559` those are `hr_rel` +0.233 and +0.123, so **both clear VALIDATED (needs +0.033, n>=50)** on a signal measured as unprofitable. The surface-relative baseline (B73a) fixes the AVERAGE straight-up picker; it does nothing about one that picks heavy favourites at prices that lose — that source genuinely wins the games and pays too much for the privilege ([[feedback_flat_110_inflates_every_ml_figure]], [[feedback_the_engine_scores_winners_not_prices]]). Worse, `_load_track_records` did not SELECT `roi` at all, so no price check was even possible here, and the ensemble price bar explicitly does not apply to external picks (the handler never calls `_resolve_weight_row`, so `op.price_be` is always None — stated at `ensemble_scorer.py:802`). Fix: select `roi`, and for `market == 'ml'` a **measured** `roi <= 0` means the source does not vote at all — not a reduced weight, since "an opinion worth zero is not a quiet opinion, it is an absent one" is already this handler's own rule. Deliberately narrow: `roi` is written only when a window is 100% priced AND `n_graded >= 30`, so `roi is None` means UNPRICED, not unprofitable, and those sources still speak (the ramp-up path). rl/total are untouched — they are graded against a line built as a coin flip and already sit on a breakeven baseline. Placed AFTER the fade-flip so fading a known-cold source stays legitimate; what it stops is a WARM-looking ml source voting on a side it is paid too little to be right about. Pinned by `test_external_ml_roi_gate.py` (6 cases, incl. that `roi` is in the select — a guard that cannot see its column is identical to no guard). **Still open:** `rec` falls back to the `ALL`-surface row when a surface row is missing, which compares an all-markets hit rate against the ml baseline — a market mix the B73a note exists to prevent. Not touched here; needs its own decision. |
| **B344** | FIXED 2026-12-13 | **`grade_jerry_reads` never routed the market literally named `spread`, so the engine's spread calls were unmeasurable.** Surfaced while quantifying the NCAAB engine-vs-owner gap (B345): `jerry_reads` NCAAB read **spread 0-0** next to **rl 105-106**, and a 0-row record is a proof, not a hint ([[feedback_zero_audit_rows_prove_a_guard_never_fired]]). `grade_one` dispatched on `pass`/`ml`/`total`/`rl`/`prop` and **fell through to `return None` for `'spread'`**. The Void escape hatch below could not collect those rows either — that path requires `not has_pick`, and `'spread'` IS a pick — so they stayed pending forever, and the only ones that ever left the queue were killed by the separate >4d no-result-row postponement sweep. Measured across all 5,010 `jerry_reads`: **74 rows carried `call_market='spread'` (NCAAB 64, NFL 10) and NOT ONE had ever been graded** — 36 pending, 38 Voided — while `'rl'` had graded 1,131. The fix is one word in the dispatch: `grade_rl`'s own docstring already reads *"Grade run-line (MLB ±1.5) or spread (NFL/NCAAF/etc)"* and it already accepts the `home_covered`/`away_covered` labels every non-MLB sport writes, and `SPREAD_COL_BY_SPORT` already maps NCAAB -> `spread_result`. Only the name was missing, so the function written for both markets was reachable from one. Applied: **22 rows graded** (12-11 and 12-12, the only settled dates with a backlog) — **10-12**, in line with the rl record, confirmed by read-back. The other 14 are correctly pending (13 are tonight's 12-13 slate, 1 is NFL 12-25). Engine NCAAB spread+rl now reads **115-118 (49.4%, n=233)**. The 38 Voids are NOT this bug and are left alone — they come from game_ids with no matching result row, a separate join question. Pinned by `test_grade_spread_market_routed.py` (13 cases: spread and rl grade a shared fixture identically, the markdown-wrapped `'** spread'` spelling still normalises, our published magnitude still beats the book's cover flag, and `pass`/`ml`/`total`/unknown-market/no-result paths are untouched). |
| **B345** | MEASURED 2026-12-13 | **The owner's 54-25 on NCAAB spreads is real, but the factor-doc rule behind it is 50.0% on 836 games — so there is nothing here to train the engine on.** Andy: *"we have been 47-22 since we started in spreads based on the factor doc information so we need to close the gap ... and train the engine selection to think like that for jerry reads in ncaab."* **His record verifies.** Owner receipts (`audit.declared_by = 'Andy'`, market `spread`) read 85-41 raw, which double-counts because one play is logged to both `sweat_card` and `sharp_card`; deduped to one row per `(game_date, pick_label)` it is **54-25-0, n=79, 68.4%, z=+3.27**, spanning **2026-12-06..2026-12-12 — seven days**. 47-22 is 68.1%, so the rate agrees almost exactly and the 10-decision difference is a denominator, not an error. **The engine over the same window: 6-7 (46.2%) on spread+rl, and 105-106 (49.8%, n=211) season** — an 18.6pp gap. Engine `ml` looks like 59.6% (n=520) but that is the favourite-picker trap, not an edge ([[feedback_a_label_is_not_a_market]]). **What the agent was actually doing is recorded** — `audit.why` is populated on 99 of 126 rows and reads *"Both factors agree; rebounding 18.8, biggest on the board"*, *"free throws 23.4"*: the two-factor signal from `build_game_snapshot_page.py:881` (free-throw rate + offensive rebounding pointing the same way), selected on GAP MAGNITUDE. Confirmed mechanically: **FT-rate edge agrees with the pick side on 79 of 79 owner picks — 100%, a hard filter, not a tie-break.** Column integrity checked first, per [[feedback_a_late_stamp_is_not_always_a_leaked_value]]: only **1 of 248** context rows on that window was stamped after tip, so these are pre-tip values and the 100% is not hindsight. **Then the rule was graded on every game, not just the picks** — 1,511 joined gradeable games of season 2026-27 (bridge is ET date + `ncaab_team_resolver` names; the two tables do not share a key space). **Both factors agree -> take that side: 418-418 = 50.0% (n=836).** Dead flat. **There is no magnitude gradient**, which is the specific thing the `why` strings were sizing on: FT gap 0-3/3-6/6-10/10+ reads 51.1/50.0/48.5/50.3%, OR gap reads 51.4/50.8/48.3/49.5%, and 'thick' (both gaps past the 3.0 thresholds the stat table uses to crown a row) is **48.6%, slightly WORSE than thin at 52.2%**. FT-rate alone across all 1,511 is 50.8%. December alone is 56.6% (n=288) against November's 46.5% (n=548) — a month split, not a rule. The page already says so in its own words: *"They do not have one yet."* **And no measurable dimension separates the owner's winners**, which is the finding that closes this off: his 68.4% is flat-high everywhere — agreed with the engine's projection 65.0% vs opposed 71.8%, DOG 66.7% vs FAV 70.0%, HOME 62.9% vs AWAY 72.7%, every `|close_spread|` band 60.0-87.5%, every `sweat_tier` 60.0-71.4%, every factor-agreement bucket 60.0-83.3%. A real selection rule shows up as a band where it holds and a band where it does not; a uniformly high rate across fifteen tested splits does not. Line value is not it either: receipt `pick_line` vs the close is **+0.39 pts mean, 0.00 median** (33 better, 7 worse, 39 identical). **Conclusion: do not retune `jerry_reads` NCAAB selection toward this.** Copying the rule copies a 50.0% coinflip and fits seven days of discretion; the evidence instead points the same way B343 did — the engine's own NCAAB spread/rl is 115-118 (49.4%, n=233), below break-even at vig, so the supportable move is to SUPPRESS rather than retune. The trainable asset is `audit.why` itself, and 99 rows of prose over 7 days is far under the n>=30-per-cell bar for anything multi-dimensional ([[feedback_sample_size_with_pct]]). **Open: keep capturing it, and promote it to a structured field so the reasoning becomes data rather than prose.** |
| **B346** | FIXED 2026-12-13 | **The owner's reasoning was a sentence, so the one asset that could teach the engine his process could not be regressed.** Andy: *"i need the engine to be thinking like the other agent and myself are"* -> *"yes do the structured why field"*. `audit.why` was already captured on 99 of 126 owner receipts and reads *"Both factors agree; rebounding 18.8, biggest on the board. Extra point. Line moving toward BU."* **Every term in that sentence is a measurable quantity and not one was stored as a number.** `signal_snapshot()` in `log_owner_card.py` now records each of them at insert: ft/or **gap magnitudes** and their **rank on tonight's board** with the field size beside it, `two_factor.both_agree`/`points_at`/`agrees_with_pick`, signed `extra_points` (pick_line minus the close, in the PICK's frame, negative when we took the worse number), `moved_toward_pick` from close-vs-open, the money-flow snapshot per market, the engine's own `projected_spread` verdict and whether it disagreed, plus every canonical direction from `side_factors` with agree/oppose counts. **"Biggest on the board" is why this was needed and not just nice:** it is a PER-NIGHT RANK, not an absolute threshold, and nothing persisted the slate it was ranked against — which is exactly why six forms of the stated rule tested flat in B345 while the rule as Andy states it had never been measured in its own terms. **Deliberately not a new table.** `factor_forward_slates.pretip_snapshot` already stores the pre-tip factor state per game and a parallel store would drift from it; what it lacks is MAGNITUDE (it holds +1/-1 directions only), which is the half the reasoning is written in. Directions here come from `side_factors`, the same definition the forward series is graded with, so this can never drift from the table it will be measured against. **Forward-only by construction, and that is not a shortcut:** `freeze_receipt_identity` makes `audit` SET-ONCE (`IF OLD.audit IS NOT NULL THEN NEW.audit := OLD.audit`), the lone exception being a void reason (20261206c) — verified by reading the deployed trigger body, not assumed. All 126 existing owner receipts carry an audit from insert, so **the seven days already logged cannot gain this block**; a PATCH would return 200 and move nothing ([[feedback_a_published_receipts_line_is_immutable]]). `verify()` is untouched and an AST check still asserts it never reads a factor gap — proving the tuple and grading the opinion stay separate jobs. **One real bug caught by running it on the live board** rather than only on literals: USC @ Texas Tech stored `flow.total.agrees = False`, comparing an OVER pick against a HOME side. A total has no side, so that spurious False would have read as "money was against us" in every later regression; it is now `None` and pinned. 30 cases in `test_owner_signal_snapshot.py`, plus the existing 10 self-tests still pass. |
| **B347** | FIXED 2026-12-13 | **`pretip_snapshot` stored which way each factor POINTED and nothing else, so the half the reasoning is written in was never captured.** Andy: *"yes widen pretip_snapshot with the gaps and ranks"*, after B346 did the owner-card side. The owner's reasoning is magnitudes and RANKS — *"rebounding 18.8, biggest on the board"*, *"both factors agree on the underdog (9.4 and 10.9)"* — and the snapshot held `{name: +1|-1}`. **"Biggest on the board" was not recoverable at all**, because it is a rank against the night's own slate and nothing persisted the slate it was ranked against; that is why B345 could only test the stated rule by RECONSTRUCTING gaps from a context row the enricher rewrites nightly — valid for the ratings columns (`updated_at` late on 1.5%) but exactly the post-hoc read this snapshot exists to avoid. Added `side_gaps()` (signed magnitude per gap-shaped factor, sign convention identical to `side_factors`: positive points HOME) and `rank_gaps()` (ranks each factor's |gap| across the night, 1 = biggest, **ties share the better rank**), attached as a `gaps` sibling of `side`/`total`. **Additive by inspection:** `build()` reads only `stored['side']` and `stored['total']`, and every reader of the column was checked — `live_factor_evidence` tests presence, `build` the two keys, nothing iterates the entry. **The drift risk is the real one here** — two definitions of one quantity — so `test_side_gaps_match_side_factors.py` (23 cases) asserts sign agreement on a fully-populated row, that the three inverted factors (turnover, eFG defence, defence rating) are inverted in BOTH, that magnitudes are raw and not normalised, and that money flow is deliberately absent (a money percentage is not a gap between two teams, and "biggest on the board" is meaningless for it). `of` travels with every rank because rank 1 of 3 and rank 1 of 113 are not the same claim ([[feedback_sample_size_with_pct]]). Sport-gated via `GAPS_BY_SPORT`: NBA's factors are a different column shape, so `side_gaps_for` returns **None and the run SAYS so** rather than writing a silent `{}`. **Verified on the live 12-13 board: 363 gap magnitudes with ranks across 29 games**, and USC @ Texas Tech reads FT-rate gap 13.32 favouring AWAY, **rank 2 of 29** — matching the owner-card `signal` from B346 exactly, i.e. two independent code paths agree. **A real bug the literals missed and the live board caught:** `rest edge` stored `gap 0.0` with `favours 'AWAY'`, because `1 if v > 0 else -1` maps 0.0 to -1 — a level matchup recorded as a fabricated away lean, on 2 of 29 games. The measurement is kept ("these teams are level" is real information) but it is no longer given a side; `side_factors` abstains on precisely this case. **No workflow change needed** — the step already runs on `full`/`card_only`/`catchup`, renamed to say it freezes gaps too. **Gaps start landing with the NEXT CLEAN capture, not tonight:** the existing overwrite guard correctly refused today's re-run (stored snapshot 29 games at 1 late-stamped, taken 07:47; this run 29 at 28), and adding gaps computed from 28 contaminated rows onto clean directions is exactly the contamination that guard exists to stop — **not bypassed**. Residual: a stored snapshot that pre-dates this change can never gain gaps, since any later same-day run is the dirtier one. Only 12-13 is affected. |
| **B348** | FIXED 2026-12-13 | **The Sweat Card showed five plays Andy never declared, and the writer that added them had never heard of owner curation.** ANDY: *"what i see on Seat Card is not what was discussed today CLE ML KC ML HOU ML Isaiga JOe PRA Under 24.5 and Mcneese -2.5 were added for some reason ... that needs to be stopped"*. **Chain, from timestamps:** the crons published 7 engine receipts to sweat_card and 4 to sharp_card at **04:32-07:41 ET**; he declared 9 plays at **14:45**; `apply_owner_card_to_blob` correctly set `top_8` to HIS 9 and stamped `_owner_curated{'n': 9}` at **16:25**; then at **21:07** `reconcile_card_recap_to_receipts.py` read every sweat_card receipt for the date -- all 14 -- decided 5 were "missing from the card", and appended them back, each stamped `_added_by: reconcile_card_recap_to_receipts` with the receipt id it came from. That left a card whose own marker read `n=9` above a list of **14**, with **McNeese on it twice at two different numbers** (engine -2.5, his -3.5). Neither existing lock could stop it: grepping that file for `_owner_curated`, `is_owner_curated` or `declared_by` returned **nothing** -- it treats "receipt exists but is not on the card" as a defect to repair, which is right for an engine card and exactly backwards for a hand-curated one. Fix: on an owner-curated payload the reconciler may mirror **grades** but never **membership**, delegating the question to `owner_curation_lock.is_owner_curated` (fail-CLOSED on import error, because concluding "not curated" is the dangerous direction). Also: a **VOID receipt is never added to a card** -- the void IS the retraction, and re-adding one puts a withdrawn pick back in front of users -- and `audit` was added to the receipt select, without which the owner/engine distinction is invisible to it. **Repaired 12-13 end to end:** 11 engine receipts voided with a reason on the owner's instruction (`audit.void`, admitted by 20261206c, each verified by read-back), `top_8` rebuilt 14 -> 9, grades mirrored, summary **4-3/7-pending -> 7-2/0-pending**, matching his own count exactly. `best_bet_` and `daily_best_bet_history` were already correct (`anchor: manual_owner_pick`, Texas St. -3.5). |
| **B349** | FIXED 2026-12-13 | **Hand-curation mode: while it is on, a cron builds the card but publishes no picks.** ANDY: *"as of rigth now i want ot add the sweat card personanlly with no overwirtes"* -> *"yes void those engine rows and stop the generators from publishing"* -> *"I want to hand curate until we cna get it right but jerry reads need to keep happening"*. **Why a third key was needed:** `_owner_curated` is publish-then-protect and `_release` is approve-before-showing, and **both require the owner's card to already exist** -- on 12-13 the crons published at 04:32-07:41 and he declared at 14:45, so for ten hours there was nothing to protect and nothing to withhold. `owner_publishes_cards(date, surface)` in `owner_curation_lock.py` gates the two `capture(..., surface='sweat_card'|'sharp_card')` call sites (`generate_sweat_card.py:7060`, `generate_sharp_card.py:3002`). A **date, not a boolean**, for the same reason as `RELEASE_GATE_ACTIVE_FROM`: prospective, auditable, cannot retroactively rewrite what was published, one line to hand publication back. **Scope was the whole point and is pinned by test:** the card payload is still built and still written to `jerry_cache` as a draft, and `dawg`/`fade`/`prop_jerry`/`ladder`/`game_read` receipts are untouched. Andy was explicit that *jerry reads must keep happening* -- those come from `generate_<sport>_game_reads.py`, a different writer, and a test asserts **no read generator references the gate at all**. In the Sharp's path the gate also suppresses the two RECEIPT GAP warnings, since 0 receipts is the intent there and not a gap ([[feedback_a_green_step_that_writes_nothing]] cuts the other way here). 23 cases in `test_hand_curation_gate.py`; the module's own 33 self-tests still pass. |
| **B350** | MEASURED 2026-12-13 | **The ESPN poller is not broken -- GitHub's queue is, and this workflow already measured that adding slots cannot fix it.** ANDY: *"figure out why the poller isnt working as it should with espn should be easy pulling box scores"*. It IS easy and it works: hand-run tonight it pulled **36 events, 27 finals, 27/27 matched to existing rows**, then the receipt grader settled 31 receipts. The problem is purely WHEN. `resolve_ncaab_results.py --days-back 4` is an **unconditional** step on every `ncaab_pipeline.yml` slot, but `ncaab_pipeline.yml:18-45` records, from 116 firings of `workflow_heartbeat` since 11-01, that **every slot lands 5-8h after its nominal time** (median 6.95h, p90 11.39h, max 22.16h) and that the delay is a **per-day systemic queue offset, not per-slot noise** -- within-day spread across slots is a tight 2.62h while the day's MINIMUM lateness ranges 0.22h to 19.89h, and only 1 of 34 days had any slot land within 3h. Consequence: the last slot of the day (`23 20`, nominal 15:22 ET) lands **~20:47 ET median -- before the NCAAB slate finishes** -- and the next lands ~14:10 ET the following day. So tonight at 21:30 ET only **2 of 28** games held a final and Andy's card sat at 4-3 with 7 pending while he watched them end. **Adding crons is the fix that this file already disproves** ("firing the same hours more often buys nothing -- every slot inherits that day's queue"), so none were added. Same-night grading needs a trigger outside GitHub's shared queue; `workflow_dispatch` is the only reliable one today, which is what the hand run used. **One real code bug was found and fixed:** `--date 2026-12-13` was passed straight into the scoreboard URL, ESPN 400'd, and `fetch_espn_scoreboard` swallows the exception into a one-line warning -- so the run printed "ESPN events pulled: 0 ... (no completed games)", **indistinguishable from a night with nothing to resolve**, which is the worst failure mode a poller has: it reports success at doing nothing. `_norm_date` now accepts YYYY-MM-DD and YYYY/MM/DD and REFUSES anything else loudly. The scheduled path was never affected -- `_date_range` always formatted `%Y%m%d`, so only the flag was broken. |
| **B351** | FIXED 2026-12-13 | **The Sharp's card payload is never graded -- `refresh_card_grades.py` contains zero references to `sharp_card`.** Found 2026-12-13 while repairing B348: after receipts settled and the Sweat Card read 7-2, `sharp_card_2026-12-13` still showed all 9 items `pending`. `reconcile_card_recap_to_receipts.py` only ever reads `surface=eq.sweat_card`, and `refresh_card_grades.py` -- the tool whose whole job is mirroring receipt grades onto a card -- has no sharp_card path at all (`grep -c sharp_card` = **0**). So The Sharp's own payload carries a permanent 'pending' regardless of what its receipts did. The RECORD is unaffected (receipts are the ledger and they graded correctly, 7-2), but the surface the user reads shows nothing resolved. Needs the same treatment as the Sweat Card: mirror grades from `surface=eq.sharp_card` receipts onto `items`, honouring the same owner-curation membership rule B348 added. **FIX:** `run_date_sharp()` added to `reconcile_card_recap_to_receipts.py` and wired into `main()`, so one invocation now settles BOTH surfaces -- the Sharp was unreachable not because the logic was hard but because nothing called it. It reads `surface=eq.sharp_card` receipts, matches them to `items` by normalised label, and **mirrors grades only -- never membership, on a curated card AND an engine one alike.** B348's bug was a reconciler ADDING picks; the same mistake on this surface would be worse, because `items` is the whole Sharp rather than a top-8 slice. Void decides nothing (a voided receipt leaves its item pending, matching the receipt ledger), and a result already decided is never overwritten, so re-running is a no-op -- that is why 12-13, graded by hand an hour earlier, reports `0 graded` rather than rewriting 9 rows. Orphans are reported in both directions instead of being repaired, since an unmatched receipt is a naming problem and guessing is how B348 happened. **Scale of the gap: every Sharp card ever published carried ungraded items -- 102 cards back to 09-03, 891 items.** My first count of "44 of 44, back to 10-30" was the **backfill window, not the span**: I ran `--days 45` and then read the span off the dates it had touched, and a `like.sharp_card_2026-1%` filter hid September outright. Backfilled in two passes. Pass 1, 12-13 back to 10-30: 43 dates, 196 items, **161 graded**, 41 writes, **41/41 read-back CONFIRMED, 0 failures** Pass 2, 10-29 back to 09-03: 56 dates, 695 items, **643 graded**, **81/81 read-back CONFIRMED, 0 failures**. Every write re-reads and compares the items map, because a PostgREST 200 is not proof a jsonb column moved. **The Sharp's payload record, readable for the first time: 472-338-3 = 58.3% (n=810)** -- Sep 61.9% (n=470, MLB), Oct 48.0% (n=179), Nov 56.6% (n=83), Dec 61.5% (n=78). **The 78 still pending are not this bug and were diagnosed, not assumed:** 50 are cards correctly showing pending because *the receipt itself is ungraded* (mostly September MLB -- upstream of this surface); ~27 are items with **no receipt at all, or a receipt whose line differs** (card item `GB +4` against receipt `GB +3.5`; `Under 9.0` against `Under 8.5`) -- refusing to match across a line difference is CORRECT, since a receipt grades at its own `pick_line`; and 1 is a `NO_ACTION` receipt, which `result_word` maps to `Pending` because a no-action bet genuinely has no W/L. **No code gap was found among them, and I did not invent one.** -- a PostgREST 200 is not proof a jsonb column moved, so each write re-reads and compares the items map. 17 cases in `test_sharp_grading.py`, including that `_PENDING` stays identical to `refresh_card_grades.py:71`. |
| **B352** | FIXED 2026-12-14 | **Same-night settling needs a trigger that is not GitHub's queue -- `settle_tonight.py` is the trigger-agnostic half; the scheduler itself is still Andy's call.** Follows B350: the resolver works, it just runs 5-8h late. ANDY: *"then external trigger"*. **What I could NOT verify, and did not assume:** whether `workflow_dispatch` actually beats `schedule` on this repo. `workflow_heartbeat.event` holds `start`/`end`/`step_failures`, **not the GitHub trigger type** -- I read it as the trigger first and Andy caught it (*"Make sure thats correct and youre looking in correct place"*). `meta` is null on every row, so no trigger type is recorded anywhere, and with no `gh` CLI and no token the comparison cannot be run from here. So the premise is unmeasured and nothing was built on it. **What was built instead depends on no trigger at all:** `settle_tonight.py` runs the evening settle in the one order that works -- per-sport resolvers, then `grade_public_receipts.py`, then `reconcile_card_recap_to_receipts.py --apply`. **The order is the load-bearing part:** the card grades FROM receipts, so running the reconciler first reports "none resolvable" and looks like a clean no-op. `--install-help` prints the `schtasks` lines for 01:15 and 23:30 ET; `--dry-run` prints the plan without touching the DB. **Open decision:** Task Scheduler needs no new secret but needs Andy's machine on; a trigger that survives the machine being off needs either a GitHub token for `workflow_dispatch` or the resolver as a Supabase Edge Function. Neither is built, and neither should be without him choosing. **REGISTERED 2026-12-14** on Andy's "yes register them", as `\SweatLocker\settle_evening` (23:30 ET) and `\SweatLocker\settle_tonight` (01:15 ET), both `StartWhenAvailable=true` -- so a machine that was off runs when it next comes up rather than losing the night. That does not make the trigger machine-independent; nothing here can. **Two things the first registration got wrong, both caught by insisting on a real run:** (1) registering the command INLINE in `/TR` (`cmd /c cd /d ... && python ... >> log`) produced **Last Result 0 and no log at all, twice**, while the identical string run by hand through cmd worked -- a task reporting success while leaving no evidence is the same failure mode as B350's poller reporting success at doing nothing. The local pollers on this machine already solved this with a `.cmd` wrapper, so `run_settle_tonight.cmd` + `register_settle_task.ps1` copy the pattern known to work here instead of a pattern that cannot be audited. (2) `--days-back` was passed to ALL THREE resolvers and **only NCAAB has it** -- NCAAF and NFL died on `unrecognized arguments`, exit 2, so 2 of 3 sports never resolved. `RESOLVER_WINDOW` now holds a per-sport window rule (football scoreboards are week-indexed and take `--season`, not a day window). **`--dry-run` could not have caught either one:** `_run()` prints the command and returns 0 without executing, so it proves the ORDER of the steps and never the INTERFACE. `test_settle_resolver_flags.py` asks each resolver for its real `--help` and asserts every flag we send appears in it. |
| **B353** | OPEN | **The inverse of B348: Sharp cards publish items that never get a receipt.** Surfaced 2026-12-13 by the B351 backfill, which could finally see it. On 11 dates the card holds MORE items than there are `surface=eq.sharp_card` receipts for that date -- 11-23 published 5 items against 2 receipts, 11-25 5 against 2, 11-29 5 against 2, and 11-04/11-20/11-22/11-24/11-26/12-01/12-05 each one short. ~19 items total. B348 was a reconciler **adding** picks to a card that nobody declared; this is a card **showing** picks that never entered the ledger, and it is the more dangerous direction for the "we show the receipts" brand: the surface claims a play the record cannot account for. Those items can never grade -- there is nothing to grade them from -- so they sit pending forever and read as "still waiting" rather than "never tracked". **Not yet diagnosed:** whether the capture step dropped them (a receipt that 400'd and was swallowed), whether they were added to the payload after capture ran, or whether the item/receipt labels diverge on more than the line. Do NOT fix by minting receipts from card items -- that back-dates a bet into the ledger, which is exactly what the pick lock exists to prevent. Establish the cause from `published_at` ordering first. |
| **B354** | MEASURED 2026-12-14 | **A 6am ET read CAN carry factors and CANNOT carry money flow -- and the second half is the source, not GitHub's queue.** ANDY: *"say i wake up a 6am and want to get factor and put out picks to users that i am able to do that with consideration that GH puller and workflows run late"*. **Factors were already there.** For the 12-14 slate, read at 23:50 ET on 12-13 before anything was run: `11 games | open_spread 11/11 | adj_oe 11/11 | proj_spread 11/11 | align 11/11`, stamped 20:07Z on 12-13 through 01:04Z on 12-14 -- the evening BEFORE. The late GitHub queue never touched those columns, and prices stay fresh independently because `ncaab_odds_pull.py` is a step in `run_multisport_poller.cmd`, which Task Scheduler fires **every 30 minutes on this machine**. So B350's queue lag does not block a 6am board at all. **Flow is a different question and I first got its remedy wrong.** CLAUDE.md says to pull it yourself rather than wait for the cron, and I repeated that -- but pulling it at 00:55 ET returned a healthy-LOOKING `1302 normalized rows, 1242 upserted, splits_summary written to 29/29 game_contexts` **for a slate with ELEVEN games**. 29 is 12-13's count. The overlap test CLAUDE.md prescribes settles it: archive game_ids captured in the last hour **0 of 12-14's 11, 29 of 12-13's 29**. Zero against today and total against yesterday = the scrape has not REACHED today's slate and no amount of asking conjures it. The CLAUDE.md hand pull that DID work was at **08:25 ET**, not 06:00. So the honest window is: 06:00 factors/prices/line movement/align **yes**, flow **no**; ~08:15 first useful flow; 10:24 the cron's own first capture. **Built:** `build_morning.py` (full chain, ordered prices -> context -> flow pull -> splits -> align -> board, with a per-column coverage read-out that names the time it read), `--flow-only` for the 08:15 top-up, `--skip-context` because `ncaab_game_context.py` takes NO date flag and always builds today, so running the chain off-hours would rebuild a finished slate and disturb its close prices. Verified end-to-end for 12-14: board written, 99,017 bytes. `run_build_morning.cmd` + `register_morning_task.ps1` are ready for 05:30 and 08:15; **NOT registered -- Andy approved the settle tasks, not these.** |
| **B355** | DONE 2026-12-14 (`2d9c502b`) -- all five in-season sports have a board on the shared template | **Three of five in-season sports have the whole factor data chain and NO board to render it.** ANDY 2026-12-14: *"eventually this becomes a all sport active thing - what we're doing with ncaab should be the standard for picks of the day and jerry game reads for users see"*. The data half is already universal: every one of NCAAB/NCAAF/NFL/NBA/NHL has `<sport>_odds_pull.py`, `<sport>_game_context.py`, `compute_align_status_<sport>.py` and `pull_externals_<sport>.py` on disk, and `build_morning.py --sports` now runs the chain for any of them (verified across all five). **The render is what is missing:** only `build_game_snapshot_page.py` (NCAAB) and `build_nba_snapshot_page.py` (NBA) exist -- NFL, NCAAF and NHL have none, so `build_morning` runs their chain and SAYS "no board exists" rather than failing on a script nobody wrote. **Do not port the NCAAB board by swapping table names.** It reads `ncaab_game_results`, `ncaab_game_context` and `ncaab_team_resolver` across 35 references, and football names its columns the other way ([[feedback_football_and_the_rest_name_columns_differently]]) -- the coverage read-out in `build_morning` hit exactly this and had to stop naming columns and start probing for them: `home_adj_oe` is a basketball efficiency column that does not exist on `nfl_game_context`, and selecting it by name 400s the whole read-out into one swallowed "check failed" line. Measured per sport on 12-13: NCAAB 29 games all columns 29/29; NFL 13/13 on spread, total, projected_*, flow, align; NBA 6/6 likewise; NHL 4/4 except `open_spread` 0/4 (puck line is stored elsewhere); NCAAF 0 rows (bowl season). **So the gap is a renderer, not data.** Separately, `generate_<sport>_game_reads.py` exists for all seven sports, so the Jerry-reads half of Andy's ask is already per-sport -- what is NOT yet universal is the factor BOARD those reads are justified from, which is the actual subject of this item. **NFL SHIPPED 2026-12-14** -- `build_nfl_snapshot_page.py`, written fresh rather than ported, and registered as `BOARDS['NFL']` so the 02:00 chain renders it (`test_morning_sport_flags.py` picked the change up on its own: it branches on `sport in BOARDS` and now checks the new script's REAL `--help` for `--date`/`--out`, which it passes). Verified by running it: 12-14 1 game / flow 1/1 / 8,852 bytes, 12-13 13 games / flow 13/13 / 84,241 bytes, `Sweat Stats` 39 and `madden` 0 in the HTML. **The port would have been silently wrong, and only one of the three reasons was the column naming B355 already warned about.** (1) `spread_cover` returns `'H'/'A'/'P'`, not `'home'/'away'`, so the ATS counters stayed at zero and the push case passed for the wrong reason -- caught by self-test, not by reading. (2) **NFL stores `close_spread` with the OPPOSITE sign convention to NCAAB.** Graded against the stored `spread_result` over 28 seasons, `(hs-as) - cs` matches **7,483/7,483 = 100.0%** and NCAAB's `(hs-as) + cs` matches 69.5%. A wrong sign convention is NOT 50/50: it agrees whenever the home team wins, which is most of the time, so it looks merely noisy and breaks exactly on the close games that decide a cover. The board now reads the stored `spread_result`/`total_result` instead of recomputing, negates for display (`DET -9.5` from a stored `+9.5`), and asserts `spread_cover` is NOT imported. (3) Pre-kick safety is its own question here: NCAAB's form writer is bounded by `game_date lt.{game_date}` so a late stamp is safe, but `refresh_nfl_team_features.py` loads season-to-date with NO bound, so a post-kickoff stamp means contaminated stats. `features_pre_kick(c)` returns None when either stamp is missing rather than guessing, and 12-13 correctly reads **0/13 pre-kick** (Sunday's features were refreshed after the games) against 1/1 on 12-14. **NHL SHIPPED 12-14** (`build_nhl_snapshot_page.py`, 23/23 then 32/32 self-test; `close_puckline` is a home handicap, printed RAW -- the OPPOSITE of NFL, which negates). **ALL THREE PORTED ONTO THE NCAAB TEMPLATE 12-14** (`3e365906`): `factor_doc_template.py` holds the stylesheet once and all four docs now hash to the same `<style>` (sha `cf191796ddb3`) with distinct per-sport `claude:search` tags. Markup translated, not restyled: `div.card`->`article.game`, `div.hd`->`header > .tip + h3 > .at`, `p.px`->`p.mkt`, `.tag ok/warn`->`.ok-pill`/`.warn-pill`, `td.bl + td.n.gm`->`td.win` + `td.who`, one flat table -> `.cols > .statwrap > table.st` with `tr.sec` bands and a `.side` rail. Factors filed under named sections (NBA 5, NFL 6, NHL 6) with an "OTHER FACTORS" catch-all so a new `FACTOR_ROWS` entry cannot vanish by not being filed. Published: NBA `Lzfm2szVNZXK11KatqgF7T`, NHL `FjqazdCzwqTpYXV9JhXkM8`, NFL `JBBHUe5QGLnExZrcdRJ81D`. |
| **B356** | PARTIAL (Sweat Card + POTD APPLIED and gating; THE SHARP STILL UNGATED -- 14b applied and gated nothing, 14c is the fix and is UNAPPLIED) | **The release gate was written on 12-10, never applied, and `_release` has no reader anywhere -- so every "draft" card rendered exactly like an approved one.** ANDY at 00:17 ET: *"i see a sweat card in app that was produced through workflows why if i asked that i want to buy off every morning on sweat card, POTd, and the sharp"*. **The Python half worked.** The engine built `sweat_card_2026-12-14` and `sharp_card_2026-12-14` at 23:03-23:06 ET on 12-13 and BOTH carry `_release={"state":"draft"}`; hand-curation also held the receipts, so no engine pick entered the ledger. **The server half never shipped.** `20261210a_sweat_card_release_gate.sql` was written for this exact request and was never applied -- measured live, `get_todays_sweat_card()` returns the row with `_release {"state":"draft"}` INTACT, 2 picks and a `potd`. And `_release` has **zero readers**: `grep -rn _release app/*.tsx` = 0, and the only Python consumers are `apply_owner_card_to_blob`'s own read-back and the lock's self-tests. A marker nobody reads is not a gate. **Correction to 20261210a's own note:** it says the POTD is a direct select needing a client change -- `app/index.tsx:7421` now reads `supabase.rpc('get_todays_potd')`, so POTD IS gateable server-side. `20261214a_potd_release_gate.sql` does that, returning the row rewritten to the app's EXISTING `noPlay` held state (a path proven to render, because a stale `noPlay` is what put REST DAY over real picks on 12-11/12-12) rather than returning nothing, which is untested ground. **A trap found on the way:** `apply_owner_card_to_blob.py` stamped `mark_live` on the Sweat Card (~318) and the Sharp (~569) but **NOT on `best_bet`** -- gating POTD on `_release` without fixing that would have held Andy's OWN pick. `bb = mark_live(bb, 'Andy', 1)` added in the same commit. `anchor='manual_owner_pick'` was deliberately NOT reused as the gate key: it records who WROTE the pick, not that it is approved, and it would leave the three surfaces gated on three different things. **STILL OPEN -- The Sharp.** It is a raw `.from('jerry_cache').eq('cache_key', 'sharp_card_<today>')` (`app/index.tsx:11045`), so no RPC can gate it. Options: give it a `get_todays_sharp_card()` RPC plus a client change (protects only updated installs), or an RLS policy on `jerry_cache` (server-only, but service-role readers bypass RLS so the pipeline is unaffected -- needs care, `jerry_cache` has many consumers). **BOTH MIGRATIONS ARE UNAPPLIED: there is no psql, no Supabase CLI and no exec_sql RPC in this environment, so Andy applies them in the SQL editor.** Each carries its own VERIFY block. **APPLIED 2026-12-14 (10a + 14a) and verified live by read-back:** the Sweat Card RPC returns `_release_held` with `top_8`, `unified_top_picks` and `potd` ALL GONE while `yesterday_recap`, `tier_rates_30d` and `audit_roll_up` stay PRESENT -- the record survives, the forward picks do not; the POTD RPC returns `noPlay: true`, `reason: 'awaiting owner approval'`, 5 keys, no `leanDisplay` and no `anchor`. The step-2 verify (stamp today's row live to prove the gate OPENS) was deliberately NOT run -- it would briefly publish the engine's PIT +6.5 to anyone loading the app in that second, which is the exact complaint. The open path gets proven by the first real owner card. **Sharp closed by RLS, not an RPC** -- `20261214b_sharp_card_release_gate_rls.sql`, because `app/index.tsx:11042` is a raw `.from('jerry_cache')` select and an RPC would need a client change, which protects only updated installs. Three facts checked rather than assumed: (1) `SUPABASE_KEY`'s JWT role claim is **`service_role`**, which Postgres exempts from RLS, so every pipeline reader of `jerry_cache` is untouched; (2) the Sharp payload holds NO record (`items`, `count`, `cold_state`, `config_version`, `generated_at`, `_release`) -- its record comes from `daily_surface_records` at `app/index.tsx:11128` -- so unlike the Sweat Card the row can be hidden outright; (3) the client already handles an absent row, `(cacheRow?.data?.items || [])`, so it renders an empty Sharp and not a crash. **The subtle part is why it REPLACES `anon_read` instead of adding a policy:** Postgres ORs permissive policies, so a second policy would subtract nothing while 20261021c's `USING (true)` still admitted every row -- the migration would apply, report success and gate nothing. **AND THEN IT DID EXACTLY THAT. APPLIED 2026-12-14, GATED NOTHING.** Measured with the ANON key the moment Andy applied it: `sharp_card_2026-12-14` carries `_release=draft` and anon still reads **1 row**; a purpose-written probe `sharp_card_2999-01-01` with `state=draft` also read 1. The header above warned about this trap in its own words and fell into it anyway, because it checked for the ONE policy NAME it knew (`anon_read`) instead of enumerating what was on the table. **There were two permissive SELECT policies.** `public_read ... USING (true)` comes from `20260716_enable_rls_public_content.sql:27` and is re-created by `20260817_rls_tighten_service_role_only.sql:38`; `20261021c` drops and creates only `anon_read`, so `public_read` survived every later tightening, and `USING (true) OR <narrow>` is `true`. **"RLS is off" was ruled out before a policy was blamed** -- same anon key, same minute: `prompt_templates` `is_active=false` reads anon 0 / service 9, `is_active=true` reads 16/16, `user_note_dispatch_log` 0/10, `user_consent` 0/116. `prompt_templates` carries the same KIND of narrowed `anon_read` (`USING (is_active)`) and it works, which gave a falsifiable prediction: if the second policy is the cause, then `prompt_templates` must NOT appear in 20260716/20260817's table list while `jerry_cache` must appear in both. Checked -- 0 occurrences and 2. **Fix is `20261214c_jerry_cache_drop_second_read_policy.sql`, UNAPPLIED, and it drops BY ENUMERATION, not by name**: a DO block reads `pg_policies` for every PERMISSIVE SELECT/ALL policy on `jerry_cache` that is not scoped to `service_role`, drops each, RAISEs what it actually dropped, then creates exactly one narrow policy -- so the next migration that leaves a differently-named policy behind cannot repeat this. **The open path is now testable at zero exposure**, which 14b's step 4 could not do: two service_role probe rows (`game_id LIKE 'rls-probe-%'`) sit at `sharp_card_2999-01-01` (draft) and `-02` (live), keys the client cannot reach because it matches `cache_key` exactly; anon must read 0 and 1 respectively, then both rows get deleted. A third probe (`sweat_card_2999-01-01`) was deleted at once -- `RecapStrip.tsx:111` scans `ilike 'sweat_card_%'` desc limit 30 and it would have silently eaten a day of NFL's record window. **A SEPARATE LEAK, NAMED NOT FIXED:** 20261210a/20261214a gate inside their RPCs, so the app cannot DISPLAY unapproved picks -- Andy's actual ask -- but anon can still select `sweat_card_<today>` from the table and read `top_8`/`potd` out of `data`. Hiding that row is not the fix (RecapStrip needs it for the record, which is why 20261210a strips keys instead of dropping rows); closing it means splitting the record out of the card payload. **14c APPLIED 2026-12-14 and the Sharp gate now WORKS -- verified with the anon key, all five cases: today's draft 0, a probe stamped live 1 (the open path, proven without publishing a real pick), 12-10 before the boundary 1, `sweat_card_<today>` 1, service_role still 1.** **And it hid 335 rows it was never aimed at.** `jerry_cache` all rows read anon 9022 / service 9358 = 336 hidden, while `cache_key LIKE sharp_card%` read 102/103 = exactly 1 hidden. The other 335 all have `cache_key IS NULL` -- per-game narrative rows from an older `game_id='<md5>_<date>'` scheme, newest 2026-06-06. For them the predicate is not FALSE but **NULL** (`NULL LIKE ...` -> NULL, `NULL AND NULL AND true` -> NULL, `NOT NULL` -> NULL) and RLS admits a row only when the policy is TRUE. **A default-deny predicate over a nullable column must be TOTAL** -- a three-term AND on a nullable column is three-valued, not boolean, and `NOT` does not rescue it. **Measured impact today: none, and that was checked rather than assumed** -- the only client path reading those rows is `app/index.tsx:8179` (`.eq('game_id',...).eq('sport',...).single()`, the per-game Jerry narrative cache), it is in a try/catch and gated on `ageMin < 480`, so every six-month-old row was ALREADY discarded by that gate, and nothing has written a NULL cache_key row since 2026-06-06. Dormant, not an outage -- fixed anyway in **`20261214d_jerry_cache_null_safe_gate.sql` (UNAPPLIED)**, which COALESCEs the hidden-test to FALSE so unknown means readable, because the next game_id-keyed write would have been invisible to the app with no error. `mlb_pipeline/verify_jerry_cache_rls.py` is the standing check: five key cases plus three count invariants, anon-key only (it asserts the JWT role claim is `anon` and refuses to run otherwise, since service_role bypasses RLS and would be a false pass), and the 2999 probe rows SKIP when deleted instead of reporting a missing fixture as a failure. Pre-14d it reads 2 FAIL on exactly the two NULL counts and PASS on `sharp_card_% = 102`, the invariant that must not move. |
| **B357** | OPEN -- RE-MEASURED 2026-12-14 from the CORRECT table | **Prop tiering per sport: MLB's ladder works, NFL's is inverted at the top, NBA has only three rungs but its LEAN rung is a real edge, NHL has no tiering at all and its single bucket loses.** ANDY 2026-12-14: *"why are nba props landing on sweat card before have they been performing... the multitude of props... needs to be more data driven and selective, i.e a few love props per game. MLB i feel like was solid"*, then *"your prop take is terible and not crroect. You dont look in right palces for half the shit i bring up and bring me false results"*. **He was right and this entry is a rewrite.** My first pass measured `prop_jerry_reads.call_verdict` and reported "NBA has ZERO PRIME/STRONG/BACK/FADE" and "NHL has never said yes". `call_verdict` is a NARRATIVE artifact and is NULL-dominated; **the conviction system lives on `<sport>_pipeline_props.tier` / `.conviction`**. Measured there, graded W/L, every n stated: **NBA** LEAN 6,337-5,142 (**55.2%, n=11,479**), COVERAGE 20,069-20,219 (49.8%, n=40,288), SKIP 1,931-3,105 (38.3%, n=5,036) -- so **NBA props ARE performing**; what is true is that NBA has no PRIME or STRONG rung at all, only COVERAGE/LEAN/SKIP. **NHL** one single tier, COVERAGE, 32,730-38,322 (**46.1%, n=71,052**) -- not a small sample and not a tiering gap but the absence of tiering, and the one bucket loses; near Andy's own `<45% -> fade the other side` rule in reverse. **NFL** PRIME 201-218 (48.0%, n=419), STRONG 980-954 (50.7%, n=1,934), LEAN 1,104-1,019 (52.0%, n=2,123), LIGHT 924-847 (52.2%, n=1,771), COVERAGE 282-587 (32.5%, n=869) -- **the ladder is INVERTED at the top**: the two highest rungs grade below the two lowest. **MLB** PRIME 1,965-709 (**73.5%, n=2,674**), COVERAGE 1,628-1,077 (60.2%, n=2,705), STRONG 885-651 (57.6%, n=1,536), LEAN 2,291-1,769 (56.4%, n=4,060), SKIP 10,916-14,263 (43.4%, n=25,179) -- monotone where it counts and the top rung pays, which is exactly Andy's "MLB felt solid". **On the original question:** the 19 NBA prop receipts ever written to `surface=sweat_card` grade 3-9 (25.0%, n=12) with 5 VOID and 2 pending; every one is an UNDER and 13 of 19 are `pra_under`; tiers split 9 COVERAGE / 10 LEAN. Against baselines of 49.8% and 55.2%, **n=12 is noise, not evidence** -- the carding question is about tier mix and prop-type concentration, not about NBA props being unproven. **What I got wrong, kept here so it is not repeated:** (a) measured `call_verdict` instead of `tier`; (b) an earlier count called 33,609 NBA prop receipts "ungraded" when the counter simply missed `NO_ACTION` (99.2% of rows), the case-mismatch trap already in CLAUDE.md; (c) reported `PLAY 0` for a verdict label that does not exist. **Still worth resolving:** the same NBA picks read 131-111 (54.1%, n=242) in `prop_jerry_reads` and 119-125 (48.8%, n=244) in `public_receipts` -- similar n, opposite side of 50%. **NOT STARTED -- Andy asked only that it go on the list; he called it "a whole thing that needs to be done right".** The shape he described is selectivity: a few conviction props per game. The data says the levers are a PRIME/STRONG rung for NBA, any tiering at all for NHL, and fixing NFL's inversion before trusting its top tier. |
| **B358** | OPEN -- MEASURED 2026-12-14, nothing built | **Every game read should carry a take; "no play" belongs only to the curated surfaces.** ANDY 2026-12-14: *"every jerry game read should have a take and no play should happen but with that being said what is proposed on the sweat card sharp and ledger are essentially our high confidence plays given the promotion on home screen... every game should be like hey this what we see and this is what we think based on all this tracked and accurate information... Provide information better than any other app of situational, money flow, external handicapper with their records etc... the key feature sweat card sharp should be curated and specific to real thought out edges"*. He flagged it may lean into the conviction tiering system. **Two products, two denominators: universal coverage WITH a stated take, and a short curated slate of real edges.** **Coverage is already there -- measured, it is 100%.** 2026-12-14: NCAAB 11 games / 11 reads, NFL 1/1, NBA 11/11, NHL 5/5. 2026-12-13: NCAAB 29/29, NFL 13/13, NBA 6/6, NHL 4/4. So this is NOT a coverage build. **Two real gaps instead.** (1) **A minority of reads state no side**: `jerry_reads.call_side IS NULL` on NCAAB 472/1,762 (26.8%), NCAAF 164/962 (17.0%), NBA 61/432 (14.1%), NFL 10/262 (3.8%), NHL 16/627 (2.6%), MLB 21/828 (2.5%), UFC 113/153 (73.9%). Pre-tip on 12-14, NCAAB rendered a side on 8 of 11 and NBA on 10 of 11. That is the literal "no play" he wants gone. (2) **`call_verdict` is unused at the game-read level** -- NULL on NCAAB 1,762/1,762, NCAAF 962/962, MLB 828/828, NHL 627/627, NBA 432/432, UFC 153/153, and NFL carries only 16 non-NULL of 262 (STRONG 8, COVERAGE 4, BACK 3, LEAN 1). The column exists and is essentially empty, so a game read currently has a side but no conviction. **That is the hook for the tiering he named**: the ladder already works in props (`prop_jerry_reads`: MLB PRIME 1,396 / STRONG 886 / BACK 716 / LEAN 1,552 / FADE 695) -- game reads just never adopted it. **The honest tension to settle before building:** forcing a take on every game means publishing takes on games with no edge, so the conviction tier is what keeps that from diluting the brand -- a LEAN on a coin-flip game must read visibly differently from a Sweat Card play, and the records must be reported on SEPARATE denominators or the curated hit-rate gets dragged toward 50% by design. Relates to B357 (prop selectivity, same "be selective where it counts" theme) and to the surface-record split already in `daily_surface_records`. **NOT STARTED -- Andy asked only that it go on the list.** |
| **B359** | OPEN -- MEASURED 2026-12-14, nothing built | **"Get the Ladder on a run" means loosening the qualifier, not scheduling anything -- it is event-driven and currently waiting.** ANDY 2026-12-14: *"would love to close gap and get ladder on a run"*. State read live: `ladder_state` is `status='waiting'`, `active_rung_id=NULL`, `current_streak=0`, `longest_streak=5`, `last_result='Loss'`, `note='Waiting for the next qualifier'`, last updated 2026-12-14T06:02Z. `ladder_rung` holds 70 rows; the last three qualifiers were 2026-12-13 NFL (Kyren Williams Over 6.5 rush attempts, -101), 2026-12-10 NBA (Landry Shamet Under 15.5 PRA, -111) and 2026-12-08 NCAAB (Penn St. +8.5, -110). **So the Ladder is not stalled by a cron or a bug -- it is a state machine that only advances when a qualifier is found, and roughly one is found every 2-3 days.** A "run" therefore depends on (a) how strict the qualifier is and (b) hit rate once on the ladder; `longest_streak=5` says runs do happen. **To do:** read the qualifier definition, measure the qualify rate per slate and the per-rung hit rate with n, and decide whether to loosen. Do NOT "fix" it by scheduling a job. |
| **B360** | OPEN -- DECISION DUE BEFORE THE APPLE UPDATE | **Keep The Fade as-is, or change it, before the pending Apple release -- its live-season sample is under break-even.** ANDY 2026-12-14: *"asses if we [keep] fade as is beacuse an app update for apple usrwrs is due"*, then *"I dont thin you are lookign at the fade data correctly"* -- he was right, see the correction logged in B357. **The Fade is a public-fade SIDES product**, `jerry_cache.fade_<date>` written by `generate_the_fade.py:1301` and read by `app/index.tsx:11350`; it is NOT `prop_jerry_reads.call_verdict='FADE'`, which is a different artifact. 55 daily keys back to 2026-10-19; **MLB does not appear in it at all**. `surface=fade` receipts: NBA 57-60 (48.7%, n=117), NCAAF 46-30 (60.5%, n=76), NHL 16-14 (53.3%, n=30), NFL 11-12 (47.8%, n=23); total **130-116 = 52.8% (n=246) against a 52.38% break-even at -110**, and the payload's own `record` reports **units -0.33** on 240 graded. **The split that decides it: the two sports still in season grade 68-72 = 48.6% (n=140), while the 58.5% (n=106) holding the headline up comes from NCAAF and NHL, whose last fade receipts are 2026-12-05 and 2026-10-28.** The payload is honest about itself -- `backtest.caveat`: "CI includes the 52.38% breakeven and the holdout is 38 plays. Direction is consistent; magnitude is not settled", CI95 [49.4, 67.7], filter `min_public_pct=65`, markets rl/spread/total, moneyline excluded because break-even moves with the public price. **Also: the newest key is `fade_2026-12-13` -- no `fade_2026-12-14` exists, so today's Fade never generated. Check whether that is the cron or an empty qualifying set before reading anything into it.** Options to put to Andy: ship as-is, raise `min_public_pct`, scope it to the sports that carry it, or hold it out of the release. |
| **B362** | FIXED 2026-12-14 (`3e365906`) | **`.warn` was emitted by all four factor boards and defined by none of them, so the docs' most load-bearing disclaimers rendered as plain body text.** The NCAAB doc uses `<p class="warn">` five times -- including *"No clean forward evidence exists yet"* and the clean-graded-sample caveat that tells Andy nothing on the page is usable yet -- and the template's stylesheet defined only `.warn-pill`, which does not match `class="warn"`. **An undefined CSS class fails silently: there is no error, no console warning, and the page renders, just without the emphasis that marks a caveat as a caveat.** It cannot be found by looking at the page and it was not found for however long it has been there; it surfaced only from extracting every `class="..."` token the four generators emit and subtracting the template's selector set (NBA 2 undefined, NFL 5, NHL 6, **NCAAB 2**). Fixed by defining `.warn` (warn-bg panel, warn left border, full-ink text -- the `--warn`/`--warn-bg` variables already existed and were used only by the pills) and `.sub`. **Standing check worth keeping:** diff emitted classes against defined selectors whenever a generator's markup changes; the vocabulary drifts silently in exactly the direction that loses emphasis. |
| **B363** | FIXED 2026-12-14 (`3e365906`) | **The NFL and NHL boards printed American moneylines without a sign, so a +237 underdog rendered as a bare `237`.** Both rails formatted through `num(v, 0)`, which does not sign; NBA used `f'{v:+.0f}'` and was already right. On the NFL card that put `PIT 237` next to `JAX -290`, where the only visual cue that PIT is the dog is the absence of a minus -- on a doc whose whole job is to let a price be read at a glance. Fixed with a local `_ml()` that emits `{v:+.0f}` and an em dash for NULL. |
| **B364** | CLOSED 2026-12-14 -- NOT A DEFECT, filed so it is not re-raised | **"Owner tier is lost on receipts" is wrong; the declared tier is diverted, not dropped, and I queried it through the wrong column twice.** `log_owner_card.py:546` hardcodes `'tier': 'COVERAGE'` and writes the declared tier to `audit.owner_tier`. `OWNER` is not in the receipts tier vocabulary at all -- enumerated since 11-01: `COVERAGE 845 · LEAN 87 · NULL 44 · SKIP 9 · STRONG 8 · LIGHT 5 · PRIME 2`. All 12 of today's owner receipts carry `audit.owner_tier=OWNER`, `declared_by=Andy`, `verified_pre_tip=True`, and `audit` is SET-ONCE so it cannot be rewritten after publication. **The query path is the jsonb filter, never `tier`:** `tier=eq.OWNER` -> 0 rows, `audit->>owner_tier=eq.OWNER` -> 12, `audit->>declared_by=eq.Andy` -> 12. Owner-declared record, deduped from 163 receipts to 98 distinct plays (each play writes two receipts, one per surface): **63-29 = 68.5% on n=92**, 6 ungraded; NCAAB alone 60-28 (68.2%, n=88), NFL 3-1, NBA 0-0 pending. Results come back mixed-case (`WIN`/`Win`, `LOSS`/`Loss`) -- normalise before counting. |
| **B365** | FIXED 2026-12-14 (`d77614cb`) | **The Sweat Card published the operator's own notes to users, naming the owner and five sportsbooks.** ANDY: *"saw somehting on sweat card where it says ANdy called it that needs to go na dnot ahppen again"*. `narrative_hint` renders verbatim on the home screen (`app/index.tsx:14442`, one italic line under each pick) and is fed from the `why` field of the hand-written owner card -- where the operator writes notes meant for the operator. Today's live card read: *"POTD. Andy called it at -8.5 (-120 FanDuel) ... Verified in line_history: -8.5 was last captured 04:47Z at betmgm/fanduel"*. **ALL SIX picks were leaking, not just the POTD** -- between them they named nine books, the owner three times, `line_history`, and "relogged ... was refused". **This was the SECOND time on this exact field:** Andy killed "Owner pick" off it on 12-13 and that fix was a PREFIX STRIP, which only removes what somebody enumerated and publishes the rest silently, so nobody learns the wording was wrong. `public_text_guard.py` now REFUSES and names the token: the owner's name, 40 book spellings (the union of every book in `line_history` and every book token in this codebase, plus the display forms a person would type), internal table and script names, process words, and the pre-rebrand name. 23/23 self-test built around the real sentence that shipped. **Two paths, because `audit.why` on a published receipt is IMMUTABLE:** operator-supplied text (`--narrative`, `--hints`) is a FATAL refusal, since it can simply be rewritten and retried; receipt-sourced wording is DROPPED with a loud warning and never published, because a fatal refusal there would deadlock the card forever on any receipt already written with operator notes. New `--hints` flag takes `{pick_label: one-line reason}`. Live card re-verified clean on all three surfaces: 0 violations. |
| **B366** | FIXED 2026-12-14 (`d77614cb`) | **The POTD write-up was 2,356 characters that mostly restated the card below it, and it got the date wrong.** ANDY: *"i dont love POTD write up it isnt great alot of words not syaing much to users. shorten make better, then it lists all the plays inw rite upw hent hey are below on sweat card"*. Rewritten to 814 chars: the play, the two factors behind it, where we got in on the number, and what beats it. **The whole "### The rest of the card" section is gone** -- it enumerated all six plays with prices, which the Sweat Card already renders directly beneath the narrative, so the user read the same six lines twice. **It also said "Monday 15 December" for a 2026-12-14 slate.** Root cause is the documented trap: `game_time_et` STORES UTC, so this game's `2026-12-15T00:00:00+00:00` is 7:00 PM ET on the 14th, and reading the stored date as a calendar date moves the whole write-up a day late ([[feedback_game_time_et_stores_utc]]). Every claim in the replacement was re-verified against `ncaab_game_context`: matchup, `close_total` 130.5, and both factors favouring the home side (free-throw rate 48.6 vs 45.4, offensive rebounding 37.5 vs 26.9 -- both gaps clear the table's calling thresholds). |
| **B367** | **WRONG — RETRACTED 2026-12-14.** I reported "the prop surface does not grade" off `public_receipts.result` and it was the wrong table and the wrong reading. ANDY: *"Ensure you ar elooking in the right place because i think you ar enot"* -- he was right. **`NO_ACTION` means PASS, not a failed grade** (`grade_prop_jerry_reads.py:11`: "For PASS verdicts: result = NO_ACTION (Jerry didn't bet)"), so 13,672/13,737 NO_ACTION mirrors `prop_jerry_reads` being 20,086 PASS of 20,197 -- which is itself the **measured** `prop_cell_allowlist` suppressing non-allowlisted (prop_type, tier) cells, with its own ROI/split-half receipts in the module docstring. All 64 PRIME demotions are correct: NFL PRIME is the WORST bucket at 48.5% / -8.4% ROI (n=239). `'void' -> 'NO_ACTION'` is also deliberate and documented. And the "~19h before kickoff" stamp is correct -- a PASS needs no game to resolve. **Verified no outcome is lost:** exact `source_id` join over 13,711 receipt/read pairs returned **0** real outcomes stamped NO_ACTION, and all 6,496 NO_ACTION-over-ungraded rows are PASS. (My first join compared `public_receipts.source_id`, which is **text**, to `prop_jerry_reads.id`, which is **int**, matched nothing, and printed a vacuous "0" -- see [[feedback_two_tables_two_key_spaces]].) **Superseded by B368, which is the real and much smaller defect.** |
| **B368** | FIXED 2026-12-14 | **A fixed backfill window cannot catch a variable source lag, and 10 actionable reads were stranded forever because of it.** `grade_prop_jerry_reads.main()` grades yesterday + `backfill_days` (default 3), which assumes the source props row resolves within four days of the game. `nba_pipeline_props` for 2026-11-05 carries `resolved_at` **2026-11-15T08:15Z -- ten days late**. By then the grader had not looked at 11-05 for six days and never would again, so 10 NBA LEAN reads (ids 215515-215557, `ast_under`/`pra_under`) sat at `result=NULL` permanently while **all 348 of their source rows were graded 175-173**. Every record counting `prop_jerry_reads` was missing them. **Fix:** new `--sweep` asks the table which `(sport, game_date)` pairs still hold an ungraded ACTIONABLE read and grades those however old, instead of trusting a window; wired into `mlb_pipeline.yml` after the normal grade. PASS reads are excluded on purpose -- 30,190 carry a NULL result, they grade to NO_ACTION, and sweeping them is 30k writes that move no record (`--sweep-include-pass` if ever wanted). Applied: the 10 graded **4-6**, each verified against its source `final_value` (Bane `ast_under` 3.5 on a final of 0 -> Win; Draymond `ast_under` 6.5 on 11 -> Loss), read back, and the open-pair count is now **0**. **Second defect found in the same step and also fixed:** `.github/workflows/nfl_pipeline.yml:1822` has run `grade_prop_jerry_reads.py --sport NFL` since the NFL surface shipped, but argparse **had no `--sport` flag** -- every run exited **2** on "unrecognized arguments" before grading anything. GitHub runs `run:` blocks under `bash -e`, so that non-zero exit also aborted the rest of the step, meaning the two `aggregate_daily_records.py` calls below it never executed either; `continue-on-error: true` hid all of it. `--sport` now exists and validates against `PROPS_TABLE`, printing a warning instead of crashing on an unregistered sport. [[feedback_zero_audit_rows_prove_a_guard_never_fired]] -- a call site that always errored is a guard that never fired. **SCOPE CORRECTION 2026-12-14 (Andy: *"Are you sure NFl gradin step didnt run or are you wrong again"*)** -- he was right to push. The step really did exit 2 (verified by running the pre-fix script with the workflow's exact argument: `error: unrecognized arguments: --sport NFL`, exit 2), but reporting that as "the NFL grading step has never run" implied NFL grading was broken, and **it never was**. `mlb_pipeline.yml` calls the grader with **no** `--sport`, and `main()` loops every sport in `PROPS_TABLE`, NFL included -- so NFL was always covered there: **7,842 of 7,915 reads graded**, the 73 open being 12-14 plus unplayed 12-17/19/20, and NFL `surface_records` fresh at 91 rows across 21 surfaces. The real cost of the crash was narrow: the lines after it in that one workflow, which duplicate rolls that run in three other places. **The lesson is the recurring one** -- I measured a mechanism (a step exits 2) and announced an impact (the surface does not grade) without measuring whether a single number moved. Same error family as B367. |
| **B369** | FIXED 2026-12-14 | **28 NFL prop grades were flatly wrong on one slate, and a grading rerun could never have fixed them.** Andy: *"now rerun the nfl grading for the season"*. The sweep found **0 open (sport, date) pairs** -- the season was already fully graded -- so instead every one of the **7,842** graded NFL reads was re-derived from its source `nfl_pipeline_props` row. **3,302 agreed; 28 did not, every one on 2026-09-13**, with `prop_type`, `direction` AND `prop_line` matching the source exactly. Two families: **17 stamped `UNGRADEABLE`** that the source later graded (9 Win / 8 Loss), and **11 exact inversions** (5 Win->Loss, 6 Loss->Win). They were publicly visible and plainly wrong on the Receipts screen: `Jared Goff OVER 33.5 pass_attempts` stored **LOSS** on **39** attempts; `Aaron Rodgers OVER 31.5 pass_attempts` stored **LOSS** on **40**; `C.J. Stroud UNDER 19.5 pass_completions` stored **WIN** on **26**. **A rerun cannot touch them** -- `grade_prop_jerry_reads` only selects `result=is.null` and all 28 held a non-null result, which is precisely why they survived every nightly run for three months. Corrected directly in both stores (28 `prop_jerry_reads` + 28 `public_receipts`, the latter also gaining the `actual_value` it had been carrying as NULL so the receipt now shows the number). **Verified by read-back:** full-season re-derivation now returns **3,330/3,330 agree, 0 mismatches**, and `UNGRADEABLE` is **0** across NFL in both tables. All 17 `UNGRADEABLE` rows in NFL history sat on that single date and the other 47 dates re-derive clean, so this is contained -- but **the cause is NOT identified**: `capture_mode='reconstructed' `covers 7,714 of 7,749 NFL prop_jerry receipts, so it explains nothing, and no other structural marker separates the 28. Not called a live bug, not called closed either. |
| **B370** | FIXED 2026-12-14 (rollup added; UI tile NOT wired) | **`prop_jerry` is graded, published, and rolled up by nothing -- 0 rows in `surface_records` across every sport.** Found while checking whether the B369 corrections moved a user-visible number. They did not, because there is no aggregate to move: `prop_jerry` is **absent from the `SURFACES` registry** in `compute_surface_records.py:1895`, while the table holds **7,749** NFL prop_jerry receipts of which **3,218 are graded (1,640-1,578)**. This is the exact pattern B74a fixed for `game_read` -- *"The record already existed and was already graded, it was simply never rolled up"* -- recurring on a second surface, and `pick_game_read`'s own docstring still lists `prop_jerry` among the 34 surfaces `surface_records` supposedly held, which is no longer true. Note the NFL `prop` / `prop_lean` / `prop_strong` / `prop_prime` / `prop_coverage` surfaces are **not** this record: they read `nfl_pipeline_props` by tier, a different denominator from Jerry's read, and conflating them is the `sweat_card`-vs-`The Sharp` mistake in a new place ([[feedback_sweat_card_vs_sharp_card]]). Decide whether prop_jerry should roll up before trusting any "Prop Jerry record" shown anywhere. **FIXED:** `pick_prop_jerry()` added and registered in `SURFACES`. Reads `public_receipts` (the frozen published claim) rather than re-deriving from `prop_jerry_reads`, same rationale as `pick_game_read`. **Four gates, and they decide the whole number** -- cumulative, measured 2026-07-31..12-13: all classifiable 5027-4221 54.4% **-162.86u**; drop `tier=SKIP` (-950) 4657-3641 **+95.14u**; drop `conviction=0` (-993) +122.59u; drop `call_verdict=PASS` (-205) +149.26u; drop odds outside [-300,+150] (-314) **3835-2951 = 56.5%, +139.73u, ROI +2.06%**. So **a naive rollup of everything graded would have published a LOSING record for a winning surface** -- `SKIP` alone is 950 rows at **370-580 (38.9%)**, and a SKIP is a prop the system decided NOT to play. Each gate already exists elsewhere in this file (conviction-0 = `pick_game_read`'s "withdrawn"; the odds band = `_pick_prop_tier`; PASS = [[feedback_no_action_means_pass_not_a_failed_grade]]). Units are NOT approximate here, unlike `pick_sweat_card`: **6,679 of 6,786 rows carry a real `pick_odds` (98.4%)**. Verified: picker output matched an independent query exactly, and 17 rows landed (`ALL` lifetime 3835-2951 = MLB 2305-1479 + NFL 1524-1467 + NBA 6-5). **READ THE PER-SPORT SPLIT:** MLB **60.9%, +256.33u** vs NFL **51.0%, -116.44u** -- the pooled 56.5% hides two surfaces that disagree, the trap already recorded at `compute_surface_records.py:1377`. NBA is n=11, below the n>=30 gate. **STILL OPEN -- the app does not render it.** `fetchSurfaceRecords` does `select('*')` so the rows are in the map as `<sport>|prop_jerry|<window>`, but the Receipts hero requests only `surfaceData('sharp')` + `surfaceData('prop')`, and `'prop'` is the `<sport>_pipeline_props` tier record, a different denominator. A Prop Jerry tile is a product decision (and publishing a pooled number would misrepresent the MLB/NFL split), so it was NOT wired unasked. |
| **B371** | FIXED 2026-12-14 (data); client gap OPEN | **B366 rewrote the POTD write-up in the store nobody reads.** ANDY: *"the POTD wirte up is still trash, It basically give s the user nothing on why UT martin was the pick"*. He was right, and B366 is why I did not catch it: that fix put 814 good characters into `sweat_card_<date>.potd_narrative` and **never touched `best_bet_<date>.data.narrative`, which is the POTD the app actually SHOWS** -- the exact trap already written down at [[feedback_one_pick_lives_in_four_stores]]. Read side by side on 12-14 the two stores disagreed completely: sweat_card held the B366 text, best_bet held *"the model assessment lands at 55 conviction... **without additional statistical detail in the facts block to isolate the driver**, the conviction level itself signals there is substantive backing here"* -- a write-up whose own text admits it has no reason in it, shown to every user. **Root cause of that sentence:** `app/index.tsx:7443` regenerates the narrative client-side whenever `data.narrative` is empty, and its prompt (7455) has sport branches for **MLB, NBA and NHL only** -- no NCAAB. So an NCAAB POTD is handed nothing but matchup, sport and a Sweat Score while being instructed *"You HAVE all the data you need below, do NOT say you lack data"*. It is the same defect `generate_potd_narrative.py` already fixed server-side on 2026-10-21 ("THE NBA POTD'S FACTS BLOCK WAS BASEBALL"), recurring in the client. **In December most POTDs are NCAAB, so this fires most nights.** Fixed for 12-14 by writing a factor-grounded 1,445-char narrative to BOTH stores via `apply_owner_card_to_blob.py --narrative` (which does write `bb['narrative']`, at line 563 -- B366 simply never passed the flag), verified by read-back as byte-identical in `best_bet.data.narrative` and `sweat_card.potd_narrative`, with the old phrase absent from all three fields. Every one of its 18 numbers was checked against `ncaab_game_context` first (eFG 53.3/46.1, offensive rebounding 37.5/26.9, adj-EM gap 9.28, three projections 10.12/10.2/10.4, turnover rate 21.1/17.9, SOS rank 318). **It also caught a stale number:** the live text said the total was 130.5 when `close_total` had moved to 131.5 (captured 22:57Z). **Second fix in the same pass:** all SIX plays on the card were showing users NO reason at all -- every `narrative_hint` was being dropped by `public_text_guard` because the receipt wording names books ("betmgm", "fanduel", "andy"), which the dry run prints as *"the card shows no reason for this pick"*. Six grounded one-liners supplied via `--hints`, all guard-clean, all verified attached to the right `label` in `top_8`. **STILL OPEN:** the missing NCAAB branch in the client prompt at `index.tsx:7455`. It is harmless while a narrative is present, and writes a content-free write-up any night one is not. |
| **B372** | FIXED 2026-12-15 | **The POTD write-up never saw the factor doc's numbers, and argued from the conviction score instead.** ANDY: *"You not connecting the dots from the data from factor doc to use for the write up for the POTd is baffling to me be better, be smarter"* and *"writing a shit wirte up for the POTD is cop out by saying only 55 conviction, thats retsraded"*. Three causes, all in `generate_potd_narrative.py`. **(1) A UTC timestamp sliced to a slate date -- this is the one that emptied the block.** `_load_sport_ctx` keyed the context row on `commence_time[:10]`; that field is a real UTC instant, so a 7:00 PM ET tip is stored `00:00` UTC the NEXT day and it queried `game_date=2026-12-15` for a 12-14 slate. **Zero rows**, and its bare `except: return {}` handed `build_football_prompt` an empty context -- losing the market, total, moneylines and **all eighteen factor columns**. Measured across stored POTDs: **7 of the 13 non-MLB payloads with a usable timestamp were mis-dated, including 6 of 8 NCAAB.** Afternoon tips were unaffected, which is why it survived. Now converts UTC->ET first, retries undated and accepts only on a **unique** team pair, and logs both misses instead of swallowing them. **(2) The sport-neutral facts were the wrong column names.** The block looked for `home_net_rating`, `home_pace`, `elo_home`, `home_rest_days`; NCAAB stores `adj_oe`/`adj_de`, `tempo`, and had no rest on this slate -- **four of five resolved to None**. `_load_sport_ctx` pulls `select=*`, so every factor the nightly doc prints **was already in the dict** and the prompt simply never named one. New **`ncaab_factors.py`** is now the single owner of the thresholds, labels and fact lines, imported by **both** `build_game_snapshot_page.py` (its `T_*` literals now come from it) and the write-up, so the two cannot drift. Facts block went from **5 lines to 23**. **(3) Conviction was the only thing left that sounded like evidence**, so the model used it. Conviction, tier and sweat score are now labelled model outputs in the block and **banned as reasons by rule 11**; rule 12 requires the strongest factor **by its actual gap** plus the factor that argues **against** the pick. Also fixed on the way: **(a) two columns, two conventions** -- the 2026-11-10 sign fix normalised the projection per sport then subtracted `close_spread` RAW. NBA signs both negative-is-home so it worked; **NCAAB and NCAAF sign them OPPOSITE, so it ADDED them**: *"our number likes Tennessee Martin by **19.6** MORE points than the market"* on a 9.5 spread, with the instruction not to recompute it. True edge **0.62**. Latent, not historical -- no instance found in 189 stored narratives. Both numbers are now put in the same frame before the subtraction and the comparison is refused unless both conventions are established. **(b) An owner-curated POTD was unprotected** -- the only thing preserving Andy's hand-written write-up was the present-narrative guard, while this script's own docstring says it re-runs at 6am/2pm and *"replaces the narrative"* when play_of_day overrides the POTD. `_owner_curated`, `_manual` and `anchor=manual_owner_pick` now stop it; `--force` still wins. **(c) A rank has no "better" end** -- the first fact line said only "LOWER is better" and the generator inverted it, crediting Northwestern St. with the softer schedule when the pick side is 318 to its 239; each rank now spells out both ends and the comparison is resolved in Python. **(d) Model** -- with the block finally carrying numbers, `haiku-4-5` STILL inverted two stated facts on the same prompt; `claude-sonnet-5-5` got all six cited numbers and both caveats right, at one call a day on the most-read text in the app. `ncaab_factors` self-test 13 assertions PASS, snapshot page still 30/30. Tonight's curated narrative deliberately NOT regenerated -- the new guard refuses it and the live text is already factor-grounded. |
| **B373** | FIXED 2026-12-16 | **`align_status.overall` reads `no_data` on 32 of 35 games whose snapshot holds money -- the regression CLAUDE.md names, in the aggregate verdict only.** Found while building the 12-15 factor doc. After a morning pull (`pull_scoresandodds` -> `splits_v2_pipeline` -> `compute_align_status_ncaab`) the **per-market verdicts are correct and populated**: spread **27/35**, total **16/35**, ML **3/35** (ML is the known genuine source gap, ~20% median), **any market 32/35**, every segment stamped `source: "so"` and pulled 13:00Z. But `align_status.overall.verdict` is `no_data` on **all 35**, including the 32 that hold real `money`/`bets`/`div`. CLAUDE.md: *"If you see `no_data` on a game whose `oddscrowd_snapshot` holds money, that is a REGRESSION."* **Likely benign in cause** -- `overall` aggregates money-vs-tout ALIGNMENT and `splits_v2_pipeline` reported `fadereport_signals: 0` and `cleatz_signals: 0` normalized rows for the date, so there may be nothing to align against; but the verdict vocabulary already has `no_ext_data` for exactly that state (money only, no externals) and the per-market fields use it correctly, so `overall` should say `no_ext_data` too, not `no_data`. **Does NOT affect the factor doc** -- `build_game_snapshot_page.py:1286` reads `oddscrowd_snapshot` directly and never consults `align_status`, so the 12-15 doc rendered flow for all 32. The exposure is any OTHER reader that gates on `overall`. **Note the measurement trap this nearly caused:** the first regression test compared `align_status['overall']` (a dict) against the string `'no_data'` and returned a vacuous **0**, exactly [[feedback_an_empty_groupby_beside_a_zero_finding_is_the_tell]]; and a second check joined `public_splits_archive.game_id` against context ids and got 0 rows, which was read as "no flow" before confirming the ids are both 32-char md5 and the real coverage is 32/35. Neither zero was real. |
| **B374** | FIXED 2026-12-15 (root cause PROVEN: the strip was never on the foreground refresh) | **"CARD L30D 7-2" above the POTD disagrees with the recap's 2-4 below it, and 7-2 is the 12-13 card.** ANDY: *"yesterday above the POTD still says 7-2 next to CARD L30D, but below in sweat card recap says 2-4 whihc is corrrect"*. **The 2-4 is right** -- `sweat_card_2026-12-14.top_8_summary` is `{wins:2, losses:4, resolved:6}` and the six `declared_by=Andy` sweat_card receipts grade 2 WIN / 4 LOSS, so the summary and the receipts agree exactly. The strip above is `app/components/RecapStrip.tsx`, which sums `top_8_summary` across up to 30 `jerry_cache` rows matching `cache_key ilike 'sweat_card_%'`. **Simulating its exact query server-side returns L30D 96-83 over 28 days and yesterday 2-4 -- neither is 7-2. 7-2 is precisely `sweat_card_2026-12-13.top_8_summary`.** So the strip is rendering one stale day rather than either number it should show, and since the server returns the right values the staleness is client-side (cached query or an older bundle) -- **not identified, and NOT guessed at here.** Three real defects found underneath it, all worth fixing regardless: **(a) every one of 200 `sweat_card_*` rows is stamped `sport: 'MLB'`** whatever is actually on the card -- 12-14's was NCAAB + NBA -- so RecapStrip's `.eq('sport', s)` filter returns 0 rows for every non-MLB sport, falls through `SPORT_FALLBACK_ORDER`, and always lands on the MLB-stamped multi-sport row; the per-sport filter is a no-op that silently relabels. **(b) `getYesterdayET()` (RecapStrip.tsx:244) subtracts 4 hours**, i.e. EDT, when December ET is UTC-5, so between 04:00 and 05:00 UTC (11 PM to midnight EST) it returns TODAY as yesterday -- same class as [[feedback_a_utc_instant_sliced_to_a_date_is_the_wrong_slate]]. **(c) `apply_owner_card_to_blob` writes `top_8` but leaves `top_8_summary` NULL** (confirmed on 12-15), so an owner-curated day contributes nothing to the strip until something else fills it; 12-14 does have one, so a later job does write it, but the ordering is unverified. **FIXED** in `app/components/RecapStrip.tsx`: the window is now a real ET date bound (`cache_key >= sweat_card_<today-30>` -- lexical works because the key is `sweat_card_YYYY-MM-DD`), the no-op `sport` filter and the five-query per-sport fallback chain are removed (one read now, and the card's record is all-sports because the card is deliberately one multi-sport list), `getYesterdayET` uses the app's own DST-safe `toLocaleDateString('en-CA', {timeZone:'America/New_York'})` instead of a hand-rolled `-4h` that this file alone used, and the fetch effect is keyed to the ET date so a resident app cannot keep a stale day past midnight. Verified server-side against the new query: **CARD L30D 100-83 (55%) over 29 days**, yesterday 2-4, both gates pass (n=183, 29d); yesterday stays hidden because 33% is under the 60% win-day threshold, which is the component working as designed. The number moved 96-83 -> 100-83 precisely BECAUSE the window is now 30 days rather than the newest 30 rows. **ROOT CAUSE, after Andy rejected the stale-bundle theory** (*"what do you mean bump the app build it hsould need a bump this number updats daily and just ahsnt updated today for some reason"* -- he was right, and no ship is needed): **`yesterdayKey` is computed INSIDE the fetch, and the effect depended on `[sport]` alone, so the day the strip compares against is frozen at mount.** Mount on 12-14 and `yesterdayKey` is `sweat_card_2026-12-13`, whose summary is exactly `{wins:7, losses:2, resolved:9}` = **77.8%**, which CLEARS the 60% win-day gate and renders "YESTERDAY 7-2". It then survives into 12-15 because nothing re-runs the effect -- an RN app stays resident for days. Proven by evaluating the gate per mount-day: mounted 12-14 -> 7-2, n=9, 77.8%, SHOWS; mounted 12-15 -> 2-4, n=6, 33.3%, HIDDEN. **Why only this number went stale:** `index.tsx` re-fetches the whole home tab on `AppState` 'active' (`fetchSweatCard`, `fetchDailyBestBet`, `fetchDawgOfDay`, `fetchSurfaceRecords`, ...) and **RecapStrip owns its own state and was never added to that list** -- so every other figure updated daily and this one did not, which is exactly what Andy described. Fixed by giving the component the same `AppState` 'active' listener with index.tsx's 5-minute throttle, plus the ET date as an effect dependency. **Expect the chip to DISAPPEAR today** rather than show 2-4: 33.3% is under the 60% threshold, which is the component's own cold-day rule working as designed. **Andy confirmed that rule stays** -- *"concur with hiding the bad record or at least no show casing it at top it shows belwo sweat cardd nayway just not hgihlights i just dont think they two day ago record should show"* -- so the cold-day hide is deliberate product behaviour, and the real defect was a two-day-old figure wearing a YESTERDAY label. **A refresh alone could not guarantee that**: AppState + the ET-date dep reduce how long a stale figure lives but cannot prove the figure on screen is yesterday's -- inside the 5-minute throttle, with no foreground event and no re-render, the old value still renders under the old label. So `StripData` now carries `yesterdayDate` (the card the figure was actually read from) and render refuses to surface the chip unless it equals the current ET yesterday. Simulated on real rows: a figure stamped 12-13 (7-2, n=9, 77.8%) rendered on 12-15 **showed before the guard and is hidden after it**, while a correctly-stamped 12-14 figure is hidden on its own merits (33.3%). The L30D half needs no such guard -- a 30-day window does not go wrong by a day and carries its date bound in the query. |
| **B375** | FIXED 2026-12-15 (POTD renders once; record untouched) | **Is the POTD pick appearing on the Sweat Card double counting?** ANDY: *"i see little rock on POTD and on sweat card is that double counting or is that intentional"*. **Intentional, and no single record counts it twice -- but the same play lands in THREE records that must never be summed.** On 12-15 `Little Rock -4.5` has three receipts: `sweat_card` (-105, 2u, `log_owner_card`), `sharp_card` (-105, 2u, `log_owner_card`), and a third, `game_read` id 5552748 at **-185**, which is the ENGINE's own MONEYLINE pick on the same game -- a different market entirely and not Andy's play ([[feedback_a_label_is_not_a_market]]). A **fourth** arrives overnight: the `potd` surface is live and written by `jerry_anchor_potd`, which stamped 12-14's `Tennessee Martin -9.5` at 03:09 UTC on 12-15, i.e. AFTER the game -- so today's POTD receipt does not exist yet and is not missing. The home-screen POTD itself renders from `best_bet_<date>`, a POINTER, not an extra bet. Lifetime NCAAB surface_records: `game_read` 666-527, `sharp_card` 78-47, `sweat_card` 54-44, `potd` 4-4 -- each correct on its own denominator, and adding any two of them counts the same plays twice, the trap already recorded at [[feedback_the_owner_record_queries_on_audit_not_tier]] (163 rows = 98 plays). **FIXED on Andy's call** (*"yes take the POTD out of top_8 so it shows once"*) by filtering it in `cardPicks` at RENDER (`app/index.tsx:2162`), **not** by removing it from the stored blob. `top_8` is the auditable receipts unit -- the card render site says so in those words and the nightly resolver grades from it -- so stripping the POTD from stored `top_8` would have pulled it out of the card's GRADED RECORD as well as its display: 12-14 read 2-4 with the POTD loss counted and would have read **2-3** without it. Andy asked for one less row on screen, not a quietly better-looking card record. Matching is a normalised string compare on the pick label, because that is the only field the POTD object (`pick`) and a card item (`label`, or `pick_label` on older payloads) reliably share; no market or line arithmetic is attempted, so a spread cannot be mistaken for an ML. Guarded against blanking the card: if the filter removes every row the match was wrong, so the unfiltered list is shown. Verified on three real payloads -- 12-15 5->4 (Little Rock), 12-14 6->5 (Tennessee Martin), 12-13 9->8 (Texas St.) -- with stored `top_8` and `top_8_summary` byte-unchanged in every case. Editor diagnostics clean. |
| **B376** | BUILT 2026-12-15 -- works, does NOT beat the vig out of sample | **NCAAB weighted ATS selection engine (`mlb_pipeline/ncaab_selection_engine.py`), built on Andy's direct instruction.** ANDY: *"we know that dawgs and favorte spread are roughly X percent we should make the engine selction match that and go off the lenses, money flow, externals, essentially all the data wiegh it all including what goes into factor docs so stats and what not and make a selction"*, then *"No i asked i wanted and it needs to happen quit dfelcting"* after I twice offered alternatives. **The reframing is right**: favourites cover 47.5-48.9% and dogs 51.1-52.5% across 3 seasons (n=1,708/4,827/5,018), neither clearing the 52.38% break-even, so there is nothing free in picking a side and the bar stops being win-rate. **What was built:** logistic model over 59 features + 59 missingness indicators -- ratings gaps, clean prior form, all 7 lens-panel `edge_vs_market` values, ScoresAndOdds `rl`/`ml` money/bets/div, pre-tip external consensus, line movement and market prices -- fit WALK-FORWARD on an expanding window (a game is never scored by a model that saw it or anything after it), graded on EVERY scored game. **It does not clear the vig.** Config chosen on November only, then tested on untouched December: **November 169-118 = 58.89%, ROI +12.42%, z=+3.01 -> December 120-110 = 52.17%, ROI -0.40%, n=230.** All 62 configs lost 6-7 points crossing into the holdout; per bucket, <10pt spreads went 58.66% -> 51.85% and 10-20pt went 63.24% -> 48.28%. This is [[feedback_a_record_is_not_a_rule]] reproduced live on a fresh build. **Why, measured first:** every input family was scanned univariately against forward covers on 1,682 graded games -- factor-doc stats (efg/ftr/tov/orb/adj_oe/de/tempo/sos/sor) all |z| <= 1.2 with no gradient; all 7 lenses best |z|=2.17 and INVERTED; `rl` money z=+0.55, bets z=+0.08, div z=+1.48 (money side covers 50.81%, n=1,112); pre-tip externals ALL 49.52% (n=1,876, best source 52.68% at z=+1.31); line movement z=+0.19 with >=2pt moves ~50% both ways; the engine's own projected edge z=-0.99. The closing line itself scanned FLAT (z=-0.02), which validates the harness. Across ~40 tests the Bonferroni threshold is z~3.0 and **nothing cleared it**. At n=1,682 a rule hitting exactly 52.4% would register z~+1.97, so the sample IS powered to detect a barely-profitable rule -- none appeared. **Leak work done on the way:** stored `*_season_cover_pct` shows ATS *momentum* (rho=+0.088, z=+2.98) while a strictly-prior reconstruction shows mean *reversion* (rho=-0.023) -- **opposite signs, so the stored copy is circular** and is excluded; the engine recomputes prior form itself. Externals are cut to pre-tip at the SOURCE by comparing `pulled_at` to `game_time_et` RAW (that column stores UTC). 9.5% of this season's NCAAB rl externals are post-tip. **Two vacuous zeros caught, not reported:** the money-flow scan first read a `spread` key that does not exist (the snapshot's markets are `total`/`rl`/`ml`; basketball spread lives under **`rl`**) and returned n=0; and the externals join matched **3 of 2,426** because `external_picks.game_id` is the **md5** space like `ncaab_game_context`, not the composed results slug -- the one row sampled to learn the shape was one of only 3 slug-keyed rows in the table. Both would have read as 'no data'. **Known output defect:** on 2026-12-15 all top-6 selections are 20.5+ home favourites (UConn -42.5, Saint Louis -38.5). Across the backtest the engine picks **dogs 71.2%** of the time, so it is not favourite-biased in general -- a December buy-game slate simply maximises the rating gap. Spread-magnitude features (`mkt_abs_spread`, `mkt_close_spread`, the MLs, `mkt_spread_move`) are excluded by default for this reason (`--use-spread-size` re-admits them), but the ratings gaps still encode 'mismatch'. 20.5+ is also its least stable bucket (45.45% Nov -> 59.46% Dec). **Do not card these selections** until a fresh walk-forward holdout clears 52.38%; the module's docstring and its `--date` output both say so in those words, and the in-sample figures it prints (55.28% at thr=0.05) are decoration. **CORRECTED 2026-12-15 (see B377): the ML bucket is NOT an edge.** This entry first claimed the `game_read` ML bucket was 363-195 = 65.05%, z=+7.11 -- "real skill destroyed by -166 juice". **That was inflated by 131 of 593 graded rows (22%) carrying NO `pick_odds` and going 122-9 = 93.13%**; the dedupe counted them in the rate but not the units. Priced-only it is **254-208 = 54.98% (n=462) against a mean required 60.24% -- 5.3pp WORSE than the prices taken**, and no juice ceiling helps (none -12.07% ROI, >-250 -12.53%, >-200 -16.31%, >-150 -19.82%, >-110 -26.44%). |
| **B377** | OPEN 2026-12-15 -- data defect + corrected finding | **22% of graded NCAAB `game_read` ML receipts have NO `pick_odds` and win 93.13%, inflating every surface record computed without a price filter.** Found when Andy asked for the juice-ceiling analysis (*"ok do the juice ceiling on the ML bucket (what does this even mean or do)"*) and the arithmetic refused to reconcile: 65.05% at a -166 median should return about +4% ROI, but the measured ROI was -7.80%. **Cause:** of 593 graded non-owner `game_read`+`ml` rows, **131 carry a NULL `pick_odds`** and go **122-9 = 93.13%** -- heavy-favourite coverage reads labelled `Duke ML lean`, `Florida ML lean`, `Arizona ML`, all from `jerry_reads`, 100 of them tier `COVERAGE`, 115 in November. A win-rate counter that tallies WIN/LOSS before checking for a price (as mine did) counts them in the numerator while the units calculation skips them, so the rate reads 65.05% while the ROI stays negative. They are interleaved with priced rows on 30 shared dates, so this is a per-row price-capture gap, not an outage window. **Consequence for reporting:** lifetime `surface_records` for `game_read` (quoted as 666-527 in B375) is computed over rows that include these, so it overstates. **Always filter `pick_odds IS NOT NULL` before quoting a surface record or a win rate.** Same family as [[feedback_a_present_but_empty_column_fails_silently]]. **The corrected finding, which matters more than the defect:** priced-only the engine's ML reads are **254-208 = 54.98% (n=462) against a mean required break-even of 60.24%** -- 5.3pp worse than the prices they are taken at. **A juice ceiling cannot rescue it**; every ceiling is worse than no ceiling (none -12.07%, better-than--250 -12.53%, --200 -16.31%, --175 -20.66%, --150 -19.82%, --130 -25.24%, --110 -26.44%, +100-or-better -51.94%). By price band it is short of the number nearly everywhere: +100-or-better **22.39%** needing 39.97% (n=67), -111..-150 48.70% needing 56.50% (n=115), -151..-200 58.10% needing 63.69% (n=105), -201..-300 69.57% needing 71.22% (n=138). Only -110..+100 is positive (65.62%, +26.94% ROI) at **n=32**, one of seven bands tested -- noise. **So the engine has no winner-picking edge once price is held constant**; its 63% headline came from preferring heavy favourites, which is free and priced accordingly, and it degrades as prices approach even money. This retires the "real skill destroyed by juice" reading in B376 and the memory note, both corrected. **TODO:** find why `jerry_reads` ML rows are written without a price, and either backfill the price or stop emitting a receipt that cannot be graded as a bet. |
| **B379** | DETECTOR SHIPPED 2026-12-15; FINDING 1 CLOSED same day; findings 2 and 3 OPEN | **The factor doc's NUMBERS are faithful — 1,494 assertions on the 12-15 doc, 0 mismatches. What is wrong is what it OMITS, and that the product publishes two different records for the same team on the same night.** Andy: *"verify factro doc has been accurate and trakcing everythign crorectly"*. **SHIPPED: `audit_factor_doc.py`** parses the BUILT HTML back and compares each cell to an independent DB read — never to the generator's own formatter, because a swapped home/away agrees with itself perfectly. Coverage on 12-15: stat 770 (every eFG/FTR/TOV/ORB/OE/DE/height/tempo/rest/SOS cell both sides, plus a dedicated SWAP detector), market 192 (tip clock, favourite NAME, spread magnitude, home/road phrasing, total, line-move distance AND direction, ML in print order), record 280 (vs a recomputation written from the definition, not from `build_forms`), flow 252 (per-market handle/tickets/divergence and which team the money is on). **Proven to fail on purpose: 5 of 5 injected mutants caught, exit 1 each** — corrupted stat cell, swapped eFG pair, bumped handle %, altered won-lost, altered spread. **FINDING 1, CLOSED 2026-12-15 — SoR and both rank columns now render.** `home_sor`, `away_sor`, `home_sor_rank`, `away_sor_rank` are populated on >=80% of games and referenced ZERO times by the doc, though Andy named SoR explicitly in the ask. `*_sos_rank` likewise — the doc printed raw SOS (0.52) and never the far more legible rank. **Fixed:** a `Resume quality, SoR` row now sits under `Schedule faced so far` in RECORDS AND SITUATIONS, both carry a quiet `#141` national rank with a `rating · rank of 365` sub-label, and `rk()` renders it. **SoR is declared `NOT_A_SIDE_CLAIM` beside `sos` and `tempo`** — it is the most tempting column on the page to argue from because it reads like merit, which is exactly why it is REPORTED and argues for no side; a good resume is already in the closing line and no NCAAB input family scans forward. Added to `ncaab_factors.FACTORS` with `T_SOR = 2.0`, so the POTD write-up now names the raw SoR values too (`rank_lines` already carried `sor_rank`; the doc was the only surface missing it). Verified: 35 of 35 cards render the row, the 2.0 threshold correctly leaves a 1.93 and a 1.53 gap uncrowned, the auditor grew to **1,704 assertions (stat 840, rank 140) still at 0 mismatches**, and 3 new rank mutants (altered rank, altered rating, swapped rank pair) are each caught. `ncaab_factors`' own self-test failed the moment the stem was added (it asserts one line per FACTORS entry and the fixture predated the column); the two real SoR values of that same row were added and two assertions with them — proven by a mutant that lets `sor` argue a side, which both catch. **FINDING 2, OPEN — two records for the same team on the same night.** The doc computes a D-I-LINED-ONLY record from `ncaab_game_results` (North Alabama **2-5**); `ncaab_game_context.*_record` carries the OVERALL record (**6-5**) and `jerry_reads` publishes that one. They differ on **41 of 70** team-slots tonight, mean +1.2 games, and **89% of the delta is wins (+57 W / -7 L)**. **6 of the 12 record quotes in tonight's published NCAAB reads use the overall basis with no disclosure** — North Alabama "6-5" vs 2-5, North Carolina Central "3-10" vs **0-10** (winless in D-I play), Incarnate Word "1-10" vs 0-10, Morehead "4-7" vs 2-7, Indiana St. "5-6" vs 3-6, High Point "12-0" vs 11-0. **Cause, after a wrong first answer:** I reported this as `*_record` being padded with non-D-I exhibitions that `di_teams()` excludes. **That was wrong** — enumerating North Alabama's rows shows `excluded games: 0`; all 7 of its result rows are D-I and lined. The 4 extra games are **absent from `ncaab_game_results` entirely** (unlined buy-games never ingested), so the doc is not excluding them, it never had them. **Neither number is false** — they measure different things, and the doc discloses its basis once ("exhibition games are excluded") while the game read discloses nothing. The defect is the unreconciled inconsistency. **FINDING 3, OPEN — the prose claims list diverges from the shared lookup it imports.** `ncaab_factors.FACTORS` exists so the doc and the POTD write-up argue from one table, but `game_card`'s claims block is a hand-maintained 7-tuple that **omits `adj_de`** and **includes `sos`**, which the same module's `NOT_A_SIDE_CLAIM` declares is not a side claim. Measured on 70 claim blocks: a defence edge clears its 3.0 threshold **28** times and is never mentioned, **6** blocks would change visible text, and SOS occupies a shown top-3 slot **2** times. **NOT defects, checked and dismissed:** the `---SHORT---`/`---LONG---` markers in `jerry_cache.narrative` are the pre-parse stage and strip correctly (**0 of 35** reach `jerry_reads.short_read`/`long_read`); and `public_splits_archive` holds no flow the snapshot lacks (snapshot is a strict superset — rl 35 vs 29, total 24 vs 16, ml 4 vs 4). **Also noted:** 81 context columns filled on >=80% of games are never referenced, including `adj_em_gap`, `h2h_last5_*`, `lens_panel`, `align_status`, `conference_*` and `*_season_cover_pct`. |
| **B380** | OPEN -- MEASURED 2026-12-16, nothing built | **The auto-published `game_read` surface loses reliably on NCAAB spreads, and its big-dog reads are the worst cell on the board -- while the hand-curated surfaces on the same sport, market and window are reliably positive.** Found while answering Andy's *"what we could be capitalizing form factor doc over last week what are we seeing"*. Graded NCAAB spread receipts since 10-01, priced at the odds we got, 2SE stated: **`game_read` spreads 117-143, n=260, 45.0%, ROI -14.16%, 2SE 11.80 -- CLEARS 2SE.** **Curated (`sweat_card` + `sharp_card`) spreads 103-65, n=168, 61.3%, ROI +17.41%, 2SE 14.45 -- CLEARS 2SE.** Two surfaces, opposite sides of break-even, both reliable. The loss is concentrated in auto-generated blowout dogs: **`game_read` dogs of +12.0 or more 16-34, n=50, 32.0%, ROI -38.78%, 2SE 25.50 (clears)**, against `game_read` FAVOURITES of -12.0 or more at 47.6%, n=63, -9.13%, inside 2SE -- so it is the big DOGS specifically, not big spreads. These are rows like 12-15's North Carolina Central +31.5, Morgan St. +31.5, Mississippi Valley St. +32.5 and Jackson St. +24.5 -- the engine turning a blowout fixture into a side it has no reason to like. **This surface carries the brand** (every game gets a read, per B358), so a -30% ROI cell is published under our name on every slate. **COUNTING TRAP, corrected 2026-12-16 within the hour:** the first pass filtered `market=eq.spread` and measured n=69 against a doc that reports n$=1000 on the same surface. `public_receipts.market` splits NCAAB spreads between **`spread` (73)** and **`rl` (214)** -- the basketball-spread-lives-under-rl trap already in CLAUDE.md -- so the filter saw 73 of 260 rows. Re-derived from the label (`pick_line` present, not Over/Under, not ML). **Direction and both 2SE verdicts survived; the magnitudes moved** (game_read spreads -30.64% -> -14.16%). The tell was the doc's own `NCAAB game_read record: 510-490 roi -10.57% on n$=1000` line, which counts every market and all of history with no date filter, sitting beside my n=69. [[feedback_measure_the_feature_at_its_writer_not_the_nearest_table]]. **What this is NOT:** not a factor-signal finding, and not a reason to touch the curated surfaces. **Measured and dismissed in the same pass, kept so it is not re-run:** the owner's own |line| >= 12.0 picks are **11-0 since 12-07 (+91.57% ROI, n=11)** and that is NOT a lane -- **4 of the 11 are dogs of +12 or more, the cell that grades 36.0% book-wide on n=50**, so half the run sits in the worst bucket and it is a hot streak, not a pattern ([[feedback_a_record_is_not_a_rule]]). **ON THE FACTOR COLUMNS THE HONEST ANSWER IS 'WE CANNOT TELL', AND THE FIRST VERSION OF THIS ENTRY OVERCLAIMED.** Joined all 78 owner NCAAB picks 12-07..12-15 to `ncaab_game_context`, asking whether the pick agreed with each factor's edge where the gap clears the doc's own threshold. **The first pass RETYPED the thresholds (1.5/2.0) instead of importing them; the canonical values in `ncaab_factors` are T_RATING 3.0, T_FTR 3.0, T_ORB 3.0, T_EFG 2.0, T_TOV 1.5, T_TEMPO/T_SOS/T_SOR 2.0** -- so almost every row was computed at the wrong gate. Re-run with `from ncaab_factors import FACTORS`. Against his NCAAB baseline of **64.1%** (n=78), the corrected table: efg_o 61.3% (n=31) vs 57.1% (n=21); efg_d 62.1% (n=29) vs 60.9% (n=23); to_o 60.9% (n=23) vs 52.0% (n=25); or_o 67.5% (n=40) vs 66.7% (n=6); **adj_oe 60.5% (n=38) vs 70.0% (n=20) -- the headline number runs slightly BACKWARDS at its real threshold, where the wrong gate had shown 62.8 vs 62.5**; adj_de 64.3% (n=28) vs 55.6% (n=27); tempo 63.0% (n=27) vs 55.6% (n=18); sos 90.9% (n=11) vs 75.0% (n=12); sor 73.3% (n=30) vs 55.0% (n=20). **EVERY row is inside 2SE and EVERY row fails the n>=30-both-sides gate -- not one factor has enough owner picks on both sides of the agree/disagree split to support any claim, including the SoR one.** That is the finding: the analysis is under-powered, not that the factors are flat. It does not overturn shipping `sor` as `NOT_A_SIDE_CLAIM` in B379 finding 1, and it does not support a rule either way. **One result is a PARSER TELL, not a finding: `ftr_o` came back WITH=72 / AGAINST=0** -- all 72 games clearing the 3.0 FT-rate gate agreed with the pick, which cannot happen by chance on a roughly 50/50 home-away split. Treat the ftr_o row as broken until the join is re-derived; do not quote it. Consistent with [[project_ncaab_ats_has_no_forward_signal]]. **To do:** decide whether `game_read` should decline to name a side on blowout fixtures (B358 wants a take on every game, so the honest form is probably a stated no-edge take with a conviction tier, not silence), and whether the spread is the right market to auto-read at all when |line| is large. Do NOT fix this by suppressing the reads outright -- Andy asked for universal coverage. |
| **B381** | FIXED 2026-12-16 (one of six); five diagnosed and OPEN | **35 red workflow runs in seven days came from one step treating a refusal the pick lock EXISTS to make as proof the lock is broken.** ANDY: *"Additonally seeing alot of workflwo failurs look into that"*. `gh` is installed but unauthenticated and the Actions API is out of reach here, so the census was built from **`workflow_heartbeat`** (1,989 rows / 7 days), whose `meta` carries each run's `failed` list and each step's `rc` + `stderr_tail`. **STATED CAVEAT: the heartbeat covers 17 of 32 workflows** — `mlb_watchdogs`, `court_ice_splits_refresh`, `football_splits_refresh`, `watchdog_independent`, `cross_sport_lines`, `steam_room_fix`, `nba_props_refresh` emit none, so the two failures Andy already knew about are invisible to it; a workflow with no heartbeat cannot be audited and that blind half is itself a finding. Failure rates: daily_card 104/132 (78.8%), nightly_cross_sport 15/16, mlb_grade_overnight 13/21, nfl_pipeline 10/16, pregame_lines 9/10, nba_pipeline 3/29, mlb_pipeline 2/30, ncaab_pipeline 1/44; nhl/resolve_chain/prop_close_freeze/the_fade/ufc/multisport clean. **The daily_card rate is misleading and the DATES say so:** 132 of its step failures are `backfill_public_receipts.py` for NCAAB/NCAAF/UFC and their last occurrence is **2026-12-13T04:40** — the 12-13 fix held. Reading 78.8% without reading the dates would have re-opened a closed bug. **(1) FIXED — `apply_pick_gates_post_pass.py`, 35 red runs across four workflows** (nightly_cross_sport 13, mlb_grade_overnight 12, nfl_pipeline 9, nba_pipeline 1), invisible in the heartbeat because the step diagnoses on stdout. Dry-run exits 0; the failure is `--apply`-only and the sole exit-1 path is `BLOCKED`, under a comment reading *"Under 20261206b that cannot happen, so it means the migration is not applied."* **That premise is false and the migration's own text says so:** 20261206b admits exactly one transition — `ml -> rl/spread`, same side, same team, nothing published, not started — and its blast-radius table records that it *"keeps refusing 542, including all 356 side-or-team changes on unpublished picks."* So the commonest refusal in the pipeline was being scored as proof the migration was missing. Proof not inference, from `pick_lock_drift` at the minute the 12-16 21:42 run went red: `21:42:24 NFL kept 'ARI +4.5' wanted 'NYJ -4.5' — locked pick changed: side HOME->AWAY type rl->rl team ARI->NYJ`. A side AND team change, refused correctly, counted as BLOCKED, exit 1. **The fix reads the trigger's OWN reason out of `pick_lock_drift`** rather than re-deriving the rule in a third place — a third copy is exactly how the trigger and the pass drift apart, risk #1 in `test_pick_lock_derisk.py`'s docstring. Refusals the rule owns are reported in words and exit 0; **a refusal with no drift row, or a reason nothing recognises, still exits 1** — B307's point kept intact. Measured after: `--sport NFL --apply` **exit 0**; all-sport re-gate **exit 0** with `patched 6 · refused by rule 3 · BLOCKED 0`. Those 6 patches were landing all along; only the exit code was wrong. `test_pick_gate_refusal_class.py` — 10 cases, every reason string copied out of `pick_lock_drift` rather than invented, **mutation-proved** (classifier neutered -> all 5 expected cases go red), plus source pins on the branch and on the surviving BLOCKED exit. **(2) OPEN — `consistency_watchdog.py`, 108 trips, red again tonight.** Not broken: it is FINDING things and exiting 2 by design. Two criticals — `cross_surface_opposite_sides` and `lr_shadow_coverage` (NHL ML 3/4, Total no model). Fix the findings and the red X goes away. **It should also NAME the game**: it took a separate query to learn its one finding was sitting on today's card (Toledo -5.5 against Andy's own Oakland +5.5 — see the 12-16 daily log). **(3) FIXED 2026-12-16 — `fill_ctx_close_from_line_history.py`, 9 of 9 days in pregame_lines. Two causes, only one a bug.** **(3a) A REAL wiring error:** the per-matchup read caps `captured_at` with a window expressed as a LIST `['gte.X','lt.Y']`, and `req()` encoded it with no `doseq`, so Python's list repr went on the wire — `captured_at=%5B%27gte...%27%5D` — and PostgREST answered **400 PGRST100 `unexpected "[" expecting "not" or operator`**. Reproduced live both ways before changing anything. That is every NHL/NBA/MLB per-matchup read with a date cap; the pass then printed "no line_history under ANY id for that matchup", which reads as an empty feed rather than a malformed query, and the 400 went to stdout where `run_step.sh` never captured it. `doseq=True` emits two filters PostgREST ANDs; verified live 400 -> 200, the window genuinely binds (an impossible window returns 0 rows), and plain string filters encode byte-identically. **(3b) NOT a bug — `line_history` is a ROLLING WINDOW, not an archive.** NCAAB exited 1 daily on *"returned 0 NCAAB quotes since 2026-11-01 — WIRING ERROR"*; the read was fine and the rows do not exist. Measured live: oldest `captured_at` is 2026-12-02T20:06Z (NCAAB), 12-02T20:05Z (NHL), 12-02T20:05Z (NBA), and **November `commence_time` returns 0 rows on all three**. All 163 NCAAB targets are November games — permanently unreachable. Same mistake in kind as (1): a boundary the system has by design, read as proof it is broken. The pass now reads the floor from `commence_time` (the SAME column the discovery read filters on, not a second guess), splits targets against it, and reports the unreachable ones in words. **`feedback_zero_rows_is_a_wiring_error` is NOT weakened** — three failures survive and are pinned: zero rows for a sport in ANY window exits 1, zero quotes for targets INSIDE the window exits 1, and a failed floor read exits 1 rather than being guessed. Measured: `--sport ALL --apply` **exit 0** on all three sports. **Stated honestly: today's run does not exercise (3a)** — with zero in-window targets nothing reaches the per-matchup read, so the 400->200 is proven by `test_line_history_window.py --live`, which fires both encodings at the real API, not by the step filling a row. **Residual, named not hidden: 166 played games (163 NCAAB + 2 NHL + 1 NBA) carry a NULL `close_spread` this source can never fill** — that needs the context close columns or the results table, not a wider read here. **(4) OPEN — migration 20261206b is HALF APPLIED.** `test_pick_lock_derisk.py --live` passes the FUNCTION half (its reason strings are live) and FAILS the index half: `public_receipts_game_id_market_idx` is absent from the live catalogue, so the de-risk branch scans `public_receipts` on every refusal. Performance, not correctness. **Needs a hand-apply — no DDL path from here.** **(5) OPEN — a third writer still does the dead unlock dance.** `lock_football_slate.py:256` PATCHes `{'pick_locked_at': None}` and is refused every time — **40 rows on 12-16 alone, all NFL, all `REFUSED stamp change`** — and its failure text still names migration 20260929d as the remedy, which 20261206a/b superseded (the hatch is `SET LOCAL sweat.allow_unlock` by design and PostgREST cannot send it). It fails no workflow; it pollutes the one log the refusal signal lives in. 20261206b added that logging so *"the next one is a query"* — this is that query, ten days late. **(6) OPEN — no workflow runs `test_pick_lock_derisk.py` or the new test.** Both are hand-run; a guard nobody invokes is a comment. [[feedback_measure_the_feature_at_its_writer_not_the_nearest_table]] |
| **B378** | TOOL SHIPPED 2026-12-15; alt-price capture + factor-doc audit OPEN | **Can a string of ~-300 legs win in NCAAB? Not on raw moneylines -- the books charge exactly what the 83-94% win rates are worth. The alt line is the only route left, and we capture no alt prices.** ANDY: *"I just want to be able to personally identify high probability moneylines that cna lead to even money gains. So maybe 3 -300 or cheating spreads, idk i have foudn this effective in the past."* **(1) Parlaying equal-priced legs does not change the bar.** Needing `(p*d)^n > 1` reduces to `p > 1/d` for any n, so three -300 legs (paying +137) and one -300 leg BOTH need each leg above **75.0%**. Combining compounds edge and variance; it creates none. **(2) High win rates are real.** Favourite outright win rate by spread laid, 11,615 graded D-I games over 3 seasons: 1.0-2.5 **52.45%** (n=2,202), 5.0-6.5 71.79% (n=1,528), 7.0-8.5 75.48% (n=1,199), 9.0-11.5 **83.06%** (n=1,234), 12.0-14.5 **90.25%** (n=851), 15.0-19.5 **94.28%** (n=787), 20.0-24.5 99.13% (n=460). Bands from 9.0 up clear the 75% a -300 needs, with the 95% CI lower bound above it. **(3) At POSTED prices none of it is profitable.** 1,601 graded 2026-27 games with a posted favourite ML: -101..-150 **-13.02%** ROI (n=347), -151..-200 -5.58% (n=213), -201..-250 -6.28% (n=135), **-251..-300 +3.17% (n=87)**, -301..-400 -5.70% (n=113), -401..-600 **-18.68%** (n=108), -601 or worse -1.27% (n=598); **all favourites -6.06% on n=1,601**. Andy's -300 instinct picks the only positive band and the flattest part of the curve, but +2.27pp on n=87 is **0.42 SE** -- noise, and reported as such. Note -401..-600 favourites won just **67.59% against the 83.09% required**, so this season's big chalk has underperformed the 3-season table. **(4) SHIPPED: `mlb_pipeline/ncaab_alt_line_fair_value.py`** -- the no-vig fair price for every (spread laid) x (margin needed) pair, so a book's bought-down line can be judged directly. Nearest to the -300 target: a 9-11.5 fav bought to -3.5 needs a win by 4+, hits 73.2%, fair **-273**; a 15-19.5 fav bought to -9.5 needs 10+, hits 74.0%, fair **-284**; a 7-8.5 fav straight ML hits 75.5%, fair **-308**; a 12-14.5 fav bought to -7.5 needs 8+, hits 69.6%, fair **-229**. **(5) SHIPPED 2026-12-15, the capture:** `pull_alt_spreads_ncaab.py` (Odds API `alternate_spreads`, which exists ONLY on `/events/{id}/odds`, not the bulk `/odds`; `us,us2` = 2 credits/event) writes `ncaab_alt_spreads` -- a DEDICATED table, deliberately NOT `line_snapshot`, which has 20+ readers and several do not filter on `market`. **First run: 33 games, 7,107 prices**, spooled to `_alt_spreads/` as JSONL because migration `20261215a` is not applied yet; `--flush-spool` replays it. `ncaab_alt_line_screen.py` scores each rung against (4). **Two bugs found and fixed in the screen before any play was named, both of which manufactured an edge:** (a) reusing the fair-value module's OPEN-ENDED `25.0+` display bucket scored a team laying exactly 25 with a pool that includes teams laying 45, reporting **Ole Miss -24.5 at -105 as +17.45pp** -- now conditioned on a +/-2.0pt window around each game's own line with n>=120; (b) the consensus price was a median of RAW American odds, which are discontinuous across -100/+100, so [+100, -105] averaged to "-2" and scored at 1.96%, printing **Dayton -0.5 at mktEdge +52.32pp** -- now medianed in probability space. **Result after both fixes: 366 rungs, 13 beat fair, and nine of those 13 are the same BYU -34.5 game sharing one n=156 window, at one soft book (`courtside`). That is ONE estimate, not nine edges -- no play was taken.** The screen now prints `mktEdge` beside `edge` precisely so a max-over-9-books order statistic cannot be mistaken for a market gap. **OPEN (2), Andy's explicit next item:** *"verify factro doc has been accurate and trakcing everythign crorectly"* -- audit `build_game_snapshot_page.py` output against `ncaab_game_context` field by field (SoS, SoR, money flow, stat gaps, every rendered number), since every conclusion above and every factor-doc read depends on those cells being right. Not started. |
| **B361** | OPEN -- PROCESS, raised 2026-12-14 | **I measured the wrong store three times in one session and reported false numbers off it. This is the defect Andy is angriest about and it is not a one-off.** ANDY: *"You dont look in right palces for half the shit i bring up and bring me false results this has to fucking stop"*, and *"All you fucking say is 'i was wrong' yeah no shit"*. The three in this session: (1) prop conviction read from `prop_jerry_reads.call_verdict` (narrative artifact, NULL-dominated) instead of `<sport>_pipeline_props.tier` -- produced "NBA has ZERO PRIME/STRONG" when NBA LEAN grades 55.2% on n=11,479; (2) The Fade read from `prop_jerry_reads.call_verdict='FADE'` instead of `jerry_cache.fade_<date>` -- produced "MLB-only and vestigial" when MLB is not in the product at all; (3) NBA props called "33,609 ungraded" because the counter matched only WIN/LOSS/PUSH and missed `NO_ACTION`, 99.2% of the rows -- **the exact case-mismatch trap already written down in CLAUDE.md**. **The common failure is not arithmetic, it is answering a question about a FEATURE from whichever table was already in hand.** Standing rule to apply before any feature measurement: **locate the writer first** -- `grep` for the generator (`generate_the_fade.py`, `generate_sweat_card.py`) and the client reader (`app/index.tsx`), confirm which table and column they actually touch, and only then count. Then enumerate the column's real value set from the data (`NO_ACTION`, `Void` vs `VOID`) rather than assuming the vocabulary. A number sourced from a table nobody writes or reads for that feature is not a weak answer, it is a false one. Saved to memory as `feedback_measure_the_feature_at_its_writer_not_the_nearest_table`. |
| **B308** | OPEN | **Make the app explain a pick the way the factor cohort docs do — every sport, same shape.** Andy, 2026-12-06 (last thing before bed): "how the factor doc is easy to read and understand and how it should be that way in app across all sports something to look into." The docs he means are `docs/knowledge/project_total_factor_cohorts.md` and `project_spread_ml_factor_cohorts.md`. **What makes them readable is a format, and it is copyable:** one line per factor, each carrying (a) a NAMED factor, (b) the condition in plain words, (c) the rate WITH ITS n, and (d) at most one sentence of causal reading — e.g. "`bp_diff_home_adv_ats` (home pen better by >=0.5 ERA): 42.6% cover (n=101)" followed by "public bets home teams when they have any visible edge -> lines shade them -> reality regresses." Nothing in the app currently says why a pick is a pick in that shape; a tier and a conviction number are a verdict, not an explanation. **Scope note:** copy the FORMAT, not those numbers. Both docs are MLB-only, dated 2026-05-10, and come from `audit_tier_calibration.py` cohorts — the same family that later measured dead across 333 tests (`feedback_no_stat_differential_beats_the_close`), so the cohorts must be re-measured per sport before anything is shown to a user, and every line must carry its own n or it is a verdict without a sample size. **Confirm with Andy which doc he had open** before building, in case he meant a different one. |
| **B307** | **CODE FIXED 12-06, MIGRATION STAGED** | **Every void in the table is unexplained.** A published receipt's line is immutable, so a void is the ONLY remedy a receipt has - which makes `audit.void` the record of every correction this table has ever made. Measured 2026-12-06 over all 81,000 rows: **1,048 VOID receipts, 0 carrying an `audit.void` reason**, and the `void` key appears nowhere in the table. 457 had a pre-existing audit and were refused; 591 have `audit` NULL because the writer never attempted one. **CORRECTION to my first note on this, which was wrong in both directions:** it said "five writers compose a reason" and counted seven writers. There are **fifteen** committed writers that void a receipt, and **only one** (`normalize_card_receipt_anchor`) ever composed a reason - and it hardcoded `at: 2026-10-31`, frozen for five weeks. The undercount came from a grep too narrow to see `'result': GRADE` and `'result': VOID`, which is why `test_void_records_a_reason.py` now finds writers by AST shape rather than from a hand-kept list. **Cause 2:** `freeze_receipt_identity` makes `audit` SET-ONCE and 74.6% of rows carry one from insert (`call_verdict` 73,653), so that single writer's reason was refused - and PostgREST answered **200**. Every writer confirmed `result == 'VOID'` on read-back and printed success, because nothing checked the half that failed. Set-once is CORRECT and stays: a rewritable audit lets a receipt be re-narrated. Verified the deployed body matches 20260918b rather than assuming it - of 966 rows carrying `price_backfilled_at` (written by a later update), ZERO also carry an insert-time key. **DONE (committed):** all fifteen writers now route through `receipt_void.py`, one writer for the table, which reports `ok` and `reason_ok` SEPARATELY so "voided but unexplained" can never print as success again; enforced by a guard suite whose teeth are proven. **REMAINS: apply `20261206c`** - it admits an `audit.void` object carrying a non-empty `reason`, once, on a row that is void, provided `audit - 'void'` is unchanged. Then run `python record_void_reason.py --apply` for the one void whose reason is still known (5545826, text in docs/daily/2026-12-06.md); it currently exits 1 with "REFUSED ... 20261206c is NOT applied yet", which is the pre-migration behaviour verified live. The other 1,047 reasons are NOT recoverable - they were never stored - and must not be invented. |
| **B306** | OPEN | **A pick is published before it is stamped, and only a cron closes the gap.** `enforce_pick_lock()` protects a STAMPED row (or a started game). Stamping is done by `lock_football_slate.py`, which runs on the pipeline schedule — so between a receipt publishing and the next stamper run, a published pick sits on an unstamped row, where the trigger's provisional exit lets any writer change the side. Measured 12-06 19:11 ET: the hole is **0 rows right now** across all six sports (NFL 12 published / 0 unstamped, NCAAB 16/0, NBA 7/0, NHL 3/0), because the stamper now serves every sport. **0 today is the current state, not a guarantee** — nothing makes publication and stamping atomic, so the window reopens on any day the stamper is late, and cron lateness here is a measured median of 6.95h. The fix is to stamp where the receipt is written: the publisher sets `pick_locked_at` in the same unit of work as the `public_receipts` insert. **Do NOT restore the old auto-stamp** — `20260929c` removed stamp-on-first-write because it froze the entire NFL season at its September state (192 refused changes in one day). Stamping on RECEIPT publication is the tighter rule: it fires only for picks a user can actually see, which is exactly the boundary `20261206b` already enforces. |
| **B304** | **2026-12-07 — ANDY RULED OUT PARKING; WORK MOVED TO B310/B311/B312** | **The ladder is not broken and there is nothing in season that justifies feeding it.** Andy asked to "fix the ladder and assess performance across nhl/ufc/nba/ncaab/nfl ... we are not doing enough with what we have". Checked all three possible faults: (1) the prop resolver IS cross-sport now (MLB/NFL/NBA/NHL) and `test_ladder_prop_resolution.py` passes, so the 11-06 grading stall is fixed; (2) `ladder_state` is HONEST — status `waiting`, `active_rung_id` NULL, note "Waiting for the next qualifier", written 2026-12-07T02:09Z, so no stale rung is being displayed; (3) the starvation is the tier caps doing their job, as the original note said. **The ladder own record, 66 priced rungs at posted odds: 34-31-1, 52.3% hit, ROI -13.48% (2SE 20.47, z=-1.32) — not reliably bad, just not good.** 59 of 67 were MLB. Two inversions worth watching, both n<30 so NEITHER is a finding yet: tier STRONG -36.99% (n=26) against PRIME +1.81% (n=40), and gates=5 -25.25% (n=23) against gates=4 +3.41% (n=37) — the ladder own qualification strength runs the wrong way, the same shape as `feedback_nfl_prop_tier_is_inverted`. **And the wider assessment says there is nowhere to point it:** `audit_cross_sport_performance.py` over every graded receipt in NHL/UFC/NBA/NCAAB/NFL, priced at the odds we actually got, finds **ZERO cells clearing +2SE at n>=30** and four reliably negative: NCAAB ml -13.90% (n=443, z=-3.57), NHL total -20.11% (n=134, z=-2.49), NFL prop -4.24% (n=3,191, z=-2.52), and pooled price band -120..-101 -5.26% (n=3,706, z=-3.38). Best positive is NFL ml +16.35% (n=79) at z=+1.89 — inside 2SE. **So do NOT lower the tier floor:** it would feed the ladder from flat-to-negative cells, and the ladder own data says its stronger qualifications did worse. Andy 2026-12-07: "I have no ineterst in opakring the ladder" and "i ahveinetretson putting forth the ffoert ot fix it" -- so parking is OFF the table and the work is to make it fire honestly. That work is now **B310** (the park reason was a guess -- FIXED), **B311** (26 of 59 picks have no rank input at all -- the largest supply lever) and **B312** (the ML->spread reroute, measured, inside 2SE, do not ship yet). The tier floor stays where it is: the ladder own data has its STRONGER qualifications doing WORSE (STRONG -36.99% n=26 vs PRIME +1.81% n=40; gates=5 -25.25% n=23 vs gates=4 +3.41% n=37), so lowering it would feed a compounding surface from flat-to-negative cells. See B309. |
| **B305** | MOSTLY CLOSED 12-06 | **UPDATE 2026-12-06 (second pass): the freeze is now in the DATABASE for all six sports, not in a resolver.** `20261206a` put `enforce_pick_lock()` on all six context tables and `20261206b` gave it the publication rule: a stamped pick's side/market/team is frozen, the LINE still tracks the market, and the ONE admitted correction is a heavy-ML de-risk (`ml -> rl/spread`, same side, same team) while no side receipt has published. `apply_pick_gates_post_pass.py` pre-flights publication for every sport and reports what a receipt blocks instead of retrying it. Verified live: 12 NCAAB refusals in `pick_lock_drift`, and 0 published-but-unstamped unstarted picks across all six sports. **What remains:** the 23 post-hoc mutators are still not merged into one composer — they are merely fenced by the trigger — and the stamp-window in B306. Original note follows. **The publication freeze is in ONE of five resolvers.** 2026-12-06 shipped `_published_games` in `ncaab_resolve_primary_play`: a pick with a PUBLISHED receipt is now frozen, not just one whose game has tipped. The other four sports have the same gap and it is live -- NHL Nashville @ St. Louis published `Under 6.5` @ -134 on 12-05 22:37Z and `primary_play` later read `Over 6.0` at tier LEAN: opposite side, different number, different tier. Found by `consistency_watchdog.badge_detail_drift`, repaired with `restore_published_pick.py --sport NHL --apply` (5 rows). NCAAB is the only sport with a dedicated `*_resolve_primary_play.py`; the other four write `primary_play` through `{sport}_game_context.py` + `defensive_gates` + `apply_pick_gates_post_pass.py`, so the freeze has to go at whichever of those actually rewrites a stored pick -- most likely the shared post-pass, which already runs per sport. **This is the exact root pattern behind most of 12-06: an invariant that lives in one of N writers to the same column** (the `.env` guard missing from 3 of 407 files, the totals tier cap in one of two composers, `line` on a total in one of two, the line-repair tool scheduled for 4 of 5 sports, `run_step.sh` on some steps and not others). Fixing it per-sport again reproduces the pattern; the durable fix is ONE composer per column with the gates as inputs rather than later overwrites. |
| **B152** | OPEN | **🔥 SCHEMA GUARD — the prevention for today's outage.** Validate column/table names against the live schema once per run and fail LOUDLY on a miss. Today every dead query (`anytime_td`, `home_qb`, `ncaaf_pipeline_props`, `kickoff_utc`, `close_locked_at`, `close_spread_*_price`) was swallowed by `if r.status_code != 200: return []` and the step exited green. Fifth occurrence of that class. |
| **B153** | OPEN | **Stop swallowing non-200s.** `if r.status_code != 200: return []` must log status + URL. A 400 is a bug in our code, not a quiet day. Paired with B152. |
| **B154** | OPEN | **Request budget in the nightly.** Daily request count + 4xx rate, loud failure above threshold. Today the FIRST signal that we were issuing 214k requests/day was the app going down for paying users. |
| **B142** | OPEN | **🔥 LIVE: a published pick with no line and no price.** Receipt 3278802 (NBA game_read, NOP @ UTA tonight) is `pick_label: 'Over'`, `pick_line: null`, `pick_odds: null` — a user cannot act on it. Forward-dated NBA reads have no price at all: 3/12 today, **8/8** on 10-24, **5/5** on 10-25, with conviction compressed to 50-54 vs 52-62 on graded days. Wrong data in front of users, so it leads. |
| **B144** | **DONE 2026-11-17** (`reconcile_stale_side_receipts.py` extended + SCHEDULED) | **It was never an override — it is one mutable row read twice.** Re-measured on the citation join (`source_id` resolves 4,455 of 4,457): **54 live receipts back the opposite outcome** (26W-28L, latest game 10-27) and **163 name a different market** (143 graded, 87W-56L, running to 11-04). `jerry_reads` is UPDATED IN PLACE and `published_at` is a copy of the read's `generated_at` at write time, so "the read moved after the freeze" is directly observable: **85.5% of market divergences vs 41.4% of agreeing rows**. The 10-22 future-date guard already closed the side class (**0 after 10-22**); what is left is the same-day race its own comment predicted. The repair tool existed, ran ONCE by hand on 10-28, and was **scheduled nowhere** — now in `nightly_cross_sport.sh` after `backfill_public_receipts`. Extended: market+side selection (61 visible to the old selector, 163 real), NCAAB start times, idempotency (**66 of 68 voided rows it re-selected were already repaired**), the shared B142 guards (18 priceless / 3 lineless replacements), guard-before-void, and a not-started defer. **106 repairable, awaiting Andy: MARKET -14.72u, BOTH +8.58u.**  **CLOSED 2026-11-17**: re-measured on the citation join as **161 diverged live `game_read` receipts** since 11-01 (95W-65L published against 84W-66L the reads call for, net **-11W +1L**). Andy directed the clear-out; `receipt_divergence.py --apply` **voided 161, replaced 161, failed 0**, and a re-run now reports **diverged: 0**. The ungraded half is repaired automatically on every `backfill_public_receipts` run, so the class cannot silently re-open. |
| **B143** | OPEN | **🔥 `actual_value` is NULL on 98% of graded prop receipts** (2,458 of 2,507 since 09-23; MLB 41/986, NFL 8/1521). The user sees "Loss" and never learns what the player did. Directly undercuts "we show the receipts," which is the brand. |
| **B134** | OPEN | **🔥 NFL FULL RETRAIN + ENGINE REWEIGHT — start after Week 7 (≈Mon 2026-10-27).** Andy: *"we are in week 7 almost halfway through the season, it is time."* Four parts: (a) retrain spread/total on 2026 weeks 1–7; (b) audit **how it predicts scores** — bias and MAE on home and away points, not just margin; (c) audit the **overall engine weighting** — what each signal contributes once everything is factored in, and what each is worth alone; (d) **find the pattern in the last 6 weeks** of NFL data. Walk-forward throughout, every candidate weight measured against the **close**. |
| **B135** | OPEN | **NFL recalibration cadence.** B134 is the one-time retrain; this makes it recurring. Today: spread/total retrains **~yearly**, `apply_prop_refit` is **MLB-only**, and NFL props have **no per-signal calibration** — every edge-detected prop defaults to STRONG. We ship the same model every weekend. Blocked on B134: can't set a cadence before the first retrain shows what actually moves. |
| **B141** | OPEN | **NHL full assessment.** Same treatment as B134 and B139. Known material to start from: the engine is one-sided; three different win probabilities exist and the read quoted the hidden one; prop inputs **lose to the price**; props carry an over-bias (info-only today); the `rl` market was judged not viable on merits; records were 100% preseason until fixed. Decide per market what we publish — and what we stop publishing. |
| B129 | OPEN | **Vault match dive** — status and update. How many patterns, match rate per sport on the forward slate, graded record with n, whether any pattern moves a tier today, whether any is a restatement of another. |
| **B138** | OPEN | **Prop Jerry deep dive** — performance since inception, by sport / market / tier, and what actually improves it. |
| **B157** | **DONE 10/23** (`31ef6ed9`) | **AUDIT EVERY SCRIPT FOR "WRITTEN BUT NEVER SCHEDULED."** Four found in one day: `nba_player_log_ingest.py` (root of B155 — no NBA prop grading possible), `split_sharp_card_record.py` (Sharp breakdown frozen a month in front of users), `refresh_calibration_notes.py` (same, caught 10-21), and `cross_sport_lines.yml` (workflow_dispatch only — the Fade’s only input). Each ran once by hand, then silently never again. Build the scheduling equivalent of `schema_guard --audit`: list every `mlb_pipeline/*.py` that writes to the DB and is referenced by no workflow. | **Shipped:** `audit_unscheduled_writers.py` — reachability-aware (workflow name OR transitive import), in the nightly as a detector. 412 writers scanned, 475 reachable, **54 need a decision**, 37 one-shot by name. Triage of the 54 is the follow-up, tracked at B167.
| **B155** | WIP | **NBA prop scoring — root cause found and the top link fixed.** The chain: `nba_player_log_ingest.py` was in NO workflow → zero player game logs for played games → nothing to grade → **0 graded props of 7,500** → no calibration → tier hardcoded `COVERAGE` (`nba_generate_props.py:209`) → `v_nba_props_publishable` returns 0 → The Sharp has no NBA props. **DONE:** ingest scheduled in `nba_pipeline.yml` after the resolver, and backfilled 367 player-games from 16 box scores (10-20: 68, 10-21: 254, 10-22: 45). Conviction already exists on 100% of rows with real inputs (`projection`, `proj_vs_line_edge`, `player_l5/l10_hit_count`, `minutes_played`, `lineup_state`), so the scorer is NOT missing — only the tier mapping. **NEXT:** build the NBA prop grader (writes `result`/`final_value` from `nba_player_game_logs`), let outcomes accumulate, THEN calibrate tiers against the line. Do not assign tiers before that — that is exactly how NFL ended up defaulting every edge-detected prop to STRONG. |
| **B156** | **DONE 10/23** (`773abcc3` then `1091e576`) | **Football spreads on The Sharp — BANDED, not banned.** The first pass cut all football `rl`/`spread` (NFL rl 2-11-1, NCAAF rl 16-19, −9.72u on n=49). Andy caught the scope: that would have taken NFL **dark** on 3 of the last 4 Sundays (10-04 5→0, 10-11 7→0, 10-18 2→0). Re-measured on all 435 published football spread picks and the market splits on line magnitude: **|line| ≤ 7 flipped is 66.0% n=103 CI[56.4,74.4]** (and **81.8% n=22** at tier STRONG, which is all this surface publishes), **|line| > 7 is 49.0% n=253**. **SUPERSEDED 10-24:** that >7 figure pooled a real edge at 8.5–10.5 with noise at 13.5+. Walking the cutoff, the flip clears breakeven all the way to **|line| 10.5 (62.0% n=121, CI[53.1,70.1])** and peaks at ≤7 (71.0% n=69). Band is now 10.5 in `MAX_MAGNITUDE_BY_SPORT`. Past 10.5 stays banned; short is **flipped onto the other side** and published, priced from a genuinely posted `line_history` quote (2+ books on the exact flipped line, else the pick is dropped). Flip runs last so the no-edge and LR-shadow gates still judge the engine’s own pick. Grader needed no change — verified it reads the receipt’s `pick_side`/`pick_line`. |
| **B139** | OPEN | **The Sharp: answered 10-23, and it is NOT selection.** Caps are not binding — NBA cap 3 produced 2, NHL cap 3 produced 0, NCAAF cap 5 produced 0, global cap 20 produced 3. The surface is starved because its only profitable input (MLB props) is ending and no replacement can exist until **B155**. Record reconciles, and on **10-24 the basis changed back**: lifetime **531-384-10, +81.72u**, sides+props MATCH on every window (`SHARP_LEGACY_FREEZE` restored to True — see B174). The 543-402-3 / +36.77u figure was the receipt-only basis that shipped for one day. Ledger thinness is the same cause, same candidate pool. **Blocked on B155.** |
| B131 | OPEN | **NCAAF v3 == SP+** byte-identical on 307/307 points and totals. One opinion presented as two. Modelling fix, not display. |
| **B180** | OPEN · **TEMPORARY, REMOVE AFTER REVIEW** | **A 06:00 UTC Sunday cron was added to `ncaaf_pipeline.yml` so Saturday 10-24 grades overnight** instead of waiting for the 13:00 UTC (9am ET) resolver. The last Saturday kickoff is 10:15pm ET and finishes ~1:30am, so 2am ET is after the window and seven hours earlier than the standing job. Same job, run once, no extra request volume. A matching `DOW=7 HOUR=06 -> resolver_only` case was added to the mode detector, because without it the slot falls through to `mode=full` and runs the entire pipeline at 2am. **Delete both once the weekend is reviewed.** |
| **B181** | OPEN | **3 forward receipts were frozen on the OPPOSITE side of their pick and had to be voided** (LA@LV `LV +6.5` vs pick `LA -5.5`; DAL@PHI `PHI ML` vs `DAL -4.5`; CAR@GB `GB -7` vs `CAR +3`). All 27 forward-dated NFL `game_read` receipts came from ONE batch on 10-13/14/17, written 12 days ahead, before `backfill_public_receipts.py` gained its future-date skip — so the guard is working and this is legacy, not an ongoing leak. The remaining 24 still agree with their pick. **What is NOT fixed:** `pick_side`/`pick_line` are immutable, so a receipt frozen on a stale side can only ever be voided, never corrected. Any future early write has the same one-way door. Worth asserting at write time that the game is within the lock window, not merely not-future. |
| **B185** | OPEN | **Sleeper pull: what we take, what they actually have, and what we DO with it.** Andy: *"i know whatw e oull what they ahve and what we use their data for currently"*. Two pullers exist and both are scheduled — `nfl_sleeper_projections_pull.py` (`nfl_pipeline.yml`) and `nba_sleeper_projections_pull.py` (`nba_pipeline.yml`) — storing per-player projections: `proj_pass_yds/tds/ints/attempts`, `proj_rush_yds/tds/attempts`, `proj_rec_yds/tds`, plus `proj_targets`. Known consumers: `nfl_panel_projection.py` (Sleeper is the PRIMARY source, ESPN the fallback) and `nfl_player_projection.py`. **Three questions to answer with measurement, not a read of the code:** (a) **what are we leaving on the table** — Sleeper's API also carries injury designations, depth-chart order, trending add/drop and snap-adjacent usage we may not be pulling at all, and the depth chart matters because `nfl_current_depth_chart.json` is the stale file behind B161 and the QB-staleness problem; (b) **is their projection any good** — `nfl_player_projection.py:322` already notes a comparison against "sleeper's 61.5" on a thin 85-game basis, so measure Sleeper's projection against the LINE per market, the same test that found our own QB projection barely beats a constant; (c) **`proj_targets` is pulled and consumed by nothing** (see B184), so at least one field is already dead weight. Feeds B136 (NBA player projections) and B183. |
| **B188** | **DONE 10/25** | **The 10-24 NCAAF records now grade the side we published.** Audited all three remaining surfaces against the final scores, then void+reconstructed under Andy's authorisation. **sweat_card: 3 fixed** (BYU -7.5/Iowa -7.5/Indiana -7.5 held the pre-flip side while the card displayed UCF/Minnesota/Michigan +7.5, all three WINS) -> d30 **54.7% -> 56.5%**, and ROI flipped sign **-1.22% -> +2.32%** (-1.96u -> +3.74u). **game_read: 14 fixed** -> **27-17 -> 24-20**, i.e. correcting it made the record WORSE because the flips went both ways (5 LOSS->WIN, 8 WIN->LOSS, 1 unchanged). Cross-check passed: the corrected receipts equal an independent grading of all 44 published `call_text` values (24-20 both ways, two code paths). **sharp_card: nothing to fix** (the 3 flagged rows are deliberate voids; void != LOSS). **fade: nothing to fix** -- 0 wrong side, 0 wrong grade, 7-3; the "4-6 displayed" in the original report is a DISPLAY bug, so that part moves to a UI item, not a data one. Unblocked by migration **20261025a** (a voided receipt kept its unique key, so void+republish was impossible until the constraint became a partial index over live rows). Two schema facts found en route: `source_id` is NOT NULL and `capture_mode` is CHECK-constrained to ('live','reconstructed'). **Root cause B171 is still open** -- this will recur next Saturday. |
| **B186** | **DONE 10/25** | **🔥 The Sweat Card recap left WINNERS stuck Pending forever, and under-reported the day.** Andy: *"record reads 2-1 and should be 5-1"*. He was right. `_resolved_result()` matched a top_8 leg to its grade via `receipt_lookup[label.lower()]` — a pure LABEL match. The card displayed `UCF +7.5`, the only receipt on that game said `BYU -7.5` (the pre-flip side), no match, so the leg returned `null` and sat **Pending permanently**. Three winners invisible: UCF +7.5, Minnesota +7.5, Michigan +7.5. Recap read **2-1 with 3 pending** on a day the card went **5-1**. **Fixed:** a game pick now grades itself from the box score when no receipt matches — parsed by SHAPE (trailing signed number is the line, text before it the team, `game` gives away/home), per [[feedback_parse_a_pick_by_shape_not_vocabulary]]. A real graded receipt still wins; this only catches what would otherwise stay Pending. Verified on all 6 of yesterday's legs before republish; recap now reads `wins 5, losses 1, pending 0`. **Note this is a SYMPTOM of B171** — the root cause is still that the receipt holds the pre-flip side. |
| **B187** | OPEN | **`sport_registry` notes are stale, NFL worst.** Andy: *"updat prop jeerry s very stale sports registry note as it metniongs somehting about weeks 3-4"*. Verified: **NFL's row has not been updated since 2026-08-09** — two and a half months, and we are in week 7. It carries only a generic `today_note` ("Full analysis populates by Thursday morning") with **no `state_message` and no `calibration_note`**, so Prop Jerry shows no calibrated context for NFL at all while NHL and UFC both carry live W-L sentences. The specific "weeks 3-4" string was NOT found in `sport_registry` text, the app `.tsx`, or `refresh_calibration_notes.py` — so locate it first (candidates: a prop-tab note, a frozen `input_snapshot`, or hardcoded copy) rather than assume. While there: `refresh_calibration_notes.py` already auto-generates these from `surface_records`, so the fix is probably scheduling/coverage, not writing new copy. |
| **B182** | OPEN | **📊 PROP GRAPH REBUILD — Andy supplied a reference design.** Bar per game with the VALUE labelled on each bar, hit/miss colour-coded against the posted line, the line itself as a labelled dashed reference (`O 92.5`), the two most recent games called out with a darker chip, and a summary strip underneath: **SZN / H2H / L5 / L10 / PREV**, each showing hit% AND the average in that window (e.g. L10 `20%` over `62.50`). Dates + opponent on the x-axis with `@` for away. Today's graph shows less and reads worse. Pairs with B138 (Prop Jerry dive) and the RUNBOOK at [[feedback_prop_graph_rendering_912]]. **Client work — needs a build, so it rides 1.0.5+.** |
| **B183** | OPEN | **🔥 PROPS HAVE NO OPPONENT LINE, AND THE TWO WORST FAMILIES ARE THE TWO WITH NO USAGE DATA.** Andy: *"factor in opponent stats line for the prop market type so says qb rushing eyards defense rushing yards allowed by qb"*. Measured over 1,247 graded props: usage metrics attach to RECEIVING props at 98% coverage and **0% on rushing, 0% on passing** — and `rush_yds` runs **41.2% n=68**, `pass_yds` **41.5% n=65**, the two worst families in the window. Every prop needs the opponent mirror of its OWN stat: QB rush yds vs rush yds allowed **to QBs**, WR rec yds vs pass yds allowed **to WRs**, RB rush yds vs rush yds allowed **to RBs**. `compute_nfl_positional_defense.py` already exists and B126 says the opponent factor was the ONLY factor that helped the QB projection (−2.4 MAE). Also wire REGRESSION into the graph + score: a player far above his season average is a fade candidate, the same concept the engine lacks on sides (B178, [[project_engine_cannot_reason_about_regression_1023]]). |
| **B184** | **RETRACTED 10/25** | **The 70% `l4_targets` finding does not replicate.** The premise was `l4_targets` 9+ at 70.0% CI[52.1,83.3] on the 1,247-prop window. Re-measured over 3,399 graded NFL props since 09-19: **9+ is 49.4% n=162**, and the whole ladder is flat (0-2 49.9%, 3-5 49.3%, 6-8 45.9%). `l4_wopr` is flat too (47.6-49.5% across every bucket). So usage does NOT carry the dose-response the original window suggested, and wiring the 9+ threshold into the scorer would have encoded noise. Keep `proj_targets` unused. The real signals are in **B193**. |
| **B178** | OPEN | **🔥🔥 TIER IS PREDICTIVE, AND WE APPLY IT BACKWARDS ON BOTH BANDS.** Measured on 402 graded football spread receipts, tier joined from `primary_play` (see B179 for why not the receipt), split-half validated: **NCAAF >10.5 STRONG+ = 59.5% n=74, ROI +13.5%, and it HOLDS in both halves (56.8% early / 62.2% late)** — the only cell that does. Same band at LEAN/COV/PASS is 45.9% n=122. But **≤10.5 STRONG+ is 34.4% n=61, BELOW breakeven and worsening (25.8% late)** while ≤10.5 LEAN/COV/PASS is 42.2%. Pooled, the two cancel to "STRONG 48.9% vs LEAN 46.6%", which is why this read as noise until it was banded. **Consequences: (a) The Sharp BANS long football spreads (B156) — its best twice-validated football population, and that ban is what excluded Texas State −13.5 from Andy's 10-24 curation; un-ban >10.5 at STRONG+. (b) Keep flipping ≤10.5 STRONG+ — tier being inverted there is exactly why the flip runs ~66%. (c) Drop ≤10.5 LEAN/COV/PASS, no edge either way. (d) NFL ≤10.5 STRONG+ is 32.0% n=25 against LEAN/COV/PASS at exactly 50.0% in BOTH halves — inverted too; too little NFL long data to judge. (e) CONVICTION IS USELESS AS A RANKER: NCAAF is non-monotonic and the 65–74 bucket is the WORST at 35.3% n=51 — and we rank by it today.** Feeds B134(c) and B139. |
| **B179** | **DONE 10/24** (`8d55bf30` + `backfill_receipt_tier.py`) | **`public_receipts.tier` was EMPTY on all 327 graded `game_read` spread rows**, so the gate that decides what users see cannot be scored from the row that gets graded. The 88 STRONG/PRIME receipts all sit on `sharp_card`/`sweat_card`, which admit STRONG+ by design, so pooling surfaces compares a curated slate against every game. B178 had to join tier from `primary_play`, which is MUTABLE — a re-score after the game shows the current tier, not the published one. Exactly the same defect class as `signal_attribution.signal_side` (fixed 10-24): **the discriminator is not stored on the graded row.** Stamp tier and conviction at receipt-write time. | **Shipped:** writer now reads `input_snapshot->primary_play->>tier` (frozen at read time, immutable). That alone was NOT enough — the receipts upsert is `resolution=ignore-duplicates`, FIRST WRITE WINS, so a re-run reported "written=496" and changed nothing. `backfill_receipt_tier.py` does the explicit UPDATE: **739 rows stamped** (NCAAF 364, NFL 103, NHL 231, NBA 41) in **37 Supabase requests** by grouping ids per tier and PATCHing in chunks. Only null-tier rows are touched, so it is idempotent and cannot overwrite a real tier. Verified safe before writing: NO query anywhere filters public_receipts on tier, and the app’s tier chip was removed from that surface, so no published record moves. MLB’s 786 stay null — its reads carry no tier in the snapshot. **B178 then re-measured off the receipt instead of the mutable join and got STRONGER: >10.5 STRONG+ 60.5% n=81 ROI +15.5%, early 62.5% / late 58.5%.** |
| **B171** | OPEN | **🔥 The flip runs AFTER the receipt writer, so 32 games display one side and grade another.** `flip_football_spreads.py --over-receipts` had to be invented on 10-24 because every NCAAF game already carried a frozen `game_read` spread receipt by the time the flip ran. It is accepted only on DIRECTION — the original side is the one that went 0-5, so the record scores our worse side and understates us. Move the flip **before** receipt publication in `ncaaf_pipeline.yml` / `nfl_pipeline.yml` and the whole divergence class disappears; `--over-receipts` then becomes a break-glass flag instead of normal operation. |
| **B172** | **WIP — BLOCKED on one SQL paste** | **🔥 Nothing alerts when a PUBLISHED RECORD moves more than the day's results can explain.** On 10-23 the all-time Sharp went +81.21u → +36.77u overnight with nothing on screen explaining it; the only detector was Andy reading the card. There is **no `surface_records` history table at all**, so day-over-day movement is unmeasurable after the fact. Snapshot `surface_records` daily, then alert when `units_net` moves by more than the newly-graded picks could account for. This is the item that takes a whole class of fire off his desk.| **Built 10/24:** migration `20261024a_surface_records_history.sql` + paste-ready `_apply_20261024a_...md`; `snapshot_surface_records.py` (ET grain, merge-duplicates so an intraday change is not frozen out, refuses to write an empty snapshot); `watchdogs.check_record_discontinuity` registered in CHECKS — budget is `2.0 x new_picks + 1.0`, CRITICAL on lifetime/epoch. Snapshot step wired into `daily_card.yml` right after `compute_surface_records.py`. **Both pieces are INERT until the migration is pasted** (writer 404s; the check returns None on 404 by design so it cannot cry wolf about a missing table — which also means `--dry-run` printing `clean` today is NOT a pass). After the paste: run the snapshot once by hand, and the check goes live on the SECOND ET day, because one snapshot is not a comparison. |
| **B173** | **MEASURED 10/25 — CANNOT BE FIT YET, and here is exactly why** | **Signal weights still cannot be fitted, but the reason is now specific rather than "unblocked".** Three hard blockers found by measuring `signal_attribution` rather than assuming it was ready. **(1) SAMPLE.** Distinct GRADED (game, pick) rows: NCAAF rl **336**, NCAAF ml 132, **NFL rl 56, NFL ml 34**, NFL total 9. With ~20 enabled signals, 56 observations is under 3 per parameter -- any NFL coefficient would be overfitting, and pooling with NCAAF is the "pooled bands cancel" error. **(2) COVERAGE.** Attribution captures only **7 distinct signal keys on NFL and 10 on NCAAF**, not the ~20 enabled. You cannot weight what is not recorded, so expanding attribution coverage is a PREREQUISITE, not a follow-up. **(3) COLLINEARITY — the panel is one voice inside the signal layer.** `COHORT_NFL_HOME_FAV` points HOME on **59 of 59** rows: it is not a signal, it is a LABEL, and its "30.0% hit rate" is simply the home-favourite base rate. `LR_SHADOW` agrees with it on **90% (46/51)**, so the ensemble has been counting the home-favourite view at least twice. `OFF_RATING_GAP` is the only semi-independent voice (52% HOME, 63-71% pairwise agreement) and it measures **32.7% n=52**. **Univariate results** (graded on the SIGNAL's own side off close_line + actual_margin, so our selection never enters it): NFL `LR_SHADOW` **26.5% n=49 CI[16.2,40.3]**, `COHORT_NFL_HOME_FAV` 30.0% n=40, `OFF_RATING_GAP` 32.7% n=52 -- all three ANTI-predict with CI upper bounds below the 52.38% breakeven. On NCAAF **nothing predicts**: best is `COHORT_NCAAF_HEAVY_HOME_DOG` 63.2% n=57 but CI[50.2,74.5] does not clear. **Also found:** `close_line` is stored with an INVERTED sign on **2026-09-12** only -- all 26 NCAAF rows where the cover formula disagrees with the stored result fall on that date and the opposite sign explains 26 of 26. Exclude that date from any fit. Convention validated per sport: NFL 56/56, NCAAF 310/310. **DO THIS FIRST:** expand attribution coverage, strip `COHORT_*_HOME_FAV` out of the weighted ensemble and make it a conditioning BUCKET, de-duplicate the LR/COHORT collinearity, then accumulate n. Feeds **B190**. |
| **B174** | OPEN | **`surface_records` has no `allocated` column, and its absence rejected a 10-row write.** `split_sharp_card_record.py` stamps which buckets contain the allocated frozen residual; PGRST204 refused the whole upsert while the log printed "reconciles YES". Column dropped from the payload as a stopgap, so the estimated portion is currently only visible in run output. Add the column (migration ends with `NOTIFY pgrst`), restore the stamp — the frozen-era split is an ESTIMATE and the row should say so. |
| **B175** | **DONE 10/25** (`assert_publish_invariant.py`) | **One invariant, asserted after every publish: badge == read == card == receipt, on SIDE and MARKET.** Andy: *"why cant we get on same page with records and resolvers it always something every day"*. Built and wired into all four pipelines (NFL/NCAAF/NBA/NHL) as a hard step -- NO `continue-on-error`, placed last, because an advisory version of this check is a muted one and that is the exact mechanism that hid a dead depth-chart scrape for 39 days. **First run on the 10-25 slate found 8 real disagreements across 24 games**: NFL IND@MIN (4 surfaces say `IND +7`, the badge alone says `MIN -5`), NBA IND@BKN and NHL MIN@VAN + MTL@WPG on opposite SIDES, plus 4 MARKET-only rows and 7 line-drift warnings. **Two design decisions that make it usable rather than noisy:** (a) `fade` and `ledger` are EXCLUDED -- the Fade's thesis is to oppose public money so it is *expected* to disagree, and on the first run it generated 5 of 16 false criticals purely by doing its job; (b) it reports the MAJORITY and names the DISSENTER rather than assuming the badge is authoritative -- the first version printed four rows blaming the three *correct* surfaces on IND@MIN. `--fail-on side` by default: a SIDE mismatch fails the build, a MARKET-only one shouts, because MARKET is the known **B144** population (237 of 1,754) and a permanently red step gets ignored. Tighten to `--fail-on any` once B144 clears. Read-only by design -- it never repairs, because an automatic repair is how a wrong side becomes permanent. |
| **B176** | OPEN | **NFL has no own number: `projected_spread_raw` correlates +0.11 with actual margin (n=90), against NCAAF's +0.55 (n=336).** The anchored version scores better (+0.31) only because it imports the market. This is the direct cause of NFL curated spreads at 27.1% / −45.9% ROI — we publish off a projection with almost no signal. NCAAF by contrast runs on live current-season data (254/254 October rows) and its own number is real, though conditional on the close it adds only +0.10 CI[−0.10,+0.31]. Also: `projected_spread_source` is NULL on 215/472 NCAAF rows, `sp_plus` on 254, `epa` on **3**, and NFL has no source column at all. Belongs inside **B134**. |
| **B177** | **DONE 10/26** | (hygiene) **`MEMORY.md` trimmed back under its cap: 27,789 → 24,309 bytes.** 18 index hooks had grown into paragraphs and the tail of the index was being dropped from every session. Hooks now keep their link and lead clause only; detail stays in the topic files, which is where every one of those links already pointed. Nothing was deleted — no memory lost a row, and all 236 links verified intact. Two new entries added the same pass (`feedback_walk_forward_misses_feature_leak`, `project_prop_edge_was_the_l5_leak_1026`). |
| **B197** | OPEN | **🔥🔥 THE 9/22 L5 LEAK IS STILL IN THE STORED VALUES, and it was the only prop "edge" we had.** The fix bounded the *fetch*; it never rewrote what was already written. `_stat_avg_l5` is written at `backfill_prop_lookback.py:791` from `recent`, and on pre-fix rows `recent` came from the unbounded season gameLog — so **12,316 of 12,934 graded, priced, enriched MLB prop rows have their own game, or a LATER game, inside their stored lookback window** (deGrom 08-31 UNDER 17.5 outs carries `{"date":"2026-08-31","value":21.0}` as entry one; Rece Hinds on 09-14 carries entries dated 09-15 and 09-16). **What this invalidates:** (a) the ratio-quintile rule I was about to ship — rebuilt bounded, UNDER Q5 goes **+10.1 vs BE / ROI +14.92% → −1.5 vs BE / ROI −3.72%**, and the clean quintile ladder is FLAT (every UNDER bucket −0.4 to −1.6 vs its own breakeven); (b) **MLB tier PRIME, pre-fix 73.6% / +14.6 vs BE / ROI +23.69% n=1890 → post-fix 55.8% / −0.5 / ROI −3.51% n=163**; (c) the "conviction is monotonic 48.5→67.0%" claim, which was a RAW hit rate across the leaked window. **The honest state of the MLB prop book: −6.1% ROI pre-fix and −6.5% post-fix — we select props that lose to the closing price, and the fix did not change it.** **Repair is possible in place and needs no API calls:** `_stat_last10` stores per-game rows WITH DATES, so a bounded L5/L10/season average can be recomputed from data already on the row. **Not user-facing** — `fetchPropHistory` is a no-op stub since the BDL removal and both keys sit in the app’s `METADATA_KEYS` blocklist (`app/index.tsx:263`), so no subscriber has seen a contaminated window. Until repaired, **no analysis may read `_stat_avg_*` on pre-9/22 rows** and MLB prop tier records must not be surfaced. Method note: walk-forward printed STABLE EDGE on every contaminated cut — it cannot see feature leakage, because uniform contamination looks like stability. Audit B193’s gate the same way before shipping it. |
| **B198** | OPEN | **NHL props are completely ungated — there is no tier to be right or wrong about.** Of 12,034 graded, priced, in-band NHL props, **11,988 sit at conviction 0-49 and EVERY SINGLE ROW is tier COVERAGE**. No gate, no discrimination, one numeric signal key — 12,034 props at **−6.80% ROI**, which is the undifferentiated market price. This is the concrete "lift NHL" task and it is plumbing before modelling: the sport has volume (37,856 graded props, 3x MLB) and no selection layer at all. Do NOT assign tiers off a projection first — that is how NFL ended up defaulting every edge-detected prop to STRONG (B135) and how NBA nearly did (B155). Build the discriminator, measure it against each bucket’s own breakeven, then map tiers. Pairs with B141. |
| **B199** | OPEN | **NFL prop conviction is flat and PRIME is the WORST tier.** corr(conviction, price) = −0.002 on n=3,968 and every conviction bucket lands between −2.3 and +1.0 vs its own breakeven. Post-fix tier ordering is inverted at the top: **PRIME −5.7 vs BE / ROI −10.94% n=168** while **LIGHT is +1.9 / +3.37% n=688** and COVERAGE is −11.8 / −25.15% n=77. Same shape as `project_anytime_td_conviction_inverted_1022`. Either rebuild conviction off projection-vs-price or stop ranking by it — ranking by a flat field is what makes the top of the board look curated when it is not. Feeds B134(c). |
| **B200** | OPEN | **🔥🔥 `open_spread` IS A COPY OF `close_spread` — we hold NO line-movement data.** 1,967 of 1,967 NFL rows with both columns are identical, same for `open_total` / `close_total`, and every open-close diff is exactly 0.0. The sweep reported `no real move n=1742 50.5%` for every bucket, which is the ABSENCE of the data, not a finding about movement. **Why this is the expensive one:** B-ref `project_spread_residual_unpredictable_1018` tested 151 features against the spread residual and found exactly ONE survivor — post-publish line move, ~16 points of real information. The single most promising signal anyone has measured here, and the column that would carry it is a duplicate. `line_history` is the real source (see B-ref `project_line_history_outage_921`): either populate `open_*` from the earliest quote per game, or stop writing the columns so nothing mistakes them for openers. **Do not compute movement from `open_spread` until fixed** — it returns 0 and reads as "movement does not matter". |
| **B201** | OPEN | **NCAAF weather is 69% missing, so the one VALIDATED lens cannot ship on our biggest slate.** wind >= 12 → UNDER is validated on NFL over 28 seasons (walk-forward 55.8%, CI[52.9,58.6], 17 of 26 seasons, control side 49.3%). NCAAF has 15,655 completed games — more volume than NFL — and the lens is unusable: `ncaaf_game_results.wind` is empty on **all 6,563** games carrying a `close_total`; weather lives on `ncaaf_game_context` which has **654 rows total, wind on 200, `weather_source` NULL on 454**. Only **153** join to a graded total and only **27** reach wind >= 12, so the transfer test is **INCONCLUSIVE, not negative** — do not record "wind does not work on NCAAF", nothing was measured. Open-Meteo’s historical archive needs no key and the OPENWEATHER key is already in GH secrets (B-ref `project_weather_pullers_silent_noop_1009` — never ask Andy for it; a fail-loudly guard in front of Open-Meteo already cost NCAAF five weeks of weather). Backfilling kickoff weather turns one validated signal into a deployable one. |
| **B202** | **BLOCKED — DO NOT SHIP** (was OPEN, same day) | **The wind lens is validated on a number we cannot bet.** The 28-season result (walk-forward 55.8%, CI[52.9,58.6], 17 of 26 seasons, control 49.3%) is measured on `nfl_game_results.wind`, the **at-game reading**. Pregame we only have `nfl_game_context.wind`, an OpenWeather/Open-Meteo **forecast**, and they are not interchangeable: |forecast−actual| mean **4.84 mph** (median 3.0, p90 15.0) and a >=12 trigger agrees on only **13 of 19 (68%)** — the forecast fires on 4 games where the reading fires on 2. Graded on the forecast: **5-7, 41.7%, n=12, ROI −20.46%**, control 44.1% n=34, and the whole 46-game forecast population runs 43.5% UNDER. **n=12 is INCONCLUSIVE, not disproven** (CI[19.3,68.0]) — but it is the only evidence about the version we could act on and it points the wrong way. Two more trigger problems: the forecast is **integer-quantized** (0 of 90 non-integer) with **31% of all >=12 triggers sitting exactly ON 12.0**, so a 1 mph error moves a third of the plays; and **34 of 90 forecasts are exactly 0.0**, which smells like a dome default or a failed pull written as zero instead of NULL. **Blocked on B205.** When it unblocks, re-derive the threshold on the FORECAST and put it off a modal value. |
| **B203** | OPEN | **Our stored prop projection leans the WRONG WAY and loses to a 10-game mean.** Measured 10/26 on 2,290 graded NFL props against the only honest benchmark, the LINE: slope of `(actual-line)` on `(projection-line)` is **−0.075, CI[−0.156,+0.005]** — not merely uninformative, nearly significantly INVERTED — and its MAE is **12.583 vs 12.228 for a plain bounded 10-game mean** and **10.944 for the line itself**. Third member of this family after `project_anytime_td_conviction_inverted_1022` and `project_nfl_qb_projection_measured_1022` (a league-average constant nearly beat it). Either stop ranking props by it or rebuild it off projection-vs-price. Note a projection is not worthless — all of them beat a single constant (43.581) by ~3.5x — the problem is specifically that the market already holds everything they know. |
| **B204** | OPEN · **RESCOPES B183** | **The opponent mirror is ALREADY PRICED — B183’s premise is answered NO.** B183 proposed wiring opponent positional defense into the prop score, on the theory that `rush_yds` 41.2% and `pass_yds` 41.5% were the worst families *because* they carry 0% opponent usage data. Built the feature properly from all **160,417 player-weeks** in `nfl_player_stats` (opponent-allowed per position per stat, relative to that position’s league mean, bounded strictly before the prop’s season/week) and tested it against the line: standardised slope **+0.022, CI[−0.022,+0.065] — nothing**. Same for `target_share` (−0.015), `wopr` (−0.021), per-opportunity rate (+0.016) and recent volume (−0.000). The ONLY survivor is recent form itself (`l5-line` standardised **+0.061, CI[+0.018,+0.104]**) and at a ~0.06 correlation it does not beat the vig — best betting cut is −0.1 vs breakeven. **So do not expect positional defense to lift those families.** Rescope B183 to DISPLAY value only (users want to see the matchup) and stop treating it as a scoring fix. Two gaps found en route: `nfl_pipeline_props` stores **no opponent column** (0 of 2,047 rows — opponent had to be recovered via the player’s team in his last prior game joined to the schedule), and **1,940 of 4,301** graded NFL props have an unmapped `prop_type` (`anytime_td` 417, `pass_interceptions` 118) so they sit outside every measurement. |
| **B205** | OPEN | **🔥 `nfl_game_results.wind` has been NULL on EVERY game since 2026-10-11 — the only validated edge in the system is dark.** 23 outdoor games, three straight weeks (10-11, 10-18, 10-25), zero wind recorded, while per-season fill ran 79–100% historically and 2026 was fine through 10-04. Cause: `backfill_nfl_result_weather.py` owns that column and **is referenced by no workflow** — run once by hand, never again. Fifth instance of the written-but-never-scheduled class that B157 built `audit_unscheduled_writers.py` to catch, so **check why the audit did not flag it** (it is reachability-aware and this script is imported by nothing). `nfl_weather_pull.py` IS scheduled but writes the ctx FORECAST, a different column. Consequences: (a) the wind lens cannot be GRADED going forward, (b) the forecast-vs-reading question that blocks B202 cannot be answered on real n — only 19 games carry both. Schedule it in `nfl_pipeline.yml` after the resolver, assert the OUTPUT moved rather than the exit code, and backfill 10-11 onward. The script is already safe by construction: never inserts, matches on (game_date, away_team, home_team) not game_id, fills only NULLs, weather columns only, reads back every PATCH. | **ANSWERED 11/04 — it was the NAME, not reachability.** `audit_unscheduled_writers.py` did see the script and exempted it: its `ONE_SHOT` prefix list contains `backfill_`, and that bucket was headed "Unscheduled is CORRECT" and printed 12 of its 52 names. A prefix describes intent, never cadence. The bucket now prints in full and says it is a guess. Two further holes found in the same detector: it read only `.github/workflows/*.yml`, so every step in `nightly_cross_sport.sh` read as unscheduled (`reconcile_card_recap_to_receipts.py` runs nightly and was reported dark), and `WRITE_RE` assumed `requests`, so urllib writers were not counted as writers at all. 448 writers scanned -> 496; 475 reachable -> 539.
| **B206** | **DONE 10/26** (`grade_nba_props.py`) | **NBA props were never graded — now 9,783 are.** Andy: *"Why is NBA unmeasurable also?"* Because nothing wrote `result`. **My earlier claim that `nba_game_results` has no scores was WRONG** — 996 of 1,000 sampled rows carry a `home_score` back to 2024-10-28, and `nba_player_game_logs` had 969 player-games on 10-20..25. Both inputs existed; the grader B155 left open did not. **Shipped:** joins on (player_name, game_date) because `nba_pipeline_props.player_id` is NULL on EVERY row (checked, not assumed); maps pts/reb/ast/pra/threes/steals/blocks/turnovers with `fg3m` for threes since `threes_made` is mostly NULL; writes **Title-case** `result` because the other three sports use Win/Loss/Void/Push and WIN in caps would silently miss every downstream comparison. Three guards: a date with NO logs is **skipped, not Voided** (not-ingested is not DNP, and conflating them books DNPs as losses); a date WITH logs but no row for that player is a genuine DNP so Void (1,023 of them); a name matching 2+ log rows is left ungraded and counted (0 occurred). Batched by (result, final_value) via an encoded `id=in.(...)`: **9,783 rows in 237 requests, 0 failures**, not 9.8k PATCHes (B154). Remaining 1,395 ungraded are exactly tonight’s games. **Follow-up: populate `player_id` on the props writer** so the name join stops being a latent hazard. |
| **B207** | OPEN · **ACT NOW** | **🔥 NBA props have a severe systematic OVER-BIAS — first measurement ever, n=8,760.** Priced from `book_over_odds`/`book_under_odds`: **ALL NBA props ROI −10.50%**, and it is almost entirely one-sided — **overs 42.7% / −15.87%** vs unders 52.9% / −3.66%. EVERY over family is negative: `ast_over` 38.0% **−23.43%**, `pra_over` 43.0% −20.85%, `pts_over` 42.5% −18.10%, `reb_over` 42.3% −15.64%, `threes_over` 39.4% −11.68%. The only non-negative families are `pra_under` **+2.62%** and `pts_under` **+0.66%**. Same shape as `project_nhl_prop_over_bias_1009`, so this is a cross-sport pattern in how we generate props, not an NBA quirk — investigate the generator projection-vs-line asymmetry, not the NBA model. **Immediate action: stop publishing NBA overs** (ban at SOURCE and in the publishable VIEW — a prop-family ban needs all three layers per `feedback_prop_family_ban_three_layer`). Do NOT read the "vs BE" column on the raw output: mean American price is skewed when overs are plus-money and unders minus-money, so ROI is the trustworthy figure. |
| **B208** | OPEN | **NBA + NHL props: in-depth improvement plan (Andy asked for this list).** Both sports share three defects, in dependency order. **(1) NO TIERING AT ALL.** Every one of NBA 8,760 graded rows and 11,988 of NHL 12,034 in-band rows is tier **COVERAGE** with conviction 0-49. There is no gate, so nothing can be right or wrong — NHL sits at −6.80% ROI and NBA at −10.50%, which is roughly the undifferentiated market price. **Do not assign tiers off a projection first** — that is how NFL defaulted every edge-detected prop to STRONG (B135). Build a discriminator, measure it against each bucket OWN breakeven, then map tiers. **(2) THE OVER-BIAS IS THE FIRST THING TO FIX** (B207) and it is cross-sport, so fix the generator, not two models. **(3) NHL HAS ONE NUMERIC SIGNAL KEY** — no recent-form input at all, and unlike MLB there is no `_stat_last10`, so the lookback has to be BUILT (bounded by game_date from the start — see `project_prop_edge_was_the_l5_leak_1026` for what an unbounded window costs). **Sequencing:** B207 (ban overs) then build the NHL lookback, then measure whether recent form beats the line PER SPORT (on NFL it did not: standardised slope +0.061, too small for the vig), and only then tier. **Known-good reference:** MLB ML is the one surface that clears (+11.02%), and MLB prop conviction only *looked* monotonic because of the L5 leak — so do not copy the MLB prop recipe, it was never real. |
| **B209** | OPEN · **ACT NOW** | **🔥🔥 STOP PUBLISHING NFL CURATED SPREADS — 10-26, 27.8%, ROI −47.35%.** Measured 2026-10-26 on every graded NFL spread receipt (n=85, 09-13..10-25), priced from each receipt’s own `pick_odds`: **sharp_card 5-13 (27.8%, −47.31%)**, **sweat_card 5-13 (27.8%, −47.40%)**, game_read 21-28 (42.9%, −17.89%). Breakeven is 52.38%. Every NFL spread surface loses and the curated ones lose roughly half of stake. The engine’s own `audit_note` already says it: *"this is a measured loser, not variance... the tier was never earned."* **This is the one improvement available with no modelling** — removing a known loser raises the published record immediately. NFL MONEYLINE reads are deliberately untouched (+10.7%, and `project_nfl_curated_spread_is_the_leak_1018` says cap spreads, never ML). |
| **B210** | OPEN | **`pick_side` is NULL on 26 of 36 curated NFL spread receipts (72%) — the side we published is not stored on the row that gets graded.** All 26 sit on `sharp_card` (13) and `sweat_card` (13). Consequences: (a) any analysis that derives the covering side from `pick_side` silently DROPS them, which is exactly how I reported the NFL spread engine at 45.8% when the true all-receipt figure is **36.5%** — the 26 dropped rows went **4-22 (15.4%)**, so the omission biased the result optimistically by 9 points; (b) wrong-side detection (`pick_side == prop.direction`, and the badge/read/card/receipt invariant) cannot run on those rows at all. Same defect class as **B179** (`tier` empty on all 327 graded `game_read` rows): the discriminator is not stamped on the graded row. Fix at the receipt writer, then backfill from `pick_label` + `matchup` by SHAPE (per `feedback_parse_a_pick_by_shape_not_vocabulary`), and re-run every side comparison afterwards. |
| **B211** | OPEN · **ACT NOW** | **🔥 `nfl_injuries` IS A DEAD FEED — every status NULL, ~2 months stale, and it is the only availability gate props have.** All 40 PHI rows and all 40 DAL rows carry `status = None`, last updated **2026-08-31 / 09-01**. Consequence found live on the 10-26 MNF slate: **two conviction-84 STRONG props on Saquon Barkley, who has not played since week 4** (PHI played weeks 1-6, Barkley appeared 1-4, and weeks 2 and 4 were 4 and 2 carries — early exits). `nfl_rosters_current` lists him ACT as of 19:56Z, so the roster cannot settle it either: **his availability is unknowable from our data.** Two fixes, both needed: (a) repair or replace the injuries feed; (b) add an **absence gate** — refuse props on a player with a 2+ consecutive game absence, which needs no injury feed at all because the game logs already carry it. The gate is the durable fix; a feed can die again silently, and this one did. |
| **B212** | OPEN | **`nfl_rosters_current` is missing players who are actively playing.** DeVonta Smith (played wk1,2,3,6; carries two props tonight) and Darius Cooper (played all 6 weeks; carries two props) are **absent from the table entirely**, while it correctly carries Barkley, Lemon and McKee. So a roster-status check silently returns nothing for some players rather than failing — the same missing-row-reads-as-no-problem shape as the dead injuries feed. This matters because `nfl_rosters_current` is the source `project_qb_starter_chain_is_backward_looking_1023` named as the authoritative one to use INSTEAD of the 39-day-stale depth chart. An authoritative source with silent gaps is worse than a stale one, because nothing flags the gap. Audit coverage: count active players per team against the week-N box scores and alert on any team short of its skill-position starters. |
| **B213** | OPEN | **A published prop contradicted by the only data point we have.** `Tanner McKee pass_attempts_under 33.5` (id 47920, −115, tier **STRONG**, conviction **81**) on the 10-26 slate. McKee has exactly ONE start — week 6 — in which he threw **45 attempts**. The under needs a 12-attempt drop off the single observation, and the bounded line/L5 ratio is 0.74, which is the OVER-favouring end of the measured distribution. So our own feature points over and we published under at STRONG. This is not a one-off: measured 2026-10-26, NFL prop conviction is FLAT (corr with price −0.002, every bucket −2.3 to +1.0 vs its own breakeven) and tier **STRONG runs 51.4% against a 52.7% breakeven (ROI −2.94%) while LIGHT runs +3.37%** — so STRONG and conv-84 carry no information and should not be surfaced as if they do. Related: B203 (the stored projection is inverted), B199. |
| B5 | OPEN | **`expo-updates` / OTA.** Every client fix is days away; the App State fix missed the 1.0.4 cut by an hour. Highest-leverage infra item. |

| **B214** | OPEN | **🔥 ENGINE REWORK — DISCUSSION FIRST (Andy 11-17).** *"our engine never calibrating and not being good enough is the issue, no more excuses"*. Measured: across **n=1234** graded picks carrying a conviction AND a price, we run **53.2% against 54.8% implied = -1.6pp** — we lose to the prices we bet into. It is a SPREAD problem (**n=600, -3.5pp**; ml +0.4, total -0.9). Conviction is **anti-predictive at the top**: the 70+ bucket is -3.8pp and the only clearly positive bucket is the LOWEST (0-44, +3.1pp); NCAAF 70+ is **-6.7pp on n=118**. Root cause from `assess_engine_all_markets`: our projection has a **WORSE MAE than the market line in 5 of 5** measured sport/markets, and the deviation we actually bet is **noise in 4 and statistically BACKWARDS in NFL spreads** (CI excludes 0). NCAAF `rl:STRONG` is **40.0%, ROI -23.6%** while `rl:PASS` is +7.4% — the games we pass on beat the ones we publish. Full write-up and the discussion questions: `docs/knowledge/project_engine_calibration_discussion_1117.md`. **NOT to be reworked unasked** — Andy wants the discussion first. **ROOT CAUSE MEASURED 11-17 evening** (`audit_conviction_by_engine.py`, n=1738 since 09-01, outcomes from each sport's own graded `home_win`/`spread_result`/`total_result`): **conviction is a linear function of two variables that are both measured noise.** `conviction = 50 + win_score*10 + margin*20`; `win_score` is BELOW breakeven exactly where the formula pays most (0.6-1.0 -> 45.3% n=75, 1.0-1.5 -> 47.6% n=42, vs 50.1% n=383 in the biggest/weakest bucket) and `margin` is flat across all four bands (48.6-53.5%). That is why every calibration pass failed - each re-weighted two terms containing no signal. Three fixes tested in cost order, ALL THREE FAIL: (a) **units** - the column really is 4 formulas on 4 scales (`ensemble_v2` agreement 1247, `lr_v1` probability 458, `conviction_scale` percentile 562, `ncaab_conviction` calibrated p 153; NFL 46% lr_v1 vs NCAAB 0%, so "70" differs by sport while one threshold reads it everywhere) BUT that is not why it fails to rank - **within `ensemble_v2` alone, spearman(conviction, win) = +0.0008, z=+0.03, n=1233**, and lr_v1 +0.0233 z=+0.52. Normalising fixes the plumbing and nothing else. (b) **switch to edge vs price** - **spearman(model edge, win) = -0.1518, z=-3.46, n=521: INVERSE**; >=+10pp claimed edge hits 43.8% (n=64). (c) **price control**, because model vote is a dog proxy and this repo has been fooled twice - the proxy IS real (claim-edge mean implied 55.8% vs concede 65.9%) but **half survives**: pooled implied 45-65%, claim-edge **50.0% n=118 (-6.0pp)** vs concede-price **58.0% n=188 (-1.0pp)**. Only `lr_v1` is not losing (-0.2pp n=384 priced vs `ensemble_v2` -3.9pp n=540) - i.e. it matches the close, which is a well-fit model with NO edge. **Fading ourselves is NOT a betting rule** on n=118 pooled across 5 sports - needs per-sport, temporal and sport-neutral controls first. **NBA + NCAAB MEASURED 11-18** (the gap this item said had to close first; both were absent because `main()` iterated a hardcoded sport list, now `sorted(SPORTS)`): **NBA** n=270 - ATS MAE ours **19.167 vs market 10.542 (1.8x worse)**, published spread 47.4% ROI -9.6% n=76 while always-HOME returns +7.8% and always-FAVOURITE +4.3%; both dumb controls beat us. **NCAAB** n=541, sign validated (corr +0.736) - ATS MAE 10.143 vs 9.621 (worse), published spread 46.9% ROI -10.5% n=32; **ML 71.1% ROI -2.9% n=76 BEATS both controls** (favourite -12.4%, home -5.8%); **totals 38-26 59.4% ROI +13.4% n=64**, the one clearly positive published surface - but CI **[47.1, 70.5] straddles the 52.38% breakeven**, so not a demonstrated edge, and always-UNDER already returns +8.3% free. **A GRADING BUG INVERTED THIS**: published totals were scored against the context's `close_total` instead of `call_line`, the line we actually published - same n=64 read **20-44 / 31.2% / ROI -40.3%** before the fix and **38-26 / 59.4% / +13.4%** after, a 28-point swing that would have argued for switching off our most profitable surface. `jerry_reads`' own 52W-41L is what flagged the contradiction. Fallback to close_total is now counted and printed, which surfaced that **8 of 35 NHL published totals carry no call_line**. Unchanged by all this: our projection's MAE is worse than the close in EVERY sport/market measured and every deviation slope is noise. Full tables: `docs/knowledge/project_engine_calibration_discussion_1117.md` SS7, daily log SS8.12. **STILL NOT reworked** - zeroing `win_score` would move the POTD threshold, both Sweat Card tier floors and The Sharp gate at once, so it waits on Andy. VERIFY: `python mlb_pipeline/audit_conviction_by_engine.py` and `python mlb_pipeline/assess_engine_all_markets.py`. |
| **B263** | OPEN | **🔥 NBA and NHL have exactly ONE lens each — add two more apiece (Andy, 12-01).** Measured on this season's games: NBA `projected_spread` × `elo_gap` corr **1.000** (n=394) — the projection IS the elo gap, relabelled; NHL `projected_spread` × `goal_margin` corr **1.000** (n=485) — an identity. `nhl_game_context.panel_pred_spread` exists and is **0% filled**. The only genuinely different number either sport holds is NBA net rating (corr 0.655 with the projection) and it is not in the projection. We describe a multi-lens engine and in two sports there is nothing to disagree. Candidates must clear a residual-correlation bar against the existing lens, not just exist — a crossed off/def margin is the EM gap halved. VERIFY: `python mlb_pipeline/_lens_indep_crosssport.py` |
| **B264** | OPEN | **🔥 `ncaab_game_context.engine_score` reaches NO product surface.** The engine is scheduled (`ncaab_pipeline.yml`) and writes a score plus the 0-6/top20 bucket gate for every unplayed game. Its only reader in the repo is `ncaab_daily_watchdog.py` — a monitor. `generate_sweat_card.py` reads `daily_dawg`, `daily_best_bet_history`, `jerry_cache` game_reads and the props tables, and has never read `engine_score`. Every measured gate we built is invisible to the app. VERIFY: `grep -rln engine_score mlb_pipeline/*.py` |
| **B265** | OPEN | **NCAAB money-flow capture resolves YESTERDAY'S slate.** `public_splits_archive` holds **0 rows for all 52** of 12-01's game_ids across every market; its NCAAB captures made today (latest 18:29Z) are all 11-30 fixtures. NBA/NHL/NCAAF captured normally the same runs, so it is the NCAAB slate resolution, not the scraper. Totals money flow is therefore unavailable on the day it is needed. VERIFY: `python mlb_pipeline/_tot_probe7.py` |
| **B266** | OPEN (NARROWED 12-01) | **`ncaab_game_results` holds THREE seasons; the PYTHON callers are what skip the floor, not the schema.** 13,124 rows — 2024-25 **5,911** · 2025-26 **5,521** · 2026-27 **1,692** — so an unfloored average is 87% stale. Originally written as "no season column in use": **that was wrong and is corrected here.** `season` is TEXT, populated on **13,124 of 13,124 (zero NULLs)**, and the two matviews already `GROUP BY ... season`, as does `enrich_team_trends._games_played`. So the user-visible records were never blended. What remains is the **unfloored python readers** — `ncaab_engine_score.py:102` pages the whole table for its training set (arguably correct for a model fit, but it is not a stated choice) and the scratch assemblers did the same. Add a season-floor helper and make each caller state its intent. |
| **B267** | OPEN | **73 scored NCAAB fixtures carry a spread and have NO stored venue.** Found while fixing the venue splits (12-01). `enrich_ncaab_result_venue.py` resolves 1,372 of 1,692 2026-27 rows against `ncaab_game_context`; of the 320 unresolved, 247 are the restored non-D-I exhibitions (genuinely true home games, no line, no context row ever built) but **73 are real betable D-I fixtures whose venue is stored nowhere**. Their home/road split falls back to the stored orientation and may be wrong. `COALESCE(neutral_site, FALSE)` makes this today's behaviour, so it is not a regression — but it is not knowledge either. FIX: widen `enrich_ncaab_venue.py`'s ESPN backfill to cover them, **not** by guessing in the writer. VERIFY: `python mlb_pipeline/enrich_ncaab_result_venue.py --audit` (exits 1 and lists them). |
| **B268** | OPEN | **The app cannot render the new `neutral` venue row.** `20261201a` adds a `neutral` filter row per market to `team_situational_records_full` and a `neutral_games` column to `ncaab_team_home_road_tendencies`, so the held-out count exists in the data. But `GameDetailV2.tsx:4624-4626` builds the situational card from a **hardcoded** filter list (`overall` / `l10` / `road`+`home`), so the neutral row is invisible. Consequence: **62 NCAAB teams** whose venue split is built entirely on neutral floors will correctly show **0-0** with nothing on screen explaining why — a thin split that reads as missing data rather than as held-out data. Show the neutral count beside the Away/Home row. |
| **B270** | OPEN | **50.1% of NCAAB money-flow captures land AT OR AFTER TIP.** `public_splits_archive` NCAAB: **4,351 of 8,693** capture rows are at or after `game_time_et`, and **259 of 806** games with any capture have **only** post-tip rows. Same defect class as the external_picks 21%, at twice the rate. Measured tonight: filtering to the last strictly-pre-tip capture leaves money flow available on only **423 of 1,334** games (total) and **331** (ml). Unlike external_picks this leak was **not** manufacturing an edge -- pre-tip vs post-tip hit rates differ by only -0.53 to +1.29pp -- but any future use MUST filter on `captured_at < game_time_et` or the sample is half contaminated. VERIFY: scratch `prep.py` prints the split. |
| **B271** | OPEN | **`ncaab_game_context.game_time_et` stores UTC, not ET.** The column name says ET; the values are UTC. Proof: `game_date == (game_time_et - 5h)::date` on **1,369 of 1,369** rows (vs 521 untouched), and UTC->ET puts **1,357 of 1,369** tips inside the 11:00-23:00 ET window (vs 514 untouched). `captured_at` is also UTC, so a pre-tip filter compares them **raw** -- anyone who 'converts to ET' first shifts the cutoff five hours late and readmits post-tip captures. Rename to `game_time_utc` or add a comment; a hardcoded -4 has already bitten us once this week (`fadereport` in December). |
| **B272** | OPEN | **NCAAB spread/total JUICE is stored on 6.8% of games, so no priced ATS record exists.** `ncaab_game_context.close_spread_home_price` / `_away_price` / total prices: **106 of 1,369 (7.7%)**; on the 1,334 bridged graded games it is **91 (6.8%)**. `public_splits_archive.current_odds` is **0% filled for every NCAAB market**. Consequence: every NCAAB ATS or totals 'ROI' we have ever quoted was either flat-priced -- which is documented to invert records -- or computed on n<=30. Moneylines ARE 81.6% filled, so ML is currently the only honest priced surface in the sport. The stored prices are also not -110: median **-105**, with clusters at -105/-110/-102/+100. |
| **B273** | OPEN | **`ncaab_game_results.open_spread` carries no information, so NCAAB line movement is unmeasurable.** Fill is **0.0%** in 2024-25 and 2025-26. In 2026-27 it is 75.1% filled and `close_spread - open_spread == 0` on **100%** of those rows -- one number stored twice. Separately, `ncaab_game_results.close_spread` and `ncaab_game_context.close_spread` are **identical on 98.9%** (1,160/1,173), so they are one source, not two captures. Net effect: we cannot verify that our 'close' is a close, and a ~1 point systematic line error is indistinguishable from a real market bias (see the favourite-bias row below). Capture a timestamped closing line WITH its juice. |
| **B274** | FIXED 12-02 | **Week 1 of the NCAAB season is broken; the rest of the "we lose to the close" gap was the pre-HFA model.** Paired on identical games, 2026-27: **spread** our MAE 10.797 vs market 9.487, paired diff **+1.310, t=+8.37** (n=1,181); **total** 14.432 vs 13.156, **+1.277, t=+6.44**. **CORRECTED the same night:** that pooling spans the `NCAAB_HFA_POINTS = 2.5` venue term, which shipped 2026-11-29 in `baef2fa1`, and stored projections are NOT recomputed for past games -- so the pooled figure describes a model that has not run since 11-29. Split on the fix date, the fix **works**: true-home bias **-3.305 pre-fix (n=846, t=-6.86)** vs **+0.305 post-fix (n=83, t=+0.25)**, and the MAE gap vs the close falls to **+0.308 (t=+0.85)** on spread and **+0.963 (t=+1.78)** on total -- both **indistinguishable** on n=92. So the live model is no longer measurably behind the close; n=92 is three days of slate and settles nothing either way, so re-run this weekly. What remains genuinely open is WEEK 1. Excluding the first week it is still +0.499 (t=+4.42) and +1.191 (t=+5.63). **Week 1 alone**: spread MAE **14.527 vs 9.091** (t=+7.92, n=194) with a bias of **-11.403 points, t=-10.34** -- we under-project the home team by 11 points while the market's bias that week is +0.485. The inputs are NOT missing (`home_adj_em` present 194/194, 194 distinct values), so this is miscalibration on blowout mismatches, not a cold start for lack of data. Two consequences: (1) no tier logic layered on this number can produce an edge, which is why 333 differential tests found nothing; (2) a systematic under-projection of the home side biases our pick toward dogs, which is the documented 'signals firing on dogs went 2 for 60'. De-biasing does NOT fix it: the bias is non-stationary (true-home bias -4.348 first half, -1.054 second), so a fitted offset over-corrects and made held-out MAE WORSE (9.883 -> 10.132) and ATS worse (52.28% -> 48.73%). Gate week 1; re-fit the projection. | **FIXED 2026-12-02 in `f7f6a7c7`, and the cause was none of the above.** It is not blowout miscalibration: holding `|adj_em_gap|` fixed, week 1 at 20+ runs **-18.27 (n=95, t=-12.4)** against **+1.06 (n=209)** for the rest of the season -- 19 points apart at identical mismatch size. Nor is it the two teams' own inexperience, which was the obvious reading and the wrong one: week-1 games with min_gp 0-2 run **-11.14 (n=209)** while LATER games with min_gp 0-2 run **-1.66 (n=163)**. It is the LEAGUE -- early `adj_em` compresses the gap because the opponent adjustment has no information anywhere yet, so we UNDER-rate the favourite. Gated on league median games played (`LEAGUE_MATURITY_MIN = 2` in `ncaab_resolve_primary_play.py`), which reproduces the window unaided in all three stored seasons (2024-11-04..12, 2025-11-04..11, 2026-11-01..06) and fires on nothing else; bias **-13.452 n=174 t=-12.64** at median 1 against **-1.189 n=123** at 2 and **+0.062 n=180** at 3. Counted from PLAYED RESULTS per season, not from the context records -- records read 0 on a future-dated stub and would have gated all of 12-02, 12-12, 01-02, 01-16, 02-15, 02-20 and 03-06. SIDE markets only; the total is a separate flat offset, **B281**. HONEST ACCOUNTING: the window now withdrawn went **30-21, +1.96%, n=51** in the published record -- noise, so this is not evidence the gate saves money, only that it stops a side being published off a number 13 points wrong.
| **B275** | FIXED 12-02 | **NCAAB game reads have NO price ceiling -- we shipped +3300 and +5000 moneylines.** Five NCAAB `jerry_reads` shipped at an implied probability under 10%: Louisiana Tech ML **+5000** (1.96%) Loss, Louisiana Monroe ML +3300 Loss, Fairfield ML +3000 Loss, Mississippi Valley St. ML +3300 Loss, Under 153.5 +1200 Win -- graded **1-3**. The -300..+150 band that governs props, and the -250 POTD juice gate, are not applied to game reads at either end. A cap is needed on the long-shot side as well as the heavy-favourite side (cf. Kansas ML at -2100). | **FIXED 2026-12-02 in `f7f6a7c7`**, with the band measured rather than borrowed. On every graded ml receipt carrying a price (n=1,818, all sports), ROI at the posted price: <=-400 **-0.72% n=32**, -400..-250 **+0.79% n=118**, -250..-150 **-0.82% n=680**, -150..0 **+1.28% n=752**, 0..+150 **+0.22% n=197**, and **+150 and longer 9-30, 23.1%, -38.49%, n=39** of which **+200 and longer is 0-19**. Everything from -400 to +150 sits within a point of break-even; past +150 it falls off and never recovers. n=39 clears the n>=30 gate and the sub-bands are monotone. `apply_ml_dog_price_ceiling_gate` withdraws at **+150 at ANY tier** -- the existing `apply_juice_trap_gate` already named a long-dog trap and could not help, because it returns early unless the tier is PRIME or STRONG and the pick was already COVERAGE. Low end deliberately untouched. Blast radius 50 receipts across five sports, net -15u.
| **B276** | WRONG DIAGNOSIS, CAUSE FIXED 12-02 | **`jerry_pick_scrub`'s "null-out same-market-side-flip" does not null out -- it keeps the away side.** `jerry_reads` **32820** (12-01, Mississippi Valley St. @ Michigan). The original read was Michigan and said so explicitly: *"Michigan's efficiency edge is 40.9 points, the model projects a 33-point win, and the market is laying 42.5 ... this is coverage"* -- i.e. **no play**. The scrub recorded `null-out same-market-side-flip` in `audit_notes` and left `call_market=ml` / `call_side=AWAY`, so `call_text` became **"Mississippi Valley St. ML"** at **+3300** (implied 2.94%) on a winless team our own MC sim gave **1%** -- and `long_read` says **"shipped at 1u"**. Michigan won 90-67; the receipt graded LOSS. Three reads carry this note, all dated 12-01 (32820, 32850 Virginia Tech ML -130, 32852 Air Force ML -185). Two faults: the scrub must set the call to PASS rather than to the other side, and a printed "MC sim disagrees, has our side at 1%" must BLOCK the ship, not annotate it. A warning that is printed and then overridden is not a gate. | **THIS DIAGNOSIS WAS WRONG, 2026-12-02.** The scrub is not the defect: it aligns prose to `primary_play`, and `primary_play` was ALREADY `Mississippi Valley St. ML` before it ran, so nulling the honest Michigan write-up was it doing its job. This row also said the "sim disagrees at 1%" warning "must block the ship" -- **it must not**, and acting on that would have re-broken a deliberate fix: `apply_mc_dissent_gate`'s demotion was removed on **2026-10-28** because the picks it flagged WON (61.5% n=26 against a 52.6% n=840 control) and MC's most-confident band is its worst. I believed it because the gate's own reason string still said `(<40% blocks publish)` three weeks after the block was taken out -- that string is now corrected. THE REAL CAUSE, fixed in `f7f6a7c7`: `apply_oc_flip_gate`'s MC brake read `mc_p_home_win` / `mc_home_win_prob`, present on **0 of 2,154** context rows, so it never fired once -- **0 rows carry `_oc_flip_blocked` in any sport ever** against **100** carrying `_oc_flipped`. The sim had Michigan at 99.4% against a 58% threshold. Replayed with the real keys, 12 flips block, 9 graded ML, and 6 of those 9 had the original side win. Plus the flip consumed a money split for a moneyline the books do not post (close_home_ml and close_away_ml both NULL; 12 of 100 flips are unpriced), now refused. See **B283** for the rule itself.
| **B277** | OPEN | **Two of the four money-flow sources are 0% filled for NCAAB.** `public_splits_archive` NCAAB (n=8,781): `fr_handle_pct` 79.1%, `oc_money_pct` 24.3%, `cz_money_pct` **0.0%**, `ftp_money_pct` **0.0%**. Both missing sources are populated for other sports -- NFL has cz 39% and ftp 59%, NCAAF cz 29% / ftp 56%. So NCAAB money flow is effectively ONE source (fadereport), and `oc` is a documented byte-identical relabel of `so`, which means `sources_agree` on NCAAB rows is inflated by construction. Note also the archive stores only the side the source flagged (mean ticket share 38.3% vs handle share 55.6%), so 'divergence' is pre-selected positive and is not a neutral record of both sides. |
| **B278** | OPEN | **The NCAAB favourite bias is real at -6.5 SE and still does not clear the vig.** Measured on every graded+priced NCAAB game we hold (3 seasons): **home favourites (cs < -2) cover 48.54% (n=7,223, z=-6.53)** and **away favourites 48.39% (n=2,302, z=-3.83)**. Away favourites under-cover by the SAME amount, which rules out a line skewed toward the home side -- that hypothesis predicts they over-cover. It replicates in **6 of 6** season x venue splits in a tight band (-3.58 to -4.92pp) and holds in every ML price band (-2.69 to -5.58pp). **But it is not a play**: the dog side wins 51.46% and -110 needs 52.38%, so fading costs **-1.76%**; at the median stored price (-105) it returns **+0.47%**, i.e. noise. Whether this is money depends entirely on the juice, which we store on 6.8% of games. Fix the price capture and this becomes decidable. Related: the per-bucket slices (home fav 6-12 at 41.46% in 2026-27) are 1-in-7 noise cells and must not be published as fades -- the aggregate is the only stable statement. |
| **B279** | OPEN | **Money flow, SOS/SOR and the team-stat gaps are all priced; none has a usable residual.** Andy asked for the correlation between the three. Measured on 2026-27 (n as shown), corr(feature, market) = what is already priced, corr(feature, outcome - market) = what is left. **Everything is priced**: `adj_em_gap` +0.9661 priced / **+0.0095 residual** (t=+0.33, n=1,181); `oe_gap` +0.8985/+0.0272; `de_gap` +0.8749/-0.0127; `sos_gap` +0.6976/+0.0512 (t=+0.84, n=270); `sor_gap` +0.7880/-0.0223; `tempo_sum` +0.7766/-0.0424 on totals. **Not one residual t exceeds 2.** They are also not independent lenses: `em_gap` x `oe_gap` +0.9321, x `de_gap` +0.9066, x `sor_gap` +0.7590, x `sos_gap` +0.6892, and `sor_gap` x `sor_rank_gap` +0.9469 -- SOS/SOR is mostly the EM gap wearing a different name. The ONE genuinely independent and unpriced number is the **crossed shooting matchup** (`efg_cross_gap`): priced -0.0110, redundancy vs em_gap +0.0139, residual **+0.0511 (t=+1.65, n=1,039)** -- an independent replication of the documented off/def residual (+0.053, t=1.7, n=1,034). It still FAILS its behavioural tests: quintiles are non-monotone (44.9 / 45.2 / 51.0 / 50.5 / 48.6, Q5 worse than Q3) and Q4 swings 55.6% -> 45.9% across halves. Candidate, not an edge; needs n~3,500 for 3 SE and context retention caps us at ~1,000, so **the limiting factor is that `ncaab_game_context` keeps only the current slate** -- backfill efg/SOS into `ncaab_game_results` point-in-time and the question becomes answerable. Money flow itself: backing the flagged side is **-8.17% ROI at real prices (n=332, ml)**, 51.49% on rl (n=303) and 47.92% on totals (n=432), with **no divergence gradient** (corr -0.050 / +0.060 / +0.008) and a split-half that flips sign (-21.43% -> +4.46%). It is noise. |
| **B280** | OPEN — URGENT | **NCAAB built no slate on 2026-12-02: 63 scheduled games, 1 context row.** `ncaab_game_results` holds **63** games for 12-02 and `ncaab_game_context` holds **ONE** -- a stub whose `fetched_at` is **2026-11-01T17:00:20**, carrying a price 753h old. `jerry_reads` NCAAB: 1. Picks at a publishable tier: **0**. Tonight's card carries no college basketball, correctly, because there is none. 12-03 has 18 scheduled games and **0** context rows. ALL FIVE cron slots fired (23 11 at 09:12, **23 14 -- the morning slate build, mode=`full` -- at 12:32**, 41 16 at 14:08, 41 18 at 15:18, 23 20 at 16:16) and every run finished in **45-75 seconds** against **11m26s** for the equivalent run on 12-01, so the build is BAILING, not missing. The YAML is valid (75 steps) and the only labelled failure on every run was the watchdog itself (fixed, `9f449a4f`). Cause not yet found -- next step is the Actions log for run **46882114124**, the 12:32 `full` run. Remedy for tonight: `workflow_dispatch` with mode=`full`. |
| **B281** | OPEN | **`projected_total` under-projects by about 5 points ALL SEASON, not just early.** Measured as projected_total - actual total by league maturity: **-5.122 (n=175)** at median 0-1, **-8.013 (n=123)** at 2, **-4.615 (n=353)** at 3-4 and **-5.662 (n=552, t=-7.44)** at 6+. Flat across maturity, so it is a constant offset and NOT the cold-start defect that B274 fixed -- which is exactly why the cold-league gate was scoped to side markets only. The spread in the same buckets goes -13.405 -> -0.296, i.e. it converges and the total does not. A constant offset reads like an edge to anything consuming our total, and the totals market is our only positive NCAAB market (+2.67%, n=275), so this is worth getting right. Candidate cause: the possession/tempo scaling, which was fitted 2026-11-30 on a holdout for the SPREAD. |
| **B282** | OPEN — NEEDS ANDY | **189 graded moneyline receipts carry no price, and they read 81.5%.** Across all sports, graded ML receipts with `pick_odds IS NULL` go **154-35 (81.5%, n=189)**; NCAAB alone has **207** graded-but-unpriced receipts excluded from every ROI in the 12-02 review. A hit rate with no price behind it is not a record (`feedback_an_unpriced_moneyline_rate_is_not_a_record`), and 81.5% is exactly the shape that flatters a card. Fixing it is 5x the blast radius of the +150 ceiling (B275) and WOULD MOVE THE PUBLISHED RECORD, so it is Andy's call, not a unilateral change. Three NCAAB rows on 12-01 alone (Michigan ML, Iowa St. ML, Arizona ML) had no price; `unactionable()` does not catch them because it guards only line-bearing markets and an ML has no line. |
| **B283** | OPEN | **The OC-dissent flip rule is still unmeasured where it fires, and the direction is against it.** The threshold was set **2026-08-25 on an MLB sample** and the gate says so in its own `reason`. Graded ML flips, all sports: shipped side **11-16 (40.7%)**, the side it flipped away from **16-11 (59.3%)**, n=27 -- under the n>=30 gate, so not a verdict, but the SECOND measurement in the same direction (3-4 on 11-14). 100 flips on file: NCAAF 72, NBA 15, NHL 11, NCAAB 1, NFL 1. The dead MC brake is fixed (B276) and the unpriced case refused, which should cut the rate; re-measure at n>=30 of POST-FIX flips before deciding whether the rule survives at all. Do not pool pre- and post-fix flips. |
| **B284** | OPEN | **The card publishes a percentage on n=1 to users.** `content/2026-12-02_card.md` ends with "PRIME confluence ML = 100.0% on 1 games (30d)" in the user-facing Facebook block. The standing rule is every % shows n and gates at n>=30; this shows n and publishes anyway. 100% on one game is the single most misleading number a betting card can print. Suppress the whole clause under the floor rather than printing it with a caveat. |
| **B285** | OPEN | **The card's social blocks contradict its own sections.** The same file says "**Top Prop:** TBA" and "**Dawg:** TBA" in the TikTok block while the PROPS section says "no qualifying props" and the DAWG section says "(no Dawg of the Day)". "TBA" tells a reader something is coming; the page already knows nothing is. Same class as `feedback_a_line_refresh_must_move_the_prose` -- one renderer updated, the other left templated. |
| **B286** | OPEN | **A December card is skipping NRFI.** `content/2026-12-02_card.md`: "Skipping NRFI 95+ tonight (volatile zone, hits 44%)". NRFI is an MLB market and MLB is out of season -- `mlb_game_context` holds 10 rows. An out-of-season line in live copy is the visible half of `feedback_a_detector_on_an_out_of_season_sport`: the clause is hardcoded into the social template rather than derived from tonight's slate. |
| **B287** | OPEN | **`run_guard_tests.py (unit)` is failing in the `daily_card` workflow.** Twice on 12-02 (15:51 run 46917720216, 16:27 run 46924694778), **exit 1 after 2-3s**, recorded in `workflow_heartbeat` alongside a failing "dropped-cron watchdog". All 22 suites pass locally AND with `SUPABASE_URL`/`SUPABASE_KEY` unset, so it is environmental and it predates the 12-02 commits. Exit 1 after 2-3s is an import crash, not a failing assertion. A unit suite that is red in CI cannot block anything, which is the whole point of it. |
| **B288** | OPEN | **Two MLB pipeline steps fail every run.** 12-02 run 46908902265: `signal_contribution_tracker.py` **exit 1 after 0s** (an import crash) and `jerry_pre_publish_audit.py (MLB)` exit 1 after 3s. MLB is out of season so the blast radius is small today, but a step that has been red since the season ended will still be red in March, and `feedback_a_detector_on_an_out_of_season_sport` is about exactly this kind of rot going unnoticed. |
| **B289** | PARTLY RESOLVED | **17 NCAAB receipts are still ungraded, two of them from early November.** Dates include **2026-11-01** and **2026-11-15** alongside 12-01. The 12-01 rows are explained by 15 of 52 games having no final in `ncaab_game_results` 15+ hours after tip, but a row from 11-01 has had a month. An ungraded row is excluded from every record surface silently, so the denominator quietly shrinks (`feedback_a_record_is_a_count_verify_the_denominator`). **2026-12-02 remeasure: only 2 NCAAB receipts remain ungraded** (2026-11-01 High Point ML lean, 2026-11-15 Under 156.5) -- the 12-01 rows graded once the finals landed, so the standing count was a timing artifact, not 17 stuck rows. The two survivors are still real and still shrink the denominator. Note the earlier count was taken with `graded_at is null`, which is NOT the graded flag: 5,245 rows have a NULL `graded_at` while carrying a WIN/LOSS `result`. Count on `result`. |
| **B290** | FIXED | **`public_receipts` held ZERO NCAAB rows for 2026-12-02** while every other night of the season holds 8-145, so the app's NCAAB record surface could not report the night at all. Cause: the pipeline died at step 9 (the name-integrity gate I armed), the receipt publisher never ran, and the hand-rebuild restored context / engine / reads but not receipts. Repaired by hand with `backfill_public_receipts.py --sport NCAAB --source jerry_reads --days 3` (39 receipts, 16-16-7). **The gap is that nothing asserts receipts exist for a slate that has reads** -- a slate can be fully rebuilt and still be invisible to every record surface. Needs a post-slate assertion: reads > 0 and receipts == 0 is a hard failure. **FIXED 2026-12-02**: `audit_slate_receipt_coverage.py` written and wired into `nightly_cross_sport.sh` as a `--detector` (exit 1 = finding, run stays green -- a guard that can kill a slate is what caused the outage it repairs). It counts ACTIONABLE reads only (`call_market` present AND conviction > 0, since conviction 0 is a withdrawal) and treats any slate on or after the UTC date as UPCOMING, because a future slate legitimately has reads and no receipts -- the first version flagged NBA and NHL for games that had not been played. Both exit paths mutation-tested. |
| **B295** | FIXED | **The displayed record was ALWAYS one night behind.** `compute_surface_records.py` runs at `nightly_cross_sport.sh:704`; `backfill_public_receipts.py` (721), `reconcile_stale_side_receipts.py` (745) and `backfill_ncaab_receipt_prices.py` (795) all WRITE RECEIPTS after it, and the app reads `surface_records` / `daily_surface_records` -- never `public_receipts` directly. So the aggregate the user sees was always computed before the night's receipts existed. The B144 comment already named this as a known cost for corrections ("a correction lands in the displayed record on the following night") but it was never only corrections: on 12-02 NCAAB `game_read` read `last_pick=2026-12-01`, 559-414, while 39 graded 12-02 receipts sat in the table. Recomputing moved it to 575-430 and `last_pick=2026-12-02`. **FIXED**: a second idempotent `compute_surface_records` pass after the receipt writers. Not a reorder -- `split_sharp_card_record.py` reads the first pass, so it stays. |
| **B296** | FIXED 12-03; 20261203b awaiting apply | **The `ncaab_sides` surface is 143 of 143 graded at an ASSUMED -110.** `compute_surface_records` prints it plainly: *"NCAAB sides: 0 ML graded on a real price, 7 fell back to -110"* and *"0 rl/total graded on a real price, 136 fell back to -110"*. It publishes `roi=1.46` lifetime on that basis. A flat price assumption has already inverted a record in this repo once -- the same rows read +23.52% flat vs -13.08% at posted odds (`feedback_a_flat_price_assumption_inverts_a_record`) -- and the 12-02 grading pass reproduced it a third time at a cost of 7.6 ROI points (B294). December now stores prices on 86.2% of NCAAB games, so this surface can be re-derived honestly for December and should either carry a real price or stop publishing an ROI at all. Andy's call on whether a published number moves. **FIXED 2026-12-03 — TWO independent causes, both silent.** (1) **The price was on the other table.** `_side_price` read the RESULTS row only, and NCAAB keeps `close_spread_home_price` / `close_total_over_price` on the **context** row — those columns do not exist on `ncaab_game_results` at all. Now probes both (probed, not hardcoded, so a sport without them cannot 400). (2) **The moneyline column it read is always NULL.** The shared default is `close_home_ml`/`close_away_ml`, filled on **0 of 1,728** NCAAB results rows; the populated spelling is `home_ml_close`/`away_ml_close` (1,249/1,728). MLB had the same spelling and was fixed long ago **because its select 400'd loudly** — NCAAB has the column *present but empty*, so it failed silently instead. `pick_ncaab_sides` now passes the override. **Result: 0 of 141 priced -> 26 of 141** (ML 7/7, rl/total 19). (3) **An assumed price no longer reaches the ROI.** `_aggregate` counts units and ROI over PRICED picks only and returns `roi_pct=None` when none are priced; wins, losses and hit rate still cover every pick because they do not depend on a price. Rows from surfaces carrying their own odds default to `priced=True`, so nothing else moves. **The published number flips sign: roi +1.46% (fabricated on 141 assumed) -> -6.89% (real, on 26), record unchanged at 74-67 / 52.5%.** `priced_count` publishes the denominator; the upsert strips it until `supabase/migrations/20261203b_surface_records_priced_count.sql` is applied, so a deploy landing first cannot blank every record. |
| **B297** | OPEN | **The whole `lens_panel` history is a BACKFILL and cannot be used for any backtest.** Every one of the 1,429 rows carries `version = lens_panel_v1_2026-11-30`, and `computed_at` runs from the game date to **+29 days after it** -- only 123 rows (12-01 and 12-02) were computed on the day they apply to. So the historical lens values were written on/after 11-30 using ratings that already contained the games they "predict". Measured consequence: ranking by `|lens consensus - market total|` reads top-3 **67.74%** (z=+2.68, survives demeaning AND the UNDER-bias check) on the full series, and **5/9 with z=+0.21 on the 123 rows that were computed before tip**. The entire apparent edge lives in the backfilled rows. Nothing may be fitted or validated on this column until a forward series exists; it accrues ~20-60 clean rows a slate from 12-01. Same family as `feedback_a_stored_projection_records_a_past_model`. |
| **B298** | FIXED (analysis); rename pending | **`lens_panel.spread.consensus` is a home MARGIN while its own `market_line_column` field names `close_spread`, a home HANDICAP.** Comparing them directly (`consensus - close_spread`) flips the side: it disagreed with the stored `majority_side` on **50 of 342 UNANIMOUS rows**, e.g. consensus `+9.85` against `close_spread -7.5` with all four lenses on HOME. The handicap ADDS: `edge_home = consensus + close_spread`, after which unanimous disagreement is **0 of 342**. Totals are unaffected (consensus and `close_total` share orientation; 6 of 677 = 0.9%). **FIXED in the analysis path** (`ncaab_rank_quality.py` / `ncaab_rank_leak_test.py`); **Live readers AUDITED 2026-12-03 and clean**: the only consumer of `lens_panel.spread.consensus` is its own writer `ncaab_lens_panel.py`; no user-facing surface performs the subtraction, so no published number was ever wrong. The defect was confined to the analysis path. The latent risk remains for the NEXT reader, so the field should be renamed to say it is a margin, or a sibling handicap-oriented value stored beside it. |
| **B299** | OPEN | **🔥 THE STORED TEAM-FORM COLUMNS WERE WRITTEN AFTER THE GAME THEY SIT ON.** `team_form_enriched_at` is **+1 day past `game_date` on 1,226 of 1,418** NCAAB context rows (86.5%); `team_trends_updated_at` on 1,094 of 1,414 (77.4%). So `home_efg_o/d`, `away_efg_o/d`, `home_tempo`, `home_record`, `home_season_ats_wins/losses` and `home_ats_l10_at_home` all include the game being predicted. Proof it manufactures signal: the cell "home crossed eFG edge worse than -5 covers 41.91% (n=272)" has z=-2.15 in the **+1d cohort** and **+0.51, opposite sign, in the 153 rows written on game day**. A home team that loses by 20 has its own shooting line dragged down by that very game. Two consequences: (a) `backtest.py`'s univariate stage measured `efg_cross_gap`/`to_gap`/`or_gap`/`ftr_gap`/`tempo_gap` on contaminated columns -- it reported them dead, so no false positive shipped, but the verdict is not valid evidence; (b) nothing may be fitted on these columns until the writer stores an as-of snapshot keyed to the game. `home_record` separately matches the true pre-game record on only **75.2%** of rows (7.7% match the POST-game record exactly). Fix: write team form in the pre-slate step, not the post-slate one, or store `form_asof_date` beside it and reject rows where it is >= game_date. |
| **B300** | OPEN | **HALF THE NCAAB SPLITS CAPTURES LAND AFTER TIP, AND THE COLUMN WE READ IS THE EMPTY ONE.** Of 2,860 NCAAB spread captures with a known tip time: 23.1% are in-play and 28.7% are after the game ENDED -- 51.8% unusable. Worse, of the 1,379 genuinely pre-tip captures, `oc_money_pct` is filled on **18.0%** while `fr_handle_pct` is filled on **82.2%**, and the feature builder read only `oc_money_pct`. That cut the testable sample to 97 games when 279 were available, and the small sample produced a false lead (|flow|>=15pp read 64.00% at n=50; on the full 279 it is 53.33% at n=180 with a 48.5%/59.3% split-half). Also `corr(fr_handle_pct, oc_money_pct) = +0.527` on the 302 rows carrying both -- the two sources are NOT interchangeable and one of them is wrong. Fix: read handle% with a documented source precedence, and move the capture cron earlier so the pre-tip share rises from 48%. |
| **B301** | OPEN | **🔥 THE "MONEY FLOW" WE SHOW IS NOT ODDSCROWD.** `ncaab_game_context.oddscrowd_snapshot` rows carry `"source": "so"` -- a different vendor relabelled (the `oc`-is-a-relabel-of-`so` defect, now proven to reach a user-facing surface). Measured on 2026-12-03 against OddsCrowd's own spread money%: **corr +0.099 on n=50**, mean abs diff 18.7pp, and the divergence **SIGN is inverted** on hand-checked games (Coppin St: stored money 80 / bets 66 = +14 'boost'; OddsCrowd bets 73 / money 58 = **-15**). Moneyline tracks better (+0.728) but spread -- the market we actually bet -- does not. Consequences: (a) every `fade_flag`/divergence read built on this column is suspect; (b) the money-flow factor test over 279 games was measuring the wrong vendor, so the NCAAB flow question is **unanswered**, not answered negatively. OddsCrowd's real per-market block (ML, spread AND total, both sides, bets/money/diff) is on each game-preview page at `/games/g/<id>/game-preview` and is now parsed by `mlb_pipeline/oddscrowd_public_money.py` (validated 1:1 against the live page on all 24 games of 12-03; `diff = money - bets` holds exactly, so money is derivable where the page omits it). **Still to do:** wire that parser into the nightly as the `oc_*` writer, backfill nothing (no history exists), and start a forward series. Until then no NCAAB money-flow conclusion is valid. |
| **B302** | FIXED 12-03 (writer + history) | **🔥🔥 THE PUBLISHED NCAAB TOTAL LINE IS NOT THE MARKET'S LINE, AND THE OFFSET FAVOURS THE PICK 84% OF THE TIME.** `jerry_reads.call_line` on total reads is more than 1pt from `ncaab_game_context.close_total` on **191 of 299** (64%). The offset is not random: UNDER picks are published **+7.36** ABOVE the close (easier UNDER), OVER picks **-14.42** BELOW it (easier OVER), and it favours the pick on **160/191 = 83.8%**. Line movement would be 50% and symmetric. **Spreads from the same writer are clean** — mean |pub|-|close| +0.08, off by >1pt on only 10/194 (5.2%) — so this is totals-only and the `close_*` columns are trustworthy. **Consequence: the published NCAAB totals record is measured against a line that did not exist.** As stored: 140-120 = 53.85%. Regraded at `close_total`: **90-170 = 34.62%** (z=-4.96), UNDER 79-118 = 40.10%, OVER 11-52 = 17.46%; 56 Win->Loss flips against 6 Loss->Win. Worked example: Marshall @ Youngstown St. 11-14 published OVER **142.5** when the close was **157.5**, actual 145 — recorded a Win, loses by 12.5 at the real number. Also 15 reads carry values off the half-point grid entirely (157.83333333333334, 154.16666666666666 — all 2026-11-02), which are computed book averages, not lines; that is the B291 symptom and it is wider than B291 described. **Do not quote the NCAAB totals record anywhere until the writer is fixed and the history regraded.** Find the writer that sets call_line for totals; it is not reading close_total. **CAUSE FOUND 2026-12-03.** `multisport_line_poller.yml` runs `ncaab_odds_pull.py` **every 30 minutes from noon to midnight ET** and never runs `ncaab_game_context.py`, so `close_total` is refreshed all afternoon while `primary_play` stays frozen at whatever the 10am build saw. Ruled out first: zero duplicate fixture rows, and neighbour-offset matches scatter (13 of 165) so it is not an index shift. The one-sidedness is **selection on the noise** — we take OVER exactly when the captured total reads unusually LOW, so every correction moves against us. **FIX:** `revalidate_total_play()` in `ncaab_game_context.py` re-derives a stored total play against the current market total (relined / flipped / withdrawn to tier PASS when the edge no longer clears 5.0), and `revalidate_total_plays.py` applies it and syncs the ungraded `jerry_reads` mirror. Wired into the poller right after the NCAAB pull, with `--self-test` ahead of it (6/6). Totals only — spreads are clean and a guard must not reach past what it guards. **STILL OPEN:** a dry run over 11-01..12-02 finds **167 of 306** stored plays adrift (83 withdrawn, **20 on the wrong side**, 64 relined; Vermont @ Iona stored `OVER 110.5` against a real 145.5). Those are graded, published receipts — `--repair-history` exists but is OFF by default and needs Andy's call before any past slate is rewritten or the totals record restated. **HISTORY REPAIRED 2026-12-03.** `repair_b302_history.py`: 167 `primary_play` rows re-pointed, 165 `jerry_reads` synced, 230 `public_receipts` restated; all 302 stored total plays now revalidate `unchanged` and **0** graded receipts sit on a line the market never held. **A key discovery mid-repair: `public_receipts.pick_line` is IMMUTABLE** — a PATCH returns 200 and silently keeps the old value (verified with `Prefer: return=representation`), while `result` IS writable. That is correct for a receipts surface, and it decides the policy: the published line cannot be restated, so a receipt published at an unavailable number is **VOID whatever the score did** — a win at a line nobody could take is not a win. An earlier pass regraded the 'side survives at the real number' cases instead; that left a grade computed at the real close beside a displayed line that could not change, and 53 receipts were corrected back to VOID. Deliberately NOT voided: 9 receipts we cannot judge (no `close_total` or no line) — a lookup miss is not evidence. **Restated record: all graded 188-179 (51.23%) -> 88-90 (49.44%); priced-only, which is what the app counts, 156-140 (52.70%) -> 82-86 (48.81%).** We were publishing a record above the 52.38% break-even that is actually below it. `compute_surface_records.py` re-run, 462 rows; NCAAB `game_read_total` lifetime now 59-65. Snapshots before the mutation: `mlb_pipeline/_snapshots/b302_history_before.json` and `b302_receipts_before.json`. |
| **B303** | FIXED 12-03 (cleanup + guard); index awaiting apply | **A VOIDED RECEIPT SAT OUTSIDE THE UNIQUE INDEX, SO IT COULD BE MINTED FOREVER.** My first note on this was wrong twice and both corrections matter. (1) It is not 7 games: **30,079 surplus rows across 1,111 picks**, `prop_jerry_reads/79464` stored **335 times** byte-identical. (2) `(source_table, source_id)` is **NOT** a receipt's identity — one `jerry_reads` row legitimately yields an `ml` AND a `total` receipt, and a POTD legitimately appears on both the `potd` and `sweat_card` surfaces; 473 groups were distinct bets, not duplicates. The identity is `(source_table, source_id, surface, market, game_id, player_name, prop_type)`. **Cause:** 20261025a made the unique index PARTIAL (`WHERE result IS NULL OR lower(result) <> 'void'`) so a void could be replaced by the correct side — correct rule, but it leaves voided rows with no uniqueness at all, and **99.4% of the surplus was void/ungraded**. **Cleanup:** `dedupe_public_receipts.py --apply` removed all 30,079; keeper rule is graded > priced > latest published, which saved **52 graded results and 34 prices** that a plain 'keep newest' would have discarded. Snapshot: `mlb_pipeline/_snapshots/b303_victims.json` (14.5MB). **Record impact:** only 143 of the surplus were graded, but they skewed **97W-46L** — a duplicate is likelier to be a win. MLB 56.23%->56.00%, NCAAB 51.39%->51.26%, NHL 51.10%->51.39%, NBA 50.34%->50.48%. **Residual leak found and closed:** 99.8% of the duplicates predate the 2026-11-25 void fix, but ~8/night still landed because that guard keys on the bet LABEL and a label drifts whenever the source row is edited — the B302 line repair rewrote 165 reads and the next capture re-minted them. `public_receipt._live_keys` now also carries `void_src`, a strict `(sport, surface, date, source_id, side, line)` identity that cannot block a replacement (a replacement differs on side or line by definition). Covered by `test_receipt_bet_identity.py` (new case + the existing 'replacement still writes'). **AWAITING ANDY:** `supabase/migrations/20261203a_public_receipts_void_identity.sql` puts the same rule at the table, so a writer bypassing the screen cannot reopen this a third time. |
| **B291** | OPEN | **The read writer puts OUR projected total in the market field.** The receipt invariant refused 5 of 24 reconstructed rows on 12-02 because `pick_line` was 147.9 / 153.1 / 154.75 / 155.3 / 156.7 -- no book posts a total at those numbers. The guard is correct and is the only thing stopping an ungradeable receipt; the defect is upstream in whatever writes `call_line` for NCAAB totals. Find that writer and make it carry the posted line, keeping the projection in its own field. |
| **B292** | FIXED | **`backfill_public_receipts.py` cannot run on Windows.** It crashes with `UnicodeEncodeError` encoding its own `⚠` / `✗` output to cp1252, *inside the exception handler*, so the real message is lost too. Needs `sys.stdout.reconfigure(encoding='utf-8')` at module scope like the other scripts. Harmless in CI, fatal for any local repair run -- which is exactly when it is needed. **FIXED 2026-12-02**: `sys.stdout`/`sys.stderr` reconfigured to UTF-8 at module scope, guarded against AttributeError/ValueError/OSError. Verified by running the repair without `PYTHONIOENCODING`. |
| **B293** | OPEN | **TWO KEY SPACES bit twice in one hour, and both times the symptom was a clean zero.** `ncaab_game_context.game_id` is an md5; `ncaab_game_results.game_id` is a composed `ncaab_<date>_<away>_<home>` string. A `game_id` join matched 0 of 57 finals in the slate grader (printing "UNGRADED, game not final" for every pick) and 0 of 55 prices in the holdout (printing "no stored spread price", nearly reported as a second ROI blocker). Both fixed to join on the normalised name pair. **The durable fix is a shared resolver**: `grep -rl "ncaab_game_results" --include=*.py` to find every site that joins these two tables and route them through one helper, because a zero row count is indistinguishable from real absence (`feedback_a_zero_row_read_on_a_trimmed_table_is_not_absence`). |
| **B294** | OPEN | **A pick label was used to infer its market, and inferred wrong.** The first 12-02 grading pass read `"Charlotte ML"` as a spread pick, graded it against `close_spread`, and priced it at the spread price, reporting the engine's COVERAGE bucket at **19-12, +18.84% ROI**. Graded as moneylines at the stored ML prices (-215 to -275 on many) the same rows are 20-11, +9.21%, and the full shipped card moves from **+6.31% to -1.30%**. The market must be read from a column, never parsed out of display prose. Audit whether any live record surface infers market from `pick_label` the same way. |

## T2 — SOON

| ID | Status | Item |
|----|--------|------|
| **B136** | OPEN | **NBA player projections + predicted score from that data**, then roll the same structure to NFL. Needs minutes, blowout risk, pace, injury — Andy flagged late-game minutes as the hard part. Read B134(b) first: predicted score is the same problem in both sports. |
| **B137** | OPEN | **Clean up game-prop presentation in NFL game detail**, and **add game props to NHL + NBA game detail** (the props for that game). |
| B130 | OPEN | **MLB + NCAAB records still count every phase.** MLB hashed game_id joins to no feed; NCAAB has no fixed games-per-team to verify a fix against. Needs a phase feed joined on something other than a team name. |
| B122 | OPEN | **~65 `date.today()` call sites.** DST flips **2026-11-01** — ten days out. |
| B126 | OPEN | **NFL positional defense into the prop scorer.** The table is populated and the projection layer proved it carries signal (opponent factor −2.4 MAE, the only factor that helped). Needs shrinkage + grading before weight. Feeds B134(c). |
| **B124** | **DONE 10/24** | NBA's banner promised *"that fix is built and in review for the next app update"* — **1.0.4 was approved and released today, so that sentence was false to every NBA user who read it.** Cleared via `refresh_calibration_notes.py --clear-build-promise NBA`; verified `sport_registry.state_message` is now NULL and the next nightly writes the normal auto-generated note. Server-side data, so no build was needed — which is why it could be fixed the same hour the release landed. |
| **B145** | OPEN | **`jerry_reads.call_line` is still off-market after the 10-19 fix** — 10-22 Bears read carries CHI −1.5 against a close of 3.0. `project_jerry_published_fake_lines_1019` fixed the published side; the read's own line was not covered. |
| **B148** | OPEN | **The Fade has no monitoring, so "quiet" and "broken" are indistinguishable.** Checked 10-23: 0 plays at 16:13 UTC was *too early*, not an outage — fade receipts normally publish 19:49-20:27 UTC, because tonight's games have no public splits at midday. Two real smells found while checking: `generate_the_fade.latest_public_splits()` takes a `date` and **never filters on it**, so its "not on this slate: 2089" counts every key it ever saw; and `archive_public_splits.SUPPORTED_SPORTS` omits **NBA** (the per-sport `write_line_snapshot.py --sport NBA` call covers it, but the archive the pattern miner reads does not). Needs an alert on the surface with our only measured edge. |
| **B158** | OPEN | **Does the short-spread flip hold forward, and how much supply does the price gate cost?** The 81.8% is n=22. Two things to watch weekly: (a) the flipped record on its own receipts, and (b) how often a short spread is dropped for “no 2+ books post the flipped line” — that fired on 1 of 2 candidates on day one (NC State @ Stanford, board moved off +6.5), which is a conservative bias but real lost supply. If it is costing most of the band, consider pricing the flip at the CURRENT posted line instead of our stale one — a different bet, so it needs its own measurement. |
| **B159** | OPEN | **Band the long football spread before leaving it banned.** |line| > 7 is 49.0% n=253 as one bucket, but 7.5-14 and 14+ were never split, and `project_publish_layer_beats_projection_1010` found our projection 15.8pts light specifically on 14+ favourites. There may be a flip inside the long band that the single bucket averages away. |
| **B151** | **DONE 10/23** (`0fde5772`) | **The Fade was validated on SPREADS and shipped TOTALS — fixed by evidence, per (sport, market).** Re-measured the live feed: football spreads **+13.4% n=96** (the edge, reproduced), **MLB totals −11.7% n=281** and **NCAAF totals −3.4% n=170** — both now BANNED; NBA/NHL totals are **unmeasured (n=6, n=10)** and stay as labelled `tracking`, because banning on n=6 mirrors publishing on n=6. Pooled totals read −8.4% n=467 but MLB+NCAAF carry it and money flow inverts by sport. Every play now carries `evidence: validated|tracking`. 10-17 Saturday: 43 plays → 16, all validated NCAAF spreads. Premise was also partly calendar — fade receipts start 10-19 and that week had no Saturday slate. |
| **B160** | OPEN | **`nfl_game_results` and `nfl_game_context` share ZERO `game_id`s** — 272 each, 0 overlap (`project_nfl_game_id_mismatch_911`, still live). `grade_game_market_receipts` grades NFL off `nfl_game_results` keyed on `game_id`, while NFL picks are built from `nfl_game_context` (md5 hash ids) — results use `20261213_ATL_CLE` form. NFL receipts *do* currently show graded (32 game_read, 2 sharp_card), so some other path is filling them: **find out which, and confirm it covers the Sharp’s flipped NFL spreads**, or they ship unmeasurable. Also blocked the NFL arm of the B151 re-measurement (13 qualifying splits, 0 gradeable). No alias column exists on either table — the bridge has to be (game_date, home_team, away_team). |
| **B161** | **DONE 10/25** (`b7afbcfa`) | **The depth-chart scrape never wrote its output -- for 39 days.** Not a schedule problem: `json.dump` was the LAST statement in `main()`, after a diff step whose regex matched `_NFL_QB1_MAP`, a symbol renamed to `_NFL_QB1_MAP_FALLBACK` in 3fa6c92a -- the SAME commit that wired the scrape in. So it raised before writing on every run since the day it shipped, silently, behind `continue-on-error: true`. Save now runs BEFORE the diagnostics, asserts 24/32 QB1, and re-reads the file. Then the chart itself was wrong in 3 places (NYG Dart->McCarthy, PHI Hurts->McKee, ATL Rush->Penix; Dart and Hurts are both RES) and a hardcoded branch was DROPPING the scrape whenever it named Penix -- written for a Wk 2 injury that reversed, so it reinstated an INACTIVE QB over a correct feed on every rebuild. Removed. Audited all 32 against real box scores: 2 wrong, both playing that day (TB named Mayfield when Jalon Daniels started wk 4/5/6; BAL named Lamar Jackson, who was `Out`). Both now in `nfl_starter_overrides.json`, which `nfl_game_context` reads too -- one override mechanism instead of hardcoded branches. **Still open:** nothing persists the scrape across CI runs (no commit step, no table) -- carved out as B191. |
| **B162** | OPEN | **The weekend NFL slate has NO conviction: 0 of 13 picks are STRONG+** (5 LEAN, 6 COVERAGE, 1 PASS, 1 ML at conv 0 where the engine wrote "Engine passed"). So The Sharp gets **zero** NFL plays on 10-25 regardless of the B156 flip — the flip preserves the mechanism, but there is nothing to flip. Also **12 of 13 picks are spreads**, our documented leak market, while ML (our only +EV football market, +10.7%) was selected once and only as a pass. ML prices ARE available (`close_home_ml`/`close_away_ml` populated on all 13; only `home_ml_odds`/`away_ml_odds` are NULL, and the composer falls back correctly), so this is a **selection-weighting** problem, not a price gap. Belongs in B134. |
| **B163** | OPEN | **5 of 12 weekend NFL spread picks carry a line NO book posts** (verified against 12,000 `line_history` quotes): NYG +7 vs board +10/+10.5 (**3.5 pts worse than available**), SF −4.5 vs −3/−2.5/−2, LA −5.5 vs −4/−3.5/−3, CIN +3.5 vs a board topping out at +2, PIT −1.5 vs −3.5/−3. Mixed direction, so it is a stale/fabricated line rather than systematic shading. This is **B145 live on this weekend’s slate** and the same signature as `project_jerry_published_fake_lines_1019`. |
| **B164** | **DONE 10/23** (`54ee39d0`) | **Nothing alerts when a game kicks off with no read.** All 5 NCAAF games on 10-23 had no `jerry_cache` row and no watchdog fired; found only because Andy opened one. Add a check: any game with kickoff inside N hours and no read → CRITICAL. Same shape as B148 (quiet vs broken indistinguishable). | **Shipped:** `check_reads_missing_near_kickoff` in `watchdogs.py`. Measures `jerry_reads.long_read` (the table the app renders) against today’s ET slate, per-sport kickoff column, CRITICAL inside 6h, suppressed beyond 12h so it cannot become daily noise. Verified it both FIRES and suppresses, not just that it ran clean.
| **B165** | OPEN | **`team_stats_rolling` holds 274 NCAAF team names for ~136 teams.** The alias mirror added 10-23 makes lookups work, but the duplication remains and two writers still disagree on spelling. Consolidate to one canonical name at WRITE time, then drop the mirror. Also `sweat_rating` is **19.3 days** stale (139 rows) — separate writer, also needs scheduling. |
| **B166** | OPEN | **`jerry_cache` keys are inconsistent between sports, and it is NOT the table the app reads.** NFL rows store the WHOLE cache key in the `game_id` column (`game_read_<hash>_nfl_week_2026-10-22`) while NCAAF stores the bare id, so a lookup by `game_id` finds NFL reads for NCAAF but not for NFL. Low severity: `app/index.tsx` prefers `jerry_reads.long_read` and only falls back to the cache. **Correction 10-23:** I used `jerry_cache` to claim "NFL reads dark since 10-07" — that was WRONG. Measured on `jerry_reads`, NFL coverage was 14/14 (10-04), 13/13 (10-11), 11/12 (10-18), 12/12 (10-25). The only real NFL gap was 1 game on 10-18. Measure read coverage on `jerry_reads`, never on `jerry_cache` write timestamps. The NCAAF gap WAS real (0/5 and 14/44, measured on `jerry_reads`). |
| **B167** | OPEN | **Triage the 54 unscheduled writers** that `audit_unscheduled_writers.py` now reports. Not all should be scheduled — several are shadow/experimental (`ncaaf_shadow_sweat_tier`, `ncaaf_shadow_total_fade`, `shadow_panelist_engine`) and some are probably dead and should be DELETED rather than wired up. Highest-value in the list: `bridge_football_game_ids.py` (= B160, already written, never run), `price_picks.py` (= B168), `ncaaf_team_game_stats_pull.py` (the numerator for everything fixed 10/23), `compute_points_per_game.py`, `compute_margin_strength.py`, `populate_game_sor.py`, `grade_stranded_receipts.py` / `grade_orphaned_receipts.py` / `nba_grade_backlog.py` (records), `watchdog_market_sanity.py` + `ncaaf_daily_dq_audit.py` + `audit_dark_signals.py` (detectors). |
| **B168** | OPEN | **`price_picks.py` is reachable from nothing and pricing is degrading.** 100% of `jerry_reads` priced in early Oct → **55% on 10-23, 21% on 10-24 (73 reads), 0% on 10-27/10-28/10-31**. An unpriced pick cannot be graded for ROI or CLV, which is the same hole that left 145 of 160 reads ungradeable until 10-02. **Deliberately not scheduled yet** — it produced NO output on a manual run and needs debugging first; wiring a script I do not understand into the nightly is how dark steps get created. |
| **B169** | OPEN · **NEEDS A BUILD** | **The false-CLV fix is committed but NOT live** (`d62d2370`). Game detail claimed "we beat the close by 3.5" on NYG +7 against a +10.5 close, and hid real CLV wins on other dogs. Fixed in `app/components/GameDetailV2.tsx`, but there is **no OTA path** (`project_no_ota_path_client_fixes_need_builds`), so every dog pick can still show a false closing-line claim until the next build ships. 1.0.4 is in review — decide whether this rides 1.0.4 or forces a 1.0.5. Server-side CLV was never affected. |
| **B170** | OPEN | **Andy saw "Giants +7.5"; every stored copy says 7.0** — `primary_play.line`, `jerry_reads.call_line` and `public_receipts.pick_line` are all 7.0. If the card really rendered 7.5 there is a second defect (a rounding or half-point display step) that the CLV fix does NOT address. Needs Andy to confirm what the screen said before chasing it — do not assume a misread. |
| **B149** | OPEN | **Ladder has no sport after the World Series.** Rungs 52-63 are all MLB. Decide the post-MLB sport and price band before the streak (currently 4) dies of neglect. |
| **B150** | OPEN | **Ledger tier drift** — the Brewers ML leg is `STRONG` in `ledger_suggestions` and `PRIME` in `ledger_snapshots`, same price, same conviction 79. One of the two is wrong on every parlay. |
| **B189** | OPEN | **NFL externals are the thinnest football coverage we have, and they feed the one edge that works.** Andy: *"there should be more nfl externals we are dripping the ball there"*. Measured over the last 30d, unpaged (the 1000-row cap biases a single sample — query per sport): **NFL 8 sources / 880 rows** vs **MLB 13 / 912**, NCAAF 8 / 2,285, NHL 6 / 1,082, NBA 6 / 203, UFC 1 / 63. The five MLB-only sources are **betfirm, bettingpros, docsports, tonyspicks, vsin**. This is NOT broken-puller territory — all 8 NFL sources wrote today (166 rows: oddscrowd 53, scoresandodds 43, covers 16, sbr 14, action 12, dimers 12, pickswise 8, pickdawgz 8) — it is a breadth gap. **Why it matters more than it looks:** fading heavy public money on SPREADS is the one edge that holds in both halves (+12.4% n=107), and externals are what feed it. **Why breadth alone is worthless:** [[project_externals_are_mostly_money_flow_925]] found most "externals" are the same money-flow feed restated, and [[project_panel_is_one_voice_1014]] found 27 duplicate pairs where a "consensus of 4 of 5" was free because they were one number. So the work is **(a)** add the 5 MLB-only sources to the NFL pullers, then **(b)** measure pairwise side-agreement across all 13 and keep only the ones that are not a restatement of a source we already have. Correlated sources inflate apparent consensus and buy nothing. Also fix UFC (1 source) while in here. **Note the 9/11 memory note "NFL externals only 2 vs MLB 13" is now STALE — NFL is at 8.** VERIFY: per-sport `external_picks` distinct `source` where `pulled_at >= now()-30d`, paged past 1000. |
| **B190** | OPEN | **🔥 SIGNAL WEIGHTING + SCENARIO TUNING — how the engine picks once ALL signals are in.** Andy: *"regression and tuning how the engine picks when factoring all signals especially specific scenarios and general fine tuning of signal weighting"*. The ask is NOT another post-hoc layer on top of the scorer — it is the scorer's own combination step. Three parts. **(1) WEIGHTING.** Signal weights have never been fit; they are hand-set constants, and B173 (the real weight table) is still open because 931 of 2,034 `signal_attribution` rows had no recorded SIDE until the 10-24 backfill. That backfill is done, so B173 is unblocked and is the INPUT to this — fit weights against graded outcomes per sport and per market, do not hand-tune. Per-signal calibration is also still a known gap (09-29). **(2) REGRESSION.** No regression term exists at all; the engine cannot reason that a 67% cover rate or a 1-9 home ATS run reverts, which is the single factor that drove most of the 10-24/10-25 hand calls. It has to be MEASURED before it is weighted — the spread residual is unpredictable four ways ([[project_spread_residual_unpredictable_1018]]), 0 of 151/151/80 features cleared Bonferroni and ridge TEST R² was negative, so a regression feature must clear held-out significance or stay display-only. Same bar for reverse line movement. **(3) SCENARIO CONDITIONING — the one with the most evidence.** Every edge we hold is band- or scenario-conditional and the engine applies none of them that way: football spreads flip 66.0% n=103 at |line|≤7 but 49.0% n=253 beyond it; NCAAF tier inverts BY BAND (>10.5 STRONG+ 59.5% n=74, ≤10.5 STRONG+ 34.4%) and pooled they CANCEL to noise (B178); NFL STRONG+ short spreads run 32.0% n=25; money flow inverts by sport (MLB fade vs NCAAF follow); the fade works on SPREADS (+12.4% n=107) and is negative on totals. A single global weight per signal is provably wrong given that table — the weight has to be a function of (sport, market, band). **Start from B173, not from intuition.** Pairs with **B134** (NFL retrain, Mon 10-27) and B135 (recalibration cadence). VERIFY each candidate on held-out data with n and CI, and reject anything a CONSTANT matches ([[feedback_level_model_must_beat_a_constant]]). |
| **B191** | OPEN | **The depth-chart scrape still does not persist across CI runs.** Carved out of B161. `nfl_pipeline.yml` has no `git add`/`git commit` after `nfl_live_depth_scrape.py` (the comment claiming "File is committed post-scrape" was never true and is now corrected in place), and the script only writes a local JSON -- no DB write. So downstream steps in the SAME job see fresh data and nothing in a later run does. The durable fix is a table, not a committed file. Note `nfl_starters` is **100% box-score carryover** (every source is `box_score_*`, week 7 rows sourced from `box_score_w5`/`w6`, zero week 8 rows) so it is not a substitute -- it only knows the past. |
| **B192** | OPEN | **🔥 EVERY prop lookback field is 0% populated -- all 503 NFL props today.** Found while building the KC@SEA dive. `player_l5_hit_count`, `player_l10_hit_count`, `player_season_hit_pct`, `player_lookback_updated_at`, `consensus`, `consensus_delta` and `lineup_state` are **empty on every row**, while `signals` and `projection` are 100% filled. So the projection INPUTS are fed (signals carries `l4`, `_l4_wopr`, `_l4_racr`, `opp_pct`, `def_bot10`) but nothing can show or check a hit-rate history -- which is also why the prop graph has nothing to draw (**B182**) and why no credibility number can be surfaced next to a prop. Find the writer that fills these and whether it is scheduled (cf. B157, four unscheduled writers found in one day). Also: the matchup note on one prop read "Opp KC ranks #26 in pass defense" while `nfl_positional_defense` has KC 7th-MOST TE yards allowed -- same conclusion, opposite rank direction, so the note generator and the table disagree on which end is good. |
| **B193** | OPEN | **🔥🔥 PROP FILTER REDESIGN — measured on n=3,399, and the current one ranks BACKWARDS.** Andy: *"reevaluate how props are filtered and assessed ... better process and prediction and projection of stats i.e props against market"*. Attribution over every NFL prop resolved since 09-19. **BASELINE 1672-1727, 49.2% CI[47.5,50.9] vs a 54.2% breakeven — the CI's UPPER bound is below breakeven, so the book is unprofitable with confidence.** What is broken: **(a) TIER IS INVERTED AT THE TOP** — LIGHT 53.8% n=788 > LEAN 52.7% n=849 > STRONG 51.1% n=985 > **PRIME 46.4% n=168**; conviction deciles are non-monotonic noise. **(b) `anytime_td_over` is 28.5% on n=372** and is STRUCTURALLY the same population as the COVERAGE disaster and the negative-edge disaster — proven: after dropping anytime_td, dropping COVERAGE removes ZERO further rows, and so does an `edge_pct>5` gate. One ban fixes three symptoms and moves the book 49.2% -> 51.7%. **(c) projection MAGNITUDE carries no information** — edge_pct 05-10 50.1%, 10-20 52.2%, 20-35 49.5%, 35+ 51.6%, flat — but its **SIGN does**: negative edge is 30.5% n=151. So edge is a GATE, never a ranker. **(d) `opp_pct` is monotonic and never gated** — 0.0-0.2 53.8% n=706 down to 0.6-0.8 45.9% n=643. **WHAT TO SHIP:** publish **UNDERS gated on opp_pct <= 0.4 — 57.0% n=677, and it HOLDS BOTH HALVES (56.4% n=385 / 57.9% n=292)**. The same gate on OVERS is 51.2% n=547 with halves 52.0%/50.0%, so **do not publish overs**. Supply is ~19/day, ample for a card. Best families all UNDER: rush_yds 55.7%, rush_attempts 54.9%, receptions 54.8%, reception_yds 53.3%; worst are rush_yds_over 44.6% and pass_yds_under 44.1%. Pairs with **B138** and supersedes the ranking half of **B183**. |
| **B194** | OPEN | **⭐⭐ HOME FAVOURITES ARE OPPOSITE IN THE TWO FOOTBALL SPORTS, AND IT IS BAND-CONDITIONAL.** Measured straight from `*_game_results` for 2026, so no signal plumbing is involved, after validating each sport's `close_spread` sign (NFL 56/56, NCAAF 310/310). **NFL home favourites cover 38.6% (22-35-3, n=57, CI[27.1,51.6])** -- the CI upper bound sits just under the 52.38% breakeven, so fading them is directionally supported but **n is too small to stake**. **NCAAF home favourites cover 55.2% (238-193-1, n=431, CI[50.5,59.8])** -- the opposite direction -- and the **lay-11+ band clears outright at 58.3% (158-113, n=271, CI[52.4,64.0])**. Bands are non-monotonic: 0-3 56.2%, **3.5-7 40.0% n=60**, 7.5-10.5 55.8%, 11+ 58.3%. **Why this is the most useful number we have right now:** `COHORT_*_HOME_FAV` is 100% one-sided and `LR_SHADOW` is 90% collinear with it on NFL (B173), so the home-favourite view is what the engine is mostly expressing -- and it is RIGHT on NCAAF and WRONG on NFL. This is exactly the (sport, market, band) conditioning B190 calls for, with real n behind it. **Caveats before staking:** the NCAAF 11+ population is heavily FCS blowouts (Howard @ Indiana -58.5 class), so check market availability and limits before treating 271 games as bettable supply; and verify the NCAAF 3.5-7 hole is not a scheduling artefact. |
| **B195** | OPEN | **🔥🔥 "N SIGNALS AGREE" IS TRUE BY CONSTRUCTION — the ensemble breakdown is a JUSTIFICATION, not evidence.** Found while trying to build the cross-class collinearity gate for B190. `primary_play._ensemble_sources` contains chips for the CHOSEN side only: across **677 games (178 NFL + 499 NCAAF), ZERO contain chips on both sides of the same market**. Directional concentration is therefore 1.00 on every single game, so there is nothing to gate and, more importantly, **a "consensus" of 5 signals is not five confirmations — it is the five reasons the scorer kept after choosing**. Nothing records what argued against the pick. Same shape as [[project_panel_is_one_voice_1014]] ("a consensus of 4 of 5 is free when they are the same number"), one layer deeper. **Consequences, measured:** (a) **chip COUNT carries no information** — NCAAF 1-2 chips 55.2% n=134, 3-4 chips 49.3% n=71, 5+ chips 56.2% n=130, flat, so `signal_confluence_net` must not rank, tier or size anything; (b) the chosen side covers **54.3% n=335 CI[49.0,59.6] on NCAAF and 48.3% n=58 on NFL**; (c) NCAAF chips point HOME on **392 of 455** directional games (86%), independently confirming [[project_engine_fires_home_91pct_1010]]. **USER-FACING RISK:** if any surface tells a subscriber "5 signals support this play", that sentence is tautological and should be removed or re-expressed before the next build — we show the receipts, and this receipt proves nothing. **Also note** the per-class cap (`MAX_CLASS_SHARE=0.40`, fixed four times Aug 21-27) cannot see collinearity ACROSS classes: GB@DET on 10-25 had all five chips on HOME_RL from five DIFFERENT classes (model, team_form_season, discipline, team_form, roster_talent), every class far under cap. That gap is real but moot while the breakdown is one-sided by construction — fix the record first, then re-test the gate. |
| **B196** | OPEN | (hygiene) **`spread_result` has 4 bad values and 1 wrong label.** Found validating the new sign primitive against all 681 graded football games: `covers()` reproduces `spread_result` on **NFL 102/102** and **NCAAF 493/494**. The single mismatch is the STORED value, not the primitive — `2026-09-19 UAB @ Louisiana`, home laying 6.5 and winning by 7, is labelled `away_covered`. NCAAF `spread_result` also holds 4 junk values (`'true'` x3, `'false'` x1) where a cover label belongs. Low blast radius, but anything grading off that column inherits it. |

## T3 — QUEUED

| ID | Status | Item |
|----|--------|------|
| B132 | OPEN | 3 NBA result rows carry a name-keyed `game_id` (all Clippers) — find the fallback writer. |
| B133 | OPEN | UFC externals ungraded; B67 established the blocker is a foreign id space. |
| B127 | OPEN | FADE prop receipts show the side we did not take (282 graded on it). Andy: leave the record, stop it recurring. |
| B128 | OPEN | Badge vs game-detail read disagree on 76 games; NFL week-lock residual. |
| **B140** | OPEN | Add a one-line status index to `docs/BACKLOG.md` so closed and open items are distinguishable without reading prose. |
| **B147** | OPEN | (hygiene) `public_receipts.result` holds both `WIN` and `Win` — 1,606 Title-case rows, nearly all `prop_jerry`. Not user-facing: `compute_surface_records._classify()` lowercases both sides. But it has now produced a false audit reading twice, so normalise it at the writer. |

## BLOCKED

| ID | Blocked on | Item |
|----|-----------|------|
| B135 | B134 | can't set a cadence before the first retrain shows what moves |
| B130 | a phase feed | MLB / NCAAB records |
| B133 | id-space bridge | UFC externals |

---

## RECENTLY DONE — 2026-10-22

Kept short, and only to stop re-opening them. Detail is in BACKLOG.md and
`docs/daily/2026-10-22.md`.

- **NBA records** exactly 82/team, 1,230/season, both seasons (`20261022d/f`)
- **NHL records** drop the playoffs — the game id already encoded it (`20261022g`)
- **NBA external picks graded for the first time ever** — 0 → 60 track-record
  rows. Third occurrence of that defect; the caller audit is now in code.
- **NBA externals unblocked** — `nba_pipeline.yml` never installed playwright,
  so 4 of 6 sources failed ~10 of 11 runs
- **CBS expert picks** added for all six sports (server-rendered, no browser)
- **Abbreviation matching** — OKC/GSW/NYK/SAS/LAL are not substrings of their
  team names; every abbreviation-publishing source was losing those games
- **NCAAF slate 16 → 76** — one malformed game_id rejected an atomic batch
  and the function printed a checkmark on zero writes
- **v3 sign convention** normalised on all three surfaces (two were fixed
  earlier in the day, the Model Consensus grid was the third)
- **NFL player projections** QB + RB/WR/TE, 189 rows, in the nightly
- **Injury feed** — 21% of `reason` values were news blurbs; stale-scrape expiry
- **Daily Degen** printed raw column names on every non-baseball leg
- Four Factors off · Numbers moved · low-conviction blurb removed · QB card

### Measured, and recorded as findings rather than features

These are the starting inputs for B134, not reasons to skip it.

- QB projection vs the LINE: slope **+0.077** — no information past the market
- A league-average constant beat our QB baseline (63.7 vs 64.9)
- `environment` factor was **hurting** (+2.3 solo, −3.0 to remove) — disabled
- Shrinkage K=2 held out across three folds (+3.4, +7.6, +0.8) → 64.9 → 60.9
- **Anytime TD conviction is inverted** (76+ went 1-12, −72.7% ROI) because
  `projection` is an expected COUNT read as a probability
- **NBA v3 and MC are not duplicates** (identical on 0 of 69) — unlike NCAAF

---

## 2026-10-27 — found in the Monday audit of 10-26

Every line below was verified by direct query; see `docs/daily/2026-10-27.md`
for the queries and the full numbers.

### B214 — OPEN — receipt sync wrote nothing for 10-26 on six surfaces
`sharp_card`, `sweat_card`, `potd`, `fade`, `ledger`, `daily_degen` all have
0 receipts for 2026-10-26; every day 10-16..10-25 has them. The cards WERE
built (`sharp_card_2026-10-26` 2 items @12:44, `sweat_card_2026-10-26`
@12:48). Build ran, sync wrote nothing, exit was green. **Highest priority —
yesterday is invisible in the published record.**

### B215 — OPEN — NBA reads unbridged and ungraded since 10-26
10-20..10-25 mapped 1:1; from 10-26 nine reads produced zero receipts and
`result`/`actual_outcome`/`resolved_at` are NULL on all nine. Likely the same
root as B214 or adjacent to it — check together, fix separately.

### B216 — OPEN — `anytime_td_over` has never graded a single row
430 receipts, 430 `NO_ACTION`, 0 W/L, all history. 13 of yesterday's 19 NFL
`NO_ACTION` props. Either wire the grader to a TD source or stop publishing
the family — with the inverted conviction from 10/22, prefer stopping.

### B217 — OPEN — NBA `rl` reads carry moneyline prices
14 of 27 priced outside a spread band (BOS −14.5 @ −750, HOU −4.5 @ **+167**).
Poisons every NBA ROI. Fix at the writer, then re-measure NBA from scratch.

### B218 — OPEN — NBA conviction ceiling is 65
0 of 106 reads ever ≥70 vs MLB 35.0% / NCAAF 31.0% / NFL 12.2%. Median 51,
33% Void. The scale is compressed, so NBA's 53.5% (23-20) is unselected.
Rebuild the NBA conviction scale before trusting any NBA read record.

### B219 — OPEN — `actual_value` regressed to zero on props
0 of 1,416 prop receipts in 14 days, vs 24.2% filled historically.
`game_read` is 0 of 1,360 ever. Receipts can't show their own work.

### B220 — OPEN — jerry regen overwrites the read a frozen receipt names
677 reads have `generated_at` after their receipt's `published_at`; that
explains 82% of the 198 result disagreements. Receipt is authoritative;
`jerry_reads` has lost its history. Version reads instead of overwriting.

### B221 — OPEN — 7 ML receipts void/no_action on a decided game
Sign-independent, so not a line-convention artefact. Includes 10-26 MNF
(`PHI ML -110` stored void; PHI lost 21-38).

### B222 — OPEN — curated surfaces run far under spec
`top_8` mean 1.4 over 14 days, four days at zero; `dawg` dark 14/14. The
Sharp mean ~5.3 against a 15-pick spec, and on 10-26 it was 2 items, both
MLB, both the same game — identical to the Sweat Card's 2, collapsing the
two surfaces into one.

### B223 — OPEN — POTD published a play the engine passed on
`reason = "⚠ Engine passed: MC sim has our side at 14% win prob"`, published
conviction 76, 2.0 units, as POTD. It won; the gate still failed.

### B224 — OPEN — `pick_line` holds two conventions in one column
174 rl receipts store a magnitude, 258 store a signed line, and 15 have a
label reading `-12.5` beside a stored `+12.5`. No single formula grades the
column. This broke my own audit grader before it broke anything else.

### B225 — OPEN — full NFL/NCAAF model reassessment (Andy, 10-27)
Something has to change in how football sides are selected. **Blocked on
data pulls first** — Andy's call: get the stats in before re-modelling, so
the reassessment is not run against the same thin inputs that produced the
current numbers. Depends on **B226 (G2)**: until an NFL receipt can join an
NFL result, every accuracy figure for the football engine is unverifiable.

Inputs to assemble before modelling:
  * team rolling stats with `refreshed_at` checked (NCAAF chain was stale,
    not wrong — 10/23)
  * opponent-adjusted rates, not raw per-game averages
  * the real close, not `open_spread` (it is a byte copy of `close_spread`)
  * preseason excluded via `sport_registry.season_start`, not the season col

### B226 — OPEN — G2: NFL receipts have no joinable game key
`public_receipts.game_id` is a 32-char hash (`4853610e…`), `matchup` is full
team names and NULL on 2 of 3 rows; `nfl_game_results` uses
`20261026_DAL_PHI` with `DAL`/`PHI`. Neither key matches, so **no NFL receipt
can be verified against a box score**. NFL grades currently come via
`jerry_reads.actual_outcome` — the same source that produced them, so there
is no independent check anywhere in the NFL chain.

### B227 — OPEN — targeted prop selection off matchup exploitation (Andy, 10-27)
Andy, verbatim shape of the ask: "maybe we don't assess every single prop,
maybe we assess fewer based on matchup that could lead to exploitation of
specific markets."

Worked example he gave: PHI at DAL. DAL has a poor run defence and
historically concedes yardage to elite RBs (above a rating threshold we
already reference). Prop Jerry should dig into *that game's* RB rushing
markets and assess whether Saquon over rush yards is a real play — rather
than pulling ~9,000 props a day, assessing none of them properly, and
feeding a conviction tier system that is broken as a result.

Why this is the right direction, from what is already measured:
  * 17,087 prop receipts, **7,970 void/no_action (47%)** — half the board
    was never gradeable in the first place
  * the only prop edge we ever found was the **L5 leak** (10/26)
  * prop projection beats the line **only where inputs were fed**
    (+0.103 fed vs −1.247 unfed) — volume without inputs is noise
  * `anytime_td_over`: 430 receipts, 430 NO_ACTION, never graded
  * conviction is already known non-monotonic, and inverted on anytime TD

Design shape to evaluate: a matchup gate FIRST (defence-vs-position
weakness, pace, role/usage), which selects a handful of games, and only then
a prop pull inside those games — so every published prop has a stated
reason, enough inputs to project, and a conviction that means something.

### B227 — MEASURED 2026-10-27 — matchup-gated props: plumbing yes, direction inverted

Tested Andy's pitch on **419 graded RB `rush_yds` props** joined to the
opponent's run defence from `nfl_game_context`, selecting the defence BY
SIDE (a home player faces the away defence — reversing that inverts
everything).

**1. The plumbing works.** 419 of 419 joined, **zero join failures**, zero
missing stats. `def_rush_ypg` / `def_rush_epa_allowed` are present for both
sides at pick time. Volume: 118 props over 17 dates = **6.9/day**, about
**2.6% of the 4,568 props we publish**. Exactly the "fewer and justified"
shape.

**2. The direction is inverted.** Rushing OVER gets monotonically worse the
weaker the run defence:

```
opp allows >=140 ypg   25.0% n=8    (thin)
opp allows >=130       36.0% n=25   (thin)
opp allows >=120       42.9% n=63   ROI -19.26%
opp allows >=median    45.8% n=118  ROI -13.78%
CONTROL   <median      47.0% n=115  ROI -11.29%
```

Every cell loses and the weak-defence cell is **worse than the control**.
It also fails split-half: **−24.27% early (n=72) vs +2.64% late (n=46)**.

**3. The mirror is the only positive cell — the opposite play:**

```
UNDER vs a STRONG run defence   57.0% n=93  ROI +7.66%  CI[47,67]
UNDER vs a weak defence         49.5% n=93  ROI -6.70%
```

CI does not clear BE 53.0%, so **not shippable** — but coherent with (2).

**4. The real find, which vindicates the instinct behind the pitch:**

```
corr(opp rush ypg allowed, projection - line) = +0.047   n=233
```

**Our projection does not use the run-defence matchup at all.** The input
exists, joins cleanly, and is unused. The matchup data *is* being left on
the table; only the sign was guessed wrong.

Also: **233 of 233 overs have projection > line**, because the over book is
selected on that — so `projection > line` carries zero information inside
it. Circular.

**"Elite RB" adds nothing:** line ≥32.5 & weak 49.3% vs & strong 47.9%.

**Next step:** build the gate as pitched, but feed the matchup into the
**projection** rather than publishing a direction off it, and shadow it.
Nothing in the grid clears breakeven yet.

## B228 — mlb_game_context.home/away_ops_last7 is never filled (4 dead signals)

Found 2026-10-28 by replaying every enabled game-path condition against live
context rows.

Four enabled MLB signals read it and can never fire:
`home_offense_hot_l7`, `away_offense_hot_l7`, `home_offense_cold_l7`,
`away_offense_cold_l7`.

The chain:
* `enrich_team_recency.py` computes L7/L14 team OPS and writes
  `mlb_team_offense.ops_last7` — correct in-season, and genuinely NULL right
  now because no team has played in the last 7 days (the regular season is
  over). Note the step still prints `✅ Upserted recency stats for 30 teams`
  with every value `-`, which is the green-step-writes-nothing shape.
* `backfill_team_ops_history.py` writes `mlb_game_results.home_ops_last7`,
  and that IS populated for every in-season game — 394/394 in 2026-04,
  426/426 in 2026-05, 417/417 in 2026-08.
* migration `20260524_game_context_ops_recency.sql` added the columns to
  `mlb_game_context` and its own comment says "game_context copies the
  relevant per-team values into the game context payload". **Nothing does
  that copy.** 0 of 21 ctx rows have ever held a value.

FIX: one copy step in the MLB context builder, sourcing from
`mlb_team_offense` (live) or `mlb_game_results` (historical). Deliberately
not built on 2026-10-28: there is no in-season data to copy until spring, so
the fix could not be verified today beyond "the column stops being NULL".
Verify next March by asserting the four signals fire, not by checking the
column is non-NULL.

---

# OPEN ISSUE REGISTER — opened 2026-10-28

Andy: *"Ensure that anything that you identify as an issue is recorded and
has plan to move forward with a fix."*

Every issue found on 2026-10-28 that is **not already fixed**. Each carries
the measurement that found it and the next concrete action. Fixed items are
in that day's commits and the daily log, not here.

Ordered by expected cost of leaving it alone.

---

## R1 — The same surface publishes two different records

`compute_surface_records.py:516` skips any pick with `conviction == 0` or
`tier == 'COVERAGE'`. `public_receipts` counts them. On graded `game_read`:

```
receipts ledger  (all picks)        933-716 = 56.6%
surface_records  (coverage removed) 750-593 = 55.8%
the excluded group itself           308 picks, 59.8%, +20.09u
```

The excluded picks are the **better** half, and the exclusion is wildly
sport-skewed — share of graded `game_read` that is COVERAGE/conv-0:

```
NBA 84%   NHL 62%   NFL 43%   NCAAF 9%   MLB 3%   UFC 0%
```

So `surface_records` drops 84% of NBA's game reads and 3% of MLB's, which
makes any cross-sport comparison of that surface meaningless.

**Why it is not already fixed:** which denominator is the real one is a
product decision, not a defect. Counting COVERAGE raises our published
volume and includes picks the engine labelled low-confidence; excluding it
hides 62-84% of two sports' output.

**Plan:** Andy picks one rule and it is applied in BOTH places.
Recommendation: count everything that reached a user (the receipts rule),
and show tier alongside, because a pick that was published is part of the
record whatever label it carried. Then delete the skip in
`compute_surface_records` and re-snapshot. Needs
`snapshot_surface_records.py` run first so the before/after is diffable.

## R2 — MAX_CLASS_SHARE: one infeasible constraint and one real algebra bug

### MEASURED AND SPLIT IN TWO — 2026-10-28

The 0.40 cap does not hold on 464 of 642 stored `primary_play` breakdowns
across five sports. Splitting them by how many classes actually CONTRIBUTE
(contribution > 0) separates two different problems that had been read as
one, and the first theory — negative class totals — was **wrong**: zero
picks carry a negative class.

```
                                            picks   violating   feasible?
fewer than 3 contributing classes            391       391         NO
three or more contributing classes           251        73         yes
```

**391 of 464 are arithmetically impossible.** A 0.40 cap needs at least
ceil(1/0.40) = 3 classes to be satisfiable; with 2 the floor is 0.50 and
with 1 it is 1.00. 261 picks have exactly ONE contributing class — one class
is the entire case for the pick, and no arithmetic changes that. The 0.40
figure quoted on those picks was never meaningful. They do skew low-tier
already (255 COVERAGE, 85 LEAN, 8 STRONG), so thin evidence does track tier.

**73 are the real bug**, at 0.436-0.528. Cause: the loop walks a list sorted
once, descending, and capping a later class shrinks `working_total` again —
which pushes an already-capped class back over. The 2026-08-26 note
anticipated the multi-class case but a single descending pass is not a fixed
point. 0.44-0.53 is exactly one extra round of shrinkage past 0.40.

### SHIPPED: a shadow, not a fix

`ensemble_scorer.py` now computes `cap_audit` on the winning candidate and
carries it on `MarketDecision`: `n_contributing`, the feasible cap for that
pick, `share_live`, `share_fixed_point`, and `live_cap_violated`. Verified
on 243 live decisions, 0 errors — 74% infeasible, 15 genuine violations
where `share_live` 0.411-0.489 collapses to 0.400-0.403 under a fixed point.

It is a shadow **by design**. Enforcing the cap correctly lowers the score
on hundreds of live picks and would re-tier them the same day with no
measurement of whether the re-tiering helps — and on this same board `tier`
is measuring anti-predictive on `game_read` in four sports (R18). Shipping
an unmeasured scoring change into that is how SP+ K=0.85 and
`classes_boost` happened.

**Plan:** the assertion the old plan asked for now exists and runs on every
pick. (1) Let `cap_audit` accumulate ~2 weeks. (2) Then decide the cap rule
with evidence: either `max(0.40, 1/n_contributing)` as a satisfiable cap, or
drop the cap and gate on `n_contributing` directly, which is the thing the
cap was a proxy for all along. (3) A pick whose entire case is one signal
class is the `project_panel_is_one_voice_1014` problem restated — worth
deciding whether it should be card-eligible at all, which is a selection
decision for Andy, not a cap repair.

## R3 — Population 1 RESOLVED by evidence; population 2 has a source

### The market-change population: keep the receipt. Measured 2026-10-28

First, a count correction. The register said 63. Measuring every receipt
citing `jerry_reads` rather than only the reconciler's window:

```
receipts citing jerry_reads                  2,147
the read now names a DIFFERENT market          211
of those, graded                               165
```

So the population is larger than recorded. The split by market pair shows
this is not one sport's quirk:

```
NHL    receipt=ml     read now=rl      37
NCAAF  receipt=total  read now=rl      20
NCAAF  receipt=ml     read now=rl      20
MLB    receipt=total  read now=ml      12
NFL    receipt=ml     read now=rl      11
NBA    receipt=ml     read now=rl      11
```

**As published, those 165 are 92-72 (56.1%), -2.94u** — above breakeven on
hit rate, slightly negative on units once juice is paid.

**The decision the plan asked for is now answered, and it is not a
judgement call.** "Replace the receipt with the market the read settled on"
is not an available option:

```
2026-09-22  MLB  Over 7.0              total   ->  Pass   pass   LOSS
2026-09-22  MLB  San Diego Padres ML   ml      ->  Pass   pass   LOSS
2026-09-22  MLB  Under 7.5             total   ->  Pass   pass   WIN
```

Several reads now say **Pass**. A Pass cannot be graded, and replacing an ML
receipt with a total would record a bet we never showed anyone. The receipt
is what reached the user; `jerry_reads` is a mutable row with 41 writers and
no row-level write protection (B41), rewritten after the fact. Same
principle already settled for the sign: the published artefact is
authoritative, not the source row.

**Resolution: keep the receipt's market, document why, no repair.** The
reconciler already reports rather than repairs these, so the code is correct
as it stands.

### The 34 MLB receipts: the start-time source exists and is not the Stats API

The plan proposed the MLB Stats API schedule or a new `first_pitch_utc`
column. Neither is needed for the mechanism — **`line_history.commence_time`
is already stored on every quote**, for every sport:

```
line_history.commence_time = 2026-10-29T00:10:00+00:00
mlb_game_context           no time column at all
mlb_game_results           no time column at all
```

**Honest limit, stated rather than buried:** `line_history` holds nothing
before 2026-10-14, so `commence_time` fixes this FORWARD and will not
recover most of the historical 34. For those, the MLB Stats API schedule
remains the only route, and it is worth asking whether 34 historical
receipts justify it.

**Plan:** wire the pre-game check to `line_history.commence_time` (forward,
all sports, no migration). Decide separately whether the historical 34 are
worth a Stats API backfill.

### The 25 after-kickoff receipts

No action, unchanged. The receipt is the honest record of what we published.

## R4 — Receipt pricing: 563 recovered, and the plan's premise was wrong

### PARTIALLY CLOSED 2026-10-28

The original plan here was to price history from `line_history`. **That
premise was false and measuring it first is what caught it:** `line_history`
holds nothing before **2026-10-14** in any sport (verified min `captured_at`
per sport), while unpriced receipts run back to April:

```
2026-04  39    2026-07 240    2026-10  78
2026-05 167    2026-08 543
2026-06 250    2026-09 632
```

Of 1,949 unpriced GRADED receipts, `line_history` can reach **23**. An
earlier probe reported "0 of 40 found in line_history" — that was a
keyspace mismatch, not an empty table (MLB keys on an odds-API hash, NHL on
NHL ids, NBA on ESPN ids), and treating a zero read as a finding is the
`feedback_zero_rows_is_a_wiring_error` trap.

**The source that does go back is the per-sport results table**, which
stores closing moneylines for every sport and puckline/total prices for NHL.

### THE ACTUAL DEFECT

`backfill_receipt_prices.py` already did this lookup, and had since 10-04 —
but only when the RECEIPT's own `source_table` was already
`mlb_game_results`. Every receipt that needs it comes from `jerry_reads` or
`jerry_cache`, so the branch never fired once: 280 graded MLB moneyline
receipts sat unpriced while the closing price for all 280 games was stored
one join away, 268 of them non-NULL.

That is the **seventh** instance this week of one correct rule placed behind
a single path instead of at the point of use.

### SHIPPED

* `_close_price()` — a final fallback dispatched on what exists FOR THE
  GAME, not on where the receipt came from. All five sports' closing ML,
  plus NHL puckline and total prices. `basis='close'` is stamped on every
  row, because a closing price is real and pre-game but is NOT the price we
  published at (`project_reconstructed_prices_inflate_roi_1009`).
* It refuses to invent a price. MLB/NFL/NCAAF/NBA store no spread-price or
  total-price column anywhere, so those stay NULL rather than being assigned
  a conventional -110 — an invented -110 is indistinguishable from a posted
  one.
* **The LABEL decides the side, not `pick_side`.** Grading resolves from
  `pick_label`, and this script's own header measured 18.6% of receipts
  disagreeing with their source row. Pricing by `pick_side` would attach the
  other team's price to a receipt graded on the label's team. In the event
  the override fired **0 times** — so no value changed, but the code is now
  correct by construction rather than by luck.
* `--only prices|matchup|tier|all`, so a price fix cannot silently also
  write 1,049 `tier` values read out of the mutable prop tables. Tier feeds
  the records whose denominator is R1's open question, so it is a records
  change needing its own decision.

**Result: 596 prices written** across two passes (567 before the football
alias was wired, 29 after), every one verified by read-back, 0 failed.

Measured effect on the thing that actually matters — unpriced GRADED
receipts, before today against now:

```
sport  market   before    now   priced
MLB    ml          318     18      300
MLB    prop        384    177      207
NCAAF  ml           31      3       28
NFL    ml           24      7       17
NHL    ml           46     42        4
TOTAL             1,949  1,431      518
```

A few cells read slightly higher now (MLB total 449 -> 464) because games
graded during the day added new unpriced rows; that is new volume, not a
regression.

**Still open, with reasons rather than a promise:**
* **403 prop receipts** — props have no price column in any results table.
* **142 POTD + 70 sweat_card POTD** — `daily_best_bet_history.odds_american`
  is NULL for those dates and there is no second source. Forward capture is
  fixed; this history is likely unrecoverable and should be stated as such
  rather than carried as a to-do.
* **~496 spread/total rows** that only a per-market price column could
  price. The real fix is forward: store the spread/total price at publish.
* **59 NFL receipts join 0 of 59** — see R19.

## R5 — CLOSED 2026-10-28. No NHL prop cell clears its own price. Keep the gate shut

`nhl_pipeline_props` holds 40,983 graded rows at tier COVERAGE and nothing
above it, so NHL has published **0 prop receipts, ever**. The question was
whether any cell deserves a gate. Measured: **no.**

### The first cut was wrong and would have shipped a fake edge

Scored against a flat 52.83% prop breakeven, four cells look like strong
edges:

```
goals_under    n=3,823   84.1%   "CLEARS"
assists_under  n=2,534   70.2%   "CLEARS"
points_under   n=4,015   67.5%   "CLEARS"
sog_under      n=5,349   54.9%   "CLEARS"
```

Every one of those is an artefact of `feedback_flat_110_inflates_every_ml_figure`
applied to props. A `goals_under` hitting 84% is not an edge when the book
charges **-900** for it. Re-scored at each row's OWN book price:

```
prop_type        n      hit%   med price   med BE%     ROI
goals_under    3,823   84.1%      -900      90.0%    -4.03%
assists_under  2,534   70.2%      -290      74.4%    -3.19%
points_under   4,015   67.5%      -227      69.4%    -3.96%
sog_under      5,349   54.9%      -139      58.2%    -3.28%
```

The hit rate is high because the price is high. Nothing clears.

### Within the publishable -300..+150 band, the same answer

```
direction      n      hit%   med price   med BE%      ROI
under        7,603   58.7%      -156      60.9%    -2.61%
over         5,955   46.2%      -105      51.2%   -12.46%

pooled      13,558   53.2%                          -6.93%
```

### Both places a selection edge could have hidden are closed

**Conviction** does not rescue it. The 70-79 band's apparent 67.6% is
entirely price: its median breakeven is 67.2%, ROI **-9.36%**, and inside
the band it is **-20.12% on n=61**. The `>=80` band is n=13.

**saves_under** was the single non-negative cell (+3.82%, n=279) and it
**fails split-half**: +12.84% then **-5.13%**.

### Conclusion

Every prop_type, every direction, every conviction band is negative at its
own price. **NHL publishing zero props is correct behaviour, not a bug.**
Opening the tier gate would ship a board measured at -6.93% ROI.

**Plan:** do not touch the gate. The work NHL props need is input quality
(`project_nhl_prop_inputs_lose_to_price_1003`), not gating — and that is a
modelling project, not a register item. Re-open only if a projection change
moves a cell's ROI positive AND it holds split-half.

## R6 — NCAAF conviction is inverted above 60 and it holds both halves

Published reads, by conviction band:

```
50-59  n=166  53.0%   +1.01u
60-69  n= 92  48.9%  -10.64u    49% / 48% across halves
70+    n=187  50.3%  -14.75u    52% / 48% across halves
```

NCAAF is the highest-volume sport. Its top two bands lose 25.39u combined
and the pattern survives a split. A candidate mechanism is already recorded:
`LR_SHADOW`, its highest-influence signal, is a coin flip on its own side
(51.4% on n=422) and was carrying weight 0.394 until today's refit zeroed
it.

**Plan:** re-measure the bands after two weeks on the corrected signal
weights (LR_SHADOW 0.394→0, COHORT_HEAVY_HOME_FAV 0.780→0,
COHORT_HEAVY_HOME_DOG 0.000→0.405). If the inversion persists on fresh
picks, conviction needs a per-sport refit — `base = 50 + min(win_score*10,
30)` is MLB-calibrated and `win_score` is already documented as
non-monotonic. Do not gate on conviction for NCAAF in the meantime.

## R7 — No NFL prop cell clears breakeven, and conviction is inverted there too

Published NFL `prop_jerry`, all time, against a 52.4% breakeven:

```
BY TIER        LEAN   n=1,116  52.2%  -18.97u    STRONG n=1,037  50.7%  -40.32u
BY CONVICTION  50-59  -11.46u   60-69  -22.16u   70-79  -23.45u   80-89  -37.96u
BY DIRECTION   OVER   n=1,510  50.1%  -76.61u
WORST FAMILY   rush_yds_over  n=158  44.3% [36.8, 52.1]  -25.74u   BELOW
```

Every cell straddles except `rush_yds_over`, which is below. Higher
conviction loses more, monotonically.

**Plan:** this is a volume decision, not a model fix — 250+ picks a slate
from a population with no measurable edge. Options to price out for Andy:
(a) publish only cells that clear their own CI, which today is none;
(b) cut volume hard and keep the surface alive for coverage;
(c) stop publishing NFL props and keep generating them for measurement.
Needs Andy's call on what the surface is FOR before any code changes.

## R8 — CLOSED 2026-10-28. The signal was fine; the LOADER was wrong

**Resolution:** `nhl_legacy_conviction_strong` is correctly configured
(`class=prop_form`, `subject_scope=prop`). `ensemble_scorer._load_sources`
filtered on sport only, with no `subject_scope` exclusion to match
`prop_ensemble_scorer._load_prop_sources`, so all **136** enabled
prop-scoped rows were evaluated against every game (MLB 71, NFL 22, NBA 19,
NHL 14, NCAAF 10).

No contamination — all 136 reference `p.*`, which does not exist in the game
namespace, so every one raised and returned False. Published picks verified
identical before and after the fix. The costs were 136 wasted evaluations
per game and 136 `!!` log lines per run that would have buried real
findings. NameError lines per NHL run: **136 → 0**.

Original entry kept below for the trail.

### original entry

Caught by the eval logger shipped today, on its first real run:

```
!! signal_expr[nhl_legacy_conviction_strong] NameError: name 'p' is not
   defined  <- this can never be true on ANY row
   expr: p.get("conviction") is not None and float(p["conviction"]) >= 70
```

`p` is the prop binding; the game evaluator has no `p`. Dead since written.

**Plan:** decide whether it belongs to the prop scorer (then set
`subject_scope='prop'` so the right evaluator sees it) or should read
`ctx` (then rewrite the expression). Check the same pattern across all
sports — the condition audit (`audit_signal_conditions_all_sports.py`) now
reports RAISE separately, so re-run it after any change.

## R9 — MEASURED 2026-10-28. The family does NOT transfer as a family

Enabled signal classes per sport: MLB 22, NCAAF 20, NFL 20, **NHL 11,
NBA 11**. NHL carries evidence on 90% of its registry, so it is variety-poor
rather than calibration-poor. `cohort` is the largest family it lacks (MLB
15 rows, NHL 0, NBA 0).

### The plumbing transfers. The RULES mostly do not.

The cohort family reads 10 ctx fields. The ones it leans on are present and
fully populated on both sports, and the ones that are missing are precisely
the baseball-specific ones (bullpen ERA, NRFI tier, `spread_delta`):

```
signal_confluence_net   NHL 297/297    NBA 155/155
home_ml_close           NHL 212/297    NBA  76/155
close_spread            present        present
```

So each is an insert, not new logic — which is exactly why the rule had to
be measured first. `backtest_cohort_transfer_nhl_nba.py` runs the five
evaluable rules verbatim from the live MLB rows, priced at each game's own
closing ML, with two direction-only controls:

```
NHL (n=197 joined, graded, priced)
rule                          n    hit%   med BE      ROI    split-half
confluence_home_lean_as_fav  43   74.4%   66.0%   +11.79%   +7.6 -> +15.7
confluence_home_lean         60   68.3%   64.2%    +7.06%  +10.7 ->  +3.4
sharp_confluence_alignment   46   63.0%   65.7%    -4.69%
confluence_away_lean         60   55.0%   55.1%    -5.27%
CONTROL always HOME         197   56.3%   54.5%    +1.16%
CONTROL always AWAY         197   43.7%   49.5%   -13.98%
```

**NOT SHIPPED, and the reasons are specific:**

* The two positive rules **do** beat the direction-only control (+11.79% and
  +7.06% against +1.16%) and hold their sign split-half. That is the
  encouraging half and why they are worth carrying.
* But **neither CI clears its own breakeven.**
  `confluence_home_lean_as_fav` is [59.8, 85.1] against a 66.0% breakeven —
  lower bound below the price, on n=43.
* **Two of the five are negative on NHL.** `confluence_away_lean` -5.27% and
  `sharp_confluence_alignment` -4.69%. Enabling all five because two look
  good is the precise mistake behind `project_sp_plus_compression_927` and
  the retracted NFL prop edge.
* **NBA is sample-blocked, not signal-blocked.** Only 63 games have a
  confluence value, a closing ML and a final score together; every rule and
  both controls are negative. There is nothing to conclude yet.

**Plan:** re-run the script as NHL volume grows. Bar for enabling is the
same one today's b2b and oddscrowd signals were held to — a CI that clears
breakeven AND split-half holding. `scenario`, `split` and `defense` are
untouched and should get the same treatment one at a time, never as a batch.
`external_pick` was the fifth class and did clear, which is why it shipped
today and these did not.

## R10 — CLOSED 2026-10-28. It was preseason, plus four Clippers games

The "~30% of NBA games have no line" framing was wrong, and the earlier
count of 13 of 68 was measured on a moving denominator. Correct measurement:

```
nba_game_context rows                        155
missing close_spread                          84
  before the 10-21 opener (PRESEASON)         60   <- not a defect
  after today (NOT YET PLAYED)                19   <- nothing has closed
  regular season, played                       5   <- the real gap
```

**60 of 84 are preseason.** Books barely line those games and nothing
downstream should read them — see
`project_situational_records_include_preseason_playoffs_1022` for what
counting preseason has already cost. Another 19 are future fixtures; a game
that has not been played has no closing line by definition. The first run of
the fix script counted those 19 as targets, which is why the window is now
bounded at both ends.

**4 of the remaining 5 were Clippers games** — the same alias bug as this
morning's phantom rows, with every quote orphaned under a minted id (R12).
The 5th (Chicago Bulls @ Milwaukee Bucks, 10-23) had quotes under its own
ESPN id and simply never had ctx filled.

**Fixed:** `fill_nba_ctx_close_from_line_history.py`. Joins on `matchup` +
capture batch rather than `game_id`, so orphaned rows are reachable without
rewriting history. **Patched 5, failed 0**; the only ctx rows still without
a close line are the 19 unplayed ones.

Two things worth keeping from the build:
* It takes the **modal posted line** and the median price only among books
  posting THAT line. A plain median across books can invent a line no book
  posted (`feedback_consensus_line_must_be_posted`).
* An unfiltered `line_history` read is cancelled server-side (57014). It
  queries per matchup. A timeout returning partial rows would have priced a
  game off a handful of books.

**Cross-check that this is reading the right thing:** the recovered totals
for 10-21 / 10-23 / 10-25 are 226.5 / 225.5 / 223.0 — matching, exactly, the
values independently recovered from the deleted phantom rows this morning.

## R11 — The MC dissent tier demotion is unproven, on n=26

Today's change stopped the gate zeroing conviction. The TIER demotion was
deliberately kept: n=26 is thin and a demotion lowers exposure. But the
evidence that exists points the other way — dissented picks went 61.5%
against a 52.6% control, and MC is 11-12 points too pessimistic in the band
that triggers it.

**Plan:** re-measure at n≥60 dissents. If the dissent group is still at or
above the control, remove the tier demotion too. Until then the gate is
recording its own evidence, which is why `_mc_dissent` stays on the blob.
Separately: MC's calibration is the deeper problem and worth its own study —
its most confident band (72.5% predicted) delivers 57.9%.

## R12 — The alias fix is VERIFIED LIVE; orphans are now consumed, not repointed

### Status 2026-10-28: live defect confirmed gone, historical rows handled

The alias fix (commit 5717af94) is not just present in the file — the
switchover is visible in production data for tonight's Lakers @ Clippers:

```
minted id   first 2026-10-27T23:26:19   last 2026-10-28T13:26:21
ESPN id     first 2026-10-28T16:26:22   last 2026-10-28T21:26:23
```

Two consecutive polls, writes moved. Nothing new is being orphaned.

**The orphans are no longer repointed, and that is deliberate.** Rewriting
`game_id` on historical quotes edits the audit trail of what we saw and
when, in order to fix a derived table. R10's fix instead READS them via
`matchup` + capture batch and writes only the derived `close_*` columns.

**One thing the build turned up that was not in the original entry:**
`line_history.matchup` stores the RAW Odds API string, so it is un-aliased
even on rows written AFTER the alias fix — the alias is applied when
deriving the `game_id`, not when storing the matchup. An exact-match lookup
therefore reported 4 of 5 games as having "no line_history under ANY id"
while 400 quotes sat there. Any future consumer of `matchup` needs the same
alias expansion; it is in `MATCHUP_ALIASES` in the fix script.

**Checked for other sports, and NCAAF is a false positive.** NCAAF
"minted-looking" ids (`ncaaf_20261031_Washington_Nebraska`) are its NATIVE
keyspace — NCAAF `game_id` is built from team names by design
(`project_ncaaf_five_team_name_mismatch_1021`). NHL, MLB and NFL show zero
minted ids. NBA had exactly the one. Note the probe was capped at
PostgREST's 1000 rows, so that is a floor, not a census.

**Plan:** no further action unless an analysis needs historical Clippers
line MOVEMENT (the derived close lines are now filled). If one does, repoint
in a single audited pass rather than ad hoc.

## R13 — `prop_playbook_decisions` denominators before 2026-10-28 are a random subset

The prop scorer read `limit or 500` unordered, so NHL and NBA slates were
scored at 19-33% coverage and a different arbitrary subset each day. Fixed
today, but every measurement taken on that table before 10-28 is over a
biased denominator.

**Plan:** do not quote pre-10-28 playbook rates. Re-measure after ~10
full-slate days (around 2026-11-07) and treat that as the first honest
baseline.

## R14 — Nine oddscrowd fade signals are held at weight 0 pending evidence

Repaired from dead but too thin to measure (MLB 3, NCAAB 3, NFL 3). Held at
0.0 rather than the 0.3 prior because every measurable sibling scored
0.00-0.15.

**Plan:** the weekly refit raises them automatically once they have ≥10
graded firings. No action needed; listed so the zeros are not mistaken for a
ban.

## R15 — `external_picks` only goes back to 2026-07, so "lifetime" is ~90 days

Not a bug, a data limit, and the cause of Andy's "records reset for
postseason?" question. The 90-day and 9999-day windows hold identical
numbers because that is all the history the scrapers stored.

**Plan:** state it on any surface that shows a lifetime external record.

### The app-side NULL risk is VERIFIED SAFE — 2026-10-28

Today's n>=30 floor makes `hit_rate` and `roi` NULL where they used to be a
number, so the worry was an app rendering NULL as `0%` — a withheld rate
reading as a catastrophic one. Audited every consumer rather than assuming:

`external_source_track_record` is read in exactly **two** places, and
`roi` is **never selected** by either.

```
GameDetailV2.tsx:424   selects source,surface,n_wins,n_losses,hit_rate
index.tsx:10442        selects ...,hit_rate,n_picks,n_wins,n_losses,n_pushes
                       -> normalized into LineMovementTab
```

Both degrade correctly:

* **HandicappersRow** (GameDetailV2:3578) renders `{w}-{l}` from
  `n_wins`/`n_losses`, which are **not** withheld, gated on `(w+l) >= 5`.
  `hit_rate` is used only to pick hot/cold colour and is guarded by
  `rec?.hit_rate != null`. A NULL rate therefore costs the chip its colour,
  not its record.
* **LineMovementTab:893** gates on `row.hitRate != null && row.n != null &&
  row.n > 0` before `.toFixed(1)`, and its type is already
  `hit_rate: number|null`.

**No app change required.** Worth noting the reason it was already safe:
both sites were written to handle a withheld thin-sample rate (the n>=5 gate
and the 2026-09-26 "say n=2 so the absence is a fact rather than a gap"
note), so the n>=30 floor landed on code that already expected NULL.

## R16 — Degen leg-count cap is confounded and unresolved

3-leg slips are +21.99u and 4-leg are -14.39u, but the two barely overlap in
time (82 of 109 four-leggers predate 2026-07-19; 57 of 58 three-leggers
postdate it) and 4-leg's own second half is +4.54u on n=27.

**Plan:** no action. The generator already caps at 3 and that is holding
(14 of 14 slips since 10-07). Revisit only if the cap is ever loosened.

## R17 — CLOSED 2026-10-28. Both scripts now have `--dry-run`

`compute_external_source_records.py` was the last write-only one.
`run(sport_filter, dry_run)` now threads the flag, prints the rows it would
write grouped by (sport, window) plus the count whose rate is WITHHELD for
`n_graded < 30`, and returns before the first write.

Verified: `--sport NHL --dry-run` reports 21 rows per window, all 21 with
the rate withheld, and writes nothing. Commit 2f48a129.

This mattered because a missing `--dry-run` overwrote a live degen card
earlier the same day.

## R18 — TIER IS ANTI-PREDICTIVE ON game_read, IN FOUR SPORTS

Found 2026-10-28 while pricing the MC tier demotion. This is the largest
open finding on the board and it reframes the Sharp's non-MLB problem.

Graded `game_read` receipts, pooled:

```
tier        n      hit%    95% CI          units
PRIME       24    58.3%  [38.8, 75.5]     -0.50u
STRONG     208    51.4%  [44.7, 58.1]    -13.52u
LEAN       200    49.0%  [42.2, 55.9]    -16.95u
COVERAGE   277    61.4%  [55.5, 66.9]    +22.71u
```

**The lowest tier is the only profitable one.** STRONG and LEAN — the two
tiers the curated surfaces select from — both lose, and together they cost
30.47 units.

And it is not one sport's mix. COVERAGE is top in every sport with enough
volume to judge:

```
sport   STRONG                LEAN                  COVERAGE
NCAAF   47.6% n=126 -16.69u   50.0% n=150 -8.61u    63.6% n= 44 +4.34u
NHL     56.7% n= 60  +0.67u   39.1% n= 23 -7.45u    61.8% n=144 +13.35u
NFL     --                    50.0% n= 24 -1.24u    57.1% n= 42 +1.75u
NBA     --                    --                    61.7% n= 47 +3.27u
```

Four independent sport populations, same direction.

### Why this explains the Sharp

The Sharp selects high-tier picks. NHL `rl` on the Sharp is 7-13 (35.0%,
-4.93u) and **all twenty were tagged STRONG**. The surface is drawing from
the two buckets that lose.

It also explains R1 from the other side: `compute_surface_records` excludes
COVERAGE, and the excluded group is the better half (+20.09u). We are
excluding our best picks from the record and selecting our worst onto cards.

### The limitation, stated plainly

**No split-half is possible on this field.** `tier` was hardcoded `None` on
game_read receipts until B179 (all 327 graded spread receipts carried no
tier), so every tier-bearing row sits in one time window — the "1st half" is
n=0 for all four tiers. The cross-sport replication is what carries this
instead of a time split, and that is weaker evidence than both together
would be.

MLB shows nothing here (756 receipts, no tier bucket reaching n=20), so this
is a non-MLB finding.

### Plan

1. **Do not act on it as a selection rule yet.** "Publish COVERAGE instead
   of STRONG" is exactly the kind of inversion this repo has been burned by
   (SP+ K=0.85, the retracted NFL prop edge, classes_boost). It needs a
   forward sample.
2. **Start the forward sample now.** Tier is already stamped on every
   receipt, so the measurement runs itself — re-measure in two weeks on
   picks made after 2026-10-28 only, which also excludes the signal-weight
   corrections shipped today.
3. **Meanwhile, stop trusting tier for stake sizing.** `ensemble_scorer`
   already carries this warning in its own conviction comment: "conviction
   still does not rank pick quality and must not be trusted for stake sizing
   until `base` has its own study." The same is now true of tier, and
   `TIER_UNITS = {'PRIME': 2.0, 'STRONG': 1.5, 'LEAN': 1.0, 'COVERAGE': 0.0}`
   in `compute_surface_records.py` is staking in exact inverse proportion to
   measured outcome.
4. ~~Check whether the COVERAGE bucket is mostly MC-dissent picks.~~
   **DONE 2026-10-28, ruled out.** Only 15 of 277 graded COVERAGE receipts
   (5.4%) sit on an MC-dissent game, and COVERAGE with NO dissent is
   **61.5% [55.4, 67.1] +20.82u on n=262** — indistinguishable from the
   bucket as a whole (61.4%, +22.71u). The two findings are independent and
   R18 stands on its own evidence.

### Why the MC tier demotion stays, now for a measured reason

This morning I kept the MC dissent tier demotion and said it "lowers
exposure" — a judgement, not a measurement, and Andy was right to push on
it. The measurement now exists: the demotion moves picks STRONG->COVERAGE
(9), STRONG->LEAN (8), LEAN->COVERAGE (6), and COVERAGE is the
best-performing bucket. The demoted picks went 40-31 (56.3%, +5.43u).

So the demotion lands picks in the bucket that wins. It stays — but note
that is a coincidence of two separate defects, not a working gate, and it
dissolves the moment R18 is resolved.

---

## R19 — CLOSED 2026-10-28. The bridge existed; the pricing path ignored it

Found while measuring R4: of 59 unpriced NFL receipts carrying a `game_id`,
**0 joined** `nfl_game_results`.

### Two wrong turns on the way, both worth recording

**First framing was wrong.** I wrote this up as "NFL receipts cannot join
NFL game data". They join `nfl_game_context` fine — that table is keyed on
the same hash the receipts carry. The split is **context vs results**:

```
nfl_game_context / NFL receipts   7d664fbcd39350e559d83c0068ba7169
nfl_game_results                  20270110_TB_NO
```

**Second probe was a wiring error.** I then queried
`nfl_game_results.context_game_id`, got `42703 column does not exist`, and
the script carried on and printed "0 join via game_id" for 201 NCAAF rows
that do in fact join. The read had failed, so every number in that table
was meaningless — `feedback_zero_rows_is_a_wiring_error` and
`feedback_select_star_before_concluding_absent` in one go. The column name
came from `bridge_football_game_ids.py`'s **stale docstring**; migration
20260921d creates a TABLE, not a column, and deliberately so (a game
accumulates more than one historical id, so a single column is many-to-one
the wrong way round).

### The actual state

`football_game_id_alias` exists, is applied, and is populated:

```
rows 984    NFL 329   NCAAF 655      by source: context 851, line_history 133
```

And it resolves the gap completely:

```
sport   unpriced w/ gid   direct join   VIA ALIAS   of those with a closing ML
NFL            59              0            59               59
NCAAF         201            170           180              153
```

So this was never a missing bridge. The bridge was built on 09-21 and my
`_close_price` fallback simply did not consult it — the same class of
mistake as R4 itself, one layer down.

**Fixed:** `_close_price` now resolves `game_id` through
`football_game_id_alias` when a direct lookup misses.

**Correction to my own first write-up of this.** I recorded it as "0 of 59
becomes 59 of 59". That conflated two different things. The alias resolves
the JOIN for all 59, which is what was measured — but only the moneyline
rows can then be PRICED, because NFL results store no spread, prop or POTD
price column. Of the 59, the market split is rl 24, prop 18, ml 10, potd 4,
total 2. Verified delta after applying: **NFL ml unpriced 24 -> 7 (17
priced)** and NCAAF ml **31 -> 3 (28 priced)**. The bridge was worth wiring;
it was worth 17 NFL prices, not 59.

**One genuine risk this leaves:** an empty join does not error. NFL receipts
missed pricing for weeks with nothing failing. The bridge's own migration
notes the same pattern cost the football money-flow gate its entire
validation (NFL 0/51 flags graded). Worth a standing check that counts
join-misses per sport rather than trusting that a join found rows — filed as
a follow-up, not claimed as done.

## REGISTER STATUS — end of 2026-10-28

Closed today: **R5, R8, R10, R12, R17, R19**, and **R4 partially** (563 prices
recovered and applied; the unrecoverable remainder is enumerated with
reasons rather than carried as an open promise).

Shipped as a measuring shadow rather than a behaviour change: **R2**.

**Time-gated by design — cannot be closed today, and saying otherwise would
be false:**
* **R6** — NCAAF conviction needs ~2 more weeks of graded picks.
* **R11** — MC dissent re-measure at n>=60. The demotion itself was already
  removed today, so the exposure question is settled; only the forward
  measurement remains.
* **R13** — `prop_playbook_decisions` baseline is clean from 2026-10-28, so
  the first honest denominator is ~2026-11-07.
* **R18** — tier/`game_read` needs a forward sample on picks made after
  2026-10-28. Deliberately NOT acted on: "publish COVERAGE instead of
  STRONG" is exactly the inversion this repo has been burned by.

**Blocked on a product decision from Andy, not on work:**
* **R1** — which denominator is the real one (`surface_records` excludes
  COVERAGE/conv-0; receipts counts them; the exclusion drops 84% of NBA and
  3% of MLB). Recommendation on file: count everything that reached a user.
* **R7** — NFL prop volume: no cell clears breakeven and conviction is
  inverted there, so the choice is publish fewer or publish none.

**Open and actionable, not yet done:** R3 (the market-change population is
resolved as "keep the receipt"; what remains is wiring the pre-game check to
`line_history.commence_time`), R9 (measured — two NHL
cohort candidates carried forward, nothing enabled), R15 (the app-side NULL
risk is verified safe; only the "lifetime is ~90 days" labelling remains).

---

# EVENING ADDENDUM — 2026-10-28 · the favourite-bias dive

Andy: *"All NBA reads tonight are just favortie spreads or favorite ML, has
it been like that all NBA season ... why doenst engine pick dawg spreads?
When engine says fav ML how often does Dawg win on spread? Is it like that
for all sports, feel like NFL engine spits ou some +7.5 plays right? ...
Additonally La v LAC in NBA tonight is missing game data."*

## R20 · FIXED · spread picks were priced with the MONEYLINE

Tonight's NBA board, as published:

```
San Antonio Spurs -13.5   shown -650   real spread price -110/-110
Houston Rockets   -8.5    shown -340   real spread price -115/-105
New York Knicks   -6.5    shown -275   real spread price -105/-115
Philadelphia 76ers -7.5   shown -270   real spread price -110/-120
Detroit Pistons   -7.5    shown -295   real spread price -120/-110
Oklahoma City     -5.5    shown -215   real spread price -110/-110
Cleveland         -9.5    shown -110   correct
```

-650 and -340 are *exactly* that game's away moneyline. Breakeven at -650
is 86.7%, so every ROI figure and every juice gate on those picks was
computed against a number no book posts — and a subscriber was shown it.

**Root cause, proven by timestamps.** All 12 reads were priced at
18:37:30 and regenerated at 22:28–22:30, ~4h later. The picks that moved
from ML to spread kept the ML price. `price_picks.py` handles this
correctly already (it re-prices any unstarted game and freezes only after
kickoff — written for this exact failure on 09-24), **but it is not in any
sport pipeline**; it runs only in `nightly_cross_sport.sh`. And the
price-clearing guard added 10-27 lives in `sync_jerry_reads_from_ctx.py`,
which **skips every read a real synthesis generator wrote** — which is all
of them. A guard on one of several writers again.

This was a *known queued item*. `nightly_cross_sport.sh` has said since
10-02: "this is the daily floor, not the ideal ... the right place is also
immediately after each sport's read generation ... Wiring that per-pipeline
is queued." 26 days queued; tonight it was public.

**Done:** re-priced NBA from `line_history` at the pick's own line (13 of
13 written, -650 to -111, -340 to -105); NULLed the 2 NFL rows whose line
no book posts any more (a NULL is visibly absent, a stale number is not);
wired `price_picks.py --sport X --write` immediately after read generation
in **nba / nhl / nfl / ncaaf** pipelines. Impossible prices across all
sports: **8 to 0**.

**Follow-up:** 8 NFL reads sit at lines no book currently posts (HOU +2.5,
IND +1.5, NYG +5.5, SEA -13.5, SF -8.5, BAL -4.5, CIN -5.5, DET -6.5).
That is the 10-19 published-lines finding, still open.

## R21 · FIXED · the NBA line join dropped every Clippers game

LAL @ LAC was the one game tonight with no `close_spread` and no
`close_total` (100 of 116 columns filled vs 111-113 for the rest).

`nba_game_context.enrich_market` matched the odds event with
`home_full in h` and parsed outcomes with `name == home_full`. ESPN says
**"LA Clippers"**; the Odds API says **"Los Angeles Clippers"** — and
"LA Clippers" is **not** a substring of "Los Angeles Clippers", so both
tests missed and a bare `continue` swallowed it. It read as missing data
rather than a failed join.

**Done:** joined on the mascot token, verified unique across all 42 NBA
team strings in `nba_game_results` (0 collisions; Trail Blazers to
blazers, 76ers to 76ers), and any game matching no odds event is now
printed every run. Rebuilt: LAL@LAC now carries spread -1.5, total 224.5,
ML -112/-108. **Tonight: 12 games, 0 missing a spread, 0 missing a total.**
The read itself was generated before the line existed, so its blank line
and price were filled from the market (Over 224.5 at -110) — side
untouched.

## R22 · MEASURED · the favourite bias is real, and sport-specific

Dog share of our own spread picks, `call_line > 0` (full season):

```
sport     n    FAV   DOG    dog%   biggest dog   common dog lines
NFL      94     54    40   42.6%        +13.5    +2.5 +3.5 +1.5 +3.0
NCAAF   401    266   135   33.7%        +46.5    +14.5 +2.5 +9.5
NBA      36     31     5   13.9%         +5.5    +1.5 +3.5
NHL      41     38     3    7.3%         +1.5    (puckline only)
```

Moneylines: **NFL has taken a plus-money ML 0 times in 24 priced picks.**
NBA 3 of 23, NHL 18 of 146.

So Andy is right twice: NBA/NHL are favourite-only in practice (tonight 11
of 12 NBA reads were favourites, 0 dogs), and NFL *does* produce +7.5-type
plays.

**The mechanism, measured.** Our projected margin vs the market's:

```
sport    n    mean|proj|  mean|close|  proj MORE extreme   mean diff
NBA     77         6.92         5.92              61.0%       +1.01
NCAAF  517        10.53        11.97              45.5%       -1.44
NFL    314         2.80         4.44              25.5%       -1.64
NHL    208         0.76         1.49              12.5%       -0.73
```

NBA projects favourites ~1 point **bigger** than the market, so "largest
edge" lands on the favourite by construction. NFL projects **smaller**,
which is why NFL gives dogs. **NHL's favourite bias is NOT explained by
this** (its projection is the least extreme of all four) — cause unknown,
open.

**And the projection loses to the close in every sport**, each measured in
its own sign convention:

```
sport    n     MAE close   MAE projection   MAE constant 0
NBA     63        10.786           12.595           13.159
NFL    105         8.576            9.800           10.133
NCAAF  447        11.254           13.770           16.879
```

Correction to my own first pass: I reported NCAAF projection MAE as 23.595
and "worse than a constant". That was the **sign**, not the model —
NCAAF's `projected_spread` is in margin convention while its
`close_spread` is in betting convention. In its own convention it is
13.770 and it *does* beat a constant. `ncaaf_game_context` already handles
this deliberately (`edge = abs(proj + close)`, fixed 09-16 from Andy's
MIA@WF audit), and NFL correctly subtracts because both its columns are
nflverse convention. **No sign bug — the handling is correct. My
measurement re-derived it.**

## R23 · MEASURED · when we take the favourite, what the dog does

```
sport  market    n   fav ML won   dog covered   95% CI
MLB    ml      275        59.6%         56.7%   [50.8, 62.5]
NCAAF  ml       92        64.1%         48.9%   [38.9, 59.0]
NCAAF  rl      220        79.5%         49.1%   [42.6, 55.7]
NHL    ml      117        60.7%         66.7%   [57.7, 74.6]
NFL    rl       32        50.0%         75.0%   [57.9, 86.7]
NFL    ml       29        82.8%         27.6%   n<30, under gate
NBA    rl       24        83.3%         45.8%   n<30, under gate
NBA    ml       12        58.3%         41.7%   n<30, under gate
```

**NHL looked like the big find and it is not.** Priced at the dog
puckline's *actual* cost: 66.0% on n=106, **mean breakeven 66.6%**, median
price -205, **ROI -0.14%**. Flat. The market prices it exactly. Same trap
as this morning's NHL props — a rate that clears 52.4% and loses at its
own price.

**NFL favourite spreads are the real finding.** Dog covered **24 of 32 =
75.0%**, and split-half it is **75.0% / 75.0%** on 16 each. At the
conventional -110 (NFL results store no spread price column — an
assumption, stated) that is **+43.18% ROI**. Consistent with the known
"engine loses to a one-word rule" and already partly actioned by B209
(NFL spreads refused on both curated surfaces). n=32 is the limit.

## R24 · FIXED · the NBA prop discriminator was never scheduled

`nba_prop_gate.py` (built 10-26, the quintile gate with a 37-point spread
on overs) was run by hand once and never wired. The board decayed straight
back to one flat tier:

```
10-25  signals on 1,006 of 1,110 rows   tier LEAN/SKIP/COVERAGE
10-26  signals on   317 of 1,650 rows
10-27  signals on     0 of   642 rows   tier COVERAGE on ALL
10-28  signals on     0 of 1,945 rows   tier COVERAGE on ALL
```

Cause: `nba_generate_props.py:209` upserts tier COVERAGE / conviction 0 /
signals {} on every run, overwriting anything applied out of band. So
in-run ordering is the fix. Wired **after** the generator. Publishes
nothing — SKIP and LEAN only, and publishing needs PRIME plus a feature
flag that is still FALSE.

## R25 · FIXED · the Dawg receipt dropped a price that now exists

`daily_dawg` gained `price_american` in today's own multi-sport rebuild,
but `public_receipt.dawg_rows` still carried the 10-06 comment "daily_dawg
has no price column at all" and set no `pick_odds`. Tonight: MLB +135, NHL
+117 on the source rows, both receipts NULL.

Fixed in **both** writers, because the receipt upsert is
`resolution=ignore-duplicates` — the builder cannot repair a receipt that
already exists, and the backfill cannot repair one never written. 2 of 2
written, verified by read-back. `market` stays `dotd` (the R3 decision:
the receipt's market is the denominator its record is computed against);
the source's `ml` is recorded in `audit.source_market` instead.

## Still open from the status sweep

* **NHL props**: conviction works (11 distinct, max 97, 39 rows >=70) but
  `signals` holds exactly one key, `two_sided_price`. No evidence trail,
  against the engine-selection standard. Tier COVERAGE on 100% is
  *correct* (R5: -6.93% ROI at real prices) — the gap is the audit trail.
* **NFL props**: plumbing complete (73 distinct conviction, real tier
  spread, 10 signal keys) and **819 receipts in 7 days**, our highest
  volume surface, on a market where no cell clears breakeven (R7). The
  volume is the exposure.
* **Signal firing**: 4 of 27 `isinstance`-gated prop signals have fired
  since 10-25. The other 23 are mostly MLB batter signals on a 2-team
  World Series board and NFL signals with 45 playbook rows — i.e. low
  volume, NOT proven dead. Needs the real test: per signal, count rows
  that *qualified* vs rows that *fired*. A column check passes them all.
* **NBA projection coverage**: `projection` / `proj_vs_line_edge` on 346 of
  1,945 rows (18%). The discriminator feeds under a fifth of the board.
* **NHL favourite bias**: 92.7% of NHL spread picks and 87.7% of its
  moneylines are favourites, and the projection mechanism does NOT explain
  it. Cause unidentified.

---

# R26 — THE SIDE BIAS: measured, and THREE of my own hypotheses killed

Andy, 2026-10-28: *"NBA picking favorite only is unsat, infact most of what
you said was unsat. NBA engine needs serious wokr in elimnatiting bias, we
need to eliminate bias rigth now across eveythign, am i clear? NHL as well
tge engine should be predictive in nature and be basing seleciton on all the
data we have discussed."*

## The tilt, confirmed

Favourite share of our own picks, full season: NBA spreads 86%, NBA ml 85%,
NHL spreads 93%, NHL ml 88%. NFL has taken a plus-money moneyline **0 times
in 24 priced picks**. Tonight NBA was 11 of 12 favourites.

## IS IT EARNED? `audit_side_bias_all_sports.py` (new, writes nothing)

Every pick priced at the closing price of the side we took, against the
one-word rules on the SAME games. Split-half underneath.

```
sport  market     n   fav%    engine   control       gap  holds both halves?
MLB    ml       342    80%    +0.24%    -2.55%    +2.79pp  NO — flips (-12.67 / +9.09)
NCAAF  ml       111    83%    -5.19%    +2.26%    -7.45pp  yes (-22.56 / -2.66)
NHL    ml       137    85%    -0.03%    +1.42%    -1.46pp  NO — flips (-6.70 / +3.71)
NFL    spread    65    48%   -23.64%   +23.36%   -46.99pp  YES (-59.66 / -34.71)
NCAAF  spread   326    67%    -8.64%    +1.90%   -10.54pp  YES (-12.88 / -15.23)
NHL    spread    53    81%   -13.55%   +11.66%   -25.21pp  NO — flips
NBA    ml        18 / NBA spread 29 / NFL ml 29 / MLB spread 18 — all n<30
```

**Robust: NFL spread and NCAAF spread.** The engine is anti-predictive
against a one-word rule in both halves. NCAAF ml is negative in both halves.
NHL ml, NHL spread and even MLB ml FLIP sign between halves — not callable.

So the NBA/NHL favourite-lock is a proven DESIGN defect (86-93% one-sided)
whose COST is not yet measurable. That matters: it rules out fixing it by
inverting toward dogs, which would be an unvalidated flip. And
`audit_home_away_signal_bias.py` (10-10, Iowa @ Washington) already measured
that forcing more road picks makes NCAAF *worse*.

## THREE HYPOTHESES OF MINE, FALSIFIED BY MEASUREMENT

**1. "NBA picks rest on ONE chip, and it is an Elo favourite proxy." WRONG.**
The stored trail shows mean 1.19 chips on NBA with `nba_elo_home_ml_strong`
24 of the firings — but that trail is lr_v1 DAMAGE, not the engine.
`project_lr_v1_override_erases_attribution_1027`: lr_v1 rewrote
`primary_play` on 457 picks and destroyed `_ensemble_sources`. Re-run fresh,
Detroit's ML carries FIVE chips:

```
home_ml_hot_at_home      team_form      n=4    +0.28
external:dimers          external_pick  n=40   +0.20
external:oddscrowd       external_pick  n=35   +0.19
nba_elo_home_ml_strong   model          n=0    +0.18
h2h_home_dominant        h2h            n=0    +0.13
```

I built a price-proxy PASS gate on the strength of that wrong reading. Kept
as a backstop — it is correct behaviour if a pick ever rests only on proxies
— but stated plainly: **it fires 0 times on a fresh board.** It is a guard,
not the fix.

**2. "The signal library is structurally home/favourite-biased." WRONG.**
home-capable : away-capable is 1.14 MLB, 1.12 NFL, 1.07 NCAAF, 1.11 NBA,
1.08 NHL. The `__fade` signals are balanced too (NBA 1 HOME / 1 AWAY, NHL
2/1, NCAAF 2/2). The library CAN name a dog.

**3. "The unmeasured-signal floor is the bias engine." WRONG — and this one
I measured before shipping it.** `edge_weight` gives an unmeasured signal a
flat 0.20 while a measured one 1pp over breakeven earns 0.124 and a measured
LOSER earns 0.0 — so being unmeasured beats being measured-mediocre, which
is `feedback_unmeasured_signal_must_not_outweigh_measured` still live in the
code. It is real, and it is NOT what drives the tilt: re-scored at floors
0.20 / 0.12 / 0.06 / 0.02, NBA stays at 11 favourites (91.7% -> 100%) and
NHL at 100%. Made env-configurable and documented, **default unchanged**,
because a scoring change affecting every sport must be backtested first.

## WHAT IS ACTUALLY TRUE

The skew is in which conditions FIRE. Our signals describe form and quality
("home dominant at home", "H2H dominant", "away cold on road"), and the
better team is usually the favourite. Measured firing skew: NBA 80%
favourite, NCAAF 77.8%, NFL 70.4%, NHL 64.5% — from a balanced library.

And nothing corrects for it, because almost nothing is measured. Enabled
GAME signals carrying a measured hit rate:

```
MLB    11 of 117
NCAAF   1 of  81
NFL     0 of  81
NBA     0 of  32
NHL     0 of  38
```

NBA and NHL select with **zero measured evidence**. That is exactly
`feedback_engine_selection_standard` — "MLB got good this way; no other
sport ever got the work."

## THE ONE LEVER THAT MOVED IT, and it is R2

Detroit's ML: 4 contributing classes, and `external_pick` alone holds
0.65 of a 1.24 total = **52.4% of the score**, against a `MAX_CLASS_SHARE`
of 0.40 that IS feasible at 4 classes. That is this morning's R2 cap bug,
and the two chips doing it are `external:dimers` and `external:oddscrowd` —
money-flow followers, which follow favourites. **An uncapped external class
is a favourite vote wearing a measured sample's clothes.**

Applying the fixed-point cap (the math shipped as a shadow this morning):

```
NBA   capfix OFF  11 fav / 1 dog   91.7%
NBA   capfix ON   10 fav / 2 dog   83.3%   LA Clippers -1.5 -> Los Angeles Lakers ML
NHL   unchanged — its picks have <=2 contributing classes, so the 0.40 cap
      is arithmetically impossible (R2's 391-of-464 case)
```

Behind `ENSEMBLE_APPLY_CAP_FIXPOINT=1`, **still off by default**: it
re-scores live picks while `tier` is measuring anti-predictive on game_read
in four sports (R18). Turning it on is Andy's call, not a comment's.

## THE HONEST PATH TO AN UNBIASED ENGINE

1. **Measure the signals.** This is the bottleneck and everything else is
   downstream of it. Attribution now covers all 6 sports, but joined
   firings are NBA 55 / NHL 138 total. No reweighting is possible against
   nothing.
2. **Weight by edge over the direction-only control, not raw hit rate.** A
   "home is hot" signal that fires on favourites must beat "always
   favourite". Raw hit rate REWARDS the tilt, because favourites win ~60%.
3. **Cap the external class correctly** (R2 fixed point) — measured above
   as the only lever that moved the board.
4. **Then** revisit the unmeasured floor, with a backtest.

NOT on the list: forcing dog picks. Measured to make NCAAF worse (10-10),
and the NHL/NBA cost signal flips split-half.

## R26 — WHAT WENT LIVE (end of 2026-10-28)

Andy's calls: enable the cap fix for all sports; next effort = build the
signal measurement chain.

**LIVE, each measured on real boards before flipping, each one env var to
revert:**

1. `ENSEMBLE_APPLY_CAP_FIXPOINT=1` — enforce `MAX_CLASS_SHARE` to a true
   fixed point. NBA favourite share **91.7% -> 83.3%**; `LA Clippers -1.5`
   becomes `Los Angeles Lakers ML`. MLB's PRIME moneyline byte-identical,
   NCAAF sides unchanged (one conviction 74->70), NHL unaffected (<=2
   contributing classes, cap arithmetically impossible). No pick lost.
2. `ENSEMBLE_SIDE_BASELINE=1` — a signal must beat a blind bet on its own
   side. Measured on five boards: **zero side changes**, favourite
   convictions down 0-2 points.
3. `_SIDE_BASELINE` measured for all five sports (was NFL/NCAAF only, and
   both of those values were wrong).
4. The direction-only control supplied to the **attribution path** of
   `refit_signal_registry` (it existed only on the primary_play path), and
   `_recommended_weight_for` now clears the harder of price breakeven and
   side baseline — the tier and the weight had been using different bars.
   `nba_elo_home_ml_strong`: **DISCOVERY w=0.3215 -> UNVALIDATED w=0.2687**.
5. `refit_signal_registry` wired into the **NBA and NHL** pipelines. It ran
   only from the MLB workflows, and MLB is in the World Series — when it
   stops, those two sports would never refit again.
6. `nba_prop_gate.py` wired after the generator and applied: 13,013 rows,
   0 failed. NBA props now COVERAGE 8,080 / LEAN 3,513 / SKIP 2,427 with
   signals on 1,811 of tonight's 1,945 (was 0).

**NOT claimed:** the bias is not fixed. NBA and NHL still have 0 of 32 and
0 of 38 enabled game signals with a measured hit rate. Everything above
makes the measurement CORRECT so volume de-biases instead of entrenching;
it does not substitute for the volume. NBA has 7 days of season at ~8
firings per signal, under the n>=10 floor.

**Still open, named:**
* NHL's favourite lock (93% spreads / 88% ml) is NOT explained by the
  projection mechanism — cause unidentified.
* NFL spread **-46.99pp** and NCAAF spread **-10.54pp** vs a one-word rule,
  both halves. Highest-volume football surfaces, strongest evidence, only
  partly actioned (B209).
* 8 NFL reads sit at lines no book currently posts.
* 8 receipts froze an impossible spread price and cannot be repaired
  (`pick_odds` freezes on first write); the guard now refuses them at
  `sanitize()`, which both write paths call.

## R27 — PUBLISHED vs ENGINE, tonight. The flags are not the story

Andy: *"What pkcks would ahve chnagedntonihgt vs what is published ti bnsuers"*

**What tonight's two flag changes would have changed: 1 pick of 19.**

```
Los Angeles Lakers @ LA Clippers   LA Clippers -1.5  ->  Los Angeles Lakers ML
```
Plus 6 conviction trims: NBA DEN 70->67, PHI 67->62; NHL EDM 82->81,
COL 97->93, WAS 84->82, TOR 62->63 (up); NCAAF MTSU 74->68. No other side
moved on any sport.

**But published differs from the engine's current view on 11 of 19, and the
flags are not why.** Three separate causes, all pre-existing:

### 1. lr_v1 authored 8 of 19 published picks, and promoted 5 from COVERAGE

```
MLB    1 of 1     NHL  3 of 4     NBA  3 of 12     NCAAF  1 of 2
```
`audit_note` on five of them reads `LR override · p=0.6x · was COVERAGE/ml`
-- lr_v1 publishing picks the ensemble had rated COVERAGE, i.e. info-only
and not card-eligible. This is `project_lr_v1_override_erases_attribution_1027`,
where lr_v1 measured **42.0% against the ensemble's 57.1% (n=50)** on
judgeable side flips.

Trail erasure is partly repaired: `_ensemble_sources` is wiped to 0 chips on
tonight's NHL lr_v1 picks and on NCAAF 10-31 (15 of 15), but rows written
10-29 onward keep their chips. So 3a7e38aa fixed the trail going forward and
did NOT stop the override.

### 2. Three published picks are the OPPOSITE side of the engine's view

```
MLB  World Series   published Tampa Bay Rays ML (lr_v1, p=0.62)
                    ensemble now: Milwaukee Brewers ML, conv 84
NHL  TOR @ SEA      published Seattle Kraken ML, CONVICTION 0
                    ensemble now: Toronto Maple Leafs, conv 63
NCAAF KENN @ MTSU   published Kennesaw State +3.5
                    ensemble now: Middle Tennessee ML
```

The NHL one is its own defect: conviction **0**, and its own audit note says
the gate refused it -- *"NHL ML confidence gate: home wp 0.523 < 0.56: that
band is 11-18 (37.9%)"*. The engine declined and we published it anyway,
which is exactly what 44fb3ef7 was meant to stop. Still live.

### 3. 11 of 12 NBA picks published tonight are tier COVERAGE

Published as game reads regardless. Their own notes say why the engine has
no opinion:

```
ensemble_scorer v2 · NBA · 1 sources · score=0      x3
NBA LR sees coin flip (p=0.49) — legacy demote      x4
NBA LR ML too juicy (>-300) — coverage · rerouted   x2
LR override · p=0.6x · was COVERAGE/ml              x3
```

Only Detroit carries STRONG, and that is lr_v1-promoted from COVERAGE. So
the honest answer to "what would have changed" on NBA is *very little*,
because the engine barely has an opinion to change -- consistent with 0 of
32 NBA game signals having a measured hit rate.

**Caveat stated plainly:** the fresh recompute is not automatically "right".
The published pick was made earlier, on less complete data, and the pick
lock preserves it deliberately -- that is correct behaviour, not a bug. What
is a bug is lr_v1 overriding a declined pick, and a conviction-0 pick
reaching users.

**Next actions, not yet done:** make lr_v1 MERGE rather than replace (the
10-27 recommendation, still open); and refuse to publish a read whose own
gate declined it.

## R28 — WILL TONIGHT'S ENGINE CHANGES MOVE RESULTS? No. Measured.

Andy: *"Will this chnage things signifcalty, good or bad coin flip?"*

**The cap fix is a COIN FLIP on outcomes.** The test it rests on: picks whose
class-share cap was violated had one class dominating. Did they do worse?

```
pooled   VIOLATED 46.9% [36.4,57.7] -9.63%  vs  HELD 55.8% [48.1,63.1] +2.91%
NCAAF    VIOLATED 51.5% n=66        -2.31%  vs  HELD 51.5% n=130       -2.39%
NFL      VIOLATED 27.3% n=11                vs  HELD 65.5% n=29
```

In the only sport with an adequate sample the gap is **exactly zero**. The
pooled -8.8pp is a sport-mix artifact plus an n=11 NFL cell, and the pooled
CIs overlap anyway. `feedback_tier_mix_reverses_the_sign`. lr_v1-authored
rows excluded (454) because their chip lists are damage, not evidence.

So: it reduces the one-sidedness (NBA 91.7% -> 83.3%, measured on the board)
and it is a real correctness fix, but there is NO evidence it improves win
rate. I should not have called it "the lever". The side baseline is likewise
0 side flips and 0-2 conviction points. **Neither will move the needle.**

**WHAT IS BEST-EVIDENCED: stop lr_v1 replacing the ensemble.** Measured
fresh tonight on `_pre_lr`, where lr_v1 flipped a moneyline side so both
opinions are judgeable against one outcome:

```
sport    n   lr_v1 right   ensemble right      gap
NCAAF   20         35.0%            60.0%   -25.0pp
NHL     19         36.8%            63.2%   -26.3pp
NFL      8         75.0%            12.5%   +62.5pp   <- inverts, n too small
ALL     47         42.6%            53.2%   -10.6pp
```

Two independent sports, same direction, same magnitude, **replicating the
10-27 measurement (42.0% vs 57.1%, n=50) on a different slice**. Each cell
is under n=30 so none is individually callable by our own gate, but
replication across two sports plus the prior n=50 is the strongest evidence
available for any action we could take.

It is also the biggest surface: lr_v1 authored **8 of 19 published picks
tonight** and promoted 5 from COVERAGE. NFL must be excluded from any
restriction — it inverts.

**Ranked by evidence, what else to do:**
1. lr_v1 MERGE not replace, on NCAAF + NHL only (above).
2. NCAAF spreads: engine -10.54pp vs always-HOME, holds both halves. NFL
   spreads -46.99pp already partly refused by B209; NCAAF is not.
3. Publishing discipline — a conviction-0 read whose own gate declined it,
   and 11 of 12 NBA picks published at tier COVERAGE. A trust claim, not a
   performance claim.
4. Measured signals (NBA 0 of 32, NHL 0 of 38). The real fix; needs weeks.

## R29 — ITEMS 2 AND 3: one dissolved, one is not shippable on evidence

Worked down the list Andy approved. Item 1 shipped (see 1ea05257).

### Item 2 — NCAAF spreads: DISSOLVED BY ITEM 1

The -10.54pp gap was measured on ALL NCAAF spread picks. The rerouted
heavy-fav MLs ARE spread picks in that population:

```
ALL spread picks      n=341  ours 50.1%  -4.27%  vs always-HOME +8.05%  -12.32pp
REROUTED (blocked)    n= 49  ours 36.7% -29.87%                         -35.06pp
NATIVE spread picks   n=292  ours 52.4%  +0.03%  vs always-HOME +8.53%   -8.50pp
  native first half   n=146                                            -14.38pp
  native second half  n=146                                             -2.62pp
```

Removing the reroutes takes NCAAF spreads from -4.27% to **breakeven
(+0.03%)**, and the residual gap **fails split-half** (-14.38 -> -2.62).
**Correction: my "holds both halves" claim was measured on the population
that included the reroutes.** No further action justified.

NFL, same test: native picks lose in both halves (-12.50% / -16.00%, n=49)
-- that part holds -- but "always-DOG +23.17%" is one half carrying it
(+3.41% then +29.82%). B209 already refuses NFL spreads on both curated
surfaces; extending it to game_read is a product decision, not an evidence
gap.

### Item 3 — NOT shippable. Conviction-0 picks are not losing

```
jerry_reads conviction 0   228 published, 41 graded  win 56.1%  ROI +6.17%
receipts    conviction 0   143 reached users, 52 graded  win 51.9%
```

Suppressing them would not improve results. The declined-then-published
subsets by gate reason:

```
gate reason        published  graded   win%
coin flip                 88      55  56.4%
too juicy                 75      46  52.2%
confidence gate           26       6  66.7%   n too small
```

**AND THE ROI COLUMN ON THOSE IS UNUSABLE — caught before quoting it.**
NCAAF "too juicy" printed -100.00% ROI next to a 50.0% win rate, which is
arithmetically impossible. Cause: only **5 of 20** rows carry a price, all
5 lost, so the ROI is computed on 5 rows while the win rate is on 20.

### THE REAL BLOCKER, surfaced by items 2 and 3

**We cannot evaluate these selection decisions because most rows have no
price.** 1,431 graded receipts are still unpriced (down from 1,949 today).
Every suppression question -- items 2, 3 and the R7/R1 decisions -- needs
ROI, and ROI needs a price on each row. Win rate alone cannot settle them:
"coin flip" picks hit 56.4% and still plausibly lose money on juice.

So the honest next priority is NOT another selection change. It is finishing
the price backfill, which is mechanical and already half done. Then items
2 and 3 become answerable instead of arguable.

## R30 — THE PRICE BACKFILL IS AT ITS CEILING. Historical ROI is not recoverable

Andy: *"LEts do it now"* — finish the price backfill so items 2/3/4 become
answerable.

**Result: exactly ONE more row was recoverable.** Not 1,400. The backfill's
own dry run, with every source it knows, enumerates why each remaining row
stays NULL:

```
321  line_history has no priced capture for this game/market/side (pre-10-14)
102  no price source exists for that surface/market at all
 83  the receipt's own pick_side / pick_line is NULL -- and those columns are
     FULLY FROZEN by migration 20260918b, so they can never be filled
 66  POTD row never recorded a price
 59  results row has no closing ML
 54  source row has no price
 22  dawg row has no price (daily_dawg.price_american only added 10-28)
 30  prop row not found at that line
```

**Why it cannot be pushed further — the sources never captured it:**

```
mlb_pipeline_props, share of rows carrying a book price, by month
  2026-04  0%    2026-07  70%    2026-10  100%
  2026-05  0%    2026-08  93%
  2026-06 66%    2026-09 100%
```

Verified on a specific row: "Spencer Arrighetti outs_under 17.5" 2026-08-27
EXISTS in `mlb_pipeline_props` with `book_over_odds` and `book_under_odds`
both NULL. The identity match works; there is simply no price to copy.

Same for the other buckets: MLB/NFL/NCAAF have NO spread or total price
column anywhere (only NBA context and NHL context+results do), and 39 of 56
unpriced NHL rows sit on a results row with no closing ML stored.

### THE CONSEQUENCE, stated plainly

**Historical ROI cannot be computed, and no amount of work will change
that.** Items 2 and 3, and the R1/R7 decisions, cannot be settled on
pre-10-14 data. This is a hard limit, not a backlog item. Every ROI figure
quoted on a pre-October subset is computed on whatever fraction of rows
happened to be priced -- which is how NCAAF "too juicy" printed -100.00% ROI
from 5 of 20 rows (R29).

### WHAT WE DO CONTROL: forward coverage is 96.9%

```
receipts 2026-10-14 .. 10-28:  2,142 written, 2,075 priced = 96.9%
the 67 misses:  POTD 41  ·  NHL game_read rl 13  ·  other 13
```

POTD is the dominant forward gap and it is getting WORSE, not better:

```
daily_best_bet_history odds coverage   2026-08 82%   2026-09 73%   2026-10 32%
```

Three recent graded POTD picks carry no price at all: Milwaukee Brewers ML
(Win, 10-23), Logan Henderson Over 14.5 Outs (Loss, 10-24), Over 7.0
(Win, 10-26). POTD is a headline surface whose record cannot be ROI'd.

**Fixed tonight (e6fe5b0f):** `_potd_odds`, written earlier the same day,
selected `price_american,call_market` from jerry_reads and then ignored
`call_market`. A prop POTD would have taken the game's moneyline price --
tonight that is **+136 against the prop's real -105**, so a win would have
been booked at 1.36u instead of 0.95u. The fallback now refuses a market
mismatch, verified four ways on tonight's game.

### THE PRIORITY THIS CHANGES

Stop trying to reconstruct the past. The honest plan is:
1. Hold forward coverage at ~100%. POTD is the one real hole left; the
   market-match fix is in, and it needs a REAL POTD pick to verify in
   production (10-27 and 10-28 were both "No Play", correctly unpriced).
2. Measure items 2, 3 and R1/R7 on picks from **2026-10-14 forward only**,
   and say so whenever a number is quoted.
3. Accept that the first honest ROI window for those decisions is weeks
   away, not tonight.

## R31 — SMOKE TEST, and WHERE TONIGHT'S CHANGES ACTUALLY BITE

33 checks across every path changed on 2026-10-28, all passing: imports,
both live flags, the full defensive-gate chain on all five sports, the shared
`sanitize()` guard, `dawg_rows`, the refit's two control paths, the POTD
price resolver, and the NBA mascot join.

### Correcting my own commit message on 28783a34

Two of the three refit changes are **inert on current data**, and I should
say so rather than leave the commit standing:

* `_recommended_weight_for`'s new baseline bar **never binds.** It takes
  `max(per-market breakeven, side baseline)`, and the per-market breakeven
  already exceeds every baseline: ml 0.5833 against a max baseline of 0.576
  (NCAAF home), rl 0.5238 against a max of 0.516 (MLB away). Correct, but no
  effect.
* The tier relabel has **no effect on weight.** `edge_weight` returns 0.6217
  for VALIDATED, DISCOVERY and UNVALIDATED alike; only ANTI_VALIDATED zeroes
  it. So demoting `nba_elo_home_ml_strong` DISCOVERY -> UNVALIDATED relabels
  it without reducing its influence, and the 09-03 credibility gate still
  passes it on `n=48 >= 15`.

What DOES bite is the third change, the runtime baseline, and it is
substantial. `ensemble_scorer.BREAKEVEN` is a single 0.524, so a home
baseline above it binds:

```
sport  side      baseline   weight no-base -> with-base   delta
NCAAF  HOME_ML      0.576        0.6398 -> 0.2937       -0.346   (-54%)
NFL    HOME_ML      0.563        0.6398 -> 0.4100       -0.230
NBA    HOME_ML      0.550        0.6398 -> 0.5036       -0.136
NHL    HOME_ML      0.542        0.6398 -> 0.5519       -0.088
MLB    HOME_ML      0.535        0.6398 -> 0.5893       -0.051
every  AWAY_ML   0.424-0.465     0.6398 -> 0.6398       +0.000
```

**Home-moneyline signal weight is cut by up to 54%; away signals are
untouched**, because away baselines sit below the 0.524 breakeven. That is
the asymmetric discount the favourite-lock needed.

It moved convictions only 0-2 points tonight because NBA/NHL signals carry
no measured hit rate, so they take `edge_weight`'s floor path where the bar
is irrelevant. **The mechanism is correctly wired and delayed-action:** as
signals earn hit rates through the now-per-sport refit, the baseline
discounts the home/favourite-pointing ones automatically, and the refit's
control stops them reaching VALIDATED in the first place.

So the honest ledger for the night:

```
REAL, MEASURED EFFECT
  reroute block (NCAAF+NHL)    NHL stops betting those games; NCAAF -38.08%
                               spread -> -18.00% ML. Split-half both sports.
  spread prices (-650 -> -111) user-facing, 8 impossible prices -> 0
  Clippers join                12 of 12 NBA games now carry a close line
  POTD market guard            a prop would have booked at +136 vs -105
COIN FLIP ON OUTCOMES
  cap fixpoint                 NBA 91.7% -> 83.3% favourite, but the
                               cap-violation test is 51.5% vs 51.5% in NCAAF
DELAYED ACTION, CORRECTLY WIRED
  side baseline                -54% on NCAAF home-ML signal weight, muted
                               until signals are measured
  per-sport refit + control    first weights accrue over the coming weeks
INERT (correct, no effect)
  refit weight bar, tier relabel, proxy-only PASS gate, unmeasured floor
```

## R32 — ITEMS 1, 2, 3 worked in order

### Item 1 · NHL favourite lock — EXPLAINED, and one defect fixed

It was logged "cause unidentified". The chain, measured end to end:

**The triple count (fixed).** "The away team is on a back-to-back" and "the
home team has 3+ days rest while its opponent has 0" are the same comparison
from both ends, and NHL carries THREE signals for it across two classes, so
neither the family table nor the 10-02 mirror-norm collapsed them:

```
nhl_away_b2b_fade         situational  HOME_ML  +0.32
away_b2b_penalty          model        HOME_ML  +0.11
home_long_rest_advantage  model        HOME_ML  +0.08
```

Over 116 stored NHL trails, **12 picks carry 2+ of them and on those they
average 70.5% of the entire score**, with FOUR picks where they are 100% of
it. Every instance is the away team tired, so every instance votes HOME.
Grouped into a `rest_b2b` family. Effect tonight: Colorado **PRIME 93 /
score 2.03 -> STRONG 88 / 1.49** (a stake-band change); Washington
0.94 -> 0.92. NFL duplicates it too (`nfl_away_rest_edge_2plus` +
`nfl_rest_advantage_away`).

**But that is not the whole cause, and no TOP pick flipped.** The engine DOES
produce the dog — on every measurable game the RL candidate IS the dog
puckline and WINS its own market (PHI +1.5, NJ +1.5, CGY +1.5, SEA +1.5).
TOP compares scores ACROSS markets, and the evidence is allocated unequally:

```
NHL, 5 dates, 34 games:   ML 73 chips (2.15/game)   RL 34 (1.00)   = 2.15x
```

Rest, goalie, Elo and money-flow signals are written as `*_ML` votes; only
team-form/ATS are written as `*_RL`. The ML chips point HOME/favourite, the
RL chips point AWAY/dog, and score scales with chip count. **So the
favourite moneyline beats the dog puckline essentially always — that is the
93% lock.** Fixing it is a design decision about comparing markets with
unequal evidence. Recorded, not shipped.

### Item 2 · BLOCKED on a migration that was never applied

`reconcile_stale_side_receipts.py --apply` failed on all 47 rows:

```
23505  Key (sport, surface, game_date, source_id)=(NCAAF, game_read,
       2026-10-17, 7743) already exists
voided 0, replacements written 0, failed 47
LIVE receipts still on a stale side: 122 (was 179)
```

All 47 are already VOID, so with 20261025a's partial index the insert
succeeds. It failed, so the full constraint is still live and **20261025a was
written on 10-25 and never applied** — there is no `_apply_` note for it
while every comparable migration has one. Nothing was lost: the script
inserts before it voids, so `voided 0` means it stopped cleanly.

Apply note written. It unblocks 47 replacements, with **133 of 180
candidates deliberately left alone**: 64 market-changed (the R3 decision),
34 MLB with no start-time column, 25 where the read changed AFTER kickoff so
the receipt stands, 10 ungradeable. The repair makes the record WORSE —
47 VOID at +0.00u become 24 LOSS / 23 WIN at **-2.52u** — which is the point;
a repair that improved it would be the red flag.

### Item 3 · NBA projections 17.8% — THREE defects, no missing data source

```
pts     328 props  26.2%      steals  288  0.0%
reb     310        29.4%      pra     264  0.0%
threes  287        32.1%      blocks  222  0.0%
ast     246        31.3%
```

1. **Two spellings of one family.** `base` is `prop_type.split('_')[0]`, the
   board says `steals_over` / `blocks_over`, `PROP_TO_PROJ` keyed them
   `stl` / `blk`. **510 of 1,945 props (26.2%) dropped on spelling alone**,
   while proj_stl sat populated on 566 of 1,976 source rows and proj_blk on
   557 — the same ~28.6% as pts/reb/ast.
2. **The combo families are a sum we already hold.** proj_pra is populated
   on 13 of 1,976 rows (0.7%) while the parts are at 568 each, so `pra`
   mapped correctly and produced nothing on 264 props. A combo projection is
   exactly the sum of its parts (E[X+Y+Z] = E[X]+E[Y]+E[Z] whatever the
   correlation), so the derived MEAN is not an approximation — verified
   Anthony Davis 22.0+10.6+3.1 = 35.7 vs a 34.5 line. Stamped in
   `signals._projection_derived_from`; the variance would need the
   covariance, so this derives the projection only.
3. **Both reads capped at 1000.** Projections asked `limit=1000` against
   1,976 rows; props asked no limit, which PostgREST caps at 1000 against
   1,945. It printed "matched 401/1000" as though 1000 were the slate — same
   family as the prop scorer seeing 22% of an NHL board. Paged:
   **matched 401/1000 -> 1802/1945**.

**And a fourth I nearly shipped:** my own derived-value stamp merged into
`prop.get('signals')` while `signals` was not in the select list, so it would
have BLANKED existing signals instead of merging. Caught before apply.

## R33 — ITEM 2 COMPLETE after the migration, and ONE integrity gap it exposed

Andy applied 20261025a. The repair then completed **without my script** —
and that is the informative part.

`reconcile_stale_side_receipts.py --apply` still reported `failed 47`, but
the replacements already existed:

```
NHL 10-26 #10588    VOID Calgary Flames ML (HOME)  +  LOSS Toronto Maple Leafs ML
NCAAF 10-24 #11675  VOID Louisiana -10 (AWAY)      +  WIN  Southern Miss +10
```

Live ids ~3.97M against void ids 1.1-3.6M, i.e. written after the migration.
The partial index let the **normal receipt writer** insert the correct side —
something it had been attempting and being refused on every run. The
reconciler's "failure" is now a stale complaint about rows that exist.

**Landed state, verified:**

```
game_read receipt keys                      1,829
keys holding void + a replacement              141
   exactly one LIVE beside the void(s)          85   <- the repair
   voids with no live replacement                56
live replacements graded     46 WIN / 37 LOSS / 2 pending
   by sport   NCAAF 37 · NHL 39 · NFL 8 · NBA 1
migration VERIFY: keys with >1 LIVE receipt      0   <- index correct
```

### THE GAP THE MIGRATION EXPOSED

My reconciler guards on "the read was finalised BEFORE the game started", so
a side can never be chosen with hindsight. **The normal writer has no such
guard**, and once unblocked it wrote everything, not the guarded subset:

```
83 of 85   read finalised BEFORE kickoff — clean
 2 of 85   read generated AFTER kickoff
    NCAAF 2026-10-24  Indiana -7.5   LOSS   read 16:05:00  start 16:00:00
    NCAAF 2026-10-24  Rice +8.5      WIN    read 16:03:18  start 16:00:00
```

Both within 5 minutes of kickoff and they cancel (1 W, 1 L), so the record
impact is ~0 — but the principle is breached: those two sides were on record
after the games began. The guard belongs in the writer, not only in the
one-off repair (feedback_guard_belongs_at_the_chokepoint, again).

**Open:** move the kickoff check into `backfill_public_receipts` so a receipt
can never be written for a read finalised after the game started. Until then
the exposure is 2 rows and bounded by how late a read can regenerate.

---

## R34 — WHY NBA AND NHL PROPS HAVE NEVER SURFACED (2026-10-29)

Andy has asked this for over a week. The answer is not plumbing, and it is
not one gate — it is three, stacked, and the third is the real one.

```
1. prop_ensemble_scorer writes ONLY to prop_playbook_decisions   ("shadow mode")
2. promote_playbook_conviction promotes PRIME by default, and
   v_nhl/nba_props_publishable require PRIME or STRONG
3. feature_flags(NHL|NBA, 'pipeline_props') = FALSE
```

Measured today:

| | playbook decisions | live prop tiers | publishable view |
|---|---|---|---|
| NHL | 1,669 → 566 LEAN, 673 BACK | 2,124 rows, **100% COVERAGE**, conv 0 | **0** |
| NBA | 517 → **517 PASS** | 517 rows, 119 LEAN, conv 0 | **0** |
| NFL | 74 → 2 LEAN | — | 499 total, 12 today |

Gate 3 was turned off deliberately on 2026-10-21 and is the binding one.
Flipping it needs **no app build**.

### Should they be flipped on? No. Re-measured, and the answer is the same.

The 10-21 decision was reached with a broken price (see R35), so it was
re-run bet-side corrected and filtered to the -300..+150 band:

```
                   actionable (rec BACK/LEAN), in band
  NHL   n=197   50.3%  vs BE 51.4%   -1.17pp   ROI  -1.09%   split-half -4.91 / +2.52  FAILS
  NBA   n=247   50.6%  vs BE 51.4%   -0.79pp   ROI  -0.16%   every cell negative
  MLB   n=2328  55.3%  vs BE 53.5%   +1.78pp   ROI  +4.03%   split-half +1.52 / +2.04  HOLDS
```

MLB is the only prop surface that clears, and it holds in both halves.
NBA additionally has **nothing to publish even with the flag on** — all 14
measured NBA prop signals are UNVALIDATED or ANTI_VALIDATED, every weight
is ~0, and the scorer PASSed all 517 props today. That is modelling work.

Both flag notes in the DB were corrected on 10-29; NBA's previously claimed
"ZERO graded prop rows" when it has 5,163.

**Status**: ANSWERED. Flags stay OFF on evidence, not on neglect.
**VERIFY**: `python mlb_pipeline/refit_signal_registry.py --sport NBA --dry-run`
(every NBA prop signal, its pick control and its tier), and
`select sport, feature, enabled, note from feature_flags where feature='pipeline_props'`.

---

## R35 — THE PROP SIGNAL PATH GRADED EVERY SIGNAL AGAINST A PICK WE USUALLY NEVER MADE

`collect_prop_firings` in `refit_signal_registry.py`, three defects, each
inverting evidence. Fixed in **e70cffdc**.

1. **`result` grades the prop's LISTED direction.** On a FADE we back the
   opposite, so `result='W'` means our bet LOST. The function already knew
   this (`pb_eff` flipped the side for the baseline) but `won` was read raw.
   NHL 503 of 2,610 graded rows, NBA 818 of 4,540, MLB 2,144 of 25,321.

2. **`correct = (src_side == pb_side) == won` treats PASS as a side.** PASS
   is most of the table — MLB 77.0%, NHL 71.6%, NBA 65.1% — and on a PASS
   row no source can equal `pb_side`, so a signal that voted BACK on a prop
   whose listed direction WON was scored WRONG. Three quarters of the
   evidence, inverted. FADE voters came out right by accident, which is why
   the two families looked so different.

3. **The metric was circular.** 93.96% of MLB firings voted the same way as
   their own pick, so the hit rate was mostly that pick's record wearing the
   signal's name: `pitcher_vs_team_owned` read 70.25% against a 69.42%
   signal-blind control.

A signal's record does not depend on what we did with it: it advocates a
side, and either that side won or it did not. Graded that way the pick drops
out of the metric entirely and PASS rows carry their real information.

### Net effect: 57 of 1,046 registry rows moved

Promoted — all twelve hold split-half with the CI floor above their own side
baseline. This is real edge the inversion was destroying:

```
  pitcher_vs_team_owned             71.90% n=121  +22.36pp   75.0 / 68.9
  pitcher_vs_team_recent_baa_high   68.75% n=144  +20.13pp   75.0 / 62.5
  pitcher_vs_team_career_er_high    68.66% n= 67  +20.00pp   72.7 / 64.7
  pitcher_vs_team_recent_hit_hard   65.50% n=458  +15.96pp   71.6 / 59.4
  pitcher_vs_team_tagged_history    62.33% n=300  +13.71pp   64.0 / 60.7
  pitcher_vs_team_dominant_history  62.40% n=516  +11.54pp   64.0 / 60.9
  player_l10_vs_line_extreme        60.83% n=919  +10.57pp   61.9 / 59.8
```

Demoted:

```
  nhl_prop_l10_extreme   67.19% -> 28.25% n=570  VALIDATED w0.89 -> ANTI w0
  pitcher_xera_elite     57.93% -> 50.43% n=347  VALIDATED w0.46 -> UNVALIDATED
```

`nhl_prop_l10_extreme` is the one that mattered: the only NHL prop signal
carrying real weight, and it is **inverted**. On rows where it disagreed
with a pick we made, our bet won 78.9%; where it agreed, 25.2%. A -53.64pp
discrimination that holds in both halves.

**Caveat to carry**: these hit rates clear a SIDE baseline, not a price.
"65% on n=458" is not a profit claim — the price question is R34's band
table, where MLB `rec=BACK` is +2.91pp / +6.02% ROI.

**Status**: FIXED (e70cffdc). The pick control and the disagreement cell are
now computed and printed every run; `20261029c` adds the columns to store
them and the script probes for them, so no second deploy is needed.
**VERIFY**: `python mlb_pipeline/refit_signal_registry.py --sport MLB --dry-run`
and read the `PICK CONTROL (prop path)` table.

---

## R36 — CLIENT-SIDE SWEEP (2026-10-29) · one real bug, and a class that is clean

**FIXED · The Fade tab never populated on first open** (e70cffdc). Andy:
"i always have to swipe up to refresh page to get picks." The Fade fetch sat
near the END of `fetchSteamFlags`, inside that function's outer `try`, so any
earlier `await` that threw jumped to `catch { setSteamFlags([]) }` and the
Fade lines never ran — empty until a pull-to-refresh re-ran the chain. Even
with nothing throwing it was the last fetch behind a long chain, so the tab
rendered an empty Fade first regardless. Now its own `fetchFade` callback,
called FIRST in the steam effect.

**AUDITED, CLEAN · the silent 1000-row PostgREST cap.** A regex sweep flagged
78 reads with no `.limit()`, which was mostly noise — it was matching
`.upsert()` writes, `{count:'exact', head:true}` counts, and chains whose
`.limit()` sits on the next statement. Every candidate was then measured
against the live row count **with the filters the client actually sends**:

```
  prop_jerry_reads  sport=NFL, 8-day window (what the client sends)     447
  prop_jerry_reads  sport=NFL, NO date filter (not what it sends)     4,666
  external_picks    sport=NFL, +game_id at both call sites          small
  team_recent_games sport=NFL team=GB                                  477
  cleatz_signals    snapshot_date=today                                188
  jerry_reads       game_date>=today                                   174
  v_prop_track_record / _by_type (whole view)                          2 / 8
```

Nothing the client sends today returns over 1000 rows. **Not a bug — but the
margin is thin on `prop_jerry_reads`** (447 of 1000 with NFL alone), so a
`.limit()` belongs there before NBA and NHL props are ever switched on.

**AUDITED, CLEAN · the Hermes `new Date(toLocaleString(...))` reparse.** All
four matches in `app/` are comments warning against reintroducing it.

**FIXED 2026-10-29 (`adecfa8a`) · two of my own tools from the same morning.**
`audit_read_pick_consistency.py` returned non-zero on ANY finding, including
the rules its own comment calls "kept visible but never blocking", so it went
red on NBA x3 / NHL x2 / NFL x2 / NCAAF x1 the same day, every one with 0
BLOCKING - a permanently-red step is a muted step. Blocking codes still exit
2; warnings print and exit 0; `--strict` restores the old behaviour.
`run_step.sh` captured stderr through a process substitution bash never waits
for, so `stderr_tail` was EMPTY on every `step_failed` row it was added to
explain - including those four. Now a FIFO with a real PID, verified capturing
246 bytes with the traceback intact and stdout untouched.

**FIXED · `ExternalPicksPanel` empty state rendered BLACK on a dark card.**
`styles.emptyText` was referenced and never defined, so it came back
`undefined` and the Text took React Native's default colour (#000) on a
`#41586B` card. The one place the panel speaks to a user who has no data was
the one place it was unreadable. Found by grepping tsc for the
undefined-style-key class across `app/` — this was the only instance.
(`feedback_undefined_palette_key_renders_black`.)

**FIXED (preventative) · `.limit(2000)` on the `prop_jerry_reads` client
read**, the only client query measured anywhere near the 1000-row cap.

**Note on tsc as a gate**: `app/` carries **1,841** pre-existing type errors
(mostly `TS7006` implicit-any), so a clean `tsc` is not available as a
pre-build check today. The undefined-style-key class is still greppable out
of that noise with `does not exist on type` and is worth re-running each
build — it is the class that ships invisible text.

**Status**: client sweep COMPLETE for this build.

---

## R37 — THE SIGNAL TOOLTIP SHOWED USERS OUR OWN PICK RECORD (2026-10-29)

`signal_attribution.result` is the **pick's** outcome, stamped onto every
signal row that fired on that pick. `v_signal_records` counted it — and that
view is `GRANT SELECT TO anon, authenticated` and read by the game card
`SignalsRow` tooltip. So every signal displayed our own selection record
instead of its own.

Measured on signals with n>=25 both ways. **11 of 34 inflated:**

```
  sport signal_key                        shown n  shown%   real n   real%      gap
  NCAAF COHORT_NCAAF_HEAVY_HOME_DOG            73   43.8%       70   60.0%   +16.2pp
  NCAAF home_team_ats_hot_season                28   64.3%       28   50.0%   -14.3pp
  NFL   COHORT_NFL_DIV_HOME_COVER               32   46.9%       30   33.3%   -13.5pp
  NCAAF home_ats_cold_at_home__fade             25   52.0%       25   40.0%   -12.0pp
  NCAAF COHORT_NCAAF_HEAVY_HOME_FAV            115   61.7%      110   50.9%   -10.8pp
  NFL   LR_SHADOW                               90   53.3%       82   42.7%   -10.7pp
  NFL   COHORT_NFL_HOME_FAV                     72   48.6%       67   40.3%    -8.3pp
  NFL   OFF_RATING_GAP                          100   51.0%       93   43.0%    -8.0pp
```

The error is **not random**: it penalises a signal for DISAGREEING with the
engine, which is the dissenting/fade voice we most want measured honestly.
Same family as `project_signal_hit_rate_was_our_pick_rate_1028`, which fixed
the refit and the weekly report — and left the view.

**It was about to get worse, not better.** The tooltip's fetch used a bare
`supabase` that threw a swallowed ReferenceError, so these records had never
actually rendered ("signal chips have only ever shown glossary text"). That
was repaired, so the next build would have started showing them.

### Why the fix is a column and not SQL

`signal_outcome.signal_was_right` is the one definition of the rule and it
carries the per-sport close-line sign convention. Reimplementing that in the
view is exactly how `feedback_publishable_view_drift` happens, so instead:

* `20261029d` adds `signal_attribution.signal_was_right` and repoints
  `v_signal_records` at it, counting only non-NULL rows.
* `signal_attribution_grade.py` writes it at grade time.
* `backfill_signal_was_right.py` fills the 4,080 already-graded rows; the
  nightly runs it `--apply --only-null` as a safety net.

Not-countable rows (NEUTRAL subject, cross-axis, push) are NULL and excluded
rather than defaulted. Between the migration and the backfill the tooltip
shows **nothing** rather than something wrong — the correct failure
direction, and the script refuses to run before the migration.

**Status**: **DONE 2026-10-29.** Code `faa60a3f`; `20261029d` applied; backfill
wrote 3,549 of 3,549 and a re-run reports 0 rows would change (idempotent).
Pooled shift 53.1% shown (n=4,042) -> 53.4% real (n=3,549); the pooled number
barely moves, which is the point - the error was per-signal and SIGNED, not a
level shift, so a pooled sanity check would never have caught it. The live
view now matches an independently measured value on **7 of 7** spot-checks:

```
  NCAAF COHORT_NCAAF_HEAVY_HOME_DOG   60.0% n= 70   (was shown 43.8%)
  NCAAF COHORT_NCAAF_HEAVY_HOME_FAV   50.9% n=110   (was shown 61.7%)
  NCAAF home_team_ats_hot_season       50.0% n= 28   (was shown 64.3%)
  NFL   COHORT_NFL_DIV_HOME_COVER      33.3% n= 30   (was shown 46.9%)
  NFL   COHORT_NFL_HOME_FAV            40.3% n= 67   (was shown 48.6%)
  NFL   LR_SHADOW                      42.7% n= 82   (was shown 53.3%)
  NFL   OFF_RATING_GAP                 43.0% n= 93   (was shown 51.0%)
```

**VERIFY**: `python mlb_pipeline/backfill_signal_was_right.py` (dry run; should
report 0 rows would change).

### The measurement layer is now correct on all three paths

With R35 and R37 closed, every path that turns outcomes into a signal record
grades the signal's own advocated side against the actual result:

```
  game path          correct = (src_side == winner)        already sound
  attribution path   signal_was_right(...)                 fixed 10-28
                     kind-rule fallback fires on 11 of 4,080 rows (0.27%)
  prop path          side the signal advocated vs outcome   fixed 10-29 (R35)
  v_signal_records   signal_was_right                       fixed 10-29 (R37)
```

That closes the *measurement* problem. What remains is a **discovery**
problem, which is a different thing and should not be confused for a bug:
most measured signals simply do not have edge. R34 is the clearest case —
every NHL and NBA prop candidate, measured honestly, fails.

---

## R38 — THE BIAS, ROOT-CAUSED; AND REGRESSION, MEASURED (2026-10-29)

Andy: *"picking only favourites is not data driven. regression NEEDS TO BE
ASSESSED!"* Both halves of that, done.

### Why the engine picks chalk — the actual mechanism

Not a one-sided signal library. **The weights reward hit rate, not edge over
price.** `_tier_for` judges a signal against a SIDE baseline, and where none
exists it falls back to a flat `>=55% = VALIDATED`. `side_baseline(NHL,'rl')`
returns `None`. NHL dog pucklines price around -190, **breakeven 65.8%**. So:

```
away_covers_as_dog   65.3% n=98   BE 65.8%   edge -0.54pp   ROI -0.25%
                     -> rated VALIDATED, weight 1.00, the engine's top weight
```

Its hit rate **is** the price. The same mechanism rewards favourite-side ML
signals in any sport where favourites win 60%+. That is the bias, and it is
general, not an NHL quirk.

### Every enabled NHL ML signal vs its own direction-only control

**11 of 12 lose to simply taking the favourite.** The one that decided 6 of
11 picks on 10-29:

```
  nhl_elo_home_ml_strong   68.6% n=70   control "take the favourite" 72.9%
                           ROI +7.6%    control ROI +15.6%     96% chalk
```

All 11 disabled, each with its measurement written to `signal_sources.
description`, reversible via `enabled`. Tonight's published board was NOT
regenerated (games were starting).

**Disabling them alone did not fix it — it RELOCATED the lock.** The board
flipped to 7 of 11 DOGS, driven by `away_covers_as_dog`, the break-even
signal above. So that was disabled too. NHL side picks are mostly no-play
until the tiering fix lands: an honest empty board beats a biased one.

### The fix that matters

`_tier_for` must grade a firing against **the price of the side the signal
took**, not a flat 55%. The prop path already works this way as of today
(R35 uses `market_implied_prob`); the game path needs the same, sourced from
the closing prices already stored on `<sport>_game_results`. One place.

### REGRESSION — assessed, and it is the anti-chalk mechanism

A team whose results lag its underlying process is what the market
underprices. z-scored because the inputs are on different scales (L10
goals/game mean 2.92 sd 0.65 vs xGF/60 mean 2.50 sd 0.44 — a raw subtraction
would be the same-measure error):

```
regression_score = -(z(L10 GF) - z(xGF/60)) + (z(L10 GA) - z(xGA/60))
```

Priced on closing moneylines, leak-free (tendency stamp on/before the game):

```
                                    n    hit     BE     edge      ROI   dogs
  CONTROL always the favourite    195  61.0%  60.4%   +0.58pp   +0.09%    0%
  regression, all games           195  55.4%  53.1%   +2.28pp   +2.82%   43%
  regression, |edge| >= 1.97       70  61.4%  54.9%   +6.55pp  +10.37%   37%
  regression, |edge| >= 2.93       36  72.2%  55.5%  +16.71pp  +32.07%   33%
```

Holds split-half at the seeded threshold: **+8.44pp then +4.66pp**. It beats
the favourite control and **37% of its picks are dogs** where the control is
0%. Two-sided by construction, because it asks who is due to improve rather
than who is better.

Puckline NOT shipped: positive at every threshold (+3.01 to +6.07pp) but
FAILS split-half (+6.08pp then -0.69pp).

Replayed against 301 live rows before seeding: 53 HOME / 40 AWAY fires, 0
eval errors, mutually exclusive, and the replay reproduced the analysis
(n=71, +7.01pp, ROI +11.11%, 37% dogs).

**Status**: `20261029e` written and ready to apply.
**OPEN**: the z constants are fixed numbers over 500 team-games and need a
refresh as the season grows; the honest version precomputes the gap into
`nhl_game_context` as a column. Also open: the same regression test on NBA
(has xG-equivalents?), NFL and NCAAF.

---

## R39 — 86% OF THE ENGINE'S WEIGHTS COME FROM WRITERS WE NEVER FIXED (2026-10-29)

Every correction made to `refit_signal_registry.py` today — the FADE
inversion, the PASS inversion, the pick control, the price-aware bar —
reaches **14% of the rows that carry weight**.

`signal_registry` has **34 distinct `origin` values**. Three of the top four
wrote within an hour of each other tonight:

```
origin                          rows   w>0  VALIDATED  last written
  BACKFILL_2026-10-29            422   419        10   2026-10-29 22:48
  auto_calibration_from_graded   412   180        36   2026-10-29 22:47
  REFIT_SCRIPT                   234   131        32   2026-10-29 23:20
  PROP_AUDIT_2026-10-29           97    86        19   2026-10-29 22:48
  MODEL_PANEL_GRADE_2026-10-29    50    24         5   2026-10-29 18:40
  PROP_BACKFILL_2026-10-29        38    38         0   2026-10-29 22:50
  -------------------------------------------------------------------
  REFIT_SCRIPT share of weighted rows:  131 / 958 = 14%
```

This was found by accident and it explains a lot. A snapshot taken before
tonight's price-aware refit showed values the refit has never produced —
`home_ats_cold_at_home` at 58.4% VALIDATED w=1.00, where the refit computes
41.18% UNVALIDATED w=0; `nhl_prop_l10_extreme` at 73.3% DISCOVERY where the
refit computes 28.25% ANTI_VALIDATED. Those are other writers' numbers,
produced by their own uncorrected arithmetic, on the same column, the same
night. Whichever runs last wins.

This is `feedback_fix_every_writer_to_the_table` at a scale we had not
measured: not two writers, **thirty-four**.

### Why it matters more than any single signal

`tier` is what the ensemble's credibility floor reads to decide whether a
pick may reach a card, and `recommended_weight` is what decides which side
wins a game. Both are being written by scripts that do not know a FADE
inverts the result, that PASS is not a side, or that breakeven on an NHL dog
puckline is 65.8% rather than 52.38%.

### The fix, and it is a design decision not a patch

One of:
1. **Single authority** — `refit_signal_registry` owns `hit_rate`, `tier`,
   `recommended_weight`; every other script writes its own columns or
   nothing. Cleanest, needs an audit of all 34 writers.
2. **Precedence by origin** — the consumer prefers `REFIT_SCRIPT` where it
   exists and falls back otherwise. No writer changes, but the stale rows
   stay visible in the table and will mislead the next reader.
3. **Order of operations** — guarantee the refit runs last. Weakest: it
   leaves the other writers' math wrong and silently depends on cron order.

Recommend (1), staged: start by making the other writers stop touching
`tier` and `recommended_weight`, since those two are what move a pick.

**Status**: OPEN, and it gates the value of R35/R37/R38.
**VERIFY**: `select origin, count(*), count(*) filter (where
recommended_weight > 0) from signal_registry group by origin order by 2 desc;`

---

## R40 — 39 OF 42 MONEYLINE SIGNALS LOSE TO ONE WORD, IN ALL FOUR SPORTS (2026-10-29)

Andy: *"I need to know that every engine is not biased in selection by taking
favorites? NFL looks like alot of favorites even and thats a problem."*

It is every sport, and it is not a tuning problem. Each enabled ml-scope
signal was replayed against real games and graded at closing moneylines
against one control: **take the favourite.**

```
  NHL     11 of 12 LOSE
  NFL      8 of 10 LOSE
  NCAAF   19 of 19 LOSE
  NBA      1 of  1 LOSE
  -----------------------
  TOTAL   39 of 42 LOSE
```

Worst offenders, with the share of firings that point at the chalk:

```
  sport signal_key                       n  fav%     sig     ctl    diff
  NCAAF ncaaf_ret_prod_mismatch_away   118    45   40.7%   82.2%   -41.5
  NCAAF oddscrowd_rl_fade_boost_ncaaf  127    47   48.8%   79.5%   -30.7
  NCAAF away_ml_hot_on_road            111    54   44.1%   72.1%   -27.9
  NCAAF ncaaf_home_underdog_bark        83     1   37.3%   63.9%   -26.5
  NCAAF ncaaf_home_field_baseline      509    70   67.0%   77.8%   -10.8
  NFL   nfl_confluence_home             43    81   51.2%   60.5%    -9.3
  NFL   v3_spread_nfl                   51    92   62.7%   70.6%    -7.8
  NBA   nba_elo_home_ml_strong          43    84   60.5%   67.4%    -7.0
  NHL   nhl_elo_home_ml_strong          70    96   68.6%   72.9%    -4.3
```

Several are chalk by construction and fire constantly:
`ncaaf_sp_plus_edge_home` 100% favourite on 99 fires,
`ncaaf_confluence_home` 93% on 207, `ncaaf_projected_spread` 88% on 338,
`ncaaf_home_field_baseline` on **all 509 games**, NFL `panel_pred_spread`
100%. The libraries are not biased toward favourites; they are *made of*
favourite proxies.

### The nuance that matters

The control is not a money-maker either — NCAAF's favourite control returns
roughly breakeven. So removing these signals does not win money; it stops us
claiming an edge we do not have. **The edge has to come from mispricing, not
from quality descriptions.** A signal that says "this team is good" is a
signal the closing line already contains.

### Regression, re-tested under the right lens, does NOT rescue it

Andy's challenge was correct: testing regression as a standalone picker was
the wrong lens. The right question is whether the gap predicts the margin
**against the spread** — i.e. does it carry information the line lacks:

```
  NHL    n=200  corr +0.0751  CI [-0.0645,+0.2148]
  NCAAF  n=353  corr +0.0816  CI [-0.0232,+0.1863]
  NFL    n=107  corr +0.0018  CI [-0.1904,+0.1940]
  NBA    n= 74  corr +0.1306  CI [-0.1020,+0.3632]
```

All four positive, which is mildly suggestive on its own, but **not one
clears zero**. So the standalone NHL result (+6.55pp on the moneyline) is
most likely reading the moneyline price structure rather than real
information. **20261029e is written but should be HELD, not applied**, until
a forward sample or a clearing residual test supports it.

### What is actually changed, and what is not

```
  CHANGED   NHL: 12 signals disabled (11 ml losers + away_covers_as_dog)
  CHANGED   price-aware bar live in refit_signal_registry (57ad10f7)
            -- but per R39 it reaches only 14% of weighted rows
  NOT DONE  NFL / NCAAF / NBA signals: measured, nothing disabled
  HELD      20261029e (NHL regression) -- do not apply yet
```

Disabling the other 27 would empty the NFL, NCAAF and NBA boards the way
NHL's now mostly is. That is a product call, not a code call.

**Status**: OPEN, and it is the central question of the product.

---

## R41 — WHAT SHIPPED FOR THE 10-31 / 11-01 SLATE (2026-10-29)

Andy: *"we can still fix saturday and sunday nfl ncaaf picks, they cant be
bias like this again this week, it just cant."*

### Two things done, both reversible

**1. Cut 55 signals that lose to the one-word control.** Every enabled NFL
and NCAAF signal was replayed against real games and graded at closing
prices against "take the favourite" (moneyline) and "take the favourite ATS"
(spread). Disabled per market scope so a key that wins on one market and
loses on the other keeps the winning row:

```
             ml-scope        rl-scope
  NFL        8 of 10 cut     9 of 21 cut
  NCAAF     19 of 19 cut    24 of 38 cut
  ---------------------------------------
  55 rows disabled; NFL keeps 100 enabled, NCAAF 67
```

The spread libraries are far healthier than the moneyline ones. NFL keeps 12
spread signals that beat the control, several strongly:
`nfl_penalty_home_undisciplined` +25.0pp, `home_team_ats_cold` +22.6pp,
`away_ats_hot_on_road` +17.1pp. NCAAF keeps 14, best
`ncaaf_home_spread_edge` +16.9pp.

**2. `apply_chalk_cap.py`** — a slate-level gate that demotes the WEAKEST
chalk picks to COVERAGE until the slate is inside a cap. It never flips a
side; flipping would be fabrication. Default max 65% chalk with a floor of 5
side picks per date, both flags.

### Result on the actual board

```
  NCAAF 10-31   18 chalk / 1 dog = 95%   ->  demoted 14  ->  4C/1D = 80%
  NCAAF 10-30+31 combined                    7 actionable, 5C/2D = 71%
  NFL   all dates                            0 demoted - every slate is 1-4
                                             picks, so the floor binds
```

### Why this is a cap and not a cure, stated plainly

The engine has no dog opinions to promote. Every enabled NCAAF spread signal
pointing at dogs was measured and NOT ONE clears the 52.4% an ATS bet needs:
`ncaaf_experience_edge_early_away` 38.2%, `away_covers_as_dog` 43.8%,
`ncaaf_ol_weight_adv_away` 44.2%, `ncaaf_away_spread_edge` 46.9%. The
survivors are home-flavoured (`ncaaf_ol_weight_adv_home` 72% fav,
`home_ats_hot_at_home` 77%, `ncaaf_ground_leverage_home` 75%) precisely
because the away variants are the ones that lose.

So balance cannot be created by promotion without inventing an opinion. It
can only be created by publishing LESS. Publishing 18 chalk picks asserts 18
independent edges; we do not have 18. Five honest picks is a better product
than nineteen padded ones.

### The separate problem this exposed

**NFL 11-01 has exactly ONE actionable pick** (NYJ ML, LEAN 56). The other
11 games are COVERAGE. NFL's board is not chalk-biased — 67% with 8 dogs
across the season, the healthiest of the four — it is nearly EMPTY. Those
two problems need opposite fixes and should not be conflated.

**Revert**: `update signal_sources set enabled = true where description like
'DISABLED 2026-10-29 for the 10-31/11-01 slate%'`, and each demoted pick
carries `primary_play._chalk_cap.was` with its original tier.

---

### R42 — The OddsCrowd spread feed is DARK on both football slates
`line_snapshot` has **0 rl rows for NFL 11-01 (0/12) and NCAAF 10-31 (0/47)**.
That feed is the source the one validated football spread edge was measured on
(fade public bets>=65: 58.9%, n=107, ROI +12.4%, holds both halves — it had
n=183 NFL rl rows historically). With it dark, `apply_dog_floor` has to fall
back to cz/fr splits behind `--allow-cz`, an unvalidated source with its own
documented breakage (10/07). **Restoring this feed is the highest-value item
on this list**: it converts the dog floor from "the engine's own conviction,
unproven ordering" into a measured edge. Check the puller's sport/market args
and whether the NFL rl endpoint changed shape.

### R43 — Two PRIME dog spreads carry `side=None`
`ARI +8.5` (12-06) and `MIA +7.0` (12-27) are tier PRIME with `side: None`.
A pick with a label and no side cannot be graded or reliably rendered, and
PRIME is the loudest thing we publish.

### R44 — NFL stores one market under two names
`primary_play.type` is `rl` on ensemble-written rows and `spread` on 13 others,
all future-dated, all with `conviction=None` and `_model_edge_pp=None`. Two
producers, one market. Any query keyed on one name silently misses the other —
this is what made an earlier dog-spread count come back 7 instead of 9.

### R45 — `consensus_fade_*` is a DIFFERENT fade and reads as the validated one
`detect_consensus_fade.py` fades **handicapper** consensus (75%+ of picks on a
side, gated on audit calibration). The validated edge fades **public money**
from `line_snapshot`. The column names collide, and `consensus_fade_flag` is
NULL on all 13 NFL games anyway. Rename or namespace one of them before the
two get wired into the same scorer.

### R46 — Any script writing `primary_play` must verify the readback
`enforce_pick_lock` refuses a side change with a **204 and zero rows affected**,
byte-identical to success. `apply_dog_floor` reported "promoted 4" and wrote
nothing. `apply_dog_floor.write_play()` now confirms by reading the row back;
every other producer that writes `primary_play` needs the same treatment or it
can report a green step over an empty write.

### R42 — CLOSED 2026-10-29. Root cause: a weekly sport on a daily default
Not a dead feed and not an ID mismatch (100% of snapshot game_ids resolved
against ctx). `compute_align_status_{nfl,ncaaf}` defaulted to **today ET** and
both workflows called them bare; NFL plays Thu/Sun/Mon. `compute_and_write`
emits both `align_status` and `oddscrowd_snapshot`, and `write_line_snapshot`
flattens the latter into `line_snapshot`, so one date default blanked the app's
alignment strip AND went the validated fade dark. Both now take `--days`
(default 8). Coverage 3/179 -> 12/12 NFL, 40/50 NCAAF. Commit de17a96f.

### R47 — cz/fr splits CONTRADICT the validated feed, they are not just weaker
Measured on the same games, share of tickets on the FAVOURITE:
`MIN@DET cz 37 / OC 80`, `LAC@LA cz 70 / OC 41`, `Maryland cz 76 / OC 35`,
`Old Dominion cz 62 / OC 30`. Four of four inverted across the 50 mark. Any
signal built on `splits_summary` needs re-measuring against `line_snapshot`
before it is trusted, and `--allow-cz` on apply_dog_floor should be treated as
a diagnostic switch, not a fallback.

### R48 — OddsCrowd lists 10 games at a time, so a 50-game Saturday is partial
NCAAF coverage is 40 of 50 even with the sweep fixed: the listing page carries
10 links and the probe band walks a few IDs either side. The ensemble-only dogs
on the board are exactly the games with no split to check. Worth paging the
listing or probing by date slug rather than by ID band.

### R49 — The fade is measured on BETS; the feed also carries MONEY
LAC sat at 59% of tickets and 84% of money on the dog — opposite shapes in one
game. The n=107 validation used bets only. Measure the money version (and the
divergence between them) as its own signal before letting either steer a pick.

### R50 — 18 NHL `rl` reads carry no line, 56 of 348 reads carry no price
10-16..10-29. A puck-line read with `call_line` NULL is not a pick and cannot
be graded on its own terms; the 56 unpriced rows (NBA 23, NHL 15, NCAAF 5,
UFC 13) are silently excluded from every ROI number, so the ROI n and the W-L
n differ on the same surface. 12 NBA reads also have `call_market` NULL, and
2026020208 published at **conviction 0**. Either price and line the read at
publish or refuse to publish it.

### R51 — The NBA results step did not run for 10-29
`nba_game_results` held 3 shell rows with no scores — the only played date
since 10-21 missing them — which left 3 jerry_reads and 3 receipts NULL into
the next morning. `nba_resolve_results.py --date 2026-10-29` wrote 3/3 on the
first try, so the data was there all along. Needs the
`feedback_green_step_that_writes_nothing` treatment: assert the output moved.

### R52 — 3 recent `sync_receipt_grades` conflicts need a human
`sync_receipt_grades` reports 544 conflicts, most of them the known frozen-
receipt-vs-mutable-source family. These three are recent enough to matter:
10-17 prop `Nick Martinez Over 3.5 Hits Allowed` (receipt VOID, source LOSS),
05-09 POTD `NRFI` (WIN vs VOID), 05-10 POTD `Under 9.0` (PUSH vs WIN). The
10-28 `Seattle Kraken ML` conflict is CLOSED — the receipt was right and
`daily_dawg` was wrong (commit 1ffd4234).

### R53 — 8 `daily_dawg` rows carry a `final_score` from a different game
Same date-keyed family as the 10-28 cross-sport stamp. 5 are April–June MLB
(two cross-game, three `'Postponed'`), one is 06-06 with a bare `'6-3'`.
Re-derive them with `--regrade-dawg` once the pre-multisport rows' identity
is confirmed.

### R54 — NFL ctx.close_spread disagrees with results.close_spread on 46%
Measured 10-30 on the 100 NFL games where both exist: they match on **54**.
The gaps are not rounding — `NO@NYG ctx -15.5 vs results -1.5`,
`SEA@DEN ctx 7.5 vs results -2.5`, `CHI@ATL ctx -9.5 vs results -1.5`. The
sign convention is NOT the problem (reading ctx as a home margin agrees with
`spread_result` 93/100; as a betting spread, 78/100). So the NFL engine has
been picking against a line that is often not the posted line, which is the
same family as project_jerry_published_fake_lines_1019 but larger — up to 14
points. This also blocks `derive_cover_probability` on NFL, whose self-check
refuses to write below 97% agreement. Find which writer fills
nfl_game_context.close_spread and whether it is a stale open, a different
book, or a team-order bug.

### R55 — nba_elo and nba_four_factors_pull write DIFFERENT seasons
`nba_four_factors_pull` writes the current season (2026-27: pace, eFG, TOV,
ORB, no ratings). `nba_elo train` writes `resolve_season()`, which stays on
2025-26 until 200 games finish, and writes the ratings. So 2026-27 carried
pace on 30 teams and `off_rating` NULL on 30, `nba_mc_simulator.load_team_stats`
took `seasons[-1]`, got no ratings and aborted with "nba_team_stats unusable"
on every run — which is why mc_probabilities was empty on all 21 forward NBA
games and the ladder could not evaluate NBA at all. Loader now walks seasons
newest-first for one that actually has ratings (commit below), but the two
writers should agree on a season rather than being reconciled by a reader.

### R56 — LADDER: tier gate excludes LEAN, which is most of the board
`LADDER_TIER_MIN = {'PRIME','STRONG'}`. On 10-30 every NCAAF pick was LEAN and
every NBA/NHL pick was COVERAGE, so zero candidates existed in any sport — the
ladder was correctly parked, not broken. With cover probabilities derived it
fires on 10-31 (Kansas State ML +102, STRONG, MC 70.3%, edge +20.8pp). Worth
deciding whether a LEAN with a strong MC edge should be ladder-eligible, and
noting that rung's LR p=0.42 contradicts its MC 70.3% — two model numbers
disagreeing on the same pick.

## R57 — the Sweat Card top_8 game pool is MLB-ONLY (2026-10-30)
`generate_sweat_card.fetch_game_context()` is literally
`sb_get("mlb_game_context", ...)`, so `curate_top_8` can never consider a
non-MLB game pick. With MLB at 0 games on 10-30 the top_8 could only ever
hold the POTD. Non-MLB picks reach the card through `fetch_football_picks`
into the `football_picks` section instead, which is why the step logs
"football picks appended: 2 (0 NFL + 0 NCAAF)" — the two were NBA and the
counter only prints NFL/NCAAF. The app prefers `unified_top_picks`
(= top_8 + football_picks), so users were not seeing a 1-pick card, but
every top_8-denominated figure (`top_8_summary`, the yesterday recap) is
MLB-only and understates the record. Fix: give `fetch_game_context` the
same `_in_season_sports()` / `_CTX_TABLE` treatment football already has,
then collapse the two sections.

## R58 — 406 receipts carry NULL pick_odds; POTD and DotD worst (2026-10-30)
Measured over 9,593 receipts since the 2026-09-19 pricing floor:
    market=potd  108 NULL of 141 (76.6%)     market=dotd  21 of 23 (91.3%)
    market=rl    112 NULL of 583 (19.2%)     market=total 39 of 291 (13.4%)
    market=ml     51 NULL of 747 ( 6.8%)     market=prop  70 of 7,641 (0.9%)
ZERO of them are graded Win/Loss today, so no published ROI is currently
wrong — this is a pending defect, not an active one. But any grade that
lands on these prices them at a guess, and a spread assumed flat -110 is
the mistake in feedback_flat_110_inflates_every_ml_figure. Root cause for
the card path: `public_receipt.sweat_card_rows` reads `it.get('odds')` and
the POTD/DotD `add({...})` entries in `curate_top_8` never set `odds`. The
fade entries added 2026-10-30 DO carry `our_price`. Fix every writer to the
table, not one (feedback_fix_every_writer_to_the_table).

## R59 — today's NCAAF game detail disagrees with the Sharp, unfixably (2026-10-30)
`ncaaf_game_context` for 10-30 holds Tulane -8.5 with NO `_flipped_from`
stamp, while `public_receipts` holds a `sharp_card` row for Charlotte +8.5
— the flip of that same game. `flip_football_spreads --sport NCAAF --date
2026-10-30` correctly REFUSES both games ("RECEIPT ALREADY PUBLISHED —
would show one number, grade another"), so today cannot be made coherent
without understating the record. This is the forward fix: the engine flip
has to run BEFORE the composer freezes a receipt, which is what the
2026-10-30 guard in generate_sharp_card does for future slates.

## R60 — recompute_ncaaf_primary_play --lookback 7 reaches ALREADY-PLAYED games (2026-10-30)
`--lookback` defaults to **7**, so `--date 2026-10-31 --days 1` does not mean
"tomorrow". A dry-run on 10-30 reported `changed=65 rerouted=37`, and of the
date-stamped changes in its output **15 were 2026-10-24** (played six days
earlier), 1 was 10-28, and only **3 were 10-31** — the slate that matters.

Under the pick lock this is harmless: `_pp_locked` refuses any game that
already has a `primary_play`, which is all of them. But the whole point of
`NCAAF_PICK_EMERGENCY_UNLOCK=1` is to switch that refusal OFF — and then the
same run rewrites picks for games that have already been played and graded.
That is exactly `project_receipts_grade_the_opposite_side_1028`: the frozen
receipt keeps what we published, `primary_play` becomes something else, and
the two grade different sides.

So an unlocked recompute MUST be scoped: `--lookback 0`, and a forward
`--days` window that stops before the next lock boundary. Better fix: refuse
any game whose `kickoff_utc` is in the past regardless of lookback — a
rewrite of a played game is never correct, locked or not. Same chokepoint
principle as feedback_guard_belongs_at_the_chokepoint.

## R61 — signal_registry.sample_n is EXACTLY 2x the attribution count (NFL confirms) (2026-10-30)
Measured per signal on NFL, own-outcome count from
`signal_attribution.signal_was_right` vs what `signal_registry` claims:

    signal                          own            registry
    power_diff_edge                 44.44% n=9     61.11% n=18
    nfl_offense_mismatch_home_edge  44.44% n=9     61.11% n=18
    nfl_confluence_home             40.00% n=10    55.00% n=20
    v3_spread_nfl                   53.85% n=13    65.38% n=26
    nfl_penalty_home_undisciplined  37.50% n=8     25.00% n=16
    nfl_penalty_away_undisciplined  50.00% n=16    52.94% n=34

n is 2x in every case, and the hit rate is INFLATED in 5 of 6. This is the
same double-count recorded for NCAAF in apply_signal_weight_discipline's
note, so it is not sport-specific — it is the refit. The three NFL signals
whose registry row matches attribution EXACTLY (OFF_RATING_GAP 42.55% n=94,
LR_SHADOW 43.37% n=83, COHORT_NFL_HOME_FAV 41.18% n=68) are the three
already refit from attribution, and all three correctly sit at weight 0.
Fix the refit to dedupe before any weighting decision trusts sample_n.

## R62 — NFL's five "measured" registry signals are dead code (2026-10-30)
`nfl_edge_pct_strong` (51.2% n=1455), `nfl_edge_pct_supports` (51.1%
n=3058), `player_l10_vs_line_extreme` (50.2% n=1539) and
`legacy_conviction_strong` (49.5% n=1440) all carry weight 0.300 and all sit
BELOW the 52.38% spread breakeven on samples of 1,400-3,000. They look like
the worst weighting in the repo — but they have **zero** rows in
signal_attribution and fire on **none** of the 14 forward NFL picks. Their
huge n comes from some other (legacy) backtest, not the per-pick record. So
they are unverifiable rather than actively harmful; do not de-weight on an
unverifiable number, and do not count them as NFL's evidence base either.
The signals that actually drive NFL picks are external:dimers,
nfl_confluence_home, power_diff_edge, nfl_offense_mismatch_home_edge,
panel_pred_spread and v3_spread_nfl.

## R63 — the NFL weight cap cannot reach Sunday while the lock holds (2026-10-30)
cap_unmeasured_signal_weight.py lowered 80 evidence-free NFL game signals
from the blanket 0.300 to 0.153 (the most any evidenced NFL signal holds).
But pick_lock._WEEKLY_LOCK['NFL'] is (Thu 8am -> Mon), so NFL picks are
frozen now and the new weights cannot change this Sunday's board without an
unlock. They take effect naturally in the Tue/Wed generation window. Decide
per week whether an in-window NFL regeneration is wanted; if it is, it needs
the same forward-only scoping as R60.

## R64 — NBA and NHL pipelines were TIMING OUT, not failing (2026-10-30)
NBA had not completed a run since 10-25; NHL since 10-28. Every run between
was CANCELLED at exactly the job cap — NBA 20.3-20.4m against
`timeout-minutes: 20`, NHL 25.2-25.4m against 25. Profiled from NBA run
41101309926 the steps sum to 21.4m of real work with no runaway step
(player props 4.62m, Sleeper enrichment 4.08m, Jerry reads 2.98m, externals
2.10m, L10 backfill 2.10m, grading 2.79m). The caps were set pre-season.
Both raised to 45m. NHL's successful runs were already 21.3-24.4m for days
beforehand, so this was predictable from its own duration trend — worth a
watchdog on "run duration within 20% of the cap".

Second-order: 13.6m of NBA's 21.4m is prop work, and NBA props are entirely
COVERAGE with their two highest-volume signals measured BELOW breakeven
(nba_prop_season_hit_pct_high 47.6% n=3,614; nba_prop_l5_hot 46.8% n=468).
Most of that spend produces nothing publishable.

## R65 — nba_game_context has a trigger that reverts tier on a PARTIAL write (2026-10-30)
Demoting Houston Rockets -6.5 from STRONG returned HTTP 200 and the readback
showed `tier` still STRONG — while the `_retier` audit stamp DID land,
announcing `to: COVERAGE`. So the row carried an audit trail claiming a
demotion the live field never took. nba_game_context has no
`pick_locked_at` column, so this is not enforce_pick_lock; some other
trigger preserves `primary_play->tier` during the daily lock window while
accepting every other key. Same partial-write class as
project_potd_partial_mirror_faked_a_win_1015.
retier_from_sport_bars now restores the row and records `_retier_refused`
(the attempt) instead of `_retier` (an outcome that did not happen). The
trigger itself still needs identifying — a writer that silently keeps one
JSON key is going to bite something else.

## R66 — card_self_contradiction has been CRITICAL since 10-25 (2026-10-30)
This is why "Daily Card (sport-agnostic surfaces)" fails every run. Two real
problems today, neither a false positive:
  * NBA Houston Rockets -6.5 STRONG — projection has Houston by 5.5 while
    the pick lays -6.5. Promoted by retier_from_sport_bars on signal
    agreement alone; the coherence gate added 2026-10-30 now refuses this,
    but the demotion is blocked by the NBA lock (see R65) so it is STILL
    PUBLISHED at STRONG on today's Sweat Card.
  * NCAAF Baylor @ UCF LEAN — pick HOME but projected_spread favours AWAY
    by 1.8. Pre-dates today.
Signal agreement says WHICH SIDE; it says nothing about whether the
projection clears the POSTED NUMBER. Promoting a pick can EXPOSE an
incoherence that was always there, because the watchdog exempts COVERAGE.

## R67 — the chooser: ranked on a scale, now ranked on a record (2026-10-30)
`top_market = max(eligible, key=conviction)` compared convictions ACROSS
markets, and conviction is not the same measure in each. NCAAF's ml MEDIAN
(80) sits above its rl MAXIMUM (65), so an NCAAF spread opinion could never
outrank a moneyline one — ML won 124 of 131 NCAAF tie-breaks (95%), NFL 56%,
NHL 54%, NBA 61%.

Normalising the scale ALONE was simulated and REJECTED: within-market
percentile moved NFL off ml onto rl on 8 games and NCAAF on 48, and at the
time NFL rl measured -8.48pp against ml +6.33pp. An unbiased chooser that
ignores which market wins is measurably worse. MARKET_EDGE_PP now ranks on
the measured per-(sport, market) edge, conviction decides within a market,
and an unmeasured (sport, market) falls back to conviction alone.

Limitation stated rather than hidden: where two edges are close the larger
point estimate wins even though the gap is inside noise (NFL ml n=38 vs rl
n=35). An earlier version bucketed edges onto a 2pp grid to make those tie,
but a fixed grid cannot express "within 2pp" — NFL's +6.33 and +4.66, 1.67pp
apart, landed in different buckets anyway, so the comment claimed a tie the
code did not deliver. Bucketing removed.

## R68 — spread FAVOURITES are the measured loser; dogs are a consequence (2026-10-30)
The favourite bias is not ML-vs-spread, it is which SIDE of the spread.
Graded spread receipts since the 09-19 pricing floor:

    scope      side        W-L      hit%    BE%     edge      ROI
    pooled     DOG         81-66    55.10%  52.83%  +2.27pp   +4.75%
    pooled     FAVOURITE  105-113   48.17%  52.11%  -3.95pp   -8.09%
    NFL        FAVOURITE   10-17    37.04%  52.56% -15.52pp  -29.17%
    NCAAF      FAVOURITE   66-72    47.83%  52.61%  -4.78pp   -9.46%
    NHL        FAVOURITE   12-15    44.44%  48.58%  -4.13pp  -11.10%
    NBA        FAVOURITE   13-9     59.09%  53.34%  +5.76pp   +9.36%  POSITIVE

NFL's rl market reading -8.48pp overall is ENTIRELY its favourites; NFL
spread DOGS are +4.66pp. SPREAD_FAV_REFUSED drops the favourite candidate
for NFL/NCAAF/NHL, so the dog wins the market mechanically. NBA is excluded
because its favourites measured POSITIVE, and MLB has n=4 per side.

Why refuse the favourite rather than promote the dog: the favourite side is
negative in EVERY half of all three sports (NFL -21.95 then -9.55; NCAAF
-6.49 then -3.08; NHL -3.20 then -5.00) while the DOG side FAILS split-half
(-1.15pp then +5.65pp). Removing a measured loser needs no new claim.

Combined effect on the 10-31 NCAAF slate: markets ml 41->30, rl 4->16; side
mix FAV 29 / DOG 17; bettable picks 5 -> 20 (10 PRIME, 10 STRONG).

## R69 — a 28-season validated edge referenced a column that does not exist (2026-10-30)
`ncaaf_high_wind_under` has a CORRECT condition (`ctx.wind >= 15`) and a
BROKEN strength_expr: `min((int(ctx.wind_speed) - 10) / 20.0, 1.0)`.
Neither ncaaf_game_context nor nfl_game_context has a `wind_speed` column —
both call it `wind` — so the expression raised TypeError on every row and
the signal could never contribute strength. This is the one lens validated
on 28 seasons (WIND>=12 -> UNDER, 55.8% CI[52.9,58.6], 17 of 26 seasons).
Fixed to `float(ctx.wind)` and replayed against live rows. The four MLB
signals using `ctx.wind_speed` are CORRECT — mlb_game_context really does
have wind_speed/wind_direction/wind_blowing_in.

Open: audit every condition_expr/strength_expr against its own sport's
columns. A column name that is right for one sport and wrong for another is
exactly feedback_dict_get_on_a_guessed_column, and it fails silently.

## R70 — NCAAB: the chain WORKS, the model has never been graded (2026-10-30)
Earlier I reported NCAAB "cannot produce a pick". Wrong — it was GATED, not
broken. season_gate puts NCAAB off-season through October and flips on
2026-11-01, two days before the 11-03 opener, so nothing was being
exercised. Forced early with `--force-offseason` the chain runs clean: 7
games from the Odds API, 365 teams from ncaab_team_stats, 1,528 aliases,
7/7 upserted.

WHAT IS ACTUALLY MISSING is the validation, not the plumbing:
    projected_total     0 of 11,439 rows populated
    projected_spread    0 of 11,439
    home/away_adj_oe/de 0 of 11,439   (every KenPom field)
    pace_avg            0 of 11,439
    close_home_ml       0 of 11,439
    close_spread/total  5,034 (44%) — ALL of it 2024-25
    2025-26             5,521 played games with ZERO lines
So the projection driving NCAAB's picks has no graded record whatsoever,
and a whole season of results cannot be priced.

MEASURED BASELINE, on the 5,027 games of 2024-25 that carry a close spread,
a close total AND a final score — nothing clears the 52.38% breakeven:
    HOME covers      49.74%  -2.64pp     UNDER hits  49.38%  -3.00pp
    AWAY covers      50.26%  -2.12pp     OVER hits   50.62%  -1.76pp
    FAVOURITE        49.03%  -3.35pp
    UNDERDOG         50.97%  -1.41pp
    DOG either side  51.12%  -1.26pp  (split-half 51.61% / 50.62%)
By magnitude only |spread| 15-25 (+1.43pp) and 25+ (+1.10pp) are positive
and both CIs span breakeven. The ONE cell whose CI clears on either side
clears on the LOSING side: totals posted 155-165 take the UNDER at 45.49%
on n=576, CI[41.5,49.6], upper bound BELOW breakeven.

So NCAAB's 65 signals stay at weight 0 — set there because they were
unmeasured, and the measurement agrees. This is a market with no edge
visible at this granularity, which is what a liquid market should look like.

Open for NCAAB: backfill projected_total/projected_spread for 2024-25 so
the model can be graded at all; find out why 2025-26 has 5,521 results and
no lines; populate the KenPom columns the signals read (several of the 65
reference adj_oe/adj_de, which are 0% — those conditions can never fire).

## R71 — NCAAB totals: one calibration bias restated five times (2026-10-30)
`ncaab_game_context.compute_primary_play` rule 2 is "STRONG OVER/UNDER when
model total vs market differs by >= 5 points". The model sits
systematically 6.7-9.2 points BELOW market, so that rule produced 5 STRONG
UNDERs out of 6 top plays — not five edges, one bias five times. Every one
posted at 154.75-160.5, i.e. inside the 155-165 band measured at 45.49%.
Capped to COVERAGE via NCAAB_TOTAL_TIER_CAP (visible, still recorded, lifts
on evidence). TOP_PICK_BARRED now also holds NCAAB:total, but that gate
only governs ensemble_scorer and this builder has its OWN
compute_primary_play, so the cap had to live in both.

## R72 — DONE 2026-10-30 — APP SCRUB: "kenpom" removed from everything user-facing
Same class as the Madden -> "Sweat Stats" rebrand. Internal column names
(home_adj_oe, adj_em_gap) can keep their lineage, but no narrative, label,
tooltip, signal prose, game-card string or app copy may say "KenPom".
Needs: grep app/ and every prose builder (ncaab_*, analyst_facts,
generate_*_game_reads, signal display_prose, state_message), pick the
user-facing replacement wording, and add a guard so it cannot come back —
the prop-family ban needed three layers before it held.

## R73 — DONE 2026-10-30 — model-consensus note replaced by collapsing the duplicates
ANDY: "look at model concensus block nots that say if the tile s the same it
is one opinion, or somehting to that affect. Why is that note there and i
feel like its confusing to users."
That note is almost certainly the surfacing of
project_panel_is_one_voice_1014 — 27 duplicate model pairs, with NHL and
NCAAF totals at 100% side agreement, i.e. the "panel" was several labels on
one underlying opinion. The note was an honest internal disclosure, but it
reads to a user as the app doubting itself. Decide: either make the panel
genuinely independent (different INPUTS, per
feedback_lens_independence_needs_different_inputs) and delete the note, or
collapse the duplicate voices into one named model so there is nothing to
disclaim. Do not just hide the note while the panel is still one voice.

## R74 — on NBA our read agrees with heavy public money 4 of 4 (2026-10-30)
ANDY: "Wasnt the pick on sweat card magic spread why would primary play be
raptors spread". The proximate cause was the Fade being wired into the Sweat
Card without checking the game read (fixed). The underlying finding is worse.

Every game where the Fade flagged heavy public money AND we hold a read,
compared side by side:

    scope   agrees with public   opposes
    NBA           4 (100%)          0
    NCAAF         7                 6
    NFL           0                 1
    TOTAL        11 (61.1%)         7

    Detroit @ Brooklyn   80% public AWAY | read AWAY (Detroit -8.5)   AGREES
    Orlando @ Toronto    77% public HOME | read HOME (Toronto -5.5)   AGREES
    Lakers @ GSW         76% public AWAY | read AWAY (Lakers -3.5)    AGREES
    Indiana @ Miami      67% public HOME | read HOME (Miami -8.5)     AGREES

On NBA the engine is indistinguishable from public money on these games, so
The Fade is fading OUR OWN read, and the two surfaces are structurally
opposed. That is the same mechanism as the favourite bias — the public backs
favourites and so does NBA's engine — seen from the other side.

NCAAF is roughly balanced, which is what independence should look like.

Next: measure whether the public side actually LOSES on NBA (the fade thesis
is unvalidated there, evidence='tracking'), and whether NBA's read carries
any information the public line does not. If it does not, NBA game reads are
a restatement of the market and should not carry a bettable tier at all —
consistent with the 10-30 finding that the closing line beats both NBA
projections (corr +0.60 vs +0.28/+0.26 on n=69).

## R75 — a frozen label can outlive the missing number (2026-10-30)
4 of 6 NBA spread picks tonight stored primary_play.line = None while the
context row HAD a close_spread, so they rendered as "Toronto Raptors RL" and
"Boston Celtics ATS" — no number, unactionable for a user and ungradeable
for the resolver (public_receipt.unactionable refuses exactly this). Cause:
the label was built BEFORE the odds pull landed, fell through
_label_from_candidate's no-line branch, and the pick lock froze it while
ctx.close_spread filled in behind it. Two fallbacks were visible in the same
column — "ATS" from _market_label and the older hardcoded "RL".
repair_spread_labels.py re-derives line+label from the context row without
touching side/market/tier; 7 repaired (4 NBA, 3 NHL), 0 reverted.
Remaining: 3 NBA rows whose close_spread is genuinely still NULL.
Forward fix needed: do not compose a spread pick until its line exists, or
re-derive the label whenever the line lands.

## R72 / R73 CLOSURE NOTES (2026-10-30)
R72, the scrub. Four live user-facing exposures, all of which would have
started rendering when NCAAB opened 11-03:
  * generate_ncaab_game_reads headline  "KenPom efficiency favors X by Y"
  * generate_ncaab_game_reads tier line "(KenPom + four-factors lens)"
  * sport_registry[NCAAB].state_message "probable starters, KenPom refresh"
  * signal_sources id=924 display_prose_template "(KenPom adj_de ...)"
The app itself was already clean — its only matches are a cache key and
table names. check_banned_vocabulary.py now guards both the live data and
source string literals, exits 2 on any hit, and covers "madden" on the same
rule. Column/table/cache/module names are exempt BY DESIGN: renaming data
plumbing to satisfy a copy rule is how a migration breaks a pipeline.

That guard needed two corrections before it was trustworthy, both recorded
in it: it first flagged 7 signal_registry.notes rows (internal provenance
that nothing in app/ reads) and a function DOCSTRING in ncaab_game_context —
i.e. it contradicted its own stated policy that lineage is exempt. Left
as-is it would have been the permanently-red step in
feedback_a_detector_must_know_the_intentional_case.

R73, the consensus note. It existed to surface
project_panel_is_one_voice_1014 (27 duplicate model pairs; NHL/NCAAF totals
at 100% side agreement), because a reader counting tiles overestimated the
agreement behind a pick. Fixed by collapsing rather than disclaiming:
groupVoices already returns the duplicate -> leader mapping, so models
sharing a number now share ONE tile naming them ("v3 · v4") and the line
reads "N model reads". Nothing hidden, nothing to disclaim.
NEEDS AN APP STORE BUILD — client change, no OTA path.
Still open underneath: the panel is still one voice. Collapsing makes the UI
honest; making the voices genuinely independent (different INPUTS, per
feedback_lens_independence_needs_different_inputs) is the real fix.

## R76 · A VOID HAS NOWHERE TO RECORD WHY — 2026-10-30
Voided receipt 3981345 (the incoherent +622 Daily Degen) plus the three
Sweat Card orphans. `result='VOID'` landed on all four; the REASON did not.
`trg_freeze_receipt_identity` does `NEW.audit := OLD.audit` (20260918b), so
the audit blob is immutable once set — correct design, the receipt is the
record — and 20261025a added void+replace without a reason column. So the
schema can void a play but cannot say why, and four receipts now carry a
bare VOID nobody can explain later.
FIX: either `void_reason`/`voided_at`/`voided_by` columns (new columns are
not named by the freeze trigger, so they stay writable), or an append-only
`receipt_voids` table keyed on receipt id — the latter fits "a void is
history and history should accumulate" from 20261025a's own note.

## R77 · THE FLIP CURE IS ORDERING, NOT THE GUARD — 2026-10-30
1a94baac stops the Sharp flipping a game whose side another surface already
published, which prevents the contradiction but costs the pick. The flip
exists in TWO places: flip_football_spreads.py (source, receipt-aware) and
generate_sharp_card.py (compose). The real fix is to run the source flip
BEFORE any surface publishes, so it lands once for everyone and the composer
copy can be deleted. Until then the Sharp loses these picks to whichever
surface publishes first.

## R78 · THE FADE STAMPS NO INTENT — 2026-10-30
2 of tonight's 4 cross-surface CRITICALs are NBA Fade-vs-our-own-card
(Brooklyn against our Detroit, Indiana against our Miami). The Sharp's
deliberate flips carry `audit.reason` starting "fades our own", so they are
machine-readable as intentional; the Fade's receipts carry `reason=''`. With
no marker there is no way to distinguish "fading the public", which is the
surface's job, from "accidentally opposing our own pick", which is a defect.
Also live: the Fade published Minnesota -7.5 identical to the Sweat Card, so
the same bet is double-counted in the composite record.
FIX: have generate_the_fade stamp what it is fading (public side + pct), then
teach consistency_watchdog to flag only the unmarked case.

## R79 · A FAMILY-WEIGHT REFIT CANNOT MOVE THE ENGINE — 2026-10-30
Measured before building the fitter (measure_family_weight_leverage.py).
Families agree on the side in 931 of 1,076 units (86.5%); a weight can only
change the other 13.5%, and on MLB (0/202) and NBA (0/56) it can change
NOTHING. In the units where it could act the majority vote does not clear
breakeven on its CI: NCAAF 51.0% n=96 CI[41.0,61.0] against a 52.1% blanket
home rate, NFL 58.3% n=48 CI[44.4,72.3]. Following the minority is worse,
44.1% n=145.
Cause: 2,755 of 3,584 attributed signal sides (76.9%) say HOME. The library
almost always says one thing, so the vote has nothing to decide — the same
finding as project_engine_selects_on_zero_measured_signals_1028 seen from
the output end.
NEXT: the lever is evidence that can argue the OTHER side, and every
candidate that has ever cleared is MARKET structure, not team data — the
public-money fade on spreads (+12.4% n=107), the short football spread flip
(62.0% n=121), wind>=12 UNDER (55.8%, 17 of 26 seasons). Give a
market-structure family real weight, THEN re-run the leverage script; if
disagreement has risen the fitter becomes worth writing.

## R80 · line_snapshot CANNOT JOIN NFL RESULTS — 2026-10-30
Measuring the public-money fade per sport: NCAAF joined 995/1000 (99.5%),
NBA 224/224, NHL 174/174, MLB 2013/2025 — and NFL **0 of 58**.
line_snapshot.game_id carries the Odds API hash while nfl_game_results keys
on the schedule id (20260910_NE_SEA), the mismatch
resolve_nfl_results.fetch_result_map already documents and that left every
NFL pick ungraded until 09-11.
So NFL public money is UNMEASURED, not edgeless — do not read its absence
from the fade table as "no edge there"
(feedback_zero_rows_is_a_wiring_error).
FIX: bridge_football_game_ids.py already exists for this family; point it at
line_snapshot, or match on (away, home, week-bucket) exactly as
check_pipeline_health does. NFL is the sport where family disagreement is
highest (42.5%), so it is the one most likely to benefit.

## R81 · THE oddscrowd FADE FAMILY HAS NEVER FIRED ONCE — 2026-10-30
signal_sources class `oddscrowd_direction`: 8 rows, several enabled
(689 MLB ml, 736/737/738 NFL ml/rl/total, 754 NCAAF total, 786 NBA ml).
Attribution rows for ANY of them, ever: **0 of 4,763**. The only oddscrowd
keys in signal_attribution are `external:oddscrowd` (48 rows), a different
family.
NOT the old isinstance bug — the conditions now use the whitelisted
`is_dict` and read correctly. And NOT missing data: oddscrowd_snapshot is
populated on 93 of 123 NCAAF rows since 10-24, with `fade=='boost'` on 24
rl / 21 total / 24 ml games, 50 of 79 NBA, 49 of 94 NHL. So the predicate
is TRUE on real games and the signal still records nothing.
NFL is the exception that may be its own bug: only 14 of 178 rows populated,
so the 10-29 align_status fix did not take for NFL.
NEXT: replay one NCAAF game through the scorer's signal loop with a known
`fade=='boost'` row and find where it is dropped — market_scope='*' against
a per-market gate is the first suspect, since every other family in the
table scopes to a specific market.

## R82 · THE LIVE PUBLIC-MONEY PREDICATE IS THE ONE THAT DOES NOT WORK — 2026-10-30
Two different predicates live in this family and only one has edge.
align_status_common.py:196 sets `fade_note = 'boost'  # money heavier than
bets = sharp`, so the signals fire on money% > bets% (divergence) and
side_expr takes `pick`, the money side. They are FOLLOW signals despite
"fade" in every name, and side_expr is correct for that.
Measured, closing snapshot, graded from {sport}_game_results:
  FOLLOW on divergence >=10pp    NCAAF rl 45.5% n=88  (54.5 -> 36.4) NEGATIVE
                                 MLB rl   50.2% n=227 (54.9 -> 45.6) no
                                 MLB ml   57.1% n=191 (56.8 / 57.3) = ML BE
  FADE on money share >=65%      NCAAF rl 59.2% n=130 (55.4 / 63.1) CLEARS
                                 MLB rl   55.2% n=366 (55.2 / 55.2) CLEARS
So the engine's live family keys on the predicate with no measured support
— negative on NCAAF spreads — while the predicate that clears on spreads
has no signal at all.
NEXT: a spread-only signal on heavy money share, side = OPPOSITE of
pick_side, per-sport (NCAAF + MLB on; NHL OFF, it inverts at 38.9% both
halves; NBA/NFL unmeasured, NFL blocked by R80). Do not pool the two
predicates under one weight — they are not the same evidence.

## R81 RESOLVED · NOT A CODE BUG — AN OFF SWITCH AND AN ORDERING GAP — 2026-10-30
Replayed signal 753 (oddscrowd_rl_fade_boost_ncaaf) through the scorer's own
evaluate_bool/evaluate_str/evaluate_float against live rows. On all 11
NCAAF games since 10-30 carrying rl.fade=='boost' it returns
cond=True, side='HOME_RL'/'AWAY_RL', strength=0.30 — it would emit an
Opinion on every one. The expression layer is healthy; the isinstance fix
took.
It records nothing for two stacked reasons:
  1. enabled=False on 753, the NCAAF rl variant — _load_sources never hands
     it to the loop. The NCAAF *total* variant (754) IS enabled and totals
     measure 48.5% n=198, no edge. The off switch is on the useful one.
  2. For the variants that ARE enabled, the data lands too late. On 64 of 93
     NCAAF rows with both timestamps, oddscrowd_snapshot.pulled_at is AFTER
     pick_locked_at/computed_at — Kent State @ Sacramento State was computed
     10-29 14:12 and its snapshot arrived 10-30 22:03, 32 HOURS later. At
     scoring time the condition is honestly False.
Weight is NOT the blocker: edge_weight returns a 0.20 floor for
hit_rate=None, which is MORE than a measured signal one point over
breakeven earns (0.124) — the favourite-bias floor documented at
ensemble_scorer.py:1006.
FIX, in order: (a) move the oddscrowd/align_status pull BEFORE the scoring
step so the data exists when the engine reads it — same ordering shape as
R77's flip; (b) only then decide enablement, and decide it on R82's
measurement (the enabled variants key on the predicate that does not clear).
Sanity check worth keeping: on Tulane @ Charlotte the signal says HOME_RL =
Charlotte, the exact side the Sharp published via the flip tonight.

## R83 · THE BACKFILL ERASES LIVE RECEIPT PROVENANCE — 2026-10-30
Live prop capture shipped yesterday (26f62394, 10-29, "Prop Jerry gets a
live receipt capture — it never had one"). Since then, prop_jerry receipts
for 2026-11-01 games: **189 reconstructed, 1 live**. Same date, same games.
Leading cause: backfill_public_receipts.py:148 does
`_r.setdefault('capture_mode','reconstructed')` on the PAYLOAD, so every
backfilled row carries 'reconstructed', and the on_conflict upsert
overwrites whatever was stored. capture_mode is NOT protected —
trg_freeze_receipt_identity names only `NEW.audit := OLD.audit`
(20260918a/b), so audit is immutable and capture_mode is not. A live
capture followed by a backfill therefore loses its own provenance.
WHY IT MATTERS: of 19,283 graded prop receipts, 19,282 are reconstructed.
The LIVE record for the whole app is 672 graded bets, and props contribute
ONE of them. Every prop percentage in the product is a reconstruction, and
on surfaces where both modes exist the reconstructed half reads 59.40%
/+5.06% against the live half's 56.00% /-3.65% — so reconstructed rows
flatter, which means the negative NFL prop numbers are if anything
optimistic.
FIX: make capture_mode first-write-wins. Either add it to the freeze trigger
beside audit, or have the backfill omit the column on conflict so it cannot
downgrade an existing live row. Same shape as
feedback_fix_every_writer_to_the_table.

## R84 · I VOIDED TWO PUBLISHED PICKS FOR A BOOKKEEPING REASON — 2026-10-30
Orlando Magic +5.5 (receipt 3981856, section=top_8 rank=2) and Golden State
Warriors +3.5 (3981857, rank=3) were published to the Sweat Card at
21:53:31 and replaced by Minnesota -7.5 at 22:20:35 — live, pre-game, for
~27 minutes. I voided both as "orphaned after the recompose". That is
erasing plays users could act on, for a reason that is ours and not the
pick's, and it is exactly the denominator loss 20261025a warns about ("the
only available remedy ... is to void it and lose the play from the
denominator entirely"). Both carried tier_source=fade_evidence:tracking,
i.e. they came from the market-structure path, and Andy independently named
Magic +5.5 as one of the night's good picks.
Houston -6.5 (3981655) is NOT in this class — it was voided for a coherence
failure, our own projection not covering the line we laid, which is a
property of the pick.
DECISION NEEDED: un-void 3981856 and 3981857 so they grade. The competing
concern is double counting, since Minnesota -7.5 replaced them in the same
slot and grading all three gives the card 5 NBA picks for 3 slots. The
honest answer is probably to grade all of them and record that the card was
recomposed, rather than delete the earlier version.

## R85 · THE SAME ORDERING BUG IN NBA, NHL AND MLB — 2026-10-30
NCAAF fixed this run: the externals pull, alignment/oddscrowd snapshot and
line_snapshot steps moved from ~400 lines BELOW the recompute to directly
above it. Audited the other four:
  NFL    ALREADY CORRECT — externals #52, alignment #55, line_snapshot #56,
         recompute #57. Nothing to do.
  NBA    BROKEN, and structurally harder. `Build NBA game context` is step
         493 and that is where scoring happens — there is no separate
         recompute step — while `ScoresAndOdds scrape` is 871, `Compute
         alignment` 910 and `Write line_snapshot` 965. The obstacle: the
         aligner WRITES oddscrowd_snapshot INTO nba_game_context, so the
         rows must already exist; and if the context builder upserts over
         them it may null the column it just received. Fixing this needs the
         context build split into "build rows" then "score", or the aligner
         proven non-destructive against a freshly built row.
  NHL    Same shape as NBA — verify before changing.
  MLB    Recompute #26, external aggregation #106. Broken, but off-season,
         so lowest urgency.
WHY NBA MATTERS MOST: NBA is the live sport where evidence families NEVER
disagree (0 of 56 units, measure_family_weight_leverage.py). Public money is
the one family that argues against the favourite, so NBA is precisely where
this ordering fix would create the disagreement that makes weighting mean
anything.

## R84 RESOLVED · UN-VOIDED, THEY WILL GRADE — 2026-10-30
Andy: "unvoid so they grade." Done and confirmed by readback:
  3981856  Orlando Magic +5.5        result VOID -> NULL  (top_8 rank 2)
  3981857  Golden State Warriors +3.5 result VOID -> NULL  (top_8 rank 3)
Both live-captured, both gradeable (side + line + game_id present), both
carrying tier_source=fade_evidence:tracking.
3981655 Houston Rockets -6.5 LEFT VOID on purpose — that one failed
coherence (our projection had Houston by 5.5 against a -6.5 line), which is
a property of the pick, not of our bookkeeping.
Tonight's Sweat Card therefore grades five NBA plays across three slots
(76ers ML, Detroit -8.5, Minnesota -7.5, Orlando +5.5, Golden State +3.5).
That is the honest denominator: the card really did show all five across the
evening. The reversal could not be stamped on the rows because audit is
immutable by trg_freeze_receipt_identity — R76 (no void_reason column) is
what makes that necessary, and it is now blocking an audit trail in both
directions.
NOT A DEFECT, checked and cleared: receipts carry surface-shaped `market`
values ('potd', 'dotd', 'parlay', 'chalk_parlay', 'game', 'fight'). I
briefly read the 76ers POTD's market='potd' with a null line as ungradeable.
It is not — market='potd' grades at 311 of 313 (99.4%). My test was naive,
the convention is deliberate.

## R86 · THE STEAM ROOM'S ONLY POSITIVE BUCKET IS OUT OF SEASON — 2026-10-30
Cut the Steam Room's live record down (audit_live_surface_roi.py
--surface sharp_card). 314 live graded bets, -7.07% overall, and the loss is
concentrated, not diffuse:
    ml   MLB     54  68.5% [56.1,80.9]  ROI +17.32%   <- the only edge
    rl   STRONG  69  42.0% [30.4,53.7]  ROI -18.38%   <- the leak
    rl   NFL     16  31.2%              ROI -40.72%
    rl   NHL     23  39.1% [19.2,59.1]  ROI -20.29%
    prop STRONG  41  46.3% [31.1,61.6]  ROI -20.01%
    ml   NCAAF   30  46.7% [28.8,64.5]  ROI -19.60%
    rl   NCAAF   50  48.0% [34.2,61.8]  ROI  -8.88%
    prop MLB     91  52.7% [42.5,63.0]  ROI  -9.44%
TWO CONCLUSIONS.
1. The single positive bucket is MLB moneylines, which is the edge already
   established independently (project_mlb_ml_is_the_one_real_edge: live
   63-29, 68.48%, +18.83%, n=92). MLB is out of season, so the Steam Room
   right now has NO positive bucket in its live record. Its 83 items over
   the last 14 days are all drawn from buckets that lose.
2. Confidence is an anti-signal on spreads: STRONG spreads -18.38% (n=69)
   against LEAN spreads -4.60% (n=14). Same shape as
   generate_sharp_card's own flip note ("our conviction on this market is an
   anti-signal") and project_nfl_curated_spread_is_the_leak (-45.9%).
HONEST LIMIT: rl STRONG's CI is [30.4,53.7], upper bound just above the
52.38 breakeven -- a credible negative, not a proven one. And MLB ml's lower
bound of 56.1 sits AT the bottom of the ML breakeven band, so even the good
bucket is marginal by the correct standard.
CANDIDATE ACTIONS, cheapest first: (a) stop publishing STRONG spreads on the
Steam Room -- it is the largest clearly-negative bucket; (b) ask whether the
surface should publish at all outside MLB until a bucket clears, which is a
product call not a code one; (c) note the Sweat Card (+4.59%, n=221) and the
Fade (+7.02%, n=74) are both positive, so the volume could move there.

## R87 · NCAAB CAN NEVER BE BETTABLE: TWO ID SCHEMES, TWO DATES — 2026-10-30
Andy: "The Steam Room needs to find a way to play nba, ncaab when online and
all other sports when live. THIS IS A MUST."
The Sharp took 0 of 3 bettable NCAAB picks. Its own dry-run says why:
"NCAAB no-market-price drops: 3 (ML pick with no book moneyline —
unbettable)". Every NCAAB game has close_spread/close_total/home_ml_close/
away_ml_close NULL while the engine still forms an ML opinion on it.
ROOT CAUSE, and it is not the season gate:
  ncaab_game_context  game_id = 32-char MD5 ('cf863e45a3252d...'),
                      game_date = 2026-10-30 for all 7 rows, prices NULL
  ncaab_game_results  game_id = slug ('ncaab_20261101_Villanova_Notre_Dame'),
                      game_date = 11-01..11-03, prices PRESENT
The same 7 matchups exist in both tables under incompatible id schemes AND
dates 2-4 days apart, so no join can carry the prices across. Same family as
R80 (line_snapshot vs nfl_game_results) and
project_ncaaf_game_id_is_built_from_team_names.
Also note ncaab_odds_pull.py writes to ncaab_game_RESULTS, not _context, and
its dry run today returns full prices for all 7 games (sp/tot/both MLs) — so
the DATA is fine and available right now. This is purely a wiring defect.
SEASON GATE IS A RED HERRING: season_gate SEASON_WINDOWS['NCAAB']=(11,4) so
is_sport_in_season flips true on 2026-11-01, but fixing the date will not
fix the join. NCAAB would still be priceless on 11-01.
SECOND DEFECT, flag for confirmation: ncaab_game_context dates all 7 games
2026-10-30 while the Odds API commence times put them 11-01..11-03. The
feed's commence_time is authoritative, so the context builder looks to be
stamping the run date rather than the tip date — the daily-default family
(project_align_status_daily_default_1029,
feedback_window_from_runner_clock_is_a_day_ahead). If so the games are also
on the wrong day in the app.
FIX: bridge the ids (bridge_football_game_ids.py is the existing pattern) or
have ncaab_odds_pull write context rows keyed the way the context builder
keys them. Then re-check the dates.

## R87 RESOLVED + R88 · NCAAB IS BETTABLE; A SIGN BUG WAS HIDING BEHIND IT — 2026-10-30
Andy: "The Steam Room needs to find a way to play nba, ncaab when online and
all other sports when live. THIS IS A MUST." Built to completion.
THREE defects, each of which alone made NCAAB unbettable:
 1. PRICES NEVER REACHED THE CONTEXT. ncaab_odds_pull wrote only
    ncaab_game_results under a slug id while the engine and the Sharp read
    ncaab_game_context keyed by the ODDS API EVENT ID. Verified the context
    game_id IS the event id, 7 of 7, so no name or date matching was needed.
    Added patch_context() to the puller: PATCH-only (never upsert, the
    context builder owns row creation), price columns only, open_* left
    untouched so the line-movement record survives, and both alias families
    written (close_home_ml for the Sharp, home_ml_close for the puller's own
    convention) because filling one was the whole defect.
 2. primary_play HAD NO `side`. All four return branches of
    ncaab_game_context.compute_primary_play carried type/tier/label/sub and
    no side, so generate_sharp_card computed side_ml=None and the no-price
    gate refused a pick whose price was on the row. Added `side` to all four
    (plus `line` on the totals), and backfilled the 6 stored picks by
    deriving the side from projected_spread exactly as the writer derives
    `fav`, then VALIDATING against the stored label -- 6 of 6 agreed.
 3. R88 · THE JUICE SWAP GUESSED THE SIGN CONVENTION. Fixing 1 and 2
    activated a path that had never been able to fire on NCAAB. The
    over-juiced-ML swap used `spread_line = -sp if HOME else sp` with a
    comment asserting close_spread is "away-perspective (positive = home
    favored)" -- the MLB/NFL convention. NCAAF, NBA and NCAAB store the
    OPPOSITE sign, so Iowa St. would have published as "+13.5" when the real
    line is -13.5, and Villanova as "+7.5" instead of -7.5. Now keyed on
    consistency_watchdog._CLOSE_HOME_POSITIVE, with NCAAB added on direct
    evidence (sign of close_spread agreed with the MONEYLINE about which
    side is favoured, 7 of 7), and a sport absent from the table is DROPPED
    rather than guessed.
RESULT, verified by composing the real rows: the Sharp goes 2 -> 5 items,
NCAAB 0 -> 3, all correctly signed and priced -- Gonzaga ML -221 (inside the
-300 cap), Iowa St. -13.5 at -110 and Villanova -7.5 at -110 (both swapped
off unplayable -1070 and -321 moneylines).
STILL OPEN: NCAAB should be promoted into the watchdog's own
_CLOSE_HOME_POSITIVE table so its checks cover the sport -- deliberately not
done here, that is a live CRITICAL detector and deserves its own review.
And the context dates all 7 games 10-30 while the feed says 11-01..11-03
(see R87 original) -- prices are keyed on the event id so the bridge is
unaffected, but the dates are still wrong somewhere.

## R89 · NBA AND NHL SCORE ONCE, EARLY, ON AN INCOMPLETE ROW — 2026-10-30
Andy: the Steam Room is "bleeding out by not getting enough selections" and
MUST play NBA. The Sharp takes almost no NBA because the ENGINE has almost
no NBA opinion: 86 of 107 games COVERAGE over 14 days, 17 bettable, and the
Sharp took 5 of those 17. Supply, not standards.
CAUSE: nba_game_context._apply_ensemble runs INSIDE `Build NBA game context`
(workflow step 493) and scores the row the builder holds in memory at that
moment. Everything that enriches the row lands afterwards — injuries (521),
Monte Carlo (551), the splits scrape (871), splits aggregator (880),
alignment/oddscrowd_snapshot (910), cover probability (947), line_snapshot
(965). NBA then NEVER re-scores. NCAAF (step 26) and NFL (step 57) both have
a "Recompute primary_play with enriched signals" step; NBA and NHL never got
one. Confirmed the builder does NOT write oddscrowd_snapshot, so an earlier
aligner would survive its upsert — but that alone would not help, because
the scorer reads the in-memory row, not the DB row.
MEASURED by re-scoring tonight's stored rows as they now stand:
  NBA  9 of 10 picks change — 5 promoted, 2 demoted, 2 lateral.
       Bettable would go 2 -> 5. Demotions include Detroit -7.5 and
       Houston -6.5, the latter being the pick whose receipt was voided
       tonight for failing its own coherence check.
  NHL  3 of 3 promoted — and ALL THREE are OVER totals, the same shape as
       NCAAB's five identical UNDERs: one calibration bias restated, in a
       market measured at 43.2% and unstable.
BUILT, AND DELIBERATELY AS A SHADOW: recompute_ensemble_primary_play.py
--sport NBA|NHL. One script, not a third copy of the 373-line NCAAF one — it
calls each sport's OWN _apply_ensemble so the season gate, defensive gates
and apply_to_pick come along and cannot drift from the build path. Honours
pick_lock per sport, preserves manual overrides, never erases a pick when
the recompute goes quiet, stamps updated_at (the leak guards compare it to
tip-off), and confirms writes by readback.
WHY SHADOW AND NOT LIVE: NBA has 0 of 32 enabled game signals with a
measured hit rate, so promoting these swaps one unmeasured opinion for
another. And the repo already ran this experiment — lr_v1 overwrote
primary_play on 457 picks and LOST on the judgeable flips, 42.0% against the
ensemble's 57.1% on n=50. Shadow goes to
jerry_cache.ensemble_recompute_shadow_{SPORT}_{date}.
NEXT: wire it into the NBA/NHL workflows in shadow mode so a graded record
accumulates, then promote only if it beats the live pick. NOT wired tonight
on purpose — both workflows have a timeout history (bumped 20/25 -> 45
minutes earlier today) and adding an untested scoring step to a
timeout-prone pipeline is how tonight's other defects were born.

## R90 · THE SCRIPT THAT RECORDS WHAT MAKES A PICK WAS NEVER WIRED IN — 2026-10-30
Andy, on tonight's NBA picks: "however we got to those picks we need to
assess as a baseline."
Captured the recipe. Only TWO NBA picks carried a bettable tier, and both
rest on the same two signals:
  Detroit -8.5 STRONG  conv 61 score 0.43  close 7.5  proj 10.8
      external:oddscrowd        w=0.34 n=46  AWAY  contrib 0.17
      nba_elo_away_ml_strong    w=0.26 n=20  AWAY  contrib 0.26
  Houston -6.5 STRONG  conv 67 score 0.55  close 6.5  proj  5.5
      external:oddscrowd        w=0.52 n=46  AWAY  contrib 0.26
      nba_elo_away_ml_strong    w=0.44 n=20  AWAY  contrib 0.25
      nba_offense_mismatch_away w=0.20 n=0   AWAY  contrib 0.11
Minnesota -7.5 and 76ers ML did NOT come from primary_play — the card
composed them (76ers is COVERAGE in primary_play, Minnesota's primary_play
is a total).
THE PROBLEM WITH CALLING IT A BASELINE TODAY: external:oddscrowd, the
heaviest weight on both picks, has NEVER been attributed on NBA. Its n=46 is
borrowed from NCAAF (39) + NFL (8), and in NCAAF it measures 46.2%
CI[30.5,61.8] — below a coin flip. nba_elo_away_ml_strong is NBA n=10 at
70.0% CI[41.6,98.4], promising and not quotable.
nba_offense_mismatch_away is n=0 carrying the unmeasured 0.20 floor.
CAUSE: attribute_ensemble_sources.py reads primary_play._ensemble_sources
and writes the real drivers to signal_attribution. It is wired into ZERO
workflows — grep of .github/workflows returns nothing. Its own docstring,
dated 2026-10-27, was written for Andy's standard and records the same table
of missing attribution (NBA 0, NHL 0). signal_attribution_snapshot.py, which
IS wired, only writes a hardcoded family list (OFF_RATING_GAP, LR_SHADOW,
SPLITS_SHARP, ANCHOR, GOAT, COHORT_*) and never touches _ensemble_sources.
RAN IT, all sports, --apply: 368 rows written, 0 failed. Attribution now:
  MLB 358 rows / 21 signals   NBA 107 / 18   NCAAF 3286 / 107
  NFL 1106 / 85               NHL 274 / 36
Both of tonight's drivers now carry rows with their SIDE recorded and
signal_was_right=None pending results, so tonight becomes the first graded
datapoint of a real baseline rather than an anecdote.
NEXT, and it is small: wire attribute_ensemble_sources.py into all five
sport workflows, AFTER primary_play is written. Right now tonight's run is a
one-off and tomorrow's picks will go unrecorded again.
ALSO LIVE TONIGHT — a natural A/B: the published picks came from the
early-row score, and R89's shadow holds what the completed row would say.
The shadow DEMOTES Detroit and Houston. If Detroit covers, the early read
beat the late read and R89 should not be promoted; if it does not, the
ordering fix has its first evidence. Either way it is measured, not argued.

## R91 · THE SAME SIDE WENT OUT AT TWO DIFFERENT NUMBERS — 2026-10-30
Andy, on tonight's dog spreads. Every receipt for Lakers @ Golden State:
    10-29 22:41  game_read   Los Angeles Lakers ATS      line=None
    10-30 13:51  fade        Golden State Warriors +1.5  -108
    10-30 21:53  sweat_card  Golden State Warriors +3.5  -115
Two surfaces on the same side two points apart, and a third on the OTHER
side with no number. Orlando @ Toronto has the milder form: both said Magic
+5.5, priced -105 and -110.
CAUSE: nobody mis-derived it. generate_the_fade derives its line from
ctx.close_spread (line 452, home_handicap = sgn * cs) and so does the card,
each at its own run time -- and close_spread is a LIVE odds column. 89% of
money came in on the Lakers and the spread walked 1.5 -> 3.5 over the eight
hours between the two publishes. Same column
project_nfl_stale_line_and_inverted_weights_1030 found freezing stale.
FIX, three parts:
 1. public_receipt.frozen_quote(sport, game_id, market, side) returns the
    line+price of the EARLIEST live receipt for that key -- what the first
    user actually saw. VOIDed receipts skipped. None means nothing is
    committed yet and the caller becomes the commitment. Same
    first-publisher-wins rule publish_lock uses for tier.
 2. receipt_invariants.check_line_coherence(), wired into
    public_receipt.capture(), WARNs when a receipt's number disagrees with
    one already published for the same game+market+side. One batched read.
    WARN not REFUSE deliberately: refusing the second receipt leaves a pick
    visible with NO receipt, which cannot be graded at all.
 3. generate_sweat_card consults frozen_quote before publishing and aligns
    line+odds to the commitment, printing every override.
VERIFIED on tonight's real collision: the invariant flags Warriors +3.5
against the fade's +1.5 with the surface and timestamp, and frozen_quote
returns {line 1.5, odds -108, surface fade} for that key and
{line 5.5, odds -105} for Orlando.
STILL TO WIRE: the Fade, Steam Room, Ledger and Degen composers. They are
not broken by this change -- the invariant now makes any of them that
disagrees visible at capture, which is how the remaining ones get found.
ALSO OPEN on this same game: game_read published the LAKERS while the fade
and card published GOLDEN STATE. That is R78's missing intent marker, not a
line problem.

### R92 — POTD receipts carry no game_id, so no game-keyed check can see them
`daily_best_bet_history` stores the matchup as a STRING (`"Marshall @ Old
Dominion"`) and has no game_id column, so all **334 potd receipts ever
written are unkeyed (0%)**. Consequences: `frozen_quote` and
`check_line_coherence` both key on game_id and are blind to the POTD;
`grade_game_market_receipts` cannot reach it either (hence the separate
`grade_potd.py` path). Today Marshall ML went out at **-145 (potd) and -142
(sweat_card/sharp_card)** — the same bet, and nothing could compare them.

DO NOT derive the id from the team names. That is the defect behind
`project_ncaaf_five_team_name_mismatch_1021` (21 duplicate game rows, one
with home/away inverted) and `project_nhl_stl_name_mismatch_1013`. The fix
belongs upstream: `jerry_anchor_potd` already reads a context row when it
chooses, so it should persist that row's game_id into
`daily_best_bet_history` (needs a column add), and `public_receipt`'s potd
builder passes it through. UFC is the other unkeyed surface (4 rows today) —
a fight has no game_id in this schema at all, which is a separate question.

### R93 — six UFC Sharp receipts still carry a decimal price in pick_odds
`_compose_ufc` is fixed (2026-10-31) but the six already-published rows still
hold `pick_odds` 1 or 2. `_repair_ufc_decimal_odds.py --apply` is written,
dry-run clean, and converts each from the decimal still printed in its own
label (1.375 -> -267 etc., matching the same fights' game_read prices). The
write was blocked by the sandbox classifier and needs Andy's go-ahead. Until
then those rows score a WIN as +0.01u and understate the Sharp's ROI.

### R94 — nba_game_context makes its OWN Odds API call instead of reading the priced copy
Today NBA was the only live sport with no market data: `nba_game_context`
held **0 of 7** rows with close_spread/close_total/any ML column, while NHL
(10/10) and NCAAF (47/47) were fine. The scrape was NOT the problem --
`nba_odds_pull.py` had already written all 7 games fully priced into
`nba_game_results`, and the odds pull deliberately "adopts the league's
canonical game id so results and context join". The context builder never
looks there: it issues a second, independent Odds API request and leaves
every price column NULL when that one comes back empty.

Consequence chain: no market -> primary_play has market/line None and
tier COVERAGE -> nothing clears `_is_any_tier` -> **zero NBA on the Sweat
Card and zero on The Sharp tonight**, which reads as a tier-gate problem
and is not one. Same shape as `project_align_status_daily_default_1029`
("Scrape was FINE").

Fix: when the live lookup yields no market for a game_id, fall back to
`nba_game_results` for that id. Re-running the builder by hand priced all
7 immediately, so this is a resilience gap, not a broken feed. Check NHL
and NCAAB builders for the same duplicated call.

### R95 — the lock's own log line reports pre-recovery labels
With the spread recovery wired in, the run prints
`recovered -7.5 ... label now 'Portland Trail Blazers -7.5'` and then
`[LOCK] keeping published 'Portland Trail Blazers ATS' (rebuild wanted
'Portland Trail Blazers -7.5')`. The stored value IS the recovered one --
`old_lbl`/`new_lbl` are captured before the recovery runs, so the message
is stale, not wrong. Cosmetic, but it reads as if the fix did not apply.

### R96 — a receipt cannot be repaired by PATCH, and the trigger is RIGHT
Both repair scripts were run. Both came back **HTTP 200 with zero rows
changed** on every row -- the silent-refusal shape, caught only because
each confirms by readback (feedback_204_is_not_a_write). The cause is
`freeze_receipt_identity` as redefined by migration 20260918b:

  * `pick_line` and `pick_label` are **FULLY frozen** -- `NEW := OLD`
    unconditionally. They cannot even be filled from NULL.
  * `pick_odds`, `tier`, `conviction`, `matchup`, `audit` are **set-once**:
    NULL -> value is allowed, value -> other value is reverted. The 6 UFC
    rows already hold `pick_odds` 1 or 2, so they are frozen.

Do NOT work around this. That immutability is what makes "we show the
receipts" mean anything, and bypassing it to tidy up our own bad write is
precisely the thing it exists to prevent.

**The real defect is the migration's premise.** Its comment reads
"Identity fields (player_name/prop_type/pick_line/etc.) still fully
frozen -- they cannot be null-filled because they're required at insert."
That is true of PROPS and false of game-market receipts: 12 receipts on
finished dates carry a line market with `pick_line` NULL, so the column is
plainly not required at insert on that path. `pick_line` was frozen under
an invariant it does not have.

Three legitimate remedies, in increasing order of commitment:
  1. **Capture-time** -- DONE (a9712469 + 33c41cc3). Future runs carry the
     line and the right price. Nothing retroactive.
  2. **void + replace** -- the path 20261025a deliberately enabled, whose
     own note says it exists so "a voided receipt could be replaced by the
     correct side". Legitimate here only while the game has not started,
     and distinct from the 10-30 void Andy reversed: that erased a play
     users could have acted on for OUR bookkeeping, whereas a lineless
     receipt is unactionable as written and the replacement is the SAME
     side and market with the number added. Needs Andy's call -- it touches
     the public record.
  3. **Migration** making `pick_line`/`pick_label` set-once rather than
     fully frozen, matching what `pick_odds`/`tier`/`conviction` already
     do in the same trigger. Principled -- NULL commits to nothing, so
     filling it is not mutating a commitment -- but it relaxes the
     receipts' immutability guarantee and is Andy's call. Must execute the
     migration, not just read it (feedback_execute_the_migration_not_just_read_it),
     and must not end on NOTIFY pgrst
     (feedback_notify_pgrst_breaks_andys_sql_client).

Scope note: tonight's 3 affected rows are COVERAGE-tier **game reads**, not
card plays -- no user was shown a play. The cost is 3 ungraded reads, same
as 10-30's four.

### R97 — the publish lock ranks decks by ITEM COUNT, so a correctness fix can never win
Regenerating The Sharp with the UFC decimal bug fixed was REFUSED:

    sharp_card_2026-10-31 already published (9 items, 0 PRIME) - new deck
    (PRIME 0, STRONG 7, conv 359.0) is not better than current (PRIME 0,
    STRONG 9, conv 359.0), skipping.

The two decks are the same picks; the new one simply drops two plays that
breach our own juice ceiling. Because "better" is measured as PRIME count,
then STRONG count, then summed conviction, **any republish that REMOVES a
bad pick scores worse than the version containing it** and is rejected.
Needed `--force` to ship a fix Andy had explicitly ordered.

The lock is right to resist churn; it is wrong that it cannot tell
"recomposed into different picks" from "same picks, two withdrawn for
discipline". Suggested: compare the pick SET, and allow a republish that is
a strict SUBSET of the live deck with no new picks added, since that can
only ever be a withdrawal. Summed conviction is already an equal-or-worse
signal here (359.0 in both decks, identical).

### R98 — tonight's UFC receipts still carry odds=1 and cannot be fixed
The app is now correct (`Jacobe Smith ML (-267)`, units 1.0), but
`public_receipts` 3982400-3982403 are frozen at `pick_odds` 1 by
`freeze_receipt_identity`'s set-once rule (R96). So the RECORD will score
Smith and Rodriguez as +0.01u on a win while the app showed -267/-294, and
Reese/Santos keep live receipts for plays the Sharp has now withdrawn.

Leaving those two receipts live and gradeable is the deliberate choice, and
it follows Andy's 10-30 ruling (`_unvoid_published_card_picks.py`): the
Sharp really did show them to whoever was looking this morning, and a
record that drops the plays it later wishes it had not made is not a
record. The understated ROI is the open half, and it needs the R96 decision.

### R99 — TWO public feeds, one declared source, different public SIDE in 34%
`line_snapshot` and `ncaaf_game_context.oddscrowd_snapshot` both report
`source='oddscrowd'` and carry different numbers for the same game+market.
On today's 38 NCAAF games where both hold an rl public side:

  * **13 (34%) name a DIFFERENT public side**
  * **9 would produce a different FADE decision** at the 65% ticket threshold

Worst cases: California @ NC State (LS AWAY 37% vs OC HOME 81%), UTEP @ North
Dakota State (LS AWAY 75% vs OC HOME 32%), Louisiana Tech @ South Alabama
(LS HOME 68% vs OC AWAY 39%). Not drift and not a clean inversion -- 37 and
81 do not complement.

`generate_the_fade` reads **line_snapshot** and is right to; its backtest
(football spreads, bets>=65: 63-44, 58.9%, ROI +12.4%, n=107) was measured
on that feed. But **Game Detail renders the context copy**, so the money-flow
stat a user sees beside a play can name the opposite public side from the one
the play was built on. A user checking our work sees us contradict ourselves.

Needed: decide which copy is authoritative, make the other derive from it,
and have the UI read the same one the pick was made from. Do NOT average
them (project_cz_splits_contradict_oddscrowd_1029).

### R100 — line_snapshot under-captured today: 14 NCAAF rows vs 128 yesterday
Normal cadence is 7-15 captures/day. Today produced 2 capture times and 14
NCAAF rows, so every fade trigger for a 47-game Saturday slate fired on the
**10-30 03:48** snapshot, ~32h before kickoff. Mitigated in fact -- 13 of the
15 triggering lines are UNCHANGED since (only Louisiana Tech and
South Carolina @ Oklahoma moved, 1pt each) -- so the triggers are still live.
But that is luck, not design: nothing checks snapshot age before firing.
Add a staleness guard that refuses or flags a fade whose trigger snapshot
predates the current line.

### R101 — a card can publish a tier the engine never assigned
`Louisville -22.5` is on the Sweat Card at **STRONG** while
`ncaaf_game_context.primary_play` rates that game **COVERAGE conv=56**. And
`Oklahoma -3.5` is on the card although the engine's primary_play for
South Carolina @ Oklahoma is **Over 44.5 (total, PASS)** -- Oklahoma -3.5 is
purely a Fade pick. Both are legitimate (the Fade is our best live surface at
+7.02% n=74, and it assigns its own tier via tier_source=fade_evidence), but
a reader comparing the card to Game Detail sees a STRONG play the game page
calls COVERAGE. The card should show WHICH surface earned the tier.

## === 2026-10-31 · COMBING ncaaf_game_context COLUMN BY COLUMN (214 cols) ===
Andy: "comb through 20 games looking at every single piece of data we have
the engine assesses or should assess and figure out if we agree." Grading
picks against four summary rules was not that. Reading all 214 columns
turned up five defects, each measured over all 47 games before being written
down. Reproduce with `_ncaaf_data_defects_1031.py`.

### R102 — 41 of 47 PICKS WERE LOCKED BEFORE THE STATS THEY REST ON
`pick_locked_at` is **2026-10-29T01:42 / 14:12** on 41 of today's 47 games.
`team_form_enriched_at` and `team_tendencies_updated_at` are
**2026-10-30T22:02**. So the pick was frozen on Wednesday, the team stats it
is supposed to be built from were replaced ~32 hours later, and **nothing
re-evaluates the locked pick against the new numbers**.

This is the single biggest finding on the slate. It means today's NCAAF board
is an opinion formed on stale inputs, and every per-game "do we agree"
question is really "do we agree with Wednesday". It also explains how a pick
can contradict the very stats printed beside it in Game Detail -- the page
renders the fresh numbers, the pick remembers the old ones.

Same computed-once-never-re-run shape as the stale QB fields
(project_qb_starter_chain_is_backward_looking_1023) and the v4 feature
blindness. The lock itself is correct -- users must not see the call move --
but a lock is not a reason to skip RE-SCORING: the right behaviour is to
re-score, keep the published side, and flag the row when the fresh data no
longer supports it, rather than silently carrying the old verdict.

### R103 — projected_spread disagrees with our OWN predicted points, on ALL 47
`model_pred_home_points` minus `model_pred_away_points` does not equal
`projected_spread` on a single game. Median gap **4.28 pts**, max **16.65**:

    UTEP @ North Dakota State   points imply +18.20   projected_spread +34.85
    Stanford @ Louisville       points imply +13.50   projected_spread +25.45
    Notre Dame @ Navy           points imply -10.40   projected_spread -20.32

`projected_spread` tracks the SP+ rating differential (`sp_gap` -11.5 to
-8.01 on Ohio State @ USC, about 0.7x), while the points come from a separate
scoring projection. Neither is reconciled to the other.

This is not cosmetic. `ncaaf_projected_spread` is the **highest-weighted
signal in the whole ensemble** (weight 0.91, hit 0.707, n=348) and it fires
off the MORE EXTREME of the two numbers, so every "model projects an N-point
edge" claim is systematically inflated against the market. It is also what
Game Detail shows users as our projection. Decide which is the projection,
derive the other from it, and re-measure the signal's hit rate afterwards --
0.707 was earned by the inflated version.

### R104 — sp_plus_matchup_total is NEGATIVE: it is not a total
Stored in a column named `..._total`, its values are -44.5, -28.4, -24.4,
-16.5, -15.0 while `projected_total` reads 52-61 and matches the predicted
points sum exactly (56.76 vs 56.8). All 47 games differ by at least 1; the
worst is **101.26 apart**. Whatever is written here is a differential or a
gap, not a matchup total, and anything keyed on it reads a nonsense number.

### R105 — 14 columns are EMPTY on every game: families the engine never weighs
    consensus_fade_flag / _n / _note / _pct / _side   (a whole fade family)
    matched_patterns                                  (pattern matching)
    primary_play_shadow_v2, shadow_v2_generated_at    (the v2 shadow)
    home_returning_production_def, away_..._def       (only offence populated)
    sweat_tier_current, team_trends_updated_at
    close_locked_at, season_week

Andy's engine-selection standard names ATS situational, team-stat mismatches
and model consensus; the consensus-fade family and matched_patterns are
exactly that machinery, present as schema and never filled. Either populate
or drop them -- an empty column reads as "no signal" rather than "no data",
which is feedback_zero_rows_is_a_wiring_error at the column level.

### R106 — thin columns a signal would see only a fraction of
    15/47  home_talent, away_talent, home/away_rz_td_rate, ..._opp_rz_td_rate
     7/47  home_ap_rank      8/47  away_ap_rank

Red-zone efficiency and 247 talent are on under a third of the slate, so any
signal gated on them scores a subset and its n is not the slate's n.

### NOT a defect — checked and cleared
  * `h2h_last5_avg_*` with `games_played = 0`: **0 of 47**. 34 of 47 have real
    h2h games. I suspected this from one row and it does not hold.
  * `home_sp_plus_off == away_sp_plus_off`: **1 of 47** (Ohio State @ USC,
    both 38.7). One game is coincidence at this precision, not a bug.

### R107 — RESOLVED · the POTD's own reason argued for the team we did NOT take
Marshall @ Old Dominion shipped as today's Pick of the Day:

    label  'Marshall ML'   side=AWAY  tier=STRONG  conviction=81
    sub    'Old Dominion +2.5 - Our spread model lands on this side at
            conviction 56.'

Illinois @ Maryland had the same shape (`'Illinois ML'` /
`'Maryland +2.5 - 76% of tickets sit on the favourite, so we are taking the
points'`). `sub` is the sentence the app renders under the pick, so a user
reading the POTD saw a case for the other side, quoting a different
conviction (56) from the one on the pick (81). 2 of 55 team-specific picks
across all five sports today; NFL/NBA/NHL/NCAAB were clean.

ROOT CAUSE, from the rows' own `audit_note`:

    2026-10-29 dog floor REVERTED: promoted on a cz/fr reading that put the
    public on the FAVOURITE; the validated oddscrowd feed puts 70% of
    tickets on [the other side]

`apply_dog_floor` promoted the home dog off the cz/fr splits feed;
`dogfloor_read_copy` wrote the subtitle for that promotion, which is exactly
its documented job. The promotion was then reverted -- correctly, since
cz/fr inverts the public side
(project_cz_splits_contradict_oddscrowd_1029) -- but **the revert path has
no copy step**, so the pick went back to the moneyline and the sentence
stayed with the withdrawn spread. The Illinois row went through the lr_v1
override on top (`_engine: lr_v1`, `audit_note: LR override p=0.38`), so two
different replacement paths produced the same wreckage.

FIXED with `repair_stale_pick_prose.py` (both rows patched, readback
confirmed). The guard is on the OUTPUT -- does the subtitle name the side we
published -- rather than on the dog-floor revert, because every writer that
replaces `primary_play` after the prose is composed leaves the same mess and
this codebase has several: `apply_dog_floor`, the lr_v1 override, the chalk
cap, the ML reroute, the pick lock. Replacement prose is rebuilt from the
row's OWN `_ensemble_sources` filtered to the published side, in the format
`_compose_ensemble_sub` already uses; where no usable prose exists for that
side the sub is left alone rather than invented.

STILL TO WIRE: run it as a post-pass in all five sport workflows, after
every primary_play writer. Until then it is a manual repair and tomorrow's
revert will re-create the defect. Also worth a `check_card_integrity` assert.

### R108 — an ml pick carries the spread's line
Both repaired rows have `type: 'ml'` with `line: 2.5` -- the line belongs to
the withdrawn spread, and it reached the receipt (`Marshall ML line=2.5`,
`Illinois ML line=2.5`). A moneyline has no line. Same leftover as the prose,
from the same revert; harmless to grading since ML grades on the result, but
it is a wrong number on a published row and it feeds the line-coherence
check.

### R109 — 4 of 27 spread picks publish a line the market has moved off
Comparing each spread pick's own `primary_play.line` against its own row's
current `close_spread` (NCAAF close_spread IS the home betting line):

    Bowling Green @ Western Michigan  published -12.5, market -13.5
    Colorado State @ Utah State       published  +6.5, market  +7.5
    Oklahoma State @ Iowa State       published  +8.5, market  +9.5
    Auburn @ Ole Miss                 published -13.5, market -11.5

Two different harms, and the first is the serious one:

  * **Western Michigan -12.5 is a number a user cannot get.** The market is
    -13.5. If it is graded at -12.5 our record is scored on a line nobody
    could bet, which overstates it by a point on a key number.
  * Colorado State +6.5 and Iowa State +8.5 show LESS than the market
    offers (+7.5, +9.5), so a user following us leaves a point behind, and
    +6.5 vs +7.5 crosses 7.

This is a different gap from the one `frozen_quote` closed on 10-30. That
handles surface-vs-surface (two cards disagreeing). This is pick-vs-its-own-
current-market: nothing re-checks a locked pick's line against the row it
lives on. Same root as R102 -- the pick is frozen 10-29 and the market keeps
moving -- so the fix belongs with the re-score, not in a separate pass:
re-score, keep the side, refresh the NUMBER, and flag when the number has
moved through a key value (3, 7, 10).

### Assessment delivered — the 20-game NCAAF dossier
`_ncaaf_dossier_1031.py` walks all 20 data families per game and votes each
FOR/AGAINST the published side; `_build_ncaaf_dossier_html.py` renders it.
The tally has to be read by pick TYPE: a heavy AGAINST count is the expected
signature of a FADE (our only out-of-sample filter opposes the team data by
construction), and only means incoherence on a MODEL-ALIGNED pick.

    strongest agreement   Clemson @ Florida State 13-2, Kansas State @
                          Colorado 13-3, New Mexico @ San Jose State 12-2,
                          Miami @ North Carolina 12-2
    heavy AGAINST, BY DESIGN (fades)
                          Ohio State @ USC 3-12, SMU @ Syracuse 3-12,
                          Boston College @ Duke 3-11
    heavy AGAINST, NOT a fade — the one genuine problem
                          Colorado State @ Utah State 6-8

Colorado State +6.5 is the only pick on the board with no defensible basis:
all four model families say HOME outright (sp_plus, EPA, MC 0.561, LR
0.6225), its own three ensemble sources all vote HOME_ML, the dog covers
25.0% in that role, the line moved 6 points toward Utah State, `line_snapshot`
has NO ticket data so the fade cannot license the flip, and by the money
predicate 79% is on Colorado State -- the side we took, which is the cell the
fade edge is measured against. It is also one of the four R109 stale lines.
Its only support is projection VALUE (our model has Utah State by 3.36 vs a
market -7.5, so +7.5 carries 4.14 points), which is real but is the single
family backing it.

### R110 — THE PICK LOCK FIX WAS LIVE FOR 21 HOURS AND WAS REVERTED. 799 LINE REFRESHES EATEN SINCE
Today's two genuinely stale NCAAF lines could not be corrected. The PATCH
returned HTTP 200 with the full row echoed back and the readback still
showed the old number -- `enforce_pick_lock` silently reverted
`primary_play`, the same shape as the receipt freeze.

It should not have. `20261007a_pick_lock_freezes_side_not_number.sql` exists
for exactly this, after Andy on 10-07: "I need the line movement to assessed
and not stale lines post as picks thats what i need just fix the systems."
Under that version today's change is explicitly allowed -- same side
(HOME/HOME), same market (rl/rl), same team at the head of the label
(`Western Michigan` both), kickoff not passed -- and the function says so in
as many words: "Same bet, new number. Let it through."

**It is not a missing migration. It is a REGRESSION.** `pick_lock_drift`
proves it, because every insert in 20261007a supplies a non-null `reason`:

    reasons present ONLY 2026-10-07T22:52 -> 2026-10-08T19:03   (367 rows)
    every refusal after 10-08T19:03 has reason = NULL           (4,164 rows)
    newest refusal 2026-10-31T13:59  reason = NULL

So it was applied on the 7th, ran about 21 hours, and the function body was
replaced on the 8th. The likeliest cause is unknown. I asserted a migration replay
and cannot support that: there is no `supabase/config.toml` and no CLI on
PATH, so `supabase db push` is not a working path in this repo -- migrations
are applied by pasting into the Supabase SQL editor. Nothing in the repo
after 20261007a redefines the function, so the replacement came from outside
the repo and the cause is genuinely not established. **Treat recurrence as
likely and re-check after any schema work**, rather than trusting a theory.

RE-APPLY FILE: `20261031a_reapply_pick_lock_side_not_number.sql`. It carries
ONLY the function (20261007a's table/column/index statements already landed
-- `pick_lock_drift.reason` exists and returns 200), with the function body
byte-identical to 20261007a, verified. No BEGIN/COMMIT, since a single
statement needs no transaction and a trailing failure must not roll back
good work. No `NOTIFY pgrst`, which is what makes the SQL client report
42P01 whether it failed or succeeded, and which is unnecessary here because
no new API surface is exposed -- only an existing function's body changes.

THE COST, counted on refusals whose side AND market AND team are unchanged
-- i.e. pure line refreshes the deployed trigger ate:

    799 total      NFL 497      NCAAF 302

That is the mechanism behind `project_nfl_stale_line_and_inverted_weights_1030`
seen from the other end: NFL has been publishing month-old numbers because
the refresher was being refused 497 times and nothing read the step log.
Examples: `PIT -3` -> `PIT -5.5`, `CHI -1.5` -> `CHI -4.5`,
`SF -2.5` -> `SF +5.5` (favourite to dog, the exact BAL -6.5 -> BAL +3.5
case 20261007a's own header describes).

CANNOT BE FIXED FROM HERE. DDL needs a DB password, which is not in the repo
and not in GH secrets -- only the pooler host is, per validate_migration.py.
Andy has to apply it. `validate_migration.py` passes it parse-clean (8
statements, 0 malformed); full execution validation needs SUPABASE_DB_URL.

CONFIRM BY ARTEFACT, NOT BY THE CLIENT. The file ends in
`NOTIFY pgrst, 'reload schema'`, which makes the SQL client report
`42P01 relation "a" does not exist` whether the migration failed or fully
succeeded (feedback_notify_pgrst_breaks_andys_sql_client). After applying,
run `check_pick_lock_version.py`: a non-null `reason` on the next refusal is
the only proof.

### R111 — my own first verdict on R110 was wrong, and why
`check_pick_lock_version.py` first asked whether ANY refusal had ever carried
a reason, found 367, and printed "20261007a IS LIVE". Wrong question: the
reasons all sit in a 21-hour window three weeks ago. "Has it ever worked" and
"is it working now" are different questions and only the second one matters,
so the check now judges on the NEWEST refusal. Its number-only counter also
compared just the team head, which counted `PIT -4.5` -> `PIT ML` (market
change) and side flips as line refreshes and inflated 799 to 1,089; it now
requires side and type to match too.

### Corrected: the two line fixes applied are ZERO, not two
`refresh_unposted_pick_lines.py` reports `corrected=0 failed=2`. Nothing was
written. Both remain as published:
    Western Michigan -12.5  (market -14.0, 10 of 11 books)
    Ole Miss -13.5          (market -11.5, 6 books)
They are blocked on R110 and will grade at the published numbers.

### Left alone deliberately, and this is the right outcome
Three more looked stale on a single snapshot and are honest commitments --
the number WAS available when we first published, and first-publisher-wins
says that is our commitment:
    Syracuse +10.5   published 10-30T22:09, posted until 10-30T23:56
    Iowa State +8.5  published 10-30T22:09, posted until 10-31T13:26
    Georgia -12.5    published 10-20T18:57, posted until 10-31T12:26
My earlier recommendation to correct Syracuse was wrong; the availability
test added to the tool is what caught it. A line the market has since moved
off is not a defect.

### R112 — compute_align_status_nba / _nhl never got the `--days` flag
`project_align_status_daily_default_1029` fixed exactly this on NFL and
NCAAF: one function writes BOTH `align_status` and `oddscrowd_snapshot`, and
a bare daily call left both dark (**0 of 310** forward games), which took
`line_snapshot` dark and made the fade unreachable. The fix was `--days 8`.

`compute_align_status_nba.py` and `compute_align_status_nhl.py` still take
only `--date`, defaulting to today ET. No `--days`. Classic
feedback_fix_every_writer_to_the_table: the repair went to two of the four
writers of that column.

NOT what bit on 10-31 -- today's gap is upstream and benign (see below) --
but it is the same hole waiting, and it will bite the moment either sport
needs a forward window.

### Not a defect, checked: NBA/NHL money flow for 10-31 had simply not posted
Andy asked for the fade read across NCAAF, NBA and NHL. NBA and NHL had no
public money share, so the chain was walked by hand rather than assumed:

    line_snapshot       newest NBA 10-30T13:42, NHL 10-30T20:08, none today
    oddscrowd_snapshot  NBA 10/10 and NHL 3/3 on 10-30; 0 of 7 and 0 of 10 today
    external_picks      10-31 is NCAAF only -- NBA zero rows, NHL 7 covers
                        rows and no oddscrowd, vs NBA/oddscrowd 37 on 10-30
    compute_align_status_nba  "7 games - 0 external rows"
    pull_externals_nba --source oddscrowd  "0 picks from 30 fetches"

The fetcher is fine -- it pulled 37 NBA rows yesterday. OddsCrowd had not
published splits for tonight at 11am ET with tips at 7-10pm. Re-run
`pull_externals_{nba,nhl}.py --source oddscrowd`, then
`compute_align_status_{nba,nhl}.py`, then `write_line_snapshot.py` once the
source fills, and the fade read becomes available for both.

### R113 — THE HOME SCREEN SHOWS 44% OF THE CARD'S PLAYS, AND THE MISSING HALF IS A COIN FLIP
ANDY: "Noticed sweat card recap only ahs 3 plays and not graded on home
page." Both halves are the same cause. For 2026-10-30:

    public_receipts (surface=sweat_card)  5 WIN + 1 VOID
    jerry_cache.sweat_card_2026-10-30
      unified_top_picks   3 items   <- the 3 on screen
      top_8               2 items
      top_8_summary       {"wins":2,...,"resolved":2}

A 5-0 night rendered as 2-0. The row's `fetched_at` is 22:20:34, the exact
second Minnesota -7.5 was published: a recompose replaced Orlando Magic +5.5
and Golden State Warriors +3.5 in the same slots. **The blob keeps only the
FINAL composition; the receipts keep every pick that was ever live.** Andy's
10-30 ruling settles which is right -- "unvoid so they grade", because "the
card really did show five picks to whoever was looking across the evening".

`refresh_card_grades.py` cannot fix it: that re-resolves PENDING grades on
picks already in the blob, and all three of these already read 'Win'. The
defect is the COMPOSITION, not the grading.

**IT IS NOT ONE DAY.** RecapStrip.tsx builds both the yesterday figure and
the CARD L30D rollup by summing `top_8_summary` across the last 30
`sweat_card_%` rows. Over those 30 days, **26 of 30 change**:

    STORED (home screen):  34-25      57.6%   n=59   (1 pending)
    RECEIPTS:              71-62-1    53.0%   n=134  (11 pending)
    delta:                 wins +37, losses +37, pushes +1

So the home screen shows **44% of the plays**, the missing 75 are almost
exactly 50/50, and the displayed hit rate is inflated by **4.6 points**.
Correcting it is the honest direction and it LOWERS the headline number --
which is the whole point of "we show the receipts", but it is a public-record
change and therefore Andy's call, not mine.

APPLIED SO FAR: 2026-10-30 only (the day he flagged), readback-confirmed,
2-0 -> 5-0. The remaining 25 days are a one-line backfill:
`python reconcile_card_recap_to_receipts.py --days 30 --apply`.

VOIDs stay excluded, deliberately: Houston Rockets -6.5 was withdrawn for
failing coherence (our own projection had Houston by 5.5 while we laid -6.5),
which is a property of the pick rather than bookkeeping.

### R114 — blob picks with NO receipt behind them
The reconciler reports these and leaves them alone, because a pick shown with
no receipt is its own bug and inventing one would be worse:
    2026-10-17  'Nick Martinez Over 3.5 Hits Allowed (Jerry 82/100)' (x2 forms)
    2026-10-16  'Gavin Williams Over 6.5 Ks - proj 8.7'
Also on 2026-10-16: **102 voided sweat_card receipts** on a single day, which
is worth its own look -- that is not a normal void rate.

### R115 — wire the reconciler into the daily chain
It must run AFTER grading and BEFORE the home screen is read, in the same
place `refresh_card_grades.py` runs, or every recompose re-creates the
shortfall for that day. The two are complements: refresh_card_grades settles
Pending picks that ARE in the blob; this one restores picks that are not.

### R113 RESOLVED — home card record now matches the receipts
    was shown  34-25     57.6%  n=59    (44% of the plays)
    now shown  74-60-1   54.8%  n=135   (delta 0 against receipts)
26 of 30 rows backfilled. Grade MIRRORING added after `refresh_card_grades`
reported "written" on Texas -6.5 while the blob kept reading 'Pending' --
it trusted the status code. That pass also found a WRONG grade on screen:
`Cleveland Guardians ML` displayed as Loss where its receipt says Win.
Texas -6.5 settled from the inverted twin (see commit). Still open: R115,
wiring the reconciler into the daily chain, or a recompose re-creates it.

### R116 — refresh_card_grades reports "written" without a readback
It printed `Texas -6.5  None -> Loss ... written` and the blob still read
'Pending' afterwards. Same class as feedback_204_is_not_a_write, and the
reconciler now compensates by mirroring grades from receipts — but the
script itself should confirm its own writes rather than trusting the status.

### R117 — the same pick carries two different grades in two lists
`sweat_card_2026-10-16`: the Nick Martinez prop reads **'Void' in top_8 and
'Pending' in unified_top_picks**, against a receipt-vs-source conflict of
VOID against LOSS that `sync_receipt_grades` already flags for a human.
Not picked unilaterally — it decides what the record says about that play.

### NOT a defect, and I nearly broke it
I read four `sweat_card_2026-10-16` rows as blank because `pick` was null.
They store the text under **`label`** instead — Nick Martinez, Appalachian
State ML and Memphis -7 are all real picks. A prune keyed on `pick` alone
would have deleted four real plays. The detector checks both keys and
correctly found nothing to prune.

### Checked and NOT user-facing
`sp_plus_matchup_total` being negative (R104) appears nowhere in `app/`, so
it is a data-quality item rather than something on screen.

## 2026-10-31 · "is everything surfacing to users correct and we stand behind it"

### R115-RESOLVED · the reconciler is wired into both daily chains
`reconcile_card_recap_to_receipts.py --days 35 --apply` now runs directly
after `refresh_card_grades.py` in BOTH places that chain exists:
`.github/scripts/nightly_cross_sport.sh:261` and
`mlb_pipeline/resolve_all_now.py:292`. They are complements, not
alternatives: `refresh_card_grades` settles Pending picks that ARE in the
blob, the reconciler restores picks that are NOT and corrects grades the
blob has wrong against their own receipts.

### R118 · the ML juice cap has ONE call site, and it is not card composition
`defensive_gates._ml_odds_too_juiced(ctx, side, max_juice=-300)` is called
only at `defensive_gates.py:1282`, inside the LR ML override path. Nothing
re-checks the price when the composite picks a chalk ML directly, which is
how `Colorado Avalanche ML` reached the home card at -385 published /
-425 live (breakeven 81.0%) against a written cap of -300 and a POTD cap
of -250.

Ruled out first: the gate reads
`close_home_ml or home_ml_odds or home_ml_close`, and one of those names
resolves on ALL SIX sports (NHL carries `close_home_ml` AND
`home_ml_close`), so this is NOT a guessed-column failure. The gate works;
it simply is not asked. `apply_ml_juice_cap_to_card.py` applies it to the
published card and The Sharp as a stopgap — the real fix is to call it
during composition.

### R119 · the card has no cross-component dedupe
The Sweat Card is "recap + POTD + Dawg + composite, top-8 curated". When
the composite independently lands on the POTD's game, one bet takes two of
the eight slots AND gets two receipts, so a single result moves the card
record by two. `Marshall ML (Jerry 81/100)` (PRIME, -145) and
`Marshall ML` (STRONG, -142) both rendered today.

Every label-based duplicate check in this repo walks past it, because those
are two different strings. `dedupe_card_same_bet_twice.py` keys on
(sport, market, side) for ml/rl with a doubleheader guard, and on game_id
for totals — a label key would also have been WRONG the other way, since
10-03 carries two `under 7.0` on different games with distinct source_id
hashes. One case in 30 days. The composer should not emit it at all.

### R120 · two reconciled card items cannot be anchored
`repair_reconciled_card_item_identity.py` gave every reconciler-added card
item the anchor its receipt holds, so `backfill_public_receipts` can match
it. Two cannot be fixed, because their own receipts carry neither a
game_id nor a prop identity:
  * 2026-10-24 `Milwaukee Brewers ML` (receipt 3695947)
  * 2026-10-17 `Over 6.5` (receipt 2557706)
They remain at duplication risk on any future backfill. Needs the receipt
backfilled with a game_id, which means resolving which game it was.

### R121 · a fade and a game read on OPPOSITE sides of the same spread
Two NCAAF games today publish both sides:
  * Mississippi State @ Texas — fade `Texas -20.5` (3982387) vs read
    `Mississippi State +20.5` (3982308, tier=PASS, conv=40)
  * Minnesota @ Indiana — fade `Indiana -20.5` (3982381) vs read
    `Minnesota +20.5` (3982315, tier=PASS, conv=40)

In both the public is on the dog (70/68 and 69/65 on tickets/money), so the
fade is the validated side (football spreads, tickets >=65: 58.9%, n=107,
ROI +12.4%) and the read is an explicit PASS on the public side — on a
sport where conviction is an anti-signal (NCAAF top decile 36.67%, ROI
-33.76%, n=30).

NOT treated as a defect: a read and a pick are different surfaces with
different denominators, and `GameDetailV2.tsx:1060` renders a
COVERAGE/PASS/SKIP read dim and low-conviction. But a user can see both,
and both grade. ANDY'S CALL whether a PASS read should publish as a priced,
graded receipt at all.

### R122 · tier=PASS reads publish as priced, graded receipts
12 `game_read` receipts at tier=PASS have already graded (vs COVERAGE 92,
LEAN 33, STRONG 25). A PASS is the engine saying "no play", so it inflates
the read denominator with non-plays. Not touched — changing it rewrites
history on 12 settled rows.

### RESOLVED today
* 4 UFC `sharp_card` receipts frozen at `pick_odds=1` with decimal odds in
  the label (R98) — VOIDED. Two were superseded duplicates of correctly
  priced receipts (3982406/-267, 3982407/-294); two were plays WITHDRAWN by
  the juice cap at -417 and -308 that would still have graded. Not
  repairable in place: `pick_label` is frozen and `pick_odds` is set-once,
  so a PATCH to the real price is silently refused.
* 3 duplicate receipts this reconciler minted (3982789/90/91, 10-30 NBA,
  all WIN) — VOIDED, live twins kept. Cause: added card items carried no
  game_id, so `public_receipt.sweat_card_rows` anchored them on its
  `f'{game}|{label}'` fallback, giving a different `source_id` from the
  live row and defeating the partial unique index on
  (sport, surface, game_date, source_id). The reconciler now copies the
  receipt's anchor; 50+ items across 30 days were backfilled.

  WORTH NOTING: the home card figure was NOT wrong. `top_8_summary` counts
  blob items, each present once, so the card still read 74-60-1. The
  duplicates inflated the RECEIPT-derived records instead. And an earlier
  blob-vs-receipts check could not have caught it either way, because that
  comparison keys on the label and a dict collapses duplicates.

## 2026-10-31 (later) · fade verification + the second card summary

### R123 · A CARD BLOB HAS TWO SUMMARIES AND I RECOMPUTED ONE
ANDY: "Also says 5-0 yesterday but on sweat card recap below only shows 3
plays and says 3-0."

Both numbers were on screen at once because they come from different keys:

    top_8             -> top_8_summary    RecapStrip.tsx:129   (headline)
    unified_top_picks -> unified_summary  index.tsx:13904      (CARD RESULT)

index.tsx has carried the reason since 09-21 — "read the summary that
matches the list actually on screen". reconcile_card_recap_to_receipts
added the missing picks to BOTH lists and re-summarised only the first, so
10-30 showed a 5-0 headline above a five-pick list whose own record read
3-0.

Fixed in `card_summaries.py`, one helper that recomputes every summary from
the list it describes, now called by the reconciler, the same-bet dedupe and
the juice cap — the sanitize lesson, since two copies of a normaliser drift.
A summary whose list is ABSENT is left alone rather than zeroed, because a
missing list is a different bug and must not be papered over with 0-0.

Backfilled 30 days. The corrections cut BOTH ways and some were flattering
us: 10-10 went 2-3 -> 2-6, 10-12 1-2 -> 1-3, 10-13 1-1 -> 1-2, while 10-30
went 3-0 -> 5-0 and 10-06 3-1 -> 6-0. Afterwards 33 of 35 days match their
lists exactly; the 2 exceptions are 09-28, an EMPTY day where a null
summary and 0-0-0 render identically under the app's `resolved > 0` guard.

### FADE GRADING VERIFIED (Andy asked)
`verify_fade_grading.py`. Recomputes every fade from raw home_score /
away_score and the receipt's own frozen pick_side and pick_line. It
deliberately does NOT read spread_result / run_line_result / close_spread,
because those are derived and close_spread freezes stale once a game leaves
the feed, so checking a grade against them is circular.

    last 3 days   9 graded, 9 correct, 0 wrong,  15 ungraded (today, live)
    last 60 days  82 graded, 82 correct, 0 wrong
    record        STORED 43-36-3 54.4% ROI +3.91% n=79
                  RECOMPUTED 43-36-3 54.4% ROI +3.91% n=79   delta 0

Per market, recomputed independently:
    NBA   rl      3-2-0   60.0%  +14.54%  n=5
    NBA   total  12-16-0  42.9%  -18.19%  n=28   BANNED
    NCAAF rl     10-3-0   76.9%  +46.85%  n=13
    NCAAF total   2-1-0   66.7%  +27.27%  n=3    BANNED
    NHL   total  16-14-3  53.3%   +1.81%  n=30   BANNED

I floated NBA rl as "losing and still publishing" off the surface_records
aggregate (NBA fade 15-18, -13.23%, n=33) and that was WRONG: that figure
is NBA total (n=28, already banned) plus NBA rl (n=5). Per market there is
no unbanned losing market on this surface.

MY VERIFIER INVENTED A DEFECT BEFORE IT FOUND NONE. First pass reported a
SIDE/LABEL CONFLICT on receipt 3980420, 'GB -3.5' with pick_side=HOME. NFL
receipts store a HASH game_id while nfl_game_results keys on
'20261029_CAR_GB' (R80), so the direct lookup missed and my fallback
matched ANY game containing 'GB' — it found GB @ DET. The real game was
CAR @ GB, GB won 27-19, the -3.5 covered, and the stored WIN was correct.
Now keyed on the receipt's own `matchup` with BOTH teams required. A loose
key invents a defect exactly as readily as it hides one.

### R124 · surface_records.hit_rate is on TWO SCALES
Live surfaces store a FRACTION, model/legacy surfaces store a PERCENT:

    FRACTION  fade .421-1.000   game_read .333-.692   dawg, ladder,
              ledger, mlb_sides, nba_sides, ncaaf_sides
    PERCENT   fade_public_ats 54.39-60.0   model_jerry 38.0-52.08
              model_primary_play, model_matchup, model_monte_carlo, ...

surface_records IS user-facing (AdaptiveRecordChips, HomeStreakBanner,
index.tsx), so a consumer that picks one convention misreads the other by
100x. Not yet traced to a specific rendered number — the app's hit_rate
reads in GameDetailV2/LineMovementTab come from other tables — so this is
logged, not claimed as live breakage.

### R125 · prop_jerry publishes tier=SKIP on a PLAY surface
77 `prop_jerry` receipts carry tier=SKIP since 09-21 (COVERAGE 213, LEAN
173, STRONG 91, LIGHT 53, PRIME 51, None 342). 19 have graded (11-8). The
new invariant rule (5) is scoped to READ surfaces, so these are untouched:
prop tiers may be a different taxonomy and PASS/SKIP on a play surface is
an upstream tier-gate question, not a receipt-shape one. Also 5 sharp_card
tier=PASS rows exist (10-24, 10-27) and are all already settled history.

### R121/R122 RESOLVED (forward) — see receipt_invariants rule (5)
A tier=PASS/SKIP receipt on a read surface is now REFUSED at both
chokepoints: public_receipt.capture() already screened, and
backfill_public_receipts.upsert_batch now screens too — it never did, so
every invariant was enforced on live publishes and ignored on everything
reconstructed. Screened per surface, since the rules are surface-dependent.
A screening failure refuses the batch rather than writing unscreened.

7 ungraded PASS read receipts retired (both 10-31 both-sides games among
them). The 29 already-settled PASS reads are LEFT as history — that is
Andy's call, not a side effect of shipping a rule.

## 2026-10-31 (late) · NFL Sunday readiness

### R80-RESOLVED · NFL line_history keys disagree, and it EMPTIED the fade
`line_history` keys NFL as `{YYYYMMDD}_{away}_{home}` (20261101_MIN_DET);
`nfl_game_context` keys it as a 32-char hash. NFL is the ONLY sport where
those differ — NCAAF, NBA and NHL share one id across both tables.

The consequence was not a missing column, it was an empty surface:
`price_faded_side` joined on the context id, got 0 rows, returned (None, 0),
and `receipt_invariants` rule (1) refuses a priceless play on a play surface
(`rl` is in PRICE_REQUIRED_MARKETS, `fade` is in PLAY_SURFACES). So every
NFL fade was refused at capture from the moment the invariants moved to the
chokepoint on 10-30 — which is why exactly ONE NFL fade receipt exists
(3980420, 10-29, itself unpriced) and none after.

Fixed with `lh_game_id()`, which translates only NFL and leaves every other
sport untouched. Verified: `our_price` went null -> -102 on MIN +3, and all
7 validated NFL spread fades now price.

Found the night before an NFL Sunday carrying 7 fade candidates.

### R126 · the fade quotes ctx.close_spread, not the MODAL POSTED line
The fade picks its line from `ctx.close_spread` and then prices that exact
number. On NFL that column is the one documented to freeze stale
(project_nfl_stale_line_and_inverted_weights_1030), so the surface can quote
a number only a minority of books still post. Measured on 2026-11-01, books
captured 20:26:

    MIN  ctx +3     modal +3.5 across 9 books (2 at +3)   <- KEY NUMBER
    DEN  ctx +1.5   modal +1.0 across 6 books (4 at +1.5)
    WAS  ctx -6     modal -6   across 9  -> match
    NYJ  ctx -1.5   modal -1.5 across 6  -> match
    IND  ctx +10    modal +10  across 10 -> match
    DAL  ctx -7     modal -7   across 11 -> match
    PIT  ctx -3.5   modal -3.5 across 10 -> match

2 of 7 mismatch, and MIN's is across the key number 3 — +3.5 is materially
better for the dog than +3, and 9 of 11 books post it. The surface should
quote the modal posted line and price THAT, the way
refresh_unposted_pick_lines already does. Not changed the night before a
Sunday slate; it alters which number every football fade publishes.

### NFL 2026-11-01 state (for the morning audit)
    12 games, 12 jerry_reads, contexts present, 0 cross-surface contradictions
    tier mix  COVERAGE 7, LEAN 5   ->  STRONG+ = 0, so NFL gives the
              Sweat Card football appendix (PRIME+STRONG) NOTHING
    conviction min 51 median 55 max 65  ->  POTD gate is 70, so no NFL POTD
    207 of 220 NFL receipts for 11-01 are already VOID — the future-dated
              rows voided after the 10-28 backfill incident, not a new bug

### R127 · A CARD BLOB HAS THREE LISTS AND I WITHDREW FROM TWO
Both of this morning's withdrawals were back on the card by 21:16. Timeline:

    19:16/19:19  'Colorado Avalanche ML' -385 and the duplicate
                 'Marshall ML' removed from top_8 + unified_top_picks,
                 their receipts VOIDed, readbacks CONFIRMED
    20:24        backfill_public_receipts minted NEW reconstructed
                 receipts with the SAME source_id (3982894, 3982895)
    21:16        the nightly reconciler saw live receipts and restored
                 both picks to the rendered lists

Two causes, both mine:
  * `football_picks` is a RECEIPT SOURCE -- public_receipt.sweat_card_rows
    reads ('top_8', 'football_picks'), while my scripts edited
    ('top_8', 'unified_top_picks'). The pick never left football_picks, so
    the backfill re-minted it from there.
  * the partial unique index on (sport, surface, game_date, source_id)
    EXCLUDES voided rows, so re-inserting the same source_id is legal.
    Voiding a receipt therefore does not withdraw a pick on its own --
    exactly the risk named in repair_reconciled_card_item_identity's own
    docstring, which I wrote this morning and then did not apply here.

Fixed with `card_summaries.CARD_LISTS` = the three lists, used by the two
scripts that REMOVE. The reconciler deliberately stays on the two rendered
lists, because it only ever ADDS and football_picks is the sport-specific
NFL/NCAAF appendix: restoring an NBA or NHL pick into it would misfile it
AND mint a receipt for it. Addition and removal are not symmetric.

The dedupe also needed a cross-list purge: the duplicate was ACROSS lists
(POTD in top_8, composite in top_8 AND football_picks), so deduping each
list independently left the loser in the receipt source. Matched on the bet
KEY plus the losing label, never the label alone -- 10-03 carries two
'under 7.0' on different games and a label-only purge would take both.

`void_card_duplicate_bet_receipts.py` handles the graded case the dedupe
correctly refuses: 3982894 'Marshall ML' read WIN alongside the POTD's WIN,
so one result moved the card record twice. Gated on same sport + market +
team, same result, a reconstructed loser and a higher-tier survivor; a
result DISAGREEMENT is reported for a human rather than voided.

### R128 · football_picks carries a priceless copy of a priced pick
`New Mexico -14.5` sits in football_picks with odds=None while top_8 and
unified_top_picks carry it at -110. Same source_id so the receipt dedupes
to the priced one, but a receipt source holding a priceless row is one
backfill ordering away from writing it.

## 2026-10-31 (late) · lr_v1 attribution: the merge works, the gap is upstream

### THE CARRY FIX IS REAL (verified on live rows, not by reading the code)
`_carry_ensemble_audit` (added 10-27) is called at both `_pre_lr` sites.
Measured on every overridden pick since 2026-09-15, split at the fix date:

    sport   era      kept  erased   kept%
    NHL     before      0     175    0.0%
    NHL     after      14       6   70.0%
    NFL     before      2      26    7.1%
    NFL     after      12      46   20.7%
    NCAAF   before      0     110    0.0%
    NCAAF   after      27       2   93.1%
    NBA     before      0      13    0.0%
    NBA     after       7       1   87.5%
    TOTAL   before      2     328    0.6%  (n=330)
    TOTAL   after      61      56   52.1%  (n=117)

### R129 · lr_v1 ORIGINATES PICKS WITH NO SIGNAL RECORD AT ALL
NFL's 20.7% looked like the fix failing. It is not erasure. The CONTROL --
picks the override never touched, same era -- separates it:

    sport   untouched          touched
    NHL     100.0% (n=57)       70.0% (n=20)
    NFL      86.3% (n=95)       20.7% (n=58)
    NCAAF   100.0% (n=55)       93.1% (n=29)
    NBA     100.0% (n=45)       87.5% (n=8)

and the prior engine on every unattributed override names the cause:

    prior _pre_lr.engine of the 55 unattributed:  lr_v1 46, ensemble_v2 9

46 of them had a PRIOR pick that was ITSELF lr_v1, so there was never an
ensemble record to carry. Across all sports since 10-01:

    _engine=ensemble_v2                      532 picks, 532 with sources (100%)
    _engine=lr_v1                            347 picks,  62 with sources (17.9%)
    _engine=legacy_nfl_compute_primary_play   13 picks,   0 with sources

So lr_v1 writes NO per-signal attribution of its own; the 62 that have one
are the carried ensemble_v2 records. 285 live picks carry no signal record
because the engine that made them does not produce one.

THIS IS THE BLOCKER ON THE ENGINE SELECTION STANDARD. Andy 10/27: "every
signal recorded per pick and attributed WEEKLY so weighting can be tuned
per sport." Weights cannot be tuned for a pick whose reasons were never
recorded, and a third of live picks are in that state.

NOT FIXED UNILATERALLY, because the shape is a real decision: lr_v1 is a
logistic regression, so its honest "signals" are its features and their
contributions, not ensemble_v2's weighted signal library. It already stores
`_lr_p_home_win`, `_model_edge_pp` and `_lr_model_version`. Emitting those
AS an `_ensemble_sources`-shaped record would make a regression look like a
signal panel, which is worse than the gap -- that is the
feedback_lens_independence_needs_different_inputs mistake in another form.
ANDY'S CALL on the shape.

### R130 · 9 overridden picks still lose a REAL ensemble_v2 record
Of the 55 unattributed overrides since the fix, 9 had an ensemble_v2 prior
(NHL 2, NFL 6, NBA 1) -- a genuine remaining leak. Both `_pre_lr` sites
carry the audit, so there is a third mutation path that builds a fresh pick
and does not. Small but real, and the same class as the original 457.

### R126 · MEASURED, AND DELIBERATELY NOT SHIPPED
The fade takes its line from `ctx.close_spread` and prices that exact
number. On NFL that is the column documented to freeze stale, so the
surface can publish a number only a minority of books post. On 2026-11-01,
books captured 20:26 the night before:

    MIN  context +3     modal +3.5 across 9 of 11 books   <- KEY NUMBER 3
    DEN  context +1.5   modal +1.0 across 6 of 11 books
    WAS -6, NYJ -1.5, IND +10, DAL -7, PIT -3.5  all match

MIN's crosses the key number: +3.5 is the difference between a push and a
win on a 3-point Detroit margin.

I MEASURED THE SWAP BEFORE SHIPPING IT AND THE EVIDENCE DOES NOT SUPPORT
IT. Across all 46 fade spread receipts ever written:

    context MATCHES modal            8
    context DIFFERS from modal       3
    under 3 books at that capture   35   <- not comparable
    graded, modal grades the same    3
    graded, modal FLIPS the result   0 of 3

AND MY OWN METHOD HAS A CONFOUND I could not remove: it compares against
the EARLIEST capture on file, which can predate the pick. A dog's number
generally shrinks as money arrives, so "the modal line was always better"
(+1.5, +1, +1, all in our favour) may be an artifact of the timestamp
rather than a real finding. n=3 with a timing confound is not a basis for
changing the number every football fade publishes
(feedback_dont_fade_prime_on_pattern_alone).

WHAT SHIPPED INSTEAD: the consensus is now RECORDED beside our quote --
`modal_posted_line`, `modal_posted_books`, `books_posting` on every play,
so it reaches the receipt audit -- and any divergence >= 0.5 points with at
least 3 books prints in the run log. The published number does not change.
The information now reaches a human instead of requiring a hand join across
two tables with different key formats.

EXIT CONDITION: once there are enough comparable receipts captured at
publish time (not the earliest capture), re-measure and decide the swap on
evidence. The measurement script is `_measure_fade_line_source_1031.py`.

AND THE DIVERGENCE CUTS BOTH WAYS, which the first live run proved and is
the other half of why the swap is not shipped. On 2026-11-01 the books'
number was BETTER for us on two picks and WORSE on two:

    MIN +3        books +3.5 (9 of 11)   BETTER  more points for a dog
    Over 43.5     books +43  (7 of 11)   BETTER  a lower bar
    Over 38.5     books +39.5 (6 of 11)  worse   a higher bar
    DEN +1.5      books +1   (6 of 11)   worse   fewer points

A blanket "take the modal line" would have handed us the worse number half
the time. The run log now tags each divergence BETTER/worse for us, which
is deterministic: on a spread the line is the handicap from our side so
higher is always better; on a total an OVER wants a lower bar and an UNDER
a higher one. Six cases unit-checked including a favourite (-7 -> -6.5 is
giving less, so better).

### R131 🚨 THE NBA ML MODEL'S BIGGEST FEATURE READS A COLUMN THAT DOES NOT EXIST
Found while answering "what shape should lr_v1 attribution take". It is the
best possible argument for recording imputation.

`models/nba_ml_logreg.json` has 4 features:

    close_spread    beta -0.3130    in nba_game_context, 100% populated
    close_total     beta +0.0294    in nba_game_context, 100% populated
    close_home_ml   beta -0.1364    NOT A COLUMN
    close_away_ml   beta +0.6376    NOT A COLUMN   <- the LARGEST beta

The data exists and is 100% populated on all 21 scored rows -- under
`home_ml_close` / `away_ml_close`. Pure spelling mismatch between the
training table and the context table. mlb_ml_logreg_predict does

    v = _to_float(ctx.get(f))
    if v is None: v = medians[i]

so both price features are silently pinned to the TRAINING MEDIAN on every
single NBA game, including the one carrying more than double the weight of
any other.

WHAT IT COSTS (recomputed offline on the 21 scored games, nothing written):

    as-is   p_home_win 0.5249 .. 0.6506   spread 0.1257   HOME on 21 of 21
    fixed   p_home_win 0.3973 .. 0.6988   spread 0.3015   3 side flips
    PRIME-capable games (p>=.65 or <=.35):  1  ->  6

A model whose dominant feature is a constant leans on its intercept, so it
predicts HOME on every game and cannot leave a narrow band. That is a
causal explanation for two things already in the backlog as mysteries:
the NBA favourite/home lock, and "NBA reaches the POTD gate of 70 on 0 of
127 reads" / "NBA's max score EVER is 0.620".

NOT SHIPPED. It is a bug fix -- feed the model the price it was trained on
-- but it changes NBA pick SELECTION on a live surface (3 of 21 flips), and
pick composition is Andy's call. The alias is one dict:
    {'close_home_ml': 'home_ml_close', 'close_away_ml': 'away_ml_close'}
Measured by `_measure_lr_imputation_1031.py` and the what-if in the session
scratchpad. NEEDS A GREEN LIGHT, then re-measure the NBA record after.

CHECK THE OTHER MODELS THE SAME WAY before trusting them: of features the
context actually carries, imputation on SCORED rows is NFL 0 of 7, NCAAF
0 of 6, NHL 0 of 4, MLB 35 of 107 (3.8% of |z|, n=1 so thin), NBA 2 of 4
(37.4% of |z|). Only NBA is broken, and only NBA has a name mismatch.

MY FIRST CUT OF THIS MEASUREMENT WAS WRONG and the correction is the
method lesson: sampling every context row in the window reported NHL at
4-of-4 imputed and 100% of |z| from medians, which would mean a constant
p_home_win. The stored NHL values are distinct per game (10-29: 7 of 7
distinct, 0.4415..0.6653), so the figure was an artifact of a window that
was mostly FUTURE games whose features are not populated yet. Measure
imputation only on rows the model actually SCORED.

---

## 2026-10-31 · NEW OPEN ITEMS

### R132 · NFL keys its own tables differently from every other sport
**0 of 316** `nfl_game_context` game_ids appear in `nfl_game_results`.
Found while deriving the `projected_spread` sign per sport for the fade
shadow: NFL first resolved on **n=0 rows**, which reads as "no data" and was
not — the ID join finds nothing at all. Joining on
`(game_date, home_team, away_team)` recovers 108 rows with both a projection
and a result.

This is the broader form of R80, which I had scoped to `line_history` only
(`20261101_MIN_DET` vs a 32-char context hash). It is not one table, it is
the sport. **Anything joining NFL context to NFL results by id is silently
reading zero rows and reporting it as absence.** Audit every such join
before trusting a per-sport NFL figure.

### R133 · 189 NFL prop receipts for 11-01 are VOID with no reason recorded
All published 2026-10-28 for a 2026-11-01 slate (97 of them
`anytime_td_over`), leaving **1 live prop receipt for a full NFL Sunday**
while `nfl_pipeline_props` holds **520 rows, 200 of them publishable**
(18 PRIME, 93 STRONG, 89 LEAN; 417 priced inside -300..+150).

Voiding receipts published four days early is plausibly the 10-22
future-receipt rule working as designed. But `audit.void` is absent on all
189, so nothing in the record says which rule fired or why — and a void
nobody can explain later is not a record
(`feedback_a_detector_must_know_the_intentional_case`). Confirm the cause
first, then backfill reasons; do not assume it was deliberate.

Note alongside: prior Sundays carried only 45–49 prop rows each, tomorrow
carries 520. Tomorrow is the first NFL Sunday scored since the 10-28
`limit or 500` fix, so any pre-10-28 NFL prop denominator is a random
subset (`project_prop_scorer_saw_a_fifth_of_the_slate_1028`).

### R134 · 11 prop_jerry live duplicate bets
Same prop, same game, same line, two `source_id`s because the prop was
published from two different source rows: NFL 9 on 09-27 (e.g. Jameson
Williams OVER 51.5 as `111677` and `119520`), MLB 2 on 09-26. Both copies
carry the SAME grade, so there is no contradiction — but each is counted
twice wherever receipts are summed.

Found by the all-surface duplicate scan that caught the sweat_card pair:
13 extra live rows in 10,251 live receipts since 09-01, 7 WIN / 6 LOSS. The
`_bet_key` guard added to `capture()` today prevents future ones. These 11
pre-date it and need a cleanup pass that keeps the earlier `published_at`
and refuses any pair whose results disagree.

### R135 · week and lineup_state are dead on nfl_pipeline_props
`week` and `lineup_state` are NULL on **every row on every date checked**
(10-12 n=49, 10-19 n=45, 10-26 n=45, 11-01 n=520). Not a tomorrow-specific
defect — the columns are never populated.

Matters because NFL prop playbook grading keys on `(season, week)`
(`project_prop_playbook_grading_was_mlb_only_1028`), and a null week cannot
join. Also means "is this player actually starting" is unanswerable from the
prop row, which is the question behind the 10-28 void-rate work.

### R136 · splits_summary still contradicts oddscrowd on the public side
Live tonight on 2 of 3 NBA games measured: Cleveland @ Milwaukee rl —
`splits_summary` says AWAY 74% of tickets, `oddscrowd_snapshot` says HOME
85%. Sacramento @ Memphis rl — `splits_summary` HOME 79%, `oddscrowd` AWAY
81%. Atlanta @ New Orleans is the one that agrees (both on Atlanta).

This is `project_cz_splits_contradict_oddscrowd_1029` unresolved, and it
decides which side a fade takes. The fade reads `oddscrowd` and is therefore
right; anything still reading `splits_summary` as a fallback is inverted on
roughly two games in three.

### CLOSED TODAY
* the 5-0 / 7-0 card ledger split — `a07631aa`
* the fade coherence gate — measured and deliberately NOT shipped,
  shadow instead — `a1011413`

## 2026-11-05 — found by the morning audit

### R137 · `enrich_team_form_universal` is dark on 55 of 58 games tonight · T1
Last run: NHL 11-04T21:26, NBA 11-04T23:50, NCAAB 11-05T00:58. Today's games
enriched: NHL **0/11**, NBA **0/2**, NCAAB **0/42**, NCAAF 2/2, NFL 1/1. The
NCAAB run is the worst case — it RAN and enriched nothing for today, a green
step that wrote nothing.

This is the origin of the whole bad card: `away_ml_l10_on_road_losses` NULL
=> the L10 signal prints **0%** for a team that is 6-of-10 on the road =>
"-54.5pp edge" => conviction 0 => the unscored calibration band => rank 1 of
the Sweat Card. The two sports with enrichment are the only two producing
real conviction today.

### R138 · The Sharp displays STRONG on rows the DB holds at LEAN · T1
`sharp_card_2026-11-05` stakes **2.0 units** each on `Mark Andrews OVER 18.5`
(id 64323, DB tier **LEAN**, conv **50**) and `Josh Cameron OVER 10.5`
(id 64326, DB tier **LEAN**, conv 65), both labelled STRONG. Its own `why`
string says "measured cell reception_yds_over / **LEAN**".

### R139 · One per-cell constant is used as a per-pick score, on two surfaces
Sharp: both picks carry `cell_roi: 5.2`, `cell_n: 355`. Card: both NHL MLs
carry `_calibrated: 0.5819`. Every row in a cell ties, so intra-cell order is
arbitrary and conviction is ignored — which is how the Sharp took Mark Andrews
(conv **50**, proj +1.84 over the line) over Brenton Strange (conv **84**,
proj +11.32, L5 4/5). Same shape as `feedback_a_pooled_slope_across_scales`:
a cell statistic cannot rank members of that cell.

### R140 · The 4-pick floor fires on nights the engine refused every game
All 11 NHL games and both NBA games tonight are COVERAGE, and replaying the
new edge-sign guard over all 15 `primary_play` rows on the board refuses 6 and
finds **0 that state a positive edge**. The floor still manufactured four
picks. The guards shipped today stop the negative ones reaching the card; they
do not stop the floor from firing into an empty pool. The floor needs a
"nothing qualified" exit.

### R141 · Three live POTD receipts on one date · T2
2026-11-04 carries `Buffalo Sabres -1.5` (NHL, LOSS), `Houston Rockets ATS
-9.5` (NBA) and `UMass -2.5` (NCAAF) all LIVE on `surface='potd'`. The partial
unique index is `(sport, surface, game_date, source_id)`, so three sports are
three keys — **it cannot dedupe a one-per-day CROSS-SPORT play.**

### R142 · nfl_pipeline_props and nfl_game_context disagree on BAL's QB · T1
`nfl_game_context.home_qb_name = 'Tyler Huntley'`; four conv-84 UNDER passing
props for tonight name **Joe Fagnano**. `home_qb_madden_ovr` and every
`home_qb_vs_team_*` column are NULL on that row. The highest-conviction rows
on the entire board are unplayable until this resolves. Same class as
`refresh_nfl_context_qb` (NYG carrying a released QB on 11 forward rows).

### R143 · The fade stamps `evidence: "validated"` on an invalidated class
`BAL +10` tonight carries `evidence: "validated"` and is a fade-public-SPREAD
play — measured 2026-11-04 at **50.30% on n=3,883**, worse as public share
rises, split-half 54.26 -> 45.07. The totals half is NFL while the surviving
totals edge is **NCAAF-only**; it correctly says "tracking". The spread half's
flag has not caught up with the measurement.

### R144 · Parlay legs can cite a game dated the next day · T2
`ledger_snapshots` 438 and 439 (game_date 11-04) carry a `Loyola Marymount`
leg whose `ncaab_game_results` row is dated **11-05**. A date-joined grader
cannot settle them. Five parlays published on 11-04; none graded.

### R145 · `nhl_game_results.run_line_result` NULL on all of 11-04
The receipts graded correctly off scores, so nothing is wrong on screen — but
the column is unpopulated and anything joining it reads no result.

### CLOSED 2026-11-05
* `nba_resolve_results.py` 1-day window with no retry — `--days 3` default,
  true ET via ZoneInfo (was a hardcoded -4, wrong since DST ended 11-01)
* `_calibrated_score` awarded unscored picks (conviction 0/None) a measured
  band's hit rate — now returns 0.0, so they sort below anything scored
* the card floor fill published picks whose own subtitle stated a negative
  edge — now refused, replayed over tonight's board (6 refused of 15)

### R146 · NBA prop conviction is 0 on every row while 54 carry tier LEAN (2026-11-05)
348 rows for 2026-11-05, `conviction` 0 on all 348, `tier` LEAN on 54. A tier
with no conviction behind it. Two of the LEANs are negative-edge: Andrew Wiggins
`pra_under` 18.5 with projection 21.43, and `pts_under` 12.5 with projection
14.68 — the UNDER tiered LEAN while our own number sits above the line.
`team_abbrev` is also NULL on all 348.

### R147 · the fade's `started` flag means "no longer produced", not "kicked off" (2026-11-05)
`merge_plays` sets `z['started'] = k not in fresh_keys`, so a play the current
run no longer qualifies gets flagged as started. Tonight it was set on JAX@BAL
with 2h19m to kickoff. The Sweat Card now refuses such plays (both readings give
the same answer for a forward-looking surface) but the Fade tab still shows the
wrong word.

### R148 · the two NFL game_id namespaces cannot be joined (2026-11-05)
`nfl_game_context.game_id` is the Odds-API hex event id;
`line_history.game_id` is `YYYYMMDD_AWAY_HOME`. Any cross-check written against
one silently returns zero rows against the other.

### R149 · the Sharp's non-MLB prop fetch has no pagination (2026-11-05)
`_compose_non_mlb_props` returned exactly 1000 of 2074 NHL rows. Harmless while
NHL has no allowlisted cell, but it truncates silently on a full NBA slate.
`order=id.asc` added so the truncation is at least deterministic; it still needs
a paginating getter.

### R150 · generate_sharp_card._today_et() is a hardcoded -4 (2026-11-05)
Disagrees with true ET for 04:00-04:59 UTC on 127 days a year. Not exposed at
the 12:00 build time. Same class as feedback_hardcoded_et_offset_breaks_in_est.

### R151 · run_step.sh --gate uses python3, every step uses python (2026-11-05)
Latent on ubuntu runners where both exist, but it is an inconsistency inside the
one script whose job is to be trustworthy.

### R152 · nba_pipeline.yml and nhl_pipeline.yml have no --gate step (2026-11-05)
The only two sport pipelines without one. An NBA step failure is recorded in
workflow_heartbeat and still leaves the run green. Adding it turns NBA red every
run until nba_injuries_pull.py stops failing, so it needs Andy's call.

### R153 · unwrapped NFL steps leave no record when they fail (2026-11-05)
`nfl_play_of_day.py` runs unwrapped and WITHOUT continue-on-error, deliberately
fatal — so a failure aborts the job before the gate and writes no heartbeat and
no tally entry. The NFL weather / injuries / starters / teamrankings pullers are
unwrapped WITH continue-on-error, so they fail silently instead. Wrapping the
fatal one in run_step.sh while keeping it fatal would make the next occurrence
self-explaining.

### R154 · NBA and daily_card jobs are pinned at their timeouts (2026-11-05)
From start->end heartbeat deltas: nba_pipeline 25/39/44/45/45/45 against a
45-minute timeout; daily_card 51..88 then 90/90/90/90 against 90. A killed job
writes no end event, no gate entry and no step_failures row, so it is invisible
in the DB. The step-duration table that would name the expensive step had never
recorded a row (fixed 2026-11-05) — check it before raising either timeout.

### R155 · no recompute_*_primary_play for NBA, NHL or NCAAB (2026-11-05)
recompute_nfl_primary_play.py and recompute_ncaaf_primary_play.py exist; the
other three sports have nothing, so a published label drifts from its own
context row with nothing to catch it. Tonight: `Golden State Warriors -6.5`
against a close_spread of -3.5, repaired by hand 37 min pre-tip.

### R156 · NHL puck-line picks carry no line and no price (2026-11-05)
All 3 rl reads tonight have call_line null AND price_best null, and
primary_play.line is null on every row sampled, while close_puckline on the
same row holds +/-1.5. "New York Rangers PL" is published with no number:
unverifiable against the market, ungradeable for ROI, and the label does not
say 1.5. This is why NHL returns zero verdicts from audit_published_lines.

### R157 · audit_published_lines checks SPREADS only (2026-11-05)
`SPREADY` gates it to rl/spread/ats/runline/puckline. Moneylines and totals are
never verified against the market on any sport — 6 of 11 NHL picks tonight.

### R158 · NCAAB grading debt, 53 receipts (2026-11-05)
53 ungraded before today, oldest 2026-10-30, all game_read, 17 unpriced.
ncaab_game_results holds 0 rows for 10-30 and 2 for 11-01, so they cannot
grade. The results resolver is not backfilling NCAAB.

### R159 · a fabricated line hidden in pick_label is invisible to the guard (2026-11-05)
4 NCAAB receipts from 10-30 carry `Under 155.7` / `Under 155.3` / `Under 160.0`
in pick_label with pick_line NULL. _void_fabricated_line_receipts_1102.py keys
on pick_line not being a half-point, so it cannot see a fake number that lives
only in the label. The detector needs to parse the label too.

### R160 · NFL and NCAAF grading debt (2026-11-05)
NFL 8 ungraded receipts before today, oldest 2026-09-27. NCAAF 1, oldest
2026-10-10.

### R161 · an Iowa St. ML receipt exists at -1600 (2026-11-05)
Far past any documented juice gate. Check what admitted it.

### R162 · market_line._page cap=120000 is still a silent truncation (2026-11-05)
NFL hit it exactly on a 30-day window. Much less wrong than the 1000-row bug
fixed today, but the same shape: a partial quote set makes "median across
books" into "median across the books that fit".

### R163 · receipt_invariants only WARNs on a priceless game_read (2026-11-05)
`game_read` is deliberately not in PLAY_SURFACES, so rule (1) warns instead of
refusing. Result: 185 of 1,490 game_read receipts since 10-01 are priceless
(NCAAB 111, NHL 32, NCAAF 29), 54 of them still ungraded. That is the root of
the NCAAB grading debt. Promoting game_read to a PLAY_SURFACE would refuse a
large number at once, so this needs a measured decision rather than a flip.

### R164 · posted_market_gate is wired into NCAAB only (2026-11-05)
The unquoted-game shape can occur on any sport. The gate belongs at the
chokepoint every composer passes, not in one resolver
(feedback_guard_belongs_at_the_chokepoint).

### R165 · two rows still hold tier SOLID (2026-11-05)
NBA `Houston Rockets ML` (11-02) and NHL `Montréal Canadiens ML` (11-03), both
conviction 61, both negative-edge by their own subtitle (-6pp, -3.0pp). Both
predate the 11-03 fix and nothing after 11-03 has the word, so this is residue
rather than a regression. Decide whether to rewrite or keep as history, and
assert no gate whitelist can exempt an unknown tier word again.

### R166 · NCAAB results are filed a day late — root cause of the grading debt (2026-11-05)
resolve_ncaab_results.event_to_outcome takes BOTH game_date and the composed
game_id from ESPN's raw UTC timestamp with no ET conversion. A 7pm ET tip is
00:00 UTC the next day, which for NCAAB is most of the slate. Context holds 119
games on 11-02 against 30 result rows, and 19 on 11-03 against 144 — ~89
evening games sitting one date forward. Every ungraded NCAAB receipt (40) is
blocked on this: the game_id is in ncaab_game_context but no result row matches.
Same class as the NFL TNF/SNF drift nfl_game_context already fixed; sweat_dates
.et_today() exists for it.
NOT a one-line fix: the date is embedded in game_id, so changing the derivation
makes the resolver INSERT beside the misdated rows instead of patching them
(`--date 20261102` matches 0 of 165 existing). Needs ET for both fields PLUS a
legacy UTC-dated id in the existing-row lookup, with the dedupe tested.

### R167 · ncaab_game_context team names are inconsistent (2026-11-05)
Some rows hold canonical short names (Memphis, Iowa St.) and others the Odds-API
long form (Wichita St Shockers, CSU Northridge Matadors). The long-form rows
cannot join ncaab_game_results, which is canonical-only. Resolve on write via
ncaab_team_resolver.

### R168 · receipt 9296 is GRADED WIN on a fabricated line (2026-11-05)
`Over 8.7`, 2026-09-18, game_read. The fabricated-line rule now refuses the
shape but this row already settled. Needs a regrade path, not a quiet void
(feedback_grade_each_row_not_the_date).

### R169 · 2 sweat_card ML receipts are past the -300 juice cap (2026-11-05)
sweat_card IS in PLAY_SURFACES, so receipt_invariants rule (1) should have
REFUSED them. Find the writer that bypassed the guard
(feedback_fix_every_writer_to_the_table). Measured: 97 ML receipts past the cap
overall, 95 of them game_read, at prices down to -100000; of the 18 that graded,
15-3 for -0.55 units.

### R170 · 183 permanently-ungradeable orphaned prop receipts (2026-11-05)
Their prop_jerry_reads source row AND the underlying prop row are both gone, so
grade_orphaned_receipts correctly reports "no graded prop row (left alone, not
guessed)". The orphan-creating leak was plugged 10-06 (receipt pins), so the
population is closed, not growing. Voiding them is a 183-row change to the
published record and needs a decision rather than a script.

### R171 · DONE 2026-11-06 · prop cells were judged on the data that chose them
`CELL_SINCE` records each cell's first-allowlisted date and `audit_prop_cells.py`
reports in-sample and forward separately, scheduled weekly in
`mlb_refit_weekly`. Current forward verdicts: 2 of 3 NFL cells UNMEASURED
(n=13, n=6), `reception_yds_over LEAN` HOLDING but THIN (+5.95pp vs SE 7.81).

### R172 · duplicate NCAAB receipts for one game (2026-11-06)
One game is cut as a receipt on several dates — `Under 157.5 Western
Michigan/Old Dominion` on both 11-01 and 11-02, `Under 160.5 Ohio St./BYU` on
10-30 and 11-02. Both copies now grade identically, so the denominator is
inflated and a single game counts two or three times in any surface record.
Find the writer that re-cuts a read on a later date without checking for an
existing receipt on the same game.

### R173 · 108 collinear orphan signal_registry rows (2026-11-06)
14 groups hold 8-9 names with identical (market, n, hit_rate): `opp_src`,
`opp_metric`, `opp_adj_live`, `opp_adj_shadow`, `opp_ratio`, `proj_shadow`,
`prop_family`, `tier_shadow_family` at rush_yds_under n=55 61.8%, and
`cal_version`, `devig`, `p_market`, `p_model_cal`, `p_model_raw`, `edge_pp`,
`tier_edge_shadow`, `tier_held`, `yes_no_market` at prop n=237 28.7%. They are
keys of the prop row's `signals` JSON — model inputs and config strings — and
they co-fire perfectly.

INERT, verified: `_resolve_weight()` only looks up registry rows with a
matching `signal_sources` row and none of these have one, so nothing can price
a pick off them. The damage is to AUDITS: the registry looks like it holds 192
measured NFL signals when it holds ~84, and 78 are tiered ANTI_VALIDATED,
which is how a report produces "proven money losers" that never bet.

`purge_fake_signal_registry_rows.py` already handles this class on a
UNIVERSALITY test and correctly spares these, because they appear on a subset
of rows rather than all of them. Extend its test to PERFECT COLLINEARITY: a
group of orphan names sharing identical (sport, scope, n, hit_rate) is one
piece of evidence wearing several names
([[feedback_lens_independence_needs_different_inputs]]).

### R174 · NHL spread fade is a measured ANTI-signal (2026-11-06)
Fading the public on NHL puck lines: 42.02% on n=514, **−8.15pp (−3.70 SE)**
against a side-matched blanket control. The public is RIGHT on puck lines.
Nothing currently fades NHL spreads — this is filed so nothing starts, and so
the number is on record before someone rediscovers "fade the public" as a
general rule.

### R175 · the TOTALS 60-80% public-share fade is measured and UNWIRED (2026-11-06)
n=1,253, 54.43% vs a 49.77% side-matched control, selection **+4.66pp
(+3.30 SE)**. Split on its own median game date both halves are positive
(+6.11pp n=626, +3.22pp n=627); all five sports are positive (NCAAF +4.20pp
n=832 is individually significant); it INVERTS above 80% public (−3.08pp).
Independently corroborates the one replicated positive from 11-02, which was
also totals.

Caveats on the record: the band was chosen after 4 bands × 3 markets, and
widening 60-70% → 60-80% was a second look. The CI lower bound is 51.66%,
BELOW the 52.38% −110 breakeven — so the SELECTION is established and the
PROFITABILITY at −110 is not.

Needs Andy's decision: this would create a new class of published play.

### R176 · the Dawg is dark and its replacement was never scheduled (2026-11-06)
`daily_dawg` max `game_date` = **2026-10-28**. The app renders the surface
(`get_todays_dawg`, `v_dawg_track_record_by_tier`, `daily_dawg`), so it has read
noPick for 9 days. `mlb_pipeline.yml:1189` runs `generate_dawg_of_day.py`, which
is MLB-only (MLB ML odds, MLB run line, `_LR_MODEL_MLB_ML`, `mlb_game_context`);
MLB ended, so it writes nothing. `generate_dawg_multisport.py`, written 10-28 as
the cross-sport replacement, is in **no workflow** — the single NHL row it ever
wrote came from a manual run.

Do NOT just schedule it. Dry-run for 11-06 returns exactly one candidate,
`NCAAF South Florida ML +112 conv 79`, which is already that day's POTD **and**
the Sweat Card top pick — one correlated bet published three times, inflating
every denominator. Needs a de-dup rule against POTD/card first. Andy's call.

### R177 · the fade is double-counted and filed under surface=sweat_card (2026-11-06)
11-05 `public_receipts` holds `Over 48.5` (JAX @ BAL) twice: id 4920318
`surface=fade src=line_snapshot` and id 4920319 `surface=sweat_card
src=jerry_cache.fade`. Same game_id, label, price and result. So the Sweat Card
record contains a play that was never on the card, while the 4 picks that WERE
on it got no `sweat_card` receipt. Card-vs-receipt counts disagree both ways
(10-30: 5 card / 14 receipts; 11-05: 4 card / 1 receipt). Neither figure is the
card's record. Fix the capture to file the fade under `fade` only, and to cut a
receipt per card item — which is also what blocks R-item grading below.

### R178 · NCAAB forward-slate reads get conviction 0 and are never priced (2026-11-06)
All **42 of 42** NCAAB reads for 11-06 carry `conviction = 0`; `price_american`
is null on **0 of 85** across 11-05 and 11-06. Both days were written by the
SAME run (21:16:24 vs 21:16:27 on 11-05): the current slate got real conviction
(51-54), the forward slate got 0. 11-03's 19 reads are still 0 days later, so
the forward slate is not reliably rescored. NCAAB is 42 of 59 games on an
average night now and can reach no tier gate — `conviction = 0` is also the
falsy-zero shape from `feedback_falsy_zero_invented_a_tier_and_a_confidence`.
Unpriced reads additionally cannot produce a priced receipt.

### R179 · The Sharp is degraded far below its 15-pick target (2026-11-06)
No `sharp_card_2026-11-06` row at 08:27 ET. Beyond today: against a
`SHARP_CARD_TARGET_MIN` of 15, the slate has run 0-7 items for twelve straight
days — **0 items** on 11-01 and 11-03, 2 on 11-05 — and has never reached 15 in
the window. Either the target is wrong or the composition gate is starving it;
decide which, because a 2-item "15-pick slate" is not the product.

### R180 · unified card picks get no receipt, so they can only be graded by luck (2026-11-06)
`_resolve_sweat_card_top8`'s unified walker inherits grades only from
`surface=sweat_card` receipts. Card picks do not get one (R177), so on 11-05 the
three that graded did so via incidental `surface=game_read` receipts and the
fourth (`East Texas A&M ML +136`) stayed Pending through a win. Settled by hand
today. Either cut a `sweat_card` receipt per card item, or let the walker fall
back to that sport's results table.

### R181 · NCAAB forward-slate reads are written with a fabricated conviction 0 (2026-11-06)
Reads generate on a 5-day horizon; the ensemble only has `primary_play` for the
near dates, so `jerry_reads_dual_write.py:853` (`parsed.get('conviction') or 0`)
stamps **0**. 11-07 holds 27 reads all at 0; the 19 from 11-03 are still 0 three
days later, so it does not reliably self-heal. The remaining 16 on 11-06 are
mostly honest (15 carry `call_market = None`). A read that has not been scored
should be NULL, not 0 — 0 is a score, and a display zero becoming a gating value
is the documented falsy-zero trap. `or 0` is on the shared cross-sport
dual-write path, so this is a schema + call-site question, not a one-liner.

### R182 · the ensemble credibility gate ignores measured weight (2026-11-06)
The LEAN credibility check in `_score_market` accepts a chip on `tier in
(VALIDATED, DISCOVERY)` **or `n >= 15`**. The 11-06 `Wisconsin ML` passed on
chips at **n=112 and n=110 with `weight: 0.0` and `contribution: 0.0`**. A
signal measured at n=112 and weighted zero is the strongest available evidence
of NO edge, and it is currently certifying picks as credible. Require weight > 0,
or exclude zero-weight chips from the credibility test. Cross-sport — measure
the demotion count per sport before shipping
([[feedback_unmeasured_signal_must_not_outweigh_measured]]).

### R183 · ensemble_v2 discards a PRIME total for a 0.0-score ML and keeps the total prose (2026-11-06)
On 11-06, `_pre_ensemble` was `{tier: PRIME, type: total, label: "Under 155.5"}`
and the ensemble replaced it with `Wisconsin ML`, `score: 0.0`, every source at
`weight: 0.0`. Worse, `sub` still read *"2/3 total lens lean, 12.6pt edge"* —
total reasoning under an ML badge, the exact badge-vs-prose contradiction that
`defer_call_to_ensemble` own docstring calls "kills trust". Same structural
shape as [[project_favourite_bias_was_the_market_chooser_1029]]. Capping the ML
tier (done 11-06) stops it publishing but does NOT stop it being the chosen
market, so 25 games read as an unpublishable ML while a PRIME total sat there.

### R184 · NCAAB has no primary_play repair path (2026-11-06)
`recompute_ensemble_primary_play.py --sport` accepts only NBA and NHL, so a bad
or stale NCAAB `primary_play` can only be fixed by re-running the whole
`ncaab_game_context` job. Add NCAAB to `SPORTS`.

### R183 · REVISED + PART DONE 2026-11-06 · prose cannot cross total <-> side
**Withdrawn half:** I filed this as "ensemble discards a PRIME total for a
0.0-score ML" as though the total were better. NCAAB totals are
`TOP_PICK_BARRED` **on purpose** — `projected_total`/`projected_spread` are 0%
populated across all 11,439 rows of `ncaab_game_results` so the projection has
never been graded; 5 of 6 forced PRIME/STRONG plays were UNDERs 6.7-9.2pts
below market (one shape five times is calibration bias); and totals posted
155-165 take the UNDER at 45.49% n=576 CI[41.5,49.6], an upper bound BELOW
breakeven, which is where the model's UNDERs concentrated. A PRIME label on an
NCAAB total is not evidence. The ensemble moving off it is correct.

**DONE:** the real defect was `'sub': getattr(_top,'display_prose',None) or
_prev.get('sub')` inheriting the PRE-ENSEMBLE prose across a market change.
Measured 11-05..07 over 104 rows: 37 market changes, 23 inside the side family
(ml<->rl, same team, prose still true), **14 crossing total<->side where it
cannot be** — 11 of those on the 11-06 board (`Under 155.5 -> Wisconsin ML`
captioned "2/3 total lens lean, 12.6pt edge"). Inheritance is now refused
across that boundary. Verified by executing the shipped lines out of the file,
8 cases, 0 failures.

**STILL OPEN (needs Andy):** `_top.pick is not None` is the wrong test for "the
ensemble has an opinion" — the merge comment promises "if the ensemble has no
opinion the bespoke result stands untouched", but a pick with `score: 0.0` and
every contribution at `weight: 0.0` has no opinion and still overrides. 10 rows
across 11-05..07 had score 0.0 AND overrode a different market; 22 had every
source weight at 0. Reverting to the bespoke pick is NOT the answer — for most
of these that pick is a barred total — so the honest outcome is NO PICK, which
removes a read from ~10-22 games. Product decision, not a bug fix.

### R184 · WITHDRAWN 2026-11-06 · invalid, NCAAB has a better repair path
I filed "NCAAB has no primary_play repair path". The exclusion from
`recompute_ensemble_primary_play.py` is deliberate and documented at its
line 47: `ncaab_game_context` has no `_apply_ensemble`, it scores through its
own `compute_primary_play`. The real path is `ncaab_resolve_primary_play.py
--game-date YYYY-MM-DD --dry-run`, which is the file that performs the
ensemble merge and therefore the correct place to replay NCAAB. Nothing to do.

### R182 · MEASURED 2026-11-06 · 2 of 43 tonight, still cross-sport
Of tonight's 43 publishable-tier NCAAB picks, **2 rest entirely on weight-0
chips** (`Florida Int'l`, `Mt. St. Mary's`, each one chip at weight 0.000);
the other 41 carry weights 0.072-0.289. Weight 0 means measured-worthless OR
UNMEASURED (`apply_signal_weight_discipline` sets it for both) and neither is
evidence, so the rule should be: a chip counts as credible only if
(VALIDATED/DISCOVERY or n>=15) **AND weight > 0**. Narrow for NCAAB; measure
the demotion count for NBA/NHL/NCAAF/NFL before shipping, because the gate is
shared.

### R182 · PART DONE 2026-11-06 · a zero weight is not credibility
**SHIPPED:** a publishable pick must carry at least one supporting chip with
weight > 0. Picks resting entirely on weight-0 chips, live board: NBA 0 of 2,
NHL 0 of 2, NCAAF 0 of 51, NFL 0 of 14, **NCAAB 2 of 43** — total 2 of 112
(1.8%). Verified by A/B across every sport: NCAAB 43 -> 41, all others 0, 0
mismatches. The two are `Florida Int'l` and `Mt. St. Mary's`, single-chip at
weight 0.000 (`Baylor ML` was a third all-zero row already COVERAGE from the
11-06 ML ceiling).

**STILL OPEN, needs Andy — the stricter version and its measured cost.** The
loop still accepts a chip on `n >= 15` regardless of weight, so a pick can
draw its credibility from one big-n weight-0 chip while its real-weight chips
are all n<15. Excluding zero-weight chips from the credibility test outright
demotes **16 of 43 NCAAB picks** (A/B measured; every other sport 0). That is
a 37% cut to the sport's publishable slate — a product decision. Note the
asymmetry that caused my own error here: "rests entirely on weight-0 chips"
(2) and "loses credibility when weight-0 chips are excluded" (16) are
different questions, and the second is the one that matters for this rule.

### R181 · REVISED 2026-11-06 · the schema already expects NULL, still not shipped
Schema confirms the complaint: `jerry_reads.conviction` is `integer CHECK
(conviction BETWEEN 0 AND 100)` with **no NOT NULL**, and `idx_jerry_reads_potd`
is built `conviction DESC NULLS LAST` — the schema expects nulls, so
`parsed.get('conviction') or 0` fabricates a score the schema never asked for.
The states are distinguishable at the write site too: the deliberate-Pass
branch of `defer_call_to_ensemble` sets `conviction = 0` explicitly, so only
genuinely-unscored reads would become NULL.

Not shipped because the risk is diffuse and the payoff is zero today: the
write is on the shared cross-sport dual-write path, both 0 and NULL already
fail every tier gate, and PostgREST `order=` and range filters treat NULL
differently from 0 so consumers would change behaviour silently. App side is
already guarded — 5 remaining `|| 0` sites on conviction, all display/sort
defaults rather than tier gates. Do it with a call-site audit, not as a
one-liner ([[feedback_validate_data_reaches_new_code]]).

### R177 · CORRECTED + DONE 2026-11-06 · receipts now come from the rendered list
**Withdrawn claim:** I said the Sweat Card record "contains a play that was never
on the Sweat Card" because an 11-05 `surface=sweat_card` receipt carried
`source_table = jerry_cache.fade`. Wrong — **fades are composed onto the card by
design.** Tonight's live card carries `Nebraska -4.5` and `SMU -6`, both
`jerry_cache.fade`, in `top_8` AND `unified_top_picks` at STRONG. That receipt
was cut while the fade was on the card; the card was rebuilt later and `top_8`
emptied, which made it look orphaned. The same bet appearing under both
`surface=fade` and `surface=sweat_card` is therefore legitimate, and is only
double-counting if some record sums across surfaces — which I never showed.

**DONE (Andy's call: keep the fills and grade them):** the real defect was that
`sweat_card_rows` cut receipts from `top_8` + `football_picks` while the app
renders `unified_top_picks`. Rendered vs captured: 10-30 5/14, 11-05 4/1,
11-06 4/3. Receipt source is now the rendered list, `unified_top_picks` placed
last so a pick in both lists keeps its `top_8` identity (first-write-wins, which
`_live_keys` depends on). In-batch `_seen` set added because a plain INSERT
23505s on a duplicate and the batch is all-or-nothing. Verified on three live
cards: rendered == captured, 0 duplicate identities. Also closes R180 — card
picks now have a receipt for the unified walker to inherit from.

### R185 · 6 NCAAB signals cite columns that exist in no table (2026-11-06)
`audit_signal_conditions_all_sports --sport NCAAB` after today's roster fix:
`ncaab_panel_total` (`panel_pred_total`), `ncaab_efficiency_home_dominant` and
`_away_dominant` (`away/home_efficiency_overall`), `ncaab_3pt_shooting_gap_home`
(`away_3pt_def`, `home_3pt_pct`), `ncaab_home_court_advantage`
(`home_win_pct_at_home`), `ncaab_conference_dog_cover` (`conference_game`).
Enabled flags on dead code. They are 6 of the 40 UNVALIDATED-at-n=0 registry
rows that make NCAAB's signal library look larger than it is. Either populate
the columns or disable the signals; do not leave them enabled and unmeasurable
([[feedback_a_detector_must_know_the_intentional_case]] — a permanently dead
signal is indistinguishable from one waiting on a rare spot).

### R186 · the floor fill published an NCAAB favourite ML at -145 (2026-11-06)
Now that fills get receipts they get graded, and tonight's fill is
`Missouri ML -145`. NCAAB favourite moneylines in the -150..-100 band measured
**53.49% against a 56.37% breakeven, -5.08% ROI on n=959** (11-02 study, where
not one price band cleared breakeven). `_MEASURED_LOSING_FILL` already exists in
`generate_sweat_card` for NBA spreads and extending it to NCAAB fav ML is a
one-line change. Deliberately NOT done: grading the fills is what was asked
for, and silently vetoing this one would undo that decision. Andy's call
whether the fill pool should exclude measured-losing markets.

### R187 · both fades publish at STRONG with conviction 0 (2026-11-06)
Tonight's `Nebraska -4.5` and `SMU -6` carry `tier: STRONG` and
`conviction: 0`. The tier comes from the fade path rather than from conviction,
so this is not the gating defect, but a published STRONG play holding
conviction 0 is the exact shape of
[[feedback_falsy_zero_invented_a_tier_and_a_confidence]] and any `|| default`
downstream will invent a confidence number for it. Either carry a real
conviction on a fade or carry NULL, not 0.

### R175 · CLOSED 2026-11-06 as a NON-FINDING · there is no totals fade
Andy said publish it. It does not survive the source that would publish it, and
my morning +4.66pp was wrong. Three measurements of the same rule:

    public_splits_v2, side derived, ALL sources   60-80  +4.66pp  n=1,253
    public_splits_archive oc, side = pick_side    60-80  -2.11pp  n=598
    public_splits_v2 oc ONLY, side derived        60-80  +1.00pp  n=380  SE 2.56

The third is the only internally consistent one, and it says nothing: +1.00pp
inside half an SE, no band structure (+1.71 / +1.07 / +1.40 / -1.10 across the
four bands). So there is no public fade on totals, just as there is none on
spreads (+0.01pp, n=2,751).

CAUSE OF MY ERROR, and it is a new lesson rather than a repeat: oc's `pick_side`
disagrees with oc's OWN ticket numbers on **152 of 970 games (84.3%
agreement)**, and the sources disagree with each other about which side the
public is on — cz agrees with oc **56.5%**, fr 61.7%, so 67.4%, sd 76.7%. I
pooled them. Deriving a side from numbers defends against a mislabelled side
WITHIN one consistent source and does nothing about pooling sources that mean
different things by "side" ([[feedback_one_column_two_side_conventions]]).

Nothing was wired. No new play class exists. The published record is untouched.

### R188 · 🚨 The Fade publishes off a side label that is wrong 1 game in 6 (2026-11-06)
`compute_fade_records.py` is LIVE and publishes ATS Fade picks using
`public_splits_archive.pick_side`. Measured on totals rows where both readings
exist: `pick_side` agrees with oc's own two `bets_pct` values on only **818 of
970 games, 84.3%** — so ~1 published Fade pick in 6 may name the wrong side, on
a user-facing surface carrying a graded record.

Fix: take the public side from `public_splits_v2`'s two oc `bets_pct` values via
`public_side.public_from_pair()` (numbers, not a label) instead of the archive
column, then recompute the published record. NOT done tonight because it
rewrites a published record — Andy's call. Note the spread-fade measurement that
closed R175 used the derived side, so the live ATS record has never been
recomputed on it.

### Also noted 2026-11-06 · cz_bets_pct died on 11-04
`public_splits_archive.cz_bets_pct` non-null counts by day: 1,554 (10-26), 824
(10-31), 822 (11-03), 86 (11-04), **0 (11-05), 0 (11-06)**. cz is already
excluded from The Fade on quality grounds (it reads `sharp_bets_pct` and lands
on exactly 100.0 in 15.2% of rows), so nothing published depends on it — but
anything that averages the four sources is now averaging three.

### R189 · NCAAB reads hold a stale call on 26 of 32 upcoming games (2026-11-06)
After applying today's fixes to `primary_play`, `jerry_reads` still holds the
pre-fix call on **26 of the 32** unstarted 11-06 games, **11 still calling `ml`**
on a market now capped to COVERAGE. The per-game read therefore contradicts the
card. Two blockers:

* `sync_jerry_reads_from_ctx.py` wrote **0 of 60** — its guard skips any read
  whose `long_read` is >= 300 real characters (all of them), so it protects the
  PROSE by refusing to update the PICK. Backwards from `defer_call_to_ensemble`,
  where `primary_play` owns the pick and prose is the analysis layer. But
  updating only the call fields leaves prose arguing a different bet, which is
  the contradiction fixed in the resolver on 11-06 — so the fix is to regenerate
  prose and pick together, not to patch the call alone.
* `generate_ncaab_game_reads.py --force` cannot run locally:
  `anthropic 401 invalid x-api-key` from the local `.env`. Works only inside the
  workflow where `ANTHROPIC_API_KEY` is a secret.

It will NOT self-heal: the workflow calls the generator with no `--force`, so it
only writes reads for games that have none. Needs either a forced regeneration
step or a sync that updates the pick layer and rewrites `short_read` from the
label when the market changed.

### R190 · DONE 2026-11-06 · the reads sync ran BEFORE the resolver that writes what it syncs
`ncaab_pipeline.yml` line 599 "Sync NCAAB jerry_reads from ctx" runs before line
616 "NCAAB — 4-lens primary_play resolver". The resolver is what writes
`primary_play`, so the sync always carries the PREVIOUS run's pick. This is a
clean explanation for reads lagging the card, and very likely why conviction read
0 across the forward slate: the 11-06/11-07 reads were written 20:32-20:36 from a
`primary_play` the resolver had not yet produced. Swap the two steps.

### R191 · DONE 2026-11-06 · neither NCAAB writer guarded a started game
`ncaab_resolve_primary_play.py` and `generate_ncaab_game_reads.py` both rewrote
every game in their window with no check on whether it had tipped, while
`jerry_reads_dual_write` protects the read and `price_picks._has_started` freezes
a started game's price. At 19:16 ET on 11-06, **27 of 59 games had tipped**, and
the day's ml COVERAGE ceiling would have demoted **12 stored `ml LEAN` picks on
games already under way** — restating a published LEAN. Added `_has_started()` to
both, compared against utcnow because `game_time_et` is named ET and holds a UTC
timestamp (verified: 21:00:00..03:30:00 for a 4pm-10:30pm ET card). Unknown tip
counts as NOT started, matching `price_picks`. Both print the skip count instead
of skipping silently.

**DONE 2026-11-06.** Not by swapping the two steps as first written — the resolver
consumes the Jerry read as lens #4 (`_load_jerry` reads
`ncaab_jerry_reads.recommended_pick`), so generator -> resolver is
deliberate and the dependency is circular. The SYNC is what closes the loop, so
the sync moved to after the resolver. Order is now generate reads -> resolver ->
sync -> price (steps 32-35, YAML revalidated). This alone does NOT make the sync
write; its prose guard still blocks the pick update (R189).

### R192 · POTD receipts ledger is ~2x inflated vs the POTD history (2026-11-06)
`daily_best_bet_history` is clean: 183 rows, one per `bet_date`, 2026-04..11,
lifetime **86-69 = 55.48%**, every month present. `public_receipts
surface=potd` holds **362 rows over 177 dates**, with **99 in July and 121 in
October** against ~30 possible days each. W/L per month match history exactly,
so the excess is VOID rows — but any calendar that counts ROWS instead of
filtering on result reads ~2x. Also **6 dates in history have no potd receipt**.
Fix: the calendar must filter result IN (W,L,P), and the 6 missing dates need a
backfill. Verify against the history table, which is the clean source.

### R193 · external track record has null ROI on 424 of 450 rows, and duplicates (2026-11-06)
`external_source_track_record` has 450 rows and **339 are usable** (hit_rate and
n_graded>=30), so the "weight handicappers by their own record" input exists.
But `roi` is null on **424 of 450**, so a weight can only be built from hit rate
and not from price — and at these rates that matters: oddscrowd MLB ALL 51.34%
on n=3,020, scoresandodds NCAAF **48.05%** on n=1,258, scoresandodds MLB 52.25%
on n=1,177, oddscrowd MLB total 50.00% on n=1,036. Rows are also duplicated
(every row in the top-8 by n appears exactly twice), which would double-count a
source in any average. At coin-flip hit rates these sources are a better FADE
input than a follow input — but compute ROI before deciding either way.

### R194 · NBA has NO money-flow data at all (2026-11-06)
`public_splits_archive` rows by sport since 2026-09-01: NCAAF 115,421 · NFL
38,621 · MLB 31,474 · NHL 8,840 · NCAAB 2,855 · **NBA 0**. Every splits-derived
signal is therefore dead for NBA, and NBA is an everyday sport from now to
April. Separately: **cz died on 11-04** (822 rows 11-03, 86 on 11-04, 0 on 11-05
and 11-06) and **oc is thin and erratic** at 74-987 rows a day out of 2-3.4k —
oc being the only source whose `pick_side` indexes the public side, The Fade
depends on the thinnest feed in the system (see R188).

### R195 · NHL props generate 84k rows and cannot ever publish one (2026-11-06)
`nhl_pipeline_props` holds **83,986 rows since 08-01, every single one tier
COVERAGE**, with conviction > 0 on only 665. **49,410 are graded at 43.28%
against a 46.64% breakeven — -3.36pp, -13.14% ROI.** Nothing is publishable
because COVERAGE is not a published tier, so this is 84k rows of storage and
49k graded outcomes producing exactly zero product. Either tier NHL props
properly (they would then have to clear that -3.36pp) or stop generating them.
`public_receipts surface=prop_jerry` for NHL is 6,899 rows with **0 graded**.

### R196 · NFL prop tier ordering is INVERTED (2026-11-06)
Graded NFL props by tier, edge vs each row's own breakeven: **PRIME -5.15pp
(-9.80% ROI, n=249)**, STRONG -2.20pp (n=1,290), LEAN -0.41pp (n=1,250), LIGHT
-0.48pp (n=1,127). The scorer's confidence is ANTI-correlated with outcome — its
best tier is its worst result. Published total (PRIME+STRONG+LEAN) is -1.66pp,
-2.97% on n=2,789. Note this is the TIER view; `prop_cell_allowlist` publishes
only 3 (prop_type, tier) cells and those are positive on a much smaller sample
(R171), so both facts hold. The tier model itself needs refitting or demoting.

### R197 · UFC produces 75 passes and zero picks (2026-11-06)
`jerry_reads` for UFC since 09-01: **75 `pass`, 0 actual picks**, and 119 reads
since 08-01 of which 25 graded (17-8, 68.0%, -5.7% ROI). A tab with no product
in it. Either the gates are mis-set for the sport or it should be dark rather
than showing passes.

### R198 · DONE 2026-11-06 · NHL props could not reach their own game
`nhl_pipeline_props.ctx_game_id` was NULL on all 83,986 rows: props key on the
Odds-API hash, `nhl_game_context` on the NHL numeric id, ZERO overlap. So the
prop scorer could never read the opponent fields `nhl_game_context` carries 100%
populated (`goalie_sv_pct`, `goalie_last5_sv_pct`, `goalie_gsaa`,
`high_danger_against`, `xga_per60`, `xgf_per60`, `pk_pct`, `pp_pct`, l10 goals
for/against) — the exact "opponent stats against the market in question" the
design needs.

`bridge_nhl_prop_game_ids.py` was written 10-03 for
[[project_nhl_props_cannot_join_their_game_1003]] and was in **NO workflow**, so
it had never run — the third unscheduled fix found on 11-06, after
`generate_dawg_multisport` and the NCAAB pricing step. Backfilled: **260 of 260
prop games resolved (100%), 0 ambiguous**; readback confirms **83,986 of 83,986
rows** now carry `ctx_game_id`. Scheduled in `nhl_pipeline.yml` between prop
identity enrichment and the playbook scorer (51 steps, YAML revalidated). Also
unblocks NHL props on game detail, which is handed the numeric id.

### R199 · NHL prop selection: the gradient is in the OPPONENT, not player form
Joined 43,364 graded NHL prop rows to their opponent's fields. Every market
loses as a blanket — sog_over −4.95pp, goals_over −2.84pp, sog_under −1.75pp,
points_over −4.18pp, goals_under −3.33pp, assists_over −4.34pp; only
saves_under is positive at +4.49pp on n=302 — so surfacing 84k rows cannot be
defended. A ~240-cell scan found 3 cells clearing a Wilson 95% lower bound,
which is AT OR BELOW the ~6 that chance produces at that multiplicity. Not
quotable; recorded so they are not rediscovered as findings.

What DOES separate, on a monotonic quartile test (one hypothesis per
market × variable rather than one per cell):

* `sog_under` × opponent `l10_goals_against_per_game` — monotonic, spread
  3.2pp; the lowest-GA quartile sits at **−0.1pp on n=1,787** against a
  −1.75pp market baseline. One variable, no stacking, 1.6pp of improvement on a
  four-figure sample.
* `points_under` × opponent `goalie_sv_pct` — monotonic, spread 2.2pp
  (n≈950/band).
* `saves_under` × opponent `goalie_gsaa` — monotonic, spread 25.4pp
  (n≈67/band, so the shape is suggestive and the level is not).

And player form runs BACKWARDS wherever it is monotonic at all:
`assists_over` × season hit% goes −3.3 → −5.1 across quartiles, `saves_over` ×
L10 goes −8.4 → −11.9. The three form fields the prop rows carry
(`player_season_hit_pct`, `player_l5_hit_count`, `player_l10_hit_count`) are
the only inputs they have, and they are the ones with no forward gradient —
the market already prices recent form, and over-prices it.

NEXT, in order: write the opponent fields into `props.signals` at scoring time
so `signal_attribution` accrues per prop and the weekly refit measures them
properly instead of via a one-off study (`signals` holds
`{'two_sided_price': True}` and nothing else today); then tier on the measured
gradient, because every row is COVERAGE so a per-game cap is meaningless while
all ~140 rows in a game score identically; then publish only cells whose lower
bound clears their own breakeven on FORWARD data. The gradient is real. No cell
is profitable yet.

### R200 · a WITHDRAWN pick does not clear its read (2026-11-06)
`sync_jerry_reads_from_ctx` only writes rows where `primary_play` EXISTS, so when
the engine withdraws a pick — on 11-07 the new ensemble juice cap refused six
moneylines and the bespoke path had no alternative, leaving `primary_play` null —
the read kept advertising the withdrawn play. Seven reads on 11-07 still showed
`Utah St. ML -20000`, `New Mexico ML -10000`, `Dayton ML -8000`,
`Saint Joseph's ML -4000`, `Davidson ML -780`, `St. Bonaventure ML -350` and one
orphaned total, after the resolver had correctly refused all of them. Cleared by
hand to `call_market='pass'` with the price nulled, readback confirms 0 remaining
past -300.

The systemic fix is one of two, and it needs a decision on which:
* the resolver emits an EXPLICIT pass `primary_play` instead of null when it
  withdraws, so the sync has something to propagate; or
* the sync treats "read has a live call AND ctx has no primary_play" as a
  withdrawal and passes the read.

The second is riskier on its own — a null `primary_play` also means "the resolver
has not run yet", and clearing on that would wipe good picks before the daily
run. The first is unambiguous and is the one I would take
([[feedback_late_data_must_invalidate_derived_output]]).

---

## 2026-11-27 (late) — opened from the surface-record read + the ladder repair

Andy: *"Track all of those and lets chekc on results tomorrow. Fix any
remaining isseu im calling it"*

Two were fixed in the same turn and are listed DONE with their SHA. The rest
are tracked, not started. Every number below was measured live tonight, not
recalled — the three that read as surprising (B230, B232, B233) were each
re-measured against the table before being written down.

### B229 — DONE 2026-11-27 — the ladder graded nothing for 21 days
`resolve_ladder_results._grade_prop_rung` had three stacked breakpoints, each
returning `None`, which is also what "not graded yet" looks like: both lookups
queried `mlb_pipeline_props` only while the qualifier has been cross-sport
since September; `_PROP_TYPE_MAP` hand-listed 14 of the 64 real `prop_type`
values; and the token regex could not match a two-word token (`PASS TDS`).
Also: `--since` bounded the *pending* fetch, so the 11-11 rung had aged out of
the retry window permanently, and the step exited 0 while printing declined
rungs, so no `step_failed` row ever existed. Replaced the map with the exact
inverse of `steam_room_ladder`'s label transform (round-trip verified on all
64 `(prop_type, direction)` pairs live, 0 failures), keyed the lookup on
`game_id`, unbounded the pending fetch, and made a rung ungraded past
`STALE_GRACE_DAYS` exit 1. 5 rungs graded, 0 ungraded.
Record moved 33-27-1 → **34-31-1, 52.3%, -8.89u, -13.48% ROI**.
Guard: `test_ladder_prop_resolution.py`. SHA `2c113394`.

### B230 — DONE 2026-11-27 — NCAAB lost its started-game filter silently
`assert_slate_freshness.TIME_COL['NCAAB']` was `kickoff_utc`.
`ncaab_game_context` has 117 columns and not that one, so the schema
intersection set `tcol = None` and every started NCAAB game stayed in the pool
the block exists to filter — the guard ran green while not guarding. Now
`game_time_et` (1,237 filled; stores UTC despite the suffix, which is what the
`t > now` compare wants). The class fix matters more than the instance: a
configured-but-absent name is now a **finding** via `check_time_col_config`,
run as its own pass from `main()` because `check_sport` has four early returns
that would swallow it. Verified by reverting the name in memory — the check
fires; with no entry at all it stays silent, since that is a declared gap.
Guard: 5 cases in `test_ncaab_season_and_names.py`.
VERIFY: `python assert_slate_freshness.py --sport NCAAB --warn-only`

### B231 — OPEN — `build_scenarios_ncaab` returns [] on a blocker that is gone
The stub's docstring (2026-08-11) says `close_spread` / `close_total` /
`home_ml_close` / `home_adj_em` / `spread_result` / `total_result` are "all
NULL across the entire table" at 5,911 rows. Measured 2026-11-27 over 12,944
rows: `close_spread` **11,076**, `close_total` **11,088**, `home_ml_close`
**10,901**, `spread_result` **10,977**, `total_result` **10,988**,
`home_win` 12,825. Only `home_adj_em` (1,060, 8.2%) is still thin. Three of
the four scenario families named in that docstring have been buildable for
months and NCAAB has no row in `scenario_audit` because of a stale
measurement. Docstring corrected with the live fill and the `return []` left
in place deliberately — `scenario_audit` is a published surface and Andy sees
it before it carries NCAAB. **This is the decision to make, not a bug to fix.**
Do not copy `build_scenarios_ncaaf`: see B232.
VERIFY: fill counts via `PostgREST count=exact` on `ncaab_game_results`.

### B232 — OPEN — one column name, opposite fill, and no fallback in the copy-source
`ncaab_game_results` is the only results table carrying BOTH names, and it
fills the opposite one from football:

```
ncaab_game_results   close_home_ml      0 / 12,944   home_ml_close  10,901
ncaaf_game_results   close_home_ml  4,096 / 16,004   home_ml_close  400/42703
nfl_game_results     close_home_ml  5,569 /  7,550   home_ml_close  400/42703
```

`build_scenarios_ncaaf` reads `row.get('close_home_ml')` with no fallback.
That is correct for football and silently all-None on NCAAB, so any copy of it
grades every NCAAB scenario at the -110 default with no error raised. Readers
across the repo mostly use a `close_home_ml or home_ml_close` chain and are
fine; the no-fallback single-name uses worth auditing before they touch NCAAB
are `compute_scenario_audit`, `compute_scenario_audit:521`'s accumulator, and
`assess_football_engine`. Blocked on nothing — it is an audit, not a fix.

### B233 — OPEN — 28 of 64 NCAAB games inside 30h have no context row
Surfaced by B230's fix the moment the guard started working. All 28 are
2026-11-28 (Arizona @ Mississippi, Providence @ BYU, Alcorn St. @ Georgia
Tech, …). The context builder runs in the morning, so this is very likely the
30-hour window reaching into a slate that has not been built yet rather than a
failure — which is exactly the cry-wolf shape `assert_slate_freshness`'s own
header warns about. **Decide after tomorrow's builder run**: if the 11-28 rows
exist by mid-morning, the window needs a "not before the builder's own hour"
bound; if they do not, it is a real gap.

### B234 — OPEN — the ladder qualifier is firing one day in five
13 rungs in August, 29 in September, 19 in October, **6 in November**, against
a one-per-day design. Separate from B229 — selection was never broken, it is
under-firing. Needs the qualifier's own gate audited against the November
board, not the resolver.

### B235 — OPEN — a read's ML price and its context's close disagree
On tonight's NCAAB board, three post-8pm games where the `game_read` snapshot
and `ncaab_game_context.{home,away}_ml_close` carry different prices:
Jacksonville St. read **-258** vs context **-225**; North Texas **-265** vs
**-250**; Pacific **-220** vs **-275**. Pacific moves the other way, so this
is not a uniform staleness offset. Until it is explained, quote the context
close for anything user-facing and say which column it came from.
Family: `[[feedback_a_stale_line_beside_a_current_price]]`,
`[[feedback_market_refreshes_the_pick_does_not]]`.

### B236 — OPEN — `test_closing_line_value.py` is an analysis script named `test_*`
It exits 1 when its feature cache is empty ("closing lines available for 0
game/sport keys — run `extract_line_features.py` first"), which is honest for a
script and wrong for a test. It is NOT registered in `run_guard_tests.py`, so
CI is unaffected, but any `test_*.py` sweep reports it failing forever and
trains the reader to ignore a red line. Either rename it to `clv_report.py`
(grep first — the docstring is referenced by name in notes) or have it exit 0
with a "no data yet" note and keep exit 1 for a real CLV regression.

### Carried, unchanged tonight — the data gaps behind several of the above
- **B237 — OPEN — NCAAB stores no spread/total juice.** `close_total` /
  `close_spread` with no odds column anywhere. This is the blocker on a
  priced NCAAB total edge *and* on verifying any teaser price, which is why
  tonight's parlay request could only be answered on moneylines.
- **B238 — OPEN — `projected_spread` is anti-predictive vs the close.**
  MAE 11.10 vs the line's 9.59, corr **-0.0723**, t -2.25. Do not build a
  scenario or a signal off it (bears directly on B231).
- **B239 — OPEN — NCAAB opening lines exist only for 2026-27.**
  `home_ml_open` 1,046 of 12,944 (8.1%). No open-to-close move can be
  measured before this season.
- **B240 — OPEN — `nhl_game_results` has no `close_spread` at all.**
- **B241 — OPEN — MLB money flow is unmeasurable.** 298,448 `public_splits_v2`
  rows, the most of any sport, and no start-time column on
  `mlb_game_context` or `mlb_game_results`, plus zero MLB rows in
  `line_history`. Adding a start time unlocks the largest block of splits
  history we hold.

---

## 2026-11-28 — from the overnight log review + the ladder/NHL work

### B243 — OPEN — the `nfl_game_context.result` 42703 burst, caller unknown
Hundreds of `column nfl_game_context.result does not exist` (interleaved with
`nba_game_context.result`) between 01:54:06 and 01:56:12, inside the
`mlb_pipeline` tail. Cleared by reading: `steam_room_ladder` (uses `select=*`
for this class), `generate_ledger`, `audit_context_column_fill`,
`audit_pick_signal_exposure`. Next step is bisecting the mlb_pipeline tail
steps, not more grepping. A 42703 on a read usually means a swallowed 400 and
a dark surface, so this is worth closing out.

### B244 — SUPERSEDED 2026-11-28 — see the FIXED entry below, do not work this one
`consistency_watchdog` CRITICAL on both 11-27 and 11-28: NBA ML 6/11 then 1/4,
NHL 8/15 then 7/13 with no shadow model. *"Games without a shadow silently
no-op the LR gate."* A gate that fails open on over half of two sports'
boards, two days running.
This statement of the problem is accurate but the cause guessed here was
wrong — it is not a missing model, it is that **the shadow was computed every
cycle and discarded every cycle**. Root cause, fix and what was deliberately
left are in **B244 — FIXED 2026-11-28** further down this file. Kept rather
than deleted so the original framing stays auditable
(`feedback_a_stub_can_outlive_its_blocker`).
VERIFY: `python consistency_watchdog.py --dry-run --check lr_shadow_coverage`

### B245 — OPEN — 5 nightly_cross_sport step failures, uninvestigated
Run 46070996579 (2026-11-28T03:33): `grade_public_receipts.py` exit 2 after
16s, `reconcile_stale_side_receipts.py` exit 1 after 90s,
`receipt_divergence.py` exit 1 after 60s, `audit_read_conviction_coverage.py`
exit 2 after 31s, `backfill_ncaab_receipt_prices.py` exit 1 after 120s.

### B246 — OPEN (Andy's call) — NHL totals are NOISE, not an anti-signal
NHL total reads 25-43, n=68, 36.8%, -29.13% (-2.18 SE), negative in BOTH date
halves (-26.90% / -31.37%). Fading them measures 63.2% / **+13.13%** (+2.18
SE) and the blind-under control rules out a side bias (blind UNDER 48.0% /
-8.31% on n=406). **But the mechanism test refuses it:** projected_total MAE
1.88 vs close_total MAE 1.82, and `corr(model-close, actual-close) = +0.0181`
on **n=418**. An invertible signal needs that negative; +0.018 is noise.
Same reasoning as `ncaaf_shadow_total_fade.py` (2026-09-30), where a BETTER
looking fade (27-12, +12.55u) was shadowed rather than shipped.
Recommendation: shadow, not ship. Needs a `--sport` flag on
`ncaaf_shadow_total_fade.py`, which is hardcoded to `ncaaf_game_context`.
NHL ML is fine and stays live (+1.17%, +2.63 SE, stable across halves).
Separately: **NHL conviction is non-monotone** — the 50-60 bucket is half the
sample (n=224) at 47.3% / -12.69%.

### B247 — OPEN — nba_game_context is missing nearly every market column
138 columns against nfl_game_context's 237: no `close_home_ml`,
`close_away_ml`, `home_ml_odds`, `away_ml_odds`, `current_total`,
`kickoff_utc`, `open_home_ml`. And something sends HOCKEY names at it —
`close_puckline_home`, `close_puckline_home_price`,
`close_puckline_away_price` all 42703'd against nba_game_context at
01:59:58. A sport dispatch is falling through to the NHL branch.

### B248 — OPEN (needs Andy) — prop_jerry wrote 2,592 NO_ACTION of 2,600
On 2026-11-27: 2,600 prop receipts, **2,592 `NO_ACTION`**, and 311 of them
carry a LEAN tier. Eight real plays, all NFL, 1-7. NBA (1,744 receipts) and
NHL (822) published nothing at all. A LEAN-tier pick resolving NO_ACTION is
either the gate working correctly or a dead publish path, and those are
indistinguishable from the outside. One question settles it.

### B249 — OPEN — the ladder ranks on a key that is uninformative or inverted
`candidates.sort` uses `-(gates_passed)` as its second key. Measured on the
ladder's own 65 graded rungs: gates=4 is 23-13 (63.9%, +3.51%) and gates=5 is
10-13 (**43.5%, -25.25%**). Sorting DESC therefore prefers the worse bucket.
Also open on the same decomposition, both left alone by Andy's 11-28
price-floor-only call: **STRONG is 9-16 (36.0%, -38.47%)** against PRIME's
62.5%, and **44 of 65 rungs are props with `edge_pp` and `model_win_prob`
both NULL** — the edge and calibration gates do not apply to two thirds of
the ladder, and those rungs go 50.0% / -16.87%.

### B250 — DONE 2026-11-28 — the ladder had no price gate
25 of 65 rungs at -130 or shorter produced -10.27u of the lifetime -8.89u;
plus-money rungs are 0-4. `LADDER_PRICE_FLOOR = -131`, a REJECT, applied in
the standard scan AND the relaxed 2-dry-day scan. A missing price is allowed
(the 4 NULL-odds NBA rungs were a snapshot bug, not a short price). In-sample
the floor moves the surface 52.3%/-13.68% -> 65.0%/+3.44% on n=40; it ships on
mechanism, not on that number. Guard: `test_ladder_price_floor.py`.
**Corollary worth keeping:** loosening to hit the one-per-day design target is
what produces the losing buckets (2-gate 0-1, 3-gate 1-4 at -67.01%), so the
target itself is the defect. A dry day is cheaper than a -110 coin flip.

### B251 — DONE 2026-11-28 — the ledger was blind to NFL and NCAAF
`generate_ledger` selected `close_home_ml` and read `home_ml_close`. Measured:
0 of 1 NFL and 0 of 13 NCAAF chalk candidates on the 11-27 board; 1 and 13
after. Fixed with `_ML_ALIASES` + `_first_ml`. Guard:
`test_ledger_ml_aliases.py`. SHA `41688f85`.

### B244 — FIXED 2026-11-28 — the LR shadow was computed every cycle and discarded every cycle
Root cause measured: **every NBA and NHL LR feature is a closing price**
(NBA `close_spread/close_total/close_home_ml/close_away_ml`, NHL
`close_puckline/...`). The context builder runs the gates on the
**in-flight** row before prices land, so `n_imputed == len(features)`,
`_is_blind` correctly returns True and `_lr_predict_ml` returns None — and
**that exit records nothing**. NFL also carries
`home_rest/away_rest/div_game` and can never be fully blind, which is the
measured reason NFL (152/156) and NCAAF (277/277) looked healthy while
**NBA rl ran 38/150 (26.6%), NHL totals 1/88, NHL rl 0/26**.
`apply_pick_gates_post_pass.py` is the only place the shadow is computable
(it reads rows back after prices land) and it dropped it on **both** exits:
`before == after` counted as "unchanged", and a tier-raising shadow was
refused as a promotion. Downstream `jerry_anchor_potd` reads the absent key,
computes `p_support = None` and admits the candidate **UNCHECKED** —
**5 of 28 POTDs since 11-01** (2-3; **n=5 is exposure, not harm**).
FIXED: the shadow is persisted on its own, merged onto the stored pick so no
tier/side/label/conviction can change; read-back verified; `--shadow-only`
separates the evidence half from the demotion half; NHL gets its own step
(NBA/NFL/NCAAF already run the full pass).
A BUG IN THE FIX, caught by measuring: the first version tested
`pp.get(k) is None` AFTER the gate call, but the chain **mutates pp in
place** on the abstain paths, so it compared the dict with itself and missed
3 of 9 live rows. Snapshot before the call; pinned by the guard.
RESULT: `lr_shadow_coverage: clean`, watchdog exit **2 -> 1**, so the
`daily_card` step that was red on all 8 runs today goes green
(`--detector` records exit 1 as a finding and leaves the run green).
STILL OPEN, deliberately: NHL's demotion half (8 picks would move — a
pick-behaviour call, like NBA got on 11-18); the check's denominator still
demands an ML shadow on **total** picks in two sports with no total model;
and the POTD gate still FAILS OPEN on an absent shadow (n=5 is no basis to
make it refuse).
VERIFY: `python test_lr_shadow_persisted.py` ; `python
consistency_watchdog.py --dry-run --check lr_shadow_coverage` ; `python
apply_pick_gates_post_pass.py --sport NHL`

### B252 — OPEN — context and results disagree on HOME/AWAY on 27 NCAAB games
`ncaab_game_context` and `ncaab_game_results` swap home_team/away_team on 27 of
1,135 matched games since 2026-11-01 (2.4%) **while leaving the price columns
in their original slots**, so at least one table pairs moneylines with the
wrong team. North Texas 2026-11-27: context says home at +202, results says
away at -250; it won 75-73 as the -250 favourite.

Likely **explains B235** — Jacksonville St. and Pacific, two of the three games
in that read-vs-context price disagreement, are both in the flipped set, and an
orientation flip accounts for the non-uniform direction that made staleness an
unsatisfying explanation.

Blast radius is anything deriving a team's price from a context table by
home/away, including the parlay boards (favourite = `min(home_ml, away_ml)`,
then name the team in that slot). Results can be cross-checked against a box
score and context cannot, so results is the more likely authority — needs an
external source to confirm before either is treated as truth.
VERIFY: match the two tables on (game_date, sorted team pair) and compare
home_team; check whether home_ml_close travelled with the team or the slot.
Family: [[feedback_orientation_is_not_a_fact_at_a_neutral_site]],
[[feedback_one_column_two_side_conventions]].

### B252 — PARTIALLY FIXED 2026-11-28 — 17 of 27 NCAAB orientation flips
`ncaab_game_context` established as the wrong table by two independent
witnesses: `ncaab_game_results.game_id` encodes `{date}_{away}_{home}` (1,412
match, 0 match the reverse) and `public_receipts.matchup`, a different writer,
agrees with results on every case checked. Repaired the 17 rows where the
price stayed in the home/away SLOT, so swapping `home_team`/`away_team` makes
the whole 117-column row agree. `repair_ncaab_context_orientation.py`
(read-only without `--apply`, snapshots first); patched 17/17, read-back
confirmed. Snapshot `docs/repairs/ncaab_orientation_20261128T155933Z.json`.
STILL OPEN: 5 rows where the price travelled WITH the team (swapping names
would break a correct pairing — needs every side-keyed column judged) and 5
with a NULL price. **AND THE UPSTREAM CAUSE IS UNFIXED** — the writer that
inverts orientation has not been found, so new flips will keep appearing.
VERIFY: `python repair_ncaab_context_orientation.py` (plan only).

### B253 — OPEN — 58 writers are reachable from nothing, and they are the detectors
`audit_unscheduled_writers.py` over 515 writers: 58 reachable from no workflow
and not imported by anything that is. The list is disproportionately the
audits that would catch the bugs this repo keeps hitting —
`audit_dark_signals`, `audit_unfireable_signals`, `audit_receipt_grades`,
`audit_signal_conditions_all_sports`, `audit_prop_lookback_leak`,
`calibrate_signal_weights`, `calibrate_prop_signals`. Separately,
`audit_context_column_fill.py` (the cross-sport schema contract audit) is in
no workflow and no guard suite, and **exits 0 even with 58 findings**, so it
cannot be wired as a detector without first giving it a severity split.
This is the single best explanation for why the schema-drift class recurs.

### B252 — FIXED 2026-11-28 — NCAAB orientation drift was neutral-site, both writers now guarded
Root cause measured: **27 of 27 disagreements were `is_neutral_site`**
(19.4% base rate; **0 of 893** true home games). At a neutral site the book
designates a nominal home and revises it. Two writers held no shared
orientation — `ncaab_game_context.py` wrote the names + ~40 side-keyed model
columns, `ncaab_odds_pull.patch_context` wrote the market prices keyed on
`game_id` ALONE — and in `ncaab_pipeline.yml` the pull is step 334 and the
builder step 349, so a revision between them left the row contradicting its
own prices.
FIXED: (1) `patch_context` reads the stored names BEFORE the PATCH and
transposes the patch (swap both ML alias pairs, negate `close_spread`, leave
`close_total`) when the row faces the other way; names matching neither side
are refused and counted. (2) `build_context_row` takes the stored
orientation and swaps the raw team names AT THE SOURCE, so all 40 derived
columns align by construction; `fetch_stored_orientation` skips a failed
batch rather than reading it as "no row". Invariant: **orientation is set at
insert and never flips.**
The 17 repaired rows were verified safe against published history: **105
receipts across those games, 0 keyed on the pre-repair orientation.**
NOT A DEFECT, deliberately left: the 10 remaining rows are internally
consistent (each team keeps its own price) and differ only in nominal home.
VERIFY: `python audit_orientation_agreement.py` ; `python
test_orientation_detector.py` ; `python ncaab_odds_pull.py --dry-run`

### B253 — PARTIALLY ADDRESSED 2026-11-28 — the orientation detector now exists and is wired
`audit_orientation_agreement.py`, cross-sport, pregame, wired into
`ncaab_pipeline.yml` as `run_step.sh --detector` after both writers.
Classifies DESYNC (exit 1) vs CONVENTION (report) vs UNADJUDICABLE, because
a detector that failed on any disagreement would fire on ~11% of neutral
games forever and get muted. Also fails on sight for any disagreement on a
NON-neutral game (base rate 0 of 893). Verified historically: replaying the
pre-repair snapshot gives **DESYNC on 17 of 17**.
STILL OPEN, unchanged: **58 of 515 writers are reachable from nothing**, and
they are disproportionately the audits that would catch this class
(`audit_dark_signals`, `audit_unfireable_signals`, `audit_receipt_grades`,
`audit_signal_conditions_all_sports`, `audit_prop_lookback_leak`,
`calibrate_signal_weights`). `audit_context_column_fill.py` is in no
workflow and no guard suite and **exits 0 even with 58 findings**, so it
still needs a severity split before it can be wired.

### B255 — OPEN — four graders join on (date, home_team, away_team), which a neutral site can break
`grade_potd.py:315` and `:383`, `resolve_potd.py:78`,
`audit_locked_pick_drift.py:94`, `line_integrity.py:179` all key on the
ORIENTED triple. `grade_ledger_snapshots.py:159,196` already retries the
flipped pairing, which is the pattern to copy. On a neutral-site game whose
two sources disagree, an oriented join silently returns no row — and a
lookup miss that reads as absence is how a receipt goes ungraded
(`feedback_a_lookup_miss_became_a_settled_void`). 10 such NCAAB games exist
right now. Fix: match on `{game_date, frozenset(home, away)}`.
NOT the same fix as B252 — that one made each ROW self-consistent; this one
makes the JOIN orientation-blind.

### B256 — OPEN — nfl_game_context has home_ml_close but no away_ml_close
Found by `audit_orientation_agreement.py` on its first run: resolving the ML
columns independently returned the mismatched pair
`home_ml_close`/`close_away_ml`. Two different columns with different fill,
compared as the two sides of one market
(`feedback_a_zero_fill_column_can_have_a_populated_twin`). The detector now
requires both halves of a family, but the schema asymmetry remains and any
other reader doing a per-column alias search hits the same trap. Audit
readers of `nfl_game_context` ML columns, or add the missing twin.

## 2026-11-30 — queued by Andy during the NCAAB engine work

Andy, mid-session: *"Add to list/queue the visual rework of nba/ncaab game
card when clicking on matchup, also add ufc card and overall product review,
we havent discussed that in a while but first we need to finish the under the
hood engine concept we discussed for ncaab, then it probably needs to be
compared against nba to see where we stand with both as a whole."*

**Sequence is explicit and is not to be reordered:** finish the NCAAB engine
first, then the NCAAB-vs-NBA comparison, then the visual work.

- **B258 · NCAAB vs NBA engine comparison — where do we actually stand**
  Once the NCAAB panel lands, run the same measurement battery against NBA
  and put them side by side: projection accuracy vs the market (MAE, bias,
  corr), ATS/OU record by edge band on a time-split holdout, which pick types
  each sport can emit, and which tier caps each carries. NBA showed STRONG
  tiers in the 14-day scan where NCAAB showed none, so the two are not in the
  same state and the gap has never been quantified. Blocked on B259.

- **B259 · The NCAAB decision layer (the panel)** — in progress 2026-11-30.
  Four lenses (KenPom efficiency, four factors, Monte Carlo, money flow),
  each emitting its own spread read, total read and confidence, stored per
  game so disagreement is visible and gradeable. The engine then decides from
  the panel PLUS ATS trends, regression, MC probabilities and money-flow
  TREND; lens agreement becomes an input to conviction. Jerry is repointed to
  narrate that decision rather than forming a parallel one.

- **B260 · Visual rework: the NBA / NCAAB game card (matchup detail)**
  Andy: *"Dont love how the cards look or read. The goal is to be informative
  even to the most casual bettor"* and *"the game card is not helpful to users
  and needs to be up to par to MLB."* Known concrete defects from the
  2026-11-30 QA of Rider @ Connecticut, all on one screen:
    * "range across models" rendered `47.2–47.2` — a range with no range in
      it, because only one lens reported
    * `V4 not reporting · MC not reporting`, and every MC probability box
      (home/away win, over/under, mean, std) showing `—`
    * `SITUATIONAL RECORDS` header with no content under it
    * PER-MODEL PREDICTIONS showing per-team columns as `—`
    * `PROJ 63.8 blend` under two teams at 66.5 and 66.0 — the label says
      "blend" for what is a possession model, which reads as broken
    * every LINE MOVEMENT tile reading `no open`
    * `SPREAD H —`, `UCONN ML —`, `RID ML —` with only the total priced
  Benchmark is the MLB card. Depends on B259 for the panel content.

- **B261 · UFC card** — scope not yet discussed. Andy flagged it as due for
  the same treatment; no measurement or design work started.

- **B262 · Overall product review** — Andy: *"we havent discussed that in a
  while."* A full pass across surfaces rather than a single defect.
