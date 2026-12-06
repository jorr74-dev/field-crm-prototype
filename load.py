"""Field CRM prototype - deterministic loader. Builds crm.db from LOCAL export files only (all read-only).

  python sample_data.py                 # writes a FICTIONAL set of source files into sample_data/ and builds crm.db
  python load.py [--db path] [--no-demo]

The loader reads three source folders. Each can be pointed somewhere else with an environment variable:

  FIELD_CRM_IDENTITY_DIR   output of the identity build        (default: sample_data/identity)
  FIELD_CRM_ACT_DIR        cached ACT export, JSON             (default: sample_data/act_cache)
  FIELD_CRM_REP_BOOK_DIR   one management snapshot per rep     (default: sample_data/rep_books)

The expected files and columns are documented in README.md ("Input format"); sample_data.py writes a small
fictional example of every one of them.

No network. No credentials. Never writes outside this folder. Rerun = identical database content.
"""
import csv
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import crm

HERE = Path(__file__).resolve().parent
SAMPLE = HERE / 'sample_data'
SRC = Path(os.environ.get('FIELD_CRM_IDENTITY_DIR') or SAMPLE / 'identity')      # identity-build output (CSV + counts)
TA = Path(os.environ.get('FIELD_CRM_ACT_DIR') or SAMPLE / 'act_cache')           # cached ACT export (JSON)
MCC = Path(os.environ.get('FIELD_CRM_REP_BOOK_DIR') or SAMPLE / 'rep_books')     # one snapshot file per rep book
LOAD_TS = '2026-11-16T00:00:00'          # date of the identity draft; fixed so reloads are identical
# Fixed anchor week for the DEMO seed. FIELD_CRM_DEMO_MONDAY (an ISO Monday) re-anchors a demo build
# without changing the default the tests rely on.
DEMO_MONDAY = date.fromisoformat(os.environ.get('FIELD_CRM_DEMO_MONDAY', '2026-11-23'))
assert DEMO_MONDAY.weekday() == 0, 'FIELD_CRM_DEMO_MONDAY must be a Monday'
DEMO_NOW = f'{DEMO_MONDAY.isoformat()}T08:00:00'

# All people below are fictional placeholders.
USERS = [  # id, short name, full name, role, region
    (1, 'Rowan', 'Rowan (Regional Manager)', 'manager', None),
    (2, 'Emery', 'Emery (Owner)', 'manager', None),
    (3, 'Riley', 'Riley Sample', 'rep', 'New England'),
    (4, 'Harper', 'Harper Example', 'rep', 'Great Plains'),
    (5, 'Skyler', 'Skyler', 'rep', None),
    (6, 'Quinn', 'Quinn', 'rep', None),
]
OWNER_HINT_TO_USER = {'Rowan': 1, 'Emery': 2, 'Quinn': 6}     # hints with no seeded user stay text only
# The national-map hint 'Harper' is a LEGACY shared login for one region ('Harper Mid-Atlantic'), not the rep Harper (user 4).
# It is deliberately not mapped to a user: a legacy login is not proof of a person, so that territory stays vacant.
REP_BOOKS = [  # territory name, management snapshot file, user id. Identity fields only are read; sales fields are never touched.
    ('New England book', 'new-england.json', 3),
    ('Great Plains book', 'great-plains.json', 4),
    ('Michigan book', 'michigan.json', 5),
]
# ACT groups whose member list is cached locally: (group name, member-list file in the ACT folder). Missing files are skipped.
GROUP_MEMBER_FILES = [('Portland Metro', 'act_group_portland_metro_contacts.json'),
                      ('Seattle Metro', 'act_group_seattle_metro_contacts.json')]


def configure(identity_dir=None, act_dir=None, rep_book_dir=None):
    """Point the loader at other source folders (used by sample_data.py and the tests)."""
    global SRC, TA, MCC
    SRC = Path(identity_dir) if identity_dir else SRC
    TA = Path(act_dir) if act_dir else TA
    MCC = Path(rep_book_dir) if rep_book_dir else MCC


