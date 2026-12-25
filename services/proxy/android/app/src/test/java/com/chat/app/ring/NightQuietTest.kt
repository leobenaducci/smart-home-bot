package com.chat.app.ring

import java.util.Calendar
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NightQuietTest {
    private fun day(d: Int, h: Int, m: Int = 0) = Calendar.getInstance().apply { clear(); set(2026, Calendar.MARCH, d, h, m) }

    @Test fun `quiet from ten at night until seven`() {
        for (h in listOf(22, 23, 0, 3, 6)) assertTrue("$h", NightQuiet.at(h))
        for (h in listOf(7, 8, 12, 21)) assertFalse("$h", NightQuiet.at(h))
    }

    @Test fun `the next night is today's before ten, and tomorrow's from then on`() {
        assertEquals(day(10, 22).timeInMillis, NightQuiet.nextStart(day(10, 21, 59)))
        assertEquals(day(11, 22).timeInMillis, NightQuiet.nextStart(day(10, 22)))
        assertEquals(day(10, 22).timeInMillis, NightQuiet.nextStart(day(10, 3)))
    }

    @Test fun `at night a reminder is not wanted and an urgent alert is`() {
        fun w(p: Int, night: Boolean, urgent: Boolean = true, reminders: Boolean = true) =
            LoudAlert.chosen(listOf("alarm_clock"), p, urgent, reminders, night)
        assertTrue(w(3, night = false)); assertFalse(w(3, night = true))
        assertTrue(w(4, night = true)); assertFalse(w(4, night = true, urgent = false))
    }
}
