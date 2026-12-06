-- Field CRM prototype - SQLite schema (a simplified port of a larger Postgres design).
-- No seed rows here: users, tiers and override reasons are inserted by load.py.
-- Manager-only data. No money columns anywhere: no revenue, no amounts, no tier thresholds.
PRAGMA foreign_keys = ON;

CREATE TABLE app_user (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  full_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('manager','rep')),
  region TEXT,
  active INTEGER NOT NULL DEFAULT 1
);

-- ACT logins are NOT people. Kept as labels only (legacy login is not proof of the human author).
CREATE TABLE legacy_login (
  id INTEGER PRIMARY KEY,
  act_contact_guid TEXT UNIQUE,
  login_name TEXT,
  store_name TEXT,
  note TEXT
);

CREATE TABLE tier_display (          -- the ONLY place colour lives; joined at read time
  state TEXT PRIMARY KEY,
  label TEXT NOT NULL,               -- literal text, always rendered (colour is never the only signal)
  colour_name TEXT NOT NULL,
  colour_hex TEXT NOT NULL,
  sort_order INTEGER NOT NULL
);

CREATE TABLE account (
  id TEXT PRIMARY KEY,               -- = draft_account_id (DA-...) ; EX-... for excluded source rows
  name TEXT NOT NULL,
  address_line1 TEXT, address_line2 TEXT, city TEXT, state TEXT, zip TEXT,
  tier TEXT NOT NULL REFERENCES tier_display(state),   -- A,B,C,O,Dormant,Route-only,Excluded,Review
  tier_basis TEXT,
  phone TEXT,
  latitude REAL, longitude REAL, coord_source TEXT,
  owner_user_id INTEGER REFERENCES app_user(id),
  owner_hint TEXT, territory_hint TEXT,
  act_record_manager TEXT,           -- legacy ACT login text, a hint only
  source_mix TEXT, match_classes TEXT, other_names TEXT, load_notes TEXT,
  exclusion_code TEXT,
  deleted_at TEXT
);
CREATE INDEX account_name ON account(name COLLATE NOCASE);
CREATE INDEX account_state ON account(state);
CREATE INDEX account_tier ON account(tier);

CREATE TABLE account_identity (
  id INTEGER PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES account(id),
  kind TEXT NOT NULL CHECK (kind IN ('ACT_CONTACT_GUID','ACT_COMPANY_ID','QB_LABEL','NATIONAL_KEY','ORDER_SYSTEM_CLIENT_ID')),
  value TEXT NOT NULL,
  UNIQUE (kind, value, account_id)
);
CREATE INDEX account_identity_acct ON account_identity(account_id);
CREATE INDEX account_identity_val ON account_identity(kind, value);

CREATE TABLE identity_review (       -- review queue: never accounts
  id INTEGER PRIMARY KEY,
  review_group TEXT NOT NULL, source TEXT, source_row_id TEXT, store_name TEXT, contact_name TEXT,
  address_line1 TEXT, address_line2 TEXT, city TEXT, state TEXT, zip TEXT, country TEXT,
  primary_reason TEXT, all_reasons TEXT, reason_detail TEXT,
  candidate_count INTEGER, candidates TEXT, prior_match_alternatives TEXT,
  rows_in_review_group INTEGER, act_company_id TEXT, record_manager TEXT
);
CREATE INDEX identity_review_reason ON identity_review(primary_reason);

CREATE TABLE contact (
  id INTEGER PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES account(id),
  act_contact_guid TEXT,
  full_name TEXT, job_title TEXT,
  business_phone TEXT, mobile_phone TEXT,
  deleted_at TEXT
);
CREATE INDEX contact_acct ON contact(account_id);

CREATE TABLE territory (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('national_map','act_group','rep_book')),
  act_group_id TEXT,
  UNIQUE (name, kind, act_group_id)
);
CREATE TABLE account_territory (
  account_id TEXT NOT NULL REFERENCES account(id),
  territory_id INTEGER NOT NULL REFERENCES territory(id),
  source TEXT,
  PRIMARY KEY (account_id, territory_id)
);
CREATE INDEX account_territory_t ON account_territory(territory_id);
CREATE TABLE assignment (            -- dated, so a territory outlives its rep
  id INTEGER PRIMARY KEY,
  territory_id INTEGER NOT NULL REFERENCES territory(id),
  user_id INTEGER NOT NULL REFERENCES app_user(id),
  starts_on TEXT NOT NULL, ends_on TEXT,
  source TEXT
);

CREATE TABLE tier_history (
  id INTEGER PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES account(id),
  tier TEXT NOT NULL REFERENCES tier_display(state),
  effective_from TEXT NOT NULL,
  basis TEXT,
  set_by_user_id INTEGER REFERENCES app_user(id)
);
CREATE INDEX tier_history_acct ON tier_history(account_id);