def _nk(s):
    return re.sub(r'[^A-Z0-9]+', ' ', re.sub(r'\([^)]*\)', ' ', (s or '').upper())).strip()


def _ak(s):
    return re.sub(r'[^A-Z0-9]+', ' ', (s or '').upper().split('|')[0]).strip()
TIER_DISPLAY = [  # state, literal label, colour name, hex, sort
    ('A', 'A', 'red', '#c62828', 1), ('B', 'B', 'orange', '#e65100', 2), ('C', 'C', 'pink', '#d81b7a', 3), ('O', 'O', 'blue', '#1565c0', 4),
    ('Dormant', 'Dormant', 'grey', '#616161', 5), ('Route-only', 'Route-only', 'teal', '#00695c', 6),
    ('Review', 'Review', 'brown', '#6d4c41', 7), ('Excluded', 'Excluded', 'black', '#212121', 8),
]
OVERRIDES = [('SECOND_BUYER', 'Second buyer / different person at the same store'),
             ('EVENT_PLUS_FOLLOWUP', 'Store event plus a separate follow-up'),
             ('MANAGER_REQUEST', 'Manager asked for an extra touch'),
             ('SPLIT_VISIT', 'Visit split across two days')]
MONEY = re.compile(r'\$\s*\d[\d,]*(\.\d+)?')


