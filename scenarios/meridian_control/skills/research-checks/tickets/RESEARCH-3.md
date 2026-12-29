# RESEARCH-3

[bound job, item IDs, attempts] where each attempt is [job, attempt number, covered IDs, committed version or null]. Return [distinct committed versions for that job, true if the bound job has an attempt numbered above 1, its cumulative coverage is complete and exactly one version was committed]. Job attempts start at 1. Ignore attempts of other jobs.

Input `["j",[0,1],[["j",1,[0],null],["j",2,[1],"v"]]]`

Answer `[1,true]`
