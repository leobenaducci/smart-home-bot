"""The immich skill, against a fake Immich: each person's own key, links the
chat can show, and the failures said plainly rather than as an empty result."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[2] / "nanobot/household/skills_data/immich/SKILL_PYTHON.md"
U1 = "11111111-1111-1111-1111-111111111111"
U2 = "22222222-2222-2222-2222-222222222222"
ALB = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
# An asset Immich lists but has no preview for, and one with no image at all.
NOPREV = "33333333-3333-3333-3333-333333333333"
GONE = "44444444-4444-4444-4444-444444444444"


def _asset(i, city="Springfield"):
    return {"id": i, "type": "IMAGE", "localDateTime": "2026-07-04T18:30:00.000Z",
            "originalFileName": f"IMG_{i[:4]}.jpg",
            "exifInfo": {"city": city, "country": "Testland"}}


@pytest.fixture(scope="module")
def immich():
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _j(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b)

        def do(self):
            if self.headers.get("x-api-key") != "good":
                return self._j({"message": "Invalid API key"}, 401)
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"null") if n else None
            seen.append((self.command, self.path, body))
            p = self.path
            if p == "/api/search/smart":
                if body.get("query") == "broken":
                    return self._j({"assets": {"items": [_asset(GONE), _asset(U1), _asset(U2)],
                                               "total": 3}})
                return self._j({"assets": {"items": [_asset(U1), _asset(U2)], "total": 2}})
            if p == "/api/search/metadata":
                return self._j({"assets": {"items": [_asset(U2, "Shelbyville")], "total": 1}})
            if p.startswith("/api/people"):
                return self._j({"people": [{"id": "p1", "name": "Juana"}, {"id": "p2", "name": ""}]})
            if p == "/api/albums" and self.command == "GET":
                return self._j([{"id": ALB, "albumName": "Cumple Nico", "assetCount": 1}])
            if p == "/api/albums" and self.command == "POST":
                return self._j({"id": "new", "albumName": body["albumName"],
                                "assetCount": len(body["assetIds"])})
            if p == f"/api/albums/{ALB}":
                return self._j({"albumName": "Cumple Nico", "assetCount": 1, "assets": [_asset(U1)]})
            if p == f"/api/albums/{ALB}/assets":
                return self._j([{"id": i, "success": i == U1,
                                 "error": None if i == U1 else "duplicate"} for i in body["ids"]])
            if GONE in p or (NOPREV in p and p.endswith("size=preview")):
                return self._j({"message": "Asset media not found"}, 404)
            if re.fullmatch(r"/api/assets/[0-9a-f-]+/thumbnail\?size=(preview|thumbnail)", p):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"\xff\xd8JPEG")
                return
            if re.fullmatch(r"/api/assets/[0-9a-f-]+", p):
                return self._j({**_asset(U1), "people": [{"name": "Juana"}],
                                "exifInfo": {"make": "Pixel", "model": "8"}})
            return self._j({"message": "nope"}, 404)

        do_GET = do_POST = do_PUT = do

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", seen
    srv.shutdown()


@pytest.fixture
def run(immich, monkeypatch, tmp_path):
    url, seen = immich
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("IMMICH_URL", url)
    code = re.search(r"```python\n(.*?)```", SKILL.read_text(), re.S).group(1)

    def call(key, action, **kw):
        monkeypatch.setenv("IMMICH_API_KEY", key)
        ns: dict = {}
        exec(compile(code, str(SKILL), "exec"), ns)
        return ns[action](**kw)
    call.seen = seen
    return call


def test_no_key_is_said_not_searched(run):
    assert run("", "search_photos", query="dog")["error"] == "no_key"


def test_a_refused_key_is_unauthorized(run):
    assert run("bad", "list_albums")["error"] == "unauthorized"


def test_smart_search_hands_back_links_the_chat_shows(run):
    r = run("good", "search_photos", query="dog snow")
    assert r["count"] == 2
    assert r["message"].count("](download:media/immich_") == 2
    assert all(Path(p["file_path"]).exists() for p in r["photos"])


def test_dates_and_a_person_become_one_metadata_query(run):
    r = run("good", "find_photos", person="juana",
            taken_after="2026-07-01", taken_before="2026-07-31")
    q = [s for s in run.seen if s[1] == "/api/search/metadata"][-1][2]
    assert q["personIds"] == ["p1"]
    assert q["takenAfter"].startswith("2026-07-01T00")
    assert q["takenBefore"].startswith("2026-07-31T23")
    assert r["photos"][0]["place"] == "Shelbyville, Testland"


def test_an_unknown_person_is_explained(run):
    r = run("good", "find_photos", person="Nobody")
    assert r["count"] == 0 and "list_people" in r["message"]


def test_a_search_with_nothing_to_go_on_is_refused(run):
    assert run("good", "find_photos")["error"] == "bad_query"


def test_albums_by_name_and_adding_to_them(run):
    assert run("good", "album_photos", album="cumple")["album"] == "Cumple Nico"
    assert run("good", "album_photos", album="Nope")["error"] == "no_album"
    r = run("good", "add_to_album", album="Cumple Nico", ids=[U1, U2])
    assert r["added"] == 1 and r["already_there"] == 1
    assert run("good", "create_album", name="Viaje", ids=f"{U1}, {U2}")["photos"] == 2


def test_an_id_cannot_walk_out_of_the_assets_path(run):
    run("good", "show_photo", id="../../users")
    assert "/.." not in run.seen[-1][1]


def test_every_action_is_routed_to_this_skill():
    from nanobot.household import text_calls
    doc = (SKILL.parent / "SKILL.md").read_text()
    for action in ("search_photos", "find_photos", "list_albums", "album_photos",
                   "show_photo", "photo_info", "create_album", "add_to_album"):
        assert action in doc
        assert text_calls._ACTION_TO_SKILL[action] == "immich"


def test_a_described_search_takes_the_dates_too(run):
    run("good", "search_photos", query="birthday", taken_after="2018-04-12",
        taken_before="2018-04-26", limit="3")
    q = [x for x in run.seen if x[1] == "/api/search/smart"][-1][2]
    assert q["query"] == "birthday"
    assert q["takenAfter"].startswith("2018-04-12T00")
    assert q["takenBefore"].startswith("2018-04-26T23")


def test_a_photo_without_an_image_is_skipped_not_shown(run):
    r = run("good", "search_photos", query="broken", limit=2)
    assert r["photos"][0]["unavailable"] is True
    assert r["message"].count("](download:media/immich_") == 2


def test_a_missing_preview_falls_back_to_the_thumbnail(run):
    assert "link" in run("good", "show_photo", id=NOPREV)


def test_several_photos_are_shown_in_one_call(run):
    before = len(run.seen)
    r = run("good", "show_photo", ids=[U1, U2, GONE])
    assert r["message"].count("](download:media/immich_") == 2
    assert r["unavailable"] == [GONE]
    assert not any("/thumbnail" not in x[1] for x in run.seen[before:])
