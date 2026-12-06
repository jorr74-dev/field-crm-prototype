"""Field CRM prototype - stdlib HTTP server (JSON API + static UI). Binds 127.0.0.1 ONLY.

  python server.py [--port 8765] [--db crm.db]

PROTOTYPE auth: the caller names a user with the X-User-Id header (the UI's user picker). No passwords.
That is acceptable only because the server listens on loopback. It is not production auth.
"""
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import crm

HERE = Path(__file__).resolve().parent
STATIC = HERE / 'static'
HOST = '127.0.0.1'            # never 0.0.0.0
MIME = {'.html': 'text/html; charset=utf-8', '.js': 'application/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8'}


def routes():
    g = lambda q, k, d='': (q.get(k) or [d])[0]
    return [
        ('GET', r'/api/meta', lambda c, u, m, q, b: crm.meta(c, u)),
        ('GET', r'/api/accounts', lambda c, u, m, q, b: crm.search_accounts(c, u, g(q, 'q'), g(q, 'city'), g(q, 'state'), g(q, 'tier'), g(q, 'territory'), g(q, 'limit', '50'), g(q, 'offset', '0'), g(q, 'view'), g(q, 'sort'))),
        ('GET', r'/api/dashboard', lambda c, u, m, q, b: crm.dashboard(c, u, g(q, 'today') or None)),
        ('GET', r'/api/search', lambda c, u, m, q, b: crm.global_search(c, u, g(q, 'q'))),
        ('GET', r'/api/map', lambda c, u, m, q, b: crm.map_points(c, u)),
        ('GET', r'/api/reports/coverage', lambda c, u, m, q, b: crm.coverage_report(c, u, g(q, 'today') or None)),
        ('GET', r'/api/accounts/([A-Za-z0-9-]+)', lambda c, u, m, q, b: crm.get_account(c, u, m[0])),
        ('POST', r'/api/accounts/([A-Za-z0-9-]+)/tier', lambda c, u, m, q, b: crm.set_tier(c, u, m[0], b.get('tier'), b.get('basis'))),
        ('POST', r'/api/activities', lambda c, u, m, q, b: crm.create_activity(c, u, b)),
        ('GET', r'/api/activities/(\d+)', lambda c, u, m, q, b: crm.get_activity(c, u, int(m[0]))),
        ('POST', r'/api/activities/(\d+)/move', lambda c, u, m, q, b: crm.move_activity(c, u, int(m[0]), b)),
        ('POST', r'/api/activities/(\d+)/complete', lambda c, u, m, q, b: crm.set_activity_status(c, u, int(m[0]), 'done')),
        ('POST', r'/api/activities/(\d+)/cancel', lambda c, u, m, q, b: crm.set_activity_status(c, u, int(m[0]), 'cancelled')),
        ('POST', r'/api/activities/(\d+)/reopen', lambda c, u, m, q, b: crm.set_activity_status(c, u, int(m[0]), 'open', b.get('override_reason'))),
        ('POST', r'/api/activities/(\d+)/delete', lambda c, u, m, q, b: crm.soft_delete_activity(c, u, int(m[0]))),
        ('POST', r'/api/notes', lambda c, u, m, q, b: crm.add_note(c, u, b)),
        ('GET', r'/api/calendar', lambda c, u, m, q, b: crm.calendar(c, u, g(q, 'owner'), g(q, 'start'), g(q, 'days', '1'))),
        ('GET', r'/api/callboard', lambda c, u, m, q, b: crm.call_board(c, u, g(q, 'owner'), g(q, 'date'))),
        ('GET', r'/api/territory-weeks', lambda c, u, m, q, b: crm.territory_weeks(c, u, g(q, 'from'), g(q, 'to'), g(q, 'owner'))),
        ('POST', r'/api/territory-weeks', lambda c, u, m, q, b: crm.create_territory_week(c, u, b)),
        ('GET', r'/api/reports/rep-activity', lambda c, u, m, q, b: crm.rep_activity_report(c, u, g(q, 'from'), g(q, 'to'))),
        ('GET', r'/api/review', lambda c, u, m, q, b: crm.review_queue(c, u, g(q, 'reason'), g(q, 'q'), g(q, 'limit', '50'), g(q, 'offset', '0'))),
        ('GET', r'/api/audit', lambda c, u, m, q, b: crm.audit_list(c, u, g(q, 'limit', '100'), g(q, 'offset', '0'), g(q, 'table'))),
        ('POST', r'/api/audit/(\d+)/undo', lambda c, u, m, q, b: crm.undo(c, u, int(m[0]))),
    ]


ROUTES = [(m, re.compile('^' + p + '$'), f) for m, p, f in routes()]


class Handler(BaseHTTPRequestHandler):
    server_version = 'FieldCRMPrototype/0'
    db_path = None

    def log_message(self, fmt, *args):
        if os.environ.get('FIELD_CRM_QUIET') != '1':
            sys.stderr.write('%s %s\n' % (self.log_date_time_string(), fmt % args))

    def _send(self, status, body, ctype='application/json; charset=utf-8'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'")   # no external assets, ever
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path):
        name = 'index.html' if path in ('/', '') else path.lstrip('/')
        f = (STATIC / name).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file() or f.suffix not in MIME:
            return self._send(404, {'error': 'not_found', 'message': 'Not found.'})
        self._send(200, f.read_bytes(), MIME[f.suffix])

    def _api(self, method):
        url = urlparse(self.path)
        if not url.path.startswith('/api/'):
            return self._static(url.path) if method == 'GET' else self._send(405, {'error': 'method', 'message': 'Not allowed.'})
        body = {}
        if method == 'POST':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(n) or b'{}') if n else {}
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {'error': 'bad_json', 'message': 'Body must be a JSON object.'})
        conn = crm.connect(self.db_path)
        try:
            if url.path == '/api/users' and method == 'GET':        # the picker itself; names and roles only
                return self._send(200, {'prototype_auth': 'user picker, no passwords - PROTOTYPE ONLY', 'users': crm.list_users(conn)})
            user = crm.get_user(conn, self.headers.get('X-User-Id'))
            for m, rx, fn in ROUTES:
                hit = rx.match(url.path)
                if hit and m == method:
                    return self._send(200, fn(conn, user, hit.groups(), parse_qs(url.query), body))
            self._send(404, {'error': 'not_found', 'message': 'No such endpoint.'})
        except crm.CrmError as e:
            conn.rollback()
            self._send(e.status, {'error': e.code, 'message': e.message})
        except Exception as e:                                       # prototype: surface the error, never a stack of data
            conn.rollback()
            self._send(500, {'error': 'server_error', 'message': type(e).__name__ + ': ' + str(e)[:200]})
        finally:
            conn.close()

    def do_GET(self):
        self._api('GET')

    def do_POST(self):
        self._api('POST')


def make_server(db_path, port):
    Handler.db_path = str(db_path)
    return ThreadingHTTPServer((HOST, int(port)), Handler)


if __name__ == '__main__':
    a = sys.argv[1:]
    port = int(a[a.index('--port') + 1]) if '--port' in a else 8765
    db = a[a.index('--db') + 1] if '--db' in a else str(HERE / 'crm.db')
    if not Path(db).exists():
        sys.exit(f'{db} not found. Run sample_data.py (fictional sample) or load.py first.')
    srv = make_server(db, port)
    print(f'FIELD CRM PROTOTYPE on http://{HOST}:{port}/  (loopback only, db={db})  Ctrl+C to stop', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
