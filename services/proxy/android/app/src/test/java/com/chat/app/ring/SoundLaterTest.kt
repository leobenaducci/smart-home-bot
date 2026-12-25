package com.chat.app.ring

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SoundLaterTest {
    @Test fun `it sounds only when it is still there and nobody has seen it`() {
        assertTrue(SoundLater.sounds(shown = true, inUse = false, night = false))
        assertFalse(SoundLater.sounds(shown = false, inUse = false, night = false))
        assertFalse(SoundLater.sounds(shown = true, inUse = true, night = false))
    }

    @Test fun `what vibrated just before ten at night does not sound after`() =
        assertFalse(SoundLater.sounds(shown = true, inUse = false, night = true))
}
