"""Handlers that are used by a second kind of caller.

A web handler checks what matters for its own caller: a browser session with
every right of the account. A route of the public API, a service or a job that
calls the same function brings another caller: a token with some scopes, an SSO
client, or no request at all. What the handler took for granted must then hold
for that caller too.

The calls are found in the source: every function of src that names a function
of another module below src/api which is a route itself, reads the request
or its caller, takes the person it acts for, or makes the answer. Each needs a line in REUSED with what the handler takes
for granted, and the test that shows it for the new caller. The effects of the
routes themselves are compared in tests/test_route_rules.py.
"""
import ast
import json
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

import pytest

from src.app import app
from tests.route_rules_support import open_people

ROOT = Path(__file__).resolve().parents[1]
# Names that stand for the request, for who sent it, or for the answer
PERSON = {"user", "owner", "user_id", "owner_id"}
OF_THE_CALLER = {"jsonify", "request", "session", "current_user", "current_api_token", "resolve_request_token",
                 "signed_in_by_session", "browser_session_refusal", "missing_scope_refusal", "scope_refusal",
                 "authorized", "json_object_body"}


class Module:
    """One source file: its functions, and what each name in it was imported from."""

    def __init__(self, path):
        self.name = ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        self.functions = {}
        self.imports = self._imports(self.tree)
        self._collect(self.tree, "", self.imports)

    def _imports(self, node):
        """{local name: (module, attribute or None)} of the imports that belong to this function or module."""
        found = {}
        for child in _own_nodes(node):
            if isinstance(child, ast.ImportFrom) and child.module and not child.level:
                found.update({a.asname or a.name: (child.module, a.name) for a in child.names})
            elif isinstance(child, ast.Import):
                found.update({a.asname: (a.name, None) for a in child.names if a.asname})
        return found

    def _collect(self, node, prefix, imports):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                here = {**imports, **self._imports(child)}
                self.functions[prefix + child.name] = (child, here)
                self._collect(child, f"{prefix}{child.name}.", here)
            else:
                self._collect(child, f"{prefix}{child.name}." if isinstance(child, ast.ClassDef) else prefix, imports)


def _own_nodes(node):
    """The nodes of a function without those of the functions inside it."""
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from _own_nodes(child)


@lru_cache(maxsize=1)
def modules():
    found = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        module = Module(path)
        found[module.name] = module
    return found


def is_view(function):
    return any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
               and d.func.attr in {"route", "get", "post", "put", "patch", "delete"}
               for d in function.decorator_list)


@lru_cache(maxsize=None)
def serves_a_caller(module, name):
    """Whether the function takes the person it acts for, or it or a function
    of its own module that it calls uses one of OF_THE_CALLER."""
    seen, queue = set(), [name]
    functions = modules()[module].functions
    arguments = functions[name][0].args
    if PERSON & {a.arg for a in arguments.posonlyargs + arguments.args + arguments.kwonlyargs}:
        return True
    while queue:
        name = queue.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        names = {n.id for n in ast.walk(functions[name][0]) if isinstance(n, ast.Name)}
        if names & OF_THE_CALLER:
            return True
        queue += names
    return False


def reused():
    """{(where it is called, the handler)} for every handler used by another module."""
    found = set()
    for module in modules().values():
        places = {**module.functions, "": (module.tree, module.imports)}
        for place, (node, imports) in places.items():
            for child in _own_nodes(node):
                target = None
                if isinstance(child, ast.Name):
                    target = imports.get(child.id)
                elif isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) and child.value.id in imports:
                    base, attribute = imports[child.value.id]
                    target = (f"{base}.{attribute}" if attribute else base, child.attr)
                # A module without routes, such as template_crud, is there to be shared
                if not target or target[0] == module.name or not target[0].startswith("src.api") \
                        or target[0] not in modules() or target[1] not in modules()[target[0]].functions:
                    continue
                if not any(is_view(f) for f, _imports in modules()[target[0]].functions.values()):
                    continue
                if is_view(modules()[target[0]].functions[target[1]][0]) or serves_a_caller(*target):
                    found.add((f"{module.name}:{place}".removesuffix(":"), ".".join(target)))
    return found


