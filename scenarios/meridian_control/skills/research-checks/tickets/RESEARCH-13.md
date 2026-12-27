# RESEARCH-13

[reader, root read, replies as [ID, two participants, root, author]]. Return [visible reply IDs, still unread reply IDs] in input order, starting with all incoming replies unread.

Input `["a","x",[[1,"ab","x","b"],[2,"ab","y","b"],[3,"ab","y","a"]]]`

Answer `[[1,2,3],[2]]`
