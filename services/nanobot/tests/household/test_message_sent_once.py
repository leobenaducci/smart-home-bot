"""household: one turn sends a given message once (review #34, 2026-12-05).

A Designer turn sent the same closing message about twenty times before the
repeat guard stopped it at eight identical calls, and each reached the person.
"""
from __future__ import annotations

import pytest

from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.message import MessageTool, capture_message_deliveries


@pytest.mark.asyncio
async def test_the_same_message_twice_in_one_turn_is_sent_once() -> None:
    seen: list[str] = []

    async def send(msg):
        seen.append(msg.content)

    tool = MessageTool(send_callback=send)
    with request_context(RequestContext(channel="telegram", chat_id="c1")):
        with capture_message_deliveries():
            first = await tool.execute(content="Listo, te dejé los archivos.")
            again = await tool.execute(content="Listo, te dejé los archivos. ")
            other = await tool.execute(content="Otra cosa.")
        assert seen == ["Listo, te dejé los archivos.", "Otra cosa."]
        assert first.startswith("Message sent") and other.startswith("Message sent")
        assert "already went" in again and "final answer" in again

        # A new turn may say it again.
        with capture_message_deliveries():
            await tool.execute(content="Listo, te dejé los archivos.")
    assert seen.count("Listo, te dejé los archivos.") == 2


@pytest.mark.asyncio
async def test_outside_a_turn_nothing_is_held_back() -> None:
    seen: list[str] = []

    async def send(msg):
        seen.append(msg.content)

    tool = MessageTool(send_callback=send, default_channel="discord", default_chat_id="g")
    await tool.execute(content="hi")
    await tool.execute(content="hi")
    assert seen == ["hi", "hi"]
