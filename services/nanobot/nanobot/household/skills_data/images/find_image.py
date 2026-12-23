#!/usr/bin/env python3
"""
Find and download openly-licensed images for Alfred.
Usage: python3 find_image.py '<json>'

    {"action": "search", "query": "cordillera", "type": "photo", "limit": 6}
    {"action": "get", "url": "https://...", "filename": "cerro.jpg",
     "attribution": "..."}

Two sources, both free and neither needing an API key:

- **Openverse** (openverse.org, WordPress) aggregates the openly-licensed
  catalogues — Flickr, Wikimedia, Nappy, museums — and is the right default for
  photographs and illustrations.
- **Wikimedia Commons** is where the diagrams, maps and **SVGs** are, which
  Openverse indexes unevenly.

Everything returned carries its licence and the attribution string. That is not
decoration: most of these licences require credit, and an image used in a
document Alfred hands to the family without it is a licence breach committed on
their behalf.
"""
import base64, json, mimetypes, os, re, ssl, sys, urllib.error, urllib.parse, urllib.request
from pathlib import Path

from nanobot.security.network import validate_url_target

WORKSPACE = Path(os.environ.get("NANOBOT_WORKSPACE", os.path.expanduser("~/.nanobot/workspace")))
MEDIA_DIR = WORKSPACE / "media"

OPENVERSE_API = "https://api.openverse.org/v1/images/"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"

# Only these hosts are ever fetched from. The model chooses a URL, and a URL
# chosen by a model is input: without this, "download this image" is a request
# to fetch anything reachable from the container, including the house's own
# services. Downloads are limited to what one of the two searches returned.
ALLOWED_DOWNLOAD_SUFFIXES = (
    ".openverse.org", ".wikimedia.org", ".wikipedia.org", ".wmcloud.org",
    ".staticflickr.com", ".flickr.com", ".smithsonianmag.com", ".si.edu",
    ".metmuseum.org", ".rawpixel.com", ".nappy.co", ".stocksnap.io",
    ".pexels.com", ".unsplash.com", ".freesvg.org", ".openclipart.org",
)
# http(s) only. The allowlist is about *where*; this is about *how* — urllib
# also speaks ftp: and file:, and neither has any business here.
ALLOWED_SCHEMES = ("http", "https")
MAX_BYTES = 12 * 1024 * 1024
TIMEOUT_S = 20
# 1..20, and never a traceback: `limit` arrives inside a model-authored JSON
# blob, and the model's only feedback channel is this script's stdout, which is
# documented to be JSON.
LIMIT_MIN, LIMIT_MAX, LIMIT_DEFAULT = 1, 20, 6


def _as_limit(raw):
    try:
        return max(LIMIT_MIN, min(int(raw), LIMIT_MAX))
    except (TypeError, ValueError):
        return LIMIT_DEFAULT
# Openverse rejects requests without one, and it is the polite thing to send.
UA = "AlfredHomeAssistant/1.0 (household assistant; +https://github.com/HKUDS/nanobot)"

TYPES = {
    # (openverse category, commons search qualifier)
    "photo": ("photograph", "filetype:bitmap"),
    "illustration": ("illustration", "filetype:drawing"),
    "drawing": ("illustration", "filetype:drawing"),
    "svg": (None, "filetype:drawing filemime:image/svg+xml"),
    "diagram": (None, "filetype:drawing"),
    "any": (None, None),
}


def _get(url, params=None):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _attribution(title, creator, license_name, license_url, source_url):
    """A credit line that satisfies CC-BY-style attribution: what, by whom,
    under which licence, and where it came from."""
    bits = [f'"{title}"' if title else "Imagen"]
    if creator:
        bits.append(f"de {creator}")
    if license_name:
        lic = license_name.upper().replace("_", "-")
        bits.append(f"({lic}{f' — {license_url}' if license_url else ''})")
    if source_url:
        bits.append(f"via {source_url}")
    return " ".join(bits)


