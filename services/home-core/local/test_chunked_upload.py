"""Archivos uploads in pieces, resumable after a dropped connection.

Run: python local/test_chunked_upload.py   (needs Flask; skips without it)

One request per file lost every big upload from a phone on mobile data: the
chat proxy holds the whole body before passing it on, and one dropped
connection threw away hundreds of MB. Pieces land in a hidden part file beside
the destination, the server says how much it has, and the last piece renames
the part into place. The share is a local scratch directory here.
"""
import io
import os
import re
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-chunked-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32)
USER = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % USER)
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


SHARE = os.path.join(tmp, "share", "tomi")
os.makedirs(SHARE)


class LocalSmb:
    """The four calls the upload makes, on a local directory ('\\' as '/')."""
    @staticmethod
    def _p(unc):
        return unc.replace("\\", "/")

    def stat(self, unc):
        return os.stat(self._p(unc))

    def open_file(self, unc, mode="rb"):
        return open(self._p(unc), mode)

    def replace(self, a, b):
        os.replace(self._p(a), self._p(b))

    def scandir(self, unc):
        return os.scandir(self._p(unc))


A.smbclient = LocalSmb()
A._files_resolve = lambda user, rel: SHARE
A.app.config["TESTING"] = True
c = A.app.test_client()
with c.session_transaction() as s:
    s["user"] = USER
    s["csrf_token"] = "tok"
H = {"X-CSRF-Token": "tok"}
UID = "ab" * 16
BLOB = os.urandom(2_500_000)


def piece(offset, data, total=len(BLOB), name="video.mp4", uid=UID):
    return c.post("/files/api/upload-chunk", headers=H, data={
        "path": "", "name": name, "upload_id": uid, "offset": str(offset),
        "total": str(total), "chunk": (io.BytesIO(data), "chunk")},
        content_type="multipart/form-data")


def has(uid=UID):
    return c.get(f"/files/api/upload-chunk?path=&upload_id={uid}").get_json()["size"]


print("pieces add up to the file, and only the last one puts it in place")
check("nothing yet", has() == 0)
r = piece(0, BLOB[:1_000_000])
check("first piece taken", r.status_code == 200 and r.get_json() == {"size": 1_000_000}, r.get_json())
check("not visible under its name yet", not os.path.exists(os.path.join(SHARE, "video.mp4")))
check("the server says how much it has", has() == 1_000_000)

print("\na repeated or skipped piece is answered with where to resume")
r = piece(0, BLOB[:1_000_000])
check("a piece sent twice is refused with the size", r.status_code == 409
      and r.get_json()["size"] == 1_000_000, r.get_json())
r = piece(2_000_000, BLOB[2_000_000:])
check("a gap is refused too", r.status_code == 409 and r.get_json()["size"] == 1_000_000)

r = piece(1_000_000, BLOB[1_000_000:])
check("the last piece saves it", r.status_code == 200 and r.get_json().get("saved") == "video.mp4",
      r.get_json())
with open(os.path.join(SHARE, "video.mp4"), "rb") as f:
    check("byte for byte", f.read() == BLOB)
check("the part file is gone", not any(n.endswith(".part") for n in os.listdir(SHARE)))

print("\nedges")
r = piece(0, b"", total=0, name="empty.txt", uid="cd" * 16)
check("an empty file is saved", r.get_json().get("saved") == "empty.txt"
      and os.path.getsize(os.path.join(SHARE, "empty.txt")) == 0, r.get_json())
check("more than the declared size is refused",
      piece(0, b"x" * 10, total=5, uid="ef" * 16).status_code == 400)
check("a bad id is refused", c.get("/files/api/upload-chunk?path=&upload_id=../x").status_code == 400)
check("a name that escapes the folder lands as its basename only",
      piece(0, b"hi", total=2, name="../../etc/passwd", uid="12" * 16).get_json().get("saved") == "passwd")
check("a piece over the cap is refused", piece(
    0, b"x" * (A.UPLOAD_CHUNK_MAX + 1), total=A.UPLOAD_CHUNK_MAX + 1, uid="34" * 16).status_code == 413)
piece(0, b"half", total=10, name="later.bin", uid="56" * 16)
lst = c.get("/files/api/list?path=").get_json()
names = [e.get("name") for e in (lst.get("entries") or lst.get("items") or [])] if isinstance(lst, dict) else []
check("an upload still arriving is not listed",
      ".upload-" + "56" * 16 + ".part" not in names and "video.mp4" in names, lst)

print("\nthe page sends pieces and resumes")
src = open(os.path.join(SRC, "templates", "files.html"), encoding="utf-8").read()
check("it posts to the chunk route", "'/files/api/upload-chunk'" in src)
check("a 409 moves it to the server's offset", "r.status === 409" in src)
check("the id comes from the file, so a re-pick resumes", "crypto.subtle.digest('SHA-256'" in src)
check("the one-request upload is gone from the page", "'/files/api/upload'" not in src)

print("\nthe app's Files panel uploads too, into the Alfred folder it shows")
chat = open(os.path.join(SRC, "templates", "chat.html"), encoding="utf-8").read()
check("it has an upload button", 'id="files-upload-btn"' in chat and 'id="files-upload-input"' in chat)
check("it sends pieces to the chunk route", "fetch('/files/api/upload-chunk'" in chat and "status === 409" in chat)
check("into the folder the panel lists", "upOne(f, filesFolder," in chat
      and "filesFolder = data.folder || filesFolder;" in chat)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
