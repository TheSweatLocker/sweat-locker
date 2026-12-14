"""The Sharp's payload must grade from its receipts -- grades, never membership.

WHY. Andy: "fix the sharp grading". After the 12-13 receipts settled and
the Sweat Card correctly read 7-2, `sharp_card_2026-12-13` still showed
all nine items `pending`. Nothing graded it: this file only ever read
`surface=eq.sweat_card`, and `refresh_card_grades.py` -- whose whole job
is mirroring receipt grades onto a card -- has ZERO references to
sharp_card. Measured across 45 days: 44 of 44 Sharp cards carried
ungraded items, i.e. every Sharp card since the surface existed.
"""
import os, sys, json, types
os.environ.setdefault('SUPABASE_URL', 'http://x')
os.environ.setdefault('SUPABASE_KEY', 'x')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reconcile_card_recap_to_receipts as R

FAILS = []


def check(name, ok, extra=''):
    print(f'  {"PASS" if ok else "FAIL"}  {name}{(" :: " + str(extra)) if not ok else ""}')
    if not ok:
        FAILS.append(name)


class _Resp:
    def __init__(self, payload, code=200):
        self._p, self.status_code = payload, code

    def json(self):
        return self._p


def drive(items, receipts, owner=True, apply=False):
    """Run run_date_sharp against stubbed HTTP. Returns (written_blob, rc)."""
    blob = {'items': [dict(i) for i in items], 'count': len(items)}
    if owner:
        blob['_owner_curated'] = {'by': 'Andy', 'n': len(items)}
    state = {'written': None}

    def _get(url, headers=None, params=None, timeout=None):
        if 'jerry_cache' in url:
            if state['written'] is not None and params.get('select') == 'data':
                return _Resp([{'data': state['written']}])
            return _Resp([{'cache_key': 'sharp_card_2026-12-13',
                           'data': blob}])
        return _Resp(receipts)

    def _patch(url, headers=None, params=None, json=None, timeout=None):
        state['written'] = json['data']
        return _Resp([{'data': json['data']}])

    R.requests = types.SimpleNamespace(get=_get, patch=_patch)
    rc = R.run_date_sharp('2026-12-13', apply)
    return state['written'], rc


def rcpt(label, result, rid, market='spread'):
    return {'id': rid, 'pick_label': label, 'result': result,
            'market': market, 'audit': {'declared_by': 'Andy'}}


print('=== grades are mirrored onto items ===')
w, rc = drive([{'pick': 'USC +6.5'}, {'pick': 'KC -2.5'}],
              [rcpt('USC +6.5', 'WIN', 1), rcpt('KC -2.5', 'LOSS', 2)],
              apply=True)
got = {i['pick']: i.get('result') for i in (w or {}).get('items', [])}
check('a Win and a Loss both land', got == {'USC +6.5': 'Win', 'KC -2.5': 'Loss'}, got)
check('the receipt id is recorded on the item',
      all(i.get('_grade_from_receipt') for i in (w or {}).get('items', [])))
check('rc is 0 when the read-back matches', rc == 0, rc)

print('\n=== MEMBERSHIP IS NEVER CHANGED -- the B348 defect, from this side ===')
w, _ = drive([{'pick': 'USC +6.5'}],
             [rcpt('USC +6.5', 'WIN', 1), rcpt('CLE ML', 'WIN', 2, 'ml')],
             apply=True)
labels = [i['pick'] for i in (w or {}).get('items', [])]
check('a receipt with no item is NOT added to the card',
      labels == ['USC +6.5'], labels)
check('...on an ENGINE card either, not just a curated one',
      [i['pick'] for i in (drive([{'pick': 'USC +6.5'}],
                                 [rcpt('USC +6.5', 'WIN', 1),
                                  rcpt('CLE ML', 'WIN', 2, 'ml')],
                                 owner=False, apply=True)[0]
        or {}).get('items', [])] == ['USC +6.5'])

print('\n=== a VOID receipt decides nothing ===')
w, _ = drive([{'pick': 'USC +6.5'}], [rcpt('USC +6.5', 'Void', 1)], apply=True)
check('a void leaves the item pending, it does not write "Void"',
      w is None, w)

print('\n=== an already-decided item is never overwritten ===')
w, _ = drive([{'pick': 'USC +6.5', 'result': 'Loss'}],
             [rcpt('USC +6.5', 'WIN', 1)], apply=True)
check('a stored Loss is not flipped to Win by a later read', w is None, w)

print('\n=== pending spellings are all recognised ===')
for spelling in (None, '', 'Pending', 'pending', 'None', 'null'):
    w, _ = drive([{'pick': 'USC +6.5', 'result': spelling}],
                 [rcpt('USC +6.5', 'WIN', 1)], apply=True)
    got = (w or {}).get('items', [{}])[0].get('result')
    check(f'result={spelling!r} is treated as pending', got == 'Win', got)

print('\n=== nothing to do is not an error ===')
w, rc = drive([{'pick': 'USC +6.5', 'result': 'Win'}],
              [rcpt('USC +6.5', 'WIN', 1)], apply=True)
check('already graded -> no write, rc 0', w is None and rc == 0, (w, rc))
check('_PENDING matches refresh_card_grades exactly',
      R._PENDING == ('', 'pending', 'none', 'null'), R._PENDING)

print('\n=== label matching is the same normaliser the card uses ===')
w, _ = drive([{'label': 'USC +6.5'}], [rcpt('usc  +6.5', 'WIN', 1)],
             apply=True)
check("an item keyed on `label` (not `pick`) still matches, case/space-insensitively",
      (w or {}).get('items', [{}])[0].get('result') == 'Win', w)

print('\n=== dry run writes nothing ===')
w, rc = drive([{'pick': 'USC +6.5'}], [rcpt('USC +6.5', 'WIN', 1)], apply=False)
check('--dry-run leaves the payload alone', w is None and rc == 0, (w, rc))

print(f"\n{'ALL PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
