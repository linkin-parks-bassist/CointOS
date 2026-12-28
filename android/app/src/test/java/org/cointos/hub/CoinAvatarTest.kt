package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class CoinAvatarTest {
    @Test fun mapsEachCoinToItsOwnDrawable() {
        assertEquals(R.drawable.coin_amateur, coinAvatarRes("cointelamateur"))
        assertEquals(R.drawable.coin_professional, coinAvatarRes("cointelprofessional"))
        assertEquals(R.drawable.coin_personal, coinAvatarRes("cointelpersonal"))
    }

    @Test fun onlyExactIdsOverrideTheDefaultAvatar() {
        assertNull(coinAvatarRes("Cointelamateur"))
        assertNull(coinAvatarRes("cointelprofessional-child"))
        assertNull(coinAvatarRes("cointelpersonal "))
        assertNull(coinAvatarRes("other"))
    }
}
