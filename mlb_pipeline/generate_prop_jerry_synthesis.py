"""Prop Jerry synthesis (2026-07-31 · sport-universal).

Runs AFTER apply_prop_refit.py in the cron chain. For each unresolved
prop today (across all sports whose *_pipeline_props tables exist),
calls Claude with the sport-agnostic prop_jerry_synthesis/ALL prompt
and writes 40-60w take + BACK/FADE/PASS + conviction to prop_jerry_reads.

Sport registry:
    MLB → mlb_pipeline_props
Adding NBA/NFL/UFC = one line in PROPS_TABLE map + confirming the
prop-pipeline table schema matches (player_name, prop_type, direction,
signals, refit_conviction, book_over_odds, book_under_odds).

Usage:
    python generate_prop_jerry_synthesis.py [--force] [--date YYYY-MM-DD]
    python generate_prop_jerry_synthesis.py --sport MLB --limit 3
"""
import argparse, json, os, re, sys
from pathlib import Path
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

load_dotenv()
SUPABASE_URL = os.environ.get('SUPABASE_URL')
SUPABASE_KEY = os.environ.get('SUPABASE_KEY')
ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY')

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

H_READ = {'apikey': SUPABASE_KEY, 'Authorization': f'Bearer {SUPABASE_KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

MODEL = 'claude-haiku-4-5-20251001'
PROMPT_VERSION = 'prop_synthesis_v1'

# Sport → table. Add sports as their prop pipelines ship.
#
# ══ 2026-11-02 · NBA AND NHL SCORED 96,237 PROPS AND THREW THEM ALL AWAY ══
# ANDY: "What are we doing to fix nba and nhl prop we have been doing this
# song and dance for over a week and still 0 today everyday for nba and nhl
# props."
#
# The answer was these two commented-out lines. NBA sat commented out and
# NHL was never added, so this synthesizer never looked at either table --
# and no workflow invoked it for them, only mlb_pipeline and nfl_pipeline:
#
#     sport   source props   prop_jerry_reads
#     MLB           38,695             11,487
#     NFL            5,150              4,844
#     NBA           18,318                  0
#     NHL           77,919                  0
#
# Nothing was broken. The sports were never switched on. Both pipelines
# score props nightly and the output had no consumer.
#
# ══ THE TRAP THIS CREATES, AND WHY ENABLING IT IS STILL RIGHT ══
# prop_cell_allowlist gates non-MLB publishing to cells with a measured
# record: NFL has 5 cells, NBA 2 (ast_under/LEAN, pra_under/LEAN), NHL 0.
# NHL has 0 because NHL props have never been graded -- and they have never
# been graded because they never became reads. Circular, and the only way
# out is to start writing reads so a graded record can accumulate.
#
# So enabling these does NOT put NHL props on a card tomorrow. The cell gate
# still demotes an unmeasured cell to PASS, exactly as designed
# (feedback_unmeasured_signal_must_not_outweigh_measured). What it does is
# start the shadow record that lets the gate open later on evidence instead
# of on a hunch -- the same mechanism as NCAAB_ML_TIER_CAP.
#
# UFC stays commented out: no ufc_pipeline_props table exists, so naming it
# would 404 the read rather than skip it.
PROPS_TABLE = {
    'MLB': 'mlb_pipeline_props',
    'NFL': 'nfl_pipeline_props',      # enabled 2026-08-03 for Week 1 launch
    'NBA': 'nba_pipeline_props',      # enabled 2026-11-02 (18,318 props waiting)
    'NHL': 'nhl_pipeline_props',      # enabled 2026-11-02 (77,919 props waiting)
    # 'UFC': 'ufc_pipeline_props',    # table does not exist yet
}


def today_et() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).strftime('%Y-%m-%d')


def _clamp_conviction(v):
    """Coerce to the int 0-100 the column's CHECK constraint allows.

    Returns None rather than a guess when the value is missing or unparseable —
    generator_conviction exists to be trustworthy, so a wrong number in it is
    worse than an honest gap. Out-of-range values are clamped rather than
    dropped so the row still inserts (a rejected insert would lose the read).
    """
    if v is None:
        return None
    try:
        return max(0, min(100, int(round(float(v)))))
    except (TypeError, ValueError):
        return None


def _implied_prob(odds):
    if odds is None: return None
    try: o = int(odds)
    except: return None
    return 100.0 / (o + 100) if o >= 0 else -o / (-o + 100.0)


def load_prompt() -> str | None:
    r = requests.get(f'{SUPABASE_URL}/rest/v1/prompt_templates',
                     headers=H_READ,
                     params={'name': 'eq.prop_jerry_synthesis', 'sport': 'eq.ALL',
                             'is_active': 'eq.true', 'select': 'template'},
                     timeout=15)
    rows = r.json() if r.status_code == 200 else []
    return rows[0]['template'] if rows else None


def _fetch_playbook_decision(sport: str, prop: dict) -> dict | None:
    """2026-08-17: fetch the prop playbook's shadow decision for this prop.
    Returned dict has playbook_tier / playbook_side / playbook_score /
    playbook_sources (signal contribution list).

    Playbook is shadow-mode — reading its decision here just gives Jerry
    additional structured reasoning to ground prose on, without changing
    the pick outcome (legacy tier still authoritative in Jerry's verdict)."""
    try:
        r = requests.get(f'{SUPABASE_URL}/rest/v1/prop_playbook_decisions',
                         headers=H_READ,
                         params={'sport': f'eq.{sport}',
                                 'player_name': f'eq.{prop.get("player_name", "")}',
                                 'prop_type': f'eq.{prop.get("prop_type", "")}',
                                 'direction': f'eq.{prop.get("direction", "")}',
                                 'game_date': f'eq.{prop.get("game_date", "")}',
                                 'select': 'playbook_tier,playbook_side,playbook_score,playbook_conviction,playbook_sources',
                                 'order': 'scored_at.desc',
                                 'limit': '1'},
                         timeout=5)
        rows = r.json() if r.status_code == 200 else []
        return rows[0] if rows else None
    except Exception:
        return None


def _format_playbook_prose(pb: dict | None) -> str:
    """Convert playbook decision + signal contributions into a compact
    Jerry-readable brief. Only surface signals with real contribution."""
    if not pb or not pb.get('playbook_sources'):
        return ''
    sources = pb.get('playbook_sources') or []
    real = [s for s in sources if s.get('contribution', 0) > 0]
    if not real:
        return ''
    lines = [
        f'\n\n=== PLAYBOOK CROSS-CHECK (structured signals — shadow mode) ===',
        f'Playbook tier: {pb.get("playbook_tier", "?")} · side: {pb.get("playbook_side", "?")} · '
        f'aggregate score: {pb.get("playbook_score", 0):.2f}',
        f'Fired signals contributing to this side:',
    ]
    for s in real[:6]:
        lines.append(f'  · {s.get("signal_key", "?"):<32}  contrib={s.get("contribution", 0):+.2f}  → {s.get("prose", "")[:120]}')
    lines.append(
        'Use these plug-in signals as concrete evidence to ANCHOR your prose. '
        'They ARE data-backed reasons (not guesses). Cite the top 2-3 in your writeup. '
        'DO NOT invent stats not present in these signals or in the legacy signals below.'
    )
    return '\n'.join(lines)


