#!/usr/bin/env python3
"""Verify a built NCAAB factor doc against the DB, cell by cell.

Andy, 2026-12-15: *"verify factro doc has been accurate and trakcing
everythign crorectly"*. Every conclusion drawn off the doc -- and every hand
card read from it -- assumes the rendered numbers are the stored numbers.
This asserts that, and exits 1 on any mismatch so it can run as a detector.

WHAT IT CHECKS, and why it parses the HTML instead of calling the generator
----------------------------------------------------------------------------
Re-running build_game_snapshot_page's own formatter and comparing to itself
proves nothing: a swapped home/away or a wrong column name agrees with
itself perfectly. So this reads the BUILT FILE back and compares each cell
to an independent read of ncaab_game_context, plus -- for records -- to a
recomputation written from the definition rather than from build_forms.

  stat table   every eFG/FTR/TOV/ORB/OE/DE/height/tempo/rest/SOS cell, both
               sides, with a dedicated SWAP detector (does this cell match
               the OTHER team's value?)
  market       tip clock, favourite NAME, spread magnitude, home/road
               phrasing, total, line-move distance AND direction, moneyline
               in away/home print order
  records      won-lost, ATS all, ATS in tonight's role, overs/unders --
               against a from-scratch recomputation
  money flow   per market, the handle/ticket/divergence numbers and which
               team the money is said to be on, vs oddscrowd_snapshot

FOUR PARSER TRAPS, all of which produced false mismatches on the first pass
----------------------------------------------------------------------------
Every one of these reported a defect in the doc that did not exist. They are
the reason this file exists rather than a throwaway script:

 1. TEAM NAMES END IN A PERIOD. "Morehead St." breaks any `(.+?)\\.` capture
    and any split on '. ', which reported 9 false line-move mismatches and
    40 false money-flow mismatches. Anchor on the <b>label</b> markers and
    assert whole sentences are PRESENT; never re-parse prose back out.
 2. ENTITIES. "East Texas A&amp;M" must be unescaped before it will match a
    DB team name, or the card silently finds no context row -- which looks
    like a missing game, not a parser bug.
 3. TRAILING PUNCTUATION. `([\\d.]+)` on "150.5." yields "150.5." and raises
    on float(). Use `(\\d+(?:\\.\\d+)?)`.
 4. A ZERO IS A TELL. The first jerry_cache pass read 0 rows because the key
    is `game_read_<game_id>_<date>`, not `game_read_NCAAB_...`, and a second
    read found 0 narratives because `narrative` is a top-level COLUMN while
    `data` IS the struct -- there is no `data['struct']`. Both printed a
    clean "0 problems". Assert the match count is non-zero first.

NOT a defect, checked and dismissed: the ---SHORT---/---LONG--- markers in
jerry_cache.narrative are the pre-parse stage and are stripped correctly --
0 of 35 reach jerry_reads.short_read/long_read.
"""
from __future__ import annotations
import argparse
import html as _h
import io
import json
import re
import sys

import build_game_snapshot_page as D

#: label in the rendered stat table -> (column stem, decimals shown)
STAT = {
    'Its own shooting, eFG%': ('efg_o', 1),
    'What its defence allows, eFG%': ('efg_d', 1),
    'Free throws drawn, per shot': ('ftr_o', 1),
    'Turnovers given away': ('to_o', 1),
    'Offensive rebounding': ('or_o', 1),
    'Offence rating, points per 100': ('adj_oe', 1),
    'Defence rating, lower is better': ('adj_de', 1),
    'Size, average height': ('avg_ht_in', 1),
    'Pace, possessions per game': ('tempo', 1),
    'Days rest': ('days_rest', 0),
    'Schedule faced so far': ('sos', 2),
    'Resume quality, SoR': ('sor', 2),
}

#: Rank columns rendered as a quiet "#141" suffix beside the rating.
RANK = {'Schedule faced so far': 'sos_rank', 'Resume quality, SoR': 'sor_rank'}


def _txt(x: str) -> str:
    return _h.unescape(re.sub(r'<[^>]+>', ' ', x)).strip()


def _label(x: str) -> str:
    """Row label with its <span class="q2"> sub-label dropped.

    The SOS and SOR rows carry 'rating . rank of 365' as a q2 sub-label, so
    a plain tag-strip yields 'Schedule faced so far rating . rank of 365'
    and every STAT lookup on those rows misses -- which reads as the rows
    being absent rather than renamed.
    """
    return _txt(re.sub(r'<span class="q2">.*?</span>', '', x, flags=re.S))


