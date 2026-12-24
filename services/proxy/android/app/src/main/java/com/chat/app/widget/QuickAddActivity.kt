package com.chat.app.widget

import android.app.Activity
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognizerIntent
import android.util.Base64
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.chat.app.R
import com.chat.app.family.FamilyApi
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.Locale

/**
 * A reminder or an event from the widget's +: type it, dictate it, or attach a
 * photo of it (an appointment e-mail, a school notice), and Alfred makes it.
 *
 * It goes into the person's chat as if they had written it there, so what
 * Alfred sets is an ordinary reminder of theirs and his answer is in the
 * chat too; this sheet waits for that answer and shows it
 * (`/chat/api/quick-add`, then `/chat/voice/reply`, the voice overlay's way).
 * Dictation is the phone's own recogniser; the words go, not the audio.
 *
 * It is also "Recordatorio" in the share sheet (an activity-alias in the
 * manifest): share a WhatsApp message or a stretch of a chat, one or more
 * screenshots, or a voice note, and the same sheet opens with it attached.
 * A voice note is the one place audio goes to HomeCore, which transcribes it
 * (Whisper) before Alfred reads it; he finds the what and the when in it.
 */
class QuickAddActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var input: EditText
    private lateinit var status: TextView
    private lateinit var thumb: ImageView
    private lateinit var thumbBox: FrameLayout
    private lateinit var actions: LinearLayout
    private lateinit var done: TextView
    private var image: String? = null
    /** Shared screenshots past the first: a conversation is often several. */
    private val moreImages = ArrayList<String>()
    /** A shared voice note, as a data: URL. */
    private var audio: String? = null
    private var sending = false

    private var dark = false
    private var card = 0; private var ink = 0; private var muted = 0; private var line = 0
    private var wall = 0; private var plaster = 0; private var accent = 0

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
    private fun round(fill: Int, radius: Int, stroke: Int? = null) = GradientDrawable().apply {
        setColor(fill); cornerRadius = dp(radius).toFloat()
        if (stroke != null) setStroke(dp(1), stroke)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        dark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        wall = getColor(R.color.wall); plaster = getColor(R.color.plaster); accent = getColor(R.color.casa_accent)
        if (dark) {
            card = 0xFF1F1F1D.toInt(); ink = 0xFFECEBE8.toInt(); muted = 0xFF9A9893.toInt(); line = 0xFF33322F.toInt()
        } else {
            card = getColor(R.color.family_card); ink = getColor(R.color.family_ink)
            muted = getColor(R.color.family_muted); line = getColor(R.color.family_line)
        }
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or
            WindowManager.LayoutParams.SOFT_INPUT_STATE_VISIBLE)

        val sheet = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = round(card, 20, line)
            setPadding(dp(18), dp(16), dp(18), dp(16))
            isClickable = true      // a tap on the sheet is not a tap outside it
        }
        sheet.addView(TextView(this).apply {
            text = getString(R.string.quick_title); textSize = 17f; setTextColor(ink)
            setTypeface(typeface, Typeface.BOLD)
        })
        input = EditText(this).apply {
            hint = getString(R.string.quick_hint)
            textSize = 16f; setTextColor(ink); setHintTextColor(muted)
            minLines = 2; maxLines = 5
            background = round(if (dark) 0xFF151514.toInt() else Color.WHITE, 14, line)
            setPadding(dp(14), dp(10), dp(14), dp(10))
        }
        sheet.addView(input, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(12) })

        thumb = ImageView(this).apply { scaleType = ImageView.ScaleType.CENTER_CROP }
        thumbBox = FrameLayout(this).apply {
            visibility = View.GONE
            addView(thumb, FrameLayout.LayoutParams(dp(72), dp(72)))
            addView(TextView(context).apply {
                text = "✕"; textSize = 13f; setTextColor(Color.WHITE); gravity = Gravity.CENTER
                background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(0xAA000000.toInt()) }
                contentDescription = getString(R.string.photo_remove)
                setOnClickListener { setImage(null, null) }
            }, FrameLayout.LayoutParams(dp(24), dp(24), Gravity.TOP or Gravity.END))
        }
        sheet.addView(thumbBox, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(10) })

        status = TextView(this).apply { textSize = 14f; setTextColor(ink); visibility = View.GONE }
        sheet.addView(status, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(12) })

        actions = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        actions.addView(chip(getString(R.string.dictate)) { dictate() })
        actions.addView(chip(getString(R.string.photo)) { pickImage() }, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { marginStart = dp(8) })
        actions.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
        actions.addView(TextView(this).apply {
            text = getString(R.string.send); textSize = 15f; setTextColor(plaster); setTypeface(typeface, Typeface.BOLD)
            background = round(wall, 20)
            setPadding(dp(18), dp(10), dp(18), dp(10))
            setOnClickListener { send() }
        })
        sheet.addView(actions, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(14) })

        done = TextView(this).apply {
            text = getString(R.string.done); textSize = 15f; setTextColor(plaster); setTypeface(typeface, Typeface.BOLD)
            gravity = Gravity.CENTER; background = round(wall, 20); visibility = View.GONE
            setPadding(dp(18), dp(10), dp(18), dp(10))
            setOnClickListener { finish() }
        }
        sheet.addView(done, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(14); gravity = Gravity.END })

        val root = FrameLayout(this).apply {
            setBackgroundColor(0x66000000)
            // Outside the sheet closes it -- unless Alfred is still answering,
            // when the answer would be lost from view (it is in the chat anyway).
            setOnClickListener { if (!sending) finish() }
            addView(sheet, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM).apply {
                setMargins(dp(10), dp(10), dp(10), dp(16))
            })
        }
        setContentView(root)
        input.requestFocus()
        takeShared(intent)
    }

    // --- what was shared to "Recordatorio" -------------------------------------

    private fun takeShared(intent: Intent?) {
        if (intent == null) return
        val type = intent.type.orEmpty()
        when (intent.action) {
            Intent.ACTION_SEND -> {
                val stream = streamOf(intent)
                val text = listOfNotNull(intent.getStringExtra(Intent.EXTRA_SUBJECT),
                    intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString())
                    .filter { it.isNotBlank() }.joinToString("\n")
                if (text.isNotBlank()) { input.setText(text.take(MAX_SHARED_TEXT)); input.setSelection(input.text.length) }
                when {
                    stream == null -> Unit
                    type.startsWith("image/") -> Thread { load(stream) }.start()
                    type.startsWith("audio/") || type == "application/ogg" -> Thread { loadAudio(stream, type) }.start()
                }
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val uris = streamsOf(intent).take(MAX_IMAGES)
                if (type.startsWith("image/") && uris.isNotEmpty()) Thread {
                    uris.forEachIndexed { i, uri -> load(uri, first = i == 0) }
                }.start()
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun streamOf(intent: Intent): Uri? =
        if (android.os.Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        else intent.getParcelableExtra(Intent.EXTRA_STREAM)

    @Suppress("DEPRECATION")
    private fun streamsOf(intent: Intent): List<Uri> =
        (if (android.os.Build.VERSION.SDK_INT >= 33) intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
        else intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)).orEmpty()

    /** A voice note as it is: WhatsApp's are Opus in Ogg, a few hundred KB. */
    private fun loadAudio(uri: Uri, type: String) {
        try {
            val bytes = contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: throw IllegalStateException()
            if (bytes.size > MAX_AUDIO_BYTES) {
                main.post { Toast.makeText(this, getString(R.string.audio_long), Toast.LENGTH_LONG).show() }
                return
            }
            val mime = type.ifBlank { "audio/ogg" }.substringBefore(';')
            val url = "data:$mime;base64," + Base64.encodeToString(bytes, Base64.NO_WRAP)
            main.post {
                audio = url
                say(getString(R.string.audio_added, getString(R.string.assistant_name)))
            }
        } catch (e: Exception) {
            main.post { Toast.makeText(this, getString(R.string.audio_unread), Toast.LENGTH_SHORT).show() }
        }
    }

    private fun chip(label: String, onClick: () -> Unit) = TextView(this).apply {
        text = label; textSize = 14f; setTextColor(ink)
        background = round(Color.TRANSPARENT, 18, line)
        setPadding(dp(14), dp(8), dp(14), dp(8))
        setOnClickListener { if (!sending) onClick() }
    }

    // --- dictation and the photo --------------------------------------------

    private fun dictate() {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault().toLanguageTag())
            .putExtra(RecognizerIntent.EXTRA_PROMPT, getString(R.string.what_when))
        try {
            startActivityForResult(intent, REQ_SPEECH)
        } catch (e: Exception) {
            Toast.makeText(this, getString(R.string.no_dictation), Toast.LENGTH_SHORT).show()
        }
    }

    private fun pickImage() {
        val intent = Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE)
        try {
            startActivityForResult(Intent.createChooser(intent, "Elegir una foto"), REQ_IMAGE)
        } catch (e: Exception) {
            Toast.makeText(this, getString(R.string.no_gallery), Toast.LENGTH_SHORT).show()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (resultCode != RESULT_OK || data == null) return
        when (requestCode) {
            REQ_SPEECH -> {
                val said = data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull().orEmpty()
                if (said.isNotBlank()) {
                    val before = input.text.toString().trim()
                    input.setText(if (before.isEmpty()) said else "$before $said")
                    input.setSelection(input.text.length)
                }
            }
            REQ_IMAGE -> data.data?.let { uri -> Thread { load(uri) }.start() }
        }
    }

    /** The picture, scaled to what reading an appointment needs, as a data: URL.
     *  A second or later shared screenshot goes beside the first, not over it. */
    private fun load(uri: Uri, first: Boolean = true) {
        try {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) }
            var sample = 1
            while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= MAX_SIDE) sample *= 2
            val bmp = contentResolver.openInputStream(uri)?.use {
                BitmapFactory.decodeStream(it, null, BitmapFactory.Options().apply { inSampleSize = sample })
            } ?: throw IllegalStateException("unreadable")
            val scale = MAX_SIDE.toFloat() / maxOf(bmp.width, bmp.height)
            val fit = if (scale < 1f) Bitmap.createScaledBitmap(bmp,
                (bmp.width * scale).toInt(), (bmp.height * scale).toInt(), true) else bmp
            val out = ByteArrayOutputStream()
            fit.compress(Bitmap.CompressFormat.JPEG, 85, out)
            val url = "data:image/jpeg;base64," + Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
            main.post {
                if (first) setImage(url, fit) else {
                    moreImages.add(url)
                    say(getString(R.string.photos_added, moreImages.size + 1))
                }
            }
        } catch (e: Exception) {
            main.post { Toast.makeText(this, getString(R.string.photo_unread), Toast.LENGTH_SHORT).show() }
        }
    }

    private fun setImage(url: String?, bmp: Bitmap?) {
        image = url
        if (url == null) moreImages.clear()
        thumb.setImageBitmap(bmp)
        thumbBox.visibility = if (url == null) View.GONE else View.VISIBLE
    }

    // --- sending ------------------------------------------------------------

    private fun say(text: String) {
        status.text = text
        status.visibility = View.VISIBLE
    }

    private fun send() {
        val text = input.text.toString().trim()
        val img = image
        val voice = audio
        if (text.isEmpty() && img == null && voice == null) {
            Toast.makeText(this, getString(R.string.quick_empty), Toast.LENGTH_SHORT).show()
            return
        }
        sending = true
        input.isEnabled = false
        actions.visibility = View.GONE
        say(getString(R.string.quick_noting, getString(R.string.assistant_name)))
        Thread {
            val body = JSONObject().put("text", text)
            if (img != null) body.put("image", img)
            if (moreImages.isNotEmpty()) body.put("images", org.json.JSONArray(moreImages))
            if (voice != null) body.put("audio", voice)
            val started = FamilyApi.post("/chat/api/quick-add", body)
            val id = started?.optString("reply_id").orEmpty()
            if (id.isEmpty()) {
                main.post { failed(getString(R.string.quick_failed, getString(R.string.assistant_name))) }
                return@Thread
            }
            var reply: String? = null
            val until = System.currentTimeMillis() + WAIT_MS
            while (System.currentTimeMillis() < until && !isFinishing) {
                val r = FamilyApi.get("/chat/voice/reply?id=$id")
                if (r != null && !r.optBoolean("pending", true)) { reply = r.optString("text"); break }
                Thread.sleep(1500)
            }
            AlfredWidget.refresh(applicationContext)
            main.post {
                sending = false
                say(reply?.ifBlank { null } ?: getString(R.string.quick_later, getString(R.string.assistant_name)))
                done.visibility = View.VISIBLE
            }
        }.start()
    }

    private fun failed(message: String) {
        sending = false
        say(message)
        input.isEnabled = true
        actions.visibility = View.VISIBLE
    }

    companion object {
        private const val REQ_SPEECH = 71
        private const val REQ_IMAGE = 72
        private const val MAX_SIDE = 1600
        private const val MAX_IMAGES = 4
        private const val MAX_AUDIO_BYTES = 8 * 1024 * 1024
        private const val MAX_SHARED_TEXT = 6000
        private const val WAIT_MS = 120_000L
    }
}
