package de.korte_daniel.tripatlas

import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * Asking for a Play Store rating, with the way out "Something bothers me". The activity tells it three things: [start]
 * when the app comes to the front, [succeeded] once the app was really used, [offer] at a quiet moment (the server's
 * page has just loaded at the start of a later visit).
 *
 * Deliberately NOT Google's built-in star card: an app must not ask anything before it and must not tie it to a button
 * (developer.android.com/guide/playcore/in-app-review). So the button leads to the store page. It only asks when the app
 * was installed from the Play Store -- a build of your own stays quiet.
 *
 * Feedback goes by email from the user's own mail app to [BuildConfig.FEEDBACK_EMAIL] (set in `local.properties`, not in
 * the repository). Without an address the button opens the issue page on GitHub instead.
 */
class ReviewPrompt private constructor(ctx: Context, private val clock: () -> Long = System::currentTimeMillis) {
    enum class View { CLOSED, ASK, FEEDBACK }

    private val ctx = ctx.applicationContext
    private val prefs = this.ctx.getSharedPreferences("review", Context.MODE_PRIVATE)
    private val active = fromPlayStore(this.ctx)
    private val pkg = this.ctx.packageName.removeSuffix(".debug")
    val email: String = BuildConfig.FEEDBACK_EMAIL

    var view by mutableStateOf(View.CLOSED); private set
    /** No mail app on the phone: the message is on the clipboard, the dialog names the address. */
    var noMailApp by mutableStateOf(false); private set

    private fun read() = ReviewState(
        firstDay = prefs.getLong("first_day", 0), starts = prefs.getInt("starts", 0), lastStart = prefs.getLong("last_start", 0),
        succeeded = prefs.getBoolean("succeeded", false), asked = prefs.getInt("asked", 0), askedAt = prefs.getLong("asked_at", 0),
        done = prefs.getBoolean("done", false))

    private fun write(s: ReviewState) = prefs.edit().putLong("first_day", s.firstDay).putInt("starts", s.starts)
        .putLong("last_start", s.lastStart).putBoolean("succeeded", s.succeeded).putInt("asked", s.asked)
        .putLong("asked_at", s.askedAt).putBoolean("done", s.done).apply()

    /** The app comes to the front (onStart). */
    fun start() {
        if (!active) return
        val installed = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).firstInstallTime }.getOrDefault(0L)
        write(ReviewRule.start(read(), clock(), installed))
    }

    /** The app was really used. Shows nothing -- [offer] does, at a quiet moment. */
    fun succeeded() {
        if (!active) return
        val old = read(); val new = ReviewRule.succeeded(old)
        if (new != old) write(new)
    }

    /** Would [offer] show the prompt right now? Changes nothing. */
    fun due(): Boolean = active && view == View.CLOSED && ReviewRule.mayAsk(read(), clock())

    /** A quiet moment: show the prompt if the rule allows it. */
    fun offer(): Boolean {
        if (!active || view != View.CLOSED) return false
        val s = read(); val now = clock()
        if (!ReviewRule.mayAsk(s, now)) return false
        write(ReviewRule.asked(s, now))
        noMailApp = false
        view = View.ASK
        return true
    }

    fun later() { view = View.CLOSED }
    fun back() { view = View.ASK }

    /** "Something bothers me": the form, or -- in a build without a feedback address -- the issue page on GitHub. */
    fun somethingBothersMe() {
        if (email.isNotBlank()) { noMailApp = false; view = View.FEEDBACK; return }
        write(ReviewRule.done(read()))
        view = View.CLOSED
        runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(ISSUES_URL)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    /** "Rate on the Play Store": the app's store page, in the Play Store app or else in the browser. */
    fun rate() {
        write(ReviewRule.done(read()))
        view = View.CLOSED
        val store = Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=$pkg")).setPackage(PLAY_STORE)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try { ctx.startActivity(store) } catch (e: ActivityNotFoundException) {
            runCatching {
                ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=$pkg"))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
        }
    }

    /**
     * "Open email": the user's mail app with their message. The app itself sends nothing -- the user sees the whole text
     * and sends it. Only the app version, Android version and device model are added.
     */
    fun openMail(reason: String?, text: String) {
        val subject = ctx.getString(R.string.review_mail_subject) + (if (reason.isNullOrBlank()) "" else ": $reason")
        val body = ReviewRule.mailText(text, "TripAtlas", BuildConfig.VERSION_NAME, Build.VERSION.RELEASE ?: "",
            "${Build.MANUFACTURER} ${Build.MODEL}")
        val mail = Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:" + email + "?subject=" + Uri.encode(subject) + "&body=" + Uri.encode(body)))
            .putExtra(Intent.EXTRA_SUBJECT, subject).putExtra(Intent.EXTRA_TEXT, body).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            ctx.startActivity(mail)
            write(ReviewRule.done(read()))
            view = View.CLOSED
        } catch (e: ActivityNotFoundException) {
            (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager)?.setPrimaryClip(ClipData.newPlainText(subject, body))
            noMailApp = true
        }
    }

    companion object {
        private const val PLAY_STORE = "com.android.vending"

        @Volatile private var one: ReviewPrompt? = null

        /** One per process, so an open prompt survives a rotation or the switch to dark mode. */
        fun get(ctx: Context): ReviewPrompt = one ?: synchronized(this) { one ?: ReviewPrompt(ctx).also { one = it } }
        const val ISSUES_URL = "https://github.com/supremedk1985/TripAtlas/issues"

        /** Only who has the app from the Play Store can rate it there. */
        fun fromPlayStore(ctx: Context): Boolean = runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) ctx.packageManager.getInstallSourceInfo(ctx.packageName).installingPackageName
            else @Suppress("DEPRECATION") ctx.packageManager.getInstallerPackageName(ctx.packageName)
        }.getOrNull() == PLAY_STORE
    }
}
