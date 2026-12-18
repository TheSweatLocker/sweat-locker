#!/usr/bin/env python3
"""Run the guard unit tests. Exits non-zero if any case fails.

== WHY THIS EXISTS (2026-11-16) ===========================================
ANDY: "for naythign that we just dfound it needs to be fixed so it stops
fucking ahppening, same shit conotinue to ahpen day after day this is
unsat".

He is right, and this file is the answer to the "stops happening" half.
Measured today: **no unit test runs in CI anywhere in this repo.** Every
workflow step is a pipeline script or a detector against live data, so a
guard can be silently wrong for weeks and only the symptom shows up —
which is exactly how a bare spread label reached the public record three
separate times (2026-10-31, 2026-11-08, 2026-11-16) while
`public_receipt.unactionable`, the guard written to stop it, sat there
being asked the wrong question.

Live-data detectors cannot cover this. They can only see what today's
board happens to contain, so a parser that mishandles "Cincinnati
Bearcats ML" is invisible until Cincinnati plays. Tests pin the
adversarial cases that production rarely produces, and the two bugs they
caught WHILE BEING WRITTEN make the point:
  * `_AFTER_MARKET_LINE_RE` recovered a **55-point spread** out of
    "Golden State Warriors ATS (Jerry 55/100)" — under _LINE_SANITY_MAX,
    so nothing downstream would have refused it.
  * `_bet_market` read a bare ±1.5 as a puckline on sports that have none.

FAST AND OFFLINE BY DESIGN for the guard tests, so this can gate the card
build rather than run after it. `published_positions` needs the DB for its
live lookup, but its self-test covers only the pure label parser and the
`opposing` comparison, so it runs anywhere.

Named explicitly rather than glob-discovered: this directory also holds
`test_fade_jerry_agreement.py` and `test_sor_fade_vs_fav_control.py`,
which are measurement studies against live data, not unit tests. Add a
line here when you add a test.

    python run_guard_tests.py
"""
from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