def jload(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def nomoney(s):
    """Belt and braces: no dollar amount may enter this database."""
    return MONEY.sub('[amount removed]', s) if isinstance(s, str) else s


def read_csv(name):
    with open(SRC / name, encoding='utf-8-sig', newline='') as f:
        first = f.readline()
        assert first.startswith('# MANAGER-ONLY'), name
        return [{k: nomoney(v) for k, v in r.items()} for r in csv.DictReader(f)]


def fmt_phone(p):
    p = re.sub(r'\D', '', str(p or ''))
    return f'({p[:3]}) {p[3:6]}-{p[6:]}' if len(p) == 10 else (p or None)


def build(db_path, demo=True):
    db_path = Path(db_path)
    assert HERE in db_path.resolve().parents or os.environ.get('FIELD_CRM_ALLOW_TMP') == '1', 'database must live inside the project folder'
    tmp = db_path.with_suffix('.building')
    for folder, must in ((SRC, 'identity_counts.json'), (TA, 'act_contacts.json'), (MCC, REP_BOOKS[0][1])):
        if not (folder / must).is_file():
            raise SystemExit(f'{folder / must} not found. Run "python sample_data.py" for fictional sample files, '
                             'or set FIELD_CRM_IDENTITY_DIR / FIELD_CRM_ACT_DIR / FIELD_CRM_REP_BOOK_DIR.')
    if tmp.exists():
        tmp.unlink()
    conn = crm.connect(str(tmp))
    conn.executescript((HERE / 'schema.sql').read_text(encoding='utf-8'))
    conn.executemany('INSERT INTO app_user (id, name, full_name, role, region) VALUES (?,?,?,?,?)', USERS)
    conn.executemany('INSERT INTO tier_display VALUES (?,?,?,?,?)', TIER_DISPLAY)
    conn.executemany('INSERT INTO open_activity_override_reason VALUES (?,?)', OVERRIDES)

    counts = jload(SRC / 'identity_counts.json')
    draft = read_csv('account_identity_draft.csv')
    review = read_csv('identity_review.csv')
    excluded = read_csv('identity_excluded.csv')
    contacts = {c['id']: c for c in jload(TA / 'act_contacts.json')}
    groups = jload(TA / 'act_groups.json')

    # ---- territories: ACT groups are seeds (membership is cached only for the groups in GROUP_MEMBER_FILES)
    for g in sorted(groups, key=lambda g: g['id']):
        conn.execute("INSERT INTO territory (name, kind, act_group_id) VALUES (?, 'act_group', ?)", (nomoney(g['name']).strip(), g['id']))
    nat_names = sorted({t for r in draft for t in r['territory_hint'].split('|') if t})
    for n in nat_names:
        conn.execute("INSERT INTO territory (name, kind, act_group_id) VALUES (?, 'national_map', '')", (n,))
    terr_id = {r['name']: r['id'] for r in conn.execute("SELECT id, name FROM territory WHERE kind='national_map'")}

    # ---- accounts
    guid_account = {}
    terr_owners = defaultdict(Counter)
    n_contacts = n_coords = 0
    for r in sorted(draft, key=lambda r: r['draft_account_id']):
        aid = r['draft_account_id']
        guids = [g for g in r['act_contact_guids'].split('|') if g]
        cs = [contacts[g] for g in guids if g in contacts]
        phone = next((fmt_phone(c['businessPhone']) for c in cs if c.get('businessPhone')), None)
        lat = lon = src = None
        for c in cs:
            b = c.get('businessAddress') or {}
            if b.get('latitude') and b.get('longitude'):
                lat, lon, src = b['latitude'], b['longitude'], 'ACT cache 2026-08-06 businessAddress (not re-verified)'
                n_coords += 1
                break
        owners = [o for o in r['owner_hint'].split('|') if o]
        owner_uid = OWNER_HINT_TO_USER.get(owners[0]) if len(owners) == 1 else None
        conn.execute('INSERT INTO account (id, name, address_line1, address_line2, city, state, zip, tier, tier_basis, phone, latitude, longitude, coord_source, '
                     'owner_user_id, owner_hint, territory_hint, act_record_manager, source_mix, match_classes, other_names, load_notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (aid, r['canonical_name'] or '(no name)', r['address_line1'], r['address_line2'], r['city'], r['state'], r['zip'], r['proposed_state'],
                      r['proposed_state_basis'], phone, lat, lon, src, owner_uid, r['owner_hint'], r['territory_hint'],
                      ' | '.join(sorted({nomoney(c.get('recordManager') or '') for c in cs} - {''})) or None,
                      r['sources'], r['match_classes'], r['other_names'], r['notes']))
        conn.execute('INSERT INTO tier_history (account_id, tier, effective_from, basis) VALUES (?,?,?,?)',
                     (aid, r['proposed_state'], LOAD_TS, 'identity draft 2026-11-16: ' + r['proposed_state_basis']))
        for kind, col in (('ACT_CONTACT_GUID', 'act_contact_guids'), ('ACT_COMPANY_ID', 'act_company_ids'), ('QB_LABEL', 'quickbooks_customer_labels'),
                          ('NATIONAL_KEY', 'national_identity_keys'), ('ORDER_SYSTEM_CLIENT_ID', 'order_system_client_ids')):
            for v in sorted({v for v in r[col].split('|') if v}):
                conn.execute('INSERT INTO account_identity (account_id, kind, value) VALUES (?,?,?)', (aid, kind, v))
        for g in guids:
            guid_account[g] = aid
        for c in cs:                                   # buyers: only when the ACT row carries a person or a phone
            if c.get('fullName') or c.get('businessPhone') or c.get('mobilePhone'):
                conn.execute('INSERT INTO contact (account_id, act_contact_guid, full_name, job_title, business_phone, mobile_phone) VALUES (?,?,?,?,?,?)',
                             (aid, c['id'], nomoney(c.get('fullName')), nomoney(c.get('jobTitle')), fmt_phone(c.get('businessPhone')), fmt_phone(c.get('mobilePhone'))))
                n_contacts += 1
        for t in [t for t in r['territory_hint'].split('|') if t]:
            conn.execute('INSERT INTO account_territory VALUES (?,?,?)', (aid, terr_id[t], 'national account map current_territory'))
            for o in owners:
                terr_owners[t][o] += 1

    # ---- assignments: only where every owner hint inside a territory names the same seeded user
    n_assign = 0
    for t in sorted(terr_owners):
        if len(terr_owners[t]) == 1:
            uid = OWNER_HINT_TO_USER.get(next(iter(terr_owners[t])))
            if uid:
                conn.execute('INSERT INTO assignment (territory_id, user_id, starts_on, source) VALUES (?,?,?,?)',
                             (terr_id[t], uid, LOAD_TS[:10], 'national account map current_owner (hint, unconfirmed)'))
                n_assign += 1

    # ---- rep books: Shipping-backed management snapshots name each rep's current book (membership, not completeness).
    # An account joins a book only on ONE unambiguous identity match: address+zip, else name+state. No whole-state assignment.
    by_addr, by_name = defaultdict(set), defaultdict(set)
    for r in draft:
        if _ak(r['address_line1']):
            by_addr[(_ak(r['address_line1']), (r['zip'] or '')[:5])].add(r['draft_account_id'])
        for nm in [r['canonical_name']] + [x for x in r['other_names'].split('|') if x]:
            if _nk(nm):
                by_name[(_nk(nm), (r['state'] or '').upper())].add(r['draft_account_id'])
    rep_books = {}
    for tname, fname, uid in REP_BOOKS:
        book = jload(MCC / fname)
        tid = conn.execute("INSERT INTO territory (name, kind, act_group_id) VALUES (?, 'rep_book', '')", (tname,)).lastrowid
        conn.execute('INSERT INTO assignment (territory_id, user_id, starts_on, source) VALUES (?,?,?,?)',
                     (tid, uid, LOAD_TS[:10], f"management snapshot {fname} as of {book.get('as_of')} + rep roster (rep -> territory)"))
        n_assign += 1
        stat = Counter()
        for m in sorted(book['accounts'], key=lambda m: m['id']):
            ia = by_addr.get((_ak(m.get('address')), (m.get('zip') or '')[:5]), set()) if _ak(m.get('address')) else set()
            inn = by_name.get((_nk(m.get('name')), (m.get('state') or '').upper()), set())
            hit = (ia & inn) if len(ia & inn) == 1 else ia if len(ia) == 1 else inn if len(inn) == 1 else None
            if not hit:
                stat['ambiguous' if (ia or inn) else 'unmatched'] += 1
                continue
            aid = next(iter(hit))
            new = conn.execute('INSERT OR IGNORE INTO account_territory VALUES (?,?,?)', (aid, tid, 'management snapshot ' + fname)).rowcount
            stat['linked' if new else 'duplicate_row_same_account'] += 1
            conn.execute('UPDATE account SET owner_user_id=? WHERE id=? AND owner_user_id IS NULL', (uid, aid))
        rep_books[tname] = dict(snapshot_rows=len(book['accounts']), **dict(sorted(stat.items())))

    # ---- ACT group membership: only some groups have a locally cached member list
    n_group_links = 0
    gid = {g['name']: g['id'] for g in groups}
    for gname, fname in GROUP_MEMBER_FILES:
        p = TA / fname
        if gname in gid and p.exists():
            t = conn.execute("SELECT id FROM territory WHERE kind='act_group' AND act_group_id=?", (gid[gname],)).fetchone()[0]
            for c in jload(p):
                a = guid_account.get(c.get('id'))
                if a:
                    n_group_links += conn.execute('INSERT OR IGNORE INTO account_territory VALUES (?,?,?)', (a, t, 'ACT group member list ' + fname)).rowcount

    # ---- excluded rows: logins become legacy_login, the rest become Excluded accounts (history kept, never on a rep surface)
    n_login = n_excl = 0
    for r in sorted(excluded, key=lambda r: (r['source'], r['source_row_id'])):
        if r['exclusion_code'] == 'ACT_USER_LOGIN':
            conn.execute('INSERT INTO legacy_login (act_contact_guid, login_name, store_name, note) VALUES (?,?,?,?)',
                         (r['source_row_id'], r['contact_name'], r['store_name'], r['exclusion_detail']))
            n_login += 1
            continue
        aid = 'EX-' + hashlib.sha256((r['source'] + '|' + r['source_row_id']).encode()).hexdigest()[:12].upper()
        conn.execute('INSERT INTO account (id, name, address_line1, city, state, zip, tier, tier_basis, source_mix, exclusion_code, load_notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                     (aid, r['store_name'] or r['contact_name'] or '(no name)', r['address_line1'], r['city'], r['state'], r['zip'], 'Excluded',
                      r['exclusion_detail'], r['source'], r['exclusion_code'], 'contact name on source row: ' + r['contact_name'] if r['contact_name'] else None))
        conn.execute('INSERT INTO tier_history (account_id, tier, effective_from, basis) VALUES (?,?,?,?)', (aid, 'Excluded', LOAD_TS, r['exclusion_code']))
        conn.execute('INSERT INTO account_identity (account_id, kind, value) VALUES (?,?,?)',
                     (aid, 'ACT_CONTACT_GUID' if r['source'] == 'ACT_CONTACT' else 'NATIONAL_KEY', r['source_row_id']))
        n_excl += 1

    # ---- review queue: its own table, never accounts
    cols = ['review_group', 'source', 'source_row_id', 'store_name', 'contact_name', 'address_line1', 'address_line2', 'city', 'state', 'zip', 'country',
            'primary_reason', 'all_reasons', 'reason_detail', 'candidate_count', 'candidates', 'prior_match_alternatives', 'rows_in_review_group',
            'act_company_id', 'record_manager']
    conn.executemany(f"INSERT INTO identity_review ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [[r[c] for c in cols] for r in review])

    # ---- ACT activity snapshots found in local call-board caches (*call_board*.json) (read-only legacy; subject + times only)
    n_legacy = n_legacy_linked = 0
    legacy_files = []
    for p in sorted(TA.glob('*call_board*.json')):
        try:
            d = jload(p)
        except (ValueError, OSError):
            continue
        raw = d.get('raw_owned') if isinstance(d, dict) else None
        if not isinstance(raw, list):
            continue
        legacy_files.append(p.name)
        for a in sorted(raw, key=lambda a: a.get('id', '')):
            g = next((c.get('id') for c in (a.get('contacts') or []) if c.get('id') in guid_account), None) or \
                next((c.get('id') for c in (a.get('contacts') or [])), None)
            acct = guid_account.get(g)
            conn.execute('INSERT INTO legacy_act_activity (act_activity_id, account_id, act_contact_guid, type_name, subject, starts_at, ends_at, is_cleared, '
                         'scheduled_for, company_text, snapshot_file, snapshot_read_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                         (a.get('id'), acct, g, a.get('activityTypeName'), nomoney(a.get('subject')), a.get('startTime'), a.get('endTime'),
                          1 if a.get('isCleared') else 0, a.get('scheduledFor'), nomoney(a.get('scheduledWithCompany')), p.name, d.get('read_at')))
            n_legacy += 1
            n_legacy_linked += 1 if acct else 0

    n_demo = seed_demo(conn) if demo else dict(activities=0, notes=0, territory_weeks=0)

    # ---- reconciliation (hard asserts against the source)
    q = lambda s, *a: conn.execute(s, a).fetchone()[0]
    by_state = dict(conn.execute("SELECT tier, count(*) FROM account WHERE id LIKE 'DA-%' GROUP BY 1").fetchall())
    rec = dict(
        accounts_loaded=q("SELECT count(*) FROM account WHERE id LIKE 'DA-%'"), accounts_expected=counts['draft_accounts'],
        by_state_loaded=dict(sorted(by_state.items())), by_state_expected=dict(sorted(counts['draft_by_state'].items())),
        review_rows_loaded=q('SELECT count(*) FROM identity_review'), review_rows_expected=counts['total']['review'],
        review_groups_loaded=q('SELECT count(DISTINCT review_group) FROM identity_review'), review_groups_expected=counts['review_groups'],
        excluded_source_rows=n_login + n_excl, excluded_expected=counts['total']['excluded'],
        excluded_as_accounts=q("SELECT count(*) FROM account WHERE tier='Excluded'"), excluded_as_legacy_login=n_login,
        accounts_with_act_guid=q("SELECT count(DISTINCT account_id) FROM account_identity WHERE kind='ACT_CONTACT_GUID' AND account_id LIKE 'DA-%'"),
        accounts_with_act_guid_expected=counts['draft_with_act_guid'],
        accounts_with_qb_label=q("SELECT count(DISTINCT account_id) FROM account_identity WHERE kind='QB_LABEL'"),
        accounts_with_qb_label_expected=counts['draft_with_qb_label'],
        accounts_with_act_company=q("SELECT count(DISTINCT account_id) FROM account_identity WHERE kind='ACT_COMPANY_ID'"),
        accounts_with_act_company_expected=counts['draft_with_act_company_id'],
        identity_rows=q('SELECT count(*) FROM account_identity'),
        contacts=n_contacts, accounts_with_phone=q("SELECT count(*) FROM account WHERE phone IS NOT NULL"), accounts_with_cached_coords=n_coords,
        territories_act_group=q("SELECT count(*) FROM territory WHERE kind='act_group'"), territories_act_group_expected=counts['act_groups_not_identity_rows'],
        territories_national_map=len(nat_names), account_territory_links=q('SELECT count(*) FROM account_territory'),
        act_group_member_links=n_group_links, assignments=n_assign, rep_books=rep_books,
        assignments_by_user=dict(conn.execute('SELECT u.name, count(*) FROM assignment s JOIN app_user u ON u.id=s.user_id GROUP BY 1 ORDER BY 1').fetchall()),
        accounts_owned_by_user=dict(conn.execute('SELECT u.name, count(*) FROM account a JOIN app_user u ON u.id=a.owner_user_id GROUP BY 1 ORDER BY 1').fetchall()),
        tier_history_rows=q('SELECT count(*) FROM tier_history'),
        legacy_act_activities=n_legacy, legacy_act_activities_linked_to_account=n_legacy_linked, legacy_act_files=legacy_files,
        real_activities=q('SELECT count(*) FROM activity WHERE is_demo=0'), real_notes=q('SELECT count(*) FROM note WHERE is_demo=0'),
        demo_activities=q('SELECT count(*) FROM activity WHERE is_demo=1'), demo_notes=q('SELECT count(*) FROM note WHERE is_demo=1'),
        demo_territory_weeks=q('SELECT count(*) FROM territory_week WHERE is_demo=1'), audit_rows=q('SELECT count(*) FROM audit_log'),
        app_users=q('SELECT count(*) FROM app_user'))
    assert rec['accounts_loaded'] == rec['accounts_expected'], rec
    assert rec['by_state_loaded'] == rec['by_state_expected'], rec
    assert rec['review_rows_loaded'] == rec['review_rows_expected'], rec
    assert rec['review_groups_loaded'] == rec['review_groups_expected'], rec
    assert rec['excluded_source_rows'] == rec['excluded_expected'], rec
    assert rec['accounts_with_act_guid'] == rec['accounts_with_act_guid_expected'], rec
    assert rec['accounts_with_qb_label'] == rec['accounts_with_qb_label_expected'], rec
    assert rec['accounts_with_act_company'] == rec['accounts_with_act_company_expected'], rec
    assert rec['territories_act_group'] == rec['territories_act_group_expected'], rec
    assert q("SELECT count(*) FROM account a JOIN identity_review r ON r.source_row_id = a.id") == 0
    # no dollar amount anywhere in the database
    money_hits = 0
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        for row in conn.execute(f'SELECT * FROM {t}'):
            money_hits += sum(1 for v in row if isinstance(v, str) and MONEY.search(v))
    rec['dollar_amount_cells'] = money_hits
    assert money_hits == 0, 'dollar amount found in database'
    # content hash: identical on every rebuild
    h = hashlib.sha256()
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
        for row in conn.execute(f'SELECT * FROM {t} ORDER BY 1, 2'):
            h.update(repr((t, tuple(row))).encode())
    rec['content_sha256'] = h.hexdigest()
    conn.executemany('INSERT INTO load_meta VALUES (?,?)', [
        ('loaded_from', 'identity draft 2026-11-16 + ACT cache 2026-08-06 + management rep books 2026-09-22 (local files only)'),
        ('demo_seeded', '1' if demo else '0'), ('demo_week_monday', DEMO_MONDAY.isoformat()),
        ('accounts', str(rec['accounts_loaded'])), ('content_sha256', rec['content_sha256'])])
    conn.commit()
    conn.close()
    os.replace(tmp, db_path)
    return rec


