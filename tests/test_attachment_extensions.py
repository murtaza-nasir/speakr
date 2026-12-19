"""The allow-list of attachment extensions, read on its own.

These cases do not open the database. The upload and the admin save are
covered with the recording fixtures, which restore the rows they change.
"""

import pytest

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
])
def test_a_readable_list_is_normalized(raw, normalized):
    text, extensions, invalid = _tokens(raw)
    assert invalid == ()
    assert text == normalized
    assert extensions == (tuple(normalized.split(',')) if normalized else ())


@pytest.mark.parametrize('raw, bad', [
    ('doc, docx; zip, ../bat', ('docx; zip', '../bat')),
    ('doc,', ('',)),
    ('doc, ,docx', ('',)),
    ('tar.gz', ('tar.gz',)),
    ('doc docx', ('doc docx',)),
    ('../bat', ('../bat',)),
    ('.', ('.',)),
    ('doc,.exe!', ('.exe!',)),
    ('a' * 17, ('a' * 17,)),
    ('文档', ('文档',)),
    ('doc,.tar.gz', ('.tar.gz',)),
])
def test_one_bad_token_rejects_the_whole_list(raw, bad):
    text, extensions, invalid = _tokens(raw)
    assert text is None and extensions == () and invalid == bad
    with pytest.raises(Exception) as caught:
        clean('allowed_attachment_extensions', raw)
    assert caught.value.code == 'invalid_attachment_extensions'
    for token in bad:
        assert (token if token else '""') in caught.value.params['extensions']


def test_a_valid_list_is_what_the_admin_save_stores():
    assert clean('allowed_attachment_extensions', 'doc, docx') == 'doc,docx'
    assert clean('allowed_attachment_extensions', '   ') is None
    assert clean('allowed_attachment_extensions', '') is None
