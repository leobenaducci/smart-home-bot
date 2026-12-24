package com.chat.app.notif

import java.net.InetAddress

/** An address on the house's network or the VPN: private, carrier-grade (100.64/10) or fc00::/7. */
internal fun nearby(a: InetAddress?): Boolean {
    val b = a?.address ?: return false
    return a.isSiteLocalAddress || a.isLinkLocalAddress || a.isLoopbackAddress ||
        (b.size == 4 && b[0] == 100.toByte() && (b[1].toInt() and 0xC0) == 64) ||
        (b.size == 16 && (b[0].toInt() and 0xFE) == 0xFC)
}
