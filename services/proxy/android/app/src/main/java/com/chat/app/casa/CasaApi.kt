package com.chat.app.casa

import android.webkit.CookieManager
import com.chat.app.ntfy.NtfyClientService
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * The house's device service, as the portal carries it (`/home-devices/`),
 * with the WebView's session cookie -- the same way the family chat reaches
 * the portal (FamilyApi). Never throws: every call answers an [Answer], and
 * the screen decides what a refusal means.
 *
 * Redirects are not followed. A session that has run out is the portal
 * redirecting to its login page, and followed, that is a 200 full of HTML.
 */
object CasaApi {
    private val http = OkHttpClient.Builder()
        .connectTimeout(6, TimeUnit.SECONDS)
        .callTimeout(12, TimeUnit.SECONDS)
        .followRedirects(false)
        .followSslRedirects(false)
        .build()
    private val JSON = "application/json".toMediaType()
    private const val MOUNT = "/home-devices"

    /** The portal's word for a house-only page asked from outside (`_carry_mount`). */
    private const val AWAY_PREFIX = "Available only at home"

    @Volatile private var csrf: String? = null

    class Answer(val code: Int, val json: JSONObject?) {
        val ok get() = code in 200..299 && json != null
        /** No session, or one the portal no longer accepts. */
        val signedOut get() = code == 401 || code in 300..399
        /** The phone is not at home and not on the VPN. */
        val away get() = code == 404 && json?.optString("error").orEmpty().startsWith(AWAY_PREFIX)
        val error get() = json?.optString("error").orEmpty()
    }

    fun url(path: String) = NtfyClientService.API_BASE.trimEnd('/') + MOUNT + path

    private fun call(path: String, body: JSONObject?, token: String? = null): Answer {
        val u = url(path)
        val b = Request.Builder().url(u).header("Accept", "application/json")
        CookieManager.getInstance().getCookie(u)?.takeIf { it.isNotBlank() }?.let { b.header("Cookie", it) }
        if (token != null) b.header("X-CSRF-Token", token)
        if (body != null) b.post(body.toString().toRequestBody(JSON))
        return try {
            http.newCall(b.build()).execute().use { r ->
                // The portal's session lives in its cookie, and handing out a
                // CSRF token writes the token into it. Kept where the WebView
                // keeps it, as a browser would, or the next write carries the
                // old cookie and is refused for the token it was just given.
                val set = r.headers("Set-Cookie")
                if (set.isNotEmpty()) {
                    val jar = CookieManager.getInstance()
                    set.forEach { jar.setCookie(u, it) }
                    jar.flush()
                }
                val text = r.body?.string().orEmpty()
                val json = try { JSONObject(text.ifBlank { "{}" }) } catch (e: Exception) { null }
                Answer(r.code, json)
            }
        } catch (e: Exception) {
            Answer(0, null)
        }
    }

    fun get(path: String): Answer = call(path, null)

    /** A write, with the portal's CSRF token: fetched once, fetched again on a 403. */
    fun post(path: String, body: JSONObject): Answer {
        for (attempt in 0..1) {
            val token = csrf ?: get("/_csrf").json?.optString("csrf")?.takeIf { it.isNotBlank() }
                ?.also { csrf = it }
                ?: return Answer(401, null)
            val a = call(path, body, token)
            if (a.code != 403) return a
            csrf = null
        }
        return Answer(403, null)
    }
}
