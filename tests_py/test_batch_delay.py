"""Tests for 015-delay-lote-evolution-api (8-15s batch pacing for Evolution API)."""

from __future__ import annotations

import asyncio

from app.core.db import open_database
from app.services.clients import create_client
from app.services.dispatcher import apply_evolution_batch_delay, process_rules_for_date, send_adhoc
from app.services.provider import EvolutionWhatsappProvider, LocalWhatsappProvider
from app.services.rules import create_rule


def test_apply_evolution_batch_delay_rules(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    evo = EvolutionWhatsappProvider(base_url="http://localhost:8080", instance="inst", api_key="key")
    local = LocalWhatsappProvider()

    assert asyncio.run(apply_evolution_batch_delay(evo, 0)) == 0.0
    assert asyncio.run(apply_evolution_batch_delay(local, 1)) == 0.0
    assert slept == []

    delay = asyncio.run(apply_evolution_batch_delay(evo, 1))
    assert 8.0 <= delay <= 15.0
    assert slept == [delay]


def test_batch_delay_applied_in_rules_and_adhoc_for_evolution(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    async def fake_send(self, *, client, message, category=""):
        return {"ok": True, "channel": self.channel, "link": "https://wa.me/123"}

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(EvolutionWhatsappProvider, "send", fake_send)

    db = open_database(":memory:")
    c1 = create_client(db, {"name": "Ana", "whatsapp": "11999990001"})
    c2 = create_client(db, {"name": "Bruno", "whatsapp": "11999990002"})
    c3 = create_client(db, {"name": "Carla", "whatsapp": "11999990003"})

    tpl_id = db.execute("SELECT id FROM templates LIMIT 1").fetchone()["id"]
    create_rule(db, {"name": "Regra Lote", "template_id": tpl_id, "day_of_month": 4, "send_time": "09:00"})

    evo = EvolutionWhatsappProvider(base_url="http://localhost:8080", instance="inst", api_key="key")

    res_rules = asyncio.run(
        process_rules_for_date(
            db,
            provider=evo,
            options={"dayOfMonth": 4, "competence": "2026-12", "respectTime": True, "currentTime": "09:00"},
        )
    )
    assert res_rules["sent"] == 3
    assert len(slept) == 2
    assert all(8.0 <= s <= 15.0 for s in slept)

    slept.clear()
    res_adhoc = asyncio.run(
        send_adhoc(
            db,
            provider=evo,
            payload={"custom_body": "Olá {{nome}}", "client_ids": [c1["id"], c2["id"], c3["id"]]},
        )
    )
    assert res_adhoc["sent"] == 3
    assert len(slept) == 2
    assert all(8.0 <= s <= 15.0 for s in slept)
