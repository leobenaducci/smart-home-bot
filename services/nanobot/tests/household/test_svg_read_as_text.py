"""An SVG is read as text: only what a vision model takes goes as an image.

2026-12-06: the Designer read its own pinout drawing with `read_file`, the
SVG went to the model as an `image/svg+xml` image, every provider refused it,
and the refusals opened outage windows on healthy models.
"""
import pytest

from nanobot.agent.tools.filesystem import ReadFileTool


@pytest.mark.asyncio
async def test_an_svg_is_read_as_its_text(tmp_path):
    f = tmp_path / "pinout.svg"
    f.write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>GPIO2</text></svg>\n')
    result = await ReadFileTool(workspace=tmp_path).execute(path=str(f))
    assert isinstance(result, str) and "GPIO2" in result and "image_url" not in result


@pytest.mark.asyncio
async def test_a_png_is_still_an_image(tmp_path):
    f = tmp_path / "photo.png"
    f.write_bytes(b"\x89PNG\r\n\x1a\nrest")
    result = await ReadFileTool(workspace=tmp_path).execute(path=str(f))
    assert result[0]["type"] == "image_url"
