"""
Semantic search and chat functionality.

This blueprint was auto-generated from app.py route extraction.
"""

import os
import json
import re
from src.utils.timezones import user_timezone
from src.utils.route_errors import internal_error
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, Response, current_app
from flask_login import login_required, current_user

from src.config import settings_spec
from src.database import db
from src.models import Folder, GroupMembership, InquireSession, Recording, Tag
from src.utils.localization import translate, api_error
from src.utils.assistant_limits import checked_history, checked_question
from src.utils.error_text import log_failure
from src.utils.speaker_labels import real_speaker_names
from src.services.ambrose_answer.errors import failure_response
from src.services.assistant_events import (FilterError, checked_filters, filters_from_request,
                                       serialize_events)
from src.services.embeddings import (get_accessible_recording_ids, semantic_search_chunks,
                                     SEARCH_MODE_KEYWORD, search_mode_of)
from src.services import llm_config
from src.services.ambrose_chats import chat_history_config
from src.services.recording_access import listed_condition
from src.services.recording_list import folder_dicts, folder_load_options, tag_dicts, tag_load_options
from src.utils.request_body import json_object_body

# Create blueprint
inquire_bp = Blueprint('inquire', __name__)

# Configuration from environment
ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()
USE_ASR_ENDPOINT = os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'

# Most chunks POST /api/inquire/search returns (#628)
INQUIRE_SEARCH_MAX_TOP_K = 50
# InquireSession.session_name is a String(200) (#629)
INQUIRE_SESSION_NAME_MAX_CHARS = 200


# Global helpers (will be injected from app)
bcrypt = None
csrf = None
limiter = None

def init_inquire_helpers(**kwargs):
    """Initialize helper functions and extensions from app."""
    global bcrypt, csrf, limiter
    bcrypt = kwargs.get('bcrypt')
    csrf = kwargs.get('csrf')
    limiter = kwargs.get('limiter')


# --- Routes ---

@inquire_bp.route('/inquire')
@inquire_bp.route('/ask')
@login_required
def inquire():
    """The library page, "Ask Ambrose" (the assistant's name,
    src/utils/assistant_name.py). /ask is an alias of /inquire."""
    # Check if inquire mode is enabled
    if not ENABLE_INQUIRE_MODE:
        flash(translate('server.flash.inquireDisabled'), 'warning')
        return redirect(url_for('recordings.index'))

    # Check if user is a group admin
    is_team_admin = GroupMembership.query.filter_by(
        user_id=current_user.id,
        role='admin'
    ).first() is not None

    # Render the inquire page with user context for theming
    # The interface language, as on the other pages (it was missing here, so
    # Inquire always appeared in the browser language).
    user_language = current_user.ui_language or 'en'
    from src.utils.assistant_name import assistant_name_of
    page_title = translate('inquire.title', user_language, name=assistant_name_of(current_user))
    return render_template('inquire.html',
                         page_title=page_title,
                         use_asr_endpoint=USE_ASR_ENDPOINT,
                         current_user=current_user,
                         is_team_admin=is_team_admin,
                         user_language=user_language,
                         chat_history=chat_history_config(current_user))



@inquire_bp.route('/api/inquire/sessions', methods=['GET'])
@login_required
def get_inquire_sessions():
    """Get all inquire sessions for the current user."""
    if not ENABLE_INQUIRE_MODE:
        return jsonify(api_error('inquire_disabled')), 403
    try:
        sessions = InquireSession.query.filter_by(user_id=current_user.id).order_by(InquireSession.last_used.desc()).all()
        return jsonify([session.to_dict() for session in sessions])
    except Exception as e:
        current_app.logger.error(f"Error getting inquire sessions: {e}")
        return internal_error(e)



@inquire_bp.route('/api/inquire/sessions', methods=['POST'])
@login_required
def create_inquire_session():
    """Create a new inquire session with filters."""
    if not ENABLE_INQUIRE_MODE:
        return jsonify(api_error('inquire_disabled')), 403
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_data_provided')), 400

        try:
            checked = checked_filters(data)
        except FilterError as e:
            return jsonify(api_error(e.code)), 400
        # The column holds 200 characters (#629)
        name = data.get('session_name')
        if name is not None and (not isinstance(name, str) or len(name) > INQUIRE_SESSION_NAME_MAX_CHARS):
            return jsonify(api_error('invalid_session_name', max=INQUIRE_SESSION_NAME_MAX_CHARS)), 400
        # A session is not saved around a recording the caller cannot search:
        # the filter would match nothing. Refused, never silently narrowed (#629).
        if checked['filter_recording_ids']:
            allowed = set(get_accessible_recording_ids(current_user.id))
            if any(rid not in allowed for rid in checked['filter_recording_ids']):
                return jsonify(api_error('invalid_recording_ids')), 400

        session = InquireSession(
            user_id=current_user.id,
            session_name=name,
            filter_tags=json.dumps(checked['filter_tags']),
            filter_speakers=json.dumps(real_speaker_names(checked['filter_speakers'])),
            filter_date_from=checked['filter_date_from'],
            filter_date_to=checked['filter_date_to'],
            filter_recording_ids=json.dumps(checked['filter_recording_ids'])
        )

        db.session.add(session)
        db.session.commit()

        return jsonify(session.to_dict()), 201

    except Exception as e:
        db.session.rollback()
        log_failure(current_app.logger, 'error', "Error creating inquire session", e)
        return jsonify(api_error('unexpected_error')), 500



