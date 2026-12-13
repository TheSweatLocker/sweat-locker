/**
 * B330 — ONE resilient Supabase client for the whole app.
 *
 * 2026-12-13 ~05:05-05:25 UTC PostgREST stopped answering new clients for
 * 15-20 minutes while the gateway stayed healthy (auth/v1/health 110ms on the
 * same host, same second, as /rest/v1/... timing out at 30s/45s/150s; TCP
 * connect 60ms throughout). Reproduced with this anon key, so a user opening
 * the app got a blank screen. Cause: three long pipelines overlapping and
 * exhausting the connection pool. Measured over 12.4 days of
 * `workflow_heartbeat` start/end pairs, 3+ heavy jobs are genuinely active
 * 245 minutes (1.37% of minutes, max 5 at once).
 *
 * Admission control in the workflows (.github/scripts/db_slot.sh) is what
 * stops the pile-up. This file is the second half: it stops a pool squeeze
 * from reaching the screen at all.
 *
 * Three behaviours, and the reason each is bounded the way it is:
 *
 *  1. TIMEOUT. Plain fetch has none, so a stalled socket hangs a loader
 *     forever — that is the blank screen. 12s is past our p99 read and well
 *     short of a user's patience.
 *
 *  2. RETRY, on reads only. GET/HEAD are idempotent; POST/PATCH/DELETE are
 *     NOT and are never retried, because a retried write is a duplicate
 *     receipt. Two retries with exponential backoff + jitter: enough to ride
 *     out a brief squeeze, bounded so the app cannot become the retry storm
 *     that deepens the outage it is reacting to.
 *
 *  3. LAST-KNOWN-GOOD, capped at 30 minutes. If a read fails after its
 *     retries, the previous good response for that exact URL is served.
 *
 *     The 30-minute cap is a correctness bound, not a performance knob. This
 *     app shows betting lines. Serving a line from an hour ago as if it were
 *     live would hand Andy a stale number to post, which is worse than
 *     showing nothing — so beyond 30 minutes the error is allowed through and
 *     the normal empty state renders. Inside 30 minutes a line has not moved
 *     enough to mislead, and that window covers the whole class of outage we
 *     actually observed.
 *
 *     `onStale` lets the UI say so out loud. Serving cached prices silently
 *     is the one failure mode here that could cost money, so the staleness is
 *     published rather than swallowed.
 */
import AsyncStorage from '@react-native-async-storage/async-storage';
import { createClient } from '@supabase/supabase-js';

const TIMEOUT_MS = 12_000;
const READ_RETRIES = 2;
const STALE_MAX_MS = 30 * 60 * 1000;
const CACHE_MAX_BYTES = 200_000;   // skip pathological payloads
const CACHE_MAX_ENTRIES = 120;
const KEY_PREFIX = 'sbq:';
const INDEX_KEY = 'sbq:index';

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** Exponential backoff with jitter. Jitter matters: without it every client
 *  that saw the same stall retries in the same millisecond. */
const backoffMs = (attempt: number) =>
  Math.round((250 * 2 ** (attempt - 1)) * (0.7 + Math.random() * 0.6));

/* ---------- staleness, published so the UI can mark it ---------- */

type StaleListener = (staleAgeMs: number | null) => void;
const staleListeners = new Set<StaleListener>();
let lastStaleAgeMs: number | null = null;

/** Subscribe to "the data you are looking at came from cache". Fires with the
 *  age of the served copy, or null once a live read succeeds again. */
export function onStale(fn: StaleListener): () => void {
  staleListeners.add(fn);
  fn(lastStaleAgeMs);
  return () => staleListeners.delete(fn);
}

function publishStale(ageMs: number | null) {
  if (lastStaleAgeMs === null && ageMs === null) return;   // no change
  lastStaleAgeMs = ageMs;
  staleListeners.forEach((fn) => {
    try { fn(ageMs); } catch {}
  });
}

/* ---------- the last-known-good store ---------- */

type Cached = { ts: number; status: number; body: string; cr?: string | null };

/** 32-bit string hash. Paired with the length in the key, so two different
 *  URLs would have to collide on BOTH to be confused. */
function hashKey(url: string): string {
  let h = 5381;
  for (let i = 0; i < url.length; i++) h = ((h * 33) ^ url.charCodeAt(i)) >>> 0;
  return `${KEY_PREFIX}${url.length}:${h.toString(36)}`;
}

