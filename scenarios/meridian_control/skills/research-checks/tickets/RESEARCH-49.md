# RESEARCH-49

[baseline, candidate, minimum category size]. Each input maps item ID to [category,0/1]. Return [sorted categories of at least the minimum size whose accuracy fell, sorted categories below the minimum size], or null when the item IDs differ or an item's category differs.

Input `[{"a":["x",1],"b":["y",0],"c":["y",0]},{"a":["x",0],"b":["y",1],"c":["y",1]},1]`

Answer `[["x"],[]]`
