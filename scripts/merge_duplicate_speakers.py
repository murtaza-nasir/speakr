#!/usr/bin/env python3
"""Merge saved speakers of one user that have the same name.

In v0.12.7 and earlier, a saved speaker whose name has a capital letter
outside ASCII ("Иван", "Élodie", "Östen") was not found by its own name on
SQLite (#837). Each save of that name in a recording made another speaker, so a
user can have several speakers with one name. Speakr now finds the first of
them, and the others stay in the speaker list until they are merged.

This command merges them. For each user, the saved speakers are grouped by
their name without surrounding spaces and without regard to case, exactly as
the speaker lookup compares names ("John Smith" and "john smith" are one
name too). In a group of two or more, one speaker is kept: the one with the
most voice samples, then the highest use count, then the lowest id. The
others are merged into it with the same function as **Merge speakers** in
Speaker Management: their voice samples and snippets move to the kept
speaker, the use counts are added, the recordings show the name of the kept
speaker, and the other speakers are deleted.

Speakers of different users are never merged. Diarization labels
(SPEAKER_00, "Speaker 1") are never touched.

Without --apply nothing is changed: the command prints what it would merge.

    docker compose exec app python scripts/merge_duplicate_speakers.py
    docker compose exec app python scripts/merge_duplicate_speakers.py --user alice
    docker compose exec app python scripts/merge_duplicate_speakers.py --apply

Back up the database before --apply (docs/getting-started/installation.md,
"Backup Strategy"). A merge cannot be undone.

The command works on the database of the instance (SQLALCHEMY_DATABASE_URI),
SQLite or PostgreSQL, and can run while Speakr is running. The output holds
user names, speaker names, ids and counts.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description='Merge saved speakers of one user that have the same name. '
                    'Prints the plan and changes nothing unless --apply is given.')
    p.add_argument('--apply', action='store_true',
                   help='Merge the speakers. Back up the database first; a merge cannot be undone.')
    p.add_argument('--user', metavar='ID_OR_USERNAME',
                   help='Only the speakers of this user (a user id or a username)')
    return p.parse_args(argv)


def _import_app():
    """Import the Flask app without starting any background work (see
    scripts/clean_unreferenced_files.py): the command runs next to a live
    server and must not take over its job queue or its schedulers."""
    if 'src.app' in sys.modules:
        return sys.modules['src.app'].app
    previous = os.environ.get('SPEAKR_SKIP_BACKGROUND_TASKS')
    os.environ['SPEAKR_SKIP_BACKGROUND_TASKS'] = 'true'
    try:
        from src.app import app
    finally:
        if previous is None:
            os.environ.pop('SPEAKR_SKIP_BACKGROUND_TASKS', None)
        else:
            os.environ['SPEAKR_SKIP_BACKGROUND_TASKS'] = previous
    return app


def find_users(selector=None):
    """The users to look at, by id: all of them, or the one --user names."""
    from src.database import db
    from src.models import User
    from src.utils.search import text_equals
    if selector is None:
        return User.query.order_by(User.id).all()
    selector = str(selector).strip()
    user = None
    if selector.isdigit():
        user = db.session.get(User, int(selector))
    if user is None:
        user = (User.query.filter(User.username == selector).first()
                or User.query.filter(text_equals(User.username, selector)).first())
    if user is None:
        raise SystemExit(f'No such user: {selector}')
    return [user]


def plan_user(user):
    """The groups of same-named speakers of one user.

    Each group is a list of dicts (id, name, samples, use_count), the speaker
    to keep first. Only groups of two or more are returned, in the order of
    the kept speaker's id.
    """
    from sqlalchemy import func
    from src.database import db
    from src.models import Speaker, SpeakerVoiceSample
    from src.utils.search import text_key
    from src.utils.speaker_labels import is_generic_speaker_label

    samples = dict(db.session.query(SpeakerVoiceSample.speaker_id, func.count(SpeakerVoiceSample.id))
                   .filter(SpeakerVoiceSample.user_id == user.id)
                   .group_by(SpeakerVoiceSample.speaker_id))
    rows = (db.session.query(Speaker.id, Speaker.name, Speaker.use_count, Speaker.embedding_count,
                             Speaker.average_embedding.isnot(None), text_key(func.trim(Speaker.name)))
            .filter(Speaker.user_id == user.id).order_by(Speaker.id))
    groups = {}
    for speaker_id, name, use_count, embedding_count, has_average, key in rows:
        if not name or not name.strip() or not key or is_generic_speaker_label(name):
            continue
        count = samples.get(speaker_id, 0)
        if not count and has_average:
            # A voice profile from before samples existed; the merge writes
            # it out as a sample.
            count = max(int(embedding_count or 0), 1)
        groups.setdefault(key, []).append(
            {'id': speaker_id, 'name': name, 'samples': count, 'use_count': int(use_count or 0)})
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda s: (-s['samples'], -s['use_count'], s['id']))
        out.append(members)
    out.sort(key=lambda members: members[0]['id'])
    return out


def _describe(speaker):
    samples = speaker['samples']
    uses = speaker['use_count']
    return (f"speaker {speaker['id']} \"{speaker['name']}\" "
            f"({samples} voice {'sample' if samples == 1 else 'samples'}, "
            f"used {uses} {'time' if uses == 1 else 'times'})")


def run(args, out=print):
    """Print the plan and, with --apply, merge. Returns the exit code."""
    from src.database import db
    from src.services.speaker_merge import merge_speakers

    if args.apply:
        out('Merging saved speakers that have the same name.')
    else:
        out('Saved speakers that have the same name, dry run. Nothing is changed.')
    groups_found = speakers_merged = failures = 0
    for user in find_users(args.user):
        groups = plan_user(user)
        if not groups:
            continue
        user_id, username = user.id, user.username
        out('')
        out(f'User {user_id} ({username}):')
        for members in groups:
            keep, others = members[0], members[1:]
            groups_found += 1
            out(f'  Keep {_describe(keep)}')
            for other in others:
                out(f"    {'merge' if args.apply else 'would merge'} {_describe(other)}")
            if not args.apply:
                speakers_merged += len(others)
                continue
            try:
                merged = merge_speakers(keep['id'], [o['id'] for o in others], user_id)
                speakers_merged += len(others)
                recordings = getattr(merged, 'recordings_updated', 0)
                out(f"    merged: {merged.embedding_count or 0} voice "
                    f"{'sample' if (merged.embedding_count or 0) == 1 else 'samples'}, "
                    f"used {merged.use_count} times, "
                    f"{recordings} {'recording' if recordings == 1 else 'recordings'} updated")
            except Exception as exc:
                db.session.rollback()
                failures += 1
                out(f'    FAILED, nothing of this group was changed: {type(exc).__name__}: {exc}')

    out('')
    if not groups_found:
        out('No user has two saved speakers with the same name.')
        return 0
    if args.apply:
        out(f"Merged {speakers_merged} {'speaker' if speakers_merged == 1 else 'speakers'} "
            f"in {groups_found - failures} {'group' if groups_found - failures == 1 else 'groups'}.")
        if failures:
            out('1 group failed and was left as it was.' if failures == 1
                else f'{failures} groups failed and were left as they were.')
            return 1
        return 0
    out(f"{speakers_merged} {'speaker' if speakers_merged == 1 else 'speakers'} "
        f"in {groups_found} {'group' if groups_found == 1 else 'groups'} would be merged.")
    out('Back up the database, then run the command again with --apply. A merge cannot be undone.')
    return 0


def main(argv=None, out=print):
    args = parse_args(argv)
    app = _import_app()
    with app.app_context():
        return run(args, out=out)


if __name__ == '__main__':
    sys.exit(main())
