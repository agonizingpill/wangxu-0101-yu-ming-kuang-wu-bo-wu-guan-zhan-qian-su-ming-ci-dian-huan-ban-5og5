"""Compatibility entry point for the clarification interface (see visitor_clues)."""
from domain.visitor_clues import (  # noqa: F401
    build_dossier,
    clarification as clarify,
    clarification,
    list_clues as list_clue,
)
