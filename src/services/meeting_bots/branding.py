"""What a meeting bot shows of itself: its name, its chat notice and its picture.

The name always contains a word that marks the bot as a recorder, in one of
the interface languages, so nobody in the meeting mistakes it for a person.
Teams accepts only letters, digits, spaces and - ' . _ @ in a guest's name,
so other characters are refused for a Teams meeting. The picture is the
Speakr logo on the theme background with the text "Recording for Speakr",
640x360, made by scripts/make_meeting_bot_picture.py and sent to the
provider as bytes, never as a public URL.
"""

import json
import os
import re
import unicodedata
from functools import lru_cache

MAX_NAME_LENGTH = 100

# The words that mark a bot as a recorder are listed per interface language
# in the locale files (the top-level recorderWords, separated by commas),
# which the page can read
# too, so the browser and the server apply the same rule. A word of any
# language is accepted, compared without case.
RECORDER_WORDS_KEY = 'recorderWords'


@lru_cache(maxsize=1)
def recorder_words():
    """{language: (words, ...)} from every shipped locale file."""
    from src.utils.localization import available_languages, get_locales_dir
    words = {}
    for language in available_languages():
        try:
            with open(get_locales_dir() / f'{language}.json', encoding='utf-8') as fh:
                listed = json.load(fh).get(RECORDER_WORDS_KEY)
        except (OSError, ValueError):
            listed = None
        listed = listed.split(',') if isinstance(listed, str) else []
        words[language] = tuple(w.strip() for w in listed if w.strip())
    return words


def all_recorder_words():
    return sorted({w.casefold() for listed in recorder_words().values() for w in listed})


_TEAMS_EXTRA = set(" -'._@")

PICTURE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                            'assets', 'meeting_bot_picture.png')


def has_recorder_word(name):
    folded = (name or '').casefold()
    return any(word in folded for word in all_recorder_words())


def name_error(name, platform):
    """None for a name the bot may use on platform, else the api_error code invalid_name."""
    if not isinstance(name, str):
        return 'invalid_name'
    name = name.strip()
    if not name or len(name) > MAX_NAME_LENGTH or not name.isprintable():
        return 'invalid_name'
    if any(ord(ch) > 0xFFFF for ch in name):
        return 'invalid_name'
    if not has_recorder_word(name):
        return 'invalid_name'
    if platform == 'teams' and not all(ch.isalnum() or unicodedata.category(ch).startswith('M')
                                       or ch in _TEAMS_EXTRA for ch in name):
        return 'invalid_name'
    return None


def clean_name(name):
    return re.sub(r'\s+', ' ', name.strip())


def notice_text(user, language=None):
    """The chat notice, in the user's language: "Speakr is recording this meeting for <user name>."."""
    from src.utils.localization import translate
    who = (getattr(user, 'name', None) or '').strip() or user.username
    return translate('server.meetingBot.notice', language or getattr(user, 'ui_language', None), name=who)


def picture_bytes():
    """The bot's picture as PNG bytes, or None when the file is missing."""
    try:
        with open(PICTURE_PATH, 'rb') as fh:
            return fh.read()
    except OSError:
        return None
