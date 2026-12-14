#!/usr/bin/env python3
"""The factor-doc template, shared by every sport's board.

Andy opens the factor doc as a PUBLISHED claude.ai artifact, and until
2026-12-14 only NCAAB looked like one: build_game_snapshot_page.py carried
the whole template as a single CSS_HEAD string, so the NBA, NFL and NHL
boards shipped with plainer styling and read as a different product.

This module holds that template ONCE. The CSS below was extracted verbatim
from build_game_snapshot_page.py, which now imports it -- byte-identical
output on the NCAAB doc is the test that the extraction was faithful.
Copying 200 lines of CSS into four files would have guaranteed four
divergent docs within a fortnight.

What is parameterised: the <title> and the claude:search description, which
the artifact host REQUIRES immediately after <title>. Everything else --
fonts, the light/dark variable blocks, .game / .cols / table.st / .win --
is identical across sports on purpose, because the point is that a reader
moving from the NCAAB doc to the NHL doc reads the same shapes.
"""
from __future__ import annotations

#: Everything before <title>.
_PRE = '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
#: The comment block that must sit between <title> and the claude:search tag.
_CMT = '\n<!-- claude:search is REQUIRED by the artifact host and must sit right\n     after <title>. It is emitted here, not pasted into the output each\n     morning, because this page is published daily and a hand step in a\n     daily loop is a step that gets skipped. Names no team, player or\n     slate -- those change every day and the tag must stay true. -->\n'
#: Fonts, <style> and the opening <body>.
_TAIL = '\n<link rel="preconnect" href="https://fonts.googleapis.com">\n<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Zilla+Slab:wght@500;600;700&family=Source+Sans+3:wght@400;600;700&family=IBM+Plex+Mono:wght@400;500;600&display=swap">\n<style>\n  :root {\n    --ground:#EFF1F2; --surface:#FFFFFF; --sunk:#E8ECEE;\n    --ink:#131B1F; --ink-soft:#4E6068; --faint:#7B8A91;\n    --rule:#D4DCDF; --rule-soft:#E6EBED;\n    --accent:#1B5E7E;\n    --good:#0C6549; --good-bg:#DEEEE7;\n    --lose:#9C2A2A;\n    --warn:#8A5712; --warn-bg:#F7EFDC;\n    --mono:\'IBM Plex Mono\',ui-monospace,Consolas,monospace;\n    --body:\'Source Sans 3\',system-ui,\'Segoe UI\',sans-serif;\n    --disp:\'Zilla Slab\',Georgia,serif;\n  }\n  @media (prefers-color-scheme: dark) {\n    :root:not([data-theme="light"]) {\n      --ground:#101718; --surface:#182125; --sunk:#141D20;\n      --ink:#E9EFF0; --ink-soft:#A1B2B9; --faint:#78888F;\n      --rule:#2B393E; --rule-soft:#222E32;\n      --accent:#6AB4CF;\n      --good:#4CC093; --good-bg:#143029;\n      --lose:#E08484;\n      --warn:#DBA850; --warn-bg:#2F2716;\n    }\n  }\n  :root[data-theme="dark"] {\n    --ground:#101718; --surface:#182125; --sunk:#141D20;\n    --ink:#E9EFF0; --ink-soft:#A1B2B9; --faint:#78888F;\n    --rule:#2B393E; --rule-soft:#222E32;\n    --accent:#6AB4CF;\n    --good:#4CC093; --good-bg:#143029;\n    --lose:#E08484;\n    --warn:#DBA850; --warn-bg:#2F2716;\n  }\n  *,*::before,*::after { box-sizing:border-box; }\n  body { margin:0; background:var(--ground); color:var(--ink);\n    font-family:var(--body); font-size:17px; line-height:1.5;\n    padding-inline:20px; }\n  .wrap { max-width:1140px; margin-inline:auto; }\n  header.top { padding-block:40px 20px; border-bottom:2px solid var(--ink); }\n  .eyebrow { font-family:var(--mono); font-size:.72rem; letter-spacing:.14em;\n    text-transform:uppercase; color:var(--accent); margin:0 0 10px; }\n  h1 { font-family:var(--disp); font-weight:700;\n    font-size:clamp(2rem,5vw,2.9rem); line-height:1.07; margin:0 0 12px;\n    text-wrap:balance; }\n  .dek { margin:0; max-width:62ch; color:var(--ink-soft); font-size:1.05rem; }\n  .note { margin:20px 0 0; padding:15px 17px; background:var(--surface);\n    border-left:3px solid var(--accent); font-size:.95rem;\n    color:var(--ink-soft); max-width:none; }\n  .note b { color:var(--ink); }\n  .note code { font-family:var(--mono); font-size:.88em; }\n  .warn { margin:20px 0 0; padding:15px 17px; background:var(--warn-bg);\n    border-left:3px solid var(--warn); font-size:.95rem;\n    color:var(--ink); max-width:none; }\n  .warn b { color:var(--ink); font-weight:700; }\n  .sub { font-family:var(--mono); font-size:.72rem; letter-spacing:.08em;\n    text-transform:uppercase; color:var(--faint); margin:0 0 7px; }\n  h2 { font-family:var(--disp); font-weight:600; font-size:1.5rem;\n    margin:44px 0 10px; text-wrap:balance; }\n\n  .game { background:var(--surface); border:1px solid var(--rule);\n    padding:22px 22px 20px; margin:24px 0; }\n  .game header { display:flex; align-items:baseline; gap:10px 14px;\n    flex-wrap:wrap; margin-bottom:12px; }\n  .game .tip { font-family:var(--mono); font-size:.78rem; color:var(--accent);\n    letter-spacing:.05em; }\n  .game h3 { font-family:var(--disp); font-size:1.42rem; font-weight:600;\n    margin:0; }\n  .game .at { color:var(--faint); font-weight:400; font-size:.76em; }\n  .neu { font-family:var(--mono); font-size:.62rem; text-transform:uppercase;\n    letter-spacing:.08em; color:var(--warn); border:1px solid var(--warn);\n    padding:1px 5px; }\n  .snap { font-size:1.08rem; margin:0 0 9px; max-width:80ch;\n    line-height:1.52; }\n  .mkt, .venue { font-size:.96rem; color:var(--ink-soft); margin:0 0 9px;\n    max-width:80ch; }\n  .venue { padding-bottom:15px; border-bottom:1px solid var(--rule-soft);\n    margin-bottom:17px; }\n  .mkt b, .snap b, .venue b { color:var(--ink); font-weight:700; }\n\n  .cols { display:grid; gap:22px 28px; grid-template-columns:1.3fr 1fr;\n    align-items:start; }\n  @media (max-width:860px) { .cols { grid-template-columns:1fr; } }\n  .statwrap { min-width:0; overflow-x:auto; }\n  table.st { width:100%; border-collapse:collapse; font-size:.94rem; }\n  table.st thead th { text-align:left; font-size:.82rem; font-weight:700;\n    color:var(--ink); padding:0 9px 8px 0; border-bottom:2px solid var(--rule);\n    white-space:nowrap; }\n  table.st thead th:nth-child(2), table.st thead th:nth-child(3) {\n    text-align:right; }\n  table.st thead th:last-child { text-align:left; color:var(--faint);\n    font-weight:400; font-family:var(--mono); font-size:.66rem;\n    text-transform:uppercase; letter-spacing:.07em; }\n  .q2 { display:block; font-family:var(--mono); font-size:.62rem;\n    font-weight:400; color:var(--faint); text-transform:uppercase;\n    letter-spacing:.07em; }\n  table.st th { text-align:left; font-weight:400; color:var(--ink-soft);\n    padding:6px 9px 6px 0; }\n  table.st td { padding:6px 9px 6px 0;\n    border-bottom:1px solid var(--rule-soft);\n    font-family:var(--mono); font-variant-numeric:tabular-nums;\n    text-align:right; white-space:nowrap; }\n  table.st td.who { text-align:left; font-family:var(--body);\n    color:var(--accent); font-weight:600; white-space:normal;\n    font-size:.88rem; }\n  table.st td.win { background:var(--good-bg); color:var(--good);\n    font-weight:700; }\n  table.st tr.sec td { font-family:var(--mono); font-size:.68rem;\n    letter-spacing:.1em; text-transform:uppercase; color:var(--faint);\n    padding:18px 0 6px; border-bottom:1px solid var(--rule);\n    text-align:left; }\n  table.st tbody tr:first-child td { padding-top:8px; }\n  table.st tr.tonight th { color:var(--ink); }\n  .gm { color:var(--faint); font-size:.82em; font-family:var(--body); }\n\n  .side { min-width:0; }\n  .cap { font-family:var(--mono); font-size:.68rem; letter-spacing:.09em;\n    text-transform:uppercase; color:var(--faint); margin:0 0 7px;\n    font-weight:500; }\n  .side .cap:not(:first-child) { margin-top:20px; }\n  table.bn { width:100%; border-collapse:collapse; font-size:.88rem; }\n  table.bn th { text-align:left; font-weight:400; color:var(--ink-soft);\n    padding:5px 9px 5px 0; }\n  table.bn td { padding:5px 9px 5px 0;\n    border-bottom:1px solid var(--rule-soft); vertical-align:top; }\n  table.bn td.bl { font-family:var(--mono);\n    font-variant-numeric:tabular-nums; white-space:nowrap; }\n  table.bn td:nth-child(3) { color:var(--ink-soft); font-size:.9em; }\n  .gain { color:var(--good); } .lose { color:var(--lose); }\n  .sig { padding:11px 13px; margin:0 0 13px; font-size:.92rem;\n    border-left:3px solid var(--rule); background:var(--sunk); }\n  .sig.hot { border-left-color:var(--good); background:var(--good-bg); }\n  .sig.warm { border-left-color:var(--accent); }\n  .sig.cool { border-left-color:var(--rule); }\n  .sig b { color:var(--ink); }\n  table.lx { width:100%; border-collapse:collapse; font-size:.88rem;\n    margin:14px 0; }\n  table.lx th { text-align:left; font-family:var(--mono); font-size:.65rem;\n    letter-spacing:.07em; text-transform:uppercase; color:var(--faint);\n    font-weight:500; padding:0 10px 7px 0;\n    border-bottom:1px solid var(--rule); }\n  table.lx th.n, table.lx td.n { text-align:right; font-family:var(--mono);\n    font-variant-numeric:tabular-nums; white-space:nowrap; }\n  table.lx td { padding:7px 10px 7px 0;\n    border-bottom:1px solid var(--rule-soft); vertical-align:top; }\n  table.lx tr.keep td { background:var(--good-bg); }\n  table.lx tr.keep td:first-child { color:var(--good); }\n  table.lx tr.dead td:first-child { color:var(--faint); }\n  .scroll { overflow-x:auto; }\n  .flow { margin:.45rem 0 0; font-size:.86rem; line-height:1.5; }\n  .ok-pill, .warn-pill { font-family:var(--mono); font-size:.66rem;\n    padding:1px 5px; border-radius:2px; white-space:nowrap;\n    display:inline-block; margin-top:3px; }\n  .ok-pill { background:var(--good-bg); color:var(--good); }\n  .warn-pill { background:var(--warn-bg); color:var(--warn); }\n  .ml { font-family:var(--mono); font-size:.9rem; margin:0;\n    font-variant-numeric:tabular-nums; }\n  .ours, .eng { font-size:.9rem; margin:0 0 9px; color:var(--ink-soft);\n    max-width:none; }\n  .ours b, .eng b { color:var(--ink); }\n\n  .ogrid { display:grid; gap:14px;\n    grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); }\n  .ogame { background:var(--surface); border:1px solid var(--rule);\n    padding:16px 17px; }\n  .ogame.good { border-color:var(--good); border-width:2px; }\n  .ogame header { display:flex; align-items:baseline; gap:10px;\n    margin-bottom:7px; flex-wrap:wrap; }\n  .ogame .sp { font-family:var(--mono); font-size:.64rem;\n    letter-spacing:.1em; color:var(--accent); border:1px solid var(--accent);\n    padding:1px 5px; }\n  .ogame h4 { font-family:var(--disp); font-size:1.12rem; font-weight:600;\n    margin:0; }\n  .ogame .at { color:var(--faint); font-weight:400; font-size:.8em; }\n  .oline { font-size:.9rem; margin:0 0 7px; color:var(--ink-soft);\n    max-width:none; }\n  .oline b { color:var(--ink); }\n  .opick { font-size:.9rem; margin:0 0 7px; max-width:none; }\n  .onote { font-size:.88rem; color:var(--ink-soft); margin:0;\n    max-width:none; }\n\n  footer { border-top:2px solid var(--ink); margin-top:40px;\n    padding-block:18px 44px; font-size:.82rem; color:var(--faint);\n    font-family:var(--mono); }\n  footer p { max-width:84ch; }\n</style>\n</head>\n<body>\n'

