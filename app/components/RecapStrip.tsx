/**
 * RecapStrip — compact 1-line receipts banner on Home tab.
 *
 * Conditional surfacing logic (decided 2026-05-22):
 *   Default:  shows 30D rolling card hit rate (stable, smooths variance)
 *   Bonus:    when yesterday was a win day (>=60% on n>=5), surfaces
 *             "Yesterday X-Y ✓" alongside the 30D number
 *
 * Why conditional: a 4-9 day on a new app's home tab kills trust before
 * users build it. The 30D rolling number is honest (it INCLUDES bad days,
 * we just don't lead with single-day variance). On hot days we still get
 * the marketing punch. Cold days don't tank first impressions.
 *
 * Tap → opens Jerry → Receipts sub-tab for full breakdown (per-day, per-
 * tier, cohort dashboard).
 *
 * Reads receipts unit from sweat_card top_8_summary (which the resolver
 * fills nightly). For 30D aggregation, queries last 30 days of
 * jerry_cache sweat_card entries and sums.
 *
 * Sport-universal — uses sportPeriods helpers for cadence-aware labels.
 */
import React, { useEffect, useRef, useState } from 'react';
import { View, Text, TouchableOpacity, StyleSheet, ActivityIndicator, AppState } from 'react-native';
import { supabase } from '../lib/sbClient';
import { Sport } from '../lib/sportPeriods';

import { THEME, TIER_COLOR, OUTCOME_COLOR } from '../theme';

const BRAND_GREEN = THEME.accent;
const BRAND_AMBER = THEME.hrb;
const CARD_BG = THEME.surface;
const TEXT_PRIMARY = THEME.text;
const TEXT_MUTED = THEME.textDim;
const RED = THEME.loss;

// 2026-09-03 SERVER-OVERRIDABLE THRESHOLDS. Prior constants were
// hardcoded — changing them required an App Store ship. Now: on mount
// we try to load overrides from jerry_cache.cache_key='config_recap_strip'.
// If DB row missing/unenabled → use defaults below. Change thresholds
// via SQL:
//   INSERT INTO jerry_cache (cache_key, sport, data, ...)
//   VALUES ('config_recap_strip', 'ALL', jsonb_build_object(
//     'threshold_pct', 55, 'min_sample', 3,
//     'min_resolved', 20, 'min_days', 3
//   ), ...)
const DEFAULT_SURFACE_THRESHOLD_PCT = 60;   // yesterday shown if hit >= this
const DEFAULT_SURFACE_MIN_SAMPLE = 5;
const DEFAULT_MIN_RESOLVED = 30;
const DEFAULT_MIN_DAYS = 5;

type Props = {
  sport: Sport;
  onTap?: () => void;
};

type StripData = {
  yesterdayWins: number;
  yesterdayLosses: number;
  yesterdayPushes: number;
  yesterdayPending: number;
  /** The ET date the yesterday figure was actually read from. Rendering
   *  compares this to the CURRENT ET yesterday and refuses to label a
   *  different day "YESTERDAY" -- see the staleness guard at render. */
  yesterdayDate: string;
  last30Wins: number;
  last30Losses: number;
  last30Days: number;
  effectiveSport: Sport;  // What sport was actually loaded (may differ from requested)
};


