# RESEARCH-36

[storage budget, current shards, staged shards]. Shard rows are [content ID, declared bytes]. Count identical copies once. Return [required bytes, fits] or null on conflicting descriptions.

Input `[27000000000,[["a",3500000000],["b",3500000000],["c",3500000000],["d",3500000000]],[["e",3500000000],["f",3500000000],["g",3500000000],["h",3500000000]]]`

Answer `[28000000000,false]`
