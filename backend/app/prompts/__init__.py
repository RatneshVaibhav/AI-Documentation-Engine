"""Centralized, reusable LLM prompt templates.

Keeping every prompt in one place makes prompt engineering reviewable and keeps
the service layer free of large inline strings.
"""

from app.prompts.templates import (
    BATCH_DOC_GENERATION_SYSTEM_PROMPT,
    CHAT_SYSTEM_PROMPT,
    DOC_GENERATION_SYSTEM_PROMPT,
    build_batch_doc_generation_prompt,
    build_chat_prompt,
    build_doc_generation_prompt,
    build_doc_update_prompt,
    split_batch_doc_response,
)

__all__ = [
    "BATCH_DOC_GENERATION_SYSTEM_PROMPT",
    "CHAT_SYSTEM_PROMPT",
    "DOC_GENERATION_SYSTEM_PROMPT",
    "build_batch_doc_generation_prompt",
    "build_chat_prompt",
    "build_doc_generation_prompt",
    "build_doc_update_prompt",
    "split_batch_doc_response",
]
