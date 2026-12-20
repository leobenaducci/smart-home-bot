package com.chat.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class HomeAssistantOriginTest {
    private val ha = "http://192.0.2.10:21062"

    @Test fun pagesOnTheSameOriginStayInTheApp() {
        assertTrue(MainActivity.sameOrigin("http://192.0.2.10:21062/lovelace/0", ha))
        assertTrue(MainActivity.sameOrigin("HTTP://192.0.2.10:21062", ha))
    }

    @Test fun anotherPortOnTheSameHostIsNotHomeAssistant() {
        assertFalse(MainActivity.sameOrigin("http://192.0.2.10:8080/", ha))
        assertFalse(MainActivity.sameOrigin("https://192.0.2.10:21062/", ha))
    }

    @Test fun impliedPortsCount() {
        assertTrue(MainActivity.sameOrigin("https://ha.example/", "https://ha.example:443"))
        assertFalse(MainActivity.sameOrigin("http://ha.example/", "https://ha.example"))
    }

    @Test fun noOriginMatchesNothing() {
        assertFalse(MainActivity.sameOrigin("http://192.0.2.10:21062/", ""))
        assertFalse(MainActivity.sameOrigin("not a url", ha))
    }
}
