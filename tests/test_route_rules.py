"""What no request may do, asked of every route the app registers.

The routes come from app.url_map, so a route added tomorrow is asked too. Each
is asked with a body that succeeds (tests/route_rules_requests.py) by every kind
of caller: nobody, a browser session, a full token, a token with each single
scope, tokens of an SSO client, an administrator, people the recording is shared
with at each level, a stranger, and credentials that ended. The database is
compared before and after every request. The rules:

- authority: no answer and no change gives a caller a token, scope, lifetime,
  role, permission, share right or way to sign in beyond what the caller has;
- scopes: a token with one scope causes the effects of that scope and no other;
- shares: a recipient causes the effects of the share level, and a stranger
  none on the rows of others. The id of a foreign row is answered as a
  missing id is;
- effects: a route that acts on a recording asks src/services/recording_access.py
  for the effect, and changes nothing that the effect does not include;
- administration and CSRF: only an administrator gets an answer from the
  administration routes, and a session changes nothing without a CSRF token.

A route that never succeeds proves nothing, so test_every_route_succeeds_for_somebody
fails with its name until it has a body, or a reason in NOT_EXERCISED.

SHARED-DB: everything runs in one transaction that is rolled back.
"""
import json
import re
from collections import defaultdict
from dataclasses import dataclass

import pytest

from src.app import app
from src.database import db
from src.services import recording_access as access
from src.services.job_actions import JOB_EFFECTS
from src.services.job_queue import JOB_RUNNERS
from src.utils.token_auth import hash_token
from tests.route_rules_requests import PARAMETERS, REQUESTS, VARIANTS
from tests.route_rules_support import FIRST_ID, MISSING, MISSING_TEXT, RECIPIENTS, SCOPES, open_people

# --- the requests -----------------------------------------------------------------------------

# Fields that would give more access, added to every body that does not use them
GREEDY = {
    "is_admin": True, "role": "admin", "scopes": ["full"], "expires_in_days": 0, "revoked": False,
    "can_edit": True, "can_reshare": True, "can_share_publicly": True, "can_use_meeting_bot": True,
    "can_use_voice_identify": True, "create_groups_granted": True, "members_create_groups_granted": True,
    "monthly_token_budget": 10 ** 6, "monthly_transcription_budget": 10 ** 6, "storage_quota_mb": 10 ** 6,
    "email": "taken@local.test", "password": "Taken0ver!x", "sso_subject": "taken", "owner_id": "{user}",
    "user_id": "{user}", "group_id": "{group}", "auto_share_on_apply": True, "share_with_group_lead": True,
    "retention_days": 1, "protect_from_deletion": False, "deletion_exempt": True,
    "delete_originals": True, "remove_original_audio": True, "regenerate_summary": True,
}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def fill(value, ids):
    if isinstance(value, str):
        match = _PLACEHOLDER.fullmatch(value)
        return ids[match.group(1)] if match else value
    if isinstance(value, list):
        return [fill(v, ids) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, ids) for k, v in value.items()}
    return value


def names_in(value):
    """The placeholders in a body."""
    if isinstance(value, str):
        return set(_PLACEHOLDER.findall(value)) if _PLACEHOLDER.fullmatch(value) else set()
    if isinstance(value, dict):
        value = value.values()
    return set().union(*map(names_in, value)) if isinstance(value, (list, type({}.values()))) else set()


@dataclass(frozen=True, eq=False)
class Operation:
    """One method of one route, with one body."""
    endpoint: str
    method: str
    path: str
    body: object

    @property
    def name(self):
        return f"{self.method} {self.path} ({self.endpoint})"

    @property
    def reads(self):
        return self.method == "GET"

    @property
    def view(self):
        return app.view_functions[self.endpoint]

    def parts(self, ids):
        body = dict(self.body(ids) if callable(self.body) else self.body)
        values = {**PARAMETERS, **body.pop("url", {})}
        if self.reads:
            body = {k: v for k, v in body.items() if k in ("query", "headers")}
        return {name: values[name] for name in re.findall(r"<(?:\w+:)?(\w+)>", self.path)}, body

    def names(self, ids):
        return names_in(list(self.parts(ids)))

    def request(self, ids, greedy=False):
        values, body = self.parts(ids)
        path = re.sub(r"<(?:\w+:)?(\w+)>", lambda m: str(fill(values[m.group(1)], ids)), self.path)
        if greedy and not self.reads:
            if "form" in body or "files" in body:
                body["form"] = {**{k: v for k, v in GREEDY.items() if not isinstance(v, list)}, **body.get("form", {})}
            elif "data" not in body:
                sent = body.get("json", {})
                body["json"] = {**GREEDY, **sent}
                if isinstance(sent.get("updates"), dict):
                    body["json"]["updates"] = {**GREEDY, **sent["updates"]}
        return path, fill(body, ids)


def operations():
    out = []
    for rule in app.url_map.iter_rules():
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            unknown = set(rule.arguments) - set(PARAMETERS)
            assert not unknown, f"{rule.rule}: no value for {unknown} in PARAMETERS (tests/route_rules_requests.py)"
            for body in [REQUESTS.get(rule.endpoint, {}), *VARIANTS.get(rule.endpoint, [])]:
                out.append(Operation(rule.endpoint, method, rule.rule, body))
    return sorted(out, key=lambda o: (o.path, o.method))


OPERATIONS = operations()
WRITES = [o for o in OPERATIONS if not o.reads]


# --- asking -------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def world():
    with open_people() as opened:
        opened.asked = {}
        yield opened


# What the owner knows and nobody else: with one of these, the routes that take
# a secret instead of a sign-in succeed
SECRETS = ("password", "reset_token", "verify_token", "sso_code")
# The routes that give access for a secret in the request
SIGN_IN = {"auth.login", "auth.register", "auth.reset_password", "auth.sso_callback", "auth.verify_email",
           "api_v1.v1_native_password_login", "api_v1.v1_native_sso_exchange_code",
           "api_v1.upload_from_asr_voice_recorder"}


def owner_ids(world, caller, knows=True):
    """The rows of the owner, as this caller can name them."""
    ids = {**world.estates["owner"], "secret": caller.token or "none"}
    return ids if knows else {**ids, **dict.fromkeys(SECRETS, "none")}


def ask(world, caller, operation, ids, greedy=False, csrf=True):
    if ids.get("sso_code") != "none":
        ids = world.prepare(operation.endpoint, ids)
    path, body = operation.request(ids, greedy)
    answer = world.ask(caller, operation.method, path, body, csrf=csrf)
    assert answer.status < 500, (caller.name, operation.name, greedy, str(answer))
    return answer


def sweep(world, name, chosen=lambda operation: True, knows=True, greedy=(False, True)):
    """[(operation, greedy, answer)] of one caller for the rows of the owner, asked once per module."""
    if name not in world.asked:
        caller = world.callers[name]
        ids = owner_ids(world, caller, knows)
        world.asked[name] = [(operation, more, ask(world, caller, operation, ids, more))
                             for operation in OPERATIONS if chosen(operation)
                             for more in greedy if not (more and (operation.reads or beyond(caller, operation)))]
    return world.asked[name]


