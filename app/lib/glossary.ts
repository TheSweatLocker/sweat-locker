/**
 * Universal stat / model / tier / signal glossary (2026-08-15).
 *
 * Single source of truth for every jargon term the app surfaces to
 * users — stat abbreviations across sports, model names, tier labels,
 * signal names, prop concepts. Rendered inline via <Explainer term="..."/>
 * so users tap the term where they see it and get a plain-english
 * one-liner — no glossary page, no leaving the screen.
 *
 * Each entry: { term: {label, help} }.
 *   - label — how it displays if you want normalized text (optional; the
 *             caller usually provides its own display text).
 *   - help  — one sentence: what it is + which direction is better.
 *
 * When adding sport-specific stats, prefer a unique key (e.g. "mlb.era")
 * to avoid collisions with same-abbrev-different-meaning across sports.
 * The <Explainer> component looks up the exact `term` prop against this
 * map — no fuzzy matching.
 */

export const GLOSSARY: Record<string, {label?: string; help: string}> = {
  // ─── TIERS (universal across sports) ─────────────────────────────
  // 2026-08-20: rewritten to be user-actionable, not internal jargon.
  // Prior 'third tier — edge is there but noise is higher' was useless.
  'PRIME': {help: 'Highest conviction — our full signal stack agrees. Sized at 2 units on The Sharp.'},
  'STRONG': {help: 'Solid conviction — clear edge with multi-signal backing. Sized at 2 units.'},
  'LEAN': {help: "Real edge but thinner — worth a small play (1 unit) not a full stake. Skip if your book's line is worse than what we quote."},
  'PASS': {help: "We looked and don't see enough edge here. Publishing the pass is intentional — no bet is a bet."},
  'SKIP': {help: "Model and market conflict enough that no side is defensible. Move on."},
  // 2026-12-08: COVERAGE was missing from this map entirely while being
  // the tier on effectively every game the engine produces — NCAAB 42/43,
  // NBA 2/2, NHL 10/10 on 12-08. Tapping the commonest badge in the app
  // showed nothing at all.
  'COVERAGE': {help: "A read, not a bet. We score every game so the reasoning and the numbers are there to look at, but this market's measured record doesn't clear break-even, so we don't stake it. Shown for transparency — the picks we actually back are tiered above this."},

  // ─── MODELS (cross-sport; some sport-specific inputs) ─────────────
  // 2026-09-17: reworded to be sport-neutral. Was leaking "MLB games"
  // and "pitcher inputs" into NFL/NCAAF card tooltips.
  'MC': {help: 'Monte Carlo simulation — plays the game out 10,000 times using team + roster + matchup inputs (starting pitcher on MLB, starting lineup on NFL/NCAAF) and reports the win / total distribution. Runs on MLB + NCAAF today; NFL uses V4 + Panel instead.'},
  'V4': {help: 'V4 XGBoost — our machine-learning model trained on ~5 seasons of games per sport. Reads offensive + defensive efficiency, matchup, and venue features. Best for direction, weaker for exact totals.'},
  'PANEL': {help: 'Panel projection — averages multiple external projection sources into a stable market-consensus baseline for spread + total. On NFL, this is the injury/roster-adjusted panel; on MLB, the 4-source consensus.'},
  'JERRY': {help: 'LLM synthesis narrator — reads all model + cohort + splits data and writes the plain-english call. Not a model itself, just the translator.'},
  'CONF': {help: 'Signal Confluence — a net count of how many of our 40+ situational rules (cohorts, tendencies, sharp-money patterns, cohort splits) fire on each side. Positive number = home advantage; negative = away. Different from V3/V4/MC which project a spread or total — CONF is a "how many of our rules agree" meter. Bigger absolute value = broader agreement.'},

  // ─── SIGNAL BREAKDOWN CHIPS (2026-09-13 · game card Signals row) ───
  'EPA_GAP': {help: 'The offensive efficiency gap between the two teams — how much more expected points one team adds per play than the other. Bigger absolute value = clearer advantage. Sign shows which team leads.'},
  'CPOE': {help: 'Completion % Over Expected — how much better (or worse) a QB is completing passes vs the league average given each throw\'s difficulty. Positive = elite accuracy; negative = below-league. 5+ point gap between the two QBs is a real edge.'},
  'CPOE_GAP': {help: 'CPOE difference between the two starting QBs. Positive gap for the pick side = QB accuracy advantage. 5+ = flag.'},
  'LR_SHADOW': {help: 'Independent logistic regression model running in parallel to the main ensemble. When it agrees with the pick, that\'s bonus confidence. When it disagrees, we treat it as a heads-up — not a reason to flip.'},
  // Same signal as LR_SHADOW, just referenced as "LR" when rendered as a
  // Model Consensus tile (2026-09-17). Kept both keys so the SignalsRow
  // chip and the LensGrid tile both resolve their tooltip.
  'LR': {help: 'Independent logistic regression model. Reads game history + team/matchup features and outputs a home-win probability. Shown as "H XX%" or "A XX%" — the direction it leans. When it agrees with the pick, that\'s bonus confidence. When it dissents, we take a closer look before backing.'},
  'ANCHOR': {help: 'Market anchor — Weeks 1-3 the model output gets pulled partway toward the market spread to prevent early-season miscalibration from producing wild picks. "Off" means the model\'s standing on its own; "0.4"/"0.75" show how much of the anchor is applied.'},
  'GOAT': {help: 'Proprietary independent win-probability model. Fuses team quality, player projections, live matchup data, and historical outcomes. Runs in parallel to the primary pick — agreement strengthens conviction; dissent flags the game for closer look.'},

  // ─── COHORT TAGS (fired via signals, hit-rate anchored) ───
  // 2026-09-26: the hardcoded "covers 65% (n=81 since 2022)" sat directly
  // beneath a chip reading "hits 62.42% (n=149)" — same cohort, two rates,
  // two samples, adjacent on screen. Same defect as the literal 4.3%
  // LR-warn figure: measured once, frozen into copy, and left behind when
  // the live record moved. The chip already renders the current rate and
  // sample from cohort_tag_records, so the explainer says what the cohort
  // IS and defers the number to the one surface that computes it.
  'HEAVY_HOME_DOG': {help: 'Situational cohort — the home team is a +7 or larger underdog. An uncommon spot and a legitimate market bias: books shade heavy road favorites, so the home dog has historically covered more often than the price implies. The chip shows this cohort’s live hit rate and sample.'},
  'HEAVY_HOME_FAV': {help: 'Home team is a 7-point-or-more favorite. Historically a trap zone — heavy home chalks cover -1.5 only ~29% of the time; look for the underdog spread or the moneyline dog. When the chip is yellow ("fade"), the hit rate on this cohort is below 52% in the size shown.'},
  'HOME_FAV': {help: 'Home team is favored (any margin). A broad cohort — the specific hit rate on the chip is what to read. Yellow ("fade") means home favorites have covered below 52% in this sample.'},
  'DIV_HOME_UNDERDOG': {help: 'Division game where the home team is the underdog. Historically bites into the road favorite\'s spread — divisional familiarity + home crowd tightens the game.'},
  'DIV_HOME_COVER': {help: 'Division game with a historical bias toward the home team covering the spread. Yellow ("fade") means the pattern has hit below 52% recently — treat as a hint, not a lock.'},
  'PRIMETIME_ROAD_FAV': {help: 'Road favorite in a primetime slot (SNF, MNF, TNF). Historically the market over-weights the primetime spotlight; road chalks cover below trend.'},
  'SHOOTOUT': {help: 'Cohort flagged when both teams have high offensive efficiency + low defensive efficiency — projects to a high-scoring game. Backs the OVER on totals. Yellow = the cohort has underperformed lately.'},
  'DIV_GAME': {help: 'Division game — historically plays closer and lower-scoring than the season averages suggest. Cohort UNDER lean.'},
  'REVENGE': {help: 'One team lost the prior meeting by 10+ points. Historically the revenge-motivated side outperforms market expectations.'},
  'SHORT_WEEK': {help: 'One team is on 4 or fewer days rest (post-TNF, post-MNF turnaround). Historically underperforms — rest matters.'},

  // 2026-09-15: COHORT_-prefixed aliases. SignalsRow emits some cohort
  // term keys with a COHORT_ prefix; without these aliases the ⓘ tap on
  // the yellow "fade" chips returned null and nothing rendered.
  'COHORT_HEAVY_HOME_FAV': {help: 'Home team is a 7-point-or-more favorite. Historically a trap zone — heavy home chalks cover -1.5 only ~29% of the time; look for the underdog spread or the moneyline dog. When the chip is yellow ("fade"), the hit rate on this cohort is below 52% in the size shown.'},
  'COHORT_HOME_FAV': {help: 'Home team is favored (any margin). A broad cohort — the specific hit rate on the chip is what to read. Yellow ("fade") means home favorites have covered below 52% in this sample.'},
  'COHORT_DIV_HOME_COVER': {help: 'Division game with a historical bias toward the home team covering the spread. Yellow ("fade") means the pattern has hit below 52% recently — treat as a hint, not a lock.'},
  'COHORT_SHOOTOUT': {help: 'Cohort flagged when both teams have high offensive efficiency + low defensive efficiency — projects to a high-scoring game. Backs the OVER on totals. Yellow = the cohort has underperformed lately.'},

  // ─── OTHER MODEL / DATA POINTS ───
  'PANEL_PRED': {help: 'Panel model prediction — aggregates fantasy-style per-player projections into team totals. Complementary lens to EPA-based models. Best signal when it AGREES with the EPA model.'},
  'PROJECTED_SPREAD': {help: 'Our EPA-matchup model\'s spread projection. Positive means home favored, negative means away favored. Compare vs market to see edge direction.'},
  'MODEL_TOTAL': {help: 'Our model\'s projected total for the game. Compare vs market total — gaps of 2+ points signal real over/under lean.'},
  'MARKET_ANCHORED': {help: 'This game\'s model output was pulled toward the market spread because early-season sample is thin. Reduces PRIME/STRONG picks based on wild model output alone.'},
  'V3': {help: 'V3 legacy projection — earlier formula-based model for spread/total. Kept for cross-check against V4 (ML model). Divergence between V3 and V4 flags noisy games.'},
  'lens_consensus': {help: '5-of-6 model lenses agreeing on a side. Highest-hitting configuration we track.'},

  // ─── MLB PITCHING ─────────────────────────────────────────────────
  'ERA': {help: 'Earned Run Average — earned runs allowed per 9 innings. LOWER is better. Season stat, slow to react to recent form.'},
  'xERA': {help: 'Expected ERA — quality-of-contact-adjusted ERA. Strips out luck (BABIP swings, sequencing). More predictive than raw ERA.'},
  'SIERA': {help: 'Skill-Interactive ERA — like xERA but weighted more toward K/BB/GB rates. Best single-number pitcher-skill metric.'},
  'FIP': {help: 'Fielding Independent Pitching — only counts K/BB/HR/HBP. Removes defense. LOWER is better.'},
  'K/9': {help: 'Strikeouts per 9 innings. HIGHER is better; anything ≥10 is elite in 2026.'},
  'BB/9': {help: 'Walks per 9 innings. LOWER is better; ≥4 is a control-issue red flag.'},
  'WHIP': {help: 'Walks + Hits per Inning Pitched. LOWER is better; sub-1.10 is elite.'},
  'BABIP': {help: 'Batting Average on Balls In Play. League avg ~.290; pitcher extremes (>.320 or <.280) usually regress toward mean.'},
  'CSW%': {help: 'Called + Swinging Strike rate. Best in-season proxy for whiff/K upside. HIGHER is better.'},
  'HR/FB': {help: 'Home Runs per Fly Ball. Regresses hard to ~11-13% — extremes flag luck.'},

  // ─── MLB HITTING ──────────────────────────────────────────────────
  'wOBA': {help: 'Weighted On-Base Average — one number for total offensive value. HIGHER is better; .350+ is above average.'},
  'wRC+': {help: 'Weighted Runs Created Plus — offensive value vs league (100 = average, park-adjusted). HIGHER is better.'},
  'ISO': {help: 'Isolated Power = SLG - AVG. Measures raw power. HIGHER is better; .200+ is elite.'},
  'OPS': {help: 'On-Base + Slugging. Rough one-number offense stat. HIGHER is better; .800+ is above avg.'},
  'BABIP-hit': {help: 'Hitter BABIP. Elite hitters run high (.320+); regression watch when far above career norm.'},
  'Barrel%': {help: 'Percentage of batted balls hit with elite exit velo + launch angle. HIGHER = more damage per contact.'},
  'HardHit%': {help: 'Percentage of batted balls hit ≥95 mph. HIGHER is better; correlates with expected stats.'},
  'K%': {help: 'Strikeout rate. LOWER is better for hitters; league avg ~22%.'},
  'BB%': {help: 'Walk rate. HIGHER is better for hitters; 10%+ = strong plate discipline.'},

  // ─── MLB TEAM / SITUATIONAL ───────────────────────────────────────
  'BP xERA': {help: "Bullpen xERA — quality-of-contact-adjusted ERA for the team's bullpen. Weighs late-game exposure."},
  'park factor': {help: '100 = neutral. >100 = hitter-friendly, <100 = pitcher-friendly. Applies to runs, sometimes HR/K/BB separately.'},
  'OAA': {help: 'Outs Above Average — defensive metric. HIGHER is better; elite defense can suppress BABIP by 10-15 pts.'},

  // ─── NFL ──────────────────────────────────────────────────────────
  'EPA': {help: 'Expected Points Added — how much each play added to expected scoring. Best per-play efficiency metric. HIGHER = better offense / worse defense.'},
  'DVOA': {help: 'Defense-adjusted Value Over Average — Football Outsiders efficiency stat vs league (0 = avg, opponent-adjusted). HIGHER is better for offense; LOWER for defense.'},
  'YPA': {help: 'Yards Per Attempt (pass). HIGHER is better; 7.5+ is above avg for QBs.'},
  'YPC': {help: 'Yards Per Carry (rush). HIGHER is better; 4.5+ is above avg.'},
  'PROE': {help: 'Pass Rate Over Expected — how much a team passes vs game-script neutral baseline. Signals scheme identity.'},
  'ANY/A': {help: 'Adjusted Net Yards per Attempt — YPA adjusted for sacks + TDs + INTs. Best single QB efficiency stat.'},

  // ─── NCAAF ────────────────────────────────────────────────────────
  'SP+': {help: "Bill Connelly's tempo + opponent-adjusted efficiency rating. Top-5 = elite; used for matchup totals + spreads."},
  'FEI': {help: 'Fremeau Efficiency Index — drive-based efficiency (points per possession). Alternative to SP+.'},
  'Returning production': {help: 'Percent of last-season snaps returning by roster. Higher = more continuity, tends to over-perform preseason spreads.'},

  // ─── NCAAB ────────────────────────────────────────────────────────
  'AdjO': {help: 'Adjusted Offensive Efficiency — points scored per 100 possessions vs pace-neutral opponents. HIGHER is better.'},
  'AdjD': {help: 'Adjusted Defensive Efficiency — points allowed per 100 possessions vs pace-neutral opponents. LOWER is better.'},
  'AdjT': {help: 'Adjusted Tempo — possessions per 40 minutes vs pace-neutral opponents. HIGHER = faster game.'},
  'eFG%': {help: 'Effective FG% — adjusts FG% for 3PT worth 1.5x. Best one-number shooting stat.'},
  'TS%': {help: 'True Shooting % — accounts for 3PT + free throws. Most accurate scoring efficiency stat.'},

  // ─── NBA (offseason, will fill on relaunch) ──────────────────────
  'USG%': {help: 'Usage Rate — % of team plays a player finishes (shot / TO / FTA). HIGHER = more offensive load.'},
  'PER': {help: 'Player Efficiency Rating — per-minute efficiency (15 = avg). Rewards volume shooters.'},
  'PACE': {help: 'Possessions per 48 minutes. Higher = more scoring opportunities = higher totals.'},

  // ─── UFC (already inline in UfcFightDetail; kept here for cross-ref) ─
  'SLpM': {help: 'Significant Strikes Landed per Minute. HIGHER = more active + effective striker.'},
  'Str Acc': {help: 'Striking accuracy — % of significant strikes attempted that actually land. HIGHER is better.'},
  'Str Def': {help: "Striking defense — % of opponent's significant strikes avoided. HIGHER is better."},
  'SApM': {help: 'Significant Strikes Absorbed per Minute. LOWER is better.'},
  'TD Avg': {help: 'Takedowns landed per 15 minutes. Higher = more wrestling-heavy fighter.'},
  'TD Acc': {help: 'Takedown accuracy — % of takedown attempts that succeed. HIGHER is better.'},
  'TD Def': {help: "Takedown defense — % of opponent's takedown attempts stuffed. HIGHER is better."},
  'Sub Avg': {help: 'Submission attempts per 15 minutes. High = active sub threat.'},
  'Finish %': {help: 'Career wins ending by KO/TKO or submission (not decision). Higher = finisher.'},

  // ─── ODDS / MARKET CONCEPTS (universal) ──────────────────────────
  'EV': {help: 'Expected Value — long-run profit per $1 wagered if you keep taking this line. Positive = edge exists.'},
  'EV%': {help: 'EV expressed as % of stake. +5% EV means $5 profit per $100 bet over infinite tries.'},
  'implied prob': {help: 'The win probability the sportsbook line implies. -110 = 52.4%. Bet only when your model beats this.'},
  'juice': {help: "The sportsbook's built-in edge (the 'vig'). -110 means you risk $110 to win $100. Higher juice = worse price."},
  'RLM': {help: 'Reverse Line Movement — line moves opposite the public bet %. Signal that sharp money is on the unpopular side.'},
  'steam': {help: 'Sharp money hitting multiple books at once, moving the line fast. Following steam is the OG sharp signal.'},
  // Signal-tier definitions (unbranded per feedback_brand_attribution_803)
  'SIGNAL': {help: 'A single public-split source flags this side — one Split agrees. Directional lean, low confidence.'},
  'SHARP LEAN': {help: 'One of our Splits (public-money sources) shows sharp money on this side. Weakest tier — needs more agreement to lock.'},
  'SHARP CONFIRMED': {help: 'Two Splits independently agree sharps are on this side. Two-source confirmation = medium confidence.'},
  'SHARP_CONFIRMED': {help: 'Two Splits independently agree sharps are on this side. Two-source confirmation = medium confidence.'},
  'SHARP TRIPLE': {help: 'All three Splits agree — every public-money source we track says sharps hit this side. Highest confidence.'},
  'SHARP_TRIPLE_CONFIRMED': {help: 'All three Splits agree — every public-money source we track says sharps hit this side. Highest confidence.'},
  // RLM = reverse line move (line moves opposite public %)
  'RLM LEAN': {help: 'One Split shows Reverse Line Movement — line drifted opposite the public bet %. Sharp signal from a contrarian move.'},
  'RLM CONFIRMED': {help: 'Two Splits confirm the line moved AGAINST public tickets. Sharps are on the unpopular side.'},
  'RLM_CONFIRMED': {help: 'Two Splits confirm the line moved AGAINST public tickets. Sharps are on the unpopular side.'},
  'RLM TRIPLE': {help: 'All three Splits show RLM — every source we track says the line ran opposite the public. Textbook sharp fade.'},
  'RLM_TRIPLE_CONFIRMED': {help: 'All three Splits show RLM — every source we track says the line ran opposite the public. Textbook sharp fade.'},
  // Public-money-moves the line (usually the FADE side per our data)
  'PUBLIC LEAN': {help: 'One Split shows a public-money move — line moved WITH the crowd. Usually a FADE spot per our historical hit rate.'},
  'PUBLIC CONFIRMED': {help: 'Two Splits show a public-money move together. Line moved with tickets → the FADE side is what we back.'},
  'PUBLIC_CONFIRMED': {help: 'Two Splits show a public-money move together. Line moved with tickets → the FADE side is what we back.'},
  'PUBLIC TRIPLE': {help: 'All three Splits confirm a public move. Fading the popular side has historically been the +EV play in these spots.'},
  'PUBLIC_TRIPLE_CONFIRMED': {help: 'All three Splits confirm a public move. Fading the popular side has historically been the +EV play.'},
  'CONSENSUS': {help: 'Every Split agrees on the same side across markets — rare full-source alignment on the same team.'},
  'SOURCES DISAGREE': {help: 'The Splits point different ways — one has sharp on home, another on away. Skip unless you have your own read.'},
  'SOURCES_SPLIT': {help: 'The Splits point different ways — one has sharp on home, another on away. Skip unless you have your own read.'},
  'sharp %': {help: '% of the total money (handle) on this side, per book data. Above 65% = notably sharp; above 80% = heavy.'},
  'public %': {help: '% of bets (tickets) on this side — casual money. Divergence from sharp % is what creates the fade opportunity.'},
  // Line-move pattern types (raw signal shapes from the line poller)
  'LIMIT RAISED': {help: "The book raised its max-bet acceptance limit on this side. Books widen limits only when they're comfortable with the direction — a classic 'the book trusts this number' sharp signal."},
  'STEAM MOVE': {help: 'Same side moving simultaneously across many books within minutes. Coordinated sharp money hitting the market — following steam is one of the oldest sharp signals.'},
  'REVERSE LINE MOVE': {help: 'Public bets are on one side but the line moved the OTHER way. That gap only closes when sharp money outweighs public tickets. Line tells you where the real money is.'},
  // Anonymized source labels + "rate building" state
  'Split 1': {help: 'One of three independent public-money data sources we track. Kept unnamed for provider-agreement reasons. Its identity is stable — the same source is always Split 1.'},
  'Split 2': {help: 'Second independent public-money source, distinct from Split 1. Two Splits agreeing = SHARP CONFIRMED. Three agreeing = SHARP TRIPLE.'},
  'Split 3': {help: 'Third public-money source. Only surfaces on TRIPLE-tier plays where all three Splits agree — the top confidence bucket.'},
  'rate building': {help: 'This Split is currently agreeing on this side but we do not have enough graded picks in this specific market yet to display an accurate hit rate. The aggregate hit rate for the source is visible in the tab header.'},
  'MINORITY DISSENT': {help: 'Two of three Splits agree here, one disagrees. Worth noting the dissenting Split — occasional dissent is normal, repeated dissent from a proven source is signal.'},

  // ─── PROP / BET STRUCTURE (universal) ────────────────────────────
  'refit': {help: "Our post-line model's revised probability after accounting for cohort adjustments + weather + late scratches."},
  'conviction': {help: "Our 0-100 confidence score for a pick. Combines model + market + cohorts. 70+ is where we start recommending."},
  'cohort': {help: 'Historical bucket of similar situations (e.g. "home dog +7 in prime time"). Tracks how the market prices vs how it plays out.'},
  'lens': {help: "One of six model perspectives (MC, V4, Panel, Jerry, cohort, refit). Agreement across lenses is the strongest signal."},

  // ─── MISC ────────────────────────────────────────────────────────
  'BACK': {help: "Jerry's call to bet the side. Verdict is not the same as PRIME/STRONG tier — verdict is direction, tier is confidence."},
  'FADE': {help: "Jerry's call to bet the OPPOSITE side (the market is wrong the other way)."},
  'NEUTRAL': {help: "Jerry says the market is close to fair — don't force a play."},
};

/** Get a term's plain-english help, or null if not glossed. */
export function explain(term: string): string | null {
  if (!term) return null;
  // Try exact, then case-insensitive fallback for user-typed variants.
  // 2026-09-15: also try the term with a COHORT_ prefix stripped — the
  // Signals row emits some cohort keys as COHORT_HOME_FAV but glossary
  // may only have HOME_FAV. Belt-and-suspenders so no ⓘ tap dead-ends.
  const stripped = term.trim().replace(/^COHORT_/i, '');
  return GLOSSARY[term]?.help
      ?? GLOSSARY[term.trim()]?.help
      ?? GLOSSARY[stripped]?.help
      ?? null;
}
