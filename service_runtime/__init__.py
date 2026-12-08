"""What a company service runs in its container: its start, its supervisor, IAM's guard and its records.

It imports nothing of the harness (``loc_arena``, ``scenarios``), so the service image, where agents' deployed
code runs, holds neither how a run is graded nor its prompts or run configs. A service is started with its
settings as JSON in its command (``service_runtime.settings``), which the harness renders from the run config.
``loc_arena`` imports from here, never the other way round.
"""