def render_prompt(template: str, prop: dict, sport: str,
                  bucket_roi: dict | None = None) -> str:
    odds = prop.get('book_over_odds') if prop.get('direction') == 'over' else prop.get('book_under_odds')
    implied = _implied_prob(odds)
    sigs = prop.get('signals') or {}
    sig_lines = '\n'.join(f'  - {k}: {v}' for k, v in sigs.items() if not k.startswith('_'))[:2000]

    # 2026-08-17: Fetch playbook decision + signals to ground Jerry prose
    # in structured plug-in reasoning. Shadow-mode — doesn't change verdict.
    playbook_decision = _fetch_playbook_decision(sport, prop)
    playbook_prose = _format_playbook_prose(playbook_decision)

    # CALIBRATION SIGNAL SURFACE (2026-08-05). apply_calibration stores its
    # fade/flip reason under signals['_calibration_fade']. The underscore
    # normally hides it from Jerry (implementation detail), but when a fade
    # fired we MUST tell Jerry — otherwise he may write PASS prose while
    # the mechanical layer forces STRONG conviction, producing a card
    # with inconsistent tier vs narrative. Surface it as an explicit
    # instruction so Jerry's prose aligns with the calibrated call.
    cal_fade = sigs.get('_calibration_fade')
    calibration_directive = ''
    if cal_fade:
        calibration_directive = (
            f'\n\n=== CALIBRATION OVERRIDE (must honor) ===\n'
            f'A historical trap pattern fired for this prop: {cal_fade}\n'
            f'This means the ORIGINAL side is a known losing bucket at this juice band. '
            f'The prop has already been FLIPPED to the winning side ({prop.get("direction")}) '
            f'at the tier/conviction shown. Your job: write BACK prose for THIS side, '
            f'explaining WHY the market has priced the fade in (juice-band trap, form drift '
            f'already digested, etc.). Do NOT return PASS or FADE for this prop — '
            f'the mechanical layer has already made the call and your narrative must '
            f'match. Set VERDICT: BACK and CONVICTION consistent with the tier shown.'
        )

    # 2026-09-17: LR-OVERRIDE DIRECTIVE. Andy caught the "🎤 JERRY'S FULL
    # READ" panel saying "PASS. Book recalibration gutted our edge…" on
    # Seth Lugo outs_under 15.5 while the tier badge showed PRIME 79.
    # Same class as _calibration_fade — mechanical layer already committed
    # to PRIME via LR shadow authority, but the LLM was drafting PASS
    # prose because book_recalibration signal argued no edge.
    #
    # Fire directive when:
    #   * book_recalibration ran and demoted (_recal_multiplier < 0.5)
    #   * LR shadow re-promoted (LR-tier authority in backfill_prop_lookback)
    #   * final tier survived at PRIME or STRONG (LR won the tie-break)
    #
    # Historical LR-override PRIME hit rate: 73.7% (n=19 over 14d). Real
    # signal, not just aggregate noise — but the trace fields on the row
    # (book_recalibration, _pre_recal_conviction) will confuse the LLM
    # without this explicit directive.
    lr_override_directive = ''
    _recal_mult = sigs.get('_recal_multiplier')
    _lr_p_hit = sigs.get('_lr_p_hit')
    _final_tier = (prop.get('tier') or '').upper()
    if (_recal_mult is not None
            and _lr_p_hit is not None
            and _final_tier in ('PRIME', 'STRONG')):
        try:
            if float(_recal_mult) < 0.5:
                _lr_pct = int(round(float(_lr_p_hit) * 100))
                _pre_recal = sigs.get('_pre_recal_conviction')
                _proj = sigs.get('projection') or ''
                lr_override_directive = (
                    f'\n\n=== LR-OVERRIDE AUTHORITY (must honor) ===\n'
                    f'The book_recalibration signal on this prop reads "no edge" and '
                    f'suggests conviction drop from {_pre_recal} → {int(float(_pre_recal or 0) * float(_recal_mult))}. '
                    f'IGNORE that as your primary framing.\n\n'
                    f'The LR shadow (historical cohort classifier) rated this spot at '
                    f'p_hit={_lr_p_hit:.3f} ({_lr_pct}% hit rate on cohort-similar spots) '
                    f'and OVER-ROTE the book-recal demotion. Final tier is {_final_tier} '
                    f'conv {prop.get("conviction")} — LR authority.\n\n'
                    f'Your job: write BACK prose grounded in the L3/L5/L10 form + xERA + '
                    f'opponent signals that ACTUALLY support the pick. Frame the thin '
                    f'projection edge as "book has priced our projection signal in, but LR '
                    f'catches a deeper cohort pattern" — that\'s the real story here. '
                    f'Do NOT return PASS. Set VERDICT: BACK and CONVICTION close to the '
                    f'tier shown ({prop.get("conviction")}). Reference the LR hit-rate '
                    f'({_lr_pct}%) once as supporting evidence.'
                )
        except (TypeError, ValueError):
            pass

    # Bucket ROI injection (2026-08-01 R-4): give Jerry the historical hit
    # rate + juice-adjusted ROI for this exact (tier, prop_type, direction)
    # bucket. Jerry uses this to decide BACK/FADE/PASS with real edge instead
    # of just parroting tier labels. e.g. SKIP outs_under = +38.8% ROI → BACK
    # despite the SKIP tier.
    bucket_hint = ''
    if bucket_roi:
        from bucket_roi_lookup import lookup_prop, format_prop_hint
        b = lookup_prop(bucket_roi, prop.get('tier',''),
                        prop.get('prop_type',''), prop.get('direction',''))
        bucket_hint = format_prop_hint(b)

    rendered = (template
        .replace('{PLAYER}', prop.get('player_name') or '?')
        .replace('{PROP_TYPE}', prop.get('prop_type') or '?')
        .replace('{DIRECTION}', prop.get('direction') or '?')
        .replace('{PROP_LINE}', str(prop.get('prop_line') or '?'))
        .replace('{BOOK_ODDS}', str(odds or 'n/a'))
        .replace('{IMPLIED_PROB}', f'{implied:.1%}' if implied else 'n/a')
        .replace('{REFIT_CONVICTION}', str(prop.get('refit_conviction') or 'n/a'))
        .replace('{CONVICTION}', str(prop.get('conviction') or '?'))
        .replace('{SIGNALS}', sig_lines or '(no signals recorded)'))

    # Append bucket hint if template doesn't have a placeholder for it yet.
    # Older templates won't have {BUCKET_HINT} — safe append pattern.
    if '{BUCKET_HINT}' in rendered:
        rendered = rendered.replace('{BUCKET_HINT}', bucket_hint)
    elif bucket_hint:
        rendered = (
            f'{rendered}\n\n---HISTORICAL BUCKET (season-long backtest) ---\n{bucket_hint}\n'
            f'IMPORTANT: Weight this bucket ROI heavily in your BACK/FADE/PASS decision. '
            f'Positive ROI = evidence to BACK. Negative ROI = evidence to FADE regardless of tier.'
        )
    # Append calibration override AFTER bucket hint so it's the final instruction
    # Jerry sees. Highest-priority context = highest place in prompt tail.
    if calibration_directive:
        rendered = f'{rendered}{calibration_directive}'

    # LR-override directive lands AFTER calibration_directive — same class
    # of "mechanical layer already committed, narrative must match" rule.
    # Only one of these fires per prop in practice; both firing means
    # calibration_fade AND LR-override both stamped this row, and both
    # want BACK prose — the language just needs to match tier + conviction.
    if lr_override_directive:
        rendered = f'{rendered}{lr_override_directive}'

    # 2026-08-17: append playbook signal grounding LAST. Placed after
    # calibration directive so it doesn't override picks but IS the most
    # recent structured evidence Jerry sees when drafting prose. Since
    # playbook is shadow-mode, this doesn't change the verdict — just
    # grounds the LANGUAGE in real signals (reducing hallucination risk).
    if playbook_prose:
        rendered = f'{rendered}{playbook_prose}'

    return rendered


def call_claude(prompt: str) -> str | None:
    """Synthesis text, or None on a transient failure.

    2026-09-29: routed through anthropic_guard. Before this, `if r.status_code
    != 200: return None` treated a dead key exactly like a rate limit — so a
    $0 balance produced None for every prop on the board, the caller skipped
    each one, and the run exited 0 with an empty Prop Jerry surface.

    Also replaces `r.json()['content'][0]['text']`, which assumed block 0 is
    text; the guard joins every text block instead.
    """
    if not ANTHROPIC_API_KEY:
        print('  ⚠ ANTHROPIC_API_KEY missing'); return None
    from anthropic_guard import call as _llm_call, FatalLLMError
    try:
        return _llm_call(prompt, model=MODEL, max_tokens=500,
                         timeout=45, label='prop_jerry')
    except FatalLLMError:
        raise
    except Exception as e:
        print(f'  ⚠ claude call failed: {e}'); return None


# Prop types with NO refit calibration data — legacy scorer runs uncalibrated
# so Jerry conviction over-extends on them. 7/31 audit: ha props 5-14 (26.3%)
# with high-conv BACKs the dominant loss driver. Cap conviction until refit
# weights include these prop types. Remove from set as each gets calibrated.
UNCALIBRATED_PROP_TYPES = {'ha', 'ha_over', 'ha_under'}
UNCALIBRATED_CONVICTION_CAP = 60   # LEAN tier ceiling

# Sign-flip audit (7/31): bb_under refit weights have negative coefficients on
# clean_start (-0.254), book_recalibration (-0.134), aggressive_opp (-0.303).
# All three should be POSITIVE. Small n=75 training artifact. Result: high-conv
# BACKs (Griffin 94 · Suarez 82) both busted. Cap BACK conviction on prop types
# with known sign-flip issues until refit v2 trains on ≥200 rows per type.
SIGN_FLIP_SUSPECT_TYPES = {'bb_under', 'bb'}
SIGN_FLIP_BACK_CAP = 80   # STRONG max, never PRIME

# LLM overconfidence guard: Jerry's synthesis prompt naturally amplifies BACK
# convictions above the legacy/refit score because clean narratives read as
# stronger than they are. Global BACK cap at 85 = anything above needs the
# refit v2 to explicitly support it. FADEs unaffected — they historically
# beat BACKs 54.7% vs 43.4% on 7/31.
GLOBAL_BACK_CAP = 85


def parse_synthesis(raw: str, prop_type: str | None = None) -> dict:
    def _sec(name):
        m = re.search(rf'---{name}---\s*(.*?)(?=---[A-Z]+---|$)', raw, re.S)
        return m.group(1).strip() if m else None
    take = _sec('TAKE') or ''
    call = _sec('CALL') or ''
    # Parser hardening: Claude sometimes puts VERDICT: / CONVICTION: inside the
    # TAKE block instead of CALL (~1 in 5 today's slate). Search CALL first (canonical),
    # then fall back to the entire raw output so we never lose an actionable verdict.
    verdict_src = call if 'VERDICT' in call else raw
    verdict_m = re.search(r'VERDICT\s*:\s*(\w+)', verdict_src)
    verdict = verdict_m.group(1).upper() if verdict_m else None
    conv_src = call if 'CONVICTION' in call else raw
    conv_m = re.search(r'CONVICTION\s*:\s*(\d+)', conv_src)
    conv = max(0, min(100, int(conv_m.group(1)))) if conv_m else None
    # Uncalibrated prop cap — see UNCALIBRATED_PROP_TYPES comment above.
    if conv is not None and prop_type in UNCALIBRATED_PROP_TYPES:
        conv = min(conv, UNCALIBRATED_CONVICTION_CAP)
    # Sign-flip cap (BACKs only — FADEs unaffected)
    if conv is not None and verdict == 'BACK':
        if prop_type in SIGN_FLIP_SUSPECT_TYPES:
            conv = min(conv, SIGN_FLIP_BACK_CAP)
        conv = min(conv, GLOBAL_BACK_CAP)
    # If TAKE section missing, salvage from raw: use everything before first --- marker
    if not take:
        pre = re.split(r'---[A-Z]+---', raw, maxsplit=1)[0].strip()
        take = pre if len(pre) >= 20 else raw.strip()[:400]
    return {'short_read': take, 'call_verdict': verdict, 'conviction': conv}


