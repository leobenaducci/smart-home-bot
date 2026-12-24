"""A reply carries what it replies to, and a voice note becomes words.

"alfred, recordame esto" sent as a reply means *that* message, and until now
Alfred saw only the four words. And no voice note was ever transcribed: the
bridge did not download audio, so a thousand were stored as "[Voice Message:
Audio not available]", unsearchable, invisible to the reminder scout.

What these pin:
- the quoted text is put in front of the reply, for the store and for the turn;
- a quoted voice note is transcribed, a quoted picture is attached;
- whether Alfred was called is decided on the reply's own words: a quoted
  message that says "alfred" did not call him;
- a voice note is transcribed by the house (HomeCore's Whisper), never by the
  hosted service upstream's transcriber would use, and its file is not tagged
  under the transcript.
"""
import json

from nanobot.household.whatsapp_bridge import WhatsAppChannel, WhatsAppConfig


class FakeBus:
    def __init__(self):
        self.inbound = []

    async def publish_inbound(self, msg):
        self.inbound.append(msg)


def make_channel(reply_mode="off", heard="el turno es el jueves a las 10"):
    ch = WhatsAppChannel(WhatsAppConfig(enabled=True, allow_from=["56911111111"]), FakeBus())
    ch.ingested, ch.transcribed = [], []

    async def _fake_ingest(**kw):
        ch.ingested.append(kw)
        return reply_mode

    async def _fake_transcribe(path):
        ch.transcribed.append(str(path))
        return heard

    ch._ingest = _fake_ingest
    ch.transcribe_audio = _fake_transcribe
    return ch


def bridge_message(text, *, quoted=None, media=None, from_me=True, msg_id="m1"):
    return json.dumps({
        "type": "message", "pn": "56911111111@s.whatsapp.net",
        "sender": "56911111111@s.whatsapp.net", "content": text, "id": msg_id,
        "isGroup": False, "fromMe": from_me, "timestamp": 1786897021,
        "senderName": "", "chatName": "Mora",
        **({"quoted": quoted} if quoted else {}),
        **({"media": media} if media else {}),
    })


async def test_a_reply_naming_alfred_carries_the_quoted_text():
    ch = make_channel()
    await ch._handle_bridge_message(bridge_message(
        "alfred recordame esto",
        quoted={"kind": "text", "text": "La reunión es el martes 18 hs", "sender": "x@lid"}))
    stored = ch.ingested[0]["content"]
    assert stored.startswith("[Replying to: La reunión es el martes 18 hs]"), stored
    assert stored.endswith("alfred recordame esto")
    assert len(ch.bus.inbound) == 1, "naming Alfred in the reply must still call him"
    assert "martes 18 hs" in ch.bus.inbound[0].content


async def test_a_quoted_message_saying_alfred_does_not_call_him():
    ch = make_channel()
    await ch._handle_bridge_message(bridge_message(
        "jaja", quoted={"kind": "text", "text": "preguntale a alfred", "sender": "x@lid"}))
    assert ch.ingested, "it is still stored"
    assert ch.bus.inbound == [], "only the reply's own words can call him"


async def test_a_quoted_voice_note_is_transcribed():
    ch = make_channel()
    await ch._handle_bridge_message(bridge_message(
        "alfred anotalo",
        quoted={"kind": "audio", "text": "[Voice Message]", "sender": "x@lid",
                "media": "/media/wa_1.ogg"}))
    assert ch.transcribed == ["/media/wa_1.ogg"]
    assert "(voice note) el turno es el jueves a las 10" in ch.bus.inbound[0].content


async def test_a_quoted_picture_goes_along():
    ch = make_channel()
    await ch._handle_bridge_message(bridge_message(
        "alfred qué dice esto",
        quoted={"kind": "image", "text": "", "sender": "x@lid", "media": "/media/wa_2.jpg"}))
    turn = ch.bus.inbound[0]
    assert "/media/wa_2.jpg" in (turn.media or []), turn.media
    assert "[Replying to: (image)]" in turn.content


async def test_a_voice_note_is_stored_as_its_words_without_its_file():
    ch = make_channel()
    await ch._handle_bridge_message(bridge_message(
        "[Voice Message]", media=["/media/wa_3.ogg"], from_me=False, msg_id="m3"))
    assert ch.transcribed == ["/media/wa_3.ogg"]
    assert ch.ingested[0]["content"] == "el turno es el jueves a las 10"


async def test_a_voice_note_that_could_not_be_heard_says_so():
    ch = make_channel(heard="")
    await ch._handle_bridge_message(bridge_message(
        "[Voice Message]", media=["/media/wa_4.ogg"], from_me=False, msg_id="m4"))
    assert ch.ingested[0]["content"].startswith("[Voice Message: Transcription failed]")


async def test_transcription_goes_to_the_house_not_a_hosted_service(monkeypatch, tmp_path):
    ch = WhatsAppChannel(WhatsAppConfig(enabled=True), FakeBus())
    monkeypatch.setenv("HOMECORE_URL", "https://portal.example")
    monkeypatch.setenv("HOMECORE_USER_ID", "999000111")
    monkeypatch.setenv("HOMECORE_PROXY_TOKEN", "t" * 32)
    clip = tmp_path / "wa_5.ogg"
    clip.write_bytes(b"OggS")
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"text": " hola "}

    class FakeClient:
        def __init__(self, **kw):
            seen["wait"] = kw["timeout"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            seen["url"] = url
            seen["user"] = kw["headers"]["X-Proxy-User"]
            return FakeResponse()

    import nanobot.household.whatsapp_bridge as wb
    monkeypatch.setattr(wb.httpx, "AsyncClient", FakeClient)
    assert await ch.transcribe_audio(clip) == "hola"
    assert seen == {"url": "https://portal.example/chat/transcribe", "user": "999000111", "wait": 125}
    # Nine minutes: 2 minutes were not enough on a busy machine (2026-12-24).
    assert 400 < wb.voice_wait_s(1_175_957) < 500 and wb.voice_wait_s(10**9) == 915
