"""Live verification: hits every endpoint of a RUNNING server with real urllib requests, as a manager and as a rep.

  python verify_live.py [port] [db]   (server must already be running; loopback only; db = the file that server was started on)

This script is a local test client. It only ever talks to 127.0.0.1. Expected totals are read from the database file
(read-only), so it works on the fictional sample database or on any other build. It assumes the seeded users of load.py
(1 = a manager, 4 and 6 = two different reps) and a database built WITH demo rows (the default).
It writes a few "live verification" rows and soft-deletes them again through the audit/undo endpoint.
"""
import json
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
DB = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent / 'crm.db'
fails = []


def call(path, user=None, body=None, raw=False):
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}', data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json', **({'X-User-Id': str(user)} if user else {})},
                                 method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            d = r.read()
            return r.status, (d if raw else json.loads(d))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def check(label, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + label + (f'  [{detail}]' if detail else ''))
    if not ok:
        fails.append(label)


conn = sqlite3.connect(f'file:{DB.as_posix()}?mode=ro', uri=True)
scope = lambda uid: {r[0] for r in conn.execute(
    "SELECT a.id FROM account a WHERE a.tier<>'Excluded' AND (a.owner_user_id=? OR EXISTS (SELECT 1 FROM account_territory t JOIN assignment s "
    "ON s.territory_id=t.territory_id WHERE t.account_id=a.id AND s.user_id=?))", (uid, uid))}
excluded = {r[0] for r in conn.execute("SELECT id FROM account WHERE tier='Excluded'")}
N_ACCOUNTS = conn.execute("SELECT count(*) FROM account WHERE tier<>'Excluded' AND deleted_at IS NULL").fetchone()[0]
N_USERS = conn.execute('SELECT count(*) FROM app_user WHERE active=1').fetchone()[0]
MGR, REP, OTHER = 1, 4, 6          # a manager, a rep, another rep (ids as seeded by load.py)
rep_scope, other_scope = scope(REP), scope(OTHER)
conn.close()

body_all = b''
for p in ('/', '/app.js', '/style.css', '/states.js'):
    s, b = call(p, raw=True)
    body_all += b
    check(f'GET {p}', s == 200, f'{len(b)} bytes')
check('UI has no external URL', not re.search(rb'https?://', body_all))
check('UI has no dollar amount', not re.search(rb'\$\s*[0-9]', body_all))
s, j = call('/api/users'); check('GET /api/users', s == 200 and len(j['users']) == N_USERS, f"{len(j['users'])} users")
check('no user -> 401', call('/api/accounts')[0] == 401)