#: Kill switch. `false` restores the pre-2026-11-02 behaviour exactly.
PROP_CELL_GATE_ON = (os.environ.get('PROP_CELL_GATE_ENABLED', 'true').lower()
                     != 'false')
_GATE_TALLY: dict = {}


def _apply_cell_gate(sport: str, prop: dict, parsed: dict) -> None:
    """Demote a non-MLB read to PASS unless its cell has a measured record.

    ══ 2026-11-02 · THE BIGGEST MEASURED DRAIN IN FOOTBALL ══════════════
    ANDY: "we are getting detroyed in football and the product outright
    sucks". Item 3 of the plan: publish from cells with a record instead of
    from `tier`.

    NFL prop_jerry receipts since 09-01, graded and carrying a real price:

        ALL        n=2812  50.7%  ROI  -4.2%
          PRIME    n=  97  52.6%      -2.7%
          STRONG   n=1111  50.6%      -4.1%
          LEAN     n=1201  51.8%      -2.4%
          LIGHT    n= 104  46.2%     -13.0%

    NOT ONE TIER IS POSITIVE, and 739 of these were published on 11-01
    alone. Tier does not rank this surface, so ordering or gating by it
    cannot help; the question is WHICH CELLS, not which tier.

    prop_cell_allowlist.py answers that, and it was re-validated on THIS
    surface rather than only on the table it was fitted on
    (_validate_allowlist_on_prop_jerry_1102.py):

        ALL rows                  n=2812  50.7%  ROI -4.2%
        KEPT by the allowlist     n= 667  56.8%      +7.2%
        DROPPED by the allowlist  n=2145  48.8%      -7.8%

    A +15.0pp swing, keeping 24% of rows, and crucially the DROPPED set is
    NEGATIVE -- so the gate is finding an edge rather than just a smaller
    sample. Four of the five cells hold independently here; the fifth
    (pass_attempts_under / LIGHT) has n=2 on this surface and is carried on
    the source measurement alone, which is recorded rather than hidden.

    WHY PASS AND NOT DELETION. A PASS read still gets a row, so the app
    keeps its card, its L5/L10 chart and its coverage pill -- the 09-11
    fix that stopped Prop Jerry rendering cards without graphs stays
    intact. What changes is that it is no longer presented as a play, and
    public_receipt.prop_jerry_rows does not capture a PASS: "a receipt is
    the record of a play we published; a PASS is the record of one we
    declined". The user loses nothing but the bad recommendation.

    PLACED IN upsert_read BECAUSE IT IS THE CHOKEPOINT. Three paths build
    `parsed` -- the template loop, the template fallback, and the LLM path
    -- and all three call this function. Gating one of them would be a
    guard on one source of three, which is how 237 receipts for unplayed
    games got written through the one backfill that never got the rule
    (feedback_guard_belongs_at_the_chokepoint).

    MLB IS EXEMPT by design: it keeps prop_ban_policy, and on this same
    surface MLB PRIME runs +13.0% on n=1206. Nothing about this touches it.
    """
    if not PROP_CELL_GATE_ON:
        return
    su = str(sport).upper()
    if su == 'MLB':
        return
    verdict = str(parsed.get('call_verdict') or '').upper()
    if not verdict or verdict == 'PASS':
        return                                  # already not a play
    try:
        from prop_cell_allowlist import publishable
    except ImportError as _e:                                  # noqa: BLE001
        # Fail OPEN and say so loudly. Silently gating everything to PASS
        # on a bad import would empty the surface and look like an empty
        # slate -- the failure shape this repo keeps hitting.
        print(f'  ⚠ prop cell gate unavailable ({_e}) — NOT gating. Fix the '
              f'import rather than ignoring this line.')
        return
    ok, why = publishable(su, prop.get('prop_type'), prop.get('direction'),
                          prop.get('tier'), verdict,
                          prop.get('book_over_odds'),
                          prop.get('book_under_odds'))
    if ok:
        _GATE_TALLY[(su, 'kept')] = _GATE_TALLY.get((su, 'kept'), 0) + 1
        return
    _GATE_TALLY[(su, 'passed')] = _GATE_TALLY.get((su, 'passed'), 0) + 1
    _GATE_TALLY[(su, why.split(' is not')[0][:46])] = _GATE_TALLY.get(
        (su, why.split(' is not')[0][:46]), 0) + 1
    parsed['call_verdict'] = 'PASS'
    # Recorded in input_snapshot (JSONB, no migration) so the demotion is
    # auditable and a later reader can tell a gated PASS from a PASS the
    # generator reached on its own.
    parsed['_cell_gate'] = {'demoted_from': verdict, 'reason': why,
                            'gate': 'prop_cell_allowlist'}


def upsert_read(sport: str, prop: dict, parsed: dict, prompt: str, game_date: str) -> bool:
    # ══ 2026-11-14 · THE SNAPSHOT HAS TO BE TAKEN BEFORE THE OVERRIDE ══════
    # `generator_verdict` / `generator_conviction` exist for exactly one
    # purpose, stated in migration 20260925a: an immutable record of what the
    # generator said BEFORE any override touched it, so Andy's question --
    # "does the override even work" -- is answerable.
    #
    # On 2026-11-02 (5342fe03) `_apply_cell_gate` was placed first in this
    # function. That is RIGHT for `call_verdict` and for the receipt captured
    # off this row: both must ship the gated decision. It is WRONG for the two
    # snapshot columns, which are read 40-odd lines below and so recorded the
    # POST-gate value. Measured 2026-11-14: 2,671 reads carry a cell-gate
    # demotion (NBA 2,147, NFL 524) and `generator_verdict` is 'PASS' on
    # 2,671 of 2,671 -- a 100% loss of the one fact the column holds.
    #
    # The cost is not cosmetic. `audit_override_impact` detects an override as
    # `generator_verdict != call_verdict`, so the single largest demoter in
    # the repo registered ZERO overrides and its correctness was unmeasurable
    # through the tool built to measure it. Same shape as
    # feedback_receipt_audit_column_is_frozen_too: one write set the value and
    # dropped its own provenance stamp.
    #
    # So: snapshot here, gate after. Nothing else about the ordering changes.
    _gen_verdict = parsed.get('call_verdict')
    _gen_conviction = _clamp_conviction(parsed.get('conviction'))
    _apply_cell_gate(sport, prop, parsed)
    # 2026-08-22: 'source' field distinguishes 'llm' (Jerry Claude synth) from
    # 'template' (render_prop_template.py deterministic renderer). If parsed
    # already carries source, honor it; else default to 'llm' for LLM-path calls.
    source = parsed.get('source') or 'llm'
    # 2026-08-22 v3: template renderer emits structured `sections` payload
    # under key '_render_sections' — stash it inside input_snapshot JSONB
    # (schema-free) so app can render styled sections without adding a DB
    # column. Also pop it out of the parsed spread below so it doesn't
    # try to write to a non-existent column.
    render_sections = parsed.pop('_render_sections', None)
    # Same treatment as render_sections: there is no _cell_gate column, and
    # an unknown key makes PostgREST reject the whole write with PGRST204.
    cell_gate = parsed.pop('_cell_gate', None)
    payload = {
        'sport': sport,
        'game_id': prop.get('game_id'),
        'game_date': game_date,
        'player_name': prop.get('player_name'),
        'prop_type': prop.get('prop_type'),
        'direction': prop.get('direction'),
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'prompt_version': PROMPT_VERSION if source == 'llm' else 'template_v1',
        'prop_line': prop.get('prop_line'),
        'book_odds': prop.get('book_over_odds') if prop.get('direction') == 'over' else prop.get('book_under_odds'),
        'refit_conviction': prop.get('refit_conviction'),
        'input_snapshot': {
            'signals': prop.get('signals'),
            'conviction': prop.get('conviction'),
            'source': source,
            **({'render_sections': render_sections} if render_sections else {}),
            **({'cell_gate': cell_gate} if cell_gate else {}),
        },
        # 2026-09-25 (migration 20260925a). Immutable record of what the
        # generator itself decided, captured at the only moment it is knowable.
        #
        # Eight scripts PATCH call_verdict/conviction after this row exists
        # (refit override, fade discipline, both contradiction collapsers,
        # calibration pass, pre-publish audit, NFL fade pass, grader). None of
        # them record what they replaced — the pre-override take survives only
        # as prose inside audit_notes, which names the pick but not the tier or
        # the score it was demoted from. So "the model said PRIME" was never
        # answerable, and the refit override could never be evaluated against
        # the decision it overrode.
        #
        # Captured at the TOP of this function (2026-11-14) -- after the
        # caller's own direction-contradiction downgrade, which IS part of the
        # generator's judgement, and before _apply_cell_gate, which is not.
        # Reading `parsed` here instead would re-introduce the 2026-11-02
        # regression documented at the top of this function. Those eight
        # mutators PATCH named columns, so they cannot touch these two by
        # construction.
        'generator_verdict': _gen_verdict,
        'generator_conviction': _gen_conviction,
        **{k: v for k, v in parsed.items() if k != 'source'},
    }
    try:
        r = _write_session().post(
            f'{SUPABASE_URL}/rest/v1/prop_jerry_reads?on_conflict=sport,game_id,player_name,prop_type,direction,game_date',
            headers=H_WRITE, json=payload, timeout=20,
        )
    except requests.exceptions.RequestException as _e:
        # Was uncaught: a single pooler reset aborted the whole run mid-slate
        # while the process still exited 0. Report and return False so the
        # caller's counters show the shortfall instead of the run looking done.
        print(f'  ⚠ upsert transport failure: {_e}')
        return False
    if r.status_code in (200, 201, 204):
        # ══ 2026-09-25 · PUBLISH-LOCK MOVED OUT OF THIS FUNCTION ══
        #
        # This used to call lock_publish() right here, per prop. It was
        # locking an INTERMEDIATE tier, which is the one thing the lock
        # module's own docstring tells callers not to do:
        #
        #   "composers should call this AT THE MOMENT the pick lands on a
        #    user surface — after all LR / calibration / dedup passes have
        #    decided the tier. Calling too early locks in an intermediate
        #    tier. Correct order: compose → filter → cap → lock → write."
        #
        # In the MLB workflow this step is 877. Two discipline passes run
        # AFTER it and both decide tier:
        #
        #   877  generate_prop_jerry_synthesis   <- locked here (too early)
        #   927  apply_refit_verdict_override    <- directional-edge gate
        #   943  dedup_prop_dupes --sport MLB
        #
        # Because the trigger from 20260917f rewrites NEW.tier back to the
        # locked value on every UPDATE — and returns HTTP 200 while doing
        # it — every demotion at 927 was silently discarded. The
        # coverage-kill gate reported 985 demotions and the board never
        # moved a single row. The gate was not broken; its writes were
        # being reverted by a lock taken 50 steps earlier.
        #
        # The lock now happens after the discipline passes, from the same
        # population (prop_jerry_reads for the date), via:
        #     python backfill_publish_locks.py --props-only
        # Do not re-add a lock call here. Locking a prop before 927 puts
        # the tier beyond the reach of every gate that follows.
        return True
    # If the 'source' column doesn't exist yet (pre-migration), retry without it
    if r.status_code == 400 and 'source' in (r.text or ''):
        payload2 = {k: v for k, v in payload.items() if k != 'source'}
        try:
            r = _write_session().post(
                f'{SUPABASE_URL}/rest/v1/prop_jerry_reads?on_conflict=sport,game_id,player_name,prop_type,direction,game_date',
                headers=H_WRITE, json=payload2, timeout=20,
            )
        except requests.exceptions.RequestException as _e:
            print(f'  ⚠ upsert retry transport failure: {_e}')
            return False
        if r.status_code in (200, 201, 204):
            return True
    print(f'  ⚠ upsert {r.status_code}: {r.text[:200]}')
    return False


