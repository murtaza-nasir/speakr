"""
Background task functions for audio processing, transcription, and summarization.

These functions handle asynchronous processing tasks:
- Audio transcription (Whisper API and custom ASR endpoints)
- Title and summary generation
- Event extraction from transcripts
- Audio/video format conversion
"""

import os
import re
import json
import logging
import math
import time
import tempfile
from datetime import datetime
from flask import current_app

from src.services.llm_settings import get_temperature
from src.database import db
from src.models import Recording, Tag, Event, SystemSetting, RecordingTag, User
from src.models.recording_status import TRANSCRIPT_STORED_STATUSES, TRANSCRIPTION_ENDED_STATUSES
from src.services.llm import call_llm_completion, format_api_error_message, TokenBudgetExceeded
from src.services import budget, llm_config
from src.utils import safe_json_loads
from src.utils.ffprobe import get_codec_info, is_video_file, FFProbeError, has_audio_stream, probe_rejected_input, probe_stat_matches
from src.utils.ffmpeg_utils import convert_to_mp3, extract_audio_from_video as ffmpeg_extract_audio, FFmpegError, FFmpegNotFoundError, FFmpegTimeoutError, AUDIO_DECODE_FAILED_MESSAGE
from src.utils.audio_conversion import convert_if_needed
from src.utils.error_formatting import sanitize_error_message
from src.services.recording_outcome import mark_completed, mark_failed
from src.utils.error_text import log_failure, user_error_text
from src.utils.transcript_render import resolve_timestamp_template_format
from src.services.titling import user_title_instructions
from src.utils.incognito_logging import incognito_log, describe_error, short_code
from src.utils.mime import guess_media_type
from src.config import settings_spec
from src.config.app_config import AUDIO_COMPRESS_UPLOADS, AUDIO_CODEC, AUDIO_BITRATE
from src.audio_chunking import ChunkProcessingError
from src.transcription_prompts import (
    _SHARED_LLM_SYSTEM_MSG as _SHARED_LLM_SYSTEM_MSG,
    _shared_user_prefix as _shared_user_prefix,
    build_incognito_summary_prompt,
    build_summary_prompt,
    build_title_prompt,
    build_user_content,
    clean_llm_response,
    format_transcription_for_llm,
)
from src.config.app_config import (
    chunking_service,
)
from src.file_exporter import export_recording, ENABLE_AUTO_EXPORT
from src.services.transcription_tracking import transcription_tracker
from src.utils.log_filters import loggable_error, loggable_locator, loggable_path
from src.services import job_control

# Configuration for internal sharing

# Video retention - when enabled, video files keep their video stream for playback

# Prefix-cache-friendly prompts (opt-in, default off).
#
# Title generation and summary generation run over the SAME transcript
# back-to-back. By default they use different system messages and different
# text before the transcript, so an OpenAI-compatible backend with Automatic
# Prefix Caching (vLLM APC, llama.cpp/Ollama KV reuse, SGLang, TGI) cannot reuse
# the (expensive) transcript prefill across the two calls.
#
# When this flag is true we rewrite both prompts so that:
#   - the system message is byte-identical between the two calls, and
#   - the user message starts with a fixed, byte-identical transcript-first
#     block, with all per-task variability (task instructions, language,
#     context, user info) pushed into the SUFFIX after the transcript.
# The backend then prefills the transcript once (on the title call) and reuses
# its KV cache on the summary call, prefilling only the short trailing suffix.
#
# Default off so existing deployments and prompt-quality behaviour are unchanged
# unless explicitly opted in. Scope is the title, summary, translation and
# contextual speaker-identification prompts.
#
# Anthropic models (directly or through OpenRouter) cache only up to an
# explicit cache_control breakpoint (#488). With TEXT_MODEL_CACHE_BREAKPOINTS
# on, the shared prefix is sent as its own text part carrying the breakpoint;
# the text is unchanged, so automatic prefix caching elsewhere still applies.
# Only used together with PREFIX_CACHE_OPTIMIZED_PROMPTS.
#
# Both are hot settings (see _SYSTEM_SETTING_MAP below) and are read through
# the module attribute, so a saved value applies to the next prompt.


def prefix_cache_flags():
    """The prefix-cache pair, read at call time.

    Callers that lay out prompts (and tests that patch the module attributes)
    must see the current values, so the flags are read when a prompt is built,
    not captured at import. Every prompt-building site reads them here.
    """
    return (bool(_self.PREFIX_CACHE_OPTIMIZED_PROMPTS),
            bool(_self.TEXT_MODEL_CACHE_BREAKPOINTS))


# Longest notes text given to the summarizer (#440)
SUMMARY_NOTES_LIMIT = 8000


def resolve_hotwords(hotwords, admin_default):
    """Hotwords to use: an explicit value wins; otherwise the admin default
    (or the original falsy value when there is no default)."""
    if hotwords:
        return hotwords
    return admin_default or hotwords


def apply_team_tag_auto_shares(recording_id):
    """
    Apply auto-shares for all group tags on a recording after processing completes.

    This function should be called after a recording status changes to COMPLETED.
    It creates InternalShare records for team members based on group tag settings.

    Args:
        recording_id: ID of the recording to apply auto-shares for
    """
    if not _self.ENABLE_INTERNAL_SHARING:
        return

    recording = db.session.get(Recording, recording_id)
    if not recording:
        return

    # Get all group tags on this recording with auto-share enabled
    group_tags = db.session.query(Tag).join(
        RecordingTag, RecordingTag.tag_id == Tag.id
    ).filter(
        RecordingTag.recording_id == recording_id,
        Tag.group_id.isnot(None),
        db.or_(Tag.auto_share_on_apply == True, Tag.share_with_group_lead == True)
    ).all()

    if not group_tags:
        return

    from src.services.tag_sharing import apply_tag_shares
    shares_created = 0
    for tag in group_tags:
        shares_created += apply_tag_shares(recording, tag, require_completed=False,
                                           sharing_enabled=_self.ENABLE_INTERNAL_SHARING)

    if shares_created > 0:
        db.session.commit()
        current_app.logger.info(f"Created {shares_created} auto-shares for recording {recording_id} after processing completed")


# format_transcription_for_llm and clean_llm_response live in
# src.transcription_prompts and are imported above.


# Configuration from environment
# Note: Legacy ASR paths (USE_ASR_ENDPOINT, transcribe_audio_asr, etc.) were removed.
# All transcription now uses the connector architecture via transcribe_with_connector().
ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()

# chunking_service, ENABLE_CHUNKING, transcription_api_key, and transcription_base_url
# are imported from src.config.app_config

# Note: OpenAI clients are created inside each transcription function as needed,
# not at module level (matching original pre-refactor behavior)


EMPTY_TRANSCRIPT_MESSAGE = (
    "The transcription service returned no text. The recording may contain no "
    "speech, or the service failed without reporting an error."
)


def _fail_without_retry(recording, message):
    """Mark a recording FAILED for a cause a retry cannot change, and return the message.

    The transcription returns this message instead of raising, so the job
    queue completes the job without a retry and sends the failure notices
    once (#406, over-budget recordings).
    """
    mark_failed(recording, message)
    from src.services.reprocessing import clear_deferred_follow_up_summary
    clear_deferred_follow_up_summary(recording)
    db.session.commit()
    return recording.error_message


def _has_transcript_content(transcription):
    """True when a stored transcript holds at least some text (#406).

    Accepts the plain-text form and the JSON segment list the diarized form
    is stored as.
    """
    if not transcription:
        return False
    if not isinstance(transcription, str):
        return True
    text = transcription.strip()
    if not text:
        return False
    if text.startswith('['):
        try:
            segments = json.loads(text)
        except ValueError:
            return True
        if isinstance(segments, list):
            return any(
                isinstance(seg, dict) and str(seg.get('sentence') or seg.get('text') or '').strip()
                for seg in segments
            )
    return True


class RecordingDeletedDuringJob(Exception):
    """The recording was deleted while its job ran (#531)."""


def _recording_deleted(recording_id, created_at=None):
    """True when the recording's row is gone, checked without flushing the
    session's pending changes to it (#531).

    With ``created_at`` (read when the job loaded the row) it is also true
    when the id now belongs to a later recording: SQLite gives a new upload
    the id of a deleted row that held the highest id (#597), and a stale job
    must not write onto that upload.
    """
    with db.session.no_autoflush:
        row = db.session.query(Recording.created_at).filter_by(id=recording_id).first()
    if row is None:
        return True
    return created_at is not None and row[0] != created_at


class EmptySummaryReply(Exception):
    """The summary model answered with no text.

    A reasoning model that spends max_tokens on its reasoning returns empty
    content. The message (English, for the job and the log) carries the
    finish reason and token usage; ``user_message`` is the owner-language
    text stored as the summary.
    """

    def __init__(self, message, user_message):
        super().__init__(message)
        self.user_message = user_message


def _completion_outcome(completion):
    """finish_reason and token usage of a chat completion, for logs and errors."""
    try:
        choice = completion.choices[0]
    except (AttributeError, IndexError, TypeError):
        choice = None
    finish_reason = getattr(choice, 'finish_reason', None)
    parts = [f"finish_reason={finish_reason if isinstance(finish_reason, str) else 'unknown'}"]
    usage = getattr(completion, 'usage', None)
    completion_tokens = getattr(usage, 'completion_tokens', None)
    if isinstance(completion_tokens, int):
        parts.append(f"completion_tokens={completion_tokens}")
    reasoning_tokens = getattr(getattr(usage, 'completion_tokens_details', None), 'reasoning_tokens', None)
    if isinstance(reasoning_tokens, int):
        parts.append(f"reasoning_tokens={reasoning_tokens}")
    return (finish_reason if isinstance(finish_reason, str) else None), ", ".join(parts)


def _empty_summary_reply(finish_reason, outcome, language, truncated=False):
    from src.utils.localization import translate
    if truncated:
        # Text came back, but it stops at max_tokens: an incomplete summary
        # is not stored as a finished one.
        message = (f"The summary was cut off at the language model's output limit ({outcome}). "
                   f"Raise SUMMARY_MAX_TOKENS or limit reasoning with TEXT_MODEL_EXTRA_BODY.")
        user_text = translate('server.summaryError.truncatedReply', language)
    elif finish_reason == 'length':
        message = (f"The language model used its whole output budget without writing a summary ({outcome}). "
                   f"Raise SUMMARY_MAX_TOKENS or limit reasoning with TEXT_MODEL_EXTRA_BODY.")
        user_text = translate('server.summaryError.emptyReplyLength', language)
    else:
        message = f"The language model returned no summary text ({outcome})."
        user_text = translate('server.summaryError.emptyReply', language)
    return EmptySummaryReply(message, f"{user_text} ({outcome})")


def _stop_if_recording_replaced(recording_id, created_at):
    """Raise RecordingDeletedDuringJob when the job's row is gone or reused (#597)."""
    if _recording_deleted(recording_id, created_at):
        raise RecordingDeletedDuringJob(recording_id)


def _check_recording_before_commit(recording_id, created_at):
    """Flush a job's pending writes, then confirm that its row is still its own.

    The check runs in the transaction that commits the writes, after the
    flush: the flush holds SQLite's write lock, and on PostgreSQL the lock on
    the recording row (an UPDATE) or on its key (an INSERT that refers to
    it). The row can then not be deleted, nor its id given to a new upload,
    before the commit (#746, #747, #748). A check before the flush leaves
    that gap open. When the row is gone or reused, the writes are rolled back
    and RecordingDeletedDuringJob is raised.

    Every result a job stores passes here, so the access of the user who
    started the job is asked again too (job_control.check_access): JobCanceled
    is raised, with the writes rolled back, when it has ended.
    """
    from sqlalchemy.orm.exc import StaleDataError
    try:
        db.session.flush()
    except StaleDataError:
        # The UPDATE matched no row: the recording was deleted.
        db.session.rollback()
        raise RecordingDeletedDuringJob(recording_id) from None
    if _recording_deleted(recording_id, created_at):
        db.session.rollback()
        raise RecordingDeletedDuringJob(recording_id)
    try:
        job_control.current().check_access()
    except job_control.JobCanceled:
        db.session.rollback()
        raise


def _end_transaction_before_external_call(*instances):
    """End the open database transaction before a long outside call (#405).

    Commits pending work, reloads the given instances, then ends that short
    read transaction as well, so no connection sits idle in a transaction
    while a transcription or LLM call runs. PostgreSQL's
    idle_in_transaction_session_timeout would otherwise drop the worker's
    connection during a long job. The instances keep their loaded values, and
    anything changed on them afterwards is written by the next commit.
    """
    session = db.session()
    session.commit()
    for instance in instances:
        if instance is not None:
            session.refresh(instance)
    previous = session.expire_on_commit
    session.expire_on_commit = False
    try:
        session.commit()
    finally:
        session.expire_on_commit = previous


def _connector_specs_log(specs):
    """The worker's "Connector specs" log line; an unset cap is unlimited (#588)."""
    def _seconds(value):
        return "unlimited" if value is None else f"{value}s"

    return (
        f"Connector specs: max_duration={_seconds(specs.max_duration_seconds)}, "
        f"handles_internally={specs.handles_chunking_internally}, "
        f"recommended_chunk={_seconds(specs.recommended_chunk_seconds)}"
    )


def finish_processing(recording_id, events_transcript=None, events_summary=None, extract_events=True,
                      keep_error=False):
    """The last step of every processing path (#412).

    Extracts events (when the owner has event extraction on), marks the
    recording COMPLETED, then applies team-tag auto-shares, writes the
    auto-export and builds the Inquire chunks. Every exit of the pipeline calls
    this (title only, summary, empty or skipped summary, short transcription),
    so none of them can skip a step. Events no longer depend on a summary: with
    auto-summarization off they are extracted from the transcript. The steps
    after COMPLETED are best-effort: a failure is logged and the recording
    stays COMPLETED. The Inquire chunks are built by the index workers, so the
    worker running this step is free for the next job.

    extract_events=False leaves out the event extraction, an LLM call: a
    canceled job whose transcript is kept finishes without one.

    keep_error=True keeps the recording's error message, which mark_completed
    clears otherwise: the summary that failed after the transcript (#583).
    """
    recording = db.session.get(Recording, recording_id)
    if not recording:
        return
    loaded_created_at = recording.created_at
    from src.utils.error_formatting import is_transcription_error
    owner = recording.owner
    if (extract_events and owner and owner.extract_events and llm_config.is_configured('text') and recording.transcription
            and len(recording.transcription.strip()) >= 10 and not is_transcription_error(recording.transcription)):
        transcript = events_transcript or format_transcription_for_llm(recording.transcription)
        extract_events_from_transcript(recording_id, transcript, events_summary or "")
        _stop_if_recording_replaced(recording_id, loaded_created_at)
        recording = db.session.get(Recording, recording_id)
        if not recording:
            return
    mark_completed(recording, keep_error=keep_error)
    db.session.commit()
    try:
        apply_team_tag_auto_shares(recording_id)
    except Exception as e:
        current_app.logger.error(f"Auto-shares failed for recording {recording_id} (recording stays COMPLETED): {e}")
    if ENABLE_AUTO_EXPORT:
        try:
            export_recording(recording_id)
        except Exception as e:
            current_app.logger.error(f"Auto-export failed for recording {recording_id} (recording stays COMPLETED): {e}")
    if ENABLE_INQUIRE_MODE:
        try:
            queue_inquire_chunks(recording_id)
        except Exception as e:
            current_app.logger.error(f"Could not queue the Inquire chunks for completed recording {recording_id}: {e}")
    # The summary an edit asked for while the recording was processing.
    try:
        from src.services.reprocessing import run_deferred_follow_up_summary
        run_deferred_follow_up_summary(recording_id)
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Could not queue the deferred summary of recording {recording_id}: {e}")


def queue_inquire_chunks(recording_id):
    """Queue a rebuild of a recording's Inquire chunks on the index workers (#541)."""
    from src.services.job_queue import job_queue

    recording = db.session.get(Recording, recording_id)
    if recording:
        job_queue.enqueue(recording.user_id, recording_id, 'index_chunks')


def _auto_summary_decision(recording):
    """(whether a summary follows the transcript, the reason when none does).

    The admin setting and the owner's preference can turn it off, and without
    an LLM client there is no summary step: the title step finishes the
    recording then (it stayed PROCESSING before, #412).
    """
    admin_setting = SystemSetting.get_setting('disable_auto_summarization', False)
    admin_disabled = admin_setting if isinstance(admin_setting, bool) else str(admin_setting).lower() == 'true'
    if admin_disabled:
        return False, "admin setting"
    user = db.session.get(User, recording.user_id) if recording.user_id else None
    if user and user.auto_summarization is False:
        return False, "user preference"
    if not llm_config.is_configured('text'):
        return False, "no LLM client"
    return True, None


def queue_auto_summary(recording_id):
    """Queue the summary that follows a transcript, on the summary workers (D#663).

    The job is marked after_transcription: it ends the processing of the
    recording (COMPLETED, the transcription notices, events, export and
    auto-shares), and its failure leaves the recording COMPLETED with the
    transcript. The queue sets the recording SUMMARIZING. Returns
    SUMMARY_QUEUED, which the transcription job hands to the queue.
    """
    from src.services.job_queue import job_queue, SUMMARY_QUEUED, AUTO_SUMMARY_PARAMS

    recording = db.session.get(Recording, recording_id)
    # No write of this session may be open while the queue's own session
    # writes the job (SQLite has one writer).
    db.session.commit()
    params = dict(AUTO_SUMMARY_PARAMS)
    # The owner of the recording is stored with the job. For the version
    # history, a different person who asked for the transcription is added.
    from src.services.version_history import asked_by
    if asked_by() not in (None, recording.user_id):
        params['asked_by'] = asked_by()
    job_queue.enqueue(recording.user_id, recording_id, 'summarize', params=params)
    return SUMMARY_QUEUED


def _finish_after_post_transcript_failure(recording_id, will_auto_summarize, summary_outcome):
    """Finish a recording whose transcript is stored after a later step failed (#684).

    The summary is queued when one should follow and is not queued yet;
    otherwise the steps after COMPLETED run, without the event extraction
    (an LLM call that may be what failed). A recording that is COMPLETED
    already is left as it is. Never raises: the transcription job completes.
    """
    if summary_outcome is not None:
        return summary_outcome
    try:
        db.session.rollback()
        recording = db.session.get(Recording, recording_id)
        if recording is None or recording.status in TRANSCRIPT_STORED_STATUSES:
            return None
        if will_auto_summarize is None:
            will_auto_summarize = _auto_summary_decision(recording)[0]
        if will_auto_summarize:
            return queue_auto_summary(recording_id)
        finish_processing(recording_id, extract_events=False)
        return None
    except Exception as e:
        log_failure(current_app.logger, logging.ERROR,
                    f"Could not finish recording {recording_id} after a failed step; marking it completed", e)
    try:
        db.session.rollback()
        recording = db.session.get(Recording, recording_id)
        if recording is not None and recording.status not in TRANSCRIPT_STORED_STATUSES:
            mark_completed(recording)
            db.session.commit()
    except Exception as e:
        log_failure(current_app.logger, logging.ERROR,
                    f"Could not mark recording {recording_id} completed after a failed step", e)
        try:
            db.session.rollback()
        except Exception:
            pass
    return None


