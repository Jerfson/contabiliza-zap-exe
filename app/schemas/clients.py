"""Pydantic schemas for clients, CSV import, and A1 certificates."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ClientCreate(BaseModel):
    name: str = ""
    company: str = ""
    whatsapp: Any = ""
    email: str = ""
    document: str = ""
    cert_valid_until: str = ""
    tags: list[str] | str = []
    active: bool = True


class ClientUpdate(BaseModel):
    name: str | None = None
    company: str | None = None
    whatsapp: Any | None = None
    email: str | None = None
    document: str | None = None
    cert_valid_until: str | None = None
    tags: list[str] | str | None = None
    active: bool | None = None


class CsvImportRequest(BaseModel):
    csvText: str = ""


class ParseCertificateRequest(BaseModel):
    fileBase64: str = ""
    password: str = ""
