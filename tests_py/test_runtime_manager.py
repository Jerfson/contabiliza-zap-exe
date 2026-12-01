"""Tests for LocalRuntimeManager secret provisioning and lifecycle."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.core.db import open_database
from app.services.crypto import is_encrypted
from app.services.runtime_manager import LocalRuntimeManager, provision_local_secrets
from app.services.settings import get_raw_settings


def test_provision_local_secrets_generates_strong_encrypted_keys() -> None:
    db = open_database(":memory:")
    creds = provision_local_secrets(db, evo_port=8080)

    assert len(creds["pg_password"]) >= 20
    assert len(creds["evolution_api_key"]) >= 32
    assert len(creds["evolution_webhook_secret"]) >= 20

    # Verify DB stores encrypted values
    rows = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM app_settings").fetchall()}
    assert is_encrypted(rows["local_pg_password"])
    assert is_encrypted(rows["evolution_api_key"])
    assert is_encrypted(rows["evolution_webhook_secret"])
    assert rows["evolution_url"] == "http://127.0.0.1:8080"
    assert rows["provider_mode"] == "evolution"

    # Calling again preserves existing credentials
    creds_again = provision_local_secrets(db, evo_port=8080)
    assert creds_again == creds

    raw = get_raw_settings(db)
    assert raw["evolution_api_key"] == creds["evolution_api_key"]
    assert raw["evolution_webhook_secret"] == creds["evolution_webhook_secret"]


def test_runtime_manager_no_runtime_returns_external_or_dev(tmp_path: Path) -> None:
    db = open_database(":memory:")
    mgr = LocalRuntimeManager(runtime_dir=tmp_path / "missing_runtime", state_dir=tmp_path / "state")
    assert mgr.has_local_runtime() is False
    result = mgr.start(db)
    assert result["status"] == "external_or_dev"


def test_runtime_manager_stop_terminates_processes(tmp_path: Path, monkeypatch) -> None:
    mgr = LocalRuntimeManager(runtime_dir=tmp_path / "rt", state_dir=tmp_path / "st")
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    mgr._evo_proc = fake_proc
    mgr._pg_started = True
    (tmp_path / "rt" / "pgsql" / "bin").mkdir(parents=True)
    (tmp_path / "rt" / "pgsql" / "bin" / "pg_ctl.exe").write_text("", encoding="utf-8")
    (tmp_path / "st" / "pgsql_data").mkdir(parents=True)

    run_calls = []
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: run_calls.append(args[0]))

    mgr.stop()
    fake_proc.terminate.assert_called_once()
    assert mgr._evo_proc is None
    assert mgr._pg_started is False
    assert len(run_calls) == 1
    assert "stop" in run_calls[0]


def test_runtime_manager_start_runs_prisma_db_push_before_evolution(tmp_path: Path, monkeypatch) -> None:
    db = open_database(":memory:")
    rt = tmp_path / "rt"
    (rt / "node").mkdir(parents=True)
    (rt / "node" / "node.exe").write_text("", encoding="utf-8")
    (rt / "pgsql" / "bin").mkdir(parents=True)
    (rt / "pgsql" / "bin" / "pg_ctl.exe").write_text("", encoding="utf-8")
    (rt / "evolution-api" / "dist").mkdir(parents=True)
    (rt / "evolution-api" / "dist" / "main.js").write_text("", encoding="utf-8")
    (rt / "evolution-api" / "node_modules" / "prisma" / "build").mkdir(parents=True)
    (rt / "evolution-api" / "node_modules" / "prisma" / "build" / "index.js").write_text("", encoding="utf-8")
    (rt / "evolution-api" / "prisma").mkdir(parents=True)
    (rt / "evolution-api" / "prisma" / "postgresql-schema.prisma").write_text("", encoding="utf-8")

    mgr = LocalRuntimeManager(runtime_dir=rt, state_dir=tmp_path / "st")
    events: list[tuple[str, list[str]]] = []
    popen_envs: list[dict[str, str]] = []

    monkeypatch.setattr(mgr, "_start_postgres", lambda _pw: 55432)
    monkeypatch.setattr("app.services.runtime_manager.find_available_port", lambda p, host="127.0.0.1": p)
    monkeypatch.setattr("app.services.runtime_manager._wait_for_http", lambda _url, _t: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kwargs: events.append(("run", [str(c) for c in cmd])),
    )
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda cmd, **kwargs: (
            events.append(("popen", [str(c) for c in cmd])),
            popen_envs.append(kwargs.get("env") or {}),
        )
        and MagicMock(),
    )

    result = mgr.start(db)
    assert result["status"] == "running"
    assert len(events) == 2
    assert events[0][0] == "run"
    assert "db" in events[0][1] and "push" in events[0][1]
    assert events[1][0] == "popen"
    assert events[1][1][1] == "dist/main.js"
    assert popen_envs[0].get("DATABASE_SAVE_DATA_INSTANCE") == "true"


def test_start_postgres_stops_orphaned_instance_before_start(tmp_path: Path, monkeypatch) -> None:
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "pgsql" / "bin").mkdir(parents=True)
    pg_data = tmp_path / "pgsql_data"
    pg_data.mkdir(parents=True)
    (pg_data / "PG_VERSION").write_text("16\n", encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("app.services.runtime_manager.subprocess.run", fake_run)
    monkeypatch.setattr("app.services.runtime_manager.find_available_port", lambda p: 5432)
    monkeypatch.setattr("app.services.runtime_manager._wait_for_tcp", lambda h, p, t: True)

    mgr = LocalRuntimeManager(runtime_dir=runtime_dir, state_dir=tmp_path)
    port = mgr._start_postgres("secret")

    assert port == 5432
    assert calls[0][-1] == "status"
    assert calls[1][-3:] == ["stop", "-m", "fast"]
    assert calls[2][-1] == "start"


def test_runtime_manager_start_sets_config_session_phone_version(tmp_path: Path, monkeypatch) -> None:
    db = open_database(":memory:")
    rt = tmp_path / "rt"
    (rt / "node").mkdir(parents=True)
    (rt / "node" / "node.exe").write_text("", encoding="utf-8")
    (rt / "pgsql" / "bin").mkdir(parents=True)
    (rt / "pgsql" / "bin" / "pg_ctl.exe").write_text("", encoding="utf-8")
    (rt / "evolution-api" / "dist").mkdir(parents=True)
    (rt / "evolution-api" / "dist" / "main.js").write_text("", encoding="utf-8")

    mgr = LocalRuntimeManager(runtime_dir=rt, state_dir=tmp_path / "st")
    popen_envs: list[dict[str, str]] = []

    monkeypatch.setattr(mgr, "_start_postgres", lambda _pw: 55432)
    monkeypatch.setattr("app.services.runtime_manager.find_available_port", lambda p, host="127.0.0.1": p)
    monkeypatch.setattr("app.services.runtime_manager._wait_for_http", lambda _url, _t: True)
    monkeypatch.setattr("subprocess.run", lambda cmd, **kwargs: SimpleNamespace(returncode=0, stdout=""))
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda cmd, **kwargs: (popen_envs.append(kwargs.get("env") or {})) or MagicMock(),
    )

    mgr.start(db)
    wa_ver = popen_envs[0].get("CONFIG_SESSION_PHONE_VERSION", "")
    assert wa_ver.startswith("2.3000.")