seen_text = []
for who, uid in (('manager', MGR), ('rep', REP)):
    mgr = uid == MGR
    s, m = call('/api/meta', uid); check(f'{who}: GET /api/meta', s == 200); seen_text.append(json.dumps(m))
    rows, off, total = [], 0, None
    while total is None or off < total:
        s, j = call(f'/api/accounts?limit=500&offset={off}', uid)
        total = j['total']; rows += j['rows']; off += 500
    seen_text.append(json.dumps(rows))
    ids = {r['id'] for r in rows}
    if mgr:
        check(f'{who}: sees all accounts', len(ids) == N_ACCOUNTS + len(excluded), f'{len(ids)} = {N_ACCOUNTS} + {len(excluded)} Excluded')
    else:
        check(f'{who}: account list == own scope exactly', ids == rep_scope, f'{len(ids)} accounts, {len(ids - rep_scope)} out of scope')
        check(f'{who}: zero Excluded accounts', not (ids & excluded) and call('/api/accounts?tier=Excluded', uid)[1]['total'] == 0)
    for flt in ('q=cigar', 'city=Portland', 'state=VA', 'tier=A', 'tier=O'):
        s, j = call('/api/accounts?limit=500&' + flt, uid)
        check(f'{who}: GET /api/accounts?{flt}', s == 200 and (mgr or {r["id"] for r in j['rows']} <= rep_scope), f"{j['total']} rows")
    terr = next((t for t in m['territories'] if t['accounts'] > 0), None)
    if terr:
        s, j = call(f"/api/accounts?limit=500&territory={terr['id']}", uid)
        check(f"{who}: territory filter ({terr['name']})", s == 200 and j['total'] > 0 and (mgr or {r['id'] for r in j['rows']} <= rep_scope), f"{j['total']} rows")
    # v1 surfaces: dashboard, list views, header search, map, coverage report
    s, dash = call('/api/dashboard', uid); seen_text.append(json.dumps(dash))
    check(f'{who}: GET /api/dashboard', s == 200 and dash['kpi']['accounts'] == (N_ACCOUNTS if mgr else len(rep_scope)) and (mgr or [b['user_id'] for b in dash['books']] == [uid])
          and (mgr or ('review_queue' not in dash and {a['id'] for a in dash['attention']} <= rep_scope)), f"{dash['kpi']['accounts']} accounts, {len(dash['books'])} scorecard row(s)")
    for v, key in (('buying', 'buying'), ('nonext', 'buying_no_next')):
        s, j = call(f'/api/accounts?limit=500&view={v}', uid)
        check(f'{who}: list view {v} == dashboard number', s == 200 and j['total'] == dash['kpi'][key] and (mgr or {r['id'] for r in j['rows']} <= rep_scope), f"{j['total']}")
    s, g = call('/api/search?q=cigar', uid); seen_text.append(json.dumps(g))
    check(f'{who}: GET /api/search', s == 200 and (mgr or ({a['id'] for a in g['accounts']} <= rep_scope and {c['account_id'] for c in g['contacts']} <= rep_scope)), f"{g['accounts_total']} accounts, {len(g['contacts'])} buyers")
    s, mp = call('/api/map', uid)
    check(f'{who}: GET /api/map', s == 200 and mp['total'] == (N_ACCOUNTS if mgr else len(rep_scope)) and not ({p[0] for p in mp['points']} & excluded) and (mgr or {p[0] for p in mp['points']} <= rep_scope),
          f"{len(mp['points'])} pins, {mp['unmapped']} without coordinates")
    s, cov = call('/api/reports/coverage', uid); seen_text.append(json.dumps(cov) if mgr else '')
    check(f'{who}: GET /api/reports/coverage -> {s}', s == (200 if mgr else 403))
    own = sorted(rep_scope)[0]
    s, d = call('/api/accounts/' + own, uid); seen_text.append(json.dumps(d))
    check(f'{who}: GET account detail', s == 200 and all(k in d for k in ('identities', 'contacts', 'notes', 'activities')))
    s1 = call('/api/accounts/' + sorted(other_scope - rep_scope)[0], uid)[0]
    s2 = call('/api/accounts/' + sorted(excluded)[0], uid)[0]
    check(f"{who}: another rep's account -> {s1}, Excluded account -> {s2}", (s1, s2) == ((200, 200) if mgr else (404, 404)))
    s, cal = call(f'/api/calendar?owner={uid}&start=2026-11-23&days=7', uid); seen_text.append(json.dumps(cal))
    acts = [x for d in cal['days'] for x in d['activities']]
    check(f'{who}: calendar week', s == 200 and len(cal['days']) == 7 and all(x['tier_label'] or not x['account_id'] for x in acts)
          and (mgr or all(x['account_id'] in rep_scope for x in acts)), f'{len(acts)} activities, all DEMO={all(x["is_demo"] for x in acts)}')
    s, day = call(f'/api/calendar?owner={uid}&start=2026-11-23&days=1', uid); check(f'{who}: calendar day', s == 200 and len(day['days']) == 1)
    s, cal2 = call(f'/api/calendar?owner={OTHER}&start=2026-11-23&days=7', uid)
    check(f"{who}: other rep's calendar -> {s}", s == (200 if mgr else 403))
    s, b = call(f'/api/callboard?owner={uid}&date=2026-11-23', uid); seen_text.append(json.dumps(b))
    order = [c['tier'] for c in b['calls']]
    check(f'{who}: call board ordered A,B,C,O', s == 200 and order == sorted(order, key='ABCO'.index) and len(order) > 0, ' '.join(order))
    s, w = call('/api/territory-weeks?from=2026-11-01&to=2026-12-31', uid)
    check(f'{who}: territory weeks', s == 200 and (mgr or all(x['owner_user_id'] == uid for x in w)), f'{len(w)} markers')
    # writes: create -> blocked 2nd -> override -> move -> complete -> reopen -> cancel -> note -> soft delete
    free = next(a for a in sorted(rep_scope) if not any(x['status'] == 'open' for x in call('/api/accounts/' + a, uid)[1]['activities']))
    s, a = call('/api/activities', uid, dict(kind='Call', account_id=free, starts_at='2026-12-07T09:00', subject='live verification (will be removed)'))
    check(f'{who}: create activity', s == 200, f"id {a.get('id')}")
    s, e = call('/api/activities', uid, dict(kind='Call', account_id=free, starts_at='2026-12-08T09:00'))
    check(f'{who}: second open activity refused', s == 409 and e['error'] == 'open_activity_exists')
    s, a2 = call('/api/activities', uid, dict(kind='Meeting', account_id=free, starts_at='2026-12-08T09:00', override_reason='SECOND_BUYER', subject='live verification (will be removed)'))
    check(f'{who}: second open activity with named override', s == 200)
    s, mv = call(f"/api/activities/{a['id']}/move", uid, dict(starts_at='2026-12-14T10:15'))
    check(f'{who}: move keeps id', s == 200 and mv['id'] == a['id'] and mv['starts_at'] == '2026-12-14T10:15', f"id {a['id']} -> {mv.get('id')}")
    check(f'{who}: complete', call(f"/api/activities/{a['id']}/complete", uid, {})[1].get('status') == 'done')
    check(f'{who}: cancel', call(f"/api/activities/{a2['id']}/cancel", uid, {})[1].get('status') == 'cancelled')
    check(f'{who}: reopen', call(f"/api/activities/{a['id']}/reopen", uid, {})[1].get('status') == 'open')
    s, n = call('/api/notes', uid, dict(account_id=free, text='live verification note (will be removed)', describes_at='2026-12-07T09:10'))
    check(f'{who}: add note', s == 200)
    s, tw = call('/api/territory-weeks', uid, dict(week_start='2026-12-13', label='live verification (will be removed)'))
    check(f'{who}: create territory week', s == 200)
    for x in (a, a2):
        check(f"{who}: soft delete activity {x['id']}", call(f"/api/activities/{x['id']}/delete", uid, {})[0] == 200)
    for p in ('/api/reports/rep-activity?from=2026-11-16&to=2026-11-29', '/api/review?limit=5', '/api/audit?limit=5'):
        s, j = call(p, uid); seen_text.append(json.dumps(j) if mgr else '')
        check(f'{who}: GET {p.split("?")[0]} -> {s}', s == (200 if mgr else 403))
    check(f'{who}: undo -> ' + ('manager only' if not mgr else 'allowed'), mgr or call('/api/audit/1/undo', uid, {})[0] == 403)
    check(f'{who}: set tier -> ' + ('403' if not mgr else 'skipped'), mgr or call(f'/api/accounts/{own}/tier', uid, dict(tier='A'))[0] == 403)