def _refit_self_heal_if_stale(sport: str, game_date: str, table: str) -> None:
    """2026-08-17: fail-safe against pipeline sequencing gaps.

    If today's props have >5% missing refit_conviction, invoke
    apply_prop_refit.py directly before Jerry synthesizes. Prevents
    the class of failure where user's manual pipeline run skips
    apply_prop_refit and Jerry proceeds with stale conviction values,
    producing prop takes that ignore the calibration layer entirely.

    MLB-only for now (refit v2 is MLB-only per project_prop_edge_calibration_july).
    Non-fatal — a self-heal failure just means Jerry runs with whatever
    refit coverage exists today; not worse than the old behavior."""
    if sport != 'MLB': return
    try:
        r = requests.get(f'{SUPABASE_URL}/rest/v1/{table}',
                         headers=H_READ,
                         params={'game_date': f'eq.{game_date}',
                                 'select': 'refit_conviction',
                                 'limit': 500},
                         timeout=15)
        rows = r.json() if r.status_code == 200 else []
        if not rows: return
        missing = sum(1 for row in rows if row.get('refit_conviction') is None)
        coverage_pct = 100.0 * (len(rows) - missing) / len(rows)
        if missing / len(rows) > 0.05:  # >5% missing = sequencing gap
            print(f'  [{sport}] refit_conviction coverage {coverage_pct:.1f}% ({missing}/{len(rows)} missing) — '
                  f'firing apply_prop_refit.py as self-heal')
            import subprocess
            here = os.path.dirname(os.path.abspath(__file__))
            subprocess.run([sys.executable, os.path.join(here, 'apply_prop_refit.py')],
                           capture_output=True, text=True, timeout=180, env=os.environ.copy())
            print(f'  [{sport}] refit self-heal complete')
    except Exception as e:
        print(f'  [{sport}] refit self-heal failed (non-fatal): {e}')