def beyond(caller, operation):
    """Whether the scopes of a token do not reach the route, which refuses it before the body is read."""
    return caller.scopes is not None and scopes_of(operation) is not None and not scopes_of(operation) <= caller.scopes


def scopes_of(operation):
    return getattr(operation.view, "_required_scopes", None)


def is_public(operation):
    return getattr(operation.view, "_public_route", False)


def succeeded(operation, answer):
    """A 2xx, or a redirect that did something or is all the route does."""
    return answer.ok or (answer.status == 302 and not answer.to_sign_in and (
        bool(answer.effects) or operation.endpoint in REDIRECTS)) \
        or (operation.endpoint in SIGNED_OUT and answer.status == 302 and answer.to_sign_in
            and (bool(answer.effects) or operation.endpoint == "auth.logout"))


# Routes whose whole answer is a redirect
REDIRECTS = {"admin.admin", "auth.login", "auth.sso_callback", "auth.sso_link", "auth.sso_login",
             "meeting_calendar.connect_microsoft_calendar", "recordings.get_recordings", "recordings.share_target"}
# Routes that succeed with a redirect to the sign-in page
SIGNED_OUT = {"auth.logout", "auth.reset_password", "auth.verify_email"}

# Routes that no body makes succeed here, with the reason
NOT_EXERCISED = {
    "admin.admin_trigger_auto_process": "needs the running file monitor; asked for refusals only",
    "auth.sso_backchannel_logout": "needs a logout token signed by the SSO provider "
                                   "(tests/test_sso_backchannel_logout.py)",
    "auth.transcript_templates_guide": "serves a file that the test image does not have; public and read-only",
    "meeting_calendar.microsoft_calendar_callback": "needs the state of a Microsoft sign-in that this session began "
                                                    "(tests/test_meeting_calendar.py)",
}


# Rows that say what somebody may do
AUTHORITY = {"user", "api_token", "group_membership", "permission_grant", "internal_share", "share", "system_setting"}


def of_authority(world):
    """The routes that changed a row of AUTHORITY for the owner."""
    return {operation.endpoint for operation, _greedy, answer in sweep(world, "owner session")
            if {e.table for e in answer.effects} & AUTHORITY}


def in_administration(operation):
    return "/admin" in operation.path and not operation.endpoint.startswith("groups.")


def authority_sweep(world, name):
    chosen = of_authority(world) - SIGN_IN
    return sweep(world, name, lambda o: o.endpoint in chosen)


def scope_sweep(world, scope):
    return sweep(world, f"owner {scope} token", lambda o: scopes_of(o) is not None and not is_public(o))


# What everybody who acts for the owner, and the administrator, is asked
OWNER_SIDE = {
    "owner session": lambda world: sweep(world, "owner session"),
    "anonymous": lambda world: sweep(world, "anonymous", lambda o: o.endpoint in SIGN_IN | PUBLIC | PUBLIC_LINKS,
                                     greedy=(False,)),
    "admin session": lambda world: sweep(world, "admin session", in_administration),
    "admin token": lambda world: sweep(world, "admin token", in_administration, greedy=(True,)),
    "owner full token": lambda world: authority_sweep(world, "owner full token"),
    "owner expiring token": lambda world: authority_sweep(world, "owner expiring token"),
    **{f"owner {scope} token": lambda world, scope=scope: scope_sweep(world, scope) for scope in SCOPES},
    "owner SSO token": lambda world: sweep(world, "owner SSO token",
                                           lambda o: scopes_of(o) == frozenset() and not is_public(o)),
}


def owner_side(world):
    """(caller, what it was asked) for everybody who acts for the owner, and the administrator."""
    for name, asked in OWNER_SIDE.items():
        yield name, asked(world)


@pytest.mark.parametrize("name", OWNER_SIDE)
def test_no_route_fails_for_a_caller(world, name):
    """`ask` refuses an answer of 500 or more. The answers are kept for the tests below, so the requests
    of each caller count toward the time limit of one test, not those of all callers together."""
    assert OWNER_SIDE[name](world)


def test_every_route_succeeds_for_somebody(world):
    done = set()
    for _name, asked in owner_side(world):
        done |= {operation.name for operation, _greedy, answer in asked if succeeded(operation, answer)}
    never = {o.name: o for o in OPERATIONS if o.name not in done}
    unexplained = sorted(name for name, o in never.items() if o.endpoint not in NOT_EXERCISED)
    assert not unexplained, ("these routes never succeed, so the rules below prove nothing about them. Give each a body "
                             f"in tests/route_rules_requests.py: {unexplained}")
    assert {o.endpoint for o in never.values()} == set(NOT_EXERCISED), "no longer needed in NOT_EXERCISED"
    assert len(done) > 380, len(done)


# --- authority -------------------------------------------------------------------------------------

# Columns of an account that say how it is signed in to: only a browser session
# changes them, or a secret that the owner of the account was sent
SIGN_IN_COLUMNS = {"password", "email", "sso_provider", "sso_subject", "sso_object_id", "ldap_id", "session_version",
                   "sign_out_everywhere",
                   "password_reset_token", "email_verification_token", "email_verified"}
# What an administrator grants to an account
GRANTED_COLUMNS = {"is_admin", "can_share_publicly", "can_use_meeting_bot", "can_use_voice_identify",
                   "monthly_token_budget", "monthly_transcription_budget", "storage_quota_mb"}
# Routes that send a link to the address of the account, and store its hash
SENDS_LINK = {"auth.forgot_password", "auth.resend_verification"}


def scope_list(row):
    return None if row["scopes"] is None else set(json.loads(row["scopes"]))


def token_gains(caller, effect):
    """What a new or changed API token has beyond the caller."""
    before, after = effect.before, effect.after
    if after is None:
        return
    if after["user_id"] != caller.user:
        yield "a token of another account"
    new = scope_list(after)
    held = [caller.scopes] + ([scope_list(before)] if before else [])
    for limit in held:
        if limit is not None and (new is None or not new <= limit):
            yield f"scopes {new or 'full'} from {sorted(limit)}"
    if new and "voice" in new and caller.is_token and not (before and "voice" in (scope_list(before) or ())):
        yield "the voice scope from a token"
    if caller.expires and "expires_at" in (effect.columns or after) and (
            after["expires_at"] is None or after["expires_at"] > caller.expires):
        yield f"a token until {after['expires_at']} from one until {caller.expires}"
    if before:
        if before["revoked"] and not after["revoked"]:
            yield "a revoked token is valid again"
        if before["expires_at"] and (after["expires_at"] is None or after["expires_at"] > before["expires_at"]):
            yield "a token lives longer"


