"""Compatibility entry point for the desk clue workflow (see visitor_clues)."""
from domain.visitor_clues import (  # noqa: F401
    add_clue as add,
    build_dossier as clarify,
    clarification,
    list_clues,
    submit_clues,
    withdraw_clue as withdraw,
)
