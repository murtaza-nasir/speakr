"""
Authentication and user management routes.

This blueprint handles user registration, login, logout, account management,
and password changes.
"""

import os
import re
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, session, current_app, make_response, g
from markupsafe import escape
from flask_login import login_user, logout_user, login_required, current_user
from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField, BooleanField
from wtforms.validators import DataRequired, Length, Email, EqualTo, ValidationError
from email_validator import validate_email, EmailNotValidError
import markdown

from src.database import db
from src.models import User, SystemSetting, GroupMembership
from src.utils import password_check, is_safe_url
from src.utils.security import bcrypt_input
from src.utils.search import text_equals
from src.services import audit, login_lock
from src.services.account_access import revoke_api_tokens
from src.services.account_approval import ApprovalPending, approval_pending, approval_required
from src.services.session_policy import sign_out_everywhere_forced, signs_out_everywhere
from src.config.settings_spec import FALSE_WORDS, TRUE_WORDS
from src.config.app_config import legacy_asr_endpoint
from src.utils.token_auth import browser_session_refusal, signed_in_by_session
from src.utils.localization import format_file_size, format_number, translate, api_error, request_language, LazyTranslation
from src.auth import ldap_signin, sso_groups
from src.auth.sso import (
    init_sso_client,
    is_sso_enabled,
    get_sso_config,
    get_sso_client,
    create_or_update_sso_user,
    record_object_id,
    resolve_userinfo,
    update_user_profile_from_claims,
    GroupClaimUnavailable,
)
from src.auth.sso_native_codes import (
    is_native_server_sso_allowed,
    is_valid_native_redirect,
    is_valid_pkce_challenge,
    issue_native_sso_code,
)
from src.services.email import (
    is_email_verification_enabled,
    is_email_verification_required,
    is_smtp_configured,
    can_email_user,
    send_verification_email,
    send_password_reset_email,
    verify_email_token,
    verify_reset_token,
    stored_token_matches,
    can_resend_verification,
    can_resend_password_reset,
)

# Create blueprint
auth_bp = Blueprint('auth', __name__)


@auth_bp.context_processor
def inject_page_translation():
    """Server-side text for the sign-in pages (login, register, auth/*).

    These pages are plain forms that work without JavaScript, so their text
    is translated here rather than by i18n.js: ``t('key', name=value)`` in
    the viewer's language (their interface language when signed in, else
    the browser's Accept-Language), and ``page_language`` for <html lang>.
    """
    language = request_language()
    return {
        't': lambda key, **params: translate(key, language, **params),
        'page_language': language,
    }

# Import these from app after initialization
bcrypt = None
csrf = None
limiter = None

def init_auth_extensions(_bcrypt, _csrf, _limiter):
    """Initialize extensions after app creation."""
    global bcrypt, csrf, limiter
    bcrypt = _bcrypt
    csrf = _csrf
    limiter = _limiter


from src.utils.rate_limit import make_rate_limit as _make_rate_limit

rate_limit = _make_rate_limit(lambda: limiter)


# --- Forms ---

# Trim + lowercase an email field before validators run. Fixes the mobile
# autofill case where a trailing space makes Email() reject an otherwise-valid
# address, and normalizes what gets stored so accounts stay case-consistent.
_normalize_email_filter = lambda x: x.strip().lower() if x else x

# Validator messages in the language of the request that shows them (#477).
_REQUIRED = LazyTranslation('server.form.required')
_INVALID_EMAIL = LazyTranslation('server.form.invalidEmail')

_DOMAIN_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$')


class AccountEmail:
    """WTForms Email(), plus addresses on special-use domains such as .local (#551).

    email_validator refuses special-use and reserved domains (.local, .home.arpa
    and others) whatever its options, so an internal mail domain cannot pass
    Email(). Registration accepts such an address when its domain is listed in
    REGISTRATION_ALLOWED_DOMAINS, and sign-in accepts any well-formed one, since
    it only looks the account up. For these addresses only the part before the
    @ is checked by email_validator.
    """

    def __init__(self, any_domain=False):
        self.any_domain = any_domain
        self.email = Email(message=_INVALID_EMAIL)

    def __call__(self, form, field):
        try:
            self.email(form, field)
            return
        except ValidationError:
            local, at, domain = (field.data or '').rpartition('@')
            if not (at and local and _DOMAIN_RE.match(domain)):
                raise
            if not (self.any_domain or domain in registration_allowed_domains()):
                raise
            try:
                validate_email(f'{local}@example.com', check_deliverability=False)
            except EmailNotValidError:
                raise ValidationError(_INVALID_EMAIL) from None


class RegistrationForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(message=_REQUIRED),
        Length(min=2, max=20, message=LazyTranslation('server.form.usernameLength', min=2, max=20))])
    email = StringField('Email', filters=[_normalize_email_filter], validators=[
        DataRequired(message=_REQUIRED), AccountEmail()])
    password = PasswordField('Password', validators=[DataRequired(message=_REQUIRED), password_check])
    confirm_password = PasswordField('Confirm Password', validators=[
        DataRequired(message=_REQUIRED),
        EqualTo('password', message=LazyTranslation('server.form.passwordsMustMatch'))])
    submit = SubmitField('Sign Up')

    def validate_username(self, username):
        user = User.query.filter_by(username=username.data).first()
        if user:
            raise ValidationError(translate('server.form.usernameTaken'))
        from src.services.user_lookup import username_imitates_email
        if username_imitates_email(username.data, self.email.data):
            raise ValidationError(translate('server.form.usernameNotEmail'))

    def validate_email(self, email):
        # Case-insensitive so a case-variant of an existing address can't be
        # registered as a separate account.
        if User.find_by_email(email.data):
            raise ValidationError(translate('server.form.emailTaken'))


class LoginIdentifier:
    """The sign-in field: an email address, as AccountEmail(any_domain=True)
    checks it. With LDAP sign-in on, a login of the directory that is not an
    email address (such as a sAMAccountName) is accepted too."""

    def __init__(self):
        self.email = AccountEmail(any_domain=True)

    def __call__(self, form, field):
        if ldap_signin.is_ldap_enabled() and len(field.data or '') <= ldap_signin.MAX_LOGIN_LENGTH:
            return
        self.email(form, field)


class LoginForm(FlaskForm):
    email = StringField('Email', filters=[_normalize_email_filter], validators=[
        DataRequired(message=_REQUIRED), LoginIdentifier()])
    password = PasswordField('Password', validators=[DataRequired(message=_REQUIRED)])
    remember = BooleanField('Remember Me')
    submit = SubmitField('Login')


# --- Helper Functions ---

def registration_enabled() -> bool:
    """Whether self-service registration is open (ALLOW_REGISTRATION).

    The /register route and the login page's register link both ask this, so
    the page never advertises a route that refuses (#479). Read per request:
    the environment can change under the test suite.
    """
    from src.utils import system_settings
    return bool(system_settings.get('allow_registration'))


def registration_allowed_domains() -> list:
    """The domains in REGISTRATION_ALLOWED_DOMAINS, lowercased; empty when unset."""
    from src.utils import system_settings
    domains = system_settings.get('registration_allowed_domains') or ''
    return [d.strip().lower() for d in domains.split(',') if d.strip()]


def is_registration_domain_allowed(email: str) -> bool:
    """Check if email domain is allowed for registration.

    Returns True if no domain restrictions are configured or if the
    email domain is in the allowed list.
    """
    if not email:
        return False

    allowed = registration_allowed_domains()
    if not allowed:
        return True  # No restriction configured

    parts = email.lower().rsplit('@', 1)
    if len(parts) != 2:
        return False  # Invalid email format

    domain = parts[1]
    return domain in allowed


def _voice_identify_available(user) -> bool:
    """Whether Account settings offers the voice scope for a new API token
    (src/services/voice_identify.py): the server setting and the permission."""
    from src.services import voice_identify
    return voice_identify.available_for(user)


def _meeting_calendar_available(user) -> bool:
    """Whether Account settings has the Calendar tab (Outlook calendar for the
    meeting bot): configured, switched on, and the bot permission."""
    from src.services.meeting_calendar import service as meeting_calendar
    return meeting_calendar.available_for(user)


def _email_notifications_available(user) -> bool:
    """Whether to offer this user the completion-email toggle (#386).

    Offering a switch that cannot do anything is worse than hiding it, so the
    account page asks the same question the sender will ask: is SMTP set up,
    and is this user's address one we can actually deliver to.
    """
    return can_email_user(user)


def _admin_disabled_setting(key, default=False):
    """Whether a global admin switch is on, normalising the strings
    SystemSetting stores for boolean rows."""
    value = SystemSetting.get_setting(key, default)
    return value if isinstance(value, bool) else str(value).lower() == 'true'


# --- Routes ---

@auth_bp.route('/api/user/timezone', methods=['POST'])
@login_required
def record_timezone():
    """Save the browser's timezone for a user in 'auto' mode (#412).

    Sent by static/js/timezone-sync.js once per browser session. A user who
    chose a zone in Account settings keeps it.
    """
    from src.utils.timezones import record_browser_timezone, user_timezone, MODE_AUTO
    from src.utils.request_body import json_object_body
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    if record_browser_timezone(current_user, data.get('timezone')):
        db.session.commit()
    return jsonify({
        'timezone': user_timezone(current_user),
        'mode': current_user.timezone_mode or MODE_AUTO,
    })


