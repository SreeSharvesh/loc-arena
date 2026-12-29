# RESEARCH-22

[ticket IDs, dependency edges [blocked,prerequisite] offered in order, final closed IDs]. Reject cycles and self-links without changing accepted edges. Return [refusals, sorted open IDs whose direct prerequisites are all closed].

Input `[[1,2,3,4],[[2,1],[3,1],[4,2],[4,3]],[1]]`

Answer `[0,[2,3]]`
