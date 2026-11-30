"""Bulk CSV client import preview and commit service."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import unicodedata
from datetime import datetime, timezone
from typing import Any

from app.core.errors import AppError
from app.services.clients import normalize_whatsapp, parse_tags

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000

CSV_TEMPLATE_SAMPLE = (
    "\n".join(
        [
            "nome,empresa,whatsapp,email,tags",
            'João Silva,Mercado Central,11999990001,joao@mercado.com,"maquininha,simples"',
            "Maria Oliveira,Padaria Pão Quente,(11) 98888-0002,maria@padaria.com,imposto",
        ]
    )
    + "\n"
)

HEADER_ALIASES = {
    "nome": "name",
    "cliente": "name",
    "name": "name",
    "empresa": "company",
    "razao_social": "company",
    "razao social": "company",
    "company": "company",
    "whatsapp": "whatsapp",
    "telefone": "whatsapp",
    "celular": "whatsapp",
    "fone": "whatsapp",
    "phone": "whatsapp",
    "email": "email",
    "e-mail": "email",
    "tags": "tags",
    "tag": "tags",
    "categorias": "tags",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_header_key(raw: str) -> str:
    text = str(raw or "").strip().lower()
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _detect_delimiter(header_line: str) -> str:
    return ";" if header_line.count(";") > header_line.count(",") else ","


def _parse_csv_line(line: str, delimiter: str) -> list[str]:
    reader = csv.reader(io.StringIO(line), delimiter=delimiter, quotechar='"', doublequote=True)
    row = next(reader, [])
    return [cell.strip() for cell in row]


def preview_clients_csv(db: sqlite3.Connection, csv_text: str | None) -> dict[str, Any]:
    """Parse CSV text and classify each row as valid, duplicate, or invalid."""
    raw = str(csv_text or "").lstrip("\ufeff")
    if not raw.strip():
        raise AppError("O arquivo CSV está vazio.", 400)
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise AppError("O arquivo CSV excede o limite máximo de 2 MB.", 400)

    lines = [line.rstrip() for line in raw.splitlines() if line.strip()]
    if len(lines) < 2:
        raise AppError("O CSV precisa conter cabeçalho e pelo menos uma linha de dados.", 400)
    if len(lines) - 1 > MAX_ROWS:
        raise AppError(f"O CSV excede o limite máximo de {MAX_ROWS} linhas.", 400)

    delimiter = _detect_delimiter(lines[0])
    raw_headers = _parse_csv_line(lines[0], delimiter)
    mapped_headers = [HEADER_ALIASES.get(_normalize_header_key(h)) for h in raw_headers]

    if "name" not in mapped_headers or "whatsapp" not in mapped_headers:
        raise AppError('Cabeçalho inválido: as colunas "nome" e "whatsapp" são obrigatórias.', 400)

    existing_set = {r["whatsapp"] for r in db.execute("SELECT whatsapp FROM clients").fetchall()}
    seen_in_csv: set[str] = set()

    rows: list[dict[str, Any]] = []
    valid = 0
    duplicate = 0
    invalid = 0

    for idx in range(1, len(lines)):
        cols = _parse_csv_line(lines[idx], delimiter)
        record: dict[str, Any] = {"name": "", "company": "", "whatsapp": "", "email": "", "tags": []}

        for col_idx, field in enumerate(mapped_headers):
            if not field:
                continue
            val = cols[col_idx] if col_idx < len(cols) else ""
            if field == "tags":
                record["tags"] = parse_tags(val)
            else:
                record[field] = str(val).strip()

        line_num = idx + 1
        if not record["name"]:
            invalid += 1
            rows.append({"line": line_num, "status": "invalid", "reason": "Nome obrigatório ausente", "data": record})
            continue

        try:
            normalized_phone = normalize_whatsapp(record["whatsapp"])
            record["whatsapp"] = normalized_phone
        except AppError as err:
            invalid += 1
            rows.append({"line": line_num, "status": "invalid", "reason": err.message, "data": record})
            continue

        if normalized_phone in existing_set:
            duplicate += 1
            rows.append({"line": line_num, "status": "duplicate", "reason": "WhatsApp já cadastrado na base", "data": record})
            continue

        if normalized_phone in seen_in_csv:
            duplicate += 1
            rows.append({"line": line_num, "status": "duplicate", "reason": "WhatsApp duplicado no próprio CSV", "data": record})
            continue

        seen_in_csv.add(normalized_phone)
        valid += 1
        rows.append({"line": line_num, "status": "valid", "reason": "", "data": record})

    return {
        "delimiter": delimiter,
        "summary": {
            "total": len(rows),
            "valid": valid,
            "duplicate": duplicate,
            "invalid": invalid,
        },
        "rows": rows,
    }


def commit_clients_csv(db: sqlite3.Connection, csv_text: str | None) -> dict[str, Any]:
    """Insert only valid CSV rows in a SQLite transaction."""
    preview = preview_clients_csv(db, csv_text)
    valid_rows = [r for r in preview["rows"] if r["status"] == "valid"]

    if valid_rows:
        now = _utc_now_iso()
        records = [
            (
                r["data"]["name"],
                r["data"]["company"],
                r["data"]["whatsapp"],
                r["data"]["email"],
                json.dumps(r["data"]["tags"]),
                now,
                now,
            )
            for r in valid_rows
        ]
        try:
            db.executemany(
                """
                INSERT INTO clients (name, company, whatsapp, email, tags, active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                records,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise

    return {
        "imported": len(valid_rows),
        "skipped": preview["summary"]["duplicate"] + preview["summary"]["invalid"],
        "summary": preview["summary"],
    }
