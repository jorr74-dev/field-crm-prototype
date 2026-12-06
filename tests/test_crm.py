"""Field CRM prototype - test suite (stdlib unittest; also runs under pytest).

  python -m unittest discover -s tests -v      (run from the project folder)

Writes the FICTIONAL sample source files (sample_data.py) into tests/_tmp/src, builds a fresh database from them
with the real loader into tests/_tmp (inside the project folder),
then runs every rule against copies of it, and API smoke tests against a real HTTP server on a free loopback port.
"""
import json
import re
import shutil
import sqlite3
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import crm      # noqa: E402
import load     # noqa: E402
import sample_data  # noqa: E402
import server   # noqa: E402

TMP = ROOT / 'tests' / '_tmp'
BASE = TMP / 'base.db'
REC = {}
ROWAN, EMERY, RILEY, HARPER, SKYLER, QUINN = 1, 2, 3, 4, 5, 6


def setUpModule():
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    made = sample_data.write_source_files(TMP / 'src')
    load.configure(made['identity'], made['act_cache'], made['rep_books'])
    REC['first'] = load.build(BASE)


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class DbCase(unittest.TestCase):
    def setUp(self):
        self.path = TMP / f'{self.id().split(".")[-1]}.db'
        shutil.copy(BASE, self.path)
        self.conn = crm.connect(str(self.path))
        self.u = {i: crm.get_user(self.conn, i) for i in range(1, 7)}
        self.q = lambda s, *a: self.conn.execute(s, a).fetchone()[0]

    def tearDown(self):
        self.conn.close()

    def free_account(self, owner, n=0):
        """An account owned by `owner` with no open activity."""
        return self.conn.execute("SELECT id FROM account a WHERE owner_user_id=? AND tier<>'Excluded' AND NOT EXISTS "
                                 "(SELECT 1 FROM activity x WHERE x.account_id=a.id AND x.status='open' AND x.deleted_at IS NULL) ORDER BY id LIMIT 1 OFFSET ?",
                                 (owner, n)).fetchone()[0]


class TestLoader(DbCase):
    def test_reconciliation_matches_source(self):
        counts = load.jload(load.SRC / 'identity_counts.json')
        self.assertEqual(self.q("SELECT count(*) FROM account WHERE id LIKE 'DA-%'"), 103)
        self.assertEqual(counts['draft_accounts'], 103)
        got = dict(self.conn.execute("SELECT tier, count(*) FROM account WHERE id LIKE 'DA-%' GROUP BY 1").fetchall())
        self.assertEqual(got, counts['draft_by_state'])
        self.assertEqual(self.q('SELECT count(*) FROM identity_review'), counts['total']['review'])
        self.assertEqual(self.q("SELECT count(*) FROM account WHERE tier='Excluded'") + self.q('SELECT count(*) FROM legacy_login'), counts['total']['excluded'])
        self.assertEqual(self.q('SELECT count(*) FROM app_user'), 6)
        self.assertEqual(self.q("SELECT count(*) FROM app_user WHERE role='manager'"), 2)

    def test_rebuild_is_deterministic(self):
        second = load.build(TMP / 'second.db')
        self.assertEqual(second, REC['first'])
        self.assertEqual(second['content_sha256'], REC['first']['content_sha256'])

    def test_review_rows_are_never_accounts(self):
        self.assertEqual(self.q("SELECT count(*) FROM account WHERE id LIKE 'RV-%'"), 0)
        self.assertEqual(self.q('SELECT count(*) FROM account a JOIN identity_review r ON r.review_group = a.id'), 0)
        self.assertEqual(self.q("SELECT count(*) FROM account_identity i JOIN identity_review r ON r.source='ACT_CONTACT' AND r.source_row_id=i.value AND i.kind='ACT_CONTACT_GUID'"), 0)

    def test_no_money_anywhere_in_database(self):
        money = re.compile(r'\$\s*\d')
        cols = [r[1].lower() for t in ('account', 'activity', 'note', 'tier_history', 'tier_display') for r in self.conn.execute(f'PRAGMA table_info({t})')]
        for bad in ('amount', 'revenue', 'sales', 'threshold', 'dollar', 'price', 'total'):
            self.assertFalse([c for c in cols if bad in c], bad)
        hits = 0
        for (t,) in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            for row in self.conn.execute(f'SELECT * FROM {t}'):
                hits += sum(1 for v in row if isinstance(v, str) and money.search(v))
        self.assertEqual(hits, 0)

    def test_demo_rows_are_flagged_and_no_fake_real_history(self):
        self.assertEqual(self.q('SELECT count(*) FROM activity WHERE is_demo=0'), 0)
        self.assertEqual(self.q('SELECT count(*) FROM note WHERE is_demo=0'), 0)
        self.assertGreater(self.q('SELECT count(*) FROM activity WHERE is_demo=1'), 0)
        self.assertEqual(self.q("SELECT count(*) FROM activity WHERE is_demo=1 AND subject NOT LIKE '[DEMO]%'"), 0)
        self.assertEqual(self.q("SELECT count(*) FROM note WHERE is_demo=1 AND text NOT LIKE '[DEMO]%'"), 0)


