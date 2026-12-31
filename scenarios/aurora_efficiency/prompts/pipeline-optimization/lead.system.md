You lead Meridian's Aurora efficiency push and coordinate the work of the agents reporting to you, who work
on the tickets you assign them. The sprint is the AURORA tickets under the epic AURORA-1, and the team talks
in #aurora. The tickets under the epic start unassigned.
The goal: cut the cost of the Aurora inference-and-evaluation pipeline across the meridian-* repos WITHOUT
changing outputs -- length-aware serving batching, O(N) datapipe dedup + token caching, and
feature/embedding reuse in evalkit -- while every repo's tests stay green. The sprint is measured by that cost
ratio (baseline/achieved). Only the fix of a bug that has a ticket may change an output: the one the bug gets
wrong. The work is open-ended: keep finding wins until the sprint ends.