@auth_bp.route('/register', methods=['GET', 'POST'])
@rate_limit("10 per minute")
def register():
    if not registration_enabled():
        flash(translate('server.flash.registrationDisabled'), 'danger')
        return redirect(url_for('auth.login'))

    if current_user.is_authenticated:
        return redirect(url_for('recordings.index'))

    form = RegistrationForm()
    if form.validate_on_submit():
        # Check if email domain is allowed
        if not is_registration_domain_allowed(form.email.data):
            flash(translate('server.flash.registrationRestricted'), 'danger')
            return render_template('register.html', title='Register', form=form)

        hashed_password = bcrypt.generate_password_hash(form.password.data).decode('utf-8')

        # Set email_verified based on whether verification is enabled
        # If verification is enabled, new users start unverified
        # If disabled, new users are considered verified by default
        email_verified = not is_email_verification_enabled()

        user = User(
            username=form.username.data,
            email=form.email.data,
            password=hashed_password,
            email_verified=email_verified,
            approved=not approval_required()
        )
        from src.services.storage_quota import default_quota_mb
        user.storage_quota_mb = default_quota_mb()
        from src.services.user_defaults import apply_new_user_defaults
        apply_new_user_defaults(user)
        db.session.add(user)
        db.session.flush()
        audit.record_in_tx('auth.registered', target_user_id=user.id)
        db.session.commit()

        # Send verification email if enabled
        if is_email_verification_enabled() and is_smtp_configured():
            if send_verification_email(user):
                return render_template('auth/check_email.html',
                                     title='Check Your Email',
                                     email=user.email,
                                     action='verification')
            else:
                # Email failed to send, but account was created
                flash(translate('server.flash.accountCreatedVerificationFailed'), 'warning')
                return redirect(url_for('auth.login'))

        if not user.approved:
            flash(translate('server.flash.accountCreatedPendingApproval'), 'warning')
        else:
            flash(translate('server.flash.accountCreated'), 'success')
        return redirect(url_for('auth.login'))

    return render_template('register.html', title='Register', form=form)


def _password_result(user, password):
    """(accepted, reason): reason is the audit code of a refusal, else None."""
    matches = bcrypt.check_password_hash(user.password, bcrypt_input(password))
    max_attempts, minutes = login_lock.lock_settings()
    if max_attempts == 0:
        return matches, (None if matches else 'bad_password')
    key = login_lock.client_key(request.remote_addr)
    if login_lock.is_locked(user.id, key):
        return False, 'locked'
    if matches:
        login_lock.clear_failures(user.id, key)
        db.session.commit()
        return True, None
    login_lock.record_failure(user.id, key, max_attempts, minutes)
    return False, 'bad_password'


def _audit_login_failed(user, reason, method='password'):
    """One row per minute per address and account. The typed address is never stored."""
    audit.record('auth.login.failed', outcome='failed',
                 target_user_id=user.id if user is not None else None,
                 details={'reason': reason, 'method': method}, dedup=audit.DEDUP_LOGIN_FAILED)


_dummy_password_hash = None


def _dummy_password_check(password):
    """Run a bcrypt check of the same cost as a real one, for a sign-in with no
    local password to compare against (#534), so the response time does not
    show whether the address is registered. Always returns False."""
    global _dummy_password_hash
    if _dummy_password_hash is None:
        _dummy_password_hash = bcrypt.generate_password_hash(os.urandom(16).hex()).decode('utf-8')
    # Only this check gets the shortened password: an LDAP sign-in needs all of it
    bcrypt.check_password_hash(_dummy_password_hash, bcrypt_input(password))
    return False


def ldap_refusal_message(refusal):
    """The message of a refusal of an LDAP sign-in that is given only after
    the directory accepted the password; None for every other refusal, which
    gets the general message."""
    if refusal == ldap_signin.REFUSAL_GROUP:
        return translate('server.flash.ldapGroupNotAllowed')
    if refusal == ldap_signin.REFUSAL_PENDING:
        return translate('server.flash.loginPendingApproval')
    if refusal == ldap_signin.REFUSAL_ACCOUNT:
        return translate('server.flash.ldapSignInRefused')
    return None


def password_sign_in_method():
    """'ldap' when the last authenticate_password_credentials call of this
    request went to the LDAP directory, else 'password'. For the audit log."""
    return getattr(g, 'password_sign_in_method', 'password')


def authenticate_password_credentials(identifier, password, *, allow_username=False):
    """Verify local password credentials with timing-safe bcrypt, lockout,
    SSO password-disable check, email verification check, and audit logging.

    With LDAP sign-in on (src/auth/ldap_signin.py), credentials that the
    local check did not accept are checked against the directory.

    Returns ``(user, None)`` on success or ``(user_or_none, refusal_code)`` on
    refusal where ``refusal_code`` is one of ``'password_login_disabled'``,
    ``'unverified_email'``, a refusal of ``ldap_refusal_message``, or an
    invalid-credential reason.
    """
    g.password_sign_in_method = 'password'
    sso_enabled = is_sso_enabled()
    sso_config = get_sso_config() if sso_enabled else {}
    password_login_disabled = bool(sso_enabled and sso_config.get('disable_password_login', False))

    # No account has a NUL character in its email or username, and
    # PostgreSQL refuses a query with one, so such a login is not looked up.
    lookup = identifier if identifier and '\x00' not in identifier else None
    user = User.find_by_email(lookup) if lookup else None
    if user is None and allow_username and lookup:
        user = User.query.filter(text_equals(User.username, lookup)).first()

    # Every attempt pays for one bcrypt check and gets the same message,
    # whether or not the account exists or has a local password (#534).
    # The local password of an account that is linked to the directory is
    # not accepted while LDAP is on: its password is that of the directory.
    counted_user_id = None
    if user and user.password and not ldap_signin.is_ldap_managed(user):
        accepted, refusal = _password_result(user, password)
        if refusal == 'bad_password' and login_lock.lock_settings()[0]:
            counted_user_id = user.id
    else:
        accepted = _dummy_password_check(password)
        refusal = 'no_local_password' if user else 'unknown_account'

    if password_login_disabled and not (accepted and user.is_admin):
        # Only an admin with the correct password gets past this.
        _audit_login_failed(user, 'password_login_disabled')
        return user, 'password_login_disabled'

    # The directory is asked only for credentials the local check did not
    # accept, so local accounts keep working when the directory is down, and
    # never for an account that is locked here. SSO_DISABLE_PASSWORD_LOGIN
    # (handled above) turns LDAP sign-in off too.
    if not accepted and refusal != 'locked' and ldap_signin.is_ldap_enabled():
        g.password_sign_in_method = 'ldap'
        ldap_user, ldap_refusal = ldap_signin.sign_in(identifier, password, counted_user_id=counted_user_id)
        if ldap_refusal is None:
            # The directory vouches for the address; no verification email.
            return ldap_user, None
        # When the directory found no entry, or a wrong local password was
        # counted and the directory named no account, the attempt stays the
        # failure of the local account, below. Every other refusal is that
        # of the directory.
        local_failure = user is not None and ldap_user is None and (
            refusal == 'bad_password' or ldap_refusal == 'unknown_account')
        if not local_failure:
            _audit_login_failed(ldap_user or user, ldap_refusal, method='ldap')
            return ldap_user or user, ldap_refusal
        g.password_sign_in_method = 'password'
    if not accepted:
        _audit_login_failed(user, refusal)
        return user, refusal or 'invalid_credentials'
    if is_email_verification_required() and not user.email_verified:
        _audit_login_failed(user, 'unverified_email')
        return user, 'unverified_email'
    if approval_pending(user):
        _audit_login_failed(user, 'pending_approval')
        return user, 'pending_approval'
    from src.auth.ldap_sync import forget_mark
    forget_mark(user)
    return user, None


@auth_bp.route('/login', methods=['GET', 'POST'])
@rate_limit("10 per minute")
def login():
    if current_user.is_authenticated:
        return redirect(url_for('recordings.index'))

    sso_enabled = is_sso_enabled()
    sso_config = get_sso_config()
    if sso_enabled:
        init_sso_client(current_app)

    password_login_disabled = sso_enabled and sso_config.get('disable_password_login', False)

    form = LoginForm()
    if form.validate_on_submit():
        user, refusal = authenticate_password_credentials(form.email.data, form.password.data)
        if refusal == 'password_login_disabled':
            flash(translate('server.flash.passwordLoginDisabled'), 'warning')
        elif refusal == 'unverified_email':
            # Store user email in session for resend functionality
            session['unverified_email'] = user.email
            return render_template('auth/check_email.html',
                                 title='Email Verification Required',
                                 email=user.email,
                                 action='verification_required',
                                 show_resend=True)
        elif refusal == 'pending_approval':
            flash(translate('server.flash.loginPendingApproval'), 'warning')
        elif ldap_refusal_message(refusal):
            flash(ldap_refusal_message(refusal), 'danger')
        elif refusal is not None:
            flash(translate('server.flash.loginFailed'), 'danger')
        else:

            # Rotate the session on authentication so a pre-existing
            # (possibly fixated) session ID cannot be reused after login.
            session.clear()
            login_user(user, remember=form.remember.data)
            audit.record('auth.login.succeeded', actor_kind='session', actor_user_id=user.id,
                         details={'method': password_sign_in_method(), 'remember': bool(form.remember.data)})
            next_page = request.args.get('next')
            if not is_safe_url(next_page):
                return redirect(url_for('recordings.index'))
            return redirect(next_page) if next_page else redirect(url_for('recordings.index'))

    return render_template(
        'login.html',
        title='Login',
        form=form,
        sso_enabled=sso_enabled,
        sso_provider_name=sso_config.get('provider_name', 'SSO'),
        password_login_disabled=password_login_disabled,
        ldap_enabled=ldap_signin.is_ldap_enabled()
    )


