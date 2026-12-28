package org.cointos.hub

internal enum class HoldPhase { Idle, Recording, Locked, Cancelling }

// Telegram-style hold: dragging up past lockPx locks hands-free (the finger may leave
// the screen), dragging down past cancelPx enters the cancel zone. Release inside the
// cancel zone discards; release anywhere else finishes and sends.
internal fun holdPhase(phase: HoldPhase, dyUp: Float, lockPx: Float, cancelPx: Float): HoldPhase = when {
    phase == HoldPhase.Idle -> HoldPhase.Idle
    dyUp <= -cancelPx -> HoldPhase.Cancelling
    phase == HoldPhase.Locked -> HoldPhase.Locked
    dyUp >= lockPx -> HoldPhase.Locked
    else -> HoldPhase.Recording
}

// A quick tap keeps the old tap-to-toggle behaviour; holding past the threshold arms
// release-to-send so an accidental brush never fires an empty message.
internal fun holdArmed(elapsedMillis: Long) = elapsedMillis >= 250L
