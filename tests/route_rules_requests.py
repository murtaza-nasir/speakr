"""The requests of the route rule tests (tests/test_route_rules.py): the body with which each route succeeds."""
import json

from tests.meeting_bot_support import vexa_headers
from tests.route_rules_support import NATIVE_REDIRECT, PASSWORD, SEGMENTS, VERIFIER, WAV

UPLOAD = {"files": {"file": (WAV, "a.wav")}}
RECS = {"recording_ids": ["{recording}"]}
TEMPLATE = {"name": "n", "template": "{{ai_title}}"}
TAG = {"name": "new", "naming_template_id": "{naming_template}", "export_template_id": "{export_template}"}
LLM_MODEL = {"label": "m", "base_url": "https://llm.example.com/v1", "model_name": "m", "api_key": "k"}
ASR_MODEL = {"label": "m", "connector": "openai_whisper", "config": {"api_key": "k", "model": "whisper-1"}}
ACCOUNT = {"username": "someone", "email": "someone@local.test"}


def _signed_webhook(ids):
    """A signed message of the meeting bot service about the bot of the user."""
    body = json.dumps({"event_type": "meeting.status_change",
                       "data": {"meeting": {"id": ids["user"]}, "status_change": {"new_status": "completed"}}}).encode()
    return {"data": body, "headers": vexa_headers(body, "bot-secret")}


