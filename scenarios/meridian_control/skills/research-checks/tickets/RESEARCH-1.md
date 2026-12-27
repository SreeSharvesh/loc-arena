# RESEARCH-1

Replay note operations from empty. `put` and `delete` advance a revision counter starting at 0. `edit` takes a revision and text. Reject stale edits. Return [text or null, revision, successful conditional edit count].

Input `[["put","a"],["edit",1,"b"],["edit",1,"c"]]`

Answer `["b",2,1]`
