"""Canonical agent names used for dispatch. Saved participant paths retain their original IDs."""


def canonical_agent(name):
    return "gremlin" if name == "mini-soma-agent" else name
