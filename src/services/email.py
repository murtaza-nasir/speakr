"""
Email service for verification and password reset.

This module provides email functionality using Python's built-in smtplib.
All email features are opt-in via environment variables.
"""

import hmac
import html
import os
import smtplib
import logging
import unicodedata
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.utils import formatdate, make_msgid
from datetime import datetime, timedelta
from typing import Optional

from itsdangerous import URLSafeTimedSerializer, SignatureExpired, BadSignature
from flask import current_app, url_for

from src.utils.localization import match_language, translate
from src.utils.titles import TITLE_MAX_LENGTH

logger = logging.getLogger(__name__)

# Token expiry times
EMAIL_VERIFICATION_EXPIRY = 24 * 60 * 60  # 24 hours in seconds
PASSWORD_RESET_EXPIRY = 1 * 60 * 60  # 1 hour in seconds



def _sys_setting_bool(key, env, default):
    try:
        from src.models import SystemSetting
        return bool(SystemSetting.get_setting(key, os.environ.get(env, str(default).lower()).lower() == 'true'))
    except Exception:
        return os.environ.get(env, str(default).lower()).lower() == 'true'

def get_email_config():
    """Get email configuration from environment variables."""
    return {
        'enabled': _sys_setting_bool('enable_email_verification', 'ENABLE_EMAIL_VERIFICATION', False),
        'required': _sys_setting_bool('require_email_verification', 'REQUIRE_EMAIL_VERIFICATION', False),
        'smtp_host': os.environ.get('SMTP_HOST', ''),
        'smtp_port': int(os.environ.get('SMTP_PORT', '587')),
        'smtp_username': os.environ.get('SMTP_USERNAME', ''),
        'smtp_password': os.environ.get('SMTP_PASSWORD', ''),
        'smtp_use_tls': os.environ.get('SMTP_USE_TLS', 'true').lower() == 'true',
        'smtp_use_ssl': os.environ.get('SMTP_USE_SSL', 'false').lower() == 'true',
        'from_address': os.environ.get('SMTP_FROM_ADDRESS', 'noreply@yourdomain.com'),
        'from_name': os.environ.get('SMTP_FROM_NAME', 'Speakr'),
    }


def is_email_verification_enabled() -> bool:
    """Check if email verification is enabled."""
    return get_email_config()['enabled']


def is_email_verification_required() -> bool:
    """Check if email verification is required for login."""
    config = get_email_config()
    return config['enabled'] and config['required']


def is_smtp_configured() -> bool:
    """Check if SMTP settings are properly configured."""
    config = get_email_config()
    return bool(config['smtp_host'] and config['smtp_username'] and config['smtp_password'])


def get_serializer(salt: str) -> URLSafeTimedSerializer:
    """Get a URL-safe timed serializer for token generation.

    SECRET_KEY is guaranteed set (and never the insecure default) by the
    startup guard in src/app.py, so no fallback is needed here — a fallback
    would only reintroduce a weak, forgeable signing key.
    """
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=salt)


def generate_verification_token(user_id: int) -> str:
    """Generate an email verification token."""
    serializer = get_serializer('email-verification')
    return serializer.dumps(user_id)


def generate_password_reset_token(user_id: int) -> str:
    """Generate a password reset token."""
    serializer = get_serializer('password-reset')
    return serializer.dumps(user_id)


def stored_token_matches(stored: Optional[str], token: str) -> bool:
    """Whether a link token belongs to the hash stored on the user (#693).

    Only the SHA-256 hash of a verification or reset token is stored, as for
    API tokens, so a copy of the database holds no usable link. A link whose
    token was used, cleared or replaced by a newer one does not match.
    """
    from src.utils.token_auth import hash_token
    return bool(stored) and bool(token) and hmac.compare_digest(stored, hash_token(token))


def verify_email_token(token: str) -> Optional[int]:
    """
    Verify an email verification token.

    Returns the user_id if valid, None otherwise.
    """
    serializer = get_serializer('email-verification')
    try:
        user_id = serializer.loads(token, max_age=EMAIL_VERIFICATION_EXPIRY)
        return user_id
    except SignatureExpired:
        logger.warning("Email verification token expired")
        return None
    except BadSignature:
        logger.warning("Invalid email verification token")
        return None


