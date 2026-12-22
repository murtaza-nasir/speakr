"""Environment-reload helper for the embedding tests.

Moved verbatim out of tests/test_embedding_api_mode.py so importing tests no
longer depend on that test module.
"""
import importlib
import os
def reload_with_env(**env):
    """Reload the embeddings module with the requested env overrides."""
    keys = list(env.keys()) + [
        "EMBEDDING_MODEL", "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY", "EMBEDDING_DIMENSIONS",
    ]
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        for k, v in env.items():
            if v is not None:
                os.environ[k] = v
        import src.services.embeddings as emb
        importlib.reload(emb)
        return emb
    finally:
        # Restore env so later tests see a clean slate, then reload again.
        for k in keys:
            os.environ.pop(k, None)
            if saved[k] is not None:
                os.environ[k] = saved[k]
