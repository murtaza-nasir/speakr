"""Tags and folder of an upload made with an API token.

An upload to POST /api/v1/recordings/upload gets its tags from three places,
in this order: the ids it sends (tag_ids[n] or tag_id), the names it sends
(tag_names[n]) and the default tags of its token. The first tag that sets a
transcription option decides the option, so the tags of the request come
before those of the token. The folder is the one the upload sends, by id
(folder_id) or by name (folder_name). The default folder of the token is used
when the upload sends neither, or a name without a matching folder. The ASR Voice Recorder upload sends
neither tags nor a folder and gets the defaults of the token.

The defaults are read at every upload with the rules of that moment. A tag or
folder that the user can no longer use is left out, and so is one that would
share the recording when the token does not have the share scope: nobody asked
for the share in the request, and a refusal would lose the recording.
"""

import re
from typing import NamedTuple

from src.database import db

MAX_DEFAULT_TAGS = 20
MAX_NAMES = 100


class TokenDefaults(NamedTuple):
    """The defaults of a token that apply to an upload, and the ids left out."""
    tags: list
    upload_folder: object
    dropped_tag_ids: list
    dropped_folder_id: object


NO_DEFAULTS = TokenDefaults([], None, [], None)


def values_in(form, field):
    """The values an upload sends as field[0], field[1], ..., in the order of the numbers."""
    numbered = []
    for key, value in form.items():
        match = re.fullmatch(re.escape(field) + r'\[([0-9]{1,6})\]', key)
        if match and value and value.strip():
            numbered.append((int(match[1]), value))
    return [value for _number, value in sorted(numbered, key=lambda pair: pair[0])]


def names_in(form):
    """The tag names an upload sends as tag_names[0], tag_names[1], ..."""
    return [value.strip() for value in values_in(form, 'tag_names')][:MAX_NAMES]


def row_id(raw):
    """The id in a form value as an int, or None when the value is not an id."""
    from src.utils.request_body import is_db_id
    text = str(raw).strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 12:
        return None
    return int(text) if is_db_id(int(text)) else None


def _finder(model, user_id):
    """A function that returns the user's own tag or folder (model) with a name, or None.

    The exact spelling comes before a match that ignores case. A name that
    several rows have finds nothing, because the request does not say which
    one is meant. Tags and folders of a group are not found by name: an admin
    of any group with the user in it could otherwise create one with a name
    that the user's app sends, and get the uploads of the user.
    """
    own = model.query.filter_by(user_id=user_id, group_id=None).order_by(model.id).all()

    def find(name):
        for same in (lambda row: row.name.strip() == name,
                     lambda row: row.name.strip().casefold() == name.casefold()):
            matches = [row for row in own if same(row)]
            if matches:
                return matches[0] if len(matches) == 1 else None
        return None

    return find


def tags_named(user_id, names):
    """(tags, unknown names) for the tag names an upload sends (see _finder)."""
    if not names:
        return [], []
    from src.models import Tag
    find = _finder(Tag, user_id)
    found, unknown = [], []
    for name in names:
        tag = find(name)
        if tag is None:
            unknown.append(name)
        else:
            found.append(tag)
    return found, unknown


def folder_name_in(form):
    """The folder name an upload sends, or None. A folder_id comes first."""
    if form.get('folder_id'):
        return None
    return (form.get('folder_name') or '').strip() or None


def folder_named(user, name):
    """The folder with this name that user may upload into, or None (see _finder)."""
    from src.models import Folder
    from src.services.folder_assign import placement_error
    folder = _finder(Folder, user.id)(name)
    if folder is None or placement_error(user.id, folder, user, 'ignored'):
        return None
    return folder


def _shares_without_scope(token, owner_id, *, tag=None, folder=None):
    """Whether the tag or folder would share an upload and the token may not share."""
    from src.services.folder_assign import folder_share_targets
    from src.services.tag_apply import tags_that_share
    if token.scope_set is None or 'share' in token.scope_set:
        return False
    if tag is not None:
        return bool(tags_that_share([tag], owner_id=owner_id))
    return bool(folder_share_targets(folder, owner_id))


