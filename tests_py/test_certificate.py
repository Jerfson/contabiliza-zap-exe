"""Parity tests for A1 certificate parsing and milestone alerts."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from app.core.db import open_database
from app.core.errors import AppError
from app.main import create_app
from app.services.auth import clear_rate_limit_for_tests
from app.services.cert_alerts import get_expiring_certificates, process_certificate_alerts
from app.services.certificate import parse_a1_certificate
from app.services.clients import create_client
from app.services.settings import update_settings


def _build_test_pfx(cn: str, org: str, email: str, password: str, valid_days: int = 20) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, org),
            x509.NameAttribute(NameOID.EMAIL_ADDRESS, email),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=valid_days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pfx_bytes = pkcs12.serialize_key_and_certificates(
        name=b"test",
        key=key,
        cert=cert,
        cas=None,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode("utf-8")),
    )
    return base64.b64encode(pfx_bytes).decode("ascii")


def test_parse_a1_certificate_and_alerts():
    b64 = _build_test_pfx(
        cn="EMPRESA EXEMPLO LTDA:12345678000199",
        org="EMPRESA EXEMPLO LTDA",
        email="contato@exemplo.com.br",
        password="segredo",
        valid_days=15,
    )
    parsed = parse_a1_certificate(b64, "segredo")
    assert parsed["name"] == "EMPRESA EXEMPLO LTDA"
    assert parsed["document"] == "12.345.678/0001-99"
    assert parsed["documentType"] == "CNPJ"
    assert parsed["email"] == "contato@exemplo.com.br"
    assert parsed["expired"] is False

    try:
        parse_a1_certificate(b64, "errada")
        assert False, "Expected AppError"
    except AppError as err:
        assert err.status_code == 400


def test_certificate_auto_alerts_idempotency():
    clear_rate_limit_for_tests()
    db = open_database(":memory:")
    client = TestClient(create_app(db=db))
    client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})

    ref = datetime(2026, 11, 1, tzinfo=timezone.utc)
    create_client(
        db,
        {
            "name": "Cliente 15d",
            "whatsapp": "11999992222",
            "cert_valid_until": "2026-11-16",
        },
    )
    create_client(
        db,
        {
            "name": "Cliente Vencido",
            "whatsapp": "11999993333",
            "cert_valid_until": "2026-10-20",
        },
    )

    expiring = get_expiring_certificates(db, days=30, reference_date=ref)
    assert len(expiring) == 2
    assert expiring[0]["urgency"] == "vencido"
    assert expiring[1]["urgency"] == "atencao"

    res_disabled = asyncio.run(process_certificate_alerts(db, reference_date=ref))
    assert res_disabled["skippedDisabled"] is True

    update_settings(db, {"cert_auto_enabled": True, "cert_auto_milestones": [30, 15, 7, 0]})
    res1 = asyncio.run(process_certificate_alerts(db, reference_date=ref))
    assert res1["sent"] == 2
    assert res1["skipped"] == 0

    res2 = asyncio.run(process_certificate_alerts(db, reference_date=ref))
    assert res2["sent"] == 0
    assert res2["skipped"] == 2


def test_scheduler_loop_calls_certificate_alerts_without_type_error(monkeypatch):
    from app import main as app_main

    db = open_database(":memory:")
    sleep_calls = 0
    logged_errors: list[str] = []

    async def fake_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(app_main.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(app_main.logger, "exception", lambda msg, *a, **kw: logged_errors.append(msg))

    try:
        asyncio.run(app_main._scheduler_loop(db))
    except asyncio.CancelledError:
        pass

    assert logged_errors == []
