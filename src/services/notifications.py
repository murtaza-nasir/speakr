"""Raising, resolving and reading in-app notifications.

Callers go through this module rather than touching the model, so that
deduplication and the admin fan-out are decided in one place. See
`src/models/notification.py` for why notices store an i18n key rather than
text, and why some of them are conditions rather than events.
"""

import logging
from datetime import datetime

from sqlalchemy.exc import IntegrityError

from src.database import db
from src.models import Notification, User

logger = logging.getLogger(__name__)


def admin_user_ids():
    """Everyone who should see instance-level notices."""
    return [u.id for u in User.query.filter_by(is_admin=True).all()]


_MISSING = object()


def _safe_link(link, kind):
    """The link is rendered as an href. Only a same-origin path is accepted,
    so no producer can put a javascript: or off-site URL into the one place
    users are told to click."""
    if link is not None and not (link.startswith('/') and not link.startswith('//')):
        logger.warning("Dropping non-relative notification link %r for %s", link, kind)
        return None
    return link


def upsert(user_id, kind, message_key, *, dedupe_key=None, level='info', params=None,
           link=None, reopen=False, existing=_MISSING, session=None):
    """Write one user's notice: the single place that creates or updates a
    row. Does not commit.

    A row with the same `dedupe_key` (default `kind`) is updated instead of
    adding one. A notice the user dismissed stays dismissed when the same
    condition is raised again, as a startup check does on every restart. It
    comes back, unread, when the condition ended in between (it was
    resolved), when the message changed (a budget warning became a budget
    used up) or with `reopen`, which producers of events pass: each failure
    or share is news. `existing` skips the lookup when the caller has the
    row (None: there is none).
    """
    session = session or db.session
    key = dedupe_key or kind
    now = datetime.utcnow()
    if existing is _MISSING:
        existing = session.query(Notification).filter_by(user_id=user_id, dedupe_key=key).first()
    if existing is None:
        existing = Notification(user_id=user_id, kind=kind, dedupe_key=key, created_at=now)
        session.add(existing)
        revive = True
    else:
        keep_dismissed = (existing.dismissed_at is not None and existing.resolved_at is None
                          and existing.message_key == message_key and not reopen)
        revive = not keep_dismissed and (reopen or not existing.is_active
                                         or existing.message_key != message_key)
        if revive:
            existing.dismissed_at = None
            existing.resolved_at = None
    existing.level = level
    existing.message_key = message_key
    existing.params = params or {}
    existing.link = _safe_link(link, kind)
    existing.updated_at = now
    if revive:
        existing.read_at = None
        existing.created_at = now
    return existing


def end(notice):
    """Mark one notice's condition as over. Does not commit."""
    now = datetime.utcnow()
    notice.resolved_at = now
    notice.updated_at = now


def notify(kind, message_key, *, user_ids=None, admins=False, level='info',
           params=None, link=None, dedupe_key=None, reopen=False):
    """Raise a notice for one or more users and commit (see upsert).

    Returns the number of rows created or refreshed. Never raises: a
    notification that cannot be stored must not take down whatever produced it.
    """
    if admins:
        user_ids = list(set((user_ids or []) + admin_user_ids()))
    if not user_ids:
        return 0

    touched = 0
    for user_id in user_ids:
        try:
            upsert(user_id, kind, message_key, dedupe_key=dedupe_key, level=level,
                   params=params, link=link, reopen=reopen)
            touched += 1
        except Exception as e:
            logger.warning("Could not raise notification %s for user %s: %s", kind, user_id, e)

    try:
        db.session.commit()
    except IntegrityError:
        # Two processes raced the same dedupe key. The row exists either way,
        # which is the outcome we wanted.
        db.session.rollback()
        logger.debug("Notification %s already raised concurrently", dedupe_key or kind)
        return 0
    except Exception as e:
        db.session.rollback()
        logger.warning("Could not commit notifications for %s: %s", kind, e)
        return 0

    return touched


def resolve(dedupe_key, user_ids=None):
    """Mark a condition as over.

    The counterpart to raising. Called by whatever detected the condition, not
    by the reader, so a resolved notice disappears without anyone clicking it.
    """
    query = Notification.query.filter(
        Notification.dedupe_key == dedupe_key,
        Notification.resolved_at.is_(None))
    if user_ids:
        query = query.filter(Notification.user_id.in_(user_ids))

    count = 0
    for notice in query.all():
        end(notice)
        count += 1

    if count:
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.warning("Could not resolve notifications %s: %s", dedupe_key, e)
            return 0
    return count


def active_for(user, limit=50):
    """Notices still worth showing this user, newest first."""
    return (Notification.query
            .filter(Notification.user_id == user.id,
                    Notification.dismissed_at.is_(None),
                    Notification.resolved_at.is_(None))
            .order_by(Notification.created_at.desc())
            .limit(limit)
            .all())


def active_count(user):
    """How many notices the list has: the menu shows its section only then."""
    return (Notification.query
            .filter(Notification.user_id == user.id,
                    Notification.dismissed_at.is_(None),
                    Notification.resolved_at.is_(None))
            .count())


def unread_count(user):
    """What the badge shows. Deliberately a count, not a list."""
    return (Notification.query
            .filter(Notification.user_id == user.id,
                    Notification.read_at.is_(None),
                    Notification.dismissed_at.is_(None),
                    Notification.resolved_at.is_(None))
            .count())


def mark_read(user, notification_ids=None):
    """Mark some or all of a user's notices as seen."""
    query = Notification.query.filter(
        Notification.user_id == user.id,
        Notification.read_at.is_(None))
    if notification_ids:
        query = query.filter(Notification.id.in_(notification_ids))

    now = datetime.utcnow()
    count = 0
    for notice in query.all():
        notice.read_at = now
        count += 1
    if count:
        db.session.commit()
    return count


def dismiss(user, notification_id):
    """Clear one notice away. Scoped to the owner, so an id from elsewhere
    cannot be used to dismiss somebody else's."""
    notice = Notification.query.filter_by(
        id=notification_id, user_id=user.id).first()
    if notice is None:
        return False
    notice.dismissed_at = datetime.utcnow()
    if notice.read_at is None:
        notice.read_at = notice.dismissed_at
    db.session.commit()
    return True
