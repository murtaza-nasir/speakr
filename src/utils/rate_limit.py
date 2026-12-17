"""Shared lazy Flask-Limiter route decorator factory.

API blueprint modules receive their ``limiter`` instance via an ``init_*``
call *after* module import (and after ``@bp.route`` decoration). Wrapping
with ``make_rate_limit(lambda: limiter)`` applies ``limiter.limit(...)``
lazily on first request and re-binds cleanly if a test swaps the limiter.
"""

from functools import wraps


def make_rate_limit(get_limiter):
    """Return a ``rate_limit(limit_string, **limit_options)`` decorator bound to *get_limiter*."""

    def rate_limit(limit_string, **limit_options):
        def decorator(f):
            state = {'limiter': None, 'limited': None}

            @wraps(f)
            def wrapper(*args, **kwargs):
                active = get_limiter()
                if active is not None and getattr(active, 'enabled', True):
                    if state['limited'] is None or state['limiter'] is not active:
                        state['limiter'] = active
                        state['limited'] = active.limit(limit_string, **limit_options)(f)
                    return state['limited'](*args, **kwargs)
                return f(*args, **kwargs)

            wrapper._rate_limit = limit_string
            wrapper._rate_limit_options = limit_options
            # functools.wraps copies these attributes onto any decorator above;
            # this one points at this wrapper only, so require_scope can tell it
            # apart from a decorator that merely inherited them.
            wrapper._rate_limit_wrapper = wrapper
            return wrapper

        return decorator

    return rate_limit
