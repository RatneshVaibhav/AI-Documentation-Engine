"""Repository read service — listings, detail, file tree, entities.

Read-only helpers used by the routers to keep query logic out of the HTTP layer.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.core.logging import get_logger
from app.models import (
    CodeEntity,
    Documentation,
    EntitySnapshot,
    Repository,
    Snapshot,
    SourceFile,
    StalenessFlag,
)
from app.rag.vector_store import vector_store
from app.schemas.repository import FileTreeNode

logger = get_logger("docengine.repository")


class RepositoryService:
    """Query repositories, their files, entities, and file tree."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_repositories(self) -> list[Repository]:
        return list(
            self.db.scalars(select(Repository).order_by(Repository.id.desc())).all()
        )

    def get_repository(self, repository_id: int) -> Repository:
        repo = self.db.get(Repository, repository_id)
        if repo is None:
            raise NotFoundError(f"Repository {repository_id} not found.")
        return repo

    def delete_repository(self, repository_id: int) -> None:
        """Remove a repository and everything derived from it.

        Tears down, in order: the RAG vector collection, the on-disk git clone
        and generated docs, then all database rows (flags, snapshots,
        documentation, entities, files, and the repository itself). We delete
        child rows explicitly because SQLite is not running with foreign-key
        enforcement, so DB-level ON DELETE CASCADE would not fire.
        """
        repo = self.get_repository(repository_id)

        # 1. Drop the per-repo vector collection (RAG / AI chat context).
        try:
            vector_store.reset_repository(repository_id)
        except Exception as exc:  # never block deletion on vector cleanup
            logger.warning("Vector cleanup failed for repo %d: %s", repository_id, exc)

        # 2. Remove the on-disk git clone and the generated docs mirror.
        clone_path = Path(repo.local_path) if repo.local_path else (
            settings.repositories_path / f"repo_{repository_id}"
        )
        docs_path = settings.docs_storage_path / f"repo_{repository_id}"
        for path in (clone_path, docs_path):
            try:
                if path.exists():
                    shutil.rmtree(path, ignore_errors=True)
            except Exception as exc:
                logger.warning("Disk cleanup failed for %s: %s", path, exc)

        # 3. Delete database rows, children first to satisfy FK constraints.
        snapshot_ids = self.db.scalars(
            select(Snapshot.id).where(Snapshot.repository_id == repository_id)
        ).all()
        if snapshot_ids:
            self.db.execute(
                delete(EntitySnapshot).where(EntitySnapshot.snapshot_id.in_(snapshot_ids))
            )
        self.db.execute(delete(Snapshot).where(Snapshot.repository_id == repository_id))
        self.db.execute(
            delete(StalenessFlag).where(StalenessFlag.repository_id == repository_id)
        )
        self.db.execute(
            delete(Documentation).where(Documentation.repository_id == repository_id)
        )
        self.db.execute(delete(CodeEntity).where(CodeEntity.repository_id == repository_id))
        self.db.execute(delete(SourceFile).where(SourceFile.repository_id == repository_id))
        self.db.execute(delete(Repository).where(Repository.id == repository_id))
        self.db.commit()
        logger.info("Deleted repository %d and all derived data.", repository_id)

    def list_files(self, repository_id: int) -> list[SourceFile]:
        self.get_repository(repository_id)
        return list(
            self.db.scalars(
                select(SourceFile)
                .where(SourceFile.repository_id == repository_id)
                .order_by(SourceFile.relative_path)
            ).all()
        )

    def list_entities(
        self, repository_id: int, *, file_id: int | None = None
    ) -> list[CodeEntity]:
        self.get_repository(repository_id)
        stmt = select(CodeEntity).where(CodeEntity.repository_id == repository_id)
        if file_id is not None:
            stmt = stmt.where(CodeEntity.source_file_id == file_id)
        return list(self.db.scalars(stmt.order_by(CodeEntity.relative_path, CodeEntity.line_start)).all())

    def get_entity(self, entity_id: int) -> CodeEntity:
        entity = self.db.get(CodeEntity, entity_id)
        if entity is None:
            raise NotFoundError(f"Entity {entity_id} not found.")
        return entity

    def build_file_tree(self, repository_id: int) -> list[FileTreeNode]:
        """Build a nested directory/file tree with per-file entity counts."""
        files = self.list_files(repository_id)

        # Count entities per file (excluding the module entity itself).
        counts: dict[int, int] = {}
        for entity in self.list_entities(repository_id):
            if entity.kind != "module":
                counts[entity.source_file_id] = counts.get(entity.source_file_id, 0) + 1

        root: dict[str, dict] = {}
        for f in files:
            parts = f.relative_path.split("/")
            cursor = root
            for i, part in enumerate(parts):
                is_file = i == len(parts) - 1
                node = cursor.setdefault(
                    part,
                    {
                        "name": part,
                        "path": "/".join(parts[: i + 1]),
                        "type": "file" if is_file else "dir",
                        "file_id": f.id if is_file else None,
                        "entity_count": counts.get(f.id, 0) if is_file else 0,
                        "children": {},
                    },
                )
                cursor = node["children"]

        return _to_nodes(root)


def _to_nodes(level: dict[str, dict]) -> list[FileTreeNode]:
    """Convert the nested dict structure into sorted FileTreeNode objects."""
    nodes: list[FileTreeNode] = []
    for entry in level.values():
        children = _to_nodes(entry["children"]) if entry["children"] else []
        nodes.append(
            FileTreeNode(
                name=entry["name"],
                path=entry["path"],
                type=entry["type"],
                file_id=entry["file_id"],
                entity_count=entry["entity_count"],
                children=children,
            )
        )
    # Directories first, then files; alphabetical within each group.
    nodes.sort(key=lambda n: (n.type != "dir", n.name.lower()))
    return nodes
