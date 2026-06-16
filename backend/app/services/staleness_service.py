"""Staleness service — list flags and draft updated documentation.

The drafting step takes the captured old code, new code, and existing docs, and
asks the AI to revise the documentation while preserving its structure. A
unified diff between the original and the draft is returned for the UI.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AIServiceError, NotFoundError
from app.core.logging import get_logger
from app.diffing import unified_markdown_diff
from app.models import CodeEntity, EntitySnapshot, Repository, StalenessFlag
from app.models.enums import StalenessSeverity
from app.prompts import build_doc_update_prompt
from app.prompts.templates import DOC_GENERATION_SYSTEM_PROMPT
from app.services.ai_service import ai_service
from app.services.doc_generation_service import DocGenerationService
from app.services.ingestion_service import IngestionService
from app.services.rag_service import RAGService
from app.services.snapshot_service import SnapshotService
from app.services.states import doc_states_from_tree, states_from_parsed

logger = get_logger("docengine.staleness")

# Sort order so the most urgent flags surface first.
_SEVERITY_RANK = {
    StalenessSeverity.BROKEN.value: 0,
    StalenessSeverity.POTENTIALLY_OUTDATED.value: 1,
    StalenessSeverity.REVIEW_RECOMMENDED.value: 2,
}


class StalenessService:
    """Query staleness flags and draft documentation updates."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_flags(
        self,
        *,
        repository_id: int | None = None,
        include_resolved: bool = False,
    ) -> list[StalenessFlag]:
        stmt = select(StalenessFlag)
        if repository_id is not None:
            stmt = stmt.where(StalenessFlag.repository_id == repository_id)
        if not include_resolved:
            stmt = stmt.where(StalenessFlag.resolved.is_(False))
        flags = list(self.db.scalars(stmt).all())
        flags.sort(
            key=lambda f: (_SEVERITY_RANK.get(f.severity, 99), -f.id)
        )
        return flags

    async def resolve_flag(
        self, flag_id: int, *, applied_markdown: str | None = None
    ) -> StalenessFlag:
        """Accept a flag: optionally apply the drafted doc, advance the baseline
        for the entity, and mark the flag resolved.

        Advancing the baseline is what makes resolution durable — change
        detection diffs against the baseline, so without this the next detect or
        poll cycle would simply re-raise the same flag.
        """
        flag = self.db.get(StalenessFlag, flag_id)
        if flag is None:
            raise NotFoundError(f"Staleness flag {flag_id} not found.")

        # 1. Apply the accepted documentation, if provided.
        if applied_markdown and flag.entity_id is not None:
            DocGenerationService(self.db).persist_documentation(
                flag.entity_id, applied_markdown, generator="accepted"
            )
            # Keep the chat index aligned with the updated docs.
            try:
                await RAGService(self.db).index_repository(flag.repository_id)
            except Exception as exc:  # pragma: no cover - non-fatal
                logger.warning("Re-index after accept failed: %s", exc)

        # 2. Advance the baseline so detection no longer flags this change.
        self._rebaseline_entity(flag)

        # 3. Mark resolved.
        flag.resolved = True
        self.db.commit()
        return flag

    def _rebaseline_entity(self, flag: StalenessFlag) -> None:
        """Update the baseline snapshot to accept this entity's current state.

        Replaces (or removes, for deletions) the baseline fingerprint for the
        flagged entity with the freshly-parsed current state, so a subsequent
        structural diff reports no change for it.
        """
        repo = self.db.get(Repository, flag.repository_id)
        if repo is None:
            return
        baseline = SnapshotService(self.db).latest_snapshot(flag.repository_id)
        if baseline is None:
            return

        ingestion = IngestionService(self.db)
        try:
            parsed_files, _ = ingestion.parse_local_tree(repo)
        except Exception as exc:  # pragma: no cover - working copy missing
            logger.warning("Re-baseline skipped (cannot parse working tree): %s", exc)
            return
        states = states_from_parsed(parsed_files) + doc_states_from_tree(
            ingestion.local_working_path(repo)
        )
        by_name = {s.qualified_name: s for s in states}

        # Clear the old baseline rows for this entity (and its pre-rename name).
        names = {flag.qualified_name}
        if flag.renamed_from:
            names.add(flag.renamed_from)
        for es in self.db.scalars(
            select(EntitySnapshot).where(
                EntitySnapshot.snapshot_id == baseline.id,
                EntitySnapshot.qualified_name.in_(names),
            )
        ).all():
            self.db.delete(es)
        self.db.flush()

        # If the entity still exists, capture its current state as the baseline.
        current = by_name.get(flag.qualified_name)
        if current is not None:
            self.db.add(
                EntitySnapshot(
                    snapshot_id=baseline.id,
                    qualified_name=current.qualified_name,
                    kind=current.kind,
                    signature=current.signature,
                    return_type=current.return_type,
                    parameters_json=current.parameters_json,
                    docstring=current.docstring,
                    source_code=current.source_code,
                    structure_hash=current.structure_hash,
                    body_hash=current.body_hash,
                )
            )
        self.db.flush()

    async def draft_update(self, flag_id: int) -> dict:
        """Draft an updated documentation version for a flagged entity."""
        flag = self.db.get(StalenessFlag, flag_id)
        if flag is None:
            raise NotFoundError(f"Staleness flag {flag_id} not found.")

        original = flag.original_doc_markdown or ""
        drafted, generator = await self._draft_markdown(flag, original)

        diff = unified_markdown_diff(original, drafted)
        code_diff = unified_markdown_diff(
            flag.old_source or "",
            flag.new_source or "",
            from_label="previous",
            to_label="current",
        )
        return {
            "flag_id": flag.id,
            "entity_id": flag.entity_id,
            "qualified_name": flag.qualified_name,
            "original_markdown": original,
            "drafted_markdown": drafted,
            "unified_diff": diff,
            "code_diff": code_diff,
            "old_source": flag.old_source,
            "new_source": flag.new_source,
            "generator": generator,
        }

    # --- internals ---------------------------------------------------------

    async def _draft_markdown(self, flag: StalenessFlag, original: str) -> tuple[str, str]:
        if not ai_service.enabled:
            return self._fallback_draft(flag, original), "fallback"

        prompt = build_doc_update_prompt(
            qualified_name=flag.qualified_name,
            old_source=flag.old_source or "",
            new_source=flag.new_source or "",
            existing_docs=original,
        )
        try:
            drafted = await ai_service.complete(
                system=DOC_GENERATION_SYSTEM_PROMPT,
                user=prompt,
                temperature=0.2,
                max_tokens=1400,
            )
            return drafted, "ai"
        except AIServiceError:
            return self._fallback_draft(flag, original), "fallback"

    def _fallback_draft(self, flag: StalenessFlag, original: str) -> str:
        """Deterministic draft when AI is unavailable.

        Annotates the existing documentation with a clear, actionable note about
        what changed, so reviewers still get useful guidance offline.
        """
        note = (
            f"> ⚠️ **Documentation may be stale** — {flag.reason}\n>\n"
            f"> Detected change: `{flag.change_type}` "
            f"(severity **{flag.severity}**).\n"
        )
        body = original or f"## `{flag.qualified_name}`\n\n_No previous documentation existed._"
        snippet = ""
        if flag.new_source:
            snippet = f"\n\n### Current source\n\n```python\n{flag.new_source}\n```\n"
        return f"{note}\n{body}{snippet}"
