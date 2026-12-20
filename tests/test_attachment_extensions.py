"""The allow-list of attachment extensions, read on its own.

These cases do not open the database. The upload and the admin save are
covered with the recording fixtures, which restore the rows they change.
"""

import logging

import pytest

from src.utils import system_settings
from src.utils.system_settings import clean, interpret_attachment_extensions


def _tokens(raw):
    parsed = interpret_attachment_extensions(raw)
    return parsed.normalized, parsed.extensions, parsed.invalid_tokens


@pytest.mark.parametrize('raw, normalized', [
    ('', ''),
    ('   ', ''),
    (None, ''),
    ('doc, docx', 'doc,docx'),
    ('doc,  docx', 'doc,docx'),
    ('doc,\tdocx', 'doc,docx'),
    ('DOC, .Docx', 'doc,docx'),
    ('doc,doc,DOC', 'doc'),
    ('doc,docx,DOC', 'doc,docx'),
    (' 7z , md ', '7z,md'),
    ('a' * 16, 'a' * 16),
    # Commas, semicolons and any whitespace separate the entries.
    ('pdf docx', 'pdf,docx'),
    ('pdf; docx', 'pdf,docx'),
    ('pdf;docx', 'pdf,docx'),
    ('pdf\ndocx', 'pdf,docx'),
    ('pdf\r\ndocx\n', 'pdf,docx'),
    ('pdf\tdocx', 'pdf,docx'),
    ('pdf\u00a0docx', 'pdf,docx'),
    ('doc, docx; zip txt\nmd', 'doc,docx,zip,txt,md'),
    # Empty pieces are ignored: a trailing or leading separator, two in a row.
    ('.pdf, .docx,', 'pdf,docx'),
    ('doc,', 'doc'),
    (',doc', 'doc'),
    ('doc, ,docx', 'doc,docx'),
    ('doc,,docx;;txt', 'doc,docx,txt'),
    ('pdf ; , docx', 'pdf,docx'),
    # Separators without an entry: every extension is allowed, as for empty.
    (',', ''),
    (', ;', ''),
    (' ;\n, ', ''),
])
def test_a_readable_list_is_normalized(raw, normalized):
    text, extensions, invalid = _tokens(raw)
    assert invalid == ()
    assert text == normalized
    assert extensions == (tuple(normalized.split(',')) if normalized else ())
    assert interpret_attachment_extensions(raw).open is (normalized == '')


@pytest.mark.parametrize('raw, bad', [
    ('doc, docx; zip, ../bat', ('../bat',)),
    ('tar.gz', ('tar.gz',)),
    ('*.pdf', ('*.pdf',)),
    ('../pdf', ('../pdf',)),
    ('pdf, *.docx; ../bat tar.gz', ('*.docx', '../bat', 'tar.gz')),
    ('../bat', ('../bat',)),
    ('.', ('.',)),
    ('..pdf', ('..pdf',)),
    ('pdf.', ('pdf.',)),
    ('doc,.exe!', ('.exe!',)),
    ('a' * 17, ('a' * 17,)),
    ('文档', ('文档',)),
    ('doc,.tar.gz', ('.tar.gz',)),
    ('doc|docx', ('doc|docx',)),
    ('doc/docx', ('doc/docx',)),
    ('"pdf"', ('"pdf"',)),
    ('pdf, *.x, *.x', ('*.x',)),
])
def test_one_bad_entry_rejects_the_whole_list(raw, bad):
    text, extensions, invalid = _tokens(raw)
    assert text is None and extensions == () and invalid == bad
    assert interpret_attachment_extensions(raw).open is False
    with pytest.raises(Exception) as caught:
        clean('allowed_attachment_extensions', raw)
    assert caught.value.code == 'invalid_attachment_extensions'
    assert caught.value.params['extensions'] == ', '.join(bad)


def test_a_valid_list_is_what_the_admin_save_stores():
    assert clean('allowed_attachment_extensions', 'doc, docx') == 'doc,docx'
    assert clean('allowed_attachment_extensions', 'pdf docx') == 'pdf,docx'
    assert clean('allowed_attachment_extensions', 'pdf; docx') == 'pdf,docx'
    assert clean('allowed_attachment_extensions', '.pdf, .docx,') == 'pdf,docx'
    assert clean('allowed_attachment_extensions', '   ') is None
    assert clean('allowed_attachment_extensions', '') is None
    # Separators without an entry clear the saved value, as empty input does.
    assert clean('allowed_attachment_extensions', ', ;') is None


def test_a_long_invalid_entry_is_cut_in_the_message():
    with pytest.raises(Exception) as caught:
        clean('allowed_attachment_extensions', 'x' * 500)
    assert caught.value.params['extensions'] == 'x' * 40 + '...'
    many = ' '.join(f'*.{n}' for n in range(30))
    with pytest.raises(Exception) as caught:
        clean('allowed_attachment_extensions', many)
    shown = caught.value.params['extensions'].split(', ')
    assert shown == [f'*.{n}' for n in range(10)] + ['...']


# --- the warning at startup for an invalid .env value ------------------------

@pytest.fixture
def env_warning(monkeypatch, caplog):
    monkeypatch.setattr(system_settings, '_warned_env_values', set())
    monkeypatch.delenv('ALLOWED_ATTACHMENT_EXTENSIONS', raising=False)
    logger = logging.getLogger('test.attachment_extensions')

    def warn():
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=logger.name):
            found = system_settings.warn_unreadable_env(logger)
        return found, [r for r in caplog.records if r.name == logger.name]

    return monkeypatch, warn


@pytest.mark.parametrize('value', [None, '', '  ', ', ;', 'pdf', 'pdf docx', 'pdf; docx', '.pdf, .docx,'])
def test_a_readable_env_value_logs_nothing(env_warning, value):
    monkeypatch, warn = env_warning
    if value is not None:
        monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', value)
    assert warn() == (False, [])


def test_an_invalid_env_value_is_logged_once_with_its_entries(env_warning):
    monkeypatch, warn = env_warning
    monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'pdf, *.docx; ../bat tar.gz')
    found, records = warn()
    assert found is True and len(records) == 1
    assert records[0].levelno == logging.WARNING
    line = records[0].getMessage()
    assert line.startswith("ALLOWED_ATTACHMENT_EXTENSIONS has invalid entries: '*.docx', '../bat', 'tar.gz'.")
    assert 'Every new attachment is refused until the value is corrected.' in line
    assert "'pdf'" not in line
    # The same value is not logged again by this process.
    assert warn() == (True, [])
    assert warn() == (True, [])
    # Another invalid value is a new mistake.
    monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', '*.pdf')
    found, records = warn()
    assert found is True and len(records) == 1 and "'*.pdf'" in records[0].getMessage()
    # A corrected value is silent.
    monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'pdf')
    assert warn() == (False, [])
