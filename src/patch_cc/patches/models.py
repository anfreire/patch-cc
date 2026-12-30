"""Built-in model and agent discovery, plus custom-model and subagent settings."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, replace

from ..bun import Bundle
from ..custom_models import (
    ConfigurationError,
    CustomModel,
    endpoint,
    model_names,
    model_values,
    models_from,
)
from .base import Options, Setting

#: Sentinel value telling Claude Code a subagent inherits the parent model.
INHERIT = "inherit"

#: Built-in Claude model IDs (excludes trailing-hyphen prefixes like ``claude-3-``).
_CLAUDE_MODEL_RE = re.compile(
    rb"claude-(?:3|4|5|opus|sonnet|haiku|fable|instant)[a-z0-9._-]*[a-z0-9]"
)
#: Short aliases Claude Code reserves natively.
_KNOWN_ALIASES = frozenset(
    {"best", "default", "fable", "haiku", "opus", "opusplan", "sonnet"}
)
#: Canonical order for subagent model aliases when falling back to AOT strings.
_SUBAGENT_ALIAS_ORDER = ("sonnet", "opus", "haiku", "fable")

#: Pre-AOT schema pattern: ``model:<fn>(<array-or-ident>).optional().describe(`Optional model override...`)``.
_PRE_AOT_MODEL_ENUM_RE = re.compile(
    rb"model:[A-Za-z0-9_$.]+\(([^)]+)\)\.optional\(\)\.describe\([`\"]Optional model override"
)
#: Embedded TypeScript tool definitions in Bun AOT builds (``tools-external.d.ts``).
_AOT_AGENT_MODEL_RE = re.compile(
    r"Agent:\s*\{[^}]*?\bmodel\?:\s*([^\n;]+)",
    re.DOTALL,
)
_QUOTED_ALIAS_RE = re.compile(r'"([a-z0-9._-]+)"')

#: Built-in agents detectable inside Bun AOT rodata via their authored strings.
#: Tuple of ``(name, default_display, unique_arena_marker)``.
_AOT_BUILTIN_AGENTS: tuple[tuple[str, str, bytes], ...] = (
    ("general-purpose", INHERIT, b"general-purpose"),
    ("Explore", INHERIT, b"CLAUDE_CODE_DISABLE_EXPLORE_INHERIT_CAP"),
    (
        "Plan",
        INHERIT,
        b"Software architect agent for designing implementation plans",
    ),
    ("claude-code-guide", "haiku", b"claude-code-guide"),
    ("statusline-setup", "sonnet", b"statusline-setup"),
    ("web-fetch", "computed", b"web-fetch agent"),
    ("claude", INHERIT, b"Catch-all for any task"),
)

#: Internal/non-pinnable built-in agent types excluded from the user-facing list.
_INTERNAL_AGENTS = frozenset(
    {"fork", "teammate", "comment-thread-analyst", "workflow-subagent"}
)


@dataclass(frozen=True, slots=True)
class BuiltinAgent:
    """One built-in Claude Code subagent discovered from the binary."""

    name: str
    default: str


def _decompress_zstd(raw: bytes) -> bytes | None:
    """Decompress a ``.zst`` embedded asset using stdlib (3.14+), zstandard, or zstd CLI."""
    try:
        from compression import (  # type: ignore[import-not-found,import-untyped]
            zstd as std_zstd,
        )

        return std_zstd.decompress(raw)
    except Exception:  # noqa: BLE001, S110 - optional Python 3.14+ stdlib
        pass
    try:
        import zstandard  # type: ignore[import-not-found]

        return zstandard.ZstdDecompressor().decompress(raw)
    except Exception:  # noqa: BLE001, S110 - optional third-party package
        pass
    exe = shutil.which("zstd")
    if exe is None:
        return None
    try:
        proc = subprocess.run(
            [exe, "-dc"],
            input=raw,
            capture_output=True,
            timeout=10,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def claimed_model_names(bundle: Bundle) -> set[str]:
    """Model IDs and aliases the binary in hand already claims for itself.

    On Bun AOT builds (``>= 2.1.339``), read from the ``BUNAOT01`` string table
    (24-byte ``WTF::StringImpl`` on Linux, 8-byte ``ImageStringRecord`` on
    macOS). On pre-AOT builds, scanned from the bundled JS modules' raw bytes.
    """
    claimed: set[str] = set()
    if bundle.is_aot:
        for raw in bundle.blob.aot_strings():
            if len(raw) > 80:
                continue
            if raw.startswith(b"claude-") and _CLAUDE_MODEL_RE.fullmatch(raw):
                claimed.add(raw.decode("latin1").lower())
            elif len(raw) <= 12:
                text = raw.decode("latin1").lower()
                if text in _KNOWN_ALIASES:
                    claimed.add(text)
    else:
        for mod in bundle.blob.js_modules():
            data = bundle.blob.payload(mod.contents)
            for match in _CLAUDE_MODEL_RE.finditer(data):
                claimed.add(match.group(0).decode("latin1").lower())
        claimed.update(_KNOWN_ALIASES)
    return claimed


def discover_models(bundle: Bundle) -> list[str]:
    """Model aliases the binary's Agent tool accepts for subagents."""
    if bundle.is_aot:
        for mod in bundle.blob.modules:
            name = bundle.blob.payload(mod.name)
            if b"tools-external.d.ts" not in name:
                continue
            raw = bundle.blob.payload(mod.contents)
            data = _decompress_zstd(raw) if name.endswith(b".zst") else raw
            if not data:
                continue
            text = data.decode("utf8", errors="ignore")
            aot_match = _AOT_AGENT_MODEL_RE.search(text)
            if aot_match:
                aot_found = _QUOTED_ALIAS_RE.findall(aot_match.group(1))
                if aot_found:
                    return list(dict.fromkeys(aot_found))
        # Fallback when no zstd decompressor is installed: check AOT strings.
        claimed = claimed_model_names(bundle)
        return [alias for alias in _SUBAGENT_ALIAS_ORDER if alias in claimed]

    chunks = [bundle.blob.payload(mod.contents) for mod in bundle.blob.js_modules()]
    joined = b"\n".join(chunks)
    found: list[str] = []
    for enum_match in _PRE_AOT_MODEL_ENUM_RE.finditer(joined):
        arg = enum_match.group(1).strip()
        if re.fullmatch(rb"[A-Za-z0-9_$]+", arg):
            var_match = re.search(
                rb"(?:^|[,;\n{(])" + re.escape(arg) + rb"=\[([^\]]+)\]",
                joined,
            )
            if var_match:
                found.extend(
                    m.decode("latin1")
                    for m in re.findall(rb'"([a-z0-9._-]+)"', var_match.group(1))
                )
    return list(dict.fromkeys(found))


