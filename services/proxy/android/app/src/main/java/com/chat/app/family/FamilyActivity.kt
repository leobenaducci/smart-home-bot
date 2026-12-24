package com.chat.app.family

import android.app.Activity
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.content.Context
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewGroup
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.chat.app.R
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID

/**
 * The family chat, native and offline-first: the conversation list comes from
 * the directory built into the APK, and what was received and sent is kept on
 * the phone. With data it goes through the portal like the chat page's Family
 * panel; without it, a message goes out as an SMS from this phone's SIM to
 * every recipient with a number, and is synced to the portal later.
 *
 * One screen built in code -- no layouts, no libraries -- because this is the
 * screen for when things are going wrong, and it has to open.
 */
class FamilyActivity : Activity() {
    private lateinit var chips: LinearLayout
    private lateinit var log: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var input: EditText
    private lateinit var urgentToggle: TextView
    private lateinit var status: TextView
    private val SMS_REQUEST = 41
    private lateinit var replyBar: LinearLayout
    private lateinit var replyWho: TextView
    private lateinit var replyLine: TextView
    private var urgent = false
    /** The message being answered: (name, one line of it), or null. */
    private var reply: Pair<String, String>? = null
    private var threads: List<Pair<String, String>> = emptyList()
    private var thread: String? = null
    private val main = Handler(Looper.getMainLooper())