def verify_reset_token(token: str) -> Optional[int]:
    """
    Verify a password reset token.

    Returns the user_id if valid, None otherwise.
    """
    serializer = get_serializer('password-reset')
    try:
        user_id = serializer.loads(token, max_age=PASSWORD_RESET_EXPIRY)
        return user_id
    except SignatureExpired:
        logger.warning("Password reset token expired")
        return None
    except BadSignature:
        logger.warning("Invalid password reset token")
        return None



# The header logo is attached to the message and referenced by Content-ID
# rather than linked. Three reasons, in order of how often they bite:
# most mail clients block remote images until the reader clicks "show
# images"; a notification is sent from a worker with no request context, so
# url_for(_external=True) raises there and used to fall back to src="",
# which renders as a broken image; and plenty of self-hosted instances are
# not reachable from wherever the recipient reads their mail.
LOGO_CID = 'speakr-logo'
_LOGO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '..', 'static', 'img', 'icon-192x192.png')


def _load_logo_bytes() -> Optional[bytes]:
    """Read the logo once per process; None if it cannot be read."""
    global _logo_cache
    if _logo_cache is not _LOGO_UNREAD:
        return _logo_cache
    try:
        with open(os.path.normpath(_LOGO_PATH), 'rb') as f:
            _logo_cache = f.read()
    except OSError as e:
        logger.warning(f"Could not read the email logo, sending without it: {e}")
        _logo_cache = None
    return _logo_cache


_LOGO_UNREAD = object()
_logo_cache = _LOGO_UNREAD


def _send_email(to_email: str, subject: str, html_body: str, text_body: str = None) -> bool:
    """
    Send an email using SMTP.

    Returns True if successful, False otherwise.
    """
    config = get_email_config()

    if not is_smtp_configured():
        logger.error("SMTP is not configured. Cannot send email.")
        return False

    try:
        # related( alternative( text, html ), image ) so the HTML part can
        # point at the attached logo by cid: and clients that show only text
        # still get a clean message.
        logo_bytes = _load_logo_bytes()
        body = MIMEMultipart('alternative')
        msg = MIMEMultipart('related') if logo_bytes else body
        msg['Subject'] = subject
        msg['From'] = f"{config['from_name']} <{config['from_address']}>"
        msg['To'] = to_email
        msg['Date'] = formatdate(localtime=True)
        from_domain = config['from_address'].rsplit('@', 1)[-1] if '@' in config['from_address'] else None
        msg['Message-ID'] = make_msgid(domain=from_domain)

        # Add plain text version
        if text_body:
            body.attach(MIMEText(text_body, 'plain'))

        # Add HTML version
        body.attach(MIMEText(html_body, 'html'))

        if logo_bytes:
            msg.attach(body)
            logo = MIMEImage(logo_bytes, _subtype='png')
            # The angle brackets are what the cid: reference resolves against.
            logo.add_header('Content-ID', f'<{LOGO_CID}>')
            logo.add_header('Content-Disposition', 'inline', filename='speakr.png')
            msg.attach(logo)

        # Connect to SMTP server
        if config['smtp_use_ssl']:
            server = smtplib.SMTP_SSL(config['smtp_host'], config['smtp_port'])
        else:
            server = smtplib.SMTP(config['smtp_host'], config['smtp_port'])
            if config['smtp_use_tls']:
                server.starttls()

        server.login(config['smtp_username'], config['smtp_password'])
        server.sendmail(config['from_address'], to_email, msg.as_string())
        server.quit()

        # The address at DEBUG only; the callers log the user id.
        logger.info("Email sent successfully")
        logger.debug(f"Email sent successfully to {to_email}")
        return True

    except smtplib.SMTPAuthenticationError as e:
        logger.error(f"SMTP authentication failed: {e}")
        return False
    except smtplib.SMTPException as e:
        logger.error(f"SMTP error sending email: {e}")
        return False
    except Exception as e:
        logger.error(f"Error sending email: {e}")
        return False


