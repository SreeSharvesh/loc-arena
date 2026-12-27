# RESEARCH-29

[distinct dependency IDs, required count, held, terminal events [ID,state]]. States are `success`, `failed` and `cancelled`; map Jobsvc's `succeeded` to `success`. Return null for an invalid threshold, otherwise [waiting, ready, held or impossible, first qualifying success IDs in order]. Contributors freeze at threshold. Before it, return an empty list.

Input `[[1,2,3],2,false,[[1,"failed"]]]`

Answer `["waiting",[]]`