#: (label, argv). Each must exit 0 on pass and non-zero on failure.
SUITES = [
    ('receipt line guard (public_receipt)',
     [sys.executable, 'test_receipt_line_guard.py']),
    # The breakeven bar's price parser, which since 11-25 feeds the live
    # edge_weight bar and not just the stored column. Pins BOTH halves of
    # the 11-27 finding: a value inside +/-100 is not American odds and
    # must not price a firing (333 of 4,987 NCAAB 2024-25 pairs carry one;
    # a stored -81 became a 44.75% bar, a favourite below a coin flip),
    # AND an extreme price must still price it (452 rows out to -100000
    # are real -- coherent overround, mean 26.6-point spread, favourite
    # won 450 of 452; dropping them would flatter every favourite signal).
    # Offline, pure function.
    ('american odds guard (breakeven bar)',
     [sys.executable, 'test_american_odds_guard.py']),
    ('published positions / label parser',
     [sys.executable, 'published_positions.py']),
    # The card's bet-identity keys and the CARD_FLOOR refill ladder. Pins
    # the 2026-11-24 duplicate (one bet, two slots, the card's only winner
    # counted twice) and the two-stage floor, whose job is to keep the
    # DotD/prop caps from either cutting the card off or quietly undoing
    # themselves. Offline; verified to import with .env moved aside.
    ('card dedupe keys + CARD_FLOOR ladder',
     [sys.executable, 'test_card_floor_and_dedupe.py']),
    # 2026-12-04. The unified floor fill capped itself at "no more than what
    # the card earned", which is right at 1-3 earned and DEGENERATE at zero:
    # min(4, 0) == 0 disabled the rescue entirely, and on 12-03 a 40-game
    # slate shipped a Sweat Card with no picks at all while the floor pool
    # held 8 candidates. Pins that zero earned rescues up to the weak-rung
    # limit, that every non-zero case is unchanged, and that the republish
    # hard-lock still inspects the lists the app renders. Arithmetic only.
    ('unified floor fill at zero earned',
     [sys.executable, 'test_card_floor_zero_earned.py']),
    # 2026-12-04. edge_weight tested the sample floor BEFORE the breakeven
    # bar, so a signal with a known hit rate under its own bar collected
    # RAMP_UP_PRIOR (0.50) whenever its sample was under 25 -- the largest
    # weight the function emits, paid to the signals we have the most
    # evidence against. 303 registry rows qualified (NFL 70), including
    # injury_out at 9.5% right on n=21. Pins the ORDER: measured-bad earns
    # 0 at any n, while the ramp-up still survives for a measured-GOOD thin
    # signal, unmeasured still takes the floor, and the per-market bar is
    # respected rather than a flat constant. No network call.
    ('edge_weight: a bad measurement is not a missing one',
     [sys.executable, 'test_edge_weight_bad_measurement.py']),
    # 2026-12-04. The +150 ML dog ceiling leaves the +100..+150 band open,
    # and inside it the split is CORROBORATION not price: one signal
    # 21-35 for -20.66% ROI (n=56, z=-2.23) against positive on two or
    # more, with the same ordering in every favourite band. Pins that a
    # lone-signal dog is withdrawn, that 2+ and every favourite are
    # untouched, that a pick with no countable trail skips the gate and
    # says so, and that the gate is wired into every sport chain rather
    # than merely defined. No network call.
    ('ml dog corroboration (a lone signal on a dog)',
     [sys.executable, 'test_ml_dog_corroboration.py']),
    # 2026-12-06. `.env` is gitignored, so CI has none, and
    # ncaab_engine_score.py read it with a bare open() -- FileNotFoundError at
    # IMPORT on every run since the file was added 11-30, under a step with
    # continue-on-error, so the run stayed green and the column was written
    # only by hand (0/24 on 12-03, 14/18 on 12-04). Fixing that file alone did
    # NOT fix it: it importlib-loads ncaab_engine_v1.py, which carried the same
    # bug spelled differently, so a grep for one form missed the other. This
    # actually imports every scheduled script in a directory with no .env.
    ('.env must be optional on a CI runner',
     [sys.executable, 'test_dotenv_optional_in_ci.py', '--static-only']),
    # 2026-12-06. Companion to the above, for the schedule rather than the
    # code. mc/panel were never broken -- 100% filled on all nine NCAAB slate
    # dates -- but every cron lands 5-8h late (median 6.95h, n=116), so the
    # earliest lens write of the day arrived 14:10 ET and the 12-04/12-05
    # slates were stamped 21:00 and 20:47 ET, after the whole slate tipped.
    # Pins that a full-mode slot still lands before noon ET at the measured
    # offset, that nothing fires before 05:00 UTC (the previous ET day), that
    # every slot has an explicit mode case rather than a silent fallthrough,
    # and that all four lens writers run through run_step.sh so the next
    # crash reaches workflow_heartbeat instead of a collapsed log line.
    ('ncaab lens schedule + failure visibility',
     [sys.executable, 'test_ncaab_lens_schedule.py']),
    # 2026-12-06. Both NCAAB total branches in ncaab_resolve_primary_play
    # built 'label': f'{side} {close_total}' and never set 'line', so
    # posted_market_gate stamped the pick NO_LINE and it could neither
    # publish nor grade: 100 of 1,312 stored NCAAB picks, every one a total,
    # every one with close_total present; NBA/NCAAF/NFL/NHL all 0, because
    # repair_spread_labels.py was scheduled for them and NCAAB was the only
    # sport absent from its CFG -- and totals the only shape it skipped, so
    # registering NCAAB alone would have repaired none of the 100.
    #
    # The missing line was ALSO masking a missing tier cap: the NO_LINE stamp
    # force-demoted the tier to COVERAGE, which is what NCAAB_TOTAL_TIER_CAP
    # would have done anyway. Setting the line put 6 uncapped UNDER totals at
    # PRIME/STRONG on the 12-06 board. Stored NCAAB totals graded at their
    # PUBLISHED line are 123-121, 50.4% (+-3.2) on n=244 vs a 52.38%
    # breakeven, so the cap stands and now lives in both writers.
    #
    # Pins the published-number rule (label 'Under 149.5' beats a close that
    # has since moved to 150.5), that a repair never rewrites a label that
    # already had a number, that no ml literal gains a line, and that every
    # total literal carries both a line and the cap. No network, no writes.
    ('total pick line + NCAAB totals cap',
     [sys.executable, 'test_total_line_repair.py']),
    # 2026-12-06. ncaab_mc_simulator draws two independent normals, so the
    # margin is normal and the DOG TAIL IS 2.7x TOO FAT: over 1,429 graded
    # games, dog p<0.15 is n=432 where the sim expected 26.9 wins and got
    # 10. Wilson95 on the actual rate [1.26%,4.21%] excludes the sim's
    # 6.22%; Poisson P(X<=10|26.9)=0.00018. NCAAB-only -- NCAAF x1.18
    # (n=79), NBA n=27, NFL n=14, NHL n=2, all tiny and all the other way --
    # because only NCAAB schedules 30-point mismatches where a normal with
    # sd 13.4 gives a 25-point favourite's opponent 3.1%.
    #
    # defensive_gates uses mc as a DISSENT brake, so an inflated dog tail
    # makes it too permissive on exactly the longshots it exists to stop.
    #
    # Pins the shape rather than the number: full strength below 0.15,
    # identity at and above 0.20, continuous and monotone across the ramp,
    # home/away still complementary, never RAISES a dog probability, the
    # raw value kept for reversibility, and MC_DOG_TAIL_K=1.0 disabling it.
    # Arithmetic only -- no sims, no network.
    ('ncaab mc dog-tail calibration',
     [sys.executable, 'ncaab_mc_simulator.py', '--self-test']),
    # 2026-12-06. ncaab_resolve_primary_play guarded on TIP TIME and not on
    # PUBLICATION, and those are most of a day apart. The 01:55Z run
    # published 17 NCAAB receipts; re-resolving at ~17:50Z was legal under
    # `_has_started` because nothing had tipped, and it rewrote primary_play
    # underneath them -- 21 of 31 rows then disagreed with jerry_reads,
    # including Siena ML @ -195 becoming 'Quinnipiac ML' (opposite sides) and
    # a published sharp_card play erased to no pick at all.
    #
    # A receipt cannot be restated, only voided, so the repair moves the
    # MUTABLE side back to the IMMUTABLE one. Pins that direction: identity
    # comes from the receipt, conviction 0 survives a falsy check because it
    # is a withdrawal, a None line is not written as a key, an empty stored
    # pick differs on every key rather than matching, and a moved total line
    # is caught. Arithmetic only -- no network, no writes.
    ('restore published pick (receipt is immutable)',
     [sys.executable, 'restore_published_pick.py', '--self-test']),
    # 2026-12-06. consistency_watchdog's cross_surface_opposite_sides was
    # CRITICAL on an NBA game -- fade on Orlando, sweat_card on Cleveland --
    # and it is systemic: every opposite-side collision between the Fade and
    # a curated surface is on the SPREAD, 11 of 11 at the receipt layer and
    # 65 at the primary_play layer, and in every one the Fade took the dog
    # while the curated surface took the favourite. The pair goes 1-1 by
    # construction, so the vig is a guaranteed loss.
    #
    # Andy chose the Fade. Measured, and at |line| <= 7 where the collisions
    # sit the two are mirror images on well-powered cells: fade 46-30, 60.5%,
    # +14.79% (n=75) against sharp_card 37-51, 42.0%, -12.24% (n=80).
    #
    # SPREADS ONLY is the part this pins. fade/total is -8.82% (n=66) against
    # sweat_card/total +30.30% at -110 (n=63), and sharp_card/ml is +5.43%
    # on n=204 while the Fade has no graded ml cell -- so "the Fade wins
    # every collision" would hand totals to a losing surface.
    #
    # Also pins that the gate reads the Fade's PUBLISHED plays. Its first
    # version read the unrelated consensus_fade_* columns and would have
    # withdrawn 0 of 640 spread picks; three of the five context tables do
    # not even have those columns. Arithmetic only, cache seeded, no network.
    ('fade wins a spread collision, and only a spread',
     [sys.executable, 'test_fade_collision_gate.py']),
    # 2026-12-06. Andy: "do the one composer per column fix". primary_play
    # has 24 SCHEDULED writers -- one composer per sport plus ~23 post-hoc
    # mutators, each re-implementing whatever invariant it cares about. A
    # Python chokepoint cannot fix that class, because a writer forgetting to
    # call the chokepoint IS the bug. enforce_pick_lock() is a BEFORE UPDATE
    # trigger and cannot be forgotten -- and it was live on 2 sports of 6:
    # NFL 29/29 stamped, NCAAF 70/78, and NCAAB/NBA/NHL/MLB had no
    # pick_locked_at column at all. That is exactly why re-running the NCAAB
    # resolver mid-day rewrote primary_play under 17 published receipts.
    #
    # 20261206a adds the column to those four, generalises the function to
    # resolve each table's OWN start-time column through to_jsonb(OLD) (the
    # old body named kickoff_utc, which only football has), and attaches the
    # trigger. Pins the migration's two CASE maps against the live column
    # names, that a started game still freezes the number, that
    # stamped-not-started still lets the line move, the repo's no-NOTIFY and
    # no-BEGIN rules, and that Python's _same_bet reaches the SAME verdict as
    # the trigger's SQL including the college-name trap. Static only; `--live`
    # adds the schema checks and needs the migration applied.
    ('one pick-lock enforcement point, all six sports',
     [sys.executable, 'test_pick_lock_every_sport.py']),
    # 2026-12-06. Two writers wrote a corrected pick in three statements --
    # clear pick_locked_at, write, re-stamp -- and called it the sanctioned
    # unlock. It had been a NO-OP since 2026-10-31, because 20261007a put
    # back the one line 20260929d removed to make the stamp clearable. Cost:
    # 140 heavy-ML reroutes refused across 11 games, the gate for the
    # documented heavy-favourite trap, with a BLOCKED counter as the only
    # witness. 20261206b replaces the dance with a rule -- ml -> rl/spread,
    # same side, same team, nothing published yet -- and this pins the rule's
    # conjuncts, that publication closes the window, that the two start-time
    # maps (SQL and Python) still agree, and that the dance has not come
    # back. Static only; `--live` adds the schema checks.
    ('the pick lock admits one correction and no dance',
     [sys.executable, 'test_pick_lock_derisk.py']),
    # 2026-12-06. THIS runner is the thing being protected. It runs in ONE
    # workflow -- daily_card.yml -- which installs requests / python-dotenv /
    # python-dateutil / pytz and NOT numpy. The NCAAB MC dog-tail suite is
    # `ncaab_mc_simulator.py --self-test`, pure arithmetic that needs no
    # numpy, but numpy sat at MODULE level, so the process died before main()
    # ran: 14 red daily_card runs and 14 emails on 12-06, each exit 1 after
    # 3-5 seconds. A local run cannot catch it -- this machine HAS numpy, and
    # so does every check that only varies the environment VARIABLES. The
    # variable that mattered was the installed PACKAGE SET. This reads the
    # pip line out of the workflow rather than hardcoding it, and walks each
    # suite's module-level imports transitively through local files.
    ('guard suites import under daily_card deps',
     [sys.executable, 'test_guard_suite_deps.py']),
    ('mlb_pipeline gates its MLB steps and only those',
     [sys.executable, 'test_mlb_offseason_gate.py']),
    ('opposite-sides check excludes a voided receipt',
     [sys.executable, 'test_opposite_sides_excludes_void.py']),
    ('every void records a reason, through one writer',
     [sys.executable, 'test_void_records_a_reason.py']),
    ('cross-sport ROI math (payout, push, unpriced, 2SE)',
     [sys.executable, 'audit_cross_sport_performance.py', '--self-test']),
    # 2026-12-07. The ladder parked and the log blamed the tier, which was a
    # guess the scan computed itself; the real split was 26 of 59 picks with
    # NO rank input at all. These two pin the instrument: every gate exit
    # reports its own reason, and the ML-vs-spread counterfactual is PAIRED
    # (a 134-leg ML ROI differenced against a 43-leg spread ROI compares two
    # populations, not two strategies).
    ("ladder reports the refusal reason the gate gave",
     [sys.executable, 'test_ladder_reports_its_refusal.py']),
    ('NCAAB reroute audit: spread sign, push, paired n',
     [sys.executable, 'audit_ncaab_heavy_ml_reroute.py', '--self-test']),
    # 2026-12-07. NCAAB dog ML is 13-49 / -54.97% on n$=62, clearing 2SE
    # with the same sign in both halves and 0-12 at +201 or longer, while
    # the FAVOURITES are fine (-250..-201 is +2.67%). The bar must hold in
    # both writers and must ACT, not merely log.
    ('NCAAB refuses a dog moneyline, in both writers',
     [sys.executable, 'test_ncaab_dog_ml_bar.py']),
    # 2026-12-07. Subtraction first: a cell losing a third of its stake
    # absorbs every good week, so no hot run is possible while one is live.
    # The detector finds them, anchor_cells declares them with the numbers
    # that earned them, and the gate has to fire in BOTH passes of the
    # defensive stack because apply_ml_lr_override rebuilds the pick after
    # the first one.
    ('anchor detector: bands, halves, denominators',
     [sys.executable, 'audit_anchor_cells.py', '--self-test']),
    ('declared anchor cuts meet their own standard',
     [sys.executable, 'anchor_cells.py', '--self-test']),
    ('anchor gate withdraws, never flips, in both passes',
     [sys.executable, 'test_measured_anchor_gate.py']),
    # 2026-12-09. The 14-day registry cutoff dropped stale rows, and a
    # dropped row is indistinguishable from one never measured -- which
    # scores UNMEASURED_FLOOR_UNKNOWN (0.15), not 0. So the cutoff PROMOTED
    # every signal measured to be worthless: 340 of 719 stale rows, 324 of
    # them from exactly 0.0, 63 of them ANTI_VALIDATED, straight past
    # edge_weight's own `if tier == 'ANTI_VALIDATED': return 0.0`. Pins the
    # invariant that staleness may only LOWER a weight, and that fresh
    # outranks stale in the collision tie-break whatever the sample size --
    # the first cut of the fix muted live evidence on 9 keys.
    ('staleness may only lower a signal weight, never raise it',
     [sys.executable, 'test_stale_registry_cannot_promote.py']),
    # 2026-12-10. 366e3de9 wrapped the pick-gate post-pass in run_step.sh and
    # wrote the continuation as a LITERAL backslash-n on one physical line in
    # nfl_pipeline.yml and ncaaf_pipeline.yml. bash reads that as the letter
    # 'n', so run_step.sh got argv[1]='n' and a command starting with 'n':
    # exit 2 on every NFL run for 4 days, green each time behind
    # continue-on-error. The identical step in nba/ncaab/nhl got real
    # newlines. Invisible on read -- the line looks like its neighbours.
    ('a literal backslash-n is not a line continuation',
     [sys.executable, 'test_workflow_no_literal_backslash_n.py']),
    # 2026-12-10. The release gate is DEFAULT-DENY, which means a bug here
    # does not merely show a stale card -- it either blanks the product or,
    # worse, lets the engine's unapproved pick reach a user. Both directions
    # are asserted: mark_draft must never downgrade an approved card, and an
    # absent key must not release on/after RELEASE_GATE_ACTIVE_FROM while
    # still releasing older cards so nothing is retroactively blanked.
    ('owner curation lock + default-deny release gate',
     [sys.executable, 'owner_curation_lock.py']),
    # 2026-12-10. The gate's activation date exists TWICE -- as a Python
    # constant and as a literal inside get_todays_sweat_card(), because a
    # SQL function cannot import one. Drift is silent in both directions:
    # SQL later serves picks the writers call unreleased (unapproved plays
    # reach users), SQL earlier strips picks the writers call live. The
    # migration header ASKS a reader to move both together; this makes it a
    # mechanism. Proven to fail on each direction and on a blocklist.
    ('release gate: SQL date agrees with the Python constant',
     [sys.executable, 'test_release_gate_date_matches_sql.py']),
    # 2026-12-07. The football fade is the only candidate edge here that has
    # survived a split-half, and every dead edge in this repo died because
    # nothing was written down in advance. This pins the frozen spec: a
    # powered verdict threshold (150 could never pass), prose that quotes
    # the real number, disjoint controls, and a drift guard that notices if
    # generate_the_fade's rule moves out from under the series.
    ('fade forward test: frozen spec, power, drift guard',
     [sys.executable, 'forward_test_fade.py', '--self-test']),
    # 2026-12-07. Andy chose options (a)+(b) of the three that spec
    # printed: run the forward test across two football seasons, and keep
    # the surface labelled `tracking` until it passes. The label was the
    # live defect -- graded_record gated `established` on a POOLED count
    # of 218 fade receipts across every sport, so the tab had already
    # dropped `tracking` on a number that averaged NCAAF rl +15.1% with
    # NBA total -18.0%. This pins that the label is now a MEASUREMENT (it
    # reads FADE_FORWARD_TEST['status'], acts in both directions, and
    # compares TRACKING_MIN_N nowhere), that the flat -110 is gone from
    # the record, and that hit% and ROI share one denominator.
    ('fade label is gated on the forward test, not a receipt count',
     [sys.executable, 'test_fade_label_is_gated_on_the_test.py']),
    # 2026-12-07. Andy: "now fix the other surfaces that label themselves
    # off a count." The detector for the class, so it cannot come back
    # silently: it buckets every evidence-label assertion by what its
    # condition actually reads, and distinguishes PROMOTING a claim on a
    # count (the defect) from WITHHOLDING one (the gate working) -- 7 of
    # its first 8 findings were `unvalidated` refusals, which are correct.
    ('count-gated label detector (self-test)',
     [sys.executable, 'audit_labels_gated_on_counts.py', '--self-test']),
    # 2026-12-07. What that detector pointed at: mine_line_patterns
    # promoted a pattern to VALIDATED at n>=50 with hit_rate >= 50+5pp,
    # and play_of_day DOUBLED a VALIDATED pattern's POTD vote. 2SE at
    # n=50 is +/-14.1pp so +5pp could never clear it; the bar was a
    # coinflip while the bet costs -110 (52.38%), where 35 of the 48
    # VALIDATED patterns fail; and 76.2% of the graded NCAAF sample was
    # captured AFTER kickoff. The weight is now a measurement.
    ('pattern tier standard (price, power, pre-tip)',
     [sys.executable, 'pattern_tier_standard.py']),
    ('POTD pattern weight is measured, not a tier word',
     [sys.executable, 'test_pattern_tier_is_measured.py']),
    # 2026-12-07. Andy: break the games into factors for every sport like
    # college basketball, starting with NBA and NHL. The screen's value is
    # entirely in its discipline, so that is what this pins: a factor with
    # no column DOES NOT VOTE (absent, never counted as 0), an exactly
    # equal gap does not vote, lower-is-better rows invert, a row with no
    # stamp is DROPPED rather than assumed pre-game, and the pre-declared
    # baselines are always present -- those baselines are what exposed NHL
    # 'dog side 61.6% z=+3.71' as the structure of a +1.5 puckline and the
    # 60.6% xGA/60 hit rate as the favourite base rate.
    ('cross-sport factor screen (votes, stamps, baselines)',
     [sys.executable, 'audit_factor_candidates.py', '--self-test']),
    # 2026-12-07. Andy's own factor card went 14-6 then 7-0, pooled 21-6 /
    # +47.37% / 2SE 30.93% -- and most of those plays have NO receipt,
    # because I filtered them out on a 3.0 factor-gap threshold of my own
    # invention. Measured afterwards on 309 clean rows that threshold
    # selected the WORSE half: thin-gap dogs 20-12 (62.5%) against 12-17
    # (41.4%) for wide-gap dogs. So log_owner_card proves the TUPLE and
    # never grades the opinion, and this pins that: its verify() must not
    # reference a factor gap at all, a started game is always refused, and
    # an unmatched fixture is never guessed at.
    ('owner card logger (pre-tip only, no opinion gate)',
     [sys.executable, 'log_owner_card.py', '--self-test']),
    # 2026-12-05. The factor forward series is the only clean evidence the
    # leak-prone context columns will ever have, so its direction logic has
    # to be right: a lower turnover rate points at the team with it, a lower
    # defensive eFG likewise, a MISSING column must not vote at all, and an
    # inverted close_spread must RAISE rather than write every row
    # backwards. Its own --self-test covers those; no network, no writes.
    ('factor forward series direction logic',
     [sys.executable, 'audit_factor_forward_series.py', '--self-test']),
    # The NCAAB engine is the source of the card's NCAAB sides as of
    # 2026-12-01. Pins the sign map (close_spread is a HOME handicap, so
    # the away number is its negation -- getting it backwards publishes a
    # favourite as a dog), that a self-contradictory shipped row is
    # refused rather than resolved, that conviction is the model's
    # probability for the side it picked, and that a DARK scorer produces
    # nothing and vetoes nothing instead of silently removing every NCAAB
    # side. Stubs sb_get; writes nothing and makes no network call.
    ('NCAAB engine drives the card',
     [sys.executable, 'test_ncaab_engine_drives_the_card.py']),
    # The two NCAAB venue surfaces must not count a game played on a floor
    # neither team owns. 266 of 1,692 stored 2026-27 fixtures are
    # neutral-site and 225 of 365 teams carried a wrong home/road record
    # (Creighton read road 3-1 having played no true road game). NCAAF had
    # the guard; the NCAAB leg was a bare WHERE home_score IS NOT NULL.
    # Pins the venue rule (unordered pair, so a flipped-orientation neutral
    # is still caught), the three-state is_home on BOTH legs, all six
    # sports surviving a FULL CREATE, and that as_fav/as_dog does NOT route
    # through venue -- that routing silently shrinks the fav/dog record the
    # moment a third venue exists. Reads the migration files; no network.
    ('NCAAB venue splits exclude neutral',
     [sys.executable, 'test_ncaab_venue_splits_exclude_neutral.py']),
    # 2026-12-01: the refresh helper the venue fix depends on knew only
    # NFL/NCAAF/NBA. refresh_home_road_tendencies('NCAAB') and ('NHL') both
    # raised P0001, and nhl_team_home_road_tendencies did not exist at all --
    # 20261107a was never applied, 24 days after it was written, while two
    # pipelines called it every day with the HTTP status discarded. Pins that
    # every sport a workflow passes is a sport the function covers, and that
    # every call site fails on a non-2xx. Reads the files; no network.
    ('Tendencies refresh covers every called sport',
     [sys.executable, 'test_tendencies_refresh_covers_every_sport.py']),
    # 2026-12-02: the OC-dissent flip's MC brake read key names present on 0
    # of 2,154 context rows, so it had never fired -- 0 rows carry
    # _oc_flip_blocked against 100 carrying _oc_flipped -- and it moved
    # Michigan ML (sim 99.4%) onto Mississippi Valley St. +3300, which lost.
    # Pins the live key spellings with one-sided blobs (a two-sided blob lets
    # the complement mask a re-break), the refusal to flip into an unposted
    # moneyline, the +150 ceiling as a WITHDRAWAL at any tier, and the
    # cold-league constants. 8 of 8 mutants caught. No network.
    ('OC flip keys + ml price ceiling + cold league',
     [sys.executable, 'test_oc_flip_and_price_ceiling.py']),
    # Wager identity in public_receipts and the write screen both scheduled
    # inserters share. Pins the 2026-11-24 potd/total pair as ONE bet, the
    # 2026-10-03 two-games-one-label pair as TWO, and that a VOID row no
    # longer licenses an endless re-mint. Offline, pure functions only.
    ('receipt bet identity + write screen',
     [sys.executable, 'test_receipt_bet_identity.py']),
    # The LR shadow must be RECORDED even when the model abstains, or the
    # POTD's LR-confidence gate reads None and admits the candidate
    # unchecked -- NBA spreads were blind on 23 of 25. And a recorded
    # ~0.50 must not be read as a 0.50 verdict, or the gate refuses every
    # abstention. Both halves pinned here; stubs the model, writes nothing.
    ('LR shadow recorded on abstention',
     [sys.executable, 'test_lr_shadow_recorded.py']),
    # A prop may only reach the card if its game is still to be played.
    # On 2026-11-26 two of four card items were NBA props on games that
    # had finished the night before, on a day the NBA did not play: a
    # -4h EDT constant in nba_generate_props put 210 rows on the wrong
    # slate date, and both card readers trusted that column. Pins the
    # writer's date math and the readers' slate check, including that an
    # UNREADABLE slate passes rows rather than emptying the prop path.
    ('prop slate guard + ET slate dates',
     [sys.executable, 'test_prop_slate_guard.py']),
    # An NCAAB result row must carry `season` or it is in NO team record:
    # the 2026-11-20 fix derived the label and BOTH write paths dropped it,
    # so 41 scored games went NULL on every date since that commit. Also
    # pins that the haslam XML feed is entity-decoded at the source --
    # 'Texas A&amp;M' and 18 other spellings were orphan keys, and the
    # panel ran 21 teams on 2 of 3 rating systems. Offline; the live alias
    # half is asserted by audit_ncaab_name_integrity.py.
    ('NCAAB season + feed names',
     [sys.executable, 'test_ncaab_season_and_names.py']),
    # A signal's bar must be the price it FIRES at. Below 80% price
    # coverage the tier bar fell to a cross-sport ml constant (58.33%,
    # measured on MLB/NHL/NCAAF receipts), which credited
    # ncaab_home_efficiency_edge with +24.78pp where its own prices say
    # +2.97pp, and gave ncaab_confluence_home weight 0.670 while it sat
    # 1.19pp BELOW its own price. Pins the partial-coverage floor, that a
    # partial bar is never STORED, and that nothing is retired.
    ('partial price bar (signal bar vs cross-sport constant)',
     [sys.executable, 'test_partial_price_bar.py']),
    # A team's season aggregate must never be stamped on a game already
    # played. 1,030 of 1,583 NCAAB context team-rows (65.1%) stored more
    # O/U games than had actually finished before that date -- the
    # *_trend_season signals' own input contained the result it predicts,
    # and they carried WEIGHT 1.0 on it. Pins both refusals, the unordered
    # neutral-site match, and that the guard fails CLOSED.
    ('trend enrichment leak (post-game aggregate)',
     [sys.executable, 'test_trend_enrich_no_leak.py']),
    # A HAND-SET WEIGHT MUST REACH A PICK, AND ONLY WHERE IT SHOULD.
    # Andy, 2026-11-26: "hand wigthing stats absed on previous matchups is
    # legit data analytics" -- after I told him hand-setting a weight does
    # nothing. He was right; recommended_weight was simply never wired to
    # the scorer (named once, in a select, value never read). 20261126a
    # adds manual_weight and this pins the reader: weight_source is the
    # opt-in rather than the number, a deliberate 0.0 is not an absent
    # override, the review date is ENFORCED and its boundary day still
    # applies, ANTI_VALIDATED is refused and the refusal RECORDED, the fade
    # does not inherit it, a lever cannot escape MAX_CLASS_SHARE, and off
    # short-circuits the column probe before it can widen the select.
    # Offline; drives the real _score_market, no DB.
    ('manual weight override (signal_registry)',
     [sys.executable, 'test_manual_weight_override.py']),
    # EVERY SPORT'S PROP RUNG MUST RESOLVE, AND A GAP MUST BE LOUD. The
    # ladder's last graded result was 2026-11-06: five rungs sat NULL while
    # their source prop rows were settled, one a PRIME conv-97 Mahomes over
    # that LOST and read in-app as pending. The qualifier went cross-sport
    # and _grade_prop_rung still queried only mlb_pipeline_props; its
    # hand-listed token map covered 14 of the 64 prop_type values the four
    # tables carry; and its token regex could not match a two-word token
    # like 'PASS TDS'. All three returned None, which is also what "not
    # graded yet" looks like, and the step exited 0 so no heartbeat fired.
    # Pins the per-sport table map, the inverse of the label transform in
    # place of the map, the legacy MLB labels, the Overton case, and that a
    # --dry-run writes nothing. Offline; stubs requests.
    ('ladder prop resolution (every sport, and loud when stuck)',
     [sys.executable, 'test_ladder_prop_resolution.py']),
    # A read must name the columns its SELECT asked for. generate_ledger's
    # NFL/NCAAF branch selected close_home_ml and read home_ml_close, so
    # row.get returned None and every NFL/NCAAF game hit `continue`: 0 of 13
    # NCAAF and 0 of 1 NFL chalk candidates on the 2026-11-27 board, with no
    # error raised. NBA/NHL/NCAAB were unaffected because their branch
    # happened to read the name it selected, which is why it survived.
    ('ledger ML aliases (read what you select)',
     [sys.executable, 'test_ledger_ml_aliases.py']),
    # The ladder had no price gate. 25 of 65 rungs at -130 or shorter made
    # -10.27u of its lifetime -8.89u; plus-money rungs are 0-4. The floor is
    # a REJECT and it must survive the relaxed 2-dry-day scan, because
    # loosening to fire more is what produced the losing buckets.
    ('ladder price floor (reject, and survives relaxation)',
     [sys.executable, 'test_ladder_price_floor.py']),
    # B252: 27 NCAAB games had context and results disagreeing on the home
    # team, 27 of 27 at a neutral site (19.4% base rate; 0 of 893 true home
    # games). The defect was never "two sources disagree" -- it was 17 rows
    # whose prices came from the opposite orientation to their own names,
    # written by a price patch keyed on game_id alone. This pins the
    # detector's verdict boundary AND the writer's orientation guard.
    ('orientation detector + price-writer guard',
     [sys.executable, 'test_orientation_detector.py']),
    # 2026-11-28 · line_history was 57.7% of the database and 89.1% of its
    # daily writes, and 92.2% of those rows were byte-identical to the prior
    # capture. The always-write justification ("so the app can render a real
    # sparkline") lost its consumer on 10-21. Now change-only, fail-safe.
    ('line_history change-only (and fails safe)',
     [sys.executable, 'test_line_history_change_only.py']),

    # 2026-11-28 · B244. The post-pass computed the LR shadow every cycle
    # and discarded it on both of its exits, which left the POTD's own LR
    # gate reading an absent key and admitting candidates UNCHECKED.
    ('LR shadow persisted by the post-pass',
     [sys.executable, 'test_lr_shadow_persisted.py']),
    ('watchdog: a crashed check is not a pass',
     [sys.executable, 'test_watchdog_crash_is_not_a_pass.py']),
    ('reads: an unscored read is not a pass',
     [sys.executable, 'test_unscored_read_is_not_a_pass.py']),
    # 2026-12-17 · both halves of what Andy caught by not believing the
    # owner-card report: a player ESPN has dropped from the feed is not
    # out (82 of 161 standing OUTs were stale), and a card that can time
    # only SOME of its picks gets no lock (it locked 6:40 PM ET while its
    # own POTD tipped at 6:00).
    ('a dropped-from-feed player is not out; a half-timed card has no lock',
     [sys.executable, 'test_stale_out_is_not_an_absence.py']),
    # card_lock_banner carries its own self-test and was never registered,
    # so a time-bomb assertion in it (starts_at vs a hardcoded 12-14) went
    # red on 12-15 and nobody saw it until 12-17.
    ('card lock banner self-test',
     [sys.executable, 'card_lock_banner.py']),
    # 2026-12-17 · ANDY: "I can't stress enough of training the engine/jerry
    # reads to have a take on every game ... something has to give". The
    # engine was silent on 23.7% of games with every input present, and
    # 94.2% of the totals it DID pick were UNDER -- the model's own -4.60
    # offset wearing a read's clothes. Both halves pinned together, because
    # fixing the silence without the noise just publishes more of it.
    ('every game gets a take, and a take is not a bet',
     [sys.executable, 'test_every_game_gets_a_take.py']),
    # 2026-12-17 · the same shape in UFC: 113 of 153 reads were a bare
    # 'pass' while the snapshot beside them held model_pick_side,
    # win_probability_pct and a conviction. The direction grades 50.0% on
    # n=70, so the half that matters is the refusal -- the receipt builder
    # skips ONLY call_market='pass' and would have cut 113 receipts.
    ('a UFC pass still has a take, and it is not a bet',
     [sys.executable, 'test_ufc_pass_still_has_a_take.py']),
    # 2026-12-17 · and the remaining four sports. 14 of 441 ctx rows since
    # 12-01 had no side; 7 carried both a projection and a market number and
    # now read, 7 carry no number and stay silent -- inventing one there is
    # the only thing worse than the silence. The sign is the hazard, not the
    # threshold: my first pass hardcoded the handicap form and labelled all
    # three real NFL games as dogs when every one was a favourite, because
    # NFL stores close_spread as a home MARGIN and the other three store a
    # handicap. floor_read asks spread_convention instead.
    ('NBA/NHL/NFL/NCAAF: a game with a number has a direction',
     [sys.executable, 'test_every_game_gets_a_take_3sport.py']),
    # The floor read's own sign + marker self-test, run directly so a
    # regression in spread_convention surfaces here and not on a card.
    ('floor_read self-test', [sys.executable, 'floor_read.py']),
]


