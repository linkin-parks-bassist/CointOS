package org.cointos.hub

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SectionSwipeTest {
    private fun swipe(dx: Float, vertical: Float = 0f, speed: Float = dx * 2,
                      current: Section = Section.Chat, rtl: Boolean = false,
                      temporary: Boolean = false, width: Int = 1200) =
        swipeTarget(if (temporary) Section.entries.take(2) else Section.entries, current,
            width, dx, vertical, speed, rtl)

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

    @Test fun deliberateDragOrShortFlickButNotAReversal() {
        assertEquals(Section.Calendar, swipe(-300f, speed = 0f))
        assertNull(swipe(-299f, speed = -499f))
        assertEquals(Section.Calendar, swipe(-96f, speed = -500f))
        assertNull(swipe(-95f, speed = -3000f))
        assertNull(swipe(700f, speed = -500f))
        assertEquals(Section.Overview, swipe(300f, speed = -499f))
        assertNull(swipe(-120f, speed = 900f))
    }

    @Test fun scaledFlickRespectsRtlAndTemporaryTabs() {
        assertEquals(Section.Overview, swipe(-80f, speed = -500f, rtl = true, temporary = true, width = 1000))
        assertNull(swipe(80f, speed = 500f, rtl = true, temporary = true, width = 1000))
        assertNull(swipe(600f, width = 0))
        assertNull(swipe(600f, width = -1))
    }

    @Test fun requireTwoToOneAgainstTotalVerticalTravel() {
        assertNull(swipe(600f, 301f, speed = 2000f))
        assertEquals(Section.Overview, swipe(600f, 300f, speed = 0f))
        assertNull(swipe(-100f, 51f, speed = -900f))
        assertEquals(Section.Calendar, swipe(-100f, 50f, speed = -900f))
    }
}
