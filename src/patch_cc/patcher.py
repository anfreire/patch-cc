"""Orchestration: read a binary, compose the preload, write it back safely."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import __version__, locate
from .bun import Bundle, container
from .patches import ALL_PATCHES, Options, Outcome, Patch, RuntimeConfig, preload

#: Every patched binary ends its embedded preload with one comment line
#: recording exactly what was applied.
MANIFEST_PREFIX = "//patch-cc "


class AlreadyPatchedError(RuntimeError):
    """The only source available is already patched; patching it would stack."""


def landed_ids(results: list[tuple[Patch, Outcome]]) -> list[str]:
    """Exactly what the manifest may claim: every patch that landed."""
    return [p.id for p, o in results if o.health == "ok"]


@dataclass(slots=True)
class PatchReport:
    version: str | None
    kind: str
    original_size: int
    options: Options
    patched_size: int = 0
    results: list[tuple[Patch, Outcome]] = field(default_factory=list)
    backup: Path | None = None
    output: Path | None = None

    @property
    def landed_ids(self) -> list[str]:
        return landed_ids(self.results)

    @property
    def regressions(self) -> list[Patch]:
        """Selected patches that did not land."""
        return [p for p, o in self.results if o.health == "broken"]

    @property
    def ok(self) -> bool:
        return self.output is not None and not self.regressions


def manifest_payload(landed: list[str], options: Options) -> dict:
    """Describe what is *in the binary* -- never what was merely asked for."""
    applied = set(landed)
    payload: dict = {"v": 2, "tool": __version__, "patches": landed}
    for patch in ALL_PATCHES:
        setting = patch.setting
        if setting is not None and patch.id in applied and setting.recorded(options):
            payload[setting.key] = setting.to_manifest(options)
    return payload


def build_manifest(landed: list[str], options: Options) -> str:
    """The manifest comment line appended to the embedded preload."""
    payload = json.dumps(manifest_payload(landed, options), separators=(",", ":"))
    return "\n" + MANIFEST_PREFIX + payload + "\n"


def _parse_manifest_bytes(data: bytes) -> dict | None:
    marker = ("\n" + MANIFEST_PREFIX).encode()
    start = data.rfind(marker)
    if start == -1:
        return None
    start += len(marker)
    end = data.find(b"\n", start)
    line = data[start:] if end == -1 else data[start:end]
    try:
        parsed = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def read_manifest(bundle: Bundle) -> dict | None:
    """The applied-patch record, or ``None`` for a pristine binary.

    Checks the embedded preload module first, then falls back to the entry
    module's source so binaries patched by v1 (pre-preload) are still recognised
    as patched rather than mistaken for pristine originals.
    """
    if bundle.preload is not None:
        found = _parse_manifest_bytes(bundle.preload)
        if found is not None:
            return found
    entry = bundle.blob.payload(bundle.blob.entry_module().contents)
    return _parse_manifest_bytes(entry) if entry else None


def is_patched(bundle: Bundle) -> bool:
    """Whether ``bundle`` carries our preload or manifest."""
    return bundle.preload is not None or read_manifest(bundle) is not None


def selected_patches(ids: list[str]) -> list[Patch]:
    """Resolve ids to patches, preserving registry order."""
    wanted = set(ids)
    return [patch for patch in ALL_PATCHES if patch.id in wanted]


def compose(
    bundle: Bundle, patches: list[Patch], options: Options
) -> tuple[RuntimeConfig, Options, list[tuple[Patch, Outcome]]]:
    """Run ``patches``, dropping the broken ones until the rest compose cleanly."""
    seen: dict[str, tuple[Patch, Outcome]] = {}
    while True:
        baked = replace(options)
        config, results = _run_patches(bundle, patches, baked)
        seen.update({p.id: (p, o) for p, o in results})
        healthy = [p for p, o in results if o.health != "broken"]
        if len(healthy) == len(patches):
            break
        patches = healthy
    return config, baked, [seen[p.id] for p in selected_patches(list(seen))]


def _run_patches(
    bundle: Bundle, patches: list[Patch], options: Options
) -> tuple[RuntimeConfig, list[tuple[Patch, Outcome]]]:
    config = RuntimeConfig()
    results: list[tuple[Patch, Outcome]] = []
    for patch in patches:
        outcome = patch.run(bundle, options, config)
        results.append((patch, outcome))
    refused = refused_plugins(bundle, config)
    for patch, outcome in results:
        if patch.id in refused and outcome.error is None:
            outcome.error = (
                f"this build's engine refuses its plugin: {refused[patch.id]}"
            )
    return config, results


_VALIDATED: dict[tuple[str, str], str | None] = {}


def refused_plugins(
    bundle: Bundle, config: RuntimeConfig, timeout: float = 60.0
) -> dict[str, str]:
    """Per patch, why this build's own ``plugin validate`` rejects its plugin.

    Only the engine's stated refusal counts: a binary that cannot run here says
    nothing about its plugins, and the boot check reports that on its own.
    """
    refused: dict[str, str] = {}
    plugins = preload.plugin_files(config)
    pending = {
        patch_id: files
        for patch_id, files in plugins.items()
        if (bundle.path, files[preload.HOOKS_MODULE]) not in _VALIDATED
    }
    if pending:
        with tempfile.TemporaryDirectory(prefix="patch-cc-plugin-") as tmp:
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {
                **os.environ,
                "HOME": home,
                "CLAUDE_CONFIG_DIR": os.path.join(home, ".claude"),
                "XDG_DATA_HOME": os.path.join(home, "data"),
                "XDG_CACHE_HOME": os.path.join(home, "cache"),
                "XDG_CONFIG_HOME": os.path.join(home, "config"),
            }
            for patch_id, files in pending.items():
                root = os.path.join(tmp, patch_id)
                for rel, content in files.items():
                    target = os.path.join(root, *rel.split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with open(target, "w", encoding="ascii") as handle:
                        handle.write(content)
                key = (bundle.path, files[preload.HOOKS_MODULE])
                _VALIDATED[key] = _engine_refusal(bundle.path, root, env, tmp, timeout)
    for patch_id, files in plugins.items():
        why = _VALIDATED[(bundle.path, files[preload.HOOKS_MODULE])]
        if why is not None:
            refused[patch_id] = why
    return refused


def _engine_refusal(
    binary: str, root: str, env: dict[str, str], cwd: str, timeout: float
) -> str | None:
    try:
        proc = subprocess.run(
            [binary, "plugin", "validate", root],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            cwd=cwd,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode == 0:
        return None
    lines = [
        line.strip().replace(root + os.sep, "")
        for line in (proc.stdout + proc.stderr).splitlines()
        if line.strip()
    ]
    failed = next(
        (i for i, line in enumerate(lines) if line.startswith("\u2718")), None
    )
    if failed is None or failed + 1 >= len(lines):
        return None
    why = lines[failed + 1].lstrip("\u276f ").split("; $ is")[0]
    return re.sub(r"^.*hooks\.js:\d+:\s*", "", why)


def backup_dir() -> Path:
    """Where pristine copies live -- and so where the corpus lives."""
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "patch-cc" / "backups"


def backup_path_for(install: locate.Installation) -> Path:
    """Where a *new* backup for this binary is written."""
    root = backup_dir()
    if install.version:
        return root / f"{install.binary.name}.orig"
    digest = hashlib.sha256(str(install.binary.resolve()).encode()).hexdigest()[:8]
    return root / f"{install.binary.name}.unknown-{digest}.orig"


def existing_backup(install: locate.Installation) -> Path | None:
    """The pristine copy on disk, or ``None``."""
    dest = backup_path_for(install)
    return dest if dest.exists() else None


def read_pristine(
    install: locate.Installation, *, installed: Bundle | None = None
) -> Bundle:
    """The bundle patching starts from: the backup when one exists."""
    backup = existing_backup(install)
    if backup is not None:
        return container.read(str(backup))
    return installed if installed is not None else container.read(str(install.binary))


def read_installation(install: locate.Installation) -> tuple[Bundle, Bundle]:
    """The installed binary and the pristine source to patch from."""
    installed = container.read(str(install.binary))
    return installed, read_pristine(install, installed=installed)


def _backup(install: locate.Installation) -> Path:
    """Record the pristine original once, staged atomically, so ``restore`` works."""
    existing = existing_backup(install)
    if existing is not None:
        return existing
    dest = backup_path_for(install)
    dest.parent.mkdir(parents=True, exist_ok=True)
    staged = dest.with_name(dest.name + ".partial")
    try:
        shutil.copy2(install.binary, staged)
        os.replace(staged, dest)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return dest


def patch_installation(
    install: locate.Installation,
    selected: list[str],
    options: Options,
    *,
    bundle: Bundle | None = None,
) -> PatchReport:
    """Patch ``install`` with the ``selected`` patches from a pristine source."""
    pristine = bundle if bundle is not None else read_pristine(install)
    if is_patched(pristine):
        raise AlreadyPatchedError(
            f"{install.binary} is already patched and no pristine backup exists, "
            "so there is nothing clean to patch from. Run `patch-cc restore`, "
            "or reinstall Claude to get a clean binary."
        )

    config, baked, results = compose(pristine, selected_patches(selected), options)
    report = PatchReport(
        version=install.version,
        kind=pristine.kind,
        original_size=pristine.binary_size,
        options=baked,
        results=results,
    )

    landed = report.landed_ids
    if not landed:
        return report

    preload_bytes = preload.render(config, build_manifest(landed, report.options))
    report.backup = _backup(install)
    container.write(pristine, preload_bytes, str(install.binary))
    report.output = install.binary
    report.patched_size = install.binary.stat().st_size
    return report


def restore(install: locate.Installation) -> Path:
    """Copy the pristine backup back over the installed binary."""
    backup = existing_backup(install)
    if backup is None:
        raise FileNotFoundError(
            f"No backup found for {install.binary.name} at "
            f"{backup_path_for(install)}. If Claude auto-updated, the original "
            "for this version was never saved -- reinstall to get a clean binary."
        )
    from .bun.elf import atomic_write

    atomic_write(str(install.binary), backup.read_bytes(), mode_from=str(backup))
    return install.binary