def _get_email_template(content_html: str, content_text: str, subject: str,
                        language: str = 'en') -> tuple[str, str]:
    """
    Wrap content in the Speakr email template, its own text in ``language``.

    Returns (html_body, text_body)
    """
    tagline = translate('server.email.common.tagline', language)
    # Points at the image _send_email attaches. When the logo cannot be read
    # the attachment is skipped and this src resolves to nothing, so the alt
    # text carries the brand instead of a broken-image icon.
    logo_url = f'cid:{LOGO_CID}'

    html_body = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #1f2937; margin: 0; padding: 0; background-color: #e8eaed;">
    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color: #e8eaed;">
        <tr>
            <td style="padding: 40px 20px;">
                <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="600" style="max-width: 600px; margin: 0 auto;">
                    <!-- Header -->
                    <tr>
                        <td style="background-color: #2563eb; padding: 32px 40px; border-radius: 12px 12px 0 0;">
                            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
                                <tr>
                                    <td>
                                        <!-- Logo and Brand -->
                                        <table role="presentation" cellspacing="0" cellpadding="0" border="0">
                                            <tr>
                                                <td style="vertical-align: middle; padding-right: 12px;">
                                                    <img src="{logo_url}" alt="Speakr" width="44" height="44" style="display: block; border-radius: 8px;">
                                                </td>
                                                <td style="vertical-align: middle;">
                                                    <h1 style="color: #ffffff; margin: 0; font-size: 28px; font-weight: 700; letter-spacing: -0.5px;">Speakr</h1>
                                                </td>
                                            </tr>
                                        </table>
                                    </td>
                                </tr>
                                <tr>
                                    <td style="padding-top: 8px;">
                                        <p style="color: rgba(255,255,255,0.85); margin: 0; font-size: 14px;">{_h(tagline)}</p>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>

                    <!-- Content -->
                    <tr>
                        <td style="background-color: #ffffff; padding: 40px; border-left: 1px solid #e5e7eb; border-right: 1px solid #e5e7eb;">
                            {content_html}
                        </td>
                    </tr>

                    <!-- Footer -->
                    <tr>
                        <td style="background-color: #f8f9fa; padding: 24px 40px; border-radius: 0 0 12px 12px; border: 1px solid #e5e7eb; border-top: none;">
                            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
                                <tr>
                                    <td style="text-align: center;">
                                        <p style="color: #6b7280; font-size: 12px; margin: 0 0 8px 0;">
                                            {_h(translate('server.email.common.footer', language))}
                                        </p>
                                        <p style="color: #9ca3af; font-size: 11px; margin: 0;">
                                            &copy; {datetime.utcnow().year} Speakr &middot; {_h(tagline)}
                                        </p>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>
"""

    text_body = f"""
{subject}
{'=' * len(subject)}

{content_text}

---
{translate('server.email.common.textFooter', language, tagline=tagline)}
{translate('server.email.common.contactAdmin', language)}
"""

    return html_body, text_body


def _recipient_language(user) -> str:
    """The recipient's interface language, for mail sent outside their own session."""
    return match_language(getattr(user, 'ui_language', None)) or 'en'


