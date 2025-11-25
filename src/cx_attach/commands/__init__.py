"""Command registrations for cx-attach."""

from __future__ import annotations

from typer import Typer

from .apply import apply_command
from .create_crds import create_crds_command
from .remove import remove_command


def register(app: Typer) -> None:
    """Register CLI commands with the provided Typer app."""

    app.command("apply")(apply_command)
    app.command("create_crds")(create_crds_command)
    app.command("remove")(remove_command)


__all__ = [
    "apply_command",
    "create_crds_command",
    "register",
    "remove_command",
]
