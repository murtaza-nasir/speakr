"""Text and patterns of users do not reach further than their field."""

import os
import re
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.models import NamingTemplate
from src.services import webhook_dispatch
from src.services.calendar import generate_combined_ics
from src.utils import user_regex
from src.utils.filename_dates import parse_filename_date
from src.utils.user_regex import search_all

SLOW = r'(a+)+$'
TEXT = 'a' * 60 + '!'


def test_search_gives_the_results_of_re():
    text = 'Größe 2026-12-21 call "x"\n\ud800'
    patterns = [r'(\d{4})-(\d\d)', r'(?P<w>ca(ll|r))', 'none', r'(q)?Gr', '(', None, 7]
    found = search_all(patterns, text)
    for pattern, result in zip(patterns[:4], found):
        m = re.search(pattern, text)
        assert result == (m and {'end': m.end(), 'match': m.group(0), 'groups': list(m.groups()),
                                 'named': m.groupdict()})
    assert found[4:] == [None] * 3
    assert search_all([], text) == []


def test_a_slow_pattern_is_stopped_and_the_ones_before_it_are_kept():
    started = time.monotonic()
    found = search_all(['a', SLOW, 'a'], TEXT)
    assert time.monotonic() - started < user_regex.TIME_LIMIT_SECONDS + 4
    assert found[0]['match'] == 'a' and found[1:] == [None, None]


def test_slow_patterns_in_the_two_places_that_use_them():
    import json
    started = time.monotonic()
    template = NamingTemplate(name='t', template='{{v}}-{{filename}}', regex_patterns=json.dumps({'v': SLOW}))
    assert template.apply(TEXT + '.mp3') == f'-{TEXT}'
    assert parse_filename_date(TEXT + '.mp3', 'custom', SLOW) is None
    assert time.monotonic() - started < 2 * user_regex.TIME_LIMIT_SECONDS + 6


def test_naming_template_variables():
    import json
    template = NamingTemplate(name='t', template='{{a}}|{{b}}|{{c}}|{{d}}', regex_patterns=json.dumps(
        {'a': r'#(\d+)', 'b': r'[A-Z]{3}', 'c': 'zzz', 'd': r'(q)?ABC'}))
    assert template.apply('x #42 ABC.mp3') == '42|ABC||'


@pytest.mark.parametrize('email', [
    'a@b.example\r\nATTENDEE:mailto:evil@x.example', 'a@b.example\nX-EVIL:1', 'a@b.example;X=1:y', 'a b@c.example',
    'a@b.example\u2028X-EVIL:1'])
def test_an_attendee_address_adds_no_line_to_a_calendar(email):
    people = [{'name': 'Mallory"\r\nX-EVIL:1', 'email': email}, {'name': 'Ann', 'email': 'ann+x@b.example'}]
    event = SimpleNamespace(id=1, title='t', description=None, location=None, reminder_minutes=None,
                            start_datetime=datetime(2026, 1, 1), end_datetime=None, attendee_list=lambda: people)
    lines = generate_combined_ics([event]).replace('\r\n ', '').splitlines()
    assert not [line for line in lines if line.startswith('X-EVIL')]
    assert [line for line in lines if line.startswith('ATTENDEE')] == ['ATTENDEE;CN="Ann":mailto:ann+x@b.example']


def test_a_webhook_is_sent_without_a_proxy_and_without_netrc():
    env = {'HTTP_PROXY': 'http://proxy.example:3128', 'HTTPS_PROXY': 'http://proxy.example:3128',
           'REQUESTS_CA_BUNDLE': '/etc/ca.pem'}
    with patch.dict(os.environ, env):
        session = webhook_dispatch.ssrf_guarded_session(pins={'h.example': ['203.0.113.9']})
        settings = session.merge_environment_settings('https://h.example/', {}, True, None, None)
    assert not settings['proxies'] and session.trust_env is False
    assert settings['verify'] in (True, '/etc/ca.pem') and session.verify == '/etc/ca.pem'


@pytest.mark.parametrize('address', ['168.63.129.16', '::ffff:168.63.129.16'])
def test_the_platform_address_of_azure_is_blocked(address):
    assert webhook_dispatch._is_blocked_ip(address)


def test_the_user_name_is_no_template_code_on_the_phone_menu():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    source = open(os.path.join(root, 'templates/components/phone/list-sheets.html'), encoding='utf-8').read()
    line = next(line for line in source.splitlines() if 'current_user.name or' in line)
    assert ' v-pre>' in line