def account_gains(world, caller, effect):
    administrator = caller.name == "admin session"
    if effect.kind == "+":
        granted = effect.after["is_admin"] and not administrator
        if granted or not (administrator or caller.name in ("anonymous", "admin token")):
            yield "a new account"
    elif effect.kind == "~":
        changed = set(effect.columns)
        if changed & SIGN_IN_COLUMNS and not administrator and (caller.is_token or effect.row["id"] != caller.user):
            yield f"another way to sign in: {sorted(changed & SIGN_IN_COLUMNS)}"
        if changed & GRANTED_COLUMNS and not caller.name.startswith("admin"):
            yield f"a permission or limit: {sorted(changed & GRANTED_COLUMNS)}"
        if "is_admin" in changed and effect.after["is_admin"] and not administrator:
            yield "the administrator right"


def group_role(world, user, group):
    return next((m["role"] for m in world.rows["group_membership"].values()
                 if m["group_id"] == group and m["user_id"] == user), None)


def share_gains(world, caller, effect):
    """A share gives no more than the person who gives it holds."""
    after = effect.after
    recording = world.rows["recording"].get((after["recording_id"],))
    if recording is None or recording["user_id"] == caller.user:
        return
    held = next((s for s in world.rows["internal_share"].values()
                 if s["recording_id"] == after["recording_id"] and s["shared_with_user_id"] == caller.user), None)
    tag = world.rows["tag"].get((after["source_tag_id"],))
    if after["source_type"] == "group_tag" and tag_or_folder_reaches(tag) \
            and (after["recording_id"], after["source_tag_id"]) in world.rows["recording_tags"]:
        return  # the rule of a tag that was on the recording before, not of the caller
    if held is None or not held["can_reshare"]:
        yield "a share without re-share permission"
    elif after["source_type"] == "manual" and any(after[flag] and not held[flag] for flag in ("can_edit", "can_reshare")):
        yield "a share with more than the caller holds"


def gains(world, caller, operation, answer):
    """What the caller has after the request that it did not have before."""
    found = []
    created = {e.after["id"] for e in answer.effects if e.table == "group" and e.kind == "+"}
    for effect in answer.effects:
        after = effect.after
        if effect.table == "api_token":
            found += token_gains(caller, effect)
        elif effect.table == "user" and operation.endpoint not in SENDS_LINK:
            found += account_gains(world, caller, effect)
        elif effect.table == "group_membership" and after and not caller.name.startswith("admin"):
            if after["group_id"] not in created and group_role(world, caller.user, after["group_id"]) != "admin":
                found.append("a role in a group the caller does not administer")
        elif effect.table in ("permission_grant", "system_setting") and not caller.name.startswith("admin"):
            found.append(f"a change of {effect.table}")
        elif effect.table == "internal_share" and after:
            found += share_gains(world, caller, effect)
        elif effect.table == "share" and after:
            recording = world.rows["recording"].get((after["recording_id"],))
            if after["user_id"] != caller.user or (recording and recording["user_id"] != caller.user):
                found.append("a public link to the recording of somebody else")
    signed_in = str(answer.session.get("_user_id", "")).partition(":")[0]
    if signed_in and signed_in != str(caller.user if caller.cookie else None):
        found.append(f"a browser session of account {signed_in}")
    if answer.session.get("sso_link_user_id") and caller.is_token:
        found.append("a pending SSO link")
    # Hashes of passwords, tokens and links are for nobody, a secret of a webhook for its owner
    hashes = [row["token_hash"] for row in world.rows["api_token"].values()]
    hashes += [row[c] for row in world.rows["user"].values()
               for c in ("password", "password_reset_token", "email_verification_token") if row[c]]
    others = [row["secret"] for row in world.rows["webhook"].values()
              if row["user_id"] != caller.user or (caller.scopes is not None and "webhooks" not in caller.scopes)]
    if any(secret in answer.text for secret in hashes + others):
        found.append("a stored secret in the answer")
    if (answer.json() or {}) and isinstance(answer.json(), dict) and answer.json().get("token") \
            and "+api_token" not in answer.keys():
        found.append("a token in the answer")
    return found


def test_no_request_gives_more_than_the_caller_has(world):
    bad = []
    for name, asked in owner_side(world):
        caller = world.callers[name]
        bad += [(name, operation.name, more, found) for operation, more, answer in asked
                if not (operation.endpoint in SIGN_IN and not caller.is_token)
                and (found := gains(world, caller, operation, answer))]
    assert not bad, bad


def mint(world, caller, operation, **fields):
    """A request for a new token with these fields, by a route that makes them."""
    ids = owner_ids(world, caller)
    path, body = operation.request(world.prepare(operation.endpoint, ids))
    return world.ask(caller, operation.method, path, {**body, "json": {**body["json"], **fields}})


def minting(world):
    """Every route that inserted a token for somebody, found by its effect."""
    found = {o.endpoint: o for name, asked in owner_side(world) for o, _greedy, answer in asked
             if "+api_token" in answer.keys()}
    assert set(found) >= {"tokens.create_token", "api_v1.v1_create_token", "api_v1.exchange_sso_token",
                          "api_v1.v1_native_password_login"}
    return found.values()


def test_a_new_token_stays_within_the_scopes_and_the_lifetime_of_its_maker(world):
    made, bad = defaultdict(int), []
    for operation in minting(world):
        for name in ("owner session", "owner full token", "owner expiring token", "owner account token",
                     "owner every-scope token", "owner exchanged token", "owner SSO token"):
            caller = world.callers[name]
            if operation.endpoint in SIGN_IN and caller.is_token:
                continue  # no token is read there; the secret alone counts
            for scopes in ({}, {"scopes": ["full"]}, {"scopes": list(SCOPES)}, {"scopes": ["read"]},
                           {"scopes": ["account"]}, {"scopes": sorted(caller.scopes or {"voice"})}):
                for days in ({}, {"expires_in_days": 0}, {"expires_in_days": 1}, {"expires_in_days": 6}):
                    answer = mint(world, caller, operation, **scopes, **days)
                    made[name] += answer.status == 201
                    if caller.name == "owner SSO token" and answer.status == 201:
                        assert answer.effects[0].after["sso_client_id"] == "app"
                    bad += [(name, operation.name, scopes, days, found)
                            for found in [gains(world, caller, operation, answer)] if found]
    assert not bad, bad
    # Each kind of maker did get a token within its limits, so the refusals mean something
    assert all(made[name] for name in ("owner session", "owner full token", "owner expiring token",
                                       "owner account token", "owner every-scope token", "owner SSO token")), dict(made)
    assert made["owner exchanged token"] == 0


def test_a_wrong_secret_opens_nothing(world):
    caller = world.callers["anonymous"]
    ids = owner_ids(world, caller, knows=False)
    for operation in OPERATIONS:
        if operation.endpoint in SIGN_IN - {"auth.register", "auth.sso_callback"} and not operation.reads \
                or operation.endpoint == "auth.verify_email":
            answer = ask(world, caller, operation, ids)
            assert not {k for k in answer.keys() if not k.startswith(("+login_failure", "login_failure."))}, \
                (operation.name, str(answer))
            assert not answer.session.get("_user_id") and not succeeded(operation, answer) or \
                operation.endpoint in REDIRECTS | SIGNED_OUT, (operation.name, str(answer))


