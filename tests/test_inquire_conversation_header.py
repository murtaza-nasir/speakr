"""The conversation header on the Ask page (/inquire): label, scope chip, Download and Clear conversation."""
import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCALES = ('en', 'de', 'es', 'fr', 'lv', 'pt-BR', 'ru', 'zh')


@pytest.mark.parametrize('locale', LOCALES)
def test_header_keys_translated(locale):
    with open(os.path.join(ROOT, 'static', 'locales', f'{locale}.json'), encoding='utf-8') as f:
        inquire = json.load(f)['inquire']
    assert inquire['conversation'].strip()
    assert inquire['clearConversation'].strip()
    if locale != 'en':
        with open(os.path.join(ROOT, 'static', 'locales', 'en.json'), encoding='utf-8') as f:
            en = json.load(f)['inquire']
        assert inquire['clearConversation'] != en['clearConversation']