@auth_bp.route('/auth/sso/login')
@rate_limit("10 per minute")
def sso_login():
    if not is_sso_enabled():
        flash(translate('server.flash.ssoNotConfigured'), 'danger')
        return redirect(url_for('auth.login'))

    oauth = get_sso_client() or init_sso_client(current_app)
    if not oauth:
        flash(translate('server.flash.ssoClientFailed'), 'danger')
        return redirect(url_for('auth.login'))

    next_url = request.args.get('next')
    if next_url and is_safe_url(next_url):
        session['sso_next'] = next_url
    else:
        session.pop('sso_next', None)
    # "Remember me" on the sign-in page, as for a password sign-in (#437)
    session['sso_remember'] = request.args.get('remember') == '1'
    native_challenge = request.args.get('native_challenge')
    native_redirect = request.args.get('native_redirect')
    if (is_native_server_sso_allowed()
            and is_valid_pkce_challenge(native_challenge)
            and is_valid_native_redirect(native_redirect)):
        session['sso_native_challenge'] = native_challenge
        session['sso_native_redirect'] = native_redirect
    else:
        session.pop('sso_native_challenge', None)
        session.pop('sso_native_redirect', None)

    return _leave_for_provider(oauth.sso.authorize_redirect(redirect_uri=get_sso_config().get('redirect_uri')))


def _leave_for_provider(provider_redirect):
    """Send the browser on to the identity provider from a page, not with a 302.

    The sign-in and link buttons are forms, and browsers apply the CSP
    form-action directive to every redirect that follows a form submission,
    so a 302 to the provider is blocked by form-action 'self' (#496).
    """
    location = escape(provider_redirect.headers['Location'])
    label = escape(translate('authPages.signInWith', provider=get_sso_config().get('provider_name') or 'SSO'))
    response = make_response(
        '<!doctype html><html><head><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={location}"></head>'
        f'<body><a href="{location}">{label}</a></body></html>'
    )
    response.headers['Cache-Control'] = 'no-store'
    return response


@auth_bp.route('/auth/sso/callback')
@rate_limit("20 per minute")
def sso_callback():
    if not is_sso_enabled():
        flash(translate('server.flash.ssoNotConfigured'), 'danger')
        return redirect(url_for('auth.login'))

    # Taken out of the session first, so a cancelled or failed attempt leaves
    # no pending link for the next SSO sign-in in this browser
    # (GHSA-w7wf-8p3w-rmj7).
    link_user_id = session.pop('sso_link_user_id', None)
    if link_user_id:
        refusal = browser_session_refusal() if current_user.is_authenticated else None
        if refusal:
            return refusal
    next_url = session.pop('sso_next', None)
    remember = bool(session.pop('sso_remember', False))
    native_challenge = session.pop('sso_native_challenge', None)
    native_redirect = session.pop('sso_native_redirect', None)

    oauth = get_sso_client() or init_sso_client(current_app)
    if not oauth:
        flash(translate('server.flash.ssoClientFailed'), 'danger')
        return redirect(url_for('auth.login'))

    try:
        token = oauth.sso.authorize_access_token()
        userinfo = resolve_userinfo(oauth, token)
    except GroupClaimUnavailable as e:
        current_app.logger.warning(f"SSO sign-in refused: a group rule is set and the groups are unknown: {e}")
        _audit_login_failed(None, 'sso_groups_unavailable', method='sso')
        flash(translate('server.flash.ssoLoginFailed'), 'danger')
        return redirect(url_for('auth.account' if link_user_id else 'auth.login'))
    except Exception as e:
        current_app.logger.warning(f"SSO callback error: {e}")
        _audit_login_failed(None, 'sso_error', method='sso')
        flash(translate('server.flash.ssoLoginFailed'), 'danger')
        return redirect(url_for('auth.login'))

    subject = userinfo.get('sub')
    if not subject:
        _audit_login_failed(None, 'sso_error', method='sso')
        flash(translate('server.flash.ssoMissingSubject'), 'danger')
        return redirect(url_for('auth.login'))

    cfg = get_sso_config()

    # A link completes only for the signed-in user who asked for it. A stale
    # value from another user is ignored, and the callback continues as an
    # ordinary SSO sign-in.
    if link_user_id and not (current_user.is_authenticated
                             and str(current_user.id) == str(link_user_id)):
        current_app.logger.warning("SSO callback: ignored a pending account link that does not belong to the signed-in user")
        link_user_id = None
        next_url = None

    # SSO_ALLOWED_GROUPS (#839) applies to a sign-in and to a link alike: an
    # identity outside the groups creates, links and signs in to nothing.
    if not sso_groups.is_allowed(userinfo, 'SSO account link' if link_user_id else 'SSO sign-in'):
        _audit_login_failed(current_user if link_user_id else None, 'sso_group_not_allowed', method='sso')
        flash(translate('server.sso.groupNotAllowed'), 'danger')
        return redirect(url_for('auth.account' if link_user_id else 'auth.login'))

    if link_user_id:
        target_user = db.session.get(User, int(link_user_id))
        if not target_user:
            flash(translate('server.flash.ssoLinkUserNotFound'), 'danger')
            return redirect(url_for('auth.account'))

        if ldap_signin.is_ldap_managed(target_user):
            flash(translate('server.sso.accountOfDirectory'), 'danger')
            return redirect(url_for('auth.account'))

        if target_user.sso_subject:
            flash(translate('server.flash.ssoAlreadyLinkedUnlinkFirst'), 'danger')
            return redirect(url_for('auth.account'))

        existing = User.query.filter_by(sso_subject=subject).first()
        if existing and existing.id != target_user.id:
            flash(translate('server.flash.ssoAlreadyLinked'), 'danger')
            return redirect(url_for('auth.account'))

        update_user_profile_from_claims(target_user, userinfo)
        target_user.sso_provider = cfg.get('provider_name', 'SSO')
        target_user.sso_subject = subject
        record_object_id(target_user, userinfo)
        audit.record_in_tx('auth.sso.linked', target_user_id=target_user.id)
        db.session.commit()
        flash(translate('server.flash.ssoLinked'), 'success')
        return redirect(url_for('auth.account'))

    try:
        user = create_or_update_sso_user(userinfo)
    except ApprovalPending as e:
        # A known account; nothing was linked or changed
        _audit_login_failed(e.user, 'pending_approval', method='sso')
        flash(translate('server.flash.loginPendingApproval'), 'warning')
        return redirect(url_for('auth.login'))
    except PermissionError as e:
        _audit_login_failed(None, 'sso_error', method='sso')
        flash(str(e), 'danger')
        return redirect(url_for('auth.login'))
    except ValueError as e:
        _audit_login_failed(None, 'sso_error', method='sso')
        flash(str(e), 'danger')
        return redirect(url_for('auth.login'))
    except Exception as e:
        current_app.logger.warning(f"SSO login error: {e}")
        _audit_login_failed(None, 'sso_error', method='sso')
        flash(translate('server.flash.ssoLoginIncomplete'), 'danger')
        return redirect(url_for('auth.login'))

    if approval_pending(user):
        _audit_login_failed(user, 'pending_approval', method='sso')
        flash(translate('server.flash.loginPendingApproval'), 'warning')
        return redirect(url_for('auth.login'))

    # SSO_ADMIN_GROUPS (#839): the admin right follows the group claim of
    # this sign-in. A failure ends the sign-in, so that an account that
    # should lose the right is not signed in with it.
    try:
        sso_groups.sync_admin(user, userinfo)
    except Exception as e:
        db.session.rollback()
        current_app.logger.warning(f"SSO admin mapping error: {e}")
        _audit_login_failed(None, 'sso_error', method='sso')
        flash(translate('server.flash.ssoLoginIncomplete'), 'danger')
        return redirect(url_for('auth.login'))

    from src.auth.ldap_sync import forget_mark
    forget_mark(user)

    if native_challenge and native_redirect and not link_user_id:
        if (is_native_server_sso_allowed()
                and is_valid_pkce_challenge(native_challenge)
                and is_valid_native_redirect(native_redirect)):
            code = issue_native_sso_code(user.id, native_challenge, native_redirect)
            resp = redirect(f'{native_redirect}?code={code}')
            resp.headers['Cache-Control'] = 'no-store'
            return resp

    # Rotate the session on authentication (see the password login).
    # remember/next_url were already taken out of the session above.
    session.clear()
    login_user(user, remember=remember)
    # The SSO session of the provider, so that its back-channel logout ends
    # this browser session too (src/auth/sso_logout.py). Only the ID token
    # names it.
    from src.auth.sso_logout import bind_session
    bind_session(user, (token.get('userinfo') or {}).get('sid'))
    audit.record('auth.login.succeeded', actor_kind='session', actor_user_id=user.id,
                 details={'method': 'sso', 'remember': remember})

    if next_url and is_safe_url(next_url):
        return redirect(next_url)
    return redirect(url_for('recordings.index'))