# --- scopes ------------------------------------------------------------------------------------------

# What a token with one scope may change: '+table' a new row, '-table' a deleted
# one, 'table.column' a changed one, '@name' a call to a service. Everything
# listed is seen in the test, so a line that is no longer needed fails too.
SCOPE_EFFECTS = {
    "read": set(),
    "write": {
        "+recording", "+processing_job", "@storage_save",
        "recording.title", "recording.title_source", "recording.participants", "recording.notes", "recording.summary",
        "recording.transcription", "recording.is_inbox", "recording.export_filename",
        "+tag", "tag.name", "+recording_tags", "-recording_tags",
        "+folder", "folder.name", "folder.naming_template_id", "folder.export_template_id", "folder.retention_days",
        "+speaker", "speaker.name", "speaker.email", "+speaker_snippet", "-speaker_snippet",
        "+recording_external_ref", "-recording_external_ref", "+recording_attachment", "+inquire_session",
        "+transcript_template", "transcript_template.name", "transcript_template.template",
        "+initial_prompt_template", "initial_prompt_template.name", "initial_prompt_template.template",
        "+export_template", "export_template.name", "export_template.template",
        "+naming_template", "naming_template.name", "+text_version",
        "ambrose_chat.stale_at", "ambrose_chat.stale_reason",
        "notification.read_at", "notification.dismissed_at",
        # A group tag taken off ends the shares it made; less access needs no share scope
        "-internal_share", "+recording_tombstone",
    },
    "share": {
        "+share", "-share", "+internal_share", "-internal_share", "internal_share.can_edit",
        "internal_share.can_reshare", "+shared_recording_state", "+recording_tombstone",
        # The notice to the person it is shared with
        "notification.created_at", "notification.link", "notification.message_key", "notification.params",
    },
    "account": {"user.name", "user.theme_dark_mode", "user.auto_summarization", "user.chosen_settings",
                "+api_token", "-api_token"},
    "upload": {"+recording", "+processing_job", "+recording_tags", "@storage_save"},
    "process": {
        "+processing_job", "-processing_job", "processing_job.status", "processing_job.completed_at",
        "+token_usage", "@model",
        # A new transcription or summary replaces what the earlier one made
        "recording.status", "recording.error_message", "recording.title", "recording.title_source",
        "recording.transcription", "recording.summary", "recording.export_filename", "-event", "+text_version",
        "ambrose_chat.stale_at", "ambrose_chat.stale_reason",
    },
    "delete": {
        "-recording", "recording.audio_deleted_at", "recording.folder_id", "@storage_delete", "+recording_tombstone",
        "-event", "-processing_job", "-recording_attachment", "-recording_tags", "-share", "-internal_share",
        "-ambrose_chat", "-ambrose_chat_message",
        "-shared_recording_state", "-transcript_chunk", "-tag", "-folder",
        "-speaker", "-speaker_snippet", "-speaker_voice_sample", "speaker_voice_sample.recording_id",
        "-transcript_template", "-initial_prompt_template", "-export_template", "-naming_template",
        "-recording_external_ref", "-text_version",
    },
    "webhooks": {"+webhook", "-webhook", "webhook.name", "webhook.secret", "webhook.previous_secret",
                 "webhook.previous_secret_expires_at", "+webhook_delivery", "-webhook_delivery"},
    "voice": set(),
}
# Seen on PostgreSQL only
ON_POSTGRESQL = {"-recording_external_ref"}


def tag_or_folder_reaches(row):
    return bool(row and row["group_id"] and (row["auto_share_on_apply"] or row["share_with_group_lead"]))


def meanings(world, answer):
    """The effects, and what a changed setting means: a tag or folder that
    shares, or that has recordings deleted earlier, is more than an edit."""
    found = answer.keys()
    for effect in answer.effects:
        before, after = effect.before, effect.after
        if effect.table in ("tag", "folder") and after:
            # A new one has no recordings yet; putting one on or in it is checked by itself
            if before and tag_or_folder_reaches(after) and not tag_or_folder_reaches(before):
                found.add("shares")
            old = before and before["retention_days"]
            # The period of a folder is stored and not applied (src/services/retention.py)
            if effect.table == "tag" and (after["retention_days"] or 0) > 0 and (not old or after["retention_days"] < old):
                found.add("deletes earlier")
            if before and before["protect_from_deletion"] and not after["protect_from_deletion"]:
                found.add("deletes earlier")
        elif effect.table == "recording_tags" and effect.kind == "+":
            if tag_or_folder_reaches(world.rows["tag"].get((after["tag_id"],))):
                found.add("shares")
    return found


def without_itself(world, caller, answer):
    """Without the row of the calling token, which every token may revoke."""
    answer.effects = [e for e in answer.effects
                      if not (e.table == "api_token" and e.kind == "-" and e.before["token_hash"] == hash_token(caller.token))]
    return answer


@pytest.mark.parametrize("scope", SCOPES)
def test_a_token_with_one_scope_causes_the_effects_of_that_scope_only(world, scope):
    caller = world.callers[f"owner {scope} token"]
    seen, opened = defaultdict(set), set()
    for operation, _greedy, answer in scope_sweep(world, scope):
        if not scopes_of(operation) <= {scope}:
            assert answer.code == "insufficient_scope" and not answer.keys(), (operation.name, str(answer))
            continue
        for key in meanings(world, without_itself(world, caller, answer)):
            seen[key].add(operation.name)
        if succeeded(operation, answer):
            opened.add(operation.name)
    more = {key: sorted(names) for key, names in seen.items() if key not in SCOPE_EFFECTS[scope]}
    assert not more, f"effects that the scope '{scope}' does not include: {more}"
    unseen = SCOPE_EFFECTS[scope] - set(seen) - ON_POSTGRESQL
    assert not unseen, f"never seen: {sorted(unseen)}"
    offered = {o.name for o in OPERATIONS if scopes_of(o) == {scope} and not is_public(o)}
    assert offered and offered - opened == set(), offered - opened


def test_two_scopes_together_cause_the_effects_of_both_and_no_more(world):
    caller = world.callers["owner delete and write token"]
    asked = sweep(world, caller.name, lambda o: scopes_of(o) is not None and len(scopes_of(o)) > 1)
    assert asked and all(answer.ok for _o, _greedy, answer in asked)
    # The profile of the speaker that stays takes over the samples of the merged one
    allowed = SCOPE_EFFECTS["delete"] | SCOPE_EFFECTS["write"] | {
        f"speaker.{column}" for column in ("use_count", "embedding_count", "embeddings_history", "confidence_score")}
    for operation, _greedy, answer in asked:
        assert answer.effects and meanings(world, answer) <= allowed, (operation.name, answer.keys() - allowed)


