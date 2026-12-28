package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class VoiceHoldTest {
    private val lock = 180f
    private val cancel = 140f

    @Test fun neutralHoldRecordsAndSendsOnRelease() {
        assertEquals(HoldPhase.Recording, holdPhase(HoldPhase.Recording, 0f, lock, cancel))
        assertEquals(HoldPhase.Recording, holdPhase(HoldPhase.Recording, 40f, lock, cancel))
    }

    @Test fun draggingUpLocksHandsFree() {
        // dyUp is positive when the finger moves up the screen.
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Recording, lock, lock, cancel))
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Recording, 400f, lock, cancel))
        // Once locked, drifting back toward centre keeps the lock.
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Locked, -30f, lock, cancel))
    }

    @Test fun draggingDownEntersTheCancelZoneAndBackOutReturns() {
        assertEquals(HoldPhase.Cancelling, holdPhase(HoldPhase.Recording, -cancel, lock, cancel))
        assertEquals(HoldPhase.Cancelling, holdPhase(HoldPhase.Locked, -(cancel + 1f), lock, cancel))
        assertEquals(HoldPhase.Recording, holdPhase(HoldPhase.Cancelling, 0f, lock, cancel))
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Cancelling, lock, lock, cancel))
    }

    @Test fun idleIgnoresEverythingUntilRecordingStarts() {
        assertEquals(HoldPhase.Idle, holdPhase(HoldPhase.Idle, -500f, lock, cancel))
        assertEquals(HoldPhase.Idle, holdPhase(HoldPhase.Idle, 500f, lock, cancel))
    }

    @Test fun onlyAHoldPastTheThresholdArmsAutoSend() {
        assertFalse(holdArmed(0L))
        assertFalse(holdArmed(249L))
        assertTrue(holdArmed(250L))
        assertTrue(holdArmed(9000L))
    }
}