let writesSincePrune = 0;

async function store(url: string, res: Response) {
  try {
    const body = await res.clone().text();
    if (body.length > CACHE_MAX_BYTES) return;
    const key = hashKey(url);
    const payload: Cached = {
      ts: Date.now(),
      status: res.status,
      body,
      cr: res.headers?.get?.('content-range') ?? null,
    };
    await AsyncStorage.setItem(key, JSON.stringify(payload));

    // Bounded index so the cache cannot grow without limit on a device.
    const raw = await AsyncStorage.getItem(INDEX_KEY);
    let idx: string[] = raw ? JSON.parse(raw) : [];
    idx = idx.filter((k) => k !== key);
    idx.push(key);
    if (++writesSincePrune >= 25 || idx.length > CACHE_MAX_ENTRIES) {
      writesSincePrune = 0;
      const drop = idx.splice(0, Math.max(0, idx.length - CACHE_MAX_ENTRIES));
      if (drop.length) await AsyncStorage.multiRemove(drop);
    }
    await AsyncStorage.setItem(INDEX_KEY, JSON.stringify(idx));
  } catch {
    // A cache that cannot write must never break the request that fed it.
  }
}

async function load(url: string): Promise<Cached | null> {
  try {
    const raw = await AsyncStorage.getItem(hashKey(url));
    if (!raw) return null;
    const hit: Cached = JSON.parse(raw);
    if (!hit || typeof hit.ts !== 'number') return null;
    if (Date.now() - hit.ts > STALE_MAX_MS) return null;   // too old to trust
    return hit;
  } catch {
    return null;
  }
}

/* ---------- the fetch supabase-js will use ---------- */

const urlOf = (input: RequestInfo | URL): string =>
  typeof input === 'string' ? input
    : input instanceof URL ? input.toString()
      : (input as Request).url;

export async function resilientFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  const method = (init?.method || 'GET').toUpperCase();
  const idempotent = method === 'GET' || method === 'HEAD';
  const url = urlOf(input);
  const attempts = idempotent ? READ_RETRIES : 0;
  let lastErr: unknown = null;

  for (let attempt = 0; attempt <= attempts; attempt++) {
    if (attempt > 0) await sleep(backoffMs(attempt));

    // A caller-supplied signal (supabase-js .abortSignal()) wins outright —
    // overriding it would break deliberate cancellation on unmount.
    const caller = init?.signal;
    const ctl = caller ? null : new AbortController();
    const timer = ctl ? setTimeout(() => ctl.abort(), TIMEOUT_MS) : null;

    try {
      const res = await fetch(input as any, {
        ...init,
        signal: caller ?? ctl!.signal,
      });
      if (timer) clearTimeout(timer);

      // 5xx on a read is the pool-squeeze shape: retry it. 4xx is our own
      // bad query and will fail identically forever, so it returns at once.
      if (idempotent && res.status >= 500 && attempt < attempts) {
        lastErr = new Error(`http ${res.status}`);
        continue;
      }
      if (idempotent && res.ok) {
        void store(url, res);          // fire and forget
        publishStale(null);            // live data is back
      }
      return res;
    } catch (e) {
      if (timer) clearTimeout(timer);
      // A caller-driven abort is intentional: surface it, never retry it.
      if (caller?.aborted) throw e;
      lastErr = e;
    }
  }

  if (idempotent) {
    const hit = await load(url);
    if (hit) {
      const age = Date.now() - hit.ts;
      publishStale(age);
      const headers: Record<string, string> = {
        'content-type': 'application/json',
        'x-sweat-cache': `stale;age=${Math.round(age / 1000)}s`,
      };
      if (hit.cr) headers['content-range'] = hit.cr;
      return new Response(hit.body, { status: hit.status || 200, headers });
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error('request failed');
}

/* ---------- the single shared client ---------- */

const URL_ = process.env.EXPO_PUBLIC_SUPABASE_URL!;
const KEY_ = process.env.EXPO_PUBLIC_SUPABASE_ANON_KEY!;

/**
 * Every screen and component imports THIS. Nine separate createClient() calls
 * meant nine clients, nine auth storage listeners and nine independent socket
 * pools pointed at the pool that had just run out — and no single place to fix
 * any of it.
 */
export const supabase = createClient(URL_, KEY_, {
  global: { fetch: resilientFetch as unknown as typeof fetch },
});

export default supabase;
