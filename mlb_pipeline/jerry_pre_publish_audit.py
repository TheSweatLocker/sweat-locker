"""Pre-publish sanity audit for Jerry reads (2026-08-10).

Runs AFTER all collapse scripts (contradictions, pitcher-thesis,
sharp-fade, refit-override) and BEFORE generate_sweat_card. Scans
today's slate for known bug patterns that keep recurring across sessions:

  1. NULL call_text on non-pass reads
  2. "the opposing starter" / "opposing pitcher" leaks in prose
  3. Sharp-fade discipline violations that weren't auto-flipped
     (edge case where sharp-fade rules were bypassed)
  4. Duplicate-pitcher-name hallucinations ("Skubal has been sharp...
     but Skubal is getting rocked")
  5. Numeric integrity flags that should have been demoted but weren't
  6. [2026-08-10] Refit coverage <95% on BACK/FADE Prop Jerry picks
  7. [2026-08-10] Refit weights version >14 days stale
  8. [2026-08-10] BACK verdict with refit <=40 (surviving trap)
  9. [2026-08-10] FADE verdict with refit >=65 (fighting refit signal)

## Exit behavior

- FAIL LOUD (exit 1) when any critical bug found → GHA cron marks step failed
  → user gets notification, sweat card build is SKIPPED so bad reads don't
  reach users. This is the "cost of a bad read shipping > cost of a missed
  cron" tradeoff.
- Warnings-only (exit 0) for stylistic issues that don't block publication.

Sport-agnostic: audits MLB + UFC + any sport with jerry_reads. Defaults
to today.

## Idempotent + fast
Runs in ~2 seconds against a full slate (single DB fetch, no LLM calls).

CLI:
    python jerry_pre_publish_audit.py [--date YYYY-MM-DD] [--sport MLB]
    python jerry_pre_publish_audit.py --warn-only   # never exit 1
"""
from __future__ import annotations
import argparse, os, re, sys, json
from datetime import datetime, timedelta, timezone
from collections import defaultdict

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

from pathlib import Path
_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}


def _log_health_event(event_date: str, event_class: str, rule: str = None,
                       severity: str = 'info', count: int = 1,
                       context: dict = None, sport: str = 'MLB') -> None:
    """Emit a row to pipeline_health_events for dashboard tracking.
    Non-fatal — never blocks audit if logging fails."""
    if count <= 0: return
    payload = {
        'event_date': event_date, 'sport': sport,
        'event_class': event_class, 'rule': rule,
        'severity': severity, 'count': count,
        'context': context or {},
    }
    try:
        requests.post(f'{SB}/rest/v1/pipeline_health_events',
                      headers=H_WRITE, json=payload, timeout=10)
    except Exception:
        pass  # non-fatal — health logging never blocks pipeline


def _et_today() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime('%Y-%m-%d')


def _parse_snap(s):
    if not s: return {}
    if isinstance(s, str):
        try: return json.loads(s)
        except: return {}
    return s


def _find_duplicate_pitcher_hallucination(text: str) -> str | None:
    """Detect the 'Skubal has been sharp... but Skubal is getting rocked'
    pattern where the SAME pitcher name is used to describe two different
    people. Only flag when the second reference has a CONTRARY descriptor
    (rocked/shelled/getting tagged while first was sharp/solid/locked)."""
    if not text: return None
    for m in re.finditer(
        r'\b([A-Z][a-z]{3,})\s+(has been (?:sharp|solid|locked|elite|dominant))',
        text
    ):
        name = m.group(1)
        after = text[m.end():m.end()+300]
        contra = re.search(
            rf'\b{re.escape(name)}\s+(is getting rocked|is getting shelled|'
            rf'is getting tagged|has been rough|is bleeding runs|is in a rough patch)',
            after
        )
        if contra:
            return f'{name} used for BOTH sharp AND rocked in same passage'
    return None


def audit(sport: str, game_date: str) -> dict:
    """Returns {critical: [...], warnings: [...], totals: {...}}."""
    r = requests.get(f'{SB}/rest/v1/jerry_reads', headers=H_READ,
        params={'sport': f'eq.{sport}', 'game_date': f'eq.{game_date}',
                # prompt_version added 2026-09-24 so the marker check can name
                # the writer that leaked. An absent column reads back as None
                # rather than erroring, which would have made the finding say
                # "prompt_version=None" and point at nothing.
                'select': 'id,game_id,call_market,call_side,call_line,'
                          'call_text,conviction,short_read,long_read,'
                          'prompt_version'},
        timeout=15)
    reads = r.json() if r.status_code == 200 else []
    ctxs_r = requests.get(f'{SB}/rest/v1/mlb_game_context' if sport == 'MLB' else
                          f'{SB}/rest/v1/{sport.lower()}_game_context',
        headers=H_READ,
        params={'game_date': f'eq.{game_date}',
                'select': 'game_id,away_team,home_team,close_total,jerry_pred_total,'
                          'projected_total,mc_probabilities,oddscrowd_snapshot'},
        timeout=15)
    ctxs = ctxs_r.json() if ctxs_r.status_code == 200 else []
    ctx_by = {c['game_id']: c for c in ctxs}

    critical, warnings = [], []
    for r in reads:
        gid = r.get('game_id', '?')
        ctx = ctx_by.get(gid) or {}
        matchup = f'{ctx.get("away_team","?")[:10]}@{ctx.get("home_team","?")[:10]}'
        ct = r.get('call_text')
        mkt = (r.get('call_market') or '').lower()
        side = r.get('call_side')
        prose = ((r.get('short_read') or '') + ' ' + (r.get('long_read') or '')).strip()

        # 0. PARSER MARKERS IN PUBLISHED PROSE (2026-09-24).
        #
        # A ---SHORT--- / ---LONG--- / ---CALL--- marker is an instruction to
        # the parser and must never reach a subscriber. Three NFL reads shipped
        # with short_read beginning "---SHORT---" followed by real prose.
        #
        # This check lives HERE, at the publish boundary, because fixing it at
        # the writer failed twice in one day. I guarded
        # jerry_reads_dual_write.upsert_jerry_read and the markers came back,
        # because generate_nfl_game_reads has its own writer. I guarded that
        # one too and they came back again, because sync_jerry_reads_from_ctx
        # is a THIRD writer that pulls the raw narrative out of jerry_cache and
        # publishes it unparsed. About 30 scripts write jerry_reads; guarding
        # them one at a time is a losing race.
        #
        # 37 of 40 cached NFL narratives contain markers, so the upstream
        # material is full of them and any new writer that forwards a narrative
        # reintroduces this instantly. A boundary assertion cannot be
        # outflanked by a writer nobody remembered to patch.
        #
        # CRITICAL, not a warning: this is gibberish in the first line of a
        # paid read.
        _marker = re.search(r'---(SHORT|LONG|CALL)---', prose)
        if _marker:
            critical.append(
                f'{matchup} id={r["id"]}: PARSER MARKER {_marker.group(0)!r} in '
                f'published prose (prompt_version={r.get("prompt_version")}) — '
                f'a writer forwarded a raw narrative without parsing it')

        # 1. NULL call_text on non-pass read
        if not ct and mkt != 'pass':
            critical.append(f'{matchup} id={r["id"]}: NULL call_text on {mkt} {side} '
                            f'(app fallback would show "Pass" badge)')

        # 2. Opposing starter/pitcher leak.
        # 2026-08-11: allow "(TBD)" parenthetical — that's the HONEST fallback
        # when a starter hasn't been announced yet. Only critical when the
        # phrase appears WITHOUT a parenthetical name/TBD marker.
        for m in re.finditer(
            r'\b(?:the )?opposing (?:starter|pitcher)\b|\bopp (?:starter|pitcher)\b',
            prose, re.IGNORECASE):
            after = prose[m.end():m.end()+15]
            if re.match(r'\s*\((?:TBD|opener)', after, re.IGNORECASE):
                continue  # legitimate TBD/opener fallback
            critical.append(f'{matchup} id={r["id"]}: prose contains "opposing starter/pitcher" '
                            f'(Layer D scrub failed)')
            break  # one report per read

        # 3. Duplicate pitcher hallucination
        dup = _find_duplicate_pitcher_hallucination(r.get('short_read') or '') or \
              _find_duplicate_pitcher_hallucination(r.get('long_read') or '')
        if dup:
            critical.append(f'{matchup} id={r["id"]}: duplicate pitcher hallucination: {dup}')

        # 4. Sharp-fade violation not auto-flipped (matches collapse_sharp_fade_violations rules)
        if mkt == 'total' and ctx and 'Auto-flipped 2026-08-10' not in (r.get('short_read') or ''):
            line = ctx.get('close_total')
            j_tot = ctx.get('jerry_pred_total')
            v3_tot = ctx.get('projected_total')
            mc_tot = (ctx.get('mc_probabilities') or {}).get('mc_mean_total')
            snap = _parse_snap(ctx.get('oddscrowd_snapshot'))
            seg = snap.get('total') or {}
            sharp_side = (seg.get('pick') or '').upper()
            sharp_money = seg.get('money') or 0
            if sharp_side and sharp_money >= 65 and sharp_side == (side or '').upper():
                other = 'UNDER' if sharp_side == 'OVER' else 'OVER'
                against = 0
                for pred in (j_tot, v3_tot, mc_tot):
                    if pred is None or line is None: continue
                    if (pred > line + 0.3 and other == 'OVER') or (pred < line - 0.3 and other == 'UNDER'):
                        against += 1
                if against >= 2:
                    critical.append(f'{matchup} id={r["id"]}: sharp-fade discipline violation '
                                    f'({side} · sharp {sharp_money}% same · {against} models against)')

        # 5. Numeric integrity flag orphan (footer present but conv not capped)
        conv = r.get('conviction') or 0
        if 'Numeric integrity flag' in (r.get('short_read') or '') and conv > 55:
            warnings.append(f'{matchup} id={r["id"]}: numeric-flag footer present but conv={conv} '
                            f'not capped (expected <=55)')

        # 10. Stat-verifier cross-check against real MLB API (2026-08-10).
        # Catches the class of bugs from today: "Cameron 4.41 xERA getting
        # rocked" when L3 is 0.39, "Scott 1.3 IP opener" when he's a
        # 5-IP starter, "Wesneski 8.83 ERA" when L3 is 4.02.
        try:
            from jerry_stat_verifier import verify as stat_verify
            prose = (r.get('short_read') or '') + '\n' + (r.get('long_read') or '')
            for pkey in ('home_pitcher', 'away_pitcher'):
                pname = ctx.get(pkey)
                if not pname or pname == '(TBD)': continue
                sv = stat_verify(prose, pname)
                for v in sv.get('violations', []):
                    line = (f'{matchup} id={r["id"]} {pname}: '
                            f'{v["stat_key"]}={v["cited"]} but real is {v["expected"]} '
                            f'({v.get("reason","numeric drift")})')
                    if v['severity'] == 'critical':
                        critical.append(f'STAT_HALLUCINATION · {line}')
                    else:
                        warnings.append(f'stat_drift · {line}')
        except Exception as e:
            warnings.append(f'stat_verifier failed on id={r["id"]}: {e}')

    return {
        'critical': critical,
        'warnings': warnings,
        'totals': {'reads': len(reads), 'critical': len(critical), 'warnings': len(warnings)},
    }


