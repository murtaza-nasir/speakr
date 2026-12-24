"""Outlook calendars through Microsoft Entra ID and Microsoft Graph.

Sign-in is the OAuth 2.0 authorization code flow with PKCE (S256) of a
confidential client: the app registration of the administrator, named by
MS_CALENDAR_TENANT_ID, MS_CALENDAR_CLIENT_ID and MS_CALENDAR_CLIENT_SECRET.
The delegated scopes are Calendars.Read and offline_access and nothing
else: Speakr reads the user's calendar and never writes to it. The calendar's
owner (GET /me/calendar) names the connected mailbox, so no profile scope is
needed.

Only the fixed Microsoft hosts are called: login.microsoftonline.com for
tokens and graph.microsoft.com for the calendar. A paging link from Graph is
followed only when it points to graph.microsoft.com. Error texts and log
lines hold a status and a short code, never a token, a meeting link or a
provider message (which can repeat a request).
"""

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlencode, urlsplit

import requests

from src.utils.secret_env import secret_from_env

logger = logging.getLogger(__name__)

AUTHORITY_HOST = 'https://login.microsoftonline.com'
GRAPH_URL = 'https://graph.microsoft.com/v1.0'
SCOPES = ('offline_access', 'https://graph.microsoft.com/Calendars.Read')
CALLBACK_PATH = '/calendar/microsoft/callback'
HTTP_TIMEOUT = (5, 20)
# Events read per page of the calendar view.
PAGE_SIZE = 50
# Pages read per sync at most: a calendar with more events in the window
# than this is read up to here.
MAX_PAGES = 10
_TENANT = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,99}\Z')
# Longest name kept, and most attendees kept of one meeting.
NAME_MAX_LENGTH = 200
MAX_ATTENDEES = 500
_EVENT_FIELDS = ('id,subject,start,end,isCancelled,isAllDay,isOrganizer,organizer,attendees,onlineMeeting,'
                 'onlineMeetingUrl,body,location,seriesMasterId,type,responseStatus,iCalUId,originalStart')


class CalendarProviderError(Exception):
    """A call to Microsoft that failed. code: reauth (the refresh token was
    refused), throttled, or provider_error. The text holds no secret."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def tenant_id():
    return (os.environ.get('MS_CALENDAR_TENANT_ID') or '').strip()


def client_id():
    return (os.environ.get('MS_CALENDAR_CLIENT_ID') or '').strip()


def client_secret():
    return secret_from_env('MS_CALENDAR_CLIENT_SECRET').strip()


def is_configured():
    """Whether the app registration is named in full and the tenant is a plain name or id."""
    return bool(client_id() and client_secret() and _TENANT.match(tenant_id()))


def redirect_uri():
    """MS_CALENDAR_REDIRECT_URI, else APP_BASE_URL + /calendar/microsoft/callback; '' without either."""
    explicit = (os.environ.get('MS_CALENDAR_REDIRECT_URI') or '').strip()
    if explicit:
        return explicit
    from src.services.email import get_app_base_url
    base = get_app_base_url()
    return base + CALLBACK_PATH if base else ''


def _endpoint(kind):
    return f'{AUTHORITY_HOST}/{tenant_id()}/oauth2/v2.0/{kind}'


def authorize_url(state, code_challenge, login_hint=None):
    """The address the user's browser is sent to for consent."""
    params = {
        'client_id': client_id(),
        'response_type': 'code',
        'redirect_uri': redirect_uri(),
        'response_mode': 'query',
        'scope': ' '.join(SCOPES),
        'state': state,
        'code_challenge': code_challenge,
        'code_challenge_method': 'S256',
        'prompt': 'select_account',
    }
    if login_hint:
        params['login_hint'] = login_hint
    return _endpoint('authorize') + '?' + urlencode(params)


@dataclass
class Tokens:
    access_token: str
    expires_at: datetime
    # Entra may send a new refresh token with each refresh; None keeps the stored one.
    refresh_token: Optional[str]
    scopes: frozenset = field(default_factory=frozenset)


@dataclass
class CalendarEvent:
    """One event of the calendar view, in UTC. link_candidates are the links
    that may be the meeting link: the online meeting's join URL first, then
    the links of the location and of the text, in this order. They are kept
    in memory for one sync and never stored."""
    event_id: str
    series_key: str
    title: Optional[str]
    start_at: datetime
    end_at: Optional[datetime]
    is_cancelled: bool
    is_all_day: bool
    is_organizer: bool
    organizer_email: Optional[str]
    response: Optional[str]
    link_candidates: list
    text: str
    # For display, the name or else the address; attendees without the
    # organizer and without rooms and equipment.
    organizer_name: Optional[str] = None
    attendees: list = field(default_factory=list)
    # The id of the invitation, the same in every calendar it is in (iCalUId).
    # Graph gives each occurrence of a series an id of its own; the original
    # start of the occurrence is added in case a server does not.
    invitation: Optional[str] = None
    # The links of the event's own online meeting, without the location and the text
    online_links: list = field(default_factory=list)