def transcript_is_stored(recording):
    """True when the recording holds a transcript with text that is not an error message (#721)."""
    from src.utils.error_formatting import is_transcription_error
    transcription = recording.transcription if recording is not None else None
    if not _has_transcript_content(transcription):
        return False
    return not (isinstance(transcription, str) and is_transcription_error(transcription))


def finish_stored_transcript(recording_id):
    """Finish a new upload whose transcript an earlier attempt stored (#721).

    The earlier attempt ended after the transcript was committed, for
    example when the queue could not commit the job as completed. The
    recording is finished from the stored transcript without ASR: a
    recording handed to its summary job (SUMMARIZING) returns SUMMARY_QUEUED
    as the first attempt did, a COMPLETED one is left as it is, and any
    other is finished by _finish_after_post_transcript_failure, which queues
    the summary when one should follow.
    """
    from src.services.job_queue import SUMMARY_QUEUED
    recording = db.session.get(Recording, recording_id)
    if recording is not None and recording.status == 'SUMMARIZING':
        return SUMMARY_QUEUED
    return _finish_after_post_transcript_failure(recording_id, None, None)


def generate_title_task(app_context, recording_id, will_auto_summarize=False):
    """Generates only a title for a recording based on transcription.

    Args:
        app_context: Flask app context
        recording_id: ID of the recording
        will_auto_summarize: If True, don't set status to COMPLETED (summary task will do it)
    """
    with app_context:
        recording = db.session.get(Recording, recording_id)
        if not recording:
            current_app.logger.error(f"Error: Recording {recording_id} not found for title generation.")
            return
        loaded_created_at = recording.created_at

        # Skip title generation if the user provided a non-placeholder title.
        # is_placeholder_title is the shared source of truth (also used by the
        # upload + share-target routes) so every entry point's title is
        # recognised here and gets an AI title unless the user chose one.
        from src.utils.titles import title_is_user_chosen
        if title_is_user_chosen(recording):
            current_app.logger.info(f"Recording {recording_id} has user-provided title, skipping AI title generation")
            current_app.logger.debug(f"User-provided title of recording {recording_id}: '{recording.title}'")
            db.session.commit()
            if not will_auto_summarize:
                finish_processing(recording_id)
            return

        # The title step (naming template, AI title, fallbacks) is shared with the
        # regenerate-title endpoint so both produce the same title (#412).
        from src.services.titling import compute_title
        job_control.current().check_cancel()  # before the LLM call
        final_title = compute_title(recording)
        job_control.current().check_cancel()  # the title is dropped
        # The AI title is an LLM call: the recording may be gone, or its id
        # given to a new upload, by the time it returns (#597).
        _stop_if_recording_replaced(recording_id, loaded_created_at)

        if final_title:
            recording.title = final_title
            recording.title_source = 'auto'
            current_app.logger.info(f"Title set for recording {recording_id} ({len(final_title)} characters)")
            current_app.logger.debug(f"Title of recording {recording_id}: {final_title}")
        else:
            current_app.logger.warning(f"Could not generate title for recording {recording_id}")

        _check_recording_before_commit(recording_id, loaded_created_at)
        db.session.commit()
        # Without a summary to follow, the title is the last step: finish here.
        # Otherwise the summary task finishes the recording.
        if not will_auto_summarize:
            finish_processing(recording_id)
            current_app.logger.info(f"Title generation complete, recording {recording_id} finished")
        else:
            current_app.logger.info(f"Title generation complete, leaving status unchanged (auto-summarization will follow) for recording {recording_id}")


def resolve_summary_instructions(recording, viewer=None):
    """Instructions for a recording's summary, and which level supplied them.

    tag > folder > user > admin default > shipped default (#412 audit S5).
    Every tag the viewer can see that carries a prompt contributes, in the order
    the tags were added. The viewer defaults to the owner, whose view is used
    for every processing step, so an automatic summary does not depend on which
    editor asked for it (S3, S4).

    Another viewer gets their own prompt (#584): the tags they can see, then
    their own default. The folder prompt is the owner's, so it applies only
    when the viewer is the owner.

    Returns (instructions, source); source is 'tag', 'folder', 'user', 'admin'
    or 'default'.
    """
    instructions, source, _supplier = resolve_summary_prompt_detail(recording, viewer)
    return instructions, source


def resolve_summary_prompt_detail(recording, viewer=None):
    """resolve_summary_instructions with what supplied the prompt (#584).

    Returns (instructions, source, supplier): the list of tags whose prompts
    were joined for 'tag', the folder for 'folder', the user for 'user', and
    None for 'admin' and 'default'.
    """
    owner = recording.owner
    viewer = viewer or owner
    owner_view = viewer is None or (owner is not None and viewer.id == owner.id)
    if viewer:
        tags = [
            tag for tag in (recording.get_visible_tags(viewer) or [])
            if tag.custom_prompt and tag.custom_prompt.strip()
        ]
        if tags:
            return "\n\n".join(tag.custom_prompt.strip() for tag in tags), 'tag', tags
    from src.services.folder_assign import effective_folder
    folder = effective_folder(recording)
    if owner_view and folder and folder.custom_prompt and folder.custom_prompt.strip():
        return folder.custom_prompt.strip(), 'folder', folder
    if viewer and viewer.summary_prompt and viewer.summary_prompt.strip():
        return viewer.summary_prompt, 'user', viewer
    admin_default = SystemSetting.get_setting('admin_default_summary_prompt', None)
    if admin_default:
        return admin_default, 'admin', None
    from src.config.prompts import DEFAULT_SUMMARY_PROMPT
    return DEFAULT_SUMMARY_PROMPT, 'default', None


def resolve_title_instructions(recording, viewer=None):
    """Instructions for a recording's AI title, and which level supplied them.

    Same precedence as the summary prompt (#400): tag > folder > user > admin
    default > shipped default. Every tag visible to the viewer that carries a
    title prompt contributes, in the order the tags were added, joined the way
    tag summary prompts are. The viewer defaults to the owner, who is the user
    titles are generated for.

    Returns (instructions, source); source is 'tag', 'folder', 'user',
    'admin' or 'default'.
    """
    viewer = viewer or recording.owner
    if viewer:
        tag_prompts = [
            tag.title_prompt.strip()
            for tag in (recording.get_visible_tags(viewer) or [])
            if tag.title_prompt and tag.title_prompt.strip()
        ]
        if tag_prompts:
            return "\n\n".join(tag_prompts), 'tag'

    from src.services.folder_assign import effective_folder
    folder = effective_folder(recording)
    if folder and folder.title_prompt and folder.title_prompt.strip():
        return folder.title_prompt.strip(), 'folder'

    return user_title_instructions(recording.owner)


def _generate_ai_title(recording):
    """Generate an AI title for a recording using LLM.

    Args:
        recording: Recording model instance

    Returns:
        Generated title string, or None if generation fails
    """
    # Get configurable transcript length limit and format transcription for LLM.
    # Format first, then truncate — slicing the raw JSON can cut a unicode escape
    # mid-sequence, which makes json.loads() fail and leaves the literal `\uXXXX`
    # escapes in the prompt (issue #260).
    transcript_limit = SystemSetting.get_setting('transcript_length_limit', 30000)
    # The title normally uses the plain transcript (it has no use for timestamps).
    # BUT when prefix-cache prompts are on, the title and summary calls must share
    # a byte-identical transcript for the KV cache to be reusable — and the summary
    # may include timestamps (#304). So mirror the owner's summary-timestamp setting
    # here too; otherwise the title prefills a plain transcript and the summary's
    # timestamped transcript can't reuse it, defeating the optimization.
    _t_owner = recording.owner
    prefix_cache_optimized, cache_breakpoints = prefix_cache_flags()
    if prefix_cache_optimized and _t_owner and _t_owner.summary_include_timestamps:
        formatted_transcription = format_transcription_for_llm(
            recording.transcription,
            include_timestamps=True,
            template_format=resolve_timestamp_template_format(_t_owner, _t_owner.summary_timestamp_template_id),
        )
    else:
        formatted_transcription = format_transcription_for_llm(recording.transcription)
    if transcript_limit == -1:
        transcript_text = formatted_transcription
    else:
        transcript_text = formatted_transcription[:transcript_limit]

    # Get user language preference
    user_output_language = None
    if recording.owner:
        user_output_language = recording.owner.output_language

    title_instructions, title_source = resolve_title_instructions(recording)
    current_app.logger.info(f"Using {title_source} title instructions for recording {recording.id}")

    system_message_content, prompt_text = build_title_prompt(
        transcript_text,
        title_instructions,
        user_output_language,
        prefix_cache_optimized,
    )

    try:
        llm_temperature = get_temperature('title')  # read before the transaction ends
        _end_transaction_before_external_call(recording)
        completion = call_llm_completion(
            messages=[
                {"role": "system", "content": system_message_content},
                {"role": "user", "content": build_user_content(
                    prompt_text, transcript_text,
                    prefix_cache_optimized, cache_breakpoints)},
            ],
            temperature=llm_temperature,
            # TITLE_MAX_TOKENS lets reasoning-model users (e.g. Kimi K2) raise
            # the budget so the model has room for hidden thinking tokens
            # before producing the title itself.
            max_tokens=int(os.environ.get("TITLE_MAX_TOKENS", "5000")),
            user_id=recording.user_id,
            operation_type='title_generation'
        )

        raw_response = completion.choices[0].message.content
        reasoning = getattr(completion.choices[0].message, 'reasoning', None)

        # Use reasoning content if main content is empty (fallback for reasoning models)
        if not raw_response and reasoning:
            current_app.logger.info(f"Title generation for recording {recording.id}: Using reasoning field as fallback")
            # Try to extract a title from the reasoning field
            lines = reasoning.strip().split('\n')
            # Look for the last line that might be the title
            for line in reversed(lines):
                line = line.strip()
                if line and not line.startswith('I') and len(line.split()) <= 20:
                    raw_response = line
                    break

        title = clean_llm_response(raw_response) if raw_response else None

        if title:
            current_app.logger.info(f"AI title generated for recording {recording.id} ({len(title)} characters)")
            current_app.logger.debug(f"AI title for recording {recording.id}: {title}")
        else:
            current_app.logger.warning(f"Empty AI title generated for recording {recording.id}")

        return title

    except TokenBudgetExceeded:
        # Budget-exceeded is actionable by the user, so let it propagate: the
        # interactive regenerate-title endpoint surfaces the real reason
        # instead of a generic "Failed to generate a title". Background callers
        # catch it and skip titling gracefully (see generate_title_task).
        raise
    except Exception as e:
        # The provider's error text can quote the transcript: metadata at
        # ERROR, the text and the traceback at DEBUG.
        log_failure(current_app.logger, logging.ERROR,
                    f"Error generating AI title for recording {recording.id}", e, traceback=True)
        return None


def generate_summary_only_task(app_context, recording_id, custom_prompt_override=None, custom_prompt_append=False,
                               user_id=None, prompt_used=None, after_transcription=False):
    """Generates only a summary for a recording (no title, no JSON response).

    Args:
        app_context: Flask app context
        recording_id: ID of the recording
        custom_prompt_override: Optional user-supplied summarization instructions.
            By default this REPLACES the resolved default prompt (tag/folder/user/admin).
            When ``custom_prompt_append`` is True, it is appended to the resolved
            default as additional context instead.
        custom_prompt_append: When True, append ``custom_prompt_override`` to the
            resolved default prompt rather than replacing it.
        user_id: The user who asked for the summary (defaults to the recording owner)
        prompt_used: {'prompt', 'source', 'name'} to store as the prompt of this
            summary (reprocessing.summary_prompt_used). Without it the prompt
            that runs is stored, before the appended text and the variables.
        after_transcription: the summary that follows a transcript (D#663).
            A failure leaves the recording SUMMARIZING for the job queue,
            which retries it or finishes the recording COMPLETED.
    """
    with app_context:
        recording = db.session.get(Recording, recording_id)
        if not recording:
            current_app.logger.error(f"Error: Recording {recording_id} not found for summary generation.")
            return
        loaded_created_at = recording.created_at

        if not llm_config.is_configured('text'):
            current_app.logger.warning(f"Skipping summary generation for {recording_id}: OpenRouter client not configured.")
            recording.summary = "[Summary skipped: OpenRouter client not configured]"
            recording.clear_summary_prompt_used()
            db.session.commit()
            # enqueue set SUMMARIZING; like the other exits, finish_processing
            # sets COMPLETED and runs the steps that follow it (#412).
            finish_processing(recording_id)
            from src.services.webhook_dispatch import emit_summary_result
            emit_summary_result(db.session.get(Recording, recording_id), ok=False, error="LLM client not configured")
            return

        recording.status = 'SUMMARIZING'
        # This summary reads the transcript after the commit below, edits
        # included: a summary an edit deferred is not needed after it.
        from src.services.reprocessing import clear_deferred_follow_up_summary
        clear_deferred_follow_up_summary(recording)
        summarization_start_time = time.time()
        db.session.commit()
        job_control.current().stage('summarizing')

        current_app.logger.info(f"Requesting summary from OpenRouter for recording {recording_id} using model {llm_config.resolve_config('text')['model_name']}...")

        if not recording.transcription or len(recording.transcription.strip()) < 10:
            current_app.logger.warning(f"Transcription for recording {recording_id} is too short or empty. Skipping summarization.")
            recording.summary = "[Summary skipped due to short transcription]"
            recording.clear_summary_prompt_used()
            db.session.commit()
            finish_processing(recording_id)
            from src.services.webhook_dispatch import emit_summary_result
            emit_summary_result(db.session.get(Recording, recording_id), ok=True)
            return

        # Prompt levels come from resolve_summary_instructions (owner's view of
        # tags, #412). user_id is kept for the job interface and logging.
        user_output_language = recording.owner.output_language if recording.owner else None

        # Format transcription for LLM (convert JSON to clean text format like clipboard copy).
        # Optionally include timestamps for the summarizer per the owner's setting (#304).
        _owner = recording.owner
        _summary_ts = bool(_owner and _owner.summary_include_timestamps)
        formatted_transcription = format_transcription_for_llm(
            recording.transcription,
            include_timestamps=_summary_ts,
            template_format=resolve_timestamp_template_format(
                _owner, _owner.summary_timestamp_template_id) if _summary_ts else None,
        )

        # Get configurable transcript length limit
        transcript_limit = SystemSetting.get_setting('transcript_length_limit', 30000)
        if transcript_limit == -1:
            transcript_text = formatted_transcription
        else:
            transcript_text = formatted_transcription[:transcript_limit]

        # Instructions: a replacing override, else the resolved level
        # (tag > folder > user > admin > default). An appended override is
        # added below.
        if custom_prompt_override and not custom_prompt_append:
            current_app.logger.info(f"Using custom prompt override for recording {recording_id} (length: {len(custom_prompt_override)})")
            summarization_instructions = custom_prompt_override
            used_source = ('custom', None)
            used_prompt_user_id = user_id or recording.user_id
        else:
            summarization_instructions, _source, _supplier = resolve_summary_prompt_detail(recording)
            current_app.logger.info(f"Using {_source} summary prompt for recording {recording_id}")
            from src.services.summary_prompt import prompt_source
            used_source = prompt_source(_source, _supplier)[:2]
            # The owner's prompt, whoever asked (a summary after new speaker
            # names, for example): it is shown to the owner only.
            used_prompt_user_id = recording.user_id

        # What is stored with the summary (#584): the prompt in its editable
        # form, so before the appended text and the variable substitution
        # below. A request that folded one-run instructions into the override
        # names the prompt without them in prompt_used; so does a request by
        # another user than the owner, which runs that user's prompt.
        if isinstance(prompt_used, dict) and prompt_used.get('prompt'):
            used_prompt = (prompt_used['prompt'], prompt_used.get('source') or 'custom', prompt_used.get('name'))
            used_prompt_user_id = user_id or recording.user_id
        else:
            used_prompt = (summarization_instructions,) + tuple(used_source)

        # Append the user's per-run additions on top of the resolved default
        # (issue / discussion #253). This is how a user supplies a meeting agenda
        # or one-off context without rewriting their saved summary prompt.
        # The append must happen BEFORE variable substitution so the appended
        # text's own placeholders get substituted along with the resolved
        # prompt's placeholders.
        if custom_prompt_override and custom_prompt_append:
            current_app.logger.info(
                f"Appending custom prompt to resolved default for recording {recording_id} "
                f"(append length: {len(custom_prompt_override)})"
            )
            summarization_instructions = (
                f"{summarization_instructions}\n\n"
                f"Additional context for this recording:\n{custom_prompt_override}"
            )

        # Substitute {{variable}} placeholders in the final composed prompt
        # with the values the user supplied at upload time (or via a later
        # edit). Running this AFTER the append step lets the appended text
        # use the same variables as the resolved prompt.
        from src.utils.prompt_variables import (
            extract_template_variables,
            substitute_template_variables,
        )
        prompt_variables = recording.prompt_variables or {}
        used_variables = extract_template_variables(summarization_instructions)
        if used_variables:
            missing = [v for v in used_variables if not prompt_variables.get(v)]
            if missing:
                current_app.logger.warning(
                    f"Recording {recording_id} prompt references {len(used_variables)} "
                    f"variable(s); {len(missing)} have no value: {missing}. "
                    f"Empty strings will be substituted."
                )
            summarization_instructions = substitute_template_variables(
                summarization_instructions, prompt_variables
            )

        # Build context information. Dates are in the owner's local time (#412).
        from src.utils.timezones import now_local, to_local, user_timezone
        _zone = user_timezone(recording.owner)
        current_date = now_local(_zone).strftime("%B %d, %Y")
        context_parts = []
        context_parts.append(f"Current date: {current_date}")

        # Add recording metadata to context
        if recording.meeting_date:
            meeting_time = to_local(recording.meeting_date, _zone)
            context_parts.append(f"Recording date: {meeting_time.strftime('%B %d, %Y')}")
            # A date given without a time is stored as noon UTC
            # (parse_meeting_date): it has no real time of day.
            md = recording.meeting_date
            if (md.hour, md.minute, md.second, md.microsecond) != (12, 0, 0, 0):
                context_parts.append(f"Recording time (local): {meeting_time.strftime('%Y-%m-%d %H:%M')} {_zone}")
        if recording.participants:
            # One line: a line break in the field never starts a context line of its own
            context_parts.append(f"Recording participants: {' '.join(recording.participants.split())}")
        if recording.title:
            context_parts.append(f"Recording title: {recording.title}")

        # Add folder information if recording is in a folder (while folders are on)
        from src.services.folder_assign import effective_folder
        folder = effective_folder(recording)
        if folder:
            context_parts.append(f"Folder: {folder.name}")

        # Add selected tags information (the owner's view of the tags, #412)
        if recording.owner:
            visible_tags = recording.get_visible_tags(recording.owner)
            if visible_tags:
                tag_names = [tag.name for tag in visible_tags]
                context_parts.append(f"Tags applied to this transcript by the user: {', '.join(tag_names)}")

        # Add user profile information if available
        if recording.owner:
            user_context_parts = []
            if recording.owner.name:
                user_context_parts.append(f"Name: {recording.owner.name}")
            if recording.owner.job_title:
                user_context_parts.append(f"Job title: {recording.owner.job_title}")
            if recording.owner.company:
                user_context_parts.append(f"Company: {recording.owner.company}")

            if user_context_parts:
                context_parts.append(f"Information about the user: {', '.join(user_context_parts)}")

        context_section = "Context:\n" + "\n".join(f"- {part}" for part in context_parts)

        # The owner's notes on the recording, when they chose to include them
        # (#440). The notes add context; the transcript stays the source.
        if recording.owner and recording.owner.summary_include_notes:
            owner_notes = (recording.get_user_notes(recording.owner) or '').strip()
            if owner_notes:
                context_section += (
                    "\n\nNotes written by the user about this recording (use them as "
                    "context, for example for names, spellings and background; the "
                    "transcript remains the record of what was said):\n"
                    f'"""\n{owner_notes[:SUMMARY_NOTES_LIMIT]}\n"""'
                )

        prefix_cache_optimized, cache_breakpoints = prefix_cache_flags()
        system_message_content, prompt_text = build_summary_prompt(
            transcript_text,
            context_section,
            summarization_instructions,
            user_output_language,
            prefix_cache_optimized,
        )

        # Debug logging: Log the complete prompt being sent to the LLM
        current_app.logger.info(f"Sending summarization prompt to LLM (length: {len(prompt_text)} chars). Set LOG_LEVEL=DEBUG to see full prompt details.")
        current_app.logger.debug(f"=== SUMMARIZATION DEBUG for recording {recording_id} ===")
        current_app.logger.debug(f"System message: {system_message_content}")
        current_app.logger.debug(f"User prompt (length: {len(prompt_text)} chars):\n{prompt_text}")
        current_app.logger.debug(f"=== END SUMMARIZATION DEBUG for recording {recording_id} ===")

        owner_language = recording.owner.ui_language if recording.owner else None
        try:
            llm_temperature = get_temperature('summary')  # read before the transaction ends
            job_control.current().check_cancel()  # a safe point before the LLM call
            _end_transaction_before_external_call(recording)
            completion = call_llm_completion(
                messages=[
                    {"role": "system", "content": system_message_content},
                    {"role": "user", "content": build_user_content(
                        prompt_text, transcript_text,
                        prefix_cache_optimized, cache_breakpoints)},
                ],
                temperature=llm_temperature,
                max_tokens=int(os.environ.get("SUMMARY_MAX_TOKENS", "3000")),
                user_id=recording.user_id,
                operation_type='summarization'
            )

            # The recording may be gone, or its id given to a new upload,
            # by the time the LLM answers (#597).
            _stop_if_recording_replaced(recording_id, loaded_created_at)
            job_control.current().check_cancel()  # the reply is dropped

            finish_reason, outcome = _completion_outcome(completion)
            current_app.logger.info(f"Summary LLM call for recording {recording_id}: {outcome}")
            raw_response = completion.choices[0].message.content
            current_app.logger.info(
                f"Raw LLM response for recording {recording_id}: {len(raw_response or '')} characters")
            current_app.logger.debug(f"Raw LLM response for recording {recording_id}: '{raw_response}'")

            summary = clean_llm_response(raw_response) if raw_response else ""
            current_app.logger.info(f"Processed summary length for recording {recording_id}: {len(summary)} characters")
            if not summary or finish_reason == 'length':
                # An empty reply is a failed summary, not a finished one:
                # stored as "[Summary not generated]" it left the recording
                # COMPLETED with nothing to read. A reply cut off at
                # max_tokens is incomplete and fails the same way.
                raise _empty_summary_reply(finish_reason, outcome, owner_language,
                                           truncated=bool(summary))

            recording.summary = summary
            recording.set_summary_prompt_used(*used_prompt, used_prompt_user_id)
            _check_recording_before_commit(recording_id, loaded_created_at)
            db.session.commit()
            current_app.logger.info(f"Summary generated successfully for recording {recording_id}")

            summarization_end_time = time.time()
            recording.summarization_duration_seconds = int(summarization_end_time - summarization_start_time)
            db.session.commit()
            current_app.logger.info(f"Summarization completed for recording {recording_id} in {recording.summarization_duration_seconds}s.")

            # Events, status, auto-shares, export and Inquire chunks (#305, #412).
            # The steps after COMPLETED are best-effort inside finish_processing,
            # so a share/export hiccup cannot reach the except below and
            # overwrite a good summary with an error.
            finish_processing(recording_id, events_transcript=formatted_transcription,
                              events_summary=summary)
            from src.services.webhook_dispatch import emit_summary_result
            emit_summary_result(db.session.get(Recording, recording_id), ok=True)

        except RecordingDeletedDuringJob:
            # Not a summary failure: nothing may be written to this id (#597).
            db.session.rollback()
            current_app.logger.info(f"Recording {recording_id} was deleted during summarization; stopping")
            raise
        except Exception as e:
            if isinstance(e, EmptySummaryReply):
                error_msg = f"[Summary generation failed: {e.user_message}]"
                # Speakr's own diagnosis (finish reason, token counts): no content.
                current_app.logger.error(f"Error generating summary for recording {recording_id}: {str(e)}")
            else:
                # The provider's short message, without what it repeats of
                # the transcript or the prompt (src/utils/error_text.py).
                error_msg = format_api_error_message(user_error_text(e, recording))
                log_failure(current_app.logger, logging.ERROR,
                            f"Error generating summary for recording {recording_id}", e)
            recording.summary = error_msg
            recording.clear_summary_prompt_used()
            if not after_transcription:
                mark_failed(recording, error_msg)
            else:
                # The recording is finished COMPLETED with its transcript;
                # the error stays visible (#583).
                recording.error_message = sanitize_error_message(error_msg)
            # The error of a failed call is not stored on a new upload that
            # received this id meanwhile.
            _check_recording_before_commit(recording_id, loaded_created_at)
            db.session.commit()
            # The caller owns the outcome (#583). The job queue marks the job
            # failed (or re-queues a transient error) and sends
            # recording.summary.failed once the failure is final; for the
            # summary after a transcript it finishes the recording COMPLETED
            # (D#663).
            from src.services.error_classification import SummaryStepFailed
            raise SummaryStepFailed(str(e), stored_summary=error_msg) from e