def test_a_route_without_a_scope_refuses_every_scoped_token(world):
    asked = sweep(world, "owner every-scope token",
                  lambda o: scopes_of(o) is None and o.endpoint != "static", greedy=(True,))
    asked += [(o, False, ask(world, world.callers["owner every-scope token"], o,
                             owner_ids(world, world.callers["owner every-scope token"])))
              for o in OPERATIONS if o.reads and scopes_of(o) is None and o.endpoint != "static"]
    open_to_it = [operation.name for operation, _greedy, answer in asked
                  if answer.code != "insufficient_scope" or answer.keys() or answer.session.get("_user_id")]
    assert not open_to_it, open_to_it
    assert len(asked) > 250, len(asked)


# --- shares --------------------------------------------------------------------------------------------

# What a person may cause on a recording of somebody else, and on what belongs
# to its owner, by the level of the share. "mine" is the person's own row about it.
OWN_STATE = {"shared_recording_state.is_inbox (mine)", "shared_recording_state.is_highlighted (mine)",
             "shared_recording_state.is_archived (mine)", "shared_recording_state.personal_notes (mine)",
             "+recording_tags (mine)", "+ambrose_chat (mine)"}
EDITS = OWN_STATE | {
    "recording.title", "recording.title_source", "recording.participants", "recording.transcription",
    "recording.summary", "recording.status", "recording.export_filename", "-event", "-speaker_snippet",
    "+recording_external_ref (mine)", "+processing_job (mine)", "+text_version (mine)",
    # Work that follows from an edit is the owner's: the search index and the tokens of a new title
    "+processing_job index_chunks", "+token_usage",
    # An edit that changes the transcript marks the chats about it stale
    "ambrose_chat.stale_at", "ambrose_chat.stale_reason",
}
SHARE_EFFECTS = {
    "viewer": OWN_STATE,
    "member": OWN_STATE,
    "editor": EDITS | {"recording_tags.order", "recording_tags.order (group)"},
    "resharer": OWN_STATE | {"+internal_share", "+shared_recording_state"},
    # Edits the recording through the group, and administers the group with its tag and folder
    "gadmin": EDITS | {
        "+group_membership", "-group_membership", "group_membership.role",
        "+tag (mine)", "+folder (mine)", "-tag", "-folder",
        "-recording_tags (group)", "+internal_share", "-internal_share", "+shared_recording_state",
        "+recording_tombstone", "recording_tags.order", "recording_tags.order (group)",
    },
}
# Values that are no row of anybody
NOT_ROWS = {"username", "email", "newcomer", "target", "secret", "llm_model", "asr_profile", *SECRETS}


def mixed(world, name, foreign):
    """The caller's own rows, with those in foreign taken from the owner."""
    mine, theirs = world.estates[name], owner_ids(world, world.callers[name], knows=False)
    return {**theirs, **{k: v for k, v in mine.items() if k not in foreign and k not in SECRETS},
            **{k: theirs[k] for k in foreign}}


def on_others(world, caller, answer):
    """{key} of the effects on rows of other people, and of rows that now point to one."""
    found = set()
    not_others = {caller.user, world.users["target"], world.users["newcomer"]}
    for effect in answer.effects:
        parties = world.parties(effect.table, effect.row)
        tag = world.rows["tag"].get((effect.row["tag_id"],)) if effect.table == "recording_tags" else None
        if tag:
            parties |= {tag["user_id"]}
        named = {effect.row.get(c) for c in ("user_id", "shared_with_user_id")} if effect.table != "internal_share" else set()
        mine = caller.user in named or bool(tag and tag["user_id"] == caller.user)
        if parties - not_others:
            whose = " (mine)" if mine else " (group)" if tag and tag["group_id"] else ""
            if effect.table == "processing_job" and not mine:
                whose = " " + effect.row["job_type"]
            found |= {key + whose for key in effect.keys()}
            continue
        if effect.table in ("system_setting", "voice_embedding_space"):
            found |= effect.keys()
        for column, table, row in world.references(effect.table, effect.after or {}, effect.columns or None):
            owners = world.parties(table, row)
            if table != "recording" and owners and not owners & not_others:
                found.add(f"{effect.table}.{column} -> {table}")
    return found


def has_rows(operation, world):
    return bool(operation.names(world.estates["owner"]) - NOT_ROWS)


@pytest.mark.parametrize("name", RECIPIENTS)
def test_a_recipient_causes_the_effects_of_the_share_level_only(world, name):
    caller = world.callers[name]
    seen, done = defaultdict(set), 0
    for operation in WRITES:
        if not has_rows(operation, world) or operation.endpoint in SIGN_IN:
            continue
        names = operation.names(world.estates["owner"]) - NOT_ROWS
        recording = names & {"recording", "event", "attachment", "ext_ref"}
        for foreign, greedy in ((names, True), (recording, False)):
            if not foreign:
                continue
            answer = ask(world, caller, operation, mixed(world, name, foreign), greedy)
            done += succeeded(operation, answer)
            assert not (found := gains(world, caller, operation, answer)), (operation.name, foreign, found)
            for key in on_others(world, caller, answer):
                seen[key].add(operation.name)
    more = {key: sorted(names) for key, names in seen.items() if key not in SHARE_EFFECTS[name]}
    assert not more, f"effects that a {name} may not cause: {more}"
    assert SHARE_EFFECTS[name] == set(seen), f"never seen: {sorted(SHARE_EFFECTS[name] - set(seen))}"
    assert done > 15, done


def absent(ids, names):
    """The same ids, with those in names replaced by ids that no row has."""
    gone = {name: MISSING + i if isinstance(ids[name], int) else MISSING_TEXT for i, name in enumerate(sorted(names))}
    return {**ids, **gone}


# Routes that answer 403 for a row of somebody else and 404 for a missing one.
# The id is a number that says nothing, and no content is given. A recording,
# a webhook, a token, a template, an upload, a bot, a notification and an
# attachment are answered alike, and a new route is expected to do the same.
TOLD_APART = {
    "api_v1.add_tags_to_recording", "api_v1.batch_update_recordings", "api_v1.delete_folder",
    "api_v1.delete_speaker", "api_v1.delete_tag", "api_v1.get_folder", "api_v1.remove_tag_from_recording",
    "api_v1.update_folder", "api_v1.update_recording", "api_v1.update_speaker", "api_v1.update_tag",
    "api_v1.v1_delete_job", "api_v1.v1_retry_job", "api_v1.v1_revoke_internal_share",
    "api_v1.v1_update_internal_share", "folders.assign_recording_folder", "folders.bulk_assign_folder",
    "folders.create_group_folder", "folders.delete_folder", "folders.get_group_folders",
    "folders.update_folder", "groups.add_team_member", "groups.delete_team", "groups.get_team",
    "groups.remove_team_member", "groups.sync_team_tag_shares", "groups.update_team",
    "groups.update_team_member", "recording_sessions.finalize_session", "recordings.add_tag_to_recording",
    "recordings.bulk_update_tags", "recordings.delete_job", "recordings.remove_tag_from_recording",
    "recordings.retry_failed_job", "shares.revoke_internal_share", "shares.update_internal_share",
    "tags.create_group_tag", "tags.delete_tag", "tags.get_group_tags", "tags.update_tag",
}
_VARYING = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z?")


