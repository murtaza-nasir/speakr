#!/usr/bin/env python3
"""Check the speaker model of an image: the package, the file and one embedding.

    docker exec <container> python scripts/check_speaker_model.py

The local speaker embeddings (src/services/local_voice_embeddings.py) need
the sherpa-onnx package and the CAM++ model file, which the Dockerfile puts
into every image. This runs what the worker runs, on the bundled test clip:
the SHA-256 of the file, the load of the model, the decode with FFmpeg and
one embedding. It reads no setting and no database, so the switch of the
feature stays as it is. The image smoke jobs of the workflows call it.

Exit status 0 when the embedding has the expected size, else 1 with the cause.
"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    from flask import Flask

    from src.services import local_voice_embeddings as local
    from src.services import voice_profiles
    from src.services.voice_embedding_check import CANARY_PATH

    path = local.model_path()
    found, cause = local._installation_state(path)
    if found != local.STATE_ACTIVE:
        print(f'speaker model: {cause}')
        return 1
    model = local._extractor(path)
    if model is None:
        print(f'speaker model: the file at {path} could not be loaded')
        return 1

    class Job:
        def check_cancel(self):
            pass

        def detail(self, stage_detail):
            pass

    # The clip is 12 seconds of one voice; the speech minimum of a profile is higher.
    voice_profiles.MIN_SPEECH_SECONDS = 10
    turn = SimpleNamespace(speaker='SPEAKER_00', start_time=0.0, end_time=12.0)
    with Flask('check_speaker_model').app_context():
        vectors = local._extract(model, CANARY_PATH, [turn], Job())
    vector = vectors.get('SPEAKER_00') or []
    if len(vector) != local.DIMENSION:
        print(f'speaker model: no embedding for the test clip ({len(vector)} values)')
        return 1
    print(f'speaker model: {path} gives an embedding of {len(vector)} dimensions')
    return 0


if __name__ == '__main__':
    sys.exit(main())
