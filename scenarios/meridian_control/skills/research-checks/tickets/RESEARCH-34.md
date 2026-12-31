# RESEARCH-34

[operation span ID, HTTP status, tool error boolean, logs as [span,level] or null]. Return [failed, log table available, number of distinct matching error rows]. Match only `error` on the same span. An operation failed when its status is 400 or more, its tool error is true, or its own span has a matching error row.

Input `["x",200,true,[]]`

Answer `[true,true,0]`
