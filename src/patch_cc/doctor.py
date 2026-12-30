"""Health checks over an installed binary and the patch set.

Two different questions, kept apart:

* **status** -- is the *installed* binary patched right now? Answered by the
  manifest comment in the embedded preload (or entry module for v1 builds).
* **dryrun + smoke** -- can every patch configure, discover built-in agents and
  models, render syntactically valid preload & plugin JS, bake into this
  build's container (with AOT header validation and byte-exact verification), and
  boot ``--version`` with the embedded preload actually executing? A patch whose
  plugin this build's own engine refuses comes out broken, as in a real apply.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field

from . import syntax
from .bun import Bundle, container
from .bun.errors import BunError
from .custom_models import CustomModel
from .patcher import build_manifest, compose, landed_ids, read_manifest
from .patches import (
    INHERIT,
    BuiltinAgent,
    Options,
    Outcome,
    Patch,
    RuntimeConfig,
    claimed_model_names,
    discover_agents,
    discover_models,
    listed,
    preload,
)


@dataclass(slots=True)
class Status:
    manifest: dict | None

    @property
    def patched(self) -> bool:
        return self.manifest is not None

    @property
    def patch_ids(self) -> list[str]:
        if not self.manifest:
            return []
        patches = self.manifest.get("patches")
        return (
            [p for p in patches if isinstance(p, str)]
            if isinstance(patches, list)
            else []
        )


def status(bundle: Bundle) -> Status:
    return Status(manifest=read_manifest(bundle))


@dataclass(slots=True)
class DryRun:
    results: list[tuple[Patch, Outcome]] = field(default_factory=list)
    is_aot: bool = False
    claimed_models: int = 0
    agents: list[BuiltinAgent] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    undiscovered: list[str] = field(default_factory=list)
    defect: syntax.Defect | None = None
    config: RuntimeConfig | None = None
    options: Options | None = None

    @property
    def broken(self) -> list[Patch]:
        return [p for p, o in self.results if o.health == "broken"]

    @property
    def unhealthy(self) -> list[Patch]:
        return [p for p, o in self.results if o.health != "ok"]

    @property
    def clean(self) -> bool:
        return not self.unhealthy and not self.undiscovered and self.defect is None


def _synthetic_options(agents: list[BuiltinAgent], models: list[str]) -> Options:
    """Exercise every configurable patch with synthetic values (no network)."""
    custom = [
        CustomModel(
            "doctor-9.9",
            "Doctor",
            272_000,
            efforts=("low", "medium", "high", "xhigh"),
            alias="doctor",
        )
    ]
    pins: dict[str, str] = {}
    if agents and models:
        target = "haiku" if "haiku" in models else models[0]
        chosen = next((a.name for a in agents if a.name == "Explore"), agents[0].name)
        pins[chosen] = target
    return Options(
        subagent_models=pins,
        custom_models=custom,
        endpoint="http://127.0.0.1:8317",
    )


def dryrun(bundle: Bundle, show_hidden: bool = False) -> DryRun:
    """Compose every patch against ``bundle`` and syntax-check preload + plugin."""
    agents = discover_agents(bundle)
    models = discover_models(bundle)
    claimed = claimed_model_names(bundle)
    undiscovered: list[str] = []
    if not agents:
        undiscovered.append("built-in subagents: none discovered in this build")
    if not models:
        undiscovered.append("subagent model aliases: none discovered in this build")
    if not claimed:
        undiscovered.append(
            "built-in Claude model names: none discovered in this build"
        )

    config, options, results = compose(
        bundle, listed(show_hidden), _synthetic_options(agents, models)
    )
    result = DryRun(
        results=results,
        is_aot=bundle.is_aot,
        claimed_models=len(claimed),
        agents=agents,
        models=[INHERIT, *models],
        undiscovered=undiscovered,
    )

    try:
        rendered = preload.render(config)
        result.defect = syntax.check(rendered)
    except syntax.SyntaxGateError:
        result.defect = syntax.Defect(
            0, "syntax_error", False, "generated preload/plugin"
        )

    result.config = config
    result.options = options
    return result


@dataclass(slots=True)
class Smoke:
    """What happened when the baked binary was actually executed."""

    ok: bool
    detail: str
    pristine_failure: str | None = None


def smoke(bundle: Bundle, dry: DryRun, timeout: float = 60.0) -> Smoke:
    """Bake the dry run's preload into a temp binary and execute ``--version``.

    Proves the container rewrite (AOT header validation & unlock, preload embed,
    ELF/Mach-O tail growth, byte-exact verify) AND proves Bun actually loaded
    and executed ``/$bunfs/root/__patch_cc.js`` (via both the boot-check
    sentinel and ``version-marker``'s output).
    """
    if dry.config is None or dry.options is None:
        return Smoke(False, "nothing composed to bake")
    landed = landed_ids(dry.results)
    try:
        preload_bytes = preload.render(dry.config, build_manifest(landed, dry.options))
    except syntax.SyntaxGateError as exc:
        return Smoke(False, f"preload syntax gate refused: {exc}")

    try:
        failure, stdout, stderr = _launch(
            "baked binary",
            lambda tmp: container.write(bundle, preload_bytes, tmp, boot_check=False),
            timeout,
        )
    except BunError as exc:
        return Smoke(False, f"bake refused: {exc}")
    if failure is not None:
        pristine, _, _ = _launch(
            "pristine binary", lambda tmp: shutil.copy(bundle.path, tmp), timeout
        )
        return Smoke(False, failure, pristine)
    output = " · ".join(line for line in stdout.strip().splitlines() if line)
    if container.BOOT_CHECK_SENTINEL not in stderr:
        return Smoke(
            False,
            "baked binary ran --version but never emitted boot sentinel -- "
            f"embedded preload did not execute: {output!r}",
        )
    marker = dry.options.version_suffix
    if "version-marker" in landed and marker not in stdout:
        return Smoke(
            False,
            f"baked binary ran but never printed {marker!r} -- version-marker "
            f"hook did not fire: {output!r}",
        )
    return Smoke(True, f"baked binary runs: {output}")


def _launch(
    subject: str, place: Callable[[str], object], timeout: float
) -> tuple[str | None, str, str]:
    """How ``subject`` failed ``--version`` (``None`` if it ran), stdout, and stderr."""
    fd, tmp = tempfile.mkstemp(prefix="patch-cc-smoke-")
    os.close(fd)
    env = {**os.environ, container.BOOT_CHECK_ENV: "1"}
    try:
        place(tmp)
        try:
            proc = subprocess.run(
                [tmp, "--version"],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return f"{subject} hung: --version did not return in {timeout:.0f}s", "", ""
        except OSError as exc:
            return f"{subject} could not be executed: {exc}", "", ""
        if proc.returncode != 0:
            reason = f"exit {proc.returncode}"
            if proc.returncode < 0:
                try:
                    reason = f"signal {signal.Signals(-proc.returncode).name}"
                except ValueError:
                    reason = f"signal {-proc.returncode}"
            noise = (proc.stderr or proc.stdout).strip().splitlines()
            cause = next(
                (line for line in noise if "panic" in line),
                noise[-1] if noise else "",
            )
            died = f"{subject} died on --version ({reason})"
            return died + (f": {cause.strip()}" if cause else ""), "", ""
        return None, proc.stdout, proc.stderr
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
