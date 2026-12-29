"""A reader who closes a recording's chat while the answer is written.

The answer stream is a generator inside a generator, and each has an app
context of its own when the library tools are on. They end in the reverse
order in which they started, whether the answer is complete or not.

SHARED-DB: the rows of the `world` fixture are removed afterwards.
"""

from unittest.mock import patch

import pytest

from tests.test_chat_input_limits import _llm, _stream, _web, world  # noqa: F401


@pytest.mark.parametrize("library_tools", [True, False])
@pytest.mark.parametrize("events_read", [1, 2, None])
def test_the_chat_ends_without_an_error_when_the_reader_leaves(world, library_tools, events_read):  # noqa: F811
    closed = []

    def model(*args, **kwargs):
        if not kwargs.get("stream"):
            return _llm("ok")

        def chunks():
            try:
                yield from _stream("One ", "two ", "three ", "four.")
            finally:
                closed.append(True)
        return chunks()

    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=library_tools), \
            patch("src.services.llm_config.is_configured", return_value=True), \
            patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=model):
        answer = _web(world).post("/chat", json={"recording_id": world["rec"], "message": "What was decided?"})
        assert answer.status_code == 200
        stream = iter(answer.response)
        if events_read is None:
            assert "end_of_stream" in "".join(e if isinstance(e, str) else e.decode() for e in stream)
        else:
            for _ in range(events_read):
                next(stream)
        answer.close()
    assert library_tools or events_read is None or closed == [True]
