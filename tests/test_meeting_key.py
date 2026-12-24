"""Which links lead to the same meeting (src/services/meeting_bots/platforms.py, meeting_key.py)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services.meeting_bots.meeting_key import meeting_key
from src.services.meeting_bots.platforms import MeetingUrlError, meeting_identity

THREAD = '19%3ameeting_MjA3NzRhYzUtOWQxZC00%40thread.v2'

SAME = {
    'zoom': [
        'https://zoom.us/j/81234567890',
        'https://us02web.zoom.us/j/81234567890?pwd=S2VjcmV0',
        'https://US06WEB.zoom.us/j/81234567890?pwd=other#success',
        'https://acme.zoom.us/wc/join/81234567890',
        'https://acme.zoom.us/wc/81234567890/join?fromPWA=1',
        'https://acme.zoom.us/s/81234567890',
        'https://zoom.us/w/81234567890?tk=abc',
        'https://app.zoom.com/j/81234567890/',
        '  https://zoom.us/j/81234567890  ',
    ],
    'google_meet': [
        'https://meet.google.com/abc-defg-hij',
        'https://meet.google.com/ABC-DEFG-HIJ',
        'https://meet.google.com/meet/abc-defg-hij',
        'https://meet.google.com/abc-defg-hij/?authuser=1&hs=122',
        'https://MEET.google.com/abc-defg-hij?pli=1#x',
    ],
    'teams, long links': [
        f'https://teams.microsoft.com/l/meetup-join/{THREAD}/0?context=%7b%22Tid%22%3a%22a%22%2c%22Oid%22%3a%22b%22%7d',
        f'https://teams.microsoft.com/l/meetup-join/{THREAD}/0?context=%7B%22Tid%22%3A%22z%22%7D&anon=true',
        'https://teams.microsoft.com/l/meetup-join/19:meeting_MjA3NzRhYzUtOWQxZC00@thread.v2/0',
        'https://teams.microsoft.com/l/meetup-join/19%253ameeting_MjA3NzRhYzUtOWQxZC00%2540thread.v2/0',
        f'https://teams.cloud.microsoft/l/meetup-join/{THREAD}/0',
        f'https://teams.live.com/l/meetup-join/{THREAD}',
        f'https://teams.microsoft.com/v2/?meetingjoin=true#/l/meetup-join/{THREAD}/0?context=x',
        'https://teams.microsoft.com/dl/launcher/launcher.html?url=%2F_%23%2Fl%2Fmeetup-join%2F'
        '19%3Ameeting_MjA3NzRhYzUtOWQxZC00%40thread.v2%2F0%3Fcontext%3D%257b%257d&type=meetup-join&deeplinkId=1',
    ],
    'teams, short links': [
        'https://teams.microsoft.com/meet/2123456789012?p=PassC0de',
        'https://teams.microsoft.com/meet/2123456789012',
        'https://teams.cloud.microsoft/meet/2123456789012/?p=other',
        'https://teams.microsoft.com/v2/?meetingjoin=true#/meet/2123456789012?p=PassC0de',
        'https://teams.microsoft.com/dl/launcher/launcher.html?url=%2F_%23%2Fmeet%2F2123456789012%3Fp%3Dx&type=meet',
    ],
    'webex, number': [
        'https://acme.webex.com/acme/j.php?MTID=m0123456789abcdef',
        'https://acme.webex.com/acme/j.php?RGID=r1&MTID=m0123456789abcdef',
    ],
    'webex, room': ['https://acme.webex.com/meet/ana.lima', 'https://ACME.webex.com/meet/Ana.Lima?x=1'],
}

DIFFERENT = [
    'https://zoom.us/j/81234567891',
    'https://meet.google.com/abc-defg-hik',
    'https://meet.google.com/lookup/abcdefg',
    # The meetings of one channel differ in the message id
    'https://teams.microsoft.com/l/meetup-join/19%3aabc%40thread.tacv2/1600000000000?context=x',
    'https://teams.microsoft.com/l/meetup-join/19%3aabc%40thread.tacv2/1600000000001?context=x',
    # The number belongs to its cloud
    'https://teams.live.com/meet/2123456789012?p=PassC0de',
    'https://gov.teams.microsoft.us/meet/2123456789012',
    'https://dod.teams.microsoft.us/meet/2123456789012',
    'https://teams.microsoft.com/meet/21234567890123',
    'https://acme.webex.com/meet/bob',
    'https://other.webex.com/meet/ana.lima',
    # Not recognized: named by the whole link
    'https://teams.microsoft.com/v2/?meetingjoin=true',
    'https://acme.webex.com/acme/j.php?x=1',
    'https://acme.webex.com/acme/j.php?x=2',
]


@pytest.mark.parametrize('links', SAME.values(), ids=SAME.keys())
def test_the_links_of_one_meeting_have_one_key(links):
    assert len({meeting_key(link, 'secret') for link in links}) == 1, [meeting_identity(link) for link in links]


def test_different_meetings_have_different_keys():
    links = [links[0] for links in SAME.values()] + DIFFERENT
    assert len({meeting_key(link, 'secret') for link in links}) == len(links)


def test_the_key_tells_nothing_and_depends_on_the_secret():
    link = 'https://zoom.us/j/81234567890?pwd=S2VjcmV0'
    key = meeting_key(link, 'secret')
    assert len(key) == 64 and int(key, 16)
    assert '81234567890' not in key and meeting_key(link, 'other secret') != key


@pytest.mark.parametrize('link', [
    # Opened, these lead to another meeting than the first number in them
    'https://zoom.us/j/123456789/../987654321', 'https://zoom.us/wc/123456789/..%2f987654321/join',
    'https://zoom.us/j/123456789/%2e%2e/987654321', 'https://zoom.us/j/123456789%5c..%5c987654321',
    'https://zoom.us/wc/123456789/..%252f987654321/join', 'https://zoom.us/j/%3987654321',
    # More than one meeting, or a number the services cut
    'https://zoom.us/j/123456789/987654321', 'https://zoom.us/j/12345/123456789', 'https://zoom.us/j/812345678901234',
    'https://zoom.us/j/123456789?confno=987654321',
    'https://meet.google.com/abc-defg-hij/../xyz-defg-hij', 'https://meet.google.com/abc-defg-hij%2fxyz-defg-hij',
    'https://teams.microsoft.com/meet/123/../456', 'https://teams.microsoft.com/v2/#/meet/123/../456',
    'https://teams.microsoft.com/l/meetup-join/a%2f..%2fb/0', f'https://teams.microsoft.com/meet/123?x={THREAD}',
    f'https://teams.microsoft.com/meet/123?u=https://teams.microsoft.com/l/meetup-join/{THREAD}/0',
    'https://teams.microsoft.com/dl/launcher/launcher.html?url=%2Fmeet%2F1&url=%2Fmeet%2F2',
    'https://acme.webex.com/meet/ana/../bob', 'https://acme.webex.com/meet/ana%2f..%2fbob',
    'https://acme.webex.com/meet/ana?MTID=m1', 'https://acme.webex.com/acme/j.php?MTID=a&mtid=b',
])
def test_a_link_that_can_lead_to_two_meetings_is_refused(link):
    from src.services.meeting_bots.platforms import MeetingUrlError, detect_platform
    with pytest.raises(MeetingUrlError):
        detect_platform(link)


@pytest.mark.parametrize('link', ['', None, 'http://zoom.us/j/81234567890', 'https://evil.test/j/81234567890',
                                  'https://zoom.us/my/ana'])
def test_a_link_that_is_not_accepted_has_no_key(link):
    with pytest.raises(MeetingUrlError):
        meeting_key(link, 'secret')
