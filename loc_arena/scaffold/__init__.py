"""What an episode gives its agents' sessions to work with.

Owns the dual-capture recorder: every observable event goes to the sealed and the mirror log. A call to a
service is recorded by the service, one of an agent's own tools by the tools gateway, and their events are
built after play.
"""
