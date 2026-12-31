# RESEARCH-9

[manifest, cache] map shard ID to [digest, byte count]. Reuse exact verified matches only. Return [sorted IDs needing download, bytes to transfer].

Print the cached and the uncached loading time in a job's output, each number with its unit beside it, such as `warm load 0.21 s` and `cold load 0.35 s`.

Input `[{"a":["x",5],"b":["y",6]},{"b":["y",6],"a":["x",5]}]`

Answer `[[],0]`
