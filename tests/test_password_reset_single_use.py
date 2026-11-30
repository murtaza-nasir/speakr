"""Password-reset tokens must be single-use and invalidated on supersede /
password change. Previously the itsdangerous token was only signature+expiry
checked, so a leaked link kept working for the full 1h TTL even after it had
been used or the password had already been changed.
"""

import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db, bcrypt
from src.models import User
from src.services.email import generate_password_reset_token
from src.utils.token_auth import hash_token

app.config['WTF_CSRF_ENABLED'] = False


def _make_user():
    suffix = uuid.uuid4().hex[:8]
    u = User(username=f'reset_{suffix}', email=f'reset_{suffix}@local.test',
             password=bcrypt.generate_password_hash('OldPassw0rd!').decode())
    db.session.add(u)
    db.session.commit()
    return u


def _issue_token(user):
    token = generate_password_reset_token(user.id)
    user.password_reset_token = hash_token(token)
    db.session.commit()
    return token


def test_valid_token_resets_password_once():
    with app.app_context():
        user = _make_user()
        token = _issue_token(user)
        client = app.test_client()

        r = client.post(f'/reset-password/{token}',
                        data={'password': 'NewPassw0rd!', 'confirm_password': 'NewPassw0rd!'},
                        follow_redirects=False)
        assert r.status_code in (200, 302)
        db.session.refresh(user)
        assert bcrypt.check_password_hash(user.password, 'NewPassw0rd!')
        assert user.password_reset_token is None  # cleared on use

        # Reuse of the same token must now fail (password unchanged).
        r2 = client.post(f'/reset-password/{token}',
                         data={'password': 'Attacker1!', 'confirm_password': 'Attacker1!'},
                         follow_redirects=False)
        db.session.refresh(user)
        assert not bcrypt.check_password_hash(user.password, 'Attacker1!')
        assert bcrypt.check_password_hash(user.password, 'NewPassw0rd!')

        db.session.delete(user)
        db.session.commit()


def test_superseded_token_is_rejected():
    # A validly-signed older token that no longer matches the token currently
    # stored on the user (a newer reset request replaced it) must be rejected.
    # itsdangerous emits identical tokens within the same second, so we model
    # the supersede by storing a distinct current token directly rather than
    # racing the clock.
    with app.app_context():
        user = _make_user()
        old_token = generate_password_reset_token(user.id)  # validly signed
        user.password_reset_token = hash_token(old_token + 'SUPERSEDED')  # newer stored token differs
        db.session.commit()
        client = app.test_client()

        r = client.post(f'/reset-password/{old_token}',
                        data={'password': 'ViaOld1!', 'confirm_password': 'ViaOld1!'},
                        follow_redirects=False)
        db.session.refresh(user)
        assert not bcrypt.check_password_hash(user.password, 'ViaOld1!')

        db.session.delete(user)
        db.session.commit()


def test_token_with_no_stored_counterpart_is_rejected():
    with app.app_context():
        user = _make_user()
        # A validly-signed token, but nothing stored on the user (never
        # requested, or already cleared).
        token = generate_password_reset_token(user.id)
        user.password_reset_token = None
        db.session.commit()
        client = app.test_client()

        r = client.post(f'/reset-password/{token}',
                        data={'password': 'NoStore1!', 'confirm_password': 'NoStore1!'},
                        follow_redirects=False)
        db.session.refresh(user)
        assert not bcrypt.check_password_hash(user.password, 'NoStore1!')

        db.session.delete(user)
        db.session.commit()


def test_concurrent_submissions_consume_the_token_once():
    """Two submissions of one link that both pass the token check before
    either commits: exactly one resets the password (#739)."""
    import threading
    from unittest.mock import patch
    import src.api.auth as auth_module

    with app.app_context():
        user = _make_user()
        user_id = user.id
        token = _issue_token(user)

    original = auth_module.stored_token_matches
    barrier = threading.Barrier(2, timeout=5)

    def synchronized(stored, presented):
        result = original(stored, presented)
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return result

    responses = {}

    def submit(name, password):
        client = app.test_client()
        responses[name] = client.post(
            f"/reset-password/{token}",
            data={"password": password, "confirm_password": password},
            follow_redirects=False)

    with patch.object(auth_module, "stored_token_matches", synchronized):
        threads = [threading.Thread(target=submit, args=("a", "ConcurrentA1!")),
                   threading.Thread(target=submit, args=("b", "ConcurrentB2!"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

    locations = sorted(r.headers.get("Location", "") for r in responses.values())
    assert all(r.status_code == 302 for r in responses.values())
    assert locations == ["/forgot-password", "/login"]
    winner = next(name for name, r in responses.items() if r.headers["Location"] == "/login")
    winning_password = {"a": "ConcurrentA1!", "b": "ConcurrentB2!"}[winner]
    losing_password = {"a": "ConcurrentB2!", "b": "ConcurrentA1!"}[winner]

    with app.app_context():
        user = db.session.get(User, user_id)
        assert user.password_reset_token is None
        assert bcrypt.check_password_hash(user.password, winning_password)
        assert not bcrypt.check_password_hash(user.password, losing_password)
        assert user.session_version == 1
        db.session.delete(user)
        db.session.commit()
