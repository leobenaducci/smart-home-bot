"""The house instance reports its usage with its service token (2026-12-06:
it had never reported, so its spend limit never moved)."""
import asyncio

import pytest

from nanobot.household import usage_report as U


@pytest.mark.asyncio
async def test_the_house_reports_with_its_service_token(monkeypatch):
    monkeypatch.setenv("HOMECORE_URL", "https://portal")
    monkeypatch.delenv("HOMECORE_USER_ID", raising=False)
    monkeypatch.delenv("HOMECORE_PROXY_TOKEN", raising=False)
    monkeypatch.setenv("HOMECORE_SERVICE_TOKEN", "svc")
    sent = []

    async def fake_post(payload):
        sent.append(payload)
    monkeypatch.setattr(U, "_post", fake_post)
    U.report_usage("house:1", "m", {"prompt_tokens": 10, "completion_tokens": 2})
    await asyncio.sleep(0)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_an_instance_with_no_credentials_does_not(monkeypatch):
    monkeypatch.setenv("HOMECORE_URL", "https://portal")
    for k in ("HOMECORE_USER_ID", "HOMECORE_PROXY_TOKEN", "HOMECORE_SERVICE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    sent = []

    async def fake_post(payload):
        sent.append(payload)
    monkeypatch.setattr(U, "_post", fake_post)
    U.report_usage("x", "m", {"prompt_tokens": 10})
    await asyncio.sleep(0)
    assert sent == []