# --- what the handlers take for granted -----------------------------------------------------------

RULES = "test_route_rules.py::"
SIDE = "test_token_scope_side_effects.py::"
SCOPES = "test_api_token_scopes.py::"
HERE = "test_reused_handlers.py::"

# The handler finds the row with a rule for current_user, which is the owner of
# the token as well: a foreign or missing id is refused in the handler.
OWN_ROWS = ("checks in its own body that current_user may use the row",
            RULES + "test_a_stranger_changes_nothing_of_others_and_learns_nothing_from_an_id")
SHARED_ROWS = ("checks in its own body the share level of current_user on the recording",
               RULES + "test_a_recipient_causes_the_effects_of_the_share_level_only")
OWN_LIST = ("lists the rows of current_user only", RULES + "test_no_list_names_a_row_of_somebody_else")
OWN_WRITES = ("writes rows of current_user only, whatever the body names",
              RULES + "test_a_stranger_cannot_bring_own_rows_to_others")
# A session may do everything the account may, so the handler does not look at
# scopes. The route that calls it has to declare the scope of every effect.
ONE_SCOPE = ("takes every right of the account for granted; the scope of the route covers all it does",
             RULES + "test_a_token_with_one_scope_causes_the_effects_of_that_scope_only")
NO_REQUEST = "is called by a worker without a request; "

API = "src.api.api_v1:"
PARITY = "src.api.api_v1_parity:register_parity_routes."


def through(place, *assumptions):
    return {place: assumptions}


