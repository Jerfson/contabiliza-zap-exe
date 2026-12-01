"""Tests for single-instance IPC activation in app.desktop."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from app.desktop import _SingleInstanceServer, _try_activate_existing_instance


def test_single_instance_activates_running_server(tmp_path: Path) -> None:
    ipc_path = tmp_path / "desktop_ipc.json"
    shown = threading.Event()

    server = _SingleInstanceServer(ipc_path, on_show=shown.set)
    try:
        assert ipc_path.is_file()
        assert _try_activate_existing_instance(ipc_path) is True
        assert shown.wait(timeout=2.0)
    finally:
        server.close()

    assert not ipc_path.exists()


def test_single_instance_handles_stale_or_missing_ipc(tmp_path: Path) -> None:
    ipc_path = tmp_path / "desktop_ipc.json"
    assert _try_activate_existing_instance(ipc_path) is False

    ipc_path.write_text(json.dumps({"port": 1, "token": "stale"}), encoding="utf-8")
    assert _try_activate_existing_instance(ipc_path, timeout_s=0.3) is False