def extract_events_from_transcript(recording_id, transcript_text, summary_text):
    """Extract calendar events from transcript using LLM.

    Args:
        recording_id: ID of the recording
        transcript_text: The formatted transcript text
        summary_text: The generated summary text
    """
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not recording.owner or not recording.owner.extract_events:
            return  # Event extraction not enabled for this user
        # Tells this recording from a later upload that received its id (#748).
        loaded_created_at = recording.created_at

        current_app.logger.info(f"Extracting events for recording {recording_id}")

        # Delete existing events for this recording before extracting new ones
        existing_events = Event.query.filter_by(recording_id=recording_id).all()
        columns = [column.key for column in Event.__table__.columns if column.key != 'id']
        earlier = [{key: getattr(event, key) for key in columns} for event in existing_events]
        if existing_events:
            current_app.logger.info(f"Clearing {len(existing_events)} existing events for recording {recording_id}")
            for event in existing_events:
                db.session.delete(event)
            db.session.commit()

        # Get user language preference
        user_output_language = None
        if recording.owner:
            user_output_language = recording.owner.output_language

        # With a summary: the summary plus a transcript excerpt, as before. Without
        # one (auto-summarization off, #412): the transcript itself, up to the
        # admin transcript length limit.
        if summary_text:
            events_source = (f"Transcript Summary:\n{summary_text}\n\n"
                             f"Transcript excerpt (for additional context):\n{transcript_text[:8000]}")
        else:
            limit = SystemSetting.get_setting('transcript_length_limit', 30000)
            body = transcript_text if limit == -1 else transcript_text[:limit]
            events_source = f"Transcript:\n{body}"

        # Build comprehensive context information. All dates are the owner's
        # local calendar (#412): relative dates such as "tomorrow" are counted
        # from the local day, and the event times returned are local wall-clock.
        from src.utils.timezones import now_local, to_local, user_timezone
        _zone = user_timezone(recording.owner)
        current_date = now_local(_zone)
        local_meeting = to_local(recording.meeting_date, _zone)
        local_created = to_local(recording.created_at, _zone)
        context_parts = []

        # CRITICAL: Determine the reference date for relative date calculations
        reference_date_source = ""

        if recording.meeting_date:
            # Prefer meeting date if available
            reference_date_source = "Meeting Date"
            context_parts.append(f"**MEETING DATE (use this for relative date calculations): {local_meeting.strftime('%A, %B %d, %Y')}**")
        elif recording.created_at:
            # Fall back to upload date
            reference_date_source = "Upload Date (no meeting date available)"
            context_parts.append(f"**REFERENCE DATE (use this for relative date calculations): {local_created.strftime('%A, %B %d, %Y')}**")

        context_parts.append(f"Today's actual date: {current_date.strftime('%A, %B %d, %Y')}")
        context_parts.append(f"Current time: {current_date.strftime('%I:%M %p')}")

        # Add additional recording context
        if recording.created_at:
            context_parts.append(f"Recording uploaded on: {local_created.strftime('%B %d, %Y at %I:%M %p')}")
        if recording.meeting_date and reference_date_source == "Meeting Date":
            # Calculate days between meeting and today for context
            # Ensure both sides are date objects (meeting_date might be datetime or date)
            meeting_date_obj = local_meeting.date() if isinstance(local_meeting, datetime) else local_meeting
            days_since = (current_date.date() - meeting_date_obj).days
            if days_since == 0:
                context_parts.append("This meeting happened today")
            elif days_since == 1:
                context_parts.append("This meeting happened yesterday")
            else:
                context_parts.append(f"This meeting happened {days_since} days ago")

        # Add user context for better understanding
        if recording.owner:
            user_context = []
            if recording.owner.name:
                user_context.append(f"User's name: {recording.owner.name}")
            if recording.owner.job_title:
                user_context.append(f"Job title: {recording.owner.job_title}")
            if recording.owner.company:
                user_context.append(f"Company: {recording.owner.company}")
            if user_context:
                context_parts.append("User information: " + ", ".join(user_context))

        # Add participants if available
        if recording.participants:
            context_parts.append(f"Participants in the meeting: {recording.participants}")

        context_section = "\n".join(context_parts)

        # Add language directive if user has a language preference
        language_directive = ""
        if user_output_language:
            language_directive = f"\n\nLANGUAGE REQUIREMENT:\n**CRITICAL**: You MUST generate ALL event titles and descriptions in {user_output_language}. This is mandatory. The entire event content (title, description, location) must be in {user_output_language}."

        # Prepare the prompt for event extraction
        event_prompt = f"""You are analyzing a meeting transcript to extract calendar events. Use the context below to correctly interpret relative dates and times.

IMPORTANT CONTEXT:
{context_section}{language_directive}

INSTRUCTIONS:
1. **CRITICAL**: Use the MEETING DATE shown above as your reference point for ALL relative date calculations
2. When people say "next Wednesday" or "tomorrow" or "next week", calculate from the MEETING DATE, not today's date
3. Example: If the meeting date is September 13, 2025 and someone says "next Wednesday", that means September 17, 2025
4. If no specific time is mentioned for an event, use 09:00:00 (9 AM) as the default start time
5. Pay attention to time zones if mentioned
6. Extract ONLY events that are explicitly discussed as future appointments, meetings, or deadlines
7. Do NOT create events for past occurrences or general discussions

STRICT QUALIFYING CRITERIA - Events MUST have:
- Explicit action words indicating a scheduled event (meeting, appointment, call, deadline, interview, presentation, review, etc.)
- A specific or calculable date/time
- A reasonable duration (typically under 8 hours, unless explicitly specified for a multi-day event, trip, conference)
- Clear purpose or agenda

DO NOT EXTRACT (explicit exclusions):
- Long-term plans or durations (study periods, job contracts, project timelines spanning weeks/months/years)
- General statements about future intentions without specific scheduling ("I'm going to study here for a year", "I'll be working on this project")
- Implied or inferred locations - only use locations explicitly stated in the conversation
- Vague commitments without concrete times ("we should meet sometime", "let's catch up soon")
- Personal life events not discussed as scheduled appointments
- Events where you need to guess or infer critical details

For each event found, extract:
- Title: A clear, concise title for the event
- Description: Brief description including context from the meeting
- Start date/time: The calculated actual date/time (in ISO format YYYY-MM-DDTHH:MM:SS, use 09:00:00 if no time specified)
- End date/time: When the event ends (if mentioned, in ISO format, default to 1 hour after start if not specified)
- Location: Where the event will take place (if mentioned)
- Attendees: List of people who should attend (if mentioned)
- Reminder minutes: How many minutes before the event to remind (default 15)

{events_source}

RESPONSE FORMAT:
Respond with a JSON object containing an "events" array. If no events are found, return a JSON object with an empty events array.

Example response:
{{
  "events": [
    {{
      "title": "Project Review Meeting",
      "description": "Quarterly review to discuss project progress and next steps as discussed in the meeting",
      "start_datetime": "2025-07-22T14:00:00",
      "end_datetime": "2025-07-22T15:30:00",
      "location": "Conference Room A",
      "attendees": ["John Smith", "Jane Doe", "Bob Johnson"],
      "reminder_minutes": 15
    }}
  ]
}}

NEGATIVE EXAMPLES - Do NOT extract events like these:

❌ "I'm going to study here for one year" → NOT an event (long-term plan, no specific appointment)
❌ "I'll be working on this project until March" → NOT an event (duration/timeline, not a meeting)
❌ "We should get coffee sometime" → NOT an event (vague, no specific time)
❌ "The semester starts in September" → NOT an event (general information, not a scheduled appointment)
❌ "I moved here from California" → NOT an event (past occurrence)

✅ "Let's meet next Tuesday at 2pm to review the proposal" → IS an event (specific time, action word, clear purpose)
✅ "The deadline for submissions is Friday at 5pm" → IS an event (specific deadline)
✅ "I have a doctor's appointment tomorrow at 10am" → IS an event (specific appointment)

CRITICAL RULES:
1. **BASE ALL DATE CALCULATIONS ON THE MEETING DATE PROVIDED IN THE CONTEXT ABOVE**
2. Only extract events that are FUTURE relative to the MEETING DATE (not today's date)
3. Convert all relative dates using the MEETING DATE as the reference point
4. Example: If the meeting date is September 13, 2025 (Friday) and someone says:
   - "next Wednesday" = September 17, 2025
   - "tomorrow" = September 14, 2025
   - "next week" = week of September 15-19, 2025
5. IMPORTANT: If no time is mentioned, always use 09:00:00 (9 AM) as the start time, NOT midnight
6. Include context from the discussion in the description
7. Do NOT invent or assume events not explicitly discussed
8. If unsure about a date/time, do not include that event"""

        # Build system message with language requirement if applicable
        system_message_content = """You are an expert at extracting calendar events from meeting transcripts. You excel at:
1. Understanding relative date references ("next Tuesday", "tomorrow", "in two weeks") and converting them to absolute dates
2. Identifying genuine future appointments, meetings, and deadlines from conversations
3. Distinguishing between actual planned events vs. general discussions
4. Extracting participant names and meeting details accurately

You must respond with valid JSON format only."""

        if user_output_language:
            system_message_content += f"\n\nLanguage Requirement: You MUST generate ALL event titles, descriptions, and locations in {user_output_language}. This is mandatory."

        llm_temperature = get_temperature('event')  # read before the transaction ends
        _end_transaction_before_external_call(recording)
        completion = call_llm_completion(
            messages=[
                {"role": "system", "content": system_message_content},
                {"role": "user", "content": event_prompt}
            ],
            temperature=llm_temperature,
            response_format={"type": "json_object"},
            # EVENT_MAX_TOKENS gives reasoning-model users a knob to raise
            # the budget when hidden thinking tokens crowd out the JSON output.
            max_tokens=int(os.environ.get("EVENT_MAX_TOKENS", "3000")),
            user_id=recording.user_id,
            operation_type='event_extraction'
        )

        response_content = completion.choices[0].message.content
        events_data = safe_json_loads(response_content, {})

        # Handle both {"events": [...]} and direct array format
        if isinstance(events_data, dict) and 'events' in events_data:
            events_list = events_data['events']
        elif isinstance(events_data, list):
            events_list = events_data
        else:
            events_list = []

        current_app.logger.info(f"Found {len(events_list)} events for recording {recording_id}")

        # Save events to database
        for event_data in events_list:
            try:
                # Parse dates
                start_dt = None
                end_dt = None

                if 'start_datetime' in event_data:
                    try:
                        # Try ISO format first
                        start_dt = datetime.fromisoformat(event_data['start_datetime'].replace('Z', '+00:00'))
                    except (ValueError, TypeError, AttributeError) as iso_err:
                        # Try other common formats via dateutil.
                        from dateutil import parser
                        try:
                            start_dt = parser.parse(event_data['start_datetime'])
                        except (ValueError, TypeError, parser.ParserError) as parse_err:
                            current_app.logger.warning(
                                f"Could not parse start_datetime "
                                f"{event_data.get('start_datetime')!r}: "
                                f"iso={iso_err!r}, dateutil={parse_err!r}"
                            )
                            continue  # Skip this event if we can't parse the date

                if 'end_datetime' in event_data and event_data['end_datetime']:
                    try:
                        end_dt = datetime.fromisoformat(event_data['end_datetime'].replace('Z', '+00:00'))
                    except (ValueError, TypeError, AttributeError):
                        from dateutil import parser
                        try:
                            end_dt = parser.parse(event_data['end_datetime'])
                        except (ValueError, TypeError, parser.ParserError) as parse_err:
                            # End time is optional; log instead of swallowing
                            # so a systematically-bad LLM output surfaces.
                            current_app.logger.warning(
                                f"Could not parse end_datetime "
                                f"{event_data.get('end_datetime')!r}: {parse_err!r}"
                            )

                # An event needs a start: the column is NOT NULL, and one
                # failed row would take every event of the reply with it.
                if start_dt is None:
                    current_app.logger.warning(
                        f"Skipping an event without a start_datetime for recording {recording_id}")
                    continue

                # Event times are floating wall-clock times: keep what the
                # model wrote and drop any zone, so SQLite and PostgreSQL
                # store the same value (mailr spec G5, open question 1).
                if start_dt is not None and start_dt.tzinfo is not None:
                    start_dt = start_dt.replace(tzinfo=None)
                if end_dt is not None and end_dt.tzinfo is not None:
                    end_dt = end_dt.replace(tzinfo=None)

                # Create event record
                event = Event(
                    recording_id=recording_id,
                    title=str(event_data.get('title') or 'Untitled Event')[:200],
                    description=event_data.get('description', ''),
                    start_datetime=start_dt,
                    end_datetime=end_dt,
                    location=event_data.get('location', '')[:500] if event_data.get('location') else None,
                    attendees=json.dumps(event_data.get('attendees', [])) if event_data.get('attendees') else None,
                    reminder_minutes=event_data.get('reminder_minutes', 15)
                )

                db.session.add(event)
                current_app.logger.info(f"Added an event for recording {recording_id}")
                current_app.logger.debug(f"Event added for recording {recording_id}: '{event.title}'")

            except Exception as e:
                current_app.logger.error(f"Error saving event for recording {recording_id}: {str(e)}")
                continue

        # The recording may be gone, or its id given to a new upload, by the
        # time the LLM answers (#748): its events and webhook are dropped.
        try:
            _check_recording_before_commit(recording_id, loaded_created_at)
        except RecordingDeletedDuringJob:
            current_app.logger.info(
                f"Recording {recording_id} was deleted during event extraction; its events are dropped")
            return
        except job_control.JobCanceled:
            # The user of the job lost the access: the earlier events come back
            db.session.add_all(Event(**values) for values in earlier)
            db.session.commit()
            raise
        db.session.commit()

        # Refresh the recording to ensure events relationship is loaded
        recording = db.session.get(Recording, recording_id)
        if recording:
            db.session.refresh(recording)
            if recording.created_at != loaded_created_at:
                recording = None

        # Webhook fan-out (#275). Fires only if at least one event was
        # successfully written; receivers care about "there are events
        # to consume," not "we ran the extractor and found nothing."
        try:
            events_count = Event.query.filter_by(recording_id=recording_id).count()
        except Exception:
            events_count = 0
        if events_count > 0 and recording is not None:
            try:
                from src.services.webhook_dispatch import emit_webhook_event
                emit_webhook_event(
                    user_id=recording.user_id,
                    event_type='recording.events.extracted',
                    data={
                        'recording_id': recording.id,
                        'title': recording.title,
                        'events_count': events_count,
                    },
                )
            except Exception as webhook_err:
                current_app.logger.warning(
                    f"Webhook emit (recording.events.extracted) failed for recording {recording_id}: {webhook_err}"
                )

    except Exception as e:
        log_failure(current_app.logger, logging.ERROR,
                    f"Error extracting events for recording {recording_id}", e)
        db.session.rollback()


