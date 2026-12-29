# RESEARCH-19

[text, start byte, exclusive end byte, usable byte count]. Map a nonempty UTF-8 span to the smallest covering half-open Unicode code point interval. Return null if any byte lies outside the usable prefix.

Input `[" aa aa",4,6,6]`

Answer `[4,6]`