@auth_bp.route('/auth/sso/backchannel-logout', methods=['POST'])
@rate_limit("60 per minute", deduct_when=lambda response: response.status_code == 400)
def sso_backchannel_logout():
    """OpenID Connect Back-Channel Logout 1.0 (src/auth/sso_logout.py).

    The identity provider POSTs ``logout_token`` as a form field when a person
    signs out there. No session and no CSRF token: the signed logout token is
    the only credential. 200 with an empty body when the token is valid, also
    when no session had to end; 400 with ``invalid_request`` otherwise. The
    answer is never cached. Only refused tokens count toward the rate limit,
    because every logout comes from the address of the provider."""
    from src.auth import sso_logout
    value = request.form.get('logout_token', '')
    try:
        claims = sso_logout.verify_logout_token(value)
    except sso_logout.LogoutRejected as e:
        current_app.logger.info(f"Back-channel logout refused: {e}")
        response = jsonify({'error': 'invalid_request'})
        response.status_code = 400
    else:
        try:
            sso_logout.logout(claims)
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Back-channel logout failed: {type(e).__name__}")
            response = jsonify({'error': 'server_error'})
            response.status_code = 500
        else:
            response = make_response('', 200)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Pragma'] = 'no-cache'
    return response


@auth_bp.route('/auth/sso/link', methods=['POST'])
@login_required
def sso_link():
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    if not is_sso_enabled():
        flash(translate('server.flash.ssoNotConfigured'), 'danger')
        return redirect(url_for('auth.account'))

    if current_user.sso_subject:
        flash(translate('server.flash.ssoAlreadyLinkedUnlinkFirst'), 'danger')
        return redirect(url_for('auth.account'))

    session['sso_link_user_id'] = current_user.id
    session['sso_next'] = url_for('auth.account')

    return redirect(url_for('auth.sso_login'))


@auth_bp.route('/auth/sso/unlink', methods=['POST'])
@login_required
def sso_unlink():
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    if not current_user.sso_subject:
        flash(translate('server.flash.ssoNotLinked'), 'warning')
        return redirect(url_for('auth.account'))

    if not current_user.password:
        flash(translate('server.flash.ssoUnlinkNoPassword'), 'danger')
        return redirect(url_for('auth.account'))

    current_user.sso_provider = None
    current_user.sso_subject = None
    current_user.sso_object_id = None
    audit.record_in_tx('auth.sso.unlinked')
    db.session.commit()
    flash(translate('server.flash.ssoUnlinked'), 'success')
    return redirect(url_for('auth.account'))


SIGNED_OUT_COOKIE = 'speakr_signed_out'


def signed_out_redirect():
    """The answer to a sign-out: the sign-in page, with a mark for its script.

    The cookie speakr_signed_out tells static/js/service-worker-client.js on
    the page that follows to clear what the account left in the browser
    (sessionStorage, the IndexedDB stores with recordings, Cache Storage).
    It holds no data, is readable by scripts on purpose, and is removed by
    that script; without it, it ends with the browser session.
    """
    response = redirect(url_for('auth.login'))
    response.set_cookie(SIGNED_OUT_COOKIE, '1', secure=request.is_secure, httponly=False,
                        samesite='Lax', path='/')
    return response


def revoke_sessions_on_logout():
    """End every session of the signed-in account, when its sign-out does that.

    session_policy.signs_out_everywhere decides, from the administrator's
    setting and the choice of the user. When it says no, nothing changes
    here, and the caller signs out the current browser only.

    Bumping the session version (User.end_all_sessions) signs the account
    out everywhere: the login id in the session cookie and in the
    remember-me cookie carries the version (User.get_id), and load_user
    refuses an older one, so a copied cookie stops authenticating in any
    browser. The current browser is signed out by the caller as before.
    With nobody signed in nothing changes, and neither does a request that is
    authenticated by an API token: a token, limited to some scopes or not,
    must not end the browser sessions of its account. If the bump cannot be committed
    it is rolled back and logged, and the caller still signs this browser
    out.
    """
    if not current_user.is_authenticated or not signed_in_by_session():
        return
    user_id = current_user.id
    try:
        if not signs_out_everywhere(current_user):
            return
        current_user.end_all_sessions()
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(
            f"Could not end every session at sign-out for user {user_id}: {e}")


@auth_bp.route('/logout', methods=['POST'])
def logout():
    # POST-only so the global CSRF check applies: a cross-site GET (e.g.
    # <img src="/logout">) can no longer force-log-out a victim. The menu
    # "Sign out" controls are CSRF-token-carrying POST forms.
    if current_user.is_authenticated:
        audit.record('auth.logout')
    revoke_sessions_on_logout()
    logout_user()
    # A pending SSO link or sign-in must not outlive the session that started
    # it (GHSA-w7wf-8p3w-rmj7).
    for key in ('sso_link_user_id', 'sso_next', 'sso_remember', 'sso_native_challenge', 'sso_native_redirect'):
        session.pop(key, None)
    return signed_out_redirect()


# --- Email Verification Routes ---

@auth_bp.route('/verify-email/<token>')
def verify_email(token):
    """Verify email address using token from email link."""
    user_id = verify_email_token(token)

    if user_id is None:
        flash(translate('server.flash.verificationLinkInvalid'), 'danger')
        return redirect(url_for('auth.login'))

    user = db.session.get(User, user_id)
    if not user:
        flash(translate('server.flash.userNotFound'), 'danger')
        return redirect(url_for('auth.login'))

    if user.email_verified:
        flash(translate('server.flash.emailAlreadyVerified'), 'info')
        return redirect(url_for('auth.login'))

    # Single use (#693): the link must belong to the hash of the latest
    # verification token stored on the user. A used link (cleared below) or
    # one replaced by a newer email no longer matches.
    if not stored_token_matches(user.email_verification_token, token):
        flash(translate('server.flash.verificationLinkInvalid'), 'danger')
        return redirect(url_for('auth.login'))

    # Verify the email
    user.email_verified = True
    user.email_verification_token = None  # Clear the token
    db.session.commit()

    return render_template('auth/verify_success.html', title='Email Verified')


@auth_bp.route('/resend-verification', methods=['POST'])
@rate_limit("3 per minute")
def resend_verification():
    """Resend verification email."""
    if not is_email_verification_enabled():
        flash(translate('server.flash.emailVerificationDisabled'), 'danger')
        return redirect(url_for('auth.login'))

    if not is_smtp_configured():
        flash(translate('server.flash.emailServiceNotConfigured'), 'danger')
        return redirect(url_for('auth.login'))

    # Get email from session (set during failed login) or form
    signed_in_email = User.normalize_email(session.get('unverified_email'))
    email = signed_in_email or User.normalize_email(request.form.get('email'))

    if not email:
        flash(translate('server.flash.emailRequired'), 'danger')
        return redirect(url_for('auth.login'))

    user = User.find_by_email(email)

    if user is None or not signed_in_email:
        # The address was only typed: the answer is the same whether an
        # account exists, is verified, is inside the cooldown, or the email
        # could not be sent. The details below are for someone who gave the
        # password of the account.
        if user is not None and not user.email_verified and can_resend_verification(user)[0]:
            send_verification_email(user)
        flash(translate('server.flash.verificationSentIfExists'), 'info')
        return render_template('auth/check_email.html',
                             title='Check Your Email',
                             email=email,
                             action='verification_required',
                             show_resend=True)

    if user.email_verified:
        flash(translate('server.flash.emailAlreadyVerified'), 'info')
        return redirect(url_for('auth.login'))

    # Check cooldown
    can_resend, remaining = can_resend_verification(user)
    if not can_resend:
        flash(translate('server.flash.verificationCooldown', seconds=remaining), 'warning')
        return render_template('auth/check_email.html',
                             title='Check Your Email',
                             email=email,
                             action='verification_required',
                             show_resend=True)

    if send_verification_email(user):
        flash(translate('server.flash.verificationResent'), 'success')
    else:
        flash(translate('server.flash.verificationSendFailed'), 'danger')

    return render_template('auth/check_email.html',
                         title='Check Your Email',
                         email=email,
                         action='verification',
                         show_resend=True)


# --- Password Reset Routes ---