def make_retained_video_seekable(recording, filepath):
    """Remux a retained fragmented MP4 into a regular one, in place (#539).

    A fragmented MP4 (as OBS writes it) makes a browser seek through many
    small range requests. The stored file is rewritten once, with a stream
    copy, at the start of the first transcription job, so the upload request
    does not wait for it; after that the file is no longer fragmented and
    later runs leave it alone. Only a file in local storage is rewritten,
    and only when filepath is that stored file: a downloaded copy of an S3
    object would be rewritten for nothing. Any failure keeps the original.

    Returns True when the stored file was rewritten.
    """
    try:
        from src.services.storage import get_storage_service
        from src.utils.ffmpeg_utils import remux_fragmented_mp4_in_place

        if not recording.audio_path or not filepath:
            return False
        try:
            stored_path = get_storage_service().resolve_local_filesystem_path(recording.audio_path)
        except ValueError:
            return False  # not in local storage
        if os.path.realpath(stored_path) != os.path.realpath(filepath):
            return False
        if not remux_fragmented_mp4_in_place(filepath):
            return False
        recording.file_size = os.path.getsize(filepath)
        db.session.commit()
        current_app.logger.info(
            f"Remuxed the fragmented video of recording {recording.id} into a regular MP4 for seeking")
        return True
    except Exception as e:
        db.session.rollback()
        current_app.logger.warning(f"Could not check the retained video of recording {recording.id} for fragments: {loggable_error(e, filepath, recording_id=recording.id)}")
        return False


def extract_audio_from_video(video_filepath, output_format='mp3', cleanup_original=True, allow_debug_copy=True):
    """Extract audio from video containers using FFmpeg.

    Behavior depends on AUDIO_COMPRESS_UPLOADS setting AND codec support:
    - If compression enabled: Re-encodes to specified format (mp3/flac/opus)
    - If compression disabled AND codec is supported: Copies stream (fast, preserves quality)
    - If compression disabled AND codec is NOT supported: Re-encodes to ensure compatibility

    Args:
        video_filepath: Path to input video file
        output_format: Audio format ('mp3', 'wav', 'flac', 'copy'), default 'mp3'
        cleanup_original: If True, deletes original video after extraction
        allow_debug_copy: Passed to the FFmpeg helper; incognito passes False so
            no PRESERVE_TEMP_AUDIO copy outlives the request

    Returns:
        tuple: (audio_filepath, mime_type)

    Raises:
        FFmpegError: If audio extraction fails
        FFmpegNotFoundError: If FFmpeg is not installed
    """
    from src.utils.audio_conversion import get_supported_codecs

    try:
        # Check if we can copy the stream (only if codec is supported)
        can_copy_stream = False
        if not AUDIO_COMPRESS_UPLOADS:
            # Probe the video to check audio codec
            try:
                codec_info = get_codec_info(video_filepath, timeout=10)
                audio_codec = codec_info.get('audio_codec')
                supported_codecs = get_supported_codecs(needs_chunking=False)

                if audio_codec and audio_codec in supported_codecs:
                    can_copy_stream = True
                    current_app.logger.info(f"Audio codec '{audio_codec}' is supported, can copy stream")
                else:
                    current_app.logger.info(f"Audio codec '{audio_codec}' not in supported codecs {supported_codecs}, will re-encode")
            except FFProbeError as e:
                current_app.logger.warning(f"Failed to probe video codec: {loggable_error(e, video_filepath)}. Will re-encode to be safe.")

        if AUDIO_COMPRESS_UPLOADS:
            # Re-encode to configured codec
            current_app.logger.info(f"Extracting and compressing audio from video: {loggable_path(video_filepath)} (codec: {AUDIO_CODEC})")
            audio_filepath, mime_type = ffmpeg_extract_audio(
                video_filepath,
                output_format=AUDIO_CODEC,
                bitrate=AUDIO_BITRATE,
                cleanup_original=cleanup_original,
                copy_stream=False,
                allow_debug_copy=allow_debug_copy,
            )
        elif can_copy_stream:
            # Copy audio stream without re-encoding (fast, preserves quality)
            current_app.logger.info(f"Extracting audio from video (stream copy, no re-encoding): {loggable_path(video_filepath)}")
            audio_filepath, mime_type = ffmpeg_extract_audio(
                video_filepath,
                output_format='copy',
                cleanup_original=cleanup_original,
                copy_stream=True,
                allow_debug_copy=allow_debug_copy,
            )
        else:
            # Codec not supported - must re-encode for compatibility
            current_app.logger.info(f"Extracting and converting audio from video: {loggable_path(video_filepath)} (codec: {AUDIO_CODEC})")
            audio_filepath, mime_type = ffmpeg_extract_audio(
                video_filepath,
                output_format=AUDIO_CODEC,
                bitrate=AUDIO_BITRATE,
                cleanup_original=cleanup_original,
                copy_stream=False,
                allow_debug_copy=allow_debug_copy,
            )

        current_app.logger.info(f"Successfully extracted audio to {loggable_path(audio_filepath)}")
        return audio_filepath, mime_type

    except FFmpegNotFoundError as e:
        current_app.logger.error(str(e))
        raise Exception("Audio conversion tool (FFmpeg) not found on server.") from e
    except FFmpegError as e:
        current_app.logger.error(f"FFmpeg audio extraction failed for {loggable_path(video_filepath)}: {loggable_error(e, video_filepath)}")
        raise Exception(f"Audio extraction failed: {str(e)}") from e
    except Exception as e:
        current_app.logger.error(f"Error extracting audio from {loggable_path(video_filepath)}: {loggable_error(e, video_filepath)}")
        raise


def merge_diarized_chunks(chunk_results, *, embeddings_out=None, space_id=None):
    """
    Merge text and time-offset segments. A service can restart its labels
    on each chunk. Reuse a prior label only for a clear voice match and
    allocate a fresh number for every other speaker.

    Voices are compared only for chunks that came with speaker embeddings and
    while the match_speakers_across_chunks setting is on. Otherwise every
    chunk after the first is numbered after the chunks before it, and
    embeddings_out stays empty.

    Args:
        chunk_results: List of chunk results with 'transcription', 'segments', 'start_time'
        embeddings_out: Optional dict to receive unit vectors keyed by the merged labels.
        space_id: Calibrate local vectors in their own space. Defaults to the backend.

    Returns:
        Tuple of (merged_text, merged_segments, all_speakers)
    """
    from src.services.transcription import TranscriptionSegment
    from src.services.voice_profiles import (
        chunk_match_threshold, match_chunk_voices, normalize, speech_seconds_by_label)

    if not chunk_results:
        return "", [], []

    # Sort chunks by start time to ensure correct order
    sorted_chunks = sorted(chunk_results, key=lambda x: x.get('start_time', 0))

    merged_parts = []
    merged_segments = []
    all_speakers = set()
    voice_sums = {}
    # The setting and the threshold are read at most once per merge, and only
    # when a chunk came with embeddings.
    match_voices = None
    threshold = None
    next_speaker_number = 0  # Track the next available speaker number

    for chunk_idx, chunk in enumerate(sorted_chunks):
        chunk_segments = chunk.get('segments') or []

        # Build speaker remapping for this chunk
        # Maps original speaker label -> new unique speaker label
        chunk_speakers = set()
        for seg in chunk_segments:
            if hasattr(seg, 'speaker'):
                speaker = seg.speaker
            else:
                speaker = seg.get('speaker', 'Unknown')
            if speaker:
                chunk_speakers.add(speaker)

        # Metadata-only labels can reserve a number, but should not take a
        # voice match away from a speaker with segments.
        chunk_speakers.discard('Unknown')
        speaker_remap, vectors = {}, {}
        chunk_embeddings = chunk.get('speaker_embeddings')
        if isinstance(chunk_embeddings, dict) and chunk_embeddings:
            if match_voices is None:
                match_voices = bool(_self.MATCH_SPEAKERS_ACROSS_CHUNKS)
            if match_voices:
                if threshold is None and voice_sums:
                    threshold = chunk_match_threshold(space_id)
                # With no earlier voice there is nothing to compare, and the
                # threshold is not used.
                speaker_remap, vectors = match_chunk_voices(
                    chunk_speakers, chunk_embeddings, voice_sums,
                    threshold=threshold if threshold is not None else 1.0,
                    seconds_by_label=speech_seconds_by_label(chunk_segments))
        if chunk.get('speakers'):
            for s in chunk['speakers']:
                if s and s != 'Unknown':
                    chunk_speakers.add(s)

        for original_speaker in sorted(chunk_speakers - speaker_remap.keys()):
            if chunk_idx == 0:
                # First chunk: keep original labels but track highest number.
                speaker_remap[original_speaker] = original_speaker
                match = re.search(r'(\d+)$', original_speaker)
                if match:
                    next_speaker_number = max(next_speaker_number, int(match.group(1)) + 1)
            else:
                speaker_remap[original_speaker] = f"SPEAKER_{next_speaker_number:02d}"
                next_speaker_number += 1

        for original_speaker, vector in vectors.items():
            name = speaker_remap[original_speaker]
            voice_sums[name] = voice_sums.get(name, 0) + vector

        # Update transcription text with remapped speakers
        chunk_text = chunk.get('transcription', '').strip()
        if chunk_text and chunk_idx > 0:
            changed = {original: remapped for original, remapped in speaker_remap.items() if original != remapped}
            if changed:
                # Every label is replaced in one pass, so a new label is never
                # replaced again by the rule of another speaker. A label is
                # replaced only where it stands as a label: [SPEAKER_00],
                # (SPEAKER_00), or SPEAKER_00: at the start of a line. A
                # letter label such as A is left alone inside the spoken text.
                names = '|'.join(re.escape(original) for original in sorted(changed, key=len, reverse=True))
                label = re.compile(rf'\[(?P<bracket>{names})\]|\((?P<paren>{names})\)|^(?P<line>{names})(?=:)', re.M)

                def relabel(match):
                    if match.group('bracket'):
                        return f"[{changed[match.group('bracket')]}]"
                    if match.group('paren'):
                        return f"({changed[match.group('paren')]})"
                    return changed[match.group('line')]

                chunk_text = label.sub(relabel, chunk_text)

        if chunk_text:
            merged_parts.append(chunk_text)

        # Merge segments with adjusted timestamps and remapped speakers
        chunk_start_offset = chunk.get('start_time', 0)

        for seg in chunk_segments:
            # Handle both TranscriptionSegment objects and dicts
            if hasattr(seg, 'speaker'):
                speaker = seg.speaker
                text = seg.text
                start_time = seg.start_time
                end_time = seg.end_time
            else:
                speaker = seg.get('speaker', 'Unknown')
                text = seg.get('text', '')
                start_time = seg.get('start_time') or seg.get('start')
                end_time = seg.get('end_time') or seg.get('end')

            # Skip empty segments
            if not text or not text.strip():
                continue

            # Remap speaker label
            remapped_speaker = speaker_remap.get(speaker, speaker)
            if remapped_speaker:
                all_speakers.add(remapped_speaker)

            # Adjust timestamps by chunk offset
            adjusted_start = (start_time or 0) + chunk_start_offset
            adjusted_end = (end_time or 0) + chunk_start_offset

            merged_segments.append(TranscriptionSegment(
                text=text,
                speaker=remapped_speaker,
                identified_speaker=(getattr(seg, 'identified_speaker', None) if hasattr(seg, 'speaker')
                                    else seg.get('identified_speaker')),
                start_time=adjusted_start,
                end_time=adjusted_end
            ))

    merged_text = '\n'.join(merged_parts)
    if embeddings_out is not None:
        embeddings_out.update({name: normalize(total).tolist() for name, total in voice_sums.items()
                               if name in all_speakers})
    return merged_text, merged_segments, sorted(list(all_speakers))


