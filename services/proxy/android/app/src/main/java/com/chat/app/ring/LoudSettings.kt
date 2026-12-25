package com.chat.app.ring

import android.content.Context
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import com.chat.app.R
import com.chat.app.casa.CasaText

/** The "suenan en silencio" part of the device's settings. [pick] opens the phone's contacts. */
class LoudSettings(ctx: Context, private val pick: () -> Unit) : LinearLayout(ctx) {
    private val people = FamilyPeople.people(ctx).toMutableList()
    private val dp = resources.displayMetrics.density
    private val list = LinearLayout(ctx).apply { orientation = VERTICAL }
    private val urgent: Switch
    private val reminders: Switch
    private val family: Switch
    private val groups: EditText

    init {
        orientation = VERTICAL
        setPadding(0, (20 * dp).toInt(), 0, 0)
        label(CasaText.t("devices.loud_title"))
        urgent = choice(CasaText.t("devices.loud_urgent"), LoudAlert.URGENT)
        reminders = choice(CasaText.t("devices.loud_reminders"), LoudAlert.REMINDERS)
        family = choice(CasaText.t("devices.loud_family"), LoudAlert.FAMILY)
        val who = LinearLayout(ctx).apply { orientation = VERTICAL }
        who.addView(list)
        who.addView(Button(ctx).apply { text = CasaText.t("devices.loud_pick"); setOnClickListener { pick() } })
        who.addView(Button(ctx).apply { text = CasaText.t("devices.loud_type"); setOnClickListener { typeNumber() } })
        groups = EditText(ctx).apply { hint = CasaText.t("devices.loud_groups"); setText(FamilyPeople.groups(ctx)) }
        who.addView(groups)
        addView(who)
        label(ctx.getString(R.string.first_rule, SoundLater.WAIT_MS / 1000))
        label(ctx.getString(R.string.night_rule, NightQuiet.FROM, NightQuiet.UNTIL))
        who.visibility = if (family.isChecked) View.VISIBLE else View.GONE
        family.setOnCheckedChangeListener { _, on -> who.visibility = if (on) View.VISIBLE else View.GONE }
        draw()
    }

    val wantsFamily get() = family.isChecked

    fun save() {
        LoudAlert.save(context, urgent.isChecked, reminders.isChecked, family.isChecked)
        FamilyPeople.save(context, people, groups.text.toString())
    }

    fun add(p: FamilyPeople.Person) {
        if (p.phone.count { it.isDigit() } < 6) {
            Toast.makeText(context, CasaText.t("devices.loud_bad_number"), Toast.LENGTH_SHORT).show()
            return
        }
        people.removeAll { FamilyPeople.samePhone(it.phone, p.phone) }
        people += p
        draw()
    }

    private fun draw() {
        list.removeAllViews()
        for (p in people) list.addView(LinearLayout(context).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(TextView(context).apply {
                text = if (p.phone.isBlank()) "${p.name}\n" + CasaText.t("devices.loud_no_number") else "${p.name}\n${p.phone}"
            }, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
            addView(Button(context).apply {
                text = CasaText.t("devices.loud_remove")
                contentDescription = "$text: ${p.name}"
                setOnClickListener { people.remove(p); draw() }
            })
        })
    }

    private fun typeNumber() {
        val name = EditText(context).apply { hint = CasaText.t("devices.loud_name") }
        val phone = EditText(context).apply { hint = CasaText.t("devices.loud_number"); inputType = InputType.TYPE_CLASS_PHONE }
        val box = LinearLayout(context).apply {
            orientation = VERTICAL
            setPadding((20 * dp).toInt(), 0, (20 * dp).toInt(), 0)
            addView(name); addView(phone)
        }
        android.app.AlertDialog.Builder(context).setTitle(CasaText.t("devices.loud_type")).setView(box)
            .setNegativeButton(CasaText.t("devices.loud_cancel"), null)
            .setPositiveButton(CasaText.t("devices.loud_add")) { _, _ ->
                val n = phone.text.toString().trim()
                add(FamilyPeople.Person(name.text.toString().trim().ifEmpty { n }, n))
            }.show()
    }

    private fun label(s: String) = addView(TextView(context).apply { text = s })

    private fun choice(s: String, what: String) = Switch(context).apply {
        text = s
        isChecked = LoudAlert.on(context, what)
        this@LoudSettings.addView(this)
    }
}