def _page(url: str, params: dict, page: int = 1000) -> list:
    """Fetch every row, not the first 1000.

    2026-09-24. This gate is meant to decide whether a slate is safe to publish,
    and it was reading a truncated slate. PostgREST returns at most 1000 rows
    for a bare select and reports the cap only in a Content-Range header. MLB
    carried 1,127 prop rows on 09-24.

    Ordered by id so paging is stable — without ORDER BY, offsets can overlap or
    skip rows, which would be a worse failure than the truncation it replaces.
    Raises on a non-2xx page rather than returning a short list, because a
    silently short list is exactly how a gate reports a clean slate that is not.
    """
    out, offset = [], 0
    while True:
        r = requests.get(url, headers=H_READ, timeout=30,
                         params={**params, 'order': 'id.asc',
                                 'limit': page, 'offset': offset})
        if r.status_code not in (200, 206):
            raise RuntimeError(f'{url} page offset={offset} '
                               f'HTTP {r.status_code}: {(r.text or "")[:120]}')
        batch = r.json()
        if not isinstance(batch, list):
            raise RuntimeError(f'{url} returned {type(batch).__name__}: '
                               f'{str(batch)[:120]}')
        out.extend(batch)
        if len(batch) < page:
            return out
        offset += page


def audit_prop_jerry_refit(game_date: str) -> dict:
    """2026-08-10: 4 refit-focused sanity gates on prop_jerry_reads + weights.

    Gates:
      6. Refit coverage <95% on BACK/FADE picks (silent apply_prop_refit failure)
      7. Refit weights file trained_at >14 days ago (stale calibration)
      8. Any BACK verdict where refit_conviction <=40 (surviving trap)
      9. Any FADE verdict where refit_conviction >=65 (fighting refit)

    Returns same {critical, warnings} shape as audit()."""
    critical, warnings = [], []

    # --- Gate 6 + 8 + 9: check today's prop_jerry_reads state ---
    # 2026-08-22: prop_line MUST be in the join key. A single (player,
    # prop_type, direction) can carry multiple line variants (Hunter Brown
    # 8/22: bb_over 1.5 refit=71 AND bb_over 2.5 refit=28.6). Prior code
    # dropped prop_line from the dict key so whichever line loaded last
    # silently won, producing false-positive CRITICAL when Jerry backed
    # the safe line but audit read the trap-line's refit → sanity check
    # tanked the whole pipeline for a bogus reason.
    # 2026-09-24 SPORT FILTER ADDED. This fetched every sport's prop reads for
    # the date and looked them all up in mlb_pipeline_props: 188 rows returned
    # where MLB had 145, so 43 NFL/other reads entered the MLB refit check.
    # They failed to match and were skipped, so the ratio survived — but a
    # player name shared across sports would have silently counted against MLB's
    # coverage. A gate about to be given blocking authority does not get to
    # measure the wrong population.
    reads = _page(f'{SB}/rest/v1/prop_jerry_reads',
                  {'game_date': f'eq.{game_date}',
                   'sport': 'eq.MLB',
                   'select': 'id,player_name,prop_type,prop_line,direction,'
                             'call_verdict,conviction'})
    if isinstance(reads, list):
        # 2026-08-30 taxonomy port: prop_jerry_reads.call_verdict now stores
        # PRIME/STRONG/LEAN/PASS/SKIP (unified tier) instead of legacy
        # BACK/FADE. Treat every tiered pick (not PASS/SKIP/None) as
        # directional so refit-trap gates below fire again. Direction is
        # carried by r['direction'] (over/under), which is what the
        # gates actually branch on.
        _pub = {'PRIME','STRONG','LEAN','BACK','FADE'}
        directional = [r for r in reads
                       if (r.get('call_verdict') or '').upper() in _pub]
        # Refit_conviction lives on the source prop row, not jerry row — cross-join.
        # 2026-09-24 PAGINATED. PostgREST caps a bare select at 1000 and says so
        # only in a header nobody read; MLB carried 1,127 prop rows on 09-24, so
        # 127 were invisible. It happened not to move the number that day
        # (checked both ways: 58 matched / 22 with refit either way) because an
        # unmatched read is skipped rather than counted against coverage — but a
        # larger slate shifts which 1000 come back, and the same truncation was
        # mis-weighting 36 signals in both ensemble scorers earlier today.
        props = _page(f'{SB}/rest/v1/mlb_pipeline_props',
                      {'game_date': f'eq.{game_date}',
                       'select': 'player_name,prop_type,prop_line,direction,'
                                 'refit_conviction'})
        # Key now includes prop_line to prevent line-collapse ambiguity.
        prop_by_key = {(p['player_name'], p['prop_type'], p['direction'], p.get('prop_line')): p
                       for p in (props if isinstance(props, list) else [])}
        # 2026-08-10: count only jerry reads whose underlying prop row EXISTS
        # in the props table. Prop Jerry sometimes generates BOTH directions
        # (BACK on over, FADE on under) but mlb_pipeline_props may only carry
        # one direction. Not-found reads aren't a refit-coverage failure.
        matched = 0
        with_refit = 0
        for r in directional:
            key = (r['player_name'], r['prop_type'], r['direction'], r.get('prop_line'))
            prop = prop_by_key.get(key)
            if not prop: continue
            matched += 1
            refit = prop.get('refit_conviction')
            if refit is not None:
                with_refit += 1
                verdict = r['call_verdict'].upper()
                # 2026-08-30: "backing the pick" now = any publishable tier.
                # Legacy BACK preserved so replays on old rows still gate.
                backing = verdict in ('PRIME', 'STRONG', 'LEAN', 'BACK')
                # Gate 8: publishable pick on refit trap.
                # 2026-08-11 (v2): sync with tightened REFIT_TRAP=30 in
                # apply_refit_verdict_override. Critical only when refit
                # is truly hammered (<=30). 30-40 band is warning territory
                # since override no longer force-flips there.
                if backing and refit <= 30:
                    critical.append(f'prop_jerry id={r["id"]} {r["player_name"]} {r["prop_type"]} '
                                    f'{r["direction"]}: {verdict} on refit={refit} (trap zone — '
                                    f'apply_refit_verdict_override should have downgraded)')
                elif backing and refit <= 40:
                    warnings.append(f'prop_jerry id={r["id"]} {r["player_name"]} {r["prop_type"]} '
                                    f'{r["direction"]}: {verdict} with refit={refit} (mild trap zone, '
                                    f'gray-zone — Jerry may have counter-signal)')
                # Gate 9: FADE on strong refit.
                # 2026-08-11: split into two tiers.
                #   refit >= 80 → CRITICAL (override MUST flip; something broke)
                #   refit 65-79 → WARNING (override doesn't force flip in this
                #                          band; Jerry may have real counter-signal)
                # Prior single-threshold at 65 blocked entire cron on 12 gray-
                # zone FADEs today — false positive parity with the override
                # rules that only force flip at >= 80.
                if verdict == 'FADE' and refit >= 80:
                    critical.append(f'prop_jerry id={r["id"]} {r["player_name"]} {r["prop_type"]} '
                                    f'{r["direction"]}: FADE with refit={refit} (fighting strong refit '
                                    f'signal — override should have flipped to BACK)')
                elif verdict == 'FADE' and refit >= 65:
                    warnings.append(f'prop_jerry id={r["id"]} {r["player_name"]} {r["prop_type"]} '
                                    f'{r["direction"]}: FADE with refit={refit} (gray-zone, override '
                                    f'threshold is 80 — Jerry may have counter-signal)')
        # Gate 6: coverage (denominator = matched, not all directional)
        if matched:
            coverage = with_refit / matched
            # 2026-09-24 — THIS ASKED THE WRONG QUESTION. It treated any NULL
            # refit_conviction as evidence apply_prop_refit had failed, and told
            # the operator to rerun it. On 09-24 it reported "38% (22/58) —
            # likely failed this cycle" every run, and rerunning changed
            # nothing, because nothing was broken.
            #
            # NULL refit is a DESIGNED fallback, not a failure.
            # apply_prop_refit's own docstring says so, and compute_refit returns
            # None in five deliberate cases — blacklisted pair, type absent from
            # the weights, fewer than 2 positive coefficients surviving the
            # registry sign-filter, zero fired signals matching the coefs, or a
            # raw score at/below floor. The last two were ADDED to fix bugs
            # where publishing a fabricated refit number broke the display
            # (Bryce Miller er_over showing 0.0 against legacy 68; six bb_over
            # PRIMEs hidden for five days by a literal 0.0 that COALESCE would
            # not substitute).
            #
            # Re-ran compute_refit against every live row on 09-24 — ZERO
            # disagreements with what is stored:
            #     ha_under  19  -> None, "<2 positive coefs" (0 survived)
            #     bb_under  17  -> None, raw score at floor (no support)
            #     bb_under   2  -> value, and the DB has it
            #     er_under  23  -> value
            # The script ran correctly. v_mlb_props_publishable already handles
            # the NULLs with COALESCE(refit_conviction, conviction).
            #
            # So the question worth asking is "did apply_prop_refit RUN?", not
            # "is refit populated on every row?". refit_version is written
            # alongside refit_conviction, so zero rows carrying a version on a
            # non-empty slate is the real failure signature.
            #
            # This mattered enough to fix now: the same change that let this gate
            # redden the run would have made a false critical turn every MLB run
            # red, which trains you to ignore the red. Fourth false critical
            # found today, after the ensemble_v2 one.
            _ran = 0
            try:
                _rv = requests.get(f'{SB}/rest/v1/mlb_pipeline_props',
                                   headers={**H_READ, 'Prefer': 'count=exact',
                                            'Range': '0-0'},
                                   timeout=20,
                                   params={'select': 'id',
                                           'game_date': f'eq.{game_date}',
                                           'refit_version': 'not.is.null'})
                _tail = (_rv.headers.get('content-range') or '').split('/')[-1]
                _ran = int(_tail) if _tail.isdigit() else 0
            except Exception as _e:
                warnings.append(f'refit: could not confirm whether '
                                f'apply_prop_refit ran ({_e})')
            if _ran == 0:
                critical.append(
                    f'refit: NO prop row on {game_date} carries refit_version — '
                    f'apply_prop_refit did not run or wrote nothing. '
                    f'Rerun `python apply_prop_refit.py`.')
            elif coverage < 0.95:
                warnings.append(
                    f'refit coverage {coverage*100:.0f}% ({with_refit}/{matched} '
                    f'matched reads) — expected, not a failure: compute_refit '
                    f'returns None when a prop type has no registry-vetted '
                    f'positive structure or no supporting fired signals, and the '
                    f'view falls back to legacy conviction. {_ran} rows carry '
                    f'refit_version, so the script ran. Investigate the WEIGHTS '
                    f'(a family with 0 surviving positive coefs is a retrain '
                    f'signal), not the cron.')

    # --- Gate 11: L5 trend gate (2026-08-11 · Christian Scott motivator) ---
    # For each BACK prop_jerry pick on a pitcher metric (hits/er/ks/bb/ip),
    # check whether the pitcher's L5 trend for that metric contradicts the
    # pick direction. Warns/critical on contradiction; downstream sizing
    # should soften picks flagged here.
    try:
        from pitcher_trend_gate import check_trend
        pitcher_prop_types = {
            'ha_under': ('hits_allowed', 'under'),
            'ha_over': ('hits_allowed', 'over'),
            'er_under': ('er', 'under'),
            'er_over': ('er', 'over'),
            'ks_under': ('ks', 'under'),
            'ks_over': ('ks', 'over'),
            'bb_under': ('bb', 'under'),
            'bb_over': ('bb', 'over'),
            'outs_under': ('ip', 'under'),
            'outs_over': ('ip', 'over'),
        }
        pj_back = requests.get(f'{SB}/rest/v1/prop_jerry_reads', headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'call_verdict': 'eq.BACK',
                    'conviction': 'gte.60',
                    'select': 'id,player_name,prop_type,direction,conviction'},
            timeout=15).json()
        if isinstance(pj_back, list):
            for pj in pj_back:
                pt = pj.get('prop_type'); dir_ = pj.get('direction')
                if pt not in pitcher_prop_types: continue
                metric, expected_dir = pitcher_prop_types[pt]
                if dir_ != expected_dir: continue
                tr = check_trend(pj['player_name'], metric, expected_dir)
                if tr['contradicts_pick']:
                    line = (f'prop_jerry id={pj["id"]} {pj["player_name"]} {pt} '
                            f'{dir_}: L5 trend contradicts BACK — {tr["note"]}')
                    if tr['severity'] == 'critical':
                        critical.append(f'TREND_CONTRADICTS · {line}')
                    else:
                        warnings.append(f'trend_watch · {line}')
    except ImportError:
        pass
    except Exception as e:
        warnings.append(f'trend gate failed: {e}')

    # --- Gate 7: weights file staleness ---
    from pathlib import Path
    from datetime import datetime, timedelta, timezone
    wpath = Path(__file__).parent / 'models' / 'prop_refit_weights_v2.json'
    if wpath.exists():
        try:
            data = json.loads(wpath.read_text())
            trained = data.get('trained_at')
            if trained:
                td = datetime.fromisoformat(trained.replace('Z', '+00:00'))
                if td.tzinfo is None:
                    td = td.replace(tzinfo=timezone.utc)
                age_days = (datetime.now(timezone.utc) - td).days
                # == 2026-12-06 . AN OFFSEASON FREEZE IS NOT A MISSED CRON ==
                # This branch fired CRITICAL 19 times between 12-02 and
                # 12-07, once per mlb_pipeline run, and was the single
                # biggest source of Andy's daily failure emails. All three
                # of its claims were wrong:
                #
                #   1. The weights are not stale by neglect. mlb_refit_
                #      weekly.yml gates on `sport_gate.py --sport MLB
                #      --grace-days 14`, and MLB went off_season with
                #      season_end 2026-11-05, so the grace expired on
                #      11-19 and the retrain has correctly not run since.
                #      Nothing consumes these weights either: apply_prop_
                #      refit.py is MLB-only and mlb_pipeline_props holds 0
                #      rows for December. Weights frozen with nothing to
                #      weight are not a publication risk.
                #   2. "Weekly Sunday retrain cron missed" was invented.
                #      The cron is MONDAY 12:00 UTC ('0 12 * * 1'). Naming
                #      a cause I had not checked is the exact habit
                #      [[feedback_state_the_cause_only_after_measuring]]
                #      exists for.
                #   3. `_fit_prop_refit_weights_v2.py` HAS NOT EXISTED
                #      since 2026-08-20 -- it was the scratch script with a
                #      hardcoded Windows path, replaced by refit_train_v2.
                #      The remedy told you to run a file that is not there.
                #
                # In season this is still a real critical, so the severity
                # is gated on the season rather than removed. is_sport_in_
                # season is pure date arithmetic -- no DB call, nothing for
                # this audit to fail open on.
                try:
                    from season_gate import is_sport_in_season
                    _mlb_live = is_sport_in_season('MLB')
                except Exception:          # noqa: BLE001 - fail toward noise
                    _mlb_live = True
                if age_days > 14 and _mlb_live:
                    critical.append(
                        f'refit weights are {age_days} days stale (trained '
                        f'{trained[:10]}) while MLB is in season. The Monday '
                        f'retrain (mlb_refit_weekly.yml, cron 0 12 * * 1) has '
                        f'not landed new weights -- check that run, then '
                        f'rerun `python refit_train_v2.py`.')
                elif age_days > 14:
                    warnings.append(
                        f'refit weights {age_days}d old (trained '
                        f'{trained[:10]}) -- expected: MLB is out of season, '
                        f'so mlb_refit_weekly is gated off and no MLB props '
                        f'consume these weights. Retrains on the first '
                        f'Monday after the season gate reopens.')
                elif age_days > 10:
                    warnings.append(f'refit weights aging: {age_days}d since trained_at')
        except Exception as e:
            warnings.append(f'could not parse refit weights: {e}')
    else:
        critical.append('refit weights file missing: models/prop_refit_weights_v2.json')

    return {'critical': critical, 'warnings': warnings}


