"""The Private space leaves nothing behind and never leaves this machine.

docs/private-space.md, fix request #10. Each test is one of its promises:
no trace of the conversation anywhere on disk; no hosted model reached, even
when the local one fails; the tools that write or send are not offered; the
skills that do are refused; the log has no text; pictures are deleted; and a
private conversation sent with another space's profile is refused.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sqlite3
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from agent.conftest import make_loop, make_provider
from aiohttp.test_utils import TestClient, TestServer

from nanobot.config.schema import Config
from nanobot.household import private
from nanobot.household.api_server import create_app
from nanobot.household.runtime import RUNTIME
from nanobot.providers.base import LLMResponse

CHAT_ID = "homeweb:999000111:2026-12-08:private"


@pytest_asyncio.fixture
async def client_for():
    clients: list[TestClient] = []

    async def _make(app):
        client = TestClient(TestServer(app))
        await client.start_server()
        clients.append(client)
        return client

    yield _make
    for client in clients:
        await client.close()


def _scripted(text: str = "", *, fail: bool = False, name: str = "custom"):
    provider = make_provider(default_model="test-model")
    provider.provider_name = name
    seen: list[dict] = []

    async def chat(**kwargs):
        seen.append(kwargs)
        if fail:
            return LLMResponse(content="boom", tool_calls=[], finish_reason="error")
        delta = kwargs.get("on_content_delta")
        if delta is not None:
            await delta(text)
        return LLMResponse(content=text, tool_calls=[])

    provider.chat_with_retry = chat
    provider.chat_stream_with_retry = chat
    return provider, seen


@pytest.fixture
def private_config(monkeypatch):
    cfg = Config.model_validate({"agents": {"defaults": {
        "model": "zen-model", "provider": "custom",
        "modelProfiles": {"private": "bolt.gguf"},
        "providerProfiles": {"private": "ollama_bolt"},
    }}})
    monkeypatch.setattr(RUNTIME, "config", cfg)
    return cfg


@pytest.fixture
def local_model(monkeypatch):
    """The local provider the private role builds; records how it was built."""
    built: list[tuple] = []
    holder: dict = {}

    def fake_provider_for(config, provider_name, model, effort, *, chain=True):
        built.append((provider_name, model, chain))
        return holder["provider"]

    monkeypatch.setattr("nanobot.household.routing._provider_for", fake_provider_for)
    return built, holder


def _stream_text(body: str) -> str:
    chunks = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: {")]
    return "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c.get("choices"))


async def _post(client, text, *, profile="private", chat_id=CHAT_ID, content=None):
    return await client.post("/v1/chat/completions", json={
        "messages": [{"role": "user", "content": content if content is not None else text}],
        "stream": True, "channel": "websocket", "chat_id": chat_id,
        "profile": profile, "no_escalate": True,
    })


def _roots(tmp_path: Path) -> list[Path]:
    roots = [tmp_path]
    home = os.environ.get("NANOBOT_HOME")
    if home:
        roots.append(Path(home))
    return [r for r in roots if r.exists()]


def _hits(roots: list[Path], marker: str) -> list[str]:
    found: list[str] = []
    needle = marker.encode()
    for root in roots:
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            try:
                if needle in p.read_bytes():
                    found.append(str(p))
                    continue
            except OSError:
                continue
            if p.suffix in (".sqlite3", ".sqlite", ".db"):
                try:
                    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
                    for (sql,) in con.execute("select sql from sqlite_master where type='table'"):
                        pass
                    for (t,) in con.execute("select name from sqlite_master where type='table'"):
                        for row in con.execute(f'select * from "{t}"'):
                            if any(marker in str(v) for v in row):
                                found.append(f"{p}:{t}")
                                break
                    con.close()
                except sqlite3.Error:
                    pass
    return found


@pytest.mark.asyncio
async def test_a_private_turn_leaves_no_trace(tmp_path, client_for, private_config, local_model):
    built, holder = local_model
    marker = f"secret-{uuid.uuid4().hex}"
    holder["provider"], seen_local = _scripted(f"I heard {marker}", name="ollama_bolt")
    hosted, seen_hosted = _scripted("never")
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))

    resp = await _post(client, f"remember {marker} please")
    body = await resp.text()
    assert resp.status == 200
    assert marker in _stream_text(body)
    await asyncio.sleep(0.3)  # anything that saves after the stream has had its chance

    assert seen_local and not seen_hosted
    assert _hits(_roots(tmp_path), marker) == []
    assert not any(k.startswith("private:") for k in loop._session_locks)


@pytest.mark.asyncio
async def test_the_local_model_failing_reaches_nothing_else(tmp_path, client_for, private_config, local_model):
    built, holder = local_model
    holder["provider"], seen_local = _scripted(fail=True, name="ollama_bolt")
    hosted, seen_hosted = _scripted("hosted answer")
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))

    resp = await _post(client, "hola")
    body = await resp.text()
    assert _stream_text(body) == private.UNAVAILABLE
    assert seen_local and not seen_hosted
    # Built on its own provider, without the household's fallback chain.
    assert built == [("ollama_bolt", "bolt.gguf", False)]


@pytest.mark.asyncio
async def test_a_hosted_provider_for_private_is_refused(tmp_path, client_for, monkeypatch, local_model):
    built, holder = local_model
    monkeypatch.setattr(RUNTIME, "config", Config.model_validate({"agents": {"defaults": {
        "model": "zen-model", "provider": "custom",
        "modelProfiles": {"private": "gpt-6-luna"},
    }}}))
    hosted, seen_hosted = _scripted("hosted answer")
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))
    resp = await _post(client, "hola")
    assert _stream_text(await resp.text()) == private.UNAVAILABLE
    assert not seen_hosted and built == []


@pytest.mark.asyncio
async def test_no_private_profile_is_not_the_default_model(tmp_path, client_for, monkeypatch, local_model):
    built, holder = local_model
    monkeypatch.setattr(RUNTIME, "config", Config.model_validate({"agents": {"defaults": {
        "model": "zen-model", "provider": "custom"}}}))
    hosted, seen_hosted = _scripted("hosted answer")
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))
    # The chat_id alone makes it private, even with no profile sent.
    resp = await _post(client, "hola", profile=None)
    assert _stream_text(await resp.text()) == private.UNAVAILABLE
    assert not seen_hosted


@pytest.mark.asyncio
async def test_a_private_chat_with_another_profile_is_refused(tmp_path, client_for, private_config, local_model):
    built, holder = local_model
    hosted, seen_hosted = _scripted("hosted answer")
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))
    resp = await _post(client, "hola", profile="doctor")
    assert resp.status == 400
    assert private.MIXED in await resp.text()
    assert not seen_hosted and built == []


def test_the_tools_offered():
    from nanobot.agent.tools.base import Tool
    from nanobot.agent.tools.registry import ToolRegistry

    class _T(Tool):
        def __init__(self, n):
            self._n = n
        name = property(lambda self: self._n)
        description = "x"
        parameters = {"type": "object", "properties": {}}

        async def execute(self, **kw):
            return "ok"

    full = ToolRegistry()
    names = ["read_file", "exec", "describe_image", "mcp_devices_find", "mcp_devices_set",
             "mcp_homeassistant_intent__HassTurnOn", "mcp_crawl4ai_md",
             "spawn", "subagent", "cron", "message", "write_file", "edit_file", "apply_patch",
             "plan", "web_search", "web_fetch", "create_goal", "update_goal", "generate_image",
             "whatsapp", "my", "mcp_brightdata_search_engine"]
    for n in names:
        full.register(_T(n))
    reg = private.tools(full)
    offered = sorted(d["function"]["name"] for d in reg.get_definitions())
    assert offered == sorted(["read_file", "describe_image", "mcp_devices_find", "mcp_devices_set",
                              "mcp_homeassistant_intent__HassTurnOn", "mcp_crawl4ai_md"])
    assert reg.has("exec")  # skill calls still run, hidden from the model


def test_blocked_skills_are_refused_only_in_a_private_turn():
    assert private.skill_refusal("self-improve") is None
    token = private.PRIVATE_TURN.set(True)
    try:
        for skill in ("self-improve", "whatsapp", "notifications", "family-message", "studio", "profession"):
            assert private.skill_refusal(skill)
        assert private.skill_refusal("weather") is None
        assert private.skill_refusal("grocery") is None
    finally:
        private.PRIVATE_TURN.reset(token)


@pytest.mark.asyncio
async def test_the_log_has_no_text_date_or_login(tmp_path, client_for, private_config, local_model):
    from loguru import logger

    built, holder = local_model
    marker = f"secret-{uuid.uuid4().hex}"
    holder["provider"], _ = _scripted("ok", name="ollama_bolt")
    hosted, _ = _scripted("never")
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="DEBUG")
    try:
        resp = await _post(client, f"tell nobody {marker}")
        await resp.text()
        await asyncio.sleep(0.2)
    finally:
        logger.remove(sink)
    log = "\n".join(lines)
    assert marker not in log
    assert "999000111" not in log and "2026-12-08" not in log
    assert "session_key=private" in log


@pytest.mark.asyncio
async def test_pictures_are_deleted_after_the_turn(tmp_path, client_for, private_config, local_model, monkeypatch):
    built, holder = local_model
    holder["provider"], _ = _scripted("a red square", name="ollama_bolt")
    hosted, _ = _scripted("never")
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr("nanobot.household.api_server.get_media_dir", lambda *_a, **_k: media_dir)
    loop = make_loop(tmp_path, provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))
    png = base64.b64encode(
        bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                      "1f15c4890000000d49444154789c6360f8cfc0000003010100c9fe92ef"
                      "0000000049454e44ae426082")).decode()
    resp = await _post(client, "", content=[
        {"type": "text", "text": "what is this?"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png}"}},
    ])
    await resp.text()
    await asyncio.sleep(0.2)
    assert list(media_dir.iterdir()) == []


def test_usage_is_recorded_as_the_scope_alone():
    assert private.usage_key("private:" + "a" * 32) == "private"
    assert private.usage_key("websocket:homeweb:999000111:2026-12-08:fin") == \
        "websocket:homeweb:999000111:2026-12-08:fin"


def test_only_local_providers_count():
    for n in ("ollama", "ollama_bolt", "ollama_vision", "everyday_local"):
        assert private.is_local_provider(n)
    for n in ("ollama_cloud", "custom", "opencode", "nanogpt", "openrouter", "together", "", None):
        assert not private.is_local_provider(n)