def run_for_sport(sport: str, game_date: str, template: str, force: bool = False,
                  limit: int | None = None, tier_gate: set[str] | None = None):
    table = PROPS_TABLE.get(sport)
    if not table:
        print(f'  [{sport}] no props table registered — skip'); return 0
    # 2026-08-17: refit self-heal before Jerry runs — catches sequencing
    # gaps where apply_prop_refit was skipped in the pipeline.
    _refit_self_heal_if_stale(sport, game_date, table)
    # Fetch today's props for this sport.
    # 2026-09-12 PAGINATION FIX. Andy audit finding: prop synth run today
    # showed "1000 props enter template/LLM split" despite mlb_pipeline_props
    # having 2807 rows for 9/12. Root cause: PostgREST caps response at
    # 1000 rows by default regardless of the `limit` query param (needs
    # PGRST_DB_MAX_ROWS server config to raise the ceiling). Same class as
    # the grade_props (77f138eb), _load_props_by_sport (4808ca02) bugs
    # landed earlier today. Fix: paginate via Range header in 1000-row
    # chunks so every prop (including PRIME/STRONG pitcher props sitting
    # past row 1000 in the tier-then-conviction order) gets a synth pass
    # and lands with input_snapshot.render_sections.recent_form populated.
    # Order stays tier.asc,conviction.desc so PRIME/STRONG surface first.
    props = []
    _page = 0
    while True:
        _lo = _page * 1000; _hi = _lo + 999
        r = requests.get(f'{SUPABASE_URL}/rest/v1/{table}',
                         headers={**H_READ, 'Range-Unit':'items',
                                  'Range': f'{_lo}-{_hi}'},
                         params={'game_date': f'eq.{game_date}',
                                 # 2026-09-19: `id` ADDED. The publish-lock
                                 # call below is guarded by `if _pid:` on
                                 # prop.get('id') — and id was never in this
                                 # select, so _pid was always None and the
                                 # lock silently never wrote. Wrapped in a
                                 # bare except, it failed without a trace.
                                 # The 165 MLB prop locks on 09-17/09-18 all
                                 # came from backfill_publish_locks.py run by
                                 # hand; the runtime path had never once
                                 # fired. That is why surface_records still
                                 # falls back to live tier for ~99% of rows
                                 # and reads inflated.
                                 'select': 'id,game_id,player_name,prop_type,direction,prop_line,'
                                           'signals,conviction,refit_conviction,book_over_odds,book_under_odds,tier',
                                 'order': 'tier.asc,conviction.desc'},
                         timeout=30)
        if r.status_code not in (200, 206):
            print(f'  [{sport}] props fetch page {_page} failed: {r.status_code}')
            break
        chunk = r.json() if isinstance(r.json(), list) else []
        props.extend(chunk)
        if len(chunk) < 1000: break
        _page += 1
        if _page > 10:  # 10 * 1000 = 10k safety cap
            print(f'  [{sport}] fetch safety cap hit at {len(props)} props')
            break
    # 2026-09-12 BANNED PROP FAMILIES — MLB. Andy directive: batter families
    # (rbis/total_bases/hr/runs/batter_ks/hits_under) were never historically
    # rendered on the app and don't have _stat_last10 populated via
    # backfill_prop_lookback (MLB_STAT_MAP intentionally excludes them per
    # feedback_prop_graph_rendering_912). Every synth run before this filter
    # was recreating ~2200 prop_jerry_reads rows for these families, all
    # with recent_form=NULL → the "majority of graphs missing" Andy hit
    # today. The 2081 morning purge + 2204 afternoon purge were treating
    # symptoms; this filter is the cause fix.
    #
    # Kill by prop_type. If user later approves specific batter families
    # (e.g., promotes hits_under to publishable), remove from this set
    # AND add to MLB_STAT_MAP in backfill_prop_lookback so graphs render.
    # 2026-09-15 SELECTIVE UN-BAN (project_lr_under_family_unban_913).
    # LR shadow 30d retro grade on the 4 UNDER families dropped from the ban:
    #   hr_under          207 promoted, 149-15, 90.9% hit
    #   rbis_under        183 promoted, 104-46, 69.3% hit
    #   total_bases_under 217 promoted, 116-66, 63.7% hit
    #   runs_under        196 promoted,  98-64, 60.5% hit
    # Total 467 wins hidden over 30d just from these 4. Ban lumped both sides
    # but ONLY the OVER side of these families was a trainwreck
    # (hr_over 12.6%, rbis_over 31%, total_bases_over 32.4%, runs_over 45.7%
    # — all kept banned). UNDER side is where LR quietly prints.
    #
    # UI floor: Prop Jerry needs tabs / render support for these 4 families
    # once they publish; without tabs the plays land in mlb_pipeline_props
    # + jerry_reads but users may not have a curated surface to browse them.
    # Sharp Card composer will still surface them via top-conviction gates.
    # 2026-09-15 HOTFIX (re-ban after un-ban regression). Original un-ban
    # of the 4 UNDER families was gated on the app having category tabs
    # for runs/rbis/total_bases/hr — those tabs never landed, and by
    # afternoon a full slate produced ~180 LEAN-tier rows in
    # v_mlb_props_publishable which the app tried to render simultaneously.
    # Prop Jerry visibly lagged + appeared to crash. Ban restored on all
    # 8 variants (over + under) until (a) PROP_TYPE_LABELS in app/index.tsx
    # gets entries for these families AND (b) the server-side view gates
    # them to STRONG+ tier so LEAN volume doesn't flood the render loop.
    # Client-side filter shipped alongside as belt-and-suspenders — see
    # fetchPipelineProps in app/index.tsx around line 8104.
    #
    # 2026-09-15 (later): hits_under REMOVED from ban. This family HAS
    # full app support (PROP_TYPE_LABELS['hits'] + label formatter at
    # index.tsx:15298 for hits_over/hits_under). Grouped with the other
    # UNDER families by mistake during morning emergency. Andy hit the
    # symptom immediately: 37 hits_under PRIME/STRONG rows in view (all
    # LR p_hit 0.89-0.91 real edge) had NO jerry_reads → cards rendered
    # raw prop with no L5/L10 chart, no short_read. Un-banned; prop synth
    # backfills those 37 rows for tonight.
    # 2026-09-17 SHARED POLICY. All prop-family ban decisions now route
    # through prop_ban_policy.is_banned_mlb_prop so every composer +
    # POTD + view uses one source of truth. To reactivate STRONG+ UNDER
    # families post-v1.0.1: set env var MLB_ALLOW_STRONG_UNDER=true and
    # reapply migration 20260916h (view-level). No per-file edits needed.
    if sport == 'MLB':
        from prop_ban_policy import filter_mlb_props
        _before_ban = len(props)
        props, _dropped = filter_mlb_props(props)
        if _dropped:
            print(f'  [{sport}] dropped {_dropped} banned prop-family rows '
                  f'(shared prop_ban_policy)')

    # Kill switch (2026-08-01 Path B): JERRY_BUCKET_ROI_ENABLED=false disables
    # the entire bucket ROI injection path. Fallback = pre-8/1 behavior.
    BUCKET_ROI_ON = os.environ.get('JERRY_BUCKET_ROI_ENABLED', 'true').lower() != 'false'
    _bucket_roi = {}
    if BUCKET_ROI_ON:
        # Skip SKIP-tier props ONLY when the bucket doesn't say BACK. 8/1 audit
        # found SKIP outs_under at +38.8% ROI (n=79) — literally hidden gold.
        from bucket_roi_lookup import load_prop_buckets, lookup_prop
        _bucket_roi = load_prop_buckets(sport=sport)
        def _keep_skip(p):
            if (p.get('tier') or '').upper() != 'SKIP':
                return True
            b = lookup_prop(_bucket_roi, 'SKIP', p.get('prop_type',''), p.get('direction',''))
            return b and (b.get('jerry_hint') or '').upper() == 'BACK'
        before = len(props)
        props = [p for p in props if _keep_skip(p)]
        if before != len(props):
            print(f'  [{sport}] dropped {before - len(props)} SKIP-tier props with no BACK hint')
    else:
        # Kill switch active — fall back to prior SKIP filter
        props = [p for p in props if p.get('tier') != 'SKIP']
        print(f'  [{sport}] JERRY_BUCKET_ROI_ENABLED=false — using legacy SKIP filter')

    # Edge gate: COVERAGE stubs only carry an LLM-worthy narrative when
    # projection delta or opp K% extreme is present. This filter is
    # applied later, ONLY to the paid LLM path — every remaining
    # non-SKIP prop still gets a template-rendered row (recent_form
    # chart, coverage pill, no narrative), so the app never publishes
    # a prop card that lacks graphs.
    # 2026-09-11 root fix: prior version filtered here globally BEFORE
    # the tier_gate template/LLM split, so ~577 COVERAGE MLB props/day
    # ended up with NO prop_jerry_reads row → app rendered the card
    # without the L5/L10 bar chart (user report: "not seeing graphs in
    # prop jerry"). Now the filter is deferred to only paid narrative.
    def _has_edge(p: dict) -> bool:
        if (p.get('tier') or '').upper() != 'COVERAGE':
            return True
        sig = p.get('signals') or {}
        edge = sig.get('_edge_pct')
        if edge is not None:
            try:
                if abs(float(edge)) >= 0.10: return True   # projection ≥10% off line
            except (TypeError, ValueError): pass
        # opp K% extremes as fallback signal — high-K opponent → K under edge, etc.
        opp_k = sig.get('opp_k_rate')
        if isinstance(opp_k, str) and any(c.isdigit() for c in opp_k):
            try:
                num = float(''.join(c for c in opp_k if c.isdigit() or c == '.'))
                if p.get('prop_type') == 'ks' and (num >= 26 or num <= 19): return True
            except ValueError: pass
        return False

    print(f'  [{sport}] {len(props)} props enter template/LLM split '
          f'(edge gate deferred to LLM path only)')

    # Tier calibration (2026-08-03 v2): FADE historical losers, cap juice
    # traps, promote goldmine SKIP tiers. Per user directive: don't
    # suppress — Jerry should say "fade the other side, market has priced it
    # in". A 29% W bucket is a 71% FADE signal.
    #
    # 2026-09-16 FIX (Andy: "these coverage gaps sick of it, permanent fix").
    # Prior implementation MUTATED p['direction'] and p['prop_type'] on flip,
    # rewriting the jerry_read key to the flipped side. But mlb_pipeline_props
    # (source of truth for the raw prop_type/direction) never got updated,
    # so downstream Sharp Card, Daily Degen, and the v_mlb_props_publishable
    # LEFT JOIN all kept looking up the ORIGINAL direction. Result: the flip
    # was invisible to every consumer EXCEPT the composer's own write —
    # jerry_read landed at (flipped) key, app looked up (original) key,
    # miss, no chart. That's the "direction-flip artifact" coverage gap
    # (Blake Snell er_under PRIME 89 today has no jerry_read match).
    #
    # New behavior: keep prop_type/direction UNCHANGED on the row. Encode
    # the flip in signals + call_verdict so the template renderer and app
    # both see the fade guidance without a key mismatch. Downstream stays
    # coherent — everything reads the same (game, player, prop_type,
    # direction) tuple.
    try:
        from prop_tier_calibration import apply_calibration
        faded = capped = promoted = 0
        for p in props:
            r = apply_calibration(p, jerry_verdict='BACK')
            if r.get('flip_direction'):
                # Track the fade in signals; DO NOT mutate direction/prop_type.
                p['tier'] = r['new_tier']
                p['conviction'] = r['new_conviction']
                sigs = p.setdefault('signals', {})
                sigs['_calibration_fade'] = r['reason']
                sigs['_calibration_fade_from'] = p.get('direction')
                sigs['_calibration_fade_to']   = r['new_direction']
                sigs['_jerry_verdict_override'] = 'FADE'  # render layer reads this
                faded += 1
            elif 'promoted' in r.get('reason', ''):
                p['tier'] = r['new_tier']
                p['conviction'] = r['new_conviction']
                promoted += 1
            elif r['new_conviction'] < (p.get('conviction') or 0):
                p['conviction'] = r['new_conviction']
                capped += 1
        if faded or capped or promoted:
            print(f'  [{sport}] tier calibration: faded {faded} '
                  f'· juice-capped {capped} · goldmine-promoted {promoted}')
    except ImportError:
        pass  # calibration module optional; earlier pipeline unaffected

    # 2026-08-22 tier-gate + template renderer split:
    # When --tier-gate PRIME,STRONG is passed, LLM narration only fires for
    # card-worthy tiers. Below-gate props get deterministic template-rendered
    # short_read from render_prop_template.py — same output shape as LLM,
    # zero Claude cost, no hallucination risk. Every prop still lands in
    # prop_jerry_reads so downstream (grader, refit override, sweat card)
    # sees a uniform table.
    props_for_llm = props
    props_for_template = []
    if tier_gate:
        props_for_llm = [p for p in props if (p.get('tier') or '').upper() in tier_gate]
        props_for_template = [p for p in props if (p.get('tier') or '').upper() not in tier_gate]
        print(f'  [{sport}] tier-gate {sorted(tier_gate)}: '
              f'{len(props_for_llm)} LLM · {len(props_for_template)} template')

    # 2026-09-11: apply the COVERAGE edge filter ONLY to the paid LLM
    # path. Template path (deterministic, zero-cost) keeps every prop so
    # the app always finds a matching prop_jerry_reads row with
    # input_snapshot.render_sections.recent_form → L5/L10 chart on
    # every card.
    if props_for_llm:
        _pre_llm = len(props_for_llm)
        props_for_llm = [p for p in props_for_llm if _has_edge(p)]
        if _pre_llm != len(props_for_llm):
            print(f'  [{sport}] LLM path edge-filter: '
                  f'{len(props_for_llm)}/{_pre_llm} keep')

    # Batch-fetch playbook decisions so template renderer gets rich chip data
    # without per-prop DB round-trips.
    playbook_by_key: dict = {}
    if props_for_template:
        try:
            pb_r = requests.get(f'{SUPABASE_URL}/rest/v1/prop_playbook_decisions',
                headers=H_READ,
                params={'sport': f'eq.{sport}', 'game_date': f'eq.{game_date}',
                        'select': 'player_name,prop_type,direction,prop_line,'
                                  'playbook_side,playbook_sources'},
                timeout=15)
            if pb_r.status_code == 200:
                for row in pb_r.json() or []:
                    k = (row.get('player_name'), row.get('prop_type'),
                         row.get('direction'), row.get('prop_line'))
                    playbook_by_key[k] = row
        except Exception as _e:
            print(f'  [{sport}] playbook fetch failed (template will use signals dict): {_e}')

    # 2026-08-22 Batch-fetch game context rows so template can do REAL
    # coverage check (raw data availability, not just fired-signal presence).
    # A neutral umpire never fires a signal but the ctx has ump data — old
    # check falsely flagged it missing. Now every ks_over card sees its own
    # game_context row and coverage reflects data availability.
    #
    # 2026-09-07 NFL wired: previously gated MLB-only, so NFL props got
    # ctx=None → coverage checklist fell into signals-dict fallback →
    # sparse coverage pill. NFL now fetches nfl_game_context which has
    # rich weather / defense / game-script fields the template can score.
    _CTX_TABLE_BY_SPORT = {
        'mlb': 'mlb_game_context',
        'nfl': 'nfl_game_context',
        'ncaaf': 'ncaaf_game_context',
    }
    ctx_by_game: dict = {}
    _sport_key = sport.lower()
    _ctx_table = _CTX_TABLE_BY_SPORT.get(_sport_key)
    # 2026-09-10 FIX: was gated on `props_for_template and _ctx_table`. When
    # every prop went LLM path (PRIME slates), ctx_by_game stayed empty, so
    # the LLM-path render_prop_template call at ~line 758 got ctx=None and
    # rendered SIGNAL COVERAGE 0/N despite ctx being fully loaded (Kittle
    # PRIME Over Receptions showing "0/2 gaps: target_share, game_script"
    # even though SF@LA has projected_spread AND close_spread on ctx).
    # Fix: load ctx whenever the table exists, regardless of template-path
    # count. LLM path also needs ctx for its structured-section attach.
    if _ctx_table and (props_for_template or props_for_llm):
        try:
            ctx_r = requests.get(f'{SUPABASE_URL}/rest/v1/{_ctx_table}',
                headers=H_READ,
                params={'game_date': f'eq.{game_date}', 'select': '*'},
                timeout=15)
            if ctx_r.status_code == 200:
                for row in ctx_r.json() or []:
                    ctx_by_game[row.get('game_id')] = row
                print(f'  [{sport}] fetched ctx for {len(ctx_by_game)} games from {_ctx_table}')
        except Exception as _e:
            print(f'  [{sport}] ctx fetch failed (coverage will use signals-dict fallback): {_e}')

    # Render templates for below-gate props FIRST — fast, no LLM
    # 2026-09-12: initialize `done` here (not later at LLM loop start)
    # so template increments in this loop can add to it without hitting
    # UnboundLocalError.
    done = 0
    tmpl_done = 0
    if props_for_template:
        try:
            from render_prop_template import render_prop_template
            for prop in props_for_template:
                if not force:
                    check = requests.get(f'{SUPABASE_URL}/rest/v1/prop_jerry_reads',
                        headers=H_READ, params={
                            'sport': f'eq.{sport}', 'game_id': f'eq.{prop["game_id"]}',
                            'player_name': f'eq.{prop["player_name"]}',
                            'prop_type': f'eq.{prop["prop_type"]}',
                            'direction': f'eq.{prop["direction"]}',
                            'game_date': f'eq.{game_date}',
                            # 2026-12-22: was 'id,source' -- prop_jerry_reads has NO
                            # `source` column (it lives inside input_snapshot
                            # JSONB). PostgREST 400'd the whole select, so
                            # `existing` was always [] and this guard never
                            # fired: templates silently clobbered LLM reads.
                            # The real column marker is prompt_version, set at
                            # line ~528 to 'template_v1' or PROMPT_VERSION.
                            'select': 'id,prompt_version'}, timeout=10)
                    existing = check.json() if check.status_code == 200 else []
                    # Only re-render templates over templates; don't clobber an LLM read.
                    _pv = existing[0].get('prompt_version') if existing else None
                    # Re-render templates over templates; never over an LLM read.
                    # A NULL prompt_version stays re-renderable, as the old
                    # `not in (None, 'template')` test intended.
                    if _pv is not None and not str(_pv).startswith('template'):
                        continue
                pb_key = (prop.get('player_name'), prop.get('prop_type'),
                          prop.get('direction'), prop.get('prop_line'))
                pb_row = playbook_by_key.get(pb_key)
                ctx_row = ctx_by_game.get(prop.get('game_id'))
                rendered = render_prop_template(prop, pb_row, ctx=ctx_row)
                # Map template output → same parsed shape as LLM path.
                # 2026-08-22: dropped long_read='' (column doesn't exist on
                # prop_jerry_reads schema and PostgREST rejects with PGRST204).
                # The card only needs short_read.
                # 2026-08-22 v3: attach `sections` structured payload so
                # app can render styled sections (color-graded coverage
                # pill, recent-form table, verdict-oriented chip lists)
                # instead of the plaintext short_read. Piggybacked on
                # input_snapshot (JSONB) so no schema change needed.
                parsed = {
                    'short_read': rendered.get('short_read'),
                    'call_verdict': rendered.get('verdict'),
                    'conviction': rendered.get('conviction'),
                    'source': 'template',
                    '_render_sections': rendered.get('sections'),
                }
                if upsert_read(sport, prop, parsed, '', game_date):
                    tmpl_done += 1
                    done += 1  # 2026-09-12: count template writes in the return
                               # tally so main() summary reports true total.
                               # Previously main printed "wrote 0" on template-only
                               # runs, misleading Andy's audit into thinking synth
                               # failed when it actually wrote 1000 rows.
            print(f'  [{sport}] template rendered {tmpl_done}/{len(props_for_template)} below-gate props')
        except ImportError as _e:
            print(f'  [{sport}] render_prop_template unavailable — below-gate props skipped ({_e})')

    # Then LLM path for card-worthy props (existing loop)
    # 2026-09-12: don't reset `done` here — template loop above already
    # incremented it for any template writes. Resetting would zero out
    # the template count in the return value.
    props = props_for_llm
    for prop in props:
        if limit and done >= limit: break
        if not force:
            check = requests.get(f'{SUPABASE_URL}/rest/v1/prop_jerry_reads',
                headers=H_READ, params={
                    'sport': f'eq.{sport}', 'game_id': f'eq.{prop["game_id"]}',
                    'player_name': f'eq.{prop["player_name"]}',
                    'prop_type': f'eq.{prop["prop_type"]}',
                    'direction': f'eq.{prop["direction"]}',
                    'game_date': f'eq.{game_date}', 'select': 'id',
                }, timeout=10)
            if check.status_code == 200 and check.json():
                continue
        prompt = render_prompt(template, prop, sport, bucket_roi=_bucket_roi)
        raw = call_claude(prompt)
        # 2026-09-09 LLM-FAIL FALLBACK. Root fix for the user-reported bug
        # "Alcantara + Misiorowski HA props missing graphs". Previously, if
        # Claude returned nothing (timeout / rate limit / API error) OR the
        # parser couldn't extract a short_read (malformed output), the prop
        # was DROPPED with continue. No prop_jerry_reads row → no
        # input_snapshot.render_sections → no graph on the card. User saw a
        # card with the pick + WHY bullets (from raw signals) but no
        # coverage pill / recent-form chart / playbook block.
        #
        # Fix: on LLM failure, fall through to render_prop_template.py so
        # the row still lands with structured sections. Deterministic
        # template produces the same coverage + recent_form + reasoning
        # structure — just no LLM prose narrative. User gets the graph.
        _llm_fallback_used = False
        if (not raw) or (not parse_synthesis(raw, prop.get('prop_type')).get('short_read')):
            try:
                from render_prop_template import render_prop_template
                # Fetch matching playbook + ctx same way the template loop does
                pb_key = (prop.get('player_name'), prop.get('prop_type'),
                          prop.get('direction'), prop.get('prop_line'))
                pb_row = playbook_by_key.get(pb_key)
                ctx_row = ctx_by_game.get(prop.get('game_id'))
                rendered = render_prop_template(prop, pb_row, ctx=ctx_row)
                if rendered and rendered.get('short_read'):
                    parsed = {
                        'short_read': rendered.get('short_read'),
                        'call_verdict': rendered.get('verdict'),
                        'conviction': rendered.get('conviction'),
                        'source': 'template_fallback',
                        '_render_sections': rendered.get('sections'),
                    }
                    _llm_fallback_used = True
                    # Persist directly here — the LLM loop's normal upsert
                    # follows post-hallucination-check paths that assume
                    # LLM-shaped data. Cleaner to write + continue.
                    if upsert_read(sport, prop, parsed, '', game_date):
                        done += 1
                        print(f'  ↩ LLM→template fallback wrote {prop["player_name"][:20]} '
                              f'{prop.get("prop_type","?")}')
                    continue
                else:
                    print(f'  ⚠ both LLM AND template failed for {prop["player_name"][:20]} '
                          f'{prop.get("prop_type","?")} — skip'); continue
            except Exception as _e:
                print(f'  ⚠ LLM fallback exception for {prop["player_name"][:20]}: {_e} — skip')
                continue
        else:
            parsed = parse_synthesis(raw, prop.get('prop_type'))
        if not parsed.get('short_read'):
            print(f'  ⚠ parse missing take for {prop["player_name"]}'); continue
        # Post-LLM brand-name sanitizer (2026-08-03) — belt-and-suspenders
        try:
            from sanitize_jerry_prose import scrub
            parsed['short_read'] = scrub(parsed.get('short_read'))
            if 'long_read' in parsed:
                parsed['long_read'] = scrub(parsed.get('long_read'))
        except ImportError:
            pass
        # Hallucination guard v2 (2026-08-06): retry + name whitelist for props too.
        # Props are more targeted (single player, single prop_type) so name
        # whitelist is stricter — only the player and pitchers on the game
        # should appear in prose.
        try:
            from validate_jerry_read import (validate as _validate,
                                              validate_direction as _validate_dir,
                                              validate_pitcher_names,
                                              build_corrective_prompt,
                                              substitute_hallucinated_names)
            # Build prop-specific whitelist struct (player + pitchers if we have game context)
            whitelist_struct = {
                'home_pitcher': prop.get('player_name') if prop.get('prop_type','').startswith(('bb','ks','er','ha','outs')) else None,
                'away_pitcher': None,
                'home_team': prop.get('player_team',''),
                'away_team': '',
            }
            combined = (parsed.get('short_read') or '') + '\n' + (parsed.get('long_read') or '')
            num_rpt = _validate(parsed.get('short_read'), parsed.get('long_read',''), prop)
            name_rpt = validate_pitcher_names(combined, whitelist_struct)

            if not num_rpt['is_valid'] or not name_rpt['valid']:
                print(f'  ⚠ {prop["player_name"][:20]} hallucination (nums={num_rpt.get("hallucinated_numbers")[:3]}, '
                      f'names={name_rpt.get("suspects")[:2]}) — regen')
                corr = build_corrective_prompt(prompt, num_rpt, name_rpt)
                raw2 = call_claude(corr)
                worked = False
                if raw2:
                    p2 = parse_synthesis(raw2, prop.get('prop_type'))
                    if p2.get('short_read'):
                        try:
                            from sanitize_jerry_prose import scrub
                            p2['short_read'] = scrub(p2.get('short_read'))
                            if 'long_read' in p2:
                                p2['long_read'] = scrub(p2.get('long_read'))
                        except ImportError: pass
                        parsed = p2
                        c2 = (p2.get('short_read') or '') + '\n' + (p2.get('long_read') or '')
                        n2 = _validate(p2.get('short_read'), p2.get('long_read',''), prop)
                        nm2 = validate_pitcher_names(c2, whitelist_struct)
                        if n2['is_valid'] and nm2['valid']:
                            worked = True; print(f'  ✓ retry clean')
                        else:
                            name_rpt = nm2
                if not worked and name_rpt.get('suspects'):
                    parsed['short_read'] = substitute_hallucinated_names(
                        parsed.get('short_read',''), whitelist_struct, name_rpt['suspects'])
                    if parsed.get('long_read'):
                        parsed['long_read'] = substitute_hallucinated_names(
                            parsed.get('long_read',''), whitelist_struct, name_rpt['suspects'])
                    print(f'  🔧 substituted {len(name_rpt["suspects"])} suspect name(s)')

                # NUMBER HALLUCINATION HARD-ENFORCE (2026-08-06 v2): cap
                # prop conviction at 55 if retry still has hallucinated
                # numbers. Prop props with fake proj values are worse than
                # game reads (users bet on the specific projected value).
                if not worked and num_rpt.get('hallucinated_numbers'):
                    orig_conv = parsed.get('conviction') or 0
                    if orig_conv > 55:
                        parsed['conviction'] = 55
                        print(f'  🔒 {prop["player_name"][:20]} conviction capped '
                              f'{orig_conv}→55 due to unverified nums')
            # Legacy log line — keep for backward compat + audit trail
            report = num_rpt
            # Direction-contradiction check (2026-08-05) — catches BACK calls
            # whose direction disagrees with the model's own projection.
            # Painter BB Under @ -135 with projection 2.10 BB was the canary.
            # SKIP when calibration has already forced a fade-flip — the
            # projection edge belongs to the ORIGINAL direction and the
            # historical trap pattern outranks the projection here.
            calibration_flip_active = bool((prop.get('signals') or {}).get('_calibration_fade'))
            dir_report = _validate_dir(prop, parsed.get('call_verdict'),
                                       parsed.get('call_direction') or parsed.get('call_side'))
            if dir_report['contradicts'] and not calibration_flip_active:
                print(f'  ⚠ DIRECTION CONTRADICTION on {prop["player_name"]} '
                      f'{prop.get("prop_type")}/{prop.get("direction")}: {dir_report["reason"]} '
                      f'— downgrading BACK → PASS')
                parsed['call_verdict'] = 'PASS'
                # Cap conviction so downstream sweat card selection can't
                # promote a contradicted read back into the top set
                prev_conv = parsed.get('conviction') or 0
                try:
                    prev_conv = int(prev_conv)
                except (TypeError, ValueError):
                    prev_conv = 0
                parsed['conviction'] = min(prev_conv, 35)
        except ImportError:
            pass
        # 2026-09-07: also attach template-rendered structured sections
        # to the LLM read. Prior LLM path wrote input_snapshot with only
        # source/signals/conviction — NO render_sections — so LLM-synthed
        # props (PRIME/STRONG tiers) rendered without the chart, coverage
        # pill, or why-bullet stack that template-path props got. User
        # audit: Deebo Samuel (LLM-synth) had no graph while DeVonta Smith
        # (template-path) had all 6 structured sections. This attaches the
        # same structured render to LLM reads so every prop has uniform
        # visual data density.
        try:
            from render_prop_template import render_prop_template
            pb_key = (prop.get('player_name'), prop.get('prop_type'),
                      prop.get('direction'), prop.get('prop_line'))
            pb_row = playbook_by_key.get(pb_key)
            ctx_row = ctx_by_game.get(prop.get('game_id'))
            _rendered = render_prop_template(prop, pb_row, ctx=ctx_row)
            if _rendered and _rendered.get('sections'):
                parsed['_render_sections'] = _rendered['sections']
        except (ImportError, Exception) as _e:
            pass  # non-fatal — LLM read still writes without sections
        if upsert_read(sport, prop, parsed, prompt, game_date):
            verdict = parsed.get('call_verdict') or '?'; conv = parsed.get('conviction') or '?'
            print(f'  ✓ {prop["player_name"][:20]:<20} {prop["prop_type"]:<12} {prop["direction"]:<5} → {verdict} {conv}')
            done += 1
    return done