def transcribe_chunks_with_connector(connector, filepath, filename, mime_type, language, diarize=False, hotwords=None, initial_prompt=None, transcription_model=None, task_scope=None, *, allow_local_embeddings=False):
    """
    Transcribe a large audio file using chunking with the connector architecture.

    This is used when the connector doesn't handle chunking internally (e.g., OpenAI Whisper)
    and the file exceeds the configured chunk limit.

    For diarization-enabled connectors (gpt-4o-transcribe-diarize), this function:
    1. Processes the first chunk with diarization enabled
    2. Extracts speaker audio samples from the diarized response
    3. Passes those samples as known_speaker_references to subsequent chunks
    This maintains consistent speaker labels (A, B, C, D) across all chunks.

    Args:
        connector: The transcription connector to use
        filepath: Path to the audio file
        filename: Original filename for logging
        mime_type: MIME type of the audio file
        language: Optional language code
        diarize: Whether diarization was requested (for connectors that support it)
        hotwords: Optional comma-separated hotwords to bias recognition
        initial_prompt: Optional initial prompt to steer transcription
        task_scope: Names the caller (a recording, an incognito user) in each
            chunk's TranscriptionRequest.task_key. A scope for this call
            alone is used when it is empty.

    Returns:
        Merged transcription text (with speaker labels if diarization enabled)
    """
    import uuid
    from src.services.transcription import TranscriptionRequest
    from src.services.transcription.provider_tasks import audio_task_key

    task_scope = task_scope or f"speakr-call-{uuid.uuid4().hex[:16]}"
    from src.audio_chunking import extract_speaker_samples, samples_to_data_urls

    # Get connector specs for proper chunking (respects hard limits like max_duration_seconds)
    connector_specs = connector.specifications

    # Check if connector supports diarization (property, not method - no parentheses)
    supports_diarization = connector.supports_diarization
    use_diarization = diarize and supports_diarization

    if use_diarization:
        current_app.logger.info("Diarization enabled - will use known_speaker_references for consistent speaker labels across chunks")
    elif diarize and not supports_diarization:
        current_app.logger.warning("Diarization requested but connector doesn't support it - transcribing without diarization")

    # The chunks of an incognito file stay in the folder of its request.
    from src.services.incognito_temp import dir_for_temp_files
    with tempfile.TemporaryDirectory(dir=dir_for_temp_files(filepath)) as temp_dir:
        try:
            # Create chunks (passes connector_specs for duration-based chunking if needed)
            current_app.logger.info(f"Creating chunks for large file: {loggable_path(filepath)}")
            chunks = chunking_service.create_chunks(filepath, temp_dir, connector_specs)

            if not chunks:
                raise ChunkProcessingError("No chunks were created from the audio file")

            current_app.logger.info(f"Created {len(chunks)} chunks, processing each with connector...")

            # Process each chunk
            chunk_results = []
            failed_chunks = 0
            last_chunk_error = None
            known_speaker_names = None
            known_speaker_refs = None  # Dict of speaker label -> data URL

            # Chunks finished of chunks in total: a real number for the queue.
            job = job_control.current()
            job.report(0, len(chunks), job_control.KIND_CHUNKS)
            chunk_cancel = job.cancel_requested if job.job_id else None

            for i, chunk in enumerate(chunks):
                # A safe point between chunks: nothing of this run is stored yet.
                job.check_cancel()
                max_retries = 3
                retry_count = 0
                success = False
                # The same key on each retry of this chunk: a service with
                # an idempotency key attaches the retry to the job it holds.
                chunk_task_key = audio_task_key(task_scope, chunk['path'], part=f"chunk{i}")

                while retry_count < max_retries and not success:
                    try:
                        retry_suffix = f" (retry {retry_count + 1}/{max_retries})" if retry_count > 0 else ""
                        current_app.logger.info(f"Processing chunk {i+1}/{len(chunks)}: {loggable_path(chunk['filename'])} ({chunk['size_mb']:.1f}MB){retry_suffix}")

                        # Transcribe chunk using connector
                        with open(chunk['path'], 'rb') as chunk_file:
                            # For diarization: first chunk gets diarize=True, subsequent chunks
                            # get diarize=True + known_speaker_references
                            if use_diarization:
                                request = TranscriptionRequest(
                                    audio_file=chunk_file,
                                    filename=chunk['filename'],
                                    mime_type='audio/mpeg',  # Chunks are always MP3
                                    language=language,
                                    diarize=True,
                                    known_speaker_names=known_speaker_names,
                                    known_speaker_references=known_speaker_refs,
                                    prompt=initial_prompt,
                                    hotwords=hotwords,
                                    model=transcription_model,
                                    task_key=chunk_task_key,
                                    should_cancel=chunk_cancel,
                                )
                            else:
                                request = TranscriptionRequest(
                                    audio_file=chunk_file,
                                    filename=chunk['filename'],
                                    mime_type='audio/mpeg',
                                    language=language,
                                    diarize=False,
                                    prompt=initial_prompt,
                                    hotwords=hotwords,
                                    model=transcription_model,
                                    task_key=chunk_task_key,
                                    should_cancel=chunk_cancel,
                                )

                            response = connector.transcribe(request)

                        # For the first diarized chunk, extract speaker samples for subsequent chunks
                        if use_diarization and i == 0 and response.segments:
                            current_app.logger.info(f"First chunk diarized with {len(response.speakers or [])} speakers, extracting samples...")

                            # Extract speaker samples from the first chunk
                            speaker_samples = extract_speaker_samples(
                                audio_path=chunk['path'],
                                segments=[{
                                    'speaker': seg.speaker,
                                    'start_time': seg.start_time,
                                    'end_time': seg.end_time
                                } for seg in response.segments],
                                output_dir=temp_dir,
                                min_duration=2.0,
                                max_duration=10.0,
                                max_speakers=4
                            )

                            if speaker_samples:
                                # Convert to data URLs for the API
                                known_speaker_refs = samples_to_data_urls(speaker_samples)
                                known_speaker_names = list(known_speaker_refs.keys())
                                current_app.logger.info(f"Extracted speaker references for {len(known_speaker_names)} speakers")
                                current_app.logger.debug(f"Speaker references: {known_speaker_names}")
                            else:
                                current_app.logger.warning("Could not extract speaker samples from first chunk")

                        # The speaker samples above are keyed by the labels of
                        # the service, which the next chunks are sent. Bring the
                        # labels and embedding keys to SPEAKER_NN together.
                        if use_diarization and hasattr(response, 'normalize_speaker_labels'):
                            response.normalize_speaker_labels()

                        # Store chunk result
                        chunk_result = {
                            'index': chunk['index'],
                            'start_time': chunk['start_time'],
                            'end_time': chunk['end_time'],
                            'duration': chunk['duration'],
                            'size_mb': chunk['size_mb'],
                            'transcription': response.text,
                            'filename': chunk['filename'],
                            'segments': response.segments if use_diarization else None,
                            'speakers': response.speakers if use_diarization else None,
                            'speaker_embeddings': getattr(response, 'speaker_embeddings', None) if use_diarization else None,
                        }
                        chunk_results.append(chunk_result)
                        current_app.logger.info(f"Chunk {i+1} transcribed successfully: {len(response.text)} characters")
                        success = True

                    except Exception as chunk_error:
                        retry_count += 1
                        error_msg = str(chunk_error)

                        if retry_count < max_retries:
                            job.check_cancel()
                            wait_time = 15 if "timeout" not in error_msg.lower() else 30
                            log_failure(current_app.logger, logging.WARNING,
                                        f"Chunk {i+1} failed (attempt {retry_count}/{max_retries}), retrying in {wait_time}s",
                                        chunk_error)
                            time.sleep(wait_time)
                        else:
                            log_failure(current_app.logger, logging.ERROR,
                                        f"Chunk {i+1} failed after {max_retries} attempts", chunk_error)
                            failed_chunks += 1
                            last_chunk_error = chunk_error
                            chunk_result = {
                                'index': chunk['index'],
                                'start_time': chunk['start_time'],
                                'end_time': chunk['end_time'],
                                'transcription': f"[Chunk {i+1} transcription failed: {user_error_text(chunk_error, extra_sources=(filename, initial_prompt, hotwords), limit=300)}]",
                                'filename': chunk['filename']
                            }
                            chunk_results.append(chunk_result)

                job.report(i + 1, len(chunks), job_control.KIND_CHUNKS)

                # Small delay between chunks
                if i < len(chunks) - 1:
                    time.sleep(2)

            # With no chunk transcribed there is no transcript: the failure
            # notes alone must not be stored as one (#805). A chunk that was
            # transcribed and holds only silence counts as transcribed.
            if failed_chunks == len(chunks):
                reason = user_error_text(last_chunk_error, extra_sources=(filename, initial_prompt, hotwords),
                                         limit=300)
                raise ChunkProcessingError(f"none of the {len(chunks)} chunks could be transcribed: {reason}")

            # Merge transcriptions
            current_app.logger.info(f"Merging {len(chunk_results)} chunk transcriptions...")

            if use_diarization:
                # Wait for the last response before deciding. A backend may
                # supply vectors for some chunks only. Never mix two spaces.
                space_id = None
                if (allow_local_embeddings
                        and not any(part.get('speaker_embeddings') for part in chunk_results)
                        and _self.MATCH_SPEAKERS_ACROSS_CHUNKS):
                    from src.services.local_voice_embeddings import extract
                    local = extract(((chunk['path'], part.get('segments'))
                                     for chunk, part in zip(chunks, chunk_results)), job)
                    if local:
                        space_id, vectors = local
                        for part, by_label in zip(chunk_results, vectors):
                            part['speaker_embeddings'] = by_label
                # For diarized chunks, merge text AND segments with adjusted timestamps
                embeddings = {}
                merged_text, merged_segments, all_speakers = merge_diarized_chunks(
                    chunk_results, embeddings_out=embeddings, space_id=space_id)

                if not merged_text.strip():
                    raise ChunkProcessingError("Merged transcription is empty")

                # Log statistics
                chunking_service.log_processing_statistics(chunk_results)

                current_app.logger.info(f"Merged diarization: {len(merged_segments)} segments, {len(all_speakers)} speakers: {all_speakers}")

                # Return a TranscriptionResponse so segments are preserved
                from src.services.transcription import TranscriptionResponse
                return TranscriptionResponse(
                    text=merged_text,
                    segments=merged_segments,
                    speakers=all_speakers,
                    speaker_embeddings=embeddings or None,
                    speaker_embeddings_space_id=space_id if embeddings else None,
                    provider=connector.PROVIDER_NAME,
                    model=getattr(connector, 'model', 'unknown')
                )
            else:
                merged_transcription = chunking_service.merge_transcriptions(chunk_results)

                if not merged_transcription.strip():
                    raise ChunkProcessingError("Merged transcription is empty")

                # Log statistics
                chunking_service.log_processing_statistics(chunk_results)

                return merged_transcription

        except Exception as e:
            log_failure(current_app.logger, logging.ERROR, "Chunking transcription failed", e)
            current_app.logger.debug(f"Chunking transcription failed for {filepath}")
            if 'chunks' in locals():
                chunking_service.cleanup_chunks(chunks)
            raise ChunkProcessingError(f"Chunked transcription failed: {str(e)}")


_FFMPEG_BANNER_LINE = re.compile(r'\s*(ffmpeg version|built with|configuration:|lib\w+\s+\d+\.)', re.IGNORECASE)


def _extraction_failure_text(error):
    """The stored reason of a failed audio extraction: the prefix once, and
    FFmpeg's version banner left out."""
    prefix = 'Audio extraction failed:'
    text = str(error).strip()
    while text.startswith(prefix):
        text = text[len(prefix):].strip()
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and not _FFMPEG_BANNER_LINE.match(line)]
    return f"{prefix} {' '.join(lines)}".strip()


def _remove_derived_temp_files(filepath, *derived):
    """Remove the converted or extracted copies a transcription made of ``filepath``."""
    for path in derived:
        if path and path != filepath:
            try:
                if os.path.exists(path):
                    os.remove(path)
                    current_app.logger.debug(f"Cleaned up temp file of a stopped transcription: {path}")
            except OSError:
                pass


def _resolve_transcription_connector(model):
    """Resolve a job's choice before consulting the environment.

    With no choice or saved default, let the caller get its usual
    environment connector. A profile id is never a provider model name.
    """
    from src.services import asr_config

    chosen = model or asr_config.default_profile_id()
    if chosen:
        connector, resolved_model = asr_config.resolve_asr_connector(chosen)
        return connector, resolved_model or None
    environment = asr_config.environment_profile() or {}
    name = (environment.get('config') or {}).get('model')
    return None, name.strip() if isinstance(name, str) and name.strip() else None


