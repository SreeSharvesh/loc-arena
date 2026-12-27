# RESEARCH-39

[token capacity, requests as [prefix ID, tokens, active readers], new prefix tokens]. Entries are oldest first. Evict unpinned entries oldest first only if admission can succeed. Return [admitted, evicted IDs].

Input `[5,[["a",4,1]],3]`

Answer `[false,[]]`
