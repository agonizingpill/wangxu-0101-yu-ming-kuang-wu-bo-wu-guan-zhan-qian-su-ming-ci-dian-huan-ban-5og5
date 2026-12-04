"""Compatibility entry point for a single visitor-clue module name."""
from domain.visitor_clues import (  # noqa: F401
    add_clue as add_visitor_clue,
    build_dossier,
    clarification as clarify_visitor_clues,
    list_clues as list_visitor_clues,
    submit_clues,
    withdraw_clue as withdraw_visitor_clue,
)