#: The NCAAB description, kept so build_game_snapshot_page.py emits exactly
#: what it emitted before this module existed.
NCAAB_SEARCH = "A game-by-game betting snapshot for one night's college basketball slate. Each game shows the market line and total, team form and record splits, efficiency ratings, tempo, strength of schedule, rest, money-flow splits where captured, and the engine's own read with its tier. Used to hand-curate the daily card before anything is published. Reads as a dense analyst work-up or a scouting sheet, one section per fixture."

#: Per-sport claude:search descriptions. Each names no team, player or
#: slate -- those change daily and the tag has to stay true -- and each
#: describes what THAT sport's doc actually contains, because a description
#: copied across sports would advertise columns the page does not have.
SEARCH = {
    'NCAAB': NCAAB_SEARCH,
    'NBA': (
        "A game-by-game betting snapshot for one night's NBA slate. Each "
        "game shows the market line and total, team form and record splits, "
        "offensive and defensive efficiency, pace, rest and schedule spots, "
        "money-flow splits where captured, and model projections against "
        "the closing number. Used to hand-curate the daily card before "
        "anything is published. Reads as a dense analyst work-up or a "
        "scouting sheet, one section per fixture."),
    'NFL': (
        "A game-by-game betting snapshot for one week's NFL slate. Each "
        "game shows the market spread and total, team form from final "
        "scores, pass and rush EPA for and allowed, sacks, takeaways, "
        "rest, money-flow splits where captured, and model projections "
        "against the closing number. Used to hand-curate the weekly card "
        "before anything is published. Reads as a dense analyst work-up or "
        "a scouting sheet, one section per fixture."),
    'NCAAF': (
        "A game-by-game betting snapshot for one day's college football "
        "slate, bowl season included. Each game shows the market spread "
        "and total, SP+ and talent ratings, offensive and defensive EPA "
        "per play, yards and efficiency splits, turnover margin, line-of-"
        "scrimmage weight, weather, money-flow splits where captured, and "
        "model projections against the closing number. Used to hand-curate "
        "the card before anything is published. Reads as a dense analyst "
        "work-up or a scouting sheet, one section per fixture."),
    'NHL': (
        "A game-by-game betting snapshot for one night's NHL slate. Each "
        "game shows the puck line and total, confirmed or projected "
        "starting goaltenders with their save percentages, expected goals "
        "for and against per sixty, high-danger chances, power play and "
        "penalty kill, rest and back-to-back spots, money-flow splits "
        "where captured, and model projections against the closing number. "
        "Used to hand-curate the daily card before anything is published. "
        "Reads as a dense analyst work-up or a scouting sheet, one section "
        "per fixture."),
}


