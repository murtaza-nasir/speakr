"""
Shared speaker identification service.

Provides LLM-based speaker identification from transcript context,
used by both the web UI (recordings.py) and REST API (api_v1.py).
"""

import os
import re
import json
from flask import current_app

# System message for the contextual path, used when prefix caching is off.
CONTEXTUAL_SPEAKER_SYSTEM_MESSAGE = (
    "You assign speakers in a transcript to a fixed list of known people, "
    "using only contextual clues in the dialogue. Your response must be a "
    "single, valid JSON object and must only use names from the provided list."
)


def identify_speakers_from_transcript(transcription_data, user_id, candidate_names=None, recording=None):
    """
    Identify speakers in a transcription using an LLM.

    Args:
        transcription_data: List of transcript segments (already parsed JSON).
        user_id: Current user's ID (for token tracking).
        candidate_names: Optional list of the user's saved speaker-profile names.
            When provided (contextual auto-labelling for connectors that return
            no voice embeddings), the model may only assign these exact names or
            an empty string, and the prompt switches to a prefix-cache-friendly
            transcript-first layout with an admin-editable guidance suffix.
        recording: Optional recording the transcript belongs to. What a meeting
            bot reported about its participants is added to the prompt as a hint
            to check (services/meeting_speaker_hints.py).

    Returns:
        dict mapping original speaker labels to identified names.
        Values are empty string "" for unidentified speakers.

    Raises:
        ValueError: If LLM API key is not configured.
        Exception: On LLM call failure.
    """
    from src.services.llm import call_llm_completion
    from src.utils import safe_json_loads
    from src.models import SystemSetting

    # Extract unique speakers in order of appearance
    seen_speakers = set()
    unique_speakers = []
    for segment in transcription_data:
        speaker = segment.get('speaker')
        if speaker and speaker not in seen_speakers:
            seen_speakers.add(speaker)
            unique_speakers.append(speaker)

    if not unique_speakers:
        return {}

    # Normalize all labels to SPEAKER_XX format for the LLM
    speaker_to_label = {}
    for idx, speaker in enumerate(unique_speakers):
        speaker_to_label[speaker] = f'SPEAKER_{str(idx).zfill(2)}'

    # Create temporary transcript with normalized labels
    formatted_lines = []
    for segment in transcription_data:
        original_speaker = segment.get('speaker')
        label = speaker_to_label.get(original_speaker, 'Unknown Speaker')
        sentence = segment.get('sentence', '')
        formatted_lines.append(f"[{label}]: {sentence}")
    formatted_transcription = "\n".join(formatted_lines)

    speaker_labels = list(speaker_to_label.values())

    current_app.logger.info(f"[Auto-Identify] Formatted transcript: {len(formatted_transcription)} characters")
    current_app.logger.debug(f"[Auto-Identify] Formatted transcript (first 500 chars): {formatted_transcription[:500]}")
    current_app.logger.info(f"[Auto-Identify] Speaker labels: {speaker_labels}")

    # Apply configurable transcript length limit
    transcript_limit = SystemSetting.get_setting('transcript_length_limit', 30000)
    if transcript_limit == -1:
        transcript_text = formatted_transcription
    else:
        transcript_text = formatted_transcription[:transcript_limit]

    # Optional candidate constraint: when the caller supplies the user's saved
    # speaker profiles (contextual auto-labelling for connectors that return no
    # voice embeddings), the model may only assign those exact names. The prompt
    # is laid out transcript-first with the editable guidance + candidate list as
    # the trailing suffix, so it stays prefix-cache friendly and only the suffix
    # is admin-editable (see DEFAULT_CONTEXTUAL_SPEAKER_PROMPT).
    candidates = [str(name).strip() for name in (candidate_names or []) if str(name).strip()]

    meeting_hints = ''
    if recording is not None:
        from src.services.meeting_speaker_hints import prompt_text
        meeting_hints = prompt_text(recording, speaker_to_label)
        if meeting_hints:
            meeting_hints += "\n\n"

    if candidates:
        from src.config.prompts import DEFAULT_CONTEXTUAL_SPEAKER_PROMPT
        from src.tasks.processing import prefix_cache_flags
        from src.transcription_prompts import build_transcript_prompt_parts

        guidance = SystemSetting.get_setting(
            'admin_default_contextual_speaker_prompt', DEFAULT_CONTEXTUAL_SPEAKER_PROMPT
        ) or DEFAULT_CONTEXTUAL_SPEAKER_PROMPT

        # Everything after the transcript. The concrete candidate list, the
        # speaker labels, and the strict JSON contract are code-controlled so an
        # admin edit to `guidance` cannot break the output format or the
        # exact-name constraint.
        suffix = (
            f"{guidance}\n\n"
            f"Known speaker profiles you may assign: {', '.join(candidates)}\n"
            f"Speakers to identify: {', '.join(speaker_labels)}\n\n"
            f"{meeting_hints}"
            "Respond with a single JSON object whose keys are the speaker labels and whose "
            "values are the assigned profile name (copied exactly from the list above) or an "
            'empty string "" when no profile clearly matches.\n\n'
            "Example format:\n"
            "{\n"
            '  "SPEAKER_01": "Jane Smith",\n'
            '  "SPEAKER_03": ""\n'
            "}\n\n"
            "JSON Response:\n"
        )
        # This path applies its answer without anybody checking it.
        if meeting_hints:
            suffix = suffix.replace(meeting_hints, meeting_hints.rstrip() + (
                " This information alone is no reason to assign a profile.\n\n"), 1)
        # Reuses the shared transcript-first prefix so the layout matches the
        # title/summary calls when prefix caching is enabled; with it off
        # CONTEXTUAL_SPEAKER_SYSTEM_MESSAGE keeps the upstream layout.
        # The flags are read through prefix_cache_flags() like everywhere else.
        # The prompt stays one string here: this call never carried a cache
        # breakpoint, so the second flag is not passed on.
        prefix_cache_optimized, _cache_breakpoints = prefix_cache_flags()
        system_msg, prompt = build_transcript_prompt_parts(
            transcript_text,
            suffix,
            prefix_cache_optimized,
            system_message=CONTEXTUAL_SPEAKER_SYSTEM_MESSAGE,
        )
    else:
        prompt = f"""Analyze the following conversation transcript and identify the names of the speakers based on the context and content of their dialogue.

The speakers that need to be identified are: {', '.join(speaker_labels)}

Look for clues in the conversation such as:
- Names mentioned by other speakers when addressing someone
- Self-introductions or references to their own name
- Context clues about roles, relationships, or positions
- Any direct mentions of names in the dialogue

Here is the complete conversation transcript:

{transcript_text}

Based on the conversation above, identify the most likely real names for the speakers. Pay close attention to how speakers address each other and any names that are mentioned in the dialogue.

{meeting_hints}Respond with a single JSON object where keys are the speaker labels (e.g., "SPEAKER_01") and values are the identified full names. If a name cannot be determined from the conversation context, use an empty string "".

Example format:
{{
  "SPEAKER_01": "Jane Smith",
  "SPEAKER_03": "Bob Johnson",
  "SPEAKER_05": ""
}}

JSON Response:
"""
        system_msg = (
            "You are an expert in analyzing conversation transcripts to identify speakers "
            "based on contextual clues in the dialogue. Analyze the conversation carefully "
            "to find names mentioned when speakers address each other or introduce themselves. "
            "Your response must be a single, valid JSON object containing only the requested "
            "speaker identifications."
        )

    current_app.logger.info("[Auto-Identify] Calling LLM")

    use_schema = os.environ.get('AUTO_IDENTIFY_RESPONSE_SCHEMA', '').strip() in ('1', 'true', 'yes')

    response_content = None
    if use_schema:
        # Build JSON schema response format with constrained keys
        schema_properties = {label: {"type": "string"} for label in speaker_labels}
        schema_response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "speaker_identification",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": schema_properties,
                    "required": speaker_labels,
                    "additionalProperties": False
                }
            }
        }
        schema_prompt = prompt + f"\n\nIMPORTANT: Your JSON response must contain exactly these keys: {', '.join(speaker_labels)}"
        try:
            current_app.logger.info("[Auto-Identify] Trying json_schema response format")
            completion = call_llm_completion(
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": schema_prompt}
                ],
                temperature=0.2,
                response_format=schema_response_format,
                user_id=user_id,
                operation_type='speaker_identification'
            )
            response_content = completion.choices[0].message.content
            current_app.logger.info(
                f"[Auto-Identify] LLM Raw Response (schema mode): {len(response_content or '')} characters")
            current_app.logger.debug(f"[Auto-Identify] LLM Raw Response (schema mode): {response_content}")
        except Exception as schema_err:
            from src.utils.error_text import log_failure
            log_failure(current_app.logger, 'warning',
                        "[Auto-Identify] json_schema mode failed, falling back to json_object", schema_err)
            response_content = None

    if response_content is None:
        completion = call_llm_completion(
            messages=[
                {"role": "system", "content": system_msg},
                {"role": "user", "content": prompt}
            ],
            temperature=0.2,
            response_format={"type": "json_object"},
            user_id=user_id,
            operation_type='speaker_identification'
        )
        response_content = completion.choices[0].message.content
        current_app.logger.info(f"[Auto-Identify] LLM Raw Response: {len(response_content or '')} characters")
        current_app.logger.debug(f"[Auto-Identify] LLM Raw Response: {response_content}")

    identified_map = safe_json_loads(response_content, {})
    current_app.logger.info(f"[Auto-Identify] Parsed identified_map: {len(identified_map or {})} entries")
    current_app.logger.debug(f"[Auto-Identify] Parsed identified_map: {identified_map}")

    # --- Sanitize identified_map ---
    identified_map = _sanitize_identified_map(identified_map, speaker_labels, candidate_names=candidates)
    current_app.logger.debug(f"[Auto-Identify] Sanitized identified_map: {identified_map}")

    # Map back to original speaker labels
    final_speaker_map = {}
    for original_speaker, temp_label in speaker_to_label.items():
        if temp_label in identified_map:
            final_speaker_map[original_speaker] = identified_map[temp_label]

    current_app.logger.info(
        f"[Auto-Identify] Final speaker_map: {sum(1 for v in final_speaker_map.values() if v)} of "
        f"{len(final_speaker_map)} speakers named")
    current_app.logger.debug(f"[Auto-Identify] Final speaker_map: {final_speaker_map}")
    return final_speaker_map


