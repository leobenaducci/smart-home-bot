"""Drawing a picture that no catalogue holds.

Most of what is pinned here is where the drawing goes (the house's own Studio)
and the download of a picture an endpoint answers with a link. That cannot go
through `get`: its allowlist exists because *the model* chose the URL. This URL
comes from the endpoint's reply, so `validate_url_target` is the right guard,
and nothing may reach the house.
"""

import importlib.util
import json
import pathlib

import pytest

_PATH = (pathlib.Path(__file__).resolve().parents[3]
         / "nanobot" / "household" / "skills_data" / "images" / "find_image.py")
_spec = importlib.util.spec_from_file_location("find_image", _PATH)
fi = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fi)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr(fi, "WORKSPACE", tmp_path)
    monkeypatch.setattr(fi, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setenv("IMAGE_API_MODEL", "everyday")
    monkeypatch.setenv("IMAGE_API_URL", "http://127.0.0.1:8083/v1/images/generations")
    monkeypatch.setenv("IMAGE_API_MODEL_HIGH", "good")
    monkeypatch.setenv("IMAGE_API_URL_HIGH", "http://127.0.0.1:8084/v1/images/generations")
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)


class TestWhichModel:
    """`_draw_endpoint` returns the whole (model, url, key) triple, so a model
    is never posted to the other role's endpoint."""

    def test_each_quality_has_its_own_pair(self):
        assert fi._draw_endpoint("high")[:2] == (
            "good", "http://127.0.0.1:8084/v1/images/generations")
        assert fi._draw_endpoint("normal")[:2] == (
            "everyday", "http://127.0.0.1:8083/v1/images/generations")

    def test_no_quality_means_the_everyday_one(self):
        assert fi._draw_endpoint("")[0] == "everyday"

    def test_it_falls_back_to_the_other_role(self, monkeypatch):
        monkeypatch.delenv("IMAGE_API_MODEL_HIGH")
        assert fi._draw_endpoint("high")[0] == "everyday"

    def test_a_model_with_no_endpoint_goes_nowhere(self, monkeypatch):
        """It used to mean Together, which no longer serves image models."""
        for k in ("IMAGE_API_URL", "IMAGE_API_URL_HIGH"):
            monkeypatch.delenv(k)
        monkeypatch.setenv("TOGETHER_API_KEY", "a-key")
        monkeypatch.setenv("TOGETHER_IMAGE_MODEL", "hosted/model")
        assert fi._draw_endpoint("normal") == ("", "", "")
        assert "admin" in fi.draw({"prompt": "globos"})["error"]


class TestItRefusesClearly:
    """The model's only feedback channel is this JSON, so it must say why."""

    def test_no_prompt(self):
        assert "prompt" in fi.draw({"action": "draw"})["error"]


class TestWhoPays:
    def test_paid_comes_off_the_credential_not_the_address(self, monkeypatch):
        """SKILL.md makes Alfred say who drew it, and it reads `paid` to do so.

        `IMAGE_API_URL` with an `IMAGE_API_KEY` is not the house, and
        announcing it as "el modelo de la casa" is a false statement about a
        bill and about where the prompt went.
        """
        import base64 as _b64

        class _R:
            def read(self):
                return json.dumps({"data": [
                    {"b64_json": _b64.b64encode(b"PNG").decode()}]}).encode()

            def __enter__(self): return self

            def __exit__(self, *a): return False

        monkeypatch.setattr(fi.urllib.request, "urlopen",
                            lambda req, timeout=None: _R())
        monkeypatch.setenv("IMAGE_API_MODEL", "local-model")
        monkeypatch.setenv("IMAGE_API_URL", "http://127.0.0.1:8083/v1/images/generations")

        out = fi.draw({"prompt": "globos", "filename": "a.png"})
        assert (out["local"], out["paid"]) == (True, False), out

        # Same address, now wanting a bearer: somebody's paid API.
        monkeypatch.setenv("IMAGE_API_KEY", "a-paid-key")
        out = fi.draw({"prompt": "globos", "filename": "b.png"})
        assert (out["local"], out["paid"]) == (False, True), out


