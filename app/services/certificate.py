"""A1 Digital Certificate (.pfx/.p12) in-memory parser."""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtensionOID, NameOID

from app.core.errors import AppError

MAX_CERT_BYTES = 1024 * 1024  # 1 MB
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")


def _format_cnpj(digits: str) -> str:
    return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:14]}"


def _format_cpf(digits: str) -> str:
    return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:11]}"


def _extract_document_from_text(text: str) -> dict[str, str]:
    s = str(text or "")
    cnpj_match = re.search(r"\b(\d{14})\b", s)
    if cnpj_match:
        return {"document": _format_cnpj(cnpj_match.group(1)), "documentType": "CNPJ"}
    cpf_match = re.search(r"\b(\d{11})\b", s)
    if cpf_match:
        return {"document": _format_cpf(cpf_match.group(1)), "documentType": "CPF"}
    return {"document": "", "documentType": ""}


def _get_name_attr(cert: x509.Certificate, oid: x509.ObjectIdentifier) -> str:
    attrs = cert.subject.get_attributes_for_oid(oid)
    return str(attrs[0].value).strip() if attrs else ""


def _extract_email_from_cert(cert: x509.Certificate) -> str:
    email_attr = _get_name_attr(cert, NameOID.EMAIL_ADDRESS)
    if email_attr:
        return email_attr

    try:
        san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
        for name in san:
            if isinstance(name, x509.RFC822Name):
                return str(name.value).strip()
            val = getattr(name, "value", None)
            if isinstance(val, (bytes, bytearray)):
                decoded = val.decode("utf-8", errors="ignore")
                match = _EMAIL_RE.search(decoded)
                if match:
                    return match.group(0)
            elif isinstance(val, str) and "@" in val:
                match = _EMAIL_RE.search(val)
                if match:
                    return match.group(0)
    except x509.ExtensionNotFound:
        pass
    return ""


def _select_leaf_certificate(
    primary: x509.Certificate | None,
    additional: list[x509.Certificate],
) -> x509.Certificate:
    candidates = [c for c in ([primary] + list(additional)) if c is not None]
    if not candidates:
        raise ValueError("Nenhum certificado X.509 encontrado no arquivo.")

    for cert in candidates:
        try:
            bc = cert.extensions.get_extension_for_oid(ExtensionOID.BASIC_CONSTRAINTS).value
            if not bc.ca:
                return cert
        except x509.ExtensionNotFound:
            return cert
    return candidates[0]


def parse_a1_certificate(file_base64: str | None, password: str = "") -> dict[str, Any]:
    """Parse an A1 (.pfx/.p12) certificate in memory and extract holder metadata."""
    clean_b64 = re.sub(r"^data:[^;]+;base64,", "", str(file_base64 or "")).strip()
    if not clean_b64:
        raise AppError("Selecione um arquivo de certificado (.pfx ou .p12).", 400)

    try:
        raw_bytes = base64.b64decode(clean_b64, validate=True)
    except Exception as exc:
        raise AppError("Arquivo de certificado vazio ou inválido.", 400) from exc

    if len(raw_bytes) == 0:
        raise AppError("Arquivo de certificado vazio ou inválido.", 400)
    if len(raw_bytes) > MAX_CERT_BYTES:
        raise AppError("O arquivo de certificado excede o limite de 1 MB.", 400)

    try:
        pwd_bytes = str(password or "").encode("utf-8") if password is not None else b""
        _, primary_cert, additional_certs = pkcs12.load_key_and_certificates(raw_bytes, pwd_bytes)
        cert = _select_leaf_certificate(primary_cert, additional_certs or [])
    except Exception as exc:
        raise AppError("Senha incorreta ou arquivo de certificado A1 inválido.", 400) from exc

    raw_cn = _get_name_attr(cert, NameOID.COMMON_NAME)
    raw_org = _get_name_attr(cert, NameOID.ORGANIZATION_NAME)

    clean_name = raw_cn
    doc_info = {"document": "", "documentType": ""}
    if ":" in raw_cn:
        parts = raw_cn.split(":")
        maybe_doc = _extract_document_from_text(parts[-1])
        if maybe_doc["document"]:
            doc_info = maybe_doc
            clean_name = ":".join(parts[:-1]).strip()

    if not doc_info["document"]:
        serial_val = _get_name_attr(cert, NameOID.SERIAL_NUMBER)
        doc_info = _extract_document_from_text(serial_val or raw_cn)

    not_after = cert.not_valid_after_utc
    cert_valid_until = not_after.strftime("%Y-%m-%d")
    expired = not_after < datetime.now(timezone.utc)

    company = raw_org or (clean_name if doc_info["documentType"] == "CNPJ" else "")
    email = _extract_email_from_cert(cert)

    return {
        "name": clean_name or company or "Titular do Certificado",
        "company": company,
        "document": doc_info["document"],
        "documentType": doc_info["documentType"],
        "email": email,
        "certValidUntil": cert_valid_until,
        "expired": expired,
    }
