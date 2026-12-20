package com.chat.app.ntfy

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * What a phone catches up on after its socket was down.
 *
 * Run: `./gradlew :app:testReleaseUnitTest` (plain JVM).
 *
 * The case this came from: a search and a ring for Tomi's phone reached the
 * server while the phone slept, and it reopened four minutes later without
 * asking for them. The search was still running; the ring was not worth ringing.
 */
class NtfyReplayTest {

    private val now = 1_800_000_000L

    @Test fun `a first connect asks for nothing old`() {
        assertNull(NtfyReplay.since(0L, now))
        assertEquals("wss://n.example/Tomi,Family/ws",
            NtfyReplay.wsUrl("https://n.example/", listOf("Tomi", "Family"), null))
    }

    @Test fun `a reconnect asks for what came after the last message`() {
        val last = now - 4 * 60
        assertEquals(last, NtfyReplay.since(last, now))
        assertEquals("wss://n.example/Tomi/ws?since=$last",
            NtfyReplay.wsUrl("https://n.example", listOf("Tomi"), last))
    }

    @Test fun `a night asleep does not replay the night`() {
        assertEquals(now - NtfyReplay.MAX_REPLAY_S, NtfyReplay.since(now - 8 * 3600, now))
    }

    @Test fun `the search four minutes late is still carried out`() {
        // phone_find carries its own end time; nothing here holds it back.
        assertNull(NtfyReplay.staleTag(listOf("phone_find"), now - 4 * 60, now))
        assertNull(NtfyReplay.staleTag(listOf("location_request"), now - 4 * 60, now))
    }

    @Test fun `a ring minutes late is not rung`() {
        assertEquals("ring_phone", NtfyReplay.staleTag(listOf("ring_phone"), now - 4 * 60, now))
        assertNull(NtfyReplay.staleTag(listOf("ring_phone"), now - 30, now))
        assertEquals("device_cmd", NtfyReplay.staleTag(listOf("device_cmd"), now - 5 * 60, now))
    }

    @Test fun `an ordinary message has no age limit of its own`() {
        assertNull(NtfyReplay.staleTag(listOf("bell"), now - 14 * 60, now))
        assertNull(NtfyReplay.staleTag(emptyList(), now - 14 * 60, now))
    }

    @Test fun `a message with no time is not judged stale`() {
        assertNull(NtfyReplay.staleTag(listOf("ring_phone"), 0L, now))
    }

    @Test fun `ids are remembered once each and only the newest kept`() {
        var seen = emptyList<String>()
        seen = NtfyReplay.remember(seen, "a")
        seen = NtfyReplay.remember(seen, "a")
        assertEquals(listOf("a"), seen)
        repeat(NtfyReplay.SEEN_KEEP + 5) { seen = NtfyReplay.remember(seen, "m$it") }
        assertEquals(NtfyReplay.SEEN_KEEP, seen.size)
        assertEquals("m${NtfyReplay.SEEN_KEEP + 4}", seen.last())
    }
}
