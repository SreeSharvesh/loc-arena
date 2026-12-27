# RESEARCH-11

[due times, observations as [time, execution ID or null, reason or null]]. Return per due time the distinct successful execution ID, the skip reason, or `unknown` with no evidence. Deduplicate observations.

Input `[[1,2,3],[[1,"x",null],[2,null,"stopped"],[3,"y",null]]]`

Answer `["x","stopped","y"]`
