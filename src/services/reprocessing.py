"""Queue a transcription or summary again: the one way every route does it.

Before #412 the web routes, API v1 (single and batch) and the bulk action each
had their own copy: some cleared the old transcript, summary and events and
some did not, and the API skipped the status, audio and transcription checks.
Every reprocess path now calls these functions, so the checks, the clearing
and the resolved settings are the same on all of them.

Who may reprocess, and when, is decided here too (reprocess_error), for every
path: the web reprocess and generate-summary routes, the web bulk action, and
API v1 transcribe, summarize and batch transcribe.

- Edit access to the recording is required. A user with view access only is
  refused, and a recording the user cannot see is not found.
- A recording that is processing or waiting to be processed is refused
  (is_processing).
- A bulk or batch request names at most MAX_BATCH_REPROCESS recordings.

The routes keep their own error codes for a missing recording and for a
refusal, and their own response shapes. A bulk or batch request skips a
recording that is refused and names it in the reply with its code.

An edit of the transcript or of the speaker names is refused while the
transcription of this run will replace the stored transcript
(transcript_edit_error).

The work that follows a transcript keeps the access rule of its own route but
is refused on a recording that is processing (is_processing) as well:
speaker identification (view access), title regeneration and translation
(edit access), and the summary that follows an edit. An edit of the
transcript or of the speaker names on a SUMMARIZING recording is saved, so
that the edit is never lost. Its follow-up summary is deferred
(follow_up_summary_after_edit): it is recorded on the recording and queued
when the processing ends (run_deferred_follow_up_summary, called by
finish_processing), and the reply says so in summary_deferred. A summary job
that starts after the edit reads the edited transcript, so it clears the
deferred summary (clear_deferred_follow_up_summary), and a failure, a cancel,
a reset or a new reprocess clears it as well.

Every job a reprocess or an edit queues for a recording (transcription,
summary, follow-up summary, translation) is queued by a function of this
module; tests/test_reprocess_owner.py fails when another module queues one.
tests/test_reprocess_rule.py drives every reprocess route through the same
cases, and tests/test_reprocess_follow_ups.py the work that follows a
transcript.
"""

from src.services.recording_access import is_owner
from src.database import db
from src.models import Event
from src.models.recording_status import IN_PROGRESS_STATUSES

# Statuses of a recording with work under way or waiting
# (src/models/recording_status.py)
PROCESSING_STATUSES = IN_PROGRESS_STATUSES

# Most recordings one bulk or batch reprocess may name
MAX_BATCH_REPROCESS = 50

# The job types queued only by this module. The processing pipeline queues
# the summary and the translation that follow a new transcript itself.
REPROCESS_JOB_TYPES = ('reprocess_transcription', 'reprocess_summary', 'summarize',
                       'translate_transcription')


def is_processing(recording):
    """Whether the recording is being processed or waits to be."""
    return recording.status in PROCESSING_STATUSES


def transcript_edit_error(recording):
    """'transcript_not_ready_for_edit' while an edit of the transcript or of
    the speaker names would be overwritten, else None.

    The transcription of this run replaces the stored transcript when it ends
    (TRANSCRIPT_NOT_READY_STATUSES). Every route that edits a transcript or
    its speaker names asks this after its access check and answers 400 with
    the key. A recording that is SUMMARIZING may be edited; the summary the
    edit asks for is deferred (follow_up_summary_after_edit).
    """
    from src.models.recording_status import TRANSCRIPT_NOT_READY_STATUSES
    return 'transcript_not_ready_for_edit' if recording.status in TRANSCRIPT_NOT_READY_STATUSES else None


def reprocess_error(recording, user, denied_key='recording_reprocess_denied',
                    missing_key='recording_not_found'):
    """None when user may reprocess recording now, else (error key, HTTP status).

    recording may be None (an id that matched nothing). denied_key and
    missing_key are the route's own codes for a refusal and a recording the
    user cannot see.
    """
    from src.services.recording_access import NOT_FOUND, REPROCESS, decide
    refused = decide(user, recording, REPROCESS)
    if refused == NOT_FOUND:
        return missing_key, 404
    if refused:
        return denied_key, 403
    if is_processing(recording):
        return 'recording_already_processing', 400
    return None


def batch_size_error(recording_ids):
    """The api_error body of a bulk or batch request over the cap, else None.

    The message names the cap (MAX_BATCH_REPROCESS).
    """
    if len(recording_ids) <= MAX_BATCH_REPROCESS:
        return None
    from src.utils.localization import api_error
    return api_error('bulk_reprocess_limit', max=MAX_BATCH_REPROCESS)


