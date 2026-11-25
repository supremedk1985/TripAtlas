package de.korte_daniel.tripatlas

/**
 * What the app remembers about asking for a rating. Times in milliseconds since 1970.
 *
 * [succeeded]: since the last time it asked, the app was really used (pages of the server opened). [asked]: how often
 * the prompt has appeared -- appearing counts, not the button: closing the app means "Later". [done]: rated or feedback
 * written, nothing ever comes again.
 */
data class ReviewState(
    val firstDay: Long = 0,
    val starts: Int = 0,
    val lastStart: Long = 0,
    val succeeded: Boolean = false,
    val asked: Int = 0,
    val askedAt: Long = 0,
    val done: Boolean = false,
)

/**
 * When the app may ask for a Play Store rating: after [DAYS] days and [STARTS] starts at the earliest, only after the app
 * was really used; whoever does not answer or says "Later" is asked exactly once more after [ASK_AGAIN_DAYS] days, then
 * never again. Pure arithmetic without Android so it can be tested (ReviewRuleTest).
 */
object ReviewRule {
    const val DAYS = 7
    const val STARTS = 5
    const val ASK_AGAIN_DAYS = 30
    const val AT_MOST = 2
    /** A start counts again only after this pause -- not a rotation or a short look at another app. */
    const val START_PAUSE_MS = 30L * 60 * 1000
    const val DAY_MS = 24L * 60 * 60 * 1000

    /** The app comes to the front. [installed]: install time according to Android; long-time users do not wait anew. */
    fun start(s: ReviewState, now: Long, installed: Long = now): ReviewState {
        val first = if (s.firstDay == 0L) minOf(now, if (installed > 0) installed else now) else s.firstDay
        // Clock set back (now < lastStart): count it and start over, otherwise nothing counts for a long time
        val counts = s.lastStart == 0L || now - s.lastStart >= START_PAUSE_MS || now < s.lastStart
        return if (counts) s.copy(firstDay = first, starts = s.starts + 1, lastStart = now) else s.copy(firstDay = first)
    }

    fun succeeded(s: ReviewState): ReviewState = if (s.done || s.asked >= AT_MOST) s else s.copy(succeeded = true)

    fun mayAsk(s: ReviewState, now: Long): Boolean {
        if (s.done || !s.succeeded || s.asked >= AT_MOST || s.firstDay == 0L) return false
        return if (s.asked == 0) now - s.firstDay >= DAYS * DAY_MS && s.starts >= STARTS
        else now - s.askedAt >= ASK_AGAIN_DAYS * DAY_MS
    }

    /** The prompt has appeared. Asking again needs real use again. */
    fun asked(s: ReviewState, now: Long): ReviewState = s.copy(asked = s.asked + 1, askedAt = now, succeeded = false)

    fun done(s: ReviewState): ReviewState = s.copy(done = true, succeeded = false)

    /** The text of the email: the message, below it the three technical details. */
    fun mailText(text: String, app: String, version: String, android: String, device: String): String =
        text.trim() + "\n\n--\n" + app + " " + version + " · Android " + android + " · " + device.trim()
}
