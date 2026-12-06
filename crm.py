"""Field CRM prototype - data/service layer. Every rule lives here (or in schema.sql), not in the UI.

Stdlib only. No network, no mail, no messaging: this module imports nothing that could reach a customer.
"""
import json
import sqlite3
from datetime import date, datetime, timedelta

TIERS = ('A', 'B', 'C', 'O', 'Dormant', 'Route-only', 'Excluded', 'Review')
KINDS = ('Call', 'Meeting', 'Event')
UNDOABLE = ('activity', 'note', 'territory_week', 'account')


class CrmError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def connect(path):
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


def _d(row):
    return dict(row) if row is not None else None


def _rows(cur):
    return [dict(r) for r in cur]


# ------------------------------------------------------------------ users and scope
def list_users(conn):
    return _rows(conn.execute('SELECT id, name, full_name, role, region FROM app_user WHERE active=1 ORDER BY id'))


def get_user(conn, uid):
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        raise CrmError(401, 'no_user', 'Pick a user first (prototype user picker).')
    u = conn.execute('SELECT id, name, full_name, role, region FROM app_user WHERE id=? AND active=1', (uid,)).fetchone()
    if not u:
        raise CrmError(401, 'no_user', 'Unknown user.')
    return dict(u)


def is_manager(u):
    return u['role'] == 'manager'


def require_manager(u):
    if not is_manager(u):
        raise CrmError(403, 'manager_only', 'Manager only.')


_SCOPE = ("(a.owner_user_id = ? OR EXISTS (SELECT 1 FROM account_territory xt JOIN assignment xs "
          "ON xs.territory_id = xt.territory_id WHERE xt.account_id = a.id AND xs.user_id = ? AND xs.ends_on IS NULL))")


def account_scope(u):
    """SQL predicate + params limiting alias `a` (account) to what this user may see.
    Rep: own territory or ownership, never Excluded. Manager: everything not soft-deleted."""
    if is_manager(u):
        return 'a.deleted_at IS NULL', []
    return "a.deleted_at IS NULL AND a.tier <> 'Excluded' AND " + _SCOPE, [u['id'], u['id']]


def activity_scope(u):
    """Predicate over activity alias `x` LEFT JOIN account `a`."""
    if is_manager(u):
        return 'x.deleted_at IS NULL', []
    return ("x.deleted_at IS NULL AND ((x.account_id IS NULL AND x.owner_user_id = ?) OR "
            "(a.id IS NOT NULL AND a.deleted_at IS NULL AND a.tier <> 'Excluded' AND (x.owner_user_id = ? OR " + _SCOPE + ")))",
            [u['id'], u['id'], u['id'], u['id']])


def note_scope(u):
    if is_manager(u):
        return 'n.deleted_at IS NULL', []
    return ("n.deleted_at IS NULL AND a.deleted_at IS NULL AND a.tier <> 'Excluded' AND (n.author_user_id = ? OR " + _SCOPE + ")",
            [u['id'], u['id'], u['id']])


def _account_visible(conn, u, account_id):
    w, p = account_scope(u)
    r = conn.execute('SELECT a.* FROM account a WHERE a.id = ? AND ' + w, [account_id] + p).fetchone()
    if not r:
        raise CrmError(404, 'not_found', 'Account not found (or not in your territory).')
    return dict(r)


# ------------------------------------------------------------------ audited writes
def _get(conn, table, rid):
    return _d(conn.execute(f'SELECT * FROM {table} WHERE id = ?', (rid,)).fetchone())


def _audit(conn, u, action, table, rid, old, new, now, undo_of=None):
    cur = conn.execute('INSERT INTO audit_log (at, user_id, action, table_name, row_id, old_row, new_row, undo_of) VALUES (?,?,?,?,?,?,?,?)',
                       (now, u['id'] if u else None, action, table, str(rid),
                        json.dumps(old, sort_keys=True) if old is not None else None,
                        json.dumps(new, sort_keys=True) if new is not None else None, undo_of))
    return cur.lastrowid


def _insert(conn, u, table, data, action, now):
    cols = list(data)
    cur = conn.execute(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [data[c] for c in cols])
    rid = data.get('id', cur.lastrowid)
    new = _get(conn, table, rid)
    _audit(conn, u, action, table, rid, None, new, now)
    return new


def _update(conn, u, table, rid, changes, action, now, undo_of=None):
    old = _get(conn, table, rid)
    if old is None:
        raise CrmError(404, 'not_found', f'{table} {rid} not found.')
    changes = {k: v for k, v in changes.items() if k != 'id'}       # ids never change
    if changes:
        conn.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in changes)} WHERE id = ?", list(changes.values()) + [rid])
    new = _get(conn, table, rid)
    aid = _audit(conn, u, action, table, rid, old, new, now, undo_of)
    return new, aid


# ------------------------------------------------------------------ reads: meta, accounts
def meta(conn, u):
    terr = 'SELECT t.id, t.name, t.kind, (SELECT count(*) FROM account_territory x WHERE x.territory_id=t.id) AS accounts FROM territory t'
    if is_manager(u):
        territories = _rows(conn.execute(terr + ' ORDER BY t.kind DESC, t.name'))
    else:
        territories = _rows(conn.execute(terr + ' WHERE t.id IN (SELECT territory_id FROM assignment WHERE user_id=? AND ends_on IS NULL) ORDER BY t.name', (u['id'],)))
    tiers = _rows(conn.execute('SELECT * FROM tier_display ORDER BY sort_order'))
    if not is_manager(u):
        tiers = [t for t in tiers if t['state'] != 'Excluded']
    return dict(user=u, tiers=tiers, territories=territories,
                override_reasons=_rows(conn.execute('SELECT * FROM open_activity_override_reason ORDER BY code')),
                users=list_users(conn) if is_manager(u) else [dict(u)],
                load=dict(conn.execute('SELECT key, value FROM load_meta').fetchall()),
                prototype=True)


