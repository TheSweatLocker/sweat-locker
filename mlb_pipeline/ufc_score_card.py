"""UFC v1 — score the upcoming card and persist to ufc_picks table.

Runs after ufc_card_scraper.py on Thursday cron. Pulls latest event from
ufc_upcoming_event, runs all 4 models per fight, computes conviction
tier + edge calls, upserts to ufc_picks. App reads via
get_todays_ufc_picks() RPC.
"""
import os
import sys
import json
import requests
from datetime import datetime
from dotenv import load_dotenv

# UTF-8 stdout on Windows so unicode fighter names / event names (Medić,
# Rębecki, Milošević, etc.) don't crash the print statements. cp1252 default
# on Windows Python — no-op on Linux cron.
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

load_dotenv()
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
HEADERS = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
SUPABASE_HEADERS = {
    **HEADERS,
    "Content-Type": "application/json",
    "Prefer": "resolution=merge-duplicates,return=minimal",
}

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ufc_predict import predict_fight


# Conviction tiering for winner pick
def winner_tier(p_winner):
    """Return (conviction 0-100, tier_label, picked_side)."""
    edge = abs(p_winner - 0.5)
    side = "a" if p_winner >= 0.5 else "b"
    p_picked = max(p_winner, 1 - p_winner)
    # Conviction scaled so 50% = 0, 70% = 70, 80%+ = 90
    conviction = int(min(100, max(0, (p_picked - 0.5) * 200)))
    if p_picked >= 0.70:
        tier = "PRIME"
    elif p_picked >= 0.62:
        tier = "STRONG"
    elif p_picked >= 0.55:
        tier = "LEAN"
    else:
        tier = None
    return conviction, tier, side


def edge_method(p_ko, p_sub, p_dec):
    """Return edge label if any method exceeds threshold above its base rate.
    Base rates from training data: KO 30.5%, SUB 16%, DEC 53.5%.
    Threshold: 1.4x base rate."""
    if p_ko >= 0.43:
        return "KO/TKO"
    if p_sub >= 0.30:
        return "SUB"
    if p_dec >= 0.65:
        return "DEC"
    return None


try:
    from ufc_detail_view import SUPPRESS_DISTANCE as _SUPPRESS
except Exception:
    _SUPPRESS = True


def edge_distance(p_distance):
    """Return OVER/UNDER if model has strong distance signal."""
    if p_distance >= 0.65:
        return "OVER"
    if p_distance <= 0.35:
        return "UNDER"
    return None


def fetch_upcoming_event():
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/ufc_upcoming_event?select=*&order=updated_at.desc&limit=1",
        headers=HEADERS, timeout=15,
    )
    rows = r.json() if r.status_code == 200 else []
    return rows[0] if rows else None


