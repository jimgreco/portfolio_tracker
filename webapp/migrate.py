"""Apply db/NNN_*.sql in order, once each. Never run by the server itself.

    MIGRATION_DATABASE_URL=postgresql://portfolio_migrator:...@shared_db/portfolio \
    MIGRATION_ROLE=portfolio_owner python migrate.py

Production connects as the migration login and assumes the nonlogin owner, so
every object is owned by portfolio_owner. Refuses to run with DATABASE_URL set:
the runtime must never hold migration access.
"""
import os
import re
import sys

import psycopg2

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'db')


def migration_files():
    return sorted(f for f in os.listdir(DIR) if re.fullmatch(r'\d{3}_[a-z0-9_]+\.sql', f))


def migrate(url, role=None):
    conn = psycopg2.connect(url)
    ran = []
    try:
        with conn.cursor() as cur:
            if role:
                if not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', role):
                    raise RuntimeError('MIGRATION_ROLE is not a valid role name')
                cur.execute(f'SET ROLE "{role}"')
            cur.execute("SELECT pg_advisory_lock(hashtext('portfolio-migrate'))")
            cur.execute("""CREATE TABLE IF NOT EXISTS app_schema_versions (
                name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
            conn.commit()
            cur.execute('SELECT name FROM app_schema_versions')
            applied = {r[0] for r in cur.fetchall()}
        for name in migration_files():
            if name in applied:
                continue
            with open(os.path.join(DIR, name)) as f:
                sql = f.read()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql)
                    cur.execute('INSERT INTO app_schema_versions(name) VALUES (%s)', (name,))
                conn.commit()
            except Exception as exc:
                conn.rollback()
                raise RuntimeError(f'{name}: {exc}') from None
            ran.append(name)
    finally:
        conn.close()
    return ran


if __name__ == '__main__':
    url = os.environ.get('MIGRATION_DATABASE_URL')
    if not url:
        sys.exit('MIGRATION_DATABASE_URL is required')
    if os.environ.get('DATABASE_URL'):
        sys.exit('Unset DATABASE_URL before migrating')
    try:
        ran = migrate(url, os.environ.get('MIGRATION_ROLE') or None)
    except Exception as exc:
        sys.exit(f'Migration failed: {exc}')
    print('applied ' + ', '.join(ran) if ran else 'schema up to date')
