"""A turn's usage row counts the tools of that turn, not of the conversation."""
from types import SimpleNamespace

from nanobot.agent.context import TranscriptInput
from nanobot.household import telemetry


def call(name):
    return {"role": "assistant", "tool_calls": [{"id": name, "function": {"name": name, "arguments": "{}"}}]}


HISTORY = [{"role": "user", "content": "prendé la luz"}, call("exec"), call("exec"),
           {"role": "tool", "content": "x"}, {"role": "assistant", "content": "listo"}]


def test_only_this_turns_calls_are_counted():
    ti = TranscriptInput(history=HISTORY, current_message="y la otra")
    messages = [{"role": "system", "content": "s"}, *HISTORY, {"role": "user", "content": "y la otra"},
                call("mcp_devices_set"), {"role": "tool", "content": "ok"}, {"role": "assistant", "content": "ok"}]
    ctx = SimpleNamespace(all_messages=messages, transcript_input=ti)
    assert telemetry.tool_names(telemetry.turn_messages(ctx)) == ["mcp_devices_set"]


def test_a_shortened_transcript_counts_after_the_last_message_from_the_person():
    ti = TranscriptInput(history=HISTORY * 5, current_message="y la otra")
    messages = [{"role": "system", "content": "s"}, call("exec"), {"role": "user", "content": "y la otra"},
                call("mcp_devices_find"), call("mcp_devices_set")]
    ctx = SimpleNamespace(all_messages=messages, transcript_input=ti)
    assert telemetry.tool_names(telemetry.turn_messages(ctx)) == ["mcp_devices_find", "mcp_devices_set"]
