# RESEARCH-20

[initial edition IDs, proposed [old,new,authorized,valid] transitions]. Reject reused IDs, retired or missing predecessors and unauthorized or invalid transitions. Return [accepted count, mapping from each known ID to its latest successor including itself].

Input `[["a"],[["a","b",true,true],["a","c",true,true],["b","d",true,true]]]`

Answer `[2,{"a":"d","b":"d","d":"d"}]`