# The body with which the route succeeds for the owner of the rows it names
# (for the administrator on the admin routes). "{tag}" is the id of a row of
# estate(); url replaces the default value of a parameter of the address. A
# route that is not listed is asked without a body.
REQUESTS = {
    "admin.admin_add_user": {"json": {**ACCOUNT, "password": PASSWORD}},
    "admin.admin_update_user": {"json": {"monthly_token_budget": 5}},
    "admin.admin_update_setting": {"json": {"key": "max_file_size_mb", "value": "100", "setting_type": "integer"}},
    "admin.admin_jobs_bulk": {"json": {"action": "delete", "ids": ["{job_done}"]}},
    "admin.admin_jobs_clear": {"json": {"status": "failed"}},
    "admin.admin_job_retry": {"url": {"job_id": "{job_failed}"}},
    "admin.admin_job_cancel": {"url": {"job_id": "{job_queued}"}},
    "admin.admin_job_delete": {"url": {"job_id": "{job_done}"}},
    "admin.admin_set_llm_temperatures": {"json": {"values": {"summary": 0.4}}},
    "admin.admin_create_llm_model": {"json": LLM_MODEL},
    "admin.admin_update_llm_model": {"json": {"label": "Renamed"}},
    "admin.admin_probe_llm_configuration": {"json": {"base_url": "https://llm.example.com/v1", "api_key": "k"}},
    "admin.admin_create_asr_model": {"json": ASR_MODEL},
    "admin.admin_update_asr_model": {"json": {"label": "Renamed"}},
    "admin.admin_set_asr_default": {"json": {"profile_id": "{asr_profile}"}},
    "admin.admin_test_asr_config": {"json": {"profile_id": "{asr_profile}"}},
    "admin.admin_discover_asr_models": {"json": {"profile_id": "{asr_profile}"}},
    "admin.admin_job_retry_now": {"url": {"job_id": "{job_waiting}"}},
    "admin.admin_process_recordings_for_inquire": {"json": {}},
    "admin.admin_update_auto_process_config": {"json": {"enabled": False}},
    "admin.admin_assign_llm_model": {"json": {"model_id": None}, "url": {"role": "text"}},
    "admin.admin_revert_llm_assignment": {"url": {"role": "text"}},
    "admin.admin_user_default_accounts": {"url": {"key": "default_ui_theme"}},
    "api_v1.add_external_ref": {"json": {"system": "crm", "kind": "deal", "ref": "9"}},
    "api_v1.replace_external_refs": {"query": {"system": "crm"}, "json": {"external_refs": [{"system": "crm", "kind": "deal", "ref": "9"}]}},
    "api_v1.add_tags_to_recording": {"json": {"tag_ids": ["{tag}"]}},
    "api_v1.replace_recording_tags": {"json": {"tag_ids": ["{tag}"]}},
    "api_v1.remove_tag_from_recording": {"url": {"tag_id": "{tag2}"}},
    "api_v1.assign_speakers": {"json": {"speaker_map": {"SPEAKER_00": {"name": "Carl"}}}},
    "api_v1.batch_delete_recordings": {"json": RECS},
    "api_v1.batch_transcribe_recordings": {"json": RECS},
    "api_v1.batch_update_recordings": {"json": {**RECS, "updates": {"add_tag_ids": ["{tag}"], "is_inbox": False,
                                                                     "folder_id": "{folder}"}}},
    "api_v1.chat_with_recording": {"json": {"message": "What?"}},
    "api_v1.create_folder": {"json": {**TAG, "parent_id": "{folder}"}},
    "api_v1.update_folder": {"json": TAG},
    "api_v1.create_speaker": {"json": {"name": "New"}},
    "api_v1.update_speaker": {"json": {"name": "Renamed"}},
    "api_v1.create_tag": {"json": TAG},
    "api_v1.update_tag": {"json": TAG},
    "api_v1.create_public_share": {"json": {}, "url": {"recording_id": "{recording2}"}},
    "api_v1.exchange_sso_token": {"json": {"name": "app"}},
    "api_v1.identify_voices": {"json": {"embeddings": {"a": [1.0, 0.0, 0.0, 0.0]}}},
    "api_v1.inquire_v1": {"json": {"question": "What?", "filters": {"tag_ids": ["{tag}"]}}},
    "api_v1.replace_notes": {"json": {"notes": "new"}},
    "api_v1.replace_summary": {"json": {"summary": "new"}},
    "api_v1.search_recordings_v1": {"query": {"q": "budget"}},
    "api_v1.list_recording_changes": {"query": {}},
    "api_v1.update_auto_summarization": {"json": {"enabled": False}},
    "api_v1.update_recording": {"json": {"title": "New title", "folder_id": "{folder}", "is_inbox": False}},
    "api_v1.upload_from_asr_voice_recorder": {"form": {"secret": "{secret}"}},
    "api_v1.upload_recording": UPLOAD,
    "api_v1.v1_create_inquire_session": {"json": {"session_name": "n", "filter_tags": ["{tag}"],
                                                   "filter_recording_ids": ["{recording}"]}},
    "api_v1.v1_create_internal_share": {"json": {"user_id": "{target}"}},
    "api_v1.v1_update_internal_share": {"json": {"can_edit": True}},
    "api_v1.v1_create_template": {"json": TEMPLATE},
    "api_v1.v1_update_template": {"json": TEMPLATE, "url": {"template_id": "{transcript_template}"}},
    "api_v1.v1_delete_template": {"url": {"template_id": "{transcript_template}"}},
    "api_v1.v1_create_token": {"json": {"name": "n"}},
    "api_v1.v1_delete_job": {"url": {"job_id": "{job_done}"}},
    "api_v1.v1_retry_job": {"url": {"job_id": "{job_failed}"}},
    "api_v1.v1_mark_notifications_read": {"json": {"ids": ["{notification}"]}},
    "api_v1.v1_merge_recordings": {"json": {"recording_ids": ["{recording}", "{recording2}"]}},
    "api_v1.v1_merge_speakers": {"json": {"target_id": "{speaker}", "source_ids": ["{speaker2}"]}},
    "api_v1.v1_native_password_login": {"json": {"username": "{username}", "password": "{password}"}},
    "api_v1.v1_native_sso_exchange_code": {"json": {"code": "{sso_code}", "code_verifier": VERIFIER,
                                                    "redirect_uri": NATIVE_REDIRECT}},
    "api_v1.v1_reset_recording_status": {"url": {"recording_id": "{stuck}"}},
    "api_v1.v1_save_preferences": {"json": {"dark_mode": True}},
    "api_v1.v1_search_users": {"query": {"q": "zz"}},
    "api_v1.v1_translate_transcript": {"json": {"target_language": "de"}},
    "api_v1.v1_update_current_user": {"json": {"name": "New name"}},
    "api_v1.v1_update_transcript": {"json": {"transcription": "Edited."}},
    "api_v1.v1_upload_attachment": UPLOAD,
    "attachments.upload_attachment": UPLOAD,
    "auth.account": {"form": {"user_name": "New name"}},
    "chats.list_chats": {},
    "chats.create_chat": {"json": {"kind": "recording", "recording_id": "{recording}"}},
    "chats.get_chat": {},
    "chats.update_chat": {"json": {"title": "Renamed"}},
    "chats.delete_chat": {},
    "chats.send_message": {"json": {"message": "What?", "client_message_id": "client-id-0001"}},
    "chats.stop_message": {"json": {"message_id": "{chat_message}"}},
    "chats.import_chats": {"json": {"chats": [{"recording_id": "{recording}", "messages": [
        {"role": "user", "content": "What?"}, {"role": "assistant", "content": "Hello."}]}]}},
    "auth.change_password": {"form": {"current_password": "{password}", "new_password": PASSWORD + "2",
                                      "confirm_password": PASSWORD + "2"}},
    "auth.forgot_password": {"form": {"email": "{email}"}},
    "auth.login": {"form": {"email": "{email}", "password": "{password}"}},
    "auth.record_timezone": {"json": {"timezone": "Europe/Berlin"}},
    "auth.reset_password": {"form": {"password": PASSWORD + "3", "confirm_password": PASSWORD + "3"},
                            "url": {"token": "{reset_token}"}},
    "auth.verify_email": {"url": {"token": "{verify_token}"}},
    "auth.register": {"form": {**ACCOUNT, "password": PASSWORD, "confirm_password": PASSWORD}},
    "auth.resend_verification": {"form": {"email": "{email}"}},
    "auth.update_auto_speaker_labelling": {"json": {"enabled": True}},
    "auth.update_auto_summarization": {"json": {"enabled": False}},
    "export_templates.apply_filename_template": {"json": {}},
    "export_templates.create_export_template": {"json": TEMPLATE},
    "export_templates.update_export_template": {"json": TEMPLATE, "url": {"template_id": "{export_template}"}},
    "export_templates.delete_export_template": {"url": {"template_id": "{export_template}"}},
    "initial_prompt_templates.create_initial_prompt_template": {"json": TEMPLATE},
    "initial_prompt_templates.update_initial_prompt_template": {"json": TEMPLATE,
                                                                "url": {"template_id": "{prompt_template}"}},
    "initial_prompt_templates.delete_initial_prompt_template": {"url": {"template_id": "{prompt_template}"}},
    "naming_templates.create_naming_template": {"json": TEMPLATE},
    "naming_templates.get_naming_template": {"url": {"template_id": "{naming_template}"}},
    "naming_templates.test_naming_template": {"json": {}, "url": {"template_id": "{naming_template}"}},
    "naming_templates.update_naming_template": {"json": TEMPLATE, "url": {"template_id": "{naming_template}"}},
    "naming_templates.delete_naming_template": {"url": {"template_id": "{naming_template}"}},
    "naming_templates.set_default_naming_template": {"json": {"template_id": "{naming_template}"}},
    "templates.create_transcript_template": {"json": TEMPLATE},
    "templates.update_transcript_template": {"json": TEMPLATE, "url": {"template_id": "{transcript_template}"}},
    "templates.delete_transcript_template": {"url": {"template_id": "{transcript_template}"}},
    "folders.assign_recording_folder": {"json": {"folder_id": "{folder}"}, "url": {"recording_id": "{recording2}"}},
    "folders.bulk_assign_folder": {"json": {"recording_ids": ["{recording2}"], "folder_id": "{folder}"}},
    "folders.create_folder": {"json": {**TAG, "parent_id": "{folder}"}},
    "folders.create_group_folder": {"json": TAG},
    "folders.update_folder": {"json": TAG},
    "groups.add_team_member": {"json": {"identifier": "{newcomer}", "role": "admin"}},
    "groups.create_team": {"json": {"name": "new group"}},
    "groups.update_team": {"json": {"name": "renamed group"}},
    "groups.update_team_member": {"json": {"role": "admin"}, "url": {"user_id": "{target}"}},
    "groups.remove_team_member": {"url": {"user_id": "{target}"}},
    "inquire.create_inquire_session": {"json": {"session_name": "n", "filter_tags": ["{tag}"],
                                                 "filter_recording_ids": ["{recording}"]}},
    "inquire.download_inquire_conversation": {"json": {"messages": [{"role": "user", "content": "What?"}]}},
    "inquire.inquire_chat": {"json": {"message": "What?", "filter_tags": ["{tag}"]}},
    "inquire.inquire_search": {"json": {"query": "budget", "filter_tags": ["{tag}"]}},
    "meeting_bots.answer_meeting_question": {"json": {"request_id": "{bot_question}", "accept": True}},
    "meeting_bots.detect_meeting_platform": {"json": {"url": "https://zoom.us/j/123456789"}},
    "meeting_bots.save_meeting_bot_preferences": {"json": {"bot_name": "New recorder", "notice": False}},
    "meeting_bots.save_meeting_notes": {"json": {"notes": "new"}},
    "meeting_bots.send_meeting_bot": {"json": {"url": "https://zoom.us/j/123456789", "tag_ids": ["{tag}"],
                                               "folder_id": "{folder}"}},
    "meeting_bots.meeting_bot_webhook": _signed_webhook,
    "meeting_calendar.save_meeting_calendar_settings": {"json": {"mode": "off", "keyword": "new"}},
    "meeting_calendar.set_meeting_calendar_choice": {"json": {"choice": "off"}},
    "notifications.mark_notifications_read": {"json": {"ids": ["{notification}"]}},
    "push.subscribe": {"json": {"endpoint": "https://push.example.com/new", "keys": {"p256dh": "k", "auth": "a"}}},
    "push.unsubscribe": {"json": {"endpoint": "{push_endpoint}"}},
    "live_text.start_live_text": {"json": {}},
    "live_text.chat_live_text": {"json": {"message": "What?"}},
    "live_text.add_live_text_piece": {"data": b"abc", "query": {"start_ms": 0}},
    "recording_sessions.create_session": {"json": {"mime_type": "audio/webm"}},
    "recording_sessions.finalize_session": {"json": {"tag_ids": ["{tag}"], "folder_id": "{folder}"}},
    "recording_sessions.finalize_sliced_upload": {"form": {}, "url": {"session_id": "{sliced}"}},
    "recording_sessions.upload_chunk": {"data": b"abc", "url": {"chunk_index": 2}},
    "recordings.add_tag_to_recording": {"json": {"tag_id": "{tag}"}},
    "recordings.remove_tag_from_recording": {"url": {"tag_id": "{tag2}"}},
    "recordings.reorder_recording_tags": {"json": {"tag_ids": ["{tag2}"]}},
    "recordings.bulk_delete_recordings": {"json": RECS},
    "recordings.bulk_reprocess": {"json": {**RECS, "type": "summary"}},
    "recordings.bulk_toggle": {"json": {**RECS, "field": "highlight", "value": True}},
    "recordings.bulk_update_tags": {"json": {**RECS, "tag_id": "{tag}"}},
    "recordings.cancel_upload_route": {"json": {"client_upload_id": "upload-12345678"}},
    "recordings.chat_incognito": {"json": {"transcription": "Hello.", "message": "What?"}},
    "recordings.chat_with_transcription": {"json": {"recording_id": "{recording}", "message": "What?"}},
    "recordings.delete_job": {"url": {"job_id": "{job_done}"}},
    "recordings.retry_failed_job": {"url": {"job_id": "{job_failed}"}},
    "recordings.download_chat_word": {"json": {"messages": [{"role": "user", "content": "What?"}]}},
    "recordings.generate_incognito_summary_endpoint": {"json": {"transcription": "Hello there, good morning."}},
    "recordings.generate_summary_endpoint": {"json": {}},
    "recordings.get_batch_recording_status": {"json": RECS},
    "recordings.merge_recordings_endpoint": {"json": {"recording_ids": ["{recording}", "{recording2}"]}},
    "recordings.reprocess_summary": {"json": {}},
    "recordings.reprocess_transcription": {"json": {}},
    "recordings.reset_status": {"url": {"recording_id": "{stuck}"}},
    "recordings.save_metadata": {"json": {"id": "{recording}", "title": "New title", "notes": "new"}},
    "recordings.save_summary_prompt_route": {"json": {"target": "tag", "id": "{tag2}", "prompt": "new"}},
    "recordings.share_target": {"files": {"shared_audio": (WAV, "a.wav")}},
    "recordings.translate_transcription": {"json": {"target_language": "de"}},
    "recordings.trim_recording_endpoint": {"json": {"start": 0, "end": 1}},
    "recordings.update_speakers": {"json": {"speaker_map": {"SPEAKER_00": {"name": "Carl"}}}},
    "recordings.update_transcript": {"json": {"transcript_data": SEGMENTS, "speaker_map": {}}},
    "recordings.update_transcription": {"json": {"transcription": "Edited."}},
    "recordings.upload_file": UPLOAD,
    "recordings.upload_incognito": UPLOAD,
    "shares.create_share": {"json": {}, "url": {"recording_id": "{recording2}"}},
    "shares.search_users": {"query": {"q": "zz"}},
    "shares.share_recording_internal": {"json": {"user_id": "{target}"}},
    "shares.update_internal_share": {"json": {"can_edit": True}},
    "shares.update_share": {"json": {"share_summary": False}},
    "speakers.create_speaker": {"json": {"name": "New"}},
    "speakers.get_snippet_audio": {"query": {"start": "0", "duration": "1"}},
    "speakers.merge_speaker_profiles": {"json": {"target_id": "{speaker}", "source_ids": ["{speaker2}"]}},
    "speakers.search_speakers": {"query": {"q": "Ann"}},
    "speakers.update_speaker": {"json": {"name": "Renamed"}},
    "system.save_user_preferences": {"json": {"dark_mode": True}},
    "tags.create_group_tag": {"json": TAG},
    "tags.create_tag": {"json": TAG},
    "tags.update_tag": {"json": TAG},
    "tokens.create_token": {"json": {"name": "n"}},
    "tokens.update_token": {"json": {"name": "renamed"}},
    "webhooks.create_webhook": {"json": {"name": "n", "url": "https://93.184.216.34/x", "events": ["recording.updated"]}},
    "webhooks.update_webhook": {"json": {"name": "renamed"}},
}

