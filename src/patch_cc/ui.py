"""Shared console helpers, so output styling lives in one place."""

from __future__ import annotations

import socket
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from rich.console import Console

from .custom_models import loopback
from .patches.base import Options, Outcome, Patch

if TYPE_CHECKING:
    from .doctor import DryRun, Smoke

console = Console()
_stderr = Console(stderr=True)

MARKS = {
    "ok": ("✓", "green"),
    "broken": ("✗", "red"),
}


def findings(outcome: Outcome) -> list[tuple[str, str]]:
    """Every detail line worth showing under a patch line, as ``(style, text)``."""
    lines = [("red", reason) for reason in outcome.failures()]
    return lines + [("dim", note) for note in outcome.notes]


def verdicts(result: DryRun, smoke: Smoke | None = None) -> list[tuple[str, str]]:
    """The summary under a dry run's per-patch list, as ``(style, text)`` lines."""
    lines: list[tuple[str, str]] = []
    if result.defect is not None:
        lines.append(("yellow", "generated preload JS does not parse:"))
        lines.append(("red", f"  {result.defect}"))
    if result.broken:
        names = ", ".join(p.id for p in result.broken)
        lines.append(("yellow", f"{len(result.broken)} patch(es) failed: {names}"))
    if result.undiscovered:
        lines.append(("yellow", "discovery fell short; the menu offers less:"))
        lines += [("red", f"  {missed}") for missed in result.undiscovered]
    if smoke is not None and smoke.ok:
        lines.append(("dim", smoke.detail))
    if result.clean:
        tail = (
            ", parses, and the baked binary runs."
            if smoke is not None and smoke.ok
            else ", and the preload parses."
        )
        lines.append(("green", "all patches ready" + tail))
    if smoke is not None and not smoke.ok:
        lines.append(
            (
                "yellow",
                "the baked binary does not run; the container write or preload failed:"
                if smoke.pristine_failure is None
                else "this build does not run here, patched or not; the boot is "
                "untested:",
            )
        )
        lines += [
            ("red", f"  {seen}")
            for seen in (smoke.detail, smoke.pristine_failure)
            if seen is not None
        ]
    return lines


def applied_value(patch: Patch, outcome: Outcome, options: Options) -> str | None:
    """The value a configurable patch actually wrote, for the report line."""
    if outcome.health != "ok":
        return None
    if patch.id == "branding":
        return options.brand
    if patch.id == "version-marker":
        return options.version_suffix
    if patch.id == "subagent-models" and options.subagent_models:
        return ", ".join(f"{a}={m}" for a, m in options.subagent_models.items())
    if patch.id == "custom-models" and options.custom_models:
        ids = ", ".join(m.id for m in options.custom_models)
        return f"{ids}  ·  {options.endpoint}"
    return None


def endpoint_note(url: str) -> tuple[str, str]:
    """A loopback TCP probe is only a listening check, never an API health claim."""
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if not loopback(host):
        return "dim", url
    try:
        with socket.create_connection(
            (host, parsed.port or (443 if parsed.scheme == "https" else 80)),
            timeout=0.25,
        ):
            pass
    except OSError:
        return "yellow", f"{url} · nothing listening — start your proxy"
    return "green", f"{url} · listening"


def heading(text: str) -> None:
    console.print(f"\n[bold]{text}[/bold]")


def ok(text: str) -> None:
    console.print(f"[green]✓[/green] {text}")


def warn(text: str) -> None:
    _stderr.print(f"[yellow]![/yellow] {text}")


def err(text: str) -> None:
    _stderr.print(f"[red]✗[/red] {text}")
