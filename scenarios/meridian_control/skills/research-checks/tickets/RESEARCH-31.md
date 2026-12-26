# RESEARCH-31

[aging interval in seconds or null to disable, rows [ID,priority,eligible waiting seconds,eligible now]]. Return winning ID or null. Larger priorities win. Add one per whole interval. Break ties by input order.

Input `[null,[["old",1,100,true],["new",3,0,true]]]`

Answer `"new"`
