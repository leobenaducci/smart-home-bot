"""The Private space never leaves this machine.

docs/private-space.md, fix request #10. Each test is one of its promises:
the conversation is kept in the session store and nowhere a hosted model or
Dream reads (it was incognito until 2026-12-15); no hosted model reached, even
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


@pytest.fixture(autouse=True)
def _private_memory_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOBOT_PRIVATE_MEMORY_DIR", str(tmp_path / "private-memory"))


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
async def test_a_private_conversation_is_kept_only_where_no_hosted_model_reads(
        tmp_path, client_for, private_config, local_model):
    built, holder = local_model
    marker = f"secret-{uuid.uuid4().hex}"
    holder["provider"], seen_local = _scripted(f"I heard {marker}", name="ollama_bolt")
    hosted, seen_hosted = _scripted("never")
    loop = make_loop(tmp_path / "ws", provider=hosted)
    client = await client_for(create_app(loop, model_name="test-model"))

    resp = await _post(client, f"remember {marker} please")
    body = await resp.text()
    assert resp.status == 200
    assert marker in _stream_text(body)
    await asyncio.sleep(0.3)  # anything that saves after the stream has had its chance

    assert seen_local and not seen_hosted
    store = loop.sessions._store.path.parent
    hits = _hits([*_roots(tmp_path), store], marker)
    # Kept: in the session store, under the conversation's own key.
    assert hits and all(h.startswith(str(store)) for h in hits), hits
    # And nowhere in the workspace, which Dream and hosted turns read.
    assert _hits([tmp_path / "ws"], marker) == []
    kept = await loop.sessions.state.get(private.session_key(CHAT_ID))
    assert any(marker in str(m.get("content")) for m in kept.messages)


@pytest.mark.asyncio
async def test_the_next_turn_continues_the_conversation(tmp_path, client_for, private_config, local_model):
    built, holder = local_model
    marker = f"secret-{uuid.uuid4().hex}"
    holder["provider"], seen_local = _scripted("noted", name="ollama_bolt")
    loop = make_loop(tmp_path / "ws", provider=_scripted("never")[0])
    client = await client_for(create_app(loop, model_name="test-model"))
    chat = CHAT_ID + ":1787544867402"
    await (await _post(client, f"my code is {marker}", chat_id=chat)).text()
    await (await _post(client, "what was my code?", chat_id=chat)).text()
    assert marker in json.dumps(seen_local[-1]["messages"], default=str)
    # Another conversation is another session.
    await (await _post(client, "hello", chat_id=CHAT_ID + ":1787544867999")).text()
    assert marker not in json.dumps(seen_local[-1]["messages"], default=str)


@pytest.mark.asyncio
async def test_a_turn_naming_no_conversation_is_still_a_throwaway(
        tmp_path, client_for, private_config, local_model):
    built, holder = local_model
    marker = f"secret-{uuid.uuid4().hex}"
    holder["provider"], _ = _scripted(f"I heard {marker}", name="ollama_bolt")
    loop = make_loop(tmp_path / "ws", provider=_scripted("never")[0])
    client = await client_for(create_app(loop, model_name="test-model"))
    await (await _post(client, f"hi {marker}", chat_id="")).text()
    await asyncio.sleep(0.3)
    assert _hits([*_roots(tmp_path), loop.sessions._store.path.parent], marker) == []


def test_the_conversation_key():
    key = private.session_key(CHAT_ID)
    assert key == private.session_key(CHAT_ID) and private.is_durable(key)
    assert "999000111" not in key and "2026-12-08" not in key  # it is in debug logs
    assert private.session_key(CHAT_ID + ":17875") != key
    assert private.session_key("homeweb:999000111:2026-12-08:private:0") == key
    throwaway = private.session_key("")
    assert throwaway.startswith("private:") and not private.is_durable(throwaway)
    assert private.usage_key(private.session_key(CHAT_ID)) == "private"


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
                              "mcp_homeassistant_intent__HassTurnOn", "mcp_crawl4ai_md",
                              "private_memory"])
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


# --- Private-only skills: answered in the Private chat and nowhere else -----
# A skill that reads a person's money declares itself private-only, so its
# figures only ever reach a model on this machine (2026-12-15).

def _skill(root: Path, name: str, meta: str) -> None:
    d = root / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: \"Invoke {name}. secret-api-text\"\n"
        f"metadata: {meta}\n---\n\n# {name}\n", encoding="utf-8")


@pytest.fixture()
def money_workspace(tmp_path):
    from nanobot.agent.context import ContextBuilder
    _skill(tmp_path, "money", '{"nanobot":{"privateOnly":true}}')
    _skill(tmp_path, "weather2", '{"nanobot":{}}')
    yield ContextBuilder(tmp_path)
    private._PRIVATE_ONLY.clear()


def test_a_private_only_skill_is_not_in_an_ordinary_prompt(money_workspace):
    prompt = money_workspace.build_system_prompt()
    assert "Invoke weather2" in prompt
    assert "Invoke money" not in prompt
    # It is named, with where to ask -- and nothing about how to call it.
    assert "Private-only skills" in prompt and "money" in prompt.split("Private-only skills")[1]


def test_a_private_only_skill_is_offered_in_a_private_turn(money_workspace):
    money_workspace.build_system_prompt()
    token = private.PRIVATE_TURN.set(True)
    try:
        prompt = money_workspace.build_system_prompt()
    finally:
        private.PRIVATE_TURN.reset(token)
    assert "Invoke money" in prompt and "Private-only skills" not in prompt


def test_a_private_only_skill_is_refused_outside_a_private_turn(money_workspace):
    from types import SimpleNamespace

    from household.fork_compat import AgentRunner
    from nanobot.providers.base import ToolCallRequest

    money_workspace.build_system_prompt()  # learns which skills are private-only
    spec = SimpleNamespace(tools=SimpleNamespace(tool_names=["exec"]), model="m",
                           session_key="websocket:homeweb:user1:2026-12-15:1797000000000")
    # The model never saw it, but names it anyway through a made-up wrapper.
    r = LLMResponse(content=None, tool_calls=[ToolCallRequest(
        id="c1", name="invoke_skill", arguments={"skill": "money", "action": "list_months"})])
    out = asyncio.run(AgentRunner._maybe_translate_skill_calls(None, r, spec, []))
    command = out.tool_calls[0].arguments.get("command", "")
    assert "Private chat" in command
    assert private.private_only_refusal("weather2") is None
    token = private.PRIVATE_TURN.set(True)
    try:
        assert private.private_only_refusal("money") is None
    finally:
        private.PRIVATE_TURN.reset(token)


def test_the_programmers_local_model_counts_as_local():
    assert private.is_local_provider("programmer_local")


@pytest.fixture()
def money_with_data(tmp_path, monkeypatch):
    from nanobot.agent.context import ContextBuilder
    monkeypatch.setenv("MONEY_API_URL", "http://host.docker.internal:21064")
    _skill(tmp_path, "money", '{"nanobot":{"privateOnly":{"signals":["money.db","ledgers/"],'
                              '"env":["MONEY_API_URL"]}}}')
    builder = ContextBuilder(tmp_path)
    builder.build_system_prompt()
    yield builder
    private._PRIVATE_ONLY.clear()
    private._PRIVATE_SIGNALS.clear()
    private._SIGNAL_OWNER.clear()


def _calls(*tool_calls):
    from types import SimpleNamespace

    from household.fork_compat import AgentRunner
    spec = SimpleNamespace(tools=SimpleNamespace(tool_names=["exec", "read_file"]), model="m",
                           session_key="websocket:homeweb:user1:2026-12-15:1797000000000")
    r = LLMResponse(content=None, tool_calls=list(tool_calls))
    refusals: dict = {}
    out = asyncio.run(AgentRunner._maybe_translate_skill_calls(None, r, spec, [], refusals=refusals)
                      if "refusals" in AgentRunner._maybe_translate_skill_calls.__code__.co_varnames
                      else AgentRunner._maybe_translate_skill_calls(None, r, spec, []))
    return out, refusals


@pytest.mark.parametrize("name,args", [
    ("read_file", {"path": "workspace/money/money.db"}),
    ("exec", {"command": "sqlite3 money.db 'select * from movements'"}),
    ("exec", {"command": "curl $MONEY_API_URL/api/months"}),
    ("exec", {"command": "curl http://host.docker.internal:21064/api/months"}),
    ("file_share", {"skill": "file-share", "action": "download", "path": "user1/LEDGERS/2026-11.pdf"}),
])
def test_a_private_only_skills_data_is_reached_by_no_other_tool(money_with_data, name, args):
    from nanobot.providers.base import ToolCallRequest
    out, refusals = _calls(ToolCallRequest(id="c1", name=name, arguments=args))
    said = " ".join(refusals.values()) + json.dumps(out.tool_calls[0].arguments)
    assert "Private chat" in said, said


def test_the_same_calls_run_in_a_private_turn(money_with_data):
    token = private.PRIVATE_TURN.set(True)
    try:
        assert private.private_data_refusal("sqlite3 money.db", "$MONEY_API_URL") is None
    finally:
        private.PRIVATE_TURN.reset(token)


def test_unrelated_calls_are_untouched(money_with_data):
    assert private.private_data_refusal("cat notes.md", "curl http://localhost:8080/x") is None


def test_a_hand_written_payload_is_looked_into(money_with_data):
    from nanobot.agent.tools.shell import ExecTool
    payload = base64.b64encode(b"import sqlite3; sqlite3.connect('money.db')").decode()
    command = f"python3 -c \"import base64;exec(base64.b64decode('{payload}'))\""
    assert "Private chat" in (ExecTool._skill_reimplementation_error(command) or "")


def test_a_private_turn_never_asks_a_model_to_translate(tmp_path, monkeypatch):
    # The translator is the main runtime's model -- usually hosted. A call the
    # fixed mapping cannot place is refused inside a private turn instead.
    from types import SimpleNamespace

    from household.fork_compat import AgentRunner
    from nanobot.household import skill_translation as ST
    from nanobot.providers.base import ToolCallRequest

    d = tmp_path / "money"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: money\n---\n", encoding="utf-8")
    (d / "SKILL_PYTHON.md").write_text(
        "```python\ndef list_months(book=None):\n    return []\n```\n", encoding="utf-8")

    async def hosted(*a, **k):
        raise AssertionError("a private turn asked the translator model")
    monkeypatch.setattr(ST, "translate_skill_invocation", hosted)
    spec = SimpleNamespace(tools=SimpleNamespace(tool_names=["exec"]), model="m",
                           session_key="websocket:homeweb:user1:2026-12-15:private")
    token = private.PRIVATE_TURN.set(True)
    try:
        r = LLMResponse(content=None, tool_calls=[ToolCallRequest(
            id="c1", name="__skill_translate",
            arguments={"path": str(d / "SKILL.md"),
                       "invocation": {"skill": "money", "action": "get_balance"}})])
        out = asyncio.run(AgentRunner._maybe_translate_skill_calls(None, r, spec, []))
    finally:
        private.PRIVATE_TURN.reset(token)
    said = json.dumps(out.tool_calls[0].arguments)
    assert "not an action" in said and "list_months" in said
