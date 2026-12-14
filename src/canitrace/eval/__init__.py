"""The eval of the coding-agent prompt (ADR-0030).

A coding agent gets the start page's prompt and a test repository (``evals/repos/``). Phase A
runs it in a container whose only way out is the egress proxy (``proxy``): package registries,
the locally served site, and the model endpoint, where the proxy swaps the attempt's token for
the real key. Phase B measures the changed repository in the sealed sandbox, and the computed
guards (``guards``) decide each attempt; a repository passes with four of five attempts and no
secret or content failure. ``python -m canitrace.eval`` runs it.
"""