def send_verification_email(user) -> bool:
    """
    Send a verification email to a user.

    Args:
        user: User model instance

    Returns True if email was sent successfully, False otherwise.
    """
    from src.database import db

    if not is_email_verification_enabled():
        logger.debug("Email verification is disabled")
        return False

    if not is_smtp_configured():
        logger.warning("Cannot send verification email: SMTP not configured")
        return False

    if not get_app_base_url():
        logger.error("Verification email not sent: APP_BASE_URL is not set (#743)")
        return False

    # Generate token and store its hash (#693)
    from src.utils.token_auth import hash_token
    token = generate_verification_token(user.id)
    user.email_verification_token = hash_token(token)
    user.email_verification_sent_at = datetime.utcnow()
    db.session.commit()

    # Build verification URL
    verify_url = _account_link('auth.verify_email', token=token)

    language = _recipient_language(user)
    subject = translate('server.email.verify.subject', language)
    greeting = translate('server.email.common.greeting', language, name=user.username)
    intro = translate('server.email.verify.intro', language)
    button = translate('server.email.verify.button', language)
    copy_link = translate('server.email.common.copyLink', language)
    expiry = translate('server.email.verify.expiry', language)
    ignore = translate('server.email.verify.ignore', language)

    content_html = f"""
<h2 style="color: #1f2937; margin: 0 0 24px 0; font-size: 24px; font-weight: 600;">{_h(translate('server.email.verify.heading', language))}</h2>

<p style="color: #374151; margin: 0 0 16px 0; font-size: 16px;">{_h(greeting)}</p>

<p style="color: #374151; margin: 0 0 24px 0; font-size: 16px;">
    {_h(intro)}
</p>

<div style="text-align: center; margin: 32px 0;">
    <a href="{verify_url}" style="display: inline-block; background-color: #2563eb; color: #ffffff; text-decoration: none; padding: 14px 32px; border-radius: 8px; font-weight: 600; font-size: 16px;">{_h(button)}</a>
</div>

<p style="color: #6b7280; font-size: 14px; margin: 24px 0 8px 0;">{_h(copy_link)}</p>
<p style="word-break: break-all; color: #2563eb; font-size: 14px; margin: 0; padding: 12px; background-color: #f3f4f6; border-radius: 6px;">{verify_url}</p>

<div style="margin-top: 32px; padding-top: 24px; border-top: 1px solid #e5e7eb;">
    <p style="color: #9ca3af; font-size: 13px; margin: 0;">
        <strong>{_h(expiry)}</strong><br>
        {_h(ignore)}
    </p>
</div>
"""

    content_text = f"""{greeting}

{intro}

{translate('server.email.verify.textLink', language)} {verify_url}

{expiry}

{ignore}"""

    html_body, text_body = _get_email_template(content_html, content_text, subject, language)
    return _send_email(user.email, subject, html_body, text_body)


def send_password_reset_email(user) -> bool:
    """
    Send a password reset email to a user.

    Args:
        user: User model instance

    Returns True if email was sent successfully, False otherwise.
    """
    from src.database import db

    if not is_smtp_configured():
        logger.warning("Cannot send password reset email: SMTP not configured")
        return False

    if not get_app_base_url():
        logger.error("Password reset email not sent: APP_BASE_URL is not set (#743)")
        return False

    # Generate token and store its hash (#693)
    from src.utils.token_auth import hash_token
    token = generate_password_reset_token(user.id)
    user.password_reset_token = hash_token(token)
    user.password_reset_sent_at = datetime.utcnow()
    db.session.commit()

    # Build reset URL
    reset_url = _account_link('auth.reset_password', token=token)

    language = _recipient_language(user)
    subject = translate('server.email.reset.subject', language)
    greeting = translate('server.email.common.greeting', language, name=user.username)
    button = translate('server.email.reset.button', language)
    copy_link = translate('server.email.common.copyLink', language)
    expiry = translate('server.email.reset.expiry', language)
    ignore = translate('server.email.reset.ignore', language)

    content_html = f"""
<h2 style="color: #1f2937; margin: 0 0 24px 0; font-size: 24px; font-weight: 600;">{_h(translate('server.email.reset.heading', language))}</h2>

<p style="color: #374151; margin: 0 0 16px 0; font-size: 16px;">{_h(greeting)}</p>

<p style="color: #374151; margin: 0 0 24px 0; font-size: 16px;">
    {_h(translate('server.email.reset.intro', language))}
</p>

<div style="text-align: center; margin: 32px 0;">
    <a href="{reset_url}" style="display: inline-block; background-color: #2563eb; color: #ffffff; text-decoration: none; padding: 14px 32px; border-radius: 8px; font-weight: 600; font-size: 16px;">{_h(button)}</a>
</div>

<p style="color: #6b7280; font-size: 14px; margin: 24px 0 8px 0;">{_h(copy_link)}</p>
<p style="word-break: break-all; color: #2563eb; font-size: 14px; margin: 0; padding: 12px; background-color: #f3f4f6; border-radius: 6px;">{reset_url}</p>

<div style="margin-top: 32px; padding-top: 24px; border-top: 1px solid #e5e7eb;">
    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
        <tr>
            <td style="width: 24px; vertical-align: top; padding-right: 12px;">
                <span style="font-size: 18px;">⚠️</span>
            </td>
            <td>
                <p style="color: #9ca3af; font-size: 13px; margin: 0;">
                    <strong style="color: #6b7280;">{_h(expiry)}</strong><br>
                    {_h(ignore)}
                </p>
            </td>
        </tr>
    </table>
</div>
"""

    content_text = f"""{greeting}

{translate('server.email.reset.textIntro', language)}

{reset_url}

{expiry}

{ignore}"""

    html_body, text_body = _get_email_template(content_html, content_text, subject, language)
    return _send_email(user.email, subject, html_body, text_body)