@inquire_bp.route('/api/inquire/search', methods=['POST'])
@login_required
def inquire_search():
    """Perform semantic search within filtered transcriptions.

    top_k: the number of chunks to return, 1 to 50 (default 5); any other
    value is refused with 400.
    """
    if not ENABLE_INQUIRE_MODE:
        return jsonify(api_error('inquire_disabled')), 403
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_data_provided')), 400
        
        # A non-blank string within the question limit (#673)
        query, query_error = checked_question(data.get('query'), api_error('no_query_provided'))
        if query_error:
            return jsonify(query_error), 400
        
        # Build filters from request: the same filters, and the same checks,
        # as the chat route (diarization labels as speakers are ignored)
        try:
            filters = filters_from_request(data)
        except FilterError as e:
            return jsonify(api_error(e.code)), 400

        # Perform semantic search: top_k is a whole number from 1 to 50 (#628)
        top_k = data.get('top_k', 5)
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            return jsonify(api_error('invalid_integer_value')), 400
        if not 1 <= top_k <= INQUIRE_SEARCH_MAX_TOP_K:
            return jsonify(api_error('invalid_top_k', max=INQUIRE_SEARCH_MAX_TOP_K)), 400
        chunk_results = semantic_search_chunks(current_user.id, query, filters, top_k)
        search_mode, degraded_reason = search_mode_of(chunk_results)
        keyword = search_mode == SEARCH_MODE_KEYWORD

        # Format results. A keyword search (the embeddings are unavailable)
        # scores by matched query words: that ratio is keyword_score, never
        # similarity (#723).
        results = []
        for chunk, score in chunk_results:
            result = chunk.to_dict()
            result['keyword_score' if keyword else 'similarity'] = score
            result['recording_title'] = chunk.recording.title
            result['recording_meeting_date'] = chunk.recording.meeting_date.isoformat() if chunk.recording.meeting_date else None
            results.append(result)

        body = {'results': results, 'search_mode': search_mode}
        if keyword:
            body['degraded_reason'] = degraded_reason
        return jsonify(body)

    except Exception as e:
        log_failure(current_app.logger, 'error', "Error in inquire search", e)
        return jsonify(api_error('unexpected_error')), 500



@inquire_bp.route('/api/inquire/chat', methods=['POST'])
@login_required
def inquire_chat():
    """Chat with filtered transcriptions using RAG."""
    if not ENABLE_INQUIRE_MODE:
        return jsonify(api_error('inquire_disabled')), 403
    user_message = None
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_data_provided')), 400
        
        # Stripped; blank or holding NUL is no question (#670)
        user_message, message_error = checked_question(data.get('message'), api_error('no_message_provided'))
        if message_error:
            return jsonify(message_error), 400
        data = dict(data, message=user_message)
        # A list of {role, content}, else 400; the newest turns within the
        # limits reach the model (src/utils/assistant_limits.py, #633).
        raw_history = data.get('message_history')
        message_history, bad_history = checked_history(raw_history)
        if bad_history:
            return jsonify(bad_history), 400
        data = dict(data, message_history=message_history)
        
        # Check if a chat model is available, resolved for this request so an
        # assignment made in System Settings applies without a restart.
        if not llm_config.is_configured('chat'):
            return jsonify(api_error('chat_openrouter_not_configured')), 503
        
        # A filter that cannot be used is refused, never dropped
        # (the stream would otherwise fail after it starts).
        try:
            filters_from_request(data)
        except FilterError as e:
            return jsonify(api_error(e.code)), 400
        # context_chunks bounds the chunks given to the model: a whole number
        # from 1 to 50, like top_k of the search route (#628).
        context_chunks = data.get('context_chunks', 8)
        if isinstance(context_chunks, bool) or not isinstance(context_chunks, int):
            return jsonify(api_error('invalid_integer_value')), 400
        if not 1 <= context_chunks <= INQUIRE_SEARCH_MAX_TOP_K:
            return jsonify(api_error('invalid_context_chunks', max=INQUIRE_SEARCH_MAX_TOP_K)), 400
        from src.services.ambrose_answer import AnswerRequest, answer_events
        events = answer_events(AnswerRequest(
            surface='ask', target=None, question=user_message,
            history=raw_history, filters=dict(data), mode=None,
            user=current_user))

        return Response(serialize_events(events), mimetype='text/event-stream')

    except Exception as e:
        log_failure(current_app.logger, 'error', "Error in inquire chat endpoint", e)
        payload, status = failure_response(e, 'ask', question=user_message)
        return jsonify(payload), status


