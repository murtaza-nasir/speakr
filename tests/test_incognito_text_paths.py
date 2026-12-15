"""The transcript, title and summary an incognito request answers with
(src/tasks/processing.py: transcribe_incognito, _generate_incognito_title,
generate_incognito_summary).

Covered here, with the transcription connector and the language model
replaced at their calls: the instructions a summary is asked with (the
user's prompt, else the administrator's, else the shipped one), the output
language, the transcript length limit, the answers without a language model,
for an empty reply, a failed call and a spent token budget, the title and
its fallback, a diarized answer returned as timed segments, an answer
without speech, and the usage counted for the user.

Other files cover the settings chain (test_incognito_settings.py), the
temporary files (test_incognito_temp_files.py, test_incognito_temp_dir.py),
the log content and the budget refusals through the routes
(test_incognito_log_privacy.py, test_budget_paths.py).

SHARED-DB: the user, the usage rows and the two settings are removed or put
back afterwards.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.config.prompts import DEFAULT_SUMMARY_PROMPT
from src.models import SystemSetting, User
from src.models.transcription_usage import TranscriptionUsage
from src.services.llm import TokenBudgetExceeded
from src.services.transcription.base import TranscriptionResponse, TranscriptionSegment

from tests.support import make_user

SETTINGS = ("admin_default_summary_prompt", "transcript_length_limit")
TRANSCRIPT = "Ana: the launch moves to the third quarter. Ben: agreed, I will tell the team."


@pytest.fixture
def world():
    """A user, a way to store the two settings, and a language model that
    records what it is asked and answers as told."""
    with app.app_context():
        saved = {k: (r.value, r.setting_type) for k in SETTINGS
                 for r in [SystemSetting.query.filter_by(key=k).first()] if r}
        for key in SETTINGS:
            SystemSetting.query.filter_by(key=key).delete()
        db.session.commit()
        users = []

        def user(**fields):
            u = make_user("inctx", **fields)
            users.append(u.id)
            return u

        yield SimpleNamespace(user=user, setting=SystemSetting.set_setting)

        db.session.rollback()
        for key in SETTINGS:
            SystemSetting.query.filter_by(key=key).delete()
            db.session.commit()
            if key in saved:
                SystemSetting.set_setting(key, saved[key][0], setting_type=saved[key][1])
        if users:
            TranscriptionUsage.query.filter(TranscriptionUsage.user_id.in_(users)).delete(synchronize_session=False)
            User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
            db.session.commit()


class Model:
    """The language model: records each call and answers with ``reply``
    (a text, None for an empty reply, or an exception to raise)."""

    def __init__(self, reply="## Summary\nThe launch moves.", configured=True):
        self.reply, self.configured, self.calls = reply, configured, []

    def __call__(self, messages, **options):
        self.calls.append(dict(system=messages[0]["content"], user=messages[1]["content"], **options))
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.reply, reasoning=None))])

    def __enter__(self):
        self._patches = [patch.object(proc, "call_llm_completion", side_effect=self),
                         patch.object(proc.llm_config, "is_configured", return_value=self.configured)]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()


# --------------------------------------------------------------------------- #
# Summary
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("user_prompt,admin_prompt,expected", [
    ("List the decisions only.", "Write three bullets.", "List the decisions only."),
    (None, "Write three bullets.", "Write three bullets."),
    (None, None, DEFAULT_SUMMARY_PROMPT),
])
def test_the_summary_is_asked_with_the_users_prompt_else_the_administrators_else_the_shipped_one(
        world, user_prompt, admin_prompt, expected):
    if admin_prompt:
        world.setting("admin_default_summary_prompt", admin_prompt)
    user = world.user(summary_prompt=user_prompt)

    with Model() as model:
        summary = proc.generate_incognito_summary(TRANSCRIPT, user=user)

    [call] = model.calls
    assert summary == "## Summary\nThe launch moves."
    assert f"Summarization Instructions:\n{expected}\n" in call["user"]
    for other in {"List the decisions only.", "Write three bullets.", DEFAULT_SUMMARY_PROMPT} - {expected}:
        assert other not in call["user"]
    assert TRANSCRIPT in call["user"]
    assert (call["user_id"], call["operation_type"]) == (user.id, "summarization")


@pytest.mark.parametrize("language,told", [("German", True), (None, False)])
def test_the_summary_is_asked_in_the_users_output_language_when_one_is_set(world, language, told):
    with Model() as model:
        proc.generate_incognito_summary(TRANSCRIPT, user=world.user(output_language=language))
    [call] = model.calls
    assert ("You MUST provide the summary in German." in call["user"]) == told
    assert ("You MUST generate the entire summary in German." in call["system"]) == told
    assert ("MUST" in call["system"]) == told


@pytest.mark.parametrize("limit,sent", [(20, TRANSCRIPT[:20]), (-1, TRANSCRIPT), (None, TRANSCRIPT)])
def test_the_summary_reads_the_transcript_up_to_the_length_limit(world, limit, sent):
    if limit is not None:
        world.setting("transcript_length_limit", limit, setting_type="integer")
    with Model() as model:
        proc.generate_incognito_summary(TRANSCRIPT, user=world.user())
    assert f'Transcription:\n"""\n{sent}\n"""' in model.calls[0]["user"]


@pytest.mark.parametrize("model,asked", [
    (Model(configured=False), 0),
    (Model(reply=None), 1),
    (Model(reply=""), 1),
    (Model(reply=RuntimeError("upstream 502")), 1),
])
def test_there_is_no_summary_without_a_language_model_or_a_usable_reply(world, model, asked):
    with model:
        assert proc.generate_incognito_summary(TRANSCRIPT, user=world.user()) is None
    assert len(model.calls) == asked


def test_a_spent_token_budget_is_reported_to_the_caller_of_the_summary(world):
    with Model(reply=TokenBudgetExceeded("Monthly token budget used up")), \
            pytest.raises(TokenBudgetExceeded, match="Monthly token budget used up"):
        proc.generate_incognito_summary(TRANSCRIPT, user=world.user())


# --------------------------------------------------------------------------- #
# Title
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("model,title,asked", [
    (Model(reply="  Launch moved to Q3 \n"), "Launch moved to Q3", 1),
    (Model(configured=False), "Incognito Recording", 0),
    (Model(reply=None), "Incognito Recording", 1),
    (Model(reply="   "), "Incognito Recording", 1),
    (Model(reply=RuntimeError("upstream 502")), "Incognito Recording", 1),
])
def test_the_title_is_the_reply_of_the_model_else_the_fixed_one(world, model, title, asked):
    user = world.user()
    with model:
        assert proc._generate_incognito_title(TRANSCRIPT, user) == title
    assert len(model.calls) == asked
    if asked:
        assert (model.calls[0]["user_id"], model.calls[0]["operation_type"]) == (user.id, "title_generation")
        assert TRANSCRIPT in model.calls[0]["user"]


# --------------------------------------------------------------------------- #
# Transcript
# --------------------------------------------------------------------------- #

def _transcribe(user, response, tmp_path, model):
    audio = tmp_path / "private-session.mp3"
    audio.write_bytes(b"\x00" * 2048)
    connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                          supports_diarization=True, default_diarize=True)
    connector.specifications = MagicMock(max_duration_seconds=1800, handles_chunking_internally=False,
                                         recommended_chunk_seconds=600, unsupported_codecs=[])
    connector.transcribe.return_value = response
    registry = MagicMock()
    registry.get_active_connector.return_value = connector
    with patch("src.services.transcription.registry.get_registry", return_value=registry), \
            patch("src.services.asr_config.default_profile_id", return_value=None), \
            patch.object(proc, "convert_if_needed", return_value=MagicMock(was_converted=False, output_path=str(audio),
                                                                           mime_type="audio/mpeg")), \
            patch.object(proc, "chunking_service") as chunking, model:
        chunking.needs_chunking.return_value = False
        chunking.get_audio_duration.return_value = 95.4
        result = proc.transcribe_incognito(str(audio), "private-session.mp3", user=user)
    db.session.rollback()
    db.session.expire_all()
    usage = [(u.connector_type, u.model_name, u.audio_duration_seconds, u.request_count)
             for u in TranscriptionUsage.query.filter_by(user_id=user.id)]
    return result, usage, connector.transcribe.call_args.args[0]


def test_a_diarized_incognito_answer_is_returned_as_timed_segments_with_a_title_and_counted(world, tmp_path):
    response = TranscriptionResponse(
        text="[SPEAKER_00]: The launch moves.\n[SPEAKER_01]: Agreed.",
        segments=[TranscriptionSegment("The launch moves.", "SPEAKER_00", 0.0, 2.0),
                  TranscriptionSegment("Agreed.", "SPEAKER_01", 2.0, 3.0)],
        speakers=["SPEAKER_00", "SPEAKER_01"], provider="test-connector", model="test-model")

    result, usage, request = _transcribe(world.user(), response, tmp_path, Model(reply="Launch moved"))

    assert [(s["speaker"], s["sentence"], s["start_time"], s["end_time"]) for s in json.loads(result["transcription"])] == [
        ("SPEAKER_00", "The launch moves.", 0.0, 2.0), ("SPEAKER_01", "Agreed.", 2.0, 3.0)]
    assert (result["title"], result["error"], result["audio_duration_seconds"]) == ("Launch moved", None, 95)
    assert usage == [("test-connector", "test-model", 95, 1)]
    assert request.diarize is True


@pytest.mark.parametrize("text", ["", "   \n"])
def test_an_incognito_answer_without_speech_is_an_error_and_is_not_counted(world, tmp_path, text):
    response = TranscriptionResponse(text=text, provider="test-connector", model="test-model")
    model = Model(reply="A title nobody asked for")

    result, usage, _ = _transcribe(world.user(), response, tmp_path, model)

    assert (result["transcription"], result["error"]) == (None, proc.EMPTY_TRANSCRIPT_MESSAGE)
    assert result["title"] == "Incognito Recording"
    assert usage == []
    assert model.calls == []
