"""Per-response Copy and Download buttons on the Inquire page and in the recording chat."""
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCALES = ('en', 'de', 'es', 'fr', 'lv', 'pt-BR', 'ru', 'zh')


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def test_every_chat_page_renders_the_answer_row_with_its_download(rendered_pages):
    """The recording page has the floating panel and the phone tab, both with
    the recording chat's download, and the chat of a running recording, which
    has none; the Ask page has its own download."""
    index, inquire = rendered_pages
    assert index.count('@click="downloadChatResponse(index)"') == 2
    assert index.count('class="assistant-answer-actions') == 3
    assert inquire.count('@click="downloadInquireResponse(index)"') == 1
    assert inquire.count('class="assistant-answer-actions') == 1
    assert 'downloadChatResponse' not in inquire


@pytest.fixture
def rendered_pages(monkeypatch):
    from src.api import inquire as inquire_api
    from src.app import app, db
    from tests.support import login_client, make_user
    monkeypatch.setattr(inquire_api, 'ENABLE_INQUIRE_MODE', True)
    with app.app_context():
        user = make_user('rdb')
        try:
            client = login_client(app, user)
            yield client.get('/').get_data(as_text=True), client.get('/inquire').get_data(as_text=True)
        finally:
            db.session.delete(user)
            db.session.commit()


@pytest.mark.parametrize('locale', LOCALES)
def test_response_download_label_translated(locale):
    buttons = json.loads(_read('static', 'locales', f'{locale}.json'))['buttons']
    en = json.loads(_read('static', 'locales', 'en.json'))['buttons']
    assert buttons['downloadResponse'].strip()
    assert buttons['copyMessage'].strip()
    if locale == 'en':
        assert buttons['downloadResponse'] == 'Download response as Word document'
    else:
        assert buttons['downloadResponse'] != en['downloadResponse']
