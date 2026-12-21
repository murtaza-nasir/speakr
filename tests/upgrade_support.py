"""Schema-upgrade fixtures and helpers shared by the upgrade tests.

Moved verbatim out of tests/test_upgrade_path.py and
tests/test_upgrade_mailr_api.py so importing tests no longer depend on those
test modules.
"""
import os
import sqlite3

from flask import Flask

from src.database import db
from src.init_db import initialize_database
FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schemas")


FIXTURES = sorted(f for f in os.listdir(FIXTURE_DIR) if f.endswith(".sql"))


def _fixture_app(db_path):
    """A second Flask app bound to the fixture database.

    Flask-SQLAlchemy supports one db instance across several apps, so this runs
    the real initialize_database() against an arbitrary file without disturbing
    the suite-wide app that conftest configured.
    """
    app = Flask(f"upgrade_test_{os.path.basename(db_path)}")
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(app)
    return app
def _load(tmp_path, fixture):
    db_path = str(tmp_path / fixture.replace(".sql", ".db"))
    con = sqlite3.connect(db_path)
    con.executescript(open(os.path.join(FIXTURE_DIR, fixture)).read())
    con.commit()
    return db_path, con


def _columns(con, table):
    return {row[1] for row in con.execute(f'PRAGMA table_info("{table}")')}


def _upgrade(db_path):
    app = _fixture_app(db_path)
    with app.app_context():
        initialize_database(app)
    return app
