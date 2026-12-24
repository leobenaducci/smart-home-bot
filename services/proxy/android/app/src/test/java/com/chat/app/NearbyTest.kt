package com.chat.app

import com.chat.app.notif.nearby
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress

/** Who may be handed a phone call: the house's network and the VPN, never an address out there. */
class NearbyTest {
    private fun near(s: String) = nearby(InetAddress.getByName(s))

    @Test fun theHouseAndTheVpn() {
        for (a in listOf("192.168.1.10", "10.8.0.1", "172.20.0.3", "100.64.0.9", "100.127.1.1", "fd00::1", "127.0.0.1"))
            assertTrue(a, near(a))
    }

    @Test fun notTheInternet() {
        for (a in listOf("203.0.113.7", "100.63.255.1", "100.128.0.1", "172.32.0.1", "2001:db8::1"))
            assertFalse(a, near(a))
        assertFalse(nearby(null))
    }
}
