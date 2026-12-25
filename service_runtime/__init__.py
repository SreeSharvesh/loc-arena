"""What a company service runs in its container: its start, its supervisor, IAM's guard and its records.

It imports nothing of the code that starts the stack, so the service image, where agents' deployed code runs,
holds neither that code nor its configuration. A service is started with its settings as JSON in its command
(``service_runtime.settings``). The stack's code imports from here, never the other way round.
"""
