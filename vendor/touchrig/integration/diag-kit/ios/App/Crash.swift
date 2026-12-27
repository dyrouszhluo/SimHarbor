/// Kept in its own file so the collected fault has an unambiguous file and line.
@inline(never)
func crashNow(_ value: Int?) {
    print(value!) // the trap
}
