#!/usr/bin/env python3
"""
Tests for recent bug fixes and improvements.

Validates:
1. Admin default hotwords (SystemSetting fallback in processing)
2. Chat API endpoint returning proper string response (#245)
3. Inquire mode handling empty choices in streaming (#246)
4. User default transcription language in config endpoint (#250)

Run with: docker exec speakr-dev python /app/tests/test_recent_fixes.py
"""

import sys
import json
import secrets
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent))

# =============================================================================
# TEST SECTION 1: Admin Default Hotwords
# =============================================================================

def test_admin_default_hotwords():
    """Test admin_default_hotwords SystemSetting behavior."""

    from src.app import app
    from src.models import SystemSetting

    with app.app_context():
        # Set the value
        SystemSetting.set_setting('admin_default_hotwords', 'TestWord, AnotherWord')
        # Retrieve it
        value = SystemSetting.get_setting('admin_default_hotwords', '')
        assert value == 'TestWord, AnotherWord', f"Expected 'TestWord, AnotherWord', got '{value}'"
        # Clean up
        SystemSetting.set_setting('admin_default_hotwords', '')

    with app.app_context():
        SystemSetting.set_setting('admin_default_hotwords', '')
        value = SystemSetting.get_setting('admin_default_hotwords', '')
        assert value == '', f"Expected empty string, got '{value}'"

    # Assert the REAL pure helper extracted from src/tasks/processing.py
    # rather than an inline copy of its logic.
    from src.tasks.processing import resolve_hotwords

    # Case 1: explicit user hotwords win, admin default ignored.
    assert resolve_hotwords('UserWord1, UserWord2', 'AdminWord1, AdminWord2') == 'UserWord1, UserWord2', \
        "User hotwords should take priority"

    # Case 2: no user hotwords -> admin default used as fallback.
    assert resolve_hotwords('', 'AdminWord1, AdminWord2') == 'AdminWord1, AdminWord2', \
        "Admin hotwords should be used as fallback"

    # Case 3: no user hotwords AND no admin default -> stays falsy.
    assert resolve_hotwords('', '') == '', "Should remain empty when no hotwords at any level"

    # Edge: None inputs preserve the original falsy value (no crash).
    assert resolve_hotwords(None, '') is None
    assert resolve_hotwords(None, 'AdminWord') == 'AdminWord'

    from src.tasks.processing import resolve_hotwords
    with app.app_context():
        SystemSetting.set_setting('admin_default_hotwords', 'AdminWord1, AdminWord2')
        admin_default = SystemSetting.get_setting('admin_default_hotwords', '')
        assert resolve_hotwords('', admin_default) == 'AdminWord1, AdminWord2'
        assert resolve_hotwords('UserWord', admin_default) == 'UserWord'
        # Clean up
        SystemSetting.set_setting('admin_default_hotwords', '')
        empty_default = SystemSetting.get_setting('admin_default_hotwords', '')
        assert resolve_hotwords('', empty_default) == ''


# =============================================================================
# TEST SECTION 2: Chat API Fix (#245)
# =============================================================================

def test_chat_api_fix():
    """Test that chat_with_recording extracts string from ChatCompletion object."""

    from src.app import app, db
    from src.models import User, Recording, APIToken
    from src.utils.token_auth import hash_token

    def _get_or_create_test_user():
        user = User.query.filter_by(username="chat_test_user").first()
        created = False
        if not user:
            user = User(username="chat_test_user", email="chat_test@local.test")
            user.password_hash = "unused"
            db.session.add(user)
            db.session.commit()
            created = True
        return user, created

    def _create_test_recording(user):
        recording = Recording(
            user_id=user.id,
            title="Chat Test Recording",
            original_filename="test_chat.wav",
            transcription='[{"speaker": "Speaker 1", "text": "Hello world"}]',
            status="COMPLETED",
        )
        db.session.add(recording)
        db.session.commit()
        return recording

    def _create_api_token(user):
        plaintext = f"test-token-{secrets.token_urlsafe(16)}"
        token = APIToken(
            user_id=user.id,
            token_hash=hash_token(plaintext),
            name="chat-test-token"
        )
        db.session.add(token)
        db.session.commit()
        return token, plaintext

    with app.app_context():
        user, created_user = _get_or_create_test_user()
        recording = _create_test_recording(user)
        token_record, token = _create_api_token(user)

        try:
            # Mock the LLM call to return a ChatCompletion-like object
            mock_completion = MagicMock()
            mock_completion.choices = [MagicMock()]
            mock_completion.choices[0].message.content = "This is the AI response"

            with patch('src.services.ambrose_answer.collect.call_chat_completion', return_value=mock_completion), \
                 patch("src.services.llm_config.get_client", return_value=MagicMock()):
                client = app.test_client()
                response = client.post(
                    f"/api/v1/recordings/{recording.id}/chat",
                    headers={"X-API-Token": token, "Content-Type": "application/json"},
                    json={"message": "What was discussed?"}
                )

                assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.data}"
                data = response.get_json()
                assert 'response' in data, f"Missing 'response' key in: {data}"
                assert data['response'] == "This is the AI response"
                assert isinstance(data['response'], str), f"Response should be string, got {type(data['response'])}"
        finally:
            db.session.delete(token_record)
            db.session.delete(recording)
            db.session.commit()
            if created_user:
                db.session.delete(user)
                db.session.commit()


