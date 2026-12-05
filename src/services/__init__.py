"""
Service layer for business logic.
"""

from .embeddings import (basic_text_search_chunks, chunk_transcription,
                         deserialize_embedding, generate_embeddings,
                         get_accessible_recording_ids, get_embedding_model,
                         process_recording_chunks, semantic_search_chunks,
                         semantic_search_chunks_many,
                         serialize_embedding)
from .document import process_markdown_to_docx
# chat_client is not imported: llm resolves it per call (module __getattr__),
# and importing it here would build a client at import time and freeze it.
from .llm import (call_chat_completion, call_llm_completion,
                  call_translation_completion,
                  format_api_error_message, is_gpt5_model, is_using_openai_api)
from .retention import (get_retention_days_for_recording,
                        is_recording_exempt_from_deletion, process_auto_deletion)

__all__ = [
    # Embedding services
    'get_embedding_model',
    'chunk_transcription',
    'generate_embeddings',
    'serialize_embedding',
    'deserialize_embedding',
    'get_accessible_recording_ids',
    'process_recording_chunks',
    'basic_text_search_chunks',
    'semantic_search_chunks',
    'semantic_search_chunks_many',
    # LLM services
    'is_gpt5_model',
    'is_using_openai_api',
    'call_llm_completion',
    'call_chat_completion',
    'call_translation_completion',
    'format_api_error_message',
    # Document services
    'process_markdown_to_docx',
    # Retention services
    'is_recording_exempt_from_deletion',
    'get_retention_days_for_recording',
    'process_auto_deletion',
]