    private val wall by lazy { getColor(R.color.wall) }
    private val plaster by lazy { getColor(R.color.plaster) }
    private val accent by lazy { getColor(R.color.family_accent) }
    private val red by lazy { getColor(R.color.family_urgent) }
    private val ink by lazy { getColor(R.color.family_ink) }
    private val muted by lazy { getColor(R.color.family_muted) }
    private val line by lazy { getColor(R.color.family_line) }
    private val card by lazy { getColor(R.color.family_card) }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun round(fill: Int, radius: Int, stroke: Int? = null) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = dp(radius).toFloat()
        if (stroke != null) setStroke(dp(1), stroke)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = getString(R.string.family_chat)
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(plaster) }

        status = TextView(this).apply {
            textSize = 13f; setTextColor(plaster); alpha = 0.75f
            setOnClickListener { if (!FamilySms.canSend(context)) askForSms() }
        }
        paintSmsStatus()
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(wall)
            setPadding(dp(18), dp(14), dp(18), dp(14))
            addView(TextView(context).apply {
                text = getString(R.string.family_chat); textSize = 21f; setTextColor(plaster)
                setTypeface(typeface, Typeface.BOLD)
            })
            addView(status)
        })

        chips = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(dp(12), dp(10), dp(12), dp(10))
        }
        root.addView(HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            addView(chips)
        })
        root.addView(View(this).apply { setBackgroundColor(line) },
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)))

        log = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(6), dp(12), dp(12))
        }
        scroll = ScrollView(this).apply { isFillViewport = true; addView(log) }
        root.addView(scroll, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        urgentToggle = TextView(this).apply {
            textSize = 13f
            setTypeface(typeface, Typeface.BOLD)
            setPadding(dp(12), dp(6), dp(12), dp(6))
            setOnClickListener { urgent = !urgent; paintUrgent() }
        }
        input = EditText(this).apply {
            hint = getString(R.string.family_hint)
            textSize = 16f; setTextColor(ink); setHintTextColor(muted)
            minLines = 1; maxLines = 5
            background = round(Color.WHITE, 22, line)
            setPadding(dp(16), dp(10), dp(16), dp(10))
        }
        val send = TextView(this).apply {
            text = "➤"; textSize = 20f; gravity = Gravity.CENTER; setTextColor(plaster)
            contentDescription = getString(R.string.send)
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(wall) }
            setOnClickListener { send() }
        }
        root.addView(View(this).apply { setBackgroundColor(line) },
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)))
        replyWho = TextView(this).apply {
            textSize = 12f; setTextColor(accent); setTypeface(typeface, Typeface.BOLD)
        }
        replyLine = TextView(this).apply {
            textSize = 13f; setTextColor(muted); maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        replyBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
            visibility = View.GONE
            background = quoteBackground()
            setPadding(dp(10), dp(6), dp(6), dp(6))
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                addView(replyWho); addView(replyLine)
            }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            addView(TextView(context).apply {
                text = "✕"; textSize = 16f; setTextColor(muted); gravity = Gravity.CENTER
                contentDescription = getString(R.string.reply_cancel)
                setPadding(dp(10), dp(4), dp(10), dp(4))
                setOnClickListener { setReply(null) }
            })
        }
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(card)
            setPadding(dp(12), dp(8), dp(12), dp(12))
            addView(replyBar, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { bottomMargin = dp(8) })
            addView(urgentToggle, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { bottomMargin = dp(8) })
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL; gravity = Gravity.BOTTOM
                addView(input, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                addView(send, LinearLayout.LayoutParams(dp(46), dp(46)).apply { marginStart = dp(8) })
            })
        })
        paintUrgent()
        setContentView(root)

        loadThreads(intent.getStringExtra(FamilyAlert.EXTRA_THREAD))
        // The directory may be newer on the portal; the built-in one is enough to start.
        Thread {
            FamilyDirectory.refresh(applicationContext)
            FamilyStore.flush(applicationContext)
            main.post { loadThreads(thread) }
        }.start()
    }

    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra(FamilyAlert.EXTRA_THREAD)?.let { loadThreads(it) }
    }

    /** A thin bar in the house colour down the left: what a quote looks like here. */
    private fun quoteBackground() = android.graphics.drawable.LayerDrawable(arrayOf(
        round(Color.argb(0x14, 0, 0, 0), 8),
        GradientDrawable().apply { setColor(accent) },
    )).apply { setLayerWidth(1, dp(3)); setLayerGravity(1, Gravity.START or Gravity.FILL_VERTICAL) }

    private fun setReply(r: Pair<String, String>?) {
        reply = r
        replyBar.visibility = if (r == null) View.GONE else View.VISIBLE
        if (r != null) {
            replyWho.text = r.first
            replyLine.text = r.second
            input.requestFocus()
            getSystemService(android.view.inputmethod.InputMethodManager::class.java)
                ?.showSoftInput(input, 0)
        }
    }

    private fun paintUrgent() {
        // Off, it is an outline; on, it is the red the alert rings with.
        urgentToggle.text = if (urgent) getString(R.string.urgent_on) else getString(R.string.urgent_off)
        urgentToggle.setTextColor(if (urgent) Color.WHITE else red)
        urgentToggle.background = if (urgent) round(red, 16) else round(Color.TRANSPARENT, 16, red)
    }

    private fun loadThreads(select: String?) {
        threads = FamilyDirectory.threads(this)
        val pick = threads.firstOrNull { it.first == select }?.first ?: threads.firstOrNull()?.first
        if (pick == null) {
            chips.removeAllViews()
            log.removeAllViews()
            status.text = getString(R.string.no_directory)
            return
        }
        open(pick)
    }

    private fun paintChips() {
        chips.removeAllViews()
        for ((id, name) in threads) {
            val on = id == thread
            chips.addView(TextView(this).apply {
                text = name; textSize = 14f
                setTextColor(if (on) plaster else ink)
                if (on || id.startsWith("g:")) setTypeface(typeface, Typeface.BOLD)
                background = if (on) round(wall, 18) else round(Color.WHITE, 18, line)
                setPadding(dp(14), dp(8), dp(14), dp(8))
                setOnClickListener { if (thread != id) open(id) }
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { marginEnd = dp(8) })
        }
    }

    private fun open(t: String) {
        if (thread != t) setReply(null)
        thread = t
        paintChips()
        // Looking at it is seeing it: stop the alert here, and everywhere else via the portal.
        FamilyAlert.stop(applicationContext, t)
        if (t.startsWith("g:") || t.startsWith("dm:")) Thread {
            FamilyApi.post("/family-chat/api/seen", JSONObject().put("thread", t))
        }.start()
        render()
    }

    private fun render() {
        val t = thread ?: return
        log.removeAllViews()
        val msgs = FamilyStore.list(this, t)
        if (msgs.isEmpty()) {
            log.addView(TextView(this).apply {
                text = getString(R.string.no_messages)
                textSize = 14f; setTextColor(muted); gravity = Gravity.CENTER
                setPadding(0, dp(56), 0, 0)
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            return
        }
        val clock = SimpleDateFormat("HH:mm", Locale.getDefault())
        val dayKey = SimpleDateFormat("yyyyMMdd", Locale.getDefault())
        val dayName = SimpleDateFormat("EEEE d MMM", Locale.getDefault())
        val today = dayKey.format(Date())
        var lastDay = ""
        for (m in msgs) {
            val d = Date(m.ts * 1000)
            val k = dayKey.format(d)
            if (k != lastDay) {
                lastDay = k
                log.addView(TextView(this).apply {
                    text = if (k == today) getString(R.string.today_cap) else dayName.format(d)
                    textSize = 12f; setTextColor(muted)
                    background = round(line, 10)
                    setPadding(dp(10), dp(3), dp(10), dp(3))
                }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    gravity = Gravity.CENTER_HORIZONTAL; topMargin = dp(10); bottomMargin = dp(6)
                })
            }
            log.addView(bubble(m, clock.format(d)))
        }
        scroll.post { scroll.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    /** One message: mine on the right in the house colour, theirs on the left; urgent in red. */
    private fun bubble(m: FamilyStore.Msg, time: String): View {
        val fg = if (m.mine) plaster else ink
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(8), dp(12), dp(6))
            background = GradientDrawable().apply {
                setColor(when {
                    m.mine && m.urgent -> red
                    m.mine -> wall
                    m.urgent -> Color.rgb(0xFB, 0xE4, 0xDF)
                    else -> Color.WHITE
                })
                // The corner nearest the sender is the tail.
                val r = dp(18).toFloat(); val s = dp(4).toFloat()
                cornerRadii = if (m.mine) floatArrayOf(r, r, r, r, s, s, r, r)
                              else floatArrayOf(r, r, r, r, r, r, s, s)
                if (m.urgent && !m.mine) setStroke(dp(2), red)
            }
            elevation = if (m.mine) 0f else dp(1).toFloat()
        }
        if (!m.mine) box.addView(TextView(this).apply {
            text = m.fromName; textSize = 12f; setTextColor(if (m.urgent) red else accent)
            setTypeface(typeface, Typeface.BOLD)
        })
        if (m.urgent) box.addView(TextView(this).apply {
            text = "‼ URGENTE"; textSize = 11f; setTextColor(if (m.mine) plaster else red)
            setTypeface(typeface, Typeface.BOLD)
        })
        if (m.replyText.isNotBlank()) box.addView(TextView(this).apply {
            text = android.text.SpannableStringBuilder().apply {
                val n = m.replyName.ifBlank { "?" }
                append(n, android.text.style.StyleSpan(Typeface.BOLD), 0)
                append("  ")
                append(m.replyText)
            }
            textSize = 13f; setTextColor(fg); alpha = 0.8f; maxLines = 2
            ellipsize = android.text.TextUtils.TruncateAt.END
            maxWidth = (resources.displayMetrics.widthPixels * 0.72).toInt()
            background = quoteBackground()
            setPadding(dp(10), dp(4), dp(8), dp(4))
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { bottomMargin = dp(4) })
        box.addView(TextView(this).apply {
            text = m.text; textSize = 16f; setTextColor(fg)
            maxWidth = (resources.displayMetrics.widthPixels * 0.72).toInt()
            setTextIsSelectable(true)
        })
        box.addView(TextView(this).apply {
            text = time + (if (m.via == "sms") " · SMS"
                else if (m.via == "wait" && FamilyStore.waiting(applicationContext, m.key)) " · " + getString(R.string.waiting_connection)
                else "")
            textSize = 11f; setTextColor(fg); alpha = 0.6f
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT).apply { gravity = Gravity.END; topMargin = dp(2) })
        val who = if (m.mine) getString(R.string.you) else m.fromName
        return SwipeRow(this) { setReply(who to m.text.replace(Regex("\\s+"), " ").trim().take(140)) }.apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = if (m.mine) Gravity.END else Gravity.START
            setPadding(if (m.mine) dp(40) else 0, dp(3), if (m.mine) 0 else dp(40), dp(3))
            addView(box)
        }
    }

    /**
     * A message row that slides left under the finger and, past a threshold,
     * answers that message -- the same gesture as the web chat. Vertical wins,
     * so scrolling the conversation never turns into a reply, and the text
     * inside stays selectable: the row only takes the touch once it is
     * clearly a sideways drag.
     */
    private class SwipeRow(ctx: Context, val onReply: () -> Unit) : LinearLayout(ctx) {
        private val slop = ViewConfiguration.get(ctx).scaledTouchSlop
        private val threshold = 56 * ctx.resources.displayMetrics.density
        private val maxDrag = 80 * ctx.resources.displayMetrics.density
        private var downX = 0f
        private var downY = 0f
        private var dragging = false

        override fun onInterceptTouchEvent(e: MotionEvent): Boolean {
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> { downX = e.x; downY = e.y; dragging = false }
                MotionEvent.ACTION_MOVE -> {
                    val dx = e.x - downX; val dy = e.y - downY
                    if (!dragging && dx < -slop && -dx > Math.abs(dy) * 1.5f) {
                        dragging = true
                        parent?.requestDisallowInterceptTouchEvent(true)
                    }
                }
            }
            return dragging
        }

        override fun onTouchEvent(e: MotionEvent): Boolean {
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> { downX = e.x; downY = e.y; return true }
                MotionEvent.ACTION_MOVE -> {
                    val dx = e.x - downX
                    if (!dragging && dx < -slop) {
                        dragging = true
                        parent?.requestDisallowInterceptTouchEvent(true)
                    }
                    if (dragging) translationX = dx.coerceIn(-maxDrag, 0f)
                    return true
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    val fire = dragging && e.actionMasked == MotionEvent.ACTION_UP && translationX <= -threshold
                    dragging = false
                    animate().translationX(0f).setDuration(150).start()
                    if (fire) {
                        performHapticFeedback(android.view.HapticFeedbackConstants.KEYBOARD_TAP)
                        onReply()
                    }
                    return true
                }
            }
            return super.onTouchEvent(e)
        }
    }

    private fun paintSmsStatus() {
        status.text = if (FamilySms.canSend(this)) getString(R.string.sms_on, getString(R.string.assistant_name))
        else getString(R.string.sms_off, getString(R.string.assistant_name))
    }

    /** SMS is optional. Asked here, when someone wants it, not at startup:
     *  recent Samsung phones block it for an app installed outside the store,
     *  and then Android answers "denied" without showing anything. That case
     *  gets the way round it, on the app's own settings page. */
    private fun askForSms() {
        requestPermissions(FamilySms.PERMISSIONS, SMS_REQUEST)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != SMS_REQUEST) return
        paintSmsStatus()
        if (FamilySms.canSend(this)) return
        if (permissions.none { shouldShowRequestPermissionRationale(it) }) {
            android.widget.Toast.makeText(this,
                getString(R.string.sms_blocked),
                android.widget.Toast.LENGTH_LONG).show()
            runCatching {
                startActivity(android.content.Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    android.net.Uri.fromParts("package", packageName, null)))
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (::status.isInitialized) paintSmsStatus()
    }

    private fun send() {
        val t = thread ?: return
        val text = input.text.toString().trim()
        if (text.isEmpty()) return
        val isUrgent = urgent
        val (replyName, replyText) = reply ?: ("" to "")
        val cid = "a" + UUID.randomUUID().toString().replace("-", "").take(20)
        input.setText("")
        urgent = false
        paintUrgent()
        setReply(null)
        status.text = getString(R.string.sending)
        val app = applicationContext
        Thread {
            val dir = FamilyDirectory.get(app)
            val me = dir.me?.let { FamilyDirectory.person(app, it) }
            val online = (t.startsWith("g:") || t.startsWith("dm:")) &&
                FamilyApi.post("/family-chat/api/send", JSONObject().put("thread", t).put("text", text)
                    .put("urgent", isUrgent).put("client_id", cid)
                    .apply {
                        if (replyText.isNotBlank()) put("reply", JSONObject()
                            .put("name", replyName).put("text", replyText))
                    }) != null
            var note = getString(R.string.sent)
            var via = if (online) "app" else "wait"
            // Somebody with no login is only reached by SMS: nothing would ever
            // send it later, so it goes back where it was typed.
            val giveBack = {
                main.post {
                    if (input.text.isBlank()) input.setText(text)
                    paintSmsStatus()
                }
            }
            if (!online && !FamilySms.canSend(app)) {
                if (t.startsWith("p:")) { giveBack(); return@Thread }
                // SMS is optional: it stays in the outbox and reaches the
                // portal, under the same client id, once there is data again.
                FamilyStore.queue(app, cid, t, text, isUrgent, replyName, replyText)
                note = getString(R.string.sent_later)
            } else if (!online) {
                // No portal: every recipient with a number gets it from this SIM now.
                val body = FamilySms.format(FamilyDirectory.threadName(app, t), me?.name ?: getString(R.string.family),
                    FamilySms.withQuote(text, replyName, replyText), isUrgent, cid)
                val rcpts = FamilyDirectory.recipients(app, if (t.startsWith("p:") && dir.me != null)
                    FamilyDirectory.dm(dir.me, t.removePrefix("p:")) else t)
                    .ifEmpty { listOfNotNull(FamilyDirectory.person(app, t.removePrefix("p:"))) }
                val sent = rcpts.count { FamilySms.send(app, it.phone, body) }
                val noNumber = rcpts.count { it.phone.isBlank() }
                if (sent > 0) via = "sms"
                else if (t.startsWith("p:")) { giveBack(); return@Thread }
                FamilyStore.queue(app, cid, t, text, isUrgent, replyName, replyText, smsSent = sent > 0)
                note = if (noNumber > 0) getString(R.string.sent_sms_some, sent, noNumber)
                    else getString(R.string.sent_sms, sent)
            }
            FamilyStore.add(app, FamilyStore.Msg(cid, t, me?.name ?: getString(R.string.me), text, isUrgent,
                System.currentTimeMillis() / 1000, mine = true, via = via,
                replyName = replyName, replyText = replyText))
            main.post { status.text = note; render() }
        }.start()
    }
}
