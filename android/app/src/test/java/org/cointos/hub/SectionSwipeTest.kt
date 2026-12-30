package org.cointos.hub

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SectionSwipeTest {
    private fun swipe(dx: Float, vertical: Float = 0f, speed: Float = dx * 2,
                      current: Section = Section.Chat,
                      width: Int = 1200) =
        swipeTarget(Section.entries, current,
            width, dx, vertical, speed)

    @Test fun oneVisibleNeighbourPerFling() {
        assertEquals(Section.Transcript, swipe(-1050f))
        assertNull(swipe(900f))
        assertEquals(Section.Calendar, swipe(-500f, current = Section.Overview))
        assertEquals(Section.Overview, swipe(500f, current = Section.Calendar))
        assertEquals(Section.Chat, swipe(900f, current = Section.Transcript))
    }

    @Test fun neverWrapAtEitherEdge() {
        assertNull(swipe(-600f, current = Section.Calendar))
        assertNull(swipe(600f, current = Section.Chat))
        assertEquals(Section.Calendar, swipe(-600f, current = Section.Overview))
    }

    @Test fun deliberateDragOrShortFlickButNotAReversal() {
        assertEquals(Section.Transcript, swipe(-300f, speed = 0f))
        assertNull(swipe(-299f, speed = -499f))
        assertEquals(Section.Transcript, swipe(-96f, speed = -500f))
        assertNull(swipe(-95f, speed = -3000f))
        assertNull(swipe(700f, speed = -500f))
        assertEquals(Section.Chat, swipe(300f, speed = -499f, current = Section.Transcript))
        assertNull(swipe(-120f, speed = 900f))
    }

    @Test fun scaledFlickRespectsLeftEdge() {
        assertEquals(Section.Transcript, swipe(-80f, speed = -500f, width = 1000))
        assertNull(swipe(80f, speed = 500f, width = 1000))
        assertNull(swipe(600f, width = 0))
        assertNull(swipe(600f, width = -1))
    }

    @Test fun requireTwoToOneAgainstTotalVerticalTravel() {
        assertNull(swipe(600f, 301f, speed = 2000f, current = Section.Calendar))
        assertEquals(Section.Overview, swipe(600f, 300f, speed = 0f, current = Section.Calendar))
        assertNull(swipe(-100f, 51f, speed = -900f))
        assertEquals(Section.Transcript, swipe(-100f, 50f, speed = -900f))
    }
}