class TestTheDownload:
    """`_save_drawn`, which is where a drawing can go wrong quietly."""

    def _serve(self, monkeypatch, ctype="image/png", body=b"\x89PNG-data",
               final_url=None):
        # `cdn.example.com` is a stand-in and does not resolve here, so the real
        # guard would reject it for the wrong reason. Everything else still goes
        # through the real one, which is what keeps the two checks below honest.
        real = fi.validate_url_target
        monkeypatch.setattr(fi, "validate_url_target", lambda u: (
            (True, "") if "cdn.example.com" in u else real(u)))
        class _R:
            headers = {"Content-Type": ctype}
            def geturl(self): return final_url or "https://cdn.example.com/x.png"
            def read(self, n=None): return body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        monkeypatch.setattr(fi.urllib.request, "urlopen", lambda *a, **k: _R())

    def test_the_endpoints_url_is_accepted_though_it_is_not_in_the_catalogue_allowlist(
            self, monkeypatch):
        """The whole reason this does not go through `get`."""
        assert not fi._host_allowed("https://cdn.example.com/x.png")
        self._serve(monkeypatch)
        out = fi._save_drawn("https://cdn.example.com/x.png", "globos.png", "m")
        assert out["file"] == "media/globos.png"
        assert out["model"] == "m"

    def test_a_private_address_is_refused(self):
        out = fi._save_drawn("http://192.168.1.11:5001/snapshot", "x.png", "m")
        assert "error" in out and "unusable" in out["error"]

    def test_and_so_is_a_redirect_into_the_house(self, monkeypatch):
        self._serve(monkeypatch, final_url="http://127.0.0.1:8080/secret.png")
        out = fi._save_drawn("https://cdn.example.com/x.png", "x.png", "m")
        assert "error" in out and "redirected" in out["error"]

    def test_something_that_is_not_an_image_is_refused(self, monkeypatch):
        self._serve(monkeypatch, ctype="text/html")
        assert "error" in fi._save_drawn("https://cdn.example.com/x.png", "x.png", "m")

    def test_an_oversized_picture_is_refused(self, monkeypatch):
        self._serve(monkeypatch, body=b"x" * (fi.MAX_BYTES + 1))
        out = fi._save_drawn("https://cdn.example.com/x.png", "x.png", "m")
        assert "MB" in out["error"]

    def test_the_name_cannot_walk_out_of_media(self, monkeypatch):
        self._serve(monkeypatch)
        out = fi._save_drawn("https://cdn.example.com/x.png", "../../etc/passwd", "m")
        # basename strips the walk; the extension comes from the content type,
        # since a drawn file arrives named after nothing in particular.
        assert out["file"] == "media/passwd.png"