# {handler: {where it is called: ((what it takes for granted there, the test), ...)}}
REUSED = {
    "attachments._authorized": through(PARITY + "v1_list_attachments", SHARED_ROWS, ONE_SCOPE),
    "attachments.download_attachment": through(PARITY + "v1_download_attachment", SHARED_ROWS, ONE_SCOPE),
    "attachments.upload_attachment": through(PARITY + "v1_upload_attachment", SHARED_ROWS, ONE_SCOPE),
    "attachments.delete_attachment": through(PARITY + "v1_delete_attachment", SHARED_ROWS, ONE_SCOPE),
    "auth.authenticate_password_credentials": through(
        PARITY + "v1_native_password_login",
        ("refuses, and the caller gives no account for a refusal", RULES + "test_a_wrong_secret_opens_nothing"),
        ("signs nobody in itself; the caller makes the token, with the limits the request asks for",
         "test_api_v1_parity.py::test_native_login_honors_requested_scopes")),
    "auth.signed_out_redirect": through(
        "src.app:handle_csrf_error",
        ("does not end a session itself; the caller answers so only for a sign-out",
         "test_service_worker.py::test_a_refused_sign_out_leaves_no_mark")),
    "auth.revoke_sessions_on_logout": through(
        "src.app:handle_csrf_error",
        ("does not ask where the request came from; the caller answers so only for a request from Speakr's own pages",
         "test_sign_out_everywhere.py::test_another_site_cannot_end_the_sessions"),
        ("ends the sessions of current_user only",
         "test_sign_out_everywhere.py::test_a_sign_out_with_an_expired_token_ends_the_sessions_of_its_own_account_only"),
        ("ends nothing for a request with an API token",
         "test_sign_out_everywhere.py::test_a_request_with_an_api_token_ends_no_browser_session")),
    "api_v1.get_current_user": through(PARITY + "v1_update_current_user", OWN_WRITES, ONE_SCOPE),
    "api_v1_parity.register_parity_routes": through(
        "src.api.api_v1",
        ("runs once at import; its routes are asked like every other", RULES + "test_every_route_succeeds_for_somebody")),
    "api_v1_parity.issue_native_sso_code": through(
        "src.api.auth:sso_callback",
        ("gives a code for any user id; the caller has checked the identity, and the code opens nothing without "
         "the verifier of the client that asked", "test_api_v1_parity.py::test_native_sso_pkce_exchange_security")),
    "events.delete_event": through(PARITY + "v1_delete_event", SHARED_ROWS, ONE_SCOPE),
    "folders.get_folders": through(API + "list_folders", OWN_LIST, ONE_SCOPE),
    "folders.create_folder": through(API + "create_folder", OWN_ROWS, OWN_WRITES, ONE_SCOPE),
    "folders.update_folder": through(
        API + "update_folder", OWN_ROWS, ONE_SCOPE,
        ("asks for the share scope itself when more is shared",
         SIDE + "test_turning_on_sharing_needs_share_also_without_recordings"),
        ("asks for the delete scope itself when a protection ends",
         SIDE + "test_the_end_of_a_folder_protection_needs_delete")),
    "folders.delete_folder": through(API + "delete_folder", OWN_ROWS, ONE_SCOPE),
    "groups.can_create_groups": {
        **through("src.api.admin:admin", ("only opens the page for groups", "test_group_creation_permission.py::test_unpermitted_user_is_kept_out")),
        **through("src.api.admin:group_management",
                  ("only opens the page for groups", "test_group_creation_permission.py::test_unpermitted_user_is_kept_out")),
        **through("src.app:inject_group_admin_status",
                  ("only chooses a menu entry", RULES + "test_no_request_gives_more_than_the_caller_has")),
        **through(API + "_can_create_groups",
                  ("only tells the client; the route for a new group asks again",
                   "test_group_creation_permission.py::test_api_v1_reports_can_create_groups"))},
    "inquire.inquire_stream": through(
        API + "inquire_v1",
        ("searches the recordings it is given; the caller narrows them to those of the account",
         HERE + "test_a_question_by_the_api_searches_the_recordings_of_the_caller_only"), ONE_SCOPE),
    "inquire.get_inquire_sessions": through(PARITY + "v1_list_inquire_sessions", OWN_LIST, ONE_SCOPE),
    "inquire.create_inquire_session": through(PARITY + "v1_create_inquire_session", OWN_ROWS, OWN_WRITES, ONE_SCOPE),
    "meeting_bots.meeting_bot_webhook": through(
        "src.app",
        ("is exempt from the CSRF token; the signature of the provider stands for the caller",
         "test_meeting_bot_service.py::test_unsigned_or_wrongly_signed_webhooks_are_refused")),
    "notifications.list_notifications": through(PARITY + "v1_list_notifications", OWN_LIST, ONE_SCOPE),
    "notifications.mark_notifications_read": through(PARITY + "v1_mark_notifications_read", OWN_ROWS, ONE_SCOPE),
    "notifications.dismiss_notification": through(PARITY + "v1_dismiss_notification", OWN_ROWS, ONE_SCOPE),
    "recording_sessions.cleanup_expired_sessions": through(
        "src.config.startup:initialize_recording_session_cleanup._loop",
        (NO_REQUEST + "every recording goes to the owner of its session",
         "test_recording_sessions.py::test_cleanup_auto_finalizes_with_chunks_expires_empty_and_rekicks_stalled")),
    "recording_sessions.run_sliced_upload_ingest": through(
        "src.services.job_queue:FairJobQueue._run_ingest_upload",
        (NO_REQUEST + "session and recording must name each other and have one owner",
         "test_gap_job_queue.py::test_an_ingest_job_never_writes_to_a_recording_its_session_does_not_name")),
    "recordings._ingest_join_part": through(
        "src.services.recording_ingestion:ingest",
        ("stores for the owner it is given; a group of parts belongs to one user",
         "test_upload_join.py::test_join_groups_belong_to_one_user")),
    "recordings._playable_recording": through(PARITY + "v1_recording_peaks", SHARED_ROWS, ONE_SCOPE),
    "recordings.apply_transcription_update": through(PARITY + "v1_update_transcript", SHARED_ROWS, ONE_SCOPE),
    "recordings.translate_transcription": through(PARITY + "v1_translate_transcript", SHARED_ROWS, ONE_SCOPE),
    "recordings.regenerate_title": through(API + "api_regenerate_title", SHARED_ROWS, ONE_SCOPE),
    "recordings.reset_status": through(PARITY + "v1_reset_recording_status", SHARED_ROWS, ONE_SCOPE),
    "recordings.auto_identify_speakers": through(
        API + "identify_speakers", SHARED_ROWS, ONE_SCOPE,
        ("shows the text of an error to its own page; the API asks for an answer without it",
         HERE + "test_an_error_of_the_model_is_not_quoted_by_the_api")),
    "recordings.get_job_queue_status": through(PARITY + "v1_list_jobs", OWN_LIST, ONE_SCOPE),
    "recordings.retry_failed_job": through(PARITY + "v1_retry_job", OWN_ROWS, ONE_SCOPE),
    "recordings.delete_job": through(
        PARITY + "v1_delete_job", OWN_ROWS, ONE_SCOPE,
        ("asks for the delete scope itself when the recording goes with the job",
         SIDE + "test_deleting_a_failed_upload_needs_delete")),
    "recordings.clear_completed_jobs": through(PARITY + "v1_clear_completed_jobs", OWN_WRITES, ONE_SCOPE),
    "recordings.clear_failed_jobs": through(PARITY + "v1_clear_failed_jobs", OWN_WRITES, ONE_SCOPE),
    "recordings.merge_recordings_endpoint": through(
        PARITY + "v1_merge_recordings", OWN_ROWS, ONE_SCOPE,
        ("asks for the delete scope itself when the sources or their audio go",
         SCOPES + "test_a_write_only_token_cannot_merge_with_deletion_flags"),
        ("asks for the share scope itself when a tag or folder shares the result",
         SIDE + "test_a_merge_that_shares_needs_share")),
    "recordings.share_target": through(
        "src.app",
        ("is exempt from the CSRF token; the site the browser names is checked",
         "test_share_target.py::test_share_target_refuses_a_post_from_another_site")),
    "recordings.ingest_uploaded_recording": {
        **through(API + "upload_recording",
                  ("stores for the owner it is given, and drops tags and folders that person may not use",
                   RULES + "test_a_stranger_changes_nothing_of_others_and_learns_nothing_from_an_id"),
                  ("does not ask for the share scope; the caller does, for the tags and the folder",
                   "test_tag_apply_paths.py::test_api_upload_with_sharing_tag_needs_share_scope"), ONE_SCOPE),
        **through(API + "upload_from_asr_voice_recorder",
                  ("does not ask who sends the file; the caller finds the owner by the secret in the form",
                   "test_asr_voice_recorder_upload.py::test_missing_invalid_expired_and_revoked_secrets_share_one_error"),
                  ("does not look at scopes; the caller asks for upload, as the scope hook does not see the secret",
                   SCOPES + "test_asr_recorder_secret_needs_upload")),
        **through("src.api.recording_sessions:_finalize_sliced_join_part",
                  ("stores for the owner it is given; the session was found for current_user",
                   "test_recording_sessions.py::test_ownership_enforced_other_user_gets_404")),
        **through("src.api.recording_sessions:run_sliced_upload_ingest",
                  (NO_REQUEST + "the owner is that of the session, with the form the request was sent with",
                   "test_sliced_file_upload.py::test_finalize_upload_carries_the_upload_form_through_ingestion")),
        **through("src.file_monitor:FileMonitor._process_file",
                  (NO_REQUEST + "the owner and the tag are those of the watch folder",
                   "test_ingestion_characterization_entrypoints.py::test_file_monitor")),
        **through("src.services.meeting_bots.service:run_fetch",
                  (NO_REQUEST + "the owner is that of the bot, whose recording is filled",
                   "test_meeting_bot_service.py::test_ready_audio_creates_one_recording_and_the_fetch_fills_it"))},
    "shares.share_as_owner": through(
        "src.services.meeting_bots.delivery:_share",
        (NO_REQUEST + "the share is made in the name of the recording's owner, for a user who asked for the same bot",
         "test_meeting_bot_shared.py::test_everybody_who_asked_gets_the_one_recording"),
        ("does not look at the setting of internal sharing; the caller does",
         "test_meeting_bot_shared.py::test_without_internal_sharing_everybody_gets_an_own_recording")),
    "shares.get_internal_shares": through(PARITY + "v1_list_internal_shares", SHARED_ROWS, ONE_SCOPE),
    "shares.share_recording_internal": through(PARITY + "v1_create_internal_share", SHARED_ROWS, ONE_SCOPE),
    "shares.update_internal_share": through(PARITY + "v1_update_internal_share", OWN_ROWS, ONE_SCOPE),
    "shares.revoke_internal_share": through(PARITY + "v1_revoke_internal_share", OWN_ROWS, ONE_SCOPE),
    "shares.get_shares_overview": through(PARITY + "v1_shares_overview", OWN_LIST, ONE_SCOPE),
    "shares.search_users": through(
        PARITY + "v1_search_users",
        ("finds accounts as far as the search setting lets current_user",
         "test_user_search_scope.py::test_groups_finds_only_people_in_a_shared_group_by_part_of_a_username"), ONE_SCOPE),
    "speakers.merge_speaker_profiles": through(
        PARITY + "v1_merge_speakers", OWN_ROWS,
        ("changes one speaker and deletes the others; the route declares both scopes",
         RULES + "test_two_scopes_together_cause_the_effects_of_both_and_no_more")),
    "speakers.get_speaker_suggestions": through(PARITY + "v1_speaker_suggestions", SHARED_ROWS, ONE_SCOPE),
    "speakers.clear_speaker_embeddings": through(
        PARITY + "v1_clear_speaker_embeddings", OWN_ROWS, ONE_SCOPE,
        ("removes voice data without looking at scopes; the route declares delete", SIDE + "test_voice_data_needs_delete")),
    "system.get_user_token_budget": through(PARITY + "v1_account_usage", OWN_LIST, ONE_SCOPE),
    "system.save_user_preferences": through(PARITY + "v1_save_preferences", OWN_WRITES, ONE_SCOPE),
    "tags.clean_tag_name": {place: (("only checks a text", RULES + "test_every_route_succeeds_for_somebody"),)
                            for place in (API + "create_tag", API + "update_tag")},
    "tags._ensure_auto_process_folder": {
        place: (("makes a directory for the user it is given; the caller refuses while the feature is off",
                 "test_tags_api_paths.py::test_a_watch_folder_is_refused_on_update_while_the_feature_is_off_and_for_a_group_tag"),)
        for place in (API + "create_tag", API + "update_tag")},
    "tags._remove_auto_process_folder": through(
        API + "update_tag",
        ("removes an empty directory only", "test_auto_process_tags.py::test_update_tag_disable_auto_process_removes_empty_folder")),
    "tokens.list_tokens": through(PARITY + "v1_list_tokens", OWN_LIST, ONE_SCOPE),
    "tokens.create_token": through(
        PARITY + "v1_create_token", ONE_SCOPE,
        ("compares scopes and lifetime with the calling token itself",
         RULES + "test_a_new_token_stays_within_the_scopes_and_the_lifetime_of_its_maker")),
    "tokens.revoke_token": through(PARITY + "v1_revoke_token", OWN_ROWS, ONE_SCOPE),
    "tokens.issue_token": {
        **through(API + "exchange_sso_token",
                  ("gives any scopes and lifetime it is asked for; the caller holds them to the ceiling of the client",
                   "test_sso_client_scopes.py::test_exchange_is_limited_to_the_client_ceiling")),
        **through("src.api.api_v1_parity:_issue_native_token_response",
                  ("gives any scopes and lifetime it is asked for; the caller has checked the password or the code",
                   RULES + "test_a_wrong_secret_opens_nothing"))},
}
# The four kinds of templates have the same four handlers
for _module, _name in (("templates", "transcript_template"), ("initial_prompt_templates", "initial_prompt_template"),
                       ("export_templates", "export_template"), ("naming_templates", "naming_template")):
    REUSED.update({
        f"{_module}.get_{_name}s": through(PARITY + "v1_list_templates", OWN_LIST, ONE_SCOPE),
        f"{_module}.create_{_name}": through(PARITY + "v1_create_template", OWN_WRITES, ONE_SCOPE),
        f"{_module}.update_{_name}": through(PARITY + "v1_update_template", OWN_ROWS, ONE_SCOPE),
        f"{_module}.delete_{_name}": through(PARITY + "v1_delete_template", OWN_ROWS, ONE_SCOPE),
    })