# next open activity / last touch (completed activity or note) for account alias `a`; dates only, never money
NEXT_SQL = "(SELECT min(x.starts_at) FROM activity x WHERE x.account_id = a.id AND x.status = 'open' AND x.deleted_at IS NULL)"
TOUCH_SQL = ("(SELECT max(d) FROM (SELECT max(substr(x.completed_at,1,10)) AS d FROM activity x WHERE x.account_id = a.id AND x.status = 'done' AND x.deleted_at IS NULL "
             "UNION ALL SELECT max(substr(n.describes_at,1,10)) FROM note n WHERE n.account_id = a.id AND n.deleted_at IS NULL))")
BUYER_SQL = "(SELECT c.full_name FROM contact c WHERE c.account_id = a.id AND c.deleted_at IS NULL ORDER BY c.id LIMIT 1)"

ACCOUNT_LIST = ("SELECT a.id, a.name, a.address_line1, a.city, a.state, a.zip, a.phone, a.tier, td.label AS tier_label, "
                "td.colour_name AS tier_colour, td.colour_hex AS tier_colour_hex, a.owner_user_id, "
                "(SELECT group_concat(t.name, ' | ') FROM account_territory xt JOIN territory t ON t.id = xt.territory_id WHERE xt.account_id = a.id) AS territories, "
                + NEXT_SQL + " AS next_activity, " + TOUCH_SQL + " AS last_touch, " + BUYER_SQL + " AS buyer "
                "FROM account a JOIN tier_display td ON td.state = a.tier ")

# Saved list views (Salesforce-style). Each is a fixed predicate; nothing user-typed reaches the SQL.
LIST_VIEWS = {
    'mine': ('My accounts', 'a.owner_user_id = ?'),
    'ab': ('A and B accounts', "a.tier IN ('A','B')"),
    'buying': ('Buying accounts (A, B, C)', "a.tier IN ('A','B','C')"),
    'nonext': ('Buying accounts with no next step', "a.tier IN ('A','B','C') AND " + NEXT_SQL + " IS NULL"),
    'nobuyer': ('Buying accounts with no buyer on file', "a.tier IN ('A','B','C') AND " + BUYER_SQL + " IS NULL"),
    'prospects': ('Opportunities (O)', "a.tier = 'O'"),
    'dormant': ('Dormant', "a.tier = 'Dormant'"),
}
ACCOUNT_SORTS = {
    'tier': 'td.sort_order, a.name COLLATE NOCASE, a.id',
    'name': 'a.name COLLATE NOCASE, a.id',
    'city': 'a.city COLLATE NOCASE, a.name COLLATE NOCASE, a.id',
    'state': 'a.state, a.city COLLATE NOCASE, a.name COLLATE NOCASE, a.id',
    'next': 'next_activity IS NULL, next_activity, a.name COLLATE NOCASE, a.id',
    'touch': 'last_touch IS NULL, last_touch DESC, a.name COLLATE NOCASE, a.id',
}


