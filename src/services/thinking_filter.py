"""Split streamed model output into visible and thinking parts.

The model may wrap its reasoning in ``<think>``, ``<thinking>``, ``<thought>``,
``<thoughts>`` or ``<reasoning>`` tags. The filter keeps partial tags buffered
across chunks, so a tag split between two stream events is not leaked as
visible text, and returns the pieces in the order they arrived. The rules for
nesting, closing and a tag named in the middle of a reply are in the class
docstring.
"""

import re


class ThinkingFilter:
    """Splits streamed content into visible/thinking parts (<think> tags).

    One filter is used for one model reply.

    Tags nest: an opening tag inside a thinking block opens another level, and
    the block ends only at the closing tag of the outer one, so the text after
    an inner closing tag stays hidden (#749). Any closing tag of the list
    closes one level, whatever its name: ``<thought>...</think>`` is one
    block, as ``<think>...</thinking>`` always was. A closing tag outside any
    block is dropped.

    A tag at the start of the reply (only whitespace has been visible so far)
    opens a block at once, and a block that never closes is reasoning to the
    end: flush returns it as thinking, never as visible text.

    A tag in the middle of the reply (visible text was already returned)
    counts only when its closing tag arrives, because an answer may name such
    a tag in its prose ("put the steps in <reasoning> tags"). The text from
    the opening tag on is held back until then. If the reply ends first,
    flush returns the held text, opening tag included, as visible text. The
    exception is ``<think>`` and ``<thinking>``: an unclosed block of these
    two stays thinking in the middle of a reply as well (#749).
    """

    _TAG = re.compile(r'<(/?)(think(?:ing)?|thoughts?|reasoning)>', re.IGNORECASE)
    _TAGS = ('<think>', '<thinking>', '</think>', '</thinking>',
             '<thought>', '<thoughts>', '</thought>', '</thoughts>',
             '<reasoning>', '</reasoning>')
    # Opening tags whose unclosed block in the middle of a reply is thinking
    # to the end (#749). For the other tags it is returned as visible text.
    _UNCLOSED_MID_REPLY_IS_THINKING = frozenset(('think', 'thinking'))

    def __init__(self):
        self.buffer = ''
        self.depth = 0
        self.thinking = ''
        # True once visible text other than whitespace has been returned.
        self.seen_visible = False
        # The raw text of a block opened in the middle of the reply, opening
        # tag and inner tags included; None when no such block is open.
        self.held = None
        self.held_tag = None

    @property
    def in_thinking(self):
        return self.depth > 0

    def feed(self, fragment):
        """Returns (visible_text, thinking_completed_or_None)."""
        events = self.feed_events(fragment)
        visible = ''.join(text for kind, text in events if kind == 'delta')
        thinking = None
        for kind, text in events:
            if kind == 'thinking':
                thinking = text
        return visible, thinking

    def _partial_tag(self):
        """Length of a tag begun at the end of the buffer ("<th", "</think")."""
        lt = self.buffer.rfind('<', max(0, len(self.buffer) - max(map(len, self._TAGS))))
        if lt == -1:
            return 0
        tail = self.buffer[lt:].lower()
        return len(tail) if any(tag.startswith(tail) for tag in self._TAGS) else 0

    def _visible(self, events, text):
        if text:
            events.append(('delta', text))
            if not self.seen_visible and text.strip():
                self.seen_visible = True

    def feed_events(self, fragment):
        """Returns ordered ``(kind, text)`` pairs for one fragment.

        ``kind`` is ``'delta'`` for visible text or ``'thinking'`` for a
        completed thinking block. Keeping the order lets a caller stream the
        events without moving post-thinking text before the thinking block.
        """
        self.buffer += fragment
        events = []
        while True:
            m = self._TAG.search(self.buffer)
            if m is None:
                break
            before, closing = self.buffer[:m.start()], bool(m.group(1))
            self.buffer = self.buffer[m.end():]
            if self.depth == 0:
                self._visible(events, before)
                if not closing:
                    self.depth = 1
                    self.thinking = ''
                    if self.seen_visible:
                        # In the middle of the reply: a block only once it
                        # closes, so its raw text is kept for flush.
                        self.held = m.group(0)
                        self.held_tag = m.group(2).lower()
            else:
                self.thinking += before
                if self.held is not None:
                    self.held += before + m.group(0)
                self.depth += -1 if closing else 1
                if self.depth == 0:
                    if self.thinking.strip():
                        events.append(('thinking', self.thinking.strip()))
                    self.thinking = ''
                    self.held = None
                    self.held_tag = None
        # No whole tag is left; hold back one that is still arriving.
        safe_len = len(self.buffer) - self._partial_tag()
        if safe_len:
            if self.depth == 0:
                self._visible(events, self.buffer[:safe_len])
            else:
                self.thinking += self.buffer[:safe_len]
                if self.held is not None:
                    self.held += self.buffer[:safe_len]
            self.buffer = self.buffer[safe_len:]
        return events

    def flush(self):
        """Returns (visible_text, thinking_leftover_or_None)."""
        events = self.flush_events()
        visible = ''.join(text for kind, text in events if kind == 'delta')
        thinking = None
        for kind, text in events:
            if kind == 'thinking':
                thinking = text
        return visible, thinking

    def flush_events(self):
        """Returns ordered ``(kind, text)`` pairs for whatever remains."""
        events = []
        if self.depth and self.held is not None \
                and self.held_tag not in self._UNCLOSED_MID_REPLY_IS_THINKING:
            # A tag named in the middle of the reply that never closed was
            # prose, not a block: the text comes back whole, tag included.
            self._visible(events, self.held + self.buffer)
        elif self.depth:
            # A block that never closed: reasoning, not answer (#749)
            leftover = (self.thinking + self.buffer).strip()
            if leftover:
                events.append(('thinking', leftover))
        else:
            # A tag that began at the very end and never finished is text.
            self._visible(events, self.buffer)
        self.buffer = ''
        self.thinking = ''
        self.depth = 0
        self.held = None
        self.held_tag = None
        return events


def split_thinking(text):
    """A whole (not streamed) model reply as ordered ``(kind, text)`` pairs,
    by the same rules as the streams."""
    f = ThinkingFilter()
    return f.feed_events(text or '') + f.flush_events()


# Back-compat alias for callers that refer to the filter by its original name.
_ThinkingFilter = ThinkingFilter
