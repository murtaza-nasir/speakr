"""Index and column helpers of the migrations on a SQLite file (src/utils/database.py).

Covered here, on a temporary database:
create_index_if_not_exists (the index exists and enforces uniqueness, a second
call and a missing table change nothing), drop_index_if_exists (the index is
gone, a missing index or table changes nothing), add_column_if_not_exists
with a default (existing rows read the default, a second call changes
nothing), and drop_not_null when a temporary column of an earlier attempt is
still beside the original column (the values of the original column win).

The lock, the ledger and the other drop_not_null cases are in
test_migration_infrastructure.py and test_migration_drop_not_null.py.

No rows of the application database are read or written.
"""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from src.utils.database import (add_column_if_not_exists, create_index_if_not_exists, drop_index_if_exists,
                                drop_not_null, migrate_column_type)


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'helpers.db'}")
    with engine.connect() as conn:
        # "order" is a reserved word: the helpers have to quote the table name
        conn.execute(text('CREATE TABLE "order" (id INTEGER PRIMARY KEY, code VARCHAR(20) NOT NULL, owner INTEGER)'))
        conn.execute(text('INSERT INTO "order" (id, code, owner) VALUES (1, \'a\', 7), (2, \'b\', 7)'))
        conn.commit()
    yield engine
    engine.dispose()


def _indexes(engine):
    return {idx["name"]: (idx["column_names"], bool(idx["unique"])) for idx in inspect(engine).get_indexes("order")}


def _insert(engine, row_id, code, owner):
    with engine.connect() as conn:
        conn.execute(text('INSERT INTO "order" (id, code, owner) VALUES (:i, :c, :o)'),
                     {"i": row_id, "c": code, "o": owner})
        conn.commit()


def test_an_index_is_created_once_on_the_named_columns(engine):
    assert create_index_if_not_exists(engine, "ix_order_owner_code", "order", "owner, code") is True
    assert _indexes(engine) == {"ix_order_owner_code": (["owner", "code"], False)}
    assert create_index_if_not_exists(engine, "ix_order_owner_code", "order", "owner") is False
    assert _indexes(engine) == {"ix_order_owner_code": (["owner", "code"], False)}
    _insert(engine, 3, "a", 7)  # not unique: a second row of the same values is accepted


def test_a_unique_index_refuses_a_second_row_of_the_same_value(engine):
    assert create_index_if_not_exists(engine, "ux_order_code", "order", "code", unique=True) is True
    assert _indexes(engine) == {"ux_order_code": (["code"], True)}
    with pytest.raises(IntegrityError):
        _insert(engine, 3, "a", 8)


@pytest.mark.parametrize("helper", [
    lambda e: create_index_if_not_exists(e, "ix_absent", "no_such_table", "id"),
    lambda e: drop_index_if_exists(e, "ix_absent", "no_such_table"),
    lambda e: drop_index_if_exists(e, "ix_absent", "order"),
])
def test_an_index_helper_changes_nothing_for_a_missing_table_or_index(engine, helper):
    create_index_if_not_exists(engine, "ix_order_owner", "order", "owner")
    assert helper(engine) is False
    assert _indexes(engine) == {"ix_order_owner": (["owner"], False)}
    assert inspect(engine).get_table_names() == ["order"]


def test_an_index_is_dropped_and_the_others_kept(engine):
    create_index_if_not_exists(engine, "ix_order_owner", "order", "owner")
    create_index_if_not_exists(engine, "ux_order_code", "order", "code", unique=True)
    assert drop_index_if_exists(engine, "ux_order_code", "order") is True
    assert _indexes(engine) == {"ix_order_owner": (["owner"], False)}
    _insert(engine, 3, "a", 8)  # the uniqueness went with the index


def test_a_column_is_added_once_and_existing_rows_read_its_default(engine):
    assert add_column_if_not_exists(engine, "order", "archived", "BOOLEAN DEFAULT 0") is True
    assert add_column_if_not_exists(engine, "order", "archived", "BOOLEAN DEFAULT 1") is False
    with engine.connect() as conn:
        assert conn.execute(text('SELECT id, archived FROM "order" ORDER BY id')).fetchall() == [(1, 0), (2, 0)]
    assert [c["name"] for c in inspect(engine).get_columns("order")] == ["id", "code", "owner", "archived"]


def test_a_leftover_temporary_column_beside_the_original_is_replaced_by_the_originals_values(engine):
    """An attempt that died after ADD COLUMN and before DROP COLUMN left both columns."""
    with engine.connect() as conn:
        conn.execute(text('ALTER TABLE "order" ADD COLUMN "code__nullable_tmp" VARCHAR(20)'))
        conn.execute(text('UPDATE "order" SET "code__nullable_tmp" = \'stale\' WHERE id = 1'))
        conn.commit()

    assert drop_not_null(engine, "order", "code") is True

    columns = {c["name"]: c["nullable"] for c in inspect(engine).get_columns("order")}
    assert columns == {"id": columns["id"], "owner": True, "code": True}
    with engine.connect() as conn:
        assert conn.execute(text('SELECT id, code FROM "order" ORDER BY id')).fetchall() == [(1, "a"), (2, "b")]
    _insert(engine, 3, None, 7)


def test_a_column_is_added_under_its_name_when_the_type_text_contains_the_name(engine):
    assert add_column_if_not_exists(engine, "order", "name", "VARCHAR(50) DEFAULT 'noname'") is True
    assert add_column_if_not_exists(engine, "order", "note", "note TEXT") is True  # the name given with the type
    with engine.connect() as conn:
        assert conn.execute(text('SELECT id, name, note FROM "order" ORDER BY id')).fetchall() == [
            (1, "noname", None), (2, "noname", None)]


@pytest.mark.parametrize("transform,values", [
    (None, [(1, "7"), (2, "7")]),
    ("owner * 10", [(1, "70"), (2, "70")]),
])
def test_a_column_type_is_changed_and_the_values_kept_or_transformed(engine, transform, values):
    assert migrate_column_type(engine, "order", "owner", "TEXT", transform_sql=transform) is True
    with engine.connect() as conn:
        assert conn.execute(text('SELECT id, owner FROM "order" ORDER BY id')).fetchall() == values
    columns = {c["name"]: str(c["type"]) for c in inspect(engine).get_columns("order")}
    assert columns == {"id": "INTEGER", "code": "VARCHAR(20)", "owner": "TEXT"}


@pytest.mark.parametrize("table,column", [("missing", "owner"), ("order", "missing")])
def test_a_type_change_of_a_missing_table_or_column_changes_nothing(engine, table, column):
    assert migrate_column_type(engine, table, column, "TEXT") is False
    assert [c["name"] for c in inspect(engine).get_columns("order")] == ["id", "code", "owner"]