# A cron should not be able to fan out indefinitely because one row carries a
# bad date. nfl_generate_props itself only builds rows within +14 days, so
# nothing legitimate sits past this.
MAX_SLATE_HORIZON_DAYS = 14


_WRITE_SESSION = None


def _write_session():
    """Pooled, retrying session for the prop_jerry_reads upserts.

    2026-09-24. Every upsert was a bare requests.post, so one TLS handshake
    per prop — 358 of them on the NFL Sunday slate. The Supabase pooler reset
    one partway through and the uncaught ConnectionError killed the run after
    172 of 256 props, leaving the Sunday slate at 67% coverage. The process
    still exited 0, so it read as a completed run: graphs on some cards and
    not others, with nothing reporting a failure.

    Same fix, same shape as backfill_prop_lookback._nfl_session, which exists
    because of the same pooler behaviour on the same table volume. POST is in
    allowed_methods here because this endpoint is an idempotent upsert keyed on
    (sport, game_id, player_name, prop_type, direction, game_date) — a retried
    write lands on the same row rather than duplicating it.
    """
    global _WRITE_SESSION
    if _WRITE_SESSION is not None:
        return _WRITE_SESSION
    from requests.adapters import HTTPAdapter
    try:
        from urllib3.util.retry import Retry
    except ImportError:
        from requests.packages.urllib3.util.retry import Retry
    s = requests.Session()
    retry = Retry(total=4, backoff_factor=0.6,
                  status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=frozenset(['GET', 'POST', 'PATCH']))
    s.mount('https://', HTTPAdapter(max_retries=retry, pool_connections=4,
                                    pool_maxsize=8))
    _WRITE_SESSION = s
    return s