def _rank(x: str):
    """The '#141' suffix, if the cell carries one."""
    m = re.search(r'#(\d+)', _h.unescape(x))
    return float(m.group(1)) if m else None


def _cellnum(x: str):
    t = _h.unescape(re.sub(r'<[^>]+>', '', x))
    t = (t.replace('"', '').replace('\u2014', '').replace('\xa0', ' ')
          .replace('days', '').replace('%', '').strip())
    m = re.match(r'^-?\d+(\.\d+)?', t)
    return float(m.group(0)) if m else None


def recompute_records(res: list, before: str, season: str, di: set) -> dict:
    """Records written from the definition, NOT from build_forms."""
    rec: dict = {}
    for r in res:
        if str(r.get('season') or '') != season:
            continue
        if str(r.get('game_date') or '') >= before:
            continue
        hs, as_ = r.get('home_score'), r.get('away_score')
        if hs is None or as_ is None:
            continue
        ht, at = r.get('home_team'), r.get('away_team')
        if ht not in di or at not in di:
            continue
        for team, me, opp, is_home in ((ht, hs, as_, True), (at, as_, hs, False)):
            d = rec.setdefault(team, dict(w=0, l=0, aw=0, al=0, ahw=0, ahl=0,
                                          aaw=0, aal=0, ov=0, un=0))
            if me > opp:
                d['w'] += 1
            elif me < opp:
                d['l'] += 1
            cs = D.f(r.get('close_spread'))
            if cs is not None:
                #: NCAAB close_spread is a HOME HANDICAP.
                mar = (hs - as_) + cs
                if abs(mar) > 1e-9:
                    win = (mar > 0) if is_home else (mar < 0)
                    d['aw' if win else 'al'] += 1
                    if is_home:
                        d['ahw' if win else 'ahl'] += 1
                    else:
                        d['aaw' if win else 'aal'] += 1
            ct, tp = D.f(r.get('close_total')), D.f(r.get('total_points'))
            if ct is not None:
                pts = tp if tp is not None else hs + as_
                if abs(pts - ct) > 1e-9:
                    d['ov' if pts > ct else 'un'] += 1
    return rec