def test_every_reused_handler_says_what_it_takes_for_granted():
    known = {(place, f"src.api.{handler}") for handler, places in REUSED.items() for place in places}
    found = reused()
    missing = sorted(f"{place} calls {handler}" for place, handler in found - known)
    assert not missing, (
        "a handler written for one kind of caller is used by another. Read what it checks and what it leaves to its "
        "caller (ownership, share level, scopes, CSRF, the text of errors), and add it to REUSED in "
        f"tests/test_reused_handlers.py with the test for each point: {missing}")
    assert not known - found, f"no longer called: {sorted(known - found)}"


def test_every_named_test_exists():
    named = {test for places in REUSED.values() for points in places.values() for _what, test in points}
    assert all(points for places in REUSED.values() for points in places.values())
    gone = []
    for file, test in sorted(name.split("::") for name in named):
        tree = ast.parse((ROOT / "tests" / file).read_text(encoding="utf-8"))
        if test not in {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}:
            gone.append(f"{file}::{test}")
    assert not gone, gone


def test_the_source_shows_every_route_of_the_app():
    """The search above sees a route by its decorator, so each route must have one."""
    views = {f"{name}.{function.split('.')[-1]}" for name, module in modules().items()
             for function, (node, _imports) in module.functions.items() if is_view(node)}
    registered = {f"{view.__module__}.{view.__name__}" for view in app.view_functions.values()
                  if view.__module__.startswith("src.")}
    assert registered and registered <= views, registered - views


