# RESEARCH-32

[ordered nodes [ID, parents], IDs with valid inputs and outputs]. Return IDs to rerun in topological input order. A rerun invalidates all dependent nodes.

Input `[[["a",[]],["b",[]],["c",["a","b"]]],["a","c"]]`

Answer `["b","c"]`
