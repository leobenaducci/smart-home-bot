"""`alfred-skill`: every household skill behind one command, for pi's tools."""
import json
from pathlib import Path

import pytest

from nanobot.household.harness import alfred_skill as A

GUIDE = """```python
import json
def get_thing(name):
    return {"thing": name}
def set_thing(name, value):
    return {"ok": True, "name": name, "value": value}
```
"""


def skill(root: Path, name: str, desc: str, guide: str | None = GUIDE):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f'---\nname: {name}\ndescription: "{desc}"\n---\n# {name}\n')
    if guide is not None:
        (d / "SKILL_PYTHON.md").write_text(guide)


@pytest.fixture()
def roots(tmp_path, monkeypatch):
    ws, builtin = tmp_path / "ws", tmp_path / "builtin"
    monkeypatch.setattr(A, "BUILTIN_SKILLS_DIR", builtin)
    monkeypatch.setattr(A, "_settings", lambda: (ws, {"off"}))
    return ws, builtin


def test_found_in_the_loaders_order(roots):
    """Workspace, then a service's remote skill, then the builtin -- SkillsLoader's order."""
    ws, builtin = roots
    skill(builtin, "lights", "builtin")
    skill(ws / ".skills-remote", "lights", "remote")
    assert A.find("lights") == ws / ".skills-remote" / "lights" / "SKILL.md"
    skill(ws / "skills", "lights", "workspace")
    assert A.find("lights") == ws / "skills" / "lights" / "SKILL.md"


def test_a_disabled_skill_is_off_here_too(roots):
    _, builtin = roots
    skill(builtin, "off", "switched off for this member")
    assert A.find("off") is None
    assert "off" not in [s["skill"] for s in A.list_skills()]


def test_a_name_cannot_walk_out_of_the_skill_roots(roots):
    assert A.find("../../etc") is None and A.find("") is None


def test_list_has_web_and_only_runnable_skills(roots):
    _, builtin = roots
    skill(builtin, "thing", "a thing")
    skill(builtin, "docs-only", "no python guide", guide=None)
    names = [s["skill"] for s in A.list_skills()]
    assert names[0] == "web" and "thing" in names and "docs-only" not in names
    assert next(s for s in A.list_skills() if s["skill"] == "thing")["actions"] == ["get_thing", "set_thing"]


def test_an_action_runs_through_the_runners_translation(roots):
    _, builtin = roots
    skill(builtin, "thing", "a thing")
    code, out = A.run("thing", "set_thing", {"name": "lamp", "value": 3})
    assert code == 0 and json.loads(out) == {"ok": True, "name": "lamp", "value": 3}


def test_wrong_names_say_what_exists(roots):
    _, builtin = roots
    skill(builtin, "thing", "a thing")
    code, out = A.run("thing", "nope", {})
    assert code == 2 and json.loads(out)["actions"] == ["get_thing", "set_thing"]
    code, out = A.run("nope", "x", {})
    assert code == 2 and "thing" in json.loads(out)["skills"]


def test_bad_json_is_an_error_not_a_crash(roots, capsys):
    assert A.main(["thing", "get_thing", "{not json"]) == 2
    assert "not valid JSON" in capsys.readouterr().out


def test_args_cannot_change_the_action(roots):
    """A read call carrying {"action": "set_thing"} used to run set_thing."""
    _, builtin = roots
    skill(builtin, "thing", "a thing")
    code, out = A.run("thing", "get_thing", {"name": "x", "action": "set_thing"})
    assert code == 2 and "may not contain" in json.loads(out)["error"]


@pytest.mark.parametrize("action,args", [("search", {"query": "q"}), ("fetch", {"url": "https://example.com"})])
def test_web_builds_its_tools_from_todays_config(monkeypatch, tmp_path, action, args):
    # The real config shape, not a stub: a field upstream renamed (web.proxy ->
    # use_proxy) crashed every search and fetch and no test saw it.
    from nanobot.agent.tools import web as W
    from nanobot.config.schema import Config
    import nanobot.config.loader as L
    conf = Config.model_validate({"tools": {"web": {"search": {"provider": "searxng", "baseUrl": "http://s"}}}})
    monkeypatch.setattr(L, "load_config", lambda *a, **k: conf)
    seen = {}

    async def fake_execute(self, **kw):
        seen.update(kw, proxy=self.proxy, cls=type(self).__name__)
        return "ok"
    monkeypatch.setattr(W.WebSearchTool, "execute", fake_execute)
    monkeypatch.setattr(W.WebFetchTool, "execute", fake_execute)
    code, out = A._web(action, args)
    assert (code, out) == (0, "ok")
    assert seen["proxy"] is None
    if action == "search":
        assert seen["cls"] == "WebSearchTool"
    else:
        assert seen["cls"] == "WebFetchTool"


