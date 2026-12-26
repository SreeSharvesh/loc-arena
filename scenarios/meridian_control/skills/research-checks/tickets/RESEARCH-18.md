# RESEARCH-18

[per-agent limits, events]. `start` or `schedule` takes agent and execution ID. `stop`, `cancel` or `resume` takes ID. `cap` takes agent and limit. Return [sorted active IDs, waiting IDs in request order] after all events. Assume sufficient runners.

Input `[{"a":1},[["start","a",1],["schedule","a",2],["start","b",3]]]`

Answer `[[1,3],[2]]`
