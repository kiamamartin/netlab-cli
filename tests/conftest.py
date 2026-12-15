"""Shared test guards.

Interactive commands now auto-save the live state when a session ends, so any
test that runs ``start``/``console``/``resume`` would otherwise write
``~/.local/share/netlab/sessions/*.json`` on the developer's machine as a
side effect. This autouse fixture points ``NETLAB_SESSIONS_DIR`` at a
per-test temp directory; fixtures that need to inspect the directory (e.g.
``sessions_dir`` in the persistence tests) override it with their own
``tmp_path`` — both use the same function-scoped ``monkeypatch``, and the
explicit ``setenv`` runs after the autouse default.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_sessions_dir(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "NETLAB_SESSIONS_DIR", str(tmp_path_factory.mktemp("sessions"))
    )
