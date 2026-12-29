"""Upgrade path for the upload defaults of API tokens: api_token.default_folder_id
is NULL for every existing token, and the table api_token_tag exists and is empty."""

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.upgrade_support import FIXTURES, _columns, _load, _upgrade


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f[:-4] for f in FIXTURES])
def test_existing_tokens_have_no_upload_defaults(tmp_path, fixture):
    db_path, con = _load(tmp_path, fixture)
    if not _columns(con, "api_token"):
        con.close()
        pytest.skip("api_token table not in this release")
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)', ("u", "u@example.test", "h"))
    con.execute("INSERT INTO api_token (id, user_id, token_hash, name, created_at, revoked) "
                "VALUES (5, 1, 'abc123', 'n8n', '2026-01-01 00:00:00', 0)")
    con.commit()
    con.close()
    _upgrade(db_path)
    _upgrade(db_path)
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT id, name, default_folder_id FROM api_token").fetchall() == [(5, "n8n", None)]
    assert _columns(con, "api_token_tag") == {"token_id", "tag_id", "order"}
    assert con.execute("SELECT count(*) FROM api_token_tag").fetchone() == (0,)
    con.close()
