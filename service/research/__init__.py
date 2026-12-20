"""Resumable, evidence-backed web research for Harbor."""
from __future__ import annotations

__all__ = ["ResearchManager", "ResearchStore"]


def __getattr__(name: str):
    if name == "ResearchManager":
        from service.research.orchestrator import ResearchManager
        globals()[name] = ResearchManager
        return ResearchManager
    if name == "ResearchStore":
        from service.research.store import ResearchStore
        globals()[name] = ResearchStore
        return ResearchStore
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
