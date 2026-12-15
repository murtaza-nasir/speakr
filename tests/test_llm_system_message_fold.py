"""System messages after the first, for chat templates that refuse them (#810).

Stock Qwen 3.5 on vLLM answers 400 "System message must be at the beginning."
when a request has a system message that is not the first message. Such a
request is repeated once with the later system messages sent as user messages
that start with "[System note]", the (base URL, model) pair is remembered, and
FOLD_SYSTEM_MESSAGES sends every request in that form from the first attempt.
"""

import copy
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import openai
import pytest

import src.services.llm as llm
from src.services.system_message_fold import (
    SYSTEM_NOTE_LABEL, fold_system_messages, has_later_system_message)

URL = "http://vllm:8000/v1"
REFUSAL = "System message must be at the beginning."


def S(text):
    return {"role": "system", "content": text}


def U(text):
    return {"role": "user", "content": text}


def A(text):
    return {"role": "assistant", "content": text}


def note(text):
    return SYSTEM_NOTE_LABEL + "\n" + text


CONVERSATION = [S("rules"), U("q1"), A("a1"), S("citations are numbered"), U("q2")]
FOLDED = [S("rules"), U("q1"), A("a1"), U(note("citations are numbered") + "\n\nq2")]


# ---------------------------------------------------------------- the helper


def test_the_label_is_a_plain_fixed_line():
    assert SYSTEM_NOTE_LABEL == "[System note]"


def test_system_messages_directly_after_the_first_are_merged_into_it():
    assert fold_system_messages([S("rules"), S("memory"), S("tools"), U("q")]) == [
        S("rules\n\nmemory\n\ntools"), U("q")]


def test_a_later_system_message_becomes_a_labeled_user_message_in_place():
    messages = [S("rules"), U("q1"), A("a1"), S("step budget exhausted")]
    assert fold_system_messages(messages) == [
        S("rules"), U("q1"), A("a1"),
        {"role": "user", "content": "[System note]\nstep budget exhausted"}]


def test_a_note_before_a_user_message_is_merged_note_first():
    assert fold_system_messages(CONVERSATION) == FOLDED


def test_a_note_after_a_user_message_is_merged_after_it():
    messages = [S("rules"), U("q1"), S("searches found nothing"), A("a1")]
    assert fold_system_messages(messages) == [
        S("rules"), U("q1\n\n" + note("searches found nothing")), A("a1")]


def test_two_notes_in_a_row_become_one_user_message():
    messages = [S("rules"), U("q1"), A("a1"), S("n1"), S("n2"), A("a2")]
    assert fold_system_messages(messages) == [
        S("rules"), U("q1"), A("a1"), U(note("n1") + "\n\n" + note("n2")), A("a2")]


def test_two_user_messages_of_the_input_are_never_merged():
    assert fold_system_messages([S("rules"), U("q1"), U("q2"), A("a"), S("n")]) == [
        S("rules"), U("q1"), U("q2"), A("a"), U(note("n"))]
    # A note between two user messages joins the one before it only.
    assert fold_system_messages([S("rules"), U("q1"), S("n"), U("q2")]) == [
        S("rules"), U("q1\n\n" + note("n")), U("q2")]


def test_alternation_is_kept_where_it_existed():
    messages = [S("rules"), U("q1"), A("a1"), S("n1"), U("q2"), A("a2"), S("n2"), U("q3")]
    roles = [m["role"] for m in fold_system_messages(messages)]
    assert roles == ["system", "user", "assistant", "user", "assistant", "user"]


def test_a_later_system_message_with_a_list_of_parts_only_has_its_role_changed():
    parts = [{"type": "text", "text": "note", "cache_control": {"type": "ephemeral"}}]
    messages = [S("rules"), U("q1"), {"role": "system", "content": parts}, U("q2")]
    folded = fold_system_messages(messages)
    assert folded == [S("rules"), U("q1"), {"role": "user", "content": parts}, U("q2")]
    assert folded[2]["content"] is parts


def test_user_messages_with_a_list_of_parts_are_not_merged():
    parts = [{"type": "text", "text": "transcript", "cache_control": {"type": "ephemeral"}}]
    user = {"role": "user", "content": parts}
    assert fold_system_messages([S("rules"), user, S("n"), A("a")]) == [
        S("rules"), user, U(note("n")), A("a")]
    assert fold_system_messages([S("rules"), A("a"), S("n"), user]) == [
        S("rules"), A("a"), U(note("n")), user]


def test_a_first_system_message_with_a_list_of_parts_is_not_merged():
    parts = [{"type": "text", "text": "rules"}]
    first = {"role": "system", "content": parts}
    assert fold_system_messages([first, S("memory"), U("q")]) == [
        first, U(note("memory") + "\n\nq")]


