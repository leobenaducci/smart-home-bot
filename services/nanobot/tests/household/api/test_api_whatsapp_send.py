"""HomeCore hands over one WhatsApp message to send (`POST /v1/whatsapp/send`).

The WhatsApp reader's turn has no message tool, so an urgent reply it writes
is sent from here. All this does is put the message on the bus to the
WhatsApp channel; the bridge still asks HomeCore's gate before sending.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from nanobot.household.api_server import create_app

try:
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover
    HAS_AIOHTTP = False

pytest_plugins = ("pytest_asyncio",)
pytestmark = pytest.mark.skipif(not HAS_AIOHTTP, reason="aiohttp not installed")


@pytest_asyncio.fixture
async def api():
    agent = MagicMock()
    agent._connect_mcp = AsyncMock()
    agent.close_mcp = AsyncMock()
    agent.bus = MagicMock()
    agent.bus.publish_outbound = AsyncMock()
    client = TestClient(TestServer(create_app(agent)))
    await client.start_server()
    yield client, agent.bus
    await client.close()


@pytest.mark.asyncio
async def test_a_message_goes_to_the_whatsapp_channel(api) -> None:
    client, bus = api
    r = await client.post("/v1/whatsapp/send",
                          json={"chat_id": "5491100000000@s.whatsapp.net", "text": "ya voy"})
    assert r.status == 200
    msg = bus.publish_outbound.await_args.args[0]
    assert (msg.channel, msg.chat_id, msg.content) == (
        "whatsapp", "5491100000000@s.whatsapp.net", "ya voy")


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"chat_id": "homeweb:user1:2026-12-19:1", "text": "hola"},   # not a WhatsApp chat
    {"chat_id": "5491100000000@s.whatsapp.net", "text": "  "},
    {},
])
async def test_anything_else_is_refused(api, body) -> None:
    client, bus = api
    r = await client.post("/v1/whatsapp/send", json=body)
    assert r.status == 400
    bus.publish_outbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_picture_is_written_where_the_bridge_reads_it(api, tmp_path, monkeypatch) -> None:
    import base64
    from pathlib import Path

    from nanobot.household import api_server

    monkeypatch.setattr(api_server, "get_media_dir", lambda channel=None: tmp_path)
    client, bus = api
    r = await client.post("/v1/whatsapp/send", json={
        "chat_id": "120363000000000000@g.us", "text": "",
        "media": [{"name": "../a.png", "data": base64.b64encode(b"PNG").decode()}]})
    assert r.status == 200
    msg = bus.publish_outbound.await_args.args[0]
    assert len(msg.media) == 1
    path = Path(msg.media[0])
    assert path.parent == tmp_path and path.read_bytes() == b"PNG"


@pytest.mark.asyncio
async def test_media_that_is_not_base64_is_refused(api) -> None:
    client, bus = api
    r = await client.post("/v1/whatsapp/send", json={
        "chat_id": "120363000000000000@g.us", "media": [{"name": "a.png", "data": "%%%"}]})
    assert r.status == 400
    bus.publish_outbound.assert_not_awaited()
