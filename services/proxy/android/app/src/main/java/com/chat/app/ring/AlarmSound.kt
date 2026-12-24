package com.chat.app.ring

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import com.chat.app.AppLog

/**
 * The alarm tone and the vibration behind every alert that has to be heard on a
 * silenced phone, on the alarm stream: what silent mode and Do Not Disturb let
 * through. One tone and one vibration for however many alerts want them, each
 * under its own key, because the alarm volume is raised for the ringing and put
 * back after it -- two owners doing that to each other leave it raised.
 */
object AlarmSound {
    private val ringing = mutableMapOf<String, Boolean>()   // key -> at full volume
    private val buzzing = mutableSetOf<String>()
    private var player: MediaPlayer? = null
    private var vibrator: Vibrator? = null
    private var previousVolume: Int? = null

    private val ALARM = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_ALARM)
        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
        .build()

    @Synchronized
    fun vibrate(ctx: Context, key: String) {
        buzzing += key
        if (vibrator != null) return
        val v = (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S)
            ctx.getSystemService(VibratorManager::class.java)?.defaultVibrator
        else @Suppress("DEPRECATION") ctx.getSystemService(Vibrator::class.java)) ?: return
        vibrator = v
        runCatching { v.vibrate(VibrationEffect.createWaveform(longArrayOf(0, 900, 700), 0), ALARM) }
    }

    /** Rings until [quiet]. Not [full]: the person's own alarm volume, raised only if it is close to nothing. */
    @Synchronized
    fun ring(ctx: Context, key: String, full: Boolean) {
        ringing[key] = full
        val am = ctx.getSystemService(AudioManager::class.java)
        if (am != null) runCatching {
            val now = am.getStreamVolume(AudioManager.STREAM_ALARM)
            val max = am.getStreamMaxVolume(AudioManager.STREAM_ALARM)
            val want = if (full) max else maxOf(now, max * 2 / 5)
            if (want > now) {
                if (previousVolume == null) previousVolume = now
                am.setStreamVolume(AudioManager.STREAM_ALARM, want, 0)
            }
        }
        if (player != null) return
        try {
            val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
                ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
            player = MediaPlayer().apply {
                setAudioAttributes(ALARM)
                setDataSource(ctx, uri)
                isLooping = true
                prepare()
                start()
            }
        } catch (e: Exception) {
            AppLog.log(ctx, "AlfredAlarm", "ringtone failed: ${e.message}")
        }
    }

    @Synchronized
    fun quiet(ctx: Context, key: String) {
        ringing.remove(key)
        if (ringing.isNotEmpty()) return
        player?.let { p ->
            runCatching { if (p.isPlaying) p.stop() }
            runCatching { p.release() }
        }
        player = null
        previousVolume?.let { v ->
            runCatching { ctx.getSystemService(AudioManager::class.java)?.setStreamVolume(AudioManager.STREAM_ALARM, v, 0) }
        }
        previousVolume = null
    }

    @Synchronized
    fun stop(ctx: Context, key: String) {
        quiet(ctx, key)
        buzzing.remove(key)
        if (buzzing.isNotEmpty()) return
        runCatching { vibrator?.cancel() }
        vibrator = null
    }
}
