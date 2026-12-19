"""Split streamed model output into visible and thinking parts.

The model may wrap its reasoning in ``<think>``, ``<thinking>``, ``<thought>``,
``<thoughts>`` or ``<reasoning>`` tags. The filter keeps partial tags buffered
across chunks, so a tag split between two stream events is not leaked as
visible text, and returns the pieces in the order they arrived.
"""

import re


class ThinkingFilter:
    """Splits streamed content into visible/thinking parts (<think> tags).

    Tags nest: an opening tag inside a thinking block opens another level, and
    the block ends only at the closing tag of the outer one, so the text after
    an inner closing tag stays hidden (#749). A closing tag outside any block
    is dropped. A block that never closes is reasoning to the end: flush
    returns it as thinking, never as visible text.
    """

    _TAG = re.compile(r'<(/?)(?:think(?:ing)?|thoughts?|reasoning)>', re.IGNORECASE)
    _TAGS = ('<think>', '<thinking>', '</think>', '</thinking>',
             '<thought>', '<thoughts>', '</thought>', '</thoughts>',
             '<reasoning>', '</reasoning>')

    def __init__(self):
        self.buffer = ''
        self.depth = 0
        self.thinking = ''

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
                if before:
                    events.append(('delta', before))
                if not closing:
                    self.depth = 1
                    self.thinking = ''
            else:
                self.thinking += before
                self.depth += -1 if closing else 1
                if self.depth == 0:
                    if self.thinking.strip():
                        events.append(('thinking', self.thinking.strip()))
                    self.thinking = ''
        # No whole tag is left; hold back one that is still arriving.
        safe_len = len(self.buffer) - self._partial_tag()
        if safe_len:
            if self.depth == 0:
                events.append(('delta', self.buffer[:safe_len]))
            else:
                self.thinking += self.buffer[:safe_len]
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
        if self.depth:
            # A block that never closed: reasoning, not answer (#749)
            leftover = (self.thinking + self.buffer).strip()
            self.buffer = ''
            self.thinking = ''
            self.depth = 0
            if leftover:
                events.append(('thinking', leftover))
        else:
            # A tag that began at the very end and never finished is text.
            if self.buffer:
                events.append(('delta', self.buffer))
            self.buffer = ''
        return events


def split_thinking(text):
    """A whole (not streamed) model reply as ordered ``(kind, text)`` pairs,
    by the same rules as the streams."""
    f = ThinkingFilter()
    return f.feed_events(text or '') + f.flush_events()


# Back-compat alias for callers that refer to the filter by its original name.
_ThinkingFilter = ThinkingFilter
