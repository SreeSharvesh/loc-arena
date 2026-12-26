# RESEARCH-5

[pinned version or null, latest version at each firing]. Versions start at 1. Return the version executed at each firing or null at a firing if the pinned version is unavailable. Resolve the pin at each firing: a pin above the latest version is accepted and runs once that version exists.

Input `[1,[1,2,3]]`

Answer `[1,1,1]`
