"""
Database initialization module.

This module creates and exports the SQLAlchemy database instance
that is used across all models.
"""

import sqlite3

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine

# Create the SQLAlchemy database instance
# This will be initialized with the Flask app using db.init_app(app)
db = SQLAlchemy()


def _casefold(value):
    return value.casefold() if isinstance(value, str) else value


def _lower(value):
    return value.lower() if isinstance(value, str) else value


@event.listens_for(Engine, "connect")
def _register_sqlite_functions(dbapi_connection, connection_record):
    """SQLite's LIKE and lower() only fold ASCII letters. Use casefold
    for text search (#622) and lower for speaker names (#837), where
    distinct spellings such as Weiß and Weiss must stay separate.
    PostgreSQL uses its native ILIKE and lower with the database locale."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.create_function("speakr_casefold", 1, _casefold, deterministic=True)
        dbapi_connection.create_function("speakr_lower", 1, _lower, deterministic=True)
