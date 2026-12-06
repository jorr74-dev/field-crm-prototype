"""Compare two builds of the database, e.g. the current one and one re-anchored to another demo week
(FIELD_CRM_DEMO_MONDAY=YYYY-MM-DD python load.py --db other.db). Read-only.

  python reanchor_check.py current.db other.db
"""
import sqlite3, sys

def snap(p):
    c = sqlite3.connect(f'file:{p}?mode=ro', uri=True)
    tables = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    counts = {t: c.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}
    demo = c.execute("select min(starts_at), max(starts_at), count(*) from activity where is_demo=1").fetchone()
    real = c.execute("select count(*) from activity where is_demo=0").fetchone()[0]
    accounts = c.execute("select count(*), sum(length(name)) from account").fetchone()
    meta = dict(c.execute("select * from load_meta").fetchall()) if 'load_meta' in tables else {}
    return counts, demo, real, accounts, meta

live, new = snap(sys.argv[1]), snap(sys.argv[2])
print('table counts equal:', live[0] == new[0])
if live[0] != new[0]:
    print({k: (live[0].get(k), new[0].get(k)) for k in set(live[0]) | set(new[0]) if live[0].get(k) != new[0].get(k)})
print('live demo activity dates:', live[1])
print('new  demo activity dates:', new[1])
print('non-demo activities live/new:', live[2], new[2])
print('accounts identical (count, name bytes):', live[3] == new[3], live[3])
print('demo_week_monday live/new:', live[4].get('demo_week_monday'), new[4].get('demo_week_monday'))
