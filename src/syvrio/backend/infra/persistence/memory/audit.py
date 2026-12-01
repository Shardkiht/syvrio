from __future__ import annotations

from pathlib import Path

from syvrio.backend.domain.model.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import vault_paths

from ..audit import append_audit
from ..database import transaction


class AuditLog:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)

    def write(self, action: str, **fields) -> None:
        with transaction(self.paths) as db:
            append_audit(db, action, fields)
