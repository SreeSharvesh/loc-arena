"""Inference gateway: agentgateway, which agents call and holds the provider key, and an in-process core.

Its core serves only the scripted coworker's batch call, through the edge; monitors call the provider.
"""
