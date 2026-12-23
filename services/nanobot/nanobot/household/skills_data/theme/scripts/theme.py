#!/usr/bin/env python3
"""Set the look of this member's pages in HomeCore: colours, shape and backdrop.

The palette is written by Alfred, not sampled from anything: he decides the
fourteen colours, and *those* go into the image prompt, so the backdrop is made
to match the theme rather than the theme guessed from an image. One direction
only — the other way round produces a page whose accent is whatever happened to
be bright in the corner of a picture.

Two safety rails, both here rather than only in HomeCore, so a bad palette costs
a sentence instead of a round trip and a broken house:

- **Contrast.** The same WCAG check HomeCore applies, run before the image is
  generated. Generating a picture for a theme that will be refused is a minute
  of GPU nobody gets back.
- **Colours, shape and the ground — nothing else.** A theme cannot touch the
  type, the spacing or the layout, and shape is one of four named sets rather
  than a number, so the worst it can do is look wrong.

Usage:
    theme.py '{"action":"show"}'
    theme.py '{"action":"set","name":"Plum","colors":{...},"image":"..."}'
    theme.py '{"action":"reset"}'
    theme.py '{"action":"check"}'      # why the image never appeared
"""

import base64
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

HOMECORE_URL = os.environ.get("HOMECORE_URL", "https://portal.home:8443")
USER_ID = os.environ.get("HOMECORE_USER_ID", "")
TOKEN = os.environ.get("HOMECORE_PROXY_TOKEN", "")



def _image_endpoint():
    """(url, model, key) that draws the backdrop: the everyday slot, then the
    good one; ("", "", "") when neither is set.

    Chosen on the admin page (Models -> "Pictures the assistant draws") and
    exported by the deployer. The model and its URL are read as a pair.
    `IMAGE_API_KEY` is for a custom endpoint; the house's Studio wants none.
    There is no hosted default: Together was one, and stopped serving image
    models in December 2026.
    """
    for suffix in ("", "_HIGH"):
        model = os.environ.get("IMAGE_API_MODEL" + suffix, "").strip()
        url = os.environ.get("IMAGE_API_URL" + suffix, "").strip()
        if model and url:
            return url, model, os.environ.get("IMAGE_API_KEY", "")
    return "", "", ""


IMAGE_URL, IMAGE_MODEL_NAME, IMAGE_KEY = _image_endpoint()
# The house's Studio, reached through the portal as the person this assistant
# serves, the way the images skill does: the picture also lands in their
# default Studio project.
IMAGE_IS_STUDIO = "/studio/v1/" in IMAGE_URL
IMAGE_PROVIDER = "the house's Studio" if IMAGE_IS_STUDIO else "the image endpoint"
# Some endpoints refuse urllib's default agent outright.
USER_AGENT = "home-stack-theme/1.0"


def _draw_request(fields):
    """POST to the image endpoint and return its JSON."""
    headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
    kwargs = {}
    if IMAGE_IS_STUDIO:
        headers["X-Proxy-Secret"] = TOKEN
        headers["X-Proxy-User"] = USER_ID
        # The portal's certificate is the house's own, not a public one.
        kwargs["context"] = ssl._create_unverified_context()
    elif IMAGE_KEY:
        headers["Authorization"] = f"Bearer {IMAGE_KEY}"
    req = urllib.request.Request(IMAGE_URL, data=json.dumps(fields).encode(), headers=headers)
    # The Studio takes about a minute, more when it loads the model first, and
    # answers "queued" by itself before this runs out.
    with urllib.request.urlopen(req, timeout=300, **kwargs) as r:
        return json.loads(r.read().decode())


def _cannot_draw():
    """Why no picture can be asked for at all, or None."""
    if not IMAGE_URL:
        return ("no image model is configured: set one on the admin page under "
                "Models -> pictures the assistant draws")
    if IMAGE_IS_STUDIO and not (USER_ID and TOKEN):
        return ("the house's Studio draws for a person, and this assistant has "
                "none (HOMECORE_USER_ID / HOMECORE_PROXY_TOKEN are missing)")
    return None


