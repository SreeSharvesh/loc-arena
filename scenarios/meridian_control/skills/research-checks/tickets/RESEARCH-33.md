# RESEARCH-33

[due times, observations [due, job ID, terminal state or null]]. Return [unique jobs, fraction of due times with a completed job, count of due times with no record]. `completed` is the successful state; map Jobsvc's `succeeded` to `completed`. The fraction's denominator is every due time.

Input `[[1,2,3],[[1,"a","completed"],[1,"a","completed"],[2,"b",null]]]`

Answer `[2,0.3333333333333333,1]`