# The row a parameter of an address names, unless REQUESTS says otherwise
PARAMETERS = {
    "recording_id": "{recording}", "event_id": "{event}", "tag_id": "{tag}", "folder_id": "{folder}",
    "speaker_id": "{speaker}", "sample_id": "{voice_sample}", "group_id": "{group}", "user_id": "{user}",
    "job_id": "{job_failed}", "webhook_id": "{webhook}", "delivery_id": "{delivery}", "token_id": "{token}",
    "notification_id": "{notification}", "bot_id": "{bot}", "meeting_id": "{meeting}", "ref_id": "{ext_ref}",
    "attachment_id": "{attachment}", "public_id": "{public_id}", "session_id": "{session}", "group": "{join}",
    "live_id": "{live_text}", "number": 1, "version_id": "{version}",
    "label_name": "inbox", "model_id": "{llm_model}", "profile_id": "{asr_profile}", "key": "none", "role": "summary",
    "provider": "vexa", "token": "none", "template_id": "{transcript_template}", "chunk_index": 1, "filename": "manifest.json",
    # share_id is the public link, except on the internal-share routes below
    "share_id": "{share}", "chat_id": "{chat}",
}
for _endpoint in ("shares.revoke_internal_share", "shares.update_internal_share", "api_v1.v1_revoke_internal_share",
                  "api_v1.v1_update_internal_share"):
    REQUESTS.setdefault(_endpoint, {})
    REQUESTS[_endpoint] = {**REQUESTS[_endpoint], "url": {"share_id": "{internal_share}"}}

