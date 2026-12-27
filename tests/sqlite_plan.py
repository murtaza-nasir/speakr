"""The query plan of SQLite for the indexes of the app's own database."""

import sqlite3

from sqlalchemy import text

from src.app import db


def plan_without_statistics(query, *tables):
    """The steps of EXPLAIN QUERY PLAN for query, as strings.

    The statistics of the few rows left by other tests (PRAGMA optimize) can
    make a scan the better plan in the shared test database. The tables and
    indexes are therefore copied into a database without rows.
    """
    created = db.session.execute(text(
        "SELECT tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type = 'index'")).fetchall()
    bare = sqlite3.connect(":memory:")
    try:
        for table, sql in created:
            if table in tables:
                bare.execute(sql)
        return [str(row) for row in bare.execute("EXPLAIN QUERY PLAN " + query)]
    finally:
        bare.close()