def fetch_fighter_url(name):
    """Look up fighter_url via ufc_fighter_stats.

    2026-07-27 fix: fighter names in ufc_fighter_stats are stored
    accent-stripped (Uros Medic, not Uros Medic with diacritics) but the
    scraper feeds us accented names, so a plain ILIKE with accented input
    misses.

    ══ 2026-10-23 · A HYPHEN COST US A FIGHT, AND THE FALLBACK WAS DEAD ══
    ANDY, on UFC 333: 4 of 14 fights had no pick at all. ufc_score_card skips
    a fight when either fighter has no URL, and #8 Nikita Krylov vs
    Abdul-Rakhman Yakhyaev was skipped for a single character: the card spells
    him "Abdul-Rakhman", ufc_fighter_stats stores "Abdul Rakhman". Krylov is
    present and 31-11, so the whole fight was lost to punctuation. Same rule
    as project_nhl_stl_name_mismatch_1013 — never join feeds on a raw name.

    And the last-name fallback could never have saved it. It passed
    `ilike.{last}` with NO wildcards, which is an exact case-insensitive match
    against the WHOLE column, so "Yakhyaev" could never match "Abdul Rakhman
    Yakhyaev". That branch has been dead since it was written.

    Order, widest-safe last:
      1. the name as given
      2. accent-stripped
      3. punctuation normalised — hyphens and apostrophes to spaces, and
         removed entirely, which covers both "Abdul-Rakhman"/"Abdul Rakhman"
         and "Lone'er"/"Loneer"
      4. surname wildcard, accepted ONLY when it is unambiguous or the first
         name also matches. ufc_fighter_stats holds two Kopylovs, six
         Magomedovs and twenty-eight Santoses, and a .limit(1) on an ambiguous
         surname is what put Andrei Kopylov's 6-11 record on Roman's card.
    """
    import re as _re
    import unicodedata

    def _strip(s):
        return unicodedata.normalize('NFKD', s).encode('ascii', 'ignore')             .decode('ascii')

    base = _strip(name or '')
    tries = [name, base,
             _re.sub(r"[-'’.]", ' ', base),
             _re.sub(r"[-'’.]", '', base)]
    tries = [_re.sub(r'\s+', ' ', t).strip() for t in tries if t]

    seen = set()
    for candidate in tries:
        key = candidate.lower()
        if key in seen or not candidate:
            continue
        seen.add(key)
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/ufc_fighter_stats",
            headers=HEADERS,
            params={"fighter_name": f"ilike.{candidate}",
                    "select": "fighter_url", "limit": "1"},
            timeout=10,
        )
        d = r.json() if r.status_code == 200 else []
        if d:
            return d[0]["fighter_url"]

    # Surname, wildcarded this time, and refused when ambiguous.
    parts = base.split()
    last = parts[-1] if parts else ''
    first = parts[0].lower() if parts else ''
    if len(last) >= 5:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/ufc_fighter_stats",
            headers=HEADERS,
            params={"fighter_name": f"ilike.%{last}%",
                    "select": "fighter_name,fighter_url", "limit": "10"},
            timeout=10,
        )
        d = r.json() if r.status_code == 200 else []
        if len(d) == 1:
            return d[0]["fighter_url"]
        if len(d) > 1 and first:
            # several share the surname — take one only if the FIRST name
            # also matches, never on the surname alone
            hits = [x for x in d
                    if first in str(x.get('fighter_name', '')).lower()]
            if len(hits) == 1:
                return hits[0]["fighter_url"]
            print(f"  · {name}: {len(d)} fighters share surname {last!r} and "
                  f"the first name does not disambiguate — refusing to guess")
    return None


def parse_event_iso(date_str):
    if not date_str:
        return None
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(date_str.replace(".", "").strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def upload_pick(pick):
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/ufc_picks?on_conflict=event_name,fighter_a,fighter_b",
        headers=SUPABASE_HEADERS,
        json=pick,
        timeout=15,
    )
    return r.status_code in (200, 201, 204)