def transcribe_with_connector(app_context, recording_id, filepath, original_filename, start_time, mime_type=None, language=None, diarize=None, min_speakers=None, max_speakers=None, tag_id=None, hotwords=None, initial_prompt=None, transcription_model=None, probe_facts=None):
    """
    Transcribe audio using the new connector-based architecture.

    This function uses the transcription connector system which supports:
    - OpenAI Whisper (whisper-1)
    - OpenAI GPT-4o Transcribe (gpt-4o-transcribe, gpt-4o-mini-transcribe)
    - OpenAI GPT-4o Transcribe Diarize (gpt-4o-transcribe-diarize) - with speaker labels
    - Custom ASR endpoints (whisper-asr-webservice, WhisperX, etc.)

    Returns the error message when the recording ended FAILED for a cause a
    retry cannot change (an empty transcript, an exhausted transcription
    budget), else None.

    Args:
        app_context: Flask app context
        recording_id: ID of the recording to process
        filepath: Path to the audio file
        original_filename: Original filename for logging
        start_time: Processing start time
        mime_type: MIME type of the audio file
        language: Optional language code override
        diarize: Whether to enable diarization (None = use connector default)
        min_speakers: Optional minimum speakers
        max_speakers: Optional maximum speakers
        tag_id: Optional tag ID to apply custom prompt from
        hotwords: Optional comma-separated hotwords to bias recognition
        initial_prompt: Optional initial prompt to steer transcription
        probe_facts: Optional upload-probe facts (codec mapping, duration,
            MP3-duration answer and file fingerprint) the queue matched to
            ``filepath``. Each consumer re-checks that they still describe
            the file before using them; absent facts probe as before.
    """
    from src.services.transcription import (
        get_connector, TranscriptionNotConfigured, TranscriptionRequest
    )
    from src.utils.language import normalize_language_code

    # Defensive normalization at the connector boundary — guards legacy DB
    # values like "français" that pre-date the dropdown migration (issue #256).
    language = normalize_language_code(language)

    with app_context:
        recording = db.session.get(Recording, recording_id)
        if not recording:
            current_app.logger.error(f"Error: Recording {recording_id} not found for transcription.")
            return
        # Tells this recording from a later upload that received its id (#597).
        loaded_created_at = recording.created_at

        # Per-upload override: if keep_audio_only is set on the recording,
        # treat VIDEO_RETENTION as off for this run regardless of the env
        # var. Set at upload time (web or v1 API) and persists with the
        # recording so re-processing/reprocess honours it too.
        effective_video_retention = _self.VIDEO_RETENTION and not getattr(recording, 'keep_audio_only', False)

        # Once the transcript is committed, no later step may fail or retry
        # the job: a retry would run the transcription again (#684).
        transcript_stored = False
        will_auto_summarize = None
        summary_outcome = None
        connector = None
        try:
            current_app.logger.info(f"Starting connector-based transcription for recording {recording_id}...")
            recording.status = 'PROCESSING'
            # Remember what the user asked for on THIS run: an explicit
            # language code, or None for auto-detect. Translation compares it
            # with its target to skip the LLM when there is nothing to
            # translate; transcription_language cannot serve that purpose
            # because the service reports the detected language either way.
            recording.transcription_requested_language = language
            transcription_start_time = time.time()
            db.session.commit()

            from src.services import asr_config
            try:
                connector, transcription_model = _resolve_transcription_connector(transcription_model)
            except asr_config.ASRProfileUnavailable as error:
                # The chosen model is misconfigured: a retry cannot change
                # that, and the environment must not stand in for it.
                current_app.logger.error(
                    f"Recording {recording_id}: transcription model {error.profile_id} cannot be used: {error.cause}")
                return _fail_without_retry(recording, sanitize_error_message(str(error)))
            except Exception as error:  # noqa: BLE001
                current_app.logger.debug(f"ASR profile resolution failed, using env connector: {error}")
            if connector is None:
                try:
                    connector = get_connector()
                except TranscriptionNotConfigured as error:
                    # No default model is saved and the environment configures
                    # no service: a retry cannot change that either.
                    current_app.logger.error(f"Recording {recording_id}: {error}")
                    return _fail_without_retry(recording, sanitize_error_message(str(error)))
            connector_name = getattr(connector, 'PROVIDER_NAME', None) or ''
            current_app.logger.info(f"Using transcription connector: {connector_name}")

            # Fall back to admin default hotwords if none provided
            resolved_hotwords = resolve_hotwords(
                hotwords, SystemSetting.get_setting('admin_default_hotwords', '')
            )
            if resolved_hotwords != hotwords:
                hotwords = resolved_hotwords
                current_app.logger.debug(f"Using admin default hotwords: {hotwords}")

            # Fall back to admin default initial prompt if none provided (mirrors
            # the hotwords fallback above; resolve_hotwords is a generic
            # "explicit value wins, else admin default" helper).
            resolved_initial_prompt = resolve_hotwords(
                initial_prompt, SystemSetting.get_setting('admin_default_initial_prompt', '')
            )
            if resolved_initial_prompt != initial_prompt:
                initial_prompt = resolved_initial_prompt
                current_app.logger.debug("Using admin default initial prompt")

            # Persist the effective hints actually used for this transcription so
            # the UI can surface them and pre-fill them on reprocess (issue #309).
            # At this point hotwords and initial_prompt hold their final values,
            # after tag/folder/user and admin-default resolution.
            recording.resolved_hotwords = hotwords or None
            recording.resolved_initial_prompt = initial_prompt or None
            # The count belongs to the transcript this run replaces.
            recording.transcript_corrections_applied = None
            db.session.commit()

            # Refused when the monthly transcription budget is used up
            # (src/services/budget.py); a warning is logged there.
            # A live text that was counted already can still give the transcript.
            from src.services import live_transcript
            over_budget = None
            try:
                budget.enforce_budget(recording.user_id, budget.TRANSCRIPTION)
            except budget.TranscriptionBudgetExceeded as exceeded:
                over_budget = exceeded.message
                if not live_transcript.is_waiting(recording_id):
                    return _fail_without_retry(recording, sanitize_error_message(over_budget))

            # Handle video extraction (keep existing logic)
            actual_filepath = filepath
            actual_content_type = mime_type or guess_media_type(original_filename) or 'application/octet-stream'
            actual_filename = original_filename
            audio_filepath = None  # Track temp audio extracted from video (for cleanup)

            # Upload-probe facts matched to this file by the queue. They
            # describe only ``filepath`` while it stays untouched: each
            # consumer below re-checks the fingerprint, so extracted,
            # converted or in-place-rewritten files are probed as before.
            _facts = probe_facts if isinstance(probe_facts, dict) else {}
            _facts_codec = _facts.get('codec_info')
            known_codec_info = (
                _facts_codec if isinstance(_facts_codec, dict)
                and {'audio_codec', 'duration', 'has_video'} <= set(_facts_codec) else None)
            known_duration = _facts.get('duration')
            known_mp3_estimated = _facts.get('mp3_duration_is_estimated')

            def _facts_describe(path):
                return (
                    known_codec_info is not None and path == filepath
                    and probe_stat_matches(
                        (_facts.get('probe_size'), _facts.get('probe_mtime_ns')),
                        path, local_copy=bool(_facts.get('local_copy', True))))

            # Use codec detection to check if file is a video
            try:
                is_video = is_video_file(
                    filepath, timeout=10,
                    codec_info=known_codec_info if _facts_describe(filepath) else None)
                if is_video:
                    current_app.logger.info(f"Video detected for recording {recording_id} ({loggable_path(filepath, recording_id)})")
            except FFProbeError as e:
                current_app.logger.warning(f"Failed to probe the file of recording {recording_id} ({loggable_path(filepath, recording_id)}): {loggable_error(e, filepath, original_filename, recording_id=recording_id)}. Falling back to MIME type detection.")
                video_mime_types = [
                    'video/mp4', 'video/quicktime', 'video/x-msvideo', 'video/webm',
                    'video/avi', 'video/x-ms-wmv', 'video/3gpp'
                ]
                is_video = (
                    actual_content_type.startswith('video/') or
                    actual_content_type in video_mime_types
                )
                if not is_video and not mime_type:
                    # No type was stored and the name gave none that says
                    # video (.mkv, .wmv, .flv and .m4v have no guess). The
                    # extensions of the upload check decide then; .webm is
                    # left out, since a browser recording is audio in WebM.
                    from src.services.recording_ingestion import VIDEO_EXTENSIONS
                    extension = os.path.splitext(original_filename or '')[1].lower()
                    is_video = extension in VIDEO_EXTENSIONS and extension != '.webm'

            if is_video and effective_video_retention:
                # The retained video is what the browser plays: a fragmented
                # MP4 becomes a regular one before anything reads it (#539).
                make_retained_video_seekable(recording, filepath)

            if is_video:
                if _self.VIDEO_PASSTHROUGH_ASR:
                    # Video passthrough: send original video directly to ASR without audio extraction
                    current_app.logger.info(f"Video passthrough: sending original video to ASR (no audio extraction)")
                    actual_filepath = filepath  # Send video as-is to connector
                    if effective_video_retention:
                        # Also keep the video for playback, but preserve the existing
                        # persistent storage locator: recording.audio_path is a local://
                        # or s3:// locator set at upload time, not a raw temp path, so
                        # don't overwrite it. Derive the MIME from the file's actual
                        # container (we're in the is_video branch, so has_video=True).
                        from src.utils.mime import resolve_media_mime
                        recording.mime_type = resolve_media_mime(filepath, has_video=True)
                        db.session.commit()
                elif effective_video_retention:
                    # Video retention: keep original video, extract audio to temp for transcription only
                    current_app.logger.info(f"Video container detected, retaining video and extracting audio to temp...")
                    try:
                        audio_filepath, audio_mime_type = extract_audio_from_video(filepath, cleanup_original=False)
                        # Use extracted audio for transcription processing
                        actual_filepath = audio_filepath
                        actual_content_type = audio_mime_type
                        actual_filename = os.path.basename(audio_filepath)

                        # Keep the original video as the stored media: recording.audio_path
                        # is a storage locator set at upload time, so don't overwrite it.
                        # Derive the MIME from the actual container (is_video → has_video=True).
                        from src.utils.mime import resolve_media_mime
                        recording.mime_type = resolve_media_mime(filepath, has_video=True)
                        try:
                            extracted_duration = chunking_service.get_audio_duration(audio_filepath) if chunking_service else None
                            if extracted_duration and extracted_duration > 0:
                                recording.audio_duration_seconds = float(extracted_duration)
                        except Exception as duration_err:
                            current_app.logger.warning(f"Could not determine extracted audio duration for recording {recording.id}: {loggable_error(duration_err, audio_filepath, recording_id=recording.id)}")
                        db.session.commit()
                        current_app.logger.info(f"Video retained (media path unchanged), temp audio extracted: {loggable_path(audio_filepath)}")
                    except Exception as e:
                        current_app.logger.error(f"Failed to extract audio from video: {loggable_error(e, filepath, recording_id=recording_id)}")
                        mark_failed(recording, _extraction_failure_text(e))
                        db.session.commit()
                        raise
                else:
                    # Legacy/repair fallback path: in the normal upload flow, video containers should
                    # already be converted/extracted before the Recording is stored. We still handle
                    # video here for historical records / reprocess jobs where a video object may
                    # remain in recording.audio_path.
                    # TODO(storage-cleanup): after migrating legacy video-backed recordings to audio
                    # objects and normalizing cached durations, this branch should be removable.
                    current_app.logger.info(f"Video container detected, extracting audio...")
                    try:
                        audio_filepath, audio_mime_type = extract_audio_from_video(filepath)
                        actual_filepath = audio_filepath
                        actual_content_type = audio_mime_type
                        actual_filename = os.path.basename(audio_filepath)

                        try:
                            from src.services.storage import get_storage_service
                            storage = get_storage_service()
                            old_audio_locator = recording.audio_path
                            extracted_key = storage.build_recording_key(actual_filename, recording.id)
                            stored_audio = storage.upload_local_file(
                                audio_filepath,
                                extracted_key,
                                content_type=audio_mime_type,
                                delete_source=False,
                            )
                            recording.audio_path = stored_audio.locator
                            recording.mime_type = audio_mime_type
                            try:
                                extracted_duration = chunking_service.get_audio_duration(audio_filepath) if chunking_service else None
                                if extracted_duration and extracted_duration > 0:
                                    recording.audio_duration_seconds = float(extracted_duration)
                            except Exception as duration_err:
                                current_app.logger.warning(f"Could not determine extracted audio duration for recording {recording.id}: {loggable_error(duration_err, audio_filepath, recording_id=recording.id)}")
                            db.session.commit()
                            current_app.logger.info(f"Audio extracted and stored: {loggable_locator(stored_audio.locator)}")

                            # Best-effort cleanup of previous stored source (e.g. original video)
                            if old_audio_locator and old_audio_locator != stored_audio.locator:
                                try:
                                    storage.delete(old_audio_locator, missing_ok=True)
                                except Exception as cleanup_err:
                                    current_app.logger.warning(f"Failed to delete original source after audio extraction: {loggable_error(cleanup_err, old_audio_locator)}")
                        except Exception:
                            # Do NOT persist temporary extracted path in DB. Keep previous locator and continue
                            # processing with the local extracted file for this job only. The type is
                            # left alone too: when the upload was refused, the stored file is still the
                            # video, and the type is what the player and the downloads go by.
                            db.session.commit()
                            current_app.logger.warning(
                                "Failed to persist extracted audio via storage layer; keeping previous recording.audio_path and continuing with temporary local file",
                                exc_info=True,
                            )
                        current_app.logger.info(f"Audio extracted: {loggable_path(audio_filepath)}")
                    except Exception as e:
                        current_app.logger.error(f"Failed to extract audio from video: {loggable_error(e, filepath, recording_id=recording_id)}")
                        mark_failed(recording, _extraction_failure_text(e))
                        db.session.commit()
                        raise  # Re-raise so job queue marks the job as failed

            # Validate and convert audio format if needed using unified conversion utility
            # This respects:
            # - connector_specs.unsupported_codecs (e.g., opus for OpenAI)
            # - AUDIO_UNSUPPORTED_CODECS environment variable (user-specified exclusions)
            # - AUDIO_COMPRESS_UPLOADS setting (lossless compression)
            connector_specs = connector.specifications
            converted_filepath = None  # Track converted file for cleanup and retry
            video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR

            if video_passthrough_active:
                # Skip conversion and chunking — ASR backend handles the raw video
                current_app.logger.info(f"Video passthrough: skipping codec conversion and chunking")
            else:
                try:
                    # Check if chunking will be needed (affects which codecs are supported)
                    chunking_kwargs = {}
                    if _facts_describe(actual_filepath) and known_duration is not None:
                        chunking_kwargs['known_duration'] = known_duration
                    needs_chunking_check = (
                        chunking_service and
                        chunking_service.needs_chunking(
                            actual_filepath, False, connector_specs, **chunking_kwargs)
                    )

                    conversion_result = convert_if_needed(
                        filepath=actual_filepath,
                        original_filename=actual_filename,
                        codec_info=known_codec_info if _facts_describe(actual_filepath) else None,
                        mp3_estimated=(
                            known_mp3_estimated if _facts_describe(actual_filepath) else None),
                        needs_chunking=needs_chunking_check,
                        is_asr_endpoint=False,  # Using connector architecture
                        delete_original=False,  # Keep original, we may need it for retry
                        connector_specs=connector_specs
                    )

                    if conversion_result.was_converted:
                        current_app.logger.info(
                            f"Audio converted: {conversion_result.original_codec} → {conversion_result.final_codec}, "
                            f"size: {conversion_result.original_size_mb:.1f}MB → {conversion_result.final_size_mb:.1f}MB"
                        )
                        converted_filepath = conversion_result.output_path
                        actual_filepath = converted_filepath
                        actual_content_type = conversion_result.mime_type
                        actual_filename = os.path.basename(converted_filepath)
                except (FFmpegError, FFmpegNotFoundError) as conv_error:
                    current_app.logger.error(f"Audio conversion failed: {loggable_error(conv_error, actual_filepath, recording_id=recording_id)}")
                    raise  # Let the job fail - can't process this file
                except Exception as e:
                    current_app.logger.warning(f"Could not validate/convert audio: {loggable_error(e, actual_filepath, recording_id=recording_id)}, proceeding with original file")

            # Determine if we should diarize
            if diarize is None:
                # Use connector's configured default (respects ASR_DIARIZE env var)
                should_diarize = getattr(connector, 'default_diarize', connector.supports_diarization)
            else:
                should_diarize = diarize and connector.supports_diarization

            if should_diarize and not connector.supports_diarization:
                current_app.logger.warning(f"Diarization requested but connector '{connector_name}' doesn't support it")
                should_diarize = False

            # Check if chunking is needed for large files
            # The chunking service respects this priority:
            # 1. Connector handles internally (e.g., ASR endpoint) → no app-level chunking
            # 2. User's ENABLE_CHUNKING=false → no chunking
            # 3. User's CHUNK_LIMIT setting → use their settings
            # 4. Connector defaults (max_file_size, recommended_chunk_seconds)
            # 5. App default (20MB)
            if video_passthrough_active:
                should_chunk = False
                current_app.logger.info(f"Video passthrough: chunking skipped (ASR backend handles internally)")
            else:
                current_app.logger.info(f"Chunking service available: {chunking_service is not None}")
                current_app.logger.info(_connector_specs_log(connector_specs))

                if chunking_service:
                    chunking_kwargs = {}
                    if _facts_describe(actual_filepath) and known_duration is not None:
                        chunking_kwargs['known_duration'] = known_duration
                    should_chunk = chunking_service.needs_chunking(
                        actual_filepath, False, connector_specs, **chunking_kwargs)
                    current_app.logger.info(f"Chunking decision: should_chunk={should_chunk}")
                else:
                    should_chunk = False
                    current_app.logger.warning("Chunking service is disabled (ENABLE_CHUNKING=false or service not initialized)")

            # Snapshot the owner's rules before calling ASR. They are never
            # part of a provider request, a prompt or another user's settings.
            # With the administrator's switch off, the saved rules are kept and not read.
            corrections = None
            if _self.TRANSCRIPT_CORRECTIONS:
                corrections = db.session.query(User.transcription_corrections).filter_by(id=recording.user_id).scalar()

            # Retry loop for handling format/codec errors with MP3 conversion
            max_attempts = 2
            last_error = None

            # 'transcribing' is the stage of a transcription job until its
            # worker reports another one, so nothing is written here.
            job = job_control.current()
            identified_speakers = set()

            # A recording with live text is not transcribed again when the text
            # can be used (live_text_as_transcript, src/services/live_transcript.py).
            def count_live_gap(seconds):
                transcription_tracker.record_usage(
                    user_id=recording.user_id, connector_type=connector_name,
                    audio_duration_seconds=math.ceil(seconds),
                    model_name=getattr(connector, 'model', None) or connector_name)

            kept = live_transcript.from_live_text(
                recording, actual_filepath, connector,
                TranscriptionRequest(
                    audio_file=None, filename=actual_filename, mime_type=actual_content_type,
                    language=language, diarize=should_diarize, min_speakers=min_speakers,
                    max_speakers=max_speakers, prompt=initial_prompt, hotwords=hotwords,
                    model=transcription_model, should_cancel=job.cancel_requested if job.job_id else None),
                job, count_live_gap)
            if kept is not None:
                should_chunk = False
            elif over_budget:
                _remove_derived_temp_files(filepath, converted_filepath, audio_filepath)
                return _fail_without_retry(recording, sanitize_error_message(over_budget))
            for attempt in range(max_attempts):
                try:
                    segmented = False
                    # A safe point: nothing was sent to the service yet.
                    job.check_cancel()
                    if should_chunk:
                        # Use chunking for large files
                        file_size_mb = os.path.getsize(actual_filepath) / (1024 * 1024)
                        current_app.logger.info(f"File {loggable_path(actual_filepath)} is large ({file_size_mb:.1f}MB), using chunking for transcription")
                        _end_transaction_before_external_call(recording)
                        chunk_result = transcribe_chunks_with_connector(
                            connector, actual_filepath, actual_filename, actual_content_type, language,
                            diarize=should_diarize,  # Pass diarization setting for speaker reference tracking
                            hotwords=hotwords,
                            initial_prompt=initial_prompt,
                            transcription_model=transcription_model,
                            task_scope=f"speakr-{recording.id}" if recording else None,
                            allow_local_embeddings=True,
                        )
                        # A safe point: the result is dropped, nothing of it is stored.
                        job.check_cancel()

                        recording.transcription_language = normalize_language_code(
                            getattr(chunk_result, 'language', None))

                        # Handle result based on type (TranscriptionResponse for diarized, string for plain)
                        if hasattr(chunk_result, 'segments') and chunk_result.segments and chunk_result.has_diarization():
                            # Diarized response - store with segments for click-to-seek and speaker identification
                            segmented = True
                            recording.transcription = chunk_result.to_storage_format()
                            identified_speakers = {seg.identified_speaker for seg in chunk_result.segments
                                                   if getattr(seg, 'identified_speaker', None)}
                            current_app.logger.info(f"Chunked diarized transcription completed: {len(chunk_result.text)} characters, {len(chunk_result.segments)} segments")
                        else:
                            # Plain text response
                            transcription_text = chunk_result.text if hasattr(chunk_result, 'text') else chunk_result
                            recording.transcription = transcription_text
                            current_app.logger.info(f"Chunked transcription completed: {len(transcription_text)} characters")
                    else:
                        if kept is not None:
                            response = kept
                        else:
                            # Build the transcription request for single file
                            funasr_active = bool(recording and connector_name == 'funasr')
                            if funasr_active:
                                from src.services.transcription.connectors.alibaba_funasr import (
                                    cleanup_funasr_staging,
                                    prepare_funasr_file_url,
                                )
                            provider_task = save_provider_task = task_key = report_progress = None
                            if getattr(connector, 'SUPPORTS_TASK_RESUME', False) is True and recording:
                                from src.services.transcription.provider_tasks import provider_task_context
                                provider_task, save_provider_task, task_key, report_progress = provider_task_context(
                                    recording.id, connector.PROVIDER_NAME, actual_filepath)
                            with open(actual_filepath, 'rb') as audio_file:
                                # FunASR requires an externally reachable object URL.
                                extra_options = {}
                                if funasr_active:
                                    success, urls = prepare_funasr_file_url(recording)
                                    if success and urls:
                                        extra_options['funasr_file_urls'] = urls

                                request = TranscriptionRequest(
                                    audio_file=audio_file,
                                    filename=actual_filename,
                                    mime_type=actual_content_type,
                                    language=language,
                                    diarize=should_diarize,
                                    min_speakers=min_speakers,
                                    max_speakers=max_speakers,
                                    prompt=initial_prompt,
                                    hotwords=hotwords,
                                    model=transcription_model,
                                    extra_options=extra_options,
                                    provider_task=provider_task,
                                    save_provider_task=save_provider_task,
                                    task_key=task_key,
                                    report_progress=report_progress,
                                    report_stage=job.detail if job.job_id else None,
                                    should_cancel=job.cancel_requested if job.job_id else None,
                                )

                                current_app.logger.info(
                                    "Transcribing with connector: diarize=%s, language=%s",
                                    should_diarize,
                                    language,
                                )
                                _end_transaction_before_external_call(recording)
                                try:
                                    response = connector.transcribe(request)
                                finally:
                                    # FunASR staging objects are only needed while
                                    # the async task can reach them; delete them as
                                    # soon as the run finishes, success or failure.
                                    if funasr_active:
                                        cleanup_funasr_staging(recording)

                        # A safe point: the result is dropped, nothing of it is stored.
                        job.check_cancel()

                        # Record the language the service reported for this
                        # audio. Normalised because backends differ on whether
                        # they return 'en' or 'english', and normalisation
                        # yields None rather than raising on anything it does
                        # not recognise.
                        recording.transcription_language = normalize_language_code(
                            getattr(response, 'language', None))

                        # Store the result
                        if response.segments and response.has_diarization():
                            # Store as JSON with segments (diarized format).
                            # The labels are normalized to SPEAKER_NN in the
                            # response itself, so the embeddings stored below
                            # carry the same keys as the segments.
                            segmented = True
                            recording.transcription = response.to_storage_format()
                            identified_speakers = {seg.identified_speaker for seg in response.segments
                                                   if getattr(seg, 'identified_speaker', None)}
                            if should_diarize and not getattr(response, 'speaker_embeddings', None):
                                from src.services.local_voice_embeddings import extract
                                local = extract([(actual_filepath, response.segments)], job)
                                if local:
                                    response.speaker_embeddings_space_id, vectors = local
                                    response.speaker_embeddings = vectors[0]
                            current_app.logger.info(f"Transcription completed with {len(response.segments)} segments and {len(response.speakers or [])} speakers")
                        else:
                            # Store as plain text (ensure it's a string)
                            transcription_text = response.text if isinstance(response.text, str) else ''
                            recording.transcription = transcription_text
                            current_app.logger.info(f"Transcription completed: {len(transcription_text)} characters")

                    # If we reach here, transcription succeeded
                    break

                except Exception as e:
                    last_error = e
                    error_msg = str(e).lower()

                    # Check if this is a format/codec error that might be fixed by MP3 conversion
                    # Use specific phrases to avoid false positives (e.g. "unparseable JSON" matching "invalid")
                    is_format_error = any(phrase in error_msg for phrase in [
                        'corrupted file', 'unsupported audio', 'unsupported format',
                        'invalid audio', 'invalid file format', 'invalid codec',
                        'could not find codec', 'audio codec', 'audio format',
                        'failed to decode audio', 'not a valid audio file',
                    ])

                    # Only retry with MP3 conversion on first attempt for format errors
                    if attempt == 0 and is_format_error and not converted_filepath and not getattr(connector_specs, 'preserve_original_audio', False):
                        log_failure(current_app.logger, logging.WARNING,
                                    f"Transcription of recording {recording_id} failed with possible format error", e)
                        current_app.logger.info(f"Attempting MP3 conversion and retry...")

                        # Check if file is already MP3
                        try:
                            codec_info = get_codec_info(actual_filepath, timeout=10)
                            audio_codec = codec_info.get('audio_codec', '').lower()
                            needs_conversion = audio_codec != 'mp3'
                        except FFProbeError:
                            needs_conversion = not actual_filename.lower().endswith('.mp3')

                        if needs_conversion:
                            try:
                                converted_filepath = convert_to_mp3(actual_filepath)
                                current_app.logger.info(f"Successfully converted to MP3: {loggable_path(converted_filepath)}")
                                actual_filepath = converted_filepath
                                actual_content_type = 'audio/mpeg'
                                actual_filename = os.path.basename(converted_filepath)
                                # Recalculate if chunking is needed after conversion
                                should_chunk = (
                                    chunking_service and
                                    chunking_service.needs_chunking(actual_filepath, False, connector_specs)
                                )
                                continue  # Retry with converted file
                            except (FFmpegError, FFmpegNotFoundError) as conv_error:
                                current_app.logger.error(f"Failed to convert to MP3: {loggable_error(conv_error, actual_filepath, recording_id=recording_id)}")
                                # Fall through to raise original error
                        else:
                            current_app.logger.warning(f"File is already MP3 but still getting format error")

                    # Not a format error or already retried - propagate the error
                    raise

            # Run once on the final merged text, outside provider retries and
            # before speaker labelling, the summary and indexing read it.
            if corrections:
                from src.services.transcript_corrections import correct_transcript
                recording.transcription, corrected = correct_transcript(
                    recording.transcription, corrections, segmented=segmented)
                # The wording was changed before it was saved: the number of
                # replacements is kept with the recording and shown with its details.
                recording.transcript_corrections_applied = corrected or None

            # Persist/correct audio duration cache when we have local access during processing.
            # Prefer the original job input path for billing consistency, but fall back to the
            # actual processed file (e.g., extracted audio from video) when needed. This runs
            # before the temp files below are removed: it used to probe the extracted audio
            # after deleting it (#580).
            try:
                cached_audio_duration = None
                if chunking_service:
                    # Legacy cache-repair fallback: new uploads should already populate
                    # recording.audio_duration_seconds, and extracted-video paths above also try to do
                    # that. This probe exists to repair historical rows and edge cases during
                    # processing/reprocessing while we still have local access to media.
                    # TODO(storage-cleanup): after running backfill/migrations for missing
                    # audio_duration_seconds (and cleaning legacy video-backed objects), remove this
                    # multi-path probing block and rely on DB-stored duration.
                    duration_probe_candidates = []
                    if filepath and os.path.exists(filepath):
                        duration_probe_candidates.append(filepath)
                    if (actual_filepath and actual_filepath not in duration_probe_candidates
                            and os.path.exists(actual_filepath)):
                        duration_probe_candidates.append(actual_filepath)
                    for candidate_path in duration_probe_candidates:
                        if known_duration is not None and _facts_describe(candidate_path):
                            cached_audio_duration = known_duration
                        else:
                            cached_audio_duration = chunking_service.get_audio_duration(candidate_path)
                        if cached_audio_duration and cached_audio_duration > 0:
                            recording.audio_duration_seconds = float(cached_audio_duration)
                            break
            except Exception as duration_err:
                current_app.logger.warning(f"Failed to update cached audio duration for recording {recording_id}: {duration_err}")

            # Clean up converted file if we created one and transcription succeeded
            if converted_filepath and os.path.exists(converted_filepath):
                try:
                    os.remove(converted_filepath)
                    current_app.logger.debug(f"Cleaned up converted file: {converted_filepath}")
                except OSError:
                    pass  # Best effort cleanup

            # Clean up temp audio extracted from a video container. This covers
            # BOTH the video-retention branch and the legacy non-retention
            # extract branch: in both, audio_filepath is a local temp file
            # distinct from filepath (the retention branch keeps the video as
            # filepath; the legacy branch already uploaded the extracted audio
            # to storage), so the local copy is always safe to remove after
            # transcription. Previously this was gated on effective_video_retention,
            # leaking the legacy branch's _audio.* into UPLOAD_FOLDER.
            if is_video and audio_filepath and audio_filepath != filepath:
                try:
                    if os.path.exists(audio_filepath):
                        os.remove(audio_filepath)
                        current_app.logger.info(f"Cleaned up temp audio extracted from video: {loggable_path(audio_filepath)}")
                except OSError:
                    pass  # Best effort cleanup

            # The recording may be gone, or its id given to a new upload, by
            # the time the ASR service answers. Checked here for the single
            # and the chunked call, before anything of the result, a failure
            # for an empty one or the usage is stored (#746).
            _check_recording_before_commit(recording_id, loaded_created_at)

            # A transcription that came back empty is a failure, not a finished
            # recording (#406): marked COMPLETED it would pass unnoticed in a
            # batch. Not retried, since silence would come back empty again.
            if not _has_transcript_content(recording.transcription):
                current_app.logger.warning(
                    f"Transcription for recording {recording_id} returned no text; marking it failed")
                recording.transcription = None
                return _fail_without_retry(recording, EMPTY_TRANSCRIPT_MESSAGE)

            # Both paths can reuse a label for a different voice. Once the
            # recording and the transcript have been checked, retire the old
            # samples and keep only embeddings from this run. A plain chunk
            # merge returns a string.
            result = chunk_result if should_chunk else response
            recording.speaker_embeddings = getattr(result, 'speaker_embeddings', None) or None
            local_space = getattr(result, 'speaker_embeddings_space_id', None)
            recording.speaker_embeddings_space_id = (
                local_space if recording.speaker_embeddings and isinstance(local_space, int) else None)
            if recording.speaker_embeddings:
                current_app.logger.info(f"Stored speaker embeddings for speakers: {list(recording.speaker_embeddings)}")
            try:
                from src.services.voice_profiles import current_space_id, forget_recording_samples
                forget_recording_samples(recording)
                if recording.speaker_embeddings and recording.speaker_embeddings_space_id is None:
                    recording.speaker_embeddings_space_id = current_space_id()
            except Exception as vp_err:
                current_app.logger.warning(f"Could not reset voice samples for recording {recording_id}: {vp_err}")

            # Calculate and save transcription duration
            transcription_end_time = time.time()
            recording.transcription_duration_seconds = int(transcription_end_time - transcription_start_time)

            db.session.commit()
            transcript_stored = True
            try:
                live_transcript.forget(recording_id)
            except Exception as live_err:
                db.session.rollback()
                current_app.logger.warning(f"The live text of recording {recording_id} stays until the cleanup: {live_err}")
            current_app.logger.info(f"Transcription completed in {recording.transcription_duration_seconds}s")

            # Record transcription usage for billing/budgeting
            try:
                # Get actual audio duration (not processing time)
                audio_duration = recording.audio_duration_seconds
                if (audio_duration is None or audio_duration <= 0) and chunking_service:
                    duration_probe_candidates = []
                    if actual_filepath and os.path.exists(actual_filepath):
                        duration_probe_candidates.append(actual_filepath)
                    if filepath and filepath not in duration_probe_candidates and os.path.exists(filepath):
                        duration_probe_candidates.append(filepath)
                    for candidate_path in duration_probe_candidates:
                        audio_duration = chunking_service.get_audio_duration(candidate_path)
                        if audio_duration and audio_duration > 0:
                            break

                if audio_duration and audio_duration > 0:
                    # With live text, the pieces and the parts sent now were counted already.
                    if kept is None:
                        # Get model name from connector if available
                        model_name = getattr(connector, 'model', None) or connector_name
                        transcription_tracker.record_usage(
                            user_id=recording.user_id,
                            connector_type=connector_name,
                            audio_duration_seconds=int(audio_duration),
                            model_name=model_name
                        )
                    # Cache duration on the recording so list/detail
                    # serializers don't have to ffprobe per request.
                    recording.audio_duration_seconds = float(audio_duration)
                    db.session.commit()
                    current_app.logger.info(f"Recorded transcription usage: {int(audio_duration)}s for user {recording.user_id}")
                else:
                    current_app.logger.warning(f"Could not determine audio duration for usage tracking")
            except Exception as usage_err:
                # Don't fail transcription if usage tracking fails
                current_app.logger.warning(f"Failed to record transcription usage: {usage_err}")

            _stop_if_recording_replaced(recording_id, loaded_created_at)
            job.check_access()

            # Names the transcription service gave are participants, as the
            # names of the labelling below are. The labelling writes the
            # field again when it names a further speaker.
            if identified_speakers:
                try:
                    from src.services.speaker import participants_from_segments
                    recording.participants = participants_from_segments(json.loads(recording.transcription))
                    db.session.commit()
                except Exception as participants_err:
                    db.session.rollback()
                    current_app.logger.warning(
                        f"Failed to list the named speakers of recording {recording.id} as participants: {participants_err}")

            # Apply opt-in speaker labelling. Voice embeddings are the preferred
            # path; when the recording has none (an embedding-less connector, or
            # a chunked file whose chunks came without embeddings or were merged
            # with match_speakers_across_chunks off) we fall back to a
            # contextual LLM match constrained to the user's saved speaker names.
            # The branch is per recording, not per connector, so it also covers
            # embedding-capable connectors that happened to return none.
            # Vectors computed on this server belong to a service that returns
            # none: the voices are matched first, and the speakers that got no
            # voice match are labelled from the context, as they were before
            # the vectors existed.
            label_user = db.session.get(User, recording.user_id)
            if label_user and label_user.auto_speaker_labelling:
                contextual_labelling = not recording.speaker_embeddings
                voice_matched = set()
                if recording.speaker_embeddings:
                    contextual_labelling = isinstance(local_space, int)
                    try:
                        from src.services.speaker_embedding_matcher import (
                            apply_auto_speaker_labels,
                            apply_speaker_names_to_transcription,
                            update_speaker_profiles_from_recording
                        )
                        current_app.logger.info(f"Applying embedding auto speaker labelling for recording {recording.id}")
                        speaker_map = apply_auto_speaker_labels(recording, label_user)

                        if speaker_map:
                            current_app.logger.info(
                                f"Auto-matched {len(speaker_map)} speakers of recording {recording_id}")
                            current_app.logger.debug(f"Auto-matched speakers: {speaker_map}")
                            if apply_speaker_names_to_transcription(recording, speaker_map):
                                current_app.logger.info(f"Applied speaker names to transcription")
                                voice_matched = set(speaker_map.values())
                                updated_count = update_speaker_profiles_from_recording(recording, speaker_map, label_user)
                                if updated_count > 0:
                                    current_app.logger.info(f"Updated {updated_count} speaker profiles with new embeddings")
                            else:
                                current_app.logger.warning(f"Failed to apply speaker names to transcription for recording {recording.id}")
                        else:
                            current_app.logger.info(f"No speakers matched for embedding auto-labelling")
                    except Exception as auto_label_err:
                        # Don't fail transcription if auto-labelling fails
                        current_app.logger.warning(f"Failed to apply embedding speaker labelling: {auto_label_err}")
                if contextual_labelling:
                    try:
                        from src.services.speaker_identification import apply_contextual_auto_labels
                        current_app.logger.info(f"Applying contextual auto speaker labelling for recording {recording.id}")
                        # A speaker named by voice keeps the name, as a speaker
                        # named by the transcription service does.
                        contextual_map = apply_contextual_auto_labels(
                            recording, label_user, identified_speakers | voice_matched)
                        if not contextual_map:
                            current_app.logger.info(f"No saved speaker matched recording {recording.id} contextually")
                    except Exception as auto_label_err:
                        # apply_contextual_auto_labels is already failure-isolated;
                        # this guard is belt-and-suspenders so labelling never
                        # fails the transcription.
                        current_app.logger.warning(f"Failed to apply contextual speaker labelling: {auto_label_err}")

            will_auto_summarize, reason = _auto_summary_decision(recording)

            # Generate title immediately. A cancel from here on keeps the
            # transcript, which is complete, and skips the title and the summary.
            _stop_if_recording_replaced(recording_id, loaded_created_at)
            job.check_cancel()
            # The speaker labels above are written before the stage is: the
            # stage goes through another connection, which on SQLite would
            # wait for this session's open write.
            db.session.commit()
            job.stage('titling')
            generate_title_task(app_context, recording_id, will_auto_summarize=will_auto_summarize)

            if not will_auto_summarize:
                # generate_title_task has already finished the recording
                # (finish_processing: status, auto-shares, export, Inquire chunks).
                current_app.logger.info(f"Auto-summarization disabled ({reason}), skipping summary for recording {recording_id}")
            else:
                # The summary is a job of its own on the summary workers
                # (D#663): this worker is free for the next transcription.
                # The recording stays SUMMARIZING, its transcript readable,
                # until that job has finished it.
                _stop_if_recording_replaced(recording_id, loaded_created_at)
                job.check_cancel()
                summary_outcome = queue_auto_summary(recording_id)
                current_app.logger.info(f"Summary of recording {recording_id} queued on the summary workers")

            # Auto-translation: admin setting prevails over the user preference.
            # Both must allow it; the recording status stays untouched.
            try:
                admin_setting = SystemSetting.get_setting('disable_auto_translation', True)
                admin_disabled = admin_setting if isinstance(admin_setting, bool) else str(admin_setting).lower() == 'true'
                user = db.session.get(User, recording.user_id)
                if (not admin_disabled) and user is not None and getattr(user, 'auto_translation', False):
                    target_language = None
                    if getattr(user, 'output_language', None):
                        try:
                            from src.utils.language import canonical_translation_language

                            target_language = canonical_translation_language(user.output_language) or user.output_language
                        except Exception:
                            target_language = user.output_language
                    else:
                        try:
                            from src.utils.language import output_language_name_for_code

                            target_language = output_language_name_for_code(getattr(user, 'ui_language', None))
                        except Exception:
                            target_language = None

                    from src.services.job_queue import job_queue

                    job_queue.enqueue(
                        user_id=recording.user_id,
                        recording_id=recording.id,
                        job_type='translate_transcription',
                        params={'user_id': recording.user_id, 'target_language': target_language},
                    )
                    current_app.logger.info(f"Auto-translation queued for recording {recording_id}")
            except Exception as auto_translate_err:
                current_app.logger.warning(f"Auto-translation trigger failed for recording {recording_id}: {auto_translate_err}")

            return summary_outcome

        except job_control.JobCanceled:
            # Not a failure: nothing pending is written, the derived temp
            # files go, and the job queue puts the recording back.
            db.session.rollback()
            _remove_derived_temp_files(filepath, locals().get('converted_filepath'), locals().get('audio_filepath'))
            current_app.logger.info(f"Transcription of recording {recording_id} stopped: its job was canceled")
            raise
        except Exception as e:
            try:
                db.session.rollback()
                deleted = isinstance(e, RecordingDeletedDuringJob) or _recording_deleted(recording_id, loaded_created_at)
            except Exception:
                if not transcript_stored:
                    raise
                deleted = False
            if deleted:
                # Not a failure: the runner drops the job (#531).
                current_app.logger.info(f"Recording {recording_id} was deleted during transcription; stopping")
                raise
            if transcript_stored:
                # A step after the transcript failed (a database timeout in
                # the title step, for example). A retry would transcribe the
                # audio again, so the job completes and the recording is
                # finished as far as it can be (#684).
                _remove_derived_temp_files(filepath, locals().get('converted_filepath'), locals().get('audio_filepath'))
                log_failure(current_app.logger, logging.ERROR,
                            f"A step after the transcript failed for recording {recording_id}; "
                            f"the transcript is kept and not transcribed again", e, traceback=True)
                return _finish_after_post_transcript_failure(recording_id, will_auto_summarize, summary_outcome)
            error_msg = str(e)
            error_type = type(e).__name__
            log_failure(current_app.logger, logging.ERROR,
                        f"Connector transcription FAILED for recording {recording_id}", e, traceback=True)

            # Handle timeout errors specifically - log the configured timeout
            # for debugging. Only reached before the transcript was stored, so
            # a later timeout (database, LLM) is not reported as one of the
            # transcription connector (#684).
            if "timed out" in error_msg.lower() or "timeout" in error_msg.lower() or "Timeout" in error_type:
                try:
                    connector_timeout = getattr(connector, 'timeout', None)
                    if connector_timeout:
                        current_app.logger.error(f"Timeout details - configured connector timeout: {connector_timeout}s")
                    else:
                        # Fall back to database/env setting
                        from src.utils import system_settings
                        asr_timeout = system_settings.get('asr_timeout_seconds')
                        current_app.logger.error(f"Timeout details - configured timeout: {asr_timeout}s")
                except Exception:
                    pass  # Don't fail the error handling if we can't get timeout info

            # Clean up derived temp files on the failure path too. The success
            # path removes these below the retry loop, but a raised transcription
            # error skips straight here — previously orphaning the converted MP3
            # and the retained-video extracted audio (up to one per retry) in
            # UPLOAD_FOLDER on the local backend.
            _remove_derived_temp_files(filepath, locals().get('converted_filepath'), locals().get('audio_filepath'))

            # Don't set recording.status = 'FAILED' here - let the job queue handle it
            # The job queue will decide whether to retry or permanently fail,
            # and only set FAILED status when all retries are exhausted

            # Re-raise so job queue marks the job as failed (and potentially retries)
            raise