class GraphClient:
    def __init__(self, session=None):
        self.session = session or requests.Session()

    # --- Tokens ------------------------------------------------------------

    def _token_request(self, data):
        form = dict(data, client_id=client_id(), client_secret=client_secret(), scope=' '.join(SCOPES))
        try:
            response = self.session.request('POST', _endpoint('token'), data=form, timeout=HTTP_TIMEOUT,
                                            allow_redirects=False)
        except requests.RequestException as e:
            raise CalendarProviderError('provider_error', f'token endpoint not reachable ({type(e).__name__})')
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200:
            error = body.get('error') if isinstance(body, dict) else None
            if error in ('invalid_grant', 'interaction_required', 'consent_required', 'invalid_client'):
                code = 'reauth' if error != 'invalid_client' else 'provider_error'
                raise CalendarProviderError(code, f'token endpoint refused the request ({error})')
            raise CalendarProviderError('provider_error', f'token endpoint answered HTTP {response.status_code}')
        access = body.get('access_token') if isinstance(body, dict) else None
        if not access:
            raise CalendarProviderError('provider_error', 'token endpoint answered without an access token')
        try:
            lifetime = int(body.get('expires_in') or 3600)
        except (TypeError, ValueError):
            lifetime = 3600
        scopes = frozenset(str(body.get('scope') or '').split())
        return Tokens(access_token=access,
                      expires_at=datetime.utcnow() + timedelta(seconds=max(60, lifetime)),
                      refresh_token=body.get('refresh_token') or None,
                      scopes=scopes)

    def redeem_code(self, code, code_verifier):
        """The tokens for the authorization code of the callback."""
        return self._token_request({'grant_type': 'authorization_code', 'code': code,
                                    'redirect_uri': redirect_uri(), 'code_verifier': code_verifier})

    def refresh(self, refresh_token):
        return self._token_request({'grant_type': 'refresh_token', 'refresh_token': refresh_token})

    # --- Graph ---------------------------------------------------------------

    def _get(self, url, access_token, params=None):
        headers = {
            'Authorization': f'Bearer {access_token}',
            'Accept': 'application/json',
            'Prefer': 'outlook.timezone="UTC", outlook.body-content-type="text"',
        }
        try:
            response = self.session.request('GET', url, params=params, headers=headers, timeout=HTTP_TIMEOUT,
                                            allow_redirects=False)
        except requests.RequestException as e:
            raise CalendarProviderError('provider_error', f'Graph not reachable ({type(e).__name__})')
        if response.status_code == 401:
            raise CalendarProviderError('expired', 'Graph refused the access token (HTTP 401)')
        if response.status_code == 429 or response.status_code == 503:
            raise CalendarProviderError('throttled', f'Graph answered HTTP {response.status_code}')
        if response.status_code != 200:
            raise CalendarProviderError('provider_error', f'Graph answered HTTP {response.status_code}')
        try:
            body = response.json()
        except ValueError:
            raise CalendarProviderError('provider_error', 'Graph answered without JSON')
        if not isinstance(body, dict):
            raise CalendarProviderError('provider_error', 'Graph answered with an unexpected body')
        return body

    def calendar_owner(self, access_token):
        """The address of the mailbox whose calendar was connected, or None."""
        body = self._get(f'{GRAPH_URL}/me/calendar', access_token, params={'$select': 'owner'})
        owner = body.get('owner') if isinstance(body.get('owner'), dict) else {}
        address = owner.get('address')
        return address.strip()[:255] if isinstance(address, str) and address.strip() else None

    def events(self, access_token, start, end):
        """The events of the default calendar between start and end (UTC), recurring
        ones expanded: (events, complete). complete is False when the view was cut
        off (MAX_PAGES, or a paging link to another host)."""
        params = {
            'startDateTime': start.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'endDateTime': end.strftime('%Y-%m-%dT%H:%M:%SZ'),
            '$select': _EVENT_FIELDS,
            '$orderby': 'start/dateTime',
            '$top': str(PAGE_SIZE),
        }
        url = f'{GRAPH_URL}/me/calendarView'
        events = []
        complete = False
        for _ in range(MAX_PAGES):
            body = self._get(url, access_token, params=params)
            for item in body.get('value') or []:
                event = parse_event(item)
                if event is not None:
                    events.append(event)
            next_link = body.get('@odata.nextLink')
            if not next_link:
                complete = True
                break
            if not _is_graph_link(next_link):
                logger.warning('Graph sent a paging link to another host; the rest of the calendar view is skipped')
                break
            url, params = next_link, None
        return events, complete