def run():
    event = fetch_upcoming_event()
    if not event:
        print("No upcoming event")
        return
    print(f"=== Scoring {event['event_name']} ({event.get('event_date')}) ===")

    fight_card = event.get("fight_card")
    if isinstance(fight_card, str):
        fight_card = json.loads(fight_card)

    iso_date = parse_event_iso(event.get("event_date"))
    if not iso_date:
        print(f"  ⚠️ Could not parse event date: {event.get('event_date')}")
        return

    # Map fighter names → URLs
    name_to_url = {}
    for f in fight_card:
        for nm in (f.get("fighter1"), f.get("fighter2")):
            if nm and nm not in name_to_url:
                url = fetch_fighter_url(nm)
                if url:
                    name_to_url[nm] = url

    success = 0
    skipped = 0
    for i, f in enumerate(fight_card):
        a_name = f.get("fighter1") or "?"
        b_name = f.get("fighter2") or "?"
        a_url = name_to_url.get(a_name)
        b_url = name_to_url.get(b_name)
        if not (a_url and b_url):
            print(f"  ⚠️ Missing URLs: {a_name} vs {b_name}")
            skipped += 1
            continue

        # 2026-08-14 FIX: previously `5 if i == 0` marked opener as main
        # event. ESPN returns fights prelim→main order so last fight IS
        # the main event. Use fight_card length to determine.
        rounds_sched = 5 if i == len(fight_card) - 1 else 3
        pred = predict_fight(a_url, b_url, iso_date, rounds_sched)
        if "error" in pred:
            print(f"  ⚠️ {a_name} vs {b_name}: {pred['error']}")
            skipped += 1
            continue

        p_winner_a = pred.get("p_winner_a", 0.5)
        conv, tier, side = winner_tier(p_winner_a)
        # ══ 2026-12-12 · THE SUPPRESSED MODEL STILL SHIPPED ITS VERDICT ══
        # p_method_* / p_distance went None on 2026-09-25 because the model
        # loses to a constant (56.4% vs a 67.0% always-NOT-distance
        # benchmark, n=94) and is -33.8pp biased in the 0.50-0.60 bucket.
        # These two LABELS are derived from the very same `pred` values and
        # were left ungated, so the suppressed model kept publishing its
        # conclusion under a different column name. Live on tonight's card:
        # edge_method=KO/TKO on 5 of 9 fights, edge_distance=UNDER on
        # Padilla/Hooper and OVER on Moreno/Johnson.
        #
        # They are not internal. They reach users as "⚡ KO/TKO EDGE" and
        # "⚡ UNDER DIST EDGE" chips (app/index.tsx:12110, :12128, :17222,
        # :17225), as read headlines "✓ Goes-distance edge vs market"
        # (generate_ufc_game_reads.py:124-126), and into Jerry's prompt
        # (generate_ufc_fight_synthesis.py:285).
        #
        # Andy, 2026-10-31: "If picks are incorrectly labeled in app casuing
        # users to act on somehting that we dont believe in is unacceptable
        # fix it." We do not believe this model -- that is what suppressing
        # it meant. Same family as the pct()->0.0 bug that turned the same
        # NULLs into a fabricated "KO 0% · SUB 0% · DEC 0%" for five events.
        # Flipping SUPPRESS_DISTANCE back to False restores both.
        if _SUPPRESS:
            em = ed = None
        else:
            em = edge_method(pred.get("p_method_ko", 0), pred.get("p_method_sub", 0), pred.get("p_method_dec", 0))
            ed = edge_distance(pred.get("p_distance", 0.5))

        pick = {
            "event_name": event["event_name"],
            "event_date": iso_date,
            "fight_order": i + 1,
            "fighter_a": a_name,
            "fighter_b": b_name,
            "fighter_a_url": a_url,
            "fighter_b_url": b_url,
            "p_winner_a": round(p_winner_a, 4),
            # 2026-09-25 SUPPRESSED — see ufc_detail_view.SUPPRESS_DISTANCE.
            # The distance model scores 56.4% against a 67.0% baseline of
            # always predicting NOT-distance (n=94, measured only after the
            # grader stopped recording all 108 fights as decisions). It is
            # worse than a constant, and biased toward "goes the distance":
            # at p_distance 0.50-0.60 it claims 54.9% where reality is 21.1%.
            #
            # The app reads p_method_* / p_distance straight off this row to
            # draw its bars, so suppressing them in detail_view alone would
            # leave the same broken numbers on screen. Written as None while
            # suppressed; historical rows keep their values, and flipping
            # SUPPRESS_DISTANCE plus a rerun restores them.
            "p_method_ko": None if _SUPPRESS else round(pred.get("p_method_ko", 0), 4),
            "p_method_sub": None if _SUPPRESS else round(pred.get("p_method_sub", 0), 4),
            "p_method_dec": None if _SUPPRESS else round(pred.get("p_method_dec", 0), 4),
            "p_distance": None if _SUPPRESS else round(pred.get("p_distance", 0), 4),
            "p_round_1": round(pred.get("p_round_1", 0), 4),
            "p_round_2": round(pred.get("p_round_2", 0), 4),
            "p_round_3": round(pred.get("p_round_3", 0), 4),
            "p_round_4": round(pred.get("p_round_4", 0), 4),
            "p_round_5": round(pred.get("p_round_5", 0), 4),
            "conviction_winner": conv,
            "tier_winner": tier,
            "recommended_side": side,
            "edge_method": em,
            "edge_distance": ed,
        }
        if upload_pick(pick):
            success += 1
            picked_name = a_name if side == "a" else b_name
            extra = []
            if em: extra.append(f"method={em}")
            if ed: extra.append(f"distance={ed}")
            extra_str = " | ".join(extra)
            tier_str = f"({tier})" if tier else ""
            win_prob = p_winner_a if side == "a" else (1 - p_winner_a)
            print(f"  ✅ {a_name} vs {b_name} → {picked_name} win {win_prob:.1%} (conv {conv}) {tier_str} {extra_str}")
        else:
            skipped += 1
            print(f"  ❌ Upload failed: {a_name} vs {b_name}")

    print(f"\nDone! ✅ {success} picks stored, ⚠️ {skipped} skipped")


if __name__ == "__main__":
    run()