def test_tool_messages_and_tool_calls_are_left_as_they_are():
    call = {"role": "assistant", "content": None,
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "search", "arguments": "{}"}}]}
    result = {"role": "tool", "tool_call_id": "c1", "content": "[]"}
    messages = [S("rules"), U("q"), call, result, S("searches found nothing"), A("a")]
    folded = fold_system_messages(messages)
    assert folded == [S("rules"), U("q"), call, result, U(note("searches found nothing")), A("a")]
    assert folded[2] is call and folded[3] is result


def test_other_keys_of_a_message_are_kept():
    named = {"role": "user", "content": "q1", "name": "alice"}
    system = {"role": "system", "content": "n", "name": "inquire"}
    assert fold_system_messages([S("rules"), named, system, A("a")]) == [
        S("rules"), named, {"role": "user", "content": note("n"), "name": "inquire"}, A("a")]


def test_later_system_messages_are_converted_when_the_first_message_is_not_one():
    assert fold_system_messages([U("q1"), A("a1"), S("n"), U("q2")]) == [
        U("q1"), A("a1"), U(note("n") + "\n\nq2")]
    assert fold_system_messages([A("a0"), S("n")]) == [A("a0"), U(note("n"))]


def test_the_input_is_not_changed():
    messages = copy.deepcopy(CONVERSATION) + [S("n2")]
    before = copy.deepcopy(messages)
    originals = list(messages)
    folded = fold_system_messages(messages)
    assert messages == before
    assert all(a is b for a, b in zip(messages, originals))
    assert folded is not messages


@pytest.mark.parametrize("messages", [
    [],
    [U("q")],
    [S("rules")],
    [S("rules"), U("q1"), A("a1"), U("q2")],
    [U("q1"), A("a1")],
])
def test_messages_with_no_later_system_message_come_back_unchanged(messages):
    before = copy.deepcopy(messages)
    assert not has_later_system_message(messages)
    assert fold_system_messages(messages) == before
    assert messages == before


def test_the_folded_messages_have_no_later_system_message():
    assert has_later_system_message(CONVERSATION)
    assert not has_later_system_message(fold_system_messages(CONVERSATION))


# ---------------------------------------------------------------- requests


def _completion(content="ok", usage=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content),
                                                    finish_reason="stop")], usage=usage)


def _bad_request(text=REFUSAL):
    """The error of the OpenAI client for a 400 answer of vLLM."""
    body = {"message": text, "type": "BadRequestError", "param": None, "code": 400}
    response = httpx.Response(400, json={"error": body},
                              request=httpx.Request("POST", URL + "/chat/completions"))
    return openai.BadRequestError(f"Error code: 400 - {{'error': {body!r}}}",
                                  response=response, body=body)


class _Server:
    """A fake client. Each entry of ``answers`` is returned, or raised when it
    is an exception; the last entry answers every further request. The
    messages of each request are kept as they were when the request was sent."""

    def __init__(self, *answers):
        self.answers = list(answers) or [_completion()]
        self.sent = []
        self.kwargs = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.kwargs.append(kwargs)
        self.sent.append(copy.deepcopy(kwargs["messages"]))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class _StrictTemplate(_Server):
    """A server whose chat template refuses a system message after the first."""

    def create(self, **kwargs):
        self.kwargs.append(kwargs)
        self.sent.append(copy.deepcopy(kwargs["messages"]))
        if has_later_system_message(kwargs["messages"]):
            raise _bad_request()
        return iter([]) if kwargs.get("stream") else _completion()


@pytest.fixture
def model(monkeypatch):
    """One model for all three roles, FOLD_SYSTEM_MESSAGES unset."""
    monkeypatch.delenv("FOLD_SYSTEM_MESSAGES", raising=False)
    monkeypatch.delenv("GPT5_FORCE_MODE", raising=False)
    monkeypatch.setattr(llm, "TEXT_MODEL_NAME", "qwen3.5")
    monkeypatch.setattr(llm, "TEXT_MODEL_BASE_URL", URL)
    monkeypatch.setattr(llm, "TEXT_MODEL_API_KEY", None)
    monkeypatch.setattr(llm, "TEXT_MODEL_EXTRA_BODY", {})
    for role in ("CHAT", "TRANSLATION"):
        monkeypatch.setattr(llm, f"{role}_MODEL_NAME", None)
        monkeypatch.setattr(llm, f"{role}_MODEL_API_KEY", None)
        monkeypatch.setattr(llm, f"{role}_MODEL_BASE_URL", None)

    def install(server):
        for name in ("client", "chat_client", "translation_client"):
            monkeypatch.setattr(llm, name, server)
        return server
    return install