def search_accounts(conn, u, q='', city='', state='', tier='', territory='', limit=50, offset=0, view='', sort=''):
    w, p = account_scope(u)
    where, params = [w], list(p)
    for term in (q or '').split():
        where.append("(a.name LIKE ? OR a.other_names LIKE ? OR a.address_line1 LIKE ?)")
        params += [f'%{term}%'] * 3
    if city:
        where.append('a.city LIKE ?'); params.append(f'%{city}%')
    if state:
        where.append('upper(a.state) = ?'); params.append(state.upper())
    if tier:
        where.append('a.tier = ?'); params.append(tier)
    if territory:
        where.append('EXISTS (SELECT 1 FROM account_territory ft WHERE ft.account_id = a.id AND ft.territory_id = ?)')
        params.append(int(territory))
    if view:
        if view not in LIST_VIEWS:
            raise CrmError(400, 'bad_view', 'Unknown list view.')
        where.append('(' + LIST_VIEWS[view][1] + ')')
        if view == 'mine':
            params.append(u['id'])
    wsql = ' WHERE ' + ' AND '.join(where)
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    total = conn.execute('SELECT count(*) FROM account a' + wsql, params).fetchone()[0]
    order = ACCOUNT_SORTS.get(sort or 'tier', ACCOUNT_SORTS['tier'])
    rows = _rows(conn.execute(ACCOUNT_LIST + wsql + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?', params + [limit, offset]))
    return dict(total=total, limit=limit, offset=offset, rows=rows)


def global_search(conn, u, q='', limit=8):
    """Header search box: accounts and buyers, both limited to the caller's scope."""
    q = (q or '').strip()
    if len(q) < 2:
        return dict(q=q, accounts=[], accounts_total=0, contacts=[])
    limit = max(1, min(int(limit), 25))
    accounts = search_accounts(conn, u, q=q, limit=limit)
    w, p = account_scope(u)
    where, params = [w, 'c.deleted_at IS NULL'], list(p)
    for term in q.split():
        where.append('c.full_name LIKE ?'); params.append(f'%{term}%')
    contacts = _rows(conn.execute(
        "SELECT c.id, c.full_name, c.job_title, c.business_phone, c.mobile_phone, a.id AS account_id, a.name AS account_name, a.city, a.state, "
        "a.tier, td.label AS tier_label, td.colour_name AS tier_colour, td.colour_hex AS tier_colour_hex "
        "FROM contact c JOIN account a ON a.id = c.account_id JOIN tier_display td ON td.state = a.tier WHERE " + ' AND '.join(where) +
        ' ORDER BY td.sort_order, c.full_name COLLATE NOCASE LIMIT ?', params + [limit]))
    return dict(q=q, accounts=accounts['rows'], accounts_total=accounts['total'], contacts=contacts)


ACTIVITY_SELECT = ("SELECT x.id, x.kind, x.account_id, x.owner_user_id, x.author_user_id, x.subject, x.starts_at, x.duration_min, "
                   "x.confirmed, x.status, x.completed_at, x.override_reason, x.is_demo, x.created_at, x.deleted_at, "
                   "a.name AS account_name, a.city AS account_city, a.state AS account_state, a.phone AS account_phone, "
                   # tier label + colour are DERIVED from the account at read time; nothing is stored on the activity
                   "a.tier AS tier, td.label AS tier_label, td.colour_name AS tier_colour, td.colour_hex AS tier_colour_hex, "
                   "coalesce(td.sort_order, 99) AS tier_sort, ou.name AS owner_name, au.name AS author_name "
                   "FROM activity x LEFT JOIN account a ON a.id = x.account_id LEFT JOIN tier_display td ON td.state = a.tier "
                   "JOIN app_user ou ON ou.id = x.owner_user_id JOIN app_user au ON au.id = x.author_user_id ")


def get_activity(conn, u, aid, include_deleted=False):
    w, p = activity_scope(u)
    if include_deleted and is_manager(u):
        w = '1=1'
    r = conn.execute(ACTIVITY_SELECT + ' WHERE x.id = ? AND ' + w, [aid] + p).fetchone()
    if not r:
        raise CrmError(404, 'not_found', 'Activity not found (or not yours).')
    return dict(r)


def get_account(conn, u, account_id):
    acct = _account_visible(conn, u, account_id)
    td = _d(conn.execute('SELECT * FROM tier_display WHERE state=?', (acct['tier'],)).fetchone())
    acct.update(tier_label=td['label'], tier_colour=td['colour_name'], tier_colour_hex=td['colour_hex'])
    own = conn.execute('SELECT name FROM app_user WHERE id=?', (acct['owner_user_id'],)).fetchone() if acct.get('owner_user_id') else None
    acct['owner_name'] = own['name'] if own else None
    acct['last_touch'] = conn.execute('SELECT ' + TOUCH_SQL + ' FROM account a WHERE a.id=?', (account_id,)).fetchone()[0]
    if not is_manager(u):
        for k in ('tier_basis', 'match_classes', 'source_mix', 'load_notes', 'exclusion_code'):
            acct.pop(k, None)
    aw, ap = activity_scope(u)
    nw, np_ = note_scope(u)
    out = dict(
        account=acct,
        identities=_rows(conn.execute('SELECT kind, value FROM account_identity WHERE account_id=? ORDER BY kind, value', (account_id,))),
        contacts=_rows(conn.execute('SELECT id, full_name, job_title, business_phone, mobile_phone FROM contact WHERE account_id=? AND deleted_at IS NULL ORDER BY id', (account_id,))),
        territories=_rows(conn.execute('SELECT t.id, t.name, t.kind FROM account_territory x JOIN territory t ON t.id=x.territory_id WHERE x.account_id=? ORDER BY t.name', (account_id,))),
        notes=_rows(conn.execute('SELECT n.id, n.text, n.describes_at, n.entered_at, n.is_demo, n.author_user_id, au.name AS author_name '
                                 'FROM note n JOIN account a ON a.id=n.account_id JOIN app_user au ON au.id=n.author_user_id '
                                 'WHERE n.account_id=? AND ' + nw + ' ORDER BY n.describes_at DESC, n.id DESC', [account_id] + np_)),
        activities=_rows(conn.execute(ACTIVITY_SELECT + ' WHERE x.account_id=? AND ' + aw + ' ORDER BY x.starts_at DESC, x.id DESC', [account_id] + ap)),
        legacy_act_activities=_rows(conn.execute('SELECT act_activity_id, type_name, subject, starts_at, is_cleared, scheduled_for, snapshot_file, snapshot_read_at '
                                                 'FROM legacy_act_activity WHERE account_id=? ORDER BY starts_at', (account_id,))),
        tier_history=_rows(conn.execute('SELECT tier, effective_from, basis FROM tier_history WHERE account_id=? ORDER BY id DESC', (account_id,))) if is_manager(u) else
        _rows(conn.execute('SELECT tier, effective_from FROM tier_history WHERE account_id=? ORDER BY id DESC', (account_id,))))
    return out


# ------------------------------------------------------------------ activities
def _ts(s, field='starts_at'):
    try:
        return datetime.fromisoformat(str(s)).replace(tzinfo=None).strftime('%Y-%m-%dT%H:%M')
    except (TypeError, ValueError):
        raise CrmError(400, 'bad_time', f'{field} must be an ISO date-time like 2026-11-23T09:30.')


def _day(s, field='date'):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        raise CrmError(400, 'bad_date', f'{field} must be YYYY-MM-DD.')


def _check_override(conn, reason):
    if reason and not conn.execute('SELECT 1 FROM open_activity_override_reason WHERE code=?', (reason,)).fetchone():
        raise CrmError(400, 'bad_override_reason', 'Override reason must be one of the named reasons.')


def _one_open_rule(conn, account_id, exclude_id, override_reason):
    """One OPEN activity per account. A second needs a named override reason."""
    if not account_id:
        return None
    _check_override(conn, override_reason)
    other = conn.execute("SELECT id, kind, starts_at FROM activity WHERE account_id=? AND status='open' AND deleted_at IS NULL AND id IS NOT ?",
                         (account_id, exclude_id)).fetchone()
    if other and not override_reason:
        raise CrmError(409, 'open_activity_exists',
                       f"This account already has an open {other['kind']} (activity {other['id']}, {other['starts_at']}). "
                       "Complete, cancel or move that one, or give a named override reason.")
    return override_reason if other else None


def _owner_for(conn, u, owner_user_id):
    owner = int(owner_user_id) if owner_user_id not in (None, '') else u['id']
    if owner != u['id'] and not is_manager(u):
        raise CrmError(403, 'owner_scope', 'A rep can only schedule for themselves.')
    get_user(conn, owner)
    return owner


def create_activity(conn, u, data, now=None, is_demo=0):
    now = now or now_iso()
    kind = data.get('kind')
    if kind not in KINDS:
        raise CrmError(400, 'bad_kind', 'kind must be Call, Meeting or Event.')
    account_id = data.get('account_id') or None
    if account_id:
        acct = _account_visible(conn, u, account_id)
        if acct['tier'] == 'Excluded':
            raise CrmError(409, 'excluded_account', 'Excluded accounts cannot be scheduled.')
    elif kind != 'Event':
        raise CrmError(400, 'account_required', 'A Call or Meeting needs an account.')
    owner = _owner_for(conn, u, data.get('owner_user_id'))
    override = _one_open_rule(conn, account_id, None, data.get('override_reason') or None)
    try:
        duration = int(data.get('duration_min') or 30)
    except (TypeError, ValueError):
        raise CrmError(400, 'bad_duration', 'duration_min must be a number of minutes.')
    row = _insert(conn, u, 'activity', dict(
        kind=kind, account_id=account_id, owner_user_id=owner, author_user_id=u['id'],
        subject=(data.get('subject') or '').strip()[:300], starts_at=_ts(data.get('starts_at')),
        duration_min=max(5, min(duration, 24 * 60)), confirmed=1 if data.get('confirmed') else 0,
        status='open', override_reason=override, is_demo=1 if is_demo else 0, created_at=now), 'activity.create', now)
    conn.commit()
    return get_activity(conn, u, row['id'])


def _own_activity(conn, u, aid, include_deleted=False):
    a = get_activity(conn, u, aid, include_deleted)
    if not is_manager(u) and a['owner_user_id'] != u['id']:
        raise CrmError(403, 'owner_scope', 'Only the owner or a manager can change this activity.')
    return a


def move_activity(conn, u, aid, data, now=None):
    """Move = UPDATE in place. The id is the same before and after, for life."""
    now = now or now_iso()
    a = _own_activity(conn, u, aid)
    ch = {}
    if data.get('starts_at'):
        ch['starts_at'] = _ts(data['starts_at'])
    if data.get('duration_min'):
        ch['duration_min'] = max(5, min(int(data['duration_min']), 24 * 60))
    if data.get('owner_user_id') not in (None, ''):
        ch['owner_user_id'] = _owner_for(conn, u, data['owner_user_id'])
    if 'confirmed' in data:
        ch['confirmed'] = 1 if data['confirmed'] else 0
    if 'subject' in data:
        ch['subject'] = (data['subject'] or '').strip()[:300]
    if not ch:
        raise CrmError(400, 'nothing_to_change', 'Nothing to change.')
    _update(conn, u, 'activity', a['id'], ch, 'activity.move', now)
    conn.commit()
    return get_activity(conn, u, a['id'])


def set_activity_status(conn, u, aid, status, override_reason=None, now=None):
    """complete / cancel / reopen. All three are reversible: reopen puts it back, and undo restores the exact prior row."""
    now = now or now_iso()
    if status not in ('open', 'done', 'cancelled'):
        raise CrmError(400, 'bad_status', 'status must be open, done or cancelled.')
    a = _own_activity(conn, u, aid)
    if a['status'] == status:
        raise CrmError(409, 'no_change', f'Activity is already {status}.')
    ch = dict(status=status, completed_at=now if status == 'done' else None)
    if status == 'open':
        ch['override_reason'] = _one_open_rule(conn, a['account_id'], a['id'], override_reason or None)
    action = {'open': 'activity.reopen', 'done': 'activity.complete', 'cancelled': 'activity.cancel'}[status]
    _update(conn, u, 'activity', a['id'], ch, action, now)
    conn.commit()
    return get_activity(conn, u, a['id'])


def soft_delete_activity(conn, u, aid, now=None):
    now = now or now_iso()
    a = _own_activity(conn, u, aid)
    _update(conn, u, 'activity', a['id'], dict(deleted_at=now), 'activity.soft_delete', now)
    conn.commit()
    return dict(id=a['id'], deleted=True, note='Soft delete only. A manager can restore it from Audit / Undo.')


def calendar(conn, u, owner_user_id, start, days=1):
    owner = _owner_for(conn, u, owner_user_id)
    d0 = _day(start, 'start')
    days = max(1, min(int(days), 31))
    d1 = d0 + timedelta(days=days)
    w, p = activity_scope(u)
    acts = _rows(conn.execute(ACTIVITY_SELECT + ' WHERE x.owner_user_id=? AND x.starts_at >= ? AND x.starts_at < ? AND ' + w +
                              ' ORDER BY x.starts_at, x.id', [owner, d0.isoformat(), d1.isoformat()] + p))
    out = []
    for i in range(days):
        d = (d0 + timedelta(days=i)).isoformat()
        out.append(dict(date=d, weekday=(d0 + timedelta(days=i)).strftime('%A'), activities=[a for a in acts if a['starts_at'][:10] == d]))
    weeks = territory_weeks(conn, u, (d0 - timedelta(days=6)).isoformat(), d1.isoformat(), owner)
    return dict(owner_user_id=owner, start=d0.isoformat(), days=out, territory_weeks=weeks)


def call_board(conn, u, owner_user_id, day):
    """Open Calls for one owner on one date, ordered A then B then C then O."""
    owner = _owner_for(conn, u, owner_user_id)
    d = _day(day).isoformat()
    w, p = activity_scope(u)
    rows = _rows(conn.execute(ACTIVITY_SELECT + " WHERE x.owner_user_id=? AND x.kind='Call' AND x.status='open' AND substr(x.starts_at,1,10)=? AND " + w +
                              ' ORDER BY tier_sort, x.starts_at, x.id', [owner, d] + p))
    for r in rows:
        r['contacts'] = _rows(conn.execute('SELECT full_name, business_phone, mobile_phone FROM contact WHERE account_id=? AND deleted_at IS NULL ORDER BY id LIMIT 3', (r['account_id'],)))
    return dict(owner_user_id=owner, date=d, weekday=_day(day).strftime('%A'), calls=rows)


# ------------------------------------------------------------------ notes
def add_note(conn, u, data, now=None, is_demo=0):
    now = now or now_iso()
    text = (data.get('text') or '').strip()
    if not text:
        raise CrmError(400, 'empty_note', 'Note text is required.')
    acct = _account_visible(conn, u, data.get('account_id'))
    row = _insert(conn, u, 'note', dict(account_id=acct['id'], author_user_id=u['id'], text=text[:8000],
                                        describes_at=_ts(data.get('describes_at') or now, 'describes_at'), entered_at=now,
                                        is_demo=1 if is_demo else 0), 'note.create', now)
    conn.commit()
    return row


# ------------------------------------------------------------------ territory weeks
def territory_weeks(conn, u, start, end, owner_user_id=None):
    where, params = ['w.deleted_at IS NULL', 'w.week_start >= ?', 'w.week_start < ?'], [_day(start).isoformat(), _day(end).isoformat()]
    if not is_manager(u):
        where.append('w.owner_user_id = ?'); params.append(u['id'])
    elif owner_user_id not in (None, ''):
        where.append('w.owner_user_id = ?'); params.append(int(owner_user_id))
    return _rows(conn.execute('SELECT w.id, w.owner_user_id, ou.name AS owner_name, w.territory_id, t.name AS territory_name, w.week_start, w.label, w.is_demo '
                              'FROM territory_week w JOIN app_user ou ON ou.id=w.owner_user_id LEFT JOIN territory t ON t.id=w.territory_id WHERE ' +
                              ' AND '.join(where) + ' ORDER BY w.week_start, ou.name', params))


def create_territory_week(conn, u, data, now=None, is_demo=0):
    now = now or now_iso()
    owner = _owner_for(conn, u, data.get('owner_user_id'))
    ws = _day(data.get('week_start'), 'week_start')
    if ws.weekday() != 6:
        raise CrmError(400, 'not_sunday', 'week_start must be a Sunday.')
    tid = data.get('territory_id') or None
    if tid and not conn.execute('SELECT 1 FROM territory WHERE id=?', (tid,)).fetchone():
        raise CrmError(400, 'bad_territory', 'Unknown territory.')
    row = _insert(conn, u, 'territory_week', dict(owner_user_id=owner, territory_id=tid, week_start=ws.isoformat(),
                                                  label=(data.get('label') or '').strip()[:200], is_demo=1 if is_demo else 0, created_at=now),
                  'territory_week.create', now)
    conn.commit()
    return row


# ------------------------------------------------------------------ manager surfaces
def set_tier(conn, u, account_id, tier, basis='', now=None):
    require_manager(u)
    now = now or now_iso()
    if tier not in TIERS:
        raise CrmError(400, 'bad_tier', 'Unknown tier.')
    _update(conn, u, 'account', account_id, dict(tier=tier, tier_basis=(basis or 'set by manager')[:300]), 'account.set_tier', now)
    conn.execute('INSERT INTO tier_history (account_id, tier, effective_from, basis, set_by_user_id) VALUES (?,?,?,?,?)',
                 (account_id, tier, now, (basis or 'set by manager')[:300], u['id']))
    conn.commit()
    return get_account(conn, u, account_id)['account']


def rep_activity_report(conn, u, start, end):
    """Per rep, per day: notes entered, activities completed, open reminders. Counts only, no money."""
    require_manager(u)
    d0, d1 = _day(start, 'from'), _day(end, 'to')
    if d1 < d0 or (d1 - d0).days > 92:
        raise CrmError(400, 'bad_range', 'Range must be 1 to 93 days.')
    lo, hi = d0.isoformat(), (d1 + timedelta(days=1)).isoformat()
    cells = {}

    def add(sql, key):
        for r in conn.execute(sql, (lo, hi)):
            c = cells.setdefault((r['uid'], r['d']), dict(notes_entered=0, activities_completed=0, open_reminders=0, includes_demo=0))
            c[key] += r['n']
            c['includes_demo'] = max(c['includes_demo'], 1 if r['demo'] else 0)
    add("SELECT author_user_id uid, substr(entered_at,1,10) d, count(*) n, max(is_demo) demo FROM note WHERE deleted_at IS NULL AND entered_at>=? AND entered_at<? GROUP BY 1,2", 'notes_entered')
    add("SELECT owner_user_id uid, substr(completed_at,1,10) d, count(*) n, max(is_demo) demo FROM activity WHERE deleted_at IS NULL AND status='done' AND completed_at>=? AND completed_at<? GROUP BY 1,2", 'activities_completed')
    add("SELECT owner_user_id uid, substr(starts_at,1,10) d, count(*) n, max(is_demo) demo FROM activity WHERE deleted_at IS NULL AND status='open' AND starts_at>=? AND starts_at<? GROUP BY 1,2", 'open_reminders')
    out = []
    for usr in list_users(conn):
        days, tot = [], dict(notes_entered=0, activities_completed=0, open_reminders=0)
        for i in range((d1 - d0).days + 1):
            d = (d0 + timedelta(days=i)).isoformat()
            c = cells.get((usr['id'], d), dict(notes_entered=0, activities_completed=0, open_reminders=0, includes_demo=0))
            days.append(dict(date=d, **c))
            for k in tot:
                tot[k] += c[k]
        out.append(dict(user_id=usr['id'], name=usr['name'], role=usr['role'], totals=tot, days=days))
    return {'from': d0.isoformat(), 'to': d1.isoformat(), 'reps': out}


def review_queue(conn, u, reason='', q='', limit=50, offset=0):
    require_manager(u)
    where, params = ['1=1'], []
    if reason:
        where.append('primary_reason = ?'); params.append(reason)
    for term in (q or '').split():
        where.append('(store_name LIKE ? OR contact_name LIKE ? OR city LIKE ?)'); params += [f'%{term}%'] * 3
    w = ' WHERE ' + ' AND '.join(where)
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    return dict(total=conn.execute('SELECT count(*) FROM identity_review' + w, params).fetchone()[0], limit=limit, offset=offset,
                reasons=_rows(conn.execute('SELECT primary_reason AS reason, count(*) AS n FROM identity_review GROUP BY 1 ORDER BY 2 DESC')),
                rows=_rows(conn.execute('SELECT * FROM identity_review' + w + ' ORDER BY primary_reason, review_group, id LIMIT ? OFFSET ?', params + [limit, offset])))


def audit_list(conn, u, limit=100, offset=0, table=''):
    require_manager(u)
    where, params = ['1=1'], []
    if table:
        where.append('l.table_name = ?'); params.append(table)
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    rows = _rows(conn.execute('SELECT l.*, au.name AS user_name FROM audit_log l LEFT JOIN app_user au ON au.id=l.user_id WHERE ' + ' AND '.join(where) +
                              ' ORDER BY l.id DESC LIMIT ? OFFSET ?', params + [limit, offset]))
    for r in rows:
        r['old_row'] = json.loads(r['old_row']) if r['old_row'] else None
        r['new_row'] = json.loads(r['new_row']) if r['new_row'] else None
        r['can_undo'] = r['undone_by'] is None and r['table_name'] in UNDOABLE
    return dict(total=conn.execute('SELECT count(*) FROM audit_log l WHERE ' + ' AND '.join(where), params).fetchone()[0], rows=rows)


def undo(conn, u, audit_id, now=None):
    """Restore the row to exactly what it was before the audited write. The undo is itself audited (and undoable)."""
    require_manager(u)
    now = now or now_iso()
    e = _d(conn.execute('SELECT * FROM audit_log WHERE id=?', (audit_id,)).fetchone())
    if not e:
        raise CrmError(404, 'not_found', 'Audit entry not found.')
    if e['undone_by']:
        raise CrmError(409, 'already_undone', f"Already undone by audit entry {e['undone_by']}.")
    table = e['table_name']
    if table not in UNDOABLE:
        raise CrmError(400, 'not_undoable', f'{table} writes cannot be undone here.')
    rid = e['row_id'] if table == 'account' else int(e['row_id'])
    cur = _get(conn, table, rid)
    if cur is None:
        raise CrmError(404, 'not_found', 'Row no longer exists.')
    if e['old_row'] is None:                       # undo of an insert = soft delete, never a hard delete
        ch = dict(deleted_at=now)
    else:
        old = json.loads(e['old_row'])
        ch = {k: v for k, v in old.items() if k != 'id' and k in cur}
    try:
        new, aid = _update(conn, u, table, rid, ch, 'undo:' + e['action'], now, undo_of=e['id'])
    except sqlite3.IntegrityError:
        conn.rollback()
        raise CrmError(409, 'undo_conflict', 'Undo would leave two open activities on one account. Close or override the other one first.')
    if table == 'account' and new['tier'] != cur['tier']:
        conn.execute('INSERT INTO tier_history (account_id, tier, effective_from, basis, set_by_user_id) VALUES (?,?,?,?,?)',
                     (rid, new['tier'], now, f"undo of audit entry {e['id']}", u['id']))
    conn.execute('UPDATE audit_log SET undone_by=? WHERE id=?', (aid, e['id']))
    conn.commit()
    return dict(undone=e['id'], audit_id=aid, table=table, row=new)


# ------------------------------------------------------------------ analytics (counts and dates only - never money)
_BOOK = "a.deleted_at IS NULL AND a.tier <> 'Excluded' AND " + _SCOPE      # one person's book, whatever their role


def _tier_rows(conn, u, counts):
    out = []
    for t in conn.execute('SELECT * FROM tier_display ORDER BY sort_order'):
        if t['state'] == 'Excluded' and not is_manager(u):
            continue
        out.append(dict(state=t['state'], label=t['label'], colour_name=t['colour_name'], colour_hex=t['colour_hex'], n=counts.get(t['state'], 0)))
    return out


def dashboard(conn, u, today=None):
    """Home page numbers for the caller's scope. A rep gets their own book only; a manager gets the company plus one row per person."""
    t0 = _day(today, 'today') if today else date.today()
    day, wk = t0.isoformat(), t0 - timedelta(days=t0.weekday())
    d7, d30 = (t0 - timedelta(days=7)).isoformat(), (t0 - timedelta(days=29)).isoformat()
    w, p = account_scope(u)
    abase = ' FROM account a WHERE ' + w
    one = lambda sql, params: conn.execute(sql, params).fetchone()[0]
    mix = {r[0]: r[1] for r in conn.execute('SELECT a.tier, count(*)' + abase + ' GROUP BY 1', p)}
    buying = "a.tier IN ('A','B','C')"
    xw, xp = activity_scope(u)
    xbase = ' FROM activity x LEFT JOIN account a ON a.id = x.account_id WHERE ' + xw
    nw, np_ = note_scope(u)
    kpi = dict(
        accounts=sum(n for t, n in mix.items() if t != 'Excluded'),
        buying=mix.get('A', 0) + mix.get('B', 0) + mix.get('C', 0),
        prospects=mix.get('O', 0), dormant=mix.get('Dormant', 0),
        ab_no_next=one("SELECT count(*)" + abase + " AND a.tier IN ('A','B') AND " + NEXT_SQL + ' IS NULL', p),
        buying_no_next=one('SELECT count(*)' + abase + ' AND ' + buying + ' AND ' + NEXT_SQL + ' IS NULL', p),
        buying_touched_30d=one('SELECT count(*)' + abase + ' AND ' + buying + ' AND ' + TOUCH_SQL + ' >= ?', p + [d30]),
        open_activities=one("SELECT count(*)" + xbase + " AND x.status='open'", xp),
        overdue=one("SELECT count(*)" + xbase + " AND x.status='open' AND substr(x.starts_at,1,10) < ?", xp + [day]),
        due_this_week=one("SELECT count(*)" + xbase + " AND x.status='open' AND substr(x.starts_at,1,10) >= ? AND substr(x.starts_at,1,10) < ?",
                          xp + [wk.isoformat(), (wk + timedelta(days=7)).isoformat()]),
        done_7d=one("SELECT count(*)" + xbase + " AND x.status='done' AND substr(x.completed_at,1,10) >= ?", xp + [d7]),
        notes_7d=one('SELECT count(*) FROM note n JOIN account a ON a.id = n.account_id WHERE ' + nw + ' AND substr(n.entered_at,1,10) >= ?', np_ + [d7]),
    )
    # 14-day strip: the last 7 days completed, today + the next 6 scheduled
    lo, hi = (t0 - timedelta(days=7)).isoformat(), (t0 + timedelta(days=7)).isoformat()
    done = {r[0]: r[1] for r in conn.execute("SELECT substr(x.completed_at,1,10), count(*)" + xbase + " AND x.status='done' AND x.completed_at >= ? AND x.completed_at < ? GROUP BY 1", xp + [lo, hi])}
    sched = {r[0]: r[1] for r in conn.execute("SELECT substr(x.starts_at,1,10), count(*)" + xbase + " AND x.status='open' AND x.starts_at >= ? AND x.starts_at < ? GROUP BY 1", xp + [lo, hi])}
    trend = []
    for i in range(-7, 7):
        d = t0 + timedelta(days=i)
        trend.append(dict(date=d.isoformat(), weekday=d.strftime('%a'), completed=done.get(d.isoformat(), 0), scheduled=sched.get(d.isoformat(), 0)))
    by_kind = _rows(conn.execute('SELECT x.kind, x.status, count(*) AS n' + xbase + ' AND x.starts_at >= ? AND x.starts_at < ? GROUP BY 1, 2 ORDER BY 1, 2',
                                 xp + [wk.isoformat(), (wk + timedelta(days=7)).isoformat()]))
    by_state = _rows(conn.execute(
        "SELECT upper(a.state) AS state, sum(a.tier='A') AS a, sum(a.tier='B') AS b, sum(a.tier='C') AS c, sum(a.tier='O') AS o, "
        "sum(a.tier='Dormant') AS dormant, count(*) AS total" + abase + " AND a.tier <> 'Excluded' AND coalesce(a.state,'') <> '' "
        "GROUP BY 1 ORDER BY (sum(a.tier='A') + sum(a.tier='B') + sum(a.tier='C')) DESC, total DESC LIMIT 12", p))
    quality = dict(
        buying=kpi['buying'],
        buying_no_phone=one('SELECT count(*)' + abase + ' AND ' + buying + " AND coalesce(a.phone,'') = ''", p),
        buying_no_buyer=one('SELECT count(*)' + abase + ' AND ' + buying + ' AND ' + BUYER_SQL + ' IS NULL', p),
        buying_no_coords=one('SELECT count(*)' + abase + ' AND ' + buying + ' AND a.latitude IS NULL', p),
        all_no_coords=one('SELECT count(*)' + abase + " AND a.tier <> 'Excluded' AND a.latitude IS NULL", p))
    books = []
    for usr in (list_users(conn) if is_manager(u) else [dict(u)]):
        bp = [usr['id'], usr['id']]
        b = conn.execute("SELECT count(*) AS accounts, coalesce(sum(a.tier='A'),0) AS a, coalesce(sum(a.tier='B'),0) AS b, coalesce(sum(a.tier='C'),0) AS c, "
                         "coalesce(sum(a.tier='O'),0) AS o, coalesce(sum(a.tier IN ('A','B','C') AND " + NEXT_SQL + " IS NOT NULL),0) AS buying_with_next, "
                         "coalesce(sum(a.tier IN ('A','B','C') AND " + TOUCH_SQL + " >= ?),0) AS buying_touched_30d FROM account a WHERE " + _BOOK, [d30] + bp).fetchone()
        row = dict(user_id=usr['id'], name=usr['name'], role=usr['role'], region=usr.get('region'), **dict(b))
        row['buying'] = row['a'] + row['b'] + row['c']
        row['open'] = one("SELECT count(*) FROM activity WHERE owner_user_id=? AND status='open' AND deleted_at IS NULL", [usr['id']])
        row['overdue'] = one("SELECT count(*) FROM activity WHERE owner_user_id=? AND status='open' AND deleted_at IS NULL AND substr(starts_at,1,10) < ?", [usr['id'], day])
        row['done_7d'] = one("SELECT count(*) FROM activity WHERE owner_user_id=? AND status='done' AND deleted_at IS NULL AND substr(completed_at,1,10) >= ?", [usr['id'], d7])
        row['notes_7d'] = one('SELECT count(*) FROM note WHERE author_user_id=? AND deleted_at IS NULL AND substr(entered_at,1,10) >= ?', [usr['id'], d7])
        if row['accounts'] or row['open'] or row['done_7d'] or usr['id'] == u['id']:
            books.append(row)
    attention = _rows(conn.execute(ACCOUNT_LIST + ' WHERE ' + w + " AND a.tier IN ('A','B') AND " + NEXT_SQL + ' IS NULL '
                                   'ORDER BY td.sort_order, last_touch IS NOT NULL, last_touch, a.name COLLATE NOCASE LIMIT 8', p))
    mine = _rows(conn.execute(ACTIVITY_SELECT + " WHERE x.owner_user_id = ? AND x.status = 'open' AND " + xw + ' ORDER BY x.starts_at, x.id LIMIT 8', [u['id']] + xp))
    out = dict(today=day, week_start=wk.isoformat(), scope='company' if is_manager(u) else 'book', kpi=kpi, tier_mix=_tier_rows(conn, u, mix),
               trend=trend, by_kind=by_kind, by_state=by_state, quality=quality, books=books, attention=attention, my_open=mine,
               has_demo=bool(one('SELECT count(*) FROM activity WHERE is_demo=1 AND deleted_at IS NULL', [])))
    if is_manager(u):
        out['review_queue'] = one('SELECT count(*) FROM identity_review', [])
        out['unassigned_buying'] = one("SELECT count(*) FROM account a WHERE a.deleted_at IS NULL AND a.tier IN ('A','B','C') AND a.owner_user_id IS NULL AND NOT EXISTS "
                                       "(SELECT 1 FROM account_territory xt JOIN assignment xs ON xs.territory_id = xt.territory_id WHERE xt.account_id = a.id AND xs.ends_on IS NULL)", [])
    return out


def coverage_report(conn, u, today=None):
    """Manager: every map territory and rep book with its tier mix, who holds it (or Vacant), and how much of it has a next step / a recent touch."""
    require_manager(u)
    t0 = _day(today, 'today') if today else date.today()
    d30 = (t0 - timedelta(days=29)).isoformat()
    terr = _rows(conn.execute(
        "SELECT t.id, t.name, t.kind, (SELECT group_concat(au.name, ', ') FROM assignment s JOIN app_user au ON au.id = s.user_id WHERE s.territory_id = t.id AND s.ends_on IS NULL) AS rep, "
        "count(*) AS accounts, sum(a.tier='A') AS a, sum(a.tier='B') AS b, sum(a.tier='C') AS c, sum(a.tier='O') AS o, sum(a.tier='Dormant') AS dormant, "
        "sum(a.tier IN ('A','B','C') AND " + NEXT_SQL + " IS NOT NULL) AS buying_with_next, coalesce(sum(a.tier IN ('A','B','C') AND " + TOUCH_SQL + " >= ?), 0) AS buying_touched_30d "
        "FROM territory t JOIN account_territory xt ON xt.territory_id = t.id JOIN account a ON a.id = xt.account_id "
        "WHERE t.kind IN ('national_map','rep_book') AND a.deleted_at IS NULL AND a.tier <> 'Excluded' GROUP BY t.id "
        "ORDER BY (sum(a.tier='A') + sum(a.tier='B') + sum(a.tier='C')) DESC, accounts DESC, t.name", [d30]))
    for r in terr:
        r['buying'] = r['a'] + r['b'] + r['c']
    states = _rows(conn.execute(
        "SELECT upper(a.state) AS state, sum(a.tier='A') AS a, sum(a.tier='B') AS b, sum(a.tier='C') AS c, sum(a.tier='O') AS o, sum(a.tier='Dormant') AS dormant, count(*) AS total "
        "FROM account a WHERE a.deleted_at IS NULL AND a.tier <> 'Excluded' AND coalesce(a.state,'') <> '' GROUP BY 1 "
        "ORDER BY (sum(a.tier='A') + sum(a.tier='B') + sum(a.tier='C')) DESC, total DESC"))
    return dict(today=t0.isoformat(), territories=terr, states=states)


def map_points(conn, u):
    """Pins for the caller's scope: id, name, city, state, tier, lat, lon. Coordinates are ACT's cached ones, not re-verified."""
    w, p = account_scope(u)
    base = ' FROM account a WHERE ' + w + " AND a.tier <> 'Excluded'"
    box = ' AND a.latitude BETWEEN 17 AND 72 AND a.longitude BETWEEN -180 AND -64'
    pts = [[r[0], r[1], r[2], r[3], r[4], round(r[5], 4), round(r[6], 4)] for r in
           conn.execute('SELECT a.id, a.name, a.city, a.state, a.tier, a.latitude, a.longitude' + base + box, p)]
    total = conn.execute('SELECT count(*)' + base, p).fetchone()[0]
    counts = {}
    for r in pts:
        counts[r[4]] = counts.get(r[4], 0) + 1
    return dict(points=pts, total=total, unmapped=total - len(pts), tiers=[t for t in _tier_rows(conn, u, counts) if t['state'] != 'Excluded'])
