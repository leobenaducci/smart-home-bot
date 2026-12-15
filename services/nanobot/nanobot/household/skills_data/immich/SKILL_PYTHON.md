```python
import json, os, re, urllib.error, urllib.parse, urllib.request

BASE = os.environ.get("IMMICH_URL", "").rstrip("/")
KEY = os.environ.get("IMMICH_API_KEY", "")
SHOW = 6  # photos fetched and shown per answer

def _media_dir():
    d = os.path.expanduser("~/.nanobot/workspace/media")
    os.makedirs(d, exist_ok=True)
    return d

def _call(path, method="GET", data=None, raw=False):
    # The key goes in a header from the environment, never on a command line:
    # exec logs every command, and a key in one is a key anybody can read.
    if not KEY:
        return {"error": "no_key",
                "message": "This person has no Immich API key yet; it is set on their admin page."}
    if not BASE:
        return {"error": "unreachable", "message": "IMMICH_URL is not set."}
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(f"{BASE}/api/{path}", data=body, method=method,
                                 headers={"x-api-key": KEY, "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if body else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        if e.code == 401:
            return {"error": "unauthorized", "message": "The Immich key was refused."}
        if e.code == 403:
            return {"error": "forbidden",
                    "message": "The Immich key lacks the permission for this: " + detail}
        return {"error": f"http_{e.code}", "message": detail}
    except Exception as e:  # noqa: BLE001
        return {"error": "unreachable", "message": f"Immich did not answer: {e}"}
    if raw:
        return payload
    try:
        return json.loads(payload or b"null")
    except ValueError:
        return {"error": "bad_answer", "message": payload[:200].decode("utf-8", "replace")}

def _failed(x):
    return isinstance(x, dict) and "error" in x and len(x) <= 2

def _brief(a):
    exif = a.get("exifInfo") or {}
    place = ", ".join(p for p in (exif.get("city"), exif.get("country")) if p)
    return {"id": a.get("id"),
            "taken": (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:16].replace("T", " "),
            "place": place or None,
            "type": (a.get("type") or "").lower(),
            "name": a.get("originalFileName")}

def _fetch(asset_id):
    safe = re.sub(r"[^A-Za-z0-9-]", "", str(asset_id))
    if not safe:
        return {"error": "bad_id", "message": "No photo id given."}
    # Immich answers 404 "Asset media not found" for a photo whose preview was
    # never generated; the small thumbnail often exists anyway.
    data = _call(f"assets/{safe}/thumbnail?size=preview", raw=True)
    if _failed(data) and data["error"] == "http_404":
        data = _call(f"assets/{safe}/thumbnail?size=thumbnail", raw=True)
    if _failed(data):
        if data["error"] == "http_404":
            return {"error": "unavailable", "id": safe,
                    "message": "Immich has no image for this one; pick another."}
        return data
    name = f"immich_{safe[:8]}.jpg"
    path = os.path.join(_media_dir(), name)
    with open(path, "wb") as f:
        f.write(data)
    return {"file_path": path, "link": f"[{name}](download:media/{name})"}

def _limit(limit):
    try:
        return max(0, min(int(limit or SHOW), SHOW))
    except (TypeError, ValueError):
        return SHOW

def _present(assets, total=None, limit=SHOW):
    found = [_brief(a) for a in assets]
    shown = []
    want = _limit(limit)
    # Show the first `want` that Immich can actually serve: one without an
    # image is marked and skipped, so the model never has to retry it.
    for b in found:
        if len(shown) >= want:
            break
        got = _fetch(b["id"])
        if "link" in got:
            b.update(got)
            shown.append(b["link"])
        elif got.get("error") == "unavailable":
            b["unavailable"] = True
        else:
            break  # Immich itself is failing: don't hammer it
    total = len(found) if total is None else total
    out = {"count": total, "photos": found}
    if not found:
        out["message"] = "Nothing matched."
    else:
        more = total - len(shown)
        out["message"] = "\n".join(shown) + (f"\n(+{more} more)" if more > 0 else "")
    return out

def _items(res):
    assets = (res or {}).get("assets") or {}
    return assets.get("items") or [], assets.get("total")

def search_photos(query="", limit=SHOW, taken_after=None, taken_before=None,
                  person=None, city=None, country=None, **kw):
    if not str(query).strip():
        return {"error": "bad_query", "message": "Say what to look for."}
    q = {"query": str(query), "size": 50}
    f = _filters(taken_after, taken_before, person, city, country)
    if "error" in f or "count" in f:
        return f
    q.update(f)
    res = _call("search/smart", "POST", q)
    if _failed(res):
        return res
    items, total = _items(res)
    return _present(items, total, limit)

def _person_ids(person):
    people = list_people()
    if _failed(people):
        return people
    want = str(person).strip().lower()
    ids = [p["id"] for p in people["people"] if p["name"].lower() == want]
    ids = ids or [p["id"] for p in people["people"] if want in p["name"].lower()]
    return ids

def _day(value, end=False):
    v = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return v + ("T23:59:59.999Z" if end else "T00:00:00.000Z")
    return v

def _filters(taken_after=None, taken_before=None, person=None, city=None, country=None):
    q = {}
    if taken_after:
        q["takenAfter"] = _day(taken_after)
    if taken_before:
        q["takenBefore"] = _day(taken_before, end=True)
    if city:
        q["city"] = str(city)
    if country:
        q["country"] = str(country)
    if person:
        ids = _person_ids(person)
        if _failed(ids):
            return ids
        if not ids:
            return {"count": 0, "photos": [],
                    "message": f"Immich knows nobody called {person}. list_people shows who it knows."}
        q["personIds"] = ids[:1]
    return q

def find_photos(taken_after=None, taken_before=None, person=None, city=None,
                country=None, limit=SHOW, **kw):
    f = _filters(taken_after, taken_before, person, city, country)
    if "error" in f or "count" in f:
        return f
    if not f:
        return {"error": "bad_query", "message": "Give a date, a place or a person."}
    q = {"size": 100, "order": "desc", "withExif": True, **f}
    res = _call("search/metadata", "POST", q)
    if _failed(res):
        return res
    items, total = _items(res)
    return _present(items, total, limit)

def list_people(**kw):
    res = _call("people?withHidden=false&size=500")
    if _failed(res):
        return res
    people = res.get("people") if isinstance(res, dict) else res
    return {"people": [{"id": p["id"], "name": p["name"]}
                       for p in (people or []) if p.get("name")]}

def list_albums(**kw):
    res = _call("albums")
    if _failed(res):
        return res
    return {"albums": [{"id": a["id"], "name": a.get("albumName"),
                        "photos": a.get("assetCount"),
                        "shared": bool(a.get("shared"))} for a in res]}

def _album_id(album):
    a = str(album).strip()
    if re.fullmatch(r"[0-9a-fA-F-]{36}", a):
        return a
    albums = list_albums()
    if _failed(albums):
        return albums
    match = [x["id"] for x in albums["albums"] if (x["name"] or "").lower() == a.lower()]
    match = match or [x["id"] for x in albums["albums"] if a.lower() in (x["name"] or "").lower()]
    return match[0] if match else None

def album_photos(album="", limit=SHOW, **kw):
    aid = _album_id(album)
    if _failed(aid):
        return aid
    if not aid:
        return {"error": "no_album", "message": f"No album called {album}."}
    res = _call(f"albums/{aid}")
    if _failed(res):
        return res
    out = _present(res.get("assets") or [], res.get("assetCount"), limit)
    out["album"] = res.get("albumName")
    return out

def show_photo(id="", ids=None, **kw):
    # Several at once: one call for the three the person picked, not three.
    many = _ids(ids) if ids else []
    if not many:
        got = _fetch(id)
        if "link" in got:
            got["message"] = got["link"]
        return got
    shown, missing = [], []
    for i in many[:SHOW]:
        got = _fetch(i)
        if "link" in got:
            shown.append(got)
        elif got.get("error") == "unavailable":
            missing.append(i)
        else:
            return got
    out = {"photos": shown, "message": "\n".join(g["link"] for g in shown)}
    if missing:
        out["unavailable"] = missing
    if len(many) > SHOW:
        out["not_shown"] = many[SHOW:]
    return out

def photo_info(id="", **kw):
    safe = re.sub(r"[^A-Za-z0-9-]", "", str(id))
    res = _call(f"assets/{safe}")
    if _failed(res):
        return res
    exif = res.get("exifInfo") or {}
    return {**_brief(res),
            "camera": " ".join(x for x in (exif.get("make"), exif.get("model")) if x) or None,
            "description": exif.get("description") or None,
            "people": [p.get("name") for p in (res.get("people") or []) if p.get("name")],
            "favorite": res.get("isFavorite")}

def _ids(ids):
    if isinstance(ids, str):
        ids = re.split(r"[\s,]+", ids)
    return [re.sub(r"[^A-Za-z0-9-]", "", str(i)) for i in (ids or []) if str(i).strip()]

def create_album(name="", ids=None, **kw):
    if not str(name).strip():
        return {"error": "bad_name", "message": "An album needs a name."}
    res = _call("albums", "POST", {"albumName": str(name).strip(), "assetIds": _ids(ids)})
    if _failed(res):
        return res
    return {"album": res.get("albumName"), "id": res.get("id"),
            "photos": res.get("assetCount", len(_ids(ids)))}

def add_to_album(album="", ids=None, **kw):
    aid = _album_id(album)
    if _failed(aid):
        return aid
    if not aid:
        return {"error": "no_album", "message": f"No album called {album}. create_album makes one."}
    res = _call(f"albums/{aid}/assets", "PUT", {"ids": _ids(ids)})
    if _failed(res):
        return res
    added = [r for r in (res or []) if r.get("success")]
    return {"album": album, "added": len(added),
            "already_there": sum(1 for r in (res or []) if r.get("error") == "duplicate")}
```