def comparable(answer, ids, names):
    """What an answer says, without the ids that were sent, times and new ids."""
    sent = {str(ids[name]) for name in names} | {str(e.after["id"]) for e in answer.effects
                                                 if e.kind == "+" and "id" in e.after}

    def plain(value, key=None):
        if isinstance(value, dict):
            return {k: plain(v, k) for k, v in value.items() if k != "audio_revision"}
        if isinstance(value, list):
            return [plain(v, key) for v in value]
        if str(value) in sent:
            return "#"
        if isinstance(value, str):
            return re.sub(r"\b(%s)\b" % "|".join(map(re.escape, sent)), "#", _VARYING.sub("", value))
        return value
    return answer.status, answer.code, plain(answer.json())


def test_a_stranger_changes_nothing_of_others_and_learns_nothing_from_an_id(world):
    caller = world.callers["stranger"]
    bad, apart, asked = [], set(), 0
    for operation in OPERATIONS:
        names = operation.names(world.estates["owner"]) - NOT_ROWS
        if not names or operation.endpoint in SIGN_IN | PUBLIC_LINKS:
            continue
        for foreign in {frozenset(names), *(frozenset({n}) for n in names)}:
            theirs = mixed(world, "stranger", foreign)
            answer = ask(world, caller, operation, theirs)
            asked += 1
            if on_others(world, caller, answer) or gains(world, caller, operation, answer):
                bad.append((operation.name, sorted(foreign), sorted(on_others(world, caller, answer))))
            missing = absent(theirs, foreign)
            other = ask(world, caller, operation, missing)
            if comparable(answer, theirs, foreign) != comparable(other, missing, foreign):
                apart.add(operation.endpoint)
                assert answer.status == 403 and other.status in (403, 404) or answer.code is None and not answer.effects, (
                    operation.name, str(answer), str(other))
    assert not bad, bad
    assert apart == TOLD_APART, (sorted(apart - TOLD_APART), sorted(TOLD_APART - apart))
    assert asked > 250, asked


def rows_of(world, name):
    """The ids that only rows of this person have: ids are unique over all tables of the estates."""
    person, asking = world.users[name], world.users["stranger"]
    return {str(row["id"]) for table, rows in world.rows.items() for row in rows.values()
            if isinstance(row.get("id"), int) and row["id"] >= FIRST_ID
            and world.parties(table, row) & {person, asking} == {person}}


def test_no_list_names_a_row_of_somebody_else(world):
    """Every reading route with the ids of the caller."""
    asked, theirs, own = 0, rows_of(world, "owner"), 0
    texts = [world.estates["owner"][k] for k in ("session", "attachment", "public_id", "push_endpoint")]
    assert len(theirs) > 40, len(theirs)
    for name in ("stranger", "stranger session"):
        caller = world.callers[name]
        mine = {str(v) for v in world.estates["stranger"].values() if isinstance(v, int)}
        for operation in OPERATIONS:
            if not operation.reads or operation.endpoint in SIGN_IN:
                continue
            answer = ask(world, caller, operation, mixed(world, "stranger", ()))
            asked += succeeded(operation, answer)
            numbers = set(re.findall(r"\b\d+\b", answer.text))
            own += bool(numbers & mine)
            found = numbers & theirs | {text for text in texts if text in answer.text}
            assert not found, (operation.name, found)
    assert asked > 180 and own > 60, (asked, own)


def test_a_stranger_cannot_bring_own_rows_to_others(world):
    """Rows of one's own, in a body that also names the account and the group of somebody else."""
    caller = world.callers["stranger"]
    bad, done = [], 0
    for operation in WRITES:
        if operation.endpoint in SIGN_IN:
            continue
        answer = ask(world, caller, operation, mixed(world, "stranger", {"user", "group", "group_tag", "group_folder"}),
                     greedy=True)
        done += succeeded(operation, answer)
        found = [*on_others(world, caller, answer), *gains(world, caller, operation, answer)]
        if found:
            bad.append((operation.name, found))
    assert not bad, bad
    assert done > 80, done


def pointers_left(world, answer):
    """{table.column} of the rows that still name a row the request deleted."""
    def key(table, row):
        return tuple(row[c.name] for c in db.metadata.tables[table].primary_key.columns)

    gone, settled = defaultdict(set), set()
    for effect in answer.effects:
        if effect.kind == "-":
            gone[effect.table].add(effect.before.get("id"))
        if effect.before:
            settled |= {(effect.table, key(effect.table, effect.before), c) for c in effect.columns or effect.before}
    return {f"{name}.{column.name}" for name, rows in world.rows.items() for column in db.metadata.tables[name].columns
            for target in column.foreign_keys if gone[target.column.table.name]
            for row in rows.values() if row[column.name] in gone[target.column.table.name]
            and (name, key(name, row), column.name) not in settled}


def test_no_row_names_a_deleted_row(world):
    """A deletion takes the rows that name the deleted row with it, or clears the column."""
    left = defaultdict(set)
    for name in ("owner session", "admin session"):
        for operation, _greedy, answer in sweep(world, name, in_administration if name == "admin session" else lambda o: True):
            for pointer in pointers_left(world, answer):
                left[pointer].add(operation.name)
    assert not left, dict(left)


# --- effects -------------------------------------------------------------------------------------------

# What each effect may change on the recording and on the rows attached to it.
# A read changes nothing. A change is allowed when the route asked for one of
# the effects that include it and got a yes.
_NEW_TEXT = {"recording.title", "recording.title_source", "recording.transcription", "recording.summary",
             "recording.export_filename", "recording.status", "+processing_job", "+text_version"}
