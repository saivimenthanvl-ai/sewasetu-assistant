# -*- coding: utf-8 -*-
"""
Database migration runner for Sewa Setu.
Applies pending migrations from app/migrations to PostgreSQL or SQLite.
"""

import os
import sys
import glob

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MIGRATIONS_DIR = os.path.join(BASE_DIR, "migrations")

import db


def run_migrations(conn=None):
    close_after = False
    if conn is None:
        conn = db.get_db()
        close_after = True

    is_sqlite = (conn.__class__.__module__ == "sqlite3")
    cur = conn.cursor()

    if is_sqlite:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR(100) PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
    else:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR(100) PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
    conn.commit()

    cur.execute("SELECT version FROM schema_migrations")
    applied = set(row[0] for row in cur.fetchall())

    migration_files = sorted(glob.glob(os.path.join(MIGRATIONS_DIR, "*.sql")))
    for mpath in migration_files:
        version = os.path.basename(mpath)
        if version not in applied:
            print(f"Applying migration: {version}")
            with open(mpath, "r", encoding="utf-8") as f:
                sql = f.read()

            if is_sqlite:
                # SQLite specific adaptations for 001 if needed
                sql_sqlite = sql.replace("JSONB", "TEXT")
                # Execute individual statements
                cur.executescript(sql_sqlite)
            else:
                cur.execute(sql)

            cur.execute("INSERT INTO schema_migrations (version) VALUES (%s)" if not is_sqlite else
                        "INSERT INTO schema_migrations (version) VALUES (?)", (version,))
            conn.commit()
            print(f"Applied migration: {version}")

    cur.close()
    if close_after:
        conn.close()


if __name__ == "__main__":
    run_migrations()