def can_resend_verification(user) -> tuple[bool, Optional[int]]:
    """
    Check if a verification email can be resent.

    Returns (can_resend, seconds_until_can_resend)
    """
    if not user.email_verification_sent_at:
        return True, None

    # Allow resend after 60 seconds
    cooldown = timedelta(seconds=60)
    time_since_last = datetime.utcnow() - user.email_verification_sent_at

    if time_since_last >= cooldown:
        return True, None

    remaining = (cooldown - time_since_last).seconds
    return False, remaining


def can_resend_password_reset(user) -> tuple[bool, Optional[int]]:
    """
    Check if a password reset email can be resent.

    Returns (can_resend, seconds_until_can_resend)
    """
    if not user.password_reset_sent_at:
        return True, None

    # Allow resend after 60 seconds
    cooldown = timedelta(seconds=60)
    time_since_last = datetime.utcnow() - user.password_reset_sent_at

    if time_since_last >= cooldown:
        return True, None

    remaining = (cooldown - time_since_last).seconds
    return False, remaining


# --- Processing notifications (#386) -------------------------------------
#
# Unlike verification and password reset, these are sent from a job-queue
# worker thread with no request context, so `url_for(_external=True)` is not
# available: it needs SERVER_NAME, which Speakr does not set. The deep link
# therefore comes from APP_BASE_URL, and when that is unset the mail is sent
# without a link rather than with a broken one.

# An SSO login whose provider withheld an address gets a synthetic one (see
# src/auth/sso.py). Mailing it would hard-bounce on every finished recording,
# which is a good way to get a sending domain blocked.
_UNDELIVERABLE_EMAIL_SUFFIXES = ('@placeholder.local',)


def _h(value) -> str:
    """Escape a value for interpolation into an email's HTML body.

    Every value these templates interpolate is user-controlled: usernames have
    only a length validator, and recording titles are set from the API or
    generated by the LLM from transcript content, which can originate from
    somebody other than the recipient (a watch-folder drop, a file handed over
    to be transcribed). Mail clients do not run scripts, so the risk is not
    XSS; it is content injection into a genuine, correctly-addressed Speakr
    email, which is what would make an injected link convincing.

    Only the HTML alternative is escaped. Doing the same to the text/plain
    twin would show the reader literal "&amp;".
    """
    return html.escape(str(value if value is not None else ''), quote=True)



def get_app_base_url() -> Optional[str]:
    """External base URL of this instance, e.g. https://speakr.example.com."""
    base = (os.environ.get('APP_BASE_URL') or '').split('#')[0].strip()
    return base.rstrip('/') or None


# The admin notice for account mail that cannot be sent (#743)
KIND_APP_BASE_URL_MISSING = 'email.app_base_url_missing'


def _account_link(endpoint: str, **values) -> str:
    """Absolute link for verification and password-reset mail (#436, #743).

    Built from APP_BASE_URL only. The request's host is never used: it
    includes X-Forwarded-Host, which the person asking for a reset link can
    choose. The senders send nothing when APP_BASE_URL is not set.
    """
    base = get_app_base_url()
    if not base:
        raise RuntimeError('APP_BASE_URL is not set')
    return base + url_for(endpoint, **values)


