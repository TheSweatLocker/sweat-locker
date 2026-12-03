# -*- coding: utf-8 -*-
"""Parse OddsCrowd's PER-MARKET public/money block from a game-preview page.

What we were storing instead: `ncaab_game_context.oddscrowd_snapshot` carries
`"source": "so"` -- a different vendor, relabelled. Correlation of our stored
spread money% against OddsCrowd's own spread money% is +0.099 on n=50, and the
divergence SIGN is inverted on the games checked by hand (Coppin St: ours
money 80 / bets 66 = +14 "boost"; OddsCrowd bets 73 / money 58 = -15).

The real block sits between 'Public Money' and 'Line Movement' and holds SIX
entries in page order: away ML, home ML, away spread, home spread, Over, Under.
Each entry is  [marker]  N% bets  [N% money]  +/-N% diff , where the marker is
'<line> spread' or 'Over|Under <line> total' and the ML pair carries none.

`diff` is money - bets, so money is derivable where the page omits it
(Coppin ML: 16 bets, -16 diff -> 0 money). Both are kept and cross-checked.
Each market's two sides must sum to ~100 on BOTH bets and money or the market
is dropped -- a half-matched pair would be an invented split.
"""
import re
import sys

ENTRY = re.compile(
    r'(?:(?P<sp>[+-][\d.]+)\s*\n\s*spread|'
    r'(?P<ou>Over|Under)\s*\n\s*(?P<ouline>[\d.]+)\s*\n\s*total)?'
    r'\s*(?P<bets>\d{1,3})%\s*\n\s*bets'
    r'(?:\s*\n\s*(?P<money>\d{1,3})%\s*\n\s*money)?'
    r'\s*\n\s*(?P<diff>[+-]\d{1,3})%\s*\n\s*diff', re.I)
SUM_LO, SUM_HI = 90, 110


def parse_public_money(text):
    """-> {'ml': {...}, 'rl': {...}, 'total': {...}} or {} if the block is absent.

    Each market maps to {'away'/'home' (or 'over'/'under'): {bets, money, diff},
    'line': float|None}.
    """
    i = text.find('Public Money')
    if i == -1:
        return {}
    j = text.find('Line Movement', i)
    block = text[i:j if j > i else i + 2500]
    ents = []
    for m in ENTRY.finditer(block):
        bets = int(m.group('bets'))
        diff = int(m.group('diff'))
        money = int(m.group('money')) if m.group('money') is not None else bets + diff
        # the page prints both on most entries; if they disagree the layout
        # changed and the entry is not trustworthy
        if m.group('money') is not None and abs((bets + diff) - money) > 1:
            continue
        ents.append({'bets': bets, 'money': money, 'diff': diff,
                     'spread': m.group('sp'), 'ou': (m.group('ou') or '').lower(),
                     'ouline': m.group('ouline')})
    out = {}
    ml = [e for e in ents if e['spread'] is None and not e['ou']]
    rl = [e for e in ents if e['spread'] is not None]
    to = [e for e in ents if e['ou']]

    def pair(lst, k1, k2, line=None):
        if len(lst) != 2:
            return None
        a, b = lst
        if not (SUM_LO <= a['bets'] + b['bets'] <= SUM_HI):
            return None
        if not (SUM_LO <= a['money'] + b['money'] <= SUM_HI):
            return None
        return {k1: {x: a[x] for x in ('bets', 'money', 'diff')},
                k2: {x: b[x] for x in ('bets', 'money', 'diff')},
                'line': line}

    p = pair(ml, 'away', 'home')
    if p:
        out['ml'] = p
    if len(rl) == 2:
        try:
            ln = float(rl[0]['spread'])
        except (TypeError, ValueError):
            ln = None
        p = pair(rl, 'away', 'home', ln)
        if p:
            out['rl'] = p
    if len(to) == 2:
        try:
            ln = float(to[0]['ouline'])
        except (TypeError, ValueError):
            ln = None
        p = pair(sorted(to, key=lambda e: 0 if e['ou'] == 'over' else 1),
                 'over', 'under', ln)
        if p:
            out['total'] = p
    return out


if __name__ == '__main__':
    import io
    import json
    from bs4 import BeautifulSoup
    for fp in sys.argv[1:]:
        raw = io.open(fp, encoding='utf-8', errors='replace').read()
        t = BeautifulSoup(raw, 'html.parser').get_text('\n', strip=True)
        print(f'--- {fp}')
        print(json.dumps(parse_public_money(t), indent=1))