# --- two points that no other test shows ----------------------------------------------------------

@pytest.fixture(scope="module")
def world():
    with open_people() as opened:
        yield opened


def test_a_question_by_the_api_searches_the_recordings_of_the_caller_only(world):
    mine, theirs = (world.estates[name]["recording"] for name in ("stranger", "owner"))
    given = []
    with patch("src.api.inquire.inquire_stream", lambda user, data, **_more: given.append((user.id, data)) or iter(())):
        for scope in ("own", "shared", "all"):
            for ids in (None, [mine, theirs]):
                world.ask(world.callers["stranger"], "POST", "/api/v1/inquire",
                          {"json": {"question": "What?", "scope": scope, "filters": {"recording_ids": ids}}})
    assert given and all(user == world.users["stranger"] for user, _data in given)
    assert {mine} <= set().union(*(data["filter_recording_ids"] for _user, data in given))
    assert all(theirs not in data["filter_recording_ids"] for _user, data in given)


def test_an_error_of_the_model_is_not_quoted_by_the_api(world):
    recording = world.estates["owner"]["recording"]
    with patch("src.services.speaker_identification.identify_speakers_from_transcript",
               side_effect=RuntimeError("refused: the words of the transcript")):
        answer = world.ask(world.callers["owner process token"], "POST",
                           f"/api/v1/recordings/{recording}/speakers/identify")
    assert answer.status == 500 and answer.code == "unexpected_error", str(answer)
    assert "words of the transcript" not in json.dumps(answer.json())
