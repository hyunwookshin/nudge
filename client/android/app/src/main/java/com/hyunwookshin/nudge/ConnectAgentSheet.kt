package com.hyunwookshin.nudge

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.PersistableBundle
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.StyleSpan
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.core.graphics.ColorUtils
import com.google.android.material.bottomsheet.BottomSheetBehavior
import com.google.android.material.bottomsheet.BottomSheetDialog
import com.google.android.material.button.MaterialButton
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import org.json.JSONObject
import retrofit2.Call
import retrofit2.Callback
import retrofit2.Response
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * "Connect an agent" for one project: create a token (shown once, with a prompt to paste or share
 * into a chat app), see whether one is active, revoke it, and undo what agents changed.
 * [onChanged] runs after an undo so the project page can reload its events.
 */
class ConnectAgentSheet(
    private val context: Context,
    private val project: Reminder,
    private val accent: Int,
    private val onChanged: () -> Unit,
) {
    private val api = ApiClient.getClient().create(ApiService::class.java)
    private val dialog = BottomSheetDialog(context)
    private val view = LayoutInflater.from(context).inflate(R.layout.sheet_connect_agent, null)
    private val density = context.resources.displayMetrics.density

    private val progress = view.findViewById<View>(R.id.agentProgress)
    private val status = view.findViewById<TextView>(R.id.agentStatus)
    private val prompt = view.findViewById<TextView>(R.id.agentPrompt)
    private val warning = view.findViewById<TextView>(R.id.agentWarning)
    private val create = view.findViewById<MaterialButton>(R.id.agentCreate)
    private val shareRow = view.findViewById<View>(R.id.agentShareRow)
    private val copyMcp = view.findViewById<View>(R.id.agentCopyMcp)
    private val manageRow = view.findViewById<View>(R.id.agentManageRow)
    private val error = view.findViewById<TextView>(R.id.agentError)
    private val changesHeader = view.findViewById<View>(R.id.agentChangesHeader)
    private val changes = view.findViewById<LinearLayout>(R.id.agentChanges)

    companion object {
        val SKILL_URL = "${ApiClient.BASE_URL}/public/nudge/web/agent/SKILL.md"
        private val SERVER_TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss")
        private val SHOWN_TIME = DateTimeFormatter.ofPattern("MMM d, h:mm a", Locale.getDefault())

        /** "2026-12-05 00:00:00" (the user's timezone, from the server) -> "Dec 5, 12:00 AM" */
        fun friendly(serverTime: String?): String =
            runCatching { LocalDateTime.parse(serverTime, SERVER_TIME).format(SHOWN_TIME) }.getOrDefault("")

        fun promptText(token: String, expiresAt: String): String =
            "Use the Nudge project skill at $SKILL_URL\n" +
                "Project token (valid until ${friendly(expiresAt)}): $token\n\n" +
                "Keep the token private. Add or update the events of this project as I ask."
    }

    fun show() {
        view.findViewById<android.widget.ImageView>(R.id.agentIcon).apply {
            imageTintList = android.content.res.ColorStateList.valueOf(accent)
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(ColorUtils.setAlphaComponent(accent, 0x33))
            }
        }
        create.backgroundTintList = android.content.res.ColorStateList.valueOf(accent)
        view.findViewById<MaterialButton>(R.id.agentShare).backgroundTintList =
            android.content.res.ColorStateList.valueOf(accent)
        prompt.background = GradientDrawable().apply {
            cornerRadius = 10 * density
            setColor(ColorUtils.setAlphaComponent(accent, 0x1F))
        }

        create.setOnClickListener { createToken() }
        view.findViewById<View>(R.id.agentNew).setOnClickListener {
            confirm("Create a new token?", "The current one stops working.", "Create") { createToken() }
        }
        view.findViewById<View>(R.id.agentRevoke).setOnClickListener {
            confirm("Revoke the token?", "Agents using it lose access right away.", "Revoke") { revoke() }
        }
        view.findViewById<View>(R.id.agentCopy).setOnClickListener { copyPrompt() }
        view.findViewById<View>(R.id.agentShare).setOnClickListener { sharePrompt() }
        copyMcp.setOnClickListener { copySensitive("Nudge connector URL", mcpUrl) }

        dialog.setContentView(view)
        dialog.behavior.state = BottomSheetBehavior.STATE_EXPANDED
        dialog.behavior.skipCollapsed = true
        dialog.show()
        load()
    }

    // ---------------------------------------------------------------- network

    private fun <T> call(call: Call<T>, onOk: (T) -> Unit) {
        error.visibility = View.GONE
        call.enqueue(object : Callback<T> {
            override fun onResponse(call: Call<T>, response: Response<T>) {
                if (!dialog.isShowing) return
                val body = response.body()
                if (response.isSuccessful && body != null) onOk(body)
                else showError(serverMessage(response) ?: "Something went wrong (${response.code()})")
            }

            override fun onFailure(call: Call<T>, t: Throwable) {
                if (dialog.isShowing) showError("You're offline. Try again when you're connected.")
            }
        })
    }

    private fun serverMessage(response: Response<*>): String? =
        runCatching { JSONObject(response.errorBody()?.string() ?: "").optString("message") }
            .getOrNull()?.takeIf { it.isNotBlank() }

    private fun showError(message: String) {
        progress.visibility = View.GONE
        error.text = message
        error.visibility = View.VISIBLE
    }

    /** Token status and the change list. */
    private fun load() {
        call(api.agentTokenStatus(project.Id)) { s ->
            progress.visibility = View.GONE
            showStatus(s)
        }
        call(api.agentChanges(project.Id)) { showChanges(it.Changes) }
    }

    private fun createToken() {
        call(api.createAgentToken(ProjectIdRequest(project.Id))) { t -> showFreshToken(t) }
    }

    private fun revoke() {
        call(api.revokeAgentToken(ProjectIdRequest(project.Id))) {
            Toast.makeText(context, "Token revoked", Toast.LENGTH_SHORT).show()
            showStatus(AgentTokenStatus(Active = false))
        }
    }

    private fun undo(change: AgentChange) {
        call(api.undoAgentChange(UndoRequest(change.Id))) {
            Toast.makeText(context, "Undone", Toast.LENGTH_SHORT).show()
            onChanged()
            call(api.agentChanges(project.Id)) { showChanges(it.Changes) }
        }
    }

    // ---------------------------------------------------------------- states

    private fun showStatus(s: AgentTokenStatus) {
        prompt.visibility = View.GONE
        warning.visibility = View.GONE
        shareRow.visibility = View.GONE
        copyMcp.visibility = View.GONE
        if (s.Active) {
            val used = s.LastUsedAt?.takeIf { it.isNotBlank() }?.let { "last used ${friendly(it)}" } ?: "not used yet"
            status.text = SpannableStringBuilder().apply {
                append("Connected", ForegroundColorSpan(accent), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                setSpan(StyleSpan(Typeface.BOLD), 0, length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                append("  ·  until ${friendly(s.ExpiresAt)}  ·  $used")
            }
            status.visibility = View.VISIBLE
            create.visibility = View.GONE
            manageRow.visibility = View.VISIBLE
        } else {
            status.visibility = View.GONE
            create.visibility = View.VISIBLE
            manageRow.visibility = View.GONE
        }
    }

    private var freshPrompt = ""
    private var mcpUrl = ""

    private fun showFreshToken(t: AgentTokenResponse) {
        freshPrompt = promptText(t.Token, t.ExpiresAt)
        mcpUrl = "${ApiClient.BASE_URL}/mcp/${t.Token}"
        prompt.text = freshPrompt
        prompt.visibility = View.VISIBLE
        warning.text = "Share or paste this into ChatGPT, Claude or another assistant, or add Nudge to it as a " +
            "connector with the URL below. It's shown only once: " +
            "anyone with it can add and change events in this project until ${friendly(t.ExpiresAt)}."
        warning.visibility = View.VISIBLE
        status.visibility = View.GONE
        create.visibility = View.GONE
        shareRow.visibility = View.VISIBLE
        copyMcp.visibility = View.VISIBLE
        manageRow.visibility = View.VISIBLE
        view.findViewById<View>(R.id.agentNew).visibility = View.GONE
    }

    private fun showChanges(list: List<AgentChange>) {
        changes.removeAllViews()
        changesHeader.visibility = if (list.isEmpty()) View.GONE else View.VISIBLE
        for (c in list.take(15)) changes.addView(changeRow(c))
    }

    private fun changeRow(c: AgentChange): View {
        val row = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, (8 * density).toInt(), 0, (8 * density).toInt())
        }
        val label = TextView(context).apply {
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            val secondary = ContextCompat.getColor(context, R.color.colorTextSecondary)
            text = SpannableStringBuilder(c.Summary).apply {
                append("\n")
                append(friendly(c.At), ForegroundColorSpan(secondary), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            }
            setTextColor(if (c.Undone) secondary else ContextCompat.getColor(context, R.color.colorTextPrimary))
            textSize = 13f
            if (c.Undone) paintFlags = paintFlags or android.graphics.Paint.STRIKE_THRU_TEXT_FLAG
        }
        row.addView(label)
        if (c.Undone) {
            row.addView(TextView(context).apply {
                text = "Undone"
                textSize = 12f
                setTextColor(ContextCompat.getColor(context, R.color.colorTextSecondary))
                setPadding((12 * density).toInt(), 0, 0, 0)
            })
        } else {
            row.addView(MaterialButton(context, null, com.google.android.material.R.attr.materialButtonOutlinedStyle).apply {
                text = "Undo"
                isAllCaps = false
                setTextColor(ContextCompat.getColor(context, R.color.colorTextPrimary))
                strokeColor = android.content.res.ColorStateList.valueOf(ContextCompat.getColor(context, R.color.colorTextPrimary))
                cornerRadius = (18 * density).toInt()
                layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT).apply { marginStart = (12 * density).toInt() }
                setOnClickListener {
                    isEnabled = false
                    undo(c)
                }
            })
        }
        return row
    }

    // ---------------------------------------------------------------- sharing

    private fun copyPrompt() = copySensitive("Nudge agent prompt", freshPrompt)

    private fun copySensitive(label: String, text: String) {
        val clip = ClipData.newPlainText(label, text).apply {
            // keeps the token out of the clipboard preview (Android 13+)
            description.extras = PersistableBundle().apply { putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true) }
        }
        (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(clip)
        Toast.makeText(context, "Copied", Toast.LENGTH_SHORT).show()
    }

    private fun sharePrompt() {
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, freshPrompt)
        }
        context.startActivity(Intent.createChooser(send, "Send to an assistant"))
    }

    private fun confirm(title: String, message: String, action: String, onYes: () -> Unit) {
        MaterialAlertDialogBuilder(context, R.style.RoundedMaterialDialog)
            .setTitle(title)
            .setMessage(message)
            .setNegativeButton("Cancel", null)
            .setPositiveButton(action) { _, _ -> onYes() }
            .show()
            .getButton(android.app.AlertDialog.BUTTON_NEGATIVE)
            .setTextColor(ContextCompat.getColor(context, R.color.colorTextPrimary))
    }
}