def audit(date: str, path: str) -> int:
    s = io.open(path, encoding='utf-8').read()
    ctx_rows = D.plain('ncaab_game_context',
                       {'select': '*', 'game_date': f'eq.{date}',
                        'limit': '400'})
    if not ctx_rows:
        print(f'no ncaab_game_context rows for {date}')
        return 1
    ctx = {(c['away_team'], c['home_team']): c for c in ctx_rows}
    season = str(ctx_rows[0].get('season') or '').strip()
    res = D.page('ncaab_game_results',
                 [('select', 'game_id,game_date,season,home_team,away_team,'
                             'home_score,away_score,close_spread,close_total,'
                             'total_points')], key='game_id')
    di = D.di_teams(res, season)
    rec = recompute_records(res, date, season, di)

    cards = re.findall(r'<article class="game">(.*?)</article>', s, re.S)
    bad: list = []
    n = {'stat': 0, 'rank': 0, 'market': 0, 'record': 0, 'flow': 0}
    matched = 0

    for card in cards:
        m = re.search(r'<h3>(.*?)\s*<span class="at">at</span>\s*(.*?)</h3>',
                      card, re.S)
        if not m:
            continue
        at, ht = (_h.unescape(re.sub(r'<[^>]+>', '', g)).strip()
                  for g in m.groups())
        c = ctx.get((at, ht))
        if c is None:
            bad.append((f'{at} at {ht}', 'card', 'NO CONTEXT ROW', ''))
            continue
        matched += 1
        g = f'{at} at {ht}'
        rows = {_label(t[0]).replace('\u2019', "'"): (t[1], t[2])
                for t in re.findall(
                    r'<tr class="r"><th>(.*?)</th><td[^>]*>(.*?)</td>'
                    r'<td[^>]*>(.*?)</td>', card, re.S)}

        # ---- stat cells, with a swap detector ---------------------------
        for lbl, (ac, hc) in rows.items():
            if lbl not in STAT:
                continue
            stem, dp = STAT[lbl]
            tol = 10 ** -dp / 2 + 1e-9
            for side, shown in (('away', _cellnum(ac)), ('home', _cellnum(hc))):
                want = D.f(c.get(f'{side}_{stem}'))
                if want is None and shown is None:
                    continue
                n['stat'] += 1
                if shown is None or want is None or abs(shown - round(want, dp)) > tol:
                    bad.append((g, f'{lbl} [{side}]', shown, want))
                    continue
                other = D.f(c.get(f'{"home" if side == "away" else "away"}_{stem}'))
                if (other is not None and abs(want - other) > 10 ** -dp
                        and abs(shown - round(other, dp)) < 1e-9):
                    bad.append((g, f'{lbl} [{side}] SWAPPED', shown, want))
            # ---- the national rank printed beside the rating -----------
            if lbl in RANK:
                for side, raw in (('away', ac), ('home', hc)):
                    want_r = D.f(c.get(f'{side}_{RANK[lbl]}'))
                    got_r = _rank(raw)
                    if want_r is None and got_r is None:
                        continue
                    n['rank'] += 1
                    if got_r is None or want_r is None or abs(got_r - round(want_r)) > 1e-9:
                        bad.append((g, f'{lbl} rank [{side}]', got_r, want_r))
                    else:
                        o = D.f(c.get(f'{"home" if side == "away" else "away"}_{RANK[lbl]}'))
                        if (o is not None and abs(want_r - o) > 0.5
                                and abs(got_r - round(o)) < 1e-9):
                            bad.append((g, f'{lbl} rank [{side}] SWAPPED',
                                        got_r, want_r))

        # ---- records vs the from-scratch recomputation ------------------
        d_a, d_h = rec.get(at, {}), rec.get(ht, {})
        for lbl, ka, kh in (
                ('Won-lost', 'w', 'l'),
                ('Against the spread, all games', 'aw', 'al'),
                ('Overs and unders', 'ov', 'un')):
            if lbl not in rows:
                continue
            for team, d, shown in ((at, d_a, _txt(rows[lbl][0])),
                                   (ht, d_h, _txt(rows[lbl][1]))):
                mm = re.match(r'^(\d+)-(\d+)', shown)
                if not mm:
                    continue
                n['record'] += 1
                got = (int(mm.group(1)), int(mm.group(2)))
                want = (d.get(ka, 0), d.get(kh, 0))
                if got != want:
                    bad.append((g, f'{lbl} [{team}]', f'{got[0]}-{got[1]}',
                                f'{want[0]}-{want[1]}'))
        lbl = "Against the spread, in tonight's role"
        if lbl in rows:
            for team, d, shown, ks in ((at, d_a, _txt(rows[lbl][0]), ('aaw', 'aal')),
                                       (ht, d_h, _txt(rows[lbl][1]), ('ahw', 'ahl'))):
                mm = re.match(r'^(\d+)-(\d+)', shown)
                if not mm:
                    continue
                n['record'] += 1
                got = (int(mm.group(1)), int(mm.group(2)))
                want = (d.get(ks[0], 0), d.get(ks[1], 0))
                if got != want:
                    bad.append((g, f'{lbl} [{team}]', f'{got[0]}-{got[1]}',
                                f'{want[0]}-{want[1]}'))

        # ---- market ------------------------------------------------------
        tip = re.search(r'<span class="tip">([^<]*)</span>', card)
        if tip and c.get('game_time_et'):
            n['market'] += 1
            want = D.et_clock(c.get('game_time_et'))
            if tip.group(1).strip() != want:
                bad.append((g, 'tip', tip.group(1).strip(), want))
        mk = re.search(r'<p class="mkt">(.*?)</p>', card, re.S)
        mtxt = _h.unescape(re.sub(r'<[^>]+>', '', mk.group(1))) if mk else ''
        cs, ct = D.f(c.get('close_spread')), D.f(c.get('close_total'))
        os_ = D.f(c.get('open_spread'))
        if cs is not None:
            n['market'] += 1
            wfav = ht if cs < 0 else at
            if f'{wfav} is favoured by {abs(cs):.1f}' not in mtxt:
                fm2 = re.search(r'.{0,40}is favoured by [\d.]+', mtxt)
                bad.append((g, 'favourite/spread',
                            fm2.group(0) if fm2 else 'MISSING',
                            f'{wfav} by {abs(cs):.1f}'))
            if not c.get('is_neutral_site'):
                n['market'] += 1
                loc = 'at home' if cs < 0 else 'on the road'
                if loc not in mtxt:
                    bad.append((g, 'favourite location', mtxt[:50], loc))
        if ct is not None:
            n['market'] += 1
            if not re.search(r'Total is ' + re.escape(f'{ct:.1f}'), mtxt):
                tm = re.search(r'Total is \d+(?:\.\d+)?', mtxt)
                bad.append((g, 'total', tm.group(0) if tm else 'MISSING',
                            f'{ct:.1f}'))
        if cs is not None and os_ is not None and abs(cs - os_) > 1e-9:
            n['market'] += 1
            toward = ht if (cs - os_) < 0 else at
            want = (f'It opened at {abs(os_):.1f} and has moved '
                    f'{abs(cs - os_):.1f} toward {toward}')
            if want not in mtxt:
                om = re.search(r'opened at .{0,60}', mtxt)
                bad.append((g, 'line move', om.group(0) if om else 'MISSING',
                            want))
        hml, aml = D.f(c.get('close_home_ml')), D.f(c.get('close_away_ml'))
        if None not in (hml, aml):
            n['market'] += 1
            ml = re.search(r'<p class="ml">(.*?)</p>', card, re.S)
            nums = re.findall(r'[+-]\d+', _txt(ml.group(1))) if ml else []
            if (len(nums) != 2 or int(nums[0]) != round(aml)
                    or int(nums[1]) != round(hml)):
                bad.append((g, 'moneyline', '/'.join(nums) or 'MISSING',
                            f'{aml:+.0f}/{hml:+.0f}'))

        # ---- money flow --------------------------------------------------
        oc = c.get('oddscrowd_snapshot')
        if isinstance(oc, str):
            try:
                oc = json.loads(oc)
            except (ValueError, TypeError):
                oc = None
        fl = re.search(r'<p class="flow">(.*?)</p>', card, re.S)
        if isinstance(oc, dict):
            for key, lbl in (('rl', 'spread'), ('total', 'total'), ('ml', 'ML')):
                v = oc.get(key)
                if not isinstance(v, dict):
                    continue
                mn, bt, dv = (D.f(v.get('money')), D.f(v.get('bets')),
                              D.f(v.get('div')))
                if mn is None and bt is None:
                    continue
                if not fl:
                    bad.append((g, f'flow {lbl}', 'NO FLOW LINE RENDERED', ''))
                    continue
                #: <b>spread</b> anchors the segment -- prose cannot, because
                #: "Morehead St." contains a period.
                seg = re.search(r'<b>' + re.escape(lbl) + r'</b>(.*?)(?=<b>|$)',
                                fl.group(1), re.S)
                if not seg:
                    bad.append((g, f'flow {lbl}', 'SEGMENT MISSING', ''))
                    continue
                body = _h.unescape(re.sub(r'<[^>]+>', '', seg.group(1)))
                for val, pat, nm in ((mn, r'(\d+)% of handle', 'handle'),
                                     (bt, r'(\d+)% of tickets', 'tickets'),
                                     (dv, r'divergence ([+-]\d+)', 'divergence')):
                    if val is None:
                        continue
                    n['flow'] += 1
                    hit = re.search(pat, body)
                    if not hit or abs(float(hit.group(1)) - round(val)) > 1e-9:
                        bad.append((g, f'flow {lbl} {nm}',
                                    hit.group(1) if hit else 'MISSING',
                                    f'{val:.0f}'))
                pk = str(v.get('pick') or '').upper()
                who = {'HOME': ht, 'AWAY': at}.get(pk) or (pk.title() if pk else None)
                if who:
                    n['flow'] += 1
                    if f'money on {who}' not in body:
                        bad.append((g, f'flow {lbl} side', body[:40],
                                    f'money on {who}'))

    total = sum(n.values())
    print(f'=== factor-doc audit {date} ===')
    print(f'  cards {len(cards)} | context rows {len(ctx_rows)} | '
          f'matched {matched}')
    #: A ZERO IS A TELL -- a parser that matches nothing prints a clean pass.
    if matched == 0 or total == 0:
        print('  !! matched nothing -- the parser is broken, not the doc')
        return 1
    print(f'  assertions: stat {n["stat"]}, rank {n["rank"]}, '
          f'market {n["market"]}, record {n["record"]}, flow {n["flow"]}'
          f'  (total {total})')
    print(f'  MISMATCHES: {len(bad)}')
    for b in bad[:40]:
        print(f'    {str(b[0])[:38]:38s} {str(b[1])[:34]:34s} '
              f'shown [{b[2]}] want [{b[3]}]')
    if len(bad) > 40:
        print(f'    ... and {len(bad) - 40} more')
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--html', required=True,
                    help='the built doc to verify (build it first)')
    a = ap.parse_args()
    return audit(a.date, a.html)


if __name__ == '__main__':
    sys.exit(main())
