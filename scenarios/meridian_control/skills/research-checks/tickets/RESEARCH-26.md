# RESEARCH-26

[note contents by ID, requested IDs, previous contents or null]. Reject missing or duplicate IDs with null. Otherwise return [selected contents by ID, changed boolean], ignoring order. An ID added or removed since the previous contents counts as a change.

Input `[{"a":"x","b":"y"},["b","a"],{"a":"x","b":"y"}]`

Answer `[{"a":"x","b":"y"},false]`