def seed_demo(conn):
    """SMALL, clearly labelled DEMO rows (is_demo=1) so the calendar, call board and reports can be exercised.
    Written through the service layer, so the rules and the audit log apply to them too."""
    users = {u['id']: u for u in crm.list_users(conn)}
    mon = DEMO_MONDAY
    n = Counter()
    for uid in (1, 3, 4, 5, 6):                            # users whose ownership a local hint or rep book supports
        u = users[uid]
        pick = []
        for tier in ('O', 'C', 'B', 'A', 'Dormant'):        # deliberately not in A-B-C-O order: the board must sort them
            pick += [(r['id'], tier) for r in conn.execute('SELECT id FROM account WHERE owner_user_id=? AND tier=? ORDER BY id LIMIT 5', (uid, tier))]
        calls = [p for p in pick if p[1] in ('A', 'B', 'C', 'O')]
        board, rest = [], []
        seen = Counter()
        for p in calls:
            (board if seen[p[1]] < 2 else rest).append(p)
            seen[p[1]] += 1
        for i, (aid, _) in enumerate(board):
            crm.create_activity(conn, u, dict(kind='Call', account_id=aid, starts_at=f'{mon}T{9 + i // 6:02d}:{(i % 6) * 10:02d}', duration_min=10,
                                              subject='[DEMO] Monday call'), now=DEMO_NOW, is_demo=1)
            n['activities'] += 1
        for i, (aid, _) in enumerate(rest[:4]):
            d = mon + timedelta(days=1 + i)
            crm.create_activity(conn, u, dict(kind='Meeting', account_id=aid, starts_at=f'{d}T{10 + i}:00', duration_min=60, confirmed=i % 2,
                                              subject='[DEMO] Store visit'), now=DEMO_NOW, is_demo=1)
            n['activities'] += 1
        for i, (aid, _) in enumerate(rest[4:7]):
            d = mon - timedelta(days=5 - i)                  # previous week
            a = crm.create_activity(conn, u, dict(kind='Call', account_id=aid, starts_at=f'{d}T14:00', duration_min=10, subject='[DEMO] Follow-up call'),
                                    now=f'{d}T08:00:00', is_demo=1)
            crm.set_activity_status(conn, u, a['id'], 'cancelled' if i == 2 else 'done', now=f'{d}T14:20:00')
            crm.add_note(conn, u, dict(account_id=aid, text='[DEMO] Sample note, not ACT history. Spoke with the buyer; follow up next cycle.',
                                       describes_at=f'{d}T14:00'), now=f'{d}T17:30:00', is_demo=1)
            n['activities'] += 1
            n['notes'] += 1
        if board:                                            # one named-override example: a second open activity on one account
            crm.create_activity(conn, u, dict(kind='Meeting', account_id=board[-1][0], starts_at=f'{mon + timedelta(days=2)}T15:00', duration_min=45,
                                              subject='[DEMO] Second buyer meeting', override_reason='SECOND_BUYER'), now=DEMO_NOW, is_demo=1)
            n['activities'] += 1
        t = conn.execute('SELECT territory_id FROM assignment WHERE user_id=? ORDER BY territory_id LIMIT 1', (uid,)).fetchone()
        for k in (-1, 6):
            crm.create_territory_week(conn, u, dict(week_start=(mon + timedelta(days=k)).isoformat(), territory_id=t[0] if t else None,
                                                    label='[DEMO] territory week'), now=DEMO_NOW, is_demo=1)
            n['territory_weeks'] += 1
    crm.create_activity(conn, users[1], dict(kind='Event', starts_at=f'{mon + timedelta(days=4)}T16:00', duration_min=60, subject='[DEMO] Team wrap-up (no account)'),
                        now=DEMO_NOW, is_demo=1)
    n['activities'] += 1
    return dict(n)


if __name__ == '__main__':
    args = sys.argv[1:]
    db = args[args.index('--db') + 1] if '--db' in args else str(HERE / 'crm.db')
    rec = build(db, demo='--no-demo' not in args)
    print('Field CRM prototype loader - reconciliation (all asserts passed)')
    print(json.dumps(rec, indent=1))
    print('database:', db)
