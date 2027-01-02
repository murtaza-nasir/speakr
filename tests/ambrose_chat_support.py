"""Helpers for concurrent saved-chat cap tests."""

import threading

from src.services import ambrose_chats as chats


def run_cap_race(monkeypatch, first_action, second_action):
    """Run the second action once the first has passed its cap query.

    Without the user lock both pass the cap query before either commits, so
    both actions may store their chat. With the lock the second action waits
    at the lock until the first commits. Returns (results, errors) with the
    value or exception of each action.
    """
    first_at_cap = threading.Event()
    second_progressed = threading.Event()
    original_limit = chats._limit_reached
    original_lock = getattr(chats, '_lock_user', None)
    results, errors = {}, {}

    def limit_reached(*args, **kwargs):
        result = original_limit(*args, **kwargs)
        if threading.current_thread().name == 'first-send':
            first_at_cap.set()
            if not second_progressed.wait(20):
                raise AssertionError('second sender did not reach the cap query or lock')
        else:
            second_progressed.set()
        return result

    monkeypatch.setattr(chats, '_limit_reached', limit_reached)
    if original_lock is not None:
        def lock_user(user):
            if threading.current_thread().name == 'second-send':
                second_progressed.set()
            return original_lock(user)
        monkeypatch.setattr(chats, '_lock_user', lock_user)

    def run(name, action):
        try:
            results[name] = action()
        except BaseException as error:
            errors[name] = error

    first = threading.Thread(target=run, args=('first', first_action), name='first-send')
    first.start()
    assert first_at_cap.wait(20), 'first sender did not reach the cap query'
    second = threading.Thread(target=run, args=('second', second_action), name='second-send')
    second.start()
    first.join(30)
    second.join(30)
    assert not first.is_alive() and not second.is_alive(), 'a sender did not finish'
    return results, errors