def defaults_of(token, user, *, with_folder=True):
    """The TokenDefaults for an upload of user made with token.

    token is None for a browser session. An SSO access token has no row and no
    defaults. with_folder is False when the folder of the upload is already decided.
    """
    if token is None or getattr(token, 'is_sso', False):
        return NO_DEFAULTS
    from src.services.folder_assign import placement_error
    from src.services.tag_apply import tag_use_error
    tags, dropped = [], []
    for tag in token.default_tags:
        if tag_use_error(user.id, tag) or _shares_without_scope(token, user.id, tag=tag):
            dropped.append(tag.id)
        else:
            tags.append(tag)
    folder = token.default_folder if with_folder else None
    dropped_folder = None
    if folder is not None and (placement_error(user.id, folder, user, 'ignored')
                               or _shares_without_scope(token, user.id, folder=folder)):
        folder, dropped_folder = None, folder.id
    return TokenDefaults(tags, folder, dropped, dropped_folder)


def form_with_labels(form, tag_ids, folder):
    """A copy of an upload form with exactly these tag ids, in order and each
    once, and exactly this folder (or none).

    The tag and folder fields of the request are all removed. The pipeline
    reads the form again and does not check the scopes of the token, so it
    must get only what the route has checked.
    """
    from werkzeug.datastructures import MultiDict
    result = MultiDict((name, value) for name, value in form.items()
                       if name not in ('tag_id', 'folder_id', 'folder_name') and not name.startswith(('tag_ids[', 'tag_names[')))
    for index, tag_id in enumerate(dict.fromkeys(str(value) for value in tag_ids)):
        result[f'tag_ids[{index}]'] = tag_id
    if folder is not None:
        result['folder_id'] = str(folder.id)
    return result


def set_defaults(token, user, data):
    """Store default_tag_ids and default_folder_id of a request body on token
    (no commit). Returns the error key of a value that is refused, or None.

    A field that is not in data stays as it is; an empty list and null clear
    it. Nothing is stored when a value is refused.
    """
    from src.models import Folder, Tag
    from src.services.folder_assign import placement_error
    from src.services.tag_apply import tag_use_error
    from src.utils.request_body import is_db_id, is_int_list
    tags = folder = None
    if 'default_tag_ids' in data:
        ids = data['default_tag_ids'] or []
        if not is_int_list(ids) or len(set(ids)) > MAX_DEFAULT_TAGS:
            return 'token_default_tags_invalid'
        tags = [db.session.get(Tag, tag_id) for tag_id in dict.fromkeys(ids)]
        if any(tag_use_error(user.id, tag) for tag in tags):
            return 'token_default_tags_invalid'
        if any(_shares_without_scope(token, user.id, tag=tag) for tag in tags):
            return 'token_defaults_share'
    if data.get('default_folder_id') is not None:
        if not is_db_id(data['default_folder_id']):
            return 'token_default_folder_invalid'
        folder = db.session.get(Folder, data['default_folder_id'])
        if folder is None or placement_error(user.id, folder, user, 'ignored'):
            return 'token_default_folder_invalid'
        if _shares_without_scope(token, user.id, folder=folder):
            return 'token_defaults_share'
    if tags is not None:
        token.set_default_tags(tags)
    if 'default_folder_id' in data:
        token.default_folder = folder
    return None


def describe(token):
    """The defaults of a token for the token list. A tag or folder that the
    user can no longer see (the user left the group) is left out. Without the
    read scope, the calling token gets the ids only, as it cannot list tags
    and folders either."""
    from src.models import GroupMembership
    from src.services.tag_apply import tag_use_error
    folder = token.default_folder
    if folder is not None:
        if folder.group_id:
            visible = GroupMembership.query.filter_by(group_id=folder.group_id, user_id=token.user_id).first()
        else:
            visible = folder.user_id == token.user_id
        folder = folder if visible else None
    from src.utils.token_auth import current_api_token
    caller = current_api_token()
    named = caller is None or caller.scope_set is None or 'read' in caller.scope_set
    return {
        'default_tags': [{'id': tag.id, **({'name': tag.name, 'color': tag.color} if named else {})} for tag in token.default_tags
                         if not tag_use_error(token.user_id, tag)],
        'default_folder': None if folder is None else {'id': folder.id, **({'name': folder.name} if named else {})},
    }
