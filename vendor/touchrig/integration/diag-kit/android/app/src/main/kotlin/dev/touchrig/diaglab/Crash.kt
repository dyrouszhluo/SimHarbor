package dev.touchrig.diaglab

/** Kept in its own file so the collected fault has an unambiguous file and line. */
fun crashNow(value: String?) {
    println(value!!.length) // the throw
}