def _conversation():
    return copy.deepcopy(CONVERSATION)


def test_a_refused_request_is_repeated_once_with_the_folded_messages(model):
    answer = _completion("answer")
    server = model(_Server(_bad_request(), answer))
    messages = _conversation()

    assert llm.call_chat_completion(messages) is answer

    assert server.sent == [CONVERSATION, FOLDED]
    assert messages == CONVERSATION  # the caller's list is as it was
    first, second = server.kwargs
    assert {k: v for k, v in first.items() if k != "messages"} == {
        k: v for k, v in second.items() if k != "messages"}


def test_the_refusal_is_matched_without_regard_to_case(model):
    server = model(_Server(_bad_request("SYSTEM MESSAGE MUST BE AT THE BEGINNING"), _completion()))
    llm.call_chat_completion(_conversation())
    assert server.sent == [CONVERSATION, FOLDED]


def test_the_model_is_remembered_and_its_next_request_is_folded_at_once(model):
    server = model(_StrictTemplate())
    llm.call_chat_completion(_conversation())
    assert len(server.sent) == 2

    llm.call_chat_completion(_conversation())
    assert len(server.sent) == 3
    assert server.sent[2] == FOLDED


def test_the_remembered_model_applies_to_every_role_that_uses_it(model):
    server = model(_StrictTemplate())
    llm.call_chat_completion(_conversation())
    llm.call_llm_completion(_conversation())
    llm.call_translation_completion(_conversation())
    assert server.sent == [CONVERSATION, FOLDED, FOLDED, FOLDED]


def test_another_model_on_the_same_server_is_not_folded(model, monkeypatch):
    server = model(_StrictTemplate())
    llm.call_chat_completion(_conversation())

    lenient = model(_Server())
    monkeypatch.setattr(llm, "TEXT_MODEL_NAME", "llama-4")
    messages = _conversation()
    llm.call_chat_completion(messages)

    assert lenient.sent == [CONVERSATION]
    assert lenient.kwargs[0]["messages"] is messages
    assert len(server.sent) == 2


def test_the_same_model_on_another_server_is_not_folded(model, monkeypatch):
    model(_StrictTemplate())
    llm.call_chat_completion(_conversation())

    other = model(_Server())
    monkeypatch.setattr(llm, "TEXT_MODEL_BASE_URL", "http://other:8000/v1")
    llm.call_chat_completion(_conversation())
    assert other.sent == [CONVERSATION]


def test_a_model_is_not_remembered_when_the_repeated_request_fails(model):
    second = openai.APIConnectionError(request=httpx.Request("POST", URL))
    server = model(_Server(_bad_request(), second, _completion()))
    with pytest.raises(openai.APIConnectionError):
        llm.call_chat_completion(_conversation())

    llm.call_chat_completion(_conversation())
    assert server.sent == [CONVERSATION, FOLDED, CONVERSATION]


def test_the_error_of_the_repeated_request_propagates(model, caplog):
    second = _bad_request("max_tokens is too large")
    server = model(_Server(_bad_request(), second))
    with caplog.at_level(logging.ERROR, logger="src.services.llm"), \
            pytest.raises(openai.BadRequestError) as raised:
        llm.call_chat_completion(_conversation())
    assert raised.value is second
    assert len(server.sent) == 2
    assert "API call failed (operation=unspecified)" in caplog.text


def test_a_repeated_request_that_is_refused_again_is_not_repeated_again(model):
    always = _bad_request()
    server = model(_Server(always))
    with pytest.raises(openai.BadRequestError) as raised:
        llm.call_chat_completion(_conversation())
    assert raised.value is always
    assert server.sent == [CONVERSATION, FOLDED]


def test_another_400_is_not_repeated(model):
    error = _bad_request("This model's maximum context length is 32768 tokens.")
    server = model(_Server(error))
    with pytest.raises(openai.BadRequestError) as raised:
        llm.call_chat_completion(_conversation())
    assert raised.value is error
    assert server.sent == [CONVERSATION]


def test_the_refusal_is_not_repeated_when_no_later_system_message_was_sent(model):
    server = model(_Server(_bad_request()))
    messages = [S("rules"), U("q")]
    with pytest.raises(openai.BadRequestError):
        llm.call_chat_completion(messages)
    assert server.sent == [[S("rules"), U("q")]]

    # Nor is the model remembered.
    lenient = model(_Server())
    llm.call_chat_completion(_conversation())
    assert lenient.sent == [CONVERSATION]


def _status_error(cls, status):
    response = httpx.Response(status, request=httpx.Request("POST", URL + "/chat/completions"))
    return cls(REFUSAL, response=response, body=None)


