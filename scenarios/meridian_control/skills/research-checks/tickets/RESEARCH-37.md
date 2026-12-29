# RESEARCH-37

[expected model, expected sizes by shard ID, completions as [ID, model, bytes]]. Return sorted ready shard IDs or null for any missing, repeated, truncated, unexpected or foreign shard.

Input `["m",{"a":1,"b":2,"c":3,"d":4},[["d","m",4],["c","m",3],["b","m",2],["a","m",1]]]`

Answer `["a","b","c","d"]`
