"""Application settings service."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from app.core.errors import AppError
from app.services.crypto import decrypt_secret, encrypt_secret, is_encrypted

ALLOWED_MODES = ("local", "evolution")
ALLOWED_SMTP_SECURE = ("starttls", "tls", "none")
DEFAULT_CERT_MILESTONES = [30, 15, 7, 0]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_cert_milestones(raw_input: Any) -> list[int]:
    """Parse and validate A1 certificate alert milestones (0-365 days)."""
    if raw_input is None or raw_input == "":
        return list(DEFAULT_CERT_MILESTONES)

    raw_list = raw_input if isinstance(raw_input, list) else str(raw_input).split(",")
    nums: list[int] = []
    for item in raw_list:
        cleaned = str(item).strip()
        if not cleaned:
            continue
        try:
            n = int(cleaned)
        except ValueError as exc:
            raise AppError(
                "Marcos de Certificado A1 inválidos. Informe números inteiros de 0 a 365 separados por vírgula.",
                400,
            ) from exc
        if n < 0 or n > 365:
            raise AppError(
                "Marcos de Certificado A1 inválidos. Informe números inteiros de 0 a 365 separados por vírgula.",
                400,
            )
        nums.append(n)

    if not nums:
        raise AppError(
            "Marcos de Certificado A1 inválidos. Informe números inteiros de 0 a 365 separados por vírgula.",
            400,
        )
    return sorted(set(nums), reverse=True)


def get_raw_settings(db: sqlite3.Connection) -> dict[str, Any]:
    """Read raw settings from app_settings (internal server/provider use)."""
    rows = db.execute("SELECT key, value FROM app_settings").fetchall()
    settings_map = {r["key"]: r["value"] for r in rows}

    try:
        raw_port = int(settings_map.get("smtp_port", 587))
    except (TypeError, ValueError):
        raw_port = 587
    smtp_port = raw_port if 1 <= raw_port <= 65535 else 587

    mode = settings_map.get("provider_mode", "local")
    smtp_secure = settings_map.get("smtp_secure", "starttls")

    return {
        "provider_mode": mode if mode in ALLOWED_MODES else "local",
        "evolution_url": str(settings_map.get("evolution_url") or "").strip().rstrip("/"),
        "evolution_instance": str(settings_map.get("evolution_instance") or "").strip(),
        "evolution_api_key": decrypt_secret(str(settings_map.get("evolution_api_key") or "").strip()),
        "evolution_webhook_secret": decrypt_secret(str(settings_map.get("evolution_webhook_secret") or "").strip()),
        "smtp_enabled": settings_map.get("smtp_enabled") == "true",
        "smtp_host": str(settings_map.get("smtp_host") or "").strip(),
        "smtp_port": smtp_port,
        "smtp_secure": smtp_secure if smtp_secure in ALLOWED_SMTP_SECURE else "starttls",
        "smtp_user": str(settings_map.get("smtp_user") or "").strip(),
        "smtp_password": decrypt_secret(str(settings_map.get("smtp_password") or "")),
        "smtp_from": str(settings_map.get("smtp_from") or "").strip(),
        "cert_auto_enabled": settings_map.get("cert_auto_enabled") == "true",
        "cert_auto_milestones": (
            parse_cert_milestones(settings_map["cert_auto_milestones"])
            if settings_map.get("cert_auto_milestones")
            else list(DEFAULT_CERT_MILESTONES)
        ),
    }


def get_public_settings(db: sqlite3.Connection) -> dict[str, Any]:
    """Return frontend-safe settings with masked secrets."""
    raw = get_raw_settings(db)
    return {
        "provider_mode": raw["provider_mode"],
        "evolution_url": raw["evolution_url"],
        "evolution_instance": raw["evolution_instance"],
        "has_evolution_api_key": bool(raw["evolution_api_key"]),
        "evolution_api_key_masked": "••••••••" if raw["evolution_api_key"] else "",
        "has_evolution_webhook_secret": bool(raw["evolution_webhook_secret"]),
        "evolution_webhook_secret_masked": "••••••••" if raw["evolution_webhook_secret"] else "",
        "smtp_enabled": raw["smtp_enabled"],
        "smtp_host": raw["smtp_host"],
        "smtp_port": raw["smtp_port"],
        "smtp_secure": raw["smtp_secure"],
        "smtp_user": raw["smtp_user"],
        "smtp_from": raw["smtp_from"],
        "has_smtp_password": bool(raw["smtp_password"]),
        "smtp_password_masked": "••••••••" if raw["smtp_password"] else "",
        "cert_auto_enabled": raw["cert_auto_enabled"],
        "cert_auto_milestones": raw["cert_auto_milestones"],
    }


def update_settings(db: sqlite3.Connection, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Persist settings while preserving existing secrets if omitted/empty."""
    current = get_raw_settings(db)
    data = payload or {}

    mode = str(data["provider_mode"]).strip() if data.get("provider_mode") is not None else current["provider_mode"]
    if mode not in ALLOWED_MODES:
        raise AppError('Modo de provedor inválido. Use "local" ou "evolution".', 400)

    evolution_url = (
        str(data["evolution_url"]).strip().rstrip("/")
        if data.get("evolution_url") is not None
        else current["evolution_url"]
    )
    evolution_instance = (
        str(data["evolution_instance"]).strip()
        if data.get("evolution_instance") is not None
        else current["evolution_instance"]
    )
    incoming_key = str(data.get("evolution_api_key") or "").strip()
    evolution_api_key = incoming_key or current["evolution_api_key"]
    incoming_webhook_secret = str(data.get("evolution_webhook_secret") or "").strip()
    evolution_webhook_secret = incoming_webhook_secret or current["evolution_webhook_secret"]

    smtp_enabled = bool(data["smtp_enabled"]) if data.get("smtp_enabled") is not None else current["smtp_enabled"]
    smtp_host = str(data["smtp_host"]).strip() if data.get("smtp_host") is not None else current["smtp_host"]

    if data.get("smtp_port") is not None:
        try:
            smtp_port = int(data["smtp_port"])
        except (TypeError, ValueError) as exc:
            raise AppError("Porta SMTP inválida. Informe um número entre 1 e 65535.", 400) from exc
    else:
        smtp_port = current["smtp_port"]

    if smtp_port < 1 or smtp_port > 65535:
        raise AppError("Porta SMTP inválida. Informe um número entre 1 e 65535.", 400)

    smtp_secure = (
        str(data["smtp_secure"]).strip()
        if data.get("smtp_secure") is not None
        else current["smtp_secure"]
    )
    if smtp_secure not in ALLOWED_SMTP_SECURE:
        raise AppError('Modo de segurança SMTP inválido. Use "starttls", "tls" ou "none".', 400)

    smtp_user = str(data["smtp_user"]).strip() if data.get("smtp_user") is not None else current["smtp_user"]
    incoming_smtp_pass = str(data.get("smtp_password") or "")
    smtp_password = incoming_smtp_pass or current["smtp_password"]
    smtp_from = str(data["smtp_from"]).strip() if data.get("smtp_from") is not None else current["smtp_from"]

    cert_auto_enabled = (
        bool(data["cert_auto_enabled"])
        if data.get("cert_auto_enabled") is not None
        else current["cert_auto_enabled"]
    )
    cert_auto_milestones = (
        parse_cert_milestones(data["cert_auto_milestones"])
        if data.get("cert_auto_milestones") is not None
        else current["cert_auto_milestones"]
    )

    now = _utc_now_iso()
    entries = [
        ("provider_mode", mode, now),
        ("evolution_url", evolution_url, now),
        ("evolution_instance", evolution_instance, now),
        ("evolution_api_key", encrypt_secret(evolution_api_key), now),
        ("evolution_webhook_secret", encrypt_secret(evolution_webhook_secret), now),
        ("smtp_enabled", "true" if smtp_enabled else "false", now),
        ("smtp_host", smtp_host, now),
        ("smtp_port", str(smtp_port), now),
        ("smtp_secure", smtp_secure, now),
        ("smtp_user", smtp_user, now),
        ("smtp_password", encrypt_secret(smtp_password), now),
        ("smtp_from", smtp_from, now),
        ("cert_auto_enabled", "true" if cert_auto_enabled else "false", now),
        ("cert_auto_milestones", ",".join(str(m) for m in cert_auto_milestones), now),
    ]

    db.executemany(
        """
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        entries,
    )
    db.commit()
    return get_public_settings(db)