def _search_openverse(query, kind, limit):
    category = TYPES.get(kind, TYPES["any"])[0]
    params = {"q": query, "page_size": limit}
    if category:
        params["category"] = category
    if kind == "svg":
        params["extension"] = "svg"
    try:
        data = _get(OPENVERSE_API, params)
    except Exception as e:
        return [], f"openverse: {e}"
    out = []
    for r in data.get("results", []):
        out.append({
            "source": "openverse",
            "title": r.get("title") or "",
            "creator": r.get("creator") or "",
            "license": r.get("license") or "",
            "license_url": r.get("license_url") or "",
            "url": r.get("url") or "",
            "thumbnail": r.get("thumbnail") or "",
            "page": r.get("foreign_landing_url") or "",
            "filetype": r.get("filetype") or "",
            "width": r.get("width"), "height": r.get("height"),
            "attribution": r.get("attribution") or _attribution(
                r.get("title"), r.get("creator"), r.get("license"),
                r.get("license_url"), r.get("foreign_landing_url")),
        })
    return out, None


def _search_commons(query, kind, limit):
    qualifier = TYPES.get(kind, TYPES["any"])[1]
    search = f"{qualifier} {query}".strip() if qualifier else query
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": search, "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "640",
    }
    try:
        data = _get(COMMONS_API, params)
    except Exception as e:
        return [], f"commons: {e}"
    out = []
    for page in (data.get("query", {}).get("pages", {}) or {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}

        title = (page.get("title") or "").removeprefix("File:")
        artist = _meta_text(meta, "Artist")
        licence = _meta_text(meta, "LicenseShortName")
        licence_url = _meta_text(meta, "LicenseUrl")
        out.append({
            "source": "wikimedia commons",
            "title": title,
            "creator": artist,
            "license": licence,
            "license_url": licence_url,
            "url": info.get("url") or "",
            "thumbnail": info.get("thumburl") or "",
            "page": info.get("descriptionurl") or "",
            "filetype": (info.get("mime") or "").split("/")[-1],
            "width": info.get("width"), "height": info.get("height"),
            "attribution": _attribution(title, artist, licence, licence_url,
                                        info.get("descriptionurl")),
        })
    return out, None


def _meta_text(meta, key):
    """One `extmetadata` field as plain text. Commons returns small HTML
    fragments in these (an `<a>` around the author, mostly)."""
    v = (meta.get(key) or {}).get("value") or ""
    return _strip_tags(v) if "<" in v else " ".join(v.split())


def _strip_tags(html):
    out, depth = [], 0
    for ch in html:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return " ".join("".join(out).split())


def _host_allowed(url):
    try:
        parts = urllib.parse.urlparse(url)
        host = (parts.hostname or "").lower()
    except Exception:
        return False
    if not host or parts.scheme.lower() not in ALLOWED_SCHEMES:
        return False
    return any(host == s.lstrip(".") or host.endswith(s) for s in ALLOWED_DOWNLOAD_SUFFIXES)


class _AllowlistedRedirects(urllib.request.HTTPRedirectHandler):
    """Re-check the allowlist on every hop.

    Checking only the URL the model handed us constrains the *first* request
    and nothing after it: urllib follows 30x by default, and some allowlisted
    domains host third-party services (`*.wmcloud.org` is Wikimedia Cloud, one
    web service per user). One `Location: http://192.168.1.11:5001/snapshot`
    and the allowlist has bought nothing — a camera frame comes back as
    `image/jpeg` and passes the content-type check on the way in.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _host_allowed(newurl):
            raise urllib.error.URLError(
                f"redirect a un host no permitido: "
                f"{urllib.parse.urlparse(newurl).hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_AllowlistedRedirects())


def search(data):
    query = str(data.get("query") or "").strip()
    if not query:
        return {"error": "falta 'query'"}
    kind = str(data.get("type") or "any").lower()
    limit = _as_limit(data.get("limit"))
    source = str(data.get("source") or "auto").lower()

    results, errors = [], []
    # SVGs and diagrams live on Commons; photographs are Openverse's strength.
    order = ["commons", "openverse"] if kind in ("svg", "diagram") else ["openverse", "commons"]
    if source in ("openverse", "commons"):
        order = [source]

    for src in order:
        found, err = (_search_openverse if src == "openverse" else _search_commons)(query, kind, limit)
        if err:
            errors.append(err)
        results += found
        # Only reach for the second source when the first came back thin —
        # two round-trips for a question already answered is wasted time.
        if len(results) >= limit:
            break

    top = results[:limit]
    return {"query": query, "type": kind, "count": len(top), "results": top,
            "errors": errors or None}


def get(data):
    url = str(data.get("url") or "").strip()
    if not url:
        return {"error": "'url' is missing"}
    if not _host_allowed(url):
        return {"error": "that URL is not from a known image source; "
                         "use one that `search` returned"}
    filename = os.path.basename(str(data.get("filename") or "").replace("\\", "/")).strip()
    if not filename:
        filename = os.path.basename(urllib.parse.urlparse(url).path) or "image"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = MEDIA_DIR / filename

    # Accept matters: urllib sends none by default, and some of these CDNs
    # (Flickr's, measured) answer a bare request with 502 rather than the file.
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "image/*,*/*;q=0.8",
    })
    try:
        # `_OPENER`, not urlopen: it re-checks the allowlist on every redirect.
        with _OPENER.open(req, timeout=TIMEOUT_S) as r:
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            if ctype and not ctype.startswith("image/"):
                return {"error": f"eso no es una imagen ({ctype})"}
            if not dest.suffix:
                dest = dest.with_suffix(mimetypes.guess_extension(ctype) or ".jpg")
            payload = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} al descargar"}
    except Exception as e:
        return {"error": str(e)}
    if len(payload) > MAX_BYTES:
        return {"error": f"la imagen supera los {MAX_BYTES // (1024 * 1024)} MB"}
    dest.write_bytes(payload)

    rel = str(dest.relative_to(WORKSPACE))
    return {
        "file": rel,
        "saved_to": str(dest),
        "bytes": len(payload),
        "attribution": str(data.get("attribution") or ""),
        "message": f"Imagen guardada en {rel}",
    }


# --- drawing one that does not exist ------------------------------------------
#
# The two catalogues above hold what somebody has already photographed. A
# birthday invitation needs balloons *in this palette, on this ground*, and no
# search returns that -- which is why the Designer, having only search and
# hand-written SVG, produced type on a flat field and nothing else.
#
# `assistant.models.image_normal` and `image_high` are set on the admin page
# ("Pictures the assistant draws") and exported by the deployer.
DRAW_UA = "home-stack-images/1.0"
# What each shape asks for; the Studio draws the nearest size it has.
_SIZES = {
    "square": (1024, 1024),
    "portrait": (896, 1152),
    "landscape": (1264, 848),
}


def _wants_high(quality):
    return str(quality).lower() in ("high", "alta", "good")


def _draw_endpoint(quality):
    """(model, url, key) for the quality asked for, or ("", "", "").

    The two roles can sit on different endpoints, so the endpoint is chosen
    *with* the model. A model with no endpoint beside it draws nothing: it
    used to mean Together, which stopped serving image models in December
    2026, and the house's own Studio is what draws now.

    `IMAGE_API_KEY` is whatever a custom endpoint wants; the Studio wants none.
    """
    high = _wants_high(quality)
    # The other role rather than refusing: a household that has configured one
    # of the two should get pictures.
    for suffix in (("_HIGH", "") if high else ("", "_HIGH")):
        model = os.environ.get("IMAGE_API_MODEL" + suffix, "").strip()
        url = os.environ.get("IMAGE_API_URL" + suffix, "").strip()
        if model and url:
            return model, url, os.environ.get("IMAGE_API_KEY", "")
    return "", "", ""


def draw(data):
    """Generate an image from a description and save it into the workspace."""
    prompt = str(data.get("prompt") or data.get("query") or "").strip()
    if not prompt:
        return {"error": "'prompt' is missing: say what the picture shows"}
    model, url, key = _draw_endpoint(data.get("quality") or "normal")
    if not model:
        return {"error": "no image model is configured: set one on the admin "
                         "page under Models -> pictures the assistant draws"}
    shape = str(data.get("shape") or "square").lower()
    width, height = _SIZES.get(shape, _SIZES["square"])
    # Bytes inline: `_save_drawn` rightly refuses a link to a private address,
    # and the Studio is one.
    body = {"model": model, "prompt": prompt, "n": 1, "width": width,
            "height": height,
            "response_format": "b64_json"}

    # The house's Studio (`studio:<model>`): reached through the portal as the
    # person this assistant serves, the way the other household skills are --
    # the picture lands in their default Studio project. The portal's own
    # certificate is the house's, not a public one.
    studio = "/studio/v1/" in url
    if studio and not (os.environ.get("HOMECORE_USER_ID") and os.environ.get("HOMECORE_PROXY_TOKEN")):
        return {"error": "the house's Studio draws for a person, and this assistant has none "
                         "(the room assistant): search for an existing image instead"}

    def _post(fields):
        headers = {"User-Agent": DRAW_UA, "Content-Type": "application/json"}
        # A hosted provider's key is that provider's: never sent to the portal,
        # which vouches for the person with the member token below.
        if key and not studio:
            headers["Authorization"] = f"Bearer {key}"
        context = None
        if studio:
            # Which conversation asks: a picture that takes minutes goes there
            # when it is done.
            fields = {**fields, "origin": os.environ.get("NANOBOT_SESSION_KEY", ""),
                      "quality": "high" if _wants_high(data.get("quality")) else "normal"}
            headers["X-Proxy-Secret"] = os.environ["HOMECORE_PROXY_TOKEN"]
            headers["X-Proxy-User"] = os.environ["HOMECORE_USER_ID"]
            context = ssl._create_unverified_context()
        req = urllib.request.Request(
            url, data=json.dumps(fields).encode(), headers=headers)
        # The Studio takes about a minute, more when it loads the model first,
        # and answers "queued" by itself before this runs out.
        with urllib.request.urlopen(req, timeout=300, **({"context": context} if context else {})) as r:
            return json.loads(r.read().decode())

    # These models disagree about their own request shape and only say so by
    # rejecting one. Read what the 400 objects to and drop it, rather than
    # encoding one model's opinions here -- which is what broke the theme skill
    # the day its model changed. Bounded, each adjustment tried once.
    payload, last = None, None
    for _ in range(3):
        try:
            payload = _post(body)
            break
        except urllib.error.HTTPError as e:
            last = e.read().decode()[:300]
            # 503 is "the card is busy" and 507 "no room to run": the same
            # request works later, so it is not retried here. 502 is a failure
            # that needs a person, and falls through to its own message.
            if e.code in (503, 507):
                return {"error": "the house's own image model could not get "
                                 "the GPU. Try again in a minute, or search "
                                 "for an existing image."}
            dropped = False
            for field in ("width", "height", "response_format", "n"):
                # Whole word, not substring. `"n" in last` is true of very
                # nearly every error body ever written, so a plain `in` test
                # dropped `n` on the first 400 whatever the complaint was --
                # marking the attempt "adjusted", spending one of only three,
                # and hiding the square-size fallback below behind it.
                if field in body and re.search(rf"\b{field}\b", last):
                    body.pop(field, None)
                    dropped = True
            if not dropped and (width, height) != _SIZES["square"]:
                body["width"], body["height"] = _SIZES["square"]
                dropped = True
            if not dropped:
                return {"error": f"HTTP {e.code}: {last}"}
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
    if payload is None:
        return {"error": f"the image model kept refusing: {last}"}
    # The Studio's card was busy (somebody's film): the picture is queued in
    # the person's default Studio project and they will be notified. Not a
    # picture yet, and it must not be reported as one.
    if payload.get("queued"):
        mins = max(1, round((payload.get("starts_in") or 0) / 60))
        if payload.get("quality") == "high":
            total = max(3, round(((payload.get("starts_in") or 0) + (payload.get("takes") or 210)) / 60))
            return {"queued": True, "local": True, "paid": False, "ready_in_minutes": total,
                    "comes_to_chat": bool(payload.get("comes_to_chat")),
                    "message": (f"Se está dibujando en alta calidad en el Estudio de la casa: ~{total} min. "
                                + ("Llega sola a esta conversación" if payload.get("comes_to_chat")
                                   else "Queda en el Estudio y le llega una notificación")
                                + "; todavía NO está hecha.")}
        return {"queued": True, "local": True, "paid": False,
                "position": payload.get("position"), "starts_in_minutes": mins,
                "message": ("La placa de la casa está ocupada: la imagen quedó en la cola del Estudio "
                            f"(posición {payload.get('position')}, empieza en ~{mins} min), en su proyecto "
                            "de Alfred. Le llega una notificación cuando esté lista; todavía NO está hecha.")}

    # Whether a person was billed for this, from the credential: the house's
    # Studio is the one that wants no key.
    local = not key
    entries = payload.get("data") or []
    url = ""
    for entry in entries:
        if isinstance(entry, dict):
            url = entry.get("url") or ""
            if url:
                break
    if not url:
        b64 = next((e.get("b64_json") for e in entries
                    if isinstance(e, dict) and e.get("b64_json")), "")
        if not b64:
            return {"error": "the model answered without an image"}
        try:
            raw = base64.b64decode(b64)
        except Exception:  # noqa: BLE001
            return {"error": "the model's image did not decode"}
        # The same cap the download path applies. Nothing about the bytes
        # arriving inline instead of over a URL makes them safe to write
        # unbounded into the workspace.
        if len(raw) > MAX_BYTES:
            return {"error": f"la imagen supera los {MAX_BYTES // (1024 * 1024)} MB"}
        filename = os.path.basename(
            str(data.get("filename") or "").replace("\\", "/")).strip() or "dibujo.png"
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        dest = MEDIA_DIR / filename
        if not dest.suffix:
            dest = dest.with_suffix(".png")
        dest.write_bytes(raw)
        rel = str(dest.relative_to(WORKSPACE))
        msg = f"Imagen dibujada y guardada en {rel}"
        return {"file": rel, "saved_to": str(dest), "model": model,
                "local": local, "paid": not local, "message": msg}

    return _save_drawn(url, data.get("filename"), model, local)


def _save_drawn(url, filename, model, local=False):
    """Download a picture the image model just made.

    Not through `get`, and the difference is the point. That path enforces
    ALLOWED_DOWNLOAD_SUFFIXES because its URL comes from the *model*, and a
    model-chosen URL is an SSRF waiting to happen. This URL comes from
    the image endpoint's own answer, so the catalogue allowlist does not apply.

    What must still hold is that nothing here reaches the house: the same size
    cap, the same image/* check, and `validate_url_target`, which resolves the
    name and refuses a private address. An answer that pointed at 192.168.x
    would otherwise be fetched with the household's own network position.
    """
    ok, why = validate_url_target(url)
    if not ok:
        return {"error": f"the image model returned an unusable URL: {why}"}
    filename = os.path.basename(str(filename or "").replace("\\", "/")).strip() or "dibujo.png"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = MEDIA_DIR / filename
    req = urllib.request.Request(url, headers={
        "User-Agent": DRAW_UA, "Accept": "image/*,*/*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            final_ok, final_why = validate_url_target(r.geturl())
            if not final_ok:
                return {"error": f"the download was redirected somewhere unusable: {final_why}"}
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            if ctype and not ctype.startswith("image/"):
                return {"error": f"eso no es una imagen ({ctype})"}
            if not dest.suffix:
                dest = dest.with_suffix(mimetypes.guess_extension(ctype) or ".png")
            payload = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} al descargar el dibujo"}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}
    if len(payload) > MAX_BYTES:
        return {"error": f"la imagen supera los {MAX_BYTES // (1024 * 1024)} MB"}
    dest.write_bytes(payload)
    rel = str(dest.relative_to(WORKSPACE))
    out = {"file": rel, "saved_to": str(dest), "bytes": len(payload),
           "model": model, "attribution": f"generada con {model}",
           # A flag rather than "work it out from the model name". SKILL.md
           # requires Alfred to say which model drew a picture in every reply,
           # and a rule that depends on recognising a model id is a rule that
           # will be got wrong the first time the id changes.
           "local": local, "paid": not local,
           "message": f"Imagen dibujada y guardada en {rel}"}
    return out


ACTIONS = {"search": search, "get": get, "draw": draw}

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(json.dumps({"error": "usage: find_image.py '<json>'"}))
        sys.exit(1)
    try:
        payload = json.loads(sys.argv[1])
    except json.JSONDecodeError as e:
        print(json.dumps({"error": f"invalid JSON: {e}"}))
        sys.exit(1)
    fn = ACTIONS.get(str(payload.get("action") or "search").lower())
    if fn is None:
        print(json.dumps({"error": f"unknown action: {payload.get('action')}"}))
        sys.exit(1)
    try:
        result = fn(payload)
    except Exception as e:  # noqa: BLE001
        # The caller is a model whose only feedback channel is this stdout, and
        # every other exit here is JSON. A traceback on stderr with nothing on
        # stdout reads as "the skill is broken" and gets retried unchanged.
        result = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(1 if "error" in result else 0)