def css_head(title: str, search: str) -> str:
    """The document from <!doctype html> through the opening <body>.

    `search` is mandatory and must be non-empty: the artifact host requires
    the claude:search tag, and emitting an empty one is worse than failing
    here, because the page publishes and is simply not findable.
    """
    if not title or not str(title).strip():
        raise ValueError('a factor doc needs a <title>')
    if not search or not str(search).strip():
        raise ValueError(
            'claude:search content is required by the artifact host -- '
            'pass SEARCH[sport] rather than an empty string')
    return (_PRE + '<title>' + title + '</title>' + _CMT
            + '<meta name="claude:search" content="' + search + '">' + _TAIL)


def doc_head(sport: str, title: str) -> str:
    """css_head for a sport whose description lives in SEARCH."""
    key = str(sport).upper()
    if key not in SEARCH:
        raise KeyError(
            'no claude:search description for ' + repr(sport) + ' -- add one '
            'to SEARCH rather than letting the page publish without it')
    return css_head(title, SEARCH[key])


def self_test() -> int:
    ok = [0, 0]

    def chk(cond, label):
        ok[1] += 1
        if cond:
            ok[0] += 1
        print('  ' + ('ok  ' if cond else 'FAIL') + ' ' + label)

    h = css_head('Game-By-Game Snapshot', NCAAB_SEARCH)
    chk(h.startswith('<!doctype html>'), 'starts at the doctype')
    chk(h.rstrip().endswith('<body>'), 'ends at the opening <body>')
    between = h.split('</title>', 1)[1].split('<meta name="claude:search"', 1)
    chk(len(between) == 2, 'the claude:search tag is present')
    chk('<link' not in between[0] and '<style' not in between[0],
        'nothing but a comment sits between </title> and claude:search')
    chk(h.count('claude:search') == 2,
        'claude:search appears twice -- the explaining comment and the tag')

    for sp in ('NCAAB', 'NBA', 'NFL', 'NHL'):
        d = SEARCH[sp]
        chk(bool(d.strip()), sp + ' has a claude:search description')
        chk(len(d) < 600, sp + ' description is under 600 chars '
                          + '(' + str(len(d)) + ')')
        chk('"' not in d, sp + ' description has no raw quote to break the '
                               'attribute')

    for bad in ('', '   ', None):
        try:
            css_head('T', bad)
            chk(False, 'empty search ' + repr(bad) + ' must raise')
        except ValueError:
            chk(True, 'empty claude:search ' + repr(bad) + ' raises rather '
                      'than publishing an unfindable page')
    try:
        doc_head('CRICKET', 'x')
        chk(False, 'an unknown sport must raise')
    except KeyError:
        chk(True, 'an unknown sport raises instead of silently omitting')

    chk('Zilla+Slab' in h and 'IBM+Plex+Mono' in h, 'the doc fonts are loaded')
    chk('prefers-color-scheme' in h, 'the dark-mode block survived extraction')
    chk('table.st td.win' in h, 'the .win cell rule survived extraction')
    chk('.game header' in h, 'the .game header rule survived extraction')

    print('\n' + ('ALL PASS' if ok[0] == ok[1]
                  else str(ok[1] - ok[0]) + ' FAILED')
          + ' (' + str(ok[0]) + '/' + str(ok[1]) + ')')
    return 0 if ok[0] == ok[1] else 1


if __name__ == '__main__':
    raise SystemExit(self_test())
