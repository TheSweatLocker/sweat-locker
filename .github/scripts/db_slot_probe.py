#!/usr/bin/env python3
"""db_slot.sh's eyes: how many DB-heavy workflow runs are active right now.

Split out of db_slot.sh so the tie-break arithmetic is testable without a
GitHub runner: feed it a fixture on stdin with --stdin and it prints the same
line it would print live. See _test_db_slot.py.

Prints exactly one line:  <others>|<ahead>|<names>
  others : heavy runs in progress, EXCLUDING this run
  ahead  : how many of those started before this run (run ids increase
           monotonically, so this is an age rank)
  names  : display names, for the log

Exit 2 means "could not tell" and db_slot.sh fails open on it.
"""
import json
import os
import sys
import urllib.error
import urllib.request

# Heavy set by workflow FILE name. Membership rule: in-job p90 >= 10 min,
# measured from workflow_heartbeat start/end pairs over 12.4 days.
HEAVY = {
    'mlb_pipeline.yml', 'nightly_cross_sport.yml', 'mlb_grade_overnight.yml',
    'nhl_pipeline.yml', 'nfl_pipeline.yml', 'ncaaf_pipeline.yml',
    'ncaab_pipeline.yml', 'nba_pipeline.yml', 'daily_card.yml',
    'nba_props_refresh.yml',
}


def _get(repo, token):
    url = (f'https://api.github.com/repos/{repo}/actions/runs'
           f'?status=in_progress&per_page=100')
    headers = {
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'sweat-locker-db-slot',
    }
    if token:
        headers['Authorization'] = f'Bearer {token}'
    with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=25) as r:
        return json.load(r)


def fetch(repo, token):
    """Read the in-progress runs, authenticated when we can be.

    The token is OPTIONAL on purpose. This repo is public, so the endpoint
    answers anonymously, and that matters: requiring GITHUB_TOKEN to carry
    `actions: read` would mean adding a top-level `permissions:` block to ten
    workflows, and because such a block REPLACES the defaults rather than
    adding to them, it would quietly strip write scopes from the steps in
    those same workflows that commit and push. Not worth it for a read.

    We still prefer the token when present: it raises the rate limit from 60
    requests/hour per IP to 1,000/hour, and runner IPs are shared. If the
    token exists but is not scoped for this read, we retry once anonymously
    rather than give up.
    """
    try:
        return _get(repo, token)
    except urllib.error.HTTPError as e:
        if token and e.code in (401, 403):
            return _get(repo, '')
        raise


def summarize(payload, self_id):
    runs = payload.get('workflow_runs') or []
    heavy = [r for r in runs
             if str(r.get('path', '')).rsplit('/', 1)[-1] in HEAVY]
    others = [r for r in heavy if str(r.get('id')) != str(self_id)]
    try:
        me = int(self_id)
    except (TypeError, ValueError):
        me = 0
    # A run with no usable id cannot be age-ranked, and neither can we rank
    # ourselves without a parseable GITHUB_RUN_ID. Both unknowns count as
    # "ahead", which makes this run wait rather than barge past a job it
    # cannot see the age of. The cap still bounds the wait, and the deadline
    # still fails open, so the conservative read costs at most one poll.
    ahead = sum(1 for r in others
                if not isinstance(r.get('id'), int)
                or me == 0 or r['id'] < me)
    names = ', '.join(str(r.get('name') or '?') for r in others)
    return f'{len(others)}|{ahead}|{names}'


def main():
    self_id = os.environ.get('GITHUB_RUN_ID', '0')
    if '--stdin' in sys.argv:
        print(summarize(json.load(sys.stdin), self_id))
        return 0
    repo = os.environ.get('GITHUB_REPOSITORY', '')
    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN') or ''
    if not repo:
        print('no GITHUB_REPOSITORY', file=sys.stderr)
        return 2
    try:
        print(summarize(fetch(repo, token), self_id))
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        print(f'probe failed: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
