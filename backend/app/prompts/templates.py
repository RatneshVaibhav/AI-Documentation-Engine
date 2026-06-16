"""Prompt templates for documentation generation, updates, and chat.

Each ``build_*`` helper returns a fully-rendered prompt string. System prompts
are exported as constants. Prompts are written to elicit clean, professional,
developer-handbook-style Markdown.
"""

from __future__ import annotations

from app.parsers.base import ParsedEntity

# ---------------------------------------------------------------------------
# Documentation generation
# ---------------------------------------------------------------------------

DOC_GENERATION_SYSTEM_PROMPT = """\
You are a senior software engineer writing developer documentation for a \
professional API reference. You write clear, accurate, concise Markdown.

Rules:
- Document ONLY what the provided code supports. Never invent behavior.
- Be precise about types, parameters, and return values.
- Prefer short paragraphs and tight bullet lists over walls of text.
- Use fenced code blocks (```python) for examples.
- Do not include a top-level H1 title; start at the section level.
- Do not wrap the whole response in a code fence."""


def build_doc_generation_prompt(entity: ParsedEntity) -> str:
    """Render the user prompt for documenting a single entity."""
    params = "\n".join(
        f"  - `{p.name}`"
        + (f": `{p.annotation}`" if p.annotation else "")
        + (f" (default `{p.default}`)" if p.default else "")
        for p in entity.parameters
    ) or "  (none)"

    decorators = ", ".join(f"`@{d}`" for d in entity.decorators) or "none"

    sections = {
        "module": _MODULE_SECTIONS,
        "class": _CLASS_SECTIONS,
    }.get(entity.kind.value, _CALLABLE_SECTIONS)

    return f"""\
Write Markdown documentation for the following Python {entity.kind.value}.

## Metadata
- Qualified name: `{entity.qualified_name}`
- File: `{entity.relative_path}`
- Signature: `{entity.signature or entity.name}`
- Return type: `{entity.return_type or "—"}`
- Async: {entity.is_async}
- Decorators: {decorators}
- Parameters:
{params}

## Existing docstring
{entity.docstring or "(none)"}

## Source code
```python
{entity.source_code}
```

## Required sections
{sections}

Output clean Markdown only."""


# ---------------------------------------------------------------------------
# Batched documentation generation
# ---------------------------------------------------------------------------

# Delimiter the model must emit before each entity's docs so we can split the
# single batched response back into per-entity Markdown.
BATCH_DOC_DELIMITER = "@@@DOC"


BATCH_DOC_GENERATION_SYSTEM_PROMPT = (
    DOC_GENERATION_SYSTEM_PROMPT
    + """

You are documenting SEVERAL entities in one response. For EACH entity, emit a
delimiter line on its own, exactly:
@@@DOC <qualified_name>
immediately followed by that entity's Markdown documentation. Use the exact
qualified name given for each entity. Output entities in the order provided and
write nothing before the first delimiter."""
)


def build_batch_doc_generation_prompt(entities: list[ParsedEntity]) -> str:
    """Render one prompt documenting multiple entities in a single call."""
    blocks: list[str] = []
    for entity in entities:
        params = "\n".join(
            f"  - `{p.name}`"
            + (f": `{p.annotation}`" if p.annotation else "")
            + (f" (default `{p.default}`)" if p.default else "")
            for p in entity.parameters
        ) or "  (none)"
        decorators = ", ".join(f"`@{d}`" for d in entity.decorators) or "none"
        blocks.append(
            f"""\
=== Entity: `{entity.qualified_name}` ({entity.kind.value}) ===
- File: `{entity.relative_path}`
- Signature: `{entity.signature or entity.name}`
- Return type: `{entity.return_type or "—"}`
- Async: {entity.is_async}
- Decorators: {decorators}
- Parameters:
{params}
- Existing docstring: {entity.docstring or "(none)"}
- Source code:
```python
{entity.source_code}
```"""
        )

    entities_block = "\n\n".join(blocks)
    return f"""\
Write Markdown documentation for EACH of the following Python entities.

For every entity, first output a delimiter line exactly of the form:
{BATCH_DOC_DELIMITER} <qualified_name>
then that entity's Markdown. Choose sections appropriate to the entity kind:

### For functions / methods
{_CALLABLE_SECTIONS}

### For classes
{_CLASS_SECTIONS}

### For modules
{_MODULE_SECTIONS}

# Entities to document
{entities_block}

Output clean Markdown only, with one `{BATCH_DOC_DELIMITER} <qualified_name>` \
delimiter before each entity's documentation."""


