# -*- coding: utf-8 -*-
"""
Database abstraction layer supporting PostgreSQL (production) and SQLite (testing/evaluation).
"""

import os
import configparser
import psycopg2

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
config = configparser.ConfigParser()
config.read(os.path.join(BASE_DIR, "config", "app.ini"))

_SQLITE_CONN = None


def get_db():
    sqlite_path = os.environ.get("SQLITE_DB_PATH")
    if sqlite_path:
        import sqlite3
        conn = sqlite3.connect(sqlite_path, check_same_thread=False)
        # Enable foreign keys
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    return psycopg2.connect(
        host=os.environ.get("DB_HOST") or config.get("database", "host", fallback="db"),
        port=os.environ.get("DB_PORT") or config.get("database", "port", fallback="5432"),
        dbname=os.environ.get("DB_NAME") or config.get("database", "name", fallback="sewasetu"),
        user=os.environ.get("DB_USER") or config.get("database", "user", fallback="sewasetu"),
        password=os.environ.get("DB_PASSWORD") or config.get("database", "password", fallback="sewasetu123"),
    )