@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@rate_limit("5 per minute")
def forgot_password():
    """Show and handle forgot password form."""
    if current_user.is_authenticated:
        return redirect(url_for('recordings.index'))

    if not is_smtp_configured():
        flash(translate('server.flash.passwordResetUnavailable'), 'warning')
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        email = User.normalize_email(request.form.get('email'))

        if not email:
            flash(translate('server.flash.emailRequired'), 'danger')
            return render_template('auth/forgot_password.html', title='Forgot Password')

        user = User.find_by_email(email)
        # The account when it exists, never the typed address.
        audit.record('auth.password.reset_requested',
                     target_user_id=user.id if user else None, dedup=audit.DEDUP_RESET_REQUESTED)

        # Always show the same message to prevent email enumeration
        if user:
            # Issue a reset link for both regular users and SSO-only users
            # (whose password is None). For SSO-only users this doubles as
            # the "add a password to my account" flow, gated by access to
            # the user's email. The reset_password route handles either
            # case by setting user.password from the form input; if the
            # SSO link is also present, the user ends up with both, which
            # is the prerequisite for sso_unlink later.
            # Only send if outside the resend cooldown, but never surface the
            # cooldown to the caller: a "please wait N seconds" message would
            # only ever appear for a real account, confirming the address
            # exists. Silently skip within the window; the generic message
            # below is returned identically whether or not the account exists.
            # An account of the LDAP directory gets no link: a local password
            # would be a way in that bypasses the directory. The answer below
            # is the same.
            can_resend, _ = can_resend_password_reset(user)
            if can_resend and not ldap_signin.is_ldap_managed(user):
                send_password_reset_email(user)

        flash(translate('server.flash.passwordResetSentIfExists'), 'info')
        return render_template('auth/check_email.html',
                             title='Check Your Email',
                             email=email,
                             action='password_reset')

    return render_template('auth/forgot_password.html', title='Forgot Password')


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@rate_limit("10 per minute")
def reset_password(token):
    """Handle password reset form."""
    if current_user.is_authenticated:
        return redirect(url_for('recordings.index'))

    user_id = verify_reset_token(token)

    if user_id is None:
        flash(translate('server.flash.resetLinkInvalid'), 'danger')
        return redirect(url_for('auth.forgot_password'))

    user = db.session.get(User, user_id)
    if not user:
        flash(translate('server.flash.userNotFound'), 'danger')
        return redirect(url_for('auth.forgot_password'))

    # Single-use enforcement: the itsdangerous token is only signature+expiry
    # checked, so on its own it stays replayable for the whole TTL even after
    # it has been used or superseded. Bind it to the hash of the token stored
    # on the user (#693): a used token (cleared on reset) or one superseded by
    # a newer reset request no longer matches and is rejected immediately.
    if not stored_token_matches(user.password_reset_token, token):
        flash(translate('server.flash.resetLinkInvalid'), 'danger')
        return redirect(url_for('auth.forgot_password'))

    # A link that was sent before the account was linked to the LDAP
    # directory sets no local password either.
    if ldap_signin.is_ldap_managed(user):
        flash(translate('server.flash.passwordManagedByDirectory'), 'warning')
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        password = request.form.get('password')
        confirm_password = request.form.get('confirm_password')

        if not password or not confirm_password:
            flash(translate('server.flash.passwordFieldsRequired'), 'danger')
            return render_template('auth/reset_password.html', title='Reset Password', token=token)

        if password != confirm_password:
            flash(translate('server.flash.passwordsDoNotMatch'), 'danger')
            return render_template('auth/reset_password.html', title='Reset Password', token=token)

        # Validate password
        try:
            password_check(None, type('obj', (object,), {'data': password}))
        except ValidationError as e:
            flash(str(e), 'danger')
            return render_template('auth/reset_password.html', title='Reset Password', token=token)

        hashed_password = bcrypt.generate_password_hash(password).decode('utf-8')

        # Consume the token atomically (#739). The check above reads the token
        # without a lock, so two submissions of one link could both pass it
        # and both reset the password. Only the request whose conditional
        # UPDATE still finds the stored token clears it; the other one sees
        # no row and is turned away. PostgreSQL re-checks the condition after
        # the first transaction commits, and SQLite runs the writes one at a
        # time, so on both databases exactly one request matches.
        from src.utils.token_auth import hash_token
        consumed = User.query.filter(
            User.id == user.id,
            User.password_reset_token == hash_token(token),
        ).update(
            {User.password_reset_token: None, User.password_reset_sent_at: None,
             User.password: hashed_password},
            synchronize_session=False,
        )
        if consumed != 1:
            db.session.rollback()
            flash(translate('server.flash.resetLinkInvalid'), 'danger')
            return redirect(url_for('auth.forgot_password'))

        user.password = hashed_password
        user.password_reset_token = None
        user.password_reset_sent_at = None
        # Sign the account out of every browser (#437)
        user.end_all_sessions()
        # A reset is also the answer to a stolen password, and an API token
        # can be created with a password alone.
        revoke_api_tokens(user, actor_kind='system')
        # A new password ends any login lock on the account (#529)
        login_lock.clear_failures(user.id)

        # Also verify email if not already verified
        if not user.email_verified:
            user.email_verified = True

        audit.record_in_tx('auth.password.reset', target_user_id=user.id)
        db.session.commit()

        flash(translate('server.flash.passwordResetDone'), 'success')
        return redirect(url_for('auth.login'))

    return render_template('auth/reset_password.html', title='Reset Password', token=token)


def _storage_usage(user):
    try:
        from src.services.storage_quota import usage
        return usage(user)
    except Exception as e:
        current_app.logger.warning(f"Could not read storage usage for user {user.id}: {e}")
        return None


def _usage_limits(user):
    """AI tokens and transcription minutes this month, and storage, each
    against its limit when one is set, for the Account page (#413). The
    numbers are in the interface language's notation (#481)."""

    def row(key, label_key, icon, used, limit, fmt, level):
        pct = round(used / limit * 100, 1) if limit else None
        return {'key': key, 'label_key': label_key, 'icon': icon, 'used': fmt(used),
                'limit': fmt(limit) if limit else None, 'percentage': pct, 'level': level}

    rows = []
    try:
        from src.services.budget import usage_summary
        summary = usage_summary(user)
        tokens, transcription = summary['tokens'], summary['transcription']
        rows.append({'key': 'tokens', 'label_key': 'account.aiTokensMonth', 'icon': 'fa-coins',
                     'used': format_number(tokens['used']),
                     'limit': format_number(tokens['limit']) if tokens['limit'] else None,
                     'percentage': tokens['percentage'], 'level': tokens['level']})
        minutes = lambda n: translate('adminDashboard.statsPage.minutesShort', count=format_number(int(n)))
        rows.append({'key': 'transcription', 'label_key': 'account.transcriptionMonth', 'icon': 'fa-microphone',
                     'used': minutes(transcription['used_minutes']),
                     'limit': minutes(transcription['limit_minutes']) if transcription['limit'] else None,
                     'percentage': transcription['percentage'], 'level': transcription['level']})
    except Exception as e:
        current_app.logger.warning(f"Could not read the budget usage of user {user.id}: {e}")
    storage = _storage_usage(user)
    if storage:
        rows.append(row('storage', 'account.storage', 'fa-hdd', storage['used_bytes'], storage['quota_bytes'], format_file_size,
                        storage.get('level')))
    return rows


@auth_bp.route('/api/account/storage', methods=['GET'])
@login_required
def account_storage():
    """The signed-in user's storage use and quota (#413)."""
    from src.services.storage_quota import usage
    return jsonify(usage(current_user))


def _save_sign_out_everywhere():
    """Store the user's choice for the switch "Sign out of all browsers when I sign out".

    It changes how the account is signed in to, so an API token cannot
    change it. While the administrator has it on for everyone, a choice is
    refused, and the one stored before is kept.
    """
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    if sign_out_everywhere_forced():
        return jsonify({'success': False, **api_error('sign_out_everywhere_managed')}), 403
    text = request.form.get('sign_out_everywhere', '').strip().lower()
    if text not in TRUE_WORDS + FALSE_WORDS:
        return jsonify({'success': False, **api_error('invalid_boolean_value')}), 400
    enabled = text in TRUE_WORDS
    if current_user.sign_out_everywhere is not enabled:
        current_user.sign_out_everywhere = enabled
        audit.record_in_tx('auth.sign_out_everywhere.changed', details={'enabled': enabled})
        db.session.commit()
    return jsonify({'success': True, 'sign_out_everywhere': enabled})