# Engines that mean "a modern model decided this", kept in step with
# watchdogs.MODERN. lr_v1/lr_v2 are the LR override in defensive_gates
# restamping a pick the ensemble already produced — not an ensemble failure.
_LR_OVERRIDE_ENGINES = {'lr_v1', 'lr_v2'}


def audit_engine_breakdown(sport: str, game_date: str) -> dict:
    """2026-08-17: report primary_play._engine tag distribution.

    Post-cutover, every primary_play should have _engine set. Two failure
    modes we care about:
      * missing tag on any row → recompute_primary_play didn't propagate
      * ensemble_v2 count of 0 → ensemble silently disabled/erroring;
        recompute fell back to legacy for every game

    Returns {critical, warnings} — WARN-only for the missing-tag case
    (visibility, not blocking) until we've had 2 weeks of clean days.
    """
    critical, warnings = [], []
    if sport != 'MLB':  # ensemble is MLB-only right now
        return {'critical': critical, 'warnings': warnings}

    ctx_table = 'mlb_game_context'
    try:
        r = requests.get(f'{SB}/rest/v1/{ctx_table}', headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'primary_play': 'not.is.null',
                    'select': 'game_id,primary_play'},
            timeout=15)
        rows = r.json() if r.status_code == 200 else []
    except Exception as e:
        warnings.append(f'engine breakdown: fetch failed: {e}')
        return {'critical': critical, 'warnings': warnings}

    if not rows: return {'critical': critical, 'warnings': warnings}

    counts = {'ensemble_v2': 0, 'lr_override': 0,
              'legacy_compute_primary_play': 0, 'other': 0, 'missing': 0}
    missing_gids = []
    for row in rows:
        pp = row.get('primary_play')
        if isinstance(pp, str):
            try: pp = json.loads(pp)
            except: pp = None
        if not isinstance(pp, dict):
            counts['missing'] += 1; missing_gids.append(row.get('game_id'))
            continue
        eng = pp.get('_engine')
        if eng == 'ensemble_v2': counts['ensemble_v2'] += 1
        elif eng in _LR_OVERRIDE_ENGINES: counts['lr_override'] += 1
        elif eng == 'legacy_compute_primary_play': counts['legacy_compute_primary_play'] += 1
        elif eng: counts['other'] += 1
        else: counts['missing'] += 1; missing_gids.append(row.get('game_id'))

    total = sum(counts.values())
    modern = counts['ensemble_v2'] + counts['lr_override']
    ens_pct = round(100 * counts['ensemble_v2'] / total, 1) if total else 0
    mod_pct = round(100 * modern / total, 1) if total else 0
    print(f'  primary_play engine: ensemble={counts["ensemble_v2"]} '
          f'lr_override={counts["lr_override"]} '
          f'legacy={counts["legacy_compute_primary_play"]} '
          f'other={counts["other"]} missing={counts["missing"]} '
          f'({ens_pct}% ensemble, {mod_pct}% modern)')

    if counts['missing'] > 0:
        warnings.append(f'engine_breakdown: {counts["missing"]}/{total} primary_play rows '
                        f'missing _engine tag (recompute_primary_play didn\'t propagate). '
                        f'Sample gids: {missing_gids[:3]}')
    # 2026-09-24 FALSE CRITICAL FIXED. This fired "ensemble silently disabled"
    # on every MLB slate since at least 09-23 because it counted ONLY
    # ensemble_v2 and bucketed lr_v1 into 'other'.
    #
    # lr_v1 does not mean the ensemble failed. It means the ensemble ran, and
    # then the LR override in defensive_gates deliberately superseded its pick
    # and restamped _engine. watchdogs.py has had this right since 09-09 —
    # `MODERN = {'ensemble_v2','lr_v1','lr_v2'}`, with a note that these
    # "represent LR intentionally overriding, not a stale ensemble result".
    # This check was written 08-17, before the LR override existed, and was
    # never updated, so the two files disagreed about what lr_v1 means.
    #
    # Cost of the false positive: 4 criticals a day on MLB that nobody could
    # act on, which is how the other three in that list stayed unexamined. I
    # also repeated its wording — "lr_v1 has decided every MLB game, the
    # ensemble contributes nothing" — until Andy pushed back that picks were
    # clearly being made. He was right.
    #
    # The real failure mode is no MODERN engine at all: everything on legacy,
    # or missing. That is what fires now.
    if total >= 5 and modern == 0:
        critical.append(f'engine_breakdown: 0/{total} rows on a modern engine '
                        f'(ensemble_v2 / {"/".join(sorted(_LR_OVERRIDE_ENGINES))}) — '
                        f'every game fell to legacy or has no tag. Check '
                        f'ensemble_scorer import + score_game exceptions in '
                        f'recompute_primary_play logs.')
    elif total >= 5 and counts['ensemble_v2'] == 0 and counts['lr_override'] == total:
        warnings.append(f'engine_breakdown: LR override took all {total} games '
                        f'(ensemble_v2 share 0%). Expected when LR is confident '
                        f'on the whole slate, but worth a look if it persists '
                        f'— see mlb_lr_dissent_audit.py.')

    _log_health_event(game_date, 'engine_breakdown', rule='ensemble_share',
                      severity='info', count=counts['ensemble_v2'],
                      context={'legacy': counts['legacy_compute_primary_play'],
                               'missing': counts['missing'], 'total': total,
                               'ensemble_pct': ens_pct},
                      sport=sport)

    return {'critical': critical, 'warnings': warnings}