export const RecapStrip: React.FC<Props> = ({ sport, onTap }) => {
  const [data, setData] = useState<StripData | null>(null);
  const [loading, setLoading] = useState(true);
  const [cfg, setCfg] = useState<{
    thresholdPct: number, minSample: number, minResolved: number, minDays: number
  }>({thresholdPct: DEFAULT_SURFACE_THRESHOLD_PCT, minSample: DEFAULT_SURFACE_MIN_SAMPLE,
      minResolved: DEFAULT_MIN_RESOLVED, minDays: DEFAULT_MIN_DAYS});

  // ET calendar day, read at render so a day rollover re-keys the fetch.
  const etToday = getTodayET();
  const lastRefreshAt = useRef(Date.now());

  useEffect(() => {
    // Load server config overrides (once). Silently falls back to defaults
    // if row missing / DB read fails — no crash, no flicker.
    (async () => {
      try {
        const {data: rows} = await supabase.from('jerry_cache')
          .select('data')
          .eq('cache_key', 'config_recap_strip')
          .limit(1);
        const d: any = rows && rows[0]?.data;
        if (d) {
          setCfg({
            thresholdPct: Number(d.threshold_pct ?? DEFAULT_SURFACE_THRESHOLD_PCT),
            minSample:    Number(d.min_sample    ?? DEFAULT_SURFACE_MIN_SAMPLE),
            minResolved:  Number(d.min_resolved  ?? DEFAULT_MIN_RESOLVED),
            minDays:      Number(d.min_days      ?? DEFAULT_MIN_DAYS),
          });
        }
      } catch {}
    })();
    fetchStripData();
    // ══ 2026-12-15 · THIS COMPONENT WAS THE ONLY ONE NOT ON THE REFRESH ══
    // ANDY: "what do you mean bump the app build it hsould need a bump this
    // number updats daily and just ahsnt updated today for some reason."
    // He is right and my first read of this was wrong -- it is not a stale
    // bundle and it needs no ship.
    //
    // `yesterdayKey` is computed INSIDE the fetch, so the day it compares
    // against is frozen at whatever it was when the effect last ran, and
    // the effect depended on [sport] alone. Mount the app on 12-14 and
    // yesterdayKey is sweat_card_2026-12-13 -- whose top_8_summary is
    // exactly {wins:7, losses:2}. That is the 7-2, and it survives into
    // 12-15 because nothing ever re-runs this: a React Native app stays
    // resident for days.
    //
    // Everything ELSE on the home tab does update daily, because index.tsx
    // re-fetches it on AppState 'active' (fetchSweatCard, fetchDailyBestBet,
    // fetchDawgOfDay, fetchSurfaceRecords...). RecapStrip owns its own
    // state and was never added to that list, which is precisely why this
    // one number went stale while the recap below it stayed correct.
    //
    // Two triggers now, matching the app's existing convention: the ET date
    // is a dependency, and foreground re-fetches. Same 5-minute throttle as
    // index.tsx so a quick tab-out does not hammer PostgREST.
    const sub = AppState.addEventListener('change', (next) => {
      if (next !== 'active') return;
      if (Date.now() - lastRefreshAt.current < 5 * 60 * 1000) return;
      lastRefreshAt.current = Date.now();
      fetchStripData();
    });
    return () => sub.remove();
  }, [sport, etToday]);

  // Helper: fetch one sport's 30d recap data. Returns the strip shape
  // (without effectiveSport) or null if no resolved data exists.
  const fetchOneSport = async (s: Sport): Promise<Omit<StripData, 'effectiveSport'> | null> => {
    // The isSportLive(s) gate that stood here is gone with the sport
    // filter below: the rows are not per-sport, so refusing to read them
    // because the games tab sits on an out-of-season sport would blank a
    // record that has nothing to do with that sport.
    // ══ 2026-12-15 · "L30D" WAS NEITHER 30 DAYS NOR PER-SPORT ══════════
    // Two bugs in the query this replaces, both of which made the number
    // above the POTD disagree with the recap below it (B374).
    //
    // 1. NO DATE WINDOW. It took `.limit(30)` of the NEWEST ROWS, not the
    //    last 30 days -- the docstring above says "queries last 30 days"
    //    and the code never did. On a slate with gaps that silently reaches
    //    further back than a month while still labelled L30D. The window is
    //    now an explicit ET date bound; `cache_key` is
    //    sweat_card_YYYY-MM-DD, so a lexical >= IS the date filter, and the
    //    limit stays only as a cap.
    //
    // 2. THE SPORT FILTER WAS A NO-OP THAT RELABELLED. Measured 2026-12-15:
    //    all 200 sweat_card_* rows carry sport='MLB' whatever is actually on
    //    them -- 12-14's card was NCAAB + NBA. So `.eq('sport', s)` returned
    //    ZERO rows for every sport except MLB, fell through the per-sport
    //    fallback chain, and always landed back on the same MLB-stamped
    //    multi-sport row -- meaning a user on NCAAB was shown a
    //    multi-sport record implicitly labelled by their games tab. It is
    //    dropped rather than fixed, because the card is deliberately ONE
    //    multi-sport list (see the "ONE CARD, ONE LIST" directive on
    //    cardPicks: unified_top_picks merges every in-season sport), so the
    //    card's record is an all-sports record and always was.
    const since = getWindowStartET(30);
    const { data: rows, error } = await supabase
      .from('jerry_cache')
      .select('cache_key, data')
      .ilike('cache_key', 'sweat_card_%')
      .gte('cache_key', `sweat_card_${since}`)
      .order('cache_key', { ascending: false })
      .limit(40);
    if (error) {
      console.warn(`[RecapStrip] ${s} fetch error:`, error.message);
      return null;
    }
    let yWins = 0, yLosses = 0, yPushes = 0, yPending = 0;
    let l30Wins = 0, l30Losses = 0;
    let daysWithResults = 0;
    const yesterdayKey = `sweat_card_${getYesterdayET()}`;
    for (const row of (rows || [])) {
      const d: any = typeof row.data === 'string' ? JSON.parse(row.data) : row.data;
      const summary = d?.top_8_summary;
      if (!summary) continue;
      if (row.cache_key === yesterdayKey) {
        yWins = summary.wins || 0;
        yLosses = summary.losses || 0;
        yPushes = summary.pushes || 0;
        yPending = summary.pending || 0;
      }
      if (summary.resolved > 0) {
        l30Wins += summary.wins || 0;
        l30Losses += summary.losses || 0;
        daysWithResults++;
      }
    }
    if (l30Wins + l30Losses === 0) return null;  // no resolved data
    return {
      yesterdayWins: yWins,
      yesterdayLosses: yLosses,
      yesterdayPushes: yPushes,
      yesterdayPending: yPending,
      // The day this figure came from, carried so render can check it.
      yesterdayDate: yesterdayKey.replace('sweat_card_', ''),
      last30Wins: l30Wins,
      last30Losses: l30Losses,
      last30Days: daysWithResults,
    };
  };

  const fetchStripData = async () => {
    setLoading(true);
    try {
      // 2026-12-15: the per-sport fallback chain is gone. It existed
      // because the query filtered on the row's `sport` column and went
      // silent when the games tab sat on a sport with no card data -- but
      // every sweat_card row is stamped MLB regardless of content, so the
      // chain only ever walked to the same row by a longer route, issuing
      // up to five identical round trips to get there. One read now.
      const result = await fetchOneSport(sport);
      if (result) { setData({ ...result, effectiveSport: sport }); return; }
      setData(null);
    } catch (e: any) {
      console.warn('[RecapStrip] exception:', e?.message);
      setData(null);
    } finally {
      setLoading(false);
    }
  };

  if (loading) {
    return (
      <View style={styles.strip}>
        <ActivityIndicator size="small" color={BRAND_GREEN} />
      </View>
    );
  }

  // Minimum sample gates added 2026-05-24 after user (correctly) flagged
  // that "MLB Last 30D 5-11" reading was misleading. Backstory: top_8
  // curation only shipped 5/22, so by 5/24 we had 2 days × 8 picks = 16
  // graded — both of which happened to be bad days (3-5 + 2-6). Labeling
  // 16 picks over 2 days as "30D" is mathematically true but
  // presentationally a lie. Below these thresholds we'd rather show
  // NOTHING than mislead with a small-sample number.
  if (!data) return null;
  const l30TotalCheck = data.last30Wins + data.last30Losses;
  if (l30TotalCheck === 0) return null;          // no resolved data
  if (l30TotalCheck < cfg.minResolved) return null; // sample too small to claim a rate
  if (data.last30Days < cfg.minDays) return null;   // too few days to call it "30D"

  const l30Total = data.last30Wins + data.last30Losses;
  const l30Pct = l30Total > 0 ? Math.round((data.last30Wins / l30Total) * 100) : 0;
  const l30Color = l30Pct >= 60 ? BRAND_GREEN : l30Pct >= 50 ? BRAND_AMBER : RED;

  // Conditional yesterday surfacing
  const yResolved = data.yesterdayWins + data.yesterdayLosses;
  const yPct = yResolved > 0 ? (data.yesterdayWins / yResolved) * 100 : 0;

  // ══ 2026-12-15 · A DAY-OLD FIGURE MAY NOT WEAR A "YESTERDAY" LABEL ═══
  // ANDY: "i just dont think they two day ago record should show."
  //
  // The AppState + ET-date refresh added above makes the fetch re-run, but
  // a refresh is a TIMING fix: it reduces how long a stale figure lives,
  // it cannot guarantee the figure on screen is yesterday's. If the effect
  // has not re-run yet -- no re-render, no foreground event, inside the
  // 5-minute throttle -- the old value is still what renders, and it is
  // still labelled YESTERDAY. That is how 12-13's 7-2 was showing on 12-15.
  //
  // So the label is now verified against the data rather than assumed:
  // `yesterdayDate` records which card the figure was read from, and if
  // that is not the current ET yesterday the chip does not render at all.
  // The L30D half is unaffected -- a 30-day window does not go wrong by a
  // day, and it carries the date bound in its own query.
  const yIsActuallyYesterday = data.yesterdayDate === getYesterdayET();
  const showYesterday = yIsActuallyYesterday
    && yResolved >= cfg.minSample
    && yPct >= cfg.thresholdPct;

  return (
    <TouchableOpacity activeOpacity={0.85} onPress={onTap} style={styles.strip}>
      <View style={styles.content}>
        {showYesterday && (
          <View style={styles.section}>
            <Text style={styles.sectionLabel}>YESTERDAY</Text>
            <View style={styles.statRow}>
              <Text style={styles.statValue}>
                {data.yesterdayWins}-{data.yesterdayLosses}
              </Text>
              <Text style={[styles.checkmark, { color: BRAND_GREEN }]}>✓</Text>
            </View>
          </View>
        )}

        {showYesterday && <View style={styles.divider} />}

        <View style={styles.section}>
          <Text style={styles.sectionLabel}>
            {/* 2026-09-17: went "CARD L30D" → "SWEAT CARD L30D" → back to
                "CARD L30D". Andy wants the short version. Chip row
                above has its own "L30D · THE SHARP" label so the two
                surfaces are already distinct enough by adjacency. */}
            CARD L30D
          </Text>
          <View style={styles.statRow}>
            <Text style={styles.statValue}>
              {data.last30Wins}-{data.last30Losses}
            </Text>
            <Text style={[styles.statPct, { color: l30Color }]}>{l30Pct}%</Text>
          </View>
        </View>

        <Text style={styles.tapHint}>›</Text>
      </View>
    </TouchableOpacity>
  );
};