def _sanitize_identified_map(identified_map, speaker_labels, candidate_names=None):
    """
    Clean up LLM output: handle inverted maps, strip commentary,
    clear placeholders, etc.

    When candidate_names is given (contextual auto-labelling), the result is
    constrained to those exact saved names (case-insensitive match) or an empty
    string — the model cannot introduce a name that isn't a saved profile, and
    the generic name-cleanup below is skipped so punctuated saved names like
    "Smith, John" survive intact.
    """
    from src.utils.speaker_labels import is_generic_speaker_label
    speaker_label_re = re.compile(r'^SPEAKER_\d{2}$')

    # Detect inverted map ({name: "SPEAKER_XX"}) and flip it
    if identified_map and all(
        speaker_label_re.match(str(v)) for v in identified_map.values() if v
    ) and not any(speaker_label_re.match(str(k)) for k in identified_map.keys()):
        current_app.logger.warning("[Auto-Identify] Detected inverted map, flipping keys/values")
        identified_map = {v: k for k, v in identified_map.items() if v}

    allowed = {
        str(name).strip().casefold(): str(name).strip()
        for name in (candidate_names or [])
        if str(name).strip()
    }

    sanitized = {}
    for speaker_label, identified_name in identified_map.items():
        # Skip entries whose key isn't a valid SPEAKER_XX label
        if not speaker_label_re.match(str(speaker_label)):
            continue
        if not identified_name or not isinstance(identified_name, str):
            sanitized[speaker_label] = ""
            continue

        name = identified_name.strip()

        # Contextual mode: accept only an exact saved-profile name (preserving
        # its original casing/punctuation), otherwise leave the speaker blank.
        if allowed:
            sanitized[speaker_label] = allowed.get(name.casefold(), "")
            continue

        # Clear generic placeholders
        if name.lower() in ["unknown", "n/a", "not available", "unclear", "unidentified", ""]:
            sanitized[speaker_label] = ""
            continue

        # Clear label-to-label entries (e.g. "SPEAKER_01": "SPEAKER_02")
        if speaker_label_re.match(name):
            sanitized[speaker_label] = ""
            continue

        # Strip parenthetical content: "John (the host)" -> "John"
        name = re.sub(r'\s*\([^)]*\)', '', name).strip()

        # Take first name segment before comma, semicolon, or slash
        name = re.split(r'[,;/]', name)[0].strip()

        # Collapse whitespace
        name = re.sub(r'\s+', ' ', name)

        # Final check: a diarization label in any shape ("Speaker 1",
        # "Unknown Speaker") is not a name; clear it
        if not name or is_generic_speaker_label(name):
            sanitized[speaker_label] = ""
            continue

        # A model may answer with a sentence; the columns hold 100 (#636).
        from src.utils.speaker_labels import clip_speaker_name
        sanitized[speaker_label] = clip_speaker_name(name)

    return sanitized