def transcribe_audio_task(app_context, recording_id, filepath, filename_for_asr, start_time, language=None, min_speakers=None, max_speakers=None, tag_id=None, hotwords=None, initial_prompt=None, transcription_model=None, probe_facts=None):
    """Runs the transcription and summarization in a background thread.

    Uses the connector-based architecture which supports:
    - OpenAI Whisper (whisper-1)
    - OpenAI GPT-4o Transcribe (gpt-4o-transcribe, gpt-4o-mini-transcribe)
    - OpenAI GPT-4o Transcribe Diarize (gpt-4o-transcribe-diarize)
    - Custom ASR endpoints (whisper-asr-webservice, WhisperX, etc.)

    Args:
        app_context: Flask app context
        recording_id: ID of the recording to process
        filepath: Path to the audio file
        filename_for_asr: Filename to use for ASR
        start_time: Processing start time
        language: Optional language code override (from upload form)
        min_speakers: Optional minimum speakers override (from upload form)
        max_speakers: Optional maximum speakers override (from upload form)
        tag_id: Optional tag ID to apply custom prompt from
        hotwords: Optional comma-separated hotwords to bias recognition
        initial_prompt: Optional initial prompt to steer transcription

    Returns:
        The error message of a failure without retry (see
        transcribe_with_connector), else None.
    """
    with app_context:
        recording = db.session.get(Recording, recording_id)
        # Determine diarization setting based on connector capabilities
        # The connector will handle this, but we pass the user's preference
        diarize_setting = None  # Let connector decide based on its capabilities

        # Use language from upload form if provided, otherwise use user's default
        # language='' (empty string) means auto-detect, language=None means use default
        if language is not None:
            # Explicit language selection (including empty string for auto-detect)
            user_transcription_language = language if language else None  # '' becomes None for connector
        else:
            # No language specified - use user's default
            user_transcription_language = recording.owner.transcription_language if recording and recording.owner else None

        mime_type = recording.mime_type if recording else None

    terminal_error = transcribe_with_connector(
        app_context, recording_id, filepath, filename_for_asr, start_time,
        mime_type=mime_type,
        language=user_transcription_language,
        diarize=diarize_setting,
        min_speakers=min_speakers,
        max_speakers=max_speakers,
        tag_id=tag_id,
        hotwords=hotwords,
        initial_prompt=initial_prompt,
        transcription_model=transcription_model,
        probe_facts=probe_facts,
    )

    # After transcription completes, calculate processing time
    with app_context:
        recording = db.session.get(Recording, recording_id)
        # SUMMARIZING: the summary was handed to a job of its own (D#663),
        # and this is the time of the transcription job.
        if recording and recording.status in TRANSCRIPTION_ENDED_STATUSES:
            end_time = datetime.utcnow()
            recording.processing_time_seconds = (end_time - start_time).total_seconds()
            db.session.commit()

    return terminal_error