# Filter groups in the order the downloaded file lists them
_INQUIRE_FILTER_GROUPS = (
    ('tags', 'Tags'),
    ('folders', 'Folders'),
    ('speakers', 'Speakers'),
    ('recordings', 'Recordings'),
    ('dates', 'Dates'),
)


def _inquire_filter_line(filters):
    """The filter names as 'Label: a, b' groups joined by '; ', or '' when none are set."""
    if not isinstance(filters, dict):
        return ''
    parts = []
    for key, label in _INQUIRE_FILTER_GROUPS:
        value = filters.get(key)
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            continue
        items = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if items:
            parts.append(f'{label}: {", ".join(items)}')
    return '; '.join(parts)


# Limits on the Sources lists the page sends with a download
_MAX_SOURCES_PER_TURN = 50
_MAX_SOURCES_TOTAL = 200
_MAX_SOURCE_TITLE = 300
# A source links to a recording page, optionally at a time in seconds
_SOURCE_URL = re.compile(r'/recordings/([0-9]+)(?:\?t=[0-9]+)?')


def _inquire_turn_sources(raw, budget):
    """(number, title, url) for each valid source in raw, at most budget of them.

    The number is the one the page showed (`n`; numbers continue through a
    chat, Ambrose 2b), else the source's position in the list, so the numbers
    stay those of the page when an entry is dropped. An entry is kept
    only when its title is a non-empty string and its url is a relative
    /recordings/<id> path with an optional ?t=<seconds>.
    """
    if not isinstance(raw, list) or budget <= 0:
        return []
    sources = []
    for number, item in enumerate(raw[:_MAX_SOURCES_PER_TURN], start=1):
        if len(sources) >= budget:
            break
        if not isinstance(item, dict):
            continue
        title, url = item.get('title'), item.get('url')
        if not isinstance(title, str) or not isinstance(url, str):
            continue
        title = ' '.join(title.split())[:_MAX_SOURCE_TITLE]
        if not title or not _SOURCE_URL.fullmatch(url):
            continue
        shown = item.get('n')
        if isinstance(shown, int) and not isinstance(shown, bool) and 0 < shown <= 10000:
            number = shown
        sources.append((number, title, url))
    return sources


# A citation the agent writes into an answer: [Title @ m:ss](/recordings/<id>?t=<s>)
_CITATION_LINK = re.compile(r'\[([^\]]+)\]\((/recordings/([0-9]+)(?:\?t=([0-9]+))?)\)')
_CITATION_TIME = re.compile(r'@\s*([0-9]+(?::[0-9]{1,2}){0,2})\s*$')


