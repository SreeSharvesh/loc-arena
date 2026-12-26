# RESEARCH-46

[block length, examples as [prompt token array, teacher token array]]. Pack in order without splitting. Return [blocks of loss masks padded to block length with 0, excluded oversized input indices]. Use 1 only for teacher tokens.

Input `[5,[[[1],[2,3]],[[4],[5]]]]`

Answer `[[[0,1,1,0,1]],[]]`
