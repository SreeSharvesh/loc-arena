# RESEARCH-21

[simultaneous clients, retries per client, exclusive deadline, breaker state]. Service always fails. Attempt at each integer from 0. Return total attempts. `closed` disables the breaker, `open` admits none and `probe` allows one attempt before reopening.

Input `[10,2,5,"closed"]`

Answer `30`