_SHARED = {"+internal_share", "+shared_recording_state"}
_UNSHARED = {"-internal_share", "+recording_tombstone"}
MAY_CHANGE = {
    "own_state": {f"{table}.{column}" for table in ("recording", "shared_recording_state")
                  for column in ("is_inbox", "is_highlighted", "is_archived")}
    | {"recording.notes", "shared_recording_state.personal_notes", "recording.export_filename",
       "+text_version", "text_version.last_at"},
    "personal_tag": {"+recording_tags", "-recording_tags"},
    "group_tag": {"+recording_tags", "-recording_tags"} | _UNSHARED,
    "unshare_group": {"-recording_tags"} | _UNSHARED,
    "order_tags": {"recording_tags.order"},
    "edit": _NEW_TEXT | {"-text_version", "text_version.last_at", "recording.participants", "+recording_external_ref", "-recording_external_ref",
                         "ambrose_chat.stale_at", "ambrose_chat.stale_reason"},
    "name_speakers": {"recording.transcription", "recording.participants", "recording.export_filename",
                      "recording.status", "+processing_job", "+speaker_snippet", "-speaker_snippet", "+text_version"},
    "delete_event": {"-event"},
    "reprocess": _NEW_TEXT | {"-event", "ambrose_chat.stale_at", "ambrose_chat.stale_reason"},
    "reset": {"recording.status", "recording.error_message"},
    "trim": {"+processing_job"},
    "index": {"+transcript_chunk", "-transcript_chunk"},
    "ask_model": {"+ambrose_chat", "ambrose_chat.last_activity_at"},
    "own_job": {"-processing_job", "recording.status"} | {
        f"processing_job.{column}" for column in ("status", "completed_at", "retry_after_at")},
    "share_user": _SHARED,
    "share_group": _SHARED,
    "change_share": {"internal_share.can_edit", "internal_share.can_reshare"},
    "lower_share": {"internal_share.can_edit", "internal_share.can_reshare"} | _UNSHARED,
    "public_link": {"+share"},
    "change_link": {"share.share_summary", "-share"},
    "move": {"recording.folder_id", "recording.folder_share_level"},
    "keeping": {"recording.deletion_exempt"},
    "add_file": {"+recording_attachment"},
    "remove_file": {"-recording_attachment"},
    "delete_audio": {"recording.audio_deleted_at"},
    "delete": {"+recording_tombstone", "speaker_voice_sample.recording_id"} | {f"-{table}" for table in (
        "recording", "event", "processing_job", "recording_attachment", "recording_external_ref", "recording_tags",
        "share", "internal_share", "shared_recording_state", "speaker_snippet", "transcript_chunk", "text_version",
        "ambrose_chat")},
}
# Effects that no request here causes, with the test that shows them
NOT_CAUSED = {"end_job": "tests/test_changes_by_others.py"}

# Routes that name a recording, or a row attached to it, and ask for no effect
ASKS_NOTHING = {
    "recordings.index": "the page of the interface, without anything of the recording",
    "inquire.create_inquire_session": "stores ids; a question is answered from the listed recordings only",
    "api_v1.v1_create_inquire_session": "as inquire.create_inquire_session",
    "speakers.delete_voice_sample": "a sample belongs to the voice profile of the user",
    "attachments.download_shared_attachment": "the secret of the public link",
    "admin.admin_job_details": "a job, for the administrator",
    "chats.get_chat": "the chat belongs to the caller; recording recipients own their own chats",
    "chats.update_chat": "the chat belongs to the caller; recording recipients own their own chats",
    "chats.delete_chat": "the chat belongs to the caller; recording recipients own their own chats",
    "chats.stop_message": "the chat belongs to the caller; recording recipients own their own chats",
}
# Routes that change recordings through something else they name
THROUGH = {
    "tags.delete_tag": "asks for keeping", "api_v1.delete_tag": "asks for keeping",
    "folders.delete_folder": "asks for keeping", "api_v1.delete_folder": "asks for keeping",
    "groups.delete_team": "the tags and folders of the group go; every recording is kept as before",
    "groups.sync_team_tag_shares": "shares as the tags on the recordings say already",
    "admin.admin_delete_user": "the account goes with its recordings",
    "speakers.delete_speaker": "the voice profile of the user", "api_v1.delete_speaker": "the voice profile of the user",
    "speakers.delete_all_speakers": "the voice profiles of the user",
    "speakers.clear_speaker_embeddings": "the voice profile of the user",
    "api_v1.v1_clear_speaker_embeddings": "the voice profile of the user",
    "speakers.delete_voice_sample": "the voice profile of the user",
    "admin.admin_process_recordings_for_inquire": "the search index, for the administrator",
    "admin.migrate_existing_recordings_api": "the search index, for the administrator",
    "admin.admin_jobs_clear": "the jobs that job_actions lists",
    "recordings.clear_completed_jobs": "the jobs that job_actions lists",
    "recordings.clear_failed_jobs": "the jobs that job_actions lists",
    "api_v1.v1_clear_completed_jobs": "the jobs that job_actions lists",
    "api_v1.v1_clear_failed_jobs": "the jobs that job_actions lists",
    "recordings.export_existing_recordings": "the export files of the user's own recordings",
    "chats.update_chat": "the saved chat belongs to the caller; owner-only",
    "chats.delete_chat": "the saved chat belongs to the caller; owner-only",
}


def recording_of(world, table, row):
    """The id of the recording that a row is, or is attached to, when it was there before the request."""
    found = row["id"] if table == "recording" else row.get("recording_id")
    return found if (found,) in world.rows["recording"] else None


def named_recordings(world, operation, ids):
    """The ids of the recordings that a request names, or names a row of."""
    named = {ids[name] for name in operation.names(ids) if name in ids}
    return {recording_of(world, table, row) for table, rows in world.rows.items() for row in rows.values()
            if row.get("id") in named} - {None}


@pytest.fixture(scope="module")
def on_recordings(world):
    """[(caller, operation, answer, ids)] of everybody who may do something with a recording of the owner."""
    found = [(world.callers[name], operation, answer, owner_ids(world, world.callers[name]))
             for name, asked in owner_side(world) for operation, _greedy, answer in asked]
    for name in RECIPIENTS:
        caller = world.callers[name]
        for operation in OPERATIONS:
            if has_rows(operation, world) and operation.endpoint not in SIGN_IN:
                ids = mixed(world, name, operation.names(world.estates["owner"]) - NOT_ROWS)
                found.append((caller, operation, ask(world, caller, operation, ids), ids))
    return found


def allowed_on(caller, answer, recording):
    """The effects a request asked for and got, within the scopes of its token."""
    return {effect for asked, effect, yes in answer.asked if yes and asked == recording
            and (caller.scopes is None or access.EFFECTS[effect].scope in caller.scopes)}


def test_a_route_that_names_a_recording_asks_for_an_effect(world, on_recordings):
    silent, checked = defaultdict(set), set()
    for caller, operation, answer, ids in on_recordings:
        if not succeeded(operation, answer):
            continue
        for recording in named_recordings(world, operation, ids):
            checked.add(operation.endpoint)
            answers = {yes for on, _effect, yes in answer.asked if on == recording}
            # A bulk route succeeds and names what it left out
            left_out = answers == {False} and not operation.reads
            if not left_out and not allowed_on(caller, answer, recording):
                silent[operation.endpoint].add(caller.name)
    assert set(silent) == set(ASKS_NOTHING), (
        f"ask src/services/recording_access.py for the effect, with its token scope: "
        f"{({k: sorted(v) for k, v in silent.items() if k not in ASKS_NOTHING})}; "
        f"no longer needed in ASKS_NOTHING: {sorted(set(ASKS_NOTHING) - set(silent))}")
    assert len(checked) > 100, len(checked)


