"""Every API v1 and webhook route declares its token scope (mailr spec G1).

Scoped tokens are refused on any route without require_scope, so a new route
that forgets one is unusable for scoped tokens; this test fails first, with
the endpoint named. The table is the scope design: change it deliberately.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app

EXPECTED = {
    "read": {"get_openapi_spec", "get_docs", "get_stats", "get_current_user", "list_recordings", "list_recording_changes", "list_live_texts", "get_live_text", "search_recordings_v1", "list_external_refs", "get_recording",
             "get_transcript", "get_summary", "get_notes", "get_recording_status", "list_tags", "list_folders",
             "get_folder", "get_transcription_info", "list_speakers", "get_recording_speakers",
             "get_recording_events", "download_events_ics", "download_audio", "v1_recording_peaks", "v1_list_attachments", "v1_download_attachment", "v1_list_notifications", "v1_list_jobs", "v1_list_templates", "v1_speaker_suggestions", "v1_search_users", "v1_account_usage", "v1_list_inquire_sessions"},
    "share": {"create_public_share", "list_public_shares", "revoke_public_share", "v1_list_internal_shares", "v1_create_internal_share", "v1_update_internal_share", "v1_revoke_internal_share", "v1_shares_overview"},
    "write": {"replace_recording_tags", "add_external_ref", "replace_external_refs", "delete_external_ref", "update_recording", "replace_notes", "replace_summary", "create_tag", "update_tag",
              "add_tags_to_recording", "remove_tag_from_recording", "create_folder", "update_folder",
              "create_speaker", "update_speaker", "assign_speakers", "batch_update_recordings", "v1_update_transcript", "v1_upload_attachment", "v1_mark_notifications_read", "v1_dismiss_notification", "v1_create_template", "v1_update_template", "v1_merge_recordings", "v1_create_inquire_session"},
    "account": {"update_auto_summarization", "v1_list_tokens", "v1_create_token", "v1_revoke_token", "v1_save_preferences", "v1_update_current_user"},
    "upload": {"upload_recording", "upload_from_asr_voice_recorder"},
    "process": {"inquire_v1", "api_regenerate_title", "identify_speakers", "start_transcription", "start_summarization",
                "chat_with_recording", "batch_transcribe_recordings", "v1_translate_transcript", "v1_retry_job", "v1_delete_job", "v1_reset_recording_status", "v1_clear_completed_jobs", "v1_clear_failed_jobs"},
    "delete": {"delete_recording", "delete_recording_audio", "batch_delete_recordings", "delete_tag",
               "delete_folder", "delete_speaker", "v1_delete_attachment", "v1_delete_template", "v1_delete_event",
               "v1_clear_speaker_embeddings"},
    "delete,write": {"v1_merge_speakers"},   # the merged speakers are deleted
    "webhooks": {"list_webhooks", "create_webhook", "get_webhook", "update_webhook", "delete_webhook",
                 "rotate_secret", "test_fire", "list_deliveries", "get_delivery", "replay_delivery"},
    "voice": {"identify_voices"},   # only a token that names the scope; not part of full access (#705)
    "": {"get_current_token", "revoke_current_token", "get_capabilities", "exchange_sso_token"},      # any valid token
    "public": {"get_sso_status", "v1_native_auth_config", "v1_native_password_login", "v1_native_sso_exchange_code"},   # no authentication; a token sent there is ignored
}


def _actual():
    found = {}
    for rule in app.url_map.iter_rules():
        bp = rule.endpoint.split(".", 1)[0]
        if bp not in ("api_v1", "webhooks"):
            continue
        view = app.view_functions[rule.endpoint]
        name = rule.endpoint.split(".", 1)[1]
        scopes = getattr(view, "_required_scopes", None)
        if getattr(view, "_public_route", False):
            found[name] = "public"
            continue
        found[name] = None if scopes is None else ",".join(sorted(scopes))
    return found


def test_every_v1_and_webhook_route_declares_a_scope():
    missing = sorted(name for name, scopes in _actual().items() if scopes is None)
    assert not missing, f"routes without require_scope: {missing}"


def test_scopes_match_the_design_table():
    expected = {name: scope for scope, names in EXPECTED.items() for name in names}
    actual = _actual()
    assert set(actual) == set(expected), (
        f"not in table: {sorted(set(actual) - set(expected))}; gone: {sorted(set(expected) - set(actual))}")
    wrong = {n: (actual[n], expected[n]) for n in actual if actual[n] != expected[n]}
    assert not wrong, f"scope differs (actual, expected): {wrong}"
