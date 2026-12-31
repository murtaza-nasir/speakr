"""Which recordings a saved Ambrose answer used, and what happens to the answer
when its reader loses access to one of them.

Ambrose can answer from every recording a user can open, also one that another
person shared. A row in ambrose_chat_recording is kept for each recording that
was given to the model for an answer: found by a search, read by a tool, or
linked in the answer. The setting chat_lost_access then decides:

keep        saved chats stay as they are (default)
answers     each answer that used the recording is deleted with its question
following   the first such question and everything after it is deleted, since
            later answers can repeat what an earlier one said
chat        the whole chat is deleted

The recordings of the reader are never affected. A chat about the recording
itself is deleted in every case (ambrose_chats.delete_for_recording_recipient).
Switching internal sharing off for everybody does not count: the shares remain
and access returns with the switch.
"""

from datetime import datetime

from sqlalchemy import and_, exists, or_, select

from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage, AmbroseChatRecording, InternalShare, Recording
from src.utils import system_settings

KEEP, ANSWERS, FOLLOWING, CHAT = 'keep', 'answers', 'following', 'chat'
MAX_DEPTH = 6


def policy():
    return system_settings.get('chat_lost_access') or KEEP


def recording_ids_in(result, depth=0):
    """Every recording id in a tool result."""
    found = set()
    if depth > MAX_DEPTH:
        return found
    if isinstance(result, dict):
        value = result.get('recording_id')
        if isinstance(value, int) and not isinstance(value, bool):
            found.add(value)
        for child in result.values():
            if isinstance(child, (dict, list)):
                found |= recording_ids_in(child, depth + 1)
    elif isinstance(result, list):
        for child in result:
            if isinstance(child, (dict, list)):
                found |= recording_ids_in(child, depth + 1)
    return found


def record_use(session, message, chat, recording_ids):
    """Store the recordings an answer used; no commit."""
    wanted = set(recording_ids)
    if chat.recording_id is not None:
        wanted.discard(chat.recording_id)
    if not wanted:
        return
    known = {rid for (rid,) in session.query(AmbroseChatRecording.recording_id).filter_by(message_id=message.id)}
    for recording_id, owner_id in session.query(Recording.id, Recording.user_id).filter(
            Recording.id.in_(wanted - known)):
        session.add(AmbroseChatRecording(chat_id=chat.id, message_id=message.id, recording_id=recording_id,
                                         owned=owner_id == chat.user_id))


def access_lost(recording_id, user_id=None, session=None):
    """The recording was deleted (user_id None: for everyone but its owner), or
    user_id no longer has a share of it; no commit."""
    session = session or db.session
    if policy() == KEEP:
        return 0
    rows = session.query(AmbroseChatRecording).join(
        AmbroseChat, AmbroseChat.id == AmbroseChatRecording.chat_id).filter(
            AmbroseChatRecording.recording_id == recording_id, AmbroseChatRecording.owned.is_(False))
    if user_id is not None:
        rows = rows.filter(AmbroseChat.user_id == user_id)
    return _apply(session, rows.all())


def forget_id(recording_id, session=None):
    """Keep the rows of a deleted recording under a number that no recording has:
    SQLite can give the id to the next recording. sweep() then still finds the
    rows when a stricter choice is made later. No commit."""
    (session or db.session).query(AmbroseChatRecording).filter_by(recording_id=recording_id).update(
        {'recording_id': -recording_id}, synchronize_session='fetch')


def sweep(session=None):
    """The same for access lost while another choice was set; no commit."""
    session = session or db.session
    if policy() == KEEP:
        return 0
    shared = exists(select(InternalShare.id).where(and_(
        InternalShare.recording_id == AmbroseChatRecording.recording_id,
        InternalShare.shared_with_user_id == AmbroseChat.user_id)))
    readable = exists(select(Recording.id).where(and_(
        Recording.id == AmbroseChatRecording.recording_id,
        or_(Recording.user_id == AmbroseChat.user_id, shared.correlate(AmbroseChatRecording, AmbroseChat)))))
    return _apply(session, session.query(AmbroseChatRecording).join(
        AmbroseChat, AmbroseChat.id == AmbroseChatRecording.chat_id).filter(
            AmbroseChatRecording.owned.is_(False),
            ~readable.correlate(AmbroseChatRecording, AmbroseChat)).all())


def _apply(session, uses):
    """Delete what the setting says for these rows; the number of chats changed."""
    from src.services import ambrose_chats as chats
    choice = policy()
    by_chat = {}
    for use in uses:
        by_chat.setdefault(use.chat_id, set()).add(use.message_id)
    if choice == CHAT:
        chats.delete_ids(by_chat, session=session)
        return len(by_chat)
    for chat_id, message_ids in by_chat.items():
        _delete_turns(session, chat_id, message_ids, everything_after=choice == FOLLOWING)
    return len(by_chat)


def _delete_turns(session, chat_id, message_ids, everything_after):
    from src.services import ambrose_chats as chats
    messages = session.query(AmbroseChatMessage.id, AmbroseChatMessage.seq).filter_by(chat_id=chat_id).order_by(
        AmbroseChatMessage.seq).all()
    seqs = {seq for message_id, seq in messages if message_id in message_ids}
    # A question has the number before its answer.
    seqs |= {seq - 1 for seq in seqs}
    if everything_after and seqs:
        first = min(seqs)
        seqs = {seq for _, seq in messages if seq >= first}
    doomed = [message_id for message_id, seq in messages if seq in seqs]
    if len(doomed) == len(messages):
        chats.delete_ids([chat_id], session=session)
        return
    chats.delete_messages(AmbroseChatMessage.id.in_(doomed), session=session)
    chat = session.get(AmbroseChat, chat_id)
    # The summary of earlier turns can hold what the deleted answers said.
    chat.memory = None
    chat.memory_start_seq = None
    chat.context_usage = None
    chat.updated_at = datetime.utcnow()
    if chat.title_source == 'auto':
        question = session.query(AmbroseChatMessage.content).filter_by(chat_id=chat_id, role='user').order_by(
            AmbroseChatMessage.seq).first()
        chat.title = chats.auto_title(question[0]) if question else None
