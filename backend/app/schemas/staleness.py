"""Schemas for staleness flags and documentation update drafting."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import ChangeType, StalenessSeverity


class StalenessFlagRead(BaseModel):
    """A documentation staleness flag."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    repository_id: int
    entity_id: int | None = None
    qualified_name: str
    change_type: ChangeType
    severity: StalenessSeverity
    reason: str
    resolved: bool
    created_at: datetime
    # Captured code on each side of the change, so the UI can render a
    # GitHub-style code diff without an extra round trip.
    old_source: str | None = None
    new_source: str | None = None


class DraftUpdateRequest(BaseModel):
    """Request to draft an updated documentation version for a stale entity."""

    flag_id: int


class ResolveFlagRequest(BaseModel):
    """Optional payload when resolving a flag.

    When ``drafted_markdown`` is provided, it is applied as the entity's new
    documentation before the flag is resolved and the baseline advanced.
    """

    drafted_markdown: str | None = None


class DraftUpdateResponse(BaseModel):
    """A drafted documentation update with a unified diff against the original."""

    flag_id: int
    entity_id: int | None
    qualified_name: str
    original_markdown: str
    drafted_markdown: str
    unified_diff: str
    # Unified diff of the underlying source code (previous vs current), for the
    # GitHub-style "Code changes" view alongside the documentation diff.
    code_diff: str
    old_source: str | None = None
    new_source: str | None = None
    generator: str
