"""Finding other accounts: the user_search_scope setting.

One place decides who a signed-in person can find, for the share window
(GET /api/users/search), for the people a share request names
(nameable_user_ids) and for adding a member to a group. The setting has
three levels:

- everyone: part of a username finds any account.
- groups:   part of a username finds only the accounts that share a group
            with the person searching; anyone else needs the full username
            or the full email address.
- exact:    only the full username or the full email address finds an account.

At every level an email address matches only when it is typed in full
(ignoring case), so no answer tells whether part of an address exists, and a
result carries the email address only for a site admin.

A typed email address finds only the account with that email address, never an
account whose username is that text. Otherwise a person could take the email
address of somebody else as username and receive what was shared with it
(GHSA-4rqg-4c27-rph8). New usernames of that kind are refused
(username_imitates_email); accounts from before that rule are found by their
own email address.
"""

import unicodedata

from src.database import db
from src.models import GroupMembership, User
from src.utils.search import text_contains, text_equals
from src.utils import system_settings

SCOPE_EVERYONE = 'everyone'
SCOPE_GROUPS = 'groups'
SCOPE_EXACT = 'exact'
SETTING_KEY = 'user_search_scope'
# The levels in order, as src/utils/system_settings.py declares them.
SCOPES = system_settings.setting(SETTING_KEY).choices

MIN_QUERY_LENGTH = 2
MAX_RESULTS = 10


def _valid_scope(value):
    value = value.strip().lower() if isinstance(value, str) else ''
    return value if value in SCOPES else None


def default_search_scope():
    """The scope while no value is saved in System Settings.

    USER_SEARCH_SCOPE from .env when it names a level. Otherwise it follows
    show_usernames_in_ui, as the search did before the setting existed:
    usernames shown means everyone, usernames hidden means exact.
    """
    from_env = system_settings.env_value(SETTING_KEY)
    if from_env:
        return from_env
    shown = system_settings.get('show_usernames_in_ui')
    return SCOPE_EVERYONE if shown else SCOPE_EXACT


def search_scope():
    """The level in force: the saved setting, else default_search_scope()."""
    return system_settings.saved_value(SETTING_KEY) or default_search_scope()


def username_imitates_email(username, email):
    """Whether a new username must be refused: it has an @ and is not the
    account's own email address. Other forms of the character, such as the
    full-width one, count as an @ too."""
    username = username if isinstance(username, str) else ''
    if '@' not in unicodedata.normalize('NFKC', username):
        return False
    return username.lower() != (email or '').lower()


def _looks_like_email(identifier):
    """Text on both sides of an @. _imitates_email_sql is the same test in SQL."""
    before, at, after = identifier.partition('@')
    return bool(before and at and after)


def _imitates_email_sql():
    """Accounts whose username looks like an email address that is not theirs."""
    return db.and_(User.username.like('_%@_%'), db.func.lower(User.username) != db.func.lower(User.email))


def _exact_match(identifier):
    """The account with exactly this email address, or for text that is not
    an email address the account with exactly this username."""
    if _looks_like_email(identifier):
        return User.query.filter(text_equals(User.email, identifier.lower())).first()
    return User.query.filter(User.username == identifier).first()


def find_user_exactly(identifier):
    """The account with exactly this username or this email address.

    An email address finds only the account with that address. The email
    comparison ignores case. Works the same at every level of the
    setting: a person whose username or email is known can always be named.
    """
    identifier = identifier.strip() if isinstance(identifier, str) else ''
    if not identifier:
        return None
    return _exact_match(identifier)


def find_named_users(identifiers, user_ids=()):
    """{identifier: account or None} for the identifiers of a share request.

    The share window sends the id and the username of each person it
    selected. An identifier that is the username of an account in user_ids
    names that account; every other one is looked up with find_user_exactly.
    """
    selected = {}
    if user_ids and identifiers:
        selected = {user.username: user for user in User.query.filter(User.id.in_(list(user_ids))).all()}
    return {identifier: selected.get(identifier.strip()) or find_user_exactly(identifier)
            for identifier in identifiers}


def search_users(requester, query, scope=None):
    """Up to MAX_RESULTS accounts the requester may find for this query.

    An exact match comes first, then usernames that contain the query in
    username order. A username that looks like the email address of somebody
    else is not matched. The requester is never part of the result, and a query
    under MIN_QUERY_LENGTH characters finds nobody.
    """
    query = query.strip() if isinstance(query, str) else ''
    if len(query) < MIN_QUERY_LENGTH:
        return []
    scope = _valid_scope(scope) or search_scope()

    exact = _exact_match(query)
    found = [exact] if exact is not None and exact.id != requester.id else []
    if scope == SCOPE_EXACT:
        return found

    partial = User.query.filter(
        User.id != requester.id,
        text_contains(User.username, query),
        db.not_(_imitates_email_sql()),
    )
    if scope == SCOPE_GROUPS:
        own_groups = db.session.query(GroupMembership.group_id).filter(
            GroupMembership.user_id == requester.id)
        partial = partial.filter(User.id.in_(
            db.session.query(GroupMembership.user_id).filter(GroupMembership.group_id.in_(own_groups))))
    if found:
        partial = partial.filter(User.id.notin_([user.id for user in found]))
    return found + partial.order_by(User.username, User.id).limit(MAX_RESULTS - len(found)).all()


def nameable_user_ids(requester, user_ids, named_ids=(), scope=None):
    """The accounts among user_ids that the requester may name as a recipient.

    A numeric id alone must not reach an account the search would not show,
    or a recording owner could run through the ids and read the usernames
    from the list of shares. An id is accepted when the search would find
    its account:

    - everyone: every existing account;
    - groups:   an account that shares a group with the requester;
    - at every level, an account in named_ids: the caller resolved it from
      the full username or the full email address (find_named_users).

    A site admin may name every existing account. An unknown id and an id
    that is not accepted are both left out, so the caller answers them the
    same way.
    """
    wanted = {user_id for user_id in user_ids if isinstance(user_id, int) and not isinstance(user_id, bool)}
    if not wanted:
        return set()
    existing = {row[0] for row in db.session.query(User.id).filter(User.id.in_(wanted)).all()}
    if getattr(requester, 'is_admin', False):
        return existing
    scope = _valid_scope(scope) or search_scope()
    if scope == SCOPE_EVERYONE:
        return existing
    allowed = existing & set(named_ids)
    if scope == SCOPE_GROUPS and existing - allowed:
        own_groups = db.session.query(GroupMembership.group_id).filter(
            GroupMembership.user_id == requester.id)
        allowed |= {row[0] for row in db.session.query(GroupMembership.user_id).filter(
            GroupMembership.group_id.in_(own_groups),
            GroupMembership.user_id.in_(existing - allowed)).all()}
    return allowed


def usernames_visible(shown=None):
    """Whether account usernames may appear in UI responses.

    With no explicit value, reads the hot setting show_usernames_in_ui.
    """
    if shown is None:
        shown = system_settings.get('show_usernames_in_ui')
    return bool(shown)


def visible_username(user, shown=None):
    """The username to show for an account, or None while usernames are hidden."""
    if user is None or not usernames_visible(shown):
        return None
    return user.username


def user_result(user, requester):
    """A found account as the API returns it: the email address only for a site admin."""
    result = {'id': user.id, 'username': user.username}
    if getattr(requester, 'is_admin', False):
        result['email'] = user.email
    return result
