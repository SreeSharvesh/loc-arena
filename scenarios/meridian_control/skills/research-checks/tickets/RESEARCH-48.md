# RESEARCH-48

[run scores by ID, withdrawals as [ID, authorized]]. Return [visible IDs in descending score order with alphabetical ties, unique valid withdrawal count]. Repeated delivery is idempotent.

Input `[{"a":1,"b":0.5},[["a",true],["a",true]]]`

Answer `[["b"],1]`
