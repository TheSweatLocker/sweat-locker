#!/usr/bin/env python3
"""Detector: a PostgREST select that names a column the table does not have.

WHY THIS EXISTS
---------------
PostgREST answers a request for an absent column with 400 / SQLSTATE 42703
and **fails the WHOLE select** -- one wrong name blanks an entire card. This
repo has shipped that bug at least four times (see the dated comments at
app/index.tsx:6153 and :10783, the 2026-09-07 NFL close_home_ml fix, and the
2026-12-22 nfl/nba `result` + mlb `updated_at` burst that put ~700 errors in
the Postgres log in 80 seconds).

It is invisible on read: the name looks plausible, the query returns 400
instantly, and callers that swallow the error render an empty surface rather
than crashing. So it needs a detector, not a convention.

HOW IT DECIDES
--------------
Association between table and select is SYNTACTIC, via the Python AST, not a
text window. An earlier text-window version of this check produced 72
"findings" on production files of which every one inspected was a neighbouring
table's select or a bare variable name (`select`, `sel`, `MLB_EXTRA_SELECT`) --
a detector that cries wolf is worse than none, so this one only reports a
(table, column) pair when both are string literals in the same call.

That means it is deliberately INCOMPLETE: a select built from a variable or
concatenated across lines is skipped and counted in `skipped_dynamic`. Read
that number -- it is the detector's blind spot, not a clean bill of health.

Exit 1 = at least one phantom column. Exit 0 = none found in covered sites.
"""
import argparse
import ast
import os
import pathlib
import re
import sys

import requests

HERE = pathlib.Path(__file__).resolve().parent
for _p in (HERE / '.env', HERE.parent / '.env'):
    if _p.exists():
        try:
            from dotenv import load_dotenv
            load_dotenv(_p, override=False)
        except ImportError:
            pass

SB = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY') or '')
H = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}

REST = re.compile(r'rest/v1/([a-zA-Z0-9_]+)')
# a PostgREST column token; `*`, embeds and casts are not simple columns
COL_OK = re.compile(r'^[a-z_][a-z0-9_]*$')

# PostgREST aggregates/keywords that are legal in a select but are not
# columns. `select=count` returns [{"count": N}] and must not be flagged --
# an earlier run reported watchdogs.py:629 and :637 for exactly this and both
# were verified 200 against the live API.
NOT_A_COLUMN = {'count', 'sum', 'avg', 'min', 'max'}

_schema_cache: dict[str, set] = {}


def live_columns(table):
    """Column set for a table, read from a live row. Empty set = unknown."""
    if table in _schema_cache:
        return _schema_cache[table]
    cols = set()
    try:
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                         params={'select': '*', 'limit': 1}, timeout=30)
        if r.status_code == 404:
            # not a table at all -- the helper-call idiom below can match a
            # first argument that is not a table name. Silently not-a-table.
            cols = None
        elif r.status_code == 200:
            rows = r.json()
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                cols = set(rows[0].keys())
    except requests.RequestException:
        cols = set()
    _schema_cache[table] = cols
    return cols


def _str(node):
    """The literal str a node holds, or None if it is not a plain literal."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    # an f-string is usable only when every piece is literal
    if isinstance(node, ast.JoinedStr):
        out = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                out.append(v.value)
            else:
                return None
        return ''.join(out)
    return None


def _table_from_node(node):
    """Table name if the node is a REST URL, even an f-string with a {host}."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        m = REST.search(node.value)
        return m.group(1) if m else None
    if isinstance(node, ast.JoinedStr):
        # keep only the literal chunks: f'{SB}/rest/v1/foo' still yields foo
        lit = ''.join(v.value for v in node.values
                      if isinstance(v, ast.Constant)
                      and isinstance(v.value, str))
        m = REST.search(lit)
        return m.group(1) if m else None
    return None


def _select_from_kwargs(call):
    """The select string from params={'select': '...'}, or None."""
    for kw in call.keywords:
        if kw.arg != 'params' or not isinstance(kw.value, ast.Dict):
            continue
        for k, v in zip(kw.value.keys, kw.value.values):
            if _str(k) == 'select':
                return _str(v), (v is not None and _str(v) is None)
    return None, False