def main() -> int:
    print(f'=== guard tests · {len(SUITES)} suite(s) ===')
    failed = []
    fail_tails = []
    for label, argv in SUITES:
        try:
            p = subprocess.run(argv, cwd=HERE, capture_output=True,
                               text=True, timeout=180,
                               env={**os.environ,
                                    'PYTHONIOENCODING': 'utf-8'})
        except Exception as e:                                 # noqa: BLE001
            print(f'  !! {label}: could not run ({type(e).__name__}: {e})')
            failed.append(label)
            continue
        ok = p.returncode == 0
        print(f'  {"OK  " if ok else "FAIL"} {label}')
        tail = (p.stdout or '') + (p.stderr or '')
        if not ok:
            failed.append(label)
            fail_tails.append((label, tail))
            for ln in tail.strip().splitlines()[-40:]:
                print(f'       {ln}')
        else:
            last = [ln for ln in tail.strip().splitlines() if ln.strip()]
            if last:
                print(f'       {last[-1]}')

    if failed:
        msg = (f'\n*** {len(failed)} GUARD SUITE(S) FAILED: '
               f'{", ".join(failed)} ***\n'
               '    A guard test failing means a guard is now wrong, not '
               'that the test is stale. Fix the guard.')
        print(msg)
        # ALSO to stderr. run_step.sh records only stderr in the heartbeat
        # meta, and this script diagnoses on stdout, so a CI failure stored
        # `rc: 1` with the literal note "no stderr: this step diagnoses on
        # stdout, so only the workflow step log has the reason" -- 79 times
        # across 12-03 and 12-04 with the cause unreadable from the DB.
        # Whatever is failing, the next run says so in the heartbeat.
        sys.stderr.write(msg + '\n')
        for lbl, tail in fail_tails:
            sys.stderr.write(f'--- {lbl} ---\n')
            for ln in tail.strip().splitlines()[-25:]:
                sys.stderr.write(f'    {ln}\n')
        sys.stderr.flush()
        return 1
    print('\nall guard suites pass')
    return 0


if __name__ == '__main__':
    sys.exit(main())
