"""The assistant's device instructions keep the direct find/set contract."""

from pathlib import Path

import pytest

# The household's prompt files sit beside the vendored code in the stack's
# checkout, not in the rebase tree; there this test has nothing to read.
TOOLS = Path(__file__).resolve().parents[2] / "config" / "TOOLS.md"
pytestmark = pytest.mark.skipif(not TOOLS.exists(), reason="no config/TOOLS.md here")


def test_device_requests_use_one_find_and_one_set_without_shell_detours() -> None:
    text = TOOLS.read_text(encoding="utf-8")
    section = text.split("## Devices — find once, then act", 1)[1].split("\n## ", 1)[0]
    section = " ".join(section.split())

    for required in (
        "`mcp_devices_find` once",
        "`mcp_devices_set` once",
        "same turn",
        "`exec`, `list_dir`, `read_file`",
        "already in the requested state",
        "several plausible candidates",
        "`do`",
        "Home Assistant",
    ):
        assert required in section, required