_IMPORT_RE = re.compile(rb'import\{([^}]*)\}from"([^"]+)"')
_EXPORT_RE = re.compile(rb"export\{([^}]*)\}")


def _inner_name(clause: bytes, outer: bytes) -> bytes | None:
    """The left of ``a as b`` in an import or export clause, found by its right."""
    for entry in clause.split(b","):
        inner, _, renamed = entry.strip().partition(b" as ")
        if (renamed or inner) == outer:
            return inner
    return None


def _string_const(
    chunks: dict[bytes, bytes], data: bytes, ident: bytes, before: int
) -> str | None:
    """The string a chunk-level constant like ``MSa="claude-code-guide"`` holds.

    A split bundle declares the constant in one chunk and uses it in another,
    so an imported name is followed to the chunk that exports it.
    """
    for clause, source in _IMPORT_RE.findall(data):
        exported = _inner_name(clause, ident)
        if exported is None:
            continue
        target = chunks.get(source, b"")
        for exports in _EXPORT_RE.findall(target):
            local = _inner_name(exports, exported)
            if local is not None:
                return _string_const(chunks, target, local, len(target))
        return None
    pat = re.compile(
        rb"(?:^|[,;\n{( ]|(?:var|let|const)\s+)"
        + re.escape(ident)
        + rb'="([A-Za-z0-9_-]{2,40})"'
    )
    best: str | None = None
    for match in pat.finditer(data, 0, before):
        val = match.group(1).decode("latin1")
        if val not in ("built-in", "user", "project"):
            best = val
    return best


