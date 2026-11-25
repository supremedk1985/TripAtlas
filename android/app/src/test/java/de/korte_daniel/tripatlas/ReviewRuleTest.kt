package de.korte_daniel.tripatlas

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ReviewRuleTest {
    private val day = ReviewRule.DAY_MS
    private val t0 = 1_800_000_000_000L

    /** Five starts on five days, then real use. */
    private fun settled(): ReviewState {
        var s = ReviewState()
        for (i in 0 until 5) s = ReviewRule.start(s, t0 + i * day)
        return ReviewRule.succeeded(s)
    }

    @Test fun `does not ask on the first day`() {
        val s = ReviewRule.succeeded(ReviewRule.start(ReviewState(), t0))
        assertFalse(ReviewRule.mayAsk(s, t0 + 1000))
    }

    @Test fun `five starts are not enough without seven days`() {
        val s = settled()
        assertEquals(5, s.starts)
        assertFalse(ReviewRule.mayAsk(s, t0 + 6 * day))
        assertTrue(ReviewRule.mayAsk(s, t0 + 7 * day))
    }

    @Test fun `seven days are not enough without five starts`() {
        var s = ReviewState()
        for (i in 0 until 4) s = ReviewRule.start(s, t0 + i * day)
        s = ReviewRule.succeeded(s)
        assertFalse(ReviewRule.mayAsk(s, t0 + 20 * day))
        s = ReviewRule.start(s, t0 + 20 * day)
        assertTrue(ReviewRule.mayAsk(s, t0 + 20 * day))
    }

    @Test fun `never asks without real use`() {
        var s = ReviewState()
        for (i in 0 until 9) s = ReviewRule.start(s, t0 + i * day)
        assertFalse(ReviewRule.mayAsk(s, t0 + 30 * day))
    }

    @Test fun `a start counts again only after thirty minutes`() {
        var s = ReviewRule.start(ReviewState(), t0)
        s = ReviewRule.start(s, t0 + 60_000)
        s = ReviewRule.start(s, t0 + 29 * 60_000)
        assertEquals(1, s.starts)
        s = ReviewRule.start(s, t0 + 31 * 60_000)
        assertEquals(2, s.starts)
    }

    @Test fun `long-time users do not wait seven days anew`() {
        var s = ReviewState()
        for (i in 0 until 5) s = ReviewRule.start(s, t0 + i * 2 * ReviewRule.START_PAUSE_MS, installed = t0 - 40 * day)
        s = ReviewRule.succeeded(s)
        assertTrue(ReviewRule.mayAsk(s, t0 + day))
    }

    @Test fun `thirty quiet days after asking, then once more, then never`() {
        var s = settled()
        val first = t0 + 8 * day
        assertTrue(ReviewRule.mayAsk(s, first))
        s = ReviewRule.asked(s, first)
        assertFalse("right after", ReviewRule.mayAsk(ReviewRule.succeeded(s), first + day))
        assertFalse("after 29 days", ReviewRule.mayAsk(ReviewRule.succeeded(s), first + 29 * day))
        assertFalse("after 30 days but without new use", ReviewRule.mayAsk(s, first + 30 * day))
        s = ReviewRule.succeeded(s)
        assertTrue(ReviewRule.mayAsk(s, first + 30 * day))
        s = ReviewRule.asked(s, first + 30 * day)
        s = ReviewRule.succeeded(s)
        assertFalse("never after the second time", ReviewRule.mayAsk(s, first + 400 * day))
        assertFalse("and nothing is noted any more", s.succeeded)
    }

    @Test fun `never again after rating or feedback`() {
        var s = ReviewRule.asked(settled(), t0 + 8 * day)
        s = ReviewRule.done(s)
        s = ReviewRule.succeeded(s)
        assertFalse(ReviewRule.mayAsk(s, t0 + 100 * day))
    }

    @Test fun `a clock set back does not stop the counting`() {
        var s = ReviewRule.start(ReviewState(), t0)
        s = ReviewRule.start(s, t0 - 3 * day)
        assertEquals(2, s.starts)
        s = ReviewRule.start(s, t0 - 3 * day + ReviewRule.START_PAUSE_MS)
        assertEquals(3, s.starts)
    }

    @Test fun `the email carries only message, version, Android and device`() {
        assertEquals("The map stays grey.\n\n--\nTripAtlas 1.0.1 · Android 16 · samsung SM-S942B",
            ReviewRule.mailText("  The map stays grey.\n", "TripAtlas", "1.0.1", "16", "samsung SM-S942B "))
    }
}
