"""The saved selection: the one input ``apply`` bakes, and what the menu edits."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from .custom_models import model_names
from .patches import ALL_PATCHES, Options, default_ids, derived_brand, ids

#: Legacy/renamed patch ids mapped transparently to their replacements so saved
#: selections never silently lose behaviour across patch-cc upgrades.
_MIGRATED_IDS: dict[str, tuple[str, ...]] = {
    "expand-activity": ("tool-calls", "thinking-inline"),
}


def _resolve_ids(raw: list[str], known: set[str]) -> tuple[list[str], list[str]]:
    """Map saved patch ids to current ids (applying migrations) plus any unknown ids."""
    kept: list[str] = []
    seen: set[str] = set()
    dropped: list[str] = []
    for pid in raw:
        if pid in known:
            if pid not in seen:
                kept.append(pid)
                seen.add(pid)
        elif pid in _MIGRATED_IDS:
            for target in _MIGRATED_IDS[pid]:
                if target in known and target not in seen:
                    kept.append(target)
                    seen.add(target)
        else:
            dropped.append(pid)
    return kept, dropped


def cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "patch-cc" / "selection.json"


@dataclass(slots=True)
class Selection:
    patches: list[str] = field(default_factory=default_ids)
    options: Options = field(default_factory=lambda: Options(brand=derived_brand()))
    #: Patch ids the cache named that this tool no longer has, dropped from
    #: :attr:`patches` while loading. Transient (never saved).
    dropped_patches: list[str] = field(default_factory=list)
    show_hidden: bool = False

    def payload(self) -> dict:
        """All saved preferences, including disabled values."""
        data: dict[str, object] = {
            "patches": self.patches,
            "show_hidden": self.show_hidden,
        }
        for patch in ALL_PATCHES:
            if patch.setting is not None:
                data[patch.setting.key] = patch.setting.to_cache(self.options)
        return data

    def active(self) -> Selection:
        """The patch input, derived without changing the saved preferences."""
        selected = list(self.patches)
        options = replace(self.options)
        unrouted: set[str] = set()
        if "custom-models" not in selected:
            options.custom_models = []
            unrouted = set(model_names(self.options.custom_models))
        options.subagent_models = {
            agent: model
            for agent, model in self.options.subagent_models.items()
            if "subagent-models" in selected and model not in unrouted
        }
        empty = {
            "custom-models": not options.custom_models,
            "subagent-models": not options.subagent_models,
            "branding": not options.rebrands,
        }
        return Selection(
            [pid for pid in selected if not empty.get(pid)],
            options,
            list(self.dropped_patches),
        )


def from_manifest(manifest: dict | None) -> Selection:
    if manifest is None:
        return Selection()
    options = Options()
    for patch in ALL_PATCHES:
        if patch.setting is not None and patch.setting.key in manifest:
            patch.setting.from_manifest(options, manifest[patch.setting.key])
    raw = [pid for pid in manifest.get("patches", []) if isinstance(pid, str)]
    kept, _ = _resolve_ids(raw, set(ids()))
    return Selection(kept, options)


def seed(manifest: dict | None) -> tuple[Selection, str | None]:
    """Saved preferences first, else the installed state -- and why if skipped."""
    saved = load()
    if saved is not None:
        return saved, None
    note = (
        f"The saved selection at {cache_path()} could not be read."
        if cache_path().exists()
        else None
    )
    return from_manifest(manifest), note


def pending(baked: Selection, manifest: dict | None) -> bool:
    """Would applying change the binary?"""
    from .patcher import manifest_payload

    would = manifest_payload(sorted(baked.patches), baked.options)
    carried = dict(manifest) if manifest is not None else {"patches": []}
    carried["patches"] = sorted(
        pid for pid in carried.get("patches", []) if isinstance(pid, str)
    )
    return {k: v for k, v in would.items() if k not in ("v", "tool")} != {
        k: v for k, v in carried.items() if k not in ("v", "tool")
    }


def load() -> Selection | None:
    """The saved selection, or ``None`` for an absent or invalid file."""
    try:
        data = json.loads(cache_path().read_text("utf8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    known = set(ids())
    saved = data.get("patches", default_ids())
    if not isinstance(saved, list) or any(not isinstance(p, str) for p in saved):
        return None
    options = Options()
    try:
        for patch in ALL_PATCHES:
            if patch.setting is not None:
                patch.setting.from_cache(options, data.get(patch.setting.key))
    except ValueError:
        return None
    kept, dropped = _resolve_ids(saved, known)
    return Selection(
        patches=kept,
        dropped_patches=dropped,
        options=options,
        show_hidden=data.get("show_hidden") is True,
    )


def save(selection: Selection) -> None:
    """Persist the complete preference set or report the write failure."""
    _write(selection.payload())


def _write(data: dict[str, object]) -> None:
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".selection-", dir=path.parent)
    tmp = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
