"""Local runtime manager for embedded PostgreSQL and Evolution API v2 on 127.0.0.1."""

from __future__ import annotations

import logging
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from app.core.db import resolve_data_dir
from app.services.crypto import decrypt_secret, encrypt_secret

logger = logging.getLogger("contabilizazap.runtime")

DEFAULT_PG_PORT = 5432
DEFAULT_EVO_PORT = 8080
HEALTHCHECK_TIMEOUT_SECONDS = 30.0
DEFAULT_WA_WEB_VERSION = "2.3000.1043857760"


def resolve_runtime_dir() -> Path:
    """Resolve the bundled runtime directory containing node/, pgsql/, evolution-api/."""
    env_dir = os.environ.get("CONTABILIZAZAP_RUNTIME_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "runtime"

    return Path(__file__).resolve().parent.parent.parent / "runtime"


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    """Return True if a TCP port on 127.0.0.1 is available for binding."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0


def find_available_port(preferred: int, host: str = "127.0.0.1") -> int:
    """Return preferred port if free, otherwise ask the OS for an ephemeral free port."""
    if is_port_free(preferred, host):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _get_setting(db: sqlite3.Connection, key: str) -> str:
    row = db.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row and row["value"] is not None else ""


def _set_setting(db: sqlite3.Connection, key: str, value: str) -> None:
    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    db.execute(
        """
        INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, value, now_iso),
    )


def provision_local_secrets(db: sqlite3.Connection, evo_port: int = DEFAULT_EVO_PORT) -> dict[str, str]:
    """Ensure strong random local credentials exist in app_settings (encrypted via DPAPI)."""
    pg_pass_raw = _get_setting(db, "local_pg_password")
    if pg_pass_raw:
        pg_password = decrypt_secret(pg_pass_raw)
    else:
        pg_password = secrets.token_urlsafe(24)
        _set_setting(db, "local_pg_password", encrypt_secret(pg_password))

    evo_key_raw = _get_setting(db, "evolution_api_key")
    if evo_key_raw:
        evo_api_key = decrypt_secret(evo_key_raw)
    else:
        evo_api_key = secrets.token_urlsafe(32)
        _set_setting(db, "evolution_api_key", encrypt_secret(evo_api_key))

    webhook_raw = _get_setting(db, "evolution_webhook_secret")
    if webhook_raw:
        webhook_secret = decrypt_secret(webhook_raw)
    else:
        webhook_secret = secrets.token_urlsafe(24)
        _set_setting(db, "evolution_webhook_secret", encrypt_secret(webhook_secret))

    if not _get_setting(db, "evolution_url"):
        _set_setting(db, "evolution_url", f"http://127.0.0.1:{evo_port}")
        _set_setting(db, "provider_mode", "evolution")
    if not _get_setting(db, "evolution_instance"):
        _set_setting(db, "evolution_instance", "contabilizazap")

    db.commit()
    return {
        "pg_password": pg_password,
        "evolution_api_key": evo_api_key,
        "evolution_webhook_secret": webhook_secret,
    }


def _wait_for_tcp(host: str, port: int, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            if sock.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.3)
    return False


def _wait_for_http(url: str, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=1.5)
            if resp.status_code < 500:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


