# RESEARCH-15

Given rows of ratings per item, return [eligible unordered reviewer pairs, matching pairs, observed agreement (matching pairs divided by eligible pairs, pooled over items) or null]. Skip nulls and `abstain`.

Input `[["a","a","b"],["b",null,"abstain"]]`

Answer `[3,1,0.3333333333333333]`
