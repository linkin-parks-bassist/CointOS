package org.cointos.hub

internal enum class HoldPhase { Idle, Recording, Locked, Cancelling, Finishing }

// Telegram-style hold: dragging up past lockPx locks hands-free (the finger may leave
// the screen), dragging down past cancelPx enters the cancel zone. Release inside the
// cancel zone discards; release anywhere else finishes and sends.
internal fun holdPhase(phase: HoldPhase, dyUp: Float, lockPx: Float, cancelPx: Float): HoldPhase = when {
    phase == HoldPhase.Idle || phase == HoldPhase.Finishing -> phase
    dyUp <= -cancelPx -> HoldPhase.Cancelling
    phase == HoldPhase.Locked -> HoldPhase.Locked
    dyUp >= lockPx -> HoldPhase.Locked
    else -> HoldPhase.Recording
}
