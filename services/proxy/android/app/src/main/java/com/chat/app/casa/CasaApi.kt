package com.chat.app.casa

import android.webkit.CookieManager
import com.chat.app.ntfy.NtfyClientService
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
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
    /** The chat proxy's, which answers first on the internet side (`_lan_only`). */
    private const val AWAY_PROXY = "No disponible fuera de la casa"

    /** Whether an answer is the house refusing a phone that is outside it. */
    fun saysAway(code: Int, error: String) =
        code == 404 && (error.startsWith(AWAY_PREFIX) || error.startsWith(AWAY_PROXY))

    @Volatile private var csrf: String? = null

    class Answer(val code: Int, val json: JSONObject?) {
        val ok get() = code in 200..299 && json != null
        /** No session, or one the portal no longer accepts. */
        val signedOut get() = code == 401 || code in 300..399
        /** The phone is not at home and not on the VPN. */
        val away get() = saysAway(code, error)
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
                keepCookies(u, r)
                val text = r.body?.string().orEmpty()
                val json = try { JSONObject(text.ifBlank { "{}" }) } catch (e: Exception) { null }
                Answer(r.code, json)
            }
        } catch (e: Exception) {
            Answer(0, null)
        }
    }

    private fun keepCookies(u: String, r: Response) {
        val set = r.headers("Set-Cookie")
        if (set.isEmpty()) return
        val jar = CookieManager.getInstance()
        set.forEach { jar.setCookie(u, it) }
        jar.flush()
    }

    /** An answer as it came, for the map's page. Code 0: there was none. */
    class Raw(val code: Int, val type: String, val location: String, val headers: Map<String, String>, val bytes: ByteArray) {
        val away get() = code == 404 && saysAway(code,
            runCatching { JSONObject(String(bytes)).optString("error") }.getOrDefault(""))
    }

    /** After a change of network: the next call opens a connection on the new one. */
    fun dropConnections() = http.connectionPool.evictAll()

    /**
     * A request the map's WebView would have made, made here instead. On
     * 2026-12-24 a phone on the house's wifi got this screen's own calls
     * answered by the house and the map's by the copy on the internet, which
     * refuses it ("No disponible fuera de la casa"): the WebView keeps its own
     * connections and names, and nothing lets an app reset them.
     */
    fun raw(method: String, u: String, headers: Map<String, String>, body: String?): Raw {
        val b = Request.Builder().url(u)
        // Not the page's own Accept-Encoding: OkHttp only unpacks what it asked for itself.
        for ((k, v) in headers) if (k.lowercase() !in setOf("cookie", "accept-encoding", "host", "content-length")) b.header(k, v)
        CookieManager.getInstance().getCookie(u)?.takeIf { it.isNotBlank() }?.let { b.header("Cookie", it) }
        val sent = body?.toByteArray()?.toRequestBody(
            headers.entries.firstOrNull { it.key.equals("Content-Type", true) }?.value?.toMediaTypeOrNull() ?: JSON)
        return try {
            b.method(method, sent ?: if (method in setOf("POST", "PUT", "PATCH")) ByteArray(0).toRequestBody(null) else null)
            http.newCall(b.build()).execute().use { r ->
                keepCookies(u, r)
                val drop = setOf("set-cookie", "content-encoding", "content-length", "transfer-encoding", "alt-svc")
                Raw(r.code, r.header("Content-Type").orEmpty(), r.header("Location").orEmpty(),
                    r.headers.names().filter { it.lowercase() !in drop }.associateWith { r.header(it).orEmpty() },
                    r.body?.bytes() ?: ByteArray(0))
            }
        } catch (e: Exception) {
            Raw(0, "", "", emptyMap(), ByteArray(0))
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