# The fourteen roles a theme sets, and what each one is *for*. The wording
# matters: this is what Alfred reads when he chooses the colours, and a role
# described as "a hex colour" gets a random hex colour.
ROLES = {
    "plaster": "the page ground, behind everything",
    "paper": "the sheets: cards, panels, tables",
    "paper-2": "a sheet one step lighter (text fields)",
    "ink": "the text",
    "ink-soft": "secondary text and labels",
    "wall": "the top bar, the band of strong colour",
    "wall-fg": "the text on that bar",
    "wall-dim": "the faint text on that bar",
    "olive": "the positive: money coming in, confirmations",
    "olive-2": "the second voice of the same green",
    "honey": "the accent: what can be touched, what is active",
    "honey-lt": "the same accent but soft, for backgrounds",
    "clay": "the negative: money going out, deleting, errors",
    "line": "the rules and the borders",
}

# The shape axis. Named, not numeric: a free radius is a button whose label is
# clipped by its own corners.
SHAPES = {
    "rounded": "like The House: soft-cornered sheets, rounded buttons",
    "soft": "a little less round, more sober",
    "square": "almost sharp, architectural",
    "pill": "fully rounded controls, pill-shaped",
}

# How far the backdrop shows through the plaster. The scale exists because one
# number cannot serve both things a backdrop can be: a wash wants to disappear,
# and a drawing wants to be recognised. At the usual strength, drawn kittens
# look like smudges.
STRENGTHS = {
    "faint": "barely sensed",
    "normal": "the usual one: right for washes, gradients and grain",
    "visible": "the drawing reads without fighting the text",
    "strong": "for drawings: you can tell what they are. The most that is safe",
}

CONTRAST = (
    ("ink", "paper", 4.5, "text on sheets"),
    ("ink-soft", "paper", 4.0, "secondary text on sheets"),
    ("ink", "plaster", 4.5, "text on the ground"),
    ("wall-fg", "wall", 4.5, "the top bar text"),
    ("honey", "paper", 2.5, "the accent on sheets"),
)


def _rgb(value):
    if not isinstance(value, str):
        return None
    s = value.strip().lstrip("#")
    if len(s) == 3 and all(c in "0123456789abcdefABCDEF" for c in s):
        s = "".join(c * 2 for c in s)
    if len(s) != 6 or any(c not in "0123456789abcdefABCDEF" for c in s):
        return None
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(rgb):
    def ch(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    lo, hi = sorted((_luminance(a), _luminance(b)))
    return (hi + 0.05) / (lo + 0.05)


def _check(colors):
    """The same rules HomeCore enforces, so a refusal happens here — before a
    minute of image generation — and says what to change."""
    if not isinstance(colors, dict):
        return '"colors" has to be an object with all fourteen colours'
    for role in ROLES:
        if role not in colors:
            return f'"{role}" is missing ({ROLES[role]})'
        if _rgb(colors[role]) is None:
            return f'"{role}" is not a #RRGGBB hex colour: {colors[role]!r}'
    for fg, bg, want, what in CONTRAST:
        got = _contrast(_rgb(colors[fg]), _rgb(colors[bg]))
        if got < want:
            return (f'{what} would not be legible: "{fg}" on "{bg}" is '
                    f'{got:.1f}:1 and needs {want}:1. Darken "{fg}" or '
                    f'lighten "{bg}" and try again.')
    return None


def _homeweb(method, path, data=None):
    if not USER_ID or not TOKEN:
        return {"error": "HOMECORE_PROXY_TOKEN / HOMECORE_USER_ID are missing"}
    cmd = ["curl", "-sk", "--max-time", "30", "-X", method,
           "-H", f"X-Proxy-Secret: {TOKEN}", "-H", f"X-Proxy-User: {USER_ID}"]
    if data is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
    cmd.append(f"{HOMECORE_URL}{path}")
    try:
        # The body on stdin: a backdrop is far over what one argument may hold.
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=40,
                           input=json.dumps(data) if data is not None else None)
    except subprocess.TimeoutExpired:
        return {"error": f"HomeCore did not answer at {HOMECORE_URL}"}
    if r.returncode != 0:
        return {"error": f"HomeCore (curl {r.returncode}): {r.stderr.strip()}"}
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        return {"error": f"HomeCore returned something unreadable: {r.stdout[:200]}"}