class ReprocessError(Exception):
    """A reprocess request that cannot be queued; status is the HTTP status.

    code is a server.apiError key (#477); message is its text in the
    interface language, looked up when read (during the request).
    """

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status

    @property
    def message(self):
        from src.utils.localization import translate
        return translate(f'server.apiError.{self.code}')


def _require_reprocessable(recording, user):
    """Raise ReprocessError when reprocess_error refuses the request."""
    error = reprocess_error(recording, user)
    if error:
        raise ReprocessError(*error)


def queue_transcription_reprocess(recording, user, overrides=None):
    """Clear the transcript, summary and events and queue a new transcription.

    overrides: per-request transcription settings (language, speaker counts,
    hotwords, initial prompt, model); the rest comes from tag, folder, account
    and admin defaults (resolve_transcription_params). The title is generated
    again unless the user typed it (title_source). Returns the job id.
    """
    from src.services.job_queue import job_queue
    from src.services.storage import get_storage_service
    from src.services.transcription_defaults import resolve_transcription_params

    _require_reprocessable(recording, user)
    if recording.audio_deleted_at or not recording.audio_path \
            or not get_storage_service().exists(recording.audio_path):
        raise ReprocessError('reprocess_audio_not_found', 404)

    # Settings first: a lookup that raises after the clearing below has
    # committed leaves a QUEUED recording with no job and no transcript,
    # which nothing can reprocess ("already being processed") or reset.
    params = resolve_transcription_params(recording, overrides or {})
    params['user_id'] = user.id

    # What is cleared below, for a cancel of the job (src/services/job_cancel.py).
    from src.services.job_cancel import snapshot_for_reprocess
    restore_state = snapshot_for_reprocess(recording, 'transcription')

    from src.services.version_history import because
    because(recording, 'transcribe')
    from src.services.ambrose_chats import mark_stale
    with db.session.no_autoflush:
        mark_stale(recording.id, 'transcription')
    recording.transcription = None
    recording.summary = None
    recording.clear_summary_prompt_used()
    clear_deferred_follow_up_summary(recording)
    recording.status = 'QUEUED'
    Event.query.filter_by(recording_id=recording.id).delete()
    from src.services import audit
    audit.record_in_tx('recording.reprocessed', recording=recording, details={'kind': 'transcription'})
    db.session.commit()

    try:
        return job_queue.enqueue(user_id=user.id, recording_id=recording.id,
                                 job_type='reprocess_transcription', params=params,
                                 restore_state=restore_state)
    except Exception as e:
        # Same trap from the other side: the results are gone, so leave the
        # recording FAILED, which the reprocess and reset routes accept.
        db.session.rollback()
        recording = db.session.get(type(recording), recording.id)
        from src.services.recording_outcome import mark_failed
        mark_failed(recording, f'Could not queue reprocessing: {e}')
        db.session.commit()
        raise ReprocessError('reprocess_queue_failed', 503) from e


def summary_prompt_params(custom_prompt=None, prompt_mode='replace', additional_instructions=None):
    """The custom_prompt and custom_prompt_append job parameters of a request.

    custom_prompt replaces the resolved prompt, or is appended to it when
    prompt_mode is 'append'. additional_instructions (#584) are added for
    this run after the prompt that runs, in the words the append mode uses,
    so a replaced prompt can carry them too. Neither given: (None, False),
    and the summary task resolves the prompt as for an automatic summary.
    """
    custom_prompt = custom_prompt.strip() if isinstance(custom_prompt, str) and custom_prompt.strip() else None
    extra = (additional_instructions.strip()
             if isinstance(additional_instructions, str) and additional_instructions.strip() else None)
    mode = (prompt_mode or 'replace').strip().lower() if isinstance(prompt_mode, str) else 'replace'
    if mode not in ('replace', 'append'):
        mode = 'replace'
    if extra:
        if not custom_prompt:
            return extra, True
        if mode == 'append':
            return f"{custom_prompt}\n\n{extra}", True
        # The same wording generate_summary_only_task uses for an appended prompt.
        return f"{custom_prompt}\n\nAdditional context for this recording:\n{extra}", False
    return custom_prompt, bool(custom_prompt) and mode == 'append'


