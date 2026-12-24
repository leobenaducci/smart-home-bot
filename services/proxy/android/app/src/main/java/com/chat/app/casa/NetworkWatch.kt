package com.chat.app.casa

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.Looper

/**
 * Tells a screen that the phone may have come home or left: the wifi, mobile
 * data or the VPN became, or stopped being, the way out. It says only that
 * something changed; whether the house answers is a question for the house,
 * so [changed] asks it again.
 *
 * Asked more than once after each change, because a network is announced
 * before its names resolve and while the old one still carries traffic.
 */
class NetworkWatch(ctx: Context, private val changed: () -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private val cm = ctx.applicationContext.getSystemService(ConnectivityManager::class.java)
    private var callback: ConnectivityManager.NetworkCallback? = null
    // Off the main thread: closing a TLS connection writes a goodbye on it, and
    // Android kills an app that uses the network there (2026-12-24, every open).
    private val ask = Runnable {
        Thread {
            runCatching { CasaApi.dropConnections() }
            main.post { if (callback != null) changed() }
        }.start()
    }

    private fun again() {
        main.removeCallbacks(ask)
        for (ms in ASK_AFTER_MS) main.postDelayed(ask, ms)
    }

    /** Android reports the current network on registering, so a change made while away is caught too. */
    fun start() {
        if (callback != null) return
        val c = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { main.post { if (callback === this) again() } }
            override fun onLost(network: Network) { main.post { if (callback === this) again() } }
        }
        callback = c
        if (runCatching { cm?.registerDefaultNetworkCallback(c) }.isFailure) callback = null
    }

    fun stop() {
        main.removeCallbacks(ask)
        callback?.let { c -> runCatching { cm?.unregisterNetworkCallback(c) } }
        callback = null
    }

    private companion object { val ASK_AFTER_MS = longArrayOf(300, 2500, 8000) }
}
