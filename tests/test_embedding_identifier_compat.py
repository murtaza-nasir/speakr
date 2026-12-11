#!/usr/bin/env python3
"""
Regression test for the v0.8.16-alpha embedding-identifier migration.

Pre-v0.8.16 instances stored only the model name under the legacy
`embedding_model_name` SystemSetting key. The new format is
`{provider}::{model}` under `embedding_identifier`. The compatibility check
in src/init_db.py wraps any legacy value as `local::<value>` before comparing,
so a default upgrade does not produce a false-positive "embeddings changed"
warning.

This test reproduces three upgrade scenarios:

  1. Fresh install (no legacy, no new key)        -> first-run record only.
  2. v0.8.15 upgrade with same default config      -> silent migration, no warn.
  3. v0.8.15 upgrade after legitimate config change -> warning fires.
"""

import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


def reset_settings(stored_identifier=None, legacy_model_name=None):
    from src.app import app, db
    from src.models import SystemSetting
    with app.app_context():
        for k in ('embedding_identifier', 'embedding_model_name'):
            row = SystemSetting.query.filter_by(key=k).first()
            if row:
                db.session.delete(row)
        db.session.commit()
        if stored_identifier:
            SystemSetting.set_setting(key='embedding_identifier', value=stored_identifier, setting_type='string')
        if legacy_model_name:
            SystemSetting.set_setting(key='embedding_model_name', value=legacy_model_name, setting_type='string')


def reload_embeddings_with(**env):
    saved = {k: os.environ.get(k) for k in ('EMBEDDING_BASE_URL', 'EMBEDDING_API_KEY', 'EMBEDDING_MODEL', 'EMBEDDING_DIMENSIONS')}
    for k in saved:
        os.environ.pop(k, None)
    for k, v in env.items():
        if v is not None:
            os.environ[k] = v
    import src.services.embeddings as emb
    importlib.reload(emb)
    return emb, saved


def restore_env(saved):
    for k, v in saved.items():
        os.environ.pop(k, None)
        if v is not None:
            os.environ[k] = v
    import src.services.embeddings as emb
    importlib.reload(emb)


def run_compat_check():
    """Drives the REAL pure decision function extracted from src/init_db.py
    using live SystemSetting values, so this is a true integration check of the
    function the startup path calls (not an inline copy of its logic)."""
    from src.app import app
    from src.models import SystemSetting
    from src.services.embeddings import EMBEDDING_IDENTIFIER
    from src.init_db import classify_embedding_identifier_state

    with app.app_context():
        current = EMBEDDING_IDENTIFIER
        raw_stored = SystemSetting.get_setting('embedding_identifier', None)
        legacy = SystemSetting.get_setting('embedding_model_name', None)

        stored, migrated_from_legacy, outcome = classify_embedding_identifier_state(
            current, raw_stored, legacy
        )

        return {
            'stored': stored,
            'current': current,
            'migrated_from_legacy': migrated_from_legacy,
            'outcome': outcome,
        }


def test_fresh_install_first_run():
    _, saved = reload_embeddings_with(EMBEDDING_MODEL='all-MiniLM-L6-v2')
    try:
        reset_settings()
        result = run_compat_check()
        assert result['outcome'] == 'first-run', f"expected first-run, got {result}"
    finally:
        restore_env(saved)


@pytest.mark.parametrize("model_now, outcome", [
    pytest.param("all-MiniLM-L6-v2", "silent-migration", id="same-model-migrates-silently"),
    pytest.param("all-mpnet-base-v2", "warn-mismatch", id="another-model-warns"),
])
def test_legacy_model_name_after_the_upgrade(model_now, outcome):
    _, saved = reload_embeddings_with(EMBEDDING_MODEL=model_now)
    try:
        reset_settings(legacy_model_name='all-MiniLM-L6-v2')
        result = run_compat_check()
        assert result['outcome'] == outcome, f"expected {outcome}, got {result}"
        assert result['stored'] == 'local::all-MiniLM-L6-v2'
        assert result['current'] == f'local::{model_now}'
    finally:
        restore_env(saved)


def test_legacy_then_switch_to_api_warns():
    _, saved = reload_embeddings_with(
        EMBEDDING_BASE_URL='https://api.openai.com/v1',
        EMBEDDING_MODEL='text-embedding-3-small',
    )
    try:
        reset_settings(legacy_model_name='all-MiniLM-L6-v2')
        result = run_compat_check()
        assert result['outcome'] == 'warn-mismatch', f"expected warn-mismatch, got {result}"
        assert result['stored'] == 'local::all-MiniLM-L6-v2'
        assert result['current'] == 'https://api.openai.com/v1::text-embedding-3-small'
    finally:
        restore_env(saved)


def test_already_migrated_no_change():
    _, saved = reload_embeddings_with(EMBEDDING_MODEL='all-MiniLM-L6-v2')
    try:
        reset_settings(stored_identifier='local::all-MiniLM-L6-v2')
        result = run_compat_check()
        assert result['outcome'] == 'no-change', f"expected no-change, got {result}"
    finally:
        restore_env(saved)