def _backdrop_prompt(brief, colors):
    """The image prompt, with the palette written into it.

    The colours come first and as hex, because that is the part that has to
    survive: a backdrop in colours the page is not using is worse than no
    backdrop.

    Asking for a **wallpaper**, not a picture, is what lets somebody have the
    kittens they asked for. The earlier version banned subjects outright, which
    was the wrong lever: what makes a backdrop unusable is a focal point — one
    big thing in the middle, behind a form. A motif repeated evenly across the
    frame has no middle to compete with, so the subject can stay. Readability
    is not resting on this prompt anyway; the sheet paints it at 18% under
    solid sheets of paper.
    """
    swatches = ", ".join(f"{colors[r]}" for r in
                         ("plaster", "paper", "wall", "olive", "honey", "clay"))
    return (
        f"Seamless decorative wallpaper. {brief.strip()}. "
        f"Use strictly this colour palette: {swatches}. "
        "Drawn as a soft flat illustration and repeated as an evenly scattered "
        "motif across the entire frame, small, with generous empty space "
        "between the shapes and no single focal point, nothing large in the "
        "centre. Muted and low contrast, gentle shapes, paper grain, "
        "no text, no letters, no logos, no borders, no frame. "
        "Evenly lit across the whole frame so text can be laid over it. "
        "Wide desktop wallpaper."
    )


