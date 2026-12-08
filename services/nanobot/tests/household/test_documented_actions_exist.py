"""Every action a household skill's description lists is defined in its code.

The paperless skill listed upload_document for months and never had it: the
model was told it could file a receipt, called it, and got "paperless has no
action upload_document" (fix request #13).
"""

import re
from pathlib import Path

import pytest

from nanobot.household.skill_roots import HOUSEHOLD_SKILLS_DIR

SKILLS = sorted(p for p in Path(HOUSEHOLD_SKILLS_DIR).iterdir()
                if (p / "SKILL.md").is_file() and (p / "SKILL_PYTHON.md").is_file())


def _documented(skill: Path) -> list[str]:
    head = (skill / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
    m = re.search(r"Actions:\s*(.*?)(?:\.\s+[A-Z]|\"\s*$)", head, re.S | re.M)
    if not m:
        return []
    return [a for a in re.findall(r"([a-z_][a-z0-9_]*)\s*(?:\(|\||$|\.)", m.group(1))]


def _defined(skill: Path) -> set[str]:
    code = (skill / "SKILL_PYTHON.md").read_text(encoding="utf-8")
    return set(re.findall(r"^def ([a-z_][a-z0-9_]*)\(", code, re.M)) | set(
        re.findall(r"^([a-z_][a-z0-9_]*)\s*=\s*[a-z_]", code, re.M))


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.name)
def test_each_documented_action_is_defined(skill):
    missing = [a for a in _documented(skill) if a not in _defined(skill)]
    assert not missing, f"{skill.name} documents {missing} but does not define them"