CREATE TABLE open_activity_override_reason (code TEXT PRIMARY KEY, label TEXT NOT NULL);

-- NO tier column, NO colour column, NO email / invite / attendee column. By design.
CREATE TABLE activity (
  id INTEGER PRIMARY KEY AUTOINCREMENT,      -- stable for life; a move is an UPDATE
  kind TEXT NOT NULL CHECK (kind IN ('Call','Meeting','Event')),
  account_id TEXT REFERENCES account(id),
  owner_user_id INTEGER NOT NULL REFERENCES app_user(id),
  author_user_id INTEGER NOT NULL REFERENCES app_user(id),
  subject TEXT,
  starts_at TEXT NOT NULL,                   -- local ISO 'YYYY-MM-DDTHH:MM'
  duration_min INTEGER NOT NULL DEFAULT 30,
  confirmed INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0,1)),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled')),
  completed_at TEXT,
  override_reason TEXT REFERENCES open_activity_override_reason(code),
  is_demo INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  deleted_at TEXT
);
-- one OPEN activity per account unless a named override reason is recorded
CREATE UNIQUE INDEX activity_one_open ON activity(account_id)
  WHERE status='open' AND deleted_at IS NULL AND override_reason IS NULL AND account_id IS NOT NULL;
CREATE INDEX activity_owner_start ON activity(owner_user_id, starts_at);
CREATE INDEX activity_acct ON activity(account_id);

CREATE TABLE territory_week (               -- the Sunday marker is its own object, not an activity
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES app_user(id),
  territory_id INTEGER REFERENCES territory(id),
  week_start TEXT NOT NULL,                  -- a Sunday, YYYY-MM-DD
  label TEXT,
  is_demo INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  deleted_at TEXT,
  CHECK (strftime('%w', week_start) = '0')
);

CREATE TABLE note (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id TEXT NOT NULL REFERENCES account(id),
  author_user_id INTEGER NOT NULL REFERENCES app_user(id),
  text TEXT NOT NULL,
  describes_at TEXT NOT NULL,
  entered_at TEXT NOT NULL,
  is_demo INTEGER NOT NULL DEFAULT 0,
  deleted_at TEXT
);
CREATE INDEX note_acct ON note(account_id);

-- Read-only imported snapshots of ACT activities found in local call-board cache files. Never editable.
CREATE TABLE legacy_act_activity (
  id INTEGER PRIMARY KEY,
  act_activity_id TEXT NOT NULL,
  account_id TEXT REFERENCES account(id),
  act_contact_guid TEXT,
  type_name TEXT, subject TEXT, starts_at TEXT, ends_at TEXT,
  is_cleared INTEGER, scheduled_for TEXT, company_text TEXT,
  snapshot_file TEXT, snapshot_read_at TEXT
);
CREATE INDEX legacy_act_acct ON legacy_act_activity(account_id);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  user_id INTEGER REFERENCES app_user(id),
  action TEXT NOT NULL,
  table_name TEXT NOT NULL,
  row_id TEXT NOT NULL,
  old_row TEXT,            -- JSON of the full row before, NULL for an insert
  new_row TEXT,            -- JSON of the full row after
  undo_of INTEGER REFERENCES audit_log(id),
  undone_by INTEGER REFERENCES audit_log(id)
);

CREATE TABLE load_meta (key TEXT PRIMARY KEY, value TEXT);

-- Nothing is hard-deleted: the database itself refuses.
CREATE TRIGGER no_delete_activity BEFORE DELETE ON activity BEGIN SELECT RAISE(ABORT, 'hard delete forbidden: use soft delete'); END;
CREATE TRIGGER no_delete_note BEFORE DELETE ON note BEGIN SELECT RAISE(ABORT, 'hard delete forbidden: use soft delete'); END;
CREATE TRIGGER no_delete_account BEFORE DELETE ON account BEGIN SELECT RAISE(ABORT, 'hard delete forbidden: use soft delete'); END;
CREATE TRIGGER no_delete_contact BEFORE DELETE ON contact BEGIN SELECT RAISE(ABORT, 'hard delete forbidden: use soft delete'); END;
CREATE TRIGGER no_delete_tweek BEFORE DELETE ON territory_week BEGIN SELECT RAISE(ABORT, 'hard delete forbidden: use soft delete'); END;
CREATE TRIGGER no_delete_tier_history BEFORE DELETE ON tier_history BEGIN SELECT RAISE(ABORT, 'hard delete forbidden'); END;
CREATE TRIGGER no_delete_audit BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
-- Activity ids never change.
CREATE TRIGGER activity_id_immutable BEFORE UPDATE OF id ON activity WHEN NEW.id <> OLD.id
  BEGIN SELECT RAISE(ABORT, 'activity id is immutable'); END;
