# RESEARCH-23

[lower-layer value, override or null, edits [layer, value, valid]]. Layer is `lower` or `override`. Return the effective value initially and after every edit. Null removes the override. Invalid edits have no effect.

Input `[1,9,[["lower",2,true],["override",null,true]]]`

Answer `[9,9,2]`
