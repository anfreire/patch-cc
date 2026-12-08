"""The patch registry: all twelve visible patches plus hidden peer-envelope.

``custom-models`` runs before ``subagent-models`` on purpose so a subagent
pinned to a custom model lands only when ``custom-models`` actually registered
that model.
"""

from __future__ import annotations

from ..bun import Bundle
from ..custom_models import endpoint, model_names
from . import preload
from .base import (
    DEFAULT_BRAND,
    DEFAULT_SUFFIX,
    GROUP_CHROME,
    GROUP_MODELS,
    GROUP_OUTPUT,
    Options,
    Outcome,
    Patch,
    RuntimeConfig,
    derived_brand,
    string_setting,
)
from .models import (
    CUSTOM_SETTING,
    INHERIT,
    SUBAGENT_SETTING,
    BuiltinAgent,
    claimed_model_names,
    discover_agents,
    discover_models,
    validate_models,
)


def _tool_calls(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.tool_calls = True
    outcome.candidates = 1
    outcome.applied = 1


def _create_diff(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.create_diff = True
    outcome.candidates = 1
    outcome.applied = 1


def _thinking_summaries(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.strip_atis = True
    outcome.candidates = 1
    outcome.applied = 1


def _thinking_inline(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.thinking_inline = True
    outcome.candidates = 1
    outcome.applied = 1


def _max_effort(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.max_effort = True
    outcome.candidates = 1
    outcome.applied = 1


def _live_thinking(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.live_thinking = True
    outcome.candidates = 1
    outcome.applied = 1


def _custom_models(
    bundle: Bundle, options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    options.endpoint = endpoint(options.endpoint)
    options.custom_models = validate_models(bundle, options.custom_models)
    config.endpoint = options.endpoint
    config.custom_models = list(options.custom_models)
    outcome.candidates = 1
    outcome.applied = 1
    if not any(m.context > 0 for m in options.custom_models):
        outcome.note(
            "no chosen model reports a context window; Claude's unknown-model default stands"
        )


def _subagent_prompt(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.subagent_prompt = True
    outcome.candidates = 1
    outcome.applied = 1


def _subagent_models(
    bundle: Bundle, options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    if not options.subagent_models:
        outcome.note("no subagent model overrides configured")
        return

    offered = {
        INHERIT,
        *discover_models(bundle),
        *model_names(config.custom_models),
    }
    agents = {agent.name for agent in discover_agents(bundle)}
    written: dict[str, str] = {}
    skipped: list[str] = []
    for name, target in sorted(options.subagent_models.items()):
        outcome.candidates += 1
        if name not in agents or target not in offered:
            skipped.append(f"{name}={target}")
            continue
        written[name] = target
        outcome.applied += 1

    options.subagent_models = written
    config.subagent_models = dict(written)
    if skipped:
        outcome.note("not offered on this build, skipped: " + ", ".join(skipped))


def _spinner_tips(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.spinner_tips = True
    outcome.candidates = 1
    outcome.applied = 1


def _version_marker(
    _bundle: Bundle, options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.version_suffix = options.version_suffix
    outcome.candidates = 1
    outcome.applied = 1


def _branding(
    _bundle: Bundle, options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    if not options.rebrands:
        return
    config.brand = options.brand
    outcome.candidates = 1
    outcome.applied = 1


def _peer_envelope(
    _bundle: Bundle, _options: Options, config: RuntimeConfig, outcome: Outcome
) -> None:
    config.peer_envelope = True
    outcome.candidates = 1
    outcome.applied = 1


ALL_PATCHES: list[Patch] = [
    Patch(
        id="tool-calls",
        title="Detailed tool calls",
        group=GROUP_OUTPUT,
        fn=_tool_calls,
        default=True,
    ),
    Patch(
        id="create-diff",
        title="Colour new files as diffs",
        group=GROUP_OUTPUT,
        fn=_create_diff,
        default=True,
    ),
    Patch(
        id="thinking-summaries",
        title="Fix blank thinking blocks",
        group=GROUP_OUTPUT,
        fn=_thinking_summaries,
        default=True,
    ),
    Patch(
        id="thinking-inline",
        title="Always show thinking",
        group=GROUP_OUTPUT,
        fn=_thinking_inline,
        default=True,
    ),
    Patch(
        id="max-effort",
        title="Persist max effort",
        group=GROUP_MODELS,
        fn=_max_effort,
        default=True,
    ),
    Patch(
        id="live-thinking",
        title="Stream thinking live",
        group=GROUP_OUTPUT,
        fn=_live_thinking,
        default=True,
    ),
    Patch(
        id="custom-models",
        title="Custom models",
        group=GROUP_MODELS,
        fn=_custom_models,
        default=False,
        setting=CUSTOM_SETTING,
    ),
    Patch(
        id="subagent-prompt",
        title="Show subagent prompts",
        group=GROUP_OUTPUT,
        fn=_subagent_prompt,
        default=True,
    ),
    Patch(
        id="subagent-models",
        title="Override subagent models",
        group=GROUP_MODELS,
        fn=_subagent_models,
        default=False,
        setting=SUBAGENT_SETTING,
    ),
    Patch(
        id="spinner-tips",
        title="Disable spinner tips",
        group=GROUP_CHROME,
        fn=_spinner_tips,
        default=False,
    ),
    Patch(
        id="version-marker",
        title="Mark --version as patched",
        group=GROUP_CHROME,
        fn=_version_marker,
        default=True,
        setting=string_setting("suffix", "version_suffix", DEFAULT_SUFFIX),
    ),
    Patch(
        id="branding",
        title="Custom startup name",
        group=GROUP_CHROME,
        fn=_branding,
        default=False,
        setting=string_setting("brand", "brand", DEFAULT_BRAND),
    ),
    Patch(
        id="peer-envelope",
        title="Unwrap peer messages",
        group=GROUP_OUTPUT,
        fn=_peer_envelope,
        default=False,
        hidden=True,
    ),
]

GROUP_ORDER = [GROUP_OUTPUT, GROUP_MODELS, GROUP_CHROME]


def ids() -> list[str]:
    return [patch.id for patch in ALL_PATCHES]


def default_ids() -> list[str]:
    return [patch.id for patch in ALL_PATCHES if patch.default]


def listed(show_hidden: bool) -> list[Patch]:
    return [patch for patch in ALL_PATCHES if show_hidden or not patch.hidden]


def by_group(*, show_hidden: bool) -> dict[str, list[Patch]]:
    grouped: dict[str, list[Patch]] = {group: [] for group in GROUP_ORDER}
    for patch in listed(show_hidden):
        grouped.setdefault(patch.group, []).append(patch)
    return grouped


__all__ = [
    "ALL_PATCHES",
    "DEFAULT_BRAND",
    "DEFAULT_SUFFIX",
    "GROUP_ORDER",
    "INHERIT",
    "BuiltinAgent",
    "Options",
    "Outcome",
    "Patch",
    "RuntimeConfig",
    "by_group",
    "claimed_model_names",
    "default_ids",
    "derived_brand",
    "discover_agents",
    "discover_models",
    "ids",
    "listed",
    "preload",
    "validate_models",
]
