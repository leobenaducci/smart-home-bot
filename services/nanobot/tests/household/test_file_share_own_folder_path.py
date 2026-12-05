"""A path that already names the person's folder is not filed inside it again.

On 2026-12-05 the Designer uploaded to `<folder>/alfred/cad/x.zip`; the skill
checked the first part against a fixed list of placeholder folder names, did not
find the real one, and filed it at `<folder>/<folder>/alfred/cad/x.zip`. The
link it handed back pointed at that, and nobody could find the file.
"""

import re
import sys
import types
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[2] / "nanobot/household/skills_data/file-share/SKILL_PYTHON.md"


def _load(monkeypatch, folder, admin=False, folders=""):
    code = re.search(r"```python\n(.*?)```", SKILL.read_text(), re.S).group(1)
    smb = types.ModuleType("smbclient")
    smb.ClientConfig = lambda **kw: None
    smb.path = types.ModuleType("smbclient.path")
    monkeypatch.setitem(sys.modules, "smbclient", smb)
    monkeypatch.setitem(sys.modules, "smbclient.path", smb.path)
    monkeypatch.setenv("FILE_SHARE_FOLDER", folder)
    monkeypatch.setenv("FILE_SHARE_ADMIN", "1" if admin else "0")
    monkeypatch.setenv("FILE_SHARE_FOLDERS", folders)
    ns: dict = {}
    exec(compile(code, str(SKILL), "exec"), ns)
    return ns["_resolve"]


def test_a_path_starting_with_your_own_folder_is_not_doubled(monkeypatch):
    resolve = _load(monkeypatch, "tomi")
    assert resolve("tomi/alfred/cad/x.zip")[1] == "tomi/alfred/cad/x.zip"


def test_a_path_without_a_folder_is_still_inside_your_own(monkeypatch):
    resolve = _load(monkeypatch, "tomi")
    assert resolve("alfred/cad/x.zip")[1] == "tomi/alfred/cad/x.zip"
    assert resolve("familia/lista.md")[1] == "familia/lista.md"


def test_an_admin_reaches_another_member_by_the_folder_the_house_uses(monkeypatch):
    resolve = _load(monkeypatch, "tomi", admin=True, folders="user1:tomi,user2:mora")
    assert resolve("mora/docs/a.pdf")[1] == "mora/docs/a.pdf"


def test_anyone_else_naming_another_member_is_refused_not_filed_in_their_own(monkeypatch):
    resolve = _load(monkeypatch, "juana", folders="user1:tomi,user3:juana")
    with pytest.raises(PermissionError):
        resolve("tomi/docs/a.pdf")
