"""Parity tests for CSV import (02-clients-csv-cert.feature)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.db import open_database
from app.main import create_app
from app.services.auth import clear_rate_limit_for_tests


def test_csv_import_preview_and_commit():
    clear_rate_limit_for_tests()
    db = open_database(":memory:")
    client = TestClient(create_app(db=db))
    client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})

    client.post("/api/clients", json={"name": "Existente", "whatsapp": "11999990001"})

    tpl_res = client.get("/api/clients/import/template")
    assert tpl_res.status_code == 200
    assert "nome,empresa,whatsapp,email,tags" in tpl_res.text

    csv_text = "\n".join(
        [
            "nome;empresa;whatsapp;email;tags",
            "João Silva;Mercado;11999990001;j@m.com;simples",
            "Maria Nova;Padaria;11988880002;m@p.com;imposto",
            "Sem Fone;Empresa;;x@x.com;aviso",
            "Maria Duplicada;Outra;11988880002;m2@p.com;aviso",
        ]
    )

    prev = client.post("/api/clients/import/preview", json={"csvText": csv_text})
    assert prev.status_code == 200
    assert prev.json()["summary"] == {"total": 4, "valid": 1, "duplicate": 2, "invalid": 1}

    commit = client.post("/api/clients/import/commit", json={"csvText": csv_text})
    assert commit.status_code == 200
    assert commit.json()["imported"] == 1
    assert commit.json()["skipped"] == 3