def auto_repair(sport: str, game_date: str) -> dict:
    """2026-08-11: comprehensive auto-repair layer. Runs BEFORE the fail check
    so pipeline is self-healing for every known critical class.

    Repairs applied:
      A. Layer D re-scrub on ALL jerry_reads + prop_jerry_reads prose. Any
         "opposing starter/pitcher" or "the [team] starter" leaks get
         mechanically substituted with actual pitcher names.
      B. L5 trend contradict → force PASS on any BACK pitcher prop where
         pitcher_trend_gate.check_trend returns contradicts_pick=True with
         critical severity.
      C. Duplicate-pitcher hallucination cases could be added here later;
         currently reported but not auto-repaired (would require regen).

    Returns {'A_scrubbed': N, 'B_trend_pass': N, 'total_repairs': N}.
    Sport-universal but MLB-first (only MLB has jerry_reads + prop_jerry_reads
    + pitcher_trend_gate today).
    """
    repairs = {'A_layer_d_jerry_reads': 0, 'A_layer_d_prop_jerry': 0,
               'B_trend_forced_pass': 0,
               'Z_refit_reapplied': 0,
               'AA_audit_leak_scrubbed': 0,
               'MD_markdown_stripped': 0}

    # --- MD. MARKDOWN EMPHASIS SELF-HEAL (2026-09-24) ---
    # The app renders reads in a plain React Native <Text> (index.tsx:14870,
    # :16029) and package.json has NO markdown dependency, so "**MATCHUP:**"
    # reaches a subscriber as four literal asterisks. Measured on the forward
    # slate: 19 of 152 reads carried `**`, across all four sports, including
    # one NFL short_read that was just "**" and a newline.
    #
    # The writers strip it now, but this repair exists because prevention at the
    # writer failed three times in one day for the parser-marker case — I
    # guarded jerry_reads_dual_write, then generate_nfl_game_reads, and the leak
    # was in sync_jerry_reads_from_ctx. About 30 scripts write jerry_reads.
    # Whichever one I have not found yet, this cleans up after it nightly.
    #
    # Safe to run unconditionally: strip_markdown_emphasis is a no-op on text
    # with no emphasis markers, and it deliberately leaves em dashes, "---"
    # rules and arithmetic asterisks alone.
    try:
        from jerry_reads_dual_write import strip_markdown_emphasis as _smd
        _md_rows = requests.get(
            f'{SB}/rest/v1/jerry_reads', headers=H_READ, timeout=20,
            params={'sport': f'eq.{sport}', 'game_date': f'eq.{game_date}',
                    'select': 'id,short_read,long_read'})
        for _r in (_md_rows.json() if _md_rows.status_code == 200 else []):
            _s0, _l0 = _r.get('short_read'), _r.get('long_read')
            if '*' not in ((_s0 or '') + (_l0 or '')):
                continue
            _s1, _l1 = _smd(_s0), _smd(_l0)
            if _s1 == _s0 and _l1 == _l0:
                continue
            # Never blank a field that had content.
            if (_s0 and not _s1) or (_l0 and not _l1):
                print(f'  ⚠ markdown strip would blank id={_r["id"]} — skipped')
                continue
            _pr = requests.patch(
                f'{SB}/rest/v1/jerry_reads', headers=H_WRITE, timeout=20,
                params={'id': f'eq.{_r["id"]}'},
                json={'short_read': _s1, 'long_read': _l1})
            if _pr.status_code in (200, 204):
                repairs['MD_markdown_stripped'] += 1
            else:
                print(f'  ⚠ markdown strip id={_r["id"]} '
                      f'{_pr.status_code} {(_pr.text or "")[:100]}')
    except Exception as _e:
        print(f'  ⚠ markdown self-heal skipped: {_e}')

    # --- AA. STALE AUDIT-TAG SELF-HEAL (2026-09-07) ---
    # Root-cause fix for the "[Auto-*-repair …] Original take: …" text
    # leaking into user-visible long_read on games where the audit
    # condition trips ONCE, prepends the diagnostic to long_read, then
    # later runs don't retrigger (sim moved, side flipped, etc.) so the
    # stale leak sits forever. Every downstream `auto_repair` block only
    # rewrites when its CURRENT trigger fires — nothing detects "this row
    # already has an [Auto-*] prefix that needs scrubbing."
    #
    # This sweep fires FIRST every run. Finds any jerry_read whose
    # long_read starts with an `[Auto-` audit tag, moves the tag into
    # the dedicated `audit_notes` column, and restores the clean
    # "Original take:" content as the user-visible long_read. Any row
    # touched here is safe — the audit trail is preserved in
    # audit_notes; the user just no longer sees the diagnostic prefix.
    #
    # Sport-agnostic sweep — applies to any sport's jerry_reads with the
    # stale-leak pattern. Idempotent (once scrubbed, prefix is gone).
    try:
        import re as _re_scrub
        leak_rows = requests.get(f'{SB}/rest/v1/jerry_reads',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'sport': f'eq.{sport}',
                    'long_read': 'ilike.[Auto-%',
                    'select': 'id,long_read,audit_notes,short_read'},
            timeout=15).json() or []
        for row in leak_rows:
            long_r = row.get('long_read') or ''
            # Extract original take (post-"Original take:") + audit tag prefix
            orig_idx = long_r.find('Original take:')
            audit_end = long_r.find(']')
            if audit_end <= 0: continue
            audit_tag = long_r[:audit_end + 1]
            clean_long = long_r[orig_idx + len('Original take:'):].strip() if orig_idx >= 0 else (row.get('short_read') or '')
            merged_audit_notes = (row.get('audit_notes') or '')
            if audit_tag not in merged_audit_notes:
                merged_audit_notes = (merged_audit_notes + '\n' + audit_tag).strip()
            payload = {
                'long_read': clean_long[:2000] if clean_long else (row.get('short_read') or '')[:2000],
                'audit_notes': merged_audit_notes[:1500],
            }
            pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{row["id"]}',
                                headers=H_WRITE, json=payload, timeout=10)
            if pr.status_code in (200, 204):
                repairs['AA_audit_leak_scrubbed'] += 1
    except Exception as e:
        print(f'  ⚠ AA audit-leak self-heal failed (non-fatal): {e}')

    # --- Z. Refit self-heal (2026-08-15) ---
    # Before any other repair or the coverage gate runs, ALWAYS re-apply
    # prop refits. This makes refit-coverage failures self-healing instead
    # of blocking the entire pipeline (previously caused 40-min pipelines
    # to hard-exit at Jerry pre-publish, forcing full re-run). Idempotent
    # since apply_prop_refit upserts on (game_id, prop_id).
    if sport == 'MLB':
        try:
            import subprocess
            here = os.path.dirname(os.path.abspath(__file__))
            r = subprocess.run(
                [sys.executable, os.path.join(here, 'apply_prop_refit.py')],
                capture_output=True, text=True, timeout=180, env=os.environ.copy())
            # Extract "N refit_conviction rows written" line if present
            for line in (r.stdout or '').splitlines():
                if 'refit_conviction rows written' in line:
                    try:
                        n_written = int(line.strip().split()[1])
                        repairs['Z_refit_reapplied'] = n_written
                    except (ValueError, IndexError):
                        repairs['Z_refit_reapplied'] = 1
                    break
        except Exception as e:
            print(f'  ⚠ refit self-heal failed: {e}')

    # --- A. Layer D re-scrub jerry_reads ---
    try:
        from validate_jerry_read import substitute_generic_pitcher_refs
    except ImportError:
        substitute_generic_pitcher_refs = None

    if substitute_generic_pitcher_refs:
        # Fetch game_context for name resolution
        # 2026-10-23: NFL was asking for home_qb/away_qb. Those columns do not
        # exist — nfl_game_context has home_qb_name / away_qb_name. Every NFL
        # run 400'd here, once per game_date, and the failure was invisible
        # because the rows just came back empty and name substitution silently
        # did nothing.
        #
        # NCAAF is dropped entirely: ncaaf_game_context has NO qb column of any
        # kind, so that entry could never have worked.
        sport_ctx = {'MLB': ('mlb_game_context', 'home_pitcher', 'away_pitcher'),
                     'NFL': ('nfl_game_context', 'home_qb_name', 'away_qb_name')}
        cfg = sport_ctx.get(sport)
        if cfg:
            ctx_table, home_key, away_key = cfg
            ctx_rows = requests.get(f'{SB}/rest/v1/{ctx_table}',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}',
                        'select': f'game_id,home_team,away_team,{home_key},{away_key}'},
                timeout=15).json()
            ctx_by_gid = {c['game_id']: c for c in (ctx_rows if isinstance(ctx_rows, list) else [])}

            # jerry_reads sweep
            reads = requests.get(f'{SB}/rest/v1/jerry_reads',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}',
                        'sport': f'eq.{sport}',
                        'select': 'id,game_id,short_read,long_read'},
                timeout=15).json()
            for r in (reads if isinstance(reads, list) else []):
                ctx = ctx_by_gid.get(r.get('game_id'))
                if not ctx: continue
                struct = {'home_team': ctx.get('home_team'),
                          'away_team': ctx.get('away_team'),
                          'home_pitcher': ctx.get(home_key),
                          'away_pitcher': ctx.get(away_key)}
                orig_short = r.get('short_read') or ''
                orig_long = r.get('long_read') or ''
                new_short = substitute_generic_pitcher_refs(orig_short, struct)
                new_long = substitute_generic_pitcher_refs(orig_long, struct)
                if new_short != orig_short or new_long != orig_long:
                    payload = {}
                    if new_short != orig_short: payload['short_read'] = new_short[:2000]
                    if new_long != orig_long: payload['long_read'] = new_long[:8000]
                    if payload:
                        pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                            headers=H_WRITE, json=payload, timeout=10)
                        if pr.status_code in (200, 204):
                            repairs['A_layer_d_jerry_reads'] += 1

            # prop_jerry_reads sweep (only if MLB — column has short_read only)
            if sport == 'MLB':
                pj_reads = requests.get(f'{SB}/rest/v1/prop_jerry_reads',
                    headers=H_READ,
                    params={'game_date': f'eq.{game_date}',
                            'select': 'id,game_id,short_read'},
                    timeout=15).json()
                for r in (pj_reads if isinstance(pj_reads, list) else []):
                    ctx = ctx_by_gid.get(r.get('game_id'))
                    if not ctx: continue
                    struct = {'home_team': ctx.get('home_team'),
                              'away_team': ctx.get('away_team'),
                              'home_pitcher': ctx.get(home_key),
                              'away_pitcher': ctx.get(away_key)}
                    orig = r.get('short_read') or ''
                    scrubbed = substitute_generic_pitcher_refs(orig, struct)
                    if scrubbed != orig:
                        pr = requests.patch(f'{SB}/rest/v1/prop_jerry_reads?id=eq.{r["id"]}',
                                            headers=H_WRITE,
                                            json={'short_read': scrubbed[:1500]}, timeout=10)
                        if pr.status_code in (200, 204):
                            repairs['A_layer_d_prop_jerry'] += 1

    # --- B. L5 trend contradict → force PASS (MLB only) ---
    if sport == 'MLB':
        try:
            from pitcher_trend_gate import check_trend
        except ImportError:
            check_trend = None
        if check_trend:
            pitcher_prop_types = {
                'ha_under': ('hits_allowed', 'under'), 'ha_over': ('hits_allowed', 'over'),
                'er_under': ('er', 'under'), 'er_over': ('er', 'over'),
                'ks_under': ('ks', 'under'), 'ks_over': ('ks', 'over'),
                'bb_under': ('bb', 'under'), 'bb_over': ('bb', 'over'),
                'outs_under': ('ip', 'under'), 'outs_over': ('ip', 'over'),
            }
            pj_back = requests.get(f'{SB}/rest/v1/prop_jerry_reads',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}',
                        'call_verdict': 'eq.BACK',
                        'conviction': 'gte.55',
                        'select': 'id,player_name,prop_type,direction,conviction,short_read'},
                timeout=15).json()
            for pj in (pj_back if isinstance(pj_back, list) else []):
                pt = pj.get('prop_type'); dir_ = pj.get('direction')
                if pt not in pitcher_prop_types: continue
                metric, expected_dir = pitcher_prop_types[pt]
                if dir_ != expected_dir: continue
                # 2026-08-18: retry check_trend once on transient MLB Stats API
                # failures. Previously the try/except silently swallowed the
                # error, leaving the pick as BACK — Gate 11 would then re-run
                # check_trend seconds later, get a successful response, and
                # fire TREND_CONTRADICTS critical. That's the 8/17 PM Bratt
                # HA_over pattern: auto-repair skipped due to transient API
                # error, audit caught it. Log + retry so this doesn't recur.
                tr = None
                for attempt in (1, 2):
                    try:
                        tr = check_trend(pj['player_name'], metric, expected_dir)
                        break
                    except Exception as _e:
                        if attempt == 2:
                            print(f'  ⚠ auto-repair check_trend failed '
                                  f'({pj["player_name"]} {metric} {expected_dir}): {_e}. '
                                  f'Gate 11 may re-fire.')
                if tr is None: continue
                if tr.get('contradicts_pick') and tr.get('severity') == 'critical':
                    note = (f'[Auto-trend-repair 2026-08-11 TREND_CONTRADICTS_CRITICAL: '
                            f'{tr["note"]} — forcing PASS. Original take: '
                            f'{(pj.get("short_read") or "")[:220]}]')
                    payload = {'call_verdict': 'PASS', 'conviction': 40,
                               'audit_notes': note[:1500]}  # 2026-08-13: audit_notes not short_read
                    pr = requests.patch(f'{SB}/rest/v1/prop_jerry_reads?id=eq.{pj["id"]}',
                                        headers=H_WRITE, json=payload, timeout=10)
                    if pr.status_code in (200, 204):
                        repairs['B_trend_forced_pass'] += 1

    # --- C + D. Refit-drift correction using PROPS-TABLE refit (source of truth) ---
    # 2026-08-12 (v2): prop_jerry_reads.refit_conviction is stamped once at
    # synthesis time and never re-refit — it goes stale within the same day
    # if apply_prop_refit is re-run. Props table is the source of truth. My
    # earlier v1 read refit from JR and made wrong decisions (converted a
    # legitimate BACK to FADE because JR had stale refit=0 while props had
    # refit=100). Now we cross-join to props table.
    #
    # Two classes handled together (single props fetch):
    #   C. BACK verdict + props.refit <= 30 → force FADE (trap zone)
    #   D. FADE verdict + props.refit >= 80 → force BACK LEAN cap (Jerry misfire)
    if sport == 'MLB':
        repairs['C_trap_forced_fade'] = 0
        repairs['D_flip_fade_to_back'] = 0
        # All BACK or FADE JR rows for the day
        pj_all = requests.get(f'{SB}/rest/v1/prop_jerry_reads',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'call_verdict': 'in.(BACK,FADE)',
                    'select': 'id,player_name,prop_type,prop_line,direction,'
                              'call_verdict,conviction,short_read'},
            timeout=15).json()
        # All refit-populated props for the day
        props_all = requests.get(f'{SB}/rest/v1/mlb_pipeline_props',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'refit_conviction': 'not.is.null',
                    'select': 'player_name,prop_type,prop_line,direction,refit_conviction'},
            timeout=15).json()
        # Build lookup with (player, prop_type, prop_line, direction) key
        prop_lookup = {(p['player_name'], p['prop_type'], p['prop_line'], p['direction']): p
                       for p in (props_all if isinstance(props_all, list) else [])}

        def _find_fresh_refit(pj):
            """Exact key match, fall back to nearest-line on (player, prop_type, direction)."""
            key = (pj['player_name'], pj['prop_type'], pj['prop_line'], pj['direction'])
            p = prop_lookup.get(key)
            if p: return p.get('refit_conviction')
            # Fallback: nearest line on same (player, prop_type, direction)
            candidates = [pp for pp in (props_all if isinstance(props_all, list) else [])
                          if pp.get('player_name') == pj['player_name']
                          and pp.get('prop_type') == pj['prop_type']
                          and pp.get('direction') == pj['direction']]
            if not candidates: return None
            try:
                jr_line = float(pj['prop_line']) if pj.get('prop_line') is not None else None
                if jr_line is not None:
                    candidates.sort(key=lambda p:
                        abs(float(p['prop_line']) - jr_line) if p.get('prop_line') is not None else 999)
            except (TypeError, ValueError): pass
            return candidates[0].get('refit_conviction')

        for pj in (pj_all if isinstance(pj_all, list) else []):
            verdict = (pj.get('call_verdict') or '').upper()
            fresh_refit = _find_fresh_refit(pj)
            if fresh_refit is None: continue
            # Class C: BACK on trap zone (refit <= 30) → FADE
            if verdict == 'BACK' and fresh_refit <= 30:
                note = (f'[Auto-trap-repair 2026-08-12 REFIT_TRAP_FORCE_FADE: '
                        f'fresh_refit={fresh_refit} in trap zone (<= 30) '
                        f'but BACK verdict slipped past override. Forcing '
                        f'FADE. Original take: {(pj.get("short_read") or "")[:200]}]')
                payload = {'call_verdict': 'FADE', 'conviction': 55,
                           'audit_notes': note[:1500]}  # 2026-08-13: audit_notes not short_read
                pr = requests.patch(f'{SB}/rest/v1/prop_jerry_reads?id=eq.{pj["id"]}',
                                    headers=H_WRITE, json=payload, timeout=10)
                if pr.status_code in (200, 204):
                    repairs['C_trap_forced_fade'] += 1
            # Class D: FADE on strong refit (>= 80) → BACK LEAN cap
            elif verdict == 'FADE' and fresh_refit >= 80:
                note = (f'[Auto-flip-repair 2026-08-12 REFIT_FLIP_TO_BACK: '
                        f'fresh_refit={fresh_refit} says LOAD but Jerry FADEd '
                        f'— override missed. Flipping FADE→BACK at LEAN cap. '
                        f'Original take: {(pj.get("short_read") or "")[:200]}]')
                payload = {'call_verdict': 'BACK', 'conviction': 55,
                           'audit_notes': note[:1500]}  # 2026-08-13: audit_notes not short_read
                pr = requests.patch(f'{SB}/rest/v1/prop_jerry_reads?id=eq.{pj["id"]}',
                                    headers=H_WRITE, json=payload, timeout=10)
                if pr.status_code in (200, 204):
                    repairs['D_flip_fade_to_back'] += 1

    # --- E. Fabricated-stat scrub (2026-08-12) ---
    # Jerry occasionally invents historical percentages ("62% in similar
    # spots", "39 games, +4 delta") that don't come from our data. These
    # look authoritative but are pure LLM hallucination. Strip the offending
    # sentence to protect users from fabricated stats.
    if sport == 'MLB':
        import re as _re
        repairs['E_stripped_fabricated_stats'] = 0
        FAB_PATTERNS = [
            _re.compile(r'[^.]*\d{1,2}%[^.]*(?:in similar|historically|in these spots|of similar|similar spots|hit\s+(?:under|over)\s+at\s+a?)[^.]*\.',
                        _re.IGNORECASE),
            _re.compile(r'[^.]*\(\d+\s*games?[^)]*(?:win|loss|delta|hit)[^)]*\)[^.]*\.',
                        _re.IGNORECASE),
        ]
        reads = requests.get(f'{SB}/rest/v1/jerry_reads',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'sport': f'eq.{sport}',
                    'select': 'id,short_read,long_read'},
            timeout=15).json()
        for r in (reads if isinstance(reads, list) else []):
            orig_s = r.get('short_read') or ''
            orig_l = r.get('long_read') or ''
            new_s, new_l = orig_s, orig_l
            for pat in FAB_PATTERNS:
                new_s = pat.sub('', new_s)
                new_l = pat.sub('', new_l)
            new_s = _re.sub(r'  +', ' ', new_s).strip()
            new_l = _re.sub(r'  +', ' ', new_l).strip()
            if new_s != orig_s or new_l != orig_l:
                payload = {}
                if new_s != orig_s: payload['short_read'] = new_s[:2000]
                if new_l != orig_l: payload['long_read'] = new_l[:8000]
                pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                    headers=H_WRITE, json=payload, timeout=10)
                if pr.status_code in (200, 204):
                    repairs['E_stripped_fabricated_stats'] += 1

    # --- F. CONTRADICTS_SIM verdict flip (2026-08-12) ---
    # Jerry sometimes picks UNDER when simulator projects total ABOVE line
    # (or OVER when below) — directional inconsistency. Prose reasoning
    # doesn't match the pick. Fix: flip verdict to align with simulator,
    # cap conviction at 50 (mark as coin-flip, defer to POTD threshold).
    #
    # 2026-09-05 ROOT FIX: prior version wrote "sitting this out" as the
    # user-facing short_read even when primary_play had a valid non-total
    # pick (LR-overridden ML/RL). Users then saw contradictory UI:
    # primary_play card = "Cubs ML PRIME" + write-up = "sitting this out."
    # New: pull primary_play too. If it exists as a non-total pick with
    # tier PRIME/STRONG, REALIGN jerry_read to primary_play rather than
    # force PASS. Only force PASS when primary_play is also a total or
    # unset. Prevents the drift between the two systems.
    if sport == 'MLB':
        repairs['F_contradicts_sim_flip'] = 0
        repairs['F_realigned_to_primary_play'] = 0
        # Pull game reads + ctx to check sim vs pick
        reads = requests.get(f'{SB}/rest/v1/jerry_reads',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'sport': f'eq.{sport}',
                    'call_market': 'eq.total',
                    'select': 'id,game_id,call_side,call_line,conviction,short_read'},
            timeout=15).json()
        # 2026-09-07: expanded SELECT so the realigner block below can cite
        # market + lens numbers when it composes the replacement prose.
        ctx_rows = requests.get(f'{SB}/rest/v1/mlb_game_context',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'select': 'game_id,home_team,away_team,jerry_pred_total,projected_total,'
                              'close_spread,close_total,home_ml_close,away_ml_close,'
                              'panel_implied_total,signal_confluence_net,primary_play'},
            timeout=15).json()
        sim_by_gid = {c['game_id']: (c.get('jerry_pred_total') or c.get('projected_total'))
                       for c in (ctx_rows if isinstance(ctx_rows, list) else [])}
        pp_by_gid = {c['game_id']: (c.get('primary_play') or {})
                      for c in (ctx_rows if isinstance(ctx_rows, list) else [])}
        ctx_by_gid = {c['game_id']: c
                       for c in (ctx_rows if isinstance(ctx_rows, list) else [])}
        for r in (reads if isinstance(reads, list) else []):
            side = (r.get('call_side') or '').upper()
            line = r.get('call_line')
            sim = sim_by_gid.get(r.get('game_id'))
            if not sim or line is None: continue
            try:
                l = float(line); s = float(sim)
            except (TypeError, ValueError): continue
            # 2026-09-10 THRESHOLD RAISE + PROSE PRESERVATION.
            # Prior: gap >= 0.5 runs triggered a full prose rewrite. Result
            # 9/10: all 5 MLB games hit the flip, entire card read "we can't
            # defend either side" cardboard prose. 0.5 runs is well within
            # sim noise on a 4-8 run scale — model output naturally deviates
            # from published lines that much every day.
            # New rule:
            #   gap 0.5-1.4  → soft caution (keep prose, no side change)
            #   gap 1.5-2.9  → downgrade conviction, keep prose, add caution tag
            #   gap ≥ 3.0    → realign / force PASS as before (real disagreement)
            gap = s - l
            abs_gap = abs(gap)
            if abs_gap < 1.5:
                continue  # noise band — leave the read alone
            severity = 'downgrade' if abs_gap < 3.0 else 'flip'
            contradicts = False
            new_side = None
            if side == 'UNDER' and s > l + 1.5:
                contradicts = True; new_side = 'OVER'
            elif side == 'OVER' and s < l - 1.5:
                contradicts = True; new_side = 'UNDER'
            if not contradicts: continue
            # For soft-severity (1.5-2.9), do NOT overwrite prose — cap
            # conviction + add a caution note to audit_notes. The user's
            # original analytical read stays visible.
            if severity == 'downgrade':
                _cap = 55
                _orig_conv = int(r.get('conviction') or 0)
                if _orig_conv <= _cap:
                    continue  # already low; leave alone
                _audit = (f'[Auto-sim-caution SOFT: pick {side} {l} vs sim {s:.1f} '
                          f'(gap {gap:+.1f}). Conviction capped {_orig_conv}→{_cap}. '
                          f'Prose preserved.')
                pr = requests.patch(
                    f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                    headers=H_WRITE,
                    json={'conviction': _cap, 'audit_notes': _audit[:1500]},
                    timeout=10)
                if pr.status_code in (200, 204):
                    repairs.setdefault('F_soft_conviction_cap', 0)
                    repairs['F_soft_conviction_cap'] += 1
                continue
            # 2026-08-12: force to 'pass' market (skip game) rather than flip
            # side. Flipping caused downstream sharp-fade discipline violations
            # (e.g. KC/LAD UNDER→OVER triggered sharp-fade critical). If Jerry's
            # own prose contradicts its pick, the safest move is to skip — not
            # to trust the opposite side which may have its own issues.
            #
            # 2026-08-20: user-facing short_read must NOT expose raw
            # diagnostic text ("Auto-sim-repair 2026-08-12 CONTRADICTS_SIM"
            # etc.). Prior version dumped the internal audit note into the
            # user-visible short_read field which read as broken system
            # output. Now: write a clean take that explains the pass in
            # user terms, and stash the diagnostic in long_read for
            # internal audit only.
            gap = s - l
            # 2026-09-05: check primary_play FIRST. If a valid non-total
            # pick exists (LR override or ensemble PRIME/STRONG), realign
            # jerry_read to that pick instead of writing "sitting this out."
            pp = pp_by_gid.get(r.get('game_id')) or {}
            pp_type = (pp.get('type') or '').lower()
            pp_tier = pp.get('tier') or ''
            pp_label = pp.get('label') or ''
            pp_sub = pp.get('sub') or ''
            # 2026-09-10 widened realigner: any valid non-total primary_play
            # is preferable to a PASS + templated prose. Prior gate required
            # PRIME/STRONG which meant COVERAGE/LEAN plays fell through to
            # the "sit this out" cardboard even though they had legit ctx-
            # driven picks. Include LEAN and COVERAGE — the tier cap already
            # limits how loud the pick reads on the card.
            if pp_type in ('ml', 'rl') and pp_tier in ('PRIME', 'STRONG', 'LEAN', 'COVERAGE') and pp_label:
                # Realign — the primary_play is the real published pick.
                # 2026-09-07: prior realigner wrote a 195-char stub with an
                # internal audit parenthetical ("Prior totals-market read was
                # contradicted by simulator — realigned to primary_play's
                # active pick.") that leaked into user-visible prose. User
                # spot-checked Cardinals 9/7 read as "pretty short" — that
                # was this stub. Fix: expand into a full analytical write-up
                # using pp_sub + game/model numbers, drop the internal note.
                pp_side = pp.get('side') or ''
                pp_conv = pp.get('conviction') or 60
                # Pull ctx numbers for a fleshed-out read
                _ctx = ctx_by_gid.get(r.get('game_id')) or {}
                _mkt_bits = []
                if _ctx.get('close_spread') is not None:
                    _mkt_bits.append(f"spread {_ctx['close_spread']:+g}")
                if _ctx.get('close_total') is not None:
                    _mkt_bits.append(f"total {_ctx['close_total']:.1f}")
                _hml = _ctx.get('home_ml_close') or _ctx.get('close_home_ml')
                _aml = _ctx.get('away_ml_close') or _ctx.get('close_away_ml')
                if _hml is not None and _aml is not None:
                    _mkt_bits.append(f"ML {_aml:+d}/{_hml:+d}")
                _mkt_str = ' · '.join(_mkt_bits) if _mkt_bits else ''
                _lens_bits = []
                if _ctx.get('projected_total') is not None:
                    _lens_bits.append(f"projected total {float(_ctx['projected_total']):.1f}")
                if _ctx.get('panel_implied_total') is not None:
                    _lens_bits.append(f"panel total {float(_ctx['panel_implied_total']):.1f}")
                if _ctx.get('signal_confluence_net') is not None:
                    _lens_bits.append(f"confluence net {_ctx['signal_confluence_net']:+d}")
                _lens_str = ' · '.join(_lens_bits)
                new_short = pp_sub if pp_sub else f'Model backs {pp_label} — {pp_conv}% confidence'
                new_long_lines = [
                    f'The published call is {pp_label} — {pp_tier} tier at {pp_conv}% conviction. '
                    f'{pp_sub}',
                ]
                if _mkt_str:
                    new_long_lines.append(f'Market: {_mkt_str}.')
                if _lens_str:
                    new_long_lines.append(
                        f'Model lens: {_lens_str}. The primary play weighs these signals against the market to lock in the surfaced side.'
                    )
                if pp_side in ('HOME', 'AWAY'):
                    _who = _ctx.get('home_team') if pp_side == 'HOME' else _ctx.get('away_team')
                    if _who:
                        new_long_lines.append(f'Direction: {_who}. That is where the model has the edge — size to tier.')
                new_long = '\n\n'.join(new_long_lines)
                payload = {
                    'call_market': pp_type,
                    'call_side': pp_side,
                    'call_text': pp_label,
                    'call_line': None,
                    'conviction': pp_conv,
                    'short_read': new_short[:2000],
                    'long_read': new_long[:2000],
                }
                pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                    headers=H_WRITE, json=payload, timeout=10)
                if pr.status_code in (200, 204):
                    repairs['F_realigned_to_primary_play'] += 1
                continue

            # 2026-09-10 PROSE PRESERVATION.
            # Prior "PASS" path REPLACED user-visible short_read + long_read
            # with cardboard "sitting this out / we can't defend either side"
            # template that killed trust the moment a user opened the app.
            # New rule: never destroy the LLM's original prose. Cap conviction,
            # append a small caution tag to short_read so the user sees the
            # signal, stash the full audit note in audit_notes only.
            # This path only fires now for genuine large disagreements
            # (gap ≥ 3.0 runs — SOFT band caught earlier) so it's rare.
            _orig_short = (r.get('short_read') or '').strip()
            _caution_tag = f' · Model neutral (sim {s:.1f} vs line {l})'
            # Avoid double-appending on re-runs
            if _caution_tag.strip() not in _orig_short:
                new_short = (_orig_short + _caution_tag)[:2000]
            else:
                new_short = _orig_short[:2000]
            audit_note = (
                f'[Auto-sim-caution HARD: pick {side} {l} vs sim {s:.1f} '
                f'(gap {gap:+.1f}). Prose preserved, conviction capped to 45, '
                f'call_market unchanged. LLM read stays visible to users; '
                f'audit trail lives here.]'
            )
            payload = {'conviction': 45,
                       'short_read': new_short,
                       'audit_notes': audit_note[:1500]}
            pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                headers=H_WRITE, json=payload, timeout=10)
            if pr.status_code in (200, 204):
                repairs['F_contradicts_sim_flip'] += 1

    # --- G. NULL call_text on prop jerry_reads (2026-08-12) ---
    # Prop reads with call_text=NULL cause the app to fall back to "Pass"
    # badge display. Recompose call_text from short_read prose + side + line.
    # If we can't reconstruct a clean label, force PASS at conv 40.
    if sport == 'MLB':
        repairs['G_null_call_text_fixed'] = 0
        import re as _re2
        null_text_reads = requests.get(f'{SB}/rest/v1/jerry_reads',
            headers=H_READ,
            params={'game_date': f'eq.{game_date}',
                    'sport': f'eq.{sport}',
                    'call_market': 'eq.prop',
                    'call_text': 'is.null',
                    'select': 'id,call_side,call_line,call_text,short_read,conviction'},
            timeout=15).json()
        for r in (null_text_reads if isinstance(null_text_reads, list) else []):
            side = r.get('call_side') or ''
            line = r.get('call_line')
            prose = r.get('short_read') or ''
            # Try to extract player name from prose (first "Firstname Lastname" match)
            m = _re2.match(r'\s*([A-Z][a-z]+(?:\s+[A-Z][a-zé]+)+)', prose)
            player_name = m.group(1) if m else None
            # Try to extract prop type from prose keywords
            pt_match = _re2.search(
                r'\b(strikeout|K|BB|walk|hits allowed|earned run|ER|outs|IP|hit)s?\b',
                prose, _re2.IGNORECASE)
            prop_kw = pt_match.group(1).lower() if pt_match else None
            prop_label = {
                'strikeout': 'Ks', 'k': 'Ks',
                'bb': 'BB', 'walk': 'BB',
                'hits allowed': 'Hits Allowed',
                'earned run': 'ER', 'er': 'ER',
                'outs': 'Outs', 'ip': 'Outs',
                'hit': 'Hits',
            }.get(prop_kw, 'prop')
            if player_name and line is not None and side:
                new_text = f'{player_name} {side.title()} {line} {prop_label}'
                payload = {'call_text': new_text[:200]}
                pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                    headers=H_WRITE, json=payload, timeout=10)
                if pr.status_code in (200, 204):
                    repairs['G_null_call_text_fixed'] += 1
            else:
                # Can't reconstruct — force PASS to avoid app "Pass" badge on prop
                note = (f'[Auto-null-text-repair 2026-08-12 NULL_CALL_TEXT: '
                        f'prop read had NULL call_text and prose parse failed. '
                        f'Forcing pass market. Original short_read: {prose[:200]}]')
                payload = {'call_market': 'pass', 'conviction': 40,
                           'audit_notes': note[:1500]}  # 2026-08-13: audit_notes not short_read
                pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                    headers=H_WRITE, json=payload, timeout=10)
                if pr.status_code in (200, 204):
                    repairs['G_null_call_text_fixed'] += 1

    # --- H. Sharp scenario matrix override (2026-08-12) ---
    # Auto-adjust game-level ML/TOTAL picks when sharp_scenario_matrix
    # dominant-side vote contradicts Jerry's pick with net_score>=3.
    # Requires the sharp_scenario_game_matches table to be populated
    # (via compute_sharp_scenario_matrix.py). Non-fatal if table missing.
    if sport == 'MLB':
        repairs['H_scenario_matrix_flip'] = 0
        repairs['H_scenario_matrix_confirm'] = 0
        try:
            from sharp_scenario_lookup import matches_for_game, summary_for_market
            game_reads = requests.get(f'{SB}/rest/v1/jerry_reads',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}',
                        'sport': f'eq.{sport}',
                        'call_market': 'in.(ml,total)',
                        'select': 'id,game_id,call_market,call_side,conviction,short_read'},
                timeout=15).json()
            for r in (game_reads if isinstance(game_reads, list) else []):
                market = r.get('call_market'); side = (r.get('call_side') or '').upper()
                if market not in ('ml', 'total'): continue
                matches = matches_for_game(r.get('game_id'), game_date)
                if not matches: continue
                summary = summary_for_market(matches, market)
                dominant = summary.get('dominant_side')
                # Strong scenario disagreement (net_score >= 3 opposite Jerry's pick)
                if dominant and dominant != side and abs(summary['net_score']) >= 3:
                    # 2026-08-20: user-facing short_read no longer exposes
                    # raw audit diagnostic. Clean take goes to short_read,
                    # diagnostic goes to long_read for internal audit.
                    dom_readable = 'the other side' if dominant != side else 'this side'
                    if market == 'ml':
                        side_readable = 'home' if side == 'HOME' else 'away'
                        opp_readable = 'away' if side == 'HOME' else 'home'
                    else:  # total
                        side_readable = side.lower()
                        opp_readable = 'under' if side == 'OVER' else 'over'
                    # 2026-09-07: audit_note routed to audit_notes column;
                    # user-visible long_read is a real explanatory paragraph
                    # instead of raw [Auto-scenario-repair ...] diagnostics.
                    user_short = (
                        f"Our historical scenario matches lean {opp_readable} "
                        f"here — the take was on {side_readable} but the "
                        f"pattern data disagrees strongly. Skipping rather "
                        f"than force a pick against our own base."
                    )
                    _mkt_readable = 'moneyline' if market == 'ml' else 'total'
                    user_long = (
                        f"The published {_mkt_readable} pick was {side_readable.upper()}, "
                        f"but scanning historical matches — games with similar "
                        f"line + total + team profiles — the base rate leans "
                        f"{opp_readable.upper()} by a {abs(summary['net_score'])}-vote margin "
                        f"({summary['home_or_over_votes']} matches lean HOME/OVER vs "
                        f"{summary['away_or_under_votes']} lean AWAY/UNDER).\n\n"
                        f"When the pick fights our own historical pattern this "
                        f"hard, the process says pass — take the discipline hit "
                        f"rather than the potential loss on a spot where we "
                        f"disagree with our own base rate."
                    )
                    audit_note = (
                        f'[Auto-scenario-repair SCENARIO_MATRIX_OVERRIDE: '
                        f'{market.upper()} pick {side} but historical matches '
                        f'lean {dominant} by net {summary["net_score"]:+d} '
                        f'({summary["home_or_over_votes"]} HOME/OVER vs '
                        f'{summary["away_or_under_votes"]} AWAY/UNDER).] '
                        f'Original take: ' + (r.get('short_read') or '')[:400]
                    )
                    # 2026-09-15 BUG FIX: prior payload flipped call_market
                    # → 'pass' + conviction → 40 + prose, but LEFT
                    # call_side / call_line / call_text untouched. Result:
                    # row ends up with call_market='pass' alongside
                    # call_text='Under 9.0' + call_side='UNDER'. App badge
                    # renders from call_text (STRONG UNDER color) while
                    # short_read says "we're passing" → user-visible
                    # contradiction. Andy hit this on WSOX @ CLE 9/15.
                    # Full null-out so no downstream renderer paints the
                    # play as live.
                    payload = {'call_market': 'pass', 'conviction': 40,
                               'call_side': None,
                               'call_line': None,
                               'call_text': None,
                               'call_odds_est': None,
                               'short_read': user_short[:2000],
                               'long_read': user_long[:2000],
                               'audit_notes': audit_note[:1500]}
                    pr = requests.patch(f'{SB}/rest/v1/jerry_reads?id=eq.{r["id"]}',
                                        headers=H_WRITE, json=payload, timeout=10)
                    if pr.status_code in (200, 204):
                        repairs['H_scenario_matrix_flip'] += 1
        except ImportError: pass  # lookup helper not installed yet
        except Exception as e: print(f'  H scenario matrix pass failed (non-fatal): {e}')

    repairs['total_repairs'] = sum(v for k, v in repairs.items() if k != 'total_repairs')
    return repairs


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--date')
    p.add_argument('--sport', default='MLB', help='MLB / UFC / NFL / NCAAF')
    p.add_argument('--warn-only', action='store_true',
                   help='Never exit 1 — log only. Use for dev / manual audits.')
    p.add_argument('--repair', action='store_true',
                   help='Auto-repair known critical classes (Layer D scrub + '
                        'trend-contradict PASS) BEFORE the fail check. Cron '
                        'should always pass this so pipeline is self-healing.')
    args = p.parse_args()
    gd = args.date or _et_today()
    print(f'=== jerry_pre_publish_audit · {args.sport} · {gd} ===')

    # 2026-08-11: --repair mode auto-fixes every known critical class before
    # the fail check runs. Cron passes --repair so pipeline is self-healing.
    # Pattern classes covered:
    #   * Layer D scrub on all game reads + prop jerry reads
    #   * L5 trend-contradict → force PASS on BACK pitcher props (critical only)
    if args.repair:
        repairs = auto_repair(args.sport, gd)
        if repairs['total_repairs'] > 0:
            print(f'  🔧 auto-repair applied: {repairs}')
        else:
            print(f'  🔧 auto-repair: no fixes needed')
        # 2026-08-12: log each repair class to pipeline_health_events for
        # dashboard trend tracking. Launch-readiness criterion: 2 weeks
        # green (no critical + declining repair-fire count).
        for rule_name, fire_count in repairs.items():
            if rule_name == 'total_repairs' or fire_count == 0: continue
            _log_health_event(gd, 'auto_repair', rule=rule_name,
                              severity='info', count=fire_count,
                              sport=args.sport)

    report = audit(args.sport, gd)

    # 2026-08-10: also run refit-focused gates on Prop Jerry (MLB only for now
    # since refit v2 is MLB-only until we ship refit for NFL props).
    if args.sport == 'MLB':
        refit_report = audit_prop_jerry_refit(gd)
        report['critical'].extend(refit_report['critical'])
        report['warnings'].extend(refit_report['warnings'])
        report['totals']['critical'] = len(report['critical'])
        report['totals']['warnings'] = len(report['warnings'])

    # 2026-08-17: engine breakdown — catches silent regression where
    # recompute_primary_play falls back to legacy or drops the _engine tag.
    eb = audit_engine_breakdown(args.sport, gd)
    report['critical'].extend(eb['critical'])
    report['warnings'].extend(eb['warnings'])
    report['totals']['critical'] = len(report['critical'])
    report['totals']['warnings'] = len(report['warnings'])

    t = report['totals']
    print(f'  scanned {t["reads"]} reads · {t["critical"]} critical · {t["warnings"]} warnings')
    if report['warnings']:
        print('\n  WARNINGS (non-blocking):')
        for w in report['warnings']:
            print(f'    - {w}')
    if report['critical']:
        print('\n  CRITICAL (block publication):')
        for c in report['critical']:
            print(f'    - {c}')
        # 2026-08-12: log critical count to health dashboard. Sustained
        # nonzero critical count = pipeline not launch-ready.
        _log_health_event(gd, 'critical_block', severity='critical',
                          count=len(report['critical']),
                          context={'sample': report['critical'][:3]},
                          sport=args.sport)
        if not args.warn_only:
            print('\n  Exiting 1 — sweat card build should NOT proceed with these '
                  'reads in the DB. Fix or wait for next Jerry regen.')
            sys.exit(1)
    else:
        print('  ok — no critical issues')
        # Log clean run so dashboard shows the "green day" streak
        _log_health_event(gd, 'clean_run', severity='info', count=1,
                          sport=args.sport)


if __name__ == '__main__':
    main()