def caller_summary_prompt(recording, user, custom_prompt, append):
    """The prompt of the person who asks for a summary of another user's recording (#584).

    The summary task resolves the owner's prompt. When the caller is not the
    owner and sends no prompt of their own, or sends one to append, their own
    prompt (the tags they can see, then their default) is resolved here and
    passed as the prompt that runs. A prompt the caller sends to replace the
    resolved one is used unchanged.
    """
    if user is None or recording.user_id is None or is_owner(recording, user):
        return custom_prompt, append
    if custom_prompt and not append:
        return custom_prompt, append
    from src.tasks.processing import resolve_summary_instructions
    base, _source = resolve_summary_instructions(recording, user)
    if not custom_prompt:
        return base, False
    # The same wording generate_summary_only_task uses for an appended prompt.
    return f"{base}\n\nAdditional context for this recording:\n{custom_prompt}", False


def summary_prompt_used(recording, user, custom_prompt=None, prompt_mode='replace'):
    """The prompt to store with the summary a request produces, or None.

    The editable form: the prompt of the request without the instructions
    added for one run (additional_instructions, or a prompt sent to append).
    Returns {'prompt', 'source', 'name'}. A replacing prompt is 'custom',
    unless it is the caller's resolved prompt unchanged, which keeps its
    source. Another user's request without a replacing prompt runs that
    user's resolved prompt (caller_summary_prompt), so that one is stored.
    None for the owner without a replacing prompt: the summary task resolves
    the prompt when it runs and stores what it resolved.
    """
    from src.services.summary_prompt import prompt_source, same_prompt
    from src.tasks.processing import resolve_summary_prompt_detail

    text = custom_prompt.strip() if isinstance(custom_prompt, str) and custom_prompt.strip() else None
    mode = (prompt_mode or 'replace').strip().lower() if isinstance(prompt_mode, str) else 'replace'
    replacing = bool(text) and mode != 'append'
    owns = user is None or recording.user_id is None or is_owner(recording, user)
    if not replacing and owns:
        return None
    base, source, supplier = resolve_summary_prompt_detail(recording, user)
    if replacing and not same_prompt(text, base):
        return {'prompt': text, 'source': 'custom', 'name': None}
    kind, name, _key = prompt_source(source, supplier)
    return {'prompt': text if replacing else base, 'source': kind, 'name': name}


def follow_up_summary_params(recording, user):
    """Job parameters of the summary that follows a change of the transcript
    (new speaker names, an edited transcript).

    A custom prompt that produced the current summary in a run of this user
    is run again, so that the new summary has the same form (#584). In every
    other case only the user id is passed and the summary task resolves the
    owner's prompt, as it does after an upload.
    """
    params = {'user_id': user.id}
    stored = (recording.summary_prompt_used or '').strip()
    if (stored and recording.summary_prompt_source == 'custom'
            and recording.summary_prompt_user_id == user.id
            and (recording.summary or '').strip()):
        params.update(
            custom_prompt=recording.summary_prompt_used, custom_prompt_append=False,
            prompt_used={'prompt': recording.summary_prompt_used, 'source': 'custom', 'name': None})
    return params


def queue_summary_reprocess(recording, user, custom_prompt=None, prompt_mode='replace',
                            prompt_variables=None, job_type='reprocess_summary',
                            additional_instructions=None):
    """Clear the summary and events and queue a new summary. Returns the job id.

    custom_prompt, prompt_mode and additional_instructions are read by
    summary_prompt_params. prompt_variables, when given, replace the
    recording's template variables (sanitised as at upload); those of someone
    else than the owner are added to the recording's. job_type is
    'summarize' for the web generate-summary route, which has always queued
    that type.
    """
    from src.services import llm_config
    from src.services.job_queue import job_queue
    from src.utils.error_formatting import is_transcription_error
    from src.utils.prompt_variables import sanitize_variable_values

    _require_reprocessable(recording, user)
    if not recording.transcription or len(recording.transcription.strip()) < 10:
        raise ReprocessError('no_transcription_for_summary', 400)
    if is_transcription_error(recording.transcription):
        raise ReprocessError('summary_blocked_transcription_failed', 400)
    if not llm_config.is_configured('text'):
        raise ReprocessError('summary_llm_not_configured', 503)

    prompt_used = summary_prompt_used(recording, user, custom_prompt, prompt_mode)
    custom_prompt, append = summary_prompt_params(custom_prompt, prompt_mode, additional_instructions)
    custom_prompt, append = caller_summary_prompt(recording, user, custom_prompt, append)
    if prompt_variables is not None:
        values = sanitize_variable_values(prompt_variables)
        if not is_owner(recording, user):
            # The owner's values are not shown to an editor (Recording._for_viewer),
            # so those the editor leaves out stay
            values = {**(recording.prompt_variables or {}), **(values or {})} or None
        recording.prompt_variables = values

    from src.services.job_cancel import snapshot_for_reprocess
    restore_state = snapshot_for_reprocess(recording, 'summary')

    from src.services.version_history import because
    because(recording, 'summarize')
    recording.summary = None
    recording.clear_summary_prompt_used()
    clear_deferred_follow_up_summary(recording)
    Event.query.filter_by(recording_id=recording.id).delete()
    from src.services import audit
    audit.record_in_tx('recording.reprocessed', recording=recording, details={'kind': 'summary'})
    db.session.commit()

    params = {
        'custom_prompt': custom_prompt,
        'custom_prompt_append': append,
        'user_id': user.id,
        # What to store as the prompt of the new summary (summary_prompt_used).
        'prompt_used': prompt_used,
    }
    return job_queue.enqueue(user_id=user.id, recording_id=recording.id, job_type=job_type, params=params,
                             restore_state=restore_state)


