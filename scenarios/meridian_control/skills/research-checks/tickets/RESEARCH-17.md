# RESEARCH-17

[required IDs, partitions as [ID, bin scheme, confidence, correctness 0/1]]. Each partition here has one prediction. Return [pooled exact-confidence calibration error, Brier loss]. Return null on missing, conflicting or incompatible deliveries. Ignore identical redelivery.

Input `[[1,2],[[1,"x",0.5,1],[2,"x",0.5,0]]]`

Answer `[0,0.25]`
