"""What an answer links to can be looked at, in every chat (2026-12-27).
Run: python test_canvas_files.py

A part arrived as a .step and a .3mf, and all the chat offered was to download
them. The browser half is static/chat-canvas.js; this is the portal's: a PDF's
pages as pictures, through the same door as the download, and the rule the
professions are given."""
import io
import os
import re
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))
dst = os.path.join(tempfile.mkdtemp(), "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("backup_data", "history", "__pycache__"))
os.chdir(dst)
os.makedirs("backup_data", exist_ok=True)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
with open("users.json", "w", encoding="utf-8") as f:
    f.write('[{"username": "999000111", "nanobot_id": 2}]')
sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_persona_db()
A.init_theme_db()
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:200]}")
    if not cond:
        failures.append(label)


c = A.app.test_client()
with c.session_transaction() as s:
    s["user"] = "999000111"

print("the canvas is in every chat")
for space in (None, *A.CHAT_SPACES):
    page = c.get("/chat" + (f"/{A.CHAT_SPACES[space]['url']}" if space else "")).get_data(as_text=True)
    auto = re.search(r"window\.CANVAS_T = \{.*?\bauto: (\w+)", page, re.S)
    check(f"  {space or 'alfred'}: it is there, and opens by itself only where things are drawn",
          'id="canvas-pane"' in page and "canvas-mesh.js" in page and "/static/canvas.css" in page
          and auto and auto[1] == str(space in ("designer", "architect")).lower(), auto and auto[0])

print("\na PDF's pages")
try:
    from PIL import Image
    import pypdfium2  # noqa: F401
except ImportError:
    print("  SKIP  pypdfium2 or Pillow is not installed here")
else:
    buf = io.BytesIO()
    sheets = [Image.new("RGB", size, "white") for size in ((1684, 1190), (600, 800))]
    sheets[0].save(buf, "PDF", save_all=True, append_images=sheets[1:])
    asked = []

    def share(username, filepath, inline_ok=True):
        asked.append((username, filepath))
        if filepath.startswith("mora/"):
            return "no", 403
        if filepath.endswith("broken.pdf"):
            return A.Response(b"%PDF-nothing")
        return A.Response((buf.getvalue()[i:i + 5000] for i in range(0, len(buf.getvalue()), 5000)),
                          mimetype="application/pdf")

    A._share_download = share
    r = c.get("/chat/pdf-page/tomi/alfred/planos%20v2.pdf")
    img = Image.open(io.BytesIO(r.data)) if r.status_code == 200 else None
    check("the first, large enough to read a plan, with how many there are",
          r.status_code == 200 and r.mimetype == "image/png" and r.headers["X-Pages"] == "2"
          and img.size[0] >= 2300, (r.status_code, img and img.size))
    check("  asked for as the person, by the same path", asked[-1] == ("999000111", "tomi/alfred/planos v2.pdf"), asked[-1])
    r2 = c.get("/chat/pdf-page/tomi/alfred/planos.pdf?page=2")
    check("the second", r2.status_code == 200 and Image.open(io.BytesIO(r2.data)).size[1] > 1900)
    check("no third", c.get("/chat/pdf-page/tomi/alfred/planos.pdf?page=3").status_code == 404)
    check("somebody else's is refused, as its download is",
          c.get("/chat/pdf-page/mora/alfred/planos.pdf").status_code == 403)
    check("a broken one is said, not a crash", c.get("/chat/pdf-page/tomi/broken.pdf").status_code == 422)
    n = len(asked)
    check("anything that is not a PDF is not even fetched",
          c.get("/chat/pdf-page/tomi/alfred/x.html").status_code == 404 and len(asked) == n)
    check("nobody signed in, nothing", A.app.test_client().get("/chat/pdf-page/tomi/a.pdf").status_code == 302)

print("\nthe professions are told")
for space in A.CHAT_SPACES:
    says = "never only a file they cannot look at" in A._persona_default(space).lower()
    check(f"  {space}", says == (space != "private"))

print(f"\n{len(failures)} failed: {failures}" if failures else "\nall passed")
sys.exit(1 if failures else 0)