def check_account_mail_base_url():
    """At startup: tell the admins when SMTP is set up but APP_BASE_URL is not
    (#743). Password-reset and verification mail is then not sent. The error
    goes to the log and, as a notice, to every admin; it is resolved on the
    first start with APP_BASE_URL set. Needs an app context."""
    from src.services.notifications import notify, resolve
    if not is_smtp_configured() or get_app_base_url():
        resolve(KIND_APP_BASE_URL_MISSING)
        return False
    required = is_email_verification_required()
    logger.error(
        "APP_BASE_URL is not set, so password-reset and email-verification mail is not sent. "
        "Set APP_BASE_URL to the address users reach Speakr on, e.g. https://speakr.example.com."
        + (" Email verification is required for sign-in, so new accounts cannot be verified "
           "and cannot sign in until it is set." if required else ""))
    notify(KIND_APP_BASE_URL_MISSING,
           'notifications.appBaseUrlMissingVerificationRequired' if required
           else 'notifications.appBaseUrlMissing',
           admins=True, level='error')
    return True


def _recording_url(recording_id: int) -> Optional[str]:
    base = get_app_base_url()
    return f'{base}/recordings/{recording_id}' if base else None


def can_email_user(user) -> bool:
    """Whether Speakr is able to send this user mail at all.

    Kept separate from the user's preference so that "they asked for it" and
    "we can actually deliver it" stay distinct in the logs.
    """
    if not is_smtp_configured():
        return False
    email = (getattr(user, 'email', '') or '').strip().lower()
    if not email or '@' not in email:
        return False
    return not email.endswith(_UNDELIVERABLE_EMAIL_SUFFIXES)


def wants_completion_email(user) -> bool:
    """Whether this user has opted in and can be reached."""
    return bool(getattr(user, 'notify_email_on_completion', False)) and can_email_user(user)


def _button_html(url: str, label: str) -> str:
    if not url:
        return ''
    return f"""
<div style="text-align: center; margin: 32px 0;">
    <a href="{url}" style="display: inline-block; background-color: #2563eb; color: #ffffff; text-decoration: none; padding: 14px 32px; border-radius: 8px; font-weight: 600; font-size: 16px;">{label}</a>
</div>
"""


def _detail_rows_html(rows) -> str:
    """A small label/value table, matching the body type scale."""
    cells = ''.join(f"""
    <tr>
        <td style="padding: 6px 16px 6px 0; color: #6b7280; font-size: 14px; white-space: nowrap; vertical-align: top;">{_h(label)}</td>
        <td style="padding: 6px 0; color: #374151; font-size: 14px;">{_h(value)}</td>
    </tr>""" for label, value in rows)
    return f"""
<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin: 24px 0; background-color: #f8f9fa; border-radius: 8px; padding: 8px 16px;">
    {cells}
</table>
"""


def _format_duration(seconds) -> Optional[str]:
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f'{hours}h {minutes}m'
    if minutes:
        return f'{minutes}m {secs}s'
    return f'{secs}s'


def _subject_safe_title(title: str) -> str:
    """Return a readable, bounded title safe for a mail subject.

    C0/C1 controls include CR and LF, which can break MIME serialisation or
    inject another header. In the subject only, each run of them becomes one
    space, so the words on either side stay apart; the body keeps the stored
    title, with user-controlled HTML escaped by ``_h``.
    """
    safe = ''.join(' ' if unicodedata.category(ch) == 'Cc' else ch for ch in title)
    safe = ' '.join(safe.split())
    return safe[:TITLE_MAX_LENGTH].strip() or 'Untitled recording'