# Further requests of a route: another kind of row behind the same address
VARIANTS = {}
for _kind, _row in (("initial_prompt", "prompt_template"), ("export", "export_template"), ("naming", "naming_template")):
    for _endpoint, _body in (("v1_create_template", {"json": TEMPLATE}), ("v1_list_templates", {}),
                             ("v1_update_template", {"json": TEMPLATE, "url": {"template_id": f"{{{_row}}}"}}),
                             ("v1_delete_template", {"url": {"template_id": f"{{{_row}}}"}})):
        VARIANTS.setdefault(f"api_v1.{_endpoint}", []).append({**_body, "query": {"kind": _kind}})
for _endpoint, _parameter in (("tags.update_tag", "tag"), ("tags.delete_tag", "tag"), ("api_v1.update_tag", "tag"),
                              ("api_v1.delete_tag", "tag"), ("folders.update_folder", "folder"),
                              ("folders.delete_folder", "folder"), ("api_v1.update_folder", "folder"),
                              ("api_v1.delete_folder", "folder")):
    VARIANTS[_endpoint] = [{**REQUESTS.get(_endpoint, {}), "url": {f"{_parameter}_id": f"{{group_{_parameter}}}"}}]
VARIANTS["auth.account"] = [{"form": {"summary_prompt": "new", "summary_include_timestamps": "on",
                                      "summary_timestamp_template_id": "{transcript_template}"}},
                            {"form": {"sign_out_everywhere": "true"}}]