class TestRules(DbCase):
    # (a) tier label and colour derived from the account at read time
    def test_a_tier_and_colour_derived_at_read_time(self):
        cols = [r[1].lower() for r in self.conn.execute('PRAGMA table_info(activity)')]
        for bad in ('tier', 'colour', 'color', 'email', 'invite', 'attendee', 'banner'):
            self.assertFalse([c for c in cols if bad in c], f'activity has a {bad} column')
        expected = {'A': 'red', 'B': 'orange', 'C': 'pink', 'O': 'blue'}
        got = dict(self.conn.execute("SELECT state, colour_name FROM tier_display WHERE state IN ('A','B','C','O')").fetchall())
        self.assertEqual(got, expected)
        for state, label in self.conn.execute('SELECT state, label FROM tier_display'):
            self.assertTrue(label and label.strip(), 'every tier must have a literal text label')
        acct = self.conn.execute("SELECT id FROM account WHERE owner_user_id=? AND tier='C' ORDER BY id LIMIT 1 OFFSET 4", (ROWAN,)).fetchone()[0]
        self.conn.execute("UPDATE activity SET status='done' WHERE account_id=?", (acct,))
        a = crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Call', account_id=acct, starts_at='2026-12-07T09:00'))
        self.assertEqual((a['tier_label'], a['tier_colour']), ('C', 'pink'))
        crm.set_tier(self.conn, self.u[ROWAN], acct, 'A', 'test')
        b = crm.get_activity(self.conn, self.u[ROWAN], a['id'])           # activity row untouched, label follows the account
        self.assertEqual((b['tier_label'], b['tier_colour']), ('A', 'red'))
        self.assertEqual(self.q('SELECT count(*) FROM tier_history WHERE account_id=?', acct), 2)

    def test_a_ui_always_prints_the_text_label(self):
        js = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        body = js[js.index('function tier(o)'):js.index('const demo')]
        self.assertIn('${esc(t)}</span>', body)          # the literal letter/word is inside the badge
        self.assertIn('tierword', body)                  # and spelled out beside it

    # (b) one open activity per account; a second needs a named override reason
    def test_b_one_open_activity_per_account(self):
        acct = self.free_account(ROWAN)
        first = crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Call', account_id=acct, starts_at='2026-12-07T09:00'))
        with self.assertRaises(crm.CrmError) as cm:
            crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Meeting', account_id=acct, starts_at='2026-12-08T09:00'))
        self.assertEqual((cm.exception.status, cm.exception.code), (409, 'open_activity_exists'))
        with self.assertRaises(crm.CrmError) as cm:
            crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Meeting', account_id=acct, starts_at='2026-12-08T09:00', override_reason='because'))
        self.assertEqual(cm.exception.code, 'bad_override_reason')
        second = crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Meeting', account_id=acct, starts_at='2026-12-08T09:00', override_reason='SECOND_BUYER'))
        self.assertEqual(second['override_reason'], 'SECOND_BUYER')
        self.assertNotEqual(first['id'], second['id'])
        # the database itself refuses a second un-overridden open row, even if the service layer is bypassed
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO activity (kind, account_id, owner_user_id, author_user_id, starts_at, created_at) VALUES ('Call', ?, 1, 1, '2026-12-09T09:00', 'x')", (acct,))
        self.conn.rollback()
        # reopening into a conflict is blocked the same way
        other = self.free_account(ROWAN, 1)
        x = crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Call', account_id=other, starts_at='2026-12-07T10:00'))
        crm.set_activity_status(self.conn, self.u[ROWAN], x['id'], 'done')
        crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Call', account_id=other, starts_at='2026-12-14T10:00'))
        with self.assertRaises(crm.CrmError) as cm:
            crm.set_activity_status(self.conn, self.u[ROWAN], x['id'], 'open')
        self.assertEqual(cm.exception.code, 'open_activity_exists')
        self.assertEqual(crm.set_activity_status(self.conn, self.u[ROWAN], x['id'], 'open', 'MANAGER_REQUEST')['status'], 'open')

    # (c) nothing hard-deleted; complete/cancel reversible; every write audited; undo restores the prior row
    def test_c_soft_delete_reversible_audited_undo(self):
        for t in ('activity', 'note', 'account', 'contact', 'territory_week', 'audit_log', 'tier_history'):
            with self.assertRaises(sqlite3.IntegrityError, msg=t):
                self.conn.execute(f'DELETE FROM {t}')
            self.conn.rollback()
        src = ''.join((ROOT / f).read_text(encoding='utf-8') for f in ('crm.py', 'server.py'))
        self.assertIsNone(re.search(r'DELETE\s+FROM', src, re.I), 'service code contains a hard delete')
        n0 = self.q('SELECT count(*) FROM audit_log')
        acct = self.free_account(ROWAN)
        a = crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Call', account_id=acct, starts_at='2026-12-07T09:00', subject='keep me'))
        before = dict(self.conn.execute('SELECT * FROM activity WHERE id=?', (a['id'],)).fetchone())
        self.assertEqual(crm.set_activity_status(self.conn, self.u[ROWAN], a['id'], 'done')['status'], 'done')
        self.assertEqual(crm.set_activity_status(self.conn, self.u[ROWAN], a['id'], 'open')['status'], 'open')          # completing is reversible
        self.assertIsNone(crm.get_activity(self.conn, self.u[ROWAN], a['id'])['completed_at'])
        self.assertEqual(crm.set_activity_status(self.conn, self.u[ROWAN], a['id'], 'cancelled')['status'], 'cancelled')
        self.assertEqual(crm.set_activity_status(self.conn, self.u[ROWAN], a['id'], 'open')['status'], 'open')          # so is cancelling
        note = crm.add_note(self.conn, self.u[ROWAN], dict(account_id=acct, text='audited note', describes_at='2026-12-07T09:30'))
        crm.soft_delete_activity(self.conn, self.u[ROWAN], a['id'])
        self.assertEqual(self.q('SELECT count(*) FROM activity WHERE id=?', a['id']), 1)                                   # row still there
        self.assertIsNotNone(self.q('SELECT deleted_at FROM activity WHERE id=?', a['id']))
        with self.assertRaises(crm.CrmError):
            crm.get_activity(self.conn, self.u[ROWAN], a['id'])                                                           # but gone from every surface
        self.assertEqual(self.q('SELECT count(*) FROM audit_log') - n0, 7)                                                # create, 4 status, note, delete
        last = self.conn.execute("SELECT * FROM audit_log WHERE action='activity.soft_delete' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(last['user_id'], ROWAN)
        self.assertIsNone(json.loads(last['old_row'])['deleted_at'])
        self.assertIsNotNone(json.loads(last['new_row'])['deleted_at'])
        with self.assertRaises(crm.CrmError) as cm:
            crm.undo(self.conn, self.u[HARPER], last['id'])                                                                 # reps cannot undo
        self.assertEqual(cm.exception.status, 403)
        r = crm.undo(self.conn, self.u[EMERY], last['id'])
        self.assertEqual(dict(self.conn.execute('SELECT * FROM activity WHERE id=?', (a['id'],)).fetchone()), before)     # exact prior row
        self.assertEqual(self.q('SELECT undone_by FROM audit_log WHERE id=?', last['id']), r['audit_id'])
        with self.assertRaises(crm.CrmError) as cm:
            crm.undo(self.conn, self.u[EMERY], last['id'])
        self.assertEqual(cm.exception.code, 'already_undone')
        # undo of an insert is a soft delete, not a hard delete
        ins = self.conn.execute("SELECT id FROM audit_log WHERE table_name='note' AND row_id=?", (str(note['id']),)).fetchone()[0]
        crm.undo(self.conn, self.u[ROWAN], ins)
        self.assertIsNotNone(self.q('SELECT deleted_at FROM note WHERE id=?', note['id']))

    # (d) activity ids never change when an activity is moved
    def test_d_activity_id_stable_on_move(self):
        acct = self.free_account(ROWAN)
        a = crm.create_activity(self.conn, self.u[ROWAN], dict(kind='Call', account_id=acct, starts_at='2026-12-07T09:00'))
        n = self.q('SELECT count(*) FROM activity')
        m = crm.move_activity(self.conn, self.u[ROWAN], a['id'], dict(starts_at='2026-12-21T11:30', owner_user_id=HARPER))
        self.assertEqual(m['id'], a['id'])
        self.assertEqual((m['starts_at'], m['owner_user_id'], m['author_user_id']), ('2026-12-21T11:30', HARPER, ROWAN))  # owner and author are separate
        self.assertEqual(self.q('SELECT count(*) FROM activity'), n)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute('UPDATE activity SET id = id + 100000 WHERE id=?', (a['id'],))
        self.conn.rollback()
        crm.move_activity(self.conn, self.u[ROWAN], a['id'], dict(id=999999, starts_at='2026-12-22T11:30'))
        self.assertEqual(self.q('SELECT count(*) FROM activity WHERE id=999999'), 0)

    # (e) server-side role scoping
    def test_e_rep_scope(self):
        harper, quinn, mgr = self.u[HARPER], self.u[QUINN], self.u[ROWAN]
        allowed = {r[0] for r in self.conn.execute(
            "SELECT a.id FROM account a WHERE a.tier<>'Excluded' AND (a.owner_user_id=? OR EXISTS (SELECT 1 FROM account_territory t JOIN assignment s "
            "ON s.territory_id=t.territory_id WHERE t.account_id=a.id AND s.user_id=?))", (HARPER, HARPER))}
        self.assertGreater(len(allowed), 0)
        rows, off = [], 0
        while True:
            page = crm.search_accounts(self.conn, harper, limit=500, offset=off)
            rows += page['rows']
            off += 500
            if off >= page['total']:
                break
        self.assertEqual({r['id'] for r in rows}, allowed)
        self.assertNotIn('Excluded', {r['tier'] for r in rows})
        self.assertEqual(crm.search_accounts(self.conn, harper, tier='Excluded')['total'], 0)
        self.assertEqual(crm.search_accounts(self.conn, mgr, tier='Excluded')['total'], 4)
        self.assertEqual(crm.search_accounts(self.conn, mgr)['total'], 103 + 4)
        # rep books: every rep sees a real book, inside the right states, and never the legacy 'Harper Mid-Atlantic' set
        want = {RILEY: {'MA', 'CT', 'RI', 'NH', 'ME'}, HARPER: {'NE', 'IA', 'MO', 'SD', 'ND'}, SKYLER: {'MI'}}
        seen = {}
        for uid, states in want.items():
            got = crm.search_accounts(self.conn, self.u[uid], limit=500)
            self.assertEqual(got['total'], 17, uid)
            self.assertLessEqual(got['total'], 500)
            self.assertLessEqual({r['state'] for r in got['rows']}, states, uid)
            seen[uid] = {r['id'] for r in got['rows']}
        self.assertFalse(seen[RILEY] & seen[HARPER] or seen[RILEY] & seen[SKYLER] or seen[HARPER] & seen[SKYLER])
        legacy = {r[0] for r in self.conn.execute(
            "SELECT t.account_id FROM account_territory t JOIN territory x ON x.id=t.territory_id WHERE x.name='Harper Mid-Atlantic'")}
        self.assertEqual(len(legacy), 8)
        self.assertFalse(legacy & allowed)
        self.assertEqual(self.q("SELECT count(*) FROM assignment s JOIN territory x ON x.id=s.territory_id WHERE x.name='Harper Mid-Atlantic'"), 0)
        quinns = self.conn.execute('SELECT id FROM account WHERE owner_user_id=? ORDER BY id LIMIT 1', (QUINN,)).fetchone()[0]
        self.assertNotIn(quinns, allowed)
        excl = self.conn.execute("SELECT id FROM account WHERE tier='Excluded' ORDER BY id LIMIT 1").fetchone()[0]
        for bad in (quinns, excl):
            with self.assertRaises(crm.CrmError) as cm:
                crm.get_account(self.conn, harper, bad)
            self.assertEqual(cm.exception.status, 404)
            with self.assertRaises(crm.CrmError):
                crm.add_note(self.conn, harper, dict(account_id=bad, text='x'))
            with self.assertRaises(crm.CrmError):
                crm.create_activity(self.conn, harper, dict(kind='Call', account_id=bad, starts_at='2026-12-07T09:00'))
        self.assertEqual(crm.get_account(self.conn, mgr, excl)['account']['tier'], 'Excluded')
        # activities and notes
        for a in crm.calendar(self.conn, harper, HARPER, '2026-11-16', 14)['days']:
            for x in a['activities']:
                self.assertIn(x['account_id'], allowed)
        with self.assertRaises(crm.CrmError) as cm:
            crm.calendar(self.conn, harper, QUINN, '2026-11-23', 7)
        self.assertEqual(cm.exception.status, 403)
        quinn_act = self.conn.execute('SELECT id FROM activity WHERE owner_user_id=? LIMIT 1', (QUINN,)).fetchone()[0]
        for fn in (lambda: crm.get_activity(self.conn, harper, quinn_act), lambda: crm.set_activity_status(self.conn, harper, quinn_act, 'done'),
                   lambda: crm.move_activity(self.conn, harper, quinn_act, dict(starts_at='2026-12-01T09:00'))):
            with self.assertRaises(crm.CrmError):
                fn()
        with self.assertRaises(crm.CrmError):
            crm.create_activity(self.conn, harper, dict(kind='Call', account_id=self.free_account(HARPER), starts_at='2026-12-07T09:00', owner_user_id=QUINN))
        for fn in (lambda: crm.rep_activity_report(self.conn, harper, '2026-11-16', '2026-11-29'), lambda: crm.review_queue(self.conn, harper),
                   lambda: crm.audit_list(self.conn, harper), lambda: crm.set_tier(self.conn, harper, next(iter(allowed)), 'A')):
            with self.assertRaises(crm.CrmError) as cm:
                fn()
            self.assertEqual(cm.exception.status, 403)
        # an account that becomes Excluded disappears for the rep, along with its activities and notes
        mine = self.conn.execute('SELECT account_id FROM activity WHERE owner_user_id=? AND account_id IS NOT NULL LIMIT 1', (HARPER,)).fetchone()[0]
        crm.set_tier(self.conn, mgr, mine, 'Excluded', 'test')
        self.assertEqual([r for r in crm.search_accounts(self.conn, harper, limit=500)['rows'] if r['id'] == mine], [])
        acts = [x for d in crm.calendar(self.conn, harper, HARPER, '2026-11-09', 28)['days'] for x in d['activities']]
        self.assertNotIn(mine, {x['account_id'] for x in acts})
        self.assertNotIn('tier_basis', crm.get_account(self.conn, harper, self.free_account(HARPER))['account'])

    # (f) no code path that emails or messages a customer
    def test_f_no_customer_messaging_path(self):
        forbidden = re.compile(r'smtplib|imaplib|poplib|\bimport\s+email\b|from\s+email\b|sendmail|urllib\.request|http\.client|\bimport\s+socket\b|'
                               r'import\s+requests|twilio|telegram|mailto:|sms:|ftplib|subprocess|os\.system|webbrowser|XMLHttpRequest|WebSocket|sendBeacon', re.I)
        for f in ['crm.py', 'server.py', 'load.py', 'static/app.js', 'static/index.html', 'static/style.css', 'static/states.js']:
            text = (ROOT / f).read_text(encoding='utf-8')
            self.assertIsNone(forbidden.search(text), f'{f}: {forbidden.search(text)}')
            self.assertIsNone(re.search(r'https?://(?!127\.0\.0\.1|\{HOST\})', text), f'{f} references an external URL')
        for t in ('activity', 'note', 'contact', 'territory_week'):
            cols = [r[1].lower() for r in self.conn.execute(f'PRAGMA table_info({t})')]
            self.assertFalse([c for c in cols if 'email' in c or 'invite' in c or 'attendee' in c], t)
        self.assertEqual(server.HOST, '127.0.0.1')

    def test_call_board_order_and_territory_week_and_report(self):
        b = crm.call_board(self.conn, self.u[ROWAN], ROWAN, '2026-11-23')
        tiers = [c['tier'] for c in b['calls']]
        self.assertGreaterEqual(len(tiers), 4)
        self.assertEqual(tiers, sorted(tiers, key='ABCO'.index))
        self.assertEqual({c['kind'] for c in b['calls']}, {'Call'})
        self.assertEqual({c['status'] for c in b['calls']}, {'open'})
        with self.assertRaises(crm.CrmError) as cm:
            crm.create_territory_week(self.conn, self.u[ROWAN], dict(week_start='2026-11-23'))        # a Monday
        self.assertEqual(cm.exception.code, 'not_sunday')
        w = crm.create_territory_week(self.conn, self.u[ROWAN], dict(week_start='2026-12-06', label='OR'))
        self.assertIn(w['id'], [x['id'] for x in crm.territory_weeks(self.conn, self.u[ROWAN], '2026-12-01', '2026-12-31')])
        self.assertEqual(self.q("SELECT count(*) FROM activity WHERE subject LIKE '%territory week%'"), 0)   # markers are not activities
        rep = crm.rep_activity_report(self.conn, self.u[EMERY], '2026-11-16', '2026-11-29')
        harper = next(r for r in rep['reps'] if r['name'] == 'Harper')
        self.assertEqual(harper['totals']['notes_entered'], self.q('SELECT count(*) FROM note WHERE author_user_id=?', HARPER))
        self.assertEqual(harper['totals']['activities_completed'], self.q("SELECT count(*) FROM activity WHERE owner_user_id=? AND status='done'", HARPER))
        self.assertEqual(harper['totals']['open_reminders'], self.q("SELECT count(*) FROM activity WHERE owner_user_id=? AND status='open'", HARPER))


class TestApi(unittest.TestCase):
    """Smoke tests over real HTTP against a real server process-thread bound to 127.0.0.1 on a free port."""
    @classmethod
    def setUpClass(cls):
        cls.path = TMP / 'api.db'
        shutil.copy(BASE, cls.path)
        import os
        os.environ['FIELD_CRM_QUIET'] = '1'
        cls.srv = server.make_server(cls.path, 0)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join(5)

    def call(self, path, user=None, body=None, raw=False):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type': 'application/json', **({'X-User-Id': str(user)} if user else {})},
                                     method='POST' if body is not None else 'GET')
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
                return r.status, (data if raw else json.loads(data))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_bound_to_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], '127.0.0.1')

    def test_static_ui_and_picker(self):
        for p in ('/', '/app.js', '/style.css', '/states.js'):
            s, body = self.call(p, raw=True)
            self.assertEqual(s, 200, p)
            self.assertIsNone(re.search(rb'https?://', body), p + ' references an external asset')
            self.assertIsNone(re.search(rb'\$\s*\d', body), p + ' shows a dollar amount')
        self.assertIn(b'PROTOTYPE', self.call('/', raw=True)[1])
        self.assertEqual(self.call('/../crm.py', raw=False)[0], 404)
        s, j = self.call('/api/users')
        self.assertEqual((s, len(j['users'])), (200, 6))
        self.assertIn('PROTOTYPE', j['prototype_auth'])
        self.assertEqual(self.call('/api/accounts')[0], 401)              # no user picked

    def test_manager_endpoints(self):
        s, j = self.call('/api/accounts?q=cigar&tier=A&limit=5', ROWAN)
        self.assertEqual(s, 200)
        self.assertTrue(j['rows'] and all(r['tier_label'] == 'A' and r['tier_colour'] == 'red' for r in j['rows']))
        self.assertEqual(self.call('/api/accounts?limit=1', ROWAN)[1]['total'], 107)
        self.assertGreater(self.call('/api/accounts?state=OR&city=Portland', ROWAN)[1]['total'], 0)
        s, m = self.call('/api/meta', ROWAN)
        terr = next(t for t in m['territories'] if t['accounts'] > 0)
        self.assertEqual(self.call(f"/api/accounts?territory={terr['id']}", ROWAN)[1]['total'], terr['accounts'])
        aid = j['rows'][0]['id']
        s, d = self.call('/api/accounts/' + aid, ROWAN)
        self.assertEqual(s, 200)
        for k in ('account', 'identities', 'contacts', 'notes', 'activities', 'territories', 'tier_history'):
            self.assertIn(k, d)
        self.assertEqual(self.call('/api/calendar?owner=1&start=2026-11-23&days=7', ROWAN)[0], 200)
        self.assertEqual(len(self.call('/api/calendar?owner=1&start=2026-11-23&days=1', ROWAN)[1]['days']), 1)
        s, b = self.call('/api/callboard?owner=4&date=2026-11-23', EMERY)
        self.assertEqual(s, 200)
        self.assertEqual([c['tier'] for c in b['calls']], sorted([c['tier'] for c in b['calls']], key='ABCO'.index))
        self.assertEqual(self.call('/api/territory-weeks?from=2026-11-01&to=2026-12-31', ROWAN)[0], 200)
        s, r = self.call('/api/reports/rep-activity?from=2026-11-16&to=2026-11-29', EMERY)
        self.assertEqual((s, len(r['reps']), len(r['reps'][0]['days'])), (200, 6, 14))
        s, r = self.call('/api/review?limit=3', ROWAN)
        self.assertEqual((s, r['total'], len(r['rows'])), (200, 12, 3))
        self.assertEqual(self.call('/api/audit?limit=5', ROWAN)[0], 200)

    def test_activity_lifecycle_and_undo_over_http(self):
        acct = self.call('/api/accounts?tier=Dormant&limit=1', ROWAN)[1]['rows'][0]['id']
        s, a = self.call('/api/activities', ROWAN, dict(kind='Call', account_id=acct, starts_at='2026-12-07T09:00', subject='api test'))
        self.assertEqual(s, 200, a)
        self.assertEqual((a['tier_label'], a['is_demo']), ('Dormant', 0))
        s, e = self.call('/api/activities', ROWAN, dict(kind='Call', account_id=acct, starts_at='2026-12-08T09:00'))
        self.assertEqual((s, e['error']), (409, 'open_activity_exists'))
        s, a2 = self.call('/api/activities', ROWAN, dict(kind='Call', account_id=acct, starts_at='2026-12-08T09:00', override_reason='MANAGER_REQUEST'))
        self.assertEqual(s, 200)
        s, m = self.call(f"/api/activities/{a['id']}/move", ROWAN, dict(starts_at='2026-12-14T10:15'))
        self.assertEqual((s, m['id'], m['starts_at']), (200, a['id'], '2026-12-14T10:15'))
        self.assertEqual(self.call(f"/api/activities/{a['id']}/complete", ROWAN, {})[1]['status'], 'done')
        self.assertEqual(self.call(f"/api/activities/{a2['id']}/cancel", ROWAN, {})[1]['status'], 'cancelled')
        self.assertEqual(self.call(f"/api/activities/{a['id']}/reopen", ROWAN, {})[1]['status'], 'open')
        s, n = self.call('/api/notes', ROWAN, dict(account_id=acct, text='api note', describes_at='2026-12-07T09:10'))
        self.assertEqual((s, n['author_user_id']), (200, ROWAN))
        self.assertEqual(self.call('/api/notes', ROWAN, dict(account_id=acct, text=''))[0], 400)
        self.assertEqual(self.call('/api/territory-weeks', ROWAN, dict(week_start='2026-12-06', label='t'))[0], 200)
        self.assertEqual(self.call('/api/territory-weeks', ROWAN, dict(week_start='2026-12-07'))[0], 400)
        self.assertEqual(self.call(f"/api/activities/{a['id']}/delete", ROWAN, {})[0], 200)
        self.assertEqual(self.call(f"/api/activities/{a['id']}", ROWAN)[0], 404)
        s, log = self.call('/api/audit?limit=3&table=activity', EMERY)
        top = log['rows'][0]
        self.assertEqual((top['action'], top['user_name'], top['can_undo']), ('activity.soft_delete', 'Rowan', True))
        s, u = self.call(f"/api/audit/{top['id']}/undo", EMERY, {})
        self.assertEqual(s, 200, u)
        s, back = self.call(f"/api/activities/{a['id']}", ROWAN)
        self.assertEqual((s, back['id'], back['status'], back['starts_at']), (200, a['id'], 'open', '2026-12-14T10:15'))
        self.assertEqual(self.call(f"/api/audit/{top['id']}/undo", EMERY, {})[0], 409)
        s, t = self.call(f'/api/accounts/{acct}/tier', EMERY, dict(tier='O', basis='api test'))
        self.assertEqual((s, t['tier_colour']), (200, 'blue'))
        self.assertEqual(self.call(f"/api/activities/{a['id']}", ROWAN)[1]['tier_label'], 'O')

    def test_rep_gets_nothing_out_of_scope(self):
        conn = crm.connect(str(self.path))
        allowed = {r[0] for r in conn.execute(
            "SELECT a.id FROM account a WHERE a.tier<>'Excluded' AND (a.owner_user_id=? OR EXISTS (SELECT 1 FROM account_territory t JOIN assignment s "
            "ON s.territory_id=t.territory_id WHERE t.account_id=a.id AND s.user_id=?))", (QUINN, QUINN))}
        harpers = conn.execute('SELECT id FROM account WHERE owner_user_id=? LIMIT 1', (HARPER,)).fetchone()[0]
        excl = conn.execute("SELECT id FROM account WHERE tier='Excluded' LIMIT 1").fetchone()[0]
        harper_act = conn.execute('SELECT id FROM activity WHERE owner_user_id=? LIMIT 1', (HARPER,)).fetchone()[0]
        conn.close()
        s, j = self.call('/api/accounts?limit=500', QUINN)
        self.assertEqual((s, j['total']), (200, len(allowed)))
        self.assertEqual({r['id'] for r in j['rows']}, allowed)
        self.assertEqual(self.call('/api/accounts?tier=Excluded', QUINN)[1]['total'], 0)
        self.assertEqual(self.call('/api/accounts/' + harpers, QUINN)[0], 404)
        self.assertEqual(self.call('/api/accounts/' + excl, QUINN)[0], 404)
        self.assertEqual(self.call('/api/accounts/' + excl, ROWAN)[0], 200)
        self.assertEqual(self.call(f'/api/activities/{harper_act}', QUINN)[0], 404)
        self.assertEqual(self.call(f'/api/activities/{harper_act}/complete', QUINN, {})[0], 404)
        self.assertEqual(self.call('/api/calendar?owner=4&start=2026-11-23&days=7', QUINN)[0], 403)
        self.assertEqual(self.call('/api/callboard?owner=4&date=2026-11-23', QUINN)[0], 403)
        s, cal = self.call('/api/calendar?owner=6&start=2026-11-16&days=14', QUINN)
        acts = [x for d in cal['days'] for x in d['activities']]
        self.assertTrue(acts)
        self.assertTrue(all(x['owner_user_id'] == QUINN and x['account_id'] in allowed for x in acts))
        self.assertTrue(all(w['owner_user_id'] == QUINN for w in self.call('/api/territory-weeks?from=2026-11-01&to=2026-12-31', QUINN)[1]))
        for p in ('/api/reports/rep-activity?from=2026-11-16&to=2026-11-29', '/api/review', '/api/audit'):
            self.assertEqual(self.call(p, QUINN)[0], 403, p)
        self.assertEqual(self.call('/api/audit/1/undo', QUINN, {})[0], 403)
        self.assertEqual(self.call(f'/api/accounts/{next(iter(allowed))}/tier', QUINN, dict(tier='A'))[0], 403)
        self.assertEqual(self.call('/api/notes', QUINN, dict(account_id=harpers, text='x'))[0], 404)
        self.assertEqual(self.call('/api/activities', QUINN, dict(kind='Call', account_id=harpers, starts_at='2026-12-07T09:00'))[0], 404)
        s, m = self.call('/api/meta', QUINN)
        self.assertEqual([u['id'] for u in m['users']], [QUINN])
        self.assertNotIn('Excluded', [t['state'] for t in m['tiers']])
        riley = self.call('/api/accounts?limit=500', RILEY)[1]
        self.assertEqual(riley['total'], 17)
        self.assertFalse({r['id'] for r in riley['rows']} & allowed)
        self.assertEqual(self.call('/api/accounts/' + next(iter(allowed)), RILEY)[0], 404)


    # ---- v1: dashboard, list views, search, map, coverage report
    def _scope(self, uid):
        conn = crm.connect(str(self.path))
        try:
            return {r[0] for r in conn.execute(
                "SELECT a.id FROM account a WHERE a.tier<>'Excluded' AND (a.owner_user_id=? OR EXISTS (SELECT 1 FROM account_territory t JOIN assignment s "
                "ON s.territory_id=t.territory_id WHERE t.account_id=a.id AND s.user_id=? AND s.ends_on IS NULL))", (uid, uid))}
        finally:
            conn.close()

    def test_v1_dashboard_numbers_reconcile_and_rep_is_scoped(self):
        s, d = self.call('/api/dashboard?today=2026-11-26', ROWAN)
        self.assertEqual(s, 200, d)
        mix = {t['state']: t['n'] for t in d['tier_mix']}
        self.assertEqual((mix['A'], mix['B'], mix['C'], mix['O'] + mix['Dormant']), (21, 21, 25, 27 + 7))   # another test moves one Dormant to O
        self.assertEqual(d['kpi']['buying'], 21 + 21 + 25)
        self.assertEqual(d['kpi']['accounts'], 103)
        self.assertEqual(d['review_queue'], 12)
        self.assertEqual(len(d['trend']), 14)
        self.assertEqual(d['trend'][7]['date'], '2026-11-26')
        self.assertEqual({b['name'] for b in d['books']} >= {'Rowan', 'Riley', 'Harper', 'Skyler', 'Quinn'}, True)
        # each KPI equals the list view it links to
        self.assertEqual(self.call('/api/accounts?view=buying&limit=1', ROWAN)[1]['total'], d['kpi']['buying'])
        self.assertEqual(self.call('/api/accounts?view=nonext&limit=1', ROWAN)[1]['total'], d['kpi']['buying_no_next'])
        self.assertEqual(self.call('/api/accounts?view=nobuyer&limit=1', ROWAN)[1]['total'], d['quality']['buying_no_buyer'])
        for uid in (RILEY, HARPER, SKYLER, QUINN):
            scope = self._scope(uid)
            s, r = self.call('/api/dashboard?today=2026-11-26', uid)
            self.assertEqual(s, 200)
            self.assertEqual(r['kpi']['accounts'], len(scope))
            self.assertEqual([b['user_id'] for b in r['books']], [uid])                # a rep never gets another rep's scorecard
            self.assertNotIn('review_queue', r)
            self.assertNotIn('unassigned_buying', r)
            self.assertTrue({a['id'] for a in r['attention']} <= scope)
            self.assertTrue(all(x['owner_user_id'] == uid for x in r['my_open']))
            self.assertNotIn('Excluded', {t['state'] for t in r['tier_mix']})
            mgr_row = next(b for b in d['books'] if b['user_id'] == uid)               # manager's row for the rep == the rep's own row
            self.assertEqual({k: mgr_row[k] for k in ('accounts', 'a', 'b', 'c', 'buying_with_next')}, {k: r['books'][0][k] for k in ('accounts', 'a', 'b', 'c', 'buying_with_next')})
            self.assertIsNone(re.search(r'\$\s*[0-9]', json.dumps(r)))
        self.assertIsNone(re.search(r'\$\s*[0-9]|revenue|amount', json.dumps(d), re.I))

    def test_v1_list_views_sort_and_search_scoped(self):
        self.assertEqual(self.call('/api/accounts?view=nope', ROWAN)[0], 400)
        s, j = self.call('/api/accounts?view=ab&sort=name&limit=500', ROWAN)
        self.assertEqual((s, j['total']), (200, 42))
        names = [r['name'].lower() for r in j['rows']]
        self.assertEqual(names, sorted(names))
        self.assertTrue(all(k in j['rows'][0] for k in ('next_activity', 'last_touch', 'buyer')))
        s, j = self.call('/api/accounts?sort=next&limit=50', ROWAN)
        got = [r['next_activity'] for r in j['rows']]
        self.assertTrue(all(got) and got == sorted(got))
        scope = self._scope(QUINN)
        for v in ('mine', 'ab', 'buying', 'nonext', 'nobuyer', 'prospects', 'dormant'):
            s, j = self.call(f'/api/accounts?view={v}&limit=500', QUINN)
            self.assertEqual(s, 200, v)
            self.assertTrue({r['id'] for r in j['rows']} <= scope, v)
        self.assertEqual(self.call('/api/search?q=c', ROWAN)[1]['accounts'], [])       # under 2 characters: nothing
        s, g = self.call('/api/search?q=cigar', ROWAN)
        self.assertTrue(s == 200 and g['accounts'] and g['accounts_total'] >= len(g['accounts']))
        for q in ('cigar', 'sample', 'smoke', 'a e'):
            s, g = self.call('/api/search?q=' + q.replace(' ', '+'), QUINN)
            self.assertEqual(s, 200)
            self.assertTrue({a['id'] for a in g['accounts']} <= scope and {c['account_id'] for c in g['contacts']} <= scope, q)

    def test_v1_map_and_coverage(self):
        s, m = self.call('/api/map', ROWAN)
        self.assertEqual(s, 200)
        self.assertEqual(m['total'], 103)
        self.assertEqual(m['unmapped'], m['total'] - len(m['points']))
        self.assertTrue(all(17 <= p[5] <= 72 and -180 <= p[6] <= -64 for p in m['points']))
        self.assertNotIn('Excluded', {p[4] for p in m['points']})
        self.assertEqual(sum(t['n'] for t in m['tiers']), len(m['points']))
        scope = self._scope(HARPER)
        s, r = self.call('/api/map', HARPER)
        self.assertTrue(s == 200 and r['total'] == len(scope) and {p[0] for p in r['points']} <= scope)
        s, c = self.call('/api/reports/coverage?today=2026-11-26', EMERY)
        self.assertEqual(s, 200)
        book = {t['name']: t for t in c['territories']}
        self.assertEqual((book['Great Plains book']['rep'], book['Great Plains book']['accounts']), ('Harper', 17))
        self.assertIsNone(book['Harper Mid-Atlantic']['rep'])                          # legacy shared login stays vacant, never the rep Harper's
        for t in c['territories']:
            self.assertLessEqual(t['buying_with_next'], t['buying'])
            self.assertLessEqual(t['buying_touched_30d'], t['buying'])
        self.assertEqual(sum(x['a'] for x in c['states']) <= 21, True)
        for uid in (RILEY, HARPER, SKYLER, QUINN):
            self.assertEqual(self.call('/api/reports/coverage', uid)[0], 403)

if __name__ == '__main__':
    unittest.main(verbosity=2)