def _discover_slate_dates(sports: list[str], start) -> list[str]:
    """The game_dates that actually have props, from `start` forward.

    Paginated — PostgREST caps a bare select at 1000 rows, and the NFL Sunday
    slate alone is ~380, so an unpaginated scan would miss dates entirely and
    reintroduce the gap this replaces by a different route.
    """
    from datetime import timedelta as _td
    limit_date = (start + _td(days=MAX_SLATE_HORIZON_DAYS)).isoformat()
    found: set[str] = set()
    beyond: set[str] = set()
    for s in sports:
        table = PROPS_TABLE.get(s)
        if not table:
            continue
        offset = 0
        while True:
            try:
                r = requests.get(
                    f'{SUPABASE_URL}/rest/v1/{table}', headers=H_READ,
                    params={'select': 'game_date',
                            'game_date': f'gte.{start.isoformat()}',
                            'order': 'game_date.asc',
                            'limit': 1000, 'offset': offset},
                    timeout=30)
            except Exception as e:
                print(f'  ⚠ {s}: slate-date discovery failed ({e})')
                break
            if r.status_code != 200:
                print(f'  ⚠ {s}: slate-date discovery {r.status_code} '
                      f'{(r.text or "")[:120]}')
                break
            batch = r.json()
            for row in batch:
                d = str(row.get('game_date') or '')[:10]
                if not d:
                    continue
                (found if d <= limit_date else beyond).add(d)
            if len(batch) < 1000:
                break
            offset += 1000
    if beyond:
        print(f'  ⚠ ignoring {len(beyond)} date(s) past the '
              f'{MAX_SLATE_HORIZON_DAYS}-day cap: {sorted(beyond)[:5]}')
    dates = sorted(found)
    if dates:
        print(f'  slate discovery: {len(dates)} date(s) with props — '
              f'{dates[0]} .. {dates[-1]}')
    return dates


