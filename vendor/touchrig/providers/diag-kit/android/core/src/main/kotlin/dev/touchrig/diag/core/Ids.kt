package dev.touchrig.diag.core

import java.security.MessageDigest
import java.util.UUID

object Ids {
    fun random(): String = UUID.randomUUID().toString().replace("-", "")

    /** Stable 32 character lowercase hex id for the same seed. */
    fun from(seed: String): String = MessageDigest.getInstance("MD5")
        .digest(seed.toByteArray()).joinToString("") { "%02x".format(it.toInt() and 0xff) }

    fun isValid(id: String) = id.length == 32 && id.all { it in '0'..'9' || it in 'a'..'f' }
}