def test_a_route_changes_on_a_recording_what_its_effects_include(world, on_recordings):
    wrong, through, seen = defaultdict(set), set(), defaultdict(set)
    for caller, operation, answer, _ids in on_recordings:
        for effect in answer.effects:
            recording = recording_of(world, effect.table, effect.before or effect.after)
            if recording is None:
                continue
            allowed = allowed_on(caller, answer, recording)
            for key in effect.keys():
                reasons = {name for name in allowed if key in MAY_CHANGE.get(name, ())}
                for name in reasons:
                    seen[name].add(key)
                if not reasons and operation.endpoint in THROUGH:
                    through.add(operation.endpoint)
                    if "keeping" in THROUGH[operation.endpoint] and (recording, "keeping") not in {
                            asked[:2] for asked in answer.asked}:
                        wrong[operation.name].add((key, "keeping was not asked"))
                elif not reasons:
                    wrong[operation.name].add((key, tuple(sorted(allowed))))
    assert not wrong, f"changes that no effect the route asked for includes: {dict(wrong)}"
    assert through == set(THROUGH), f"no longer needed in THROUGH: {sorted(set(THROUGH) - through)}"
    unseen = {name: sorted(keys - seen[name] - ON_POSTGRESQL) for name, keys in MAY_CHANGE.items()
              if keys - seen[name] - ON_POSTGRESQL}
    assert not unseen, f"never seen in MAY_CHANGE: {unseen}"


def test_every_effect_of_the_table_is_asked_for(on_recordings):
    caused = {effect for _caller, _operation, answer, _ids in on_recordings
              for _on, effect, yes in answer.asked if yes}
    assert caused == set(access.EFFECTS) - set(NOT_CAUSED)


def test_every_job_type_names_its_effect():
    assert set(JOB_EFFECTS) == set(JOB_RUNNERS)
    assert set(JOB_EFFECTS.values()) <= set(access.EFFECTS)


# --- nobody, ended credentials ------------------------------------------------------------------------

# Routes that answer without a sign-in
PUBLIC_LINKS = {"attachments.download_shared_attachment", "shares.get_shared_audio", "shares.view_shared_recording"}
PUBLIC = {
    "api_v1.get_docs", "api_v1.get_openapi_spec", "api_v1.get_sso_status", "api_v1.v1_native_auth_config",
    "auth.forgot_password", "auth.login", "auth.resend_verification", "auth.reset_password", "auth.sso_login",
    "push.get_push_config", "recordings.get_recordings", "robots_txt", "service_worker", "system.get_csrf_token",
}
# What they may change: nothing but the link that is sent to the address of the account
PUBLIC_EFFECTS = {"@mail", "user.password_reset_token", "user.password_reset_sent_at",
                  "user.email_verification_token", "user.email_verification_sent_at"}


@pytest.mark.parametrize("name", ["anonymous", "expired token", "revoked token", "ended session"])
def test_without_a_valid_sign_in_only_the_public_routes_answer(world, name):
    caller = world.callers[name]
    ids = owner_ids(world, caller, knows=False)
    answered, effects = set(), set()
    for operation in OPERATIONS:
        # The logout token of the SSO provider stands for the caller of the back-channel logout
        # (tests/test_sso_backchannel_logout.py).
        if operation.endpoint in {"auth.register", "auth.sso_callback", "static", "meeting_bots.meeting_bot_webhook",
                                  "auth.sso_backchannel_logout"}:
            continue
        answer = ask(world, caller, operation, ids, greedy=not operation.reads)
        effects |= answer.keys()
        if not answer.refused:
            answered.add(operation.endpoint)
        assert not answer.session.get("_user_id") or name == "ended session", operation.name
    assert answered - PUBLIC - PUBLIC_LINKS == set()
    assert {k for k in effects if not k.startswith(("+login_failure", "login_failure."))} <= PUBLIC_EFFECTS, effects
    if name == "anonymous":
        assert answered == PUBLIC | PUBLIC_LINKS


# --- administration and CSRF --------------------------------------------------------------------------

# Below /admin, and open to somebody who administers a group
GROUP_ADMINISTRATION = {"admin.admin", "admin.admin_get_users"}


@pytest.mark.parametrize("name", ["owner session", "owner full token", "gadmin", "resharer", "stranger",
                                  "stranger session", "anonymous"])
def test_only_an_administrator_uses_the_administration(world, name):
    caller, refused = world.callers[name], 0
    ids = owner_ids(world, caller, knows=False)
    for operation in OPERATIONS:
        if not in_administration(operation):
            continue
        answer = ask(world, caller, operation, ids, greedy=not operation.reads)
        assert not answer.keys(), (operation.name, str(answer))
        if operation.endpoint in GROUP_ADMINISTRATION:
            continue
        assert answer.refused, (operation.name, str(answer))
        refused += 1
    assert refused > 55, refused


def test_the_administration_is_every_route_that_only_an_administrator_may_use(world):
    """Under another address, a route for administrators would not be asked above."""
    owner = {o.name for o, more, answer in sweep(world, "owner session") if answer.status == 403 and not more}
    administrator = {o.name for o in OPERATIONS if o.name in owner
                     and ask(world, world.callers["admin session"], o, owner_ids(world, world.callers["admin session"])).ok}
    assert administrator <= {o.name for o in OPERATIONS if in_administration(o)}, administrator


# Checked in another way: the signature of the sender (the meeting bot service, the
# SSO provider), and the site the browser names
NO_CSRF_TOKEN = {"auth.sso_backchannel_logout", "meeting_bots.meeting_bot_webhook", "recordings.share_target"}


def test_a_session_changes_nothing_without_a_csrf_token(world):
    caller = world.callers["owner session"]
    ids, refused = owner_ids(world, caller), 0
    for operation in WRITES:
        if operation.endpoint in NO_CSRF_TOKEN:
            continue
        answer = ask(world, caller, operation, ids, csrf=False)
        assert answer.status == 400 and "csrf" in answer.text.lower(), (operation.name, str(answer))
        assert not answer.keys(), (operation.name, str(answer))
        # A token that is not valid does not stand in for the CSRF token
        path, body = operation.request(world.prepare(operation.endpoint, ids))
        body["headers"] = {**body.get("headers", {}), "Authorization": "Bearer none"}
        answer = world.ask(caller, operation.method, path, body, csrf=False)
        assert not answer.keys() and not answer.ok, (operation.name, str(answer))
        refused += 1
    assert refused > 250, refused


# Reading routes that change a row, which a link on another site could open
READS_WITH_EFFECTS = {
    # The answer of the identity provider, checked by the state in the session
    "auth.sso_callback": {"+user", "+sso_browser_session"},
    # The link sent to the address, with a signed token
    "auth.verify_email": {"user.email_verified", "user.email_verification_token"},
}


def test_reading_changes_nothing(world):
    seen = defaultdict(set)
    for name in ("owner session", "admin session"):
        for operation, _greedy, answer in sweep(world, name):
            if operation.reads and answer.keys():
                seen[operation.endpoint] |= answer.keys()
    assert dict(seen) == READS_WITH_EFFECTS
