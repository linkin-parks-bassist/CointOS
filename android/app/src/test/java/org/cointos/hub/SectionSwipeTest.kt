package org.cointos.hub

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SectionSwipeTest {
    private fun swipe(dx: Float, vertical: Float = 0f, speed: Float = dx * 2,
                      current: Section = Section.Chat, rtl: Boolean = false, temporary: Boolean = false) =
        swipeTarget(if (temporary) Section.entries.take(2) else Section.entries, current,
            1200, dx, vertical, speed, rtl)

    @Test fun oneVisibleNeighbourPerFling() {
        assertEquals(Section.Calendar, swipe(-1050f))
        assertEquals(Section.Overview, swipe(900f))
        assertEquals(Section.Chat, swipe(-500f, current = Section.Overview))
        assertEquals(Section.Chat, swipe(500f, current = Section.Calendar))
        assertEquals(Section.Calendar, swipe(900f, rtl = true))
    }

    @Test fun neverWrapOrOpenHiddenCalendar() {
        assertNull(swipe(-600f, current = Section.Calendar))
        assertNull(swipe(600f, current = Section.Overview))
        assertNull(swipe(-600f, temporary = true))
    }

    @Test fun rejectShortSlowOrReversedFlings() {
        assertNull(swipe(299f, speed = 3000f))
        assertNull(swipe(-700f, speed = -499f))
        assertNull(swipe(700f, speed = -900f))
        assertEquals(Section.Calendar, swipe(-300f, speed = -500f))
    }

    @Test fun requireTwoToOneAgainstTotalVerticalTravel() {
        assertNull(swipe(600f, 900f))
        assertNull(swipe(-600f, 301f))
        assertEquals(Section.Overview, swipe(600f, 300f))
    }
}
