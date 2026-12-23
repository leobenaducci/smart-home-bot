"""The theme's backdrop, drawn by the house's own Studio.

From 2026-12-20 both image roles pointed at the Studio and every backdrop
failed: the script sent no member token and refused the portal's certificate.
The theme was saved without a picture, so nobody was told.
"""

import base64
import importlib.util
import io
import json
import pathlib
import sys

import pytest

_PATH = (pathlib.Path(__file__).resolve().parents[3]
         / "nanobot" / "household" / "skills_data" / "theme" / "scripts" / "theme.py")
URL = "https://portal.test:21001/studio/v1/images/generations"
COLORS = {"plaster": "#F2EDE2", "paper": "#FBF8F1", "paper-2": "#FFFFFF",
          "ink": "#2B2A24", "ink-soft": "#5F5C52", "wall": "#3D4A2E",
          "wall-fg": "#F3EEDF", "wall-dim": "#8E937C", "olive": "#5C6B45",
          "olive-2": "#7B8B5E", "honey": "#C6892B", "honey-lt": "#EBD9B4",
          "clay": "#A6462F", "line": "#E2DACA"}


def _load(monkeypatch, **env):
    for k in ("IMAGE_API_MODEL", "IMAGE_API_URL", "IMAGE_API_MODEL_HIGH",
              "IMAGE_API_URL_HIGH", "IMAGE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    base = {"HOMECORE_USER_ID": "999000111", "HOMECORE_PROXY_TOKEN": "member-token"}
    for k, v in {**base, **env}.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("theme_under_test", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def studio(monkeypatch):
    return _load(monkeypatch, IMAGE_API_MODEL="z_image", IMAGE_API_URL=URL)


def _answer(monkeypatch, mod, payload=None, error=None):
    seen = {}

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps(payload).encode()

    def fake(req, timeout=None, context=None):
        seen.update(url=req.full_url, context=context, body=json.loads(req.data),
                    headers={k.lower(): v for k, v in req.header_items()})
        if error:
            raise mod.urllib.error.HTTPError(req.full_url, error[0], "x", {}, io.BytesIO(error[1]))
        return R()
    monkeypatch.setattr(mod.urllib.request, "urlopen", fake)
    return seen


def test_it_goes_to_the_studio_as_the_person(monkeypatch, studio):
    pic = base64.b64encode(b"\x89PNGx").decode()
    seen = _answer(monkeypatch, studio, {"data": [{"b64_json": pic}]})
    assert studio._generate("soft grain", COLORS) == (pic, "png", None)
    assert seen["url"] == URL
    assert seen["body"]["backdrop"] is True
    assert seen["headers"]["x-proxy-user"] == "999000111"
    assert seen["headers"]["x-proxy-secret"] == "member-token"
    assert "authorization" not in seen["headers"]
    assert seen["context"] is not None


def test_a_jpeg_is_called_a_jpeg(monkeypatch, studio):
    pic = base64.b64encode(b"\xff\xd8\xff\xe0x").decode()
    _answer(monkeypatch, studio, {"data": [{"b64_json": pic}]})
    assert studio._generate("soft grain", COLORS)[1] == "jpeg"


def test_a_busy_card_is_said_not_an_error_about_no_image(monkeypatch, studio):
    _answer(monkeypatch, studio, {"queued": True, "starts_in": 600})
    b64, _, why = studio._generate("soft grain", COLORS)
    assert b64 is None and "queued" in why and "10 min" in why


def test_nothing_configured_calls_nobody(monkeypatch):
    mod = _load(monkeypatch, TOGETHER_API_KEY="a-key", TOGETHER_IMAGE_MODEL="hosted/model")
    seen = _answer(monkeypatch, mod, {})
    assert "admin page" in mod._generate("x", COLORS)[2] and not seen


def test_an_assistant_with_no_person_calls_nobody(monkeypatch):
    mod = _load(monkeypatch, IMAGE_API_MODEL="z_image", IMAGE_API_URL=URL, HOMECORE_USER_ID="")
    seen = _answer(monkeypatch, mod, {})
    assert "person" in mod._generate("x", COLORS)[2] and not seen


@pytest.mark.parametrize("error,want", [
    ((400, b'{"detail":"prompt is required"}'), "ok"),
    ((401, b'{"error":"No autenticado"}'), "failed")])
def test_check_asks_without_drawing(monkeypatch, capsys, studio, error, want):
    _answer(monkeypatch, studio, error=error)
    monkeypatch.setattr(sys, "argv", ["theme.py", '{"action":"check"}'])
    studio.main()
    assert json.loads(capsys.readouterr().out)["test"] == want


def test_a_whole_picture_reaches_the_portal(monkeypatch, studio):
    """One command-line argument holds 128 KB; a backdrop is several times that."""
    seen = {}

    class Done:
        returncode, stdout, stderr = 0, "{}", ""

    def run(cmd, input=None, **kw):
        seen.update(cmd=cmd, input=input)
        return Done()
    monkeypatch.setattr(studio.subprocess, "run", run)
    studio._homeweb("POST", "/theme/api/set", {"backdrop_png": "x" * 300_000})
    assert max(map(len, seen["cmd"])) < 1000
    assert len(json.loads(seen["input"])["backdrop_png"]) == 300_000