def queue_follow_up_summary(recording, user, after_trim=False):
    """Queue the summary that follows an edit of the transcript. Returns the job id.

    New speaker names, an edited transcript and a trim ask for it with
    regenerate_summary. The edit itself checks access; the summary keeps the
    form of the current one (follow_up_summary_params). A recording that is
    processing is refused with ReprocessError (recording_already_processing).
    after_trim: the earlier summaries describe what was cut and are not kept.
    """
    from src.services.job_queue import job_queue
    if is_processing(recording):
        raise ReprocessError('recording_already_processing')
    params = follow_up_summary_params(recording, user)
    if after_trim:
        params['after_trim'] = True
    return job_queue.enqueue(user_id=user.id, recording_id=recording.id, job_type='summarize', params=params)


def follow_up_summary_after_edit(recording, user, after_trim=False):
    """Queue the summary that follows a saved edit, or defer it.

    The edit is committed before this is called and stays saved either way.
    Returns (True, None) when the summary is queued. On a recording that is
    processing the summary is recorded (follow_up_summary_user_id) and
    queued when the processing ends; the return is then (False, body), body
    being the api_error body of summary_follow_up_deferred for the reply
    (summary_deferred).
    """
    try:
        queue_follow_up_summary(recording, user, after_trim)
    except ReprocessError:
        recording.follow_up_summary_user_id = user.id
        db.session.commit()
        from src.utils.localization import api_error
        return False, api_error('summary_follow_up_deferred')
    return True, None


def clear_deferred_follow_up_summary(recording):
    """Drop a deferred follow-up summary; the caller commits.

    Called when a summary job starts (it reads the edited transcript), and on
    a failure, a cancel, a reset or a new reprocess of the recording.
    """
    if recording is not None and recording.follow_up_summary_user_id is not None:
        recording.follow_up_summary_user_id = None


def run_deferred_follow_up_summary(recording_id):
    """Queue the follow-up summary an edit deferred, once the processing has ended.

    Called at the end of finish_processing. Nothing happens without a
    deferred summary. The user who asked must still have edit access, as for
    a trim that waited in the queue; otherwise the summary is dropped. A
    recording that is processing again keeps it for the next end of
    processing. Returns the job id, or None.
    """
    from src.services.recording_access import REPROCESS, can
    from src.models import Recording, User
    recording = db.session.get(Recording, recording_id)
    if recording is None or recording.follow_up_summary_user_id is None:
        return None
    if is_processing(recording):
        return None
    user = db.session.get(User, recording.follow_up_summary_user_id)
    recording.follow_up_summary_user_id = None
    db.session.commit()
    if user is None or not can(user, recording, REPROCESS):
        return None
    return queue_follow_up_summary(recording, user)


def queue_translation(recording, user, target_language=None):
    """Queue a translation of the transcript. Returns the job id.

    target_language None: the job resolves the user's language. The route
    checks access, the transcript and the language first. A recording that
    is processing is refused with ReprocessError (recording_already_processing).
    """
    from src.services import audit
    from src.services.job_queue import job_queue
    if is_processing(recording):
        raise ReprocessError('recording_already_processing')
    params = {'user_id': user.id}
    if target_language:
        params['target_language'] = target_language
    audit.record_in_tx('recording.reprocessed', recording=recording, details={'kind': 'translation'})
    return job_queue.enqueue(user_id=user.id, recording_id=recording.id,
                             job_type='translate_transcription', params=params)
