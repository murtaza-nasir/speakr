"""System messages after the first, for chat templates that refuse them.

Some chat templates accept a system message only as the first message of a
request and reject the request otherwise (the Qwen 3.5 template on vLLM
answers 400 "System message must be at the beginning."). The notes that are
sent later in a conversation as system messages (a citation numbering note,
the step notes of the Inquire agent) are then sent as user messages that
start with SYSTEM_NOTE_LABEL.
"""

SYSTEM_NOTE_LABEL = '[System note]'


def _is_system(message):
    return isinstance(message, dict) and message.get('role') == 'system'


def _plain(message, role):
    """Whether the message has the role, string content and no other key."""
    return (isinstance(message, dict) and message.get('role') == role
            and isinstance(message.get('content'), str) and set(message) == {'role', 'content'})


def has_later_system_message(messages):
    """Whether a message other than the first has the system role."""
    return any(_is_system(message) for message in list(messages)[1:])


def fold_system_messages(messages):
    """A new message list in which only the first message may be a system message.

    System messages directly after a first system message are merged into the
    first, joined by a blank line. Every other later system message keeps its
    position and becomes a user message that starts with SYSTEM_NOTE_LABEL.
    Such a note next to a user message is merged with that user message (the
    note first when the note precedes), so that user and assistant messages
    alternate where they did before; two user messages of the input are never
    merged with each other. Only messages with string content are merged: a
    later system message with a list of parts only has its role changed. The
    input list and its messages are not changed.
    """
    messages = list(messages)
    if not has_later_system_message(messages):
        return messages

    # Each entry: [message, kind]. kind is 'note' for converted notes only,
    # 'user' for a user message of the input (with or without merged notes),
    # None for a message that is never merged.
    out = []
    start = 0
    if _plain(messages[0], 'system'):
        first = messages[0]
        start = 1
        while start < len(messages) and _plain(messages[start], 'system'):
            first = {'role': 'system',
                     'content': first['content'] + '\n\n' + messages[start]['content']}
            start += 1
        out.append([first, None])
    elif messages:
        out.append([messages[0], 'user' if _plain(messages[0], 'user') else None])
        start = 1

    for message in messages[start:]:
        if _is_system(message):
            if not isinstance(message.get('content'), str):
                out.append([{**message, 'role': 'user'}, None])
                continue
            note = SYSTEM_NOTE_LABEL + '\n' + message['content']
            if out and out[-1][1] in ('note', 'user') and set(message) == {'role', 'content'}:
                previous = out[-1][0]
                out[-1][0] = {**previous, 'content': previous['content'] + '\n\n' + note}
            else:
                kind = 'note' if set(message) == {'role', 'content'} else None
                out.append([{**message, 'role': 'user', 'content': note}, kind])
        elif _plain(message, 'user'):
            if out and out[-1][1] == 'note':
                out[-1] = [{**message, 'content': out[-1][0]['content'] + '\n\n' + message['content']},
                           'user']
            else:
                out.append([message, 'user'])
        else:
            out.append([message, None])
    return [message for message, _kind in out]
