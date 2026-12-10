#!/usr/bin/env python3
"""Withdraw a prop read whose CONVICTION is outside the measured band.

== WHY (2026-12-09) ========================================================
Andy asked what we can do with factors/signals to improve. Conviction is the
engine's own confidence number, and measured on 14,210 priced wagers at
stored odds it is worth something on exactly two surfaces -- and on those
two it is a BAND, not a ladder.

THE LIST IS NOT HERE. It is declared in anchor_cells.CONVICTION_BANDS with
the n, ROI, 2SE and both half-ROIs that earned each entry. Same single place
and same five rules as the (sport, market) cuts next to it. Reproduce with:

    python audit_anchor_cells.py --min-n 20

WHAT THIS SCRIPT ENFORCES, and only this:

    prop_jerry   publishable 60-79. BOTH tails are cut-qualified --
                 1-59 is -5.35% on n$=3,780 and 80+ is -8.37% on n$=632.

game_read is also declared in CONVICTION_BANDS but is NOT enforced here:
it is a side/read surface written by the context builders, so its gate
belongs in defensive_gates (apply_conviction_band_gate), not in a
prop_jerry_reads post-pass.

== WHY A GLOBAL FLOOR WOULD HAVE BEEN A MISTAKE ============================
Pooled over every priced wager, a floor at conviction>=60 is the biggest
lever in the product: the dropped side is -4.50% on n=8,119 with both halves
within half a point of each other, ~365u. On the three surfaces Andy
hand-curates it INVERTS -- 1-59 is the BEST band on sharp_card (+9.02%),
sweat_card (+5.26%) and potd (+8.82%), and 60-69 is the WORST on sharp_card
(-17.40%). A global floor would have cut the best bucket and kept the worst.
That is rule 4 (the narrowest form of itself), and the cards are absent from
CONVICTION_BANDS on purpose, asserted by its self-test.

== IT WITHDRAWS, IT NEVER FLIPS ===========================================
call_verdict -> PASS, which is the established withdrawal for a prop (same
move apply_fade_type_discipline.py makes). The side, line and price are
untouched. A negative cell means stop betting it, NEVER take the other side
(feedback_a_fade_needs_a_negative_correlation).

conviction 0 is a WITHDRAWAL, not a low score, so this gate leaves it alone
rather than re-stamping it (feedback_conviction_zero_is_a_withdrawal...).
A NULL conviction is likewise left alone: withdrawing a pick for having no
score instead of a bad one is not what was measured.

CLI:
    python apply_conviction_band_discipline.py --date YYYY-MM-DD [--sport X]
    python apply_conviction_band_discipline.py --date ... --apply

Dry-run is the DEFAULT. Runs AFTER generate_prop_jerry_synthesis,
apply_refit_verdict_override and apply_fade_type_discipline.
"""
from __future__ import annotations
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:                                      # noqa: BLE001
        pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for _line in _env.read_text().split('\n'):
        if '=' in _line and not _line.startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
# return=representation so a PATCH that silently keeps the old value is
# caught here rather than believed (feedback_a_published_receipts_line_is
# _immutable -- a 200 does not prove a column moved).
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=representation'}

SURFACE = 'prop_jerry'
#: Verdicts that still represent a live bet. PASS is already withdrawn.
LIVE_VERDICTS = ('BACK', 'FADE')


def _et_today() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=5)).strftime('%Y-%m-%d')