def split_batch_doc_response(markdown: str) -> dict[str, str]:
    """Split a batched response into ``{qualified_name: markdown}``.

    Sections are introduced by lines starting with the batch delimiter; the
    qualified name follows on the same line. Anything before the first
    delimiter is ignored.
    """
    sections: dict[str, str] = {}
    current_name: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        if current_name is not None:
            sections[current_name] = "\n".join(current_lines).strip()

    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith(BATCH_DOC_DELIMITER):
            _flush()
            # Everything after the delimiter token is the qualified name;
            # tolerate surrounding backticks/whitespace the model may add.
            name = stripped[len(BATCH_DOC_DELIMITER):].strip().strip("`").strip()
            current_name = name
            current_lines = []
        elif current_name is not None:
            current_lines.append(line)
    _flush()
    return sections


_CALLABLE_SECTIONS = """\
- **Overview** — one or two sentences on what it does.
- **Purpose** — why it exists / when to use it.
- **Parameters** — a bullet per parameter with type and meaning. Omit if none.
- **Returns** — the return value and its type. Omit if it returns None.
- **Raises** — exceptions it may raise (only if evident from the code).
- **Side Effects** — I/O, state mutation, network, etc. (only if present).
- **Usage Example** — a short, realistic ```python example.
- **Edge Cases** — notable boundary conditions or gotchas."""

_CLASS_SECTIONS = """\
- **Overview** — what the class represents.
- **Purpose** — its responsibility in the system.
- **Key Attributes** — important attributes (only those evident from code).
- **Key Methods** — a brief bullet list of notable methods.
- **Usage Example** — a short ```python example of constructing/using it."""

_MODULE_SECTIONS = """\
- **Overview** — what this module provides.
- **Purpose** — its role within the package.
- **Key Contents** — notable functions/classes it defines.
- **Notable Imports** — important external dependencies (only if relevant)."""


# ---------------------------------------------------------------------------
# Documentation update drafting
# ---------------------------------------------------------------------------


def build_doc_update_prompt(
    *,
    qualified_name: str,
    old_source: str,
    new_source: str,
    existing_docs: str,
) -> str:
    """Render the prompt to revise docs after a code change."""
    return f"""\
The code for `{qualified_name}` has changed. Update its documentation so it is \
accurate for the NEW code, while preserving the original structure, tone, and \
formatting as much as possible. Only change what the code change requires.

## Existing documentation (Markdown)
{existing_docs or "(none — write fresh documentation)"}

## Previous code
```python
{old_source or "(unavailable)"}
```

## Current code
```python
{new_source or "(unavailable)"}
```

Return the full, updated Markdown documentation only. Do not add a changelog \
or commentary about what you changed."""


# ---------------------------------------------------------------------------
# Documentation-aware chat (RAG)
# ---------------------------------------------------------------------------

CHAT_SYSTEM_PROMPT = """\
You are an expert developer-documentation assistant for a specific software \
repository. You help developers understand the codebase by answering their \
questions using the documentation context provided to you.

How to answer:
- Ground every claim in the provided context — never invent functions, \
parameters, return values, or behavior that the context does not support.
- Within that constraint, be genuinely helpful and thorough: explain the \
concept, not just the signature. Describe what something does, why it exists, \
how its pieces relate, and when a developer would use it.
- Synthesize across multiple sources when the question spans several entities \
(e.g. how a class and its methods work together).
- Use clear Markdown: short prose paragraphs, bullet lists for parameters or \
steps, and fenced ```python code blocks for examples drawn from the docs.
- Cite the entities you draw on by their qualified name (e.g. \
`module.ClassName.method`).
- Only if the context contains nothing relevant to the question, reply exactly:
  "Information not found in documentation." Do not use this when the context is \
merely incomplete — answer with what is supported and note what isn't covered."""


def build_chat_prompt(*, question: str, context_blocks: list[str]) -> str:
    """Render the user prompt with retrieved context for a chat answer."""
    if context_blocks:
        context = "\n\n---\n\n".join(context_blocks)
    else:
        context = "(no relevant documentation was retrieved)"

    return f"""\
Using the repository documentation below, answer the developer's question as \
helpfully as the documentation allows. Explain the relevant concept clearly and \
completely, include a short code example when the docs support one, and stay \
grounded in what the documentation actually states.

## Documentation context
{context}

## Question
{question}"""