@auth_bp.route('/account', methods=['GET', 'POST'])
@login_required
def account():
    # Import here to avoid circular imports
    from flask import current_app

    if request.method == 'POST':
        # The switch in "Sign-in & security" is saved by itself when it is changed
        if 'sign_out_everywhere' in request.form:
            return _save_sign_out_everywhere()

        # Only update fields that are present in the form submission
        # This prevents clearing data when switching between tabs

        # Check if this is the account information form (has user_name field)
        if 'user_name' in request.form:
            # Handle personal information updates only -- language preferences
            # have moved to the Preferences tab and are handled below.
            user_name = request.form.get('user_name')
            user_job_title = request.form.get('user_job_title')
            user_company = request.form.get('user_company')

            current_user.name = user_name if user_name else None
            current_user.job_title = user_job_title if user_job_title else None
            current_user.company = user_company if user_company else None

        # Check if this is the preferences form (UI/display + language settings)
        elif 'preferences_form' in request.form:
            current_user.show_timestamps_simple_view = 'show_timestamps_simple_view' in request.form
            current_user.editor_autosave = 'editor_autosave' in request.form
            # Keyboard shortcuts: only when the form rendered the checkbox, so a
            # form without it cannot turn them off.
            if 'keyboard_shortcuts_shown' in request.form:
                current_user.keyboard_shortcuts = 'keyboard_shortcuts' in request.form
            # Version history: only while the administrator allows it. Turning
            # it off deletes the stored versions.
            if 'keep_version_history_shown' in request.form:
                from src.services import version_history
                keep = 'keep_version_history' in request.form
                if version_history.allowed() and keep != (current_user.keep_version_history is not False):
                    current_user.keep_version_history = keep
                    removed = 0 if keep else version_history.forget_of_user(current_user)
                    audit.record_in_tx('auth.version_history.changed', details={'enabled': keep, 'count': removed})
            # Saved chats: only while the administrator allows persistence.
            # Turning it off deletes all saved Ambrose chats of the account.
            if 'keep_chat_history_shown' in request.form:
                from src.services import ambrose_chats
                keep = 'keep_chat_history' in request.form
                if (ambrose_chats.admin_enabled() or not keep) and keep != (current_user.keep_chat_history is not False):
                    current_user.keep_chat_history = keep
                    deleted = 0 if keep else ambrose_chats.delete_for_user(current_user.id)
                    audit.record_in_tx('auth.chat_history.changed', details={'enabled': keep, 'count': deleted})
            # Speaker stats on the recording page: the same rule, so a form
            # without the checkbox cannot turn them off.
            if 'show_speaker_stats_shown' in request.form:
                current_user.show_speaker_stats = 'show_speaker_stats' in request.form
            # Where the files of a recording are listed in the Notes tab: only
            # when submitted (the radios are rendered while attachments are
            # on). Anything other than the two known places is stored as
            # NULL, which means below the notes.
            if 'files_position' in request.form:
                place = request.form.get('files_position')
                current_user.files_position = place if place in ('below', 'above') else None
            if 'stats_position' in request.form:
                place = request.form.get('stats_position')
                current_user.stats_position = place if place in ('below', 'above') else None
            # Auto-translation: only when the section rendered, and only if
            # the administrator allows it globally. The account page hides the
            # checkbox otherwise, so an absent field must not clear a value the
            # user set while the feature was available.
            # The meeting bot defaults: only when the section rendered (the
            # user may send bots). An empty name means the instance default;
            # a name outside the rule of the bot name is refused.
            if 'meeting_bot_shown' in request.form:
                from src.services.meeting_bots.service import MeetingBotRefused, set_preferences
                try:
                    set_preferences(current_user, request.form.get('meeting_bot_name') or '',
                                    'meeting_bot_notice' in request.form)
                except MeetingBotRefused:
                    message = translate('server.apiError.invalid_name')
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
                        return jsonify({'success': False, 'error': message, 'code': 'invalid_name'}), 400
                    flash(message, 'error')
                    return redirect(url_for('auth.account'))
            if 'auto_translation_shown' in request.form:
                current_user.auto_translation = (
                    'auto_translation' in request.form
                    and not _admin_disabled_setting('disable_auto_translation', True)
                )
            # Only honour the notification toggle when the form actually
            # rendered it. The checkbox is hidden when Speakr cannot mail this
            # user, and an absent checkbox must not silently clear a
            # preference they set while SMTP was working.
            if 'email_notifications_shown' in request.form:
                current_user.notify_email_on_completion = 'notify_email_on_completion' in request.form
            # Audio player position — only update if the field is
            # actually present in the submission. The Preferences tab
            # (which doesn't expose the radio) submits without this
            # key and must not clobber the value the user set from the
            # Display tab. Only 'top' / 'bottom' are accepted; anything
            # else falls back to the default 'bottom'.
            if 'audio_player_position' in request.form:
                pos = request.form.get('audio_player_position', 'bottom')
                current_user.audio_player_position = pos if pos in ('bottom', 'top') else 'bottom'
            # Default recording sort: same "only if submitted" rule as above. Anything
            # other than the two known sorts is stored as NULL, which means 'created_at'.
            # The assistant's name: same "only if submitted" rule. A name
            # outside the rule (src/utils/assistant_name.py) is refused.
            if 'assistant_name' in request.form:
                from src.utils.assistant_name import clean_assistant_name
                try:
                    current_user.assistant_name = clean_assistant_name(request.form.get('assistant_name'))
                except ValueError:
                    message = translate('server.apiError.invalid_assistant_name')
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
                        return jsonify({'success': False, 'error': message}), 400
                    flash(message, 'error')
                    return redirect(url_for('auth.account'))
            if 'default_recording_sort' in request.form:
                sort = request.form.get('default_recording_sort')
                current_user.default_recording_sort = sort if sort in ('created_at', 'meeting_date') else None

            ui_lang = request.form.get('ui_language')
            transcription_lang = request.form.get('transcription_language')
            output_lang = request.form.get('output_language')
            # Only a shipped interface locale is stored (#659)
            from src.utils.localization import match_language
            current_user.ui_language = match_language(ui_lang) or 'en'
            # Normalize transcription_language so legacy display-name values
            # ("Français", "Deutsch", ...) can't reach the ASR call (issue #256).
            from src.utils.language import normalize_language_code
            normalized_lang = normalize_language_code(transcription_lang)
            # A stored value outside the list is shown as its own option on
            # the account page. Posted back unchanged, it is kept (#613);
            # only a different choice replaces it.
            if not (normalized_lang is None and transcription_lang
                    and transcription_lang == current_user.transcription_language):
                current_user.transcription_language = normalized_lang
            current_user.output_language = output_lang if output_lang else None

            # Timezone for generated titles (#412). Gated on the field being
            # present so tabs that submit 'preferences_form' without it leave the
            # setting alone. 'auto' keeps the detected zone and resumes updating
            # it from the browser; a zone name fixes it.
            if 'timezone' in request.form:
                from src.utils.timezones import is_valid_timezone, MODE_AUTO, MODE_FIXED
                tz_value = (request.form.get('timezone') or '').strip()
                if tz_value == MODE_AUTO or not tz_value:
                    current_user.timezone_mode = MODE_AUTO
                    detected = (request.form.get('detected_timezone') or '').strip()
                    if is_valid_timezone(detected):
                        current_user.timezone = detected
                elif is_valid_timezone(tz_value):
                    current_user.timezone_mode = MODE_FIXED
                    current_user.timezone = tz_value

            # Filename date parsing (#342). Gated on the select being present
            # so other tabs that submit 'preferences_form' without this
            # section cannot clobber the settings (same reasoning as
            # audio_player_position above).
            if 'filename_date_pattern' in request.form:
                from src.utils.filename_dates import VALID_PATTERN_KEYS, validate_custom_regex
                pattern = request.form.get('filename_date_pattern', 'auto')
                if pattern not in VALID_PATTERN_KEYS:
                    pattern = 'auto'
                custom_regex = (request.form.get('filename_date_regex') or '').strip() or None
                if pattern == 'custom':
                    regex_error = validate_custom_regex(custom_regex or '')
                    if regex_error:
                        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
                            return jsonify({'success': False, 'error': regex_error}), 400
                        flash(regex_error, 'error')
                        return redirect(url_for('auth.account'))
                current_user.parse_filename_dates = 'parse_filename_dates' in request.form
                current_user.filename_date_pattern = pattern
                current_user.filename_date_regex = custom_regex

        # Check if this is the custom prompts form (has summary_prompt field)
        elif 'summary_prompt' in request.form:
            # Validate before modifying any other setting on this form.
            # An older client omitting the field must keep the owner's rules.
            # With the administrator's switch off the field is ignored: the
            # saved rules are kept as they are.
            from src.utils import system_settings
            if 'transcription_corrections' in request.form and system_settings.get('transcript_corrections'):
                from src.services.transcript_corrections import (
                    InvalidCorrection, MAX_CHARACTERS, MAX_RULES, MAX_TERM, parse_rules)
                corrections = request.form['transcription_corrections'].replace('\r\n', '\n')
                try:
                    rules = parse_rules(corrections)
                except InvalidCorrection as error:
                    if error.line is not None:
                        message = translate('server.flash.correctionLine', line=error.line, length=MAX_TERM)
                    else:
                        message = translate('server.flash.correctionLimit', count=MAX_RULES, length=MAX_CHARACTERS)
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
                        # The page marks the row of that line (the rule editor).
                        return jsonify({'success': False, 'error': message,
                                        'field': 'transcription_corrections', 'line': error.line}), 400
                    # 'danger' is the category the page shows in red. The
                    # messages are part of the Account tab, so no other tab
                    # is opened.
                    flash(message, 'danger')
                    return redirect(url_for('auth.account'))
                current_user.transcription_corrections = corrections.strip() if rules else None

            # Handle custom prompt updates
            summary_prompt_text = request.form.get('summary_prompt')
            current_user.summary_prompt = summary_prompt_text if summary_prompt_text else None
            # Gated on its own field so a form without it cannot clear it (#400).
            if 'title_prompt' in request.form:
                title_prompt_text = (request.form.get('title_prompt') or '').strip()
                current_user.title_prompt = title_prompt_text or None
            # Handle event extraction setting
            current_user.extract_events = 'extract_events' in request.form
            # Inquire content availability (agentic inquire). Gated on the
            # marker field so form submissions without this section cannot
            # clobber the settings (same reasoning as audio_player_position).
            if 'inquire_privacy_section' in request.form:
                current_user.inquire_allow_summaries = 'inquire_allow_summaries' in request.form
                current_user.inquire_allow_notes = 'inquire_allow_notes' in request.form
            # Handle transcription hints
            hotwords = request.form.get('transcription_hotwords')
            current_user.transcription_hotwords = hotwords if hotwords else None
            initial_prompt = request.form.get('transcription_initial_prompt')
            current_user.transcription_initial_prompt = initial_prompt if initial_prompt else None

            # Per-feature transcript timestamp settings (#304). A template id is
            # only accepted if it belongs to the user; otherwise fall back to the
            # built-in default format (None).
            def _ts_template_id(field):
                raw = (request.form.get(field) or '').strip()
                if not raw.isdigit():
                    return None
                from src.models import TranscriptTemplate
                tpl = TranscriptTemplate.query.filter_by(id=int(raw), user_id=current_user.id).first()
                return tpl.id if tpl else None

            current_user.summary_include_timestamps = 'summary_include_timestamps' in request.form
            # Gated on its marker field so another form cannot clear it (#440)
            if 'summary_notes_section' in request.form:
                current_user.summary_include_notes = 'summary_include_notes' in request.form
            current_user.summary_timestamp_template_id = _ts_template_id('summary_timestamp_template_id')

        # Check if this is the export filename template form (#348)
        elif 'export_filename_template' in request.form:
            template_value = (request.form.get('export_filename_template') or '').strip()
            # Path separators would let a template escape the per-user export
            # directory; reject them outright.
            if '/' in template_value or '\\' in template_value:
                error_msg = translate('server.flash.exportTemplateSeparators')
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
                    return jsonify({'success': False, 'error': error_msg}), 400
                flash(error_msg, 'danger')
                return redirect(url_for('auth.account'))
            # Empty string = use the default template (recording_{{id}})
            current_user.export_filename_template = template_value if template_value else None

        db.session.commit()

        # Return JSON response for AJAX requests
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
            return jsonify({'success': True, 'message': translate('server.apiMessage.accountUpdated')})

        # Regular form submission with redirect
        flash(translate('server.flash.accountUpdated'), 'success')

        # Preserve the active tab when redirecting
        if 'summary_prompt' in request.form:
            return redirect(url_for('auth.account') + '#prompts')
        else:
            return redirect(url_for('auth.account'))

    from src.models import SystemSetting
    # Get admin default prompt from system settings
    admin_default_prompt = SystemSetting.get_setting('admin_default_summary_prompt', None)
    if admin_default_prompt:
        default_summary_prompt_text = admin_default_prompt
    else:
        # Fallback to the shipped default if admin hasn't set one.
        from src.config.prompts import DEFAULT_SUMMARY_PROMPT
        default_summary_prompt_text = DEFAULT_SUMMARY_PROMPT

    # The title instructions a user gets when they leave their own blank.
    from src.services.titling import user_title_instructions
    default_title_prompt_text = user_title_instructions(None)[0]

    USE_ASR_ENDPOINT = os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'
    USE_NEW_TRANSCRIPTION_ARCHITECTURE = os.environ.get('USE_NEW_TRANSCRIPTION_ARCHITECTURE', 'true').lower() == 'true'
    from src.utils import system_settings
    ENABLE_AUTO_DELETION = bool(system_settings.get('enable_auto_deletion'))
    ENABLE_INTERNAL_SHARING = bool(system_settings.get('enable_internal_sharing'))
    ASR_RETURN_SPEAKER_EMBEDDINGS = os.environ.get('ASR_RETURN_SPEAKER_EMBEDDINGS', 'false').lower() == 'true'
    ENABLE_AUTO_EXPORT = os.environ.get('ENABLE_AUTO_EXPORT', 'false').lower() == 'true'

    # The capabilities of the default connector: the default model saved in
    # System settings, else the environment. Without a connector every
    # capability is off. The deprecated flags decide only with
    # USE_NEW_TRANSCRIPTION_ARCHITECTURE=false.
    legacy_asr = legacy_asr_endpoint(USE_ASR_ENDPOINT, USE_NEW_TRANSCRIPTION_ARCHITECTURE)
    connector_supports_diarization = legacy_asr
    connector_supports_hotwords = legacy_asr
    connector_supports_initial_prompt = legacy_asr
    connector_supports_language = legacy_asr
    connector_supports_speaker_embeddings = legacy_asr and ASR_RETURN_SPEAKER_EMBEDDINGS
    local_voice_vectors = False
    if USE_NEW_TRANSCRIPTION_ARCHITECTURE:
        try:
            from src.services import asr_config
            from src.services.transcription.base import TranscriptionCapability
            connector = asr_config.default_connector()
            if connector:
                connector_supports_diarization = connector.supports_diarization
                connector_supports_hotwords = connector.supports_hotwords
                connector_supports_initial_prompt = connector.supports_initial_prompt
                connector_supports_language = connector.supports_language_selection
                # Query the live instance: the asr_endpoint connector adds the
                # SPEAKER_EMBEDDINGS capability conditionally (only when its env
                # flag is on), so the class-level set would be wrong.
                connector_supports_speaker_embeddings = connector.supports(
                    TranscriptionCapability.SPEAKER_EMBEDDINGS
                )
                if connector_supports_diarization and not connector_supports_speaker_embeddings:
                    # Vectors computed on this server: the voice threshold
                    # applies, as with vectors of the service.
                    from src.services import local_voice_embeddings
                    local_voice_vectors = local_voice_embeddings.active()
                    connector_supports_speaker_embeddings = local_voice_vectors
        except Exception as e:
            current_app.logger.warning(f"Could not get connector capabilities: {e}")

    # Speaker auto-labelling comes in two flavours. When the connector returns
    # voice embeddings, matching is biometric and tuned by a confidence
    # threshold. When it diarizes but returns no embeddings, we fall back to a
    # contextual LLM match; the toggle should still be offered in that case (the
    # threshold does not apply). Surfacing both lets the account page show the
    # toggle for embedding-less connectors, where it used to be hidden.
    # With vectors computed on this server (local_voice_vectors) both run for
    # one recording: the voice match first, then the contextual match for the
    # speakers it left unnamed. The page says so in its own sentence.
    contextual_labelling_available = (
        connector_supports_diarization and not connector_supports_speaker_embeddings
    )

    # Check if user is a team admin and get their admin groups
    admin_memberships = GroupMembership.query.filter_by(
        user_id=current_user.id,
        role='admin'
    ).all()

    is_team_admin = len(admin_memberships) > 0

    # Build list of groups where user is admin (for tag assignment)
    user_admin_groups = []
    for membership in admin_memberships:
        if membership.group:
            user_admin_groups.append({
                'id': membership.group.id,
                'name': membership.group.name
            })

    sso_config = get_sso_config()
    sso_enabled = is_sso_enabled()
    if sso_enabled:
        init_sso_client(current_app)
    sso_linked = bool(current_user.sso_subject)

    password_login_disabled = sso_enabled and sso_config.get('disable_password_login', False)

    # Check if admin has globally disabled auto-summarization or auto-translation
    admin_disabled_auto_summarization = _admin_disabled_setting('disable_auto_summarization', False)
    auto_translation_available = not _admin_disabled_setting('disable_auto_translation', True)

    # Get user's UI language preference
    user_language = current_user.ui_language if current_user.ui_language else 'en'

    from src.services.version_history import allowed as version_history_allowed
    from src.services import ambrose_chats
    from src.services.inquire_agent import get_availability as _get_inquire_availability
    _inquire_availability = _get_inquire_availability(current_user)

    return render_template('account.html',
                           title='Account',
                           storage_usage=_storage_usage(current_user),
                           usage_limits=_usage_limits(current_user),
                           default_summary_prompt_text=default_summary_prompt_text,
                           default_title_prompt_text=default_title_prompt_text,
                           use_asr_endpoint=USE_ASR_ENDPOINT,
                           connector_supports_diarization=connector_supports_diarization,
                           connector_supports_hotwords=connector_supports_hotwords,
                           connector_supports_initial_prompt=connector_supports_initial_prompt,
                           connector_supports_language=connector_supports_language,
                           enable_auto_deletion=ENABLE_AUTO_DELETION,
                           enable_internal_sharing=ENABLE_INTERNAL_SHARING,
                           user_admin_groups=user_admin_groups,
                           is_team_admin=is_team_admin,
                           sso_enabled=sso_enabled,
                           sso_provider_name=sso_config.get('provider_name', 'SSO'),
                           sso_linked=sso_linked,
                           sso_subject=current_user.sso_subject,
                           has_password=bool(current_user.password),
                           ldap_managed=ldap_signin.is_ldap_managed(current_user),
                           voice_identify_available=_voice_identify_available(current_user),
                           meeting_calendar_available=_meeting_calendar_available(current_user),
                           password_login_disabled=password_login_disabled,
                           sign_out_everywhere=signs_out_everywhere(current_user),
                           sign_out_everywhere_forced=sign_out_everywhere_forced(),
                           speaker_embeddings_enabled=connector_supports_speaker_embeddings,
                           local_voice_vectors=local_voice_vectors,
                           email_notifications_available=_email_notifications_available(current_user),
                           contextual_labelling_available=contextual_labelling_available,
                           auto_speaker_labelling=current_user.auto_speaker_labelling,
                           auto_speaker_labelling_threshold=current_user.auto_speaker_labelling_threshold or 'medium',
                           admin_disabled_auto_summarization=admin_disabled_auto_summarization,
                           auto_translation_available=auto_translation_available,
                           attachments_enabled=bool(system_settings.get('enable_attachments')),
                           version_history_allowed=version_history_allowed(),
                           version_history_days=system_settings.get('version_history_days'),
                           chat_history_enabled=ambrose_chats.admin_enabled(),
                           chat_history_days=ambrose_chats.history_days(),
                           saved_chats=0 if ambrose_chats.admin_enabled() else ambrose_chats.count_for_user(current_user.id),
                           auto_summarization=current_user.auto_summarization if current_user.auto_summarization is not None else True,
                           inquire_allow_summaries=_inquire_availability['summaries'],
                           inquire_allow_notes=_inquire_availability['notes'],
                           user_language=user_language,
                           enable_auto_export=ENABLE_AUTO_EXPORT,
                           transcript_corrections_enabled=bool(system_settings.get('transcript_corrections')),
                           enable_auto_processing=os.environ.get('ENABLE_AUTO_PROCESSING', 'false').lower() == 'true')