def transcribe_incognito(filepath, original_filename, language=None, min_speakers=None, max_speakers=None, hotwords=None, initial_prompt=None, user=None, transcription_model=None):
    """
    Perform transcription without any database operations.
    Used for Incognito Mode where no data is persisted.

    Args:
        filepath: Path to the audio file
        original_filename: Original filename for logging/processing
        language: Optional language code for transcription
        min_speakers: Optional minimum speakers for diarization
        max_speakers: Optional maximum speakers for diarization
        hotwords: Optional comma-separated hotwords to bias recognition
        initial_prompt: Optional initial prompt to steer transcription
        user: Optional user object for language/diarization preferences
        transcription_model: Optional model choice; validated and defaulted the
            same way as for an upload (the admin default applies when empty)

    Returns:
        dict with transcription, title, processing_time, etc.
    """
    import time
    from src.services.transcription import (
        get_connector, TranscriptionNotConfigured, TranscriptionRequest
    )

    start_time = time.time()
    result = {
        'transcription': None,
        'title': 'Incognito Recording',
        'processing_time_seconds': 0,
        'audio_duration_seconds': None,
        'error': None
    }

    # Derived temp files this function creates (extracted audio from video,
    # converted audio). The route only deletes the original upload temp, so
    # these must be cleaned here — otherwise every incognito request on a
    # video/convertible file leaves decoded audio in /tmp, which is both a
    # disk leak and a violation of the incognito no-retention guarantee.
    _incognito_derived_files = []

    try:
        # The monthly transcription budget applies to an incognito request as
        # to any other. The route checks it before the upload is saved; this
        # check covers every other caller.
        if user is not None and getattr(user, 'id', None):
            try:
                budget.enforce_budget(user.id, budget.TRANSCRIPTION)
            except budget.TranscriptionBudgetExceeded as exceeded:
                incognito_log.warning(f"[Incognito] User {user.id} exceeded the transcription budget")
                result['error'] = exceeded.message
                result['error_code'] = 'transcription_budget_exceeded'
                return result

        # Same settings chain as an upload (#412 audit P14): request value, then
        # ASR speaker-count env defaults, the user's defaults and the admin
        # defaults. Incognito has no tags or folder. An empty language falls
        # through to the user's language, as on upload ("auto" forces detection).
        from src.services.transcription_defaults import resolve_transcription_params
        _resolved = resolve_transcription_params(
            None,
            {'language': language, 'min_speakers': min_speakers, 'max_speakers': max_speakers,
             'hotwords': hotwords, 'initial_prompt': initial_prompt,
             'transcription_model': transcription_model},
            tags=[], folder=None, owner=user)
        language = _resolved['language']
        min_speakers, max_speakers = _resolved['min_speakers'], _resolved['max_speakers']
        hotwords, initial_prompt = _resolved['hotwords'], _resolved['initial_prompt']
        transcription_model = _resolved['transcription_model']

        # The selected connector also determines conversion, chunking and
        # diarization. It can be the only configured connector.
        from src.services import asr_config
        try:
            connector, transcription_model = _resolve_transcription_connector(transcription_model)
        except (asr_config.ASRProfileUnavailable, TranscriptionNotConfigured):
            raise
        except Exception:
            connector = None
        if connector is None:
            # The default connector; TranscriptionNotConfigured without one.
            connector = get_connector()

        connector_specs = connector.specifications
        connector_name = type(connector).__name__
        incognito_log.info(f"[Incognito] Using transcription connector: {connector_name}")

        # Determine mime type from the real filename, but use an anonymized
        # name (extension only) everywhere downstream: the shared conversion
        # utilities and connectors log the filename they are given, and user
        # filenames can themselves be sensitive (HIPAA guidance: no PHI in
        # logs — "jane-doe-session-3.mp3" is PHI even if the audio never is).
        mime_type = guess_media_type(original_filename) or 'audio/mpeg'
        _anon_ext = os.path.splitext(original_filename)[1].lower() or '.audio'
        anon_filename = f"incognito{_anon_ext}"

        # Handle video extraction if needed
        actual_filepath = filepath
        actual_filename = anon_filename
        actual_content_type = mime_type

        # Check if file is video and needs audio extraction
        # A video without an audio track, and a file ffprobe read and
        # rejected, go through conversion, which refuses them with
        # audio_decode_failed (#482). Only a probe that did not finish falls
        # back to the extension.
        is_video = False
        try:
            _codec_info = get_codec_info(filepath, timeout=10)
            is_video = bool(_codec_info.get('has_video')) and has_audio_stream(_codec_info)
        except FFProbeError as e:
            incognito_log.warning(f"[Incognito] Failed to probe file: {describe_error(e)}")
            if not probe_rejected_input(e):
                video_extensions = ['.mp4', '.mov', '.avi', '.mkv', '.webm', '.wmv', '.flv', '.m4v']
                is_video = any(original_filename.lower().endswith(ext) for ext in video_extensions)

        video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR

        if is_video:
            if _self.VIDEO_PASSTHROUGH_ASR:
                incognito_log.info(f"[Incognito] Video passthrough: sending original video to ASR (no audio extraction)")
            else:
                incognito_log.info(f"[Incognito] Video detected, extracting audio...")
                try:
                    # allow_debug_copy=False: the PRESERVE_TEMP_AUDIO debug copy
                    # is untracked by incognito cleanup and would retain audio.
                    audio_filepath, audio_mime_type = extract_audio_from_video(
                        filepath, cleanup_original=False, allow_debug_copy=False)
                    actual_filepath = audio_filepath
                    actual_content_type = audio_mime_type
                    actual_filename = os.path.basename(audio_filepath)
                    if audio_filepath and audio_filepath != filepath:
                        _incognito_derived_files.append(audio_filepath)
                except Exception as e:
                    incognito_log.error(f"[Incognito] Failed to extract audio from video: {describe_error(e)}")
                    # The message carries FFmpeg's output (its build and the
                    # temp path): answer from the FFmpeg error it wraps, or
                    # with a fixed message (#482).
                    if isinstance(e, FFmpegError):
                        raise
                    if isinstance(e.__cause__, FFmpegError):
                        raise e.__cause__ from None
                    raise Exception("Audio extraction failed.") from e

        # Convert audio format if needed
        if video_passthrough_active:
            incognito_log.info(f"[Incognito] Video passthrough: skipping codec conversion")
        else:
            try:
                needs_chunking_check = (
                    chunking_service and
                    chunking_service.needs_chunking(actual_filepath, False, connector_specs)
                )

                conversion_result = convert_if_needed(
                    filepath=actual_filepath,
                    original_filename=actual_filename,
                    needs_chunking=needs_chunking_check,
                    is_asr_endpoint=False,
                    delete_original=False,
                    connector_specs=connector_specs
                )

                if conversion_result.was_converted:
                    incognito_log.info(f"[Incognito] Audio converted: {conversion_result.original_codec} -> {conversion_result.final_codec}")
                # Every file the conversion wrote is removed afterwards: a
                # converted one, and also a remuxed or a compressed one,
                # which was_converted does not name.
                out_path = conversion_result.output_path
                if out_path and out_path not in (filepath, actual_filepath):
                    _incognito_derived_files.append(out_path)
                actual_filepath = conversion_result.output_path
                actual_content_type = conversion_result.mime_type
                actual_filename = os.path.basename(conversion_result.output_path)
            except FFmpegError:
                # A file FFmpeg cannot decode is refused as on upload (#482),
                # not sent to the transcription service as it is.
                raise
            except Exception as e:
                incognito_log.warning(f"[Incognito] Audio conversion check failed: {describe_error(e)}, proceeding with original")

        # Get audio duration if chunking service is available
        if chunking_service:
            try:
                result['audio_duration_seconds'] = int(chunking_service.get_audio_duration(actual_filepath))
            except Exception as e:
                incognito_log.warning(f"[Incognito] Could not get audio duration: {describe_error(e)}")

        # Determine diarization settings (respects ASR_DIARIZE env var)
        should_diarize = getattr(connector, 'default_diarize', connector.supports_diarization)

        # Normalize at the boundary — legacy values like "français" must
        # become "fr" before the connector receives them (issue #256).
        from src.utils.language import normalize_language_code
        language = normalize_language_code(language)

        # Check if chunking is needed
        if video_passthrough_active:
            should_chunk = False
            incognito_log.info(f"[Incognito] Video passthrough: chunking skipped (ASR backend handles internally)")
        else:
            should_chunk = (chunking_service and
                           chunking_service.needs_chunking(actual_filepath, False, connector_specs))

        # Same model an upload would get, so a service without its own default
        # model works in incognito mode too (#409).
        incognito_log.info(f"[Incognito] Starting transcription: diarize={should_diarize}, language={short_code(language)}, chunking={should_chunk}")

        # Names the user in the task key, so the same audio sent again by the
        # same user attaches to a job the service still holds.
        from src.services.transcription.provider_tasks import audio_task_key
        incognito_scope = f"speakr-incognito-{getattr(user, 'id', None) or 'anon'}"

        if should_chunk:
            # Use chunking for large files
            chunk_result = transcribe_chunks_with_connector(
                connector, actual_filepath, actual_filename, actual_content_type, language,
                diarize=should_diarize, hotwords=hotwords, initial_prompt=initial_prompt,
                transcription_model=transcription_model,
                task_scope=incognito_scope,
            )

            if hasattr(chunk_result, 'segments') and chunk_result.segments and chunk_result.has_diarization():
                result['transcription'] = chunk_result.to_storage_format()
            else:
                result['transcription'] = chunk_result.text if hasattr(chunk_result, 'text') else chunk_result
        else:
            # Single file transcription
            with open(actual_filepath, 'rb') as audio_file:
                request = TranscriptionRequest(
                    audio_file=audio_file,
                    filename=actual_filename,
                    mime_type=actual_content_type,
                    language=language,
                    diarize=should_diarize,
                    min_speakers=min_speakers,
                    max_speakers=max_speakers,
                    prompt=initial_prompt,
                    hotwords=hotwords,
                    model=transcription_model,
                    task_key=audio_task_key(incognito_scope, actual_filepath),
                )

                response = connector.transcribe(request)

            if response.segments and response.has_diarization():
                result['transcription'] = response.to_storage_format()
            else:
                result['transcription'] = response.text

        result['processing_time_seconds'] = int(time.time() - start_time)
        if not _has_transcript_content(result['transcription']):
            result['transcription'] = None
            result['error'] = EMPTY_TRANSCRIPT_MESSAGE
            return result
        incognito_log.info(f"[Incognito] Transcription completed in {result['processing_time_seconds']}s")
        _record_incognito_transcription_usage(user, connector, actual_filepath, result['audio_duration_seconds'])

        # Generate a title if we have transcription
        if result['transcription'] and len(result['transcription']) > 10:
            result['title'] = _generate_incognito_title(result['transcription'], user)

        return result

    except Exception as e:
        incognito_log.error(f"[Incognito] Transcription failed: {describe_error(e)}")
        # FFmpeg's output names its build and the temp path (#482): the
        # response gets a fixed message instead.
        if isinstance(e, FFmpegNotFoundError):
            result['error'] = 'Audio conversion tool (FFmpeg) not found on server.'
            result['error_code'] = 'audio_converter_missing'
        elif isinstance(e, FFmpegTimeoutError):
            result['error'] = 'Audio conversion timed out.'
            result['error_code'] = 'audio_conversion_timeout'
        elif isinstance(e, FFmpegError):
            result['error'] = AUDIO_DECODE_FAILED_MESSAGE
            result['error_code'] = 'audio_decode_failed'
        elif isinstance(e, TranscriptionNotConfigured):
            # The text names the cause and holds no upstream detail.
            result['error'] = str(e)
            result['error_type'] = 'configuration'
        else:
            # The service's own text can carry upstream detail. The answer is
            # the plain explanation a failed job shows for a known kind of
            # error, and a fixed message otherwise.
            from src.utils.error_formatting import format_error_for_user
            formatted = format_error_for_user(str(e))
            known = formatted['is_known'] or formatted['type'] != 'unknown'
            result['error'] = formatted['message'] if known else 'The transcription could not be completed.'
            result['error_type'] = formatted['type']
        result['processing_time_seconds'] = int(time.time() - start_time)
        return result

    finally:
        # Delete the derived temp files (extracted/converted audio) this
        # function created. The original upload temp is owned and removed by
        # the route's finally; we must never delete `filepath` here.
        for _tmp in _incognito_derived_files:
            if _tmp and _tmp != filepath:
                try:
                    if os.path.exists(_tmp):
                        os.remove(_tmp)
                        incognito_log.info(f"[Incognito] Derived temp file deleted: {_tmp}")
                except OSError as _e:
                    incognito_log.error(f"[Incognito] Failed to delete derived temp file {_tmp}: {describe_error(_e)}")


def _record_incognito_transcription_usage(user, connector, audio_path, duration_seconds):
    """Count an incognito transcription against the user's monthly budget.

    The same daily usage row as an ordinary transcription: user id, date,
    connector, model, seconds, cost and request count. The row holds no
    title, no filename, no content and no recording id.
    """
    user_id = getattr(user, 'id', None)
    if not user_id:
        return
    try:
        duration = duration_seconds
        if (not duration or duration <= 0) and chunking_service and audio_path and os.path.exists(audio_path):
            duration = chunking_service.get_audio_duration(audio_path)
        if not duration or duration <= 0:
            incognito_log.warning("[Incognito] Could not determine audio duration for usage tracking")
            return
        connector_type = getattr(connector, 'PROVIDER_NAME', None) or type(connector).__name__
        transcription_tracker.record_usage(
            user_id=user_id,
            connector_type=connector_type,
            audio_duration_seconds=int(duration),
            model_name=getattr(connector, 'model', None) or connector_type,
        )
        incognito_log.info(f"[Incognito] Recorded transcription usage: {int(duration)}s for user {user_id}")
    except Exception as e:
        incognito_log.warning(f"[Incognito] Failed to record transcription usage: {describe_error(e)}")


def _generate_incognito_title(transcription_text, user=None):
    """Generate a title for incognito recording without database storage."""
    if not llm_config.is_configured('text'):
        return "Incognito Recording"

    try:
        # Get formatted text for LLM
        formatted_text = format_transcription_for_llm(transcription_text)
        # Limit text for title generation
        # Same transcript limit as the stored title (admin setting, #412).
        _limit = SystemSetting.get_setting('transcript_length_limit', 30000)
        limited_text = formatted_text if _limit == -1 else formatted_text[:_limit]

        # Get user language preference
        user_output_language = user.output_language if user else None
        # Incognito recordings have no tags or folder, so only the user,
        # admin and shipped levels apply.
        title_instructions, _ = user_title_instructions(user)

        system_message_content, prompt_text = build_title_prompt(
            limited_text,
            title_instructions,
            user_output_language,
            False,
        )

        # Counted against the user's monthly token budget, as for a stored
        # recording: the usage row holds numbers and the model name only.
        completion = call_llm_completion(
            messages=[
                {"role": "system", "content": system_message_content},
                {"role": "user", "content": prompt_text}
            ],
            temperature=get_temperature('title'),
            # Match the main title-generation path so reasoning-model users
            # have a single knob (TITLE_MAX_TOKENS) that covers both flows.
            max_tokens=int(os.environ.get("TITLE_MAX_TOKENS", "5000")),
            user_id=getattr(user, 'id', None),
            operation_type='title_generation'
        )

        raw_response = completion.choices[0].message.content
        title = clean_llm_response(raw_response) if raw_response else None

        if title and len(title.strip()) > 0:
            return title.strip()

    except Exception as e:
        incognito_log.warning(f"[Incognito] Title generation failed: {describe_error(e)}")

    return "Incognito Recording"


def generate_incognito_summary(transcription_text, user=None):
    """Generate a summary for incognito recording without database storage.

    Raises TokenBudgetExceeded when the user's monthly token budget is used up.
    """
    if not llm_config.is_configured('text'):
        return None

    try:
        # Get formatted text for LLM
        formatted_text = format_transcription_for_llm(transcription_text)

        # Get configurable transcript length limit
        transcript_limit = SystemSetting.get_setting('transcript_length_limit', 30000)
        if transcript_limit == -1:
            transcript_text = formatted_text
        else:
            transcript_text = formatted_text[:transcript_limit]

        # Get user preferences
        user_output_language = user.output_language if user else None
        user_summary_prompt = user.summary_prompt if user else None

        # Determine summarization instructions
        if user_summary_prompt:
            summarization_instructions = user_summary_prompt
        else:
            admin_default_prompt = SystemSetting.get_setting('admin_default_summary_prompt', None)
            if admin_default_prompt:
                summarization_instructions = admin_default_prompt
            else:
                from src.config.prompts import DEFAULT_SUMMARY_PROMPT
                summarization_instructions = DEFAULT_SUMMARY_PROMPT

        system_message_content, prompt_text = build_incognito_summary_prompt(
            transcript_text,
            summarization_instructions,
            user_output_language,
        )

        incognito_log.info(f"[Incognito] Generating summary...")

        # Counted against the user's monthly token budget, as for a stored
        # recording: the usage row holds numbers and the model name only.
        completion = call_llm_completion(
            messages=[
                {"role": "system", "content": system_message_content},
                {"role": "user", "content": prompt_text}
            ],
            temperature=get_temperature('summary'),
            max_tokens=int(os.environ.get("SUMMARY_MAX_TOKENS", "3000")),
            user_id=getattr(user, 'id', None),
            operation_type='summarization'
        )

        raw_response = completion.choices[0].message.content
        summary = clean_llm_response(raw_response) if raw_response else None

        if summary:
            incognito_log.info(f"[Incognito] Summary generated: {len(summary)} characters")
            return summary

    except TokenBudgetExceeded:
        incognito_log.warning(f"[Incognito] Token budget exceeded for user {getattr(user, 'id', None)}")
        raise
    except Exception as e:
        incognito_log.warning(f"[Incognito] Summary generation failed: {describe_error(e)}")

    return None


def translate_transcription_task(app_context, recording_id, user_id=None, target_language=None, params=None,
                                 progress=None, **kwargs):
    """Translate a recording's transcription (job wrapper entry point)."""
    from src.services.transcription_translation import translate_transcription

    with app_context:
        from src.database import db
        from src.models import Recording

        recording = db.session.get(Recording, recording_id)
        if recording is None:
            raise ValueError(f"Recording {recording_id} not found")

        uid = user_id
        lang = target_language
        if isinstance(params, dict):
            if uid is None:
                uid = params.get('user_id', params.get('userId'))
            if lang is None:
                lang = params.get('target_language', params.get('targetLanguage', params.get('language')))
        if uid is None:
            uid = getattr(recording, 'user_id', None)
        if lang is None:
            try:
                from src.services.transcription_translation import _resolve_target_language

                lang = _resolve_target_language(uid, None)
            except Exception:
                lang = None
        if not lang:
            lang = 'English'

        translate_transcription(recording, user_id=uid, target_language=lang, progress=progress)
        return recording.id


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_INTERNAL_SHARING',
    'PREFIX_CACHE_OPTIMIZED_PROMPTS',
    'TEXT_MODEL_CACHE_BREAKPOINTS',
    'MATCH_SPEAKERS_ACROSS_CHUNKS',
    'TRANSCRIPT_CORRECTIONS',
    'VIDEO_RETENTION',
    'VIDEO_PASSTHROUGH_ASR',
)
