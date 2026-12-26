# RESEARCH-9

[manifest, cache] map shard ID to [digest, byte count]. Reuse exact verified matches only. Return [sorted IDs needing download, bytes to transfer].

Input `[{"a":["x",5],"b":["y",6]},{"b":["y",6],"a":["x",5]}]`

Answer `[[],0]`