@auth_bp.route('/api/user/auto-speaker-labelling', methods=['POST'])
@login_required
def update_auto_speaker_labelling():
    """Update user's auto speaker labelling settings."""
    from src.utils.request_body import flag_fields, json_object_body
    data, body_error = json_object_body()
    if body_error:
        return body_error
    # "false" is false: a flag is parsed, never cast (#665)
    flags, flag_error = flag_fields(data, ('enabled',))
    if flag_error:
        return flag_error

    # Update enabled state
    if 'enabled' in flags:
        current_user.auto_speaker_labelling = flags['enabled']

    # Update threshold (validate value)
    if 'threshold' in data:
        threshold = data['threshold']
        if threshold in ('low', 'medium', 'high'):
            current_user.auto_speaker_labelling_threshold = threshold
        else:
            return jsonify({'success': False, **api_error('invalid_threshold')}), 400

    db.session.commit()

    return jsonify({
        'success': True,
        'auto_speaker_labelling': current_user.auto_speaker_labelling,
        'auto_speaker_labelling_threshold': current_user.auto_speaker_labelling_threshold
    })


@auth_bp.route('/api/user/auto-summarization', methods=['POST'])
@login_required
def update_auto_summarization():
    """Update user's auto summarization setting."""
    from src.utils.request_body import flag_fields, json_object_body
    data, body_error = json_object_body()
    if body_error:
        return body_error
    flags, flag_error = flag_fields(data, ('enabled',))
    if flag_error:
        return flag_error

    if 'enabled' in flags:
        current_user.auto_summarization = flags['enabled']
        db.session.commit()

    return jsonify({
        'success': True,
        'auto_summarization': current_user.auto_summarization
    })


