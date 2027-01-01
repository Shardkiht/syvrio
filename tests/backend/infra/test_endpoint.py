from __future__ import annotations

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.system import endpoint


def test_connect_rechecks_discovery_after_child_exits_early(tmp_path, monkeypatch):
    paths = SyvrioPaths(tmp_path / "vault", tmp_path / "runtime", tmp_path / "config.toml")
    (tmp_path / "runtime" / "locks").mkdir(parents=True)
    results = iter([None, None, None, ("http://127.0.0.1:8765", "token")])

    def discover(_paths):
        return next(results)

    class Child:
        def poll(self):
            return 1

    monkeypatch.setattr(endpoint, "discover", discover)
    monkeypatch.setattr(endpoint.subprocess, "Popen", lambda *args, **kwargs: Child())
    assert endpoint.connect(paths) == ("http://127.0.0.1:8765", "token")