def _is_graph_link(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == 'https' and parts.hostname == 'graph.microsoft.com' and parts.port in (None, 443)


def _parse_time(value):
    """A Graph dateTimeTimeZone in UTC ("2026-12-21T14:00:00.0000000") as a naive UTC datetime."""
    if not isinstance(value, dict):
        return None
    text = value.get('dateTime')
    if not isinstance(text, str) or not text:
        return None
    zone = (value.get('timeZone') or 'UTC').upper()
    if zone not in ('UTC', 'ETC/UTC', 'COORDINATED UNIVERSAL TIME'):
        return None
    text = text.rstrip('Z')
    if '.' in text:
        head, fraction = text.split('.', 1)
        text = head + '.' + fraction[:6]
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


_URL = re.compile(r'https://[^\s<>"\'()\[\]{}]+', re.IGNORECASE)
# Anyone can send an invitation, so the text read for links and the links kept are limited
MAX_LINK_TEXT = 200_000
MAX_LINKS = 100


def _links(text):
    if not isinstance(text, str):
        return []
    return [m.group(0).rstrip('.,;:!?') for m in _URL.finditer(text[:MAX_LINK_TEXT])]


def _candidates(urls):
    """The first MAX_LINKS different links, in order."""
    found = {}
    for url in urls:
        if isinstance(url, str) and url.strip():
            found.setdefault(url.strip())
            if len(found) == MAX_LINKS:
                break
    return list(found)


def _person(item):
    """(address in lower case or '', name to show or None) of a Graph recipient."""
    email = item.get('emailAddress') if isinstance(item, dict) else None
    if not isinstance(email, dict):
        return '', None
    address, name = (' '.join(value.split()) if isinstance(value, str) else ''
                     for value in (email.get('address'), email.get('name')))
    return address.lower(), (name or address)[:NAME_MAX_LENGTH] or None


def _attendees(items, organizer):
    """The names of the attendees, each once, without the organizer and
    without resources (rooms, equipment)."""
    names = []
    seen = {organizer[0] or organizer[1]}
    for item in items if isinstance(items, list) else []:
        address, name = _person(item)
        key = address or name
        if name is None or key in seen or str(item.get('type') or '').lower() == 'resource':
            continue
        seen.add(key)
        names.append(name)
    return names[:MAX_ATTENDEES]


def _invitation(item):
    uid = item.get('iCalUId')
    if not isinstance(uid, str) or not uid.strip():
        return None
    original = item.get('originalStart')
    return f"{uid.strip()}|{original[:19] if isinstance(original, str) else ''}"


def parse_event(item):
    """A CalendarEvent of a Graph event, or None for one without an id or a start."""
    if not isinstance(item, dict) or not isinstance(item.get('id'), str):
        return None
    start = _parse_time(item.get('start'))
    if start is None:
        return None
    organizer = item.get('organizer') if isinstance(item.get('organizer'), dict) else {}
    organizer_address = (organizer.get('emailAddress') or {}).get('address') \
        if isinstance(organizer.get('emailAddress'), dict) else None
    online = item.get('onlineMeeting') if isinstance(item.get('onlineMeeting'), dict) else {}
    body = item.get('body') if isinstance(item.get('body'), dict) else {}
    body_text = body.get('content') if isinstance(body.get('content'), str) else ''
    location = item.get('location') if isinstance(item.get('location'), dict) else {}
    location_text = ' '.join(str(location.get(k) or '') for k in ('displayName', 'locationUri'))
    online_links = [online.get('joinUrl'), item.get('onlineMeetingUrl')]
    candidates = _candidates(online_links
                             + _links(location_text) + _links(body_text))
    response = item.get('responseStatus') if isinstance(item.get('responseStatus'), dict) else {}
    subject = item.get('subject') if isinstance(item.get('subject'), str) else None
    series = item.get('seriesMasterId') if isinstance(item.get('seriesMasterId'), str) else None
    organizer_person = _person(item.get('organizer'))
    return CalendarEvent(
        event_id=item['id'][:512],
        series_key=(series or item['id'])[:512],
        title=subject.strip()[:200] if subject and subject.strip() else None,
        start_at=start,
        end_at=_parse_time(item.get('end')),
        is_cancelled=bool(item.get('isCancelled')),
        is_all_day=bool(item.get('isAllDay')),
        is_organizer=bool(item.get('isOrganizer')),
        organizer_email=organizer_address.strip().lower() if isinstance(organizer_address, str) else None,
        response=response.get('response') if isinstance(response.get('response'), str) else None,
        link_candidates=candidates,
        text=' '.join(filter(None, [subject or '', body_text])),
        organizer_name=organizer_person[1],
        attendees=_attendees(item.get('attendees'), organizer_person),
        invitation=_invitation(item),
        online_links=_candidates(online_links),
    )
