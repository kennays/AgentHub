"""Global pytest isolation fixtures preventing automated tests from ever polluting production logs/ or data/."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core.logging_system import LOG_MANAGER, setup_logging


@pytest.fixture(autouse=True)
def _isolate_agenthub_logs_and_data(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    sandbox_root: Path = tmp_path_factory.mktemp("agenthub_test_runtime")
    sandbox_logs = sandbox_root / "logs"
    sandbox_data = sandbox_root / "data"
    sandbox_logs.mkdir(parents=True, exist_ok=True)
    sandbox_data.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("AGENTHUB_LOG_DIR", str(sandbox_logs))
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(sandbox_data))
    monkeypatch.setenv("AGENTHUB_AUTO_INDEX_ON_STARTUP", "0")
    monkeypatch.setenv("AGENTHUB_REALTIME_WATCH", "0")
    monkeypatch.setenv("AGENTHUB_LOG_CONSOLE", "0")

    setup_logging(log_dir=sandbox_logs, force_reconfigure=True)
    yield
    LOG_MANAGER.shutdown()