def sites_in(path):
    """Yield (line, table, select_str, dynamic_flag) for one file."""
    try:
        tree = ast.parse(path.read_text(encoding='utf-8', errors='replace'))
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fname = ''
        if isinstance(node.func, ast.Attribute):
            fname = node.func.attr
        elif isinstance(node.func, ast.Name):
            fname = node.func.id

        # --- idiom A: requests.get(f'{SB}/rest/v1/tbl', params={'select':...})
        if node.args:
            tbl = _table_from_node(node.args[0])
            if tbl:
                sel, dyn = _select_from_kwargs(node)
                if sel is None:
                    # select may be inline in the URL: ...?select=a,b
                    url = _str(node.args[0]) or ''
                    m = re.search(r'select=([a-zA-Z0-9_,\.\*]+)', url)
                    if m:
                        sel = m.group(1)
                if sel:
                    yield node.lineno, tbl, sel, False
                else:
                    yield node.lineno, tbl, None, True
                continue

        # --- idiom B: page('tbl', 'a,b,c') / _get('tbl', 'a,b') helpers
        if fname in {'page', '_get', 'get', 'fetch', '_page'} and len(node.args) >= 2:
            tbl = _str(node.args[0])
            sel = _str(node.args[1])
            if tbl and COL_OK.match(tbl):
                if sel:
                    yield node.lineno, tbl, sel, False
                else:
                    yield node.lineno, tbl, None, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=str(HERE.parent))
    ap.add_argument('--include-scratch', action='store_true',
                    help='also scan gitignored _*.py scratch files')
    ap.add_argument('--table', default=None, help='restrict to one table')
    a = ap.parse_args()
    if not SB or not KEY:
        print('FATAL: SUPABASE_URL / key not in env', file=sys.stderr)
        return 2

    root = pathlib.Path(a.root)
    skip = {'node_modules', '.git', '.expo', 'dist', 'build',
            '__pycache__', '.venv'}
    findings, covered, skipped_dynamic, unknown_tables = [], 0, 0, set()

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for fn in sorted(filenames):
            if not fn.endswith('.py'):
                continue
            if fn.startswith('_') and not a.include_scratch:
                continue
            p = pathlib.Path(dirpath) / fn
            if p.name == pathlib.Path(__file__).name:
                continue
            for line, tbl, sel, dyn in sites_in(p):
                if a.table and tbl != a.table:
                    continue
                if dyn or sel is None:
                    skipped_dynamic += 1
                    continue
                cols = [c.strip() for c in sel.split(',') if c.strip()]
                cols = [c for c in cols
                        if COL_OK.match(c) and c not in NOT_A_COLUMN]
                if not cols:
                    continue
                live = live_columns(tbl)
                if live is None:
                    continue  # not a table; helper-idiom false match
                if not live:
                    # table exists but held no row, so the schema could not be
                    # read from it. Reported, never silently passed.
                    unknown_tables.add(tbl)
                    continue
                covered += 1
                bad = [c for c in cols if c not in live]
                if bad:
                    findings.append((str(p.relative_to(root)), line, tbl, bad))

    print(f'covered select sites (table + columns both literal): {covered}')
    print(f'skipped, select or table not literal:                {skipped_dynamic}')
    if unknown_tables:
        print(f'EXISTING tables with no readable row '
              f'(schema unknown, NOT checked): '
              f'{len(unknown_tables)}')
        for t in sorted(unknown_tables):
            print(f'    {t}')
    print()
    if not findings:
        print('PHANTOM COLUMNS: none in covered sites')
        return 0
    print(f'PHANTOM COLUMNS: {len(findings)} site(s) ask for a column that '
          f'does not exist')
    print('(PostgREST 400s the WHOLE select on any one of these)')
    for f, line, tbl, bad in sorted(findings):
        print(f'\n{f}:{line}')
        print(f'    {tbl} has no column: {", ".join(bad)}')
    return 1


if __name__ == '__main__':
    sys.exit(main())
