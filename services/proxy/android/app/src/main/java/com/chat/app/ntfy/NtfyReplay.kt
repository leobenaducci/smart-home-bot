package com.chat.app.ntfy

/**
 * Catching up on what arrived while the socket was down.
 *
 * The socket used to subscribe without `since=`, and ntfy only replays when
 * asked, so anything published while this phone was asleep was simply lost: a
 * "find Mora's phone" search and the ring after it reached the server, and the
 * phone -- put to sleep by battery saving -- never heard either (2026-12-20).
 * It reopened four minutes later with the search still running and did not ask.
 *
 * So the socket asks for everything since the last message it saw, but never
 * further back than [MAX_REPLAY_S]: a phone off for a night should not wake to
 * a night's worth of commands. Commands are also judged by their own age when
 * they arrive -- a ring is for the person standing there now, not twenty
 * minutes ago -- and a message seen twice (the replay overlaps the last second)
 * is handled once.
 *
 * Pure functions, so the rules are tested on the JVM (NtfyReplayTest).
 */
object NtfyReplay {
    /** How far back a reconnect looks, at most. */
    const val MAX_REPLAY_S = 15 * 60L

    /** How many message ids are remembered to drop a repeat. */
    const val SEEN_KEEP = 64

    /**
     * The longest each kind of command is still worth carrying out, by tag.
     * A tag not here has no age limit of its own (only [MAX_REPLAY_S]).
     * `phone_find` and `location_track` carry their own end time and check it.
     */
    val STALE_AFTER_S: Map<String, Long> = mapOf(
        "ring_phone" to 120L,
        "ring_phone_stop" to 600L,
        "device_cmd" to 120L,
        "location_request" to 600L,
    )

    /**
     * The `since` to subscribe with: the last message's time, but no further
     * back than [MAX_REPLAY_S]. Null on a first connect (nothing seen yet):
     * an app just installed has nothing to catch up on.
     */
    fun since(lastSeenS: Long, nowS: Long): Long? {
        if (lastSeenS <= 0L) return null
        return maxOf(lastSeenS, nowS - MAX_REPLAY_S)
    }

    /** The socket URL for [topics], asking for what was missed when [since] is set. */
    fun wsUrl(server: String, topics: List<String>, since: Long?): String {
        val base = server.trimEnd('/').replaceFirst(Regex("^http"), "ws") + "/${topics.joinToString(",")}/ws"
        return if (since == null) base else "$base?since=$since"
    }

    /** The first tag of [tags] whose command is too old to carry out, or null. */
    fun staleTag(tags: List<String>, sentS: Long, nowS: Long): String? {
        if (sentS <= 0L) return null
        val age = nowS - sentS
        return tags.firstOrNull { t -> STALE_AFTER_S[t]?.let { age > it } ?: false }
    }

    /** [seen] with [id] added, oldest dropped past [SEEN_KEEP]. */
    fun remember(seen: List<String>, id: String): List<String> =
        (seen.filter { it != id } + id).takeLast(SEEN_KEEP)
}
