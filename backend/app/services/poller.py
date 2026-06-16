"""Background repository poller.

Periodically checks each ready repository's remote HEAD and, when it has
advanced past the last commit we processed, pulls the new commits and re-runs
change detection — turning the engine into a "monitor the repo and keep docs
honest automatically" system without requiring a GitHub webhook.

The poll cycle is intentionally cheap when nothing changed: it uses
``git ls-remote`` (a refs-only network read) and only fetches objects + diffs
when the remote SHA differs from what we last saw.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import get_logger
from app.models import Repository
from app.models.enums import RepositoryStatus
from app.services.change_detection_service import ChangeDetectionService
from app.services.ingestion_service import IngestionService
from app.utils.git_utils import read_local_commit, remote_head

logger = get_logger("docengine.poller")


async def polling_loop(stop_event: asyncio.Event) -> None:
    """Run :func:`poll_once` on an interval until ``stop_event`` is set."""
    interval = max(15, settings.polling_interval_seconds)
    logger.info("Repository poller started (every %ds).", interval)
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break  # stop_event was set — exit cleanly
            except asyncio.TimeoutError:
                pass  # interval elapsed — run a cycle
            try:
                await asyncio.to_thread(poll_once)
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Polling cycle failed: %s", exc)
    finally:
        logger.info("Repository poller stopped.")


def poll_once() -> int:
    """Check every eligible repository once. Returns how many were re-detected.

    Runs synchronously (git + SQLAlchemy are blocking) — call it via
    ``asyncio.to_thread`` from the async loop. Each repository is handled in
    isolation so one failure never aborts the rest of the cycle.
    """
    db = SessionLocal()
    detected = 0
    try:
        repos = list(
            db.query(Repository)
            .filter(
                Repository.status == RepositoryStatus.READY.value,
                Repository.polling_enabled.is_(True),
            )
            .all()
        )
        for repo in repos:
            try:
                if _poll_repository(db, repo):
                    detected += 1
            except Exception as exc:  # pragma: no cover - defensive
                db.rollback()
                logger.warning("Polling %s failed: %s", repo.full_name, exc)
    finally:
        db.close()
    return detected


def _poll_repository(db, repo: Repository) -> bool:
    """Poll a single repository. Returns True if changes were re-detected."""
    ingestion = IngestionService(db)
    local_path = ingestion.local_working_path(repo)
    if not local_path.exists():
        return False

    upstream = remote_head(local_path, repo.default_branch)
    now = datetime.now(timezone.utc)

    # Fall back to the local HEAD as the baseline the first time we ever poll a
    # repo that predates commit tracking, so we don't flag its initial state.
    baseline = repo.last_commit_sha or read_local_commit(local_path)

    if not upstream or upstream == baseline:
        repo.last_polled_at = now
        if repo.last_commit_sha is None and baseline:
            repo.last_commit_sha = baseline
        db.commit()
        return False

    logger.info(
        "Remote advanced for %s: %s → %s — syncing and detecting.",
        repo.full_name, (baseline or "?")[:8], upstream[:8],
    )
    ingestion.sync_from_remote(repo.id)
    result = ChangeDetectionService(db).detect_changes(repo.id)

    repo.last_commit_sha = read_local_commit(local_path) or upstream
    repo.last_polled_at = now
    db.commit()
    logger.info(
        "Auto-detection for %s: %d changes, %d flags.",
        repo.full_name, len(result.get("changes", [])), result.get("flags_created", 0),
    )
    return True