class LocalRuntimeManager:
    """Manages local portable PostgreSQL + Evolution API v2 bound to 127.0.0.1."""

    def __init__(
        self,
        runtime_dir: Path | None = None,
        state_dir: Path | None = None,
    ) -> None:
        self.runtime_dir = runtime_dir or resolve_runtime_dir()
        self.state_dir = state_dir or resolve_data_dir().parent
        self.pg_port: int | None = None
        self.evo_port: int | None = None
        self._evo_proc: subprocess.Popen[Any] | None = None
        self._pg_started = False

    @property
    def node_exe(self) -> Path:
        return self.runtime_dir / "node" / "node.exe"

    @property
    def pgsql_bin(self) -> Path:
        return self.runtime_dir / "pgsql" / "bin"

    @property
    def evo_dir(self) -> Path:
        return self.runtime_dir / "evolution-api"

    @property
    def pg_data_dir(self) -> Path:
        return self.state_dir / "pgsql_data"

    @property
    def evo_data_dir(self) -> Path:
        return self.state_dir / "evolution_data"

    def has_local_runtime(self) -> bool:
        """Return True when portable Node, PostgreSQL, and Evolution API v2 binaries are present."""
        return (
            self.node_exe.is_file()
            and (self.pgsql_bin / "pg_ctl.exe").is_file()
            and (self.evo_dir / "dist" / "main.js").is_file()
        )

    def _creation_flags(self) -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _ensure_postgres_initialized(self, pg_password: str) -> None:
        if (self.pg_data_dir / "PG_VERSION").is_file():
            return

        self.pg_data_dir.mkdir(parents=True, exist_ok=True)
        initdb_exe = self.pgsql_bin / "initdb.exe"
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as pw_file:
            pw_file.write(pg_password)
            pw_path = pw_file.name

        try:
            subprocess.run(
                [
                    str(initdb_exe),
                    "-D",
                    str(self.pg_data_dir),
                    "-U",
                    "postgres",
                    "--encoding=UTF8",
                    "--auth=scram-sha-256",
                    f"--pwfile={pw_path}",
                ],
                check=True,
                creationflags=self._creation_flags(),
                capture_output=True,
                text=True,
            )
        finally:
            with os.option_suppress if hasattr(os, "option_suppress") else open(os.devnull, "w"):
                pass
            try:
                os.unlink(pw_path)
            except OSError:
                pass

    def _start_postgres(self, pg_password: str) -> int:
        self._ensure_postgres_initialized(pg_password)
        pg_ctl_exe = self.pgsql_bin / "pg_ctl.exe"
        pg_log = self.state_dir / "pgsql.log"

        status_proc = subprocess.run(
            [str(pg_ctl_exe), "-D", str(self.pg_data_dir), "status"],
            creationflags=self._creation_flags(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if status_proc.returncode == 0:
            logger.warning("Instância órfã do PostgreSQL detectada em %s; encerrando antes de reiniciar.", self.pg_data_dir)
            subprocess.run(
                [str(pg_ctl_exe), "-D", str(self.pg_data_dir), "stop", "-m", "fast"],
                creationflags=self._creation_flags(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        pg_port = find_available_port(DEFAULT_PG_PORT)

        subprocess.run(
            [
                str(pg_ctl_exe),
                "-D",
                str(self.pg_data_dir),
                "-l",
                str(pg_log),
                "-o",
                f"-h 127.0.0.1 -p {pg_port}",
                "start",
            ],
            check=True,
            creationflags=self._creation_flags(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not _wait_for_tcp("127.0.0.1", pg_port, HEALTHCHECK_TIMEOUT_SECONDS):
            raise TimeoutError(f"PostgreSQL portátil não respondeu em 127.0.0.1:{pg_port} após 30s.")
        self._pg_started = True
        self.pg_port = pg_port
        return pg_port

    def _ensure_evolution_schema(self, env: dict[str, str]) -> None:
        """Apply Evolution API Prisma schema to local PostgreSQL when Prisma CLI is bundled."""
        prisma_cli = self.evo_dir / "node_modules" / "prisma" / "build" / "index.js"
        schema_path = self.evo_dir / "prisma" / "postgresql-schema.prisma"
        if not prisma_cli.is_file() or not schema_path.is_file():
            return

        subprocess.run(
            [
                str(self.node_exe),
                str(prisma_cli),
                "db",
                "push",
                "--schema",
                str(schema_path),
                "--skip-generate",
            ],
            cwd=str(self.evo_dir),
            env=env,
            check=True,
            creationflags=self._creation_flags(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _resolve_wa_web_version(self) -> str:
        """Resolve the latest WhatsApp Web version for Baileys, falling back to a known working version."""
        override = os.environ.get("CONTABILIZAZAP_WA_VERSION", "").strip()
        if override:
            return override
        try:
            resp = httpx.get(
                "https://raw.githubusercontent.com/WhiskeySockets/Baileys/master/src/Defaults/baileys-version.json",
                timeout=3.0,
            )
            if resp.status_code == 200:
                ver = resp.json().get("version")
                if isinstance(ver, list) and len(ver) == 3:
                    return ".".join(str(part) for part in ver)
        except Exception:
            pass
        return DEFAULT_WA_WEB_VERSION

    def start(self, db: sqlite3.Connection) -> dict[str, Any]:
        """Start local PostgreSQL + Evolution API v2 if bundled runtime exists."""
        if not self.has_local_runtime():
            logger.info("Runtime local empacotado não encontrado em %s; usando modo externo.", self.runtime_dir)
            return {"status": "external_or_dev"}

        self.evo_data_dir.mkdir(parents=True, exist_ok=True)
        evo_port = find_available_port(DEFAULT_EVO_PORT)
        creds = provision_local_secrets(db, evo_port=evo_port)

        # Ensure evolution_url matches the actual bound port on 127.0.0.1
        current_url = _get_setting(db, "evolution_url")
        if current_url.startswith("http://127.0.0.1:"):
            _set_setting(db, "evolution_url", f"http://127.0.0.1:{evo_port}")
            db.commit()

        pg_port = self._start_postgres(creds["pg_password"])
        db_uri = (
            f"postgresql://postgres:{creds['pg_password']}@127.0.0.1:{pg_port}/postgres?schema=evolution"
        )

        env = os.environ.copy()
        env.update(
            {
                "NODE_ENV": "production",
                "SERVER_TYPE": "http",
                "SERVER_PORT": str(evo_port),
                "SERVER_URL": f"http://127.0.0.1:{evo_port}",
                "HOST": "127.0.0.1",
                "PORT": str(evo_port),
                "DATABASE_PROVIDER": "postgresql",
                "DATABASE_CONNECTION_URI": db_uri,
                "DATABASE_SAVE_DATA_INSTANCE": "true",
                "DATABASE_SAVE_DATA_NEW_MESSAGE": "true",
                "DATABASE_SAVE_MESSAGE_UPDATE": "true",
                "DATABASE_SAVE_DATA_CONTACTS": "true",
                "DATABASE_SAVE_DATA_CHATS": "true",
                "AUTHENTICATION_API_KEY": creds["evolution_api_key"],
                "CACHE_REDIS_ENABLED": "false",
                "CACHE_LOCAL_ENABLED": "true",
                "STORE_MESSAGES": "true",
                "STORE_CONTACTS": "true",
                "CONFIG_SESSION_PHONE_VERSION": self._resolve_wa_web_version(),
                "LOG_LEVEL": "ERROR",
            }
        )

        self._ensure_evolution_schema(env)

        evo_log_path = self.state_dir / "evolution.log"
        evo_log = open(evo_log_path, "a", encoding="utf-8")
        try:
            self._evo_proc = subprocess.Popen(
                [str(self.node_exe), "dist/main.js"],
                cwd=str(self.evo_dir),
                env=env,
                stdout=evo_log,
                stderr=subprocess.STDOUT,
                creationflags=self._creation_flags(),
            )
        except Exception:
            evo_log.close()
            self.stop()
            raise

        self.evo_port = evo_port
        if not _wait_for_http(f"http://127.0.0.1:{evo_port}/", HEALTHCHECK_TIMEOUT_SECONDS):
            self.stop()
            raise TimeoutError(f"Evolution API v2 local não respondeu em 127.0.0.1:{evo_port} após 30s.")

        return {
            "status": "running",
            "pg_port": pg_port,
            "evo_port": evo_port,
        }

    def stop(self) -> None:
        """Gracefully terminate Evolution API v2 and portable PostgreSQL."""
        if self._evo_proc is not None and self._evo_proc.poll() is None:
            self._evo_proc.terminate()
            try:
                self._evo_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._evo_proc.kill()
        self._evo_proc = None

        if self._pg_started:
            pg_ctl_exe = self.pgsql_bin / "pg_ctl.exe"
            if pg_ctl_exe.is_file() and self.pg_data_dir.is_dir():
                subprocess.run(
                    [str(pg_ctl_exe), "-D", str(self.pg_data_dir), "-m", "fast", "stop"],
                    check=False,
                    creationflags=self._creation_flags(),
                    capture_output=True,
                    text=True,
                )
            self._pg_started = False