def apply_contextual_auto_labels(recording, user, identified_speakers=()):
    """Opt-in contextual speaker labelling for speakers without a voice match.

    Called from the transcription pipeline when the user has enabled auto
    speaker labelling and the recording has no voice embeddings (so the
    embedding matcher cannot run), or has vectors computed on this server and
    speakers the voice match left unnamed. Asks the LLM to map the diarized speaker labels to
    the user's saved speaker profiles, constrained to those exact names, applies
    the accepted matches to the transcription, and creates representative
    snippets for the matched speakers. Returns the applied {SPEAKER_XX: name}
    map (empty dict when nothing was applied). Never raises: any failure is
    logged and swallowed so it cannot fail the transcription.

    identified_speakers holds the names voices of this recording already
    have: from the transcription service, or from the voice match. Such a
    speaker keeps the name, and the name is not offered for the anonymous
    speakers.
    """
    if not user.auto_speaker_labelling or not recording.transcription:
        return {}

    from src.models import Speaker
    from src.services.speaker_embedding_matcher import apply_speaker_names_to_transcription
    from src.services.speaker_snippets import create_speaker_snippets

    from src.utils.speaker_labels import is_real_speaker_name
    candidates = [
        speaker.name
        for speaker in Speaker.query.filter_by(user_id=user.id).order_by(Speaker.name.asc()).all()
        if is_real_speaker_name(speaker.name)
    ]
    if not candidates:
        current_app.logger.info(
            "[Auto-Identify] User %s has no saved speaker profiles; skipping contextual labelling",
            user.id,
        )
        return {}

    try:
        transcription_data = json.loads(recording.transcription)
    except (json.JSONDecodeError, TypeError):
        current_app.logger.warning(
            "[Auto-Identify] Recording %s transcription is not parseable JSON; skipping", recording.id
        )
        return {}
    if not isinstance(transcription_data, list):
        return {}

    if identified_speakers and all(s.get('speaker') in identified_speakers for s in transcription_data):
        return {}

    # A name the service gave to one voice is not offered for another voice,
    # so two speakers of a recording cannot end with the same name.
    given = {str(name).strip().casefold() for name in identified_speakers or ()}
    candidates = [name for name in candidates if name.strip().casefold() not in given]
    if not candidates:
        current_app.logger.info(
            "[Auto-Identify] Every saved speaker profile of user %s is already named in recording %s; "
            "skipping contextual labelling", user.id, recording.id,
        )
        return {}

    # Tells this recording from a later upload that received its id.
    loaded_created_at = getattr(recording, "created_at", None)
    try:
        speaker_map = identify_speakers_from_transcript(
            transcription_data, user.id, candidate_names=candidates, recording=recording
        )
    except Exception as error:
        from src.utils.error_text import log_failure
        log_failure(current_app.logger, 'warning',
                    f"[Auto-Identify] Contextual identification failed for recording {recording.id}", error)
        return {}

    from src.tasks.processing import _recording_deleted
    if _recording_deleted(recording.id, loaded_created_at):
        # Deleted, or its id given to a new upload, during the LLM call.
        current_app.logger.info(
            "[Auto-Identify] Recording %s was deleted during speaker identification", recording.id
        )
        return {}

    speaker_map = {label: name for label, name in speaker_map.items() if name and label not in identified_speakers}
    if not speaker_map:
        current_app.logger.info(
            "[Auto-Identify] No saved speaker matched recording %s contextually", recording.id
        )
        return {}

    if not apply_speaker_names_to_transcription(recording, speaker_map):
        return {}

    try:
        snippet_map = {label: {"name": name, "isMe": False} for label, name in speaker_map.items()}
        create_speaker_snippets(recording.id, snippet_map)
    except Exception as error:
        # Snippets are a convenience; a failure here must not undo the labelling.
        current_app.logger.warning(
            "[Auto-Identify] Could not create snippets for recording %s: %s", recording.id, error
        )

    current_app.logger.info(
        "[Auto-Identify] Applied %s contextual speaker matches to recording %s", len(speaker_map), recording.id
    )
    current_app.logger.debug(
        "[Auto-Identify] Contextual speaker matches of recording %s: %s", recording.id, speaker_map
    )
    return speaker_map
