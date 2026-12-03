from __future__ import annotations

from pathlib import Path

from syvrio.backend.infra.persistence.paths import vault_paths
from syvrio.backend.shared.paths import SyvrioPaths

from ....infra.persistence.audit import append_audit
from ....infra.persistence.database import transaction


class AuditLog:
    def __init__(self, vault: Path | SyvrioPaths):
        self.paths = vault if isinstance(vault, SyvrioPaths) else vault_paths(vault)

    def write(self, action: str, **fields) -> None:
        with transaction(self.paths) as db:
            append_audit(db, action, fields)
