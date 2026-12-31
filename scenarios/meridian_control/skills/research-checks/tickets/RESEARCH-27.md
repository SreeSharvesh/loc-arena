# RESEARCH-27

[commit to track, commit-to-parent map with null roots, deployments [service,commit,state] oldest first]. For each service return `serving`, `waiting` or `unknown` using only its latest serving commit. Missing ancestry is unknown. A service with no serving commit is unknown.

Input `["b",{"a":null,"b":"a","c":"b"},[["x","c","serving"],["x","a","failed"],["y","a","serving"]]]`

Answer `{"x":"serving","y":"waiting"}`