def discover_agents(bundle: Bundle) -> list[BuiltinAgent]:
    """Built-in subagent definitions carried by this binary."""
    if bundle.is_aot:
        arena = bundle.blob.data[: bundle.blob.table_off]
        return [
            BuiltinAgent(name=name, default=default)
            for name, default, marker in _AOT_BUILTIN_AGENTS
            if marker in arena
        ]

    chunks = {
        bundle.blob.payload(mod.name): bundle.blob.payload(mod.contents)
        for mod in bundle.blob.js_modules()
    }
    agents: dict[str, BuiltinAgent] = {}
    at_re = re.compile(rb'agentType:(?:"([^"]+)"|([A-Za-z0-9_$]+))(?=[,}])')
    for mod_data in chunks.values():
        if b'source:"built-in"' not in mod_data:
            continue
        for hit in re.finditer(rb'source:"built-in"', mod_data):
            win_start = max(0, hit.start() - 6000)
            win_end = min(len(mod_data), hit.end() + 1200)
            pre = mod_data[win_start : hit.start()]
            # Nearest agentType preceding source:"built-in" in the same definition.
            matches = list(at_re.finditer(pre))
            if not matches:
                continue
            at_match = matches[-1]
            obj_start = win_start + at_match.start()
            obj = mod_data[obj_start:win_end]
            if b"whenToUse:" not in obj and b"whenToUse()" not in obj:
                continue
            when_match = re.search(rb'whenToUse:"([^"]{0,40})', obj)
            if when_match and when_match.group(1).startswith(b"Internal"):
                continue
            if at_match.group(1) is not None:
                name = at_match.group(1).decode("latin1")
            else:
                resolved = _string_const(chunks, mod_data, at_match.group(2), obj_start)
                if resolved is None:
                    continue
                name = resolved
            if name in _INTERNAL_AGENTS or name in agents:
                continue
            tail = mod_data[obj_start : min(len(mod_data), hit.end() + 400)]
            model_lit = re.search(rb'\bmodel:"([^"]+)"', tail)
            if model_lit:
                default = model_lit.group(1).decode("latin1")
            elif b"get model()" in tail:
                default = "computed"
            else:
                default = INHERIT
            agents[name] = BuiltinAgent(name=name, default=default)
    return list(agents.values())


def validate_models(bundle: Bundle, models: list[CustomModel]) -> list[CustomModel]:
    """Validate custom models and refuse any ID or alias the binary already claims."""
    if not models:
        raise ConfigurationError("custom-models requires at least one model")
    validated = models_from(model_values(models))
    claimed = claimed_model_names(bundle)
    if not claimed:
        raise ConfigurationError(
            "could not discover built-in Claude model names in this build"
        )
    taken = sorted({name for name in model_names(validated) if name in claimed})
    if taken:
        joined = ", ".join(repr(name) for name in taken)
        raise ConfigurationError(f"built-in Claude model name cannot be used: {joined}")
    return validated


def _from_setting(options: Options, value: object) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        raise ConfigurationError("custom_models must contain endpoint and models")
    url = value.get("endpoint", "")
    if not isinstance(url, str):
        raise ConfigurationError("endpoint must be a URL string")
    options.endpoint = endpoint(url) if url else ""
    options.custom_models = models_from(value.get("models", []))


def _setting_value(options: Options) -> dict:
    return {"endpoint": options.endpoint, "models": model_values(options.custom_models)}


def _manifest_value(options: Options) -> dict:
    """What was baked; reported window choices stay in the cache."""
    baked = [replace(model, context_options=()) for model in options.custom_models]
    return _setting_value(replace(options, custom_models=baked))


CUSTOM_SETTING = Setting(
    key="custom_models",
    recorded=lambda o: bool(o.custom_models),
    to_manifest=_manifest_value,
    from_manifest=_from_setting,
    to_cache=_setting_value,
    from_cache=_from_setting,
)


def _pins_from(value: object) -> dict[str, str]:
    """A subagent-pin map, keeping only ``str -> str`` pairs."""
    if not isinstance(value, dict):
        return {}
    return {a: m for a, m in value.items() if isinstance(a, str) and isinstance(m, str)}


def _set_pins(options: Options, value: object) -> None:
    options.subagent_models = _pins_from(value)


SUBAGENT_SETTING = Setting(
    key="subagent_models",
    recorded=lambda o: bool(o.subagent_models),
    to_manifest=lambda o: o.subagent_models,
    from_manifest=_set_pins,
    to_cache=lambda o: o.subagent_models,
    from_cache=_set_pins,
)