class TestTheRequest:
    def _capture(self, monkeypatch, reply):
        seen = {}

        class _R:
            def read(self): return json.dumps(reply).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout=None):
            seen["body"] = json.loads(req.data.decode())
            seen["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return _R()

        monkeypatch.setattr(fi.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(
            fi, "_save_drawn",
            lambda url, name, model, local=False: {
                "file": "media/x.png", "local": local})
        return seen

    def test_it_sends_its_own_user_agent(self, monkeypatch):
        seen = self._capture(monkeypatch, {"data": [{"url": "https://cdn.example.com/x.png"}]})
        fi.draw({"prompt": "globos"})
        assert seen["headers"].get("User-agent".lower()) == fi.DRAW_UA

    def test_shape_picks_a_size(self, monkeypatch):
        seen = self._capture(monkeypatch, {"data": [{"url": "https://cdn.example.com/x.png"}]})
        fi.draw({"prompt": "globos", "shape": "portrait"})
        assert (seen["body"]["width"], seen["body"]["height"]) == (896, 1152)

    def test_an_unknown_shape_falls_back_to_the_size_every_model_takes(self, monkeypatch):
        seen = self._capture(monkeypatch, {"data": [{"url": "https://cdn.example.com/x.png"}]})
        fi.draw({"prompt": "globos", "shape": "banner"})
        assert (seen["body"]["width"], seen["body"]["height"]) == (1024, 1024)

    def test_base64_is_accepted_when_there_is_no_url(self, monkeypatch, tmp_path):
        import base64
        self._capture(monkeypatch, {"data": [{"b64_json": base64.b64encode(b"PNG").decode()}]})
        out = fi.draw({"prompt": "globos", "filename": "g.png"})
        assert out["file"] == "media/g.png"
        assert (tmp_path / "media" / "g.png").read_bytes() == b"PNG"


class TestItIsOfferedToTheModel:
    def test_draw_is_a_real_action(self):
        assert fi.ACTIONS["draw"] is fi.draw

    def test_search_and_get_still_are(self):
        assert set(fi.ACTIONS) == {"search", "get", "draw"}


class TestTheHouseStudio:
    """`studio:z_image` on an image slot (2026-09-28): the drawing goes to the
    house's Studio through the portal, as the person this assistant serves,
    and lands in their default Studio project -- or waits in its queue."""

    URL = "https://portal.test:21001/studio/v1/images/generations"

    @pytest.fixture(autouse=True)
    def _studio(self, monkeypatch):
        monkeypatch.setenv("IMAGE_API_MODEL", "z_image")
        monkeypatch.setenv("IMAGE_API_URL", self.URL)
        monkeypatch.setenv("HOMECORE_USER_ID", "999000111")
        monkeypatch.setenv("HOMECORE_PROXY_TOKEN", "member-token")

    def _answer(self, monkeypatch, payload):
        seen = {}

        class R:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(self.body).encode()

        def fake(req, timeout=None, context=None):
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            seen["context"] = context
            seen["body"] = json.loads(req.data)
            return R(payload)
        monkeypatch.setattr(fi.urllib.request, "urlopen", fake)
        return seen

    def test_it_goes_as_the_person_and_keeps_the_picture(self, monkeypatch):
        import base64
        seen = self._answer(monkeypatch, {"data": [{"b64_json": base64.b64encode(b"\x89PNGx").decode()}]})
        out = fi.draw({"prompt": "a boat", "filename": "boat.png"})
        assert seen["headers"]["x-proxy-user"] == "999000111"
        assert seen["headers"]["x-proxy-secret"] == "member-token"
        assert "authorization" not in seen["headers"]
        assert seen["context"] is not None                 # the portal's own certificate
        assert out["file"] == "media/boat.png" and out["local"] and not out["paid"]

    def test_a_busy_card_is_queued_not_a_picture(self, monkeypatch):
        self._answer(monkeypatch, {"queued": True, "position": 2, "starts_in": 900})
        out = fi.draw({"prompt": "a boat"})
        assert out["queued"] is True and "file" not in out
        assert out["starts_in_minutes"] == 15 and "NO" in out["message"]

    def test_high_quality_comes_to_the_conversation_later(self, monkeypatch):
        monkeypatch.setenv("IMAGE_API_MODEL_HIGH", "minimax_h3_image_pruned")
        monkeypatch.setenv("IMAGE_API_URL_HIGH", self.URL)
        monkeypatch.setenv("NANOBOT_SESSION_KEY", "websocket:homeweb:999000111:2026-12-09:1797000000000")
        seen = self._answer(monkeypatch, {"queued": True, "quality": "high", "starts_in": 60, "takes": 210,
                                          "comes_to_chat": True})
        out = fi.draw({"prompt": "a portrait", "quality": "high"})
        assert (seen["body"]["model"], seen["body"]["quality"]) == ("minimax_h3_image_pruned", "high")
        assert seen["body"]["origin"].endswith(":1797000000000")
        assert out["queued"] and out["ready_in_minutes"] == 4 and out["comes_to_chat"] and "NO" in out["message"]

    def test_the_room_assistant_has_no_person_to_draw_for(self, monkeypatch):
        monkeypatch.delenv("HOMECORE_USER_ID")
        seen = self._answer(monkeypatch, {})
        out = fi.draw({"prompt": "a boat"})
        assert "error" in out and "headers" not in seen

    def test_a_card_with_no_room_says_try_later(self, monkeypatch):
        import io

        def busy(req, timeout=None, context=None):
            raise fi.urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b"{}"))
        monkeypatch.setattr(fi.urllib.request, "urlopen", busy)
        assert "Try again" in fi.draw({"prompt": "a boat"})["error"]