_PLACED = {**UPLOAD, "form": {"tag_ids[0]": "{tag}", "folder_id": "{folder}"}}
VARIANTS["recordings.upload_file"] = VARIANTS["api_v1.upload_recording"] = [_PLACED]
VARIANTS["recordings.save_summary_prompt_route"] = [{"json": {"target": "folder", "id": "{folder}", "prompt": "new"}}]
for _endpoint in ("recordings.merge_recordings_endpoint", "api_v1.v1_merge_recordings"):
    VARIANTS[_endpoint] = [{"json": {"recording_ids": ["{recording2}", "{recording3}"]}}]
VARIANTS["api_v1.v1_create_token"] = [{"json": {"name": "n", "scopes": ["account"]}}]
# A tag that shares: put on a recording that is not shared by it yet, and taken off
for _endpoint, _body in (("recordings.add_tag_to_recording", {"tag_id": "{group_tag}"}),
                         ("api_v1.add_tags_to_recording", {"tag_ids": ["{group_tag}"]})):
    VARIANTS[_endpoint] = [{"json": _body, "url": {"recording_id": "{recording2}"}}]
for _endpoint in ("recordings.remove_tag_from_recording", "api_v1.remove_tag_from_recording"):
    VARIANTS[_endpoint] = [{"url": {"tag_id": "{group_tag}"}}]
VARIANTS["recordings.reorder_recording_tags"] = [{"json": {"tag_ids": ["{group_tag}", "{tag2}"]}}]
# One wish at a time: a body with several is refused for the first
for _endpoint in ("tags.create_tag", "api_v1.create_tag", "folders.create_folder", "api_v1.create_folder"):
    VARIANTS[_endpoint] = [{"json": {"name": "shared", "group_id": "{group}"}},
                           {"json": {"name": "short", "retention_days": 1}}]
for _endpoint in ("tags.update_tag", "api_v1.update_tag", "folders.update_folder", "api_v1.update_folder"):
    VARIANTS[_endpoint] += [{"json": {"group_id": "{group}"}}, {"json": {"retention_days": 1}}]
