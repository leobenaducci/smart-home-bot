"""household: the image ships the archive tools the assistant's shell is asked for.

On 2026-12-05 two turns asked to unpack zips in a member's folder reached for
`unzip` through the exec tool and got "command not found" (exit 127); the CAD
turn only finished because it verified its package with Python's zipfile.
Neither binary was installed, and the exec tool runs in this image's shell --
the Dockerfile is the only place they can come from.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "docker/household/Dockerfile"


def _apt_packages(text: str) -> set[str]:
    """Every package named by an `apt-get install` line, continuations joined."""
    joined = text.replace("\\\n", " ")
    packages: set[str] = set()
    for segment in joined.split("apt-get install")[1:]:
        segment = segment.split("&&")[0]
        packages.update(token for token in segment.split() if not token.startswith("-"))
    return packages


def test_the_assistant_image_has_zip_and_unzip():
    assert {"zip", "unzip"} <= _apt_packages(DOCKERFILE.read_text())