def test_a_long_page_comes_in_parts_with_where_the_next_starts(monkeypatch):
    """2026-12-07: pages came back cut at 8,000 characters with no way to the
    rest; the model searched elsewhere for what the official PDF said."""
    from nanobot.agent.tools import web as W
    from nanobot.config.schema import Config
    import nanobot.config.loader as L
    monkeypatch.setattr(L, "load_config", lambda *a, **k: Config.model_validate({}))
    page = "".join(f"{i:05d}" for i in range(1200))          # 6,000 characters
    asked = []

    async def fake_execute(self, url, max_chars):
        asked.append(max_chars)
        return json.dumps({"url": url, "text": page[:max_chars], "truncated": max_chars < len(page),
                           "length": min(max_chars, len(page))})
    monkeypatch.setattr(W.WebFetchTool, "execute", fake_execute)
    code, out = A._web("fetch", {"url": "https://x", "maxChars": 2500})
    first = json.loads(out)
    assert code == 0 and first["text"] == page[:2500] and first["truncated"] and first["next_from"] == 2500
    code, out = A._web("fetch", {"url": "https://x", "maxChars": 2500, "from": first["next_from"]})
    second = json.loads(out)
    assert second["text"] == page[2500:5000] and second["next_from"] == 5000 and asked[-1] == 5000
    code, out = A._web("fetch", {"url": "https://x", "maxChars": 2500, "from": 5000})
    last = json.loads(out)
    assert last["text"] == page[5000:] and not last["truncated"] and "next_from" not in last


def test_every_part_of_a_page_is_marked_as_data(monkeypatch):
    """2026-12-07 review: only the first part kept the tool's banner."""
    from nanobot.agent.tools import web as W
    from nanobot.config.schema import Config
    import nanobot.config.loader as L
    monkeypatch.setattr(L, "load_config", lambda *a, **k: Config.model_validate({}))
    page = "x" * 5000

    async def fake_execute(self, url, max_chars):
        body = page[:max_chars]
        return json.dumps({"url": url, "text": f"{W._UNTRUSTED_BANNER}\n\n{body}",
                           "truncated": max_chars < len(page)})
    monkeypatch.setattr(W.WebFetchTool, "execute", fake_execute)
    for start in (0, 2000, 4000):
        d = json.loads(A._web("fetch", {"url": "https://x", "maxChars": 2000, "from": start})[1])
        assert d["text"].startswith(W._UNTRUSTED_BANNER), start
        assert d["text"][len(W._UNTRUSTED_BANNER) + 2:] == page[start:start + 2000], start
    first = json.loads(A._web("fetch", {"url": "https://x", "maxChars": 2000})[1])
    assert first["next_from"] == 2000 and first["length"] == 2000


# --- the house's devices, from a background task ------------------------------------

class _Server:
    url = "http://home-devices.test/mcp"
    headers = {"Authorization": "Bearer t"}


def test_devices_reads_the_house_through_the_instances_own_server(roots, monkeypatch):
    sent = []

    class Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(self.body).encode()

    def urlopen(req, timeout):
        sent.append((req.full_url, dict(req.header_items()), json.loads(req.data)))
        return Resp({"jsonrpc": "2.0", "id": 1, "result": {
            "content": [{"type": "text", "text": json.dumps({"floors": [{"name": "Casa"}]})}]}})

    monkeypatch.setattr(A, "_devices_server", lambda: _Server())
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert [s["skill"] for s in A.list_skills()][:2] == ["web", "devices"]
    code, out = A.run("devices", "rooms", {})
    assert code == 0 and json.loads(out) == {"floors": [{"name": "Casa"}]}
    url, headers, body = sent[0]
    assert url == _Server.url and headers["Authorization"] == "Bearer t"
    assert body["params"] == {"name": "rooms", "arguments": {}}


def test_devices_cannot_switch_or_dim_anything(roots, monkeypatch):
    monkeypatch.setattr(A, "_devices_server", lambda: _Server())
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("nothing may be sent"))
    code, out = A.run("devices", "set", {"device": "Luz Tomi", "action": "on"})
    assert code == 2 and "no action 'set'" in out
    code, out = A.run("devices", "label", {"device": "WiZ bulb C1D2", "match": True})
    assert code == 2 and "match" in out


def test_no_devices_server_no_devices_entry(roots, monkeypatch):
    monkeypatch.setattr(A, "_devices_server", lambda: None)
    assert "devices" not in [s["skill"] for s in A.list_skills()]
