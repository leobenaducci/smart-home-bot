package com.chat.app.ring

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.ContactsContract
import com.chat.app.family.FamilyDirectory
import org.json.JSONArray
import org.json.JSONObject
import java.text.Normalizer

/**
 * Who counts as family for the calls and messages that ring on silent: people,
 * each by phone number, and WhatsApp groups by name.
 *
 * WhatsApp and the dialer show a saved contact by the name it is saved under,
 * never the number, so the number is looked up in the phone's own contacts to
 * learn that name (READ_CONTACTS, asked when this is switched on). Without the
 * permission the name kept from when the person was picked stands in.
 */
object FamilyPeople {
    data class Person(val name: String, val phone: String)

    private const val PREFS = "loud"
    private const val PEOPLE = "family_people"
    private const val GROUPS = "family_groups"
    private const val FRESH_MS = 10 * 60_000L
    @Volatile private var known: Pair<Long, List<Person>>? = null

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /** Chosen on this phone, or, until somebody chooses, the household's own directory. */
    fun people(ctx: Context): List<Person> {
        val raw = prefs(ctx).getString(PEOPLE, null)
            ?: return FamilyDirectory.get(ctx).let { d ->
                d.people.filter { it.login != d.me }.map { Person(it.name, it.phone) }
            }
        return runCatching {
            val a = JSONArray(raw)
            (0 until a.length()).map { a.getJSONObject(it) }.map { Person(it.optString("name"), it.optString("phone")) }
        }.getOrDefault(emptyList())
    }

    fun groups(ctx: Context): String = prefs(ctx).getString(GROUPS, "").orEmpty()

    fun save(ctx: Context, people: List<Person>, groups: String) {
        val a = JSONArray()
        people.forEach { a.put(JSONObject().put("name", it.name).put("phone", it.phone)) }
        prefs(ctx).edit().putString(PEOPLE, a.toString()).putString(GROUPS, groups.trim()).apply()
        known = null
    }

    fun canReadContacts(ctx: Context) =
        ctx.checkSelfPermission(Manifest.permission.READ_CONTACTS) == PackageManager.PERMISSION_GRANTED

    /** The people under every name this phone may show them by. */
    private fun named(ctx: Context): List<Person> {
        known?.let { (at, list) -> if (System.currentTimeMillis() - at < FRESH_MS) return list }
        val saved = contacts(ctx)
        val list = people(ctx).flatMap { p ->
            saved.filter { samePhone(it.phone, p.phone) }.map { it.name }.distinct()
                .ifEmpty { listOf(p.name) }.map { Person(it, p.phone) }
        }
        known = System.currentTimeMillis() to list
        return list
    }

    /**
     * The phone's contacts, to compare with [samePhone]. Android's own lookup by
     * number does not find "11 5550-1234" from "+54 9 11 5550 1234", which is
     * how the same line is written in a contact and in the family directory.
     */
    private fun contacts(ctx: Context): List<Person> {
        if (!canReadContacts(ctx)) return emptyList()
        return runCatching {
            ctx.contentResolver.query(ContactsContract.CommonDataKinds.Phone.CONTENT_URI, arrayOf(
                ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                ContactsContract.CommonDataKinds.Phone.NUMBER), null, null, null)?.use { c ->
                buildList { while (c.moveToNext()) add(Person(c.getString(0).orEmpty(), c.getString(1).orEmpty())) }
            }.orEmpty().filter { it.name.isNotBlank() }
        }.getOrDefault(emptyList())
    }

    /** What the contact picker returned: that one contact's name and number, no permission needed. */
    fun picked(ctx: Context, uri: Uri): Person? = runCatching {
        ctx.contentResolver.query(uri, arrayOf(
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
            ContactsContract.CommonDataKinds.Phone.NUMBER), null, null, null)?.use { c ->
            if (c.moveToFirst()) Person(c.getString(0).orEmpty(), c.getString(1).orEmpty()) else null
        }
    }.getOrNull()

    fun isFamily(ctx: Context, title: String, sender: String, numbers: List<String>) =
        matches(title, sender, numbers, named(ctx), groups(ctx))

    // --- plain, so it can be tested without a phone --------------------------

    private fun plain(s: String) = Normalizer.normalize(s, Normalizer.Form.NFD)
        .replace(Regex("\\p{M}"), "").lowercase().replace(Regex("[^\\p{L}\\p{N}]+"), " ").trim()

    private fun digits(s: String) = s.filter { it.isDigit() }

    /** The same line, however each of them writes the country and area codes. */
    fun samePhone(a: String, b: String): Boolean {
        val x = digits(a); val y = digits(b)
        if (x.length < 6 || y.length < 6) return false
        return x == y || (x.length >= 8 && y.length >= 8 && x.takeLast(8) == y.takeLast(8))
    }

    /**
     * [title] and [sender] as a notification shows them. A person is the whole
     * name, not a word of it: "Tomi" is not "Tomi plomero". A "~" is WhatsApp
     * saying the name is what a stranger calls themself, so it is nobody's.
     */
    fun matches(title: String, sender: String, numbers: List<String>, people: List<Person>, groups: String): Boolean {
        // "Grupo (3 mensajes): Mora", and "Mora @ Grupo" on older versions.
        val bare = title.replace(Regex("\\s*\\(\\d+[^)]*\\)"), "")
        val shown = listOf(title, bare, sender, bare.substringAfterLast(": ", ""), bare.substringBefore(" @ ", ""))
            .map { it.trim() }.filter { it.isNotEmpty() && !it.startsWith("~") }
        val inGroup = listOf(bare, bare.substringBeforeLast(": ", ""), bare.substringAfter(" @ ", ""))
            .map { plain(it) }.filter { it.isNotEmpty() }
        if (groups.split(',').map { plain(it) }.any { it.isNotEmpty() && it in inGroup }) return true
        return people.any { p ->
            val name = plain(p.name)
            (name.isNotEmpty() && shown.any { plain(it) == name }) ||
                (numbers + shown.filter { s -> s.none { it.isLetter() } }).any { samePhone(it, p.phone) }
        }
    }
}
