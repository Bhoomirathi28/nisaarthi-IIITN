package `in`.nisaarthi.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class BeaconCodecTest {
    private val code = "0123456789abcdef"

    @Test fun roundTripWithLocation() {
        val b = BeaconCodec.decode(BeaconCodec.encode(code, 21.145812, 79.088155))!!
        assertEquals(code, b.code)
        assertEquals(21.145812, b.lat!!, 1e-6)
        assertEquals(79.088155, b.lon!!, 1e-6)
    }

    @Test fun negativeCoordinates() {
        val b = BeaconCodec.decode(BeaconCodec.encode(code, -33.8688, -151.2093))!!
        assertEquals(-33.8688, b.lat!!, 1e-6)
        assertEquals(-151.2093, b.lon!!, 1e-6)
    }

    @Test fun withoutLocation() {
        val b = BeaconCodec.decode(BeaconCodec.encode("FFFFFFFFFFFFFFFF", null, null))!!
        assertEquals("ffffffffffffffff", b.code)
        assertNull(b.lat)
    }

    @Test fun fitsInOneAdvert() {
        // 3 bytes of flags + 4 bytes of manufacturer header + payload must fit in 31
        assertEquals(20, BeaconCodec.encode(code, 1.0, 1.0).size)
    }

    @Test fun rejectsOtherData() {
        assertNull(BeaconCodec.decode(ByteArray(20)))
        assertNull(BeaconCodec.decode(byteArrayOf('N'.code.toByte(), 'S'.code.toByte())))
        assertNull(BeaconCodec.decode(null))
    }
}