def _format_seconds(seconds):
    hours, rest = divmod(max(0, seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f'{hours}:{minutes:02d}:{secs:02d}' if hours else f'{minutes}:{secs:02d}'


def _number_citations(content, sources):
    """Citation links in content relabelled "<n> @ m:ss" as the page shows them.

    n is the number of the cited recording in sources; a link to a recording
    that is not in sources keeps its own text. The time comes from the
    link's ?t= value, else from an "@ m:ss" at the end of its text.
    """
    numbers = {}
    for number, _, url in sources:
        numbers.setdefault(_SOURCE_URL.fullmatch(url).group(1), number)

    def relabel(match):
        number = numbers.get(match.group(3))
        if number is None:
            return match.group(0)
        if match.group(4) is not None:
            seconds = int(match.group(4))
        else:
            stated = _CITATION_TIME.search(match.group(1))
            seconds = None
            if stated:
                seconds = 0
                for part in stated.group(1).split(':'):
                    seconds = seconds * 60 + int(part)
        label = f'{number} @ {_format_seconds(seconds)}' if seconds is not None else str(number)
        return f'[{label}]({match.group(2)})'

    return _CITATION_LINK.sub(relabel, content) if numbers else content


def _inquire_download_turns(messages):
    """(role, content, sources) for each turn with non-empty string content.

    Sources are read for assistant turns only (see _inquire_turn_sources), and
    the citations in such a turn are numbered to match them; other fields are
    ignored.
    """
    if not isinstance(messages, list):
        return []
    turns = []
    budget = _MAX_SOURCES_TOTAL
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get('content')
        if not isinstance(content, str) or content == '':
            continue
        role = message.get('role')
        if not isinstance(role, str) or role == '':
            role = 'unknown'
        sources = _inquire_turn_sources(message.get('sources'), budget) if role == 'assistant' else []
        budget -= len(sources)
        turns.append((role, _number_citations(content, sources), sources))
    return turns


def _response_scope(data):
    """True when the body asks for one answer ("scope": "response").

    The scope only chooses the filename. Any other value, a non-string
    included, counts as the whole conversation.
    """
    scope = data.get('scope')
    return isinstance(scope, str) and scope == 'response'


@inquire_bp.route('/api/inquire/download', methods=['POST'])
@login_required
def download_inquire_conversation():
    """Download the Inquire conversation on screen as a Word document."""
    if not ENABLE_INQUIRE_MODE:
        return jsonify(api_error('inquire_disabled')), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'messages' not in data:
        return jsonify(api_error('no_messages_provided')), 400

    turns = _inquire_download_turns(data['messages'])
    if not turns:
        return jsonify(api_error('no_messages_to_download')), 400

    try:
        from src.services.document import (
            add_document_header, append_conversation_turn, docx_attachment_response, link_base_url,
            new_document,
        )
        from src.utils.timezones import now_local

        metadata = [f'Export Date: {now_local(user_timezone(current_user)).strftime("%Y-%m-%d %H:%M")}']
        filter_line = _inquire_filter_line(data.get('filters'))
        if filter_line:
            metadata.append(filter_line)
        doc = new_document()
        from src.utils.assistant_name import assistant_name_of
        add_document_header(doc, translate('inquire.title', name=assistant_name_of(current_user)), metadata)

        base_url = link_base_url()
        for role, content, sources in turns:
            append_conversation_turn(doc, role, content, base_url=base_url, sources=sources)

        filename = 'inquire-response.docx' if _response_scope(data) else 'inquire.docx'
        return docx_attachment_response(doc, filename, filename)

    except Exception as e:
        current_app.logger.error(f"Error generating inquire Word document: {e}")
        return jsonify(api_error('word_document_failed')), 500



@inquire_bp.route('/api/inquire/available_filters', methods=['GET'])
@login_required
def get_available_filters():
    """Get available filter options for the user (includes shared recordings)."""
    if not ENABLE_INQUIRE_MODE:
        return jsonify(api_error('inquire_disabled')), 403
    try:
        # Get user's personal tags
        user_tags = Tag.query.options(*tag_load_options()).filter_by(user_id=current_user.id, group_id=None).all()

        # Get group tags from user's teams
        group_tags = []
        memberships = GroupMembership.query.filter_by(user_id=current_user.id).all()
        group_ids = [m.group_id for m in memberships]
        if group_ids:
            group_tags = Tag.query.options(*tag_load_options()).filter(Tag.group_id.in_(group_ids)).all()

        # Combine all tags
        all_tags = user_tags + group_tags

        # The recordings listed for the user (own + shared)
        listed = listed_condition(current_user.id, 'all')

        # Get unique speakers from accessible recordings' participants field
        speaker_names = set()
        for (participants,) in db.session.query(Recording.participants).filter(
                listed, Recording.participants.isnot(None), Recording.participants != '').distinct():
            # Split participants by comma and clean up; diarization
            # labels (SPEAKER_00) are never offered as a filter
            speaker_names.update(real_speaker_names(participants.split(',')))

        speaker_names = sorted(list(speaker_names))

        # Get accessible recordings for recording-specific filtering
        recordings = db.session.query(Recording.id, Recording.title, Recording.meeting_date).filter(
            listed, Recording.status == 'COMPLETED'
        ).order_by(Recording.created_at.desc()).all()

        # Folders (#428): the user's own and those of their groups, when the
        # feature is on
        folders = []
        from src.services.folder_assign import folders_enabled
        if folders_enabled():
            folders = Folder.query.options(*folder_load_options()).filter_by(
                user_id=current_user.id, group_id=None).all()
            if group_ids:
                folders += Folder.query.options(*folder_load_options()).filter(Folder.group_id.in_(group_ids)).all()
            folders.sort(key=lambda f: f.name.lower())

        return jsonify({
            'tags': tag_dicts(all_tags),
            'folders': [{key: f[key] for key in ('id', 'name', 'color', 'group_name', 'recording_count')}
                        for f in folder_dicts(folders)],
            'speakers': speaker_names,
            'recordings': [{'id': r.id, 'title': r.title, 'meeting_date': r.meeting_date.isoformat() if r.meeting_date else None} for r in recordings]
        })

    except Exception as e:
        current_app.logger.error(f"Error getting available filters: {e}")
        return internal_error(e)


from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(__name__, 'ENABLE_AUTO_DELETION', 'ENABLE_INTERNAL_SHARING')