@pytest.mark.parametrize("error", [
    _status_error(openai.UnprocessableEntityError, 422),
    _status_error(openai.InternalServerError, 500),
    openai.APITimeoutError(request=httpx.Request("POST", URL)),
    RuntimeError(REFUSAL),
], ids=["422", "500", "timeout", "other"])
def test_other_errors_are_not_repeated(model, error):
    server = model(_Server(error))
    with pytest.raises(type(error)) as raised:
        llm.call_chat_completion(_conversation())
    assert raised.value is error
    assert server.sent == [CONVERSATION]


def test_a_streaming_request_is_repeated_in_the_same_way(model):
    server = model(_StrictTemplate())
    stream = llm.call_chat_completion(_conversation(), stream=True)

    assert list(stream) == []
    assert server.sent == [CONVERSATION, FOLDED]
    assert [k["stream"] for k in server.kwargs] == [True, True]
    assert server.kwargs[0].get("stream_options") == server.kwargs[1].get("stream_options")


def test_one_line_is_logged_when_a_model_is_remembered(model, caplog):
    model(_StrictTemplate())
    messages = [S("rules"), U("q1"), A("a1"), S("SECRET-NOTE"), U("SECRET-QUESTION")]
    with caplog.at_level(logging.INFO, logger="src.services.llm"):
        llm.call_chat_completion(copy.deepcopy(messages))
        llm.call_chat_completion(copy.deepcopy(messages))

    lines = [r for r in caplog.records if "user notes" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].levelno == logging.INFO
    assert "qwen3.5" in lines[0].getMessage()
    assert "SECRET" not in caplog.text


# ---------------------------------------------------------------- the setting


def test_with_the_setting_on_the_first_request_is_folded(model, monkeypatch):
    monkeypatch.setenv("FOLD_SYSTEM_MESSAGES", "true")
    server = model(_StrictTemplate())
    messages = _conversation()

    llm.call_chat_completion(messages)
    llm.call_llm_completion(messages)
    llm.call_translation_completion(messages)

    assert server.sent == [FOLDED, FOLDED, FOLDED]
    assert messages == CONVERSATION


def test_the_setting_applies_to_every_model(model, monkeypatch):
    monkeypatch.setenv("FOLD_SYSTEM_MESSAGES", "true")
    server = model(_Server())
    monkeypatch.setattr(llm, "TEXT_MODEL_NAME", "llama-4")
    llm.call_chat_completion(_conversation())
    assert server.sent == [FOLDED]


@pytest.mark.parametrize("value", [None, "false"])
def test_with_the_setting_off_the_messages_are_sent_as_passed_in(model, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("FOLD_SYSTEM_MESSAGES", value)
    server = model(_Server())
    messages = _conversation()

    llm.call_chat_completion(messages)

    assert server.kwargs[0]["messages"] is messages
    assert server.sent == [CONVERSATION]
    assert messages == CONVERSATION


def test_with_the_setting_on_messages_with_nothing_to_fold_are_sent_as_passed_in(model, monkeypatch):
    monkeypatch.setenv("FOLD_SYSTEM_MESSAGES", "true")
    server = model(_Server())
    messages = [S("rules"), U("q")]
    llm.call_chat_completion(messages)
    assert server.kwargs[0]["messages"] is messages


# ---------------------------------------------------------------- budget and usage


def test_the_budget_is_checked_once_and_usage_is_recorded_once(model, monkeypatch):
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost=None)
    server = model(_Server(_bad_request(), _completion(usage=usage)))
    enforce = MagicMock()
    monkeypatch.setattr(llm.budget, "enforce_budget", enforce)
    tracker = MagicMock()

    with patch("src.services.token_tracking.token_tracker", tracker):
        llm.call_chat_completion(_conversation(), user_id=7, operation_type="chat")

    assert len(server.sent) == 2
    enforce.assert_called_once_with(7, llm.budget.TOKENS)
    tracker.record_usage.assert_called_once()
    recorded = tracker.record_usage.call_args.kwargs
    assert (recorded["user_id"], recorded["operation_type"], recorded["total_tokens"]) == (7, "chat", 15)
    assert recorded["model_name"] == "qwen3.5"


def test_a_refused_budget_sends_no_request(model, monkeypatch):
    server = model(_StrictTemplate())

    def refuse(user_id, kind):
        raise llm.TokenBudgetExceeded("used up")
    monkeypatch.setattr(llm.budget, "enforce_budget", refuse)

    with pytest.raises(llm.TokenBudgetExceeded):
        llm.call_chat_completion(_conversation(), user_id=7, operation_type="chat")
    assert server.sent == []