def run(game_date: str, sport: str | None = None, apply: bool = False) -> int:
    from anchor_cells import CONVICTION_BANDS, conviction_verdict

    band = CONVICTION_BANDS.get(SURFACE)
    if band is None:
        print(f'  {SURFACE} declares no conviction band — nothing to enforce')
        return 0
    (lo, hi), _bands, _note = band
    print(f'=== conviction-band discipline · {SURFACE} · {game_date} '
          f'{"· " + sport if sport else "· all sports"} ===')
    print(f'  publishable band: {lo}-{hi}   (declared in anchor_cells)')
    print(f'  mode: {"APPLY" if apply else "DRY-RUN"}')

    params = {'game_date': f'eq.{game_date}',
              'call_verdict': f'in.({",".join(LIVE_VERDICTS)})',
              'select': 'id,sport,player_name,prop_type,direction,conviction,'
                        'call_verdict,audit_notes'}
    if sport:
        params['sport'] = f'eq.{sport}'
    r = requests.get(f'{SB}/rest/v1/prop_jerry_reads', headers=H_READ,
                     params=params, timeout=30)
    if r.status_code != 200:
        print(f'  ✗ fetch failed {r.status_code}: {r.text[:200]}')
        return 0
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        print(f'  no live ({"/".join(LIVE_VERDICTS)}) rows for {game_date}')
        return 0
    print(f'  {len(rows)} live rows scanned')

    # Decide first, report the shape, THEN write. A gate whose blast radius
    # is only visible after it has fired is how a guard takes out more than
    # it guards (feedback_a_guards_blast_radius).
    doomed, kept, skipped_null, skipped_zero = [], [], 0, 0
    for row in rows:
        c = row.get('conviction')
        if c is None or str(c).strip() == '':
            skipped_null += 1
            kept.append(row)
            continue
        try:
            if float(c) == 0:
                skipped_zero += 1
                kept.append(row)
                continue
        except (TypeError, ValueError):
            kept.append(row)
            continue
        ok, why = conviction_verdict(SURFACE, c)
        (kept if ok else doomed).append(row)
        if not ok:
            row['_why'] = why

    print(f'  → {len(doomed)} outside the band, {len(kept)} kept '
          f'({skipped_null} NULL conviction and {skipped_zero} conviction-0 '
          f'left alone on purpose)')
    if not doomed:
        return 0
    if len(doomed) == len(rows):
        print('  ⚠ this would withdraw EVERY live row for the date. Refusing '
              '— a gate that empties the surface is a bug, not discipline.')
        return 0

    done = 0
    for row in sorted(doomed, key=lambda x: float(x.get('conviction') or 0)):
        tag = (f'{row.get("sport","?"):5} {str(row.get("player_name","-"))[:22]:22} '
               f'{str(row.get("prop_type","-"))[:14]:14} '
               f'{str(row.get("direction","-"))[:5]:5} '
               f'conv={row.get("conviction")} {row.get("call_verdict")}→PASS')
        if not apply:
            print(f'  [DRY] {tag}')
            continue
        note = (f'[conviction-band discipline 2026-12-09 · {SURFACE} band '
                f'{lo}-{hi}] {row.get("_why", "")}')
        existing = row.get('audit_notes') or ''
        combined = (existing + '\n---\n' + note) if existing else note
        pr = requests.patch(
            f'{SB}/rest/v1/prop_jerry_reads?id=eq.{row["id"]}',
            headers=H_WRITE,
            json={'call_verdict': 'PASS', 'audit_notes': combined[:1500]},
            timeout=20)
        if pr.status_code not in (200, 201, 204):
            print(f'  ✗ {tag} — patch {pr.status_code}: {pr.text[:150]}')
            continue
        # READ-BACK. A 200 is not proof the column moved.
        back = pr.json() if pr.text.strip().startswith('[') else None
        got = (back[0].get('call_verdict') if isinstance(back, list) and back
               else None)
        if got != 'PASS':
            print(f'  ✗ {tag} — 200 but call_verdict read back as {got!r}')
            continue
        done += 1
        print(f'  ✓ {tag}')

    print(f'\n{"withdrew" if apply else "[DRY] would withdraw"} {done if apply else len(doomed)} '
          f'of {len(rows)} live rows')
    return done if apply else len(doomed)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument('--date', help='YYYY-MM-DD; defaults to today ET')
    p.add_argument('--sport', help='restrict to one sport (default: all)')
    p.add_argument('--apply', action='store_true',
                   help='actually write; default is a dry run')
    p.add_argument('--self-test', action='store_true')
    a = p.parse_args()
    if a.self_test:
        from anchor_cells import conviction_verdict
        checks = [
            (not conviction_verdict('prop_jerry', 30)[0], 'conv 30 withdrawn'),
            (not conviction_verdict('prop_jerry', 59)[0], 'conv 59 withdrawn'),
            (conviction_verdict('prop_jerry', 60)[0], 'conv 60 kept'),
            (conviction_verdict('prop_jerry', 79)[0], 'conv 79 kept'),
            (not conviction_verdict('prop_jerry', 80)[0], 'conv 80 withdrawn'),
            (conviction_verdict('prop_jerry', 0)[0], 'conv 0 left alone'),
            (conviction_verdict('prop_jerry', None)[0], 'NULL left alone'),
            (conviction_verdict('sweat_card', 20)[0], 'cards exempt'),
        ]
        bad = [m for ok, m in checks if not ok]
        for ok, m in checks:
            print(('  ok   ' if ok else '  FAIL ') + m)
        print(f'{len(checks) - len(bad)}/{len(checks)} checks pass')
        return 1 if bad else 0
    run(game_date=a.date or _et_today(), sport=a.sport, apply=a.apply)
    return 0


if __name__ == '__main__':
    sys.exit(main())
