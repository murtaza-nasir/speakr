"""
Speaker Embedding Matcher Service.

This service handles voice embedding comparison and matching for speaker identification.
It provides functions to:
- Serialize/deserialize speaker embeddings for database storage
- Calculate cosine similarity between voice embeddings
- Find matching speakers based on voice similarity
- Update speaker profiles with new embeddings
- Calculate confidence scores for speaker profiles

Uses 256-dimensional embeddings from WhisperX diarization.
"""

import json
import logging
import numpy as np
from datetime import datetime
from src.database import db
from src.models import Speaker

logger = logging.getLogger(__name__)


def serialize_embedding(embedding_array):
    """
    Convert numpy array or list to binary for database storage.

    Args:
        embedding_array: numpy array or list of floats (256 dimensions)

    Returns:
        bytes: Binary representation (1,024 bytes for 256 × float32)
    """
    return np.array(embedding_array, dtype=np.float32).tobytes()


def deserialize_embedding(binary_data):
    """
    Convert binary data back to numpy array.

    Args:
        binary_data: bytes from database (1,024 bytes)

    Returns:
        numpy.ndarray: 256-dimensional float32 array
    """
    return np.frombuffer(binary_data, dtype=np.float32)


def find_matching_speakers(target_embedding, user_id, threshold=0.70, space_id=None):
    """
    Find speakers matching a target voice embedding for a specific user.

    Kept for callers of the original API. Matching itself lives in
    services/voice_profiles.py: each person is compared through their voice
    variants (the closest counts), only within one embedding space.

    Returns:
        list: [{'speaker_id', 'name', 'similarity' (percent), 'confidence',
                'embedding_count', 'variant_count'}], best first
    """
    from src.services.voice_profiles import find_matches
    return find_matches(target_embedding, user_id, space_id=space_id, threshold=threshold)


# Threshold mapping for auto-labelling
AUTO_LABEL_THRESHOLDS = {
    'low': 0.3,      # Aggressive, may have more false positives
    'medium': 0.6,   # Default, balanced approach
    'high': 0.8      # Only auto-label well-established speakers
}

# Base similarity threshold for finding matches (70%)
BASE_SIMILARITY_THRESHOLD = 0.70

# Ambiguity threshold: if top 2 matches are within 5% similarity, skip
AMBIGUITY_MARGIN = 0.05


def apply_auto_speaker_labels(recording, user):
    """
    Match a new recording's speakers against the user's voice profiles.

    Returns {SPEAKER_XX: name}. One person per label and one label per
    person; labels with too little speech, and labels whose two best
    candidates are nearly tied, are left alone. The threshold is the user's
    low / medium / high setting, calibrated to the embedding space once it
    has enough samples (services/voice_profiles.py).
    """
    if not user.auto_speaker_labelling or not recording.speaker_embeddings:
        return {}
    from src.services.voice_profiles import auto_label_map, auto_label_threshold
    threshold = auto_label_threshold(user.auto_speaker_labelling_threshold or 'medium',
                                     recording.speaker_embeddings_space_id)
    return auto_label_map(recording, user, threshold)


def apply_speaker_names_to_transcription(recording, speaker_map):
    """
    Apply speaker name mappings to a recording's transcription.

    This function updates the transcription JSON by replacing generic speaker
    labels (SPEAKER_00, SPEAKER_01, etc.) with actual speaker names, and
    updates the recording's participants list.

    Args:
        recording: Recording model instance with transcription
        speaker_map: Dict mapping {SPEAKER_XX: speaker_name}

    Returns:
        bool: True if changes were made, False otherwise
    """
    import logging
    logger = logging.getLogger(__name__)

    # Only real names are applied: a diarization label is not a name.
    from src.utils.speaker_labels import clip_speaker_name, is_real_speaker_name
    speaker_map = {label: clip_speaker_name(name) for label, name in (speaker_map or {}).items()
                   if is_real_speaker_name(name)}

    if not speaker_map or not recording.transcription:
        logger.warning(f"Auto-label: No speaker_map or transcription (map={bool(speaker_map)}, trans={bool(recording.transcription)})")
        return False

    try:
        # Parse transcription as JSON array: [{speaker, sentence, start_time, end_time}, ...]
        segments = json.loads(recording.transcription)
    except (json.JSONDecodeError, TypeError) as e:
        logger.warning(f"Auto-label: Failed to parse transcription as JSON: {e}")
        return False

    if not isinstance(segments, list) or not segments:
        logger.warning(f"Auto-label: Transcription not in expected array format")
        return False

    # Track which speakers were renamed
    renamed_speakers = set()

    # Update speaker labels in segments
    for segment in segments:
        if 'speaker' in segment and segment['speaker'] in speaker_map:
            segment['speaker'] = speaker_map[segment['speaker']]
            renamed_speakers.add(segment['speaker'])

    if not renamed_speakers:
        logger.warning(f"Auto-label: No speakers matched in segments")
        return False

    logger.info(f"Auto-label: Applied names to {len(renamed_speakers)} speakers")

    # Participants: real names only, never leftover SPEAKER_XX labels
    from src.services.speaker import participants_from_segments
    recording.participants = participants_from_segments(segments)

    # Save updated transcription
    recording.transcription = json.dumps(segments, ensure_ascii=False)
    db.session.commit()

    return True


def update_speaker_profiles_from_recording(recording, speaker_map, user):
    """
    Train voice profiles from auto-applied labels.

    Samples from auto-labelling carry half the weight of names a person
    confirmed, and confirming or correcting the name later in the speaker
    dialog replaces them.

    Returns:
        int: Number of speaker profiles updated
    """
    if not speaker_map or not recording.speaker_embeddings:
        return 0
    from src.services.voice_profiles import apply_names_to_profiles
    stats = apply_names_to_profiles(recording, dict(speaker_map), None, user, source='auto')
    names = list(set(speaker_map.values()))
    if names:
        now = datetime.utcnow()
        speakers = Speaker.query.filter(
            Speaker.user_id == user.id,
            Speaker.name.in_(names),
        ).all()
        for speaker in speakers:
            speaker.use_count = (speaker.use_count or 0) + 1
            speaker.last_used = now
    db.session.commit()
    return stats['stored']