# manager undoes the delete + restores it, then cleans up every verification row (soft delete via undo of the inserts)
s, log = call('/api/audit?limit=200', MGR)
ver = [r for r in log['rows'] if r['new_row'] and 'live verification' in json.dumps(r['new_row']) and r['old_row'] is None]
d = next(r for r in log['rows'] if r['action'] == 'activity.soft_delete')
s, u = call(f"/api/audit/{d['id']}/undo", MGR, {})
check('manager: undo restores a removed activity', s == 200 and u['row']['deleted_at'] is None, f"audit entry {d['id']}")
check('manager: undo twice refused', call(f"/api/audit/{d['id']}/undo", MGR, {})[0] == 409)
for r in ver:
    call(f"/api/audit/{r['id']}/undo", MGR, {})
conn = sqlite3.connect(f'file:{DB.as_posix()}?mode=ro', uri=True)
left = conn.execute("SELECT (SELECT count(*) FROM activity WHERE deleted_at IS NULL AND is_demo=0) + (SELECT count(*) FROM note WHERE deleted_at IS NULL AND is_demo=0) "
                    "+ (SELECT count(*) FROM territory_week WHERE deleted_at IS NULL AND is_demo=0)").fetchone()[0]
conn.close()
check('cleanup: no live verification rows left visible', left == 0, f'{len(ver)} inserts soft-deleted via undo')
check('no dollar amount in any API response seen', not re.search(r'\$\s*[0-9]', ''.join(seen_text)), f'{sum(map(len, seen_text))} chars scanned')
print(f'\n{"ALL LIVE CHECKS PASSED" if not fails else "FAILED: " + "; ".join(fails)}')
sys.exit(1 if fails else 0)