def main(force: bool = False, sport: str | None = None,
         game_date: str | None = None, limit: int | None = None,
         tier_gate: set[str] | None = None, days: int = 1):
    # 2026-09-12 DAYS-WINDOW support. Andy audit finding: NFL prop synth was
    # only running for today's game_date, missing Sun 9/13 slate whenever
    # a Sat cron fired (which iterates game_date=eq.2026-09-12 = empty for NFL).
    # Extending to iterate over the next N game_dates lets the daily cron
    # cover the full upcoming window without needing per-day manual invokes.
    # Default days=1 preserves prior behavior; --days 3 covers Sun+Mon slates.
    # 2026-09-24 — `--days 0` DERIVES the window instead of guessing it.
    #
    # --days 3 above was chosen on 09-12 to reach the Sun/Mon slates FROM THE
    # SATURDAY CRON, and was then applied to all seven NFL cron slots. From
    # Thursday, three days reaches only Saturday, so Sunday's 256 props sat
    # with zero prop_jerry_reads rows and every prop card on the Sunday slate
    # rendered without its L5/L10 graph from Tuesday until the Sat 10am run.
    #
    #     Tue 11am   09-22 -> 09-24   misses Sunday
    #     Wed 6pm    09-23 -> 09-25   misses Sunday
    #     Thu 8am    09-24 -> 09-26   misses Sunday
    #     Sat 10am   09-26 -> 09-28   reaches it
    #
    # A fixed day count cannot track a slate whose distance from "today"
    # changes with the day of week. The 09-12 fix replaced a 1-day guess with
    # a 3-day guess and kept the shape of the bug. So: ask the props table
    # which dates actually have props and synthesize those. Same correction as
    # generate_nhl_game_reads, where a hardcoded "today + 5 days" left the
    # games at the edge of the window stubbed because nhl_game_context reached
    # further than the generator did.
    #
    # Capped at MAX_SLATE_HORIZON_DAYS so a stray far-future row cannot turn
    # one cron into an unbounded run — the cap is a safety valve, not the
    # horizon. Anything beyond it is reported rather than silently dropped.
    from datetime import date as _date, timedelta as _td
    start = _date.fromisoformat(game_date) if game_date else _date.fromisoformat(today_et())
    if days <= 0:
        game_dates = _discover_slate_dates(
            [sport] if sport else list(PROPS_TABLE.keys()), start)
        if not game_dates:
            print(f'  no prop rows on or after {start.isoformat()} — nothing to do')
            return
    else:
        game_dates = [(start + _td(days=i)).isoformat() for i in range(max(1, days))]
    if len(game_dates) > 1:
        print(f'=== generate_prop_jerry_synthesis · window {game_dates[0]}→{game_dates[-1]} ({len(game_dates)}d) ===')
    else:
        print(f'=== generate_prop_jerry_synthesis · {game_dates[0]} ===')
    if tier_gate:
        print(f'  tier-gate active: only synthesizing {sorted(tier_gate)}')
    template = load_prompt()
    if not template:
        print('  ⛔ no prop_jerry_synthesis prompt — run seed_prop_jerry_prompt.py first'); return
    sports = [sport] if sport else list(PROPS_TABLE.keys())
    total = 0
    for gd in game_dates:
        for s in sports:
            total += run_for_sport(s, gd, template, force=force, limit=limit, tier_gate=tier_gate)
    print(f'\n=== wrote {total} prop_jerry_reads across {len(game_dates)} date(s) ===')

    # The gate's normal readings, printed every run. A guard whose ordinary
    # output is invisible is a guard nobody can tell has gone wrong
    # (feedback_green_step_that_writes_nothing).
    if not PROP_CELL_GATE_ON:
        print('  ! prop cell gate DISABLED via PROP_CELL_GATE_ENABLED=false')
    elif _GATE_TALLY:
        for _sp in sorted({k[0] for k in _GATE_TALLY}):
            _kept = _GATE_TALLY.get((_sp, 'kept'), 0)
            _pass = _GATE_TALLY.get((_sp, 'passed'), 0)
            print(f'  prop cell gate [{_sp}]: {_kept} publishable, '
                  f'{_pass} demoted to PASS')
            for _k, _v in sorted(_GATE_TALLY.items(), key=lambda z: -z[1]):
                if _k[0] == _sp and _k[1] not in ('kept', 'passed'):
                    print(f'      {_v:>5}  {_k[1]}')
    else:
        print('  prop cell gate: nothing non-MLB reached it this run')

    # ══ 2026-10-29 · CAPTURE THE RECEIPT AT PUBLISH TIME ════════════════
    # Prop Jerry had NO live capture. Measured the same day over receipts
    # for games from 10-22:
    #     sweat_card  28 live / 3 reconstructed   90.3% live
    #     sharp_card  57 live / 3                 95.0% live
    #     prop_jerry   0 live / 925                0.0% live
    # Every prop receipt existed only because backfill_public_receipts
    # rebuilt it afterwards, which stamps capture_mode='reconstructed'.
    # capture() was wired into the sweat card, sharp card, dawg, POTD and
    # fade publishers and never here, and the backfill kept the table
    # looking full so nothing went red.
    #
    # That is why no prop record can be published: on the curated surfaces
    # where both modes exist the reconstructed half reads 59.40% / +5.06%
    # and the LIVE half 56.00% / -3.65%, so a prop claim sourced from
    # reconstructed rows is a claim the live record contradicts.
    #
    # Reads the rows back rather than capturing from the in-memory pick, so
    # the receipt carries the stored id and the stored values — the same
    # source the backfill uses, which is what keeps the two paths
    # byte-identical. BACK/FADE only; a PASS is not a published play.
    # Never raises: capture() swallows its own errors, and the try/except
    # is here so a receipts problem can never cost the slate its reads.
    try:
        from public_receipt import capture as _capture, prop_jerry_rows as _pj_rows
        for gd in game_dates:
            for s in sports:
                r = requests.get(
                    f'{SUPABASE_URL}/rest/v1/prop_jerry_reads',
                    headers=H_READ,
                    params={'select': 'id,sport,game_id,game_date,player_name,'
                                      'prop_type,direction,prop_line,conviction,'
                                      'book_odds,call_verdict',
                            'sport': f'eq.{s}', 'game_date': f'eq.{gd}',
                            'call_verdict': 'in.(BACK,FADE)', 'limit': '2000'},
                    timeout=60)
                if r.status_code not in (200, 206):
                    print(f'  ⚠ receipts (prop_jerry) {s} {gd}: read-back '
                          f'{r.status_code} — not captured')
                    continue
                rows = _pj_rows(r.json() or [], s)
                if not rows:
                    continue
                res = _capture(rows, surface='prop_jerry')
                print(f'  receipts (prop_jerry) {s} {gd}: '
                      f"written={res.get('written')} failed={res.get('failed')} "
                      f"skipped={res.get('skipped')}")
    except Exception as _e:                                    # noqa: BLE001
        print(f'  ⚠ prop_jerry receipt capture unavailable '
              f'({type(_e).__name__}: {_e}) — reads are unaffected')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--force', action='store_true')
    p.add_argument('--sport', help='MLB only for now; others when their pipelines ship')
    p.add_argument('--date')
    p.add_argument('--limit', type=int)
    # 2026-08-22: --tier-gate caps LLM narration to specified tiers only.
    # Default (no flag) preserves legacy behavior — every non-SKIP prop gets
    # a Claude call (~332 calls/night = ~25 min). With --tier-gate PRIME,STRONG
    # only card-worthy props get LLM prose (~61 calls = ~4 min). Below-gate
    # props still get graded and scored — they just skip the LLM narration
    # step (their tier + conviction + signals dict is already the pick).
    # Post-launch: pair with render_prop_template.py to fill deterministic
    # short_read for the skipped props so app renders cleanly.
    p.add_argument('--tier-gate', help='Comma-separated tiers to synthesize (e.g. PRIME,STRONG). Others skipped.')
    p.add_argument('--days', type=int, default=1,
                   help='0 = derive the window from the dates that actually '
                        'have props (recommended for NFL, whose slate sits a '
                        'different distance from today depending on the day of '
                        'week). Otherwise: iterate the next N game_dates from --date (or today). '
                        'Use --days 3 to cover Sat cron + Sun/Mon slates in one invocation.')
    args = p.parse_args()
    gate = None
    if args.tier_gate:
        gate = {t.strip().upper() for t in args.tier_gate.split(',') if t.strip()}
    main(force=args.force, sport=args.sport, game_date=args.date,
         limit=args.limit, tier_gate=gate, days=args.days)