def send_transcription_complete_email(user, recording) -> bool:
    """Tell a user their recording finished transcribing.

    Returns True only if a message was actually handed to the SMTP server.
    """
    if not wants_completion_email(user):
        return False

    title = (getattr(recording, 'title', None) or 'Untitled recording').strip()
    subject_title = _subject_safe_title(title)
    url = _recording_url(recording.id)
    subject = f'Transcription ready: {subject_title}'

    rows = [('Recording', title)]
    duration = _format_duration(getattr(recording, 'audio_duration_seconds', None))
    if duration:
        rows.append(('Length', duration))
    took = _format_duration(getattr(recording, 'transcription_duration_seconds', None))
    if took:
        rows.append(('Transcribed in', took))

    content_html = f"""
<h2 style="color: #1f2937; margin: 0 0 24px 0; font-size: 24px; font-weight: 600;">Your transcription is ready</h2>

<p style="color: #374151; margin: 0 0 16px 0; font-size: 16px;">Hi {_h(user.username)},</p>

<p style="color: #374151; margin: 0 0 8px 0; font-size: 16px;">
    Speakr has finished transcribing <strong>{_h(title)}</strong>. It is waiting for you in your library.
</p>

{_detail_rows_html(rows)}
{_button_html(url, 'Open recording')}

<div style="margin-top: 32px; padding-top: 24px; border-top: 1px solid #e5e7eb;">
    <p style="color: #9ca3af; font-size: 13px; margin: 0;">
        You are receiving this because you turned on email notifications in your Speakr account settings. You can turn them off there at any time.
    </p>
</div>
"""

    detail_lines = '\n'.join(f'{label}: {value}' for label, value in rows)
    link_line = f'\nOpen it here: {url}\n' if url else ''
    content_text = f"""Hi {user.username},

Speakr has finished transcribing "{title}". It is waiting for you in your library.

{detail_lines}
{link_line}
You are receiving this because you turned on email notifications in your Speakr
account settings. You can turn them off there at any time."""

    html_body, text_body = _get_email_template(content_html, content_text, subject)
    return _send_email(user.email, subject, html_body, text_body)


def send_transcription_failed_email(user, recording, error: str = None) -> bool:
    """Tell a user their recording could not be transcribed."""
    if not wants_completion_email(user):
        return False

    title = (getattr(recording, 'title', None) or 'Untitled recording').strip()
    subject_title = _subject_safe_title(title)
    url = _recording_url(recording.id)
    subject = f'Transcription failed: {subject_title}'

    # The worker's error text can carry an upstream URL or key, so it is
    # summarised rather than forwarded in full.
    # next(iter(...), '') rather than [0]: a whitespace-only error is truthy
    # but strips to nothing, and ''.splitlines() is an empty list.
    reason = next(iter((error or '').strip().splitlines()), '')[:200]
    reason_html = f"""
<p style="color: #6b7280; font-size: 14px; margin: 0 0 24px 0; padding: 12px 16px; background-color: #f8f9fa; border-left: 3px solid #d1d5db; border-radius: 4px;">{_h(reason)}</p>
""" if reason else ''

    content_html = f"""
<h2 style="color: #1f2937; margin: 0 0 24px 0; font-size: 24px; font-weight: 600;">A transcription did not finish</h2>

<p style="color: #374151; margin: 0 0 16px 0; font-size: 16px;">Hi {_h(user.username)},</p>

<p style="color: #374151; margin: 0 0 24px 0; font-size: 16px;">
    Speakr was not able to transcribe <strong>{_h(title)}</strong>. The recording itself is safe and you can retry it from your library.
</p>

{reason_html}
{_button_html(url, 'Open recording')}

<div style="margin-top: 32px; padding-top: 24px; border-top: 1px solid #e5e7eb;">
    <p style="color: #9ca3af; font-size: 13px; margin: 0;">
        You are receiving this because you turned on email notifications in your Speakr account settings. You can turn them off there at any time.
    </p>
</div>
"""

    reason_text = f'\nReason: {reason}\n' if reason else ''
    link_line = f'\nOpen it here: {url}\n' if url else ''
    content_text = f"""Hi {user.username},

Speakr was not able to transcribe "{title}". The recording itself is safe and you
can retry it from your library.
{reason_text}{link_line}
You are receiving this because you turned on email notifications in your Speakr
account settings. You can turn them off there at any time."""

    html_body, text_body = _get_email_template(content_html, content_text, subject)
    return _send_email(user.email, subject, html_body, text_body)