// ══ 2026-12-15 · ET IS NOT A FIXED -4 ════════════════════════════════
// This subtracted 4 hours (EDT) and read the UTC date off the result. In
// December ET is UTC-5, so between 04:00 and 05:00 UTC -- 11 PM to
// midnight EST -- it returned TODAY as "yesterday" and the strip compared
// against a card with nothing resolved on it.
//
// The rest of this app already does ET correctly, in ~20 places, with
// toLocaleDateString('en-CA', { timeZone: 'America/New_York' }): en-CA
// yields YYYY-MM-DD, and the named zone handles the DST transition
// instead of guessing an offset. This file was the one holdout, so it now
// uses the same call rather than a second, hand-rolled convention
// ([[feedback_a_utc_instant_sliced_to_a_date_is_the_wrong_slate]]).
function etDateStr(d: Date): string {
  return d.toLocaleDateString('en-CA', { timeZone: 'America/New_York' });
}

function getTodayET(): string {
  return etDateStr(new Date());
}

function getYesterdayET(): string {
  return etDateStr(new Date(Date.now() - 24 * 60 * 60 * 1000));
}

/** First ET date included in the "last 30 days" window, inclusive. */
function getWindowStartET(days: number): string {
  return etDateStr(new Date(Date.now() - days * 24 * 60 * 60 * 1000));
}

const styles = StyleSheet.create({
  strip: {
    backgroundColor: CARD_BG,
    borderRadius: 12,
    paddingVertical: 10,
    paddingHorizontal: 14,
    marginBottom: 12,
    borderWidth: 1,
    borderColor: THEME.border,
  },
  content: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 14,
  },
  section: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  sectionLabel: {
    color: TEXT_MUTED,
    fontSize: 9,
    fontWeight: '800',
    letterSpacing: 1.2,
  },
  statRow: {
    flexDirection: 'row',
    alignItems: 'baseline',
    gap: 6,
  },
  statValue: {
    color: TEXT_PRIMARY,
    fontSize: 14,
    fontWeight: '800',
  },
  statPct: {
    fontSize: 13,
    fontWeight: '800',
  },
  checkmark: {
    fontSize: 14,
    fontWeight: '900',
  },
  divider: {
    width: 1,
    height: 18,
    backgroundColor: THEME.border,
  },
  tapHint: {
    color: TEXT_MUTED,
    fontSize: 16,
    marginLeft: 'auto',
  },
});