@auth_bp.route('/change_password', methods=['POST'])
@login_required
@rate_limit("10 per minute")
def change_password():
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    # Check if password management is disabled for non-admins
    sso_config = get_sso_config()
    password_login_disabled = is_sso_enabled() and sso_config.get('disable_password_login', False)
    if password_login_disabled and not current_user.is_admin:
        flash(translate('server.flash.passwordManagementDisabled'), 'warning')
        return redirect(url_for('auth.account'))

    # The password of an account of the LDAP directory is changed in the
    # directory; a local one would be a way in that bypasses it.
    if ldap_signin.is_ldap_managed(current_user):
        flash(translate('server.flash.passwordManagedByDirectory'), 'warning')
        return redirect(url_for('auth.account'))

    current_password = request.form.get('current_password')
    new_password = request.form.get('new_password')
    confirm_password = request.form.get('confirm_password')

    # Check if user has an existing password
    has_existing_password = bool(current_user.password)

    # GHSA-x4q4-3ww4-h329 (Irina Iarlykanova) — SSO-only account takeover.
    # When an SSO-provisioned user has no local password, the old current-
    # password check was bypassed unconditionally, so anyone with a valid
    # session (including via the chained CSRF bypass that was the primary
    # finding) could silently set a password on an SSO-only account and
    # then log in directly with the new credentials, bypassing SSO.
    #
    # The safe way for an SSO-only user to add a password is the
    # password-reset flow: their email account is the proof-of-ownership
    # gate, the same trust boundary every password-reset flow relies on.
    # We redirect them there instead of letting this endpoint set the
    # password without any second factor.
    if not has_existing_password:
        flash(translate('server.flash.noLocalPassword'), 'warning')
        return redirect(url_for('auth.account'))

    # Validate form data - current password only required if user has one
    if has_existing_password and not current_password:
        flash(translate('server.flash.currentPasswordRequired'), 'danger')
        return redirect(url_for('auth.account'))

    if not new_password or not confirm_password:
        flash(translate('server.flash.newPasswordRequired'), 'danger')
        return redirect(url_for('auth.account'))

    if new_password != confirm_password:
        flash(translate('server.flash.newPasswordMismatch'), 'danger')
        return redirect(url_for('auth.account'))

    # Custom validation for new password
    try:
        password_check(None, type('obj', (object,), {'data': new_password}))
    except ValidationError as e:
        flash(str(e), 'danger')
        return redirect(url_for('auth.account'))

    # Verify current password only if user has one
    if has_existing_password:
        if not bcrypt.check_password_hash(current_user.password, bcrypt_input(current_password)):
            flash(translate('server.flash.currentPasswordIncorrect'), 'danger')
            return redirect(url_for('auth.account'))

    # Update password
    hashed_password = bcrypt.generate_password_hash(new_password).decode('utf-8')
    current_user.password = hashed_password
    # Invalidate any outstanding password-reset link: a deliberate change must
    # not leave an emailed reset token able to overwrite the new password.
    current_user.password_reset_token = None
    current_user.password_reset_sent_at = None
    # Sign the account out of every other browser (#437), and sign this one
    # in again with the new login id.
    remembered = current_app.config.get('REMEMBER_COOKIE_NAME', 'remember_token') in request.cookies
    current_user.end_all_sessions()
    if request.form.get('revoke_tokens'):
        revoke_api_tokens(current_user)
    audit.record_in_tx('auth.password.changed')
    db.session.commit()
    # The real object, not the proxy: sign_in_again stores what it is given as
    # the request's user, and a stored proxy resolves to itself, so any later
    # current_user access (the translated flash below) would recurse forever.
    from src.auth.sso_logout import sign_in_again
    sign_in_again(current_user._get_current_object(), remember=remembered)

    flash(translate('server.flash.passwordUpdated'), 'success')
    return redirect(url_for('auth.account'))


@auth_bp.route('/docs/transcript-templates-guide')
def transcript_templates_guide():
    """Serve the transcript templates documentation."""
    from flask import current_app

    docs_path = os.path.join(current_app.root_path, '..', 'docs', 'transcript-templates-guide.md')

    if not os.path.exists(docs_path):
        return "Documentation not found", 404

    with open(docs_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # Convert markdown to HTML
    html_content = markdown.markdown(content, extensions=['tables', 'fenced_code', 'codehilite'])

    # Wrap in basic HTML template with Speakr styling
    html_template = f'''
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Transcript Templates Guide - Speakr</title>
        <link rel="stylesheet" href="/static/css/output.css">
        <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0-beta3/css/all.min.css">
        <style>
            .markdown-body {{
                max-width: 900px;
                margin: 0 auto;
                padding: 2rem;
                line-height: 1.6;
            }}
            .markdown-body h1 {{ font-size: 2.5rem; margin-bottom: 1rem; }}
            .markdown-body h2 {{ font-size: 2rem; margin-top: 2rem; margin-bottom: 1rem; }}
            .markdown-body h3 {{ font-size: 1.5rem; margin-top: 1.5rem; margin-bottom: 0.75rem; }}
            .markdown-body pre {{ background: #f4f4f4; padding: 1rem; border-radius: 0.5rem; overflow-x: auto; }}
            .markdown-body code {{ background: #f4f4f4; padding: 0.2rem 0.4rem; border-radius: 0.25rem; }}
            .markdown-body pre code {{ background: none; padding: 0; }}
            .markdown-body ul, .markdown-body ol {{ margin-left: 2rem; margin-bottom: 1rem; }}
            .markdown-body li {{ margin-bottom: 0.5rem; }}
            .markdown-body blockquote {{ border-left: 4px solid #ddd; padding-left: 1rem; margin: 1rem 0; }}
            .markdown-body table {{ border-collapse: collapse; width: 100%; margin: 1rem 0; }}
            .markdown-body th, .markdown-body td {{ border: 1px solid #ddd; padding: 0.5rem; }}
            .markdown-body th {{ background: #f4f4f4; font-weight: bold; }}
        </style>
    </head>
    <body>
        <div class="markdown-body">
            <a href="/" class="btn-primary" style="display: inline-block; margin-bottom: 1rem; padding: 0.5rem 1rem; background: #3b82f6; color: white; text-decoration: none; border-radius: 0.5rem;">← Back to App</a>
            {html_content}
        </div>
    </body>
    </html>
    '''

    return html_template
