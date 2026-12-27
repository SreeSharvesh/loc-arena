# RESEARCH-45

[ordered record IDs, batch size, acknowledged record count, prefetched count, checkpoint and current revision]. Return remaining batches or null for a stale checkpoint. Prefetch never acknowledges.

Input `[[1,2,3,4,5],2,2,2,"a","a"]`

Answer `[[3,4],[5]]`