# =============================================================================
# TEST SECTION 3: Azure Empty Choices Fix (#246)
# =============================================================================

def test_azure_empty_choices():
    """Test handling of empty choices in streaming responses."""

    # Exercise the REAL shared streaming consumer used by inquire.py for chat
    # streaming. It is responsible for the empty-choices guard (Azure content
    # filter returns chunks with choices=[]); a regression that dropped the
    # `if chunk.choices and ...` guard would raise IndexError here.
    from src.services.llm import process_streaming_with_thinking

    class MockDelta:
        def __init__(self, content=None):
            self.content = content

    class MockChoice:
        def __init__(self, content=None):
            self.delta = MockDelta(content)

    class MockChunk:
        def __init__(self, choices=None):
            self.choices = choices if choices is not None else []

    def _collect_deltas(chunks):
        """Run chunks through the real generator and reassemble its 'delta' SSE payloads."""
        collected = ""
        for event in process_streaming_with_thinking(iter(chunks)):
            payload = event if isinstance(event, dict) else json.loads(event[len("data: "):].strip())
            if 'delta' in payload:
                collected += payload['delta']
        return collected

    chunks = [
        MockChunk(choices=[]),                          # Empty choices (Azure filter)
        MockChunk(choices=[MockChoice("Hello ")]),      # Normal chunk
        MockChunk(choices=[]),                          # Empty choices again
        MockChunk(choices=[MockChoice("world")]),       # Normal chunk
        MockChunk(choices=[MockChoice(None)]),          # Choice with None content
    ]
    collected_content = _collect_deltas(chunks)
    assert collected_content == "Hello world", f"Expected 'Hello world', got '{collected_content}'"

    chunks = [MockChunk(choices=[]), MockChunk(choices=[]), MockChunk(choices=[])]
    collected = _collect_deltas(chunks)
    assert collected == "", f"Expected empty output, got '{collected}'"


# =============================================================================
# TEST SECTION 4: User Default Transcription Language (#250)
# =============================================================================

def test_user_transcription_language():
    """Test user transcription language in config endpoint."""

    from src.app import app, db
    from src.models import User

    with app.app_context():
        # Find or create a test user with a transcription language set
        user = User.query.filter_by(username="lang_test_user").first()
        created = False
        if not user:
            user = User(username="lang_test_user", email="lang_test@local.test")
            user.password_hash = "unused"
            db.session.add(user)
            db.session.commit()
            created = True

        # Set transcription language
        user.transcription_language = 'fr'
        db.session.commit()

        try:
            client = app.test_client()

            # Simulate logged-in user
            with client.session_transaction() as sess:
                sess['_user_id'] = str(user.id)

            response = client.get('/api/config')
            assert response.status_code == 200, f"Expected 200, got {response.status_code}"

            data = response.get_json()
            assert 'user_transcription_language' in data, f"Missing user_transcription_language in config: {list(data.keys())}"
            assert data['user_transcription_language'] == 'fr', f"Expected 'fr', got '{data['user_transcription_language']}'"
        finally:
            user.transcription_language = ''
            db.session.commit()
            if created:
                db.session.delete(user)
                db.session.commit()

    with app.app_context():
        user = User.query.filter_by(username="lang_test_user2").first()
        created = False
        if not user:
            user = User(username="lang_test_user2", email="lang_test2@local.test")
            user.password_hash = "unused"
            db.session.add(user)
            db.session.commit()
            created = True

        # Ensure no language set
        user.transcription_language = ''
        db.session.commit()

        try:
            client = app.test_client()
            with client.session_transaction() as sess:
                sess['_user_id'] = str(user.id)

            response = client.get('/api/config')
            data = response.get_json()
            # Should be empty string (falsy) since user has no language set
            assert data.get('user_transcription_language', '') == '' or data.get('user_transcription_language') is None
        finally:
            if created:
                db.session.delete(user)
                db.session.commit()

    with app.app_context():
        client = app.test_client()
        response = client.get('/api/config')
        assert response.status_code == 401
        data = response.get_json()
        assert data['code'] == 'authentication_required'
        assert 'admin_default_summary_prompt' not in data


def teardown_module(module):
    """Drop synthetic users created by this test file."""
    from src.app import app, db
    from src.models import User
    with app.app_context():
        for username in ('chat_test_user',):
            user = User.query.filter_by(username=username).first()
            if user:
                db.session.delete(user)
                db.session.commit()