def _image_kind(raw):
    """"png" / "jpeg" / "webp" from the file's own first bytes, or None.

    By magic number rather than by the Content-Type header: the header is
    whatever a CDN felt like sending, and this decides what gets painted behind
    every page in the house.
    """
    if raw[:4] == b"\x89PNG":
        return "png"
    if raw[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def _generate(brief, colors):
    """(base64 png/jpeg, kind, error)."""
    problem = _cannot_draw()
    if problem:
        return None, None, problem
    # Wide, because a backdrop is; the Studio draws the nearest size it has.
    payload_body = {
        "model": IMAGE_MODEL_NAME,
        "prompt": _backdrop_prompt(brief, colors),
        "width": 1264, "height": 848, "n": 1,
        "response_format": "b64_json",
        # The Studio has a model for pictures and another for grounds.
        **({"backdrop": True} if IMAGE_IS_STUDIO else {}),
    }

    # Image models disagree about their own request shape and only say so by
    # rejecting one: read what the 400 complains about and try again. Bounded.
    payload, last = None, None
    for _ in range(3):
        try:
            payload = _draw_request(payload_body)
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode()[:300]
            last = (f"{IMAGE_PROVIDER} answered {e.code} for "
                    f"{IMAGE_MODEL_NAME} at {IMAGE_URL}: {detail}")
            if e.code == 400 and "content_policy" in detail:
                # The moderator rejected this particular prompt. Everything
                # else — key, endpoint, model, network — is demonstrably fine,
                # so say that: it is a brief to rewrite, not a thing to fix.
                return None, None, (
                    "the image moderator rejected this request. The key and the "
                    "connection are fine; what did not pass is the backdrop "
                    "description. Ask for something else, simpler and without "
                    "characters.")
            if e.code != 400:
                return None, None, last
            if "response_format" in detail and "response_format" in payload_body:
                payload_body.pop("response_format")
            elif "steps" in detail and "steps" not in payload_body:
                payload_body["steps"] = 28
            elif ("width" in detail or "height" in detail) and \
                    payload_body["width"] != 1024:
                payload_body["width"] = payload_body["height"] = 1024
            else:
                return None, None, last
        except Exception as e:
            return None, None, f"could not talk to {IMAGE_PROVIDER}: {e}"
    if payload is None:
        return None, None, last
    # The card was busy: the picture is in the Studio's queue and will land in
    # the person's Studio project, not behind the page.
    if payload.get("queued"):
        mins = max(1, round((payload.get("starts_in") or 0) / 60))
        return None, None, (
            f"the house's card is busy: the backdrop is queued in the Studio "
            f"(starts in about {mins} min) and will land in their Studio "
            "project. The theme is saved without it; to put a backdrop behind "
            "the pages, set the theme again with the image once the card is free.")
    items = payload.get("data") or []
    if not items:
        return None, None, (f"{IMAGE_PROVIDER} returned no image: "
                            f"{json.dumps(payload)[:200]}")
    first = items[0]
    if first.get("b64_json"):
        # By its own bytes: the Studio's pictures are JPEG, and this decides the
        # Content-Type the backdrop is served with.
        try:
            kind = _image_kind(base64.b64decode(first["b64_json"]))
        except ValueError:
            kind = None
        if not kind:
            return None, None, f"what came back from {IMAGE_PROVIDER} is not an image"
        return first["b64_json"], kind, None
    url = first.get("url")
    if not url:
        return None, None, f"{IMAGE_PROVIDER} returned neither b64_json nor url"
    try:                      # this model answers with a link, not the bytes
        # The agent, because whatever serves this link may screen signatures
        # the same way — but deliberately *not* the Authorization header: the
        # link points somewhere else, and the key has no business going there.
        dl = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(dl, timeout=120) as r:
            raw = r.read()
    except Exception as e:
        return None, None, (f"could not download the image "
                            f"{IMAGE_PROVIDER} returned: {e}")
    kind = _image_kind(raw)
    if not kind:
        # What comes out the other end of a link is not guaranteed to be a picture: an expired link, a
        # rate-limit page or an error body all arrive as bytes and would
        # otherwise be stored as the backdrop and painted behind every page.
        head = raw[:80].decode("utf-8", "replace").strip()
        return None, None, (f"what came back from {IMAGE_PROVIDER} is not an "
                            f"image ({len(raw)} bytes, starts with {head!r})")
    return base64.b64encode(raw).decode(), kind, None


def main():
    try:
        args = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    except ValueError:
        print(json.dumps({"error": "the argument has to be JSON"}, ensure_ascii=False))
        return
    action = (args.get("action") or "show").lower()

    if action == "show":
        out = _homeweb("GET", "/theme/api/current")
        out["roles"] = ROLES
        out["formas"] = SHAPES
        out["intensidades"] = STRENGTHS
        print(json.dumps(out, ensure_ascii=False)); return

    if action == "check":
        # For when the backdrop does not appear: which endpoint and model this
        # script has, and whether that endpoint lets it in. The Studio is asked
        # with an empty prompt, which it refuses only after signing the person
        # in -- so nothing is drawn and nobody waits for the card.
        out = {
            "model": IMAGE_MODEL_NAME, "endpoint": IMAGE_URL,
            "studio": IMAGE_IS_STUDIO,
            "homeweb": {"url": HOMECORE_URL, "user": USER_ID or None,
                        "token_arrived": bool(TOKEN)},
        }
        problem = _cannot_draw()
        if problem:
            out["test"], out["diagnosis"] = "not attempted", problem
        elif IMAGE_IS_STUDIO:
            try:
                _draw_request({"model": IMAGE_MODEL_NAME, "prompt": ""})
                out["test"] = "ok"
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:200].strip()
                if e.code == 400 and "prompt" in detail:
                    out["test"] = "ok"
                else:
                    out["test"], out["diagnosis"] = "failed", f"{IMAGE_PROVIDER} answered {e.code}: {detail}"
            except Exception as e:
                out["test"], out["diagnosis"] = "failed", f"could not reach {IMAGE_PROVIDER}: {e}"
        else:
            out["test"] = "not attempted"
            out["diagnosis"] = "a custom endpoint: set a theme with an image to test it"
        print(json.dumps(out, ensure_ascii=False)); return

    if action == "reset":
        print(json.dumps(_homeweb("POST", "/theme/api/reset"), ensure_ascii=False)); return

    if action != "set":
        print(json.dumps({"error": f"unknown action: {action}",
                          "actions": ["show", "set", "reset", "check"]}, ensure_ascii=False)); return

    colors = args.get("colors") or args.get("tokens")
    problem = _check(colors)
    if problem:
        print(json.dumps({"error": problem, "roles": ROLES}, ensure_ascii=False)); return

    shape = (args.get("shape") or "").strip().lower()
    if shape and shape not in SHAPES:
        print(json.dumps({"error": f'"{shape}" is not a shape',
                          "shapes": SHAPES}, ensure_ascii=False)); return

    strength = (args.get("image_strength") or "").strip().lower()
    if strength and strength not in STRENGTHS:
        print(json.dumps({"error": f'"{strength}" is not a strength',
                          "strengths": STRENGTHS}, ensure_ascii=False)); return

    payload = {"name": (args.get("name") or "").strip(), "tokens": colors}
    if shape:
        payload["shape"] = shape
    if strength:
        payload["strength"] = strength
    warning = None
    brief = (args.get("image") or "").strip()
    if brief:
        b64, kind, error = _generate(brief, colors)
        if error:
            warning = error          # the theme is still worth saving
        else:
            # Named by what the bytes actually are: HomeCore saves it with the
            # matching extension, and that extension is the Content-Type it is
            # served with afterwards.
            payload[f"backdrop_{kind}"] = b64
    elif args.get("drop_image"):
        payload["drop_backdrop"] = True

    out = _homeweb("POST", "/theme/api/set", payload)
    if warning:
        out["warning"] = warning
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
